"""Conversión explícita del ledger local al almacenamiento comprimido."""

from contextlib import closing
from hashlib import sha256
import sqlite3
from tempfile import TemporaryDirectory

from almacenamiento_eventos import VERSION_ESCRITOR, capacidades, conectar_ledger, crear_eventos, formato
from ledger import Ledger, actualizar_escritor, candado_programa, directorio_estado, lectura_medicion


# sqlite3 empezó a exportar los códigos de SQLite en Python 3.11.
CODIGOS_OCUPADO = (5, 6)  # SQLITE_BUSY, SQLITE_LOCKED


class LedgerOcupado(Exception):
    """SQLite no pudo tomar un candado dentro del plazo."""


def estimar(db):
    """Cuenta bytes lógicos de payload; conserva sólo huellas y secuencias en memoria."""
    if formato(db.execute("PRAGMA user_version").fetchone()[0]) in (3, 4):
        filas = db.execute("SELECT count(*) FROM event_rows").fetchone()[0]
        distintos, bytes_unicos, bytes_comprimidos = db.execute(
            "SELECT count(*), coalesce(sum(tamano), 0), coalesce(sum(length(payload)), 0) "
            "FROM event_payloads").fetchone()
        bytes_actuales, = db.execute(
            "SELECT coalesce(sum(p.tamano), 0) FROM event_rows e "
            "JOIN event_payloads p ON p.id=e.payload_id").fetchone()
    else:
        filas = distintos = bytes_actuales = bytes_unicos = bytes_comprimidos = 0
        vistos = {}
        for seq, tipo, contenido in db.execute(
                "SELECT seq, typeof(payload), CAST(payload AS BLOB) FROM events ORDER BY seq"):
            filas += 1
            bytes_actuales += len(contenido)
            candidatos = vistos.setdefault((tipo, sha256(contenido).digest()), [])
            if any(db.execute("SELECT CAST(payload AS BLOB) FROM events WHERE seq=?",
                              (previo,)).fetchone()[0] == contenido for previo in candidatos):
                continue
            candidatos.append(seq)
            distintos += 1
            bytes_unicos += len(contenido)
            comprimido, = db.execute("SELECT length(sqlar_compress(?))", (contenido,)).fetchone()
            bytes_comprimidos += comprimido
    return {"filas": filas, "payloads_distintos": distintos, "bytes_payloads_actuales": bytes_actuales,
            "bytes_payloads_unicos": bytes_unicos, "bytes_payloads_comprimidos": bytes_comprimidos,
            "bytes_ahorro_estimado": bytes_actuales - bytes_unicos}


def convertir(db):
    """Transforma la copia conservando los valores y el contador AUTOINCREMENT."""
    db.execute("PRAGMA foreign_keys=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        original, = db.execute("PRAGMA user_version").fetchone()
        version = formato(original)
        if version not in (1, 2):
            raise ValueError("la conversión de eventos requiere formato 1 o 2")
        tabla = "events" if version == 1 else "event_rows"
        secuencia = db.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (tabla,)).fetchone()
        if version == 1:
            db.execute("ALTER TABLE events RENAME TO events_anteriores")
            origen = "events_anteriores"
            filas = "SELECT seq, repo, tipo, instante, payload FROM events_anteriores"
            rango = "seq"
        else:
            db.execute("DROP VIEW events")
            db.execute("DROP INDEX event_rows_repo")
            db.execute("DROP INDEX event_payloads_huella")
            db.execute("ALTER TABLE event_rows RENAME TO event_rows_anteriores")
            db.execute("ALTER TABLE event_payloads RENAME TO event_payloads_anteriores")
            origen = "event_rows_anteriores"
            filas = ("SELECT e.seq, e.repo, e.tipo, e.instante, p.payload "
                     "FROM event_rows_anteriores e CROSS JOIN event_payloads_anteriores p "
                     "ON p.id=e.payload_id")
            rango = "e.seq"
        crear_eventos(db)
        secuencias = db.execute(f"SELECT seq FROM {origen} ORDER BY seq")
        # SQLite materializa el SELECT antes de llamar al trigger. Acota ese
        # temporal por tanda aunque la historia completa tenga varios GiB.
        while tanda := secuencias.fetchmany(64):
            db.execute(f"INSERT INTO events {filas} WHERE {rango} BETWEEN ? AND ? ORDER BY {rango}",
                       (tanda[0][0], tanda[-1][0]))
        secuencias.close()
        db.execute(f"DROP TABLE {origen}")
        if version == 2:
            db.execute("DROP TABLE event_payloads_anteriores")
        if secuencia is not None:
            db.execute("UPDATE sqlite_sequence SET seq=max(seq, ?) WHERE name='event_rows'", secuencia)
            db.execute("INSERT INTO sqlite_sequence(name, seq) SELECT 'event_rows', ? "
                       "WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name='event_rows')",
                       secuencia)
        actualizar_escritor(db, 4, capacidades(original))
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
            with closing(conectar_ledger(ruta.as_uri() + "?mode=rw", uri=True,
                                         isolation_level=None, timeout=0.2)) as db:
                db.execute("PRAGMA synchronous=FULL")
                # En modo exclusivo se conserva el lock SQLite después del COMMIT.
                # También quedan excluidos los escritores que no toman programa.lock.
                db.execute("PRAGMA locking_mode=EXCLUSIVE")
                db.execute("BEGIN EXCLUSIVE")
                version, = db.execute("PRAGMA user_version").fetchone()
                if (version in Ledger.VERSIONES and version >= VERSION_ESCRITOR
                        and formato(version) == formato(Ledger.VERSION)):
                    return 0, {"estado": "ya-compactado"}
                if version not in Ledger.VERSIONES:
                    raise ValueError("versión de ledger no soportada")
                if formato(version) in (3, 4):
                    actualizar_escritor(db, version)
                    db.execute("COMMIT")
                    return 0, {"estado": "compactado"}
                db.execute("COMMIT")
                with TemporaryDirectory(prefix=".compactar-ledger-", dir=ruta.parent) as temporal:
                    with closing(conectar_ledger(temporal + "/ledger.sqlite3")) as copia:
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


def bajar_recuperacion():
    """Paso obligatorio antes de volver a un escritor sin recuperar_main."""
    return bajar(Ledger.bajar_recuperacion)


def bajar_continuaciones(ahora):
    """Paso obligatorio antes de volver a un escritor sin continuar_diagnosticos."""
    return bajar(lambda ledger: ledger.bajar_continuaciones(ahora))


def bajar(quitar):
    if not (directorio_estado() / "ledger.sqlite3").is_file():
        return 2, {"error": "ledger no disponible"}
    with candado_programa(exclusivo=True) as libre:
        if not libre:
            return 75, {"candado": "ocupado"}
        with closing(Ledger()) as ledger:
            motivo = quitar(ledger)
            version, = ledger.db.execute("PRAGMA user_version").fetchone()
    if motivo:
        return 2, {"error": motivo, "user_version": version}
    return 0, {"estado": "bajado", "user_version": version}

