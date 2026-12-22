from __future__ import annotations

import itertools
import json
import shutil
from unittest.mock import patch

from test_vigilante import Fixture, fecha, v

CORRIDA = '20261222-123456-abcdef'
ESPEJO = 'remote-run/work/dirigida-caso-1a2b3c4d'
# Dobles de los dos programas que cada corrida de remote-run lleva consigo. runner.sh los llama
# en este orden al terminar; aquí el runner ya murió y nadie los llamó.
PUEUE_PY = '''import json, os, sys
from pathlib import Path
with open('llamadas', 'a') as f:
    f.write(json.dumps([sys.argv[1:], os.environ['REMOTE_RUN_HOST'],
                        os.environ['PATH'].split(os.pathsep)[0]]) + '\\n')
if Path('sin-resolver').exists():
    sys.exit(1)
resultado = Path('pueue.worker-result.json')
if not resultado.exists() and not Path('pueue.recovery').exists():
    Path('pueue.recovery').touch()  # El real espera diez minutos antes de dar por perdida la tarea.
    sys.exit(1)
codigo = json.loads(resultado.read_text())['exit'] if resultado.exists() else 125
Path('exit').write_text(str(codigo) + '\\n')
'''
RESERVA_PY = '''import sys
from pathlib import Path
accion, espejo, corrida = sys.argv[1:]
assert accion == 'release'
marca = Path(espejo) / '.remote-run.lock'
if marca.read_text().strip() == corrida:
    marca.unlink()
'''


class CierreTests(Fixture):
    def setUp(self):
        super().setUp()
        self.proc = self.home / 'proc'
        self.proc.mkdir()
        parche = patch.object(v, 'PROC', self.proc)
        parche.start()
        self.addCleanup(parche.stop)
        self.corrida = self.home / 'remote-run/runs' / CORRIDA
        self.corrida.mkdir(parents=True)
        self.marca = self.home / ESPEJO / '.remote-run.lock'
        self.marca.parent.mkdir(parents=True)
        self.marca.write_text(CORRIDA + '\n')
        for nombre, texto in (('meta', f'mirror={ESPEJO}\ncmd=true\n'), ('pid', '4321 777\n'),
                              ('pueue.py', PUEUE_PY), ('reserva.py', RESERVA_PY),
                              ('pueue.worker-result.json', json.dumps({'exit': 3}))):
            (self.corrida / nombre).write_text(texto)
        self.terminada()

    def terminada(self, hace=600, **campos):
        t = self.tarea()
        t.update(path=str(self.corrida), command='python3 pueue.py exec',
                 status={'Done': dict(start=fecha(self.ahora - hace - 60), end=fecha(self.ahora - hace),
                                      result={'Failed': 3})}, **campos)
        self.escribir([t])
        return t

    def proceso(self, pid, inicio):
        (self.proc / str(pid)).mkdir()
        (self.proc / str(pid) / 'stat').write_text(
            f'{pid} (bash (raro) x) S ' + ' '.join(['0'] * 18) + f' {inicio} 0 0\n')

    def llamadas(self):
        ruta = self.corrida / 'llamadas'
        return [json.loads(s) for s in ruta.read_text().splitlines()] if ruta.exists() else []

    def assertIntacta(self):
        self.assertEqual(self.llamadas(), [])
        self.assertFalse((self.corrida / 'exit').exists())
        self.assertEqual(self.marca.read_text().strip(), CORRIDA)

    def test_lanzador_muerto_y_tarea_terminada_publica_y_suelta_el_espejo(self):
        self.assertEqual(self.pasar(), 0)
        self.assertEqual((self.corrida / 'exit').read_text(), '3\n')
        self.assertFalse(self.marca.exists())
        self.assertEqual(self.llamadas(), [[['publish'], 'desk', str(self.bin)]])
        fila = self.filas('cierre')[0]
        self.assertEqual((fila['tarea'], fila['corrida'], fila['codigo'], fila['release_ok']),
                         (7, CORRIDA, 3, True))
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.pasar(), 0)
        self.assertEqual(len(self.llamadas()), 1)

    def test_pid_reutilizado_por_otro_proceso_cuenta_como_muerto(self):
        self.proceso(4321, 999)
        self.pasar()
        self.assertEqual((self.corrida / 'exit').read_text(), '3\n')

    def test_lanzador_vivo_no_se_toca(self):
        self.proceso(4321, 777)
        self.pasar()
        self.assertIntacta()

    def test_lanzador_sin_identidad_no_se_toca(self):
        for pid in (None, '', '4321\n', '4321 x\n', 'no 777\n'):
            with self.subTest(pid=pid):
                (self.corrida / 'pid').unlink(missing_ok=True)
                if pid is not None:
                    (self.corrida / 'pid').write_text(pid)
                self.pasar()
                self.assertIntacta()

    def test_solo_tareas_terminadas_y_sin_otra_viva_en_la_misma_corrida(self):
        t = self.terminada()
        for estado in ({'Running': {'start': fecha(self.ahora - 60)}}, {'Queued': {}},
                       {'Stashed': {'enqueue_at': None}}, 'Locked'):
            with self.subTest(estado=estado):
                self.escribir([t, dict(t, id=8, status=estado)])
                self.pasar()
                self.assertIntacta()

    def test_codigo_ya_publicado_no_se_reescribe(self):
        (self.corrida / 'exit').write_text('0\n')
        self.pasar()
        self.assertEqual((self.corrida / 'exit').read_text(), '0\n')
        self.assertEqual(self.llamadas(), [])

    def test_resultado_sin_resolver_conserva_la_corrida_y_se_reintenta(self):
        (self.corrida / 'sin-resolver').touch()
        self.pasar()
        self.assertFalse((self.corrida / 'exit').exists())
        self.assertTrue(self.marca.exists())
        self.assertEqual(self.filas('cierre_pendiente')[0]['corrida'], CORRIDA)
        (self.corrida / 'sin-resolver').unlink()
        self.pasar()
        self.assertEqual((self.corrida / 'exit').read_text(), '3\n')

    def test_espejo_de_otra_corrida_no_se_suelta(self):
        self.marca.write_text('20261222-130000-fedcba\n')
        self.pasar()
        self.assertEqual((self.corrida / 'exit').read_text(), '3\n')
        self.assertEqual(self.marca.read_text().strip(), '20261222-130000-fedcba')

    def test_cmd_multilinea_o_no_utf8_no_oculta_el_espejo(self):
        for cmd in (b'set -e\nmirror=local\ntrue\n', b'echo \xff\n'):
            with self.subTest(cmd=cmd):
                (self.corrida / 'exit').unlink(missing_ok=True)
                self.marca.write_text(CORRIDA + '\n')
                (self.corrida / 'meta').write_bytes(f'mirror={ESPEJO}\ncmd='.encode() + cmd)
                self.pasar()
                self.assertEqual((self.corrida / 'exit').read_text(), '3\n')
                self.assertFalse(self.marca.exists())
                self.assertTrue(self.filas('cierre')[-1]['release_ok'])

    def test_release_fallido_queda_anotado(self):
        (self.corrida / 'reserva.py').write_text('raise SystemExit(3)\n')
        self.pasar()
        self.assertEqual((self.corrida / 'exit').read_text(), '3\n')
        self.assertFalse(self.filas('cierre')[0]['release_ok'])

    def test_repetir_el_cierre_no_cambia_nada_aunque_el_espejo_ya_sea_de_otra(self):
        self.pasar()
        self.marca.write_text('20261222-130000-fedcba\n')
        for _ in range(2):
            self.assertEqual(self.pasar(), 0)
        self.assertEqual((self.corrida / 'exit').read_text(), '3\n')
        self.assertEqual(self.marca.read_text().strip(), '20261222-130000-fedcba')
        self.assertEqual(len(self.llamadas()), 1)
        self.assertEqual(len(self.filas('cierre')), 1)

    def test_killed_sin_resultado_queda_en_125(self):
        (self.corrida / 'pueue.worker-result.json').unlink()
        t = self.tarea()
        t.update(path=str(self.corrida), command='python3 pueue.py exec',
                 status={'Done': dict(start=fecha(self.ahora - 90), end=fecha(self.ahora - 60),
                                      result='Killed')})
        self.escribir([t])
        self.pasar()
        self.assertFalse((self.corrida / 'exit').exists())
        self.assertEqual(self.marca.read_text().strip(), CORRIDA)
        self.assertEqual(len(self.filas('cierre_pendiente')), 1)
        self.pasar()
        self.assertEqual((self.corrida / 'exit').read_text(), '125\n')
        self.assertFalse(self.marca.exists())
        self.assertEqual(self.filas('cierre')[0]['codigo'], 125)

    def test_un_fallo_no_impide_cerrar_las_demas(self):
        t = self.terminada()
        otra = self.corrida.with_name('20261222-123457-abcdef')
        otra.mkdir()
        (otra / 'pid').write_text('4322 778\n')
        self.escribir([dict(t, id=8, path=str(otra),
                            status={'Done': dict(end=fecha(self.ahora - 5), result='Killed')}), t])
        self.assertEqual(self.pasar(), 0)
        self.assertEqual((self.corrida / 'exit').read_text(), '3\n')
        self.assertEqual(self.filas('cierre_pendiente')[0]['tarea'], 8)

    def test_dos_pendientes_no_dejan_sin_turno_a_una_mas_vieja(self):
        vieja = self.terminada(hace=900)
        tareas = [vieja]
        for ident, hace in ((8, 300), (9, 200)):
            otra = self.corrida.with_name(f'20261222-12345{ident}-abcdef')
            shutil.copytree(self.corrida, otra)
            (otra / 'sin-resolver').touch()
            tareas.append(dict(vieja, id=ident, path=str(otra), status={'Done': dict(
                start=fecha(self.ahora - hace - 60), end=fecha(self.ahora - hace), result={'Failed': 3})}))
        self.escribir(tareas)
        for cerrada in (False, True):
            # Cada consulta al reloj suma 25 s: caben dos intentos por pasada.
            with patch.object(v.time, 'monotonic', side_effect=itertools.count(0, 25).__next__):
                self.pasar()
            self.assertEqual((self.corrida / 'exit').exists(), cerrada)
        self.pasar()
        self.assertEqual(sorted(f['tarea'] for f in self.filas('cierre_pendiente')), [8, 9])

    def test_turno_ilegible_empieza_de_nuevo(self):
        self.h.estado.mkdir(parents=True, exist_ok=True)
        (self.h.estado / 'cierres.json').write_text('{"ultima": [1')
        self.pasar()
        self.assertEqual((self.corrida / 'exit').read_text(), '3\n')

    def test_corrida_de_mas_de_tres_dias_no_se_toca(self):
        self.terminada(hace=3 * 86400 + 60)
        self.pasar()
        self.assertIntacta()

    def test_informe_solo_lo_anota(self):
        self.pasar(v.Modo.INFORME)
        self.pasar(v.Modo.INFORME)
        self.assertIntacta()
        self.assertEqual([f['corrida'] for f in self.filas('cerraria')], [CORRIDA])

    def test_la_mini_no_cierra(self):
        self.h = v.Host('mini', self.h.pueue, self.h.task_logs, self.h.estado, self.home)
        self.pasar()
        self.assertIntacta()
