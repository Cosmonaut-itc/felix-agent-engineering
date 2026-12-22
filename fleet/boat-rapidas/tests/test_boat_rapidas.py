import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / 'boat_rapidas.py'
INSTALAR = SCRIPT.with_name('instalar.sh')
spec = importlib.util.spec_from_file_location('boat_rapidas', SCRIPT)
boat_rapidas = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boat_rapidas)
# Doble de scripts/mini/run.sh: anota cada llamada y responde según BOAT_DOBLE.
RUN = r'''#!/usr/bin/env bash
args=" $* "
entorno=$(sed -E 's/.* --entorno ([a-z]+) .*/\1/' <<<"$args")
evidencia=$(sed -E 's/.* --evidencia[ =]([^ ]+) .*/\1/' <<<"$args")
echo "$entorno host=${REMOTE_RUN_HOST:-} espera=${SEN_BOAT_ESPERAR:-} $*" >> "$LLAMADAS"
recibo() { mkdir -p "$evidencia/$1"; echo "$2" > "$evidencia/$1/recibo.json"; echo "$evidencia/$1"; }
registro() { printf '%s' "${REGISTRO-3 passed in 0.10s}" > "$evidencia/b/remoto.log"; printf '%s' "${GUION-pytest -q}" > "$evidencia/b/script.sh"; }
if [[ $entorno != boat ]]; then recibo desk '{"entorno":"desk"}'; exit "${DESK_RC:-0}"; fi
case $BOAT_DOBLE in
  verde) recibo b '{"run_id":"x","evidencia_completa":true}'; registro; exit 0 ;;
  sin_registro) recibo b '{"run_id":"x","evidencia_completa":true}'; exit 0 ;;
  rojo) recibo b '{"run_id":"x","evidencia_completa":true}'; registro; exit 1 ;;
  rojo75) recibo b '{"run_id":"x","evidencia_completa":true}'; exit 75 ;;
  sin_lugar) recibo b '{"run_id":null,"evidencia_completa":false,"error":"sin_lugar"}'; exit 75 ;;
  ambiguo) recibo b '{"run_id":"x","evidencia_completa":false,"resume_command":"r"}'; exit 75 ;;
  reserva) recibo b '{"run_id":null,"evidencia_completa":false,"resume_command":"r"}'; exit 75 ;;
  interrumpida) recibo b '{"run_id":null,"evidencia_completa":false,"error":"espera Boat interrumpida"}'; exit 75 ;;
  ilegible) recibo b '{'; exit 75 ;;
  viejo) echo 'invalid choice: boat' >&2; exit 2 ;;
  incompleto) recibo b '{"run_id":"x","evidencia_completa":false}'; REGISTRO= registro; exit 0 ;;
  # La carpeta se anuncia con el trap ya puesto: la prueba espera esa línea antes de enviar la señal.
  espera) trap 'exit 75' TERM INT; recibo b '{"run_id":null,"evidencia_completa":false,"error":"cortada"}'
    for _ in $(seq 100); do sleep 0.1; done ;;
  verde_tardio) trap 'exit 0' TERM; recibo b '{"run_id":"x","evidencia_completa":true}'
    for _ in $(seq 100); do sleep 0.1; done ;;
esac
'''
# Doble de scripts/test-hosts/run-remote.sh, con el contrato de salida de Jale. Como los lanzadores
# viejos, no conoce REMOTE_RUN_SOLO_VALIDAR: pedirle que valide lanza.
JALE = r'''#!/usr/bin/env bash
if [[ $1 == --comprobar-lanzador ]]; then exit "${ATRASADO:-0}"; fi
echo "$1 dueno=${SEN_RUN_OWNER:-} id=${SEN_RUN_ID:-} prioridad=${SEN_BOAT_PRIORIDAD:-} espera=${SEN_BOAT_ESPERAR:-} ${*:3}" >> "$LLAMADAS"
if [[ $1 != boat ]]; then echo desk > "$2"; exit "${DESK_RC:-0}"; fi
pendiente() { echo "{\"run_id\":\"jale-1\",\"cause\":\"$1\"}" > "$2.boat-pendiente"; exit 75; }
case $BOAT_DOBLE in
  verde) echo 'EXIT=0' | tee "$2"; exit 0 ;;
  rojo) echo 'EXIT=1' > "$2"; exit 1 ;;
  rojo75) echo 'EXIT=75' > "$2"; exit 75 ;;
  sin_lugar) pendiente 'capacidad-agotada: sin-vm' "$2" ;;
  ambiguo) pendiente 'despacho sin confirmar' "$2" ;;
  sin_recibo) exit 75 ;;
  error) exit 2 ;;
  espera) trap 'pendiente "capacidad-agotada: x" "$2"' TERM INT; echo listo >&2; for _ in $(seq 100); do sleep 0.1; done ;;
esac
'''


class Base(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name)
        self.evidencia = self.raiz / 'ev'
        self.llamadas = self.raiz / 'llamadas'
        run = self.raiz / 'wt/scripts/mini/run.sh'
        run.parent.mkdir(parents=True)
        run.write_text(RUN)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('REMOTE_RUN_', 'SEN_', 'XDG_'))}
        self.env.update(HOME=str(self.raiz), LLAMADAS=str(self.llamadas))

    def correr(self, *args, **env):
        return subprocess.run([sys.executable, '-I', str(SCRIPT), *args], env={**self.env, **env},
                              capture_output=True, text=True, timeout=30)

    def argumentos(self, etiqueta='dirigida-x', entorno='auto'):
        return ['--entorno', entorno, '--worktree', str(self.raiz / 'wt'), '--owner', 'yo',
                '--etiqueta', etiqueta, '--script', 's.sh', '--evidencia', str(self.evidencia)]

    def hosts(self):
        return [linea.split()[0] for linea in self.llamadas.read_text().splitlines()]


class Pruebas(Base):
    def test_interruptor(self):
        self.assertEqual(self.correr('estado').stdout, 'hasito\tapagado\njale\tapagado\nmitote\tapagado\n')
        self.assertEqual(self.correr('encender', 'hasito').stdout, 'hasito\tencendido\n')
        self.assertEqual((self.raiz / '.config/hasito-pruebas/boat').read_text(), '1\n')
        self.assertEqual(self.correr('estado').stdout, 'hasito\tencendido\njale\tapagado\nmitote\tapagado\n')
        self.assertEqual(self.correr('apagar').stdout, 'hasito\tapagado\njale\tapagado\nmitote\tapagado\n')
        for mal in ([], ['encender', 'otro'], ['prender']):
            self.assertEqual(self.correr(*mal).returncode, 2, mal)

    def test_apagado_no_intenta_boat(self):
        self.assertEqual(self.correr(*self.argumentos()).returncode, 0)
        self.correr(*self.argumentos(entorno='boat'), REMOTE_RUN_HOST='boat')
        self.assertEqual(self.hosts(), ['auto', 'auto'])
        self.assertIn('host= ', self.llamadas.read_text().splitlines()[1])

    def test_lo_que_corrio_en_boat_no_se_repite(self):
        self.correr('encender', 'hasito')
        for doble, codigo in dict(verde=0, rojo75=75, ambiguo=75, reserva=75, interrumpida=75, ilegible=75).items():
            with self.subTest(doble):
                self.llamadas.unlink(missing_ok=True)
                r = self.correr(*self.argumentos(), BOAT_DOBLE=doble)
                self.assertEqual((r.returncode, self.hosts()), (codigo, ['boat']))
                self.assertEqual(r.stdout, f'{self.evidencia}/b\n')

    def test_rechazo_limpio_baja_una_vez_y_deja_un_solo_recibo(self):
        self.correr('encender', 'hasito')
        r = self.correr(*self.argumentos(), BOAT_DOBLE='sin_lugar', DESK_RC='1', REMOTE_RUN_HOST='auto')
        self.assertEqual((r.returncode, self.hosts()), (1, ['boat', 'auto']))
        self.assertEqual(r.stdout, f'{self.evidencia}/desk\n')
        self.assertIn('sin_lugar', r.stderr)
        self.assertEqual([p.parent.name for p in self.evidencia.glob('*/recibo.json')], ['desk'])
        self.assertTrue((self.evidencia / 'boat-rechazos/b/recibo.json').exists())
        boat, desk = self.llamadas.read_text().splitlines()
        self.assertIn('host= espera=240 ', boat)
        self.assertIn('host=auto espera= ', desk)
        for linea in (boat, desk):
            self.assertIn('--owner yo --script s.sh', linea)

    def test_rama_sin_boat_baja(self):
        self.correr('encender', 'hasito')
        self.assertEqual(self.correr(*self.argumentos(), BOAT_DOBLE='viejo').returncode, 0)
        self.assertEqual(self.hosts(), ['boat', 'auto'])

    def test_suite_y_host_fijo_no_van_a_boat(self):
        self.correr('encender', 'hasito')
        self.correr(*self.argumentos('suite-x'))
        # verificar.py sólo lee el host del recibo cuando le piden auto.
        self.correr(*self.argumentos(entorno='mini'))
        self.correr(*self.argumentos(entorno='desk'), REMOTE_RUN_HOST='desk')
        self.assertEqual(self.hosts(), ['auto', 'mini', 'desk'])

    def test_entorno_mal_escrito_no_lanza_nada(self):
        self.correr('encender', 'hasito')
        sin_entorno = self.argumentos()[2:]
        for mal in (['--ent', 'boat'], ['--ento=desk'], ['--entorno', 'deskk'], ['--work', '/x']):
            r = self.correr(*sin_entorno, *mal)
            self.assertEqual((r.returncode, self.llamadas.exists()), (2, False), mal)

    def test_valor_que_empieza_con_guion_llega_entero(self):
        self.correr(*self.argumentos()[:-2], '--evidencia=-logs')
        self.assertIn('--evidencia=-logs', self.llamadas.read_text())

    def test_senal_al_terminar_el_intento_cuenta(self):
        real, enviada = signal.pthread_sigmask, []

        def tarde(modo, senales):
            if not enviada:
                enviada.append(1)
                os.kill(os.getpid(), signal.SIGTERM)
            return real(modo, senales)

        previo = signal.getsignal(signal.SIGTERM)
        with mock.patch.object(boat_rapidas.signal, 'pthread_sigmask', tarde):
            _, _, cortada = boat_rapidas.intentar(['true'], dict(os.environ))
        self.assertTrue(cortada)
        self.assertEqual(signal.getsignal(signal.SIGTERM), previo)

    def test_cortar_la_espera_no_relanza(self):
        self.correr('encender', 'hasito')
        for numero in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(numero):
                self.llamadas.unlink(missing_ok=True)
                proceso = subprocess.Popen([sys.executable, '-I', str(SCRIPT), *self.argumentos()],
                                           env={**self.env, 'BOAT_DOBLE': 'espera'}, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, text=True)
                self.assertTrue(any('ev/b' in linea for linea in iter(proceso.stderr.readline, '')))
                proceso.send_signal(numero)
                proceso.communicate(timeout=20)
                self.assertEqual((proceso.returncode, self.hosts()), (75, ['boat']))

    def test_instalado_sirve_como_lanzador_de_bash(self):
        for _ in range(2):
            subprocess.run(['bash', str(INSTALAR)], env=self.env, check=True, capture_output=True)
        comando = str(self.raiz / '.local/bin/boat-rapidas')
        self.assertTrue((self.raiz / '.local/lib/boat-rapidas/boat_rapidas.py').exists())
        subprocess.run([comando, 'encender', 'hasito'], env=self.env, check=True, capture_output=True)
        r = subprocess.run(['bash', comando, *self.argumentos()], env={**self.env, 'BOAT_DOBLE': 'verde'},
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, self.hosts()), (0, ['boat']))


PYTEST = '3 passed in 0.10s\n'
VITEST = ' RUN  v3.2.4 /copia\n\n Test Files  1 passed (1)\n      Tests  2 passed (2)\n'
BUN = 'bun test v1.3.0 (abc)\n\n 4 pass\n 0 fail\n 9 expect() calls\nRan 4 tests across 1 file. [83.00ms]\n'


def nodo(total, omitidas=0, por_hacer=0, marca='ℹ'):
    pasan = total - omitidas - por_hacer
    datos = (('tests', total), ('suites', 0), ('pass', pasan), ('fail', 0), ('cancelled', 0),
             ('skipped', omitidas), ('todo', por_hacer), ('duration_ms', 9.5))
    return ''.join(f'{marca} {nombre} {valor}\n' for nombre, valor in datos)


class PruebasFormatos(unittest.TestCase):
    """Cada texto imita lo que imprime el corredor; los números esperados están contados a mano."""

    def leido(self, texto):
        resumenes, cortados = boat_rapidas.leer_resumenes(texto)
        return [tuple(r) for r in resumenes], cortados

    def test_lee_cada_corredor(self):
        casos = {
            '20 passed, 2 xfailed in 65.00s (0:01:05)\n': ('pytest', 22, 0),
            '=== 2 passed, 1 skipped, 3 deselected, 1 warning in 0.57s ===\n': ('pytest', 2, 1),
            'control rc=0 :: 6 passed in 1.89s\n': ('pytest', 6, 0),
            '7 deselected in 0.15s\n': ('pytest', 0, 0),
            '=== no tests ran in 0.01s ===\n': ('pytest', 0, 0),
            '1 warning in 0.01s\n': ('pytest', 0, 0),
            '1 passed, 2 subtests passed, 1 subtests skipped in 0.10s\n': ('pytest', 1, 1),
            '.s\n---\nRan 5 tests in 0.012s\n\nOK (skipped=2)\n': ('unittest', 3, 2),
            'Ran 2 tests in 0.012s\n\nOK\n': ('unittest', 2, 0),
            'Ran 0 tests in 0.000s\n\nNO TESTS RAN\n': ('unittest', 0, 0),
            'Ran 0 tests in 0.000s\n\nOK (skipped=1)\n': ('unittest', 0, 1),
            # `SkipTest` en `setUpClass` suma en skipped y no en Ran; en `subTest`, una por caso.
            's.\n---\nRan 1 test in 0.012s\n\nOK (skipped=1)\n': ('unittest', 1, 1),
            's.sssx\n---\nRan 4 tests in 0.012s\n\nOK (skipped=4, expected failures=1)\n': ('unittest', 2, 4),
            "setUpClass (t.A) ... skipped 'x'\ntest_c (t.B.test_c) ... ok\n\n---\nRan 1 test in 0.012s\n\nOK (skipped=1)\n":
                ('unittest', 1, 1),
            's\n---\nRan 1 test in 0.012s\n\nOK (skipped=1)\n': ('unittest', 0, 1),
            'sss\n---\nRan 1 test in 0.012s\n\nOK (skipped=3)\n': ('unittest', 0, 3),
            BUN: ('bun', 4, 0),
            ' 1 pass\n 1 skip\n 2 todo\n 30 filtered out\n 0 fail\nRan 4 tests across 1 file. [1.20s]\n': ('bun', 1, 3),
            'bun test v1.3.0 (abc)\n....\n\n2 pass\n1 skip\n1 todo\n5 filtered out\n0 fail\n1 snapshots, 2 expect() calls\n'
            'Ran 4 tests across 1 file. [9.00ms]\n': ('bun', 2, 2),
            '0 pass\n0 fail\nRan 0 tests across 1 file. [9.00ms]\n': ('bun', 0, 0),
            ' 4 pass\n 1 skip\n 0 fail\nsnapshots: 1 passed, 1 added\n 5 expect() calls\nRan 5 tests across 1 file. [9.00ms]\n':
                ('bun', 4, 1),
            ' 0 pass\n 0 fail\nRan 0 tests across 1 file. [9.00ms]\n': ('bun', 0, 0),
            'bun test v1.3.0 (abc)\n\nerror: regex "x" matched 0 tests. Searched 1 file\n': ('bun', 0, 0),
            VITEST: ('vitest', 2, 0),
            '      Tests  1 failed | 3 passed | 2 skipped | 1 todo (7)\n': ('vitest', 4, 3),
            '      Tests  1 expected fail (1)\n': ('vitest', 1, 0),
            '      Tests  no tests\n': ('vitest', 0, 0),
            'No test files found, exiting with code 0\n': ('vitest', 0, 0),
            'web:test:       Tests  2 passed (2)\n': ('vitest', 2, 0),
            'packages/web test:       Tests  2 passed (2)\n': ('vitest', 2, 0),
            nodo(5, 1, 1): ('node', 3, 2),
            nodo(5, 1, marca='#'): ('node', 4, 1),
            'Running 4 tests using 1 worker\n\n  1 flaky\n    [chromium] › a.ts:1:1 › a\n  2 skipped\n'
            '  1 passed (30.5s)\n': ('playwright', 2, 2),
            'Running 9 tests using 2 workers\n  1 failed\n    a.ts › a\n  3 did not run\n  5 passed (1.1m)\n':
                ('playwright', 6, 3),
            'Running 2 tests using 1 worker\n--\n  2 skipped\n': ('playwright', 0, 2),
        }
        for texto, esperado in casos.items():
            with self.subTest(texto):
                self.assertEqual(self.leido(texto), ([esperado], []))

    def test_ignora_colores_y_retornos_de_carro(self):
        texto = '\x1b[2m      Tests \x1b[22m \x1b[1m\x1b[32m6 passed\x1b[39m\x1b[22m\x1b[2m | \x1b[22m\x1b[33m1 skipped\x1b[39m (7)\r\n'
        self.assertEqual(self.leido(texto), ([('vitest', 6, 1)], []))

    def test_no_confunde_otros_textos_con_un_resumen(self):
        for texto in ('Bundled 2 modules in 28ms\n', '12 packages installed [2.00s]\n', 'Found 3 warnings in 1.20s\n',
                      'test result: ok. 7 passed; 0 failed;\n', "E   assert '3 passed in 0.10s' == ''\n",
                      'PASA 8 casos\n', ' 9 pass\n 0 fail\n'):
            with self.subTest(texto):
                self.assertEqual(self.leido(texto), ([], []))

    def test_archivo_de_node_sin_pruebas_no_cuenta_como_ejecutada(self):
        for nombre in ('vacio.test.mjs', 'con espacio/vacio uno.test.mjs', '/copia/otro-test.js', 'test.js', 'test-x.mjs', 'algo_test.cjs',
                       'test/foo.js', 'test/sub/foo.ts', '/una copia/test/foo.js', '/una copia/a b/test.js', 'a/test-x.mjs'):
            with self.subTest(nombre):
                self.assertEqual(self.leido(f'✔ {nombre} (12.5ms)\n' + nodo(1)), ([('node', 0, 0)], []))
                tap = f'TAP version 13\n# Subtest: {nombre}\nok 1 - {nombre}\n1..1\n' + nodo(1, marca='#')
                self.assertEqual(self.leido(tap), ([('node', 0, 0)], []))

    def test_archivo_vacio_de_node_tras_un_texto_sin_salto(self):
        self.assertEqual(self.leido('pegado✔ a.test.mjs (12.5ms)\n' + nodo(1)), ([('node', 0, 0)], []))

    def test_prueba_de_node_con_titulo_parecido_a_una_ruta_cuenta(self):
        for titulo in ('lee test/foo.js', 'corre el test', 'contest.js', 'a/latest.js', 'test/foo.js con datos'):
            with self.subTest(titulo):
                self.assertEqual(self.leido(f'✔ {titulo} (12.5ms)\n' + nodo(1)), ([('node', 1, 0)], []))
        # Un archivo vacío sale siempre sin sangría.
        self.assertEqual(self.leido('▶ rutas\n  ✔ test/foo.js (1ms)\n✔ rutas (2ms)\n' + nodo(1)), ([('node', 1, 0)], []))

    def test_grupo_omitido_de_node_cuenta_aunque_su_resumen_diga_cero(self):
        casos = (('✔ a (1ms)\n﹣ grupo (0.1ms) # SKIP\n', 1, 0, 0, 1),
                 ('✔ a (1ms)\n﹣ grupo (0.1ms) # sin red\n', 1, 0, 0, 1),
                 ('✔ a (1ms)\n▶ grupo\n  ✔ b (1ms) # TODO\n✔ grupo (2ms) # TODO\n', 2, 0, 1, 2),
                 ('✔ a (1ms)\n﹣ grupo (0.1ms) # SKIP\n⚠ falla (1ms) # luego\n', 2, 0, 1, 2),
                 # Sin marcas vale el resumen.
                 ('✔ a # raro (1ms)\n', 3, 1, 1, 2))
        for texto, total, omitidas, por_hacer, esperadas in casos:
            with self.subTest(texto):
                esperado = ([('node', total - omitidas - por_hacer, esperadas)], [])
                self.assertEqual(self.leido(texto + nodo(total, omitidas, por_hacer)), esperado)
        tap = ('TAP version 13\nok 1 - a \\# raro\n# Subtest: g\nok 2 - g # SKIP\n    ok 1 - b # TODO luego\n    1..1\n'
               'ok 3 - h # TODO\n1..3\n')
        self.assertEqual(self.leido(tap + nodo(2, 0, 1, marca='#')), ([('node', 1, 3)], []))

    def test_una_linea_larga_no_frena_la_lectura_de_pytest(self):
        for trozo in ('1 passed, ', '1 a, ', '1 passed '):
            with self.subTest(trozo):
                inicio = time.process_time()
                self.assertEqual(self.leido(trozo * (100_000 // len(trozo)) + '\n' + PYTEST), ([('pytest', 3, 0)], []))
                self.assertLess(time.process_time() - inicio, 2)

    def test_tap_sin_pie_vale_si_su_plan_cuadra(self):
        tap = ('TAP version 13\n1..2\nok 1 - a.test.ts # time=9ms {\n    1..2\n    ok 1 - x # time=1ms\n'
               '    ok 2 - y # SKIP\n}\nok 2 - z # TODO luego\n')
        self.assertEqual(self.leido(tap), ([('tap', 1, 2)], []))
        self.assertEqual(self.leido('TAP version 13\n1..0\n'), ([('tap', 0, 0)], []))

    def test_corredor_que_arranco_sin_resumen_queda_cortado(self):
        casos = {
            '=== test session starts ===\ncollected 9 items\n': 'pytest',
            'Ran 5 tests in 0.012s\n': 'unittest',
            'bun test v1.3.0 (abc)\n(pass) a\n': 'bun',
            'Ran 4 tests across 1 file. [83.00ms]\n': 'bun',
            ' RUN  v3.2.4 /copia\n ✓ a.test.ts\n': 'vitest',
            'Running 4 tests using 1 worker\n  ✓ a\n': 'playwright',
            'ℹ tests 5\nℹ suites 0\n': 'node',
            'TAP version 13\n1..3\nok 1 - a\n': 'tap',
            'TAP version 13\nok 1 - a\n': 'tap',
            'TAP version 13\n1..1\nok 1 - a\nBail out! sin base\n': 'tap',
        }
        for texto, corredor in casos.items():
            with self.subTest(texto):
                self.assertEqual(self.leido(texto)[1], [corredor])
                # Otro resumen, antes o después, no lo tapa.
                otro = BUN if corredor != 'bun' else VITEST
                self.assertEqual(self.leido(otro + texto)[1], [corredor])
                self.assertEqual(self.leido(texto + otro)[1], [corredor])

    def test_tap_cortado_no_lo_tapa_otro_tap(self):
        cortado, entero = 'TAP version 13\n1..3\nok 1 - a\n', 'TAP version 13\n1..1\nok 1 - a\n'
        for texto in (cortado + entero, entero + cortado, cortado + entero + nodo(1, marca='#')):
            self.assertEqual(self.leido(texto)[1], ['tap'])


class PruebasVerdes(unittest.TestCase):
    def motivo(self, texto, guion='', **declarado):
        return boat_rapidas.juzgar(texto, guion, **declarado)['motivo']

    def test_verde_con_pruebas_cuenta(self):
        for texto, guion in ((PYTEST, 'pytest'), (PYTEST + VITEST + BUN, 'pytest\nvitest run\nbun test'), (BUN, 'bun run test')):
            self.assertEqual(self.motivo(texto, guion), '')

    def test_cero_ejecutadas_no_cuenta_aunque_otro_corra(self):
        for vacio in ('no tests ran in 0.01s\n', '      Tests  no tests\n', 'No test files found, exiting with code 0\n',
                      '2 skipped in 0.10s\n'):
            for texto in (vacio, vacio + BUN, BUN + vacio):
                with self.subTest(texto):
                    self.assertIn('0 pruebas ejecutadas', self.motivo(texto, omitidas=9))

    def test_omitidas_se_suman_entre_pasos_y_se_declaran(self):
        texto = '2 passed, 1 skipped in 0.10s\n' + BUN.replace(' 0 fail', ' 2 skip\n 0 fail')
        self.assertIn('--omitidas-esperadas 3', self.motivo(texto))
        self.assertIn('--omitidas-esperadas 3', self.motivo(texto, omitidas=2))
        self.assertEqual(self.motivo(texto, omitidas=3), '')
        self.assertEqual(self.motivo(PYTEST, omitidas=3), '')

    def test_el_rechazo_dice_que_usar_tras_verificar(self):
        self.assertIn('BOAT_RAPIDAS_OMITIDAS_ESPERADAS=1', self.motivo('1 passed, 1 skipped in 0.10s\n'))
        self.assertIn('BOAT_RAPIDAS_SIN_PRUEBAS=1', self.motivo(''))

    def test_omitida_en_un_paso_y_ejecutada_en_otro_se_declara(self):
        self.assertIn('--omitidas-esperadas 1', self.motivo('1 passed, 1 skipped in 0.10s\n2 passed in 0.10s\n'))

    def test_sin_resumen_pide_sin_pruebas(self):
        for texto in ('', 'todo bien\n'):
            self.assertIn('--sin-pruebas', self.motivo(texto))
            self.assertEqual(self.motivo(texto, sin_pruebas=True), '')

    def test_sin_pruebas_no_apaga_las_demas_reglas(self):
        for texto, razon in (('no tests ran in 0.01s\n', '0 pruebas'), ('1 passed, 1 skipped in 0.10s\n', '--omitidas-esperadas 1'),
                             ('TAP version 13\n1..3\nok 1 - a\n', 'tap'), (' RUN  v3.2.4 /x\n', 'vitest')):
            self.assertIn(razon, self.motivo(texto, sin_pruebas=True))
        self.assertEqual(self.motivo(PYTEST, sin_pruebas=True), '')

    def test_corte_no_lo_tapa_otro_resumen(self):
        self.assertIn('tap', self.motivo(BUN + 'TAP version 13\n1..3\nok 1 - a\n', 'bun test'))

    def test_filtro_de_vitest_informa_sin_rechazar(self):
        texto = VITEST.replace('2 passed (2)', '1 passed | 8 skipped (9)')
        verificar = 'echo "VERIFICAR_CHECK_INICIO n=1: "\'npx vitest run -t caso\'\nbash -c \'npx vitest run -t caso\'\n'
        for guion in ('npx vitest run -t "a|b"', "vitest run --testNamePattern='un caso'", 'x/.bin/vitest run a.vitest.ts -t=caso',
                      'pnpm --filter web test -t caso', 'pnpm exec -- vitest run -t caso', 'bun run test:unit -t caso', 'npx vitest run a \\\n  -t caso',
                      'bun test -t otro\nvitest run -t caso', verificar):
            with self.subTest(guion):
                r = boat_rapidas.juzgar(texto, guion)
                self.assertEqual((r['motivo'], r['omitidas'], r['omitidas_por_filtro']), ('', 0, 8))
        self.assertIn('0 pruebas', self.motivo('      Tests  9 skipped (9)\n', 'npx vitest run -t nada'))

    def test_si_el_filtro_de_vitest_es_dudoso_cuentan_todas(self):
        texto = VITEST.replace('2 passed (2)', '1 passed | 8 skipped (9)')
        for guion in ('', 'npx vitest run', 'vitest run -t a\nvitest run b', 'vitest run -t a; pnpm test', 'bun test -t a\nvitest run b',
                      'bun test -t a; vitest run b', 'vitest run b; bun test -t a', 'vitest run b | sort -t x', 'bun test -t a',
                      'vitest run a -test',
                      'pnpm --filter web test -- -t caso', 'vitest run -- a -t caso', 'vitest run a # -t caso', '# vitest run -t a\nbash otro.sh', 'echo vitest run -t a; bash otro.sh', 'timeout -t 9 vitest run'):
            with self.subTest(guion):
                self.assertIn('--omitidas-esperadas 8', self.motivo(texto, guion))
        # Dos resúmenes para un solo paso, como en un bucle.
        self.assertIn('--omitidas-esperadas 8', self.motivo(texto + VITEST, 'for f in a b; do vitest run -t x $f; done'))


class PruebasVerdeEnBoat(Base):
    def setUp(self):
        super().setUp()
        self.correr('encender', 'hasito')

    def conteo(self):
        return json.loads((self.evidencia / 'b/conteo.json').read_text())

    def test_verde_vacio_sale_con_77_sin_relanzar_ni_tocar_el_recibo(self):
        r = self.correr(*self.argumentos(), BOAT_DOBLE='verde', REGISTRO='no tests ran in 0.01s')
        self.assertEqual((r.returncode, self.hosts(), r.stdout), (77, ['boat'], f'{self.evidencia}/b\n'))
        avisos = [linea for linea in r.stderr.splitlines() if 'no cuenta' in linea]
        self.assertEqual(len(avisos), 1, r.stderr)
        self.assertEqual((self.evidencia / 'b/recibo.json').read_text(), '{"run_id":"x","evidencia_completa":true}\n')
        self.assertEqual((self.conteo()['cuenta'], self.conteo()['codigo']), (False, 77))

    def test_opcion_declarada_llega_al_conteo_y_no_a_run_sh(self):
        r = self.correr(*self.argumentos(), '--omitidas-esperadas', '1', BOAT_DOBLE='verde', REGISTRO='2 passed, 1 skipped in 0.10s')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('--omitidas-esperadas 1', r.stderr)
        self.assertEqual((self.conteo()['cuenta'], self.conteo()['omitidas_esperadas']), (True, 1))
        self.assertNotIn('omitidas', self.llamadas.read_text())

    def test_sin_pruebas_acepta_un_registro_vacio_pero_no_uno_ausente(self):
        r = self.correr(*self.argumentos(), '--sin-pruebas', BOAT_DOBLE='verde', REGISTRO='', GUION='tsc --noEmit')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('--sin-pruebas', r.stderr)
        self.assertIs(self.conteo()['sin_pruebas'], True)
        self.assertNotIn('sin-pruebas', self.llamadas.read_text())
        (self.evidencia / 'b/remoto.log').unlink()
        for opciones in ([], ['--sin-pruebas']):
            self.assertEqual(self.correr(*self.argumentos(), *opciones, BOAT_DOBLE='sin_registro').returncode, 77)

    def test_guarda_el_conteo_en_un_sistema_ascii(self):
        r = self.correr(*self.argumentos(), BOAT_DOBLE='verde', LC_ALL='en_US.US-ASCII')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('resúmenes', json.loads((self.evidencia / 'b/conteo.json').read_text(encoding='utf-8'))['leido'])

    def test_recibo_incompleto_no_se_revisa(self):
        r = self.correr(*self.argumentos(), BOAT_DOBLE='incompleto')
        self.assertEqual((r.returncode, self.hosts()), (0, ['boat']), r.stderr)
        self.assertFalse((self.evidencia / 'b/conteo.json').exists())

    def test_lee_el_guion_que_corrio(self):
        r = self.correr(*self.argumentos(), BOAT_DOBLE='verde', REGISTRO=' Tests  1 passed | 8 skipped (9)', GUION='vitest run -t a')
        self.assertEqual((r.returncode, self.conteo()['omitidas_por_filtro']), (0, 8), r.stderr)

    def test_las_variables_sirven_tras_verificar(self):
        r = self.correr(*self.argumentos(), BOAT_DOBLE='verde', REGISTRO='2 passed, 1 skipped in 0.10s', BOAT_RAPIDAS_OMITIDAS_ESPERADAS='1')
        self.assertEqual((r.returncode, self.conteo()['omitidas_esperadas']), (0, 1))
        r = self.correr(*self.argumentos(), BOAT_DOBLE='verde', REGISTRO='', GUION='tsc', BOAT_RAPIDAS_SIN_PRUEBAS='1')
        self.assertEqual(r.returncode, 0)

    def test_rojo_y_senal_siguen_igual(self):
        r = self.correr(*self.argumentos(), BOAT_DOBLE='rojo', REGISTRO='no tests ran in 0.01s')
        self.assertEqual((r.returncode, r.stdout), (1, f'{self.evidencia}/b\n'))
        self.assertFalse((self.evidencia / 'b/conteo.json').exists())
        proceso = subprocess.Popen([sys.executable, '-I', str(SCRIPT), *self.argumentos()], stdout=subprocess.PIPE,
                                   env={**self.env, 'BOAT_DOBLE': 'verde_tardio'}, stderr=subprocess.PIPE, text=True)
        self.assertTrue(any('ev/b' in linea for linea in iter(proceso.stderr.readline, '')))
        proceso.send_signal(signal.SIGTERM)
        proceso.communicate(timeout=20)
        self.assertEqual(proceso.returncode, 0)
        self.assertFalse((self.evidencia / 'b/conteo.json').exists())

    def test_fuera_de_boat_las_opciones_se_ignoran_con_aviso(self):
        opciones = ('--omitidas-esperadas', '2', '--sin-pruebas')
        r = self.correr(*self.argumentos(), *opciones, BOAT_DOBLE='sin_lugar')
        self.assertEqual((r.returncode, self.hosts()), (0, ['boat', 'auto']))
        self.assertIn('ignora', r.stderr)
        r = self.correr(*self.argumentos(entorno='desk'), *opciones)
        self.assertEqual(r.returncode, 0)
        self.assertIn('ignora', r.stderr)
        self.assertNotRegex(self.llamadas.read_text(), 'omitidas|sin-pruebas')
        self.assertNotIn('ignora', self.correr(*self.argumentos(entorno='desk')).stderr)

    def test_opcion_mal_escrita_no_lanza_nada(self):
        for mal in (['--omitidas-esperadas', '-1'], ['--omitidas-esperadas', 'x'], ['--omitidas', '1'], ['--sin-prueba']):
            r = self.correr(*self.argumentos(), *mal, BOAT_DOBLE='verde')
            self.assertEqual((r.returncode, self.llamadas.exists()), (2, False), mal)

    def test_avisa_antes_si_el_guion_no_nombra_un_corredor(self):
        guion = self.raiz / 'guion con espacio.sh'
        base = [a if a != 's.sh' else str(guion) for a in self.argumentos()]
        for texto, opciones, avisa in (('tsc --noEmit', [], True), ('tsc --noEmit', ['--sin-pruebas'], False),
                                       ('run x bun test a', [], False)):
            guion.write_text(texto)
            r = self.correr(*base, *opciones, BOAT_DOBLE='verde')
            lineas = r.stderr.splitlines()
            antes = lineas[:lineas.index(f'{self.evidencia}/b')]
            self.assertEqual(any('--sin-pruebas' in linea for linea in antes), avisa, (texto, r.stderr))


class PruebasJale(Base):
    def setUp(self):
        super().setUp()
        self.wt = self.raiz / 'wt'
        run = self.wt / 'scripts/test-hosts/run-remote.sh'
        run.parent.mkdir(parents=True)
        run.write_text(JALE)
        self.log = self.raiz / 'x.log'
        self.correr('encender', 'jale')

    def jale(self, *pedido, **env):
        self.llamadas.write_text('')
        for viejo in self.raiz.glob('x.log*'):
            viejo.unlink()
        return self.correr('jale', '--worktree', str(self.wt), str(self.log),
                           *(pedido or ('contract', 'a' * 40, 'filtro')), **env)

    def test_corre_en_boat_detras_del_tren_y_no_se_repite(self):
        for doble, codigo in dict(verde=0, rojo=1, rojo75=75, ambiguo=75, sin_recibo=75, error=2).items():
            with self.subTest(doble):
                r = self.jale(BOAT_DOBLE=doble, SEN_BOAT_PRIORIDAD='tren')
                self.assertEqual((r.returncode, self.hosts()), (codigo, ['boat']))
                self.assertEqual('recover jale-1' in r.stderr, doble == 'ambiguo')
        self.assertRegex(self.llamadas.read_text(), r'dueno=boat-rapidas id=rapidas-\S+ prioridad=otra espera=240 contract a{40} filtro')

    def test_el_resultado_sale_por_stdout(self):
        self.assertEqual(self.jale(BOAT_DOBLE='verde').stdout, 'EXIT=0\n')

    def test_el_verde_de_jale_no_se_revisa(self):
        # El doble deja sólo «EXIT=0», sin ningún resumen de pruebas.
        r = self.jale(BOAT_DOBLE='verde')
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, 'EXIT=0\n', ''))
        self.assertEqual(sorted(p.name for p in self.raiz.glob('x.log*')), ['x.log', 'x.log.boat-rapidas'])
        self.assertEqual(self.correr('jale', '--sin-pruebas', str(self.log), 'contract', 'a' * 40, 'f').returncode, 2)

    def test_boat_lleno_baja_una_vez_al_desk(self):
        r = self.jale(BOAT_DOBLE='sin_lugar', DESK_RC='1', SEN_RUN_OWNER='yo')
        self.assertEqual((r.returncode, self.hosts()), (1, ['boat', 'desktop']))
        self.assertIn('desktop dueno=yo id= prioridad= espera= contract', self.llamadas.read_text())
        self.assertEqual(sorted(p.name for p in self.raiz.glob('x.log*')),
                         ['x.log', 'x.log.boat-rapidas', 'x.log.boat-rechazo'])

    def test_lo_que_no_cabe_va_directo_al_desk(self):
        sha = 'a' * 40
        for pedido, env in ((('contract', sha), {}), (('contract', 'rama', 'f'), {}), (('gates', sha, 'f'), {}), ((), {'SEN_RUN_OWNER': 'pao-tren'}),
                            ((), {'REMOTE_RUN_CARRIL': 'rapido'}), ((), {'E2E_WORKERS': '2'}),
                            ((), {'ATRASADO': '64'})):
            with self.subTest(pedido=pedido, env=env):
                self.assertEqual(self.jale(*pedido, BOAT_DOBLE='verde', **env).returncode, 0)
                self.assertEqual(self.hosts(), ['desktop'])
        self.correr('apagar', 'jale')
        self.jale(BOAT_DOBLE='verde')
        self.assertEqual(self.hosts(), ['desktop'])

    def test_log_usado_no_lanza_nada(self):
        for accion in ('encender', 'apagar'):
            self.correr(accion, 'jale')
            for nombre in ('x.log', 'x.log.boat-pendiente', 'x.log.boat-rechazo'):
                with self.subTest(accion=accion, nombre=nombre):
                    (self.raiz / nombre).write_text('{}')
                    r = self.correr('jale', '--worktree', str(self.wt), str(self.log), 'contract', 'a' * 40, 'f')
                    self.assertEqual((r.returncode, self.llamadas.exists()), (2, False))
                    self.assertEqual((self.raiz / nombre).read_text(), '{}')
                    (self.raiz / nombre).unlink()

    def test_pendiente_sin_recibo_no_baja_al_desk(self):
        pedido = ('jale', '--worktree', str(self.wt), str(self.log), 'contract', 'a' * 40, 'f')
        self.assertEqual(self.correr(*pedido, BOAT_DOBLE='sin_recibo').returncode, 75)
        self.assertEqual([p.name for p in self.raiz.glob('x.log*')], ['x.log.boat-rapidas'])
        self.correr('apagar', 'jale')
        self.assertEqual((self.correr(*pedido).returncode, self.hosts()), (2, ['boat']))

    def test_log_sin_reservar_no_lanza_nada(self):
        r = self.correr('jale', '--worktree', str(self.wt), str(self.raiz / 'falta/x.log'), 'contract', 'a' * 40, 'f')
        self.assertEqual((r.returncode, self.llamadas.exists()), (2, False))
        self.assertIn('no pude reservar', r.stderr)

    def test_id_repetido_no_lanza_nada(self):
        r = self.jale(BOAT_DOBLE='verde', SEN_RUN_ID='intento1')
        self.assertEqual((r.returncode, self.hosts()), (2, []))
        self.assertIn('SEN_RUN_ID', r.stderr)

    def test_cortar_la_espera_de_jale_no_relanza(self):
        proceso = subprocess.Popen([sys.executable, '-I', str(SCRIPT), 'jale', '--worktree', str(self.wt),
                                    str(self.log), 'e2e', 'a' * 40, 'f'], env={**self.env, 'BOAT_DOBLE': 'espera'},
                                   stderr=subprocess.PIPE, text=True)
        self.assertTrue(any('listo' in linea for linea in iter(proceso.stderr.readline, '')))
        proceso.send_signal(signal.SIGTERM)
        proceso.communicate(timeout=20)
        self.assertEqual((proceso.returncode, self.hosts()), (75, ['boat']))


if __name__ == '__main__':
    unittest.main()
