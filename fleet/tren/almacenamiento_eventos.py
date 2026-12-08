"""Esquema de eventos compartido por un ledger nuevo y la migración."""


def huella(valor):
    blob = f"CAST({valor} AS BLOB)"
    # Prefijo, sufijo y longitud acotan la búsqueda sin indexar el JSON entero.
    # La selección final siempre compara el valor completo.
    return (f"length({blob})", f"substr({blob}, 1, 32)", f"substr({blob}, -32)")


def crear_eventos(db):
    """Mantiene las cinco columnas públicas y admite INSERT desde SQLite sin UDF."""
    indice = ", ".join(huella("payload"))
    condiciones = " AND ".join(f"{columna} = {nuevo}" for columna, nuevo in
                               zip(huella("payload"), huella("NEW.payload")))
    buscar = ("SELECT id FROM event_payloads WHERE " + condiciones +
              " AND payload = NEW.payload COLLATE BINARY")
    for sql in (
        "CREATE TABLE event_payloads (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)",
        f"CREATE INDEX event_payloads_huella ON event_payloads({indice})",
        "CREATE TABLE event_rows (seq INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, "
        "tipo TEXT NOT NULL, instante REAL NOT NULL, payload_id INTEGER NOT NULL "
        "REFERENCES event_payloads(id))",
        "CREATE INDEX event_rows_repo ON event_rows(repo, seq)",
        "CREATE VIEW events AS SELECT e.seq, e.repo, e.tipo, e.instante, p.payload "
        "FROM event_rows e CROSS JOIN event_payloads p WHERE p.id=e.payload_id",
        "CREATE TRIGGER events_insertar INSTEAD OF INSERT ON events BEGIN "
        f"INSERT INTO event_payloads(payload) SELECT NEW.payload WHERE NOT EXISTS ({buscar}); "
        "INSERT INTO event_rows(seq, repo, tipo, instante, payload_id) "
        f"VALUES (NEW.seq, NEW.repo, NEW.tipo, NEW.instante, ({buscar})); END",
    ):
        db.execute(sql)
