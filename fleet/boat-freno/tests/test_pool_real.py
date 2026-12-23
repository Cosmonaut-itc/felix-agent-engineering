"""Con el freno puesto, el pool real sale con 75 y `boat-pool: sin_vm: `.

Un lanzador pasa a otro host sólo con las causas `sin_vm` y `puerta`; otro compara ese principio del texto.
"""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ.parent / 'boat-pool/tests'))
import test_admission
import test_pool as real

spec = importlib.util.spec_from_file_location('boat_freno', RAIZ / 'boat_freno.py')
freno = importlib.util.module_from_spec(spec)
spec.loader.exec_module(freno)
SEGUNDA = 'vm-dos'


class PoolReal(real.PoolFixture):
    def setUp(self):
        super().setUp()
        self.add_vm(SEGUNDA, real.fake_id('dos22222'))
        ajustes = {'piso_horas': 10, 'aviso_horas': 20, 'org': 'org-prueba', 'workflows': [],
                   'gestor': {'programa': '/no/existe.py', 'configuraciones': []}}
        carpeta = real.pool.private_dir(self.base / 'config/boat-freno')
        real.pool.atomic_json(carpeta / 'freno.json', ajustes)
        for parche in (mock.patch.object(real.authority, 'Authority', real.CoveredProvider),
                       mock.patch.object(freno, 'orden', self.orden), mock.patch.object(freno, 'PAUSA_S', 0)):
            parche.start()
            self.addCleanup(parche.stop)

    def orden(self, argv, plazo=0, entrada=''):
        if argv[0] == 'boat':
            return json.dumps({'creditBalanceSeconds': 0})
        if argv[0] == 'boat-pool':
            codigo, salida, errores = self.run_cli(*argv[1:])
            if codigo:
                raise freno.Fallo(errores)
            return salida
        return ''

    def frenar(self):
        self.save()
        errores = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errores):
            self.assertEqual(freno.main(['revisar']), 0, errores.getvalue())
        for vm in (real.NAME, SEGUNDA):
            self.assertTrue((self.state / 'vms' / vm / 'pausa.json').exists())

    def en_fila(self, corrida, *extra):
        proceso = self.start_worker(*self.args(corrida, 'contract', '--esperar', '20', *extra))
        self.queue(corrida)
        return proceso

    def assert_sale_sin_vm(self, proceso):
        salida, errores = proceso.communicate(timeout=15)
        self.assertEqual((proceso.returncode, salida), (75, ''), errores)
        self.assertTrue(errores.startswith('boat-pool: sin_vm: '), errores)

    def reservar(self):
        self.assertEqual(self.run_cli('reservar', '--repo', real.REPO, '--lote', 'lote',
                                      '--clases', 'contract,e2e', '--ttl', '900')[0], 0)

    def test_vm_apagadas(self):
        for vm in (real.FAKE_ID, real.fake_id('dos22222')):
            self.api.sandbox(vm, state='archived')
        self.frenar()
        self.assert_unavailable('sin_vm', *self.args())
        self.assertFalse([llamada for llamada in self.writes() if 'resume' in llamada[1]])

    def test_vm_llenas_terminan_su_prestamo_y_las_apaga_el_vigia(self):
        prestamos = [self.get_lease('uno'), self.get_lease('dos')]
        self.api.calls.clear()
        self.frenar()
        self.assert_unavailable('sin_vm', *self.args('tres'))
        for prestamo in prestamos:
            self.assertEqual(self.run_cli('latido', prestamo)[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertNotIn('/stop', str(self.writes()))
        for prestamo in prestamos:
            self.assertEqual(self.run_cli('soltar', prestamo)[0], 0)
        self.assertNotIn('/stop', str(self.writes()))
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(str(self.writes()).count('/stop'), 2)

    def test_pedido_que_ya_estaba_en_la_fila(self):
        self.get_lease('uno')
        self.get_lease('dos')
        proceso = self.en_fila('fila')
        self.frenar()
        self.assert_sale_sin_vm(proceso)

    def test_tren_con_reserva_vigente(self):
        self.get_lease('uno')
        self.get_lease('dos')
        self.reservar()
        procesos = [self.en_fila(prioridad, '--prioridad', prioridad) for prioridad in ('tren', 'suite')]
        self.frenar()
        for proceso in procesos:
            self.assert_sale_sin_vm(proceso)
        for prioridad in ('tren', 'suite'):
            self.assert_unavailable('sin_vm', *self.args('nueva', 'contract', '--prioridad', prioridad))

    def test_reserva_vigente_que_frenaba_un_pedido_con_las_vm_libres(self):
        self.reservar()
        proceso = self.en_fila('frenado')
        self.frenar()
        self.assert_sale_sin_vm(proceso)

    def test_una_vm_enferma_en_pausa_contesta_enferma(self):
        # Estado actual del pool, que el freno no cambia: ningún lanzador lo toma como `sin_vm`.
        self.enable_probe()
        self.sicken()
        self.frenar()
        self.assert_unavailable('enferma', *self.args())

    def test_boat_sin_saldo_o_sin_responder(self):
        """`pedir` no llega a llamar a Boat. `estado --json` la consulta y contesta aunque falle."""
        self.frenar()
        self.api.limits = real.boat_limits(remaining=0, wallet=0, packs=0)
        normal = self.api.transport

        def sin_saldo(metodo, ruta, *resto):
            if metodo != 'GET':
                raise real.HTTPError(ruta, 402, 'sin saldo', None, None)
            return normal(metodo, ruta, *resto)
        for corrida, respuesta in (('sin-saldo', sin_saldo), ('espera-agotada', TimeoutError),
                                   ('error', real.HTTPError('/', 503, 'caída', None, None))):
            boat = mock.Mock(side_effect=respuesta)
            with self.subTest(corrida), mock.patch.object(self.api, 'transport', boat):
                self.assert_unavailable('sin_vm', *self.args(corrida))
                boat.assert_not_called()
                codigo, salida, errores = self.run_cli('estado', '--json')
                self.assertEqual(codigo, 0, errores)
                estado = json.loads(salida)
                self.assertEqual([vm['pausada'] for vm in estado['vms']], [True, True])
                self.assertFalse(estado['puertas']['horas_plan']['abierta'])
                boat.assert_called()


class CoberturaVencida(test_admission.Ledger):
    """Con la autoridad real: si Boat no responde, tampoco entran cortes de cobertura nuevos."""

    def test_pedir_y_estado_contestan(self):
        self.activate()
        self.assertEqual(self.h.run_cli('pausar', real.REPO)[0], 0)
        self.h.api.now = self.data['vigente_hasta'] + 3600
        boat = mock.Mock(side_effect=TimeoutError)
        with mock.patch.object(self.h.api, 'transport', boat):
            self.h.assert_unavailable('sin_vm', *self.args)
            boat.assert_not_called()
            codigo, salida, errores = self.h.run_cli('estado', '--json')
        self.assertEqual(codigo, 0, errores)
        self.assertTrue(json.loads(salida)['vms'][0]['pausada'])


# Las pruebas de la clase base son del pool y corren en su propia suite.
for heredada in [nombre for nombre in dir(test_admission.Ledger) if nombre.startswith('test_')]:
    setattr(CoberturaVencida, heredada, None)


if __name__ == '__main__':
    unittest.main()
