"""Qué versión del motor puede convivir con un tick de la anterior. Git real, repositorio desechable."""
from contextlib import contextmanager
import fcntl
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
from compatibilidad import FORMATO, escribe, exclusiva  # noqa: E402
import dominio  # noqa: E402
from ledger import Ledger  # noqa: E402

TREN = "fleet/tren/"


class CompatibilidadTests(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(tempfile.mkdtemp(prefix="pao-tren-convive-")).resolve()
        self.addCleanup(shutil.rmtree, self.raiz)
        entorno = patch.dict(os.environ, {
            "XDG_STATE_HOME": str(self.raiz / "estado"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@example.com",
            "GIT_COMMITTER_NAME": "x", "GIT_COMMITTER_EMAIL": "x@example.com"})
        entorno.start()
        self.addCleanup(entorno.stop)

    def repositorio(self):
        self.checkout = self.raiz / "checkout"
        shutil.copytree(RAIZ, self.checkout / TREN, ignore=shutil.ignore_patterns("__pycache__", "tests", "convive"))
        self.git("init", "-q", "-b", "main")
        return self.confirmar()

    def git(self, *argv):
        return subprocess.run(["git", *argv], cwd=self.checkout, check=True, capture_output=True,
                              text=True).stdout.strip()

    def confirmar(self, **archivos):
        for ruta, texto in archivos.items():
            archivo = self.checkout / TREN / ruta
            archivo.parent.mkdir(parents=True, exist_ok=True)
            archivo.write_text(texto)
        self.git("add", "-A")
        self.git("commit", "-qm", "x", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def test_sin_declararlo_un_cambio_del_motor_es_exclusivo(self):
        base = self.repositorio()
        ajeno = self.confirmar(**{"README.md": "x", "tests/test_x.py": "x", "../otro.py": "x"})
        self.assertIsNone(exclusiva(self.checkout, base, ajeno))
        declarado = self.confirmar(**{"efectos.py": "x", "convive/efectos.md": "No guarda nada."})
        self.assertIsNone(exclusiva(self.checkout, base, declarado))
        for ruta in ("pao-tren", "adaptadores/jale.py", "nuevo.py"):
            with self.subTest(ruta):
                self.git("reset", "-q", "--hard", declarado)
                # Tocar una declaración anterior no declara este cambio.
                culpable = self.confirmar(**{ruta: "x", "convive/efectos.md": "Otra."})
                ultimo = self.confirmar(**{"feedback.py": "x", "convive/feedback.md": "No guarda nada."})
                self.assertEqual(exclusiva(self.checkout, base, ultimo),
                                 culpable[:12] + " no declara que convive")

    def test_declararlo_no_vale_si_cambia_lo_guardado(self):
        base = self.repositorio()
        for ruta, antes, despues in (
                ("dominio.py", "    apto: str\n", "    apto: str\n    otro: str = None\n"),
                ("ledger.py", '"repeticion", "reproduccion_id")', '"repeticion", "reproduccion_id", "pausa_id")'),
                ("ledger.py", "ON continuaciones(repo) WHERE", "ON continuaciones(repo, conjunto) WHERE"),
                ("archivo_foto.py", '"foto_compacta"', '"foto_archivada"'),
                ("operativo.py", "CAMPOS_RESULTADO", "CAMPOS_EFECTO"),
                ("obligaciones.py", "INSERT INTO", "INSERT OR IGNORE INTO")):
            with self.subTest(ruta, antes=antes):
                self.git("reset", "-q", "--hard", base)
                codigo = (RAIZ / ruta).read_text()
                self.assertIn(antes, codigo)
                nuevo = self.confirmar(**{ruta: codigo.replace(antes, despues), "convive/x.md": "Falso."})
                self.assertEqual(exclusiva(self.checkout, base, nuevo), TREN + ruta + " puede cambiar lo guardado")

    def test_un_modulo_que_puede_escribir_en_el_ledger_es_exclusivo(self):
        base = self.repositorio()
        for codigo in ('db.execute("INSERT INTO x VALUES (1)")',
                       'db.execute(verbo + " INTO x VALUES (1)")',
                       'db.execute(f"{verbo} INTO x VALUES (1)")',
                       'from otro import ORDEN\ndb.executemany(ORDEN, filas)',
                       'correr = db.execute',
                       'getattr(db, "execute")(orden)',
                       'ORDEN = "create table x (y)"',
                       'esto no es Python'):
            with self.subTest(codigo):
                self.git("reset", "-q", "--hard", base)
                nuevo = self.confirmar(**{"nuevo.py": codigo, "convive/x.md": "Falso."})
                motivo = TREN + "nuevo.py puede cambiar lo guardado"
                self.assertEqual(exclusiva(self.checkout, base, nuevo), motivo)
                # También al dejar de escribir.
                vacio = self.confirmar(**{"nuevo.py": "", "convive/y.md": "Falso."})
                self.assertEqual(exclusiva(self.checkout, nuevo, vacio), motivo)
        self.git("reset", "-q", "--hard", base)
        lee = self.confirmar(**{"nuevo.py": 'db.execute("SELECT 1")', "convive/x.md": "Sólo lee."})
        self.assertIsNone(exclusiva(self.checkout, base, lee))

    def test_lo_que_no_es_un_archivo_de_python_legible_es_exclusivo(self):
        base = self.repositorio()
        for ruta, crear in (("esquema.sql", lambda r: r.write_text("create table x (y);")),
                            ("enlace.py", lambda r: r.symlink_to("nuevo.py")),
                            ("binario.py", lambda r: r.write_bytes(b"\xff\x00\xfe"))):
            with self.subTest(ruta):
                self.git("reset", "-q", "--hard", base)
                crear(self.checkout / TREN / ruta)
                nuevo = self.confirmar(**{"convive/x.md": "Falso."})
                self.assertEqual(exclusiva(self.checkout, base, nuevo), TREN + ruta + " puede cambiar lo guardado")

    def test_compara_con_la_version_instalada_aunque_se_salten_otras(self):
        instalada = self.repositorio()
        self.confirmar(**{"archivo_foto.py": (RAIZ / "archivo_foto.py").read_text() + "\n", "convive/x.md": "Falso."})
        self.confirmar(**{"efectos.py": "x", "convive/efectos.md": "No guarda nada."})
        ultima = self.confirmar(**{"feedback.py": "x", "convive/feedback.md": "No guarda nada."})
        self.assertIsNone(exclusiva(self.checkout, ultima + "~2", ultima))
        self.assertEqual(exclusiva(self.checkout, instalada, ultima), TREN + "archivo_foto.py puede cambiar lo guardado")

    def test_deshacer_un_cambio_no_borra_que_paso_por_el(self):
        base = self.repositorio()
        for ruta, motivo in (("dominio.py", TREN + "dominio.py puede cambiar lo guardado"),
                             ("../boat-pool/pool.py", "cambia el pool de Boat")):
            with self.subTest(ruta):
                self.git("reset", "-q", "--hard", base)
                self.confirmar(**{ruta: "x", "convive/x.md": "Falso."})
                self.git("read-tree", "-u", "--reset", base)
                self.confirmar(**{"convive/y.md": "Falso."})
                self.assertEqual(self.git("diff", "--name-only", base, "HEAD", "--", TREN + ruta), "")
                self.assertEqual(exclusiva(self.checkout, base, "HEAD"), motivo)

    def test_las_instrucciones_del_agente_de_la_guardia_cuentan(self):
        base = self.repositorio()
        nuevo = self.confirmar(**{"guardia-playbook.md": "Otro criterio."})
        self.assertEqual(exclusiva(self.checkout, base, nuevo), TREN + "guardia-playbook.md puede cambiar lo guardado")

    def test_los_tipos_guardados_y_las_tablas_salen_de_modulos_exclusivos(self):
        for tipo in dominio._TIPOS.values():
            ruta = TREN + str(Path(inspect.getsourcefile(tipo)).resolve().relative_to(RAIZ))
            self.assertTrue(ruta in FORMATO or escribe((RAIZ.parents[1] / ruta).read_bytes()), tipo)
        ledger = Ledger()
        self.addCleanup(ledger.close)
        exclusivos = " ".join(m.read_text() for m in RAIZ.rglob("*.py")
                              if "tests" not in m.relative_to(RAIZ).parts and escribe(m.read_bytes()))
        for tabla, in ledger.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            self.assertRegex(exclusivos, r"CREATE TABLE (IF NOT EXISTS )?%s\b" % tabla)

    def test_volver_atras_es_exclusivo(self):
        base = self.repositorio()
        declarado = self.confirmar(**{"efectos.py": "x", "convive/efectos.md": "No guarda nada."})
        self.assertEqual(exclusiva(self.checkout, declarado, base), "no es un avance directo")

    def test_declararlo_no_vale_si_cambia_el_pool_de_boat(self):
        base = self.repositorio()
        ajeno = self.confirmar(**{"../boat-pool/README.md": "x", "../boat-pool/tests/x.py": "x"})
        self.assertIsNone(exclusiva(self.checkout, base, ajeno))
        for ruta in ("pool.py", "install.sh"):
            with self.subTest(ruta):
                self.git("reset", "-q", "--hard", ajeno)
                nuevo = self.confirmar(**{"../boat-pool/" + ruta: "x", "convive/x.md": "Falso."})
                self.assertEqual(exclusiva(self.checkout, base, nuevo), "cambia el pool de Boat")

    def test_desde_el_head_de_un_pr_no_se_salta_lo_que_el_pr_cambio_despues(self):
        base = self.repositorio()
        self.git("switch", "-qc", "paquete")
        instalado = self.confirmar(**{"feedback.py": "provisional", "convive/x.md": "x"})
        self.confirmar(**{"feedback.py": "final"})
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "paquete", "-m", "x")
        self.assertIsNone(exclusiva(self.checkout, base, "HEAD"))
        self.assertEqual(exclusiva(self.checkout, instalado, "HEAD"), "no es un avance directo")

    def compactar(self):
        r = subprocess.run([sys.executable, "-B", str(self.checkout / TREN / "pao-tren"), "ledger", "compactar"],
                           capture_output=True, text=True)
        return r.returncode, json.loads(r.stdout)

    @contextmanager
    def tick_vivo(self):
        """Un `pao-tren tick` real, detenido en su primera llamada a GitHub."""
        config, bin_, vivo, salir = (self.raiz / n for n in ("config", "bin", "vivo", "salir"))
        (config / "pao-tren").mkdir(parents=True)
        (config / "pao-tren/inscritos").write_text("example/repo\n")
        privada = self.raiz / "config.json"
        privada.write_text(json.dumps({"repos": {"example/repo": {
            "git": str(self.checkout), "remoto": str(self.checkout), "sensibles": {"ci": ["x"], "gobierno": ["x"], "lockfiles": ["x"]}}}}))
        bin_.mkdir()
        (bin_ / "gh").write_text('#!/bin/sh\ntouch "%s"\nn=0\nwhile [ ! -e "%s" ] && [ $n -lt 600 ]; do '
                                 "sleep .1; n=$((n+1)); done\nexit 1\n" % (vivo, salir))
        (bin_ / "gh").chmod(0o755)
        tick = subprocess.Popen([sys.executable, "-I", "-B", str(self.checkout / TREN / "pao-tren"), "tick", "--repo",
                                 "example/repo", "--config", str(privada)], stdout=subprocess.PIPE, text=True,
                                env=dict(os.environ, XDG_CONFIG_HOME=str(config),
                                         PATH=str(bin_) + os.pathsep + os.environ["PATH"]))
        try:
            limite = time.monotonic() + 30
            while not vivo.exists():
                if tick.poll() is not None:
                    self.fail("el tick salió sin consultar GitHub: " + tick.communicate()[0])
                self.assertLess(time.monotonic(), limite)
                time.sleep(.05)
            yield
            self.assertIsNone(tick.poll(), "el tick no siguió vivo")
        finally:
            salir.touch()
            tick.communicate(timeout=60)

    def test_un_tick_no_carga_modulos_despues_de_soltar_el_candado(self):
        guion = """import argparse, ast, runpy, sys
from pathlib import Path
raiz = Path(sys.argv[1])
class Suelto(Exception): pass
def al_cargar(): raise Suelto
try:
    next(runpy.run_path(str(raiz / "pao-tren"), run_name="cli")["ticks"](argparse.Namespace(seco=False), al_cargar))
except Suelto:
    pass
propios = {str(p.relative_to(raiz))[:-3].replace("/", ".") for p in raiz.rglob("*.py")
           if "tests" not in p.parts}
rutas = [Path(sys.modules[m].__file__) for m in propios & set(sys.modules)] + [raiz / "pao-tren"]
for ruta in rutas:
    for nodo in ast.walk(ast.parse(ruta.read_text())):
        nombres = ([a.name for a in nodo.names] if isinstance(nodo, ast.Import) else
                   [nodo.module] if isinstance(nodo, ast.ImportFrom) else [])
        for nombre in set(nombres) & (propios - set(sys.modules)):
            print(ruta.name, nombre)
"""
        salida = subprocess.run([sys.executable, "-I", "-B", "-c", guion, str(RAIZ)], check=True,
                                capture_output=True, text=True).stdout
        # Los de otras órdenes. Si un tick usa alguno, va en PEREZOSOS y no aquí.
        self.assertEqual(set(salida.splitlines()), {"pao-tren " + m for m in (
            "archivables", "compactacion_ledger", "compatibilidad", "fases", "guardia", "latencia",
            "noche", "panel", "pausas", "resumen", "ventanas", "vigia")})

    def test_instalar_dice_la_clase_y_una_exclusiva_no_corre_con_un_tick_vivo(self):
        base = self.repositorio()
        convive = self.confirmar(**{"efectos.py": (RAIZ / "efectos.py").read_text() + "\n", "convive/x.md": "x"})
        exclusivo = self.confirmar(**{"feedback.py": (RAIZ / "feedback.py").read_text() + "\n"})
        self.git("reset", "-q", "--hard", base)
        estado = self.raiz / "estado/pao-tren"
        Ledger().close()

        def instalar(version, declara=True):
            opciones = ["--version", version] if declara else []
            r = subprocess.run([sys.executable, "-B", str(self.checkout / TREN / "pao-tren"), "candado", *opciones,
                                "--", "git", "-C", str(self.checkout), "merge", "-q", "--ff-only", version],
                               capture_output=True, text=True)
            return r.returncode, json.loads(r.stdout), self.git("rev-parse", "HEAD")

        motivo = exclusivo[:12] + " no declara que convive"
        with (estado / "programa.lock").open("a") as cargando:
            fcntl.flock(cargando, fcntl.LOCK_SH)
            self.assertEqual(instalar(convive), (75, {"candado": "ocupado"}, base))
        with self.tick_vivo():
            self.assertEqual(instalar(exclusivo), (75, {"candado": "ocupado", "exclusiva": motivo}, base))
            self.assertEqual(self.compactar(), (75, {"candado": "ocupado"}))
            self.assertEqual(instalar(convive, declara=False), (75, {"candado": "ocupado"}, base))
            self.assertEqual(instalar(convive), (0, {"candado": "tomado", "codigo": 0, "exclusiva": None}, convive))
            # La versión nueva tampoco compacta mientras viva el tick de la anterior.
            self.assertEqual(self.compactar(), (75, {"candado": "ocupado"}))
        self.assertEqual(self.compactar(), (0, {"estado": "ya-compactado"}))
        self.assertEqual(instalar(exclusivo), (0, {"candado": "tomado", "codigo": 0, "exclusiva": motivo}, exclusivo))
        # Una versión que no está descargada no se instala.
        codigo, salida, head = instalar("f" * 40)
        self.assertEqual((codigo, head), (2, exclusivo))
        self.assertIn("error", salida)

    def test_la_clase_se_decide_sobre_la_version_que_sigue_instalada(self):
        """Otra instalación termina entre que la orden arranca y toma el candado."""
        base = self.repositorio()
        intermedia = self.confirmar(**{"feedback.py": (RAIZ / "feedback.py").read_text() + "\n"})
        self.git("switch", "-qc", "paquete", base)
        # Desde base conviviría; desde la intermedia, que no está en su línea, no.
        self.git("merge", "-q", "--no-ff", "-s", "ours", "-m", "x", intermedia)
        objetivo = self.git("rev-parse", "HEAD")
        self.assertIsNone(exclusiva(self.checkout, base, objetivo))
        self.git("checkout", "-q", "--detach", base)
        Ledger().close()
        guion = """import argparse, contextlib, json, runpy, subprocess, sys
from pathlib import Path
checkout, intermedia, objetivo = sys.argv[1:]
cli = runpy.run_path(str(Path(checkout) / "fleet/tren/pao-tren"), run_name="cli")
real = cli["candado_programa"]
@contextlib.contextmanager
def tras_otra_instalacion(*args, **kwargs):
    subprocess.run(["git", "-C", checkout, "merge", "-q", "--ff-only", intermedia], check=True)
    with real(*args, **kwargs) as libre:
        yield libre
cli["ejecutar"].__globals__["candado_programa"] = tras_otra_instalacion
print(json.dumps(cli["ejecutar"](argparse.Namespace(comando="candado", version=objetivo, orden=["true"]))))
"""
        with self.tick_vivo():
            r = subprocess.run([sys.executable, "-I", "-B", "-c", guion, str(self.checkout), intermedia, objetivo],
                               check=True, capture_output=True, text=True)
            self.assertEqual(json.loads(r.stdout),
                             [75, {"candado": "ocupado", "exclusiva": "no es un avance directo"}])


if __name__ == "__main__":
    unittest.main()
