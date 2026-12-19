"""SEN-9726 U2: tabla de continuaciones, su subida detrás de la política y su bajada.

La lectura con el código real de cdef1dc3 vive en la evidencia de U2
(evidencia/9726-u2/run/reversion.py). Aquí el programa viejo se emula con
sus VERSIONES y sus funciones de escritor, como en test_escritor_v3.
"""
from contextlib import closing
from dataclasses import replace
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_activo as activo
import test_tren as base
from test_continuaciones import (PRESUPUESTO, REPO, apartado, candidato, diagnostico, evidencia,
                                 expediente, fallo, miembros, previa, reapartar)
from test_escritor_v3 import escritor_de_main
from test_ledger_compactar import INSERTAR
from compactacion_ledger import bajar_continuaciones, bajar_recuperacion, compactar
from dominio import (Cerrar, Efecto, Retener, Terminal, Tren, abrir_continuacion, aplicar_continuacion,
                     cerrar_intento, datos, decidir_continuacion, id_fila_continuacion)
from ledger import Ledger, codificar

# Lo que abre cdef1dc3: sin las decenas 4 y 5, y sin escritor_tren_v4.
VERSIONES_CDEF = (1, 2, 3, 4, 11, 12, 14, 21, 22, 24, 31, 32, 34)
COMBINACIONES = {(False, False): 24, (True, False): 34, (False, True): 44, (True, True): 54}
TABLAS = ("outbox", "trains", "requests", "pre_aterrizajes", "obligaciones")


def escritor_de_cdef(ruta):
    """Así se conecta cdef1dc3: registra los escritores v2 y v3, no el v4."""
    db = escritor_de_main(ruta)
    db.create_function("escritor_tren_v3", 0, lambda: 30)
    return db


def version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def esquema(db):
    return {(t, n) for t, n in db.execute("SELECT type, name FROM sqlite_master")}


def vuelta(tren, n=2, orden=0):
    """Un conjunto apartado en el lote `tren`, en su vuelta `orden`. Con n=2 es el conjunto de apartado()."""
    entregas = miembros(n)
    c = candidato("b" * 40, entregas)
    exp = expediente(diagnostico(c, evidencias=(evidencia(c, fallo(), "C"),)), entregas, tren=tren)
    return abrir_continuacion(REPO, exp, False, "producto", vuelta=orden), exp


def copia(fila):
    return json.loads(codificar(fila))


def con(fila, cambio):
    """El payload de `fila` con `cambio` aplicado a su dict."""
    d = copia(fila)
    cambio(d)
    return d


def columnas(d, **cambios):
    """Columnas coherentes con el payload `d`, salvo las de `cambios`."""
    try:
        tren = d["intentos"][-1]["tren"]
    except (KeyError, IndexError, TypeError):
        tren = "t"
    valores = dict(id="caso", repo=d.get("repo"), conjunto=d.get("conjunto"), estado=d.get("estado"),
                   tren=tren, payload=json.dumps(d, sort_keys=True))
    valores.update(cambios)
    return valores


def en_curso(fila, exp):
    decision = decidir_continuacion(fila, exp, previa(exp.tren.fase.candidato.B), PRESUPUESTO)
    return aplicar_continuacion(fila, decision, 50.0), decision


class Base(base.Aislado):
    def setUp(self):
        super().setUp()
        with closing(Ledger()) as l:
            l.entregar(base.entrega(), 1)
            self.ruta = l.directorio / "ledger.sqlite3"

    def subir(self, recuperacion, continuaciones):
        with closing(Ledger()) as l:
            l.fijar_recuperacion(REPO, recuperacion)
            if continuaciones:
                l.subir_continuaciones()
            return version(l.db)

    def eventos(self, l, tipo):
        return [json.loads(p) for p, in l.db.execute(
            "SELECT payload FROM events WHERE tipo=? ORDER BY seq", (tipo,))]

    def cantidad_eventos(self, l):
        return l.db.execute("SELECT count(*) FROM events").fetchone()[0]

    def guardar(self, l, anterior, nueva, ahora=10):
        l.guardar_paso(l.estado(REPO), (), ahora, continuacion=(anterior, nueva))


class SubidaTests(Base):
    def test_apagada_ni_sube_ni_crea_la_tabla(self):
        for recuperacion in (False, True):
            with self.subTest(recuperacion=recuperacion):
                esperado = 34 if recuperacion else 24
                self.assertEqual(self.subir(recuperacion, False), esperado)
                with closing(Ledger()) as l:
                    self.assertEqual(version(l.db), esperado)
                    self.assertFalse(l.existe_tabla("continuaciones"))
                    nombres = {n for t, n in esquema(l.db)}
                    self.assertFalse({n for n in nombres if n.startswith("v4_")
                                      or "continuacion" in n})
                    self.assertEqual(l.continuaciones(REPO), ())
                    fila, _ = apartado()
                    self.assertEqual(l.vueltas(REPO, fila.conjunto), 0)
                    antes = self.cantidad_eventos(l), l.estado(REPO)
                    with self.assertRaisesRegex(ValueError, "sin el escritor de continuaciones"):
                        self.guardar(l, None, fila)
                    self.assertEqual((self.cantidad_eventos(l), l.estado(REPO)), antes)

    def test_cuatro_combinaciones_en_cualquier_orden(self):
        esquemas = {}
        for (r, c), esperado in COMBINACIONES.items():
            for orden in ("r-primero", "c-primero"):
                with self.subTest(r=r, c=c, orden=orden):
                    self.setUp()
                    with closing(Ledger()) as l:
                        pasos = [lambda: l.fijar_recuperacion(REPO, r),
                                 lambda: c and l.subir_continuaciones()]
                        for paso in pasos if orden == "r-primero" else pasos[::-1]:
                            paso()
                        self.assertEqual(version(l.db), esperado)
                        antes = esquema(l.db)
                        # Idempotente: otro tick con las mismas políticas no cambia nada.
                        for paso in pasos:
                            paso()
                        self.assertEqual(esquema(l.db), antes)
                        self.assertEqual(version(l.db), esperado)
                    with closing(Ledger()) as l:
                        self.assertEqual(version(l.db), esperado)
                        self.assertEqual(l.existe_tabla("continuaciones"), c)
                        self.assertEqual(l.existe_tabla("recuperacion_main"), r)
                        nombres = {n for t, n in esquema(l.db) if t == "trigger"}
                        propio = "v4" if c else "v3" if r else "v2"
                        for tabla in TABLAS + (("continuaciones",) if c else ()):
                            self.assertIn(f"{propio}_compatible_{tabla}_INSERT", nombres)
                        self.assertFalse({n for n in nombres if n[:3] in ("v2_", "v3_", "v4_")
                                          and not n.startswith(propio)})
                        self.assertEqual(l.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    esquemas.setdefault(esperado, set()).add(frozenset(antes))
        self.assertTrue(all(len(e) == 1 for e in esquemas.values()), esquemas)

    def test_apagar_la_politica_no_baja(self):
        self.subir(False, True)
        with closing(Ledger()) as l:
            l.fijar_recuperacion(REPO, False)
            self.assertEqual(version(l.db), 44)
            self.assertTrue(l.existe_tabla("continuaciones"))

    def test_formatos_viejos_y_compactacion_conservan_los_bits(self):
        for fisico in (1, 2):
            with self.subTest(fisico=fisico):
                self.setUp()
                with closing(Ledger()) as l:
                    db = l.db
                    db.execute("DROP VIEW events")
                    db.execute("DROP TABLE event_rows")
                    db.execute("DROP TABLE event_payloads")
                    if fisico == 2:
                        from test_ledger_compactar import crear_eventos_v2
                        crear_eventos_v2(db)
                    else:
                        db.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                                   "repo TEXT NOT NULL, tipo TEXT NOT NULL, instante REAL NOT NULL, "
                                   "payload TEXT NOT NULL)")
                        db.execute("PRAGMA user_version=1")
                self.assertEqual(self.subir(True, True), 50 + fisico)
                fila, _ = apartado()
                with closing(Ledger()) as l:
                    self.guardar(l, None, fila)
                self.assertEqual(compactar(), (0, {"estado": "compactado"}))
                with closing(Ledger()) as l:
                    self.assertEqual(version(l.db), 54)
                    self.assertEqual(l.continuaciones(REPO), (fila,))
                self.assertEqual(compactar(), (0, {"estado": "ya-compactado"}))

    def test_el_programa_viejo_no_abre_ni_escribe(self):
        for (r, c), esperado in COMBINACIONES.items():
            if not c:
                continue
            with self.subTest(esperado=esperado):
                self.setUp()
                self.subir(r, c)
                with patch.object(Ledger, "VERSIONES", VERSIONES_CDEF):
                    with self.assertRaisesRegex(ValueError, "no soportada"):
                        Ledger()
                fila, _ = apartado()
                with closing(Ledger()) as l:
                    self.guardar(l, None, fila)
                with closing(escritor_de_cdef(self.ruta)) as viejo:
                    self.assertEqual(version(viejo), esperado)
                    with self.assertRaisesRegex(sqlite3.OperationalError, "escritor_tren_v4"):
                        viejo.execute("UPDATE continuaciones SET payload=payload")
                    for sql, args in (
                            ("INSERT INTO trains VALUES (?, ?, ?)", ("x", REPO, "{}")),
                            ("INSERT INTO obligaciones VALUES (?,?,?,?)", (REPO, "x", "y", "{}")),
                            ("INSERT INTO continuaciones VALUES (?,?,?,?,?,?)",
                             ("x", "otro/repo", fila.conjunto, "apartada", fila.intentos[0].tren,
                              codificar(replace(fila, repo="otro/repo"))))):
                        with self.subTest(sql=sql), self.assertRaises(sqlite3.OperationalError):
                            viejo.execute(sql, args)
                    with self.assertRaises(sqlite3.DatabaseError):
                        viejo.execute(INSERTAR, (REPO, "operativo", 3, '{"parcial":true}'))

    def test_una_conexion_previa_a_la_subida_no_confirma(self):
        # Una conexión abierta en 24 conserva sus funciones; los disparadores v4 la frenan.
        with closing(escritor_de_cdef(self.ruta)) as previa_conexion:
            self.subir(False, True)
            with self.assertRaises(sqlite3.OperationalError):
                previa_conexion.execute("INSERT INTO trains VALUES (?, ?, ?)", ("x", REPO, "{}"))


class FilaTests(Base):
    RECUPERACION = False

    def setUp(self):
        super().setUp()
        self.assertEqual(self.subir(self.RECUPERACION, True), COMBINACIONES[self.RECUPERACION, True])

    def test_alta_lectura_y_cambio_con_cas(self):
        fila, exp = apartado()
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
            self.assertEqual(l.continuaciones(REPO), (fila,))
            curso, _ = en_curso(fila, exp)
            self.guardar(l, fila, curso, ahora=11)
            self.assertEqual(l.continuaciones(REPO), (curso,))
            columnas = l.db.execute("SELECT repo, conjunto, estado, tren FROM continuaciones").fetchone()
            self.assertEqual(tuple(columnas), (REPO, fila.conjunto, "en-curso", curso.intentos[-1].tren))

    def test_dos_ejecutores_el_segundo_deshace_su_paso(self):
        fila, exp = apartado()
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
        with closing(Ledger()) as uno, closing(Ledger()) as dos:
            leida_uno, = uno.continuaciones(REPO)
            leida_dos, = dos.continuaciones(REPO)
            curso, _ = en_curso(leida_uno, exp)
            self.guardar(uno, leida_uno, curso, ahora=11)
            antes = self.cantidad_eventos(dos)
            cerrada = aplicar_continuacion(leida_dos, Cerrar("autorizacion-retirada"), 12.0)
            with self.assertRaisesRegex(ValueError, "cambiada por otro ejecutor"):
                self.guardar(dos, leida_dos, cerrada, ahora=12)
            self.assertEqual(self.cantidad_eventos(dos), antes)
            self.assertEqual(dos.continuaciones(REPO), (curso,))

    def test_fila_discordante_deshace_el_paso(self):
        fila, exp = apartado()
        otra, _ = vuelta("vuelta-2")
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
            antes = self.cantidad_eventos(l)
            for anterior, nueva in ((fila, otra), (fila, replace(fila, vuelta=1)),
                                    (None, replace(fila, repo="otro/repo")), (None, replace(fila, version=2)), (None, replace(fila, intentos=())),
                                    (fila, datos(fila))):
                with self.subTest(nueva=nueva), self.assertRaisesRegex(ValueError, "discordante"):
                    self.guardar(l, anterior, nueva)
            self.assertEqual(self.cantidad_eventos(l), antes)
            self.assertEqual(l.continuaciones(REPO), (fila,))

    def test_una_abierta_por_conjunto_y_una_en_curso_por_repo(self):
        fila, exp = apartado()
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
            antes = self.cantidad_eventos(l)
            # Otra vuelta del mismo conjunto mientras la primera sigue abierta, apartada o retenida.
            with self.assertRaisesRegex(sqlite3.IntegrityError, "continuaciones.repo, continuaciones.conjunto"):
                self.guardar(l, None, vuelta("vuelta-2", orden=1)[0])
            retenida = aplicar_continuacion(fila, Retener("sin-informacion-nueva"), 5.0)
            self.guardar(l, fila, retenida)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "continuaciones.repo, continuaciones.conjunto"):
                self.guardar(l, None, vuelta("vuelta-2", orden=1)[0])
            self.guardar(l, retenida, replace(retenida, estado="apartada", motivo=None, retenida_desde=None))
            self.assertEqual(self.cantidad_eventos(l), antes + 2)
            # Otro conjunto puede estar apartado, pero no en curso a la vez.
            ajena, exp_ajena = vuelta("ajena", n=3)
            self.guardar(l, None, ajena)
            curso, decision = en_curso(fila, exp)
            self.guardar(l, fila, curso)
            curso_ajena, _ = en_curso(ajena, exp_ajena)
            with self.assertRaises(sqlite3.IntegrityError):
                self.guardar(l, ajena, curso_ajena)
            self.assertEqual(self.cantidad_eventos(l), antes + 4)
            # Interpretación #6: autorizacion-retirada cierra y libera el conjunto.
            devuelta, _ = reapartar(curso, exp, decision)
            self.guardar(l, curso, devuelta)
            self.guardar(l, devuelta, aplicar_continuacion(devuelta, Cerrar("autorizacion-retirada"), 60.0))
            nueva, _ = vuelta("vuelta-2", orden=l.vueltas(REPO, fila.conjunto))
            self.assertEqual(nueva.vuelta, 1)
            self.guardar(l, None, nueva)
            self.assertEqual(l.continuaciones(REPO), (ajena, nueva))
            # La misma vuelta no se reabre: ya hay dos filas del conjunto.
            with self.assertRaisesRegex(sqlite3.IntegrityError, "incoherente: vuelta"):
                self.guardar(l, None, aplicar_continuacion(fila, Cerrar("conjunto-cambiado"), 1.0))
            self.assertEqual(l.db.execute("SELECT count(*) FROM continuaciones").fetchone()[0], 3)

    def probar(self, l, sql, valores):
        """Corre una escritura y la deshace. El mensaje con que SQLite la frenó, o None."""
        l.db.execute("SAVEPOINT caso")
        try:
            l.db.execute(sql, valores)
            return None
        except sqlite3.DatabaseError as exc:
            return str(exc)
        finally:
            l.db.execute("ROLLBACK TO caso")
            l.db.execute("RELEASE caso")

    def insertar(self, l, d, **cambios):
        return self.probar(l, "INSERT INTO continuaciones VALUES (:id, :repo, :conjunto, :estado, :tren, :payload)",
                           columnas(d, **cambios))

    def cambiar(self, l, d, **cambios):
        cambios.setdefault("id", l.db.execute("SELECT id FROM continuaciones").fetchone()[0])
        return self.probar(l, "UPDATE continuaciones SET id=:id, repo=:repo, conjunto=:conjunto, "
                              "estado=:estado, tren=:tren, payload=:payload", columnas(d, **cambios))

    def test_cada_regla_de_coherencia_frena_por_su_nombre(self):
        fila, exp = apartado()
        curso, decision = en_curso(fila, exp)
        devuelta, _ = reapartar(curso, exp, decision)

        def ultimo(campo, valor):
            return lambda d: d["intentos"][-1].__setitem__(campo, valor)

        def repetir_huella(d):
            d["intentos"][1]["huella"] = d["huellas"][1] = d["huellas"][0]

        casos = (
            ("json", copia(fila), dict(payload="{")),
            ("version", con(fila, lambda d: d.update(version=2)), {}),
            ("repo", copia(fila), dict(repo="otro/repo")),
            ("conjunto", copia(fila), dict(conjunto="otro")),
            ("estado", copia(fila), dict(estado="retenida")),
            ("intentos", con(fila, lambda d: d.update(intentos=[], huellas=[])), {}),
            ("intentos", con(fila, lambda d: d.update(intentos={})), {}),
            ("intentos", con(fila, lambda d: d.pop("intentos")), {}),
            ("tren", copia(fila), dict(tren="otro")),
            ("numero", con(devuelta, ultimo("numero", 7)), {}),
            ("numero", con(devuelta, lambda d: d["intentos"][0].update(numero=1)), {}),
            ("gasto", con(fila, lambda d: d.update(gastado_s="0")), {}),
            ("gasto", con(fila, lambda d: d.pop("gastado_s")), {}),
            ("gasto", con(fila, ultimo("gastado_s", None)), {}),
            ("huellas", con(fila, lambda d: d["huellas"].append("otra")), {}),
            ("huellas", con(fila, lambda d: d.update(huellas=["otra"])), {}),
            ("huellas", con(devuelta, lambda d: d["huellas"].reverse()), {}),
            ("huella repetida", con(devuelta, repetir_huella), {}),
            ("fin", con(curso, ultimo("fin", "apartado")), {}),
            ("fin", con(curso, lambda d: d.update(estado="apartada")), {}),
            ("fin", con(curso, lambda d: d.update(estado="cerrada")), {}),
            ("fin", con(devuelta, lambda d: d.update(estado="retenida") or d["intentos"][-1].update(
                fin="certificado")), {}),
            ("fin previo", con(devuelta, lambda d: d["intentos"][0].update(fin="certificado")), {}),
            ("vuelta", con(fila, lambda d: d.update(vuelta=1)), {}),
            ("vuelta", con(fila, lambda d: d.update(vuelta="0")), {}),
            ("vuelta", con(fila, lambda d: d.pop("vuelta")), {}),
        )
        with closing(Ledger()) as l:
            for legitima in (fila, curso, devuelta, aplicar_continuacion(fila, Cerrar("conjunto-cambiado"), 1.0)):
                with self.subTest(legitima=legitima.estado):
                    self.assertIsNone(self.insertar(l, copia(legitima)))
            for motivo, d, cambios in casos:
                with self.subTest(motivo=motivo, cambios=cambios, d=d):
                    self.assertEqual(self.insertar(l, d, **cambios), f"continuación incoherente: {motivo}")
            # La coherencia también vale al cambiar una fila.
            self.guardar(l, None, fila)
            self.guardar(l, fila, curso)
            self.assertEqual(self.cambiar(l, con(curso, lambda d: d.update(estado="apartada"))),
                             "continuación incoherente: fin")
            self.assertEqual(self.probar(l, "UPDATE continuaciones SET payload=?",
                                         (json.dumps(con(curso, lambda d: d.update(conjunto="otro"))),)),
                             "continuación incoherente: conjunto")
            self.assertEqual(l.continuaciones(REPO), (curso,))

    def test_cada_regla_de_solo_agregar_frena_por_su_nombre(self):
        fila, exp = apartado()
        curso, decision = en_curso(fila, exp)
        devuelta, exp1 = reapartar(curso, exp, decision)
        curso1 = aplicar_continuacion(devuelta, decidir_continuacion(
            devuelta, exp1, previa("c" * 40), PRESUPUESTO), 70.0)
        saldo = devuelta.tope_s - devuelta.gastado_s

        def regresiva(l, motivo, d, **cambios):
            with self.subTest(motivo=motivo, cambios=cambios, d=d):
                self.assertEqual(self.cambiar(l, d, **cambios), f"continuación {motivo}")

        def vivo(campo, valor):
            return lambda d: d["intentos"][-1].__setitem__(campo, valor)

        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
            regresiva(l, "regresiva: identidad", copia(fila), id="otro")
            regresiva(l, "regresiva: identidad", con(fila, lambda d: d.update(repo="otro/repo")))
            regresiva(l, "regresiva: identidad", con(fila, lambda d: d.update(conjunto="otro")))
            regresiva(l, "regresiva: fijos", con(fila, lambda d: d.update(vuelta=1)))
            regresiva(l, "regresiva: fijos", con(fila, lambda d: d.update(recibos=d["recibos"][:1])))
            regresiva(l, "regresiva: fijos", con(fila, lambda d: d.update(antiguedad=0.0)))
            regresiva(l, "regresiva: fijos", con(fila, lambda d: d.update(tope_s=d["tope_s"] * 2)))
            regresiva(l, "regresiva: gasto", con(fila, lambda d: d.update(gastado_s=d["gastado_s"] - 1)))
            regresiva(l, "regresiva: intentos", copia(curso1))

            self.guardar(l, fila, curso)
            regresiva(l, "regresiva: intentos", copia(fila))
            regresiva(l, "regresiva: historial", con(curso, lambda d: d["intentos"][0].update(
                gastado_s=d["intentos"][0]["gastado_s"] + 1)))
            regresiva(l, "regresiva: último intento", con(curso, vivo("presupuesto_s", curso.tope_s * 10)))
            regresiva(l, "regresiva: último intento", con(curso, vivo("base", "c" * 40)))
            regresiva(l, "regresiva: intento nuevo", copia(curso1))
            # Del intento vivo cambia su gasto, pero no baja.
            l.db.execute("SAVEPOINT vivo")
            self.assertIsNone(self.cambiar(l, con(curso, vivo("gastado_s", 5.0))))
            l.db.execute("UPDATE continuaciones SET payload=?",
                         (columnas(con(curso, vivo("gastado_s", 5.0)))["payload"],))
            regresiva(l, "regresiva: último intento", con(curso, vivo("gastado_s", 1.0)))
            l.db.execute("ROLLBACK TO vivo")
            l.db.execute("RELEASE vivo")

            self.guardar(l, curso, devuelta)
            self.assertIsNone(self.cambiar(l, copia(curso1)))
            regresiva(l, "regresiva: historial", con(devuelta, vivo("fallos", [])))
            regresiva(l, "regresiva: intento nuevo", con(curso1, vivo("presupuesto_s", 0)))
            regresiva(l, "regresiva: intento nuevo", con(curso1, vivo("presupuesto_s", saldo + 1)))
            regresiva(l, "regresiva: intento nuevo", con(curso1, lambda d: d["intentos"][-1].pop("presupuesto_s")))
            regresiva(l, "regresiva: intento nuevo", con(curso1, lambda d: d.update(estado="cerrada") or d[
                "intentos"][-1].update(fin="certificado", clase_fin="producto")))

            retenida = aplicar_continuacion(devuelta, Retener("sin-informacion-nueva"), 80.0)
            self.guardar(l, devuelta, retenida)
            regresiva(l, "regresiva: intento nuevo", copia(curso1))

            cerrada = replace(retenida, estado="cerrada", motivo="autorizacion-retirada")
            self.guardar(l, retenida, cerrada)
            regresiva(l, "cerrada", copia(cerrada))
            regresiva(l, "cerrada", copia(retenida))
            self.assertEqual(self.probar(l, "DELETE FROM continuaciones", ()), "continuación sin borrado")
            self.assertEqual(l.continuaciones(REPO), ())
            self.assertEqual(l.db.execute("SELECT count(*) FROM continuaciones").fetchone()[0], 1)

    def test_transiciones_legitimas(self):
        """Las de U1, por guardar_paso: el disparador no frena ninguna."""
        fila, exp = apartado()
        curso, decision = en_curso(fila, exp)
        devuelta, exp1 = reapartar(curso, exp, decision)
        curso1 = aplicar_continuacion(devuelta, decidir_continuacion(
            devuelta, exp1, previa("c" * 40), PRESUPUESTO), 70.0)
        retenida = aplicar_continuacion(fila, Retener("continuaciones-agotadas"), 20.0)
        otra, _ = vuelta("otra", n=3)
        caminos = {
            "apartada-retenida": (fila, aplicar_continuacion(fila, Retener("sin-informacion-nueva"), 20.0)),
            "apartada-cerrada": (fila, aplicar_continuacion(fila, Cerrar("autorizacion-retirada"), 20.0)),
            "ciclo-completo": (fila, curso, devuelta, curso1,
                               cerrar_intento(curso1, "certificado", "producto", 5.0, ())),
            "intento-cancelado": (fila, curso, cerrar_intento(curso, "cancelado", "infraestructura", 3.0, ())),
            "retenida-cerrada-por-juicio": (fila, retenida, replace(retenida, estado="cerrada",
                                                                    motivo="autorizacion-retirada")),
            "retenida-apartada-por-juicio": (fila, retenida, replace(retenida, estado="apartada", motivo=None,
                                                                     retenida_desde=None)),
            "otra-vuelta-tras-cerrar": (fila, aplicar_continuacion(fila, Cerrar("conjunto-cambiado"), 20.0),
                                        None, vuelta("vuelta-2", orden=1)[0]),
            "dos-retenidas": (fila, aplicar_continuacion(fila, Retener("sin-informacion-nueva"), 20.0),
                              None, otra, aplicar_continuacion(otra, Retener("sin-informacion-nueva"), 20.0)),
        }
        for nombre, pasos in caminos.items():
            with self.subTest(nombre=nombre):
                self.setUp()
                with closing(Ledger()) as l:
                    anterior = None
                    for nueva in pasos:
                        if nueva is not None:
                            self.guardar(l, anterior, nueva)
                        anterior = nueva
                    self.assertEqual(l.continuaciones(REPO)[-1:], () if pasos[-1].estado == "cerrada"
                                     else (pasos[-1],))
        # FB-06, para U3: el tope del conjunto no se mueve; un tope propio de
        # «continuar» tendría que viajar en el presupuesto del intento.
        self.setUp()
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
            self.guardar(l, fila, retenida)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "regresiva: fijos"):
                self.guardar(l, retenida, replace(retenida, estado="apartada", motivo=None, retenida_desde=None,
                                                  tope_s=retenida.tope_s + PRESUPUESTO))


class FilaConRecuperacionTests(FilaTests):
    """Las mismas pruebas de fila en 54: la recuperación encendida no cambia la tabla."""
    RECUPERACION = True


class BajadaTests(Base):
    def test_guardas_rechazan_con_2_sin_cambiar_nada(self):
        fila, exp = apartado()
        curso, decision = en_curso(fila, exp)
        dos_intentos, _ = reapartar(curso, exp, decision)
        continuado = Tren("continuado", exp.tren.recibos, Terminal("CONTINUADO", exp))
        sembrado = Tren("sembrado", exp.tren.recibos, replace(exp.tren.fase, continua="original"))
        casos = {
            "en-curso": (curso, None, f"{REPO}: continuación en curso"),
            "dos-intentos": (dos_intentos, None, f"{REPO}: una continuación ya abrió un lote"),
            "continuado": (fila, continuado, f"{REPO}: el ledger guarda una continuación que main no lee"),
            "continua": (fila, sembrado, f"{REPO}: el ledger guarda una continuación que main no lee"),
        }
        for nombre, (guardada, tren, motivo) in casos.items():
            with self.subTest(nombre=nombre):
                self.setUp()
                self.subir(False, True)
                with closing(Ledger()) as l:
                    self.guardar(l, None, guardada)
                    if tren is not None:
                        l.guardar_paso(replace(l.estado(REPO), trenes=(tren,)), (), 20)
                        # Un paso posterior ya no lo tiene en la foto; sigue en events.
                        l.guardar_paso(replace(l.estado(REPO), trenes=()), (), 21)
                    antes = esquema(l.db), self.cantidad_eventos(l)
                self.assertEqual(bajar_continuaciones(30), (2, {"error": motivo, "user_version": 44}))
                with closing(Ledger()) as l:
                    self.assertEqual((esquema(l.db), self.cantidad_eventos(l)), antes)
                    self.assertEqual(l.continuaciones(REPO), (guardada,))

    def test_marca_en_cualquier_tabla_con_payload(self):
        # Sin pasar por events: la guarda no depende de la lista de tablas de hoy.
        fila, exp = apartado()
        sembrado = codificar(replace(exp.tren.fase, continua="original"))
        continuado = codificar(Terminal("CONTINUADO"))
        for sql, payload in (("INSERT INTO effects VALUES ('k', ?, ?)", sembrado),
                             ("INSERT INTO obligaciones VALUES (?, 'x', 'y', ?)", continuado),
                             ("INSERT INTO trains VALUES ('t', ?, ?)", continuado)):
            with self.subTest(sql=sql):
                self.setUp()
                self.subir(False, True)
                with closing(Ledger()) as l:
                    l.db.execute(sql, (REPO, payload))
                self.assertEqual(bajar_continuaciones(30)[0], 2)
        # Un texto que sólo menciona las palabras no es una marca.
        self.setUp()
        self.subir(False, True)
        with closing(Ledger()) as l:
            l.db.execute("INSERT INTO effects VALUES ('k', ?, ?)",
                         (REPO, json.dumps({"nota": ["CONTINUADO", "continua"]})))
        self.assertEqual(bajar_continuaciones(30)[0], 0)

    def test_marca_solo_en_un_evento_suelta_o_en_una_lista(self):
        # En el formato 4, events es una vista y event_rows no tiene payload.
        fila, exp = apartado()
        fase = json.loads(codificar(Terminal("CONTINUADO", exp)))
        for nombre, payload in {"suelta": {"fase": fase}, "lista": {"trenes": [{"fase": fase}]}}.items():
            with self.subTest(nombre=nombre):
                self.setUp()
                self.subir(False, True)
                with closing(Ledger()) as l:
                    self.guardar(l, None, fila)
                    l.evento(REPO, "prueba", 22, payload)
                    self.assertEqual(l.db.execute("SELECT type FROM sqlite_master WHERE name='events'").fetchone()[0],
                                     "view")
                self.assertEqual(bajar_continuaciones(30), (2, {
                    "error": f"{REPO}: el ledger guarda una continuación que main no lee", "user_version": 44}))

    def test_marca_en_una_tabla_sin_repo_nombra_la_tabla(self):
        self.subir(False, True)
        with closing(Ledger()) as l:
            l.db.execute("INSERT INTO effects VALUES ('k', ?, '{}')", (REPO,))
            l.db.execute("INSERT INTO effect_results VALUES ('k', ?)", (codificar(Terminal("CONTINUADO")),))
        self.assertEqual(bajar_continuaciones(30), (2, {
            "error": "effect_results: el ledger guarda una continuación que main no lee", "user_version": 44}))

    def test_cada_repo_recibe_sus_filas(self):
        self.subir(False, True)
        fila, _ = apartado()
        ajena, _ = vuelta("ajena", n=3)
        otro = replace(vuelta("otro-repo")[0], repo="otro/repo")
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
            l.guardar_paso(l.estado(otro.repo), (), 10, continuacion=(None, otro))
            self.guardar(l, None, ajena)
        self.assertEqual(bajar_continuaciones(30)[0], 0)
        with closing(Ledger()) as l:
            copias = {repo: json.loads(p)["filas"] for repo, p in l.db.execute(
                "SELECT repo, payload FROM events WHERE tipo='continuaciones-bajadas'")}
        self.assertEqual(copias, {REPO: [copia(fila), copia(ajena)], "otro/repo": [copia(otro)]})

    def test_baja_sin_perder_filas_y_es_idempotente(self):
        with closing(Ledger(self.raiz / "main")) as l:
            esquema_main = esquema(l.db)
        self.subir(False, True)
        fila, _ = apartado()
        ajena, _ = vuelta("ajena", n=3)
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
            self.guardar(l, None, ajena)
            self.guardar(l, ajena, aplicar_continuacion(ajena, Cerrar("autorizacion-retirada"), 1.0))
            previos = [tuple(f) for f in l.db.execute("SELECT seq, repo, tipo FROM events")]
        bajado = (0, {"estado": "bajado", "user_version": 24})
        self.assertEqual(bajar_continuaciones(30), bajado)
        self.assertEqual(bajar_continuaciones(31), bajado)
        with closing(Ledger()) as l:
            self.assertEqual(esquema(l.db), esquema_main)
            copias, = self.eventos(l, "continuaciones-bajadas")
            self.assertEqual(copias["filas"], [copia(fila), copia(aplicar_continuacion(
                ajena, Cerrar("autorizacion-retirada"), 1.0))])
            self.assertEqual([tuple(f) for f in l.db.execute("SELECT seq, repo, tipo FROM events")][:-1],
                             previos)
            self.assertEqual(l.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with closing(escritor_de_main(self.ruta)) as main:
            main.execute("INSERT INTO trains VALUES (?, ?, ?)", ("x", REPO, "{}"))
            main.execute(INSERTAR, (REPO, "operativo", 40, json.dumps({"estado": {}})))
        with patch.object(Ledger, "VERSIONES", VERSIONES_CDEF), closing(Ledger()) as l:
            self.assertEqual(version(l.db), 24)
        # La subida siguiente parte de cero: las filas viven sólo en el evento.
        self.subir(False, True)
        with closing(Ledger()) as l:
            self.assertEqual(l.continuaciones(REPO), ())

    def test_las_dos_bajadas_en_cualquier_orden_desde_54(self):
        for orden in ("c-primero", "r-primero"):
            with self.subTest(orden=orden):
                self.setUp()
                with closing(Ledger(self.raiz / "main")) as l:
                    esquema_main = esquema(l.db)
                self.subir(True, True)
                if orden == "c-primero":
                    self.assertEqual(bajar_continuaciones(30)[1]["user_version"], 34)
                    self.assertEqual(bajar_recuperacion()[1]["user_version"], 24)
                else:
                    self.assertEqual(bajar_recuperacion()[1]["user_version"], 44)
                    self.assertEqual(bajar_continuaciones(30)[1]["user_version"], 24)
                with closing(Ledger()) as l:
                    self.assertEqual(esquema(l.db), esquema_main)

    def test_bajar_lo_que_no_esta_arriba_no_hace_nada(self):
        for (r, c), esperado in COMBINACIONES.items():
            if c:
                continue
            with self.subTest(esperado=esperado):
                self.setUp()
                self.subir(r, c)
                with closing(Ledger()) as l:
                    antes = esquema(l.db), self.cantidad_eventos(l)
                self.assertEqual(bajar_continuaciones(30), (0, {"estado": "bajado", "user_version": esperado}))
                with closing(Ledger()) as l:
                    self.assertEqual((esquema(l.db), self.cantidad_eventos(l)), antes)

    def test_candado_ocupado_y_ledger_ausente(self):
        from ledger import candado_programa
        self.subir(False, True)
        with candado_programa(exclusivo=False) as libre:
            self.assertTrue(libre)
            self.assertEqual(bajar_continuaciones(30), (75, {"candado": "ocupado"}))
        with closing(Ledger()) as l:
            self.assertEqual(version(l.db), 44)
        self.ruta.rename(self.ruta.with_name("apartado"))
        self.assertEqual(bajar_continuaciones(30), (2, {"error": "ledger no disponible"}))

    def test_cli(self):
        self.subir(False, True)
        fila, exp = apartado()
        curso, _ = en_curso(fila, exp)
        with closing(Ledger()) as l:
            self.guardar(l, None, curso)
        proc = self.cli("ledger", "bajar-continuaciones")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(json.loads(proc.stdout),
                         {"error": f"{REPO}: continuación en curso", "user_version": 44})
        # Cerrada sigue sin bajar: ya abrió un lote que cdef1dc3 no sabría custodiar.
        with closing(Ledger()) as l:
            self.guardar(l, curso, cerrar_intento(curso, "cancelado", "infraestructura", 3.0, ()))
        proc = self.cli("ledger", "bajar-continuaciones")
        self.assertEqual((proc.returncode, json.loads(proc.stdout)["user_version"]), (2, 44), proc.stdout)
        self.setUp()
        self.subir(False, True)
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
        for _ in range(2):
            proc = self.cli("ledger", "bajar-continuaciones")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(json.loads(proc.stdout), {"estado": "bajado", "user_version": 24})


class VueltaTests(Base):
    """El conjunto vuelve sobre el mismo APARTADO tras cerrarse su fila (sonda S7 de la revisión A)."""

    def test_el_mismo_apartado_abre_otra_fila_tras_cerrarse(self):
        self.subir(False, True)
        fila, exp = apartado()
        cerrada = aplicar_continuacion(fila, Cerrar("autorizacion-retirada"), 11.0)
        with closing(Ledger()) as l:
            self.assertEqual(l.vueltas(REPO, exp.conjunto), 0)
            self.guardar(l, None, fila)
            self.guardar(l, fila, cerrada, ahora=11)
            vueltas = l.vueltas(REPO, exp.conjunto)
            self.assertEqual(vueltas, 1)
            # Una vuelta mal contada deshace el paso: la de la cerrada o una que salta.
            antes = self.cantidad_eventos(l)
            for mal in (0, 2):
                with self.subTest(vuelta=mal), self.assertRaisesRegex(sqlite3.IntegrityError, "incoherente: vuelta"):
                    self.guardar(l, None, abrir_continuacion(REPO, exp, False, "producto", vuelta=mal), ahora=12)
            self.assertEqual(self.cantidad_eventos(l), antes)
            nueva = abrir_continuacion(REPO, exp, False, "producto", vuelta=vueltas)
            self.guardar(l, None, nueva, ahora=12)
            self.assertEqual(l.continuaciones(REPO), (nueva,))
            self.assertEqual([(i, e, json.loads(p)) for i, e, p in l.db.execute(
                "SELECT id, estado, payload FROM continuaciones ORDER BY rowid")],
                [(id_fila_continuacion(fila), "cerrada", copia(cerrada)),
                 (id_fila_continuacion(nueva), "apartada", copia(nueva))])
            self.assertEqual(copia(nueva)["vuelta"], 1)
            # La vuelta nueva sigue su ciclo con lotes propios, distintos de los de la primera.
            curso, decision = en_curso(nueva, exp)
            self.guardar(l, nueva, curso, ahora=13)
            self.assertNotEqual(decision.tren, en_curso(fila, exp)[1].tren)
            self.assertEqual(l.continuaciones(REPO), (curso,))


class InterrupcionTests(Base):
    """Un corte dentro de la transacción deja la versión anterior entera."""

    CORTE = """
import os, sys
sys.path[:0] = sys.argv[1:3]
import ledger
dueno = {dueno}
original = getattr(dueno, {nombre!r})
def cortar(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(71)
setattr(dueno, {nombre!r}, cortar)
l = ledger.Ledger()
"""

    def hijo(self, orden, dueno="ledger", nombre="actualizar_escritor"):
        """Corre `orden` en otro proceso, que muere justo después de `dueno.nombre`."""
        codigo = self.CORTE.format(dueno=dueno, nombre=nombre) + orden
        proceso = subprocess.run([sys.executable, "-I", "-c", codigo,
                                  str(base.RAIZ), str(base.RAIZ / "tests")],
                                 capture_output=True, text=True, timeout=60, env=os.environ)
        self.assertEqual(proceso.returncode, 71, proceso.stderr)

    def test_corte_en_la_subida(self):
        with closing(Ledger()) as l:
            antes = esquema(l.db)
        self.hijo("l.subir_continuaciones()")
        with closing(Ledger()) as l:
            self.assertEqual((version(l.db), esquema(l.db)), (24, antes))
        self.assertEqual(self.subir(False, True), 44)

    def test_corte_en_la_bajada(self):
        self.subir(True, True)
        fila, _ = apartado()
        with closing(Ledger()) as l:
            self.guardar(l, None, fila)
            antes = esquema(l.db), self.cantidad_eventos(l)
        self.hijo("l.bajar_continuaciones(30)")
        with closing(Ledger()) as l:
            self.assertEqual((esquema(l.db), self.cantidad_eventos(l)), antes)
            self.assertEqual(version(l.db), 54)
            self.assertEqual(l.continuaciones(REPO), (fila,))
        self.assertEqual(bajar_continuaciones(31), (0, {"estado": "bajado", "user_version": 34}))

    PASO = """
from dataclasses import replace
from test_continuaciones_ledger import REPO, Efecto, Tren, apartado, en_curso
fila, exp = apartado()
curso, _ = en_curso(fila, exp)
lote = Tren(curso.intentos[-1].tren, exp.tren.recibos, exp.tren.fase)
l.guardar_paso(replace(l.estado(REPO), trenes=(lote,)), (Efecto("k", "armar-candidato", (lote.id,)),),
               20, continuacion=(fila, curso))
"""

    def test_corte_antes_y_despues_del_commit_de_un_paso(self):
        """La fila, el lote nuevo y su outbox van en el mismo COMMIT (§4.3, atomicidad)."""
        for recuperacion in (False, True):
            with self.subTest(recuperacion=recuperacion):
                self.setUp()
                self.subir(recuperacion, True)
                fila, exp = apartado()
                curso, _ = en_curso(fila, exp)
                lote = curso.intentos[-1].tren
                with closing(Ledger()) as l:
                    self.guardar(l, None, fila)
                    antes = esquema(l.db), self.cantidad_eventos(l), l.outbox(REPO)

                def vistos():
                    with closing(Ledger()) as l:
                        trenes = l.db.execute("SELECT count(*) FROM trains WHERE id=?", (lote,)).fetchone()[0]
                        return l.continuaciones(REPO), trenes, [f["clave"] for f in l.outbox(REPO)]

                # Antes del COMMIT: la fila ya cambió dentro de la transacción y la proyección se escribe.
                self.hijo(self.PASO, "ledger.Ledger", "actualizar_proyeccion")
                self.assertEqual(vistos(), ((fila,), 0, []))
                with closing(Ledger()) as l:
                    self.assertEqual((esquema(l.db), self.cantidad_eventos(l), l.outbox(REPO)), antes)
                # Después del COMMIT: todo junto.
                self.hijo(self.PASO, "ledger.Ledger", "guardar_paso")
                self.assertEqual(vistos(), ((curso,), 1, ["k"]))


class CustodiaTests(Base):
    def test_outbox_de_un_continuado_no_se_cancela(self):
        fila, exp = apartado()
        efecto = Efecto("k", "armar-candidato", ("t",))
        for resultado, estado in (("CONTINUADO", "pendiente"), ("APARTADO", "pendiente"),
                                  ("ATERRIZADO", "cancelado")):
            with self.subTest(resultado=resultado):
                self.setUp()
                with closing(Ledger()) as l:
                    vivo = Tren("t", exp.tren.recibos, exp.tren.fase)
                    l.guardar_paso(replace(l.estado(REPO), trenes=(vivo,)), (efecto,), 20)
                    cerrado = replace(vivo, fase=Terminal(resultado, exp))
                    l.guardar_paso(replace(l.estado(REPO), trenes=(cerrado,)), (), 21)
                    filas = l.db.execute("SELECT estado FROM outbox").fetchall()
                    self.assertEqual([f[0] for f in filas], [estado])

    def test_archivo_y_archivables_protegen_un_continuado(self):
        from archivables import referencias_vivas
        from archivo_foto import separar_foto
        fila, exp = apartado()
        tren = datos(Tren("t", exp.tren.recibos, Terminal("CONTINUADO", exp)))
        estado = {"trenes": [tren], "entradas": [], "tren_pausa": None, "pausa": None}
        _, retirados = separar_foto(estado, estado, estado, ())
        self.assertEqual(retirados, {})
        cerrado = dict(tren, fase={"_tipo": "Terminal", "resultado": "ATERRIZADO"})
        aterrizado = dict(estado, trenes=[cerrado])
        self.assertTrue(separar_foto(aterrizado, aterrizado, aterrizado, ())[1])
        carpeta = self.raiz / "suite"
        with closing(Ledger()) as l:
            for fase, vivo in ((tren["fase"], True), (cerrado["fase"], False)):
                with self.subTest(fase=fase["resultado"]):
                    rutas, shas = referencias_vivas(l.directorio, l.db, {"t": fase},
                                                    {carpeta: "t"}, [], REPO)
                    self.assertEqual(carpeta in rutas, vivo)
                    self.assertEqual(exp.tren.fase.candidato.C in shas, vivo)


class TickTests(unittest.TestCase):
    """Criterio 2: el primer tick con la política sube el ledger; sin ella no lo toca."""
    comando = activo.fixtures.AterrizajeTests.comando
    commit = activo.fixtures.AterrizajeTests.commit
    push = activo.fixtures.AterrizajeTests.push
    remoto = activo.fixtures.AterrizajeTests.remoto
    ledger, estado, terminar = activo.ActivoTests.ledger, activo.ActivoTests.estado, activo.ActivoTests.terminar

    def test_cada_combinacion_sube_en_el_primer_tick_y_aterriza(self):
        for (r, c), esperado in COMBINACIONES.items():
            for omitida in ((False, True) if not c else (False,)):
                with self.subTest(r=r, c=c, omitida=omitida):
                    activo.ActivoTests.setUp(self)
                    self.contexto.config["recuperar_main"] = r
                    if not omitida:
                        self.contexto.config["continuar_diagnosticos"] = c
                    with self.ledger() as l:
                        self.assertEqual(version(l.db), 24)
                    self.contexto.tick(50)
                    with self.ledger() as l:
                        self.assertEqual(version(l.db), esperado)
                        self.assertEqual(l.existe_tabla("continuaciones"), c)
                    self.assertEqual(self.terminar().trenes[0].fase, Terminal("ATERRIZADO"))
                    with self.ledger() as l:
                        self.assertEqual(version(l.db), esperado)
                        self.assertEqual(l.continuaciones(REPO), ())
                    # Apagarla después no baja: eso lo hace sólo la orden.
                    self.contexto.config["continuar_diagnosticos"] = False
                    self.contexto.tick(9000)
                    with self.ledger() as l:
                        self.assertEqual(version(l.db), esperado)

    def test_configuracion_invalida(self):
        from observador import configuracion
        activo.ActivoTests.setUp(self)
        ruta = self.raiz / "config-prueba.json"
        for valor in ("true", 1, None):
            with self.subTest(valor=valor):
                ruta.write_text(json.dumps({"repos": {REPO: dict(self.contexto.config, continuar_diagnosticos=valor)}}))
                with self.assertRaisesRegex(ValueError, "continuar_diagnosticos debe ser booleano"):
                    configuracion(ruta, REPO)


if __name__ == "__main__":
    unittest.main()
