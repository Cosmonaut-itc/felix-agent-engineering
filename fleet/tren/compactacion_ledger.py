"""Conversión explícita del ledger local al almacenamiento deduplicado."""

from contextlib import closing
from hashlib import sha256
import sqlite3
from tempfile import TemporaryDirectory

from almacenamiento_eventos import crear_eventos
from ledger import Ledger, candado_programa, directorio_estado, lectura_medicion


# sqlite3 empezó a exportar los códigos de SQLite en Python 3.11.
CODIGOS_OCUPADO = (5, 6)  # SQLITE_BUSY, SQLITE_LOCKED


class LedgerOcupado(Exception):
    """SQLite no pudo tomar un candado dentro del plazo."""


def estimar(db):
    """Cuenta bytes lógicos de payload; conserva sólo huellas y secuencias en memoria."""
    if db.execute("PRAGMA user_version").fetchone()[0] in (2, Ledger.VERSION):
        filas = db.execute("SELECT count(*) FROM event_rows").fetchone()[0]
        distintos, bytes_unicos = db.execute(
            "SELECT count(*), coalesce(sum(length(CAST(payload AS BLOB))), 0) "
            "FROM event_payloads").fetchone()
        bytes_actuales, = db.execute(
            "SELECT coalesce(sum(length(CAST(payload AS BLOB))), 0) FROM events").fetchone()
    else:
        filas = distintos = bytes_actuales = bytes_unicos = 0
        vistos = {}
        for seq, payload in db.execute("SELECT seq, payload FROM events ORDER BY seq"):
            contenido = payload.encode("utf-8") if isinstance(payload, str) else payload
            filas += 1
            bytes_actuales += len(contenido)
            candidatos = vistos.setdefault((type(payload), sha256(contenido).digest()), [])
            if any(db.execute("SELECT payload FROM events WHERE seq=?", (previo,)).fetchone()[0]
                   == payload for previo in candidatos):
                continue
            candidatos.append(seq)
            distintos += 1
            bytes_unicos += len(contenido)
    return {"filas": filas, "payloads_distintos": distintos, "bytes_payloads_actuales": bytes_actuales,
            "bytes_payloads_unicos": bytes_unicos, "bytes_ahorro_estimado": bytes_actuales - bytes_unicos}


def convertir(db):
    """Transforma la copia conservando los valores y el contador AUTOINCREMENT."""
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        secuencia = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
        db.execute("ALTER TABLE events RENAME TO events_anteriores")
        crear_eventos(db)
        secuencias = db.execute("SELECT seq FROM events_anteriores ORDER BY seq")
        # SQLite materializa el SELECT antes de llamar al trigger. Acota ese
        # temporal por tanda aunque la historia completa tenga varios GiB.
        while tanda := secuencias.fetchmany(64):
            db.execute("INSERT INTO events SELECT seq, repo, tipo, instante, payload "
                       "FROM events_anteriores WHERE seq BETWEEN ? AND ? ORDER BY seq",
                       (tanda[0][0], tanda[-1][0]))
        secuencias.close()
        db.execute("DROP TABLE events_anteriores")
        if secuencia is not None:
            db.execute("UPDATE sqlite_sequence SET seq=max(seq, ?) WHERE name='event_rows'", secuencia)
            db.execute("INSERT INTO sqlite_sequence(name, seq) SELECT 'event_rows', ? "
                       "WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name='event_rows')",
                       secuencia)
        db.execute(f"PRAGMA user_version={Ledger.VERSION}")
    db.execute("PRAGMA auto_vacuum=INCREMENTAL")
    db.execute("VACUUM")


def copiar(origen, destino):
    def progreso(estado, restantes, total):
        if estado in CODIGOS_OCUPADO:
            raise LedgerOcupado()

    origen.backup(destino, pages=256, progress=progreso)


def compactar(seco=False):
    ruta = (directorio_estado() / "ledger.sqlite3").resolve()
    if not ruta.is_file():
        return 2, {"error": "ledger no disponible"}
    if seco:
        with lectura_medicion() as db:
            return 0, estimar(db)
    with candado_programa(exclusivo=True) as libre:
        if not libre:
            return 75, {"candado": "ocupado"}
        try:
            with closing(sqlite3.connect(ruta.as_uri() + "?mode=rw", uri=True,
                                         isolation_level=None, timeout=0.2)) as db:
                db.execute("PRAGMA synchronous=FULL")
                # En modo exclusivo se conserva el lock SQLite después del COMMIT.
                # También quedan excluidos los escritores que no toman programa.lock.
                db.execute("PRAGMA locking_mode=EXCLUSIVE")
                db.execute("BEGIN EXCLUSIVE")
                db.execute("COMMIT")
                version, = db.execute("PRAGMA user_version").fetchone()
                if version in (2, Ledger.VERSION):
                    return 0, {"estado": "ya-compactado"}
                if version not in Ledger.VERSIONES:
                    raise ValueError("versión de ledger no soportada")
                with TemporaryDirectory(prefix=".compactar-ledger-", dir=ruta.parent) as temporal:
                    with closing(sqlite3.connect(temporal + "/ledger.sqlite3")) as copia:
                        copiar(db, copia)
                        convertir(copia)
                        # La API de backup instala la copia como una transacción en
                        # el archivo original, incluso si la copia tiene menos páginas.
                        copiar(copia, db)
        except LedgerOcupado:
            return 75, {"candado": "ledger-ocupado"}
        except sqlite3.OperationalError as exc:
            # Python 3.9/3.10 no exponen sqlite_errorcode.
            if str(exc) in ("database is locked", "database table is locked"):
                return 75, {"candado": "ledger-ocupado"}
            raise
    return 0, {"estado": "compactado"}
