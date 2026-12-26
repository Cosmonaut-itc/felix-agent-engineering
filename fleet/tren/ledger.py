"""Ledger local, transacciones atómicas y simulación de sombra separada."""
from collections import Counter
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timezone
import fcntl
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import sqlite3
import time
import uuid

from dominio import (Candidato, Completo, ConflictoCadena, Continuacion, Armado, Congelado, Incompleto,
                     Observacion, RamaOcupada, RechazoLanzador, Repeticion, Promoviendo, EsperandoCI,
                     Diagnosticando, Entrada, MOTIVOS_CIERRE, RESULTADOS_CUSTODIA, Terminal,
                     VERSION_CONTINUACION, abrir_continuacion, clave, datos, desde_datos, sin_saldo,
                     id_fila_continuacion, inicial)
from almacenamiento_eventos import (CONTINUACIONES, RECUPERACION, VERSION_ACTUAL, VERSION_ESCRITOR,
                                    VERSION_ESCRITOR_V3, capacidades, formato, conectar_ledger,
                                    crear_eventos, descomprimir_payload)
import obligaciones
from archivo_foto import (TIPOS_FOTO, cambios_archivo, estado_completo,
                          eventos_completos, existe_archivo, guardar_foto, leer_archivo,
                          leer_estado, limites_archivo, ultima_foto)


EVENTO_ABSOLUCION = "intermitente-absuelto"
EVENTO_JUICIO_AUTOMATICO = "juicio-automatico"
EVENTO_SIN_FILA = "continuacion-sin-fila"
VENTANA_ABSOLUCION_S = 7 * 86400
# Campos de Estado que sólo escribe el escritor v3. main no los lee.
CAMPOS_SOLO_V3 = ("tren_pausa", "pausa_diferida", "aparicion")


CAMPOS_RESULTADO = ("candidato", "suite", "conflicto_cadena", "main", "tren_id",
                    "intento_promocion", "rama_ocupada", "resultado_suite",
                    "suite_intento", "repeticion", "reproduccion_id")
CAMPOS_EFECTO = {
    "armar-candidato": ("candidato", "conflicto_cadena"),
    "armar-subconjunto": ("candidato", "conflicto_cadena", "reproduccion_id"),
    "solicitar-ci": ("rama_ocupada",),
    "iniciar-suite": ("suite", "resultado_suite", "ci_candidato", "ci_recibo"),
    "reanudar-suite": ("suite", "resultado_suite", "suite_intento"),
    "repetir": ("repeticion", "reproduccion_id", "suite_intento"),
    "promover": ("main", "intento_promocion"),
}
CAMPOS_DETECCION = ("presupuesto_rojo", "origen_sha256")


def observacion_ack(efecto, resultado, *, recibo=None):
    """Sólo el ejecutor del efecto puede aportar estos campos a la vista fresca."""
    obs = resultado["observacion"]
    if recibo is not None and "ci_recibo" in obs:
        obs = obs.copy()
        if obs.pop("ci_recibo") != recibo:
            raise ValueError("solicitud de CI discordante")
    campos = set(CAMPOS_RESULTADO)
    if efecto.tipo == "iniciar-suite" and "ci_recibo" in obs:
        campos.update(("ci_candidato", "ci_recibo"))
    if efecto.tipo in ("iniciar-suite", "reanudar-suite"):
        # La detección de una suite sana o roja acompaña a su resultado.
        campos.update(set(obs) & set(CAMPOS_DETECCION))
    if (set(obs) != campos or obs["tren_id"] != efecto.datos[0]
            or type(obs["intento_promocion"]) is not int or type(obs["suite_intento"]) is not int):
        raise ValueError("identidad de resultado discordante")
    vacia = Observacion(0, "", ())
    propios = CAMPOS_EFECTO[efecto.tipo] + CAMPOS_DETECCION
    for campo in campos - set(propios) - {"tren_id"}:
        if obs[campo] != getattr(vacia, campo):
            raise ValueError("resultado de otro efecto")
    if efecto.tipo in ("iniciar-suite", "reanudar-suite"):
        if (not isinstance(obs["suite"], str) or not obs["suite"]
                or not isinstance(desde_datos(obs["resultado_suite"]), (Completo, Incompleto, RechazoLanzador))
                or efecto.tipo == "reanudar-suite" and str(obs["suite_intento"]) != efecto.datos[1]):
            raise ValueError("resultado de suite discordante")
    if efecto.tipo in ("armar-subconjunto", "repetir") and obs["reproduccion_id"] != efecto.datos[1]:
        raise ValueError("reproducción discordante")
    if efecto.tipo == "repetir" and (str(obs["suite_intento"]) != efecto.datos[2] or
            not isinstance(desde_datos(obs["repeticion"]), (Repeticion, Incompleto, RechazoLanzador))):
        raise ValueError("repetición discordante")
    if efecto.tipo in ("armar-candidato", "armar-subconjunto"):
        candidato, conflicto = desde_datos(obs["candidato"]), desde_datos(obs["conflicto_cadena"])
        if not (isinstance(candidato, Candidato) and conflicto is None or
                candidato is None and isinstance(conflicto, ConflictoCadena)):
            raise ValueError("armado discordante")
    if efecto.tipo == "solicitar-ci" and obs["rama_ocupada"] is not None:
        if not isinstance(desde_datos(obs["rama_ocupada"]), RamaOcupada):
            raise ValueError("rama discordante")
    return obs


def fecha_utc(instante):
    return datetime.fromtimestamp(instante, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def directorio_estado():
    return Path(os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")) / "pao-tren"


def codificar(valor):
    return json.dumps(datos(valor), sort_keys=True, ensure_ascii=True)


@contextmanager
def candado_programa(exclusivo, solo_lectura=False, archivos=("ticks.lock", "programa.lock")):
    """Candado entre instalar (exclusivo) y los ticks (compartido).

    ticks.lock dura lo que un tick; programa.lock, lo que tarda en cargar o en instalarse.
    Nunca espera: rinde falso si alguno está ocupado.
    """
    with ExitStack() as pila:
        yield all(pila.enter_context(candado_archivo(a, exclusivo, solo_lectura)) for a in archivos)


@contextmanager
def candado_archivo(nombre, exclusivo, solo_lectura=False):
    raiz = directorio_estado()
    if not exclusivo and not raiz.is_dir():
        # Sin directorio de estado no hay ledger, y nadie instala sin ledger.
        yield True
        return
    # Append/open preserves the inode; never retire lock files.
    with abrir_candado(raiz / nombre, solo_lectura) as handle:
        if handle is None:
            yield True
            return
        try:
            fcntl.flock(handle, (fcntl.LOCK_EX if exclusivo else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class CandadoOcupado(Exception):
    """Un tick conservó el candado del repositorio hasta vencer el plazo; nada se tomó."""


INTERVALO_CANDADO_S = 0.5


def tomar_con_plazo(handle, plazo, al_esperar):
    limite = time.monotonic() + plazo
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            restante = limite - time.monotonic()
            if restante <= 0:
                raise CandadoOcupado() from None
            if al_esperar is not None:
                al_esperar()
                al_esperar = None
            time.sleep(min(INTERVALO_CANDADO_S, restante))


@contextmanager
def abrir_candado(ruta, solo_lectura):
    try:
        handle = ruta.open("rb" if solo_lectura else "a")
    except FileNotFoundError:
        if not solo_lectura:
            raise
        # La simulación puede leer sin crear el primer archivo de candado.
        yield None
        return
    with handle:
        yield handle


@contextmanager
def candado_repo(directorio, repo, plazo=None, al_esperar=None, solo_lectura=False):
    with abrir_candado(directorio / (clave("repo", repo) + ".lock"), solo_lectura) as handle:
        if handle is None:
            yield None
            return
        if plazo is None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        else:
            tomar_con_plazo(handle, plazo, al_esperar)
        # El cierre del último descriptor libera el flock. LOCK_UN aquí
        # también lo soltaría para un escritor Git que todavía lo hereda.
        yield handle.fileno()


def escritor(bits):
    """Sufijo de la función que exigen los disparadores.

    Las capacidades se acumulan en el código: quien conoce las continuaciones
    conoce la recuperación, así que las decenas 4 y 5 exigen la misma función.
    """
    return "v4" if bits & CONTINUACIONES else "v3" if bits & RECUPERACION else "v2"


def guardas(reglas):
    """Una sentencia por regla, en orden: el mensaje dice cuál frenó la escritura."""
    return " ".join(f"SELECT RAISE(ABORT, 'continuación {motivo}') WHERE {condicion};"
                    for motivo, condicion in reglas)


def _intento(fila, indice=None):
    ruta = "'$.intentos[#-1]'" if indice is None else f"'$.intentos[' || ({indice}) || ']'"
    return f"json_extract({fila}.payload, {ruta})"


_N_NUEVA = "json_array_length(NEW.payload, '$.intentos')"
_N_VIEJA = "json_array_length(OLD.payload, '$.intentos')"
_M_NUEVA = "json_array_length(NEW.payload, '$.huellas')"
_M_VIEJA = "json_array_length(OLD.payload, '$.huellas')"
_FIN = "json_extract(NEW.payload, '$.intentos[#-1].fin')"
_MUTABLES = "'$.gastado_s', '$.fin', '$.clase_fin', '$.fallos'"
_NUMERO = "typeof({}) NOT IN ('integer', 'real')"
_PRESUPUESTO = "json_extract(NEW.payload, '$.intentos[#-1].presupuesto_s')"
_SALDO = "json_extract(OLD.payload, '$.tope_s') - json_extract(OLD.payload, '$.gastado_s')"
# 9e999 es el infinito de SQLite. Un texto o un NULL tampoco quedan en el rango.
_EN_RANGO = "coalesce({0} >= 0 AND {0} < 9e999, 0)"
_CIERRES = ", ".join(f"'{motivo}'" for motivo in MOTIVOS_CIERRE)
_MOTIVO = "json_extract(NEW.payload, '$.motivo')"


def _holgura(valor):
    """Margen relativo de las comparaciones de sumas: el texto JSON se relee como double."""
    return f"1e-9 * max(1.0, abs({valor}))"

# Lo que debe cumplir cualquier fila, nueva o cambiada. La regla del JSON va
# primero: después, json_extract sobre un texto roto daría otro error.
COHERENCIA = (
    ("incoherente: json", "NOT json_valid(NEW.payload)"),
    ("incoherente: version", "json_extract(NEW.payload, '$.version') IS NOT 1"),
    ("incoherente: repo", "json_extract(NEW.payload, '$.repo') IS NOT NEW.repo"),
    ("incoherente: conjunto", "json_extract(NEW.payload, '$.conjunto') IS NOT NEW.conjunto"),
    ("incoherente: estado", "json_extract(NEW.payload, '$.estado') IS NOT NEW.estado"),
    ("incoherente: intentos", f"json_type(NEW.payload, '$.intentos') IS NOT 'array' OR {_N_NUEVA} = 0"),
    ("incoherente: previos", "json_type(NEW.payload, '$.previos') IS NOT 'array'"),
    ("incoherente: tren", "json_extract(NEW.payload, '$.intentos[#-1].tren') IS NOT NEW.tren"),
    ("incoherente: numero", "EXISTS (SELECT 1 FROM json_each(NEW.payload, '$.intentos') i "
                            "WHERE json_extract(i.value, '$.numero') IS NOT i.key)"),
    ("incoherente: gasto", _NUMERO.format("json_extract(NEW.payload, '$.gastado_s')")
     + " OR EXISTS (SELECT 1 FROM json_each(NEW.payload, '$.intentos') i WHERE "
     + _NUMERO.format("json_extract(i.value, '$.gastado_s')") + ")"),
    # Un gasto negativo devolvería saldo al conjunto, y uno infinito lo agotaría sin medida.
    ("incoherente: gasto fuera de rango", "NOT " + _EN_RANGO.format("json_extract(NEW.payload, '$.gastado_s')")
     + "".join(f" OR EXISTS (SELECT 1 FROM json_each(NEW.payload, '$.{lista}') i WHERE NOT "
               + _EN_RANGO.format("json_extract(i.value, '$.gastado_s')") + ")"
               for lista in ("intentos", "previos"))),
    # Las huellas terminan con las de los intentos 1.. de esta vuelta, en
    # orden. La del intento 0 va antes, entre las heredadas de las vueltas
    # anteriores; si no está ahí, o las huellas no son una lista, frena.
    ("incoherente: huellas", "EXISTS (SELECT 1 FROM json_each(NEW.payload, '$.intentos') i "
                             "WHERE i.key > 0 AND json_extract(i.value, '$.huella') IS NOT json_extract("
                             f"NEW.payload, '$.huellas[#-' || ({_N_NUEVA} - i.key) || ']')) "
                             "OR NOT EXISTS (SELECT 1 FROM json_each(NEW.payload, '$.huellas') h "
                             f"WHERE h.key <= {_M_NUEVA} - {_N_NUEVA} "
                             "AND h.value IS json_extract(NEW.payload, '$.intentos[0].huella'))"),
    ("incoherente: huella repetida", "(SELECT count(DISTINCT value) FROM json_each(NEW.payload, '$.huellas')) "
                                     "IS NOT json_array_length(NEW.payload, '$.huellas')"),
    # Sólo el último intento puede seguir vivo, y sólo en una fila en curso.
    ("incoherente: fin", f"CASE NEW.estado WHEN 'en-curso' THEN {_FIN} IS NOT NULL "
                         f"WHEN 'cerrada' THEN {_FIN} IS NULL ELSE {_FIN} IS NOT 'apartado' END"),
    ("incoherente: fin previo", "EXISTS (SELECT 1 FROM json_each(NEW.payload, '$.intentos') i "
                                f"WHERE i.key < {_N_NUEVA} - 1 AND json_extract(i.value, '$.fin') IS NOT 'apartado')"),
    # Desde apartada sólo se cierra por un motivo de cierre; desde en curso, sin motivo.
    ("incoherente: motivo", f"NEW.estado = 'cerrada' AND CASE WHEN {_FIN} = 'apartado' "
                            f"THEN coalesce({_MOTIVO} NOT IN ({_CIERRES}), 1) ELSE {_MOTIVO} IS NOT NULL END"),
)

_VUELTA = "json_extract(NEW.payload, '$.vuelta')"
# La fila de la vuelta anterior del mismo (repo, conjunto); NULL en la vuelta 0.
_ANTERIOR = ("(SELECT c.payload FROM continuaciones c WHERE c.repo = NEW.repo AND c.conjunto = NEW.conjunto "
             f"AND json_extract(c.payload, '$.vuelta') = {_VUELTA} - 1)")


def _nueva(ruta):
    return f"json_extract(NEW.payload, '{ruta}')"


def _anterior(ruta):
    return f"json_extract({_ANTERIOR}, '{ruta}')"


def _anterior_en(lista, indice):
    return f"json_extract({_ANTERIOR}, '$.{lista}[' || ({indice}) || ']')"


def _largo_anterior(lista):
    return f"json_array_length({_ANTERIOR}, '$.{lista}')"


# 1 si la vuelta nueva recoge el último lote de la anterior; 0 si es otro lote.
_MISMO = f"({_anterior('$.intentos[#-1].tren')} IS {_nueva('$.intentos[0].tren')})"
_SALDO_ANTERIOR = f"({_anterior('$.tope_s')} - {_anterior('$.gastado_s')})"


def _herencia(vuelta_cero, siguiente):
    """La condición de la vuelta 0 y la de las siguientes, que comparan con la anterior."""
    return f"CASE WHEN {_VUELTA} = 0 THEN {vuelta_cero} ELSE {siguiente} END"


# Al insertar, la vuelta cuenta las filas que el (repo, conjunto) ya tiene,
# cerradas incluidas, dentro de la misma sentencia: dos vueltas no comparten
# identidad y una cerrada no se reabre. La fila nace apartada con un solo
# lote. La vuelta 0 empieza de cero; las siguientes heredan de la anterior lo
# que abrir_continuacion les pasa: la cadena de lotes, el tope, el gasto, las
# huellas y la antigüedad. Sobre el mismo APARTADO el intento 0 es el último
# de la anterior, con sus recibos, y no se cobra otra vez; otro lote se cobra,
# no repite uno de la cadena y no trae más presupuesto que el saldo del tope.
ALTA = COHERENCIA + (
    ("incoherente: vuelta", f"{_VUELTA} IS NOT (SELECT count(*) FROM continuaciones c "
                            "WHERE c.repo = NEW.repo AND c.conjunto = NEW.conjunto)"),
    ("alta: apartada", f"NEW.estado IS NOT 'apartada' OR {_N_NUEVA} IS NOT 1"),
    # Una retenida tampoco se reabre: de ella se sale por juicio.
    ("herencia: anterior", f"{_VUELTA} > 0 AND {_anterior('$.estado')} IS NOT 'cerrada'"),
    ("herencia: previos", _herencia(
        "json_array_length(NEW.payload, '$.previos') IS NOT 0",
        f"json_array_length(NEW.payload, '$.previos') "
        f"IS NOT {_largo_anterior('previos')} + {_largo_anterior('intentos')} - {_MISMO} "
        "OR EXISTS (SELECT 1 FROM json_each(NEW.payload, '$.previos') p WHERE json(p.value) IS NOT json("
        f"CASE WHEN p.key < {_largo_anterior('previos')} THEN {_anterior_en('previos', 'p.key')} "
        f"ELSE {_anterior_en('intentos', 'p.key - ' + _largo_anterior('previos'))} END))")),
    ("herencia: tope", f"{_VUELTA} > 0 AND {_nueva('$.tope_s')} IS NOT {_anterior('$.tope_s')}"),
    # Otro lote diagnosticó con lo que quedaba del tope: la misma cota que
    # abrir_continuacion, porque la política acota al sembrar, no al apartar.
    # «Quedaba tope» compara los dos valores, sin restar: tope − gastado > 0
    # es tope > gastado para doubles, y así no depende de cómo se relea la resta.
    ("herencia: saldo", f"{_VUELTA} > 0 AND NOT {_MISMO} AND NOT coalesce({_anterior('$.tope_s')} "
                        f"> {_anterior('$.gastado_s')} "
                        f"AND {_nueva('$.intentos[0].presupuesto_s')} <= {_SALDO_ANTERIOR} "
                        f"+ {_holgura(_SALDO_ANTERIOR)}, 0)"),
    ("herencia: gasto", "NOT coalesce(abs({nuevo} - ({esperado})) <= {holgura}, 0)".format(
        nuevo=_nueva("$.gastado_s"), holgura=_holgura(_nueva("$.gastado_s")),
        esperado=_herencia(_nueva("$.intentos[0].gastado_s"),
                           f"{_anterior('$.gastado_s')} + (1 - {_MISMO}) * {_nueva('$.intentos[0].gastado_s')}"))),
    # El mismo APARTADO vuelve con las entregas que tenía.
    ("herencia: recibos", f"{_VUELTA} > 0 AND {_MISMO} AND {_nueva('$.recibos')} IS NOT {_anterior('$.recibos')}"),
    # Otro lote agrega su huella de inicio si no estaba.
    ("herencia: huellas", _herencia(
        f"{_M_NUEVA} IS NOT 1",
        f"{_M_NUEVA} - {_largo_anterior('huellas')} NOT BETWEEN 0 AND 1 - {_MISMO} "
        f"OR {_M_NUEVA} > {_largo_anterior('huellas')} "
        f"AND {_nueva('$.huellas[#-1]')} IS NOT {_nueva('$.intentos[0].huella')} "
        f"OR EXISTS (SELECT 1 FROM json_each({_ANTERIOR}, '$.huellas') h "
        "WHERE h.value IS NOT json_extract(NEW.payload, '$.huellas[' || h.key || ']'))")),
    ("herencia: antiguedad", f"{_VUELTA} > 0 AND CASE WHEN {_MISMO} "
                             f"THEN {_nueva('$.antiguedad')} IS NOT {_anterior('$.antiguedad')} "
                             f"ELSE NOT coalesce({_nueva('$.antiguedad')} <= {_anterior('$.antiguedad')}, 0) END"),
    ("herencia: intento 0", f"json_type(NEW.payload, '$.intentos[0].modo') IS NOT 'null' OR {_VUELTA} > 0 "
                            f"AND {_MISMO} AND json_remove({_nueva('$.intentos[0]')}, '$.numero', '$.modo') "
                            f"IS NOT json_remove({_anterior('$.intentos[#-1]')}, '$.numero', '$.modo')"),
    ("herencia: lote repetido", "EXISTS (SELECT 1 FROM json_each(NEW.payload, '$.previos') p "
                                f"WHERE json_extract(p.value, '$.tren') IS {_nueva('$.intentos[0].tren')})"),
)

_FILA_NUEVA = "json_extract(NEW.payload, '$.gastado_s')"
_FILA_VIEJA = "json_extract(OLD.payload, '$.gastado_s')"


def _cerrados(fila):
    """Suma del gasto de los intentos con fin. El vivo no cuenta hasta cerrarse."""
    return (f"(SELECT total(json_extract(i.value, '$.gastado_s')) FROM json_each({fila}.payload, '$.intentos') i "
            "WHERE json_extract(i.value, '$.fin') IS NOT NULL)")


_ULTIMO_VIEJO = _intento("OLD")
_ULTIMO_NUEVO = _intento("NEW", _N_VIEJA + " - 1")
# Única transición de base y candidato: el intento rearmado, vivo y sin
# candidato, guarda la B y el C con que su lote se armó (SEN-9726 U3, FA-02).
# Fuera de ella se quita una ruta que no existe y los dos quedan fijos.
_ARMADO = (f"json_type({_ULTIMO_VIEJO}, '$.candidato') = 'null' AND json_type({_ULTIMO_VIEJO}, '$.fin') = 'null' "
           f"AND json_type({_ULTIMO_NUEVO}, '$.base') = 'text' AND json_extract({_ULTIMO_NUEVO}, '$.base') != '' "
           f"AND json_extract({_ULTIMO_NUEVO}, '$.candidato') != '' "
           f"AND json_type({_ULTIMO_NUEVO}, '$.candidato') = 'text'")
_ARMABLES = ", ".join(f"CASE WHEN {_ARMADO} THEN '$.{campo}' ELSE '$.sin_campo' END" for campo in ("base", "candidato"))


# I8: el historial sólo crece y una fila cerrada es final.
SOLO_AGREGAR = (
    ("cerrada", "OLD.estado = 'cerrada'"),
    ("regresiva: identidad", "NEW.id IS NOT OLD.id OR NEW.repo IS NOT OLD.repo OR NEW.conjunto IS NOT OLD.conjunto"),
    ("regresiva: fijos", " OR ".join(f"json_extract(NEW.payload, '$.{campo}') "
                                     f"IS NOT json_extract(OLD.payload, '$.{campo}')"
                                     for campo in ("vuelta", "recibos", "antiguedad", "tope_s", "previos"))),
    ("regresiva: intentos", f"{_N_NUEVA} NOT BETWEEN {_N_VIEJA} AND {_N_VIEJA} + 1"),
    # Las huellas sólo crecen, una por intento nuevo.
    ("regresiva: huellas", f"{_M_NUEVA} - {_M_VIEJA} IS NOT {_N_NUEVA} - {_N_VIEJA} "
                           "OR EXISTS (SELECT 1 FROM json_each(OLD.payload, '$.huellas') o "
                           "WHERE o.value IS NOT json_extract(NEW.payload, '$.huellas[' || o.key || ']'))"),
    # Un intento cerrado no cambia. Del último, vivo o no, sólo cambia lo que
    # fija su cierre, y su gasto no baja.
    ("regresiva: historial", "EXISTS (SELECT 1 FROM json_each(OLD.payload, '$.intentos') o "
                             "WHERE json_extract(o.value, '$.fin') IS NOT NULL "
                             f"AND json(o.value) IS NOT json({_intento('NEW', 'o.key')}))"),
    ("regresiva: último intento", f"json_remove({_ULTIMO_VIEJO}, {_MUTABLES}, {_ARMABLES}) "
                                f"IS NOT json_remove({_ULTIMO_NUEVO}, {_MUTABLES}, {_ARMABLES}) "
                                f"OR json_extract({_intento('NEW', _N_VIEJA + ' - 1')}, '$.gastado_s') "
                                f"< json_extract({_intento('OLD')}, '$.gastado_s')"),
    # El gasto de la fila sube lo que suben sus intentos cerrados: nada al abrir
    # uno, su gasto al cerrarlo, como cerrar_intento. Un gasto que no sube al
    # cerrar devolvería saldo igual que uno que baja. Va tras las del historial,
    # que nombran el intento que cambió.
    ("regresiva: gasto", f"NOT coalesce(abs({_FILA_NUEVA} - {_FILA_VIEJA} - ({_cerrados('NEW')} "
                         f"- {_cerrados('OLD')})) <= {_holgura(_FILA_NUEVA)}, 0)"),
    # Un intento nuevo sale de una fila apartada, vivo y con presupuesto dentro
    # del tope. U1 concede tope − gastado exacto en Python; la resta releída del
    # JSON puede quedar un ulp por debajo (SQLite 3.45), de ahí la holgura.
    ("regresiva: intento nuevo", f"{_N_NUEVA} = {_N_VIEJA} + 1 AND (OLD.estado IS NOT 'apartada' "
                                 "OR NEW.estado IS NOT 'en-curso' "
                                 f"OR NOT coalesce({_PRESUPUESTO} > 0 AND {_PRESUPUESTO} <= {_SALDO} "
                                 f"+ {_holgura(_SALDO)}, 0))"),
)


def disparadores_continuaciones():
    """Texto vigente de cada disparador, tal como lo guarda sqlite_master.

    Sin «IF NOT EXISTS» y con un espacio entre las palabras de la cabecera:
    SQLite la guarda así y el cuerpo tal cual. Compararlo con el guardado dice
    si la regla de un ledger ya subido es la de este código.
    """
    return {
        "continuaciones_alta": "CREATE TRIGGER continuaciones_alta BEFORE INSERT ON continuaciones "
                               f"BEGIN {guardas(ALTA)} END",
        "continuaciones_cambio": "CREATE TRIGGER continuaciones_cambio BEFORE UPDATE ON continuaciones "
                                 f"BEGIN {guardas(COHERENCIA + SOLO_AGREGAR)} END",
        "continuaciones_sin_borrado": "CREATE TRIGGER continuaciones_sin_borrado BEFORE DELETE ON continuaciones "
                                      "BEGIN SELECT RAISE(ABORT, 'continuación sin borrado'); END",
    }


def reglas_desfasadas(db):
    """Los disparadores que faltan o cuyo texto no es el vigente, por nombre."""
    vigentes = disparadores_continuaciones()
    guardados = dict(db.execute(
        f"SELECT name, sql FROM sqlite_master WHERE type='trigger' AND name IN ({','.join('?' * len(vigentes))})",
        tuple(vigentes)).fetchall())
    return {nombre: sql for nombre, sql in vigentes.items() if guardados.get(nombre) != sql}


def instalar_reglas(db):
    """Reemplaza sólo lo que difiere, dentro de la transacción del llamador.

    El DDL de SQLite es transaccional: si una sentencia falla, el ROLLBACK
    deja los disparadores anteriores. Las filas ya guardadas no se revalidan;
    la regla nueva frena el siguiente cambio que la incumpla.
    """
    for nombre, sql in reglas_desfasadas(db).items():
        db.execute(f"DROP TRIGGER IF EXISTS {nombre}")
        db.execute(sql)


def crear_continuaciones(db):
    """Tabla de SEN-9726 con sus guardas vigentes. Sólo la crea la subida al bit de continuaciones."""
    db.execute("CREATE TABLE IF NOT EXISTS continuaciones (id TEXT PRIMARY KEY, "
               "repo TEXT NOT NULL, conjunto TEXT NOT NULL, estado TEXT NOT NULL CHECK("
               "estado IN ('apartada','en-curso','retenida','cerrada')), tren TEXT NOT NULL, "
               "payload TEXT NOT NULL)")
    # Una cerrada no cuenta: un conjunto que vuelve abre una fila nueva.
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS continuaciones_abiertas "
               "ON continuaciones(repo, conjunto) WHERE estado!='cerrada'")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS continuaciones_en_curso "
               "ON continuaciones(repo) WHERE estado='en-curso'")
    instalar_reglas(db)


def actualizar_escritor(db, version, bits=None):
    """Bajo la misma transacción que crea o convierte el almacenamiento.

    Sin bits explícitos conserva los de la versión: sólo un tick con la política
    encendida sube un bit y sólo su bajada lo quita.
    """
    fisico = formato(version)
    bits = capacidades(version) if bits is None else bits
    tabla = "events" if fisico == 1 else "event_rows"
    db.execute(f"CREATE INDEX IF NOT EXISTS eventos_tipo ON {tabla}(repo,tipo,seq)")
    if bits & CONTINUACIONES:
        crear_continuaciones(db)
    obligaciones.instalar(db, escritor(bits), bool(bits & RECUPERACION), bool(bits & CONTINUACIONES))
    # SQLite resuelve las funciones al preparar la sentencia, incluso si el
    # WHEN es falso. Consultar el registro permite las órdenes administrativas
    # de una conexión anterior sin darle autoridad para confirmar una foto.
    funcion = "escritor_tren_" + escritor(bits)
    db.execute("DROP TRIGGER IF EXISTS compatible_operativo")
    db.execute(f"""CREATE TRIGGER compatible_operativo BEFORE INSERT ON {tabla}
        WHEN NEW.tipo='operativo' AND NOT EXISTS (
            SELECT 1 FROM pragma_function_list WHERE name='{funcion}')
        BEGIN SELECT RAISE(ABORT, 'escritor operativo incompatible'); END""")
    base = VERSION_ESCRITOR + 10 * bits
    nueva = base + (fisico if fisico in (1, 2) else formato(VERSION_ACTUAL))
    db.execute(f"PRAGMA user_version={nueva}")


def marca_continuacion(valor):
    """Un dato que cdef1dc3 no sabe leer: `continua` lanza TypeError y CONTINUADO pierde su custodia."""
    if isinstance(valor, dict):
        if valor.get("_tipo") == "Terminal" and valor.get("resultado") == "CONTINUADO":
            return True
        if valor.get("_tipo") == "Diagnosticando" and valor.get("continua") is not None:
            return True
        return any(map(marca_continuacion, valor.values()))
    return isinstance(valor, list) and any(map(marca_continuacion, valor))


class Ledger:
    VERSION = VERSION_ACTUAL
    VERSIONES = (1, 2, 3, 4, 11, 12, 14, 21, 22, VERSION, 31, 32, 34, 41, 42, 44, 51, 52, 54)

    def __init__(self, directorio=None):
        self.directorio = Path(directorio) if directorio is not None else directorio_estado()
        self.fd_candado = None
        self.directorio.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = conectar_ledger(str(self.directorio / "ledger.sqlite3"),
                                 isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("escritor_tren_v2", 0, lambda: VERSION_ESCRITOR)
        self.db.create_function("escritor_tren_v3", 0, lambda: VERSION_ESCRITOR_V3)
        self.db.create_function("escritor_tren_v4", 0, lambda: VERSION_ESCRITOR + 10 * CONTINUACIONES)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA synchronous=FULL")
        try:
            if self.db.execute("PRAGMA page_count").fetchone()[0] == 0:
                self.db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            with self.transaccion():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version != 0 and version not in self.VERSIONES:
                    raise ValueError("versión de ledger no soportada")
                if version == 0:
                    # No executescript: it would implicitly commit the migration.
                    for sql in (
                        "CREATE TABLE requests (recibo TEXT PRIMARY KEY, repo TEXT NOT NULL, pr INTEGER NOT NULL, head TEXT NOT NULL, payload TEXT NOT NULL, recibida REAL NOT NULL)",
                        "CREATE TABLE entries (recibo TEXT PRIMARY KEY REFERENCES requests(recibo), repo TEXT NOT NULL, payload TEXT NOT NULL)",
                        "CREATE TABLE trains (id TEXT PRIMARY KEY, repo TEXT NOT NULL, payload TEXT NOT NULL)",
                        "CREATE TABLE effects (clave TEXT PRIMARY KEY, repo TEXT NOT NULL, payload TEXT NOT NULL)",
                        "CREATE TABLE outbox (clave TEXT PRIMARY KEY REFERENCES effects(clave), estado TEXT NOT NULL)",
                    ):
                        self.db.execute(sql)
                    crear_eventos(self.db)
                if version < VERSION_ESCRITOR:
                    actualizar_escritor(self.db, version)
                # Extensiones aditivas: los snapshots antiguos
                # siguen leyéndose sin transformar la historia de sombra.
                self.db.execute("CREATE TABLE IF NOT EXISTS effect_results ("
                                "clave TEXT PRIMARY KEY REFERENCES effects(clave), "
                                "payload TEXT NOT NULL)")
                self.db.execute("CREATE TABLE IF NOT EXISTS liberaciones ("
                                "repo TEXT NOT NULL, tren TEXT NOT NULL, confirmada REAL, "
                                "avance REAL, PRIMARY KEY(repo, tren))")
                self.db.execute("CREATE TABLE IF NOT EXISTS decisions ("
                                "id TEXT PRIMARY KEY, repo TEXT NOT NULL, payload TEXT NOT NULL, "
                                "estado TEXT NOT NULL, resultado TEXT)")
                self.db.execute("CREATE TABLE IF NOT EXISTS snapshots_operador ("
                                "ruta TEXT PRIMARY KEY, repo TEXT NOT NULL, checkout TEXT NOT NULL)")
                self.db.execute("CREATE TABLE IF NOT EXISTS snapshots_reservados (ruta TEXT PRIMARY KEY)")
                self.db.execute("CREATE TABLE IF NOT EXISTS snapshots_usados ("
                                "ruta TEXT NOT NULL REFERENCES snapshots_operador(ruta) ON DELETE CASCADE, "
                                "tren TEXT NOT NULL, PRIMARY KEY(ruta, tren))")
                self.db.execute("CREATE TABLE IF NOT EXISTS snapshots_lanzamientos ("
                                "ruta TEXT NOT NULL REFERENCES snapshots_operador(ruta) ON DELETE CASCADE, "
                                "tren TEXT NOT NULL, recibo TEXT NOT NULL, PRIMARY KEY(ruta, tren, recibo))")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def transaccion(self, escritura=True):
        self.db.execute("BEGIN IMMEDIATE" if escritura else "BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    @contextmanager
    def candado(self, repo, plazo=None, al_esperar=None):
        """Sin plazo espera lo que haga falta; con plazo lanza CandadoOcupado al vencerlo.

        al_esperar corre una vez, sólo si el candado está tomado al llegar.
        """
        with candado_repo(self.directorio, repo, plazo, al_esperar) as descriptor:
            self.fd_candado = descriptor
            try:
                yield
            finally:
                self.fd_candado = None

    def entregar(self, entrega, ahora, sombra_entrega=None):
        with self.transaccion():
            existente = self.db.execute("SELECT payload FROM requests WHERE recibo=?",
                                       (entrega.recibo,)).fetchone()
            if existente:
                if existente[0] != codificar(entrega):
                    raise ValueError("entrega existente con referencias distintas")
                return entrega.recibo
            self.db.execute("INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?)",
                            (entrega.recibo, entrega.repo, entrega.pr, entrega.head,
                             codificar(entrega), ahora))
            self.db.execute("INSERT INTO entries VALUES (?, ?, ?)",
                            (entrega.recibo, entrega.repo, codificar(Entrada(entrega, ahora))))
            self.evento(entrega.repo, "custodia", ahora, {"recibo": entrega.recibo})
            if sombra_entrega is not None:
                self.evento(entrega.repo, "admision-entrega", ahora, datos(sombra_entrega))
        return entrega.recibo

    def evento(self, repo, tipo, ahora, payload):
        self.db.execute("INSERT INTO events(repo, tipo, instante, payload) VALUES (?, ?, ?, ?)",
                        (repo, tipo, ahora, json.dumps(payload, sort_keys=True)))

    def registrar_juicio_automatico(self, repo, causa, ahora, detalle):
        """Resolución sin decisión humana, como la absolución de un intermitente."""
        self.evento(repo, EVENTO_JUICIO_AUTOMATICO, ahora, dict(detalle, causa=causa))

    def juicios_automaticos(self, repo, causa, desde):
        return self.db.execute(
            "SELECT COUNT(*) FROM events WHERE repo=? AND tipo=? AND instante>=? "
            "AND json_extract(payload, '$.causa')=?",
            (repo, EVENTO_JUICIO_AUTOMATICO, desde, causa)).fetchone()[0]

    def absoluciones(self, repo, ahora):
        """Las absoluciones automáticas de los últimos siete días, de la más antigua a la más nueva."""
        return tuple(dict(json.loads(payload), seq=seq, fecha=fecha_utc(instante))
                     for seq, instante, payload in self.db.execute(
            "SELECT seq, instante, payload FROM events WHERE repo=? AND tipo=? AND instante BETWEEN ? AND ? "
            "ORDER BY seq", (repo, EVENTO_ABSOLUCION, ahora - VENTANA_ABSOLUCION_S, ahora)))

    def absoluciones_recientes(self, repo, ahora):
        conteo = Counter(a["unidad"] for a in self.absoluciones(repo, ahora))
        return tuple(sorted(conteo.items()))

    def estado(self, repo, sombra=False, doble_camino=False, operativo=False, *, historia=False):
        tipo = ("sombra-doble-camino" if doble_camino else "sombra") if sombra else "operativo"
        fila = ultima_foto(self.db, repo, tipo)
        estado, archivo = inicial(repo), {}
        if fila is not None:
            plan = json.loads(fila["payload"])
            archivo = leer_archivo(self.db, fila, plan)
            foto = plan["estado"]
            estado = desde_datos(estado_completo(foto, archivo) if historia else foto)
            if (not sombra and estado.pausa and not estado.tren_pausa
                    and self.recuperacion_activa(repo)):
                estado = self.restaurar_intervencion(estado, fila["seq"], archivo)
        recibos = {e.entrega.recibo for e in estado.entradas}
        recibos.update(ident for campo, ident in archivo if campo == "entradas")
        nuevas = tuple(desde_datos(json.loads(payload)) for recibo, payload in self.db.execute(
            "SELECT recibo, payload FROM entries WHERE repo=? ORDER BY rowid", (repo,))
            if recibo not in recibos)
        if sombra or operativo:
            iniciales = {e.entrega.recibo: e for e in map(desde_datos, admisiones_entrega(self.db, repo))}
            nuevas = tuple(iniciales.get(e.entrega.recibo, e) for e in nuevas)
        return replace(estado, entradas=estado.entradas + nuevas,
                       recuperar_main=self.recuperacion_activa(repo))

    def armado_consumido(self, estado, consumido):
        # Reanudar emite otra clave. Contrastar el ACK con el efecto y su resultado.
        tren = estado.trenes[-1]
        fila = self.db.execute(
            "SELECT e.payload, r.payload FROM effects e JOIN effect_results r USING(clave) "
            "WHERE e.repo=? AND e.clave=?", (estado.repo, consumido)).fetchone()
        if not fila:
            return False
        efecto = desde_datos(json.loads(fila[0]))
        obs = json.loads(fila[1]).get("observacion", {})
        return (efecto.clave == consumido and efecto.tipo == "armar-candidato"
                and efecto.datos == (tren.id,) and obs.get("tren_id") == tren.id
                and desde_datos(obs.get("candidato")) == tren.fase.candidato)

    def primer_avance(self, estado, ahora):
        from dominio import apartados
        for lote in apartados(estado):
            exp = lote.fase.expediente
            if exp and self.db.execute(
                    "UPDATE liberaciones SET avance=? WHERE repo=? AND tren=? AND avance IS NULL",
                    (ahora, estado.repo, lote.id)).rowcount:
                self.evento(estado.repo, "avance-independiente", ahora, {
                    "apartado": lote.id, "tren": estado.trenes[-1].id,
                    "segundos": ahora - exp.detectado})

    def confirmar_liberacion(self, repo, expediente, instante):
        with self.transaccion():
            cambio = self.db.execute("UPDATE liberaciones SET confirmada=? "
                                     "WHERE repo=? AND tren=? AND confirmada IS NULL",
                                     (instante, repo, expediente.tren.id))
            if cambio.rowcount:
                demora = instante - expediente.detectado
                self.evento(repo, "liberacion-confirmada", instante, {
                    "tren": expediente.tren.id, "segundos": demora,
                    "en_plazo": 0 <= demora <= 300, "oferta": expediente.oferta})

    def restaurar_intervencion(self, estado, techo, archivo):
        # Un histórico sin dueño necesita la foto de origen de la intervención.
        # El próximo guardado o latido conserva el resultado.
        from juicios import politica
        operacion = politica(estado.pausa).get("reanudar")
        if operacion == "publicar":
            fases, cierre = (Armado, EsperandoCI), Terminal("REARMAR")
        elif estado.pausa.motivo == "infraestructura" and operacion == "promover":
            fases, cierre = (Promoviendo,), Terminal("ATERRIZADO")
        else:
            return estado
        if any(not isinstance(t.fase, Terminal) for t in estado.trenes):
            return estado
        propietario = None
        for seq, instante, payload in self.db.execute(
                "SELECT seq, instante, payload FROM events WHERE repo=? AND tipo='operativo' "
                "AND seq<=? ORDER BY seq DESC", (estado.repo, techo)):
            anterior = desde_datos(json.loads(payload)["estado"])
            if anterior.pausa != estado.pausa:
                break
            vivo = next((t for t in anterior.trenes if isinstance(t.fase, fases)), None)
            if vivo:
                if propietario and propietario != vivo.id:
                    break
                propietario = vivo.id
            if propietario:
                aparicion = clave("pausa", estado.repo, seq), instante
        if not propietario:
            return estado
        tren = next((t for t in estado.trenes if t.id == propietario), None)
        if not tren and ("trenes", propietario) in archivo:
            tren = desde_datos(json.loads(archivo["trenes", propietario][1]))
            entradas = tuple(desde_datos(json.loads(archivo["entradas", r][1]))
                             for r in tren.recibos if ("entradas", r) in archivo)
            estado = replace(estado, trenes=estado.trenes + (tren,), entradas=estado.entradas + entradas)
        if (tren and tren.fase == cierre and
                set(tren.recibos) <= {e.entrega.recibo for e in estado.entradas}):
            return replace(estado, tren_pausa=propietario, aparicion=aparicion)
        return estado

    def actualizar_proyeccion(self, repo, tren):
        self.db.execute("INSERT INTO trains VALUES (?, ?, ?) ON CONFLICT(id) "
                        "DO UPDATE SET payload=excluded.payload", (tren.id, repo, codificar(tren)))

    def guardar_paso(self, estado, efectos, ahora, consumido=None, fallo_operador=None, *,
                     expediente=None, prelanzadas=(), suites_sin_leer=(), vencimientos=(),
                     cierres_sin_relevo=(), reloj=None, lecturas=None, cuota=None,
                     cancelar_preparacion=False, reconciliacion=None, continuacion=None,
                     apertura=None, eventos=()):
        """Snapshot, proyecciones, outbox y ACK del resultado: un solo COMMIT.

        `continuacion` es (anterior, nueva): la fila tal como se leyó, o None
        si es nueva, y la que queda. `apertura` es (expediente, en_paralelo):
        abre la fila del APARTADO en este mismo COMMIT, o registra por qué no.
        `eventos` son (tipo, payload) del gancho de continuaciones.
        """
        with self.transaccion():
            if continuacion is not None:
                self.guardar_continuacion(estado.repo, *continuacion)
            if reconciliacion:
                self.evento(estado.repo, "promocion-reconciliada", ahora, reconciliacion)
            if cancelar_preparacion:
                obligaciones.invalidar(self.db, estado.repo)
            for lote, hasta in cierres_sin_relevo:
                self.evento(estado.repo, "relevo-boat", ahora, {"lote": lote, "hasta": hasta})
            for tipo, motivo, hasta in vencimientos:
                self.evento(estado.repo, tipo, ahora, {"motivo": motivo, "hasta": hasta})
            for aviso in prelanzadas:
                self.evento(estado.repo, "suite-prelanzada-sin-leer", ahora, aviso)
            for aviso in suites_sin_leer:
                self.evento(estado.repo, "suite-sin-leer", ahora, aviso)
            # entries es custodia inmutable: la sombra también la importa.
            # La continuación operativa completa vive sólo en su evento.
            for tren in estado.trenes:
                self.actualizar_proyeccion(estado.repo, tren)
            for efecto in efectos:
                if efecto.tipo == "registrar-absolucion":
                    self.evento(estado.repo, EVENTO_ABSOLUCION, ahora, json.loads(efecto.datos[1]))
                    continue
                if efecto.tipo == "avisar-conflicto-en-cadena":
                    self.evento(estado.repo, "conflicto-en-cadena-aplazado", ahora,
                                json.loads(efecto.datos[2]))
                if efecto.tipo == "registrar-relanzamiento-automatico":
                    tren_id, numero, limite, detalle, evidencia = efecto.datos
                    self.evento(estado.repo, "relanzamiento-automatico", ahora, {
                        "tren": tren_id, "numero": int(numero), "limite": int(limite),
                        "detalle": detalle, "evidencia": evidencia})
                    continue
                if efecto.tipo in ("lote-relegado", "atasco-sin-aterrizaje"):
                    self.evento(estado.repo, efecto.tipo, ahora, json.loads(efecto.datos[1]))
                    continue
                if efecto.tipo == "resolver-juicio":
                    identificador, resultado, motivo = efecto.datos
                    actualizado = self.db.execute(
                        "UPDATE decisions SET estado=?, resultado=? "
                        "WHERE id=? AND repo=? AND estado='pendiente'",
                        (resultado, json.dumps({"motivo": motivo, "instante": ahora}),
                         identificador, estado.repo))
                    if actualizado.rowcount != 1:
                        raise ValueError("decisión no pendiente")
                    self.evento(estado.repo, "juicio-resuelto", ahora,
                                {"id": identificador, "resultado": resultado, "motivo": motivo})
                    continue
                previo = self.db.execute("SELECT repo, payload FROM effects WHERE clave=?",
                                         (efecto.clave,)).fetchone()
                if previo and tuple(previo) != (estado.repo, codificar(efecto)):
                    raise ValueError("colisión de clave de efecto")
                self.db.execute("INSERT OR IGNORE INTO effects VALUES (?, ?, ?)",
                                (efecto.clave, estado.repo, codificar(efecto)))
                self.db.execute("INSERT OR IGNORE INTO outbox VALUES (?, 'pendiente')",
                                (efecto.clave,))
            if expediente:
                from apartados import diario
                origen = diario(self.db, estado.repo, expediente.tren, consumido)
                if (self.fd_candado is None or not consumido or not origen
                        or origen["identidad"] != expediente.identidad_politica
                        or origen["detectado"] != expediente.detectado):
                    raise ValueError("apartamiento sin diario definitivo")
            if consumido is not None:
                ack = self.db.execute("UPDATE outbox SET estado='completo' WHERE clave=? AND estado='resultado'",
                                      (consumido,))
                if expediente:
                    if ack.rowcount != 1 or self.siguiente_decision(estado.repo):
                        raise ValueError("apartamiento sin ACK exclusivo")
                    self.db.execute("INSERT INTO liberaciones(repo, tren) VALUES (?, ?)",
                                    (estado.repo, expediente.tren.id))
                    self.evento(estado.repo, "diagnostico-apartado", expediente.inconcluso, {
                        "tren": expediente.tren.id, "detectado": expediente.detectado,
                        "inconcluso": expediente.inconcluso, "conjunto": expediente.conjunto,
                        "oferta": expediente.oferta,
                        "politica": expediente.politica, "sha256": expediente.sha256})
                elif ack.rowcount != 1:
                    # Un ACK sin resultado vigente no consume ni fecha nada.
                    consumido = None
            if apertura is not None:
                self.abrir_fila(estado.repo, *apertura, ahora)
            for tipo, payload in eventos:
                self.evento(estado.repo, tipo, ahora, payload)
            if fallo_operador is not None:
                efecto, detalle = fallo_operador
                self._guardar_resultado(estado.repo, efecto, ahora,
                    {"error": {"codigo": "checkout-operador", "detalle": detalle}})
            # Una nueva generación no puede consumir ni recuperar IO de la
            # anterior. El feedback conserva el orden y se drena igualmente.
            from dominio import Armado, Terminal
            from feedback import FEEDBACK
            if (consumido and ack.rowcount == 1 and estado.trenes
                    and isinstance(estado.trenes[-1].fase, Armado)
                    and self.armado_consumido(estado, consumido)):
                self.primer_avance(estado, reloj() if reloj else ahora)
            terminales = {t.id for t in estado.trenes if isinstance(t.fase, Terminal)
                          and t.fase.resultado not in RESULTADOS_CUSTODIA}
            cancelados = []
            pendientes = []
            for fila in self.outbox(estado.repo):
                efecto = desde_datos(json.loads(fila["payload"]))
                if (efecto.tipo not in FEEDBACK and efecto.datos and
                        efecto.datos[0] in terminales):
                    self.db.execute("UPDATE outbox SET estado='cancelado' WHERE clave=?", (efecto.clave,))
                    cancelados.append(efecto.clave)
                else:
                    pendientes.append(efecto)
            if cancelados:
                self.evento(estado.repo, "efectos-cancelados", ahora, {"claves": cancelados})
            obligaciones.consumir(self, estado, ahora, efectos)
            if lecturas:
                lecturas.confirmar(estado=estado, cerradas=cancelados)
                if cuota:
                    lecturas.cuota(cuota)
            if (estado.tren_pausa and estado.pausa and not estado.aparicion
                    and self.recuperacion_activa(estado.repo)):
                origen = self.origen_pausa(estado.repo, estado)
                if origen[1] is not None:
                    estado = replace(estado, aparicion=origen)
            guardar_foto(self.db, self.evento, estado, "operativo", ahora,
                         {"efectos": datos(efectos), "consumido": consumido}, pendientes)

    def estado_operativo_hasta(self, repo, instante):
        fila = ultima_foto(self.db, repo, "operativo", corte=instante, inclusivo=True)
        return inicial(repo) if fila is None else desde_datos(leer_estado(self.db, fila))

    def relevos_boat(self, repo):
        """Vencimiento por lote, o None si su liberación quedó confirmada."""
        relevos = {}
        for fila in self.db.execute(
                "SELECT payload FROM events WHERE repo=? "
                "AND tipo IN ('relevo-boat', 'relevo-boat-liberado') ORDER BY seq", (repo,)):
            payload = json.loads(fila[0])
            relevos[payload["lote"]] = payload.get("hasta")
        return relevos

    def efecto_iniciado(self, repo, clave, evidencia=None):
        """El efecto pasó por iniciar_efecto en algún tick: su IO pudo ocurrir.

        Un efecto fallido pudo no llegar a su IO (falla antes de lanzar). Con
        `evidencia`, sólo cuenta si esa lectura sin red confirma que arrancó.
        """
        fila = self.db.execute(
            "SELECT o.estado FROM effects e JOIN outbox o ON o.clave=e.clave "
            "WHERE e.repo=? AND e.clave=? AND o.estado!='pendiente'", (repo, clave)).fetchone()
        if fila is None:
            return False
        return fila[0] != "fallido" or evidencia is None or evidencia()

    def primer_inicio(self, repo, clave):
        """Secuencia del primer efecto-iniciado de la clave, o None."""
        return self.db.execute(
            "SELECT MIN(seq) FROM events WHERE repo=? AND tipo='efecto-iniciado' "
            "AND json_extract(payload, '$.clave')=?", (repo, clave)).fetchone()[0]

    def outbox(self, repo):
        return [dict(r) for r in self.db.execute(
            "SELECT e.clave, e.payload, o.estado, r.payload AS resultado FROM effects e "
            "JOIN outbox o ON o.clave=e.clave LEFT JOIN effect_results r ON r.clave=e.clave "
            "WHERE e.repo=? AND o.estado NOT IN ('completo', 'cancelado') ORDER BY e.rowid", (repo,))]

    def ultimo_fallo(self, repo, efecto):
        """Fecha el resultado de la fila vigente, nunca el de un IO posterior sin ACK."""
        fila = self.db.execute(
            "SELECT r.payload FROM effects e JOIN outbox o USING(clave) "
            "JOIN effect_results r USING(clave) WHERE e.repo=? AND e.clave=? "
            "AND e.payload=? AND o.estado='fallido'",
            (repo, efecto.clave, codificar(efecto))).fetchone()
        if not fila:
            return None
        evento = self.db.execute(
            "SELECT seq, instante, tipo, payload FROM events WHERE repo=? AND tipo IN "
            "('efecto-iniciado','efecto-resultado','efecto-fallido') "
            "AND json_extract(payload,'$.clave')=? ORDER BY seq DESC LIMIT 1",
            (repo, efecto.clave)).fetchone()
        resultado = json.loads(fila[0])
        if (evento and evento["tipo"] == "efecto-fallido"
                and json.loads(evento["payload"])["resultado"] == resultado):
            posterior = self.db.execute(
                "SELECT 1 FROM events WHERE repo=? AND tipo='operativo' AND seq>? LIMIT 1",
                (repo, evento["seq"])).fetchone()
            return resultado, evento["instante"], bool(posterior)

    def pausa_id(self, repo, estado=None):
        """Identidad de la aparición de una pausa, aun si se repite su texto."""
        return self.origen_pausa(repo, estado)[0]

    def origen_pausa(self, repo, estado=None, *, hasta=None):
        """(identidad, instante) de la aparición de la pausa vigente.

        Una sucesión de ticks pausados conserva la primera secuencia y su instante.
        El instante es None si ningún snapshot operativo la contiene.
        """
        estado = estado or self.estado(repo, operativo=True)
        if estado.pausa is None:
            return "", None
        if estado.aparicion and estado.tren_pausa:
            return estado.aparicion
        actual = firma_pausa(estado)
        identificador = clave("pausa-inicial", repo, datos(actual[0]))
        instante = None
        techo = secuencia_repo(self.db, repo) if hasta is None else hasta
        previo = None
        while techo > 0:
            filas = self.db.execute(
                "SELECT seq, instante, payload FROM events WHERE repo=? AND tipo='operativo' "
                "AND seq<=? ORDER BY seq DESC LIMIT ?", (repo, techo, TRAMO_EVENTOS)).fetchall()
            if not filas:
                break
            for fila in filas:
                bruto = fila["payload"]
                if bruto != previo:
                    anterior = desde_datos(json.loads(bruto)["estado"])
                    if firma_pausa(anterior) != actual:
                        return identificador, instante
                    previo = bruto
                identificador = clave("pausa", repo, fila["seq"])
                instante = fila["instante"]
            techo = filas[-1]["seq"] - 1
        return identificador, instante

    def registrar_decision(self, decision):
        """El llamador conserva el flock; sólo datos, ningún efecto externo."""
        with self.transaccion():
            self.db.execute("INSERT INTO decisions VALUES (?, ?, ?, 'pendiente', NULL)",
                            (decision.id, decision.repo, codificar(decision)))
            self.evento(decision.repo, "juicio-registrado", decision.instante, datos(decision))

    def decisiones(self, repo):
        return [{"decision": json.loads(r["payload"]), "estado": r["estado"],
                 "resultado": json.loads(r["resultado"]) if r["resultado"] else None}
                for r in self.db.execute("SELECT * FROM decisions WHERE repo=? ORDER BY rowid", (repo,))]

    def siguiente_decision(self, repo):
        fila = self.db.execute("SELECT payload FROM decisions WHERE repo=? AND estado='pendiente' "
                               "ORDER BY rowid LIMIT 1", (repo,)).fetchone()
        return desde_datos(json.loads(fila[0])) if fila else None

    def existe_tabla(self, nombre):
        return self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                               (nombre,)).fetchone() is not None

    def recuperacion_activa(self, repo):
        """recuperar_main del repo: la del tick en curso o la del último tick que la tuvo."""
        explicita = getattr(self, "recuperar", {}).get(repo)
        if explicita is not None:
            return explicita
        return self.existe_tabla("recuperacion_repos") and self.db.execute(
            "SELECT 1 FROM recuperacion_repos WHERE repo=?", (repo,)).fetchone() is not None

    def fijar_recuperacion(self, repo, activa):
        """Sólo un tick con la opción encendida sube el ledger al escritor v3."""
        if not hasattr(self, "recuperar"):
            self.recuperar = {}
        self.recuperar[repo] = activa
        if not activa and not self.existe_tabla("recuperacion_repos"):
            return
        with nullcontext() if self.db.in_transaction else self.transaccion():
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if activa and not capacidades(version) & RECUPERACION:
                actualizar_escritor(self.db, version, capacidades(version) | RECUPERACION)
            if activa:
                self.db.execute("INSERT OR IGNORE INTO recuperacion_repos VALUES (?)", (repo,))
            else:
                self.db.execute("DELETE FROM recuperacion_repos WHERE repo=?", (repo,))

    def bajar_recuperacion(self):
        """Quita el bit de recuperación: 34 vuelve a 24 y 54 a 44. None, o el motivo que lo impide.

        No pierde filas: quita de las fotos los campos que main no lee y
        borra sólo las tablas de la recuperación, que deben estar vacías.
        """
        with self.transaccion():
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if not capacidades(version) & RECUPERACION:
                return None
            if formato(version) != formato(VERSION_ACTUAL):
                return "compacta el ledger antes de bajar"
            fila = self.db.execute("SELECT repo FROM recuperacion_main").fetchone()
            if fila:
                return f"{fila[0]}: relectura de main pendiente"
            for repo, in self.db.execute("SELECT DISTINCT repo FROM event_rows "
                                         "WHERE tipo='operativo'").fetchall():
                estado = self.estado(repo, operativo=True)
                if estado.pausa_diferida or (estado.pausa and estado.tren_pausa):
                    return f"{repo}: pausa con tren dueño pendiente"
            campos = [f"$.estado.{c}" for c in CAMPOS_SOLO_V3]
            filtro = " OR ".join(f"json_extract(payload, '{c}') IS NOT NULL" for c in campos)
            limpias = self.db.execute(
                f"SELECT seq, json_remove(payload, {', '.join('?' * len(campos))}) FROM events "
                f"WHERE typeof(payload)='text' AND CASE WHEN json_valid(payload) THEN ({filtro}) ELSE 0 END",
                campos).fetchall()
            for seq, limpia in limpias:
                bruto = limpia.encode("utf-8")
                self.db.execute(
                    "INSERT INTO event_payloads(payload, tamano, tipo, prefijo, sufijo) "
                    "VALUES (sqlar_compress(?), ?, 'text', ?, ?)",
                    (bruto, len(bruto), bruto[:32], bruto[-32:]))
                self.db.execute("UPDATE event_rows SET payload_id=last_insert_rowid() WHERE seq=?", (seq,))
            self.db.execute("DROP TABLE IF EXISTS recuperacion_repos")
            self.db.execute("DROP TABLE IF EXISTS recuperacion_main")
            actualizar_escritor(self.db, version, capacidades(version) & ~RECUPERACION)
        return None

    def subir_continuaciones(self):
        """Sólo un tick con continuar_diagnosticos encendida sube el ledger al bit de continuaciones.

        Un ledger ya subido recibe las reglas vigentes si las suyas difieren;
        con las vigentes, no escribe.
        """
        if self.existe_tabla("continuaciones") and not reglas_desfasadas(self.db):
            return
        with nullcontext() if self.db.in_transaction else self.transaccion():
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if not capacidades(version) & CONTINUACIONES:
                actualizar_escritor(self.db, version, capacidades(version) | CONTINUACIONES)
            else:
                crear_continuaciones(self.db)

    def bajar_continuaciones(self, ahora):
        """Quita el bit de continuaciones: 44 vuelve a 24 y 54 a 34. None, o el motivo que lo impide.

        Sólo baja si cdef1dc3 sabe leer todo lo que queda: ninguna continuación
        abrió nunca un lote. Copia las filas, todas del intento 0, a un evento
        y borra la tabla.
        """
        with self.transaccion():
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if not capacidades(version) & CONTINUACIONES:
                return None
            filas = self.db.execute("SELECT repo, estado, payload FROM continuaciones ORDER BY rowid").fetchall()
            for repo, estado, payload in filas:
                if estado == "en-curso":
                    return f"{repo}: continuación en curso"
                if len(json.loads(payload)["intentos"]) > 1:
                    return f"{repo}: una continuación ya abrió un lote"
            # Toda tabla o vista con payload: fotos, archivo, outbox, obligaciones.
            # event_payloads guarda bytes comprimidos; su texto se lee por events.
            tablas = self.db.execute(
                "SELECT m.name, EXISTS (SELECT 1 FROM pragma_table_info(m.name) c WHERE c.name='repo') "
                "FROM sqlite_master m WHERE m.type IN ('table', 'view') "
                "AND m.name NOT IN ('continuaciones', 'event_payloads') "
                "AND EXISTS (SELECT 1 FROM pragma_table_info(m.name) c WHERE c.name='payload')").fetchall()
            for tabla, con_repo in tablas:
                columna = "repo" if con_repo else "NULL"
                for repo, payload in self.db.execute(
                        f"SELECT {columna}, payload FROM \"{tabla}\" "
                        "WHERE typeof(payload)='text' AND "
                        "(instr(payload, '\"CONTINUADO\"') OR instr(payload, '\"continua\"'))"):
                    try:
                        valor = json.loads(payload)
                    except ValueError:
                        continue
                    if marca_continuacion(valor):
                        # Una tabla sin repo, como effect_results, se nombra a sí misma.
                        return f"{repo or tabla}: el ledger guarda una continuación que main no lee"
            por_repo = {}
            for repo, _, payload in filas:
                por_repo.setdefault(repo, []).append(json.loads(payload))
            for repo, copias in por_repo.items():
                self.evento(repo, "continuaciones-bajadas", ahora, {"filas": copias})
            self.db.execute("DROP TABLE continuaciones")
            actualizar_escritor(self.db, version, capacidades(version) & ~CONTINUACIONES)
        return None

    def continuaciones(self, repo):
        """Filas no cerradas del repo, en orden de creación. Sin el bit de continuaciones no hay ninguna."""
        if not self.existe_tabla("continuaciones"):
            return ()
        return tuple(desde_datos(json.loads(fila[0])) for fila in self.db.execute(
            "SELECT payload FROM continuaciones WHERE repo=? AND estado!='cerrada' ORDER BY rowid",
            (repo,)))

    def apertura(self, repo, conjunto):
        """(vuelta, anterior) de la fila que abriría el (repo, conjunto), en una sola lectura.

        vuelta cuenta las filas que el conjunto ya tiene, cerradas incluidas, y
        anterior es la de la vuelta - 1 (None en la vuelta 0). Quien abre las lee
        antes de guardar_paso; el disparador de alta vuelve a contar y a comparar
        la herencia dentro del INSERT y deshace el paso si otro abrió entre medio.
        """
        if not self.existe_tabla("continuaciones"):
            return 0, None
        vuelta, payload = self.db.execute(
            "SELECT n, (SELECT payload FROM continuaciones WHERE repo=? AND conjunto=? "
            "AND json_extract(payload, '$.vuelta') = n - 1) "
            "FROM (SELECT count(*) AS n FROM continuaciones WHERE repo=? AND conjunto=?)",
            (repo, conjunto, repo, conjunto)).fetchone()
        return vuelta, None if payload is None else desde_datos(json.loads(payload))

    def abrir_fila(self, repo, exp, en_paralelo, ahora):
        """La fila de un APARTADO, dentro del COMMIT que lo guarda. None, o el motivo sin fila.

        apertura, abrir_continuacion y el INSERT van en la misma transacción
        (pendiente 1 de U3). Si la fila no se abre, el APARTADO conserva la
        custodia y el evento continuacion-sin-fila guarda el motivo: el tick
        no lo vuelve a intentar, y de ahí se sale por juicio.
        """
        fase = exp.tren.fase
        vuelta, anterior = self.apertura(repo, exp.conjunto)
        mismo = anterior is not None and anterior.intentos[-1].tren == exp.tren.id
        if anterior is not None and anterior.estado != "cerrada":
            motivo = "conjunto-con-fila-abierta"
        elif anterior is not None and not mismo and sin_saldo(anterior.tope_s - anterior.gastado_s,
                                                              anterior.tope_s):
            motivo = "presupuesto-de-conjunto-agotado"
        elif not mismo and not (isinstance(fase, Diagnosticando) and math.isfinite(fase.presupuesto_s)
                                and fase.presupuesto_s > 0):
            motivo = "diagnostico-sin-presupuesto"
        else:
            try:
                # El tope de la vuelta 0 es el del presupuesto con que se diagnosticó.
                fila = abrir_continuacion(repo, exp, en_paralelo, "producto", vuelta=vuelta,
                                          anterior=anterior, presupuesto_s=getattr(fase, "presupuesto_s", 0))
            except ValueError as exc:
                motivo = "apertura-rechazada: " + str(exc)
            else:
                self.guardar_continuacion(repo, None, fila)
                return None
        self.evento(repo, EVENTO_SIN_FILA, ahora,
                    {"tren": exp.tren.id, "conjunto": exp.conjunto, "motivo": motivo})
        return motivo

    def sin_fila(self, repo):
        """Ids de los APARTADO que quedaron sin fila; el gancho no vuelve a abrirlas."""
        return {fila[0] for fila in self.db.execute(
            "SELECT json_extract(payload, '$.tren') FROM events WHERE repo=? AND tipo=?",
            (repo, EVENTO_SIN_FILA))}

    def guardar_continuacion(self, repo, anterior, nueva):
        """Dentro del COMMIT de guardar_paso. Compara y sustituye: otro ejecutor deshace el paso entero."""
        if not self.existe_tabla("continuaciones"):
            raise ValueError("continuación sin el escritor de continuaciones")
        # Quien escribe una fila la escribe con sus reglas, aunque ningún
        # tick con la opción encendida las haya puesto todavía.
        instalar_reglas(self.db)
        if (not isinstance(nueva, Continuacion) or nueva.version != VERSION_CONTINUACION
                or nueva.repo != repo or not nueva.intentos
                or anterior is not None and id_fila_continuacion(anterior) != id_fila_continuacion(nueva)):
            raise ValueError("continuación discordante")
        valores = (nueva.repo, nueva.conjunto, nueva.estado, nueva.intentos[-1].tren, codificar(nueva))
        if anterior is None:
            self.db.execute("INSERT INTO continuaciones VALUES (?, ?, ?, ?, ?, ?)",
                            (id_fila_continuacion(nueva), *valores))
            return
        cambio = self.db.execute(
            "UPDATE continuaciones SET repo=?, conjunto=?, estado=?, tren=?, payload=? "
            "WHERE id=? AND payload=?", (*valores, id_fila_continuacion(nueva), codificar(anterior)))
        if cambio.rowcount != 1:
            raise ValueError("continuación cambiada por otro ejecutor")

    def recuperacion_main(self, repo):
        if not self.existe_tabla("recuperacion_main"):
            return None
        fila = self.db.execute("SELECT payload FROM recuperacion_main WHERE repo=?", (repo,)).fetchone()
        return json.loads(fila[0]) if fila else None

    def guardar_recuperacion(self, repo, registro):
        if registro is None:
            self.db.execute("DELETE FROM recuperacion_main WHERE repo=?", (repo,))
        else:
            self.db.execute("INSERT OR REPLACE INTO recuperacion_main VALUES (?, ?)",
                            (repo, json.dumps(registro)))

    def sustituir_lectura(self, repo, esperado, nuevo):
        # La lectura y comparación se hacen con el escritor adquirido. Una
        # reapertura idéntica en el mismo segundo también cambia de versión.
        with nullcontext() if self.db.in_transaction else self.transaccion():
            if self.recuperacion_main(repo) != esperado:
                raise ValueError("versión de recuperación obsoleta")
            if nuevo:
                nuevo = dict(nuevo, version=uuid.uuid4().hex)
            self.guardar_recuperacion(repo, nuevo)
            return nuevo

    def armado_valido(self, repo, tren_id, llave):
        if llave == clave("armar", tren_id):
            return True
        ordenes = self.db.execute(
            "SELECT id FROM decisions WHERE repo=? AND estado='aplicada' "
            "AND json_extract(payload,'$.tren')=? AND json_extract(payload,'$.decision')='reanudar' "
            "AND json_extract(payload,'$.pausa.motivo')='candidato-no-corresponde'", (repo, tren_id))
        return any(llave == clave("armar-candidato", tren_id, orden[0]) for orden in ordenes)

    def armados_resueltos(self, estado, claves):
        if not claves:
            return
        repo = estado.repo
        trenes = {t.id: t for t in estado.trenes}
        entradas = {e.entrega.recibo: e.entrega for e in estado.entradas}
        for llave in claves:
            fila = self.db.execute(
                "SELECT e.payload, o.estado, r.payload FROM effects e JOIN outbox o USING(clave) "
                "LEFT JOIN effect_results r USING(clave) WHERE e.repo=? AND e.clave=?",
                (repo, llave)).fetchone()
            if not fila:
                continue
            efecto = desde_datos(json.loads(fila[0]))
            if (efecto.tipo != "armar-candidato" or efecto.clave != llave or len(efecto.datos) != 1
                    or not self.armado_valido(repo, efecto.datos[0], llave)):
                continue
            tren = trenes.get(efecto.datos[0])
            if not tren:
                continue
            if fila[1] == "cancelado" and isinstance(tren.fase, Terminal):
                yield llave
            elif fila[1] in ("resultado", "completo") and fila[2]:
                try:
                    obs = json.loads(fila[2])["observacion"]
                    if obs["tren_id"] != tren.id:
                        continue
                    candidato = desde_datos(obs.get("candidato"))
                    conflicto = desde_datos(obs.get("conflicto_cadena"))
                    miembros = tuple((entradas[r].pr, entradas[r].head) for r in tren.recibos)
                    if (isinstance(conflicto, ConflictoCadena) and conflicto.pr in dict(miembros)
                            or isinstance(candidato, Candidato) and isinstance(tren.fase, Congelado)
                            and candidato.B == tren.fase.B and
                            tuple((pr, h) for pr, h, _ in candidato.eslabones) == miembros):
                        yield llave
                except (KeyError, TypeError, ValueError):
                    continue

    def renovar_tick(self, estado, ahora):
        # No proyectar efectos ni consumir resultados al informar vitalidad.
        with nullcontext() if self.db.in_transaction else self.transaccion():
            pendientes = [desde_datos(json.loads(f["payload"])) for f in self.outbox(estado.repo)]
            guardar_foto(self.db, self.evento, estado, "operativo", ahora,
                         {"efectos": datos(()), "consumido": None}, pendientes)

    def reabrir_lectura(self, repo, ahora):
        registro = self.recuperacion_main(repo)
        from vigencia import necesidades
        if (not registro or not registro["retenida"] or
                any(n["causa"] == "identidad-discordante" for n in necesidades(registro))):
            return False
        anterior = registro.copy()
        registro.update(retenida=False, proxima=max(ahora, registro.get("cuota_hasta", 0)),
                        relecturas=0, salida="releer main")
        with self.transaccion():
            registro = self.sustituir_lectura(repo, anterior, registro)
            self.evento(repo, "relectura-solicitada", ahora, registro)
        return True

    def iniciar_efecto(self, repo, efecto, ahora, *, limpiar_resultado=False):
        # Durable antes del IO: tras una muerte se reconcilia antes del paso.
        with self.transaccion():
            self.db.execute("UPDATE outbox SET estado='ejecutando' WHERE clave=?", (efecto.clave,))
            if limpiar_resultado:
                self.db.execute("DELETE FROM effect_results WHERE clave=?", (efecto.clave,))
            self.evento(repo, "efecto-iniciado", ahora, {"clave": efecto.clave})

    def registrar_efecto(self, repo, efecto, ahora, resultado, completo=False,
                         sin_consumo=False, *, lecturas=None, base_leida=False):
        """Feedback cierra directamente: no produce observación para el reductor."""
        with self.transaccion():
            self._guardar_resultado(repo, efecto, ahora, resultado, completo, sin_consumo)
            if lecturas and efecto.tipo == "armar-candidato" and (completo or base_leida):
                lecturas.confirmar(acreditadas={("armado", efecto.clave)})

    def _guardar_resultado(self, repo, efecto, ahora, resultado, completo=False,
                           sin_consumo=False):
        self.db.execute("INSERT INTO effect_results VALUES (?, ?) ON CONFLICT(clave) "
                        "DO UPDATE SET payload=excluded.payload",
                        (efecto.clave, json.dumps(resultado, sort_keys=True)))
        self.db.execute("UPDATE outbox SET estado=? WHERE clave=?",
                        (("completo" if sin_consumo else "resultado")
                         if completo else "fallido", efecto.clave))
        self.evento(repo, "efecto-resultado" if completo else "efecto-fallido", ahora,
                    {"clave": efecto.clave, "resultado": resultado})

    def sombra(self, estado, efectos, ahora, doble_camino=False):
        # Only the event is committed. No operational trains/effects/outbox rows.
        # Its tagged snapshot feeds the next shadow tick and preserves admissions.
        plan = {"estado": datos(estado), "efectos": datos(efectos)}
        with self.transaccion():
            guardar_foto(self.db, self.evento, estado,
                         "sombra-doble-camino" if doble_camino else "sombra", ahora, plan)
        return plan

    def leer_ultimos_eventos(self, repo):
        """Captura la cola dentro de la transacción y difiere su reconstrucción."""
        filas = self.db.execute(
                "SELECT seq, repo, tipo, instante, payload FROM events "
                "WHERE repo=? ORDER BY seq DESC LIMIT 10", (repo,)).fetchall()
        filas.reverse()
        return eventos_recientes(filas, cambios_archivo(self.db, repo, filas))

    def ultimos_eventos(self, repo):
        lectura = nullcontext() if self.db.in_transaction else self.transaccion(escritura=False)
        with lectura:
            eventos = self.leer_ultimos_eventos(repo)
        return list(eventos)


def eventos_recientes(filas, cambios):
    for evento in reversed(list(eventos_completos(((filas, cambios),)))):
        del evento["repo"]
        yield evento


def firma_pausa(estado):
    """(pausa, tren pausado): lo que distingue una aparición de pausa de otra."""
    from juicios import tren_pausado
    tren = tren_pausado(estado)
    pausa = estado.pausa
    if pausa and pausa.motivo == "manual":
        pausa = replace(pausa, hasta=None)
    return (pausa, tren.id if tren else None)


def admisiones_entrega(db, repo):
    for raw, in db.execute(
            "SELECT payload FROM events WHERE repo=? AND tipo='admision-entrega' ORDER BY seq", (repo,)):
        yield json.loads(raw)


@contextmanager
def conectar_lectura(directorio=None, *, timeout=5.0):
    raiz = Path(directorio) if directorio is not None else directorio_estado()
    ruta = (raiz / "ledger.sqlite3").resolve()
    with closing(conectar_ledger(ruta.as_uri() + "?mode=ro", uri=True, timeout=timeout)) as db:
        db.row_factory = sqlite3.Row
        yield db


@contextmanager
def transaccion_lectura(db):
    db.execute("BEGIN")
    try:
        if db.execute("PRAGMA user_version").fetchone()[0] not in Ledger.VERSIONES:
            raise ValueError("versión de ledger no soportada")
        yield db
    finally:
        db.execute("ROLLBACK")


@contextmanager
def lectura_medicion(directorio=None, *, timeout=5.0):
    """SQLite mode=ro: sin mkdir, migraciones, candado ni pragmas de escritura."""
    with conectar_lectura(directorio, timeout=timeout) as db, transaccion_lectura(db):
        yield db


TRAMO_EVENTOS = 8


def secuencia_repo(db, repo):
    return db.execute("SELECT coalesce(max(seq), 0) FROM events WHERE repo=?", (repo,)).fetchone()[0]


class EventosHistoria:
    """Prefijo reiterable, capturado junto a las otras filas del informe."""

    def __init__(self, db, repo, directorio, *, filtro="", args=(), carriles=(), previo=0,
                 columnas="*", plazo=None):
        self.repo = repo
        self.directorio = (Path(directorio) if directorio is not None else directorio_estado()).resolve()
        self.filtro = filtro
        self.args = args
        self.columnas = columnas
        self.plazo = plazo
        self.techo = secuencia_repo(db, repo)
        self.piso = previo if previo <= self.techo else 0
        self.carriles = carriles if carriles and existe_archivo(db) else ()
        self.comprimidos = (columnas == "*" and formato(db.execute("PRAGMA user_version").fetchone()[0]) >= 3
                            and db.execute("PRAGMA encoding").fetchone()[0] == "UTF-8")

    def tramos(self):
        # Se reutiliza la conexión y sus sentencias. Cada tramo suelta el
        # candado SQLite antes de expandir payloads o entregar filas.
        with conectar_lectura(self.directorio) as db:
            yield from self.leer_tramos(db)

    def leer_tramos(self, db):
        piso = self.piso
        rango = " FROM events WHERE repo=? AND seq>? AND seq<=?"
        consulta = "SELECT " + self.columnas + rango
        if self.comprimidos:
            consulta = ("SELECT * FROM (SELECT e.seq, e.repo, e.tipo, e.instante, e.payload_id, "
                        "p.payload, p.tamano, p.tipo AS tipo_payload "
                        "FROM event_rows e CROSS JOIN event_payloads p ON p.id=e.payload_id) "
                        "WHERE repo=? AND seq>? AND seq<=?")

        @lru_cache(maxsize=8)
        def recuperar(ident, payload, tamano, tipo):
            return descomprimir_payload(payload, tamano, tipo)

        acotar_archivo = bool(self.carriles and self.filtro)
        while piso < self.techo:
            if self.plazo is not None:
                db.execute(f"PRAGMA busy_timeout={int(self.plazo() * 1000)}")
            with transaccion_lectura(db):
                techo = self.techo
                if acotar_archivo:
                    # También acota los límites que caen entre dos fotos
                    # seleccionadas, aun cuando un tramo entero quede fuera.
                    techo, = db.execute(
                        "SELECT max(seq) FROM (SELECT seq" + rango + " ORDER BY seq LIMIT ?)",
                        (self.repo, piso, techo, TRAMO_EVENTOS)).fetchone()
                    if techo is None:
                        return
                filas = db.execute(
                    consulta + " " + self.filtro + " ORDER BY seq LIMIT ?",
                    (self.repo, piso, techo, *self.args, TRAMO_EVENTOS)).fetchall()
                if not filas and not acotar_archivo:
                    return
                ultimo = techo if acotar_archivo else filas[-1]["seq"]
                # Un tick posterior sólo puede abrir o cerrar un intervalo
                # en su propia seq. El prefijo fijado conserva su proyección.
                cambios = (limites_archivo(db, self.repo, self.carriles, piso, ultimo)
                           if self.carriles else ())
            if self.comprimidos:
                filas = (dict(seq=seq, repo=repo, tipo=tipo, instante=instante,
                              payload=recuperar(ident, payload, tamano, tipo_payload))
                         for seq, repo, tipo, instante, ident, payload, tamano, tipo_payload in filas)
            yield filas, cambios
            piso = ultimo

    def __iter__(self):
        if self.carriles:
            return eventos_completos(self.tramos())
        return (fila if self.comprimidos else dict(fila) for filas, _ in self.tramos() for fila in filas)


def eventos_en_orden(filas):
    # Los proyectores puros también admiten filas desordenadas de otros orígenes.
    return filas if isinstance(filas, EventosHistoria) else sorted(filas, key=lambda f: f["seq"])


def filas_medicion(repo, directorio=None):
    with lectura_medicion(directorio) as db:
        requests = db.execute(
            "SELECT * FROM requests WHERE repo=? ORDER BY recibida, recibo", (repo,)).fetchall()
        events = EventosHistoria(db, repo, directorio, carriles=TIPOS_FOTO)
    return [dict(r) for r in requests], events


def efectos_en_ejecucion(repo):
    with lectura_medicion(timeout=1.0) as db:
        return [desde_datos(json.loads(fila[0])) for fila in db.execute(
            "SELECT e.payload FROM effects e JOIN outbox o ON o.clave=e.clave "
            "WHERE e.repo=? AND o.estado='ejecutando'", (repo,))]


@contextmanager
def filas_latencia(repo, hasta, directorio=None):
    with lectura_medicion(directorio) as db:
        requests = db.execute(
            "SELECT recibo, repo, pr, head, recibida FROM requests WHERE repo=? AND recibida < ?",
            (repo, hasta)).fetchall()
        events = EventosHistoria(db, repo, directorio,
                                 filtro="AND tipo IN ('operativo', 'lote-relegado') AND instante<?",
                                 args=(hasta,), carriles=("operativo",))
        effects = db.execute(
            "SELECT repo, payload FROM effects WHERE repo=? AND payload LIKE '%\"devolver\"%'",
            (repo,)).fetchall()
    yield iter(requests), iter(events), iter(effects)


def filas_pausas(repo, desde, hasta, directorio=None):
    """Sólo la pausa de cada tick: json_extract evita decodificar el estado completo."""
    with lectura_medicion(directorio) as db:
        eventos = EventosHistoria(
            db, repo, directorio, args=(desde - 86400, hasta),
            filtro="AND instante >= ? AND instante < ? AND tipo IN "
                   "('operativo', 'juicio-registrado', 'relanzamiento-automatico', "
                   "'lote-relegado', 'intermitente-absuelto')",
            columnas="seq, instante, tipo, CASE tipo "
                     "WHEN 'operativo' THEN json_extract(payload, '$.estado.pausa') "
                     "WHEN 'juicio-registrado' THEN json_extract(payload, '$.decision') "
                     "ELSE tipo END AS valor")
    filas, juicios, automaticos = [], [], []
    destinos = {"operativo": filas, "juicio-registrado": juicios}
    for fila in eventos:
        destinos.get(fila["tipo"], automaticos).append((fila["instante"], fila["valor"]))
    return filas, juicios, automaticos


def filas_fases(repo, directorio=None):
    with lectura_medicion(directorio) as db:
        events = EventosHistoria(db, repo, directorio, filtro="AND tipo IN "
                                 "('operativo', 'efecto-iniciado', 'efecto-resultado')")
        effects = [dict(r) for r in db.execute(
            "SELECT * FROM effects WHERE repo=?", (repo,))]
    return events, effects
