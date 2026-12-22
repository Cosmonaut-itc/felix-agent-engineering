"""Qué versión del motor puede convivir con un tick de la anterior. Git real, repositorio desechable."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
from compatibilidad import exclusiva, formato_guardado  # noqa: E402
import ledger as ledger_modulo  # noqa: E402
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

    def test_el_resumen_corresponde_al_codigo(self):
        self.assertEqual(json.loads((RAIZ / "formato_guardado.json").read_text()), formato_guardado(),
                         "corre python3 -I fleet/tren/compatibilidad.py; el PR es exclusivo")

    def test_el_resumen_lee_todas_las_tablas_y_reglas_del_codigo(self):
        sentencias = formato_guardado()["tablas"]
        # Un tick sólo crea archivo_fotos al retirar filas, y continuaciones al abrir una.
        for tabla in ("archivo_fotos", "continuaciones", "recuperacion_main", "respuestas"):
            self.assertTrue(any(s.startswith("CREATE TABLE IF NOT EXISTS " + tabla) for s in sentencias), tabla)
        reglas = formato_guardado()["disparadores"]
        for regla in ("continuaciones_cambio", "v4_compatible_recuperacion_main_INSERT", "events_insertar"):
            self.assertIn(regla, reglas)
        self.assertIn(ledger_modulo.disparadores_continuaciones()["continuaciones_cambio"], reglas.values())
        ledger = Ledger()
        self.addCleanup(ledger.close)
        for tabla, in ledger.db.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
                                        "AND name NOT LIKE 'sqlite_%'"):
            self.assertTrue(any(re.match(r"CREATE (TABLE|VIEW) (IF NOT EXISTS )?%s\b" % tabla, s)
                                for s in sentencias), tabla)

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
                ultimo = self.confirmar(**{"dominio.py": "x", "convive/dominio.md": "No guarda nada."})
                self.assertEqual(exclusiva(self.checkout, base, ultimo),
                                 culpable[:12] + " no declara que convive")

    def test_declararlo_no_vale_si_cambia_el_formato_guardado_o_se_vuelve_atras(self):
        base = self.repositorio()
        nuevo = self.confirmar(**{"formato_guardado.json": "{}", "convive/x.md": "Falso."})
        self.assertEqual(exclusiva(self.checkout, base, nuevo), "cambia el formato guardado")
        (self.checkout / TREN / "formato_guardado.json").unlink()
        sin_resumen = self.confirmar()
        self.assertEqual(exclusiva(self.checkout, sin_resumen, sin_resumen), "cambia el formato guardado")
        self.git("reset", "-q", "--hard", base)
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

    def test_instalar_dice_la_clase_y_no_corre_con_un_tick_vivo(self):
        base = self.repositorio()
        convive = self.confirmar(**{"efectos.py": (RAIZ / "efectos.py").read_text() + "\n", "convive/x.md": "x"})
        exclusivo = self.confirmar(**{"feedback.py": (RAIZ / "feedback.py").read_text() + "\n"})
        self.git("reset", "-q", "--hard", base)
        estado = self.raiz / "estado/pao-tren"
        estado.mkdir(parents=True)
        (estado / "ledger.sqlite3").touch()

        def instalar(version):
            r = subprocess.run([sys.executable, "-B", str(self.checkout / TREN / "pao-tren"), "candado", "--version", version,
                                "--", "git", "-C", str(self.checkout), "merge", "-q", "--ff-only", version],
                               capture_output=True, text=True)
            return r.returncode, json.loads(r.stdout), self.git("rev-parse", "HEAD")

        motivo = exclusivo[:12] + " no declara que convive"
        with (estado / "programa.lock").open("a") as tick:
            fcntl.flock(tick, fcntl.LOCK_SH)
            self.assertEqual(instalar(exclusivo), (75, {"candado": "ocupado", "exclusiva": motivo}, base))
            self.assertEqual(instalar(convive), (75, {"candado": "ocupado", "exclusiva": None}, base))
        self.assertEqual(instalar(convive), (0, {"candado": "tomado", "codigo": 0, "exclusiva": None}, convive))
        self.assertEqual(instalar(exclusivo), (0, {"candado": "tomado", "codigo": 0, "exclusiva": motivo}, exclusivo))
        # Una versión que no está descargada no se instala.
        codigo, salida, head = instalar("f" * 40)
        self.assertEqual((codigo, head), (2, exclusivo))
        self.assertIn("error", salida)


if __name__ == "__main__":
    unittest.main()
