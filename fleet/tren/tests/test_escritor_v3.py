"""FA-01: sólo recuperar_main sube el ledger al escritor v3, y la bajada lo devuelve a lo que main abre."""
from contextlib import closing
import json
import sqlite3
import unittest

import test_tren as base
from test_ledger_compactar import INSERTAR
from almacenamiento_eventos import VERSION_ACTUAL, VERSION_ESCRITOR_V3, conectar_ledger
from compactacion_ledger import bajar_recuperacion
from dominio import Estado, Pausa
from ledger import Ledger

TABLAS = ("outbox", "trains", "requests", "pre_aterrizajes", "obligaciones")
V3 = VERSION_ESCRITOR_V3 + 4


def escritor_de_main(ruta):
    """Así se conecta main: sólo registra su propia versión de escritor."""
    db = conectar_ledger(str(ruta), isolation_level=None)
    db.create_function("escritor_tren_v2", 0, lambda: 20)
    return db


class EscritorV3(base.Aislado):
    def ruta(self):
        with closing(Ledger()) as l:
            l.entregar(base.entrega(), 1)
            return l.directorio / "ledger.sqlite3"

    def esquema(self, db):
        return {(t, n) for t, n in db.execute("SELECT type, name FROM sqlite_master")}

    def version(self, db):
        return db.execute("PRAGMA user_version").fetchone()[0]

    def test_sin_la_opcion_el_ledger_queda_en_v2(self):
        ruta = self.ruta()
        with closing(Ledger()) as l:
            self.assertEqual(self.version(l.db), VERSION_ACTUAL)
            l.fijar_recuperacion(base.REPO, False)
            self.assertEqual(self.version(l.db), VERSION_ACTUAL)
            self.assertFalse(l.existe_tabla("recuperacion_main"))
            self.assertFalse(l.recuperacion_activa(base.REPO))
            self.assertIsNone(l.recuperacion_main(base.REPO))
            nombres = {n for t, n in self.esquema(l.db) if t == "trigger"}
            self.assertFalse({n for n in nombres if n.startswith("v3_")})
            for tabla in TABLAS:
                self.assertIn(f"v2_compatible_{tabla}_INSERT", nombres)
        with closing(escritor_de_main(ruta)) as main:
            main.execute("INSERT INTO trains VALUES (?, ?, ?)", ("x", base.REPO, "{}"))
            main.execute(INSERTAR, (base.REPO, "operativo", 3, json.dumps({"estado": {}})))

    def test_la_opcion_sube_a_v3_sin_perder_datos(self):
        ruta = self.ruta()
        with closing(Ledger()) as l:
            antes = [tuple(f) for f in l.db.execute("SELECT * FROM requests")]
            l.fijar_recuperacion(base.REPO, True)
            self.assertEqual(self.version(l.db), V3)
            self.assertEqual([tuple(f) for f in l.db.execute("SELECT * FROM requests")], antes)
            nombres = {n for t, n in self.esquema(l.db) if t == "trigger"}
            self.assertFalse({n for n in nombres if n.startswith("v2_")})
            for tabla in TABLAS + ("recuperacion_main", "recuperacion_repos"):
                self.assertIn(f"v3_compatible_{tabla}_INSERT", nombres)
            self.assertTrue(l.recuperacion_activa(base.REPO))
            l.guardar_recuperacion(base.REPO, {})
            l.guardar_paso(l.estado(base.REPO), (), 2)
        with closing(Ledger()) as l:
            # Otro proceso sin la opción explícita la lee del ledger.
            self.assertTrue(l.recuperacion_activa(base.REPO))
            self.assertEqual(self.version(l.db), V3)
        with closing(escritor_de_main(ruta)) as main:
            for sql, args in (("INSERT INTO recuperacion_main VALUES (?, ?)", (base.REPO, "{}")),
                              ("INSERT INTO trains VALUES (?, ?, ?)", ("x", base.REPO, "{}")),
                              ("INSERT INTO obligaciones VALUES (?,?,?,?)", (base.REPO, "x", "y", "{}"))):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.OperationalError):
                    main.execute(sql, args)
            with self.assertRaises(sqlite3.DatabaseError):
                main.execute(INSERTAR, (base.REPO, "operativo", 3, '{"parcial":true}'))
        with closing(Ledger()) as l:
            l.fijar_recuperacion(base.REPO, False)
            # Apagarla no baja la versión: eso es la bajada.
            self.assertFalse(l.recuperacion_activa(base.REPO))
            self.assertEqual(self.version(l.db), V3)

    def test_escritor_publicado_no_escribe_en_v3(self):
        ruta = self.ruta()
        with closing(Ledger()) as l:
            l.fijar_recuperacion(base.REPO, True)
        with closing(conectar_ledger(str(ruta), isolation_level=None)) as publicado:
            # e374dbe7 no registra ninguna función de escritor y acepta sólo 1..4.
            self.assertNotIn(self.version(publicado), (1, 2, 3, 4))
            with self.assertRaises(sqlite3.OperationalError):
                publicado.execute("INSERT INTO trains VALUES (?, ?, ?)", ("x", base.REPO, "{}"))
            with self.assertRaises(sqlite3.DatabaseError):
                publicado.execute(INSERTAR, (base.REPO, "operativo", 3, '{"parcial":true}'))

    def test_bajada_devuelve_el_esquema_de_main_sin_perder_filas(self):
        self.ruta()
        with closing(Ledger(self.raiz / "main")) as l:
            esquema_main = self.esquema(l.db)
        with closing(Ledger()) as l:
            l.fijar_recuperacion(base.REPO, True)
            l.guardar_recuperacion(base.REPO, {"retenida": True})
            pausa = Pausa("infraestructura", detalle="pre-aterrizaje:ci-sin-resultado")
            l.guardar_paso(Estado(base.REPO, pausa=pausa, tren_pausa="t", aparicion=("p", 5)), (), 10)
            l.guardar_paso(Estado(base.REPO, pausa_diferida=pausa), (), 11)
            self.assertEqual(l.bajar_recuperacion(), f"{base.REPO}: relectura de main pendiente")
            l.guardar_recuperacion(base.REPO, None)
            self.assertEqual(l.bajar_recuperacion(), f"{base.REPO}: pausa con tren dueño pendiente")
            l.guardar_paso(Estado(base.REPO, pausa=pausa, tren_pausa="t"), (), 12)
            self.assertEqual(l.bajar_recuperacion(), f"{base.REPO}: pausa con tren dueño pendiente")
            self.assertEqual(self.version(l.db), V3)
            l.guardar_paso(Estado(base.REPO), (), 13)
            antes = [(s, r, t, i) for s, r, t, i, _ in l.db.execute("SELECT * FROM events")]
            requests = [tuple(f) for f in l.db.execute("SELECT * FROM requests")]
        self.assertEqual(bajar_recuperacion(), (0, {"estado": "bajado", "user_version": VERSION_ACTUAL}))
        self.assertEqual(bajar_recuperacion(), (0, {"estado": "bajado", "user_version": VERSION_ACTUAL}))
        with closing(Ledger()) as l:
            self.assertEqual(self.esquema(l.db), esquema_main)
            self.assertEqual([(s, r, t, i) for s, r, t, i, _ in l.db.execute("SELECT * FROM events")], antes)
            self.assertEqual([tuple(f) for f in l.db.execute("SELECT * FROM requests")], requests)
            for _, payload in l.db.execute("SELECT seq, payload FROM events WHERE tipo='operativo'"):
                estado = json.loads(payload)["estado"]
                self.assertFalse({"tren_pausa", "pausa_diferida", "aparicion"} & set(estado))
            self.assertEqual(l.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with closing(escritor_de_main(l.directorio / "ledger.sqlite3")) as main:
            main.execute(INSERTAR, (base.REPO, "operativo", 14, json.dumps({"estado": {}})))


if __name__ == "__main__":
    unittest.main()
