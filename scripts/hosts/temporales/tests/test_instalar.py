"""Los instaladores con casa temporal, un origen propio y launchctl/systemctl falsos."""
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import unittest

FUENTE = Path(__file__).resolve().parents[1]
FALSO = '#!/bin/sh\necho "${0##*/} $*" >> "$HOME/ordenes"\n[ "$1" != print ]\n'


@unittest.skipIf(os.name == 'nt', 'corren en la Mini y en el desk')
class Instaladores(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        base = Path(temporal.name)
        self.casa, falsos, self.clon = base / 'casa', base / 'falsos', base / 'clon'
        self.casa.mkdir()
        falsos.mkdir()
        for nombre in ('launchctl', 'systemctl'):
            (falsos / nombre).write_text(FALSO)
            (falsos / nombre).chmod(0o755)
        self.env = dict(HOME=str(self.casa), PATH=f"{falsos}:{os.environ['PATH']}", GIT_CONFIG_NOSYSTEM='1',
                        GIT_AUTHOR_NAME='p', GIT_AUTHOR_EMAIL='p@example.com',
                        GIT_COMMITTER_NAME='p', GIT_COMMITTER_EMAIL='p@example.com')
        self.git('init', '-q', '--bare', '-b', 'main', base / 'origen.git')
        self.git('clone', '-q', base / 'origen.git', self.clon)
        self.carpeta = self.clon / 'scripts/hosts/temporales'
        shutil.copytree(FUENTE, self.carpeta, ignore=shutil.ignore_patterns('tests', '__pycache__'))
        self.publicar()

    def git(self, *args):
        r = subprocess.run(['git', *map(str, args)], env=self.env, check=True, capture_output=True, text=True)
        return r.stdout.strip()

    def publicar(self):
        self.git('-C', self.clon, 'add', '.')
        self.git('-C', self.clon, 'commit', '-qm', 'x')
        self.git('-C', self.clon, 'push', '-q', 'origin', 'HEAD:main')

    def instalar(self, cual):
        return subprocess.run(['bash', str(self.carpeta / f'instalar-{cual}.sh')], env=self.env,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def ordenes(self):
        ruta = self.casa / 'ordenes'
        return ruta.read_text() if ruta.exists() else ''

    def proteger(self):
        estado = self.casa / '.local/state/pao/temporales'
        estado.mkdir(parents=True)
        (estado / 'protegidos.txt').write_text('')

    def assert_nada_instalado(self):
        self.assertFalse((self.casa / '.local/share').exists())
        self.assertEqual(self.ordenes(), '')

    def test_mini_instala_lo_del_commit_sin_encender(self):
        self.proteger()
        for nombre in ('temporales.py', 'com.cosmonaut.temporales.plist'):
            (self.carpeta / nombre).write_text('cambio sin commitear\n')
        r = self.instalar('mini')
        self.assertEqual(r.returncode, 0, r.stderr)
        destino = self.casa / '.local/share/pao/temporales'
        self.assertEqual((destino / 'temporales.py').read_bytes(), (FUENTE / 'temporales.py').read_bytes())
        self.assertIn('sha=' + self.git('-C', self.clon, 'rev-parse', 'HEAD'), (destino / 'version').read_text())
        with open(self.casa / 'Library/LaunchAgents/com.cosmonaut.temporales.plist', 'rb') as f:
            plist = plistlib.load(f)
        self.assertEqual(plist['ProgramArguments'][-1], str(destino / 'temporales.py'))
        self.assertEqual(plist['StartInterval'], 3600)
        self.assertIn('launchctl bootstrap', self.ordenes())
        self.assertEqual(list(self.casa.rglob('encendido')), [])

    def test_mini_se_niega_sin_protegidos(self):
        r = self.instalar('mini')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('protegidos.txt', r.stderr)
        self.assert_nada_instalado()

    def test_se_niegan_con_un_commit_sin_publicar(self):
        self.proteger()
        self.git('-C', self.clon, 'commit', '-qm', 'local', '--allow-empty')
        for cual in ('mini', 'desk'):
            r = self.instalar(cual)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('origin/main', r.stderr)
        self.assert_nada_instalado()

    def test_desk_instala_y_activa_el_temporizador(self):
        for nombre in ('imagenes.py', 'imagenes-viejas.service', 'imagenes-viejas.timer'):
            (self.carpeta / nombre).write_text('cambio sin commitear\n')
        r = self.instalar('desk')
        self.assertEqual(r.returncode, 0, r.stderr)
        destino = self.casa / '.local/share/pao/imagenes'
        self.assertEqual((destino / 'imagenes.py').read_bytes(), (FUENTE / 'imagenes.py').read_bytes())
        unidades = self.casa / '.config/systemd/user'
        self.assertEqual(sorted(p.name for p in unidades.iterdir()),
                         ['imagenes-viejas.service', 'imagenes-viejas.timer'])
        for unidad in unidades.iterdir():
            self.assertEqual(unidad.read_bytes(), (FUENTE / unidad.name).read_bytes())
        self.assertIn('sha=', (destino / 'version').read_text())
        self.assertIn('systemctl --user enable --now imagenes-viejas.timer', self.ordenes())


if __name__ == '__main__':
    unittest.main()
