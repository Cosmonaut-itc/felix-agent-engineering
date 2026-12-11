import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'git-desk.sh'
VERSION = '2.51.3'
STUBS = {
    'uname': '#!/bin/bash\ncat "$FAKE_ROOT/uname"\n',
    # Como el contenedor: registra su orden y entrega por stdout el tar del prefijo construido.
    'docker': '''#!/bin/bash
printf '%s\\n' "$*" >> "$FAKE_ROOT/docker.log"
[ ! -e "$FAKE_ROOT/docker-falla" ] || { head -c 512 /dev/zero; exit 3; }
tar -C "$FAKE_ROOT/prefijo" -cf - .
''',
    'ldd': '''#!/bin/bash
echo "	libz.so.1 => /lib/x86_64-linux-gnu/libz.so.1 (0x0)"
case "$1" in *"$(cat "$FAKE_ROOT/sin-biblioteca" 2>/dev/null || echo ninguno)") echo "	libcurl-gnutls.so.4 => not found" ;; esac
''',
}


class GitDesk(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name)
        self.home = self.raiz / 'home'
        self.fake = self.raiz / 'fake'
        stubs = self.raiz / 'stubs'
        for carpeta in (self.home, self.fake, stubs):
            carpeta.mkdir()
        for nombre, cuerpo in STUBS.items():
            (stubs / nombre).write_text(cuerpo)
            (stubs / nombre).chmod(0o755)
        (self.fake / 'uname').write_text('Linux x86_64\n')
        for binario in ('bin/git', 'libexec/git-core/git-remote-https'):
            ruta = self.fake / 'prefijo' / binario
            ruta.parent.mkdir(parents=True)
            ruta.write_text(f'#!/bin/bash\necho "git version {VERSION}"\n')
            ruta.chmod(0o755)
        self.entorno = dict(os.environ, HOME=str(self.home), FAKE_ROOT=str(self.fake),
                            PATH=f"{stubs}:{os.environ['PATH']}")
        self.opt = self.home / '.local/opt'

    def correr(self, *args):
        return subprocess.run(['bash', str(SCRIPT), *args], env=self.entorno, text=True,
                              capture_output=True, stdin=subprocess.DEVNULL)

    def leer(self, nombre):
        ruta = self.fake / nombre
        return ruta.read_text() if ruta.exists() else ''

    def assert_sin_instalar(self):
        self.assertEqual([p.name for p in self.opt.iterdir()] if self.opt.exists() else [], [])

    def test_construye_en_el_contenedor_y_apunta_el_enlace(self):
        resultado = self.correr()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(resultado.stdout, f'git version {VERSION}\n')
        self.assertEqual(sorted(p.name for p in self.opt.iterdir()), ['git', f'git-{VERSION}'])
        self.assertEqual(os.readlink(self.opt / 'git'), f'git-{VERSION}')
        self.assertTrue(os.access(self.opt / 'git/libexec/git-core/git-remote-https', os.X_OK))
        orden = self.leer('docker.log')
        self.assertIn('ubuntu:24.04', orden)
        # El prefijo de la construcción es la ruta final: Git la guarda en el binario.
        self.assertIn(f'prefijo={self.opt}/git-{VERSION}', orden)
        # La fuente se comprueba contra el sha256 fijado antes de compilar.
        self.assertRegex(orden, r'-e sha256=[0-9a-f]{64} ')
        self.assertLess(orden.index('sha256sum -c'), orden.index('make -C'))

    def test_repetir_no_vuelve_a_construir(self):
        self.assertEqual(self.correr().returncode, 0)
        (self.opt / 'git').unlink()
        resultado = self.correr()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(self.leer('docker.log').count('ubuntu:24.04'), 1)
        self.assertEqual(os.readlink(self.opt / 'git'), f'git-{VERSION}')

    def test_un_contenedor_fallido_no_deja_nada_instalado(self):
        (self.fake / 'docker-falla').touch()
        resultado = self.correr()
        self.assertNotEqual(resultado.returncode, 0)
        self.assert_sin_instalar()

    def test_una_biblioteca_ausente_en_el_host_no_instala_y_la_nombra(self):
        for binario in ('bin/git', 'libexec/git-core/git-remote-https'):
            with self.subTest(binario=binario):
                (self.fake / 'sin-biblioteca').write_text(binario)
                resultado = self.correr()
                self.assertEqual(resultado.returncode, 1, resultado.stderr)
                self.assertIn(binario, resultado.stderr)
                self.assertIn('libcurl-gnutls.so.4', resultado.stderr)
                self.assert_sin_instalar()

    def test_seco_anuncia_sin_escribir_ni_llamar_a_docker(self):
        resultado = self.correr('--seco')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn(f'Git {VERSION}', resultado.stdout)
        self.assertIn(f'{self.opt}/git-{VERSION}', resultado.stdout)
        self.assertEqual(self.leer('docker.log'), '')
        self.assertEqual(list(self.home.iterdir()), [])

    def test_fuera_del_desk_no_construye(self):
        (self.fake / 'uname').write_text('Darwin arm64\n')
        for modo in ((), ('--seco',)):
            with self.subTest(modo=modo):
                resultado = self.correr(*modo)
                self.assertEqual(resultado.returncode, 1, resultado.stderr)
                self.assertIn('desk', resultado.stderr)
                self.assertEqual(self.leer('docker.log'), '')
                self.assertEqual(list(self.home.iterdir()), [])

    def test_un_argumento_desconocido_es_error_de_uso(self):
        for args in (('--otro',), ('--seco', 'mas')):
            with self.subTest(args=args):
                resultado = self.correr(*args)
                self.assertEqual(resultado.returncode, 2, resultado.stderr)
                self.assertIn('Uso: git-desk.sh [--seco]', resultado.stderr)
                self.assertEqual(self.leer('docker.log'), '')


if __name__ == '__main__':
    unittest.main()
