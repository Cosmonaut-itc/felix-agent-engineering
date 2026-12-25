"""Los guiones reales en un HOME temporal, con pueue, systemctl y PowerShell falsos."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

FUENTE = Path(__file__).resolve().parents[1]
VIEJO = time.time() - 7 * 3600


class Base(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.casa = Path(temporal.name).resolve() / 'casa'
        self.falsos = self.casa.parent / 'falsos'
        self.falsos.mkdir()
        (self.casa / '.local/state').mkdir(parents=True)
        (self.casa / '.local/bin').mkdir()
        self.env = dict(HOME=str(self.casa), PATH=f"{self.falsos}{os.pathsep}{os.environ['PATH']}")

    def falso(self, ruta, cuerpo):
        ruta.write_text('#!/bin/sh\n' + cuerpo)
        ruta.chmod(0o755)

    def registro(self):
        ruta = self.casa / '.local/state/limpieza-remote-run.log'
        return ruta.read_text() if ruta.exists() else ''

    def correr(self, guion, **env):
        return subprocess.run(['bash', str(FUENTE / guion)], env=dict(self.env, **env),
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


@unittest.skipUnless(sys.platform == 'linux', 'usa /proc y las herramientas de GNU')
class Copias(Base):
    def setUp(self):
        super().setUp()
        self.remoto = self.casa / 'remote-run'
        self.work, self.runs = self.remoto / 'work', self.remoto / 'runs'
        self.work.mkdir(parents=True)
        self.runs.mkdir()
        self.cola()

    def cola(self, *rutas):
        tareas = {str(i): dict(status=estado, path=str(ruta)) for i, (estado, ruta) in enumerate(rutas)}
        (self.casa / 'cola.json').write_text(json.dumps(dict(tasks=tareas)))
        self.falso(self.casa / '.local/bin/pueue', 'cat "$HOME/cola.json"\n')

    def copia(self, nombre, archivos=3, edad=VIEJO, padre=None):
        raiz = (padre or self.work) / nombre
        (raiz / 'src/hondo').mkdir(parents=True)
        for i in range(archivos):
            (raiz / 'src/hondo' / f'archivo con espacio {i}').write_text('x')
        for ruta in (raiz / 'src/hondo', raiz / 'src', raiz):
            os.utime(ruta, (edad, edad))
        return raiz

    def corrida(self, copia, dia=None, termino=False):
        """La copia queda ligada a una corrida del día dado."""
        corrida = (dia or time.strftime('%Y%m%d', time.gmtime())) + '-000000-' + copia.name
        (self.runs / corrida).mkdir()
        (self.runs / corrida / 'meta').write_text(f'mirror=remote-run/work/{copia.name}\n')
        if termino:
            (self.runs / corrida / 'exit').write_text('0')
        (copia / '.remote-run.lock').write_text(corrida)
        os.utime(copia / '.remote-run.lock', (VIEJO, VIEJO))
        os.utime(copia, (VIEJO, VIEJO))
        return self.runs / corrida

    def quedan(self):
        return sorted(p.name for p in self.work.iterdir())

    def limpiar(self, codigo=0, **env):
        r = self.correr('limpieza-remote-run.sh', **env)
        self.assertEqual(r.returncode, codigo, r.stderr)

    def test_borra_solo_las_viejas_que_nadie_usa(self):
        self.copia('vieja')
        self.corrida(self.copia('terminada'), termino=True)
        self.copia('reciente', edad=time.time() - 5 * 3600)
        self.corrida(self.copia('sin-exit'))
        self.corrida(self.copia('sin-exit-hace-un-mes'), dia='20200101')
        en_cola = self.corrida(self.copia('en-cola'), termino=True)
        self.cola(({'Queued': {}}, en_cola))
        vivo = subprocess.Popen([sys.executable, '-c', 'input()'], cwd=self.copia('con-proceso') / 'src',
                                stdin=subprocess.PIPE)
        self.addCleanup(vivo.communicate, b'\n')
        self.limpiar()
        self.assertEqual(self.quedan(), ['con-proceso', 'en-cola', 'reciente', 'sin-exit'])
        self.assertEqual(list(self.remoto.glob('.borrando-*')), [])
        self.assertIn('modo=borrar borradas=3 conservadas=4', self.registro())

    def test_borra_en_tandas_con_pausa(self):
        self.copia('grande', archivos=1200)
        inicio = time.monotonic()
        self.limpiar(PAUSA='1')
        self.assertGreaterEqual(time.monotonic() - inicio, 2)
        self.assertEqual(self.quedan(), [])

    def test_no_sigue_una_carpeta_cambiada_por_un_enlace_a_mitad(self):
        fuera = self.copia('fuera', archivos=1200, padre=self.casa) / 'src/hondo'
        self.copia('vieja', archivos=1200)
        self.env['PAUSA'] = '2'
        limpieza = threading.Thread(target=self.limpiar)
        limpieza.start()
        self.addCleanup(limpieza.join)
        limite = time.monotonic() + 30
        hondo = None
        while time.monotonic() < limite:
            hondo = next(self.remoto.glob('.borrando-*/vieja/src/hondo'), None)
            if hondo and len(list(hondo.iterdir())) == 700:
                break
            time.sleep(0.05)
        else:
            self.fail('no vi la primera pausa')
        hondo.rename(hondo.with_name('movida'))
        hondo.symlink_to(fuera)
        limpieza.join()
        self.assertEqual(len(list(fuera.iterdir())), 1200)
        self.assertEqual(list(self.remoto.glob('.borrando-*')), [])

    def test_no_sale_de_la_copia_por_un_enlace(self):
        fuera = self.copia('fuera', padre=self.casa)
        copia = self.copia('vieja')
        (copia / 'src/hondo/enlace').symlink_to(fuera)
        os.utime(copia / 'src/hondo', (VIEJO, VIEJO))
        self.limpiar()
        self.assertEqual(self.quedan(), [])
        self.assertEqual(len(list((fuera / 'src/hondo').iterdir())), 3)

    def test_termina_lo_que_dejo_una_pasada_cortada(self):
        resto = self.copia('copia', padre=self.remoto / '.borrando-20260101T000000Z').parent
        self.limpiar()
        self.assertFalse(resto.exists())

    def test_sin_pueue_no_borra(self):
        self.copia('vieja')
        for cuerpo in ('exit 1\n', 'echo no-es-json\n'):
            self.falso(self.casa / '.local/bin/pueue', cuerpo)
            self.limpiar(codigo=1)
        self.assertEqual(self.quedan(), ['vieja'])

    def test_en_ensayo_solo_cuenta(self):
        self.copia('vieja')
        self.limpiar(MODO='ensayo')
        self.assertEqual(self.quedan(), ['vieja'])
        self.assertIn('modo=ensayo borradas=1', self.registro())


@unittest.skipUnless(sys.platform == 'linux', 'usa iconv y base64 de GNU')
class LanzadorAndroid(Base):
    def setUp(self):
        super().setUp()
        self.ps = self.falsos / 'powershell'
        self.falso(self.ps, 'for a; do u=$a; done; echo "$u" > "$HOME/guion"\n'
                            'printf "ruido\\r\\nandroid borrados=2 gib=1.5 en_uso=0 recientes=0\\r\\n"\n')

    def test_manda_el_guion_entero_y_anota_el_resultado(self):
        r = self.correr('temporales-android.sh', PS=str(self.ps))
        self.assertEqual(r.returncode, 0, r.stderr)
        enviado = base64.b64decode((self.casa / 'guion').read_text()).decode('utf-16-le')
        self.assertEqual(enviado, (FUENTE / 'temporales-android.ps1').read_text(encoding='utf-8'))
        self.assertTrue(self.registro().endswith('Z android borrados=2 gib=1.5 en_uso=0 recientes=0\n'))

    def test_apagado_no_llama_a_windows(self):
        estado = self.casa / '.local/state/pao/limpieza-desk'
        estado.mkdir(parents=True)
        (estado / 'android.off').touch()
        self.assertEqual(self.correr('temporales-android.sh', PS=str(self.ps)).returncode, 0)
        self.assertFalse((self.casa / 'guion').exists())

    def test_windows_sin_respuesta_queda_anotado(self):
        self.falso(self.ps, 'exit 1\n')
        self.assertEqual(self.correr('temporales-android.sh', PS=str(self.ps)).returncode, 1)
        self.assertIn('Windows no respondió', self.registro())


@unittest.skipUnless(os.name == 'nt', 'prueba el borrado en Windows')
class BorradoAndroid(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.carpeta = Path(temporal.name) / 'AndroidEmulator'
        self.carpeta.mkdir()

    def archivo(self, nombre, edad=VIEJO):
        ruta = self.carpeta / nombre
        ruta.parent.mkdir(exist_ok=True)
        ruta.write_bytes(b'x' * 10)
        os.utime(ruta, (edad, edad))
        return ruta

    def limpiar(self):
        r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
                            str(FUENTE / 'temporales-android.ps1'), '-Carpeta', str(self.carpeta)],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def quedan(self):
        return sorted(p.relative_to(self.carpeta).as_posix() for p in self.carpeta.rglob('*') if p.is_file())

    def test_borra_solo_los_viejos_que_nadie_tiene_abiertos(self):
        self.archivo('TMP1.qcow2')
        en_uso = self.archivo('TMP2.qcow2')
        self.archivo('TMP3.qcow2', edad=time.time() - 5 * 3600)
        ajenos = ['TMP4.qcow2.bak', 'TMP5.tmp', 'otro.qcow2', 'sub/TMP6.qcow2']
        for nombre in ajenos:
            self.archivo(nombre)
        with en_uso.open('rb'):
            self.assertRegex(self.limpiar(), r'^android borrados=1 gib=\S+ en_uso=1 recientes=1$')
            self.assertEqual(self.quedan(), sorted(['TMP2.qcow2', 'TMP3.qcow2', *ajenos]))
        self.assertIn('borrados=1', self.limpiar())
        self.assertEqual(self.quedan(), sorted(['TMP3.qcow2', *ajenos]))

    def test_sin_carpeta_no_falla(self):
        self.carpeta.rmdir()
        self.assertIn('borrados=0', self.limpiar())


@unittest.skipIf(os.name == 'nt', 'corre en el desk')
class Instalador(Base):
    def setUp(self):
        super().setUp()
        self.env.update(GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='p', GIT_AUTHOR_EMAIL='p@example.com',
                        GIT_COMMITTER_NAME='p', GIT_COMMITTER_EMAIL='p@example.com')
        self.falso(self.falsos / 'systemctl', 'echo "$*" >> "$HOME/ordenes"\n')
        self.clon = self.casa.parent / 'clon'
        origen = self.casa.parent / 'origen.git'
        self.git('init', '-q', '--bare', '-b', 'main', origen)
        self.git('clone', '-q', origen, self.clon)
        self.carpeta = self.clon / 'scripts/hosts/limpieza-desk'
        shutil.copytree(FUENTE, self.carpeta, ignore=shutil.ignore_patterns('tests', '__pycache__'))
        self.git('-C', self.clon, 'add', '.')
        self.git('-C', self.clon, 'commit', '-qm', 'x')
        self.git('-C', self.clon, 'push', '-q', 'origin', 'HEAD:main')

    def git(self, *args):
        subprocess.run(['git', *map(str, args)], env=self.env, check=True, capture_output=True)

    def instalar(self):
        return subprocess.run([str(self.carpeta / 'instalar.sh')], env=self.env,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def test_instala_lo_del_commit_y_guarda_lo_anterior(self):
        previo = self.casa / '.local/bin/limpieza-remote-run.sh'
        previo.write_text('anterior\n')
        (self.carpeta / 'limpieza-remote-run.sh').write_text('sin commitear\n')
        r = self.instalar()
        self.assertEqual(r.returncode, 0, r.stderr)
        instalados = [p for c in ('.local/bin', '.config/systemd/user') for p in (self.casa / c).iterdir()]
        self.assertEqual(len(instalados), 8)
        for ruta in instalados:
            self.assertEqual(ruta.read_bytes(), (FUENTE / ruta.name).read_bytes(), ruta.name)
        for unidad in (self.casa / '.config/systemd/user').glob('*.service'):
            for linea in unidad.read_text().splitlines():
                if linea.startswith('ExecStart='):
                    guion = Path(linea.split('=', 1)[1].lstrip('-').replace('%h', str(self.casa)))
                    self.assertTrue(os.access(guion, os.X_OK), guion)
        guardado, = (self.casa / '.local/state/pao/limpieza-desk').glob('anterior-*/*')
        self.assertEqual((guardado.name, guardado.read_text()), (previo.name, 'anterior\n'))
        self.assertIn('enable --now limpieza-remote-run.timer limpieza-docker.timer',
                      (self.casa / 'ordenes').read_text())

    def test_se_niega_con_un_commit_sin_publicar(self):
        self.git('-C', self.clon, 'commit', '-qm', 'local', '--allow-empty')
        r = self.instalar()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('origin/main', r.stderr)
        self.assertEqual(list((self.casa / '.local/bin').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
