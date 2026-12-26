"""Hechos de Boat entre dos cortes: el /limits real, sandboxes que aparecen o transitan y reservas sin efecto.

Boat doble con la forma completa del /limits real (valores sintéticos), reloj
controlado y entrada instalada. Lo volátil nunca bloquea; lo contractual y el
dinero sin explicar, sí; una sandbox nueva se cuenta dentro de la política de
su productor o pide otro corte, que pedir absorbe en la misma llamada.
"""
import json
import unittest
from unittest.mock import patch

import test_cobertura as base
import test_escenarios as esc
import test_pool as fixture
import admission as rules
import authority
import boat_api

pool = fixture.pool
NAME, VM, NOW, DOS = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW), esc.DOS


class Base(esc.Escenario):
    def always_on(self):
        self.h.config['vms'][0]['inactividad_min'] = None
        self.h.save()

    def live(self, **change):
        """Los límites vivos con cambios por ruta con puntos."""
        limits = json.loads(json.dumps(self.h.api.limits))
        for path, value in change.items():
            target, *keys = [limits] + path.split('.')[:-1]
            for key in keys:
                target = target[key]
            target[path.split('.')[-1]] = value
        return limits

    def org_start(self, t):
        """Un sandbox del CI arranca en la misma org: Boat mueve los contadores de cada ventana."""
        limits = self.live()
        for window in ('day', 'hour', 'minute'):
            limits['starts'][window]['remaining'] -= 1
            limits['starts'][window]['used'] += 1
        limits['activeSandboxes'] += 1
        self.at(t, limits=limits)
        return limits

    def stops(self):
        return [c for c in self.h.api.calls if c[0] == 'POST' and c[1].endswith('/stop')]

    def gen(self, *args):
        return self.cli('cobertura', *args)


class LimitesReales(Base):
    """A-06 y B-04: campos del /limits real que cambian sin consumo del pool."""

    def test_a06a_control(self):
        self.inaugurate()
        self.passed(200)
        self.at(260)
        code, _, err = self.pedir('control')
        self.assertEqual(code, 0, err)

    def test_a06b_arranque_de_la_org_no_cierra_pedir(self):
        self.inaugurate()
        self.passed(200)
        self.org_start(260)
        code, _, err = self.pedir('tras-arranque-ci')
        self.assertEqual(code, 0, err)
        self.assertFalse(self.book()['blocked'])
        self.passed(380)
        self.at(400)
        code, _, err = self.pedir('tras-pasada')
        self.assertEqual(code, 0, err)

    def test_a06c_solo_remaining_baja(self):
        self.inaugurate()
        self.passed(200)
        self.at(260, limits=self.live(**{'starts.day.remaining': self.h.api.limits['starts']['day']['remaining'] - 1}))
        code, _, err = self.pedir('solo-remaining')
        self.assertEqual(code, 0, err)

    def test_a06d_ventana_de_24h_libera_un_arranque(self):
        self.inaugurate()
        self.passed(200)
        day = self.h.api.limits['starts']['day']
        self.at(260, limits=self.live(**{'starts.day.remaining': day['remaining'] + 1,
                                         'starts.day.used': day['used'] - 1}))
        code, _, err = self.pedir('ventana-24h')
        self.assertEqual(code, 0, err)
        self.assertFalse(self.book()['blocked'])

    def test_a06e_vigilar_tras_arranque_de_la_org(self):
        self.always_on()
        self.inaugurate()
        self.passed(200)
        self.org_start(300)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stops(), [])
        self.assertEqual(self.vm()['state'], 'ready')
        self.assertFalse(self.book()['blocked'])

    def test_a06f_horas_del_plan_con_decimales(self):
        # Boat informa horas en float; aquí sin redondear, el caso más largo.
        self.clock(NOW, 193200)
        limits = self.live(**{'planIncluded.vmHoursRemaining': 193200 / 3600})
        self.h.api.limits = limits
        pool.atomic_json(self.home / 'limits', limits)
        self.declare()
        code, out, err = self.gen('--inicio')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['resultado'], 'publicado')

    def test_horas_del_plan_incompatibles_con_el_saldo(self):
        self.inaugurate()
        self.passed(200)
        self.at(260)
        hours = self.h.api.limits['planIncluded']['vmHoursRemaining']
        limits = self.live(**{'planIncluded.vmHoursRemaining': round(hours + 0.5, 2)})
        self.h.api.limits = limits
        pool.atomic_json(self.home / 'limits', limits)
        code, _, err = self.pedir('horas')
        self.assertEqual(code, 75)
        self.assertIn('horas del plan incompatibles con el saldo incluido', err)

    def test_b04_control_vigilar_y_pedir(self):
        self.always_on()
        self.inaugurate()
        self.passed(200)
        self.at(260)
        code, _, err = self.pedir('control')
        self.assertEqual(code, 0, err)
        code, _, err = self.inside('vigilar')
        self.assertEqual((code, self.stops()), (0, []), err)

    def test_b04a_pedir_tras_arranque_del_ci(self):
        self.inaugurate()
        self.passed(200)
        self.at(260, limits=self.live(**{'activeSandboxes': 2, 'starts.minute.remaining': 8,
                                         'starts.hour.remaining': 57, 'canStart': False}))
        code, _, err = self.pedir('tras-arranque-ci')
        self.assertEqual(code, 0, err)
        self.assertFalse(self.book()['blocked'])
        self.at(300)
        code, _, err = self.pedir('siguiente')
        self.assertEqual(code, 0, err)

    def test_b04b_vigilar_tras_arranque_del_ci(self):
        self.always_on()
        self.inaugurate()
        self.passed(200)
        self.at(300, limits=self.live(**{'activeSandboxes': 2, 'starts.minute.remaining': 8,
                                         'starts.hour.remaining': 57}))
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stops(), [])
        self.assertEqual(self.vm()['state'], 'ready')

    def test_b04c_ventana_horaria_sin_actividad(self):
        self.inaugurate()
        self.passed(200)
        self.at(260, limits=self.live(**{'starts.hour.remaining': 59}))
        code, _, err = self.pedir('ventana-horaria')
        self.assertEqual(code, 0, err)

    def test_campo_nuevo_y_volatiles_no_cierran(self):
        self.always_on()
        self.inaugurate()
        self.passed(200)
        limits = self.live(**{'liveUsageSeconds': 1234, 'last24hUsageSeconds': 99999, 'startWindowFull': True,
                              'creditUsedSeconds': 7, 'keepGoing.summary': ['otro'], 'features': []})
        limits['campoQueBoatAnadio'] = {'lo': 'que sea'}
        self.at(260, limits=limits)
        code, _, err = self.pedir('campo-nuevo')
        self.assertEqual(code, 0, err)
        code, _, err = self.inside('vigilar')
        self.assertEqual((code, self.stops()), (0, []), err)
        self.assertFalse(self.book()['blocked'])

    def test_contractual_que_cambia_bloquea(self):
        cases = {
            'subscriptionQuotaSeconds': lambda v: v + 3600,
            'startLimits': lambda v: dict(v, perDay=v['perDay'] + 1),
            'currentLimits': lambda v: dict(v, activeSandboxes=v['activeSandboxes'] + 1),
            'keepGoing': lambda v: dict(v, capDollars=v['capDollars'] + 1),
            'planIncluded': lambda v: dict(v, vmHours=v['vmHours'] + 1),
        }
        for i, (field, change) in enumerate(cases.items()):
            with self.subTest(campo=field):
                self.setUp()
                self.inaugurate()
                self.passed(200)
                limits = self.live()
                limits[field] = change(limits[field])
                self.at(260, limits=limits)
                self.tick(260)
                code, _, err = self.pedir('contrato-' + str(i))
                self.assertEqual(code, 75)
                self.assertIn('límites cambiaron fuera del consumo', err)
                self.assertTrue(self.book()['blocked'])

    def test_arranque_con_coste_no_enciende(self):
        self.inaugurate()
        self.passed(200)
        self.at(260, limits=self.live(nextStartDollars=0.01))
        code, _, err = self.pedir('encender', repo='ejemplo/dos')
        self.assertEqual(code, 75)
        self.assertIn('arranque con coste en Boat', err)
        self.assertNotIn(('POST', '/sandboxes/' + DOS + '/resume', None), self.h.api.calls)


class EntreCortes(Base):
    """B-05: una sandbox que aparece o transita entre dos cortes."""
    rate = 10

    def setup_ci(self):
        raw = self.with_policies(600000, ci=esc.CI)
        self.inaugurate(raw=raw)
        self.passed(180)

    def test_b05a_ci_aparece_entre_cortes_pedir(self):
        self.setup_ci()
        self.tick(200)
        self.h.api.sandbox('bx_ci00001', name='ci-job-1', type='large', billingMultiplier=2)
        self.at(230)
        code, _, err = self.pedir('ci-entre-cortes')
        self.assertEqual(code, 0, err)
        self.assertFalse(self.book()['blocked'])
        # Contada dentro de la política: pedir no necesitó otro corte.
        self.assertEqual(self.book()['cutoff'], NOW + 180)
        self.passed(360)
        self.assertEqual(len(self.published()['externos']['ci']['incluye']), 1)

    def test_b05b_ci_aparece_entre_cortes_vigilar(self):
        self.always_on()
        self.setup_ci()
        self.tick(250)
        self.h.api.sandbox('bx_ci00001', name='ci-job-1', type='large', billingMultiplier=2)
        self.at(300)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stops(), [])
        self.assertFalse(self.book()['blocked'])

    def test_b05c_ci_arrancando(self):
        self.always_on()
        self.setup_ci()
        self.tick(250)
        self.h.api.sandbox('bx_ci00001', name='ci-job-1', type='large', billingMultiplier=2, state='provisioning')
        self.at(300)
        code, _, err = self.pedir('ci-arrancando')
        self.assertEqual(code, 0, err)
        code, _, err = self.inside('vigilar')
        self.assertEqual((code, self.stops()), (0, []), err)
        # El generador publica con la sandbox en transición.
        self.passed(360)
        self.assertIn('bx_ci00001', self.published()['sesiones'])

    def test_b05d_vm_del_pool_arrancando(self):
        self.roomy()
        self.setup_ci()
        self.at(200)
        code, _, err = self.pedir('encender', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.h.api.sandbox(DOS, state='provisioning')
        self.at(230)
        code, _, err = self.pedir('mientras-arranca')
        self.assertEqual(code, 0, err)
        self.assertFalse(self.book()['blocked'])

    def test_cota_de_la_politica(self):
        """La cuenta de claim: tope de VM vivas y segundos dentro de lo incluido del productor."""
        policy = dict(nombre='ci-job-[0-9]+', tope=2, factor=2, cola_s=100, tipo='large')
        data = dict(corte=NOW, sesiones={}, politicas=dict(ci=policy),
                    externos=dict(ci=dict(incluidos=2 * 2 * 9100, incluye=[])))

        def vm(i, **change):
            return dict(dict(id='bx_ci%05d' % i, name='ci-job-%d' % i, type='large', billingMultiplier=2,
                             state='provisioning', archiveAfter=pool.stamp(NOW + 9000)), **change)
        rules.claim(data, [vm(1), vm(2)], [vm(1), vm(2)])
        for fragment, rows in (('cota de su política', [vm(1), vm(2), vm(3)]),
                               ('cota de su política', [vm(1, archiveAfter=pool.stamp(NOW + 20000))]),
                               ('ni política', [vm(1, name='otra-cosa')]),
                               ('sin plazo', [vm(1, archiveAfter=None)]),
                               ('distinta de su política', [vm(1, billingMultiplier=4)]),
                               ('distinta de su política', [vm(1, type='xlarge')])):
            with self.subTest(fragment=fragment, filas=rows):
                with self.assertRaisesRegex(rules.Refresh, fragment):
                    rules.claim(data, rows, rows)

    def test_vm_sin_politica_ni_sesion_no_se_publica(self):
        self.always_on()
        self.setup_ci()
        self.tick(200)
        self.h.api.sandbox('bx_sinpoli1', name='desconocida', type='large', billingMultiplier=2)
        self.at(230)
        # Entre cortes: pide otro corte, no bloquea ni apaga la VM cubierta.
        code, _, err = self.inside('vigilar')
        self.assertEqual((code, self.stops()), (0, []), err)
        code, _, err = self.pedir('sin-politica')
        self.assertEqual(code, 75)
        self.assertFalse(self.book()['blocked'])
        # En el corte siguiente: sin garantía ni política, no se publica.
        self.at(360)
        code, status, err = self.inside('cobertura')
        self.assertEqual(code, 75, err)
        self.assertEqual(status['resultado'], 'rechazado')
        self.assertNotIn('bx_sinpoli1', self.published()['sesiones'])


class Reserva(Base):
    """A-07: la reserva de un emisor muerto sigue contada mientras Boat puede aplicar su petición."""

    def test_a07_reserva_sigue_y_patch_tardio_no_pasa_el_tope(self):
        # Mes con USD 249.70 cargados: quedan USD 0.29 tras la cota externa. Cada petición cabe sola; las dos, no.
        self.rate = 10
        for row in self.operator['movimientos']:
            if row['id'] == 'b':
                row['usd'] = '136.70'
        self.declare()
        # Con crédito para ambas peticiones se aísla la negativa por tope mensual.
        self.inaugurate(raw=240000)
        self.passed(180)
        p, vm = self.authority_pool()
        first = p.authority.expansion(vm, 'renew', 9000)
        item, = self.book()['expansions'].values()
        self.assertEqual(min(self.book()['projection']['months'].values()), 290000)
        self.assertEqual(item['micro'], 182000)
        self.at(200)
        code, _, err = self.pedir('encender-control', repo='ejemplo/dos')
        self.assertEqual(code, 75)
        self.assertIn('reserva insuficiente: tope mensual', err)

        def timeout():
            # La petición salió; el cliente agota su espera y Boat la aplica después.
            raise boat_api.BoatError('petición a Boat no confirmada')
        with self.assertRaises(boat_api.BoatError):
            first.send(timeout)
        with patch.object(authority, 'pid_alive', return_value=False):
            self.passed(260)
            self.assertEqual([e['state'] for e in self.book()['expansions'].values()], ['pendiente'])
            self.at(300)
            code, _, err = self.pedir('encender', repo='ejemplo/dos')
            self.assertEqual(code, 75)
            self.assertIn('reserva insuficiente: tope mensual', err)
            self.assertNotIn(('POST', '/sandboxes/' + DOS + '/resume', None), self.h.api.calls)
            # Boat aplica el PATCH tardío: la reserva lo cubre, el comprometido no pasa del margen.
            self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + 310 + 9000))
            self.passed(400)
        reservations = list(self.book()['expansions'].values())
        self.assertEqual([e['state'] for e in reservations], ['respondida'])
        self.assertEqual((reservations[0]['seconds'], reservations[0]['micro']), (18460, 184600))

    def test_cola_y_factor_acotados(self):
        for field, value, fragment in (('cola_s', authority.COLA_MAX + 1, 'cola_s de ' + NAME + ' por encima de 600 s'),
                                       ('factor', authority.FACTOR_MAX + 1, 'factor de ' + NAME + ' por encima de 4')):
            with self.subTest(campo=field):
                self.setUp()
                self.inaugurate()
                self.operator['garantias'][NAME][field] = value
                self.declare()
                if field == 'factor':
                    # Boat informa el mismo multiplicador: sólo queda el máximo de la autoridad.
                    self.h.api.sandbox(VM, billingMultiplier=value)
                self.at(200)
                self.rejected(fragment)


class Ciclo(Base):
    """Cambio de ciclo: el rechazo dice qué editar y la pasada siguiente publica."""

    def test_cambio_de_ciclo_con_motivo(self):
        self.inaugurate()
        self.passed(200)
        end = '2026-12-02T00:00:00Z'
        limits = self.live(subscriptionCurrentPeriodEnd=end, **{'planIncluded.periodEnd': end})
        self.at(260, limits=limits)
        status = self.rejected('añade a movimientos de operador.json el plan del ciclo nuevo')
        self.assertIn(end, status['motivo'])
        for row in self.operator['movimientos']:
            if row['tipo'] == 'plan':
                row.update(desde='2026-11-02T00:00:00Z', hasta=end)
        self.declare()
        self.at(320, limits=limits)
        code, status, err = self.inside('cobertura')
        self.assertNotIn('plan del ciclo nuevo', str(status.get('motivo') if isinstance(status, dict) else err))


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for cls in (LimitesReales, EntreCortes, Reserva, Ciclo):
        for name in loader.getTestCaseNames(cls):
            if name in vars(cls):
                suite.addTest(cls(name))
    return suite


if __name__ == '__main__':
    unittest.main(verbosity=2)
