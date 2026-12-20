"""Esquema de eventos compartido por un ledger nuevo y la migración."""

import sqlite3

from sqlar import _sqlar_uncompress, registrar_sqlar


# El dígito bajo conserva el formato físico. Un escritor anterior rechaza
# las versiones con obligaciones incluso si la política está apagada.
VERSION_ESCRITOR = 20
VERSION_ACTUAL = VERSION_ESCRITOR + 4
# Desde el escritor v2, la decena es 2 más una máscara de capacidades. Cada
# bit lo sube sólo un tick con su política encendida y lo baja sólo su orden
# `pao-tren ledger bajar-*`. Un programa que no conoce un bit no abre el ledger.
RECUPERACION = 1  # recuperar_main: decenas 3 y 5
CONTINUACIONES = 2  # continuar_diagnosticos: decenas 4 y 5
VERSION_ESCRITOR_V3 = VERSION_ESCRITOR + 10 * RECUPERACION


def formato(version):
    return version % 10


def capacidades(version):
    return max(version // 10 - VERSION_ESCRITOR // 10, 0)


def conectar_ledger(ruta, **opciones):
    db = sqlite3.connect(ruta, **opciones)
    try:
        registrar_sqlar(db)
    except BaseException:
        db.close()
        raise
    return db


def descomprimir_payload(payload, tamano, tipo):
    """Recupera el valor de la vista events para un ledger UTF-8."""
    bruto = _sqlar_uncompress(payload, tamano)
    return bruto.decode("utf-8") if tipo == "text" else bruto


def crear_eventos(db):
    """Almacena bytes y conserva el tipo y la afinidad de inserción de events."""
    tipo = "CASE typeof(NEW.payload) WHEN 'blob' THEN 'blob' ELSE 'text' END"
    blob = ("CAST(CASE typeof(NEW.payload) WHEN 'blob' THEN NEW.payload "
            "ELSE CAST(NEW.payload AS TEXT) END AS BLOB)")
    # En algunas versiones de SQLite, substr de un BLOB vacío devuelve NULL.
    prefijo = f"coalesce(substr({blob}, 1, 32), X'')"
    sufijo = f"coalesce(substr({blob}, -32), X'')"
    # El índice acota los candidatos por los bytes originales. La comparación
    # completa distingue incluso los valores con el mismo prefijo y sufijo.
    buscar = f"""SELECT id FROM event_payloads
        WHERE tipo = {tipo} AND tamano = length({blob})
          AND prefijo = {prefijo} AND sufijo = {sufijo}
          AND sqlar_uncompress(payload, tamano) = {blob}"""
    for sql in (
        """CREATE TABLE event_payloads (
            id INTEGER PRIMARY KEY, payload BLOB NOT NULL, tamano INTEGER NOT NULL,
            tipo TEXT NOT NULL, prefijo BLOB NOT NULL, sufijo BLOB NOT NULL)""",
        "CREATE INDEX event_payloads_huella ON event_payloads(tipo, tamano, prefijo, sufijo)",
        "CREATE TABLE event_rows (seq INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, "
        "tipo TEXT NOT NULL, instante REAL NOT NULL, payload_id INTEGER NOT NULL "
        "REFERENCES event_payloads(id))",
        "CREATE INDEX event_rows_repo ON event_rows(repo, seq)",
        """CREATE VIEW events AS
            SELECT e.seq, e.repo, e.tipo, e.instante,
                CASE p.tipo WHEN 'text' THEN CAST(sqlar_uncompress(p.payload, p.tamano) AS TEXT)
                    ELSE sqlar_uncompress(p.payload, p.tamano) END AS payload
            FROM event_rows e CROSS JOIN event_payloads p WHERE p.id=e.payload_id""",
        f"""CREATE TRIGGER events_insertar INSTEAD OF INSERT ON events BEGIN
            INSERT INTO event_payloads(payload, tamano, tipo, prefijo, sufijo)
                SELECT sqlar_compress({blob}), length({blob}), {tipo}, {prefijo}, {sufijo}
                WHERE NOT EXISTS ({buscar});
            INSERT INTO event_rows(seq, repo, tipo, instante, payload_id)
                VALUES (NEW.seq, NEW.repo, NEW.tipo, NEW.instante, ({buscar}));
        END""",
    ):
        db.execute(sql)
