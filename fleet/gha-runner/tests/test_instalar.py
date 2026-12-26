import os
from pathlib import Path
import plistlib
import subprocess
import tarfile
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'instalar.sh'
PLIST_PUEUED = SCRIPT.parents[1] / 'pueue-desk/launchagents/local.pao.pueue-mini.daemon.plist'
TOKEN = 'token-de-prueba'
RUTA = '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'

CONFIG = '''#!/bin/bash
{ printf 'args=%s\\n' "$*"; printf 'token=%s\\n' "$ACTIONS_RUNNER_INPUT_TOKEN"; printf 'path=%s\\n' "$PATH"; } >> "$FAKE_ROOT/config.log"
if [ "$1" = remove ]; then [ ! -e "$FAKE_ROOT/sin-registro" ] && rm .runner; else : > .runner; printf 'PREVIA=con espacios\\nOTRA=valor\\n' > .env; fi
'''
STUBS = {
    'uname': '#!/bin/bash\ncat "$FAKE_ROOT/uname"\n',
    'sleep': '#!/bin/bash\n',
    'curl': '#!/bin/bash\necho "$*" >> "$FAKE_ROOT/curl.log"\ncp "$FAKE_ROOT/paquete.tgz" "$3"\n',
    'shasum': '#!/bin/bash\ncat > "$FAKE_ROOT/shasum.in"\n[ ! -e "$FAKE_ROOT/sha-mal" ]\n',
    # Como launchd: un estado por Label, y no carga dos veces el mismo Label.
    'launchctl': '''#!/bin/bash
echo "$*" >> "$FAKE_ROOT/launchctl.log"
campo() { sed -n "s:.*<key>$1</key><string>\\(.*\\)</string>.*:\\1:p" "$2"; }
case "$1" in
  print) [ -e "$FAKE_ROOT/cargado-${2##*/}" ] ;;
  bootout) rm "$FAKE_ROOT/cargado-${2##*/}" ;;
  bootstrap)
    case "$3" in
      *hasito-noche.plist|*cuenta-salud.plist)
        case "$3" in
          *hasito-noche.plist) hook="$HOME/.local/lib/pao-gha-runner/solo-main.sh" carpeta=actions-runner-hasito-noche ;;
          *) hook="$HOME/.local/lib/pao-gha-runner/solo-main-cuenta-salud.sh" carpeta=actions-runner-cuenta-salud ;;
        esac
        [ -x "$hook" ] && grep -Fx "ACTIONS_RUNNER_HOOK_JOB_STARTED=$hook" "$HOME/$carpeta/.env" >/dev/null || exit 1 ;;
    esac
    label=$(campo Label "$3")
    [ ! -e "$FAKE_ROOT/cargado-$label" ] || exit 5
    : > "$FAKE_ROOT/cargado-$label"
    [ -e "$FAKE_ROOT/mudo" ] || echo 'Listening for Jobs' >> "$(campo StandardOutPath "$3")" ;;
esac
''',
}


class Instalador(unittest.TestCase):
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
        (self.fake / 'uname').write_text('Darwin arm64\n')
        origen = self.raiz / 'origen'
        (origen / 'bin').mkdir(parents=True)
        (origen / 'config.sh').write_text(CONFIG)
        (origen / 'config.sh').chmod(0o755)
        (origen / 'bin/runsvc.sh').write_text('#!/bin/bash\n# runsvc de prueba\n')
        with tarfile.open(self.fake / 'paquete.tgz', 'w:gz') as paquete:
            paquete.add(origen / 'config.sh', 'config.sh')
            paquete.add(origen / 'bin', 'bin')
        self.entorno = dict(os.environ, HOME=str(self.home), FAKE_ROOT=str(self.fake),
                            PATH=f"{stubs}:{os.environ['PATH']}", PAO_GHA_RUNNER_ESPERA='2')
        self.dir = self.home / 'actions-runner-jale-guard'
        self.plist = self.home / 'Library/LaunchAgents/local.pao.gha-runner-jale-guard.plist'

    def correr(self, *args, token=None, papel='guard'):
        return subprocess.run(['bash', str(SCRIPT), *args, *([papel] if papel else [])], env=self.entorno,
                              text=True, capture_output=True,
                              **({'input': token + '\n'} if token else {'stdin': subprocess.DEVNULL}))

    def cargado(self, servicio):
        return (self.fake / f'cargado-local.pao.gha-runner-{servicio}').exists()

    def leer(self, nombre):
        ruta = self.fake / nombre
        return ruta.read_text() if ruta.exists() else ''

    def test_instala_y_registra_con_el_token_fuera_de_argv(self):
        resultado = self.correr(token=TOKEN)
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('escuchando', resultado.stdout)
        registro = self.leer('config.log')
        self.assertIn('--url https://github.com/SEN-HASO/Jale', registro)
        self.assertIn('--name mini-jale-guard --labels jale-guard,jale-tren --work', registro)
        self.assertIn(f'token={TOKEN}\n', registro)
        self.assertIn(f'path={RUTA}\n', registro)
        self.assertNotIn(TOKEN, registro.splitlines()[0])
        self.assertNotIn(TOKEN, resultado.stdout + resultado.stderr)
        # La actualización del runner localiza el servicio por <raíz>/runsvc.sh.
        self.assertIn(f'<string>{self.dir}/runsvc.sh</string>', self.plist.read_text())
        # Misma clase de launchd que pueued: un trabajo de Jale no adelanta a las tareas de Pueue.
        runner, pueued = (plistlib.loads(p.read_bytes()) for p in (self.plist, PLIST_PUEUED))
        for clave in ('ProcessType', 'Nice'):
            self.assertEqual(runner[clave], pueued[clave])
        self.assertEqual((self.dir / 'runsvc.sh').read_text(), '#!/bin/bash\n# runsvc de prueba\n')
        self.assertTrue(os.access(self.dir / 'runsvc.sh', os.X_OK))
        self.assertIn(f'bootstrap gui/{os.getuid()} {self.plist}', self.leer('launchctl.log'))
        self.assertEqual(list(self.dir.glob('*.tar.gz')), [])

    def test_reinstalar_no_descarga_ni_registra_otra_vez(self):
        self.assertEqual(self.correr(token=TOKEN).returncode, 0)
        resultado = self.correr()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        # El arranque anterior ya dejó «Listening» en el log: sólo cuenta lo que escribe éste.
        (self.fake / 'mudo').touch()
        self.assertEqual(self.correr().returncode, 1)
        (self.fake / 'mudo').unlink()
        self.assertEqual(self.correr().returncode, 0)
        self.assertEqual(len(self.leer('curl.log').splitlines()), 1)
        self.assertEqual(self.leer('config.log').count('args='), 1)
        self.assertEqual(self.leer('launchctl.log').count('bootout'), 3)
        self.assertEqual(self.leer('launchctl.log').count('bootstrap'), 4)

    def test_reinstalar_no_anuncia_etiquetas_que_no_registro(self):
        nuevo = self.correr(token=TOKEN)
        self.assertEqual(nuevo.returncode, 0, nuevo.stderr)
        self.assertIn('Runner mini-jale-guard escuchando; etiqueta jale-guard,jale-tren\n', nuevo.stdout)
        otra = self.correr()
        self.assertEqual(otra.returncode, 0, otra.stderr)
        self.assertIn('Runner mini-jale-guard escuchando; ya estaba registrado', otra.stdout)
        self.assertNotIn('jale-tren', otra.stdout)
        self.assertNotIn('etiqueta jale-guard', otra.stdout)

    def test_un_paquete_alterado_no_se_extrae(self):
        (self.fake / 'sha-mal').touch()
        resultado = self.correr(token=TOKEN)
        self.assertEqual(resultado.returncode, 1)
        self.assertIn('sha256', resultado.stderr)
        self.assertIn('25a065af409ffa317ab4d5a3b614dd15fc9c40f2172bc1b35a1b1258e919a388', self.leer('shasum.in'))
        self.assertFalse((self.dir / 'config.sh').exists())
        self.assertEqual(self.leer('launchctl.log'), '')

    def test_sin_token_no_descarga(self):
        resultado = self.correr()
        self.assertEqual(resultado.returncode, 2)
        self.assertIn('token de registro', resultado.stderr)
        self.assertEqual(self.leer('curl.log'), '')

    def test_otro_sistema_no_instala(self):
        (self.fake / 'uname').write_text('Linux x86_64\n')
        resultado = self.correr(token=TOKEN)
        self.assertEqual(resultado.returncode, 1)
        self.assertIn('macOS arm64', resultado.stderr)
        self.assertEqual(self.leer('curl.log'), '')

    def test_seco_no_escribe(self):
        resultado = self.correr('--seco')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(sorted(p.name for p in self.fake.iterdir()), ['paquete.tgz', 'uname'])

    def test_un_runner_que_no_escucha_falla_con_la_ruta_del_log(self):
        (self.fake / 'mudo').touch()
        resultado = self.correr(token=TOKEN)
        self.assertEqual(resultado.returncode, 1)
        self.assertIn('pao-gha-runner-jale-guard.log', resultado.stderr)

    def test_retirar_da_de_baja_y_conserva_los_archivos(self):
        self.assertEqual(self.correr(token=TOKEN).returncode, 0)
        resultado = self.correr('--retirar', token='token-de-retiro')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('args=remove\ntoken=token-de-retiro\n', self.leer('config.log'))
        self.assertFalse(self.cargado('jale-guard'))
        self.assertFalse(self.dir.exists())
        self.assertFalse(self.plist.exists())
        self.assertEqual(len(list(self.home.glob('actions-runner-jale-guard.retirado-*'))), 1)
        self.assertEqual(len(list(self.plist.parent.glob('*.plist.retirado-*'))), 1)

    def test_retirar_termina_aunque_github_ya_no_tenga_el_registro(self):
        self.assertEqual(self.correr(token=TOKEN).returncode, 0)
        (self.fake / 'sin-registro').touch()
        resultado = self.correr('--retirar', token='token-de-retiro')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('no confirmó la baja', resultado.stderr)
        self.assertFalse(self.dir.exists())
        (self.fake / 'sin-registro').unlink()
        self.assertEqual(self.correr(token=TOKEN).returncode, 0)
        self.assertIn('--replace', self.leer('config.log').splitlines()[-3])

    def test_retirar_sin_registro_local_avisa_que_github_puede_tenerlo(self):
        self.dir.mkdir()
        resultado = self.correr('--retirar')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('bórralo en GitHub', resultado.stderr)
        self.assertEqual(self.leer('config.log'), '')
        self.assertEqual(len(list(self.home.glob('actions-runner-jale-guard.retirado-*'))), 1)

    def test_retirar_sin_token_no_descarga_el_servicio(self):
        self.assertEqual(self.correr(token=TOKEN).returncode, 0)
        resultado = self.correr('--retirar')
        self.assertEqual(resultado.returncode, 2)
        self.assertTrue(self.cargado('jale-guard'))

    def test_cada_papel_tiene_su_registro_y_su_directorio(self):
        (self.fake / 'mudo').touch()
        self.assertEqual(self.correr(token=TOKEN, papel='datos').returncode, 1)
        self.assertIn('--name mini-jale-datos --labels jale-datos --work', self.leer('config.log'))
        self.assertTrue((self.home / 'actions-runner-jale-datos/.runner').exists())
        self.assertFalse(self.dir.exists())

    def test_el_segundo_guard_comparte_la_etiqueta_y_tiene_registro_propio(self):
        resultado = self.correr('--seco', papel='guard-2')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(resultado.stdout,
            f'Descargar actions-runner-osx-arm64-2.338.2.tar.gz, comprobar su sha256 y extraerlo en {self.home}/actions-runner-jale-guard-2\n'
            'Registrar mini-jale-guard-2 en https://github.com/SEN-HASO/Jale con la etiqueta jale-guard,jale-tren\n'
            f'Escribir {self.home}/Library/LaunchAgents/local.pao.gha-runner-jale-guard-2.plist y cargarlo en gui/{os.getuid()}\n')
        self.assertEqual(self.correr(token=TOKEN, papel='guard-2').returncode, 0)
        self.assertIn('--name mini-jale-guard-2 --labels jale-guard,jale-tren --work', self.leer('config.log'))
        self.assertTrue((self.home / 'actions-runner-jale-guard-2/.runner').exists())
        self.assertTrue((self.home / 'Library/LaunchAgents/local.pao.gha-runner-jale-guard-2.plist').exists())
        self.assertFalse(self.dir.exists())
        self.assertFalse(self.plist.exists())

    def test_el_runner_del_tren_solo_lleva_su_etiqueta_y_tiene_registro_propio(self):
        # Sin jale-guard: los trabajos de los PR no pueden tomarlo.
        resultado = self.correr('--seco', papel='tren')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(resultado.stdout,
            f'Descargar actions-runner-osx-arm64-2.338.2.tar.gz, comprobar su sha256 y extraerlo en {self.home}/actions-runner-jale-tren\n'
            'Registrar mini-jale-tren en https://github.com/SEN-HASO/Jale con la etiqueta jale-tren\n'
            f'Escribir {self.home}/Library/LaunchAgents/local.pao.gha-runner-jale-tren.plist y cargarlo en gui/{os.getuid()}\n')
        self.assertEqual(self.correr(token=TOKEN, papel='tren').returncode, 0)
        self.assertIn('--name mini-jale-tren --labels jale-tren --work', self.leer('config.log'))
        self.assertTrue((self.home / 'actions-runner-jale-tren/.runner').exists())
        self.assertTrue(self.cargado('jale-tren'))
        self.assertFalse(self.dir.exists())
        self.assertFalse(self.plist.exists())

    def test_los_dos_guard_tambien_atienden_al_tren(self):
        # Si el runner del tren está ocupado o caído, un candidato cae en un guard.
        for papel in ('guard', 'guard-2'):
            with self.subTest(papel=papel):
                self.assertEqual(self.correr(token=TOKEN, papel=papel).returncode, 0)
                self.assertIn(f'--name mini-jale-{papel} --labels jale-guard,jale-tren --work', self.leer('config.log'))

    def test_los_dos_guard_conviven_y_cada_uno_se_reinstala_y_se_retira_solo(self):
        dir2 = self.home / 'actions-runner-jale-guard-2'
        plist2 = self.plist.with_name('local.pao.gha-runner-jale-guard-2.plist')
        self.assertEqual(self.correr(token=TOKEN).returncode, 0)
        resultado = self.correr(token=TOKEN, papel='guard-2')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertTrue(self.cargado('jale-guard'))
        self.assertTrue(self.cargado('jale-guard-2'))
        # Todo campo del plist que nombra el servicio, la carpeta o el log es el de guard-2.
        self.assertIn('<key>Label</key><string>local.pao.gha-runner-jale-guard-2</string>', plist2.read_text())
        self.assertEqual(plist2.read_text(), self.plist.read_text().replace('jale-guard', 'jale-guard-2'))
        self.assertEqual(self.plist.read_text().count('jale-guard'), 5)
        # Reinstalar uno reinicia sólo su servicio y no vuelve a registrar a ninguno.
        self.assertEqual(self.correr(papel='guard-2').returncode, 0)
        self.assertEqual(self.correr().returncode, 0)
        self.assertEqual(self.leer('config.log').count('args='), 2)
        prefijo = f'bootout gui/{os.getuid()}/local.pao.gha-runner-jale-'
        self.assertEqual([linea for linea in self.leer('launchctl.log').splitlines() if linea.startswith('bootout')],
                         [prefijo + 'guard-2', prefijo + 'guard'])
        self.assertTrue(self.cargado('jale-guard'))
        self.assertTrue(self.cargado('jale-guard-2'))
        # Retirar guard-2 deja a guard cargado y con sus archivos.
        resultado = self.correr('--retirar', token='token-de-retiro', papel='guard-2')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse(self.cargado('jale-guard-2'))
        self.assertFalse(dir2.exists())
        self.assertFalse(plist2.exists())
        self.assertTrue(self.cargado('jale-guard'))
        self.assertTrue((self.dir / '.runner').exists())
        self.assertTrue(self.plist.exists())
        # Y al revés: retirar guard deja a guard-2.
        self.assertEqual(self.correr(token=TOKEN, papel='guard-2').returncode, 0)
        resultado = self.correr('--retirar', token='token-de-retiro')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse(self.cargado('jale-guard'))
        self.assertFalse(self.dir.exists())
        self.assertFalse(self.plist.exists())
        self.assertTrue(self.cargado('jale-guard-2'))
        self.assertTrue((dir2 / '.runner').exists())
        self.assertTrue(plist2.exists())
        self.assertEqual(len(list(self.home.glob('actions-runner-jale-guard.retirado-*'))), 1)
        self.assertEqual(len(list(self.home.glob('actions-runner-jale-guard-2.retirado-*'))), 1)

    def test_jale_conserva_su_salida_seca_y_no_recibe_hook(self):
        for papel, etiqueta in (('guard', 'jale-guard,jale-tren'), ('datos', 'jale-datos')):
            with self.subTest(papel=papel):
                resultado = self.correr('--seco', papel=papel)
                self.assertEqual(resultado.returncode, 0, resultado.stderr)
                self.assertEqual(resultado.stdout,
                    f'Descargar actions-runner-osx-arm64-2.338.2.tar.gz, comprobar su sha256 y extraerlo en {self.home}/actions-runner-jale-{papel}\n'
                    f'Registrar mini-jale-{papel} en https://github.com/SEN-HASO/Jale con la etiqueta {etiqueta}\n'
                    f'Escribir {self.home}/Library/LaunchAgents/local.pao.gha-runner-jale-{papel}.plist y cargarlo en gui/{os.getuid()}\n')
                self.assertEqual(self.correr(token=TOKEN, papel=papel).returncode, 0)
                env = self.home / f'actions-runner-jale-{papel}/.env'
                self.assertEqual(env.read_text(), 'PREVIA=con espacios\nOTRA=valor\n')
                self.assertFalse((self.home / '.local/lib/pao-gha-runner').exists())

    def test_hasito_instala_hook_y_conserva_env_al_reinstalar(self):
        resultado = self.correr(token=TOKEN, papel='hasito-noche')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        registro = self.leer('config.log')
        self.assertIn('--url https://github.com/SEN-HASO/Hasito', registro)
        self.assertIn('--name mini-hasito-noche --labels hasito-noche', registro)
        self.assertIn(f'token={TOKEN}\n', registro)
        self.assertNotIn(TOKEN, registro.splitlines()[0])
        self.assertNotIn(TOKEN, resultado.stdout + resultado.stderr)
        hook = self.home / '.local/lib/pao-gha-runner/solo-main.sh'
        self.assertEqual(hook.read_bytes(), SCRIPT.with_name('solo-main.sh').read_bytes())
        self.assertEqual(hook.stat().st_mode & 0o777, 0o755)
        env = self.home / 'actions-runner-hasito-noche/.env'
        self.assertEqual(self.correr(papel='hasito-noche').returncode, 0)
        self.assertEqual(env.read_text(),
                         f'PREVIA=con espacios\nOTRA=valor\nACTIONS_RUNNER_HOOK_JOB_STARTED={hook}\n')
        plist = self.home / 'Library/LaunchAgents/local.pao.gha-runner-hasito-noche.plist'
        self.assertIn(f'{self.home}/actions-runner-hasito-noche/runsvc.sh', plist.read_text())
        self.assertIn(f'{self.home}/Library/Logs/pao-gha-runner-hasito-noche.log', plist.read_text())

    def test_hasito_seco_anuncia_hook_sin_escribir(self):
        resultado = self.correr('--seco', papel='hasito-noche')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('Copiar solo-main.sh con modo 0755', resultado.stdout)
        self.assertIn('ACTIONS_RUNNER_HOOK_JOB_STARTED=', resultado.stdout)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_hasito_no_arranca_si_no_puede_copiar_hook(self):
        (self.home / '.local').write_text('impide crear el directorio')
        resultado = self.correr(token=TOKEN, papel='hasito-noche')
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('no se pudo instalar el hook', resultado.stderr)
        self.assertNotIn('bootstrap', self.leer('launchctl.log'))

    def test_hasito_no_arranca_si_el_destino_del_hook_es_directorio(self):
        hook = self.home / '.local/lib/pao-gha-runner/solo-main.sh'
        hook.mkdir(parents=True)
        resultado = self.correr(token=TOKEN, papel='hasito-noche')
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('no se pudo instalar el hook', resultado.stderr)
        self.assertNotIn('bootstrap', self.leer('launchctl.log'))

    def test_hasito_no_arranca_si_no_puede_escribir_env(self):
        self.assertEqual(self.correr(token=TOKEN, papel='hasito-noche').returncode, 0)
        env = self.home / 'actions-runner-hasito-noche/.env'
        env.rename(env.with_name('.env.anterior'))
        env.mkdir()
        resultado = self.correr(papel='hasito-noche')
        self.assertNotEqual(resultado.returncode, 0)
        self.assertEqual(self.leer('launchctl.log').count('bootstrap'), 1)

    def test_hasito_retirar_renombra_hook_runner_y_plist(self):
        self.assertEqual(self.correr(token=TOKEN, papel='hasito-noche').returncode, 0)
        hook = self.home / '.local/lib/pao-gha-runner/solo-main.sh'
        contenido = hook.read_bytes()
        resultado = self.correr('--retirar', token=TOKEN, papel='hasito-noche')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertFalse(hook.exists())
        retirados = list(hook.parent.glob('solo-main.sh.retirado-*'))
        self.assertEqual(len(retirados), 1)
        self.assertEqual(retirados[0].read_bytes(), contenido)
        self.assertEqual(len(list(self.home.glob('actions-runner-hasito-noche.retirado-*'))), 1)
        self.assertEqual(len(list((self.home / 'Library/LaunchAgents').glob(
            'local.pao.gha-runner-hasito-noche.plist.retirado-*'))), 1)
        self.assertFalse(self.cargado('hasito-noche'))

    def test_cuenta_salud_seco_anuncia_su_registro_y_su_hook(self):
        resultado = self.correr('--seco', papel='cuenta-salud')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        carpeta = f'{self.home}/actions-runner-cuenta-salud'
        hook = f'{self.home}/.local/lib/pao-gha-runner/solo-main-cuenta-salud.sh'
        self.assertEqual(resultado.stdout,
            f'Descargar actions-runner-osx-arm64-2.338.2.tar.gz, comprobar su sha256 y extraerlo en {carpeta}\n'
            'Registrar mini-cuenta-salud en https://github.com/SEN-HASO/sen-plataforma con la etiqueta cuenta-salud\n'
            f'Copiar solo-main.sh con modo 0755 en {hook} de forma atómica\n'
            f'Conservar {carpeta}/.env y escribir ACTIONS_RUNNER_HOOK_JOB_STARTED={hook} sin duplicados\n'
            f'Escribir {self.home}/Library/LaunchAgents/local.pao.gha-runner-cuenta-salud.plist y cargarlo en gui/{os.getuid()}\n')
        self.assertEqual(list(self.home.iterdir()), [])

    def test_cuenta_salud_instala_con_su_propio_hook(self):
        resultado = self.correr(token=TOKEN, papel='cuenta-salud')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        registro = self.leer('config.log')
        self.assertIn('--url https://github.com/SEN-HASO/sen-plataforma', registro)
        self.assertIn('--name mini-cuenta-salud --labels cuenta-salud --work', registro)
        self.assertNotIn(TOKEN, registro.splitlines()[0])
        hook = self.home / '.local/lib/pao-gha-runner/solo-main-cuenta-salud.sh'
        self.assertEqual(hook.read_bytes(), SCRIPT.with_name('solo-main.sh').read_bytes())
        self.assertEqual(hook.stat().st_mode & 0o777, 0o755)
        self.assertFalse(hook.with_name('solo-main.sh').exists())
        self.assertIn(f'ACTIONS_RUNNER_HOOK_JOB_STARTED={hook}\n',
                      (self.home / 'actions-runner-cuenta-salud/.env').read_text())
        plist = self.home / 'Library/LaunchAgents/local.pao.gha-runner-cuenta-salud.plist'
        self.assertIn(f'{self.home}/actions-runner-cuenta-salud/runsvc.sh', plist.read_text())
        self.assertIn(f'{self.home}/Library/Logs/pao-gha-runner-cuenta-salud.log', plist.read_text())
        self.assertTrue(self.cargado('cuenta-salud'))

    def test_retirar_un_runner_con_hook_deja_intacto_el_del_otro(self):
        hooks = {'hasito-noche': self.home / '.local/lib/pao-gha-runner/solo-main.sh',
                 'cuenta-salud': self.home / '.local/lib/pao-gha-runner/solo-main-cuenta-salud.sh'}
        for retirado, otro in (('cuenta-salud', 'hasito-noche'), ('hasito-noche', 'cuenta-salud')):
            with self.subTest(retirado=retirado):
                for papel in hooks:
                    self.assertEqual(self.correr(token=TOKEN, papel=papel).returncode, 0)
                contenido = hooks[otro].read_bytes()
                resultado = self.correr('--retirar', token=TOKEN, papel=retirado)
                self.assertEqual(resultado.returncode, 0, resultado.stderr)
                self.assertFalse(hooks[retirado].exists())
                self.assertEqual(hooks[otro].read_bytes(), contenido)
                self.assertTrue(self.cargado(otro))
                self.assertIn(f'ACTIONS_RUNNER_HOOK_JOB_STARTED={hooks[otro]}\n',
                              (self.home / f'actions-runner-{otro}/.env').read_text())

    def test_argumentos_invalidos(self):
        for args in (['--otro', 'guard'], ['--seco', '--retirar', 'guard'], ['guard', 'datos'], ['otro'], []):
            resultado = subprocess.run(['bash', str(SCRIPT), *args], env=self.entorno, text=True,
                                       capture_output=True, stdin=subprocess.DEVNULL)
            self.assertEqual(resultado.returncode, 2, args)
            self.assertEqual(list(self.home.iterdir()), [], args)


if __name__ == '__main__':
    unittest.main()
