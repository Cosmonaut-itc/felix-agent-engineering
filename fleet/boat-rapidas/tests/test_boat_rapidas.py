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
  espera) echo listo >&2; trap 'pendiente "capacidad-agotada: x" "$2"' TERM INT; for _ in $(seq 100); do sleep 0.1; done ;;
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
        proceso.stderr.readline()
        time.sleep(0.3)
        proceso.send_signal(signal.SIGTERM)
        proceso.communicate(timeout=20)
        self.assertEqual((proceso.returncode, self.hosts()), (75, ['boat']))


if __name__ == '__main__':
    unittest.main()
