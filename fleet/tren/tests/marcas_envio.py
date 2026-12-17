"""Lectura de las marcas de envío de N para las pruebas portadas de Q.

Q guardaba una fila por intento en `promociones`. N guarda la última marca en
`obligaciones` y cada transición como evento `obligacion`. Una prueba lee aquí
el último estado de cada intento (clave del efecto promover) en orden.
"""
import json


def marcas(ledger, repo, tren=None):
    """[(clave, estado)] por intento; estado de N: posible, omitido, rechazado, aceptado, incierto."""
    finales = {}
    for payload, in ledger.db.execute(
            "SELECT payload FROM events WHERE repo=? AND tipo='obligacion' "
            "AND json_extract(payload,'$.tipo')='envio' ORDER BY seq", (repo,)):
        marca = json.loads(payload)
        if tren is None or marca["identidad"] == tren:
            finales[(marca["identidad"], marca["intento"])] = (marca["clave"], marca["estado"])
    return [finales[k] for k in sorted(finales)]


def estados(ledger, repo, tren=None):
    return [estado for _, estado in marcas(ledger, repo, tren)]


def olvidar(ledger, repo, clave=None):
    """Como un ledger sin marca durable: retira la obligación vigente del envío."""
    filas = ledger.db.execute("SELECT identidad, payload FROM obligaciones WHERE repo=? AND tipo='envio'",
                              (repo,)).fetchall()
    for identidad, payload in filas:
        if clave is None or json.loads(payload)["clave"] == clave:
            ledger.db.execute("DELETE FROM obligaciones WHERE repo=? AND tipo='envio' AND identidad=?",
                              (repo, identidad))


def como_historico(ledger, repo):
    """Lo que deja la migración desde un ledger sin obligaciones (e374dbe7).

    obligaciones.instalar siembra `importar` para cada tren en Promoviendo y no
    hay marca de envío; equivale a borrar `promociones` en las pruebas de Q.
    """
    olvidar(ledger, repo)
    ledger.db.execute("INSERT OR IGNORE INTO obligaciones SELECT repo,'importar',id,'{}' FROM trains "
                      "WHERE repo=? AND json_extract(payload,'$.fase._tipo')='Promoviendo'", (repo,))


def ultimo(ledger, repo, tren=None):
    """Estado de la última marca, o None si ningún intento abrió el envío."""
    todas = estados(ledger, repo, tren)
    return todas[-1] if todas else None


# Estados de N que corresponden a cada marca de Q.
SIN_ENVIO = (None, "omitido")          # Q: preparado
ENVIO_POSIBLE = ("posible", "incierto")  # Q: posible


def promovidas(ledger, repo):
    """Claves de los efectos promover en orden: las filas que Q guardaba en `promociones`."""
    return [clave for clave, in ledger.db.execute(
        "SELECT clave FROM effects WHERE repo=? AND json_extract(payload,'$.tipo')='promover' "
        "ORDER BY rowid", (repo,))]


def vigentes(ledger, repo):
    """Obligaciones `envio` vigentes por tren (lo que N consulta antes de abrir otro envío)."""
    return {identidad: json.loads(payload) for identidad, payload in ledger.db.execute(
        "SELECT identidad, payload FROM obligaciones WHERE repo=? AND tipo='envio'", (repo,))}


def forzar(ledger, repo, estado):
    """Reescribe el estado de la marca vigente: el ledger que deja una muerte en ese punto."""
    cambiadas = ledger.db.execute(
        "UPDATE obligaciones SET payload=json_set(payload,'$.estado',?) WHERE repo=? AND tipo='envio'",
        (estado, repo)).rowcount
    if not cambiadas:
        raise AssertionError("sin marca de envío que forzar")
