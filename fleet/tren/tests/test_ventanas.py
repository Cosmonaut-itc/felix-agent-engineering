"""Ventanas de migración y avisos de migración: repos git temporales, sin GitHub real."""
import argparse
import calendar
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(RAIZ / "tests"))

import ventanas  # noqa: E402
import ventanas_referencia as referencia  # noqa: E402
from dominio import Entrega  # noqa: E402
from feedback import EscritorGitHub  # noqa: E402
from ledger import Ledger, candado_programa, conectar_ledger  # noqa: E402

REPO = "example/project"
AHORA = calendar.timegm((2026, 12, 1, 12, 0, 0))
OPUS_A = ("opus-5.5", "/r/a.md")
OPUS_B = ("opus-5.5", "/r/b.md")
PREVIO = "b" * 40
CERO = "00000000-0000-0000-0000-000000000000"
GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True, env=GIT_ENV).stdout.strip()


def revisor(modelo, head, **extra):
    """Un APTO high sobre `head`. `modelo` puede ser un par (`modelo`, `reporte`)."""
    if isinstance(modelo, tuple):
        modelo, extra["reporte"] = modelo
    return dict({"modelo": modelo, "esfuerzo": "high", "veredicto": "APTO", "head": head}, **extra)


class Mundo:
    """Un origen bare y un clon de trabajo con journals de drizzle sintéticos."""

    def __init__(self, raiz, directorios):
        self.origen = raiz / "origen.git"
        self.trabajo = raiz / "trabajo"
        for ruta in (self.origen, self.trabajo):
            ruta.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", str(self.origen)], check=True, env=GIT_ENV)
        git(self.origen, "symbolic-ref", "HEAD", "refs/heads/main")
        subprocess.run(["git", "init", "-q", str(self.trabajo)], check=True, env=GIT_ENV)
        git(self.trabajo, "symbolic-ref", "HEAD", "refs/heads/main")
        git(self.trabajo, "remote", "add", "origin", str(self.origen))
        for carpeta, cuantas in directorios:
            for idx in range(cuantas):
                self.migracion(carpeta, idx, f"inicial{idx}")
        self.commit("semilla")
        git(self.trabajo, "push", "-q", "origin", "main")

    def migracion(self, carpeta, idx, nombre, when=None, prev=None, snapshot=True, id_=None, numero=None):
        """`numero` es el prefijo del tag y del snapshot; por omisión igual al idx (sin desfase)."""
        base = self.trabajo / carpeta
        (base / "meta").mkdir(parents=True, exist_ok=True)
        diario = base / "meta/_journal.json"
        datos = (json.loads(diario.read_text()) if diario.exists()
                 else {"version": "7", "dialect": "postgresql", "entries": []})
        previo = CERO
        for entrada in datos["entries"]:
            ruta = base / f"meta/{entrada['tag'][:4]}_snapshot.json"
            if ruta.exists():
                previo = json.loads(ruta.read_text())["id"]
        numero = idx if numero is None else numero
        tag = f"{numero:04d}_{nombre}"
        datos["entries"].append({"idx": idx, "version": "7", "breakpoints": True, "tag": tag,
                                 "when": 1000 + 10 * idx if when is None else when})
        diario.write_text(json.dumps(datos, indent=2))
        (base / f"{tag}.sql").write_text(f"-- {tag}\n")
        if snapshot:
            (base / f"meta/{numero:04d}_snapshot.json").write_text(json.dumps(
                {"id": id_ or f"id-{tag}", "prevId": previo if prev is None else prev}))
        return tag

    def archivo(self, ruta, texto="x\n"):
        destino = self.trabajo / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(texto)

    def commit(self, mensaje):
        git(self.trabajo, "add", "-A")
        git(self.trabajo, "commit", "-q", "-m", mensaje)
        return git(self.trabajo, "rev-parse", "HEAD")

    def rama(self, nombre):
        git(self.trabajo, "checkout", "-q", "-B", nombre, "origin/main")

    def aterrizar(self, rama):
        git(self.trabajo, "checkout", "-q", "-B", "main", "origin/main")
        git(self.trabajo, "merge", "-q", "--ff-only", rama)
        git(self.trabajo, "push", "-q", "origin", "main")

    def cambio_en_main(self, nombre):
        self.rama("main-" + nombre)
        self.archivo(nombre + ".md")
        self.commit(nombre)
        self.aterrizar("main-" + nombre)


class Escritor:
    def __init__(self):
        self.llamadas = []

    def comentario(self, repo, pr, clave, texto):
        self.llamadas.append((repo, pr, clave, texto))
        return "https://example.test/comentario"


class Base(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(tempfile.mkdtemp(prefix="pao-tren-ventanas-"))
        self.addCleanup(shutil.rmtree, self.raiz)
        self.mundos = 0
        variables = {"HOME": str(self.raiz / "home"), "XDG_STATE_HOME": str(self.raiz / "state"),
                     "XDG_CONFIG_HOME": str(self.raiz / "config"), "XDG_DATA_HOME": str(self.raiz / "data"),
                     "XDG_CACHE_HOME": str(self.raiz / "cache"),
                     "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        entorno = patch.dict(os.environ, variables)
        entorno.start()
        self.addCleanup(entorno.stop)
        Ledger().close()
        self.config = self.raiz / "state/pao-tren/config.json"
        self.preparar()
        self.escritor = Escritor()
        self.etiquetas_por_pr = {}

    def preparar(self, directorios=(("apps/api/drizzle/", 3),), duracion_h=72, heads=()):
        self.mundos += 1
        raiz = self.raiz / f"mundo{self.mundos}"
        raiz.mkdir()
        self.mundo = Mundo(raiz, directorios)
        self.carpetas = [c for c, _ in directorios]
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps({"repos": {REPO: {
            "git": str(self.mundo.trabajo),
            "sensibles": {"ci": [".github/*"], "gobierno": ["AGENTS.md"], "lockfiles": ["*lock*"]},
            "etiquetas_alto_riesgo": ["alto-riesgo"],
            "heads_autorizados": list(heads),
            "ventanas": {"migraciones": self.carpetas, "duracion_h": duracion_h}}}}, indent=2))
        return self.mundo

    def pr_con_alta(self, nombre, idx=3, extra=None, carpeta=None, **opciones):
        """Una rama desde main con una alta de migración; devuelve el head."""
        self.mundo.rama(nombre)
        self.mundo.migracion(carpeta or self.carpetas[0], idx, nombre, **opciones)
        for ruta in extra or ():
            self.mundo.archivo(ruta)
        return self.mundo.commit(nombre)

    def etiquetas(self, repo, pr):
        return self.etiquetas_por_pr.get(pr, [])

    def correr(self, vivas, seco=False, reloj=AHORA, **opciones):
        opciones.setdefault("escritor", self.escritor)
        return ventanas.pasada(REPO, self.config, seco=seco, reloj=lambda: reloj, etiquetas=self.etiquetas,
                               vivas=lambda repo: vivas, dormir=lambda s: None, **opciones)

    def heads_autorizados(self):
        return json.loads(self.config.read_text())["repos"][REPO]["heads_autorizados"]

    def eventos(self, *tipos):
        db = conectar_ledger(self.raiz / "state/pao-tren/ledger.sqlite3")
        try:
            filas = db.execute("SELECT tipo, payload FROM events ORDER BY seq").fetchall()
        finally:
            db.close()
        return [(tipo, json.loads(payload)) for tipo, payload in filas
                if tipo in (tipos or ("ventana-dada", "autorizado-apto-doble", "ventana-negada"))]

    def respaldos(self):
        return sorted(self.config.parent.glob("config.json.antes-ventanas-*"))

    @staticmethod
    def apto(head, revisores):
        """Cada revisor es un `modelo`, un par (`modelo`, `reporte`) o la entrada completa."""
        return json.dumps({"head": head, "veredicto": "APTO", "hallazgos_abiertos": 0,
                           "verificado": "Verificado",
                           "revisores": [r if isinstance(r, dict) else revisor(r, head) for r in revisores]})


class VentanasTests(Base):
    def test_ventana_a_un_head_sincronizado(self):
        head = self.pr_con_alta("a")
        codigo, plan = self.correr([(101, head, None)], seco=True)
        self.assertEqual((codigo, plan["plan"], plan["sin_ventana"], plan["apto_doble"]), (0, {head: 101}, [], []))
        self.assertEqual(self.heads_autorizados(), [])
        self.assertEqual(self.respaldos(), [])
        antes = self.config.read_bytes()
        codigo, plan = self.correr([(101, head, None)])
        self.assertEqual((codigo, plan["hechos"]), (0, [head]))
        self.assertEqual(self.heads_autorizados(), [{"head": head, "ventana": {
            "inicio": ventanas.utc(AHORA), "fin": ventanas.utc(AHORA + 72 * 3600)}}])
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual([r.read_bytes() for r in self.respaldos()], [antes])
        self.assertEqual(self.eventos(), [("ventana-dada", {
            "pr": 101, "head": head, "inicio": ventanas.utc(AHORA), "fin": ventanas.utc(AHORA + 72 * 3600),
            "main": git(self.mundo.trabajo, "rev-parse", "origin/main"), "apto_doble": False})])
        self.assertEqual(self.escritor.llamadas, [])

    def test_repetir_la_pasada_no_escribe_ni_comenta_otra_vez(self):
        head = self.pr_con_alta("a")
        self.correr([(101, head, None)])
        config, respaldos, eventos = self.config.read_bytes(), self.respaldos(), self.eventos()
        codigo, plan = self.correr([(101, head, None)], reloj=AHORA + 3600)
        self.assertEqual((codigo, plan["plan"], plan.get("hechos")), (0, {}, None))
        self.assertEqual((self.config.read_bytes(), self.respaldos(), self.eventos()), (config, respaldos, eventos))

    def test_renueva_la_ventana_cuando_queda_menos_del_margen(self):
        head = self.pr_con_alta("a")
        self.correr([(101, head, None)])
        tarde = AHORA + 67 * 3600
        self.correr([(101, head, None)], reloj=tarde)
        self.assertEqual(self.heads_autorizados(), [{"head": head, "ventana": {
            "inicio": ventanas.utc(tarde), "fin": ventanas.utc(tarde + 72 * 3600)}}])

    def test_idx_repetido_se_niega_y_avisa_con_el_numero_que_le_toca(self):
        self.pr_con_alta("b")
        self.mundo.migracion(self.carpetas[0], 4, "b2")
        propio = self.mundo.commit("b2")
        self.pr_con_alta("a")
        self.mundo.aterrizar("a")
        codigo, plan = self.correr([(102, propio, None)], seco=True)
        self.assertEqual((codigo, plan["plan"]), (0, {}))
        self.assertEqual(self.escritor.llamadas, [])
        codigo, plan = self.correr([(102, propio, None)])
        self.assertEqual((codigo, plan["plan"]), (0, {}))
        self.assertEqual(self.heads_autorizados(), [])
        self.assertEqual(self.respaldos(), [])
        main = git(self.mundo.trabajo, "rev-parse", "origin/main")
        self.assertEqual(self.eventos(), [("ventana-negada", {
            "pr": 102, "head": propio, "main": main, "motivo": "journal-no-sincronizado-con-main",
            "directorio": self.carpetas[0]})])
        (repo, pr, _, texto), = self.escritor.llamadas
        self.assertEqual((repo, pr), (REPO, 102))
        for esperado in ("`0003_a`", "idx 3", "`0003_b` pasa a `0004_b`", "`0004_b2` pasa a `0005_b2`",
                         "renumera quien aterriza segundo", "`apps/api/drizzle/`"):
            self.assertIn(esperado, texto)
        # La misma pasada otra vez no repite ni el evento ni el comentario.
        self.correr([(102, propio, None)])
        self.assertEqual((len(self.eventos()), len(self.escritor.llamadas)), (1, 1))
        # Un main nuevo sin cambios de migración: otro evento, el mismo aviso.
        self.mundo.cambio_en_main("lectura")
        self.correr([(102, propio, None)])
        self.assertEqual((len(self.eventos()), len(self.escritor.llamadas)), (2, 1))
        # Otra migración aterriza: main cambia de journal y el número del PR también.
        self.mundo.rama("c")
        self.mundo.migracion(self.carpetas[0], 4, "c")
        self.mundo.commit("c")
        self.mundo.aterrizar("c")
        self.correr([(102, propio, None)])
        self.assertEqual(len(self.escritor.llamadas), 2)
        self.assertIn("`0003_b` pasa a `0005_b`", self.escritor.llamadas[1][3])

    def test_otros_motivos_se_avisan_una_vez_con_su_motivo_literal(self):
        snap = self.pr_con_alta("s", prev="otro")
        main_tocada = self.pr_con_alta("m")
        self.mundo.archivo(self.carpetas[0] + "0001_inicial1.sql", "-- editada\n")
        main_tocada = self.mundo.commit("edita")
        cuando = self.pr_con_alta("w", when=1)
        self.correr([(1, snap, None), (2, main_tocada, None), (3, cuando, None)])
        textos = {pr: texto for _, pr, _, texto in self.escritor.llamadas}
        self.assertIn("`snapshot-mal-encadenado:0003`", textos[1])
        self.assertIn("`toca-migraciones-de-main:0001_inicial1.sql`", textos[2])
        self.assertIn("`when-no-creciente:0003_w`", textos[3])
        self.assertEqual(sorted(e["motivo"] for _, e in self.eventos()), [
            "snapshot-mal-encadenado:0003", "toca-migraciones-de-main:0001_inicial1.sql",
            "when-no-creciente:0003_w"])
        self.correr([(1, snap, None), (2, main_tocada, None), (3, cuando, None)])
        self.assertEqual(len(self.escritor.llamadas), 3)

    def test_sensible_sin_ok_se_niega_sin_avisar_y_con_ok_se_concede(self):
        head = self.pr_con_alta("a", extra=[".github/workflows/ci.yml"])
        codigo, plan = self.correr([(101, head, None)])
        self.assertEqual(plan["plan"], {})
        self.assertEqual(self.eventos(), [("ventana-negada", {
            "pr": 101, "head": head, "main": git(self.mundo.trabajo, "rev-parse", "origin/main"),
            "motivo": "sensible-sin-ok-de-felix:ci", "directorio": ""})])
        self.assertEqual(self.escritor.llamadas, [])
        # El OK previo de Felix, como SHA suelta, se conserva y gana la ventana en su lugar.
        config = json.loads(self.config.read_text())
        config["repos"][REPO]["heads_autorizados"] = ["a" * 40, head]
        self.config.write_text(json.dumps(config))
        self.correr([(101, head, None)])
        autorizados = self.heads_autorizados()
        self.assertEqual([ventanas.cabeza(e) for e in autorizados], ["a" * 40, head])
        self.assertEqual(autorizados[1]["ventana"]["fin"], ventanas.utc(AHORA + 72 * 3600))

    def test_alto_riesgo_sin_ok_se_niega(self):
        head = self.pr_con_alta("a")
        self.etiquetas_por_pr[101] = ["alto-riesgo", "otra"]
        self.correr([(101, head, None)])
        self.assertEqual(self.heads_autorizados(), [])
        self.assertEqual([e["motivo"] for _, e in self.eventos()], ["alto-riesgo-sin-ok-de-felix"])

    def test_apto_doble_autoriza_sensible_con_migracion_y_deja_la_procedencia(self):
        head = self.pr_con_alta("a", extra=["AGENTS.md"])
        apto = self.apto(head, ["gpt-6.2-sol", "opus-5.5"])
        codigo, plan = self.correr([(101, head, apto)], seco=True)
        self.assertEqual((plan["plan"], plan["sin_ventana"], plan["apto_doble"]), ({head: 101}, [], [head]))
        self.correr([(101, head, apto)])
        self.assertEqual(self.heads_autorizados(), [{"head": head, "ventana": {
            "inicio": ventanas.utc(AHORA), "fin": ventanas.utc(AHORA + 72 * 3600)}}])
        tipos = [(t, e["head"]) for t, e in self.eventos()]
        self.assertEqual(tipos, [("autorizado-apto-doble", head), ("ventana-dada", head)])
        self.assertIs(self.eventos("ventana-dada")[0][1]["apto_doble"], True)
        procedencia = json.loads(ventanas.estado_ruta(REPO).read_text())["apto_doble"][head]
        self.assertEqual((procedencia["pr"], procedencia["autorizado_por"], procedencia["apto"]), (101, "apto-doble", apto))

    def test_sonnet_ocupa_el_asiento_de_sol_y_sin_opus_no_hay_apto_doble(self):
        head = self.pr_con_alta("a", extra=["AGENTS.md"])
        self.assertEqual(self.correr([(101, head, self.apto(head, ["sonnet-5.5", "opus-5.5"]))],
                                     seco=True)[1]["plan"], {head: 101})
        for modelos in (["gpt-6.2-sol", "sonnet-5.5"], ["opus-5.5"], []):
            self.assertEqual(self.correr([(101, head, self.apto(head, modelos))], seco=True)[1]["plan"], {})

    def test_apto_doble_sin_migracion_entra_como_head_simple(self):
        self.mundo.rama("sin")
        self.mundo.archivo("AGENTS.md")
        head = self.mundo.commit("gobierno")
        apto = self.apto(head, ["gpt-6.2-sol", "opus-5.5"])
        codigo, plan = self.correr([(101, head, apto)], seco=True)
        self.assertEqual((plan["plan"], plan["sin_ventana"]), ({head: 101}, [head]))
        self.correr([(101, head, apto)])
        self.assertEqual(self.heads_autorizados(), [{"head": head}])
        self.assertEqual([(t, e["con_ventana"]) for t, e in self.eventos()], [("autorizado-apto-doble", False)])
        # Repetir la pasada no vuelve a autorizar ni a respaldar.
        self.correr([(101, head, apto)], reloj=AHORA + 7200)
        self.assertEqual(len(self.heads_autorizados()), 1)
        self.assertEqual(len(self.respaldos()), 1)

    def test_sin_migracion_y_sin_apto_doble_no_hace_nada(self):
        self.mundo.rama("sin")
        self.mundo.archivo("README.md")
        head = self.mundo.commit("docs")
        codigo, plan = self.correr([(101, head, None)])
        self.assertEqual((codigo, plan["plan"], self.heads_autorizados(), self.eventos()), (0, {}, [], []))

    def test_apto_ajeno_o_ilegible_no_autoriza(self):
        head = self.pr_con_alta("a", extra=["AGENTS.md"])
        ajeno = self.apto("b" * 40, ["gpt-6.2-sol", "opus-5.5"])
        archivo = self.raiz / "apto.json"
        archivo.write_text(self.apto(head, ["gpt-6.2-sol", "opus-5.5"]))
        for apto, esperado in ((ajeno, False), ("https://example.test/apto", False), (None, False),
                               ("{no es json", False), (str(self.raiz / "falta.json"), False),
                               (str(archivo), True)):
            self.assertIs(ventanas.apto_doble(apto, head, AHORA), esperado, apto)

    def test_cierre_por_comando_no_sustituye_al_apto_doble(self):
        # SEN-9220: el cierre por comando no es un veredicto de revisor. El
        # autorizador sólo lee `revisores` sobre el head que se entrega.
        head = self.pr_con_alta("a", extra=["AGENTS.md"])
        previo = "b" * 40

        def con(revisores, extra=None):
            d = json.loads(self.apto(head, []))
            d["revisores"] = revisores
            d.update(extra or {})
            return json.dumps(d)

        def r(modelo, sobre):
            return {"modelo": modelo, "esfuerzo": "high", "veredicto": "APTO", "head": sobre}

        cierre = {"modelo": "comando", "esfuerzo": "high", "veredicto": "APTO", "head": head}
        casos = (
            # Los dos revisores sobre el head entregado, con o sin cierre en el JSON.
            ([r("gpt-6.2-sol", head), r("opus-5.5", head)], None, True),
            ([r("gpt-6.2-sol", head), r("opus-5.5", head), cierre], {"cierre": "comando"}, True),
            # Revisores de un head anterior: el cierre por comando no los renueva.
            ([r("gpt-6.2-sol", previo), r("opus-5.5", previo)], {"cierre": "comando"}, False),
            ([r("gpt-6.2-sol", head), r("opus-5.5", previo)], {"cierre": "comando"}, False),
            ([r("gpt-6.2-sol", previo), r("opus-5.5", head)], {"cierre": "comando"}, False),
            # Un cierre por comando no ocupa ningún asiento.
            ([cierre], {"cierre": "comando"}, False),
            ([r("gpt-6.2-sol", head), cierre], {"cierre": "comando"}, False),
            ([r("opus-5.5", head), cierre], {"cierre": "comando"}, False),
        )
        for revisores, extra, esperado in casos:
            apto = con(revisores, extra)
            self.assertIs(ventanas.apto_doble(apto, head, AHORA), esperado, apto)
            self.assertEqual(bool(self.correr([(101, head, apto)], seco=True)[1]["plan"]), esperado, apto)

    def test_dos_directorios_en_un_head(self):
        self.preparar((("packages/a/drizzle/", 3), ("packages/b/drizzle/", 2)))
        independiente = self.pr_con_alta("solo-b", idx=2, carpeta="packages/b/drizzle/")
        ambos = self.pr_con_alta("ambos", carpeta="packages/a/drizzle/")
        self.mundo.migracion("packages/b/drizzle/", 2, "ambos")
        ambos = self.mundo.commit("ambos-b")
        roto = self.pr_con_alta("roto", carpeta="packages/a/drizzle/")
        self.mundo.migracion("packages/b/drizzle/", 2, "roto", prev="otro")
        roto = self.mundo.commit("roto-b")
        codigo, plan = self.correr([(1, independiente, None), (2, ambos, None), (3, roto, None)])
        self.assertEqual(plan["plan"], {independiente: 1, ambos: 2})
        self.assertEqual([e["head"] for e in self.heads_autorizados()], sorted([independiente, ambos]))
        self.assertEqual(self.eventos("ventana-negada"), [("ventana-negada", {
            "pr": 3, "head": roto, "main": git(self.mundo.trabajo, "rev-parse", "origin/main"),
            "motivo": "snapshot-mal-encadenado:0002", "directorio": "packages/b/drizzle/"})])
        (_, pr, _, texto), = self.escritor.llamadas
        self.assertEqual(pr, 3)
        self.assertIn("`packages/b/drizzle/`", texto)

    def test_journal_de_otro_directorio_no_cuenta_para_el_idx(self):
        self.preparar((("packages/a/drizzle/", 3), ("packages/b/drizzle/", 5)))
        # Un journal de a aterriza con idx 3; el de b, con idx 5, no choca con él.
        propio = self.pr_con_alta("b", idx=5, carpeta="packages/b/drizzle/")
        ajeno = self.pr_con_alta("a", carpeta="packages/a/drizzle/")
        self.mundo.aterrizar("a")
        self.assertEqual(self.correr([(1, propio, None)], seco=True)[1]["plan"], {propio: 1})

    def test_un_tick_en_curso_no_retrasa_la_ventana(self):
        head = self.pr_con_alta("a")
        with candado_programa(exclusivo=False) as libre:
            self.assertTrue(libre)
            codigo, resultado = self.correr([(101, head, None)], plazo_candado_s=0)
        self.assertEqual((codigo, resultado["hechos"]), (0, [head]))
        self.assertEqual([e["head"] for e in self.heads_autorizados()], [head])

    def test_candado_ocupado_no_escribe_y_el_reintento_si(self):
        for nombre, ocupar in (("instalacion", lambda: candado_programa(exclusivo=True)),
                               ("otro-escritor", ventanas.candado_config)):
            with self.subTest(ocupado_por=nombre):
                self.preparar()
                head = self.pr_con_alta("a")
                antes, previos = self.config.read_bytes(), (self.respaldos(), self.eventos())
                estado = ventanas.leer_estado(ventanas.estado_ruta(REPO))
                with ocupar() as libre:
                    self.assertTrue(libre)
                    codigo, resultado = self.correr([(101, head, None)], plazo_candado_s=0)
                    self.assertEqual(self.escritor.llamadas, [])
                self.assertEqual((codigo, resultado["candado"]), (75, "ocupado"))
                self.assertEqual((self.config.read_bytes(), (self.respaldos(), self.eventos())), (antes, previos))
                self.assertEqual(ventanas.leer_estado(ventanas.estado_ruta(REPO)), estado)
                # Termina entre dos intentos: el segundo escribe.
                pausas = []
                with ExitStack() as pila:
                    pila.enter_context(ocupar())

                    def dormir(segundos):
                        pausas.append(segundos)
                        pila.close()
                    codigo, resultado = ventanas.pasada(REPO, self.config, seco=False, reloj=lambda: AHORA,
                                                        escritor=self.escritor, etiquetas=self.etiquetas,
                                                        vivas=lambda repo: [(101, head, None)], dormir=dormir,
                                                        plazo_candado_s=100)
                self.assertEqual((codigo, pausas, resultado["hechos"]), (0, [ventanas.REINTENTO_S], [head]))
                self.assertEqual(len(self.heads_autorizados()), 1)

    def al_soltar_la_config(self, vivas, accion):
        """Corre una pasada que planea con la config ocupada; `accion` corre antes de que pueda escribir."""
        with ExitStack() as pila:
            pila.enter_context(candado_programa(exclusivo=True))

            def dormir(segundos):
                pila.close()
                accion()
            return ventanas.pasada(REPO, self.config, seco=False, reloj=lambda: AHORA, escritor=self.escritor,
                                   etiquetas=self.etiquetas, vivas=lambda repo: vivas, dormir=dormir,
                                   plazo_candado_s=100)

    def test_dos_pasadas_a_la_vez_conservan_la_procedencia(self):
        self.mundo.rama("a")
        self.mundo.archivo("AGENTS.md")
        head = self.mundo.commit("a")
        vivas = [(101, head, self.apto(head, [OPUS_A, OPUS_B]))]
        self.al_soltar_la_config(vivas, lambda: self.correr(vivas, plazo_candado_s=0))
        self.assertEqual([e["head"] for e in self.heads_autorizados()], [head])
        self.assertEqual(ventanas.leer_estado(ventanas.estado_ruta(REPO))["apto_doble"][head]["pr"], 101)
        self.assertEqual([t for t, _ in self.eventos()], ["autorizado-apto-doble"])

    def test_con_el_ledger_ocupado_no_publica_permisos_sin_evento(self):
        head = self.pr_con_alta("a")
        antes = self.config.read_bytes()
        with patch.object(Ledger, "transaccion", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                self.correr([(101, head, None)])
        self.assertEqual((self.config.read_bytes(), self.respaldos()), (antes, []))
        self.correr([(101, head, None)])
        self.assertEqual([t for t, _ in self.eventos()], ["ventana-dada"])

    def test_un_ok_retirado_despues_de_planear_no_vuelve(self):
        head = self.pr_con_alta("a", extra=["AGENTS.md"])
        config = json.loads(self.config.read_text())
        config["repos"][REPO]["heads_autorizados"] = []
        sin_ok = json.dumps(config)
        config["repos"][REPO]["heads_autorizados"] = [head]
        self.config.write_text(json.dumps(config))
        codigo, resultado = self.al_soltar_la_config([(101, head, None)], lambda: self.config.write_text(sin_ok))
        self.assertEqual((codigo, resultado["hechos"], self.heads_autorizados()), (0, [], []))

    def test_una_ventana_mas_larga_dada_despues_de_planear_se_conserva(self):
        head = self.pr_con_alta("a")
        larga = {"head": head, "ventana": {"inicio": ventanas.utc(AHORA), "fin": ventanas.utc(AHORA + 7 * 86400)}}
        config = json.loads(self.config.read_text())
        config["repos"][REPO]["heads_autorizados"] = [larga]
        codigo, resultado = self.al_soltar_la_config(
            [(101, head, None)], lambda: self.config.write_text(json.dumps(config)))
        self.assertEqual((codigo, resultado["hechos"], self.heads_autorizados()), (0, [], [larga]))

    def test_escribir_nunca_quita_un_permiso_ni_acorta_su_ventana(self):
        # Un gancho que relee la config a mitad de un tick depende de esto.
        por_vencer = self.pr_con_alta("a")
        vigente = {"head": "c" * 40, "ventana": {"inicio": ventanas.utc(AHORA), "fin": ventanas.utc(AHORA + 72 * 3600)}}
        fin = AHORA + 3600
        config = json.loads(self.config.read_text())
        config["repos"][REPO]["heads_autorizados"] = [
            PREVIO, vigente, {"head": por_vencer, "ventana": {"inicio": ventanas.utc(AHORA - 60), "fin": ventanas.utc(fin)}}]
        self.config.write_text(json.dumps(config))
        self.correr([(101, por_vencer, None)])
        previo, igual, renovada = self.heads_autorizados()
        self.assertEqual((previo, igual, renovada["head"]), (PREVIO, vigente, por_vencer))
        self.assertGreater(ventanas.epoch(renovada["ventana"]["fin"]), fin)
        self.assertEqual(renovada["ventana"]["inicio"], ventanas.utc(AHORA))

    def test_fallo_al_comentar_se_reintenta_sin_repetir_el_evento(self):
        propio = self.pr_con_alta("b")
        self.pr_con_alta("a")
        self.mundo.aterrizar("a")

        class Roto:
            def comentario(self, *args):
                raise subprocess.CalledProcessError(1, ["gh", "api", "secreto"])
        codigo, resultado = self.correr([(102, propio, None)], escritor=Roto())
        self.assertEqual((codigo, resultado["errores"]), (2, ["aviso #102: CalledProcessError"]))
        self.assertEqual(len(self.eventos()), 1)
        codigo, resultado = self.correr([(102, propio, None)])
        self.assertEqual((codigo, len(self.escritor.llamadas), len(self.eventos())), (0, 1, 1))

    def test_el_marcador_reconcilia_con_github_aunque_se_pierda_el_estado(self):
        propio = self.pr_con_alta("b")
        self.pr_con_alta("a")
        self.mundo.aterrizar("a")
        publicados = []

        def gh(argv, **opciones):
            if "--input" in argv:
                publicados.append(json.loads(opciones["input"]))
                salida = {"html_url": "https://example.test/c"}
            else:
                salida = [[{"body": c["body"], "html_url": "https://example.test/c"} for c in publicados]]
            return subprocess.CompletedProcess(argv, 0, json.dumps(salida), "")
        escritor = EscritorGitHub(gh)
        self.correr([(102, propio, None)], escritor=escritor)
        ventanas.estado_ruta(REPO).unlink()
        self.correr([(102, propio, None)], escritor=escritor)
        self.assertEqual(len(publicados), 1)
        self.assertIn("pao-tren/efecto:", publicados[0]["body"])
        self.assertEqual(len(self.eventos()), 2)

    def test_la_config_se_valida(self):
        valido = {"migraciones": ["a/drizzle", "b/drizzle/"], "duracion_h": 24}
        self.assertEqual(ventanas.bloque({"ventanas": valido}),
                         ventanas.Bloque(("a/drizzle/", "b/drizzle/"), 24 * 3600))
        self.assertEqual(ventanas.bloque({"ventanas": {"migraciones": ["a/"]}}).duracion_s, 72 * 3600)
        for malo in ({"migraciones": []}, {"migraciones": ["/abs/"]}, {"migraciones": ["../fuera/"]},
                     {"migraciones": ["a/"], "duracion_h": 6}, {"migraciones": ["a/"], "duracion_h": "72"},
                     {"migraciones": ["a/"], "otra": 1}, []):
            with self.assertRaises(ValueError):
                ventanas.bloque({"ventanas": malo})
        with self.assertRaises(ValueError):
            ventanas.bloque({})


class AsientoSolTests(Base):
    """SEN-8217: el asiento de Sol acepta `ventanas.ASIENTO_SOL` y un veredicto no ocupa dos asientos."""

    def setUp(self):
        super().setUp()
        self.head = self.pr_con_alta("a", extra=["AGENTS.md"])

    def comprobar(self, casos, pr=101, head=None, reloj=AHORA):
        """Cada caso afirma el validador y el plan en seco de un PR sensible o de alto riesgo."""
        head = head or self.head
        for nombre, apto, esperado in casos:
            with self.subTest(caso=nombre):
                self.assertIs(ventanas.apto_doble(apto, head, reloj), esperado)
                plan = self.correr([(pr, head, apto)], seco=True, reloj=reloj)[1]["plan"]
                self.assertEqual(plan, {head: pr} if esperado else {})

    def test_opus_y_sol_autorizan_con_el_formato_actual(self):
        h = self.head
        self.comprobar([
            ("sol-opus", self.apto(h, ["gpt-6.2-sol", "opus-5.5"]), True),
            ("astra-opus", self.apto(h, ["gpt-6.3-astra", "opus-5.5"]), True),
            ("astra-opus-5.6", self.apto(h, ["gpt-6.3-astra", "opus-5.6"]), True),
            ("opus-sol", self.apto(h, ["opus-5.5", "gpt-6.2-sol"]), True),
            ("opus-a-secas", self.apto(h, ["gpt-6.2-sol", "opus"]), True),
            # Un par mixto no mira `reporte`: un informe consolidado vale para los dos.
            ("mismo-reporte", self.apto(h, [OPUS_A, ("gpt-6.2-sol", "/r/a.md")]), True),
        ])

    def test_opus_y_sonnet_autorizan_con_el_formato_actual(self):
        h = self.head
        self.comprobar([
            ("opus-sonnet", self.apto(h, ["opus-5.5", "sonnet-5.5"]), True),
            ("sonnet-opus", self.apto(h, ["sonnet-5.5", "opus-5.5"]), True),
            ("sonnet-sustituto", self.apto(h, ["opus-5.5", "sonnet-5.5 (sustituye gpt-6.2-sol)"]), True),
            ("opus-sonnet-5.6", self.apto(h, ["opus-5.6", "sonnet-5.6"]), True),
            ("opus-5.6-sonnet-5.5", self.apto(h, ["opus-5.6", "sonnet-5.5"]), True),
        ])

    def test_dos_opus_independientes_autorizan_y_no_vencen(self):
        h = self.head
        for reloj in (AHORA, calendar.timegm((2030, 1, 1, 0, 0, 0))):
            self.comprobar([("a-b@" + ventanas.utc(reloj), self.apto(h, [OPUS_A, OPUS_B]), True)], reloj=reloj)
        self.comprobar([("a-a-b", self.apto(h, [OPUS_A, OPUS_A, OPUS_B]), True)])
        # Alto riesgo por etiqueta, sin archivo sensible: sin APTO se niega, con dos Opus pasa.
        riesgo = self.pr_con_alta("riesgo")
        self.etiquetas_por_pr[102] = ["alto-riesgo"]
        self.assertEqual(self.correr([(102, riesgo, None)], seco=True)[1]["plan"], {})
        self.comprobar([("alto-riesgo", self.apto(riesgo, [OPUS_A, OPUS_B]), True)], pr=102, head=riesgo)

    def test_opus_y_fable_autorizan_sobre_el_mismo_head(self):
        h, fable = self.head, ("fable-5.2", "/r/f.md")
        self.comprobar([
            ("opus-fable", self.apto(h, ["opus-5.6", "fable-5.2"]), True),
            ("fable-opus", self.apto(h, ["fable-5.2", "opus-5.6"]), True),
            ("con-nota", self.apto(h, ["opus-5.6", "fable-5.2 (sustituye a GPT, sin cuota)"]), True),
            ("dos-opus-y-fable", self.apto(h, [OPUS_A, OPUS_B, fable]), True),
            ("fable-solo", self.apto(h, [fable]), False),
            ("dos-fable", self.apto(h, [fable, ("fable-5.2", "/r/g.md")]), False),
            ("fable-y-sol", self.apto(h, ["gpt-6.3-astra", "fable-5.2"]), False),
            ("fable-medium", self.apto(h, [OPUS_A, revisor(fable, h, esfuerzo="medium")]), False),
            ("opus-medium", self.apto(h, [revisor(OPUS_A, h, esfuerzo="medium"), fable]), False),
            ("fable-no-apto", self.apto(h, [OPUS_A, revisor(fable, h, veredicto="NO APTO")]), False),
            ("fable-sobre-previo", self.apto(h, [OPUS_A, revisor(fable, PREVIO)]), False),
            ("opus-sobre-previo", self.apto(h, [revisor(OPUS_A, PREVIO), fable]), False),
            ("fable-5.20", self.apto(h, ["opus-5.6", "fable-5.20"]), False),
            ("fable-5.1", self.apto(h, ["opus-5.6", "fable-5.1"]), False),
        ])

    def test_fable_deja_de_valer_el_27_de_diciembre_a_las_10_15z(self):
        h, fin = self.head, calendar.timegm((2026, 12, 27, 10, 15, 0))
        con_fable = self.apto(h, ["opus-5.6", "fable-5.2"])
        self.comprobar([("un-segundo-antes", con_fable, True)], reloj=fin - 1)
        self.comprobar([
            ("al-vencer", con_fable, False),
            ("opus-astra", self.apto(h, ["opus-5.6", "gpt-6.3-astra"]), True),
            ("dos-opus-y-fable", self.apto(h, [OPUS_A, OPUS_B, "fable-5.2"]), True),
        ], reloj=fin)
        # Lo autorizado antes de la fecha conserva su permiso.
        self.correr([(101, h, con_fable)], reloj=fin - 1)
        antes = self.heads_autorizados()
        self.assertEqual([e["head"] for e in antes], [h])
        self.correr([(101, h, con_fable)], reloj=fin + 3600)
        self.assertEqual(self.heads_autorizados(), antes)

    def test_un_solo_opus_no_autoriza(self):
        h = self.head
        self.comprobar([
            ("sin-reporte", self.apto(h, ["opus-5.5"]), False),
            ("con-reporte", self.apto(h, [OPUS_A]), False),
        ])

    def test_el_mismo_veredicto_opus_repetido_no_autoriza(self):
        h = self.head
        copia = {"nota": "otra fila", "reporte": "/r/a.md", "head": h, "veredicto": "APTO",
                 "esfuerzo": "high", "modelo": "opus-5.5"}
        self.comprobar([(nombre, self.apto(h, revisores), False) for nombre, revisores in (
            ("sin-reporte", ["opus-5.5", "opus-5.5"]),
            ("misma-fila", [OPUS_A, OPUS_A]),
            ("uno-sin-reporte", [OPUS_A, "opus-5.5"]),
            ("mismo-reporte-con-espacios", [OPUS_A, ("opus-5.5", " /r/a.md ")]),
            ("asientos-sin-reporte", [revisor("opus-5.5", h, asiento="A"), revisor("opus-5.5", h, asiento="B")]),
            ("copia-reordenada-con-nota", [OPUS_A, copia]),
            ("reporte-nulo", [OPUS_A, ("opus-5.5", None)]),
            ("reporte-en-blanco", [OPUS_A, ("opus-5.5", "  ")]),
            ("reporte-numero", [OPUS_A, ("opus-5.5", 7)]),
            ("reporte-lista", [OPUS_A, ("opus-5.5", ["/r/b.md"])]),
        )])

    def test_apto_sobre_otro_head_no_autoriza(self):
        h = self.head
        self.comprobar([
            ("b-sobre-previo", self.apto(h, [OPUS_A, revisor(OPUS_B, PREVIO)]), False),
            ("opus-sobre-previo", self.apto(h, [revisor("opus-5.5", PREVIO), "gpt-6.2-sol"]), False),
            ("apto-de-otro-head", self.apto(PREVIO, [OPUS_A, OPUS_B]), False),
            ("exterior-de-otro-head", self.apto(PREVIO, [revisor(OPUS_A, h), revisor(OPUS_B, h)]), False),
        ])

    def test_esfuerzo_y_veredicto_valen_para_los_dos_opus(self):
        h = self.head
        casos = []
        for clave, valor in (("esfuerzo", "medium"), ("veredicto", "NO APTO")):
            casos += [
                (clave + "-en-el-segundo", self.apto(h, [OPUS_A, revisor(OPUS_B, h, **{clave: valor})]), False),
                (clave + "-en-el-primero", self.apto(h, [revisor(OPUS_A, h, **{clave: valor}), OPUS_B]), False),
            ]
        self.comprobar(casos)

    def test_el_asiento_nombra_un_modelo_y_no_sus_variantes(self):
        # El asiento de Sol nombra modelos exactos: `opus-5.5` no admite `opus-5.50` ni `opus-5.5-20261211`.
        # Sólo vale una nota cerrada al final, como `sonnet-5.5 (sustituye gpt-6.2-sol)`.
        h = self.head
        self.comprobar([
            ("opus-5.50", self.apto(h, [("opus-5.50", "/r/a.md"), ("opus-5.50", "/r/b.md")]), False),
            ("gpt-6.2-solar", self.apto(h, ["opus-5.5", "gpt-6.2-solar"]), False),
            ("gpt-6.3-astral", self.apto(h, ["opus-5.5", "gpt-6.3-astral"]), False),
            ("gpt-6.2-astra", self.apto(h, ["opus-5.5", "gpt-6.2-astra"]), False),
            ("sonnet-5.55", self.apto(h, ["opus-5.5", "sonnet-5.55"]), False),
            ("opus-5.5-fecha", self.apto(h, [("opus-5.5-20261211", "/r/a.md"), ("opus-5.5-20261211", "/r/b.md")]),
             False),
            ("gpt-6.2-sol-preview", self.apto(h, ["opus-5.5", "gpt-6.2-sol-preview"]), False),
            ("sonnet-5.5-nota-sin-parentesis", self.apto(h, ["opus-5.5", "sonnet-5.5 beta"]), False),
            ("nota-sin-cierre", self.apto(h, ["opus-5.5", "gpt-6.2-sol (nota"]), False),
            ("texto-tras-la-nota", self.apto(h, ["opus-5.5", "gpt-6.2-sol (nota) preview"]), False),
            ("dos-notas", self.apto(h, ["opus-5.5", "gpt-6.2-sol (nota) (segunda)"]), False),
            ("espacio-final", self.apto(h, ["opus-5.5", "gpt-6.2-sol "]), False),
            ("nota-de-sol", self.apto(h, ["opus-5.5", "gpt-6.2-sol (ronda 2)"]), True),
            ("opus-5.5-con-nota", self.apto(h, [OPUS_A, ("opus-5.5 (segundo)", "/r/b.md")]), True),
            ("dos-opus-5.6", self.apto(h, [("opus-5.6", "/r/a.md"), ("opus-5.6", "/r/b.md")]), True),
            ("opus-5.60", self.apto(h, [("opus-5.60", "/r/a.md"), ("opus-5.60", "/r/b.md")]), False),
            ("claude-sonnet-5-6", self.apto(h, ["opus-5.6", "claude-sonnet-5-6"]), False),
        ])

    def test_hallazgos_abiertos_es_el_entero_cero(self):
        # Como el observador del tren: `false` o `0.0` no son cero hallazgos.
        h = self.head
        casos = []
        for valor in (False, 0.0):
            d = json.loads(self.apto(h, [OPUS_A, OPUS_B]))
            d["hallazgos_abiertos"] = valor
            casos.append((repr(valor), json.dumps(d), False))
        self.comprobar(casos)


class PoliticaAptoDobleTests(unittest.TestCase):
    def test_modulo_y_referencia_obedecen_el_mismo_asiento_de_sol(self):
        head = "a" * 40

        def par(validar, modelo):
            return validar(Base.apto(head, [OPUS_A, (modelo, "/r/b.md")]), head, AHORA)

        reales = ventanas.ASIENTO_SOL
        self.assertTrue(reales)
        for nombre, validar in (("ventanas", ventanas.apto_doble), ("referencia", referencia.apto_doble)):
            with self.subTest(validador=nombre):
                for modelo in reales:
                    self.assertIs(par(validar, modelo), True, modelo)
                for modelo in ("gpt-6-luna", "gpt-6.1-terra", "haiku-5.5", "comando"):
                    self.assertIs(par(validar, modelo), False, modelo)
                # Un validador con lista propia, o que la capture al importar, no sigue el dato.
                with patch.object(ventanas, "ASIENTO_SOL", ("modelo-sintetico",)):
                    self.assertIs(par(validar, "modelo-sintetico"), True)
                    for modelo in reales:
                        self.assertIs(par(validar, modelo), False, modelo)


class CorreccionTests(Base):
    """Hallazgos de la revisión del PR 274: cada prueba falla sobre 532d84e7 y pasa después."""

    def desfasar(self):
        """Main con una migración manual: idx 3 con tag `0004_…`, el prefijo uno por delante del idx."""
        self.mundo.rama("manual")
        self.mundo.migracion(self.carpetas[0], 3, "manual", numero=4)
        self.mundo.commit("manual")
        self.mundo.aterrizar("manual")

    def motivos(self):
        return sorted(e["motivo"] for _, e in self.eventos("ventana-negada"))

    def test_a_w1_journal_desfasado_sigue_el_prefijo_del_tag_y_no_el_idx(self):
        self.desfasar()
        convencion = self.pr_con_alta("a", idx=4, numero=5)
        codigo, plan = self.correr([(1, convencion, None)], seco=True)
        self.assertEqual((codigo, plan["plan"]), (0, {convencion: 1}))
        # drizzle-kit nombra el tag con el idx: `0004_x` repite el prefijo que main ya ocupa.
        repetido = self.pr_con_alta("b", idx=4, numero=4)
        saltado = self.pr_con_alta("c", idx=4, numero=6)
        mal_idx = self.pr_con_alta("d", idx=5, numero=5)
        encadenado = self.pr_con_alta("e", idx=4, numero=5, prev="otro")
        self.correr([(2, repetido, None), (3, saltado, None), (4, mal_idx, None), (5, encadenado, None)])
        self.assertEqual(self.motivos(), ["idx-no-consecutivo:0005_d", "snapshot-mal-encadenado:0005",
                                          "tag-no-consecutivo:0004_b", "tag-no-consecutivo:0006_c"])
        self.assertEqual(self.heads_autorizados(), [])

    def test_a_w1_el_aviso_propone_un_prefijo_que_main_no_ocupa(self):
        self.desfasar()
        propio = self.pr_con_alta("b", idx=4, numero=5)
        self.mundo.migracion(self.carpetas[0], 5, "b2", numero=6)
        propio = self.mundo.commit("b2")
        self.pr_con_alta("a", idx=4, numero=5)
        self.mundo.aterrizar("a")
        self.correr([(7, propio, None)])
        (_, _, _, texto), = self.escritor.llamadas
        self.assertIn("`0005_b` pasa a `0006_b`", texto)
        self.assertIn("`0006_b2` pasa a `0007_b2`", texto)
        self.assertIn("`0005_a`", texto)

    def test_a_w2_un_renombre_cuenta_la_ruta_vieja_en_sensibles(self):
        self.mundo.rama("ci")
        self.mundo.archivo(".github/ci.yml", "paso: " + "x" * 200 + "\n")
        self.mundo.commit("ci")
        self.mundo.aterrizar("ci")
        self.pr_con_alta("a")
        (self.mundo.trabajo / "docs").mkdir()
        git(self.mundo.trabajo, "mv", ".github/ci.yml", "docs/ci.yml")
        movido = self.mundo.commit("mueve el workflow")
        codigo, plan = self.correr([(1, movido, None)])
        self.assertEqual((codigo, plan["plan"]), (0, {}))
        self.assertEqual(self.motivos(), ["sensible-sin-ok-de-felix:ci"])
        self.assertEqual(self.heads_autorizados(), [])

    def test_r2_b_w1_un_sensible_con_nombre_no_ascii_se_niega(self):
        head = self.pr_con_alta("a", extra=[".github/despliegue-día.yml"])
        codigo, plan = self.correr([(1, head, None)])
        self.assertEqual((codigo, plan["plan"]), (0, {}))
        self.assertEqual(self.motivos(), ["sensible-sin-ok-de-felix:ci"])
        self.assertEqual(self.heads_autorizados(), [])

    def test_r2_b_w1_una_migracion_con_nombre_no_ascii_se_revisa(self):
        head = self.pr_con_alta("migración")
        codigo, plan = self.correr([(1, head, None)])
        self.assertEqual((codigo, plan["plan"]), (0, {head: 1}))

    def test_b_w1_un_head_cubierto_recibe_el_aviso_cuando_otro_pr_aterriza_primero(self):
        propio = self.pr_con_alta("b")
        self.correr([(2, propio, None)])
        ventana = self.heads_autorizados()
        self.assertEqual(len(ventana), 1)
        self.pr_con_alta("a")
        self.mundo.aterrizar("a")
        codigo, plan = self.correr([(2, propio, None)], reloj=AHORA + 3600)
        self.assertEqual((codigo, plan["plan"]), (0, {}))
        (repo, pr, _, texto), = self.escritor.llamadas
        self.assertEqual((repo, pr), (REPO, 2))
        self.assertIn("`0003_b` pasa a `0004_b`", texto)
        self.assertEqual(self.motivos(), ["journal-no-sincronizado-con-main"])
        # Ni se planea nada ni se le quita la ventana que ya tenía.
        self.assertEqual(self.heads_autorizados(), ventana)
        self.assertEqual([t for t, _ in self.eventos("ventana-dada")], ["ventana-dada"])
        # Una pasada repetida no avisa otra vez.
        self.correr([(2, propio, None)], reloj=AHORA + 7200)
        self.assertEqual((len(self.escritor.llamadas), len(self.motivos())), (1, 1))

    def malformados(self):
        """Heads con datos que lanzan TypeError, AttributeError o IndexError al revisarlos."""
        carpeta, trabajo = self.carpetas[0], self.mundo.trabajo
        cuando = self.pr_con_alta("cuando", when="2")
        self.mundo.rama("nulo")
        (trabajo / carpeta / "meta/_journal.json").write_text('{"entries": null}')
        nulo = self.mundo.commit("nulo")
        self.mundo.rama("tag")
        self.mundo.migracion(carpeta, 3, "tag")
        diario = trabajo / carpeta / "meta/_journal.json"
        datos = json.loads(diario.read_text())
        datos["entries"][-1]["tag"] = 5
        diario.write_text(json.dumps(datos))
        tag = self.mundo.commit("tag")
        return cuando, nulo, tag

    def test_b_w2_un_journal_mal_formado_niega_ese_head_y_no_corta_la_pasada(self):
        bueno = self.pr_con_alta("bueno")
        cuando, nulo, tag = self.malformados()
        codigo, plan = self.correr([(1, bueno, None), (2, cuando, None), (3, nulo, None), (4, tag, None)])
        self.assertEqual((codigo, plan["plan"], plan["hechos"]), (0, {bueno: 1}, [bueno]))
        self.assertEqual(self.motivos(), ["lectura-fallida:AttributeError", "lectura-fallida:TypeError",
                                          "lectura-fallida:TypeError"])
        self.assertEqual(self.escritor.llamadas, [])

    def test_a_n1_un_repo_que_falla_no_corta_a_los_demas(self):
        args = argparse.Namespace(repo=[REPO, "example/otro"], seco=True, config=self.config)
        with patch.object(ventanas, "pasada", side_effect=[TypeError("journal"), (0, {"repo": "example/otro"})]):
            codigo, salida = ventanas.ejecutar(args, ahora=AHORA)
        self.assertEqual(codigo, 2)
        self.assertEqual(salida["repos"], [{"repo": REPO, "error": "ventanas-fallidas", "clase": "TypeError"},
                                           {"repo": "example/otro"}])

    def test_a_n3_dos_repos_en_el_mismo_segundo_no_se_pisan_el_respaldo(self):
        config = json.loads(self.config.read_text())
        config["repos"]["example/otro"] = json.loads(json.dumps(config["repos"][REPO]))
        self.config.write_text(json.dumps(config))
        original = self.config.read_bytes()
        for repo, head in ((REPO, "a" * 40), ("example/otro", "b" * 40), (REPO, "c" * 40)):
            plan = ventanas.Plan("m" * 40, {head: 1}, set(), {}, [])
            self.assertEqual(ventanas.escribir_config(self.config, repo, plan, AHORA, 3600)[0], [head])
        respaldos = self.respaldos()
        self.assertEqual(len(respaldos), 3)
        # La copia del primer repo sigue siendo la config original, no la del segundo.
        self.assertEqual(sum(r.read_bytes() == original for r in respaldos), 1)

    def test_b_n3_con_el_candado_ocupado_el_aviso_ya_salio_y_el_reintento_no_lo_duplica(self):
        propio = self.pr_con_alta("b")
        self.pr_con_alta("a")
        self.mundo.aterrizar("a")
        publicados = []

        def gh(argv, **opciones):
            if "--input" in argv:
                publicados.append(json.loads(opciones["input"]))
                salida = {"html_url": "https://example.test/c"}
            else:
                salida = [[{"body": c["body"], "html_url": "https://example.test/c"} for c in publicados]]
            return subprocess.CompletedProcess(argv, 0, json.dumps(salida), "")
        escritor = EscritorGitHub(gh)
        self.mundo.rama("bueno2")
        self.mundo.migracion(self.carpetas[0], 4, "bueno2")
        bueno = self.mundo.commit("bueno2")
        vivas = [(1, bueno, None), (2, propio, None)]
        with candado_programa(exclusivo=True):
            codigo, resultado = self.correr(vivas, escritor=escritor, plazo_candado_s=0)
        self.assertEqual((codigo, resultado["candado"], len(publicados)), (75, "ocupado", 1))
        self.assertEqual((self.heads_autorizados(), self.eventos()), ([], []))
        codigo, resultado = self.correr(vivas, escritor=escritor)
        self.assertEqual((codigo, resultado["hechos"], len(publicados)), (0, [bueno], 1))


class EquivalenciaTests(Base):
    """El guion viejo es el oráculo: mismos datos, mismo plan."""

    def setUp(self):
        super().setUp()
        bin_ = self.raiz / "bin"
        bin_.mkdir()
        gh = bin_ / "gh"
        gh.write_text("#!/bin/sh\ncase \"$2\" in\n  */issues/104/labels) echo alto-riesgo;;\nesac\n")
        gh.chmod(0o755)
        entorno = patch.dict(os.environ, PATH=str(bin_) + os.pathsep + os.environ["PATH"])
        entorno.start()
        self.addCleanup(entorno.stop)

    def mundo_de_casos(self):
        m = self.mundo
        casos = {}
        casos[102] = self.pr_con_alta("repetido", idx=3)
        self.pr_con_alta("aterrizada")
        m.aterrizar("aterrizada")
        casos[101] = self.pr_con_alta("sincronizado", idx=4)
        casos[103] = self.pr_con_alta("sensible", idx=4, extra=[".github/ci.yml"])
        casos[104] = self.pr_con_alta("riesgo", idx=4)
        casos[105] = self.pr_con_alta("doble", idx=4, extra=["AGENTS.md"])
        m.rama("sin-migracion-doble")
        m.archivo("AGENTS.md", "otro\n")
        casos[106] = m.commit("gobierno")
        m.rama("docs")
        m.archivo("README.md")
        casos[107] = m.commit("docs")
        casos[108] = self.pr_con_alta("ok-previo", idx=4, extra=["pnpm-lock.yaml"])
        casos[109] = self.pr_con_alta("snapshot", idx=4, prev="otro")
        m.rama("toca-main")
        m.archivo(self.carpetas[0] + "0001_inicial1.sql", "-- editada\n")
        m.migracion(self.carpetas[0], 4, "toca")
        casos[110] = m.commit("toca")
        casos[111] = self.pr_con_alta("cubierto", idx=4)
        casos[112] = self.pr_con_alta("sin-snapshot", idx=4, snapshot=False)
        return casos

    def test_mismo_plan_que_el_guion_viejo(self):
        casos = self.mundo_de_casos()
        doble = self.apto(casos[105], ["gpt-6.2-sol", "opus-5.5"])
        dos_opus = self.apto(casos[106], [OPUS_A, OPUS_B])
        vivas = [(pr, head, {105: doble, 106: dos_opus}.get(pr)) for pr, head in sorted(casos.items())]
        config = json.loads(self.config.read_text())
        config["repos"][REPO]["heads_autorizados"] = [casos[108], {"head": casos[111], "ventana": {
            "inicio": ventanas.utc(AHORA), "fin": ventanas.utc(AHORA + 48 * 3600)}}]
        self.config.write_text(json.dumps(config))
        self.etiquetas_por_pr[104] = ["alto-riesgo"]
        for reloj in (AHORA, calendar.timegm((2026, 12, 9, 0, 0, 0))):
            with self.subTest(reloj=ventanas.utc(reloj)):
                viejo, motivos_viejos = self.plan_viejo(vivas, reloj)
                codigo, nuevo = self.correr(vivas, seco=True, reloj=reloj)
                self.assertEqual(codigo, 0)
                self.assertEqual(nuevo["plan"], viejo["plan"])
                self.assertEqual(nuevo["sin_ventana"], viejo["sin_ventana"])
                self.assertEqual(nuevo["apto_doble"], viejo["apto_doble"])
                self.assertEqual(nuevo["main"], viejo["main"])
                self.assertIn(casos[106], nuevo["apto_doble"])
                plan = ventanas.planear(REPO, json.loads(self.config.read_text())["repos"][REPO],
                                        ventanas.Checkout(str(self.mundo.trabajo)), ventanas.bloque(
                                            {"ventanas": {"migraciones": self.carpetas}}).migraciones,
                                        vivas, reloj, self.etiquetas)
                self.assertEqual({pr: negada.codigo for pr, _, negada in plan.negadas}, motivos_viejos)
                if reloj == AHORA:
                    # Sanidad del escenario: hay de todo. 111 sigue cubierto; 112 es sólo de datos.
                    self.assertEqual(sorted(viejo["plan"].values()), [101, 105, 106, 108, 112])
                    self.assertEqual(viejo["sin_ventana"], [casos[106]])
                    self.assertEqual(set(motivos_viejos), {102, 103, 104, 109, 110})
                    self.assertEqual(motivos_viejos[102], "journal-no-sincronizado-con-main")
                else:
                    self.assertEqual(nuevo["plan"][casos[111]], 111)

    def plan_viejo(self, vivas, reloj):
        referencia.REPO, referencia.GIT, referencia.CONFIG = REPO, str(self.mundo.trabajo), str(self.config)
        referencia.DIR = str(self.raiz / "viejo")
        os.makedirs(referencia.DIR, exist_ok=True)
        referencia.LOG = referencia.DIR + "/log"
        referencia.ESTADO = referencia.DIR + "/estado.json"
        for ruta in (referencia.LOG, referencia.ESTADO):
            if os.path.exists(ruta):
                os.remove(ruta)
        salida = io.StringIO()
        with patch.object(referencia, "vivas", lambda: vivas), patch.object(referencia.sys, "argv", ["x", "--seco"]), \
                patch("time.time", return_value=reloj), redirect_stdout(salida):
            self.assertEqual(referencia.main(), 0)
        motivos = {}
        for linea in Path(referencia.LOG).read_text().splitlines():
            encontrado = re.search(r"#(\d+)@\w+ sin ventana: (.*) \(main ", linea)
            motivos[int(encontrado.group(1))] = encontrado.group(2)
        return json.loads(salida.getvalue()), motivos


class ComandoTests(Base):
    def setUp(self):
        super().setUp()
        bin_ = self.raiz / "bin"
        bin_.mkdir()
        gh = bin_ / "gh"
        gh.write_text("#!/bin/sh\ncase \"$2\" in\n  */issues/102/labels) echo alto-riesgo;;\nesac\n")
        gh.chmod(0o755)
        self.entorno = dict(os.environ, PATH=str(bin_) + os.pathsep + os.environ["PATH"], PYTHONDONTWRITEBYTECODE="1")

    def cli(self, *argumentos):
        r = subprocess.run([sys.executable, "-I", str(RAIZ / "pao-tren"), "ventanas", *argumentos],
                           capture_output=True, text=True, env=self.entorno, timeout=120)
        return r.returncode, json.loads(r.stdout) if r.stdout.strip() else None

    def entregar(self, pr, head):
        ledger = Ledger()
        try:
            ledger.entregar(Entrega(REPO, pr, head, "/sin-apto.json", "/sin-dirigida.json"), AHORA)
        finally:
            ledger.close()

    def inscribir(self):
        ruta = self.raiz / "config/pao-tren/inscritos"
        ruta.parent.mkdir(parents=True)
        ruta.write_text(REPO + " activo\n")

    def test_seco_lee_el_plan_del_ledger_sin_escribir(self):
        head = self.pr_con_alta("a")
        self.entregar(101, head)
        self.entregar(102, self.pr_con_alta("riesgo", idx=3))
        antes = self.config.read_bytes()
        codigo, salida = self.cli("--seco", "--repo", REPO)
        self.assertEqual(codigo, 0)
        (resultado,) = salida["repos"]
        # El PR 102 lleva la etiqueta de alto riesgo según el gh falso: queda fuera.
        self.assertEqual((resultado["repo"], resultado["plan"]), (REPO, {head: 101}))
        self.assertEqual((self.config.read_bytes(), self.eventos(), self.respaldos()), (antes, [], []))

    def test_sin_inscripcion_activa_no_escribe_y_sin_repo_no_recorre_nada(self):
        head = self.pr_con_alta("a")
        self.entregar(101, head)
        codigo, salida = self.cli("--repo", REPO)
        self.assertEqual((codigo, salida), (2, {"repos": [{"repo": REPO, "error": "inscripcion-no-activa"}]}))
        self.assertEqual(self.cli(), (0, {"repos": []}))
        self.assertEqual(self.heads_autorizados(), [])

    def test_inscrito_activo_recibe_su_ventana_sin_indicar_repo(self):
        head = self.pr_con_alta("a")
        self.entregar(101, head)
        self.inscribir()
        codigo, salida = self.cli()
        self.assertEqual(codigo, 0)
        self.assertEqual(salida["repos"][0]["hechos"], [head])
        (entrada,) = self.heads_autorizados()
        self.assertEqual(entrada["head"], head)
        inicio, fin = (ventanas.epoch(entrada["ventana"][k]) for k in ("inicio", "fin"))
        self.assertEqual(fin - inicio, 72 * 3600)
        self.assertEqual([t for t, _ in self.eventos()], ["ventana-dada"])
        self.assertEqual(self.cli()[1]["repos"][0]["plan"], {})

    def test_repo_sin_bloque_ventanas_es_error_y_sin_ledger_no_lo_crea(self):
        config = json.loads(self.config.read_text())
        del config["repos"][REPO]["ventanas"]
        self.config.write_text(json.dumps(config))
        self.inscribir()
        self.assertEqual(self.cli(), (0, {"repos": []}))
        codigo, salida = self.cli("--seco", "--repo", REPO)
        self.assertEqual((codigo, salida["repos"][0]["error"]), (2, "ventanas-fallidas"))
        (self.raiz / "state/pao-tren/ledger.sqlite3").unlink()
        self.assertEqual(self.cli("--seco", "--repo", REPO), (2, {"error": "ledger no disponible"}))
        self.assertFalse((self.raiz / "state/pao-tren/ledger.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
