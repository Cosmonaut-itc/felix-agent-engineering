"""Equivalencia del ledger histórico y recuperación de una compactación interrumpida."""

from contextlib import closing, redirect_stdout
from dataclasses import replace
import ast
import fcntl
import io
import json
import os
from random import Random
import shutil
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch
import zlib

from test_tren import Aislado, BASE, RAIZ, REPO, cli, entrega, observacion

import almacenamiento_eventos
from dominio import Congelado, Estado, Pausa, Terminal, Tren, clave
from git_ops import GitTren
from ledger import Ledger, directorio_estado, lectura_medicion
from observador import Falso


SEGUNDO_REPO = "example/otro"
DIA = "2025-01-01"
DESDE = DIA + "T00:00:00Z"
HASTA = "2025-01-02T00:00:00Z"
INICIO = 1735689600
AHORA = INICIO + 360
INSERTAR = "INSERT INTO events(repo, tipo, instante, payload) VALUES (?, ?, ?, ?)"


def crear_eventos_v2(db):
    """Esquema del ledger distribuido antes de la compresión."""
    db.executescript("""
        CREATE TABLE event_payloads (id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
        CREATE INDEX event_payloads_huella ON event_payloads(
            length(CAST(payload AS BLOB)), substr(CAST(payload AS BLOB), 1, 32),
            substr(CAST(payload AS BLOB), -32));
        CREATE TABLE event_rows (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, tipo TEXT NOT NULL,
            instante REAL NOT NULL, payload_id INTEGER NOT NULL REFERENCES event_payloads(id));
        CREATE INDEX event_rows_repo ON event_rows(repo, seq);
        CREATE VIEW events AS SELECT e.seq, e.repo, e.tipo, e.instante, p.payload
            FROM event_rows e CROSS JOIN event_payloads p WHERE p.id=e.payload_id;
        CREATE TRIGGER events_insertar INSTEAD OF INSERT ON events BEGIN
            INSERT INTO event_payloads(payload) SELECT NEW.payload
                WHERE NOT EXISTS (SELECT 1 FROM event_payloads WHERE payload=NEW.payload);
            INSERT INTO event_rows(seq, repo, tipo, instante, payload_id)
                VALUES (NEW.seq, NEW.repo, NEW.tipo, NEW.instante,
                        (SELECT id FROM event_payloads WHERE payload=NEW.payload));
        END;
        PRAGMA user_version=2;
    """)


def sqlite_con_sqlar(caso):
    # En macOS se promete la CLI del sistema; el PATH puede traer otra sin sqlar.
    sqlite_cli = "/usr/bin/sqlite3" if sys.platform == "darwin" else shutil.which("sqlite3")
    if sqlite_cli is None:
        caso.skipTest("el host no tiene la CLI sqlite3")
    caso.assertTrue(os.path.exists(sqlite_cli), "falta la CLI sqlite3 de macOS")
    sonda = subprocess.run([sqlite_cli, ":memory:",
                            "SELECT sqlar_uncompress(sqlar_compress(X'00'), 1)"],
                           capture_output=True, timeout=10)
    if (sonda.returncode and b"no such function: sqlar_" in sonda.stderr
            and sys.platform != "darwin"):
        caso.skipTest("la CLI sqlite3 del host no trae sqlar")
    caso.assertEqual(sonda.returncode, 0, sonda.stderr)
    return sqlite_cli


class CasoCompactarLedger:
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
            db.execute("DROP VIEW events")
            db.execute("DROP TABLE event_rows")
            db.execute("DROP TABLE event_payloads")
            if self.version == 2:
                crear_eventos_v2(db)
            else:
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
            repetido = self.payload.encode("utf-8")
            self.binario = bytes(Random(8940).randbytes(128))
            # Los lectores de JSON usan los repos inscritos. El SQL del ledger
            # también admite blobs arbitrarios y cadenas que no son JSON.
            for payload in (repetido, repetido, self.binario, b"", ""):
                db.execute(INSERTAR, ("ejemplo/binarios", "otro", INICIO + 295, payload))
            db.execute("INSERT INTO events VALUES (500, ?, 'otro', ?, 'null')", (REPO, INICIO))
            db.execute("DELETE FROM " + ("event_rows" if self.version == 2 else "events")
                       + " WHERE seq=500")
            if self.version == 2:
                db.execute("DELETE FROM event_payloads WHERE payload='null'")
        (self.directorio / "config.json").write_text(json.dumps(
            {"repos": {REPO: {}, SEGUNDO_REPO: {}}}))
        carpeta = self.directorio / "hasito" / clave("suite", lote.id)
        carpeta.mkdir(parents=True)
        (carpeta / "evidencia").write_text("cerrado")

    def consultar(self, sql, args=()):
        with lectura_medicion(self.directorio) as db:
            return [tuple(fila) for fila in db.execute(sql, args)]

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
        self.assertEqual(self.consultar("PRAGMA user_version"), [(Ledger.VERSION,)])
        self.assertEqual(self.ruta.stat().st_ino, original.st_ino)
        self.assertLess(self.ruta.stat().st_size, original.st_size)
        self.assertEqual(self.lectores(), antes)
        self.assertEqual(self.eventos(), eventos)
        self.assertEqual(self.consultar("PRAGMA user_version"), [(Ledger.VERSION,)])
        self.assertEqual(self.consultar("PRAGMA auto_vacuum"), [(2,)])
        self.assertEqual(self.consultar("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.consultar("PRAGMA foreign_key_check"), [])
        distintos = len({fila[4] for fila in eventos})
        self.assertEqual(self.consultar("SELECT count(*) FROM event_payloads"), [(distintos,)])
        self.assertEqual(self.consultar(
            "SELECT count(*) FROM event_payloads WHERE length(payload) < tamano AND tipo='blob'"),
            [(1,)])
        self.assertEqual(self.consultar(
            "SELECT payload, tamano FROM event_payloads WHERE payload=?", (self.binario,)),
            [(self.binario, len(self.binario))])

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
        from ledger import conectar_ledger
        with closing(conectar_ledger(self.ruta, isolation_level=None)) as db:
            db.execute(INSERTAR, (SEGUNDO_REPO, "sql", AHORA + 2, self.payload))
        self.assertEqual(self.consultar(
            "SELECT tipo, json_extract(payload, '$.cuerpo') FROM events WHERE seq=503"),
            [("sql", json.loads(self.payload)["cuerpo"])])
        self.assertEqual(self.consultar("SELECT count(*) FROM event_payloads"), [(distintos,)])

    def test_cli_sqlite_lee_la_vista_convertida(self):
        sqlite_cli = sqlite_con_sqlar(self)
        self.compactar()
        self.assertEqual(self.consultar("PRAGMA user_version"), [(Ledger.VERSION,)])
        sql = ("SELECT seq, typeof(payload), hex(CAST(payload AS BLOB)) "
               "FROM events ORDER BY seq")
        desde_python = "".join(f"{seq}|{tipo}|{hexadecimal}\n"
                               for seq, tipo, hexadecimal in self.consultar(sql))
        cli_sqlite = subprocess.run([sqlite_cli, "-batch", "-readonly", str(self.ruta), sql],
                                    capture_output=True, timeout=10)
        self.assertEqual(cli_sqlite.returncode, 0, cli_sqlite.stderr)
        self.assertEqual(cli_sqlite.stdout, desde_python.encode("ascii"))

    def test_formato_legado_guarda_fotos_enteras_hasta_compactar(self):
        from test_foto_compacta import DIA_S, cerrados, payload

        estado = cerrados(3)
        inicio = INICIO + DIA_S
        ultimo = inicio + DIA_S + 1
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(estado, (), inicio)
            ledger.guardar_paso(estado, (), ultimo)
            self.assertNotIn("foto_compacta", json.loads(payload(ledger)))
            self.assertEqual(ledger.estado_operativo_hasta(REPO, ultimo), estado)
        self.assertEqual(self.consultar("PRAGMA user_version"), [(almacenamiento_eventos.VERSION_ESCRITOR + self.version,)])
        self.assertEqual(self.compactar()["estado"], "compactado")
        self.assertEqual(self.consultar("PRAGMA user_version"), [(Ledger.VERSION,)])

        with closing(Ledger()) as ledger:
            ledger.guardar_paso(estado, (), ultimo + 1)
            self.assertTrue(json.loads(payload(ledger))["foto_compacta"])
            self.assertEqual(ledger.estado_operativo_hasta(REPO, ultimo + 1), estado)

    def test_seco_e_idempotencia_no_escriben(self):
        antes = self.archivo()
        nombres = set(self.directorio.iterdir())
        eventos = self.eventos()

        def contenido(valor):
            return valor.encode("utf-8") if isinstance(valor, str) else valor

        unicos = [contenido(valor) for valor in {fila[4] for fila in eventos}]
        seco = self.compactar("--seco")
        self.assertEqual(seco["filas"], len(eventos))
        self.assertEqual(seco["payloads_distintos"], len(unicos))
        self.assertEqual(seco["bytes_payloads_actuales"], sum(len(contenido(f[4])) for f in eventos))
        self.assertEqual(seco["bytes_payloads_unicos"], sum(map(len, unicos)))
        comprimidos = sum(min(len(p), len(zlib.compress(p))) for p in unicos)
        self.assertEqual(seco["bytes_payloads_comprimidos"], comprimidos)
        self.assertEqual(seco["bytes_ahorro_estimado"],
                         seco["bytes_payloads_actuales"] - seco["bytes_payloads_unicos"])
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
        self.assertEqual(self.consultar("PRAGMA user_version"), [(self.version,)])
        self.assertEqual(self.consultar("PRAGMA auto_vacuum"), [(0 if self.version == 1 else 2,)])
        self.assertEqual(self.ruta.read_bytes(), antes)
        self.assertEqual(self.compactar()["estado"], "compactado")


class CompactarLedgerV1Tests(CasoCompactarLedger, Aislado):
    version = 1


class CompactarLedgerV2Tests(CasoCompactarLedger, Aislado):
    version = 2


class LedgerComprimidoTests(Aislado):
    def test_sqlar_coincide_con_cli_en_valor_tipo_y_error(self):
        sqlite_cli = sqlite_con_sqlar(self)
        comprimido = f"X'{zlib.compress(b'a' * 1000).hex()}'"
        vacio_comprimido = f"X'{zlib.compress(b'').hex()}'"
        casos = [
            (f"sqlar_compress({valor})", None)
            for valor in ("'hola'", "'ñ'", "42", "3.25", "NULL", "''", "X''", "X'00'",
                          "zeroblob(1000)", "zeroblob(1048576)")
        ]
        casos.extend([
            ("sqlar_uncompress(NULL, 0)", None),
            ("sqlar_uncompress('hola', -1)", None),
            ("sqlar_uncompress('hola', NULL)", None),
            ("sqlar_uncompress('ñ', 2)", None),
            ("sqlar_uncompress(42, 2)", None),
            ("sqlar_uncompress(X'61', '1cadena')", None),
            ("sqlar_uncompress(X'', 0)", None),
            ("sqlar_uncompress(X'00', -1)", None),
            ("sqlar_uncompress(X'6162', 2)", None),
            (f"sqlar_uncompress({comprimido}, 1000)", None),
            (f"sqlar_uncompress({comprimido}, 1001)", None),
            (f"sqlar_uncompress({vacio_comprimido}, 1)", None),
            (f"sqlar_uncompress({comprimido}, 999)", "error in uncompress()"),
            ("sqlar_uncompress('abcd', 100)", "error in uncompress()"),
            ("sqlar_uncompress(NULL, 100)", "error in uncompress()"),
            ("sqlar_uncompress(X'00', 100)", "error in uncompress()"),
        ])
        conectar = getattr(almacenamiento_eventos, "conectar_ledger", sqlite3.connect)
        with closing(conectar(":memory:")) as db:
            for expresion, error in casos:
                sql = ("SELECT typeof(valor) || '|' || hex(CAST(valor AS BLOB)) "
                       f"FROM (SELECT {expresion} AS valor)")
                with self.subTest(expresion=expresion):
                    consola = subprocess.run([sqlite_cli, "-batch", ":memory:", sql],
                                             capture_output=True, text=True, timeout=10)
                    if error:
                        self.assertNotEqual(consola.returncode, 0)
                        self.assertTrue(consola.stderr.rstrip().endswith(error), consola.stderr)
                        with self.assertRaises(sqlite3.OperationalError):
                            db.execute(sql).fetchone()
                    else:
                        self.assertEqual(consola.returncode, 0, consola.stderr)
                        self.assertEqual(db.execute(sql).fetchone()[0] + "\n", consola.stdout)

    def test_ledger_nuevo_distingue_texto_de_blob_y_aplica_afinidad(self):
        with closing(Ledger(self.raiz / "nuevo")) as ledger:
            self.assertEqual(ledger.db.execute("PRAGMA user_version").fetchone()[0], Ledger.VERSION)
            for valor in ("42", 42, b"42", b"42"):
                ledger.db.execute(INSERTAR, (REPO, "sql", AHORA, valor))
            self.assertEqual([tuple(fila) for fila in ledger.db.execute(
                "SELECT typeof(payload), payload FROM events ORDER BY seq")],
                [("text", "42"), ("text", "42"), ("blob", b"42"), ("blob", b"42")])
            self.assertEqual(ledger.db.execute("SELECT count(*) FROM event_payloads").fetchone()[0], 2)

    def test_toda_conexion_al_ledger_pasa_por_el_registro_de_sqlar(self):
        # El caché de GitHub tiene su propia base. Cualquier conexión nueva en
        # los módulos del tren debe usar conectar_ledger o justificar otra base.
        conexiones = []
        for ruta in sorted([*RAIZ.glob("*.py"), RAIZ / "pao-tren"]):
            codigo = ast.parse(ruta.read_text())
            modulos = {alias.asname or alias.name for nodo in ast.walk(codigo)
                       if isinstance(nodo, ast.Import) for alias in nodo.names
                       if alias.name == "sqlite3"}
            for nodo in ast.walk(codigo):
                if (isinstance(nodo, ast.Attribute) and nodo.attr == "connect"
                        and isinstance(nodo.value, ast.Name) and nodo.value.id in modulos):
                    conexiones.append(ruta.name)
                if isinstance(nodo, ast.ImportFrom) and nodo.module == "sqlite3":
                    conexiones.extend(ruta.name for alias in nodo.names
                                      if alias.name in {"connect", "*"})
        self.assertEqual(conexiones, ["almacenamiento_eventos.py", "cache_github.py"])
