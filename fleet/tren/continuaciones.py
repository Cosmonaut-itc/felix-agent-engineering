"""Gancho de continuaciones en el tick (SEN-9726 U3).

operativo sólo llama aquí con apartar_diagnosticos y continuar_diagnosticos
encendidas y la tabla continuaciones creada (activa). Apagada, el tick no
lee la tabla ni pasa nada de aquí al ledger, y el paso es el de main.

Cada paso escribe a lo sumo una fila, dentro del guardar_paso que guarda el
paso que la justifica: el armado o el cierre del intento en curso
(Seguimiento), o, con el carril libre, una sola acción del gancho (preparar).
"""
from dataclasses import dataclass, replace
from typing import Optional, Tuple

from apartados import integro, politica, presupuesto_politica
from dominio import (APTO_EN_OTRA_BASE, INCIERTO, Admitido, Armado, Certificado, Cerrar, Continuar, Corriendo,
                     Diagnosticando, EsperandoCI, Lanzamiento, Motivo, PreviaContinuacion, Promoviendo,
                     Retener, Retenido, Terminal, admision, aplicar_continuacion, apartados,
                     armar_intento, cerrar_intento, clave, decidir_continuacion, fin_de_intento,
                     gasto_al_cerrar, gasto_propio, liberar, saldo_conjunto, sin_saldo)
from git_ops import FalloGit

EVENTO_RECONCILIADA = "continuacion-reconciliada"

class LecturaFallida(Exception):
    """La lectura de los miembros no se pudo hacer: el gancho espera al siguiente tick."""


def activa(ledger, config):
    return (config.get("apartar_diagnosticos") is True and config.get("continuar_diagnosticos") is True
            and ledger.existe_tabla("continuaciones"))


def conjunto_de(estado, tren):
    """El conjunto del lote, como lo calcula apartar: sus (pr, head) ordenados."""
    entradas = {e.entrega.recibo: e for e in estado.entradas}
    return clave("conjunto", sorted((entradas[r].entrega.pr, entradas[r].entrega.head) for r in tren.recibos))


def candidato_de(fase):
    """(B, C) con que se armó el lote en esa fase; None si todavía no se armó."""
    if isinstance(fase, (Armado, EsperandoCI, Corriendo, Diagnosticando)):
        return fase.candidato.B, fase.candidato.C
    if isinstance(fase, Promoviendo):
        fase = fase.certificado
    if isinstance(fase, Certificado):
        return fase.B, fase.C
    return None


def saldo_deteccion(ledger, repo, estado, tren, seguimiento, config):
    """deteccion(saldo=) del lote (E6). None: la política, como en main."""
    fila = seguimiento.fila
    if fila is not None and fila.intentos[-1].tren == tren.id:
        return fila.intentos[-1].presupuesto_s
    try:
        conjunto = conjunto_de(estado, tren)
        presupuesto = presupuesto_politica(config, estado.costo_suite_sana_s)
    except (KeyError, TypeError, ValueError):
        return None
    _, anterior = ledger.apertura(repo, conjunto)
    if anterior is None:
        return None
    if anterior.estado != "cerrada":
        return 0.0
    saldo = saldo_conjunto(anterior, presupuesto)
    return 0.0 if sin_saldo(saldo, anterior.tope_s) else saldo


class Seguimiento:
    """La fila en curso del tick: arma o cierra su intento en el paso que cambia su lote."""

    def __init__(self, filas, trenes, en_paralelo):
        self.fila = next((f for f in filas if f.estado == "en-curso"), None)
        self.trenes = trenes
        self.en_paralelo = en_paralelo

    def paso(self, nuevo, observacion, previo=None):
        """(nuevo, continuacion): con la fila cerrada, nuevo ya suelta la custodia de su cadena.

        previo es (estado, observación) con que se dio el paso cuando el tick avanzó
        el lote sin guardarlo, como al vencer el plazo (FA-03): el gasto se cobra
        desde ahí, con lo que el lote juntó en el tick y la llegada que lo cerró.
        """
        fila = self.fila
        if fila is None:
            return nuevo, None
        lote = fila.intentos[-1].tren
        antes = next((t for t in self.trenes if t.id == lote), None)
        despues = next((t for t in nuevo.trenes if t.id == lote), None)
        # Un lote ya cerrado antes del paso, o ausente, lo concilia el gancho.
        if antes is None or despues is None or fin_de_intento(antes.fase) is not None:
            return nuevo, None
        if previo is not None:
            antes = next((t for t in previo[0].trenes if t.id == lote), antes)
            observacion = previo[1]
        nueva = fila
        armado = candidato_de(despues.fase)
        if fila.intentos[-1].candidato is None and armado is not None:
            nueva = armar_intento(nueva, *armado)
        fin = fin_de_intento(despues.fase)
        if fin is not None:
            exp = getattr(despues.fase, "expediente", None)
            if exp is not None:
                fase = exp.tren.fase
                gasto, fallos = gasto_propio(fase, self.en_paralelo), fase.fallos
            else:
                gasto = gasto_al_cerrar(antes.fase, observacion, lote)
                fallos = antes.fase.fallos if isinstance(antes.fase, Diagnosticando) else ()
            nueva = cerrar_intento(nueva, *fin, gasto, fallos)
            if nueva.estado == "cerrada":
                nuevo = liberar(nuevo, {i.tren for i in fila.intentos[:-1]})
        return nuevo, None if nueva == fila else (fila, nueva)

    def guardado(self, nuevo, continuacion):
        """Tras el COMMIT: el siguiente paso del mismo tick compara con lo guardado."""
        self.trenes = nuevo.trenes
        if continuacion is not None:
            self.fila = continuacion[1] if continuacion[1].estado == "en-curso" else None


@dataclass(frozen=True)
class Accion:
    """Lo que el gancho escribe con el paso: a lo sumo una fila o una apertura."""
    continuacion: Optional[tuple] = None  # (anterior, nueva)
    lanzamiento: Optional[Lanzamiento] = None
    fila: Optional[object] = None  # la fila apartada que lanza
    liberar: Tuple[str, ...] = ()
    apertura: Optional[tuple] = None  # (expediente, en_paralelo)
    eventos: Tuple[tuple, ...] = ()


def _combinar(lecturas):
    """La lectura del conjunto: gana la más fuerte, False > INCIERTO > APTO_EN_OTRA_BASE > True."""
    lecturas = tuple(lecturas)
    return next((v for v in (False, INCIERTO, APTO_EN_OTRA_BASE) if v in lecturas), True)


def _miembro_vigente(entrada, vista, lectura, base):
    if lectura.lectura_incierta or lectura.base != base or vista is None:
        return INCIERTO
    entrega = entrada.entrega
    if (vista.pr, vista.head, vista.abierto, vista.base) != (entrega.pr, entrega.head, True, "main"):
        # Otro head, otra base o cerrado: el observador deja de leer y marca la
        # vista incompleta, pero lo leído es cierto, como en la admisión.
        return False
    return True if vista.completa else INCIERTO


def _miembro_autorizado(vista, observacion):
    if vista is None:
        return INCIERTO
    decision = admision(vista, observacion)
    if isinstance(decision, Admitido):
        return True
    # Un CI del PR que vuelve a correr es pasajero: se espera, no se deshace el conjunto.
    if isinstance(decision, Retenido) and (decision.motivo == Motivo.INCIERTO
                                           or decision.motivo == Motivo.CI and vista.ci == "pendiente"):
        return INCIERTO
    # Un APTO del head que sólo quedó en la base anterior no se resuelve solo: no retira
    # el conjunto (FA-01 de C-U3-1), ni le impide retenerse por agotado (C-U3-2). Tras
    # recertificarse, la base nueva rearma (§2.2, §2.5); un NO APTO o un APTO ausente retiran.
    if isinstance(decision, Retenido) and decision.motivo == Motivo.APTO and vista.apto_en_otra_base:
        return APTO_EN_OTRA_BASE
    return False


def previa(exp, base, lectura, config, git, adaptador):
    """Comprobaciones con IO de §2.2 (E8). Lanza ValueError o TypeError si no se pueden leer las autorizaciones.

    base es el main del tick. lectura es la observación de los miembros: el
    observador del tick no lee las entregas de un lote terminal, así que el
    gancho las lee aparte, con el mismo observador.
    """
    from preaterrizaje import autorizaciones
    ventanas = autorizaciones(config)
    fase = exp.tren.fase
    c = fase.candidato
    vistas = {v.recibo: v for v in lectura.prs}
    miembros = [(e, vistas.get(e.entrega.recibo)) for e in exp.entradas]
    try:
        git.verificar(c.B, c.C, c.arbol, tuple(e.entrega.head for e in exp.entradas))
        verificable = exp.sha256 == fase.origen_sha256 and integro(fase.suite, fase.origen_sha256)
    except (FalloGit, OSError, ValueError):
        verificable = False
    destino = getattr(adaptador, "destino_listo", None)
    try:
        listo = destino() is True if callable(destino) else True
    except (OSError, ValueError):
        listo = False
    return PreviaContinuacion(
        base=base, candidato_verificable=verificable,
        ci_vigente=base == c.B and bool(fase.ci),
        conjunto_vigente=_combinar(_miembro_vigente(e, v, lectura, base) for e, v in miembros),
        autorizado=_combinar(_miembro_autorizado(v, lectura) for _, v in miembros),
        ventana=any(ventanas.get(e.entrega.head) is not None or v is not None and v.ventana is not None
                    for e, v in miembros),
        destino_listo=listo)


def decidir(fila, exp, lectura, presupuesto_s, identidad_politica):
    """decidir_continuacion, con el resto de un ulp tratado como saldo 0 (pendiente 11).

    Un resto de ulp del tope se decide como el tope exacto, en el orden de
    decidir_continuacion: el conjunto cambiado cierra, una lectura incierta
    espera (MA30) y lo demás retiene por tope agotado, también sin el APTO
    (SEN-9726 U4, FA-02 de la ronda 3 de U3). El dominio no cambia: su prueba
    pura sigue viendo el resto como saldo.

    Con un APTO de la base anterior, decidir_continuacion espera antes de llegar
    a Continuar. Un tope agotado se retiene igual (C-U3-2): se mira como con el
    APTO al día y sólo se toma esa retención; lo demás espera.
    """
    if sin_saldo(fila.tope_s - fila.gastado_s, fila.tope_s):
        fila = replace(fila, gastado_s=fila.tope_s)
    decision = decidir_continuacion(fila, exp, lectura, presupuesto_s, identidad_politica)
    vieja = decision is None and lectura.autorizado == APTO_EN_OTRA_BASE
    if vieja:
        decision = decidir_continuacion(fila, exp, replace(lectura, autorizado=True), presupuesto_s,
                                        identidad_politica)
    if (isinstance(decision, Continuar) and sin_saldo(decision.presupuesto_s, fila.tope_s)
            or decision == Retener("presupuesto-de-conjunto-agotado")):
        return Retener("presupuesto-de-conjunto-agotado")
    return None if vieja else decision


def retener(fila, motivo, ahora):
    return Accion(continuacion=(fila, aplicar_continuacion(fila, Retener(motivo), ahora)))


def reconciliar(fila, lote, en_paralelo, ahora):
    """La fila en curso cuyo lote cerró sin su paso, o desapareció: se cierra el intento.

    Ningún camino conocido lo deja así; si alguno lo hace, el gasto que no
    quedó en ninguna fase se cobra por lo concedido, nunca por menos.
    """
    if lote is not None and not isinstance(lote.fase, Terminal):
        return None
    ultimo = fila.intentos[-1]
    exp = getattr(lote.fase, "expediente", None) if lote is not None else None
    if exp is not None and lote.fase.resultado == "APARTADO":
        fase = exp.tren.fase
        nueva = cerrar_intento(fila, "apartado", "producto", gasto_propio(fase, en_paralelo), fase.fallos)
    else:
        nueva = cerrar_intento(fila, "cancelado", "infraestructura",
                               max(ultimo.gastado_s, ultimo.presupuesto_s), ())
    liberados = tuple(i.tren for i in fila.intentos[:-1]) if nueva.estado == "cerrada" else ()
    return Accion(continuacion=(fila, nueva), liberar=liberados, eventos=((EVENTO_RECONCILIADA, {
        "tren": ultimo.tren, "fin": nueva.intentos[-1].fin, "gastado_s": nueva.intentos[-1].gastado_s}),))


def antiguedad_de(exp):
    return min(e.recibida if e.admitida is None else e.admitida for e in exp.entradas)


def preparar(ledger, repo, estado, observacion, filas, config, git, adaptador, en_paralelo, leer):
    """La acción del gancho con el carril libre: la más antigua que decide (P7). None si ninguna.

    leer(exp) observa los miembros del APARTADO; si falla, esa fila no decide en este tick.
    """
    ahora = observacion.ahora
    trenes = {t.id: t for t in estado.trenes}
    en_curso = next((f for f in filas if f.estado == "en-curso"), None)
    if en_curso is not None:
        return reconciliar(en_curso, trenes.get(en_curso.intentos[-1].tren), en_paralelo, ahora)
    con_fila = {i.tren for f in filas for i in f.intentos}
    sin_fila = ledger.sin_fila(repo)
    candidatos = [(f.antiguedad, n, f, None) for n, f in enumerate(filas) if f.estado == "apartada"]
    # Un APARTADO sin fila (de antes de encender la opción, o de una fila
    # cerrada) la abre por el mismo camino que al apartar.
    candidatos += [(antiguedad_de(t.fase.expediente), len(filas) + n, None, t)
                   for n, t in enumerate(apartados(estado))
                   if t.fase.expediente is not None and t.id not in con_fila and t.id not in sin_fila]
    try:
        presupuesto = presupuesto_politica(config, estado.costo_suite_sana_s)
        identidad = politica(config)
    except (TypeError, ValueError):
        return None
    for _, _, fila, apartado in sorted(candidatos, key=lambda c: c[:2]):
        if fila is None:
            return Accion(apertura=(apartado.fase.expediente, en_paralelo))
        apartado = trenes.get(fila.intentos[-1].tren)
        if (apartado is None or not isinstance(apartado.fase, Terminal)
                or apartado.fase.resultado != "APARTADO" or apartado.fase.expediente is None):
            return retener(fila, "candidato-no-verificable", ahora)
        exp = apartado.fase.expediente
        try:
            lectura = previa(exp, observacion.base, leer(exp), config, git, adaptador)
        except LecturaFallida:
            # FA-04: como una lectura incierta, esta fila no decide en este tick y la
            # siguiente sí; una fila que nunca se lee no detiene a las demás (P7).
            continue
        except (TypeError, ValueError):
            # Autorizaciones ilegibles: valen para todas las filas.
            return None
        decision = decidir(fila, exp, lectura, presupuesto, identidad)
        if decision is None:
            continue
        if isinstance(decision, Continuar):
            return Accion(lanzamiento=Lanzamiento(decision, apartado.id, fila.antiguedad), fila=fila)
        nueva = aplicar_continuacion(fila, decision, ahora)
        liberados = tuple(i.tren for i in fila.intentos) if isinstance(decision, Cerrar) else ()
        return Accion(continuacion=(fila, nueva), liberar=liberados)
    return None
