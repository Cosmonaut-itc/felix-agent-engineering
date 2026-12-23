"""El vigilante sobre procesos reales y sobre un sistema simulado.

Las pruebas que envían señales limitan la lista de procesos a los hijos de la
prueba: un umbral bajo cerraría cualquier git del equipo.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

RAIZ = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('git_memoria_vigilante', RAIZ / 'vigilante.py')
v = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = v
spec.loader.exec_module(v)
MB = 1024 * 1024


class SistemaFalso:
    """procesos: pid -> [ejecutable, inicio, memoria]."""

    def __init__(self, procesos, al_enviar=None):
        self.procesos = procesos
        self.senales = []
        self.al_enviar = al_enviar or (lambda pid, senal: self.procesos.pop(pid, None))

    def pids(self):
        return list(self.procesos)

    def ejecutable(self, pid):
        return self.procesos[pid][0] if pid in self.procesos else ''

    def uso(self, pid):
        return tuple(self.procesos[pid][1:]) if pid in self.procesos else None

    def argumentos(self, pid):
        return 'git grep ' + 'x' * 500

    def enviar(self, pid, senal):
        self.senales.append((pid, senal))
        self.al_enviar(pid, senal)


def pasada(sistema, umbral=100, seco=False, vistos=None, gracia=0.2):
    salida = io.StringIO()
    with contextlib.redirect_stdout(salida):
        v.pasada(sistema, umbral, seco, set() if vistos is None else vistos, gracia)
    return salida.getvalue()


class ReglasTests(unittest.TestCase):
    def test_solo_el_ejecutable_git_por_encima_del_umbral(self):
        s = SistemaFalso({1: ['/x/bin/git', 7, 101], 2: ['/x/bin/git', 7, 100],
                          3: ['/x/bin/git-lfs', 7, 900], 4: ['/x/bin/gitk', 7, 900],
                          5: ['/x/git/python3', 7, 900], 6: ['', 7, 900]})
        salida = pasada(s)
        self.assertEqual(s.senales, [(1, signal.SIGTERM)])
        self.assertEqual(len(salida.splitlines()), 1)

    def test_ciclo_normal_no_escribe(self):
        self.assertEqual(pasada(SistemaFalso({1: ['/x/git', 7, 5]})), '')

    def test_linea_con_hora_pid_memoria_y_argumentos_recortados(self):
        salida = pasada(SistemaFalso({41: ['/x/git', 7, 7 * 1024 * MB]}))
        self.assertRegex(salida, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} cerrado SIGTERM pid=41 memoria=7\.0GB args=')
        self.assertEqual(len(salida.rstrip('\n').split('args=')[1]), 160)

    def test_sigkill_si_sigue_vivo(self):
        s = SistemaFalso({1: ['/x/git', 7, 200]},
                         lambda pid, senal: senal == signal.SIGKILL and s.procesos.pop(pid))
        self.assertIn('SIGKILL pid=1', pasada(s))
        self.assertEqual(s.senales, [(1, signal.SIGTERM), (1, signal.SIGKILL)])

    def test_sin_sigkill_si_el_pid_ya_es_otro(self):
        for otro in (['/x/git', 8, 200], ['/x/sleep', 7, 200]):
            s = SistemaFalso({1: ['/x/git', 7, 200]}, lambda pid, senal: s.procesos.update({pid: otro}))
            pasada(s)
            self.assertEqual(s.senales, [(1, signal.SIGTERM)])

    def test_sin_sigterm_si_cambia_entre_medir_y_cerrar(self):
        for campo, valor in ((0, '/x/sleep'), (1, 8)):
            s = SistemaFalso({1: ['/x/git', 7, 200]})
            s.argumentos = lambda pid: s.procesos[pid].__setitem__(campo, valor) or 'git'
            self.assertEqual(pasada(s), '')
            self.assertEqual(s.senales, [])

    def test_seco_avisa_una_vez_y_no_envia(self):
        s, vistos = SistemaFalso({1: ['/x/git', 7, 200]}), set()
        self.assertIn('seco pid=1', pasada(s, seco=True, vistos=vistos))
        self.assertEqual(pasada(s, seco=True, vistos=vistos), '')
        self.assertEqual(s.senales, [])
        s.procesos = {}
        pasada(s, seco=True, vistos=vistos)
        self.assertEqual(vistos, set())

    def test_si_no_muere_lo_dice_una_vez(self):
        s, vistos = SistemaFalso({1: ['/x/git', 7, 200]}, lambda pid, senal: None), set()
        self.assertIn('sigue vivo', pasada(s, vistos=vistos))
        self.assertEqual(pasada(s, vistos=vistos), '')

    def test_un_error_al_enviar_no_detiene_a_los_demas(self):
        def enviar(pid, senal):
            if pid == 1:
                raise PermissionError
            s.procesos.pop(pid)
        s = SistemaFalso({1: ['/x/git', 7, 200], 2: ['/x/git', 7, 200]}, enviar)
        salida = pasada(s)
        self.assertIn('pid=2', salida)
        self.assertNotIn(2, s.procesos)

    def test_opciones(self):
        o = v.opciones([])
        self.assertEqual((o.umbral_gb, o.intervalo, o.seco), (6, 3, False))
        for malo in ('0', '-1', 'nan', 'inf', 'x'):
            for opcion in ('--umbral-gb', '--intervalo'):
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                    v.opciones([opcion + '=' + malo])


@unittest.skipUnless(sys.platform == 'darwin', 'sólo macOS')
class RealTests(unittest.TestCase):
    """Tres procesos de 40 MB como máximo por caso."""

    @classmethod
    def setUpClass(cls):
        cls.temporal = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporal.cleanup)
        cls.bin = Path(cls.temporal.name)
        fuente = str(Path(__file__).with_name('memoria.c'))
        for nombre in ('git', 'otro', 'git-lfs'):
            subprocess.run(['cc', '-o', str(cls.bin / nombre), fuente], check=True)

    def lanzar(self, nombre, *extra):
        p = subprocess.Popen([str(self.bin / nombre), '40', *extra], stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertEqual(p.stdout.readline(), 'listo\n')
        return p

    def sistema(self, *hijos):
        s = v.Sistema()
        s.pids = lambda: [p.pid for p in hijos]
        return s

    def test_cierra_git_y_respeta_a_los_demas(self):
        git, otro, lfs = self.lanzar('git'), self.lanzar('otro', 'git'), self.lanzar('git-lfs')
        salida = pasada(self.sistema(git, otro, lfs), 20 * MB, gracia=5)
        self.assertEqual(git.wait(5), -signal.SIGTERM)
        self.assertIsNone(otro.poll())
        self.assertIsNone(lfs.poll())
        self.assertEqual(len(salida.splitlines()), 1)
        self.assertIn(f'cerrado SIGTERM pid={git.pid} ', salida)
        self.assertIn('/git 40', salida)

    def test_sigkill_real_a_quien_ignora_sigterm(self):
        git = self.lanzar('git', 'terco')
        self.assertIn('SIGKILL', pasada(self.sistema(git), 20 * MB, gracia=0.5))
        self.assertEqual(git.wait(5), -signal.SIGKILL)

    def test_por_debajo_del_umbral_sigue_vivo(self):
        git = self.lanzar('git')
        self.assertEqual(pasada(self.sistema(git), 200 * MB), '')
        self.assertIsNone(git.poll())

    def test_medida_y_lista_del_sistema(self):
        git = self.lanzar('git')
        s = v.Sistema()
        self.assertIn(git.pid, s.pids())
        self.assertNotIn(1, s.pids())
        inicio, memoria = s.uso(git.pid)
        self.assertGreater(inicio, 0)
        self.assertTrue(40 * MB <= memoria < 60 * MB, memoria)
        self.assertIsNone(s.uso(999999999))
        self.assertEqual(s.ejecutable(999999999), '')

    def test_programa_completo_en_seco(self):
        # En seco: un umbral bajo sobre la lista real no debe cerrar nada.
        git, otro = self.lanzar('git'), self.lanzar('otro')
        p = subprocess.run([sys.executable, '-I', str(RAIZ / 'vigilante.py'), '--una-vez', '--seco',
                            '--umbral-gb', '0.02'], stdout=subprocess.PIPE, text=True, timeout=60)
        self.assertEqual(p.returncode, 0)
        self.assertTrue(f'seco pid={git.pid} ' in p.stdout)
        self.assertFalse(f'pid={otro.pid} ' in p.stdout)
        self.assertIsNone(git.poll())


if __name__ == '__main__':
    unittest.main()
