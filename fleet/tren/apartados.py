"""Custodia de diagnósticos y acreditación de independencia en el bare del tren."""
from dataclasses import replace
from functools import lru_cache
import hashlib
import json
from pathlib import Path

from adaptadores.hasito import ResultadoInvalido
from atribucion import id_reproduccion
from dominio import (Admitido, Completo, Diagnosticando, Expediente, Incompleto, Rechazado,
                     RechazoLanzador, Repeticion, Terminal, actualizar_tren, admision_entrada,
                     apartados, clave, desde_datos)
from git_ops import FalloGit, sha


POLITICA = "apartar-diagnosticos/v1"
EFECTOS_DIAGNOSTICO = frozenset(("armar-candidato", "solicitar-ci", "iniciar-suite",
                                "reanudar-suite", "repetir", "armar-subconjunto",
                                "avisar-en-tren"))


def huella(ruta):
    return hashlib.sha256(Path(ruta).read_bytes()).hexdigest()


def politica(config):
    return clave(POLITICA, config.get("adaptador", "hasito"),
                 config.get("costo_suite_sana_s", 0), config.get("repeticiones_paralelas", 1))


def ejecucion_diagnostico(config, adaptador):
    return clave("ejecucion", config.get("adaptador", "hasito"),
                 getattr(adaptador, "repeticiones_paralelas", 1))


def integro(ruta, esperado):
    try:
        return bool(esperado) and huella(ruta) == esperado
    except (OSError, TypeError, ValueError):
        return False


def presupuesto_politica(config, costo_foto=0):
    """Presupuesto de un diagnóstico según la política: la mitad de una suite sana, hasta una hora."""
    return min(3600, 0.5 * (config.get("costo_suite_sana_s") or costo_foto))


def deteccion(resultado, instante, config, costo_foto=0, saldo=None):
    """Marca del rojo que abre un diagnóstico. saldo, si no es None, sustituye a la política.

    Lo pasa el tick con continuar_diagnosticos para un lote que ya pertenece a un
    conjunto con historia (SEN-9726): el intento rearmado con lo concedido, el
    lote nuevo de un conjunto cerrado con lo que queda de su tope.
    """
    rojo = resultado.resultado_suite
    if isinstance(rojo, Completo) and rojo.veredicto == "rojo" and rojo.fallos:
        try:
            presupuesto = presupuesto_politica(config, costo_foto) if saldo is None else saldo
            return {"politica": POLITICA, "identidad": politica(config),
                    "presupuesto_s": presupuesto,
                    "detectado": instante, "sha256": huella(resultado.suite)}
        except (OSError, TypeError, ValueError):
            return None


def intento_efectivo(efecto, obs):
    if efecto.tipo == "iniciar-suite":
        if efecto.clave == clave("suite", obs["tren_id"]) and obs["suite_intento"] == 0:
            return 0, 0
        raise ValueError("suite ajena")
    n = 1 if efecto.tipo == "reanudar-suite" else 2
    intento, *extra = efecto.datos[n:]
    ronda = int(extra[0]) if extra else 0
    partes = (efecto.tipo, *efecto.datos[:n], int(intento))
    if (len(extra) not in (0, 2) or type(obs["suite_intento"]) is not int
            or obs["suite_intento"] != int(intento) or int(intento) < 0
            or (extra and (ronda <= 0 or not extra[1]))
            or efecto.clave != clave(*(partes + ((ronda,) if extra else ())))):
        raise ValueError("intento ajeno")
    return int(intento), ronda


def diario(db, repo, tren, consumido):
    try:
        return comprobar_diario(db, repo, tren, consumido)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None


def expediente_continuado(db, repo, tren):
    """El expediente del CONTINUADO del que siembra tren, si casa con su diagnóstico."""
    fase = tren.fase
    fila = db.execute("SELECT payload FROM trains WHERE id=? AND repo=?", (fase.continua, repo)).fetchone()
    if fila is None:
        return None
    origen = desde_datos(json.loads(fila[0]))
    exp = getattr(origen.fase, "expediente", None)
    if (not isinstance(origen.fase, Terminal) or origen.fase.resultado != "CONTINUADO" or exp is None
            or exp.tren.id != fase.continua or exp.politica != POLITICA
            or not isinstance(exp.tren.fase, Diagnosticando)):
        return None
    previa = exp.tren.fase
    if ((previa.candidato, previa.suite, previa.fallos, previa.restantes, previa.origen_sha256)
            != (fase.candidato, fase.suite, fase.fallos, fase.restantes, fase.origen_sha256)
            or exp.sha256 != fase.origen_sha256 or tren.recibos != exp.tren.recibos
            or any(e not in previa.evidencias for e in fase.evidencias[:fase.heredadas])):
        return None
    return exp


def origen_cadena(db, repo, tren):
    """Id del lote que corrió la suite que diagnostica tren, o None si la cadena no casa.

    continua es el predecesor inmediato, que es lo que sigue el diario. La
    suite y sus adelantos son del primer lote de la cadena, el que no
    continúa a nadie: a profundidad 2 el predecesor ya no los tiene
    (SEN-9726 U4).
    """
    vistos = set()
    while tren.fase.continua is not None:
        if tren.id in vistos:
            return None
        vistos.add(tren.id)
        try:
            exp = expediente_continuado(db, repo, tren)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            return None
        if exp is None:
            return None
        tren = exp.tren
    return tren.id


def comprobar_diario(db, repo, tren, consumido):
    """El diario del diagnóstico de tren: de qué rojo salió y qué repeticiones lo sostienen.

    Un diagnóstico que continúa otro (SEN-9726) no arma, no pide CI ni corre
    la suite: su origen es el expediente del CONTINUADO, y su diario sólo tiene
    sus propias repeticiones. Las heredadas ya las comprobó el diario del
    CONTINUADO al apartarlo.
    """
    continuado = None
    if tren.fase.continua is not None:
        continuado = expediente_continuado(db, repo, tren)
        if continuado is None:
            return None
    # Sólo en la transición. Incluir cancelados, completos y efectos sin outbox.
    if db.execute("SELECT 1 FROM pre_aterrizajes WHERE repo=? AND "
                  "(pendiente=1 OR json_extract(payload, '$.solicitud.tren')=?) LIMIT 1",
                  (repo, tren.id)).fetchone():
        return None
    filas = db.execute(
        "SELECT e.clave, e.payload, o.estado, r.payload FROM effects e "
        "LEFT JOIN outbox o USING(clave) LEFT JOIN effect_results r USING(clave) "
        "WHERE e.repo=? AND json_extract(e.payload, '$.datos[0]')=?", (repo, tren.id))
    fase = tren.fase
    origen = None
    ack = armado = ci = False
    repeticiones = {}
    ejecuciones = set()
    intentos = {}
    for llave, payload, estado, resultado in filas:
        efecto = desde_datos(json.loads(payload))
        if llave != efecto.clave or efecto.tipo not in EFECTOS_DIAGNOSTICO or not resultado:
            return None
        if efecto.clave == consumido and estado == "resultado":
            ack = efecto.tipo in ("repetir", "iniciar-suite", "reanudar-suite")
        elif estado != "completo":
            return None
        registro = json.loads(resultado)
        if not isinstance(registro, dict) or "error" in registro:
            return None
        if efecto.tipo == "avisar-en-tren":
            continue
        if continuado is not None and efecto.tipo not in ("repetir", "armar-subconjunto"):
            return None
        obs = registro["observacion"]
        if obs["tren_id"] != tren.id:
            return None
        if efecto.tipo == "armar-candidato":
            if armado or llave != clave("armar", tren.id) or desde_datos(obs["candidato"]) != fase.candidato:
                return None
            armado = True
        elif efecto.tipo == "solicitar-ci":
            if ci or obs["rama_ocupada"] or llave not in (clave("ci", tren.id), clave("ci", tren.id, 1)):
                return None
            ci = True
        elif efecto.tipo in ("repetir", "armar-subconjunto"):
            solicitud = efecto.datos[1]
            if obs["reproduccion_id"] != solicitud:
                return None
            if efecto.tipo == "armar-subconjunto":
                if not obs["candidato"] or obs["conflicto_cadena"]:
                    return None
                continue
            ejecuciones.add(registro["ejecucion_diagnostico"])
            seleccion = intento_efectivo(efecto, obs)
            repeticion = desde_datos(obs["repeticion"])
            if isinstance(repeticion, Repeticion):
                if solicitud in repeticiones:
                    return None
                repeticiones[solicitud] = repeticion
                intentos[solicitud] = seleccion
            elif not isinstance(repeticion, (Incompleto, RechazoLanzador)) or llave == consumido:
                return None
        else:
            seleccion = intento_efectivo(efecto, obs)
            rojo = desde_datos(obs["resultado_suite"])
            if isinstance(rojo, (Incompleto, RechazoLanzador)) and llave != consumido:
                continue
            if (origen or obs["suite"] != fase.suite or not isinstance(rojo, Completo)
                    or rojo.veredicto != "rojo" or rojo.fallos != fase.fallos
                    or rojo.restantes != fase.restantes):
                return None
            origen = registro["deteccion"]
            intentos["suite"] = seleccion
    if continuado is not None:
        if not ack or len(ejecuciones) != 1:
            return None
        origen = {"politica": continuado.politica, "identidad": continuado.identidad_politica,
                  "presupuesto_s": fase.presupuesto_s, "detectado": continuado.detectado,
                  "sha256": continuado.sha256, "ejecucion": next(iter(ejecuciones))}
    elif not (armado and ci and ack and origen):
        return None
    if origen["politica"] != POLITICA:
        return None
    if ejecuciones - {origen["ejecucion"]} or fase.presupuesto_s != origen["presupuesto_s"]:
        return None
    if fase.origen_sha256 != origen["sha256"] or not integro(fase.suite, fase.origen_sha256):
        return None
    for n, evidencia in enumerate(fase.evidencias):
        pedido = evidencia.solicitud
        if (pedido.fallo not in fase.fallos
                or pedido.id != id_reproduccion(pedido.fallo, pedido.objetivo, pedido.prs)
                or evidencia.resultado.origen_sha256 != origen["sha256"]
                or n >= fase.heredadas and repeticiones.pop(pedido.id, None) != evidencia.resultado):
            return None
    # La inspección previa al paso todavía puede tener un resultado sin incorporar.
    if fase.pendiente:
        repeticiones.pop(fase.pendiente.id, None)
    if repeticiones:
        return None
    return dict(origen, intentos=intentos)


def apartar(ledger, anterior, nuevo, obs, adaptador, consumido, config, git, reloj=None):
    pausa = nuevo.pausa
    if (anterior.pausa or anterior.hueco or not pausa or pausa.motivo != "necesita-juicio"
            or obs.lectura_incierta or obs.recibo_invalido or obs.decision or not consumido
            or ledger.fd_candado is None or ledger.siguiente_decision(nuevo.repo)):
        return nuevo, None
    activos = [t for t in nuevo.trenes if not isinstance(t.fase, Terminal)]
    if len(activos) != 1 or not isinstance(activos[0].fase, Diagnosticando):
        return nuevo, None
    tren = activos[0]
    fase = tren.fase
    motivos = ("presupuesto-agotado:", "confirmacion-candidato:", "confirmacion-base:")
    # Con continuaciones, un diagnóstico sin presupuesto (política en 0 o un
    # conjunto en su tope) se aparta sin evidencia; abrir_fila lo retiene con
    # registro (SEN-9726 U3, pendiente 4). Apagada, sigue en pausa como en main.
    sin_presupuesto = (config.get("continuar_diagnosticos") is True and not fase.evidencias
                       and pausa.detalle == "sin-costo-de-suite-sana")
    if (fase.pendiente or fase.esperar_hasta is not None or fase.candidato.B != obs.base
            or pausa.detalle not in {m + f.unidad for m in motivos for f in fase.fallos}
            and not sin_presupuesto):
        return nuevo, None
    entradas = {e.entrega.recibo: e for e in anterior.entradas if e.tren == tren.id}
    vistas = {v.recibo: v for v in obs.prs}
    if set(entradas) != set(tren.recibos) or any(
            r not in vistas or not vistas[r].completa or vistas[r].ventana is not None
            or vistas[r].head != e.entrega.head for r, e in entradas.items()):
        return nuevo, None
    from preaterrizaje import autorizaciones
    try:
        ventanas = autorizaciones(config)
    except (ValueError, TypeError):
        return nuevo, None
    if (any(ventanas.get(e.entrega.head) is not None or vistas[r].pr != e.entrega.pr
            or not vistas[r].abierto or vistas[r].base != "main" for r, e in entradas.items())
            or ledger.db.execute("SELECT 1 FROM obligaciones WHERE repo=? AND tipo!='rechazo'",
                                 (nuevo.repo,)).fetchone()):
        return nuevo, None
    identidad = tuple((entradas[r].entrega.pr, entradas[r].entrega.head) for r in tren.recibos)
    if identidad != tuple((pr, head) for pr, head, _ in fase.candidato.eslabones):
        return nuevo, None
    try:
        c = fase.candidato
        git.verificar(c.B, c.C, c.arbol, tuple(h for _, h in identidad))
        origen = diario(ledger.db, nuevo.repo, tren, consumido)
        consulta = getattr(adaptador, "sin_adelantos_pendientes", None)
        # Una continuación mira la suite y los adelantos en el lote que la corrió.
        cadena = {} if fase.continua is None else {"origen": origen_cadena(ledger.db, nuevo.repo, tren)}
        if (not origen or origen["identidad"] != politica(config) or consulta is None
                or origen["ejecucion"] != ejecucion_diagnostico(config, adaptador)
                or config.get("repeticiones_paralelas", 1) != getattr(adaptador, "repeticiones_paralelas", 1)
                or None in cadena.values()
                or consulta(tren, origen["intentos"], **cadena) is not True):
            return nuevo, None
        exp = Expediente(tren, tuple(entradas[r] for r in tren.recibos), pausa,
                         origen["sha256"], origen["detectado"], reloj() if reloj else obs.ahora, POLITICA,
                         origen["identidad"], conjunto=clave("conjunto", sorted(identidad)))
    except (OSError, ValueError, KeyError, TypeError, IndexError, ResultadoInvalido, FalloGit):
        return nuevo, None
    otros = [e for e in nuevo.entradas if e.tren is None and not isinstance(e.admision, Rechazado)]
    oferta = "sin-elegibles"
    if otros:
        provisional = replace(tren, fase=Terminal("APARTADO", exp))
        lectura = acreditar(actualizar_tren(anterior, provisional), obs, git)
        for entrada in otros:
            recibo = entrada.entrega.recibo
            decision = admision_entrada(entrada, vistas, lectura)
            if isinstance(entrada.admision, Admitido):
                entradas[recibo] = replace(entrada, admision=decision)
                if isinstance(decision, Admitido):
                    oferta = "elegible"
            if oferta != "elegible" and lectura.acreditaciones.get(recibo) is None:
                oferta = "cobertura-insuficiente"
    exp = replace(exp, oferta=oferta)
    cierre = replace(tren, fase=Terminal("APARTADO", exp))
    nuevo = actualizar_tren(nuevo, cierre)
    return replace(nuevo, pausa=None, entradas=tuple(
        entradas.get(e.entrega.recibo, e) for e in nuevo.entradas)), exp


def declaracion(apto, head, base):
    d = apto.get("dependencias")
    if (apto.get("head") != head or apto.get("veredicto") != "APTO"
            or apto.get("base", base) != base
            or not isinstance(d, dict) or set(d) != {"base", "completa", "directas"}
            or d["base"] != base or d["completa"] is not True):
        return None
    pares = d["directas"]
    if not isinstance(pares, list) or len(pares) > 64 or any(
            not isinstance(p, list) or len(p) != 2 or type(p[0]) is not int
            or p[0] <= 0 or not sha(p[1]) for p in pares):
        return None
    if len({p for p, _ in pares}) == len(pares):
        return tuple(map(tuple, pares))


def acreditar(estado, obs, git):
    lotes = apartados(estado)
    if not lotes:
        return obs
    obs = replace(obs, custodia=tuple(t.id for t in lotes), base_independencia=obs.base,
                  independencia=())
    if not obs.prs or git is None or any(t.fase.expediente is None for t in lotes):
        return obs
    if len(lotes) > 32 or len(obs.prs) > 256:
        return obs
    protegidos, rutas, commits = set(), set(), set()
    directorios = set()
    saldo = 512

    @lru_cache(maxsize=None)
    def consultar(funcion, *args):
        nonlocal saldo
        saldo -= 1
        if saldo < 0:
            raise ValueError("límite de comprobaciones")
        return funcion(*args)

    def fusion(c, head):
        return git.git("merge-tree", "--write-tree", c, head,
                       aislado=True, text=False).returncode == 0

    def prefijos(ruta):
        return (ruta[:i] for i, letra in enumerate(ruta) if letra == "/")

    candidatos = []
    try:
        if git.texto("rev-parse", "--is-shallow-repository") != "false":
            return obs
        entradas = {e.entrega.recibo: e for e in estado.entradas}
        for t in lotes:
            exp = t.fase.expediente
            fase = exp.tren.fase
            if (exp.tren.id != t.id or exp.tren.recibos != t.recibos
                    or tuple(e.entrega.recibo for e in exp.entradas) != t.recibos
                    or not isinstance(fase, Diagnosticando) or fase.origen_sha256 != exp.sha256
                    or not integro(fase.suite, exp.sha256)):
                return obs
            candidato = fase.candidato
            identidad = tuple((e.entrega.pr, e.entrega.head) for e in exp.entradas)
            if (tuple(entradas.get(r) for r in t.recibos) != exp.entradas
                    or exp.conjunto != clave("conjunto", sorted(identidad))
                    or identidad != tuple((pr, head) for pr, head, _ in candidato.eslabones)):
                return obs
            consultar(git.verificar, candidato.B, candidato.C, candidato.arbol,
                      tuple(head for _, head in identidad))
            protegidos.update(e.entrega.pr for e in exp.entradas)
            candidatos.append(candidato.C)
            rutas.update(consultar(git.archivos_lote, candidato))
            if len(rutas) > 16384:
                return obs
            commits.update(consultar(historia, git, candidato.B, candidato.C))
        directorios.update(p for ruta in rutas for p in prefijos(ruta))
    except (OSError, FalloGit, ValueError):
        return obs

    vistas = {(v.pr, v.head): v for v in obs.prs if v.completa and v.abierto
              and v.recibo == clave("entrega", estado.repo, v.pr, v.head)}
    cache = {}

    def comprobar(par, profundidad):
        if par in cache:
            return cache[par]
        if par[0] in protegidos:
            return False
        v = vistas.get(par)
        if (not v or v.conflicto is not False or v.base != "main" or v.base_dependencias != obs.base
                or v.dependencias is None or profundidad >= 64):
            return None
        # Una segunda visita durante el cálculo es un ciclo.
        cache[par] = None
        for otro in v.dependencias:
            veredicto = comprobar(otro, profundidad + 1)
            if veredicto is not True:
                cache[par] = veredicto
                return veredicto
        try:
            base = consultar(git.texto, "merge-base", "--all", obs.base, v.head)
            if not sha(base) or base == v.head:
                return None
            propias = consultar(git.archivos_entre, base, v.head)
            if len(propias) > 4096:
                return None
            cache[par] = (commits.isdisjoint(consultar(historia, git, obs.base, v.head))
                          and not any(r in rutas or r in directorios or
                                      any(p in rutas for p in prefijos(r)) for r in propias)
                          and all(consultar(fusion, c, v.head) for c in candidatos))
        except (FalloGit, ValueError):
            return None
        return cache[par]

    return replace(obs, independencia=tuple((v.recibo, comprobar(par, 0))
                                            for par, v in vistas.items()))


def historia(git, base, head):
    if not sha(base) or not sha(head):
        raise ValueError("identidad inválida")
    commits = git.texto("rev-list", "--max-count=4097", head, "^" + base).splitlines()
    if len(commits) > 4096 or not commits or not all(map(sha, commits)):
        raise ValueError("historia incompleta")
    return commits
