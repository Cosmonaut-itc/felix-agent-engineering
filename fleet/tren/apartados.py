"""Custodia de diagnósticos y acreditación de independencia en el bare del tren."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path

from adaptadores.hasito import ResultadoInvalido
from dominio import (Completo, Diagnosticando, Expediente, Terminal, clave,
                     actualizar_tren, apartados, desde_datos)
from git_ops import FalloGit, sha


POLITICA = "apartar-diagnosticos/v1"


def huella(ruta):
    return hashlib.sha256(Path(ruta).read_bytes()).hexdigest()


def politica(config):
    return clave(POLITICA, config.get("adaptador", "hasito"),
                 config.get("costo_suite_sana_s", 0), config.get("repeticiones_paralelas", 1))


def integro(ruta, esperado):
    try:
        return bool(esperado) and huella(ruta) == esperado
    except (OSError, TypeError, ValueError):
        return False


def deteccion(resultado, instante, config):
    rojo = resultado.resultado_suite
    if isinstance(rojo, Completo) and rojo.veredicto == "rojo" and rojo.fallos:
        try:
            return {"politica": POLITICA, "identidad": politica(config),
                    "detectado": instante, "sha256": huella(resultado.suite)}
        except (OSError, TypeError, ValueError):
            return None


def diario(db, repo, tren, consumido):
    # Sólo en la transición. Incluir cancelados, completos y efectos sin outbox.
    if db.execute("SELECT 1 FROM pre_aterrizajes WHERE repo=? AND "
                  "(pendiente=1 OR json_extract(payload, '$.solicitud.tren')=?) LIMIT 1",
                  (repo, tren.id)).fetchone():
        return None
    filas = db.execute(
        "SELECT e.payload, o.estado, r.payload FROM effects e "
        "LEFT JOIN outbox o USING(clave) LEFT JOIN effect_results r USING(clave) "
        "WHERE e.repo=? AND json_extract(e.payload, '$.datos[0]')=?", (repo, tren.id))
    fase = tren.fase
    origen = None
    ack = armado = ci = False
    for payload, estado, resultado in filas:
        efecto = desde_datos(json.loads(payload))
        if efecto.tipo not in ("armar-candidato", "solicitar-ci", "iniciar-suite",
                                "reanudar-suite", "repetir", "armar-subconjunto",
                                "avisar-en-tren") or not resultado:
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
        obs = registro["observacion"]
        if obs["tren_id"] != tren.id:
            return None
        if efecto.tipo == "armar-candidato":
            armado = desde_datos(obs["candidato"]) == fase.candidato
        elif efecto.tipo == "solicitar-ci":
            ci = not obs["rama_ocupada"]
        elif efecto.tipo in ("iniciar-suite", "reanudar-suite") and obs["suite"] == fase.suite:
            rojo = desde_datos(obs["resultado_suite"])
            if (isinstance(rojo, Completo) and rojo.veredicto == "rojo"
                    and rojo.fallos == fase.fallos and rojo.restantes == fase.restantes):
                origen = registro.get("deteccion")
    if not (armado and ci and ack and origen) or origen["politica"] != POLITICA:
        return None
    if fase.origen_sha256 != origen["sha256"] or not integro(fase.suite, fase.origen_sha256):
        return None
    if any(e.resultado.origen_sha256 != origen["sha256"] for e in fase.evidencias):
        return None
    return origen


def apartar(ledger, anterior, nuevo, obs, adaptador, consumido, reloj, config):
    pausa = nuevo.pausa
    if (anterior.pausa or anterior.hueco or not pausa or pausa.motivo != "necesita-juicio"
            or obs.lectura_incierta or obs.decision or not consumido
            or ledger.fd_candado is None or ledger.siguiente_decision(nuevo.repo)):
        return nuevo, None
    activos = [t for t in nuevo.trenes if not isinstance(t.fase, Terminal)]
    if len(activos) != 1 or not isinstance(activos[0].fase, Diagnosticando):
        return nuevo, None
    tren = activos[0]
    fase = tren.fase
    motivos = ("presupuesto-agotado:", "confirmacion-candidato:", "confirmacion-base:")
    if (fase.pendiente or fase.esperar_hasta is not None or fase.candidato.B != obs.base
            or pausa.detalle not in {m + f.unidad for m in motivos for f in fase.fallos}):
        return nuevo, None
    entradas = {e.entrega.recibo: e for e in anterior.entradas if e.tren == tren.id}
    vistas = {v.recibo: v for v in obs.prs}
    if set(entradas) != set(tren.recibos) or any(
            r not in vistas or not vistas[r].completa or vistas[r].ventana is not None
            or vistas[r].head != e.entrega.head for r, e in entradas.items()):
        return nuevo, None
    if tuple((entradas[r].entrega.pr, entradas[r].entrega.head) for r in tren.recibos) != tuple(
            (pr, head) for pr, head, _ in fase.candidato.eslabones):
        return nuevo, None
    try:
        origen = diario(ledger.db, nuevo.repo, tren, consumido)
        consulta = getattr(adaptador, "sin_adelantos_pendientes", None)
        if (not origen or origen["identidad"] != politica(config) or consulta is None
                or consulta(tren) is not True):
            return nuevo, None
        exp = Expediente(tren, tuple(entradas[r] for r in tren.recibos), pausa,
                         origen["sha256"], origen["detectado"], reloj(), POLITICA, origen["identidad"])
    except (OSError, ValueError, KeyError, TypeError, IndexError, ResultadoInvalido):
        return nuevo, None
    cierre = replace(tren, fase=Terminal("APARTADO", exp))
    nuevo = actualizar_tren(nuevo, cierre)
    return replace(nuevo, pausa=None, entradas=tuple(
        entradas.get(e.entrega.recibo, e) for e in nuevo.entradas)), exp


def declaracion(apto, head, base):
    d = apto.get("dependencias")
    if (apto.get("head") != head or apto.get("veredicto") != "APTO"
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
    protegidos, rutas, commits = set(), set(), set()
    candidatos = []
    try:
        if git.texto("rev-parse", "--is-shallow-repository") != "false":
            return obs
        for t in lotes:
            exp = t.fase.expediente
            fase = exp.tren.fase
            if (exp.tren.id != t.id or exp.tren.recibos != t.recibos
                    or tuple(e.entrega.recibo for e in exp.entradas) != t.recibos
                    or not isinstance(fase, Diagnosticando) or fase.origen_sha256 != exp.sha256
                    or not integro(fase.suite, exp.sha256)):
                return obs
            candidato = fase.candidato
            protegidos.update(e.entrega.pr for e in exp.entradas)
            candidatos.append(candidato.C)
            rutas.update(git.archivos_lote(candidato))
            commits.update(historia(git, candidato.B, candidato.C))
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
            base = git.texto("merge-base", "--all", obs.base, v.head)
            if not sha(base) or base == v.head:
                return None
            propias = git.archivos_entre(base, v.head)
            cache[par] = (commits.isdisjoint(historia(git, obs.base, v.head))
                          and not any(a == b or a.startswith(b + "/") or b.startswith(a + "/")
                                      for a in propias for b in rutas)
                          and all(git.git("merge-tree", "--write-tree", c, v.head,
                                          aislado=True, text=False).returncode == 0
                                  for c in candidatos))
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
