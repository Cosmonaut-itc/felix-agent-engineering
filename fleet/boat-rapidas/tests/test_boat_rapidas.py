import importlib.util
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
if [[ $entorno != boat ]]; then recibo desk '{"entorno":"desk"}'; exit "${DESK_RC:-0}"; fi
case $BOAT_DOBLE in
  verde) recibo b '{"run_id":"x","evidencia_completa":true}'; exit 0 ;;
  rojo75) recibo b '{"run_id":"x","evidencia_completa":true}'; exit 75 ;;
  sin_lugar) recibo b '{"run_id":null,"evidencia_completa":false,"error":"sin_lugar"}'; exit 75 ;;
  ambiguo) recibo b '{"run_id":"x","evidencia_completa":false,"resume_command":"r"}'; exit 75 ;;
  reserva) recibo b '{"run_id":null,"evidencia_completa":false,"resume_command":"r"}'; exit 75 ;;
  interrumpida) recibo b '{"run_id":null,"evidencia_completa":false,"error":"espera Boat interrumpida"}'; exit 75 ;;
  ilegible) recibo b '{'; exit 75 ;;
  viejo) echo 'invalid choice: boat' >&2; exit 2 ;;
  espera) recibo b '{"run_id":null,"evidencia_completa":false,"error":"cortada"}'
    trap 'exit 75' TERM INT; for _ in $(seq 100); do sleep 0.1; done ;;
esac
'''


class Pruebas(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name)
        self.evidencia = self.raiz / 'ev'
        self.llamadas = self.raiz / 'llamadas'
        run = self.raiz / 'wt/scripts/mini/run.sh'
        run.parent.mkdir(parents=True)
        run.write_text(RUN)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('REMOTE_RUN_', 'SEN_BOAT_', 'XDG_'))}
        self.env.update(HOME=str(self.raiz), LLAMADAS=str(self.llamadas))

    def correr(self, *args, **env):
        return subprocess.run([sys.executable, '-I', str(SCRIPT), *args], env={**self.env, **env},
                              capture_output=True, text=True, timeout=30)

    def argumentos(self, etiqueta='dirigida-x', entorno='auto'):
        return ['--entorno', entorno, '--worktree', str(self.raiz / 'wt'), '--owner', 'yo',
                '--etiqueta', etiqueta, '--script', 's.sh', '--evidencia', str(self.evidencia)]

    def hosts(self):
        return [linea.split()[0] for linea in self.llamadas.read_text().splitlines()]

    def test_interruptor(self):
        self.assertEqual(self.correr('estado').stdout, 'hasito\tapagado\nmitote\tapagado\n')
        self.assertEqual(self.correr('encender', 'hasito').stdout, 'hasito\tencendido\n')
        self.assertEqual((self.raiz / '.config/hasito-pruebas/boat').read_text(), '1\n')
        self.assertEqual(self.correr('estado').stdout, 'hasito\tencendido\nmitote\tapagado\n')
        self.assertEqual(self.correr('apagar').stdout, 'hasito\tapagado\nmitote\tapagado\n')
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
                proceso.stderr.readline()
                time.sleep(0.3)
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


if __name__ == '__main__':
    unittest.main()
