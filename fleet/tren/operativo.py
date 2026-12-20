"""Un paso por tick; buzón durable de resultados y outbox bajo flock.

El ACK del buzón se guarda con el paso que lo consume, nunca con el IO.
Sólo se reponen campos producidos por el ejecutor: hora, base y admisiones
siempre proceden de la observación fresca. No modifica el reductor puro.
"""
from copy import copy
from dataclasses import replace
import json
import os
import sqlite3
import subprocess
import time

from dominio import (FASES_CON_PLAZO_DE_PROGRESO, MAX_MINUTOS_PAUSA, Admitido, Armado, Aterrizado, BloqueoPrevia, Congelado, Corriendo, Diagnosticando, Efecto, EnBase, EscritorExterno, EsperaPrevia, EsperandoCI, Incierto, NoLlegado,
                     Motivo, Observacion, Pausa, Promoviendo, RESULTADOS_CUSTODIA, Rechazado, Terminal, actualizar_tren, admision_entrada, aterrizaje, avanzar_ci_promocion, avanzar_suite, base_vieja, certificado_de, clave,
                     cambiar_plazo_ci_promocion, cerrar_barrera, cerrar_por_ci_rojo, rearmar,
                     datos, desde_datos, efecto_diagnostico, efecto_promover, efecto_reanudar_suite, lectura_ci, paso, plazo_progreso_vencido, puede_reenganchar,
                     exigir_custodia, rama_ci, RamaOcupada, recibo_ci, sin_acreditacion, reiniciar_plazo_tras_pausa,
                     aplicar_continuacion, continuar_lote, liberar)
from apartados import apartar, deteccion, ejecucion_diagnostico, integro
import continuaciones
from efectos import EfectoFallido, ejecutar, lote_admitido, prelanzar_ci, suite_autorizada
from feedback import FEEDBACK, EscritorGitHub, pr_feedback
from git_ops import FalloGit, LecturaMain
from juicios import juicio_de_retencion, liberar_pausa
from ledger import CAMPOS_RESULTADO, observacion_ack
from obligaciones import Hechos, promocion_abierta
from observador import PRESUPUESTO_TRANSPORTE_S, FalloMain, LimiteGitHub
from operador import FalloSnapshot, Snapshots
from preaterrizaje import Previo, punta_sin_verificar
import vigencia


EJECUTABLES = frozenset(("armar-candidato", "solicitar-ci", "iniciar-suite",
                        "reanudar-suite", "repetir", "armar-subconjunto", "promover")) | FEEDBACK
EFECTOS_SUITE = ("iniciar-suite", "reanudar-suite", "repetir")


def resultado_observacion(efecto, observacion, *, conserva_ci=True):
    campos = CAMPOS_RESULTADO
    if efecto.tipo == "iniciar-suite" and conserva_ci:
        # Evidencia de CI con la que se emitió el efecto de suite.
        campos += ("ci_candidato", "ci_recibo")
    return {k: datos(getattr(observacion, k)) for k in campos}


def ack(efecto, fila, tren):
    """El resultado guardado sólo aporta los campos de su ejecutor."""
    resultado = json.loads(fila["resultado"])
    recibo = None
    if efecto.tipo == "promover" and "ci_recibo" in resultado["observacion"]:
        recibo = recibo_ci(tren)
    return observacion_ack(efecto, resultado, recibo=recibo)


def barrera_historica(ledger, repo, tren, observacion):
    """Una EsperaPrevia identifica el intento que se detuvo antes del CAS."""
    fase = tren.fase
    if not isinstance(fase, Promoviendo) or fase.reintento_pendiente:
        return None
    fallo = ledger.ultimo_fallo(repo, efecto_promover(tren.id, fase.intentos))
    if not fallo:
        return None
    resultado, instante, reducido = fallo
    recibida = resultado.get("observacion", {})
    espera = desde_datos(recibida.get("main"))
    cert = fase.certificado
    # El formato anterior sólo ligaba la solicitud a la promoción a través
    # del certificado del tren, inmutable durante ese intento.
    recibo = recibo_ci(tren)
    if (resultado.get("error") != "ejecucion-incompleta" or
            recibida.get("tren_id") != tren.id or recibida.get("intento_promocion") != fase.intentos or
            recibida.get("ci_recibo", cert.ci) != recibo or not isinstance(espera, EsperaPrevia) or
            (espera.B, espera.C) != (cert.B, cert.C)):
        return None
    if espera.caducidades:
        vistos = set()
        if "ci_recibo" not in recibida:
            return None
        for recibo_pr, rechazo in espera.caducidades:
            if (recibo_pr in vistos or recibo_pr not in tren.recibos or
                    not isinstance(rechazo, Rechazado) or
                    rechazo.motivo not in (Motivo.HEAD, Motivo.CERRADO, Motivo.BASE)):
                return None
            vistos.add(recibo_pr)
    elif espera.ci is None:
        return None
    final = replace(observacion, ahora=instante, tren_id=tren.id, ci_recibo=recibo, main=espera,
                    ci_candidato=espera.ci.estado if espera.ci else "pendiente",
                    ci_rojos=espera.ci.rojos if espera.ci else ())
    # El rojo sólo se consume al cerrar (y cancelar la clave). Para el reloj
    # de una versión anterior, respetar cualquier paso ya reducido, incluido
    # un juicio que reinició el plazo.
    if (espera.caducidades or lectura_ci(tren, final) == "rojo" or
            (not reducido and "ci_recibo" not in recibida)):
        return final


def outbox_en_orden(ledger, repo, estado, completados):
    """Primero incompleto por PR; el llamador confirma cierres durante el IO."""
    anteriores = {}
    for fila in ledger.outbox(repo):
        efecto = desde_datos(json.loads(fila["payload"]))
        espera = None
        if efecto.tipo in FEEDBACK:
            pr = pr_feedback(efecto, estado)
            anterior = anteriores.get(pr)
            if anterior is not None and anterior not in completados:
                espera = {"motivo": "feedback-anterior-incompleto", "pr": pr,
                          "clave": anterior}
            else:
                anteriores[pr] = efecto.clave
        yield fila, efecto, espera


def resumen_outbox(ledger, repo):
    estado = ledger.estado(repo, operativo=True)
    return [{"clave": r["clave"], "efecto": datos(efecto),
             "estado": r["estado"],
             "ejecutor": efecto.tipo in EJECUTABLES, "espera": espera,
             "resultado": json.loads(r["resultado"]) if r["resultado"] else None}
            for r, efecto, espera in outbox_en_orden(ledger, repo, estado, set())]


PLAZO_RESERVA_BOAT_S = 10
PLAZO_RELEVO_BOAT_S = 300
PLAZO_LOTE_BOAT_S = 1800


def actualizar_reserva_boat(ledger, config, adaptador, anterior, estado, observacion, *, solo_liberar=False):
    clases = getattr(adaptador, "clases_boat", ())
    if not clases:
        return
    ahora = observacion.ahora
    activo = next((t for t in estado.trenes if not isinstance(t.fase, Terminal)), None)
    terminales = [t.id for t in reversed(estado.trenes) if isinstance(t.fase, Terminal)]
    repo = estado.repo
    opciones_clases = ("--clases", ",".join(clases))

    def registrar(tipo, instante, payload):
        try:
            ledger.evento(repo, tipo, instante, payload)
        except sqlite3.Error:
            # El paso ya se guardó. La reserva puede continuar sin este evento.
            pass

    # La espera del ledger no consume el plazo de los subprocesos.
    restante = PLAZO_RESERVA_BOAT_S

    def ejecutar_boat(comando, lote, *opciones):
        nonlocal restante
        inicio = time.monotonic()
        try:
            binario = os.path.expanduser(config.get("boat_pool", "~/.local/bin/boat-pool"))
            argv = [binario, comando, "--repo", repo, "--lote", lote, *opciones]
            if restante <= 0:
                raise subprocess.TimeoutExpired(argv, PLAZO_RESERVA_BOAT_S)
            subprocess.run(argv, check=True, timeout=restante, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError, TypeError, ValueError) as exc:
            fallo = {"lote": lote, "comando": comando, "clase": type(exc).__name__}
            if isinstance(exc, subprocess.CalledProcessError):
                fallo["codigo"] = exc.returncode
        else:
            return True
        finally:
            restante -= time.monotonic() - inicio
        registrar("fallo-reserva-boat", ahora, fallo)
        return False

    try:
        relevos = ledger.relevos_boat(repo) if terminales else {}
        cierre = anterior.id if anterior is not None else None
        historicos = set()
        if not solo_liberar and any(lote not in relevos and lote != cierre for lote in terminales):
            # Un ledger anterior a este contrato puede tener terminales sin evento.
            previo = ledger.estado_operativo_hasta(repo, ahora - PLAZO_RELEVO_BOAT_S)
            historicos = {t.id for t in previo.trenes if isinstance(t.fase, Terminal)}
    except sqlite3.Error:
        return

    pendientes = []
    for lote in terminales:
        if lote in relevos:
            hasta = relevos[lote]
        elif not solo_liberar and lote not in historicos:
            instante = time.time()
            hasta = instante + PLAZO_RELEVO_BOAT_S
            registrar("relevo-boat", instante, {"lote": lote, "hasta": hasta})
        else:
            continue
        if hasta is None:
            continue
        pendientes.append((lote, hasta))
        if not solo_liberar and hasta > time.time():
            ejecutar_boat("reservar", lote, *opciones_clases, "--vence", str(hasta))

    if activo is not None:
        if estado.pausa or certificado_de(activo.fase) or plazo_progreso_vencido(estado, activo, observacion):
            ejecutar_boat("liberar-reserva", activo.id)
        elif not ejecutar_boat("reservar", activo.id, *opciones_clases, "--ttl", str(PLAZO_LOTE_BOAT_S)):
            return

    for lote, hasta in pendientes:
        instante = time.time()
        if instante >= hasta + PLAZO_LOTE_BOAT_S:
            continue
        if estado.pausa or activo is not None or instante >= hasta:
            if ejecutar_boat("liberar-reserva", lote):
                registrar("relevo-boat-liberado", ahora, {"lote": lote})


def actualizar_plazos(ledger, estado, ahora, decision=None):
    nuevo = estado
    vencimientos = []
    accion = decision.decision if decision else None
    pausa = estado.pausa
    if pausa and pausa.motivo == "manual":
        if pausa.hasta is None:
            nuevo = replace(nuevo, pausa=replace(pausa, hasta=ahora + 60 * MAX_MINUTOS_PAUSA))
        elif ahora >= pausa.hasta and accion != "levantar":
            nuevo = replace(liberar_pausa(nuevo), trenes=tuple(
                reiniciar_plazo_tras_pausa(t, ahora) for t in nuevo.trenes))
            vencimientos.append(("pausa-manual-vencida", pausa.detalle, pausa.hasta))
    if (estado.hueco is not None and not estado.promocion_retenida(ahora)
            and accion != "cerrar-hueco"):
        nuevo = replace(nuevo, hueco=None)
        vencimientos.append(("hueco-vencido", estado.hueco.motivo, estado.hueco.hasta))
    if nuevo is not estado:
        ledger.guardar_paso(nuevo, (), ahora, vencimientos=vencimientos)
    return nuevo


def tick(ledger, repo, observador, ahora, git, adaptador=None, frontera=None,
         escritor=None, *, reloj=None):
    """El llamador mantiene el candado durante TODO el tick, incluido el IO.

    `frontera` es sólo una costura de inyección para pruebas de muerte real.
    Un fallo no confirma el efecto; cada clave se intenta a lo sumo una vez
    por tick. Feedback no requiere tren vivo ni carril sin pausa.
    """
    # Sólo la opción encendida sube el ledger al escritor v3 (FA-01).
    config = getattr(observador, "config", {})
    ledger.fijar_recuperacion(repo, config.get("recuperar_main") is True)
    # Igual con las continuaciones (SEN-9726, P2 = B): apagada, ni se crea la tabla.
    if config.get("continuar_diagnosticos") is True:
        ledger.subir_continuaciones()
    lecturas = Lecturas(ledger, repo, ahora)
    try:
        return _tick(ledger, repo, observador, ahora, git, adaptador, frontera, escritor,
                     reloj, lecturas)
    except LimiteGitHub as exc:
        if getattr(observador, "config", {}).get("recuperar_main") is True:
            if isinstance(exc.__cause__, LecturaMain):
                lecturas.fallar(exc.__cause__)
            lecturas.cuota(exc)
            ledger.renovar_tick(ledger.estado(repo, operativo=True, historia=True), ahora)
        raise
    except LecturaMain as exc:
        estado = ledger.estado(repo, operativo=True, historia=True)
        activo = next((t for t in estado.trenes if not isinstance(t.fase, Terminal)), None)
        with ledger.transaccion():
            armado = (activo and exc.origen == "armado" and isinstance(activo.fase, Congelado)
                      and ledger.armado_valido(repo, activo.id, exc.identidad))
            lecturas.fallar(exc, activo if armado or exc.origen != "armado" else None)
            if armado or (activo and exc.origen == "operador" and
                          lecturas.fase_operador == (activo.id, activo.fase)):
                activo = replace(activo, infraestructura_en_fase=True)
                estado = actualizar_tren(estado, activo)
                ledger.actualizar_proyeccion(repo, activo)
            ledger.renovar_tick(estado, ahora)
        frontera and frontera("lectura-guardada", None)
        return {"modo": "activo", "estado": datos(estado), "efectos": datos(()),
                "outbox": resumen_outbox(ledger, repo), "recuperacion_main": lecturas.actual}


def espera_lectura(ahora, anterior, origen, causa, identidad):
    reserva = vigencia.reservar(anterior, ahora) if anterior else None
    return vigencia.agregar(reserva, ahora, origen, causa, identidad)


def rechazos_push(ledger, repo, tren, recuperar):
    """D3: sólo los envíos con rechazo porcelain probado, uno por intento.

    Sin recuperar_main se cuentan los intentos, como en N (None).
    """
    if not recuperar:
        return None
    finales = {}
    for payload, in ledger.db.execute(
            "SELECT payload FROM events WHERE repo=? AND tipo='obligacion' "
            "AND json_extract(payload,'$.tipo')='envio' "
            "AND json_extract(payload,'$.identidad')=? ORDER BY seq", (repo, tren.id)):
        marca = json.loads(payload)
        finales[marca["intento"]] = marca["estado"]
    return sum(1 for estado in finales.values() if estado == "rechazado")


class Lecturas:
    """Una reserva por tick. Cada confirmación parte de la última versión aceptada."""
    def __init__(self, ledger, repo, ahora):
        self.ledger, self.repo, self.ahora = ledger, repo, ahora
        self.actual = ledger.recuperacion_main(repo)
        self.reserva = None
        self.usada = False
        self.fase_operador = None

    def guardar(self, nuevo):
        # Sin la opción no hay tablas de recuperación: la espera no se registra.
        if nuevo != self.actual and self.ledger.recuperacion_activa(self.repo):
            self.actual = self.ledger.sustituir_lectura(self.repo, self.actual, nuevo)

    def reservar(self):
        self.reserva = self.actual
        self.guardar(vigencia.reservar(self.actual, self.ahora))

    def confirmar(self, **evidencia):
        self.guardar(vigencia.liquidar(self.actual, self.ahora, **evidencia))

    def acreditar(self, origen, *identidades, apertura=None):
        if self.actual:
            pruebas = {(origen, i) for i in identidades}
            if any((n["origen"], n["identidad"]) in pruebas and
                   (apertura is None or n.get("apertura", 0) == apertura)
                   for n in vigencia.necesidades(self.actual)):
                self.usada = True
                self.confirmar(acreditadas=pruebas)

    def admision(self, observador, base=None):
        fallo = getattr(observador, "fallo_base", None)
        leidas = getattr(observador, "bases_leidas", ())
        self.usada |= bool(base or leidas)
        if isinstance(fallo, LecturaMain):
            recibos = getattr(observador, "consumidores_base", {}).get(fallo.identidad, [])
            self.fallar(fallo, nuevos=recibos)
        self.confirmar(base=base, leidas=leidas, fallo=fallo)

    def fallar(self, fallo, tren=None, **contexto):
        self.usada = True
        if tren and fallo.origen in ("operador", "armado", "referencia", "promocion"):
            contexto["tren"] = tren.id
        if fallo.origen == "limpieza":
            contexto["apertura"] = getattr(fallo, "apertura", 0)
        self.guardar(vigencia.agregar(self.actual, self.ahora, fallo.origen,
                                      str(fallo), fallo.identidad or self.repo, **contexto))

    def cuota(self, limite):
        registro = self.actual
        if self.reserva and not self.usada and registro:
            # Sólo se devuelve la oportunidad que la cuota impidió usar.
            registro = dict(registro, **{k: self.reserva[k] for k in
                            ("relecturas", "proxima", "retenida", "salida")})
        if not registro:
            registro = espera_lectura(self.ahora, None, "api", "cuota", self.repo)
        cuotas = {k: v for k, v in registro.get("cuotas", {}).items() if v > self.ahora}
        for recurso, reinicio in limite.cuotas.items():
            cuotas[recurso] = max(cuotas.get(recurso, 0), reinicio)
        recurso = max(cuotas, key=cuotas.get)
        proxima = None if registro["retenida"] else max(registro["proxima"], cuotas[recurso])
        self.guardar(dict(registro, repo=self.repo, cuotas=cuotas, recurso=recurso, proxima=proxima,
                          cuota_hasta=cuotas[recurso]))


def _tick(ledger, repo, observador, ahora, git, adaptador, frontera, escritor, reloj, lecturas):
    intentados = set()
    frontera = frontera or (lambda nombre, efecto: None)
    escritor = escritor or EscritorGitHub()
    decision = ledger.siguiente_decision(repo)
    # Conservar la primera admisión sin importar los lotes simulados de sombra.
    estado = ledger.estado(repo, operativo=True, historia=True)
    hechos = Hechos(ledger, repo, frontera)
    trenes_antes = estado.trenes
    config = getattr(observador, "config", {})
    snapshots = Snapshots(ledger, repo, git, config, ahora)
    if adaptador is not None and hasattr(adaptador, "operador"):
        adaptador = copy(adaptador)
        adaptador.operador = snapshots
        if snapshots.lanzador_configurado is None:
            snapshots.lanzador_configurado = adaptador.lanzador_configurado
    previo = Previo(ledger, git, config, frontera, snapshots)
    previo.descargas_base = {}
    previo.al_fallar = lecturas.fallar
    recuperar = config.get("recuperar_main") is True
    if recuperar:
        previo.al_cuota = lecturas.cuota

    def limpiar(nuevo):
        previo.limpiar(nuevo)
        if (previo.fallo_snapshot is not None and nuevo.pausa is None and
                any(not isinstance(t.fase, Terminal) for t in nuevo.trenes)):
            nuevo = replace(nuevo, pausa=Pausa("infraestructura",
                detalle="checkout-operador:" + str(previo.fallo_snapshot)))
        return nuevo

    def suite_de_ci_vigente(tren):
        # El IO de la suite empieza con su primer efecto-iniciado: drenar no
        # inicia iniciar-suite sin el verde de la solicitud vigente. Ese verde
        # llega después del primer efecto-iniciado del solicitar-ci de N.
        # Reiniciar una fila no cambia la solicitud con la que empezó.
        if not isinstance(tren.fase, EsperandoCI):
            return False
        inicio = ledger.primer_inicio(repo, clave("suite", tren.id))
        if inicio is None or not tren.fase.solicitud:
            return inicio is not None
        ci = ledger.primer_inicio(repo, clave("ci", tren.id, tren.fase.solicitud))
        return ci is not None and ci < inicio

    politica = config.get("apartar_diagnosticos") is True
    habilitado = (politica and decision is None and adaptador is not None
                  and not estado.pausa and not previo.pendientes(repo))
    # SEN-9726 U3: apagada, seguimiento es None y nada de continuaciones corre.
    seguimiento = en_paralelo = None
    if continuaciones.activa(ledger, config):
        en_paralelo = getattr(adaptador, "repeticiones_paralelas", 1) > 1
        seguimiento = continuaciones.Seguimiento(ledger.continuaciones(repo), trenes_antes, en_paralelo)
    activo = next((t for t in estado.trenes if not isinstance(t.fase, Terminal)), None)
    # Cancelar una preparación pendiente puede consultar Git. Si se ordenó
    # pausar la promoción, fijar primero el vencimiento y el consumo de la orden.
    pausar_promocion = (decision is not None and decision.decision == "pausar" and
                        activo is not None and isinstance(activo.fase, Promoviendo))
    if activo and ("importar", activo.id) in hechos.filas:
        vacia = Observacion(ahora, "", ())
        antigua = barrera_historica(ledger, repo, activo, vacia)
        heredadas = dict(activo.fase.caducidades)
        if antigua:
            heredadas.update(antigua.main.caducidades)
        hechos.registrar(estado, activo, antigua or vacia, historico=heredadas,
                         final=bool(antigua and antigua.main.ci))
    previo.recuperar_envios(repo, hechos.filas, ahora)
    promocion = efecto_promover(activo.id, activo.fase.intentos) if promocion_abierta(activo) else None
    guardados = ()
    aplazada = False

    def salida(actual, efectos=()):
        resultado = {"modo": "activo", "estado": datos(actual),
                     "efectos": datos(guardados + tuple(efectos)), "outbox": resumen_outbox(ledger, repo)}
        if lecturas.actual:
            ledger.renovar_tick(actual, ahora)
            resultado["recuperacion_main"] = lecturas.actual
        return resultado

    def aplazar(origen, causa, identidad):
        nonlocal aplazada
        aplazada = True
        lecturas.fallar(LecturaMain(origen, causa, identidad), activo)

    def confirmar_promocion(llave):
        lecturas.acreditar("referencia", llave)
        lecturas.acreditar("promocion", llave)

    def releer(lectura, llave, origen="referencia"):
        """Con recuperar_main, una lectura incierta aplaza el tick con reserva."""
        if not isinstance(lectura, Incierto):
            confirmar_promocion(llave)
            return False
        if recuperar:
            aplazar(origen, lectura.motivo, llave)
            return True
        return False

    espera_main = lecturas.actual
    # Apagada la opción, como main: ni la marca incoherente ni un ACK
    # discordante aplazan el tick; Lecturas no escribe sin la opción.
    marca = previo.envios.get(activo.id) if promocion and recuperar else None
    if marca and marca["intento"] == activo.fase.intentos and not previo.coherente(estado, activo):
        if not espera_main or espera_main["causa"] != "identidad-discordante":
            aplazar("promocion", "identidad-discordante", promocion.clave)
        return salida(estado)
    for fila in ledger.outbox(repo) if recuperar else ():
        if fila["estado"] == "resultado":
            try:
                efecto = desde_datos(json.loads(fila["payload"]))
                if not activo or efecto.datos[0] != activo.id:
                    continue
                if efecto.clave != fila["clave"] or set(json.loads(fila["resultado"])) - {
                        "observacion", "error", "deteccion", "ejecucion_diagnostico"}:
                    raise ValueError("efecto discordante")
                ack(efecto, fila, activo)
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                aplazar("resultado", "identidad-discordante", fila["clave"])
                return salida(estado)
    if espera_main:
        estado = actualizar_plazos(ledger, estado, ahora, decision)
        necesidades = vigencia.necesidades(espera_main)
        if any(n["origen"] == "operador" and not n.get("tren") for n in necesidades):
            anterior = ledger.estado_operativo_hasta(repo, espera_main["desde"])
            duenos = [t.id for t in anterior.trenes if not isinstance(t.fase, Terminal)]
            if len(duenos) == 1:
                lecturas.guardar(vigencia.proyectar(espera_main, [
                    dict(n, tren=duenos[0]) if n["origen"] == "operador" and not n.get("tren") else n
                    for n in necesidades], ahora))
        for n in necesidades:
            if n["causa"] == "identidad-discordante" and (
                    n["origen"] == "resultado" or promocion and n["identidad"] == promocion.clave):
                lecturas.acreditar(n["origen"], n["identidad"])
        armados = [n["identidad"] for n in vigencia.necesidades(lecturas.actual)
                   if n["origen"] == "armado"]
        aperturas = {r["solicitud"]["id"]: r.get("apertura", 0)
                     for r in previo.pendientes(repo)}
        lecturas.confirmar(estado=estado, cerradas=set(ledger.armados_resueltos(estado, armados)),
                           aperturas=aperturas)
        espera_main = lecturas.actual
        previo.limpiar(estado, diferir=True)
    control = decision and decision.decision in ("pausar", "levantar", "abrir-hueco", "cerrar-hueco")
    juicio_manual = (decision and estado.pausa and estado.pausa.motivo == "manual"
                     and juicio_de_retencion(estado, decision))
    aborto_local = (decision and decision.decision == "abortar" and activo and
                    decision.tren == activo.id and isinstance(activo.fase, Congelado))
    pausa_aplicada = control_temprano = False

    def aplicar_control():
        # Las órdenes locales no consumen cuota ni abren el paso al ejecutor.
        nonlocal estado, guardados
        local = Observacion(ahora, "", (), decision=decision, pausa_id=ledger.pausa_id(repo, estado))
        frontera("decision-observada", None)
        nuevo, efectos = paso(estado, local)
        frontera("decision-reducida", None)
        instante = reloj() if reloj is not None else ahora
        aplicada = efectos[0].datos[1] == "aplicada"
        pausar = decision.decision == "pausar" and aplicada
        if pausar:
            nuevo = replace(nuevo, pausa=replace(nuevo.pausa, hasta=decision.vencimiento(instante)))
        if aplicada and decision.decision == "abrir-hueco":
            nuevo = replace(nuevo, hueco=replace(nuevo.hueco, hasta=decision.vencimiento(instante)))
        continuacion = None
        if seguimiento is not None:
            # Un juicio que cierra el lote de la fila en curso cierra su intento en este COMMIT.
            nuevo, continuacion = seguimiento.paso(nuevo, local)
        ledger.guardar_paso(nuevo, efectos, instante, cancelar_preparacion=pausar, lecturas=lecturas,
                            continuacion=continuacion)
        if seguimiento is not None:
            seguimiento.guardado(nuevo, continuacion)
        frontera("paso-guardado", None)
        estado = actualizar_plazos(ledger, nuevo, instante)
        guardados = efectos
        if pausar:
            actualizar_reserva_boat(ledger, config, adaptador, activo, nuevo, local,
                                    solo_liberar=bool(espera_main))
        if recuperar and espera_main and espera_main["retenida"] and decision.decision == "levantar" and aplicada:
            ledger.reabrir_lectura(repo, ahora)
            lecturas.actual = ledger.recuperacion_main(repo)
        return pausar

    if (recuperar and control) or (espera_main and (control or juicio_manual or aborto_local)):
        pausa_aplicada = aplicar_control()
        control_temprano = True
        decision = None
        if espera_main:
            return salida(estado)
    if espera_main and estado.pausa and estado.pausa.motivo == "manual":
        actualizar_reserva_boat(ledger, config, adaptador, activo, estado,
                                Observacion(ahora, "", ()), solo_liberar=True)
        return salida(estado)
    if espera_main and (not recuperar or espera_main["retenida"] or ahora < espera_main["proxima"]):
        return salida(estado)
    if espera_main:
        lecturas.reservar()
        snapshots.al_disponer_main = lambda *ids: lecturas.acreditar("operador", *ids)

        def confirmar_limpieza(ident, apertura):
            lecturas.acreditar("limpieza", ident, apertura=apertura)
            frontera("limpieza-acreditada", None)
        previo.al_reconciliar = confirmar_limpieza
    if recuperar and activo and certificado_de(activo.fase):
        cert = certificado_de(activo.fase)
        por_recibo = {e.entrega.recibo: e.entrega.head for e in estado.entradas}
        if all(r in por_recibo for r in activo.recibos):
            previo.candidato = cert.B, cert.C, cert.arbol, tuple(por_recibo[r] for r in activo.recibos)
            previo.rama_candidato = recibo_ci(activo).partition(":tren/")[2] or activo.id
            previo.transporte_restante = PRESUPUESTO_TRANSPORTE_S

    admision_liquidada = []

    def observar(foto, tren, consulta, *, final=False):
        try:
            return consulta(foto, ahora)
        except Exception as exc:
            vistas = tuple(getattr(observador, "parciales", {}).values())
            parcial = Observacion(ahora, "", vistas)
            if isinstance(exc, LimiteGitHub) and recuperar and consulta is admision:
                # La cuota queda durable antes que los hechos que la acompañan,
                # después de liquidar la lectura de admisión que la gastó.
                lecturas.admision(observador, getattr(observador, "base_observada", None))
                admision_liquidada.append(True)
                lecturas.cuota(exc)
            if isinstance(exc, LimiteGitHub) and exc.solicitud and tren:
                parcial = replace(parcial, tren_id=tren.id, ci_recibo=exc.solicitud,
                                  ci_candidato="rojo", ci_rojos=exc.rojos)
            if vistas or parcial.tren_id or promocion_abierta(tren):
                hechos.registrar(foto, tren, parcial, orden=decision, final=final, cancelar=True)
            raise

    refrescar = getattr(observador, "refrescar", observador.observar)

    def admision(foto, momento):
        if previo.descargas_base and getattr(observador, "almacen", None) is git:
            return observador.observar(foto, momento, descargas_base=previo.descargas_base)
        return observador.observar(foto, momento)

    if not pausar_promocion:
        # Una preparación retirada o cancelada no depende de la API de admisión.
        previo.limpiar(estado)
    try:
        observacion = exigir_custodia(estado, observar(estado, activo, admision))
    except LimiteGitHub:
        if recuperar and not admision_liquidada:
            lecturas.admision(observador, getattr(observador, "base_observada", None))
        raise
    except FalloMain as exc:
        if not recuperar:
            raise
        aplazar("api", str(exc), clave(repo, "api", activo.id if activo else ""))
        return salida(estado)
    lecturas.admision(observador, observacion.base)
    if getattr(observador, "almacen", None) is git:
        previo.descargas_base = dict(getattr(observador, "descargas_base", {}))
        if previo.candidato:
            previo.transporte_restante = 0 if observador.caido else (
                PRESUPUESTO_TRANSPORTE_S - observador.transporte_s)
    sin_permiso = promocion_abierta(activo) and not lote_admitido(estado, activo, observacion)
    hechos.registrar(estado, activo, observacion, orden=decision, cancelar=sin_permiso)
    # Un intento heredado se importa aquí: drenar no debe verlo sin su marca.
    previo.recuperar_envios(repo, hechos.filas, ahora)
    observacion = hechos.aplicar(estado, activo, observacion)
    if activo and ("reloj", activo.id) in hechos.filas:
        reloj_ci = hechos.filas["reloj", activo.id]
        if reloj_ci["solicitud"] != recibo_ci(activo):
            raise ValueError("reloj ajeno")
        estado = cambiar_plazo_ci_promocion(estado, activo, *reloj_ci["plazos"])
        ledger.guardar_paso(estado, (), ahora)
    estado = actualizar_plazos(ledger, estado, ahora, decision)
    activo = next((t for t in estado.trenes if not isinstance(t.fase, Terminal)), None)
    if not pausar_promocion:
        previo.limpiar(estado)
    sin_cobertura = (activo is not None and not isinstance(activo.fase, Promoviendo)
                     and sin_acreditacion(activo, observacion))
    if sin_cobertura and isinstance(activo.fase, EsperandoCI):
        # Un proceso pudo publicar la rama antes de perder el ACK. Sólo
        # consultar la referencia, nunca repetir la escritura sin admisión.
        for fila in ledger.outbox(repo):
            efecto = desde_datos(json.loads(fila["payload"]))
            if efecto.tipo != "solicitar-ci" or efecto.datos != (activo.id,):
                continue
            if fila["estado"] in ("ejecutando", "fallido"):
                ref = "refs/heads/tren/" + rama_ci(activo)
                try:
                    actual = git.leer_ref(ref)
                except (FalloGit, OSError, subprocess.SubprocessError):
                    observacion = replace(observacion, lectura_incierta=True)
                    continue
                esperado = activo.fase.candidato.C
                if actual and actual != esperado:
                    ocupada = replace(observacion, tren_id=activo.id,
                                      rama_ocupada=RamaOcupada(ref, esperado, actual))
                    ledger.registrar_efecto(repo, efecto, ahora, {
                        "observacion": resultado_observacion(efecto, ocupada)}, True)
    consulta = getattr(adaptador, "suite_con_coordinador", None)
    try:
        suite_iniciada = activo is not None and ledger.efecto_iniciado(
            repo, clave("suite", activo.id),
            None if consulta is None else (lambda: consulta(activo.id)))
    except (OSError, subprocess.SubprocessError):
        if not plazo_progreso_vencido(estado, activo, observacion):
            raise
        suite_iniciada = False
        # Con el coordinador ilegible tampoco se puede acreditar que la suite
        # aún no empezó para rearmar sobre otra base.
        observacion = replace(observacion, lectura_incierta=True, suite_iniciada=True)
    if suite_iniciada:
        observacion = replace(observacion, suite_iniciada=True,
                              suite_de_ci_vigente=suite_de_ci_vigente(activo))
    if not estado.pausa and any(isinstance(t.fase, Diagnosticando) for t in estado.trenes):
        observacion = replace(
            observacion, absoluciones_recientes=ledger.absoluciones_recientes(repo, ahora),
            firma_distingue_fallo=getattr(adaptador, "firma_distingue_fallo", False) is True,
            repeticiones_en_paralelo=getattr(adaptador, "repeticiones_paralelas", 1) > 1)
    if not pausar_promocion:
        previo.limpiar(estado, observacion)

    def guardar_paso(nuevo, efectos, consumido=None, fallo=None, *, instante=ahora, expediente=None,
                     reconciliacion=None, accion=None, previo=None):
        """Devuelve el estado guardado: con la opción, una fila cerrada suelta la custodia de su cadena."""
        continuacion = apertura = None
        eventos = ()
        if seguimiento is not None:
            fila = seguimiento.fila
            propio = expediente is not None and fila is not None and fila.intentos[-1].tren == expediente.tren.id
            nuevo, continuacion = seguimiento.paso(nuevo, observacion, previo)
            if expediente is not None and not propio:
                apertura = (expediente, en_paralelo)
            if accion is not None:
                if continuacion is not None or apertura is not None:
                    raise ValueError("dos escrituras de continuación en un paso")
                continuacion, apertura, eventos = accion.continuacion, accion.apertura, accion.eventos
        cerrados = {t.id for t in nuevo.trenes if isinstance(t.fase, Terminal)
                    and t.fase.resultado not in RESULTADOS_CUSTODIA}
        terminales = [t for t in trenes_antes if t.id in cerrados and
                      not isinstance(t.fase, Terminal)]
        # Captura las corridas sin leer sólo de los trenes que este paso cierra.
        confirmadas = tuple(corridas_sin_leer({t.id for t in terminales}, consumido))
        cancelar = getattr(adaptador, "cancelar_corridas", None)
        prelanzadas = cancelar(terminales, confirmadas) if terminales and cancelar is not None else ()
        relegados = {t.id for t in nuevo.trenes if t.fase == Terminal("RELEGADO")}
        liberar = tuple((t.id, time.time()) for t in terminales if t.id in relegados or certificado_de(t.fase))
        if expediente:
            instante = expediente.inconcluso
        ledger.guardar_paso(nuevo, efectos, instante, consumido, fallo_operador=fallo,
                            expediente=expediente, cierres_sin_relevo=liberar, reloj=reloj,
                            lecturas=lecturas, reconciliacion=reconciliacion,
                            prelanzadas=prelanzadas,
                            suites_sin_leer=(aviso for _, aviso in confirmadas),
                            continuacion=continuacion, apertura=apertura, eventos=eventos)
        if seguimiento is not None:
            seguimiento.guardado(nuevo, continuacion)
        return nuevo

    def corridas_sin_leer(cerrados, consumido):
        consultar = getattr(adaptador, "corridas_sin_leer", None)
        if consultar is None or not cerrados:
            return
        vistos = set()
        for fila in ledger.outbox(repo):
            if fila["estado"] == "pendiente" or fila["clave"] == consumido:
                continue
            efecto = desde_datos(json.loads(fila["payload"]))
            if efecto.tipo in EFECTOS_SUITE and efecto.datos[0] in cerrados:
                for registro, aviso in consultar(efecto):
                    if registro not in vistos:
                        vistos.add(registro)
                        yield registro, aviso

    ci_antes_del_cas = None
    cierre_recuperado = None

    def resolver_barrera(estado, tren, final, caducidades):
        cert = tren.fase.certificado
        heads = tuple(e.entrega.head for e in estado.entradas if e.entrega.recibo in tren.recibos)
        lectura = previo.reconciliar(cert.B, cert.C, cert.arbol, heads)
        if not isinstance(lectura, Incierto):
            confirmar_promocion(efecto_promover(tren.id, tren.fase.intentos).clave)
        nuevo, avisos = cerrar_barrera(estado, tren, final, lectura, caducidades)
        intentados.add(efecto_promover(tren.id, tren.fase.intentos).clave)
        if isinstance(lectura, Incierto) and caducidades and final.custodia:
            nuevo = actualizar_tren(nuevo, replace(tren, fase=replace(
                tren.fase, caducidades=tuple(caducidades.items()))))
        nuevo, avisos = hechos.resolver_al_cerrar(nuevo, avisos)
        nuevo = guardar_paso(nuevo, avisos)
        return nuevo, avisos

    def marcar_infraestructura(estado, tren):
        # Un fallo de IO de un efecto del lote no es evidencia contra sus PRs.
        if tren.infraestructura_en_fase or not isinstance(tren.fase, FASES_CON_PLAZO_DE_PROGRESO):
            return estado
        estado = actualizar_tren(estado, replace(tren, infraestructura_en_fase=True))
        ledger.guardar_paso(estado, (), ahora)
        return estado

    def drenar(estado, observacion, recuperacion=False):
        nonlocal ci_antes_del_cas, cierre_recuperado
        completados = set()
        por_id = {t.id: t for t in estado.trenes}
        fallo_operador = None
        for fila, efecto, espera in outbox_en_orden(ledger, repo, estado, completados):
            # Se comprueba antes de iniciar: esperar no es intento ni fallo.
            # Recuperación también respeta predecesores pendientes/fallidos.
            if espera is not None:
                continue
            if fila["estado"] == "resultado" or fila["clave"] in intentados:
                continue
            if efecto.tipo == "promover" and (bloqueo_final or (decision and (
                    caducidades or hechos.rechazos() or rojo))):
                continue
            # Los fallos de suite pueden tener una salida durable del lanzador.
            # Incorporarla antes del paso permite recuperar instalaciones viejas.
            # Con el reloj abierto, la lectura final decide este tick antes de
            # que un verde preliminar pueda borrar el pendiente del CAS.
            verificar_ci = (activo and isinstance(activo.fase, Promoviendo)
                            and activo.fase.certificado.ci_pendiente_desde is not None
                            and efecto.tipo == "promover" and lectura_ci(activo, observacion) == "verde")
            if recuperacion and fila["estado"] != "ejecutando" and not (
                    fila["estado"] == "fallido" and (efecto.tipo in EFECTOS_SUITE or verificar_ci)):
                continue
            if efecto.tipo not in EJECUTABLES:
                continue
            feedback = efecto.tipo in FEEDBACK
            tren = por_id.get(efecto.datos[0]) if efecto.datos else None
            # Una B que main dejó atrás no se arma, publica ni lanza: el paso la rearma.
            if not feedback and (estado.pausa or not vigencia.vigente(efecto, tren, observacion, recuperar)):
                continue
            if not feedback and sin_cobertura:
                continue
            if not feedback and plazo_progreso_vencido(estado, tren, observacion):
                continue
            ci_ilegible = not feedback and lectura_ci(tren, observacion) == "ilegible"
            solo_recibos = ci_ilegible and efecto.tipo == "iniciar-suite" and fila["estado"] == "ejecutando"
            # promover reconcilia y cancela su preparación sin empujar con CI ilegible.
            if ci_ilegible and efecto.tipo == "iniciar-suite" and not solo_recibos:
                continue
            # La obligación es durable y de todo el repo. No gastar un intento
            # ni reabrir verificar mientras otra operación exige cancelación.
            if efecto.tipo == "promover" and (recuperar and (
                    not isinstance(tren.fase, Promoviendo) or
                    efecto != efecto_promover(tren.id, tren.fase.intentos)) or previo.bloqueado(repo) or
                    previo.retenido(tren.fase.certificado.B, tren.fase.certificado.C)):
                continue
            # Una espera de main de otra generación del armado no lo autoriza.
            if (recuperar and efecto.tipo == "armar-candidato" and
                    (not isinstance(tren.fase, Congelado) or
                     not ledger.armado_valido(repo, tren.id, efecto.clave))):
                continue
            if efecto.tipo == "solicitar-ci" or (observacion.custodia and efecto.tipo == "armar-candidato"):
                # La clave puede preceder una muerte/cambio de evidencia. La
                # emisión pasada no autoriza publicar con admisión hoy retenida.
                vistas = {v.recibo or str(v.pr): v for v in observacion.prs}
                if any(not isinstance(admision_entrada(e, vistas, observacion), Admitido)
                       for e in estado.entradas if e.entrega.recibo in tren.recibos):
                    continue
            # Una fila emitida con otro verde no autoriza lanzar: iniciarla
            # adelantaría el efecto-iniciado que fecha el arranque de la suite.
            if (efecto.tipo == "iniciar-suite" and fila["estado"] == "pendiente" and
                    isinstance(tren.fase, EsperandoCI) and
                    not suite_autorizada(estado, tren, observacion)):
                continue
            intentados.add(efecto.clave)
            if fila["estado"] != "ejecutando" or efecto.tipo not in EFECTOS_SUITE:
                ledger.iniciar_efecto(repo, efecto, ahora, limpiar_resultado=(
                    fila["estado"] == "fallido" and efecto.tipo in EFECTOS_SUITE))
            base_leida = False
            frontera("antes-ejecutar", efecto)
            try:
                if feedback:
                    resultado = escritor.ejecutar_feedback(efecto, estado, frontera)
                    completo = True
                else:
                    def registrar(fresca, cancelar=True):
                        hechos.registrar(estado, tren, fresca, final=True, cancelar=cancelar)

                    ejecucion = ejecutar(efecto, estado, observacion, git, adaptador, previo,
                                         registrar=registrar,
                                         leer_ci=getattr(observador, "ci_candidato", None),
                                         refrescar=(lambda: observar(estado, tren, refrescar, final=True))
                                         if observacion.custodia else None,
                                         solo_recibos=solo_recibos)
                    if ejecucion.aviso is not None:
                        ledger.evento(repo, "prelanzamiento-fallido", ahora, ejecucion.aviso)
                    if ejecucion.en_curso or (solo_recibos and not ejecucion.completo):
                        frontera("efecto-ejecutado", efecto)
                        continue
                    espera = ejecucion.observacion.main
                    if efecto.tipo == "promover" and recuperar:
                        envio = previo.envios.get(tren.id) or {}
                        posible = (envio.get("intento") == tren.fase.intentos and
                                   envio.get("estado") in ("posible", "incierto", "local-finalizado"))
                        if isinstance(espera, Incierto) or (posible and isinstance(espera, EnBase)):
                            aplazar("promocion" if posible else "referencia",
                                    getattr(espera, "motivo", "push-incierto"), efecto.clave)
                        else:
                            confirmar_promocion(efecto.clave)
                    if isinstance(espera, (EsperaPrevia, BloqueoPrevia)) and espera.ci is not None:
                        ci_antes_del_cas = replace(observacion, tren_id=tren.id,
                            ci_recibo=recibo_ci(tren), ci_candidato=espera.ci.estado, ci_rojos=espera.ci.rojos)
                        if espera.ci.estado in ("verde", "pendiente", "ilegible", "infraestructura"):
                            previo_al_verde = estado
                            if espera.ci.estado != "verde" and activo and activo.id == tren.id and decision is None:
                                # La observación verde que acaba de autorizar el
                                # intento es provisional hasta esta segunda lectura.
                                cert_anterior = certificado_de(activo.fase)
                                if cert_anterior and cert_anterior.ci_pendiente_desde is not None:
                                    tren = replace(tren, fase=replace(tren.fase, certificado=cert_anterior))
                                    previo_al_verde = actualizar_tren(estado, tren)
                            actualizado, _, _ = avanzar_ci_promocion(previo_al_verde, tren, ci_antes_del_cas)
                            if actualizado != estado:
                                ledger.guardar_paso(actualizado, (), ahora)
                                estado = actualizado
                    ci_numerado = isinstance(tren.fase, EsperandoCI) and tren.fase.solicitud > 0
                    resultado = {"observacion": resultado_observacion(
                        efecto, ejecucion.observacion, conserva_ci=not ci_numerado)}
                    if isinstance(espera, EsperaPrevia) and (espera.ci is not None or espera.caducidades):
                        # El reloj ya se guardó, también durante recuperación.
                        resultado["observacion"]["ci_recibo"] = recibo_ci(tren)
                    completo = ejecucion.completo
                    if politica and completo and efecto.tipo in ("iniciar-suite", "reanudar-suite"):
                        saldo = (None if seguimiento is None else continuaciones.saldo_deteccion(
                            ledger, repo, estado, tren, seguimiento, config))
                        marca = deteccion(ejecucion.observacion, reloj() if reloj else ahora, config,
                                          estado.costo_suite_sana_s, saldo=saldo)
                        if marca:
                            marca["ejecucion"] = ejecucion_diagnostico(config, adaptador)
                            resultado["deteccion"] = marca
                            resultado["observacion"]["presupuesto_rojo"] = marca["presupuesto_s"]
                            resultado["observacion"]["origen_sha256"] = marca["sha256"]
                    if (completo and efecto.tipo == "repetir" and isinstance(tren.fase, Diagnosticando)
                            and tren.fase.origen_sha256):
                        resultado["ejecucion_diagnostico"] = ejecucion_diagnostico(config, adaptador)
                    if not completo:
                        resultado["error"] = "ejecucion-incompleta"
                frontera("efecto-ejecutado", efecto)
            except LecturaMain as fallo:
                # La limpieza tras una cuota no oculta el reinicio de esa cuota.
                if isinstance(fallo.__context__, LimiteGitHub):
                    raise fallo.__context__ from fallo
                if not feedback and isinstance(tren.fase, FASES_CON_PLAZO_DE_PROGRESO):
                    lecturas.fase_operador = (tren.id, tren.fase)
                raise
            except EfectoFallido as exc:
                base_leida = getattr(exc.resultado, "base_leida", False)
                resultado, completo = {"error": datos(exc.resultado)}, False
                estado = marcar_infraestructura(estado, tren)
            except FalloSnapshot as exc:
                detalle = str(exc)
                if estado.pausa is None:
                    estado = replace(estado, pausa=Pausa(
                        "infraestructura", detalle="checkout-operador:" + detalle))
                # Se registra junto con la pausa al guardar el paso.
                fallo_operador = efecto, detalle
                continue
            except (FalloGit, OSError, ValueError, KeyError, TypeError,
                    StopIteration, subprocess.SubprocessError) as exc:
                # Nada de argv, stderr, tokens ni rutas privadas en los errores.
                resultado, completo = {"error": {"clase": type(exc).__name__}}, False
                if not feedback and isinstance(exc, (FalloGit, OSError, subprocess.SubprocessError)):
                    estado = marcar_infraestructura(estado, tren)
            frontera("antes-registrar", efecto)
            ledger.registrar_efecto(repo, efecto, ahora, resultado, completo,
                                    sin_consumo=feedback, lecturas=lecturas, base_leida=base_leida)
            if feedback and completo:
                completados.add(efecto.clave)
            frontera("resultado-guardado", efecto)
            if efecto.tipo == "promover" and not completo and (observacion.custodia or recuperacion):
                final = hechos.aplicar(estado, tren, observacion)
                negativas = hechos.rechazos(tren.id)
                if negativas or lectura_ci(tren, final) == "rojo":
                    estado, avisos = resolver_barrera(estado, tren, final, negativas)
                    if recuperacion:
                        cierre_recuperado = avisos
        return estado, fallo_operador

    def recoger_al_vencer(estado, tren, obs):
        # La identidad del trabajo vigente sale del snapshot. La fila puede
        # faltar si se prelanzó al publicar CI, o seguir pendiente tras una caída.
        fase = tren.fase
        filas = ledger.outbox(repo)
        # Un conflicto ya observado tiene su salida propia aunque el ACK
        # se consuma tarde. Recuperar el resultado nunca repite el armado o push.
        for guardada in filas:
            if guardada["estado"] != "resultado":
                continue
            recibido = desde_datos(json.loads(guardada["payload"]))
            if recibido.datos[0] != tren.id:
                continue
            recibida = ack(recibido, guardada, tren)
            conflicto = isinstance(fase, Congelado) and recibida.get("conflicto_cadena")
            ocupada = isinstance(fase, (Armado, EsperandoCI)) and recibida.get("rama_ocupada")
            if recibida.get("tren_id") == tren.id and (conflicto or ocupada):
                observada = replace(obs, **{k: desde_datos(v) for k, v in recibida.items()})
                return observada, guardada["clave"]
        if isinstance(fase, EsperandoCI):
            # La suite acredita el producto, no puede revocar el rojo vigente
            # con el verde de arranque ni obtener un ACK al cerrar por CI.
            if lectura_ci(tren, obs) == "rojo":
                return obs, None
            efecto = Efecto(clave("suite", tren.id), "iniciar-suite", (tren.id,))
        elif isinstance(fase, Corriendo) and fase.esperar_hasta is None:
            efecto = efecto_reanudar_suite(tren, fase)
        elif isinstance(fase, Diagnosticando) and fase.pendiente and fase.esperar_hasta is None:
            efecto = efecto_diagnostico(tren, fase)
        else:
            return obs, None

        fila = next((f for f in filas if f["clave"] == efecto.clave), None)
        if fila and fila["estado"] == "resultado":
            recibida = ack(efecto, fila, tren)
        else:
            if efecto.tipo == "armar-subconjunto":
                return obs, None
            try:
                lectura = ejecutar(efecto, estado, obs, git, adaptador, solo_recibos=True)
            except (EfectoFallido, FalloSnapshot, ValueError, KeyError, TypeError, StopIteration):
                return replace(obs, tren_id=tren.id, recibo_invalido=True), None
            if not lectura.completo:
                return obs, None
            # Una prelanzada nunca acreditó el CI. Conserva la lectura fresca.
            ci_acreditado = (isinstance(fase, EsperandoCI) and not fase.solicitud
                             and obs.suite_de_ci_vigente)
            recibida = resultado_observacion(efecto, lectura.observacion, conserva_ci=ci_acreditado)
            if fila:
                ledger.registrar_efecto(repo, efecto, ahora, {"observacion": recibida}, True)
        if isinstance(fase, EsperandoCI) and fase.solicitud:
            recibida.pop("ci_candidato", None)
            recibida.pop("ci_recibo", None)
        observada = replace(obs, **{k: desde_datos(v) for k, v in recibida.items()})
        return observada, efecto.clave if fila else None

    def reintentar_prelanzamiento(nuevo):
        aplazado = getattr(adaptador, "prelanzamiento_aplazado", None)
        if nuevo.pausa or sin_cobertura or aplazado is None:
            return
        for tren in nuevo.trenes:
            if (not isinstance(tren.fase, EsperandoCI)
                    or recuperar and base_vieja(tren.fase, observacion)
                    or plazo_progreso_vencido(nuevo, tren, observacion) or not aplazado(tren.id)):
                continue
            # Si falta publicar CI, el efecto hará el prelanzamiento tras publicar.
            if any(efecto.tipo == "solicitar-ci" and efecto.datos == (tren.id,) and
                   fila["estado"] != "resultado"
                   for fila, efecto, _ in outbox_en_orden(ledger, repo, nuevo, set())):
                continue
            vistas = {v.recibo or str(v.pr): v for v in observacion.prs}
            if any(not isinstance(admision_entrada(e, vistas, observacion), Admitido)
                   for e in nuevo.entradas if e.entrega.recibo in tren.recibos):
                continue
            aviso = prelanzar_ci(adaptador, tren, observacion)
            if aviso is not None:
                ledger.evento(repo, "prelanzamiento-fallido", ahora, aviso)

    def terminar(nuevo, efectos):
        # La reserva pasa al lote vivo antes de que su prelanzamiento aplazado pida VMs.
        if not pausa_aplicada:
            actualizar_reserva_boat(ledger, config, adaptador, activo, nuevo, observacion)
        reintentar_prelanzamiento(nuevo)
        drenado, fallo = drenar(nuevo, observacion)
        if fallo is not None:
            ledger.guardar_paso(drenado, (), ahora, fallo_operador=fallo)
            frontera("paso-guardado", None)
            activo_confirmado = next((t for t in nuevo.trenes if not isinstance(t.fase, Terminal)), None)
            actualizar_reserva_boat(ledger, config, adaptador, activo_confirmado, drenado, observacion)
        snapshots.limpiar(drenado, previo.pendientes(repo), ahora)
        return salida(drenado, efectos)

    # Un juicio ocupa el paso. Retener lo observado sin confirmar todavía
    # caducidades que pudo causar nuestro propio envío.
    caducidades = hechos.rechazos(activo.id) if promocion_abierta(activo) else {}
    rojo = activo and hechos.filas.get(("rojo", activo.id))
    envio = previo.envios.get(activo.id) if caducidades else None
    # Si llegó también un rojo, conservarlo para el juicio. Recuperar el
    # resultado de este intento terminado sólo vuelve a consultar Git.
    negativa_head = (envio and envio["estado"] == "rechazado"
                     and envio["clave"] == efecto_promover(activo.id, activo.fase.intentos).clave
                     and envio["intento"] == activo.fase.intentos
                     and (envio["B"], envio["C"]) == (activo.fase.certificado.B, activo.fase.certificado.C)
                     and Rechazado(Motivo.HEAD) in caducidades.values())
    bloqueo_final = bool(promocion_abierta(activo) and rojo and not negativa_head)
    if caducidades:
        observacion = replace(observacion, rechazos=observacion.rechazos + tuple(caducidades.items()))
        # La foto de una pausa sin custodia conserva fase y miembros intactos.
        # La proyección ya protege la negativa hasta poder conciliar.
        if observacion.custodia or not (estado.pausa or decision):
            activo = replace(activo, fase=replace(activo.fase, caducidades=tuple(caducidades.items())))
            estado = actualizar_tren(estado, activo)

    if control_temprano:
        if activo and isinstance(activo.fase, EsperandoCI) and base_vieja(activo.fase, observacion):
            estado = rearmar(estado, activo, temprano=True)
            estado = guardar_paso(estado, ())
        return terminar(estado, ())

    # Una muerte con el marcador durable puede haber producido IO sin ACK.
    # Recuperarlo antes del paso evita caducar PR cerrados por nuestro push.
    if decision is not None:
        # Antes de recuperar IO: una pausa manual ya registrada lo impide.
        # El juicio ocupa este paso entero; no mezcla un ACK de otra generación.
        observacion = replace(observacion, decision=decision,
                              pausa_id=ledger.pausa_id(repo, estado))
        frontera("decision-observada", None)
        recuperados = ()
        from juicios import error_decision, politica as politica_juicio
        tren = next((t for t in estado.trenes if t.id == decision.tren), None)
        operacion = politica_juicio(estado.pausa).get(decision.decision)
        # C1 (opción A): la pausa congela la promoción; cualquier juicio sobre
        # un tren en Promoviendo lee main antes y reconoce la llegada de C.
        completo = operacion in ("abortar", "promover") and promocion_abierta(tren)
        abierta = completo or recuperar and tren and isinstance(tren.fase, Promoviendo)
        if (operacion and abierta and
                not error_decision(estado, decision, observacion.pausa_id)):
            cert = tren.fase.certificado
            heads = tuple(e.entrega.head for e in estado.entradas
                          if e.entrega.recibo in tren.recibos)
            # Sólo lectura: un aborto no puede esconder un CAS sin ACK.
            lectura = previo.reconciliar(cert.B, cert.C, cert.arbol, heads)
            if completo and releer(lectura, efecto_promover(tren.id, tren.fase.intentos).clave):
                actualizar_reserva_boat(ledger, config, adaptador, activo, estado, observacion)
                return salida(estado)
            if completo and isinstance(lectura, Incierto):
                # Sigue pendiente. Nunca conceder un intento que compita con él.
                return terminar(estado, ())
            if completo and isinstance(lectura, EscritorExterno) or (completo and
                    isinstance(lectura, (EnBase, NoLlegado)) and (caducidades or rojo)):
                estado, recuperados = cerrar_barrera(replace(estado, pausa=None), tren,
                    observacion, lectura, caducidades)
            elif isinstance(lectura, Aterrizado) or (isinstance(lectura, NoLlegado)
                                                     and operacion == "promover"):
                estado, recuperados = aterrizaje(replace(estado, pausa=None), tren,
                    replace(observacion, main=lectura, tren_id=tren.id,
                            intento_promocion=tren.fase.intentos))
                # El juicio queda rechazado por pausa ya resuelta; el éxito y
                # su feedback se guardan atómicamente con ese rechazo.
        if activo and isinstance(activo.fase, Promoviendo):
            observacion = replace(observacion,
                                  rechazos_push=rechazos_push(ledger, repo, activo, recuperar))
        nuevo, efectos = paso(estado, observacion)
        aplicada = efectos[0].datos[1] == "aplicada"
        if (aplicada and rojo and decision.tren == activo.id
                and decision.decision in ("abortar", "reanudar", "expulsar")):
            siguiente = next(t for t in nuevo.trenes if t.id == activo.id)
            sustituye = (isinstance(siguiente.fase, EsperandoCI)
                         and recibo_ci(siguiente) != rojo["solicitud"])
            caducados = {e.entrega.recibo for e in estado.entradas
                         if e.entrega.recibo in activo.recibos and isinstance(e.admision, Rechazado)}
            caducados.update(set(activo.recibos).intersection(observacion.rechazados))
            if (decision.decision == "expulsar" or
                    (decision.decision == "abortar" and estado.pausa and
                     estado.pausa.motivo == "rama-tren-ocupada" and caducados)):
                # U16 decide con las marcas anteriores al juicio. Aplicar sólo
                # su consecuencia en la fila, sin sustituir el cierre ni el aviso.
                por_recibo = {e.entrega.recibo: replace(e, rearme_ci=None, ci_ref_nueva=False)
                              for e in nuevo.entradas if e.entrega.recibo in caducados}
                vivos = {e.entrega.recibo for e in nuevo.entradas
                         if e.entrega.recibo in activo.recibos and e.terminal is None} - caducados
                if vivos:
                    fila, _ = cerrar_por_ci_rojo(estado, activo,
                        rojo["B"], rojo["C"], tuple(rojo["nombres"]))
                    por_recibo.update((e.entrega.recibo, replace(e, ci_ref_nueva=True))
                                      for e in fila.entradas if e.entrega.recibo in vivos)
                nuevo = replace(nuevo, entradas=tuple(
                    por_recibo.get(e.entrega.recibo, e) for e in nuevo.entradas))
            elif (sustituye and rojo["orden"] != decision.id or
                  isinstance(siguiente.fase, Terminal) and not recuperados):
                nuevo, recuperados = cerrar_por_ci_rojo(replace(estado, pausa=None), activo,
                    rojo["B"], rojo["C"], tuple(rojo["nombres"]))
                efectos = (replace(efectos[0], datos=(decision.id, "rechazada", "ci-rojo-vigente")),)
                aplicada = False
        efectos = recuperados + efectos
        if recuperados or (activo and any(t.id == activo.id and isinstance(t.fase, Terminal)
                                         for t in nuevo.trenes)):
            nuevo, efectos = hechos.resolver_al_cerrar(nuevo, efectos)
        frontera("decision-reducida", None)
        if not pausar_promocion:
            nuevo = limpiar(nuevo)
        aplicacion = reloj() if reloj is not None else ahora
        if aplicada and decision.decision == "pausar":
            nuevo = replace(nuevo, pausa=replace(nuevo.pausa, hasta=decision.vencimiento(aplicacion)))
        if aplicada and decision.decision == "abrir-hueco":
            nuevo = replace(nuevo, hueco=replace(nuevo.hueco, hasta=decision.vencimiento(aplicacion)))
        nuevo = guardar_paso(nuevo, efectos, instante=aplicacion)
        frontera("paso-guardado", None)
        if pausar_promocion:
            previo.limpiar(nuevo, observacion)
        return terminar(actualizar_plazos(ledger, nuevo, aplicacion), efectos)
    if bloqueo_final and not estado.pausa:
        nuevo, avisos = resolver_barrera(estado, activo, observacion, caducidades)
        return terminar(nuevo, avisos)
    if activo and not estado.pausa and not sin_cobertura and isinstance(activo.fase, Diagnosticando):
        fase = activo.fase
        if fase.origen_sha256 and not integro(fase.suite, fase.origen_sha256):
            retenido = replace(estado, pausa=Pausa("necesita-juicio", detalle="origen-distinto"))
            retenido = guardar_paso(retenido, ())
            return terminar(retenido, ())
    if activo and not estado.pausa and not sin_cobertura and plazo_progreso_vencido(estado, activo, observacion):
        tren = activo
        antes_de_leer = estado
        consumido = None
        while True:
            try:
                llegada, fila = recoger_al_vencer(estado, tren, observacion)
            except (FalloGit, OSError, subprocess.SubprocessError):
                llegada, fila = replace(observacion, lectura_incierta=True), None
            if (not llegada.rama_ocupada and not llegada.conflicto_cadena and
                    (llegada.lectura_incierta or lectura_ci(tren, observacion) == "ilegible")):
                # Un resultado del outbox puede ser la única copia. Releer la
                # tanda entera antes de confirmar cualquier ACK del diagnóstico.
                if tren.fase_desde != ahora:
                    estado, consumido = antes_de_leer, None
                if not llegada.lectura_incierta:
                    llegada = replace(observacion, suite_de_ci_vigente=(
                        observacion.suite_de_ci_vigente and llegada.resultado_suite is None))
                break
            # Sólo la solicitud vigente puede tener fila. Las siguientes de
            # una tanda paralela se adelantaron sin crear efectos en el outbox.
            consumido = fila or consumido
            if not isinstance(tren.fase, Diagnosticando) or not (llegada.repeticion or llegada.candidato):
                break
            avance, _ = avanzar_suite(estado, tren, llegada, despachar=False)
            siguiente = next(t for t in avance.trenes if t.id == tren.id)
            if (avance.pausa or not isinstance(siguiente.fase, Diagnosticando)
                    or siguiente.fase == tren.fase or siguiente.fase.pendiente is None):
                break
            estado, tren = avance, siguiente
            if len(siguiente.fase.evidencias) > len(activo.fase.evidencias):
                tren = replace(siguiente, fase_desde=ahora)
                estado = actualizar_tren(estado, tren)
        nuevo, efectos = paso(estado, llegada)
        nuevo = limpiar(nuevo)
        nuevo = guardar_paso(nuevo, efectos, consumido, previo=(estado, llegada))
        frontera("paso-guardado", None)
        return terminar(nuevo, efectos)
    # La limpieza no crea pausas: sólo retiene el push, incluso al reanudar.
    clave_suite = clave("suite", activo.id) if activo is not None else None
    fallo_previo = observacion.suite_de_ci_vigente and any(
        f["clave"] == clave_suite and f["estado"] == "fallido" for f in ledger.outbox(repo))
    estado, fallo = drenar(estado, observacion, recuperacion=True)
    if aplazada:
        return salida(estado)
    if cierre_recuperado is not None:
        return terminar(estado, cierre_recuperado)
    if ci_antes_del_cas is not None:
        observacion = ci_antes_del_cas
    filas = ledger.outbox(repo)
    if fallo_previo and any(f["clave"] == clave_suite and f["estado"] == "fallido" for f in filas):
        # Tras reintentar la fila fallida, un recibo aún ilegible deja correr el plazo.
        observacion = replace(observacion, suite_de_ci_vigente=False)
    consumido = None
    reconciliacion = None
    if not estado.pausa:
        for fila in filas:
            if fila["estado"] == "resultado":
                recibida = json.loads(fila["resultado"])["observacion"]
                efecto = desde_datos(json.loads(fila["payload"]))
                if sin_cobertura and not (efecto.tipo == "solicitar-ci"
                        and efecto.datos == (activo.id,) and recibida.get("rama_ocupada")):
                    continue
                if efecto.tipo == "iniciar-suite":
                    tren = next((t for t in estado.trenes if t.id == efecto.datos[0]), None)
                    if tren is None:
                        continue
                    if rojo or lectura_ci(tren, observacion) == "ilegible":
                        observacion = replace(observacion, suite_de_ci_vigente=False)
                        continue
                    if isinstance(tren.fase, EsperandoCI) and tren.fase.solicitud:
                        # La suite terminó. Si falta verde, corre el plazo de CI.
                        observacion = replace(observacion, suite_de_ci_vigente=False)
                        if (observacion.tren_id != tren.id or observacion.ci_candidato != "verde" or
                                observacion.ci_recibo != recibo_ci(tren)):
                            continue
                        # Los recibos anteriores pueden incluir el CI del momento del arranque.
                        recibida.pop("ci_candidato", None)
                        recibida.pop("ci_recibo", None)
                if efecto.tipo == "promover":
                    tren = next(t for t in estado.trenes if t.id == efecto.datos[0])
                    if not isinstance(tren.fase, Promoviendo):
                        continue
                    cert = tren.fase.certificado
                    guardada = desde_datos(recibida.get("main"))
                    if (fila["clave"] != efecto.clave or
                            efecto != efecto_promover(tren.id, tren.fase.intentos) or
                            recibida.get("tren_id") != tren.id or
                            recibida.get("intento_promocion") != tren.fase.intentos or
                            guardada is None or (guardada.B, guardada.C) != (cert.B, cert.C)):
                        continue
                    heads = tuple(e.entrega.head for e in estado.entradas
                                  if e.entrega.recibo in tren.recibos)
                    # main es mutable: el ACK guardado no sustituye la lectura
                    # actual, aunque ningún efecto nuevo vaya a ejecutarse.
                    lectura = previo.reconciliar(cert.B, cert.C, cert.arbol, heads)
                    if releer(lectura, efecto.clave):
                        return salida(estado)
                    # Con el rechazo del propio intento y B comprobada, U15
                    # readmite antes del reintento. La negativa sigue en
                    # observacion.rechazos y obliga a pausar este mismo tren.
                    if isinstance(lectura, EnBase) and negativa_head and tren.id == activo.id:
                        estado = actualizar_tren(estado, replace(tren, fase=replace(
                            tren.fase, caducidades=())))
                    if punta_sin_verificar(lectura):
                        # Conservar también el resultado original (incluido
                        # un bloqueo del gancho) hasta poder decidir la llegada.
                        observacion = replace(observacion, main=lectura, tren_id=tren.id,
                                              intento_promocion=tren.fase.intentos)
                        continue
                    if isinstance(guardada, Aterrizado) and isinstance(lectura, EnBase):
                        lectura = EscritorExterno(cert.B, cert.C, cert.B)
                    bloqueo = isinstance(guardada, BloqueoPrevia) and not caducidades
                    if not bloqueo or not isinstance(lectura, (EnBase, Incierto)):
                        # El acuse es inmutable: el cambio posterior de main se
                        # guarda como prueba junto con el consumo.
                        if (isinstance(lectura, (Aterrizado, EscritorExterno))
                                and recibida["main"] != datos(lectura)):
                            reconciliacion = {"tren": tren.id, "clave": efecto.clave, "main": datos(lectura)}
                        recibida["main"] = datos(lectura)
                    if isinstance(lectura, Incierto) and not bloqueo:
                        observacion = replace(observacion, main=lectura, tren_id=tren.id,
                                              intento_promocion=tren.fase.intentos)
                        ledger.registrar_efecto(repo, efecto, ahora,
                            {"error": "reconciliacion-incierta", "observacion": recibida})
                        intentados.add(efecto.clave)
                        continue
                observacion = replace(observacion, **{
                    k: desde_datos(v) for k, v in recibida.items()})
                if (observacion.origen_sha256 and
                        not integro(observacion.suite, observacion.origen_sha256)):
                    retenido = replace(estado, pausa=Pausa("necesita-juicio", detalle="origen-distinto"))
                    retenido = guardar_paso(retenido, ())
                    return terminar(retenido, ())
                consumido = fila["clave"]
                break
    if (not estado.pausa and activo is not None and isinstance(activo.fase, Promoviendo)
            and observacion.main is None
            and (caducidades or lectura_ci(activo, observacion) != "verde" or
                 previo.retenido(activo.fase.certificado.B, activo.fase.certificado.C))):
        # Un push anterior pudo aterrizar antes de perder el ACK.
        cert = activo.fase.certificado
        heads = tuple(e.entrega.head for e in estado.entradas
                      if e.entrega.recibo in activo.recibos)
        lectura = previo.reconciliar(cert.B, cert.C, cert.arbol, heads)
        if releer(lectura, promocion.clave if promocion else
                  efecto_promover(activo.id, activo.fase.intentos).clave):
            return salida(estado)
        if caducidades or isinstance(lectura, (Aterrizado, NoLlegado, EscritorExterno, Incierto)):
            observacion = replace(observacion, main=lectura, tren_id=activo.id,
                                  intento_promocion=activo.fase.intentos)
    if activo and isinstance(activo.fase, Promoviendo):
        observacion = replace(observacion,
                              rechazos_push=rechazos_push(ledger, repo, activo, recuperar))
    accion = None
    if (seguimiento is not None and decision is None and adaptador is not None and not estado.pausa
            and all(isinstance(t.fase, Terminal) for t in estado.trenes)
            and not previo.pendientes(repo) and ledger.recuperacion_main(repo) is None
            and not ledger.db.execute("SELECT 1 FROM obligaciones WHERE repo=? AND tipo!='rechazo'",
                                      (repo,)).fetchone()):
        def leer_miembros(exp):
            # El observador no lee las entregas de un lote terminal de la foto: sin lotes,
            # las del expediente se leen solas, como FIFO, sin reiniciar el presupuesto de
            # transporte del tick.
            foto = replace(estado, trenes=(), entradas=exp.entradas)
            try:
                return refrescar(foto, ahora)
            except LimiteGitHub:
                raise
            except Exception as exc:
                raise continuaciones.LecturaFallida(str(exc)) from exc

        accion = continuaciones.preparar(ledger, repo, estado, observacion, ledger.continuaciones(repo),
                                         config, git, adaptador, en_paralelo, leer_miembros)
    if accion is not None and accion.liberar:
        estado = liberar(estado, set(accion.liberar))
    if accion is not None and accion.lanzamiento is not None:
        lanzada = replace(observacion, continuacion=accion.lanzamiento)
        if accion.lanzamiento.decision.modo == "reanudar":
            lanzada = replace(lanzada, absoluciones_recientes=ledger.absoluciones_recientes(repo, ahora),
                              firma_distingue_fallo=getattr(adaptador, "firma_distingue_fallo", False) is True,
                              repeticiones_en_paralelo=en_paralelo)
        probado, motivo = continuar_lote(estado, lanzada, accion.lanzamiento)
        if probado is None:
            accion = continuaciones.retener(accion.fila, motivo, ahora)
        else:
            observacion = lanzada
    nuevo, efectos = paso(estado, observacion)
    if accion is not None and accion.lanzamiento is not None:
        # Sólo se escribe la fila si el paso creó el lote; si ganó la cabeza FIFO, se decide otra vez.
        lanzamiento = accion.lanzamiento
        accion = (continuaciones.Accion(continuacion=(accion.fila, aplicar_continuacion(
                      accion.fila, lanzamiento.decision, ahora)))
                  if any(t.id == lanzamiento.decision.tren for t in nuevo.trenes) else None)
    if activo and isinstance(activo.fase, Promoviendo):
        nuevo, efectos = hechos.resolver_al_cerrar(nuevo, efectos)
    if consumido is not None and nuevo.pausa is None:
        resultado = observacion.resultado_suite or observacion.repeticion
        vigente = next((t for t in nuevo.trenes if t.id == observacion.tren_id and
                        not isinstance(t.fase, Terminal)), None)
        if (vigente is not None and puede_reenganchar(vigente, resultado) and
                any(not isinstance(e.admision, Admitido) for e in nuevo.entradas
                    if e.entrega.recibo in vigente.recibos)):
            # La misma salida se vuelve a observar cuando el lote sea readmitido.
            consumido = None
    nuevo = limpiar(nuevo)
    expediente = None
    if (habilitado and nuevo.pausa and activo and not fallo
            and all(e.tipo == "avisar-caducidad" and e.datos[0] not in activo.recibos for e in efectos)
            and not previo.fallo_snapshot and not previo.cancelaciones and not previo.pendientes(repo)):
        nuevo, expediente = apartar(ledger, estado, nuevo, observacion, adaptador,
                                     consumido, config, git, reloj)
    nuevo = guardar_paso(nuevo, efectos, consumido, fallo, expediente=expediente,
                         reconciliacion=reconciliacion, accion=accion)
    frontera("paso-guardado", None)
    if expediente:
        confirmado = reloj() if reloj else ahora
        ledger.confirmar_liberacion(repo, expediente, confirmado)
    final = terminar(nuevo, efectos)
    if expediente:
        final["liberacion_confirmada_s"] = confirmado - expediente.detectado
    return final
