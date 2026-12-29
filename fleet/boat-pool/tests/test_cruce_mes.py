"""Cortes a ambos lados del mes UTC con un solo ciclo acreditado."""
import unittest

import test_escenarios as esc
from test_admission import movement
import admission as rules
import cobertura

pool = esc.pool
JAN = int(pool.epoch('2027-01-01T00:00:00Z'))
FEB = int(pool.epoch('2027-02-01T00:00:00Z'))
START = JAN - 600
END = JAN + 14 * 86400


class CruceMes(esc.Escenario):
    def setUp(self):
        super().setUp()
        self.shift(START, service=5100)
        begin = JAN - 15 * 86400
        plan = dict(movement('plan', 'plan', 100, when=begin), desde=pool.stamp(begin), hasta=pool.stamp(END))
        extra = dict(movement('extra', 'otro', 8, when=begin), monedero=1)
        self.operator.update(vigente_hasta=FEB, saldo_inicial='13.5', movimientos=[plan, extra],
                             futuros=[movement('next', 'plan', 100, 'pendiente', END)], renovacion='next')
        for bound in self.operator['externos'].values():
            bound.update(hasta=FEB, factura=0)
        self.operator['externos']['otros']['factura'] = 2 * rules.MICRO
        self.ledger.data['limites']['subscriptionCurrentPeriodEnd'] = pool.stamp(END)
        self.ledger.data['limites']['planIncluded']['periodEnd'] = pool.stamp(END)
        self.clock(START, raw=400000)

    def test_pool_y_ci_de_diciembre_a_enero(self):
        ci = 'bx_ci00001'
        self.h.api.sandbox(ci, name='ci-job-1', type='large', billingMultiplier=2,
                           archiveAfter=pool.stamp(START + 5100), ttlSeconds=5100)
        self.with_policies(0, ci=esc.CI)
        self.assertEqual(self.inside('cobertura', '--seco')[1]['resultado'], 'publicaria')
        status = self.inaugurate(at=START, raw=400000)
        projection = status['proyeccion']
        self.assertEqual(projection['months'], {'2026-12': 140 * rules.MICRO, '2027-01': 148 * rules.MICRO})
        self.assertEqual(len(projection['allocations']), 2)
        for parts in projection['allocations'].values():
            self.assertEqual([(p['month'], p['seconds']) for p in parts], [('2026-12', 1200), ('2027-01', 9200)])
        token = self.grant()['arriendo']
        self.assertIn('PATCH /sandboxes/' + esc.VM, self.calls())

        # El operador del mes nuevo ya está puesto. El libro aún cuenta el cargo de diciembre.
        self.operator.update(saldo_inicial='14.5', movimientos=self.operator['movimientos'][:1])
        self.declare()
        self.clock(JAN - 60, consumed=4 * 540)
        # Una pasada sin la espera automática hasta medianoche de cobertura.run.
        code, status = cobertura.locked_attempt(self.authority_pool()[0], False)
        self.assertEqual(code, 0, status)
        self.assertEqual((status['corte'], status['vigente_hasta']), (JAN - 60, JAN))
        self.assertEqual(status['proyeccion']['months'], projection['months'])
        self.assertIn('extra', self.book()['charges'])

        self.clock(JAN + 180, consumed=4 * 780)
        status, _ = self.generate()
        self.assertEqual(status['corte'], JAN + 180)
        self.assertEqual(status['proyeccion']['months'], {'2027-01': 148 * rules.MICRO})
        self.assertEqual(set(status['proyeccion']['allocations']), set(projection['allocations']))
        self.assertEqual(set(self.book()['charges']), {'next'})
        self.ledger.cli('latido', token, '--ttl', '3600')

    def only_december(self):
        self.declare()
        status, _ = self.generate('--inicio', expected=75)
        self.assertIn('mes sin cobertura', status['motivo'])
        self.shift(START, service=500)
        status = self.inaugurate(at=START)
        self.assertEqual(status['proyeccion']['months'], {'2026-12': 140 * rules.MICRO})

    def test_sin_futuros(self):
        del self.operator['renovacion']
        self.operator['futuros'] = []
        self.only_december()

    def test_falta_renovacion(self):
        del self.operator['renovacion']
        self.only_december()

    def test_renovacion_mal_formada(self):
        self.operator['renovacion'] = []
        self.only_december()

    def test_otro_importe(self):
        self.operator['futuros'][0]['usd'] = 99
        self.only_december()

    def test_otra_fecha(self):
        self.operator['futuros'][0]['fecha'] = pool.stamp(END + 1)
        self.only_december()

    def test_otro_tipo(self):
        self.operator['futuros'][0]['tipo'] = 'otro'
        self.only_december()

    def test_cota_corta(self):
        self.operator['externos']['ci']['hasta'] = FEB - 1
        self.only_december()

    def test_ciclo_que_termina_en_la_frontera(self):
        self.operator['movimientos'][0]['hasta'] = pool.stamp(JAN)
        self.operator['futuros'][0]['fecha'] = pool.stamp(JAN)
        self.ledger.data['limites']['subscriptionCurrentPeriodEnd'] = pool.stamp(JAN)
        self.ledger.data['limites']['planIncluded']['periodEnd'] = pool.stamp(JAN)
        self.clock(START)
        self.declare()
        status, _ = self.generate('--inicio', expected=75)
        self.assertIn('ciclo sin cobertura', status['motivo'])
        self.shift(START, service=500)
        status = self.inaugurate(at=START)
        self.assertEqual(set(status['proyeccion']['months']), {'2026-12'})

    def test_ciclo_cubre_febrero_entero_sin_renovacion(self):
        begin, end = FEB - 86400, FEB + 28 * 86400
        self.shift(FEB - 600)
        self.operator.update(saldo_inicial='14.5', vigente_hasta=end, futuros=[], movimientos=[
            dict(movement('plan', 'plan', 100, when=begin), desde=pool.stamp(begin), hasta=pool.stamp(end))])
        del self.operator['renovacion']
        for bound in self.operator['externos'].values():
            bound['hasta'] = end
        self.ledger.data['limites']['subscriptionCurrentPeriodEnd'] = pool.stamp(end)
        self.ledger.data['limites']['planIncluded']['periodEnd'] = pool.stamp(end)
        status = self.inaugurate(at=FEB - 600)
        self.assertEqual(status['proyeccion']['months'], {'2027-01': 148 * rules.MICRO, '2027-02': 248 * rules.MICRO})

    def test_tope_exacto_y_reserva_fuera_del_cruce(self):
        self.shift(START, service=300)
        self.operator['futuros'].append(movement('enero', 'otro', 148, 'pendiente', JAN))
        status = self.inaugurate(at=START, raw=400000)
        self.assertEqual(status['proyeccion']['months'], {'2026-12': 140 * rules.MICRO, '2027-01': 0})
        p, vm = self.authority_pool()
        with self.assertRaisesRegex(rules.Denied, 'tope mensual'):
            p.authority.expansion(vm, 'renew', 400)

    def test_tope_excedido_en_enero(self):
        self.operator['futuros'].append(movement('enero', 'otro', '148.000001', 'pendiente', JAN))
        self.declare()
        status, _ = self.generate('--inicio', expected=75)
        self.assertEqual(status['resultado'], 'deficit')
        self.assertIn('tope mensual', status['motivo'])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(CruceMes(name) for name in loader.getTestCaseNames(CruceMes) if name in vars(CruceMes))
