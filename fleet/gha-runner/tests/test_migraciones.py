import shutil
import unittest

import test_hasito_ci as linux
import test_instalar as base

TOKEN = base.TOKEN
SYSTEMCTL = linux.SYSTEMCTL.replace('hasito-ci.log', 'migraciones.log')
GIT = '#!/bin/bash\n[ "$1" = --version ] && echo "git version %s"\n'


class Migraciones(unittest.TestCase):
    setUp = base.Instalador.setUp
    correr = base.Instalador.correr
    leer = base.Instalador.leer
    hay_servicio_cargado = linux.HasitoCI.hay_servicio_cargado

    def preparar(self, sistema='Linux x86_64', git='2.51.3'):
        linux.HasitoCI.preparar(self, sistema)
        (self.raiz / 'stubs/systemctl').write_text(SYSTEMCTL)
        self.dir = self.home / 'actions-runner-jale-migraciones'
        self.servicio = self.home / '.config/systemd/user/local.pao.gha-runner-jale-migraciones.service'
        self.git = self.home / '.local/opt/git/bin'
        self.ruta = f'{self.git}:{linux.LINUX_PATH}'
        if git is not None:
            self.git.mkdir(parents=True)
            (self.git / 'git').write_text(GIT % git)
            (self.git / 'git').chmod(0o755)

    def instalar(self):
        return self.correr(token=TOKEN, papel='migraciones')

    def test_seco_en_el_desk_anuncia_el_registro_sin_escribir(self):
        self.preparar()
        antes = {p: p.read_bytes() for p in self.raiz.rglob('*') if p.is_file()}
        resultado = self.correr('--seco', papel='migraciones')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('actions-runner-linux-x64-2.338.2.tar.gz', resultado.stdout)
        self.assertIn('Registrar desk-jale-migraciones en https://github.com/SEN-HASO/Jale '
                      'con la etiqueta jale-migraciones', resultado.stdout)
        self.assertIn(str(self.servicio), resultado.stdout)
        self.assertNotIn('Prioridad de CPU', resultado.stdout)
        self.assertIn(f'Git 2.51 o posterior en {self.git}', resultado.stdout)
        self.assertIn(self.ruta, resultado.stdout)
        self.assertEqual(antes, {p: p.read_bytes() for p in self.raiz.rglob('*') if p.is_file()})
        self.assertEqual([p.name for p in self.home.iterdir()], ['.local'])

    def test_en_la_mini_no_instala_y_nombra_el_desk(self):
        self.preparar('Darwin arm64', git=None)
        for modo in ((), ('--seco',), ('--retirar',)):
            with self.subTest(modo=modo):
                resultado = self.correr(*modo, token=TOKEN, papel='migraciones')
                self.assertEqual(resultado.returncode, 1, resultado.stderr)
                self.assertIn('desk', resultado.stderr)
                self.assertNotIn('Mini', resultado.stderr)
                self.assertEqual(list(self.home.iterdir()), [])
                self.assertEqual(self.leer('curl.log'), '')

    def test_el_uso_nombra_el_papel(self):
        resultado = self.correr(papel='otro')
        self.assertEqual(resultado.returncode, 2)
        self.assertIn('|migraciones', resultado.stderr)

    def test_instala_en_el_desk_registra_en_jale_y_no_cede_cpu(self):
        self.preparar()
        resultado = self.instalar()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('--url https://github.com/SEN-HASO/Jale', self.leer('config.log'))
        self.assertIn('--name desk-jale-migraciones --labels jale-migraciones --work', self.leer('config.log'))
        # El Git propio va primero: actions/checkout y las pruebas de Jale usan el del PATH del runner.
        self.assertIn(f'path={self.ruta}\n', self.leer('config.log'))
        self.assertTrue(self.hay_servicio_cargado())
        self.assertEqual((self.dir / '.path').read_text(), self.ruta + '\n')
        self.assertIn('Listening for Jobs',
                      (self.home / '.local/state/pao-gha-runner/migraciones.log').read_text())
        unidad = self.servicio.read_text()
        for linea in (f'Environment="PATH={self.ruta}"', f'ExecStart="{self.dir}/runsvc.sh"',
                      'Restart=always', 'KillMode=control-group', 'WantedBy=default.target'):
            self.assertIn(linea, unidad)
        for ajena in ('Nice=', 'CPUWeight=', 'Hasito', 'HOOK_JOB_STARTED'):
            self.assertNotIn(ajena, unidad)
        self.assertFalse((self.home / '.local/lib/pao-gha-runner').exists())
        self.assertNotIn(TOKEN, resultado.stdout + resultado.stderr)
        for archivo in self.raiz.rglob('*'):
            if archivo.is_file():
                self.assertNotIn(TOKEN.encode(), archivo.read_bytes(), archivo)

    def test_sin_git_reciente_no_registra_y_nombra_el_guion(self):
        for git in (None, '2.43.0', '2.50.9', '1.99.0', 'desconocida', ''):
            with self.subTest(git=git):
                self.setUp()
                self.preparar(git=git)
                resultado = self.instalar()
                self.assertEqual(resultado.returncode, 1, resultado.stderr)
                self.assertIn(f'Git 2.51 o posterior en {self.git}', resultado.stderr)
                self.assertIn('git-desk.sh', resultado.stderr)
                self.assertEqual(self.leer('curl.log'), '')
                self.assertEqual(self.leer('config.log'), '')
                self.assertFalse(self.hay_servicio_cargado())
                self.assertFalse(self.dir.exists())
                self.assertFalse(self.servicio.exists())

    def test_acepta_un_git_igual_o_posterior_al_minimo(self):
        for git in ('2.51.0', '2.52.1', '2.100.0', '3.0.0'):
            with self.subTest(git=git):
                self.setUp()
                self.preparar(git=git)
                resultado = self.instalar()
                self.assertEqual(resultado.returncode, 0, resultado.stderr)
                self.assertTrue(self.hay_servicio_cargado())

    def test_retirar_no_pide_el_git(self):
        self.preparar()
        self.assertEqual(self.instalar().returncode, 0)
        shutil.rmtree(self.home / '.local/opt')
        resultado = self.correr('--retirar', token=TOKEN, papel='migraciones')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse(self.hay_servicio_cargado())
        self.assertFalse(self.dir.exists())

    def test_reinstalar_no_descarga_ni_registra_otra_vez(self):
        self.preparar()
        self.assertEqual(self.instalar().returncode, 0)
        descarga, registro = self.leer('curl.log'), self.leer('config.log')
        resultado = self.correr(papel='migraciones')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(self.leer('curl.log'), descarga)
        self.assertEqual(self.leer('config.log'), registro)
        self.assertTrue(self.hay_servicio_cargado())

    def test_retirar_da_de_baja_y_conserva_los_archivos(self):
        self.preparar()
        self.assertEqual(self.instalar().returncode, 0)
        contenido = self.servicio.read_bytes()
        (self.dir / 'evidencia').write_text('conservar')
        resultado = self.correr('--retirar', token=TOKEN, papel='migraciones')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('args=remove', self.leer('config.log'))
        self.assertIn('--user disable', self.leer('systemctl.log'))
        self.assertFalse(self.hay_servicio_cargado())
        self.assertFalse(self.dir.exists())
        self.assertFalse(self.servicio.exists())
        retirados = list(self.home.glob('actions-runner-jale-migraciones.retirado-*'))
        self.assertEqual(len(retirados), 1)
        self.assertEqual((retirados[0] / 'evidencia').read_text(), 'conservar')
        unidades = list(self.servicio.parent.glob(self.servicio.name + '.retirado-*'))
        self.assertEqual(len(unidades), 1)
        self.assertEqual(unidades[0].read_bytes(), contenido)

    def test_el_ci_de_hasito_conserva_su_unidad_y_no_pide_el_git(self):
        linux.HasitoCI.preparar(self, 'Linux x86_64')
        self.assertEqual(self.correr(token=TOKEN, papel='hasito-ci').returncode, 0)
        unidad = self.servicio.read_text()
        self.assertIn('Description=Runner de CI de Hasito\n', unidad)
        self.assertIn('Environment="PATH=%s"\nNice=10\nCPUWeight=10\nRestart=always\n' % linux.LINUX_PATH, unidad)


if __name__ == '__main__':
    unittest.main()
