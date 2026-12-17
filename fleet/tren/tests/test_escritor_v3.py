"""D5: la relectura de main sólo la escribe v3; un escritor v2 de N o el publicado no confirma nada."""
from contextlib import closing
import json
import sqlite3
import unittest

import test_tren as base
from test_ledger_compactar import INSERTAR
from almacenamiento_eventos import VERSION_ESCRITOR, conectar_ledger
from ledger import Ledger

TABLAS = ("outbox", "trains", "requests", "pre_aterrizajes", "obligaciones", "recuperacion_main")


def como_ledger_de_n(db):
    """Deja el archivo como lo deja el escritor v2 de N (user_version 24)."""
    for nombre, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' "
                              "AND name LIKE 'v3_compatible_%'").fetchall():
        db.execute("DROP TRIGGER " + nombre)
    db.execute("DROP TABLE recuperacion_main")
    # La lista exacta de disparadores que instala N (30105537).
    for tabla, accion in (("outbox", "UPDATE"), ("outbox", "INSERT"), ("trains", "INSERT"),
                          ("requests", "INSERT"), ("pre_aterrizajes", "INSERT"),
                          ("pre_aterrizajes", "UPDATE"), ("obligaciones", "INSERT"),
                          ("obligaciones", "UPDATE"), ("obligaciones", "DELETE")):
        db.execute(f"CREATE TRIGGER IF NOT EXISTS v2_compatible_{tabla}_{accion} BEFORE {accion} "
                   f"ON {tabla} BEGIN SELECT escritor_tren_v2(); END")
    db.execute("DROP TRIGGER compatible_operativo")
    db.execute("""CREATE TRIGGER compatible_operativo BEFORE INSERT ON event_rows
        WHEN NEW.tipo='operativo' AND NOT EXISTS (
            SELECT 1 FROM pragma_function_list WHERE name='escritor_tren_v2')
        BEGIN SELECT RAISE(ABORT, 'escritor operativo incompatible'); END""")
    db.execute("PRAGMA user_version=24")


class EscritorV3(base.Aislado):
    def ruta(self):
        with closing(Ledger()) as l:
            l.entregar(base.entrega(), 1)
            return l.directorio / "ledger.sqlite3"

    def disparadores(self, db):
        return {n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}

    def test_migra_un_ledger_de_n_sin_perder_datos(self):
        ruta = self.ruta()
        with closing(sqlite3.connect(ruta, isolation_level=None)) as db:
            db.create_function("escritor_tren_v2", 0, lambda: 20)
            db.execute("BEGIN IMMEDIATE")
            como_ledger_de_n(db)
            db.execute("COMMIT")
            antes = list(db.execute("SELECT * FROM requests"))
        with closing(Ledger()) as l:
            self.assertEqual(l.db.execute("PRAGMA user_version").fetchone()[0], Ledger.VERSION)
            self.assertEqual([tuple(f) for f in l.db.execute("SELECT * FROM requests")], antes)
            nombres = self.disparadores(l.db)
            self.assertFalse({n for n in nombres if n.startswith("v2_")})
            for tabla in TABLAS:
                self.assertIn(f"v3_compatible_{tabla}_INSERT", nombres)
            l.db.execute("INSERT INTO recuperacion_main VALUES (?, ?)", (base.REPO, json.dumps({})))
            l.guardar_paso(l.estado(base.REPO), (), 2)
        self.assertEqual(VERSION_ESCRITOR + 4, Ledger.VERSION)

    def test_escritor_v2_de_n_no_escribe_en_v3(self):
        ruta = self.ruta()
        with closing(conectar_ledger(str(ruta), isolation_level=None)) as n:
            # Así se conecta N: sólo registra su propia versión de escritor.
            n.create_function("escritor_tren_v2", 0, lambda: 20)
            for sql, args in (("INSERT INTO recuperacion_main VALUES (?, ?)", (base.REPO, "{}")),
                              ("INSERT INTO trains VALUES (?, ?, ?)", ("x", base.REPO, "{}")),
                              ("INSERT INTO obligaciones VALUES (?,?,?,?)", (base.REPO, "x", "y", "{}"))):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.OperationalError):
                    n.execute(sql, args)
            with self.assertRaises(sqlite3.DatabaseError):
                n.execute(INSERTAR, (base.REPO, "operativo", 3, '{"parcial":true}'))
            self.assertNotIn(n.execute("PRAGMA user_version").fetchone()[0], (21, 22, 24))

    def test_escritor_publicado_no_escribe_en_v3(self):
        ruta = self.ruta()
        with closing(conectar_ledger(str(ruta), isolation_level=None)) as publicado:
            # e374dbe7 no registra ninguna función de escritor y acepta sólo 1..4.
            self.assertNotIn(publicado.execute("PRAGMA user_version").fetchone()[0], (1, 2, 3, 4))
            with self.assertRaises(sqlite3.OperationalError):
                publicado.execute("INSERT INTO trains VALUES (?, ?, ?)", ("x", base.REPO, "{}"))
            with self.assertRaises(sqlite3.DatabaseError):
                publicado.execute(INSERTAR, (base.REPO, "operativo", 3, '{"parcial":true}'))


if __name__ == "__main__":
    unittest.main()
