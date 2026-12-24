import copy
import importlib.util
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'vigia.py'
# La versión previa, tal cual: su corredor sigue vivo al instalar la nueva, y al revés al volver atrás.
ANTERIOR = Path(__file__).with_name('vigia_68e344fa.py')
spec = importlib.util.spec_from_file_location('vigia', SCRIPT)
vigia = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vigia)
REAL = json.loads((ROOT.parent/'rack/tests/mini-pueue.json').read_text())

PUEUE = '''#!/usr/bin/python3
import os, pathlib, sys
assert sys.argv[1:] == ['status', '--json']
p = pathlib.Path(os.environ['FAKE_ROOT'])
with (p/'lecturas').open('a') as f: f.write('x')
if (p/'fail').exists(): sys.exit(1)
print((p/'data.json').read_text())
'''
SSH = '''#!/usr/bin/python3
import os, pathlib, shlex, sys
p = pathlib.Path(os.environ['FAKE_ROOT'])
with (p/'ssh-pids').open('a') as f: f.write(str(os.getpid())+'\\n')
if (p/'offline').exists(): sys.exit(1)
assert 'ControlPath=none' in sys.argv
args = shlex.split(sys.argv[-1])
os.execv(args[0], args)
'''


class Huellas(unittest.TestCase):
    def test_reales_estables_y_campos(self):
        for task in REAL['tasks'].values():
            huella = vigia.huella_de(task)
            token = vigia.token_de(huella)
            self.assertEqual(token, vigia.token_de(dict(reversed(list(huella.items())))))
            other = copy.deepcopy(task)
            for k in ('envs', 'path', 'label', 'priority', 'original_command', 'created_at'):
                other[k] = 'ajeno'
            self.assertEqual(token, vigia.token_de(vigia.huella_de(other)))
            for campo in huella:
                altered = dict(huella, **{campo: 'cambio'})
                self.assertNotEqual(token, vigia.token_de(altered), campo)
        self.assertEqual(vigia.token_de(None), 'ausente')
        self.assertEqual(vigia.huella_de(REAL['tasks']['238'])['resultado'], {'Failed': 1})
        self.assertEqual(vigia.huella_de(REAL['tasks']['242'])['estado'], 'Running')


class Lectura(unittest.TestCase):
    def test_espera_una_lectura_de_mas_de_diez_segundos(self):
        def run(cmd, timeout, **_):
            if timeout < 14:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(REAL).encode())
        with mock.patch.object(vigia.subprocess, 'run', run):
            self.assertEqual(set(vigia.leer_pueue('pueue')), {int(k) for k in REAL['tasks']})


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vigia-test-')
        self.root = Path(self.temp.name)
        self.env = dict(os.environ, FAKE_ROOT=str(self.root),
                        PAO_VIGIA_STATE_DIR=str(self.root/'local'),
                        PAO_VIGIA_STATE_FILE=str(self.root/'state.json'),
                        PAO_VIGIA_SSH=str(self.root/'ssh'),
                        PAO_VIGIA_TICK='.3', PAO_VIGIA_IDLE='2', PAO_VIGIA_CONTACT='10',
                        PAO_VIGIA_DESFASE='0',
                        PATH=str(self.root)+os.pathsep+os.environ['PATH'])
        for name, code in [('pueue', PUEUE), ('ssh', SSH)]:
            p = self.root/name
            p.write_text(code)
            p.chmod(0o755)
        self.procs = []
        self.script = SCRIPT
        self.write(REAL)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        # Sólo procesos y archivos de esta fixture, ejecutada en desk.
        for proc in self.procs:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream:
                    stream.close()
        # El corredor hereda el candado; localizar sólo el de esta fixture.
        pidfile = self.root/'ssh-pids'
        if pidfile.exists():
            for pid in pidfile.read_text().splitlines():
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
        # Esperar el idle del corredor antes de retirar la fixture.
        time.sleep(2.2)
        self.temp.cleanup()

    def write(self, data):
        (self.root/'data.json').write_text(json.dumps(data))
        (self.root/'state.json').write_text(str(time.monotonic()))

    def launch(self, *args):
        p = subprocess.Popen([sys.executable, '-I', str(self.script), *args], env=self.env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True)
        self.procs.append(p)
        return p

    def timbre(self, visto='-', plazo='0'):
        return self.launch('timbre', 'desk', '238', visto, plazo)

    def resultado(self, p, timeout=16):
        out, err = p.communicate(timeout=timeout)
        self.assertEqual(p.returncode, 0, err)
        return dict(line.split('=', 1) for line in out.splitlines())

    def esperar(self, pred, seconds=8):
        end = time.monotonic()+seconds
        while time.monotonic() < end:
            if pred():
                return
            time.sleep(.05)
        self.fail('No llegó la condición')


class Flujo(Fixture):
    def setUp(self):
        super().setUp()
        self.p = self.launch('flujo')
        self.lines = queue.Queue()
        def read():
            for line in self.p.stdout:
                self.lines.put(line.strip())
        threading.Thread(target=read, daemon=True).start()

    def subscribe(self):
        self.p.stdin.write('S 238\n')
        self.p.stdin.flush()

    def hasta(self, prefix, timeout=8):
        end = time.monotonic()+timeout
        while time.monotonic() < end:
            try:
                line = self.lines.get(timeout=max(.01, end-time.monotonic()))
            except queue.Empty:
                break
            if line.startswith(prefix):
                return line
        self.fail('No llegó '+prefix)

    def test_inmediato_cambio_reescritura_latido_eof(self):
        start = time.monotonic()
        self.subscribe()
        first = self.hasta('T ')
        self.assertLess(time.monotonic()-start, 4)
        self.hasta('L')
        self.write(REAL)
        end = time.monotonic()+1.2
        while time.monotonic() < end:
            try:
                self.assertFalse(self.lines.get(timeout=.1).startswith('T '))
            except queue.Empty:
                pass
        changed = copy.deepcopy(REAL)
        changed['tasks']['238']['status']['Done']['result'] = 'Success'
        start = time.monotonic()
        self.write(changed)
        self.assertNotEqual(first, self.hasta('T '))
        self.assertLess(time.monotonic()-start, 5)
        self.p.stdin.close()
        self.p.wait(timeout=8)
        self.assertEqual(self.p.returncode, 0)

    def test_fallo_sin_latidos_y_recuperacion(self):
        self.subscribe()
        first = self.hasta('T ')
        (self.root/'fail').touch()
        self.hasta('E ')
        end = time.monotonic()+1.2
        while time.monotonic() < end:
            try:
                self.assertNotEqual(self.lines.get(timeout=.1), 'L')
            except queue.Empty:
                pass
        (self.root/'fail').unlink()
        self.assertEqual(self.hasta('T '), first)
        self.hasta('L')


class Corredor(Fixture):
    def test_dos_timbres_un_corredor_mismo_cambio_y_plazo(self):
        self.env['PAO_VIGIA_CONTACT'] = '3'  # Menos que el plazo: sólo los latidos evitan `sin-vigia`.
        a, b = self.timbre(), self.timbre()
        ra, rb = self.resultado(a), self.resultado(b)
        self.assertEqual(ra, rb)
        self.assertEqual(ra['VIGIA'], 'cambio')
        self.assertEqual(len((self.root/'ssh-pids').read_text().splitlines()), 1)
        self.assertEqual((self.root/'local/desk.sock').stat().st_mode & 0o777, 0o600)
        token = ra['VIGIA_TOKEN']
        start = time.monotonic()
        r = self.resultado(self.timbre(token, '5'))
        self.assertEqual(r['VIGIA'], 'plazo')
        self.assertEqual(r['VIGIA_TOKEN'], token)
        self.assertGreaterEqual(time.monotonic()-start, 5)
        self.assertLess(time.monotonic()-start, 9)
        changed = copy.deepcopy(REAL)
        changed['tasks']['238']['status']['Done']['result'] = 'Success'
        a, b = self.timbre(token, '4'), self.timbre(token, '4')
        time.sleep(.2)
        self.write(changed)
        ra, rb = self.resultado(a), self.resultado(b)
        self.assertEqual(ra, rb)
        self.assertEqual(ra['VIGIA'], 'cambio')
        self.assertNotEqual(ra['VIGIA_TOKEN'], token)

    def test_suscripcion_sobrevive_entre_esperas(self):
        self.env.update(PAO_VIGIA_TICK='30', PAO_VIGIA_CONTACT='60')
        token = self.resultado(self.timbre())['VIGIA_TOKEN']
        lecturas = (self.root/'lecturas').read_text()
        time.sleep(1.2)
        r = self.resultado(self.timbre(token, '0'))
        self.assertEqual((r['VIGIA'], r['VIGIA_TOKEN']), ('plazo', token))
        self.assertEqual((self.root/'lecturas').read_text(), lecturas)

    def test_reconexion_no_reusa_tokens_sin_refrescar(self):
        # Ambas tareas cambian durante la caída; el T nuevo de una de ellas llega tarde.
        (self.root/'ssh').write_text("""#!/usr/bin/python3
import os, pathlib, sys, time
r = pathlib.Path(os.environ['FAKE_ROOT'])
b = sys.stdin.buffer
b.read(int(b.readline()))
s = r/'sesion'
n = int(s.read_text())+1 if s.exists() else 1
s.write_text(str(n))
for line in b:
    p = line.decode().split()
    if p[0] != 'S': continue
    if n == 1:
        print('T', p[1], 'v1-'+('a' if p[1] == '1' else 'b')*16, 'Running', flush=True)
        if p[1] == '2':
            (r/'listo').touch()
            while not (r/'caida').exists(): time.sleep(.01)
            sys.exit(0)
    else:
        print('T', p[1], 'v1-'+'c'*16, 'Done', flush=True)
        if not (r/'primera').exists():
            (r/'primera').write_text(p[1])
            while not (r/'suelta').exists(): time.sleep(.01)
""")
        self.env['PAO_VIGIA_CONTACT'] = '60'
        for task in ('1', '2'):
            self.resultado(self.launch('timbre', 'desk', task, '-', '0'))
        self.esperar(lambda: (self.root/'listo').exists())
        (self.root/'caida').touch()
        self.esperar(lambda: (self.root/'primera').exists())
        tarde = '2' if (self.root/'primera').read_text() == '1' else '1'
        p = self.launch('timbre', 'desk', tarde, 'v1-'+('a' if tarde == '1' else 'b')*16, '0')
        time.sleep(.7)
        self.assertIsNone(p.poll(), 'respondió con el token anterior a la caída')
        (self.root/'suelta').touch()
        r = self.resultado(p)
        self.assertEqual((r['VIGIA'], r['VIGIA_TOKEN'], r['VIGIA_ESTADO']), ('cambio', 'v1-'+'c'*16, 'Done'))

    def test_caida_reconexion_sin_falso_cambio(self):
        token = self.resultado(self.timbre())['VIGIA_TOKEN']
        (self.root/'offline').touch()
        pid = int((self.root/'ssh-pids').read_text().splitlines()[0])
        p = self.timbre(token, '2')
        time.sleep(.2)
        os.kill(pid, signal.SIGTERM)
        self.assertEqual(self.resultado(p), {'VIGIA': 'sin-vigia'})
        (self.root/'offline').unlink()
        p = self.timbre(token, '5')
        self.assertEqual(self.resultado(p)['VIGIA'], 'plazo')
        self.assertGreater(len((self.root/'ssh-pids').read_text().splitlines()), 1)

    def fallar(self, veces=2):
        """Pueue deja de contestar; vuelve cuando ya han fallado `veces` lecturas.
        Necesita una espera abierta: sin clientes, el corredor se apaga a los 2 s."""
        (self.root/'fail').touch()
        lecturas = self.root/'lecturas'
        antes = len(lecturas.read_text())
        # La primera puede haber empezado antes del corte.
        self.esperar(lambda: len(lecturas.read_text()) > antes+veces, 8)

    def test_un_fallo_de_lectura_no_borra_lo_que_sabe(self):
        self.env['PAO_VIGIA_CONTACT'] = '30'
        token = self.resultado(self.timbre())['VIGIA_TOKEN']
        p = self.timbre(token, '12')
        self.fallar()
        self.assertIsNone(p.poll(), 'un fallo soltó la espera')
        r = self.resultado(p, timeout=30)
        self.assertEqual((r['VIGIA'], r.get('VIGIA_TOKEN')), ('plazo', token))

    def test_lo_que_cambia_durante_los_fallos_se_nota_en_la_siguiente_lectura(self):
        self.env['PAO_VIGIA_CONTACT'] = '30'
        token = self.resultado(self.timbre())['VIGIA_TOKEN']
        p = self.timbre(token, '20')
        self.fallar(1)
        cambiada = copy.deepcopy(REAL)
        cambiada['tasks']['238']['status']['Done']['result'] = 'Success'
        self.write(cambiada)
        self.fallar(1)
        self.assertIsNone(p.poll(), 'respondió sin una lectura buena')
        (self.root/'fail').unlink()
        start = time.monotonic()
        r = self.resultado(p)
        self.assertEqual(r['VIGIA'], 'cambio')
        self.assertNotEqual(r['VIGIA_TOKEN'], token)
        self.assertLess(time.monotonic()-start, 8)

    def instalar_sobre_un_corredor_vivo(self, corre, instala):
        self.env.update(PAO_VIGIA_CONTACT='30', PAO_VIGIA_IDLE='60')
        self.script = self.root/'instalado.py'
        shutil.copy(corre, self.script)
        vivo = self.launch('corredor', 'desk')
        self.esperar(lambda: (self.root/'local/desk.sock').exists())
        token = self.resultado(self.timbre())['VIGIA_TOKEN']
        shutil.copy(instala, self.script)
        # Al reconectar, el corredor manda al host el archivo que hay ahora en disco.
        pids, lecturas = self.root/'ssh-pids', self.root/'lecturas'
        os.kill(int(pids.read_text().split()[0]), signal.SIGTERM)
        self.esperar(lambda: len(pids.read_text().split()) > 1)
        self.assertEqual(self.resultado(self.timbre(token, '0')).get('VIGIA_TOKEN'), token)
        self.fallar()
        (self.root/'fail').unlink()
        antes = len(lecturas.read_text())
        self.esperar(lambda: len(lecturas.read_text()) > antes+1)
        r = self.resultado(self.timbre(token, '1'))
        self.assertEqual((r['VIGIA'], r.get('VIGIA_TOKEN')), ('plazo', token))
        self.assertIsNone(vivo.poll(), 'respondió otro corredor')

    def test_instalar_sobre_el_corredor_anterior_no_lo_deja_sin_datos(self):
        self.instalar_sobre_un_corredor_vivo(ANTERIOR, SCRIPT)

    def test_volver_atras_con_el_corredor_nuevo_vivo_no_lo_deja_sin_datos(self):
        self.instalar_sobre_un_corredor_vivo(SCRIPT, ANTERIOR)

    def test_pasada_la_edad_maxima_la_espera_vuelve_a_preguntar(self):
        self.env['PAO_VIGIA_CONTACT'] = '4'
        token = self.resultado(self.timbre())['VIGIA_TOKEN']
        (self.root/'fail').touch()
        start = time.monotonic()
        self.assertEqual(self.resultado(self.timbre(token, '30'), timeout=35), {'VIGIA': 'sin-vigia'})
        self.assertGreater(time.monotonic()-start, 2)
        self.assertLess(time.monotonic()-start, 15)

    def test_con_el_dato_vencido_las_esperas_no_salen_a_la_vez(self):
        self.env.update(PAO_VIGIA_CONTACT='1', PAO_VIGIA_DESFASE='4')
        token = self.resultado(self.timbre())['VIGIA_TOKEN']
        (self.root/'fail').touch()
        esperas = {self.timbre(token, '30'): None for _ in range(8)}
        def todas():
            for p, fin in esperas.items():
                if fin is None and p.poll() is not None:
                    esperas[p] = time.monotonic()
            return all(esperas.values())
        self.esperar(todas, 25)
        self.assertGreater(max(esperas.values())-min(esperas.values()), .7)
        for p in esperas:
            self.assertEqual(self.resultado(p), {'VIGIA': 'sin-vigia'})

    def test_idle_sale_y_reemplaza_socket_residual(self):
        self.env['PAO_VIGIA_IDLE'] = '.4'
        p = self.launch('corredor', 'desk')
        p.wait(timeout=10)
        self.assertEqual(p.returncode, 0)
        self.assertTrue((self.root/'local/desk.sock').exists())
        self.assertEqual(self.resultado(self.timbre())['VIGIA'], 'cambio')

    def test_no_reemplaza_archivo_que_no_es_socket(self):
        local = self.root/'local'
        local.mkdir()
        residual = local/'desk.sock'
        residual.write_text('conservar')
        p = self.launch('corredor', 'desk')
        p.communicate(timeout=10)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(residual.read_text(), 'conservar')

    def test_sin_vigia_no_token(self):
        (self.root/'offline').touch()
        self.assertEqual(self.resultado(self.timbre(), timeout=16), {'VIGIA': 'sin-vigia'})

    def test_argumentos_invalidos(self):
        for args in [('otro', '1', '-', '0'), ('desk', 'a', '-', '0'),
                     ('desk', '1', 'basura', '0'), ('desk', '1', '-', '901'),
                     ('desk', '1', '-', '-1'), ('desk', '1', '-', 'nan')]:
            p = self.launch('timbre', *args)
            out, err = p.communicate(timeout=10)
            self.assertEqual(p.returncode, 2)
            self.assertEqual(out, '')
            self.assertTrue(err)


class Instalador(unittest.TestCase):
    def test_respaldo_retirada_y_wrapper_con_espacios(self):
        with tempfile.TemporaryDirectory(prefix="vigia-home '") as tmp:
            env = dict(os.environ, HOME=tmp)
            script = str(ROOT/'instalar.sh')
            def run(*args):
                return subprocess.run([script, *args], env=env, check=True,
                                      capture_output=True, text=True).stdout
            self.assertIn('Copiar', run('--seco'))
            self.assertFalse((Path(tmp)/'.local').exists())
            run()
            wrapper = Path(tmp)/'.local/bin/pao-vigia'
            lib = Path(tmp)/'.local/lib/pao-vigia/vigia.py'
            before = wrapper.read_bytes()
            r = subprocess.run([str(wrapper), '--help'], env=env, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            run()
            self.assertEqual(next(wrapper.parent.glob('pao-vigia.bak-*')).read_bytes(), before)
            run('--retirar')
            self.assertFalse(wrapper.exists())
            self.assertFalse(lib.exists())
            self.assertEqual(next(wrapper.parent.glob('pao-vigia.retirado-*')).read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
