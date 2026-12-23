"""Comportamiento de bin/pao-ligero, con comandos reales y un estado propio."""
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest

TOOL = pathlib.Path(__file__).resolve().parent.parent / "bin" / "pao-ligero"
MARCA = "import time; a=time.time(); time.sleep(0.6); print(a, time.time())"


class PaoLigero(unittest.TestCase):
    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.tmp = carpeta.name
        self.env = dict(os.environ, XDG_STATE_HOME=self.tmp)

    def lanzar(self, *argv, **env):
        return subprocess.Popen([sys.executable, str(TOOL), *argv], env=dict(self.env, **env), text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def correr(self, *argv, **env):
        proceso = self.lanzar(*argv, **env)
        salida, error = proceso.communicate(timeout=30)
        return proceso.returncode, salida, error

    def esperar(self, ruta):
        for _ in range(200):
            if os.path.exists(ruta):
                return
            time.sleep(0.05)
        self.fail(f"no apareció {ruta}")

    def test_devuelve_la_salida_y_el_codigo_del_comando(self):
        self.assertEqual(self.correr(sys.executable, "-c", "print('hola'); raise SystemExit(3)"), (3, "hola\n", ""))
        self.assertEqual(self.correr("no-existe-este-comando")[0], 127)
        self.assertEqual(self.correr()[0], 2)

    def test_dos_comandos_no_coinciden_en_el_tiempo(self):
        procesos = [self.lanzar(sys.executable, "-c", MARCA) for _ in range(3)]
        tramos = sorted(tuple(map(float, p.communicate(timeout=30)[0].split())) for p in procesos)
        for (_, fin), (inicio, _) in zip(tramos, tramos[1:]):
            self.assertGreaterEqual(inicio, fin)

    def test_dentro_de_otro_usa_el_mismo_turno(self):
        dentro = [sys.executable, str(TOOL)]
        self.assertEqual(self.correr(*dentro, "sh", "-c", "echo hola; exit 3", PAO_LIGERO_ESPERA="1"), (3, "hola\n", ""))
        self.assertEqual(self.correr(*dentro, "no-existe-este-comando")[0], 127)

    def test_un_turno_ya_terminado_no_sirve(self):
        viejo = self.correr("sh", "-c", 'echo "$PAO_LIGERO_TURNO"')[1].strip()
        listo = os.path.join(self.tmp, "listo")
        otro = self.lanzar("sh", "-c", f"touch '{listo}'; sleep 2")
        self.esperar(listo)
        self.assertEqual(self.correr("true", PAO_LIGERO_TURNO=viejo, PAO_LIGERO_ESPERA="0.2")[0], 75)
        otro.communicate(timeout=30)

    def test_entran_por_orden_de_llegada(self):
        listo, orden = os.path.join(self.tmp, "listo"), os.path.join(self.tmp, "orden")
        procesos = [self.lanzar("sh", "-c", f"touch '{listo}'; sleep 2")]
        self.esperar(listo)
        for i in range(6):
            procesos.append(self.lanzar("sh", "-c", f"echo {i} >> '{orden}'; sleep 0.05"))
            self.assertIn("espero turno", procesos[-1].stderr.readline())
            time.sleep(0.05)
        for proceso in procesos:
            proceso.communicate(timeout=30)
        self.assertEqual(pathlib.Path(orden).read_text().split(), list("012345"))

    def test_sin_turno_sale_con_75_y_no_corre(self):
        listo, corrio = os.path.join(self.tmp, "listo"), os.path.join(self.tmp, "corrio")
        primero = self.lanzar("sh", "-c", f"touch '{listo}'; exec sleep 20")
        self.addCleanup(primero.communicate)
        self.addCleanup(primero.send_signal, signal.SIGTERM)
        self.esperar(listo)
        codigo, _, error = self.correr("touch", corrio, PAO_LIGERO_ESPERA="0.5")
        self.assertEqual(codigo, 75)
        self.assertIn("no hubo turno", error)
        self.assertFalse(os.path.exists(corrio))

    def test_un_demonio_que_deja_el_comando_no_retiene_el_turno(self):
        self.assertEqual(self.correr("sh", "-c", "sleep 5 >/dev/null 2>&1 &")[0], 0)
        self.assertEqual(self.correr("true", PAO_LIGERO_ESPERA="0")[0], 0)

    def test_detenerlo_detiene_al_comando_y_suelta_el_turno(self):
        pid = os.path.join(self.tmp, "pid")
        proceso = self.lanzar("sh", "-c", f"echo $$ > '{pid}.tmp'; mv '{pid}.tmp' '{pid}'; exec sleep 30")
        self.esperar(pid)
        proceso.send_signal(signal.SIGTERM)
        proceso.communicate(timeout=10)
        self.assertEqual(proceso.returncode, 128 + signal.SIGTERM)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pathlib.Path(pid).read_text()), 0)
        self.assertEqual(self.correr("true", PAO_LIGERO_ESPERA="0")[0], 0)


if __name__ == "__main__":
    unittest.main()
