"""Equivalencia del ledger histórico y recuperación de una compactación interrumpida."""

from contextlib import closing, redirect_stdout
from dataclasses import replace
import fcntl
import io
import json
import os
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch

from test_tren import Aislado, BASE, RAIZ, REPO, cli, entrega, observacion

from dominio import Congelado, Estado, Pausa, Terminal, Tren, clave
from git_ops import GitTren
from ledger import Ledger, directorio_estado
from observador import Falso


SEGUNDO_REPO = "example/otro"
DIA = "2025-01-01"
DESDE = DIA + "T00:00:00Z"
HASTA = "2025-01-02T00:00:00Z"
INICIO = 1735689600
AHORA = INICIO + 360
INSERTAR = "INSERT INTO events(repo, tipo, instante, payload) VALUES (?, ?, ?, ?)"


class CompactarLedgerTests(Aislado):
    def setUp(self):
        super().setUp()
        config = self.raiz / "config"
        entorno = patch.dict(os.environ, XDG_CONFIG_HOME=str(config))
        entorno.start()
        self.addCleanup(entorno.stop)
        inscritos = config / "pao-tren/inscritos"
        inscritos.parent.mkdir(parents=True)
        inscritos.write_text(f"{REPO} activo\n{SEGUNDO_REPO} activo\n")
        self.directorio = directorio_estado()
        self.ruta = self.directorio / "ledger.sqlite3"
        with closing(Ledger()) as ledger:
            db = ledger.db
            # Reconstruye la tabla de eventos del formato 1 a partir de un ledger nuevo.
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                db.execute("DROP VIEW events")
                db.execute("DROP TABLE event_rows")
                db.execute("DROP TABLE event_payloads")
                db.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                           "repo TEXT NOT NULL, tipo TEXT NOT NULL, instante REAL NOT NULL, "
                           "payload TEXT NOT NULL)")
                db.execute("CREATE INDEX events_repo ON events(repo, seq)")
                db.execute("PRAGMA user_version=1")
                db.execute("PRAGMA auto_vacuum=NONE")
                db.execute("VACUUM")

            recibo = ledger.entregar(entrega(), INICIO + 10)
            siguiente = ledger.entregar(entrega(2), INICIO + 15)
            estado = ledger.estado(REPO)
            lote = Tren("cerrado", (recibo,), Congelado(BASE))
            estado = replace(estado, trenes=(lote,))
            ledger.sombra(estado, (), INICIO + 20)
            ledger.sombra(estado, (), INICIO + 30, doble_camino=True)
            ledger.guardar_paso(estado, (), INICIO + 100)
            pausado = replace(estado, pausa=Pausa("conflicto-en-cadena", pr=1))
            for instante in (INICIO + 110, INICIO + 120):
                ledger.guardar_paso(pausado, (), instante)
            terminal = replace(lote, fase=Terminal("ATERRIZADO"))
            vigente = Tren("vigente", (siguiente,), Congelado(BASE))
            ledger.guardar_paso(replace(estado, trenes=(terminal, vigente)), (), INICIO + 200)
            ledger.guardar_paso(Estado(SEGUNDO_REPO), (), INICIO + 220)

            # Dos textos distintos de igual tamaño con el mismo prefijo y sufijo.
            cuerpo = "z" * 32768
            self.payload = '{"cuerpo":"' + cuerpo + 'a' + cuerpo + '"}'
            alterno = self.payload.replace("za", "zb")
            for i in range(24):
                db.execute(INSERTAR, (REPO, "otro", INICIO + 230 + i, self.payload))
            db.execute(INSERTAR, (SEGUNDO_REPO, "distinto", INICIO + 260, self.payload))
            db.execute(INSERTAR, (REPO, "otro", INICIO + 270, alterno))
            db.execute(INSERTAR, (REPO, "otro", INICIO + 280, '{"ñ": 1}'))
            db.execute(INSERTAR, (REPO, "otro", INICIO + 290, '{"ñ":1}'))
            db.execute("INSERT INTO events VALUES (500, ?, 'otro', ?, 'null')", (REPO, INICIO))
            db.execute("DELETE FROM events WHERE seq=500")
        (self.directorio / "config.json").write_text(json.dumps(
            {"repos": {REPO: {}, SEGUNDO_REPO: {}}}))
        carpeta = self.directorio / "hasito" / clave("suite", lote.id)
        carpeta.mkdir(parents=True)
        (carpeta / "evidencia").write_text("cerrado")

    def consultar(self, sql, args=()):
        with closing(sqlite3.connect(self.ruta)) as db:
            return db.execute(sql, args).fetchall()

    def eventos(self):
        return self.consultar("SELECT * FROM events ORDER BY seq")

    def archivo(self):
        stat = self.ruta.stat()
        return stat.st_ino, stat.st_mtime_ns, self.ruta.read_bytes()

    def compactar(self, *args, codigo=0):
        proc = self.cli("ledger", "compactar", *args)
        self.assertEqual(proc.returncode, codigo, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def lectores(self):
        ventana = ("--desde", DESDE, "--hasta", HASTA)
        operaciones = {
            "estado": ("--repo", REPO),
            "vigia": ("--repo", REPO),
            "guardia": ("--repo", REPO, "--seco"),
            "panel": ("--todos",),
            "pausas": ("--repo", REPO, *ventana),
            "latencia": ("--repo", REPO, *ventana),
            "fases": ("--repo", REPO, *ventana),
            "medir": ("--repo", REPO, *ventana),
            "resumen": ("--dia", DIA),
            "archivables": ("--seco",),
        }
        informes = {}
        salidas = {}
        for nombre, argv in operaciones.items():
            args = cli.parser().parse_args((nombre, *argv))
            ahora = AHORA + (172800 if nombre == "archivables" else 0)
            if nombre == "vigia":
                from vigia import vigilar
                launch = subprocess.CompletedProcess([], 0, "state = running\n", "")
                with patch.object(cli, "ARRANQUE", time.monotonic()), patch(
                        "vigia.vigilar", side_effect=lambda *a, **kw: vigilar(
                            *a, **kw, launchctl=lambda *cmd, **opts: launch)):
                    codigo, informe = cli.ejecutar(args, ahora=ahora)
            elif nombre == "guardia":
                from guardia import pasada
                with patch("guardia.pasada", side_effect=lambda *a, **kw: pasada(*a, **kw, ahora=ahora)):
                    codigo, informe = cli.ejecutar(args)
            else:
                codigo, informe = cli.ejecutar(args, ahora=ahora)
            self.assertEqual(codigo, 0, (nombre, informe))
            salida = io.StringIO()
            with redirect_stdout(salida):
                cli.emitir([(codigo, informe)])
            salidas[nombre] = salida.getvalue().encode("utf-8")
            informes[nombre] = informe
        self.assertEqual(informes["vigia"]["vigia"], "tick-vivo")
        self.assertEqual(informes["guardia"]["guardia"], [{"repo": REPO, "casos": []}])
        self.assertEqual(informes["panel"]["errors"], [])
        self.assertEqual(len(informes["pausas"]["episodios"]), 1)
        self.assertEqual(informes["archivables"]["estado"]["mover"]["cantidad"], 1)
        return salidas

    def test_migracion_conserva_eventos_e_informes_y_admite_ticks_y_sql(self):
        antes = self.lectores()
        eventos = self.eventos()
        original = self.ruta.stat()
        self.assertEqual(self.compactar()["estado"], "compactado")
        self.assertEqual(self.ruta.stat().st_ino, original.st_ino)
        self.assertLess(self.ruta.stat().st_size, original.st_size)
        self.assertEqual(self.lectores(), antes)
        self.assertEqual(self.eventos(), eventos)
        self.assertEqual(self.consultar("PRAGMA user_version"), [(3,)])
        self.assertEqual(self.consultar("PRAGMA auto_vacuum"), [(2,)])
        self.assertEqual(self.consultar("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.consultar("PRAGMA foreign_key_check"), [])
        distintos = len({fila[4] for fila in eventos})
        self.assertEqual(self.consultar("SELECT count(*) FROM event_payloads"), [(distintos,)])

        args = cli.parser().parse_args(("tick", "--repo", SEGUNDO_REPO))
        for instante in (AHORA, AHORA + 1):
            codigo, informe = cli.ejecutar(args, ahora=instante, git=GitTren(str(self.raiz / "git")),
                                          observador=Falso(observacion(0)), adaptador=object())
            self.assertEqual(codigo, 0, informe)
        nuevos = self.eventos()[len(eventos):]
        self.assertEqual([fila[:4] for fila in nuevos],
                         [(501, SEGUNDO_REPO, "operativo", AHORA),
                          (502, SEGUNDO_REPO, "operativo", AHORA + 1)])
        self.assertEqual(nuevos[0][4], nuevos[1][4])
        self.lectores()
        self.assertEqual(self.consultar("SELECT count(*) FROM event_payloads"), [(distintos,)])
        with closing(sqlite3.connect(self.ruta, isolation_level=None)) as db:
            db.execute(INSERTAR, (SEGUNDO_REPO, "sql", AHORA + 2, self.payload))
        self.assertEqual(self.consultar(
            "SELECT tipo, json_extract(payload, '$.cuerpo') FROM events WHERE seq=503"),
            [("sql", json.loads(self.payload)["cuerpo"])])
        self.assertEqual(self.consultar("SELECT count(*) FROM event_payloads"), [(distintos,)])

    def test_ledger_nuevo_distingue_texto_de_blob_y_aplica_afinidad(self):
        with closing(Ledger(self.raiz / "nuevo")) as ledger:
            for valor in ("42", 42, b"42", b"42"):
                ledger.db.execute(INSERTAR, (REPO, "sql", AHORA, valor))
            self.assertEqual([tuple(fila) for fila in ledger.db.execute(
                "SELECT typeof(payload), payload FROM events ORDER BY seq")],
                [("text", "42"), ("text", "42"), ("blob", b"42"), ("blob", b"42")])
            self.assertEqual(ledger.db.execute("SELECT count(*) FROM event_payloads").fetchone()[0], 2)

    def test_formato_uno_guarda_fotos_enteras_hasta_compactar(self):
        from test_foto_compacta import DIA_S, cerrados, payload

        estado = cerrados(3)
        inicio = INICIO + DIA_S
        ultimo = inicio + DIA_S + 1
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(estado, (), inicio)
            ledger.guardar_paso(estado, (), ultimo)
            self.assertNotIn("foto_compacta", json.loads(payload(ledger)))
            self.assertEqual(ledger.estado_operativo_hasta(REPO, ultimo), estado)
        self.assertEqual(self.consultar("PRAGMA user_version"), [(1,)])
        self.assertEqual(self.compactar()["estado"], "compactado")
        self.assertEqual(self.consultar("PRAGMA user_version"), [(3,)])

        with closing(Ledger()) as ledger:
            ledger.guardar_paso(estado, (), ultimo + 1)
            self.assertTrue(json.loads(payload(ledger))["foto_compacta"])
            self.assertEqual(ledger.estado_operativo_hasta(REPO, ultimo + 1), estado)

    def test_seco_e_idempotencia_no_escriben(self):
        antes = self.archivo()
        nombres = set(self.directorio.iterdir())
        eventos = self.eventos()
        unicos = {fila[4] for fila in eventos}
        seco = self.compactar("--seco")
        self.assertEqual(seco["filas"], len(eventos))
        self.assertEqual(seco["payloads_distintos"], len(unicos))
        self.assertEqual(seco["bytes_payloads_actuales"], sum(len(f[4].encode()) for f in eventos))
        self.assertEqual(seco["bytes_payloads_unicos"], sum(len(p.encode()) for p in unicos))
        self.assertEqual(self.archivo(), antes)
        self.assertEqual(set(self.directorio.iterdir()), nombres)
        self.compactar()
        despues = self.archivo()
        self.assertEqual(self.compactar("--seco"), seco)
        self.assertEqual(self.compactar()["estado"], "ya-compactado")
        self.assertEqual(self.archivo(), despues)

    def test_candados_aplazan_sin_escribir(self):
        antes = self.archivo()
        with (self.directorio / "programa.lock").open("a") as candado:
            fcntl.flock(candado, fcntl.LOCK_SH)
            self.assertEqual(self.compactar(codigo=75)["candado"], "ocupado")
        with closing(sqlite3.connect(self.ruta)) as db:
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.compactar(codigo=75)["candado"], "ledger-ocupado")
        self.assertEqual(self.archivo(), antes)

    def test_muerte_durante_publicacion_revierte_al_formato_anterior(self):
        # Añade páginas ajenas a events para forzar varios pasos de la copia final.
        with closing(sqlite3.connect(self.ruta, isolation_level=None)) as db:
            db.execute("CREATE TABLE carga (cuerpo BLOB)")
            db.execute("INSERT INTO carga VALUES (zeroblob(3 * 1024 * 1024))")
        antes = self.ruta.read_bytes()
        guion = """import os, sqlite3, sys
from contextlib import closing
sys.path.insert(0, sys.argv[1])
import compactacion_ledger as modulo
from ledger import Ledger
copiar = modulo.copiar
def inyectar(origen, destino):
    if origen.execute('PRAGMA user_version').fetchone()[0] == Ledger.VERSION:
        with closing(sqlite3.connect(sys.argv[2], timeout=0)) as otro:
            try:
                otro.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as exc:
                if str(exc) != 'database is locked':
                    raise
            else:
                raise AssertionError('SQLite dejó escribir durante la conversión')
        def cortar(estado, restantes, total):
            if 0 < restantes < total:
                os._exit(17)
        origen.backup(destino, pages=256, progress=cortar)
    else:
        copiar(origen, destino)
modulo.copiar = inyectar
modulo.compactar()
"""
        proc = subprocess.run([sys.executable, "-I", "-c", guion, str(RAIZ), str(self.ruta)],
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 17, proc.stdout + proc.stderr)
        self.assertEqual(self.consultar("PRAGMA user_version"), [(1,)])
        self.assertEqual(self.consultar("PRAGMA auto_vacuum"), [(0,)])
        self.assertEqual(self.ruta.read_bytes(), antes)
        self.assertEqual(self.compactar()["estado"], "compactado")
