import contextlib
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pool
from boat_api import Boat

MONTH = '2026-12-01T00:00:00Z'
NOW = '2026-12-16T00:00:00Z'
END = '2026-12-17T00:00:00Z'
VM = 'bx_abcdefgh'


def cost(seconds):
    return dict(since=MONTH, seconds=seconds, dollars=seconds / 100000)


def movement(key, kind, amount, status='pagado'):
    return dict(id=key, tipo=kind, usd=amount, estado=status, fecha=MONTH, monedero='0')


def allocation(key, source, kind, seconds):
    return dict(id=key, origen=source, tipo=kind, proyecto='demo', segundos=seconds,
                desde=MONTH, hasta=NOW)


class Presupuesto(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        folder = self.root / 'boat-pool'
        folder.mkdir()
        (folder / 'pool.json').write_text(json.dumps(dict(org='demo', llavero='test')))
        self.file = self.root / 'privado.json'
        env = patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name, XDG_STATE_HOME=str(self.root / 'state'))
        env.start()
        self.addCleanup(env.stop)
        self.limits = dict(sandboxPlanDollars=100, subscriptionQuotaSeconds=10500000,
                           subscriptionRemainingSeconds=10462183, creditSecondsPerDollar=100000,
                           packBalanceDollars=14.50, subscriptionCurrentPeriodEnd=END,
                           last24hUsageSeconds=236320, wallet=dict(balanceDollars=15))
        self.page = dict(sandboxes=[dict(id=VM, cost=cost(200000))],
                         deletedCost=cost(50000), pageInfo=dict(hasMore=False))
        self.data = dict(org='demo', moneda='USD', desde=MONTH, hasta=NOW, completa=True,
                         inicio_ciclo=MONTH, saldo_inicial='15',
                         total=dict(fuente='extracto', unidad='segundos_ponderados', segundos=250000,
                                    desde=MONTH, hasta=NOW),
                         movimientos=[movement('a', 'plan', '100'), movement('b', 'paquete', '10.01'),
                                      movement('c', 'otro', '0.02'), movement('d', 'otro', '3', 'pendiente')],
                         usos=[allocation('1', VM, 'pool', 200000),
                               allocation('2', 'eliminadas', 'ci', 30000)])
        self.data['movimientos'][0].update(desde=MONTH, hasta=END)
        self.calls = []

    def transport(self, method, path, headers, body, timeout):
        self.calls.append((method, path, body))
        self.assertEqual((method, body, headers['X-Boat-Org']), ('GET', None, 'demo'))
        self.assertLessEqual(timeout, 10)
        if path == '/limits':
            return self.limits
        self.assertTrue(path.startswith('/sandboxes?limit=200&include=cost%2CdeletedCost'))
        return self.page

    def run_cli(self, private=True, human=False, clock=None):
        args = ['presupuesto']
        if private:
            self.file.write_text(json.dumps(self.data))
            args.extend(['--datos', str(self.file)])
        if not human:
            args.append('--json')
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(pool, 'Pool', side_effect=AssertionError):
            code = pool.main(args, now=clock or (lambda: pool.epoch(NOW)),
                             boat_factory=lambda org, service: Boat(
                                 org, service, transport=self.transport, key_reader=lambda _: 'test'))
        self.assertEqual(code, 0)
        self.assertFalse((self.root / 'state').exists())
        self.assertTrue(all(method == 'GET' and body is None for method, _, body in self.calls))
        return out.getvalue() if human else json.loads(out.getvalue())

    def test_cli_solo_lectura_y_valor_incluido(self):
        r = self.run_cli()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(r['ciclo']['valor_incluido_usd'], '105')
        self.assertEqual(r['ciclo']['usados_s'], 37817)
        self.assertEqual(r['ciclo']['plan_usd'], '100')
        self.assertEqual(r['cargos']['pagado_usd'], '110.03')
        self.assertEqual(r['margen_usd'], '136.97')
        self.assertEqual(r['inventario']['total_s'], 250000)
        self.assertEqual(r['inventario']['desconocido_s'], 20000)
        self.assertEqual(r['inventario']['proyectos']['demo'], {'ci': 30000, 'pool': 200000})
        self.assertEqual(r['escenarios']['normal']['demanda_futura_s'], 236320)
        self.assertEqual(r['escenarios']['alta']['demanda_futura_s'], 472640)
        self.assertIn('desconocido', self.run_cli(private=False, human=True))

    def test_sin_comprobantes_no_hay_margen(self):
        r = self.run_cli(private=False)
        self.assertIsNone(r['margen_usd'])
        self.assertIsNone(r['cargos'])
        self.assertEqual(r['inventario']['desconocido_s'], 250000)

    def test_paquetes_y_compromiso_liquidado(self):
        self.data['movimientos'].extend([movement('b', 'paquete', '10.01', 'pendiente'),
                                        movement('b', 'paquete', '10.01'),
                                        movement('e', 'paquete', '10.01')])
        self.assertEqual(self.run_cli()['margen_usd'], '126.96')
        self.data['movimientos'][4]['usd'] = '9'
        self.assertIsNone(self.run_cli()['margen_usd'])

    def test_renovacion_no_repone_monedero(self):
        self.limits.update(subscriptionCurrentPeriodEnd='2027-01-16T00:00:00Z',
                           subscriptionRemainingSeconds=10500000)
        self.data['inicio_ciclo'] = NOW
        self.assertIsNone(self.run_cli()['margen_usd'])
        self.data['movimientos'][0].update(desde=NOW, hasta=self.limits['subscriptionCurrentPeriodEnd'])
        r = self.run_cli()
        self.assertEqual(r['ciclo']['usados_s'], 0)
        self.assertEqual(r['ciclo']['monedero_usd'], '15')
        self.assertEqual(r['margen_usd'], '136.97')

    def test_total_acreditado_y_ci_externo(self):
        total = self.data['total']
        total['segundos'] += 500
        self.data['usos'].append(allocation('3', 'externo', 'ci', 450))
        r = self.run_cli()
        self.assertEqual(r['margen_usd'], '136.97')
        self.assertEqual(r['inventario']['residual_s']['externo'], 50)
        self.assertEqual(r['inventario']['desconocido_s'], 20050)
        self.assertEqual(r['inventario']['proyectos']['demo']['ci'], 30450)
        self.assertEqual(r['total']['fuente'], 'extracto')
        total['segundos'] -= 51
        self.assertIsNone(self.run_cli()['margen_usd'])

    def test_incertidumbre_de_cobertura(self):
        for change in [dict(fuente=' x'), dict(unidad='minutos'), dict(desde=NOW),
                       dict(hasta=MONTH), dict(segundos=249999)]:
            with self.subTest(change=change), patch.dict(self.data['total'], change):
                self.assertIsNone(self.run_cli()['margen_usd'])
        with patch.dict(self.data, total=None):
            self.assertIsNone(self.run_cli()['margen_usd'])
        with patch.dict(self.data['movimientos'][0], id='a '):
            self.assertIsNone(self.run_cli()['margen_usd'])
        with patch.dict(self.limits, subscriptionCurrentPeriodStart=NOW):
            self.assertIsNone(self.run_cli()['margen_usd'])
        with patch.dict(self.page['deletedCost'], dollars=-1):
            self.assertIsNone(self.run_cli()['margen_usd'])

    def test_ventanas_contradictorias(self):
        with patch.dict(self.data['usos'][0], hasta='2026-12-14T00:00:00Z'):
            self.assertIsNone(self.run_cli()['margen_usd'])
        with patch.dict(self.limits, last24hUsageSeconds=250001):
            r = self.run_cli()
            self.assertIsNone(r['margen_usd'])
            self.assertIsNone(r['contabilidad_al_corte'])
        with patch.dict(self.limits, subscriptionRemainingSeconds=0):
            self.assertIsNone(self.run_cli()['margen_usd'])
        self.data['usos'] = []
        self.page.update(sandboxes=[], deletedCost=cost(0))
        self.data['total']['segundos'] = 0
        self.assertIsNone(self.run_cli()['margen_usd'])

    def renew(self, start, day, used):
        self.data['inicio_ciclo'] = start
        self.data['movimientos'][0].update(desde=start, fecha=start)
        self.limits.update(subscriptionCurrentPeriodStart=start, last24hUsageSeconds=day,
                           subscriptionRemainingSeconds=10500000 - used)

    def assert_unreconciled(self, report):
        self.assertTrue(report['incertidumbre'])
        self.assertIsNone(report['margen_usd'])
        self.assertIsNone(report['contabilidad_al_corte'])
        self.assertEqual(report['total']['segundos'], 250000)
        inventory = report['inventario']
        self.assertEqual(inventory['por_origen_s'], {VM: 200000, 'eliminadas': 50000})
        self.assertEqual(inventory['desconocido_s'], 250000)
        self.assertIsNone(inventory['proyectos'])
        self.assertNotIn('usos', inventory)
        self.assertNotIn('residual_s', inventory)

    def test_acreditado_antes_de_renovar_fuera_de_24h(self):
        start = '2026-12-14T00:00:00Z'
        for end in ('2026-12-13T23:59:59Z', start):
            for row in self.data['usos']:
                row['hasta'] = end
            with self.subTest(end=end):
                self.renew(start, 10000, 37817)
                self.assert_unreconciled(self.run_cli())
                self.renew(start, 10000, 20000)
                self.assertEqual(self.run_cli()['margen_usd'], '136.97')

    def test_renovacion_y_tramos_adyacentes(self):
        start = '2026-12-02T00:00:00Z'
        before, after = self.data['usos']
        before.update(hasta=start, segundos=600)
        after.update(origen=VM, desde=start, hasta='2026-12-03T00:00:00Z')
        self.renew(start, 0, 250000)
        self.assert_unreconciled(self.run_cli())
        self.renew(start, 0, 249400)
        self.assertEqual(self.run_cli()['margen_usd'], '136.97')

    def test_renovacion_dentro_de_24h(self):
        day = '2026-12-15T00:00:00Z'
        start = '2026-12-15T12:00:00Z'
        before, crossing = self.data['usos']
        before.update(desde=day, hasta=start, segundos=30000)
        crossing.update(desde=day)
        self.renew(start, 70000, 40001)
        self.assert_unreconciled(self.run_cli())
        self.renew(start, 70000, 40000)
        self.assertEqual(self.run_cli()['margen_usd'], '136.97')
        # Al cruzar el inicio de las 24 h, sólo caben 180000 antes de esa ventana.
        before.update(desde=MONTH, segundos=200000)
        self.renew(start, 70000, 50001)
        self.assert_unreconciled(self.run_cli())
        self.renew(start, 70000, 50000)
        self.assertEqual(self.run_cli()['margen_usd'], '136.97')

    def test_uso_que_cruza_ambas_fronteras(self):
        for start in ('2026-12-14T12:00:00Z', '2026-12-15T00:00:00Z', '2026-12-15T12:00:00Z'):
            with self.subTest(start=start):
                self.renew(start, 70000, 70000)
                self.assertEqual(self.run_cli()['margen_usd'], '136.97')

    def test_sin_residual_si_fallan_las_ventanas(self):
        for change in (dict(subscriptionRemainingSeconds=0), dict(last24hUsageSeconds=250001)):
            with self.subTest(change=change), patch.dict(self.limits, change):
                self.assert_unreconciled(self.run_cli())

    def test_corte_al_cambiar_de_mes(self):
        self.renew('2026-11-17T00:00:00Z', 10000, 37817)
        self.data.update(movimientos=self.data['movimientos'][:1], usos=[])
        self.page.update(sandboxes=[], deletedCost=cost(0))
        self.data['total']['segundos'] = 0
        for cutoff in ('2026-11-30T23:59:00Z', '2026-11-30T23:59:59Z', MONTH):
            with self.subTest(cutoff=cutoff):
                self.data['hasta'] = self.data['total']['hasta'] = cutoff
                r = self.run_cli(clock=lambda: pool.epoch(MONTH) + 60)
                self.assertIsNone(r['margen_usd'])
                self.assertTrue(r['incertidumbre'])
                if cutoff == MONTH:
                    self.assertEqual(r['contabilidad_al_corte']['hasta'], MONTH)
                    self.assertEqual(r['contabilidad_al_corte']['margen_contable_usd'], '250')
                else:
                    self.assertIsNone(r['contabilidad_al_corte'])

    def test_corte_reciente_pero_distinto(self):
        def delayed():
            return pool.epoch(NOW) + 1

        self.data['total']['segundos'] += 500
        r = self.run_cli(clock=delayed)
        self.assertIsNone(r['margen_usd'])
        self.assertIsNotNone(r['cargos'])
        self.assertEqual(r['cargos']['compromisos_usd'], '3')
        history = r['contabilidad_al_corte']
        self.assertEqual(history['hasta'], NOW)
        self.assertEqual(history['margen_contable_usd'], '136.97')
        self.assertIn('no autoriza gasto', history['alcance'])
        self.assertIsNone(r['admision'])
        self.assertIsNone(r['inventario']['proyectos'])
        self.assertNotIn('residual_s', r['inventario'])
        self.assertEqual(r['inventario']['desconocido_s'], 250000)
        self.assertIn('cortes distintos', ' '.join(r['incertidumbre']))
        output = self.run_cli(clock=delayed, human=True)
        for line in ('margen_usd  desconocido', 'margen_contable_usd  136.97',
                     'no autoriza gasto', 'cortes distintos', NOW):
            self.assertIn(line, output)

    def test_ejemplo_de_ayuda_con_un_minuto_de_desfase(self):
        help_text = (Path(pool.__file__).parent / 'README.md').read_text()
        example = help_text.split('### Comprobantes locales')[1].split('```json')[1].split('```')[0]
        self.data = json.loads(example)
        self.limits['subscriptionCurrentPeriodEnd'] = '2027-01-02T00:00:00Z'
        self.page['deletedCost'] = cost(51000)
        r = self.run_cli(clock=lambda: pool.epoch(NOW) + 60)
        self.assertEqual(r['contabilidad_al_corte']['margen_contable_usd'], '137')
        self.assertIsNone(r['margen_usd'])
        self.assertNotIn('residual_s', r['inventario'])

    def test_corte_sin_respaldo_financiero(self):
        for change in [dict(completa=False), dict(movimientos=[]), dict(saldo_inicial='16'),
                       dict(inicio_ciclo=NOW), dict(movimientos=self.data['movimientos'] +
                            [movement('d', 'otro', '4', 'pendiente')])]:
            with self.subTest(change=change), patch.dict(self.data, change):
                r = self.run_cli(clock=lambda: pool.epoch(NOW) + 60)
                self.assertIsNone(r['contabilidad_al_corte'])
                self.assertIsNone(r['margen_usd'])

    def test_caducidad_y_renovacion_durante_lectura(self):
        for start, finish, end in [(901, 902, END), (899, 901, END),
                                   (1, 60, '2026-12-16T00:01:00Z')]:
            with self.subTest(start=start, finish=finish):
                self.limits['subscriptionCurrentPeriodEnd'] = end
                self.data['movimientos'][0]['hasta'] = end
                times = iter([pool.epoch(NOW) + start, pool.epoch(NOW) + finish])
                r = self.run_cli(clock=lambda: next(times))
                self.assertIsNone(r['contabilidad_al_corte'])
                self.assertIsNone(r['margen_usd'])

    def test_cambio_de_mes_con_corte_vigente(self):
        cutoff = '2026-12-31T23:59:00Z'
        self.data['hasta'] = self.data['total']['hasta'] = cutoff
        self.data['inicio_ciclo'] = '2026-12-02T00:00:00Z'
        self.limits['subscriptionCurrentPeriodEnd'] = '2027-01-02T00:00:00Z'
        self.data['movimientos'][0].update(desde=self.data['inicio_ciclo'],
                                           hasta=self.limits['subscriptionCurrentPeriodEnd'])
        times = iter([pool.epoch(cutoff) + 1, pool.epoch(cutoff) + 60])
        r = self.run_cli(clock=lambda: next(times))
        self.assertIsNotNone(r['cargos'])
        self.assertIsNone(r['contabilidad_al_corte'])
        self.assertIsNone(r['margen_usd'])

    def test_mes_contenido_en_ventana(self):
        cutoff = '2026-12-01T12:00:00Z'
        self.data['hasta'] = self.data['total']['hasta'] = cutoff
        self.data['usos'] = []
        self.assertIsNone(self.run_cli(clock=lambda: pool.epoch(cutoff))['margen_usd'])
        self.limits['last24hUsageSeconds'] = 250001
        self.assertEqual(self.run_cli(clock=lambda: pool.epoch(cutoff))['margen_usd'], '136.97')

    def test_anticipo_del_mes_anterior_no_se_vuelve_a_cobrar(self):
        self.data['movimientos'][0]['fecha'] = '2026-11-30T00:00:00Z'
        self.assertEqual(self.run_cli()['margen_usd'], '236.97')

    def test_cambio_entre_pasadas(self):
        first = dict(self.page, pageInfo=dict(hasMore=True, nextCursor='b'))
        last = dict(self.page, sandboxes=[dict(id='bx_ijklmnop', cost=cost(120))])
        self.data['total']['segundos'] += 120
        for change in [dict(id='bx_zzzzzzzz'), dict(cost=cost(119))]:
            changed = dict(last, sandboxes=[dict(last['sandboxes'][0], **change)])
            with patch.object(self, 'transport', side_effect=[self.limits, first, last, first, changed]):
                self.assertIsNone(self.run_cli()['margen_usd'])

    def test_agotado_y_sobregiro(self):
        self.data['total']['segundos'] = 10500000
        self.limits.update(subscriptionRemainingSeconds=0, packBalanceDollars=0,
                           wallet=dict(balanceDollars=0))
        self.data['movimientos'][2]['monedero'] = '-15'
        self.data['movimientos'].append(movement('e', 'otro', '150'))
        r = self.run_cli()
        self.assertEqual(r['margen_usd'], '-13.03')
        self.assertEqual(r['escenarios']['normal']['exceso_incluido_s'], 236320)
        self.assertIsNone(r['admision'])

    def test_fuentes_incompatibles(self):
        for change in [dict(org='otro'), dict(moneda='EUR'), dict(completa=False), dict(usos=None),
                       dict(hasta='2026-12-15T00:00:00Z'), dict(desde='2026-11-01T00:00:00Z'),
                       dict(saldo_inicial='16'), dict(movimientos=[])]:
            with self.subTest(change=change), patch.dict(self.data, change):
                self.assertIsNone(self.run_cli()['margen_usd'])

    def test_ci_solapado_o_excesivo(self):
        for source in (VM, 'eliminadas', 'inexistente'):
            with self.subTest(source=source), patch.dict(self.data, usos=self.data['usos'] + [
                    allocation('3', source, 'ci', 1)]):
                self.assertIsNone(self.run_cli()['margen_usd'])
        with patch.dict(self.data['usos'][1], segundos=50001):
            self.assertIsNone(self.run_cli()['margen_usd'])
        with patch.dict(self.data['usos'][1], id='1'):
            self.assertIsNone(self.run_cli()['margen_usd'])

    def test_limite_de_paginas_con_cursores_distintos(self):
        pages = [dict(self.page, pageInfo=dict(hasMore=True, nextCursor=str(i)),
                      sandboxes=[dict(id=f'bx_{i:08d}', cost=cost(0))]) for i in range(10)]
        with patch.object(self, 'transport', side_effect=[self.limits] + pages) as transport:
            result = self.run_cli()
            self.assertIsNone(result['inventario'])
            self.assertEqual(transport.call_count, 11)

    def test_paginacion_y_mes(self):
        self.page['pageInfo'] = dict(hasMore=True, nextCursor='a')
        self.assertIsNone(self.run_cli()['margen_usd'])
        self.assertLessEqual(len(self.calls), 3)
        self.page['pageInfo'] = dict(hasMore=False)
        self.page['deletedCost']['since'] = '2026-11-01T00:00:00Z'
        self.assertIsNone(self.run_cli()['margen_usd'])
        self.page['deletedCost'] = cost(50000)
        times = iter([pool.epoch(NOW), pool.epoch('2027-01-01T00:00:00Z')])
        self.assertIsNone(self.run_cli(clock=lambda: next(times))['margen_usd'])

    def test_transporte_y_limites_invalidos(self):
        for change in [dict(subscriptionRemainingSeconds=10500001), dict(creditSecondsPerDollar=False),
                       dict(subscriptionCurrentPeriodEnd=MONTH), dict(last24hUsageSeconds=0.5)]:
            with self.subTest(change=change), patch.dict(self.limits, change):
                self.assertIsNone(self.run_cli()['margen_usd'])
        with patch.object(self, 'transport', side_effect=TimeoutError('detalle-privado-del-transporte')):
            result = self.run_cli()
            self.assertIsNone(result['margen_usd'])
            self.assertNotIn('detalle-privado-del-transporte', str(result))

    def test_inventario_paginado_y_eliminadas_una_vez(self):
        first = dict(self.page, pageInfo=dict(hasMore=True, nextCursor='b'))
        second = dict(self.page, sandboxes=[dict(id='bx_ijklmnop', cost=cost(120))])
        self.data['total']['segundos'] += 120
        for last, valid in [(second, True), (self.page, False), (dict(second, deletedCost=cost(0)), False)]:
            with patch.object(self, 'transport', side_effect=[self.limits, first, last, first, last]):
                r = self.run_cli()
                if valid:
                    self.assertEqual(r['inventario']['desconocido_s'], 20120)
                    self.assertEqual(r['margen_usd'], '136.97')
                else:
                    self.assertIsNone(r['margen_usd'])

    def test_lecturas_concurrentes_sin_estado_compartido(self):
        from budget import snapshot
        self.file.write_text(json.dumps(self.data))

        def read(path):
            boat = Boat('demo', 'test', transport=self.transport, key_reader=lambda _: 'test')
            return snapshot('demo', boat, path, lambda: pool.epoch(NOW))

        with ThreadPoolExecutor(max_workers=2) as executor:
            complete, missing = executor.map(read, [self.file, None])
        self.assertEqual(str(complete['margen_usd']), '136.97')
        self.assertIsNone(missing['margen_usd'])

    def test_distribucion_sin_instalar(self):
        root = Path(pool.__file__).parent
        copy = next(line for line in (root / 'install.sh').read_text().splitlines()
                    if line.startswith('cp ') and '"$lib/"' in line)
        lib = self.root / 'lib'
        lib.mkdir()
        for path in shlex.split(copy)[1:-1]:
            shutil.copy(root / Path(path).name, lib)
        command = [sys.executable, '-IB', '-c',
                   'import runpy, sys; sys.argv.pop(0); '
                   'runpy.run_path(sys.argv[0], run_name="__main__")',
                   str(lib / 'boat-pool'), 'presupuesto', '--help']
        self.assertIn('--datos', subprocess.check_output(command, text=True))
        subprocess.check_call([sys.executable, '-IB', '-c',
                               'import sys; sys.path.insert(0, sys.argv[1]); import budget', str(lib)])
