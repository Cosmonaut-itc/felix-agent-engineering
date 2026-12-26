"""Una sesión del corte que ya no está viva en Boat: ajena, del pool o de dueño dudoso; y el arranque que la halla."""
import json
import unittest
from unittest.mock import patch

import test_cobertura as base
import test_escenarios as esc
import test_pool as fixture
import admission as rules
import authority

pool = fixture.pool
NAME, VM, NOW, DOS, AJENA = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW), esc.DOS, base.ALIEN
CI_1, CI_2 = 'bx_ci00001', 'bx_ci00002'
AJENAS = (AJENA, CI_1, CI_2)
RESUME = ('POST', '/sandboxes/' + DOS + '/resume')
AUSENCIA = 'sesiones sin correspondencia física'


class Base(esc.Escenario):
    rate = 10

    def with_aliens(self, raw=600000, **change):
        """Un corte en NOW+180 con la VM del pool viva y tres ajenas de dos productores."""
        self.inaugurate(raw=self.with_policies(raw, ci=esc.CI, otros=esc.AJENA))
        self.tick(60)
        for key, name in ((AJENA, 'ajena'), (CI_1, 'ci-job-1'), (CI_2, 'ci-job-2')):
            self.h.api.sandbox(key, name=name, type='large', billingMultiplier=2, **change)
        self.passed(180)
        self.assertEqual(self.published()['sesiones'].keys(), {VM, *AJENAS})

    def gone(self, *keys, t=190, listed=True):
        """Para cada VM en NOW+t. Con `listed` falso, Boat tampoco la lista."""
        rows = pool.read_json(self.h.api.path)
        for key in keys:
            if listed:
                rows[key].update(state='archived', stoppedAt=pool.stamp(NOW + t))
            else:
                del rows[key]
        pool.atomic_json(self.h.api.path, rows)

    def events(self):
        return [row for path in self.h.state.rglob('*.jsonl')
                for row in map(json.loads, path.read_text().splitlines()) if row.get('evento') == 'rechazo']

    def missing(self, call=None):
        p, vm = self.authority_pool()
        with self.assertRaises(rules.Missing) as caught:
            (call or (lambda: p.authority.expansion(vm, 'renew', 9000)))()
        self.assertFalse(self.book()['blocked'])
        self.assertEqual(self.book()['expansions'], {})
        return caught.exception


class EntreCortes(Base):
    def test_ajenas_ausentes_no_piden_otro_corte(self):
        self.with_aliens()
        rows, before = pool.read_json(self.h.api.path), self.book()
        for i, (keys, listed) in enumerate((((CI_1,), True), ((CI_1, AJENA), True), (AJENAS, True), (AJENAS, False))):
            with self.subTest(ausentes=keys, listadas=listed):
                pool.atomic_json(self.h.api.path, rows)
                self.gone(*keys, listed=listed)
                self.at(200 + i)
                code, out, err = self.pedir(f'corrida-{i}')
                self.assertEqual(code, 0, err)
                self.assertEqual(self.cli('soltar', json.loads(out)['arriendo'])[0], 0)
                book = self.book()
                self.assertEqual((book['cutoff'], book['proof'], book['projection'], book['sessions'], book['blocked']),
                                 (NOW + 180, before['proof'], before['projection'], before['sessions'], False))
        self.assertEqual(self.events(), [])
        # El corte siguiente las cierra.
        self.passed(360)
        self.assertEqual(self.published()['sesiones'].keys(), {VM})

    def test_ajena_que_termina_y_vence_antes_del_corte_siguiente(self):
        self.with_aliens(archiveAfter=pool.stamp(NOW + 300))
        self.gone(*AJENAS, t=290)
        self.at(500)
        self.assertLess(self.published()['sesiones'][AJENA]['fin'], NOW + 500)
        code, _, err = self.pedir('tras-vencer')
        self.assertEqual((code, self.book()['cutoff'], self.book()['blocked']), (0, NOW + 180, False), err)

    def tight(self):
        """Tres ajenas con fin en NOW+400 y el crédito justo para un arranque. La VM del pool y la que arranca."""
        need, raw = 2 * (9000 + 100 + authority.RECOUNT), 600000
        for _ in range(2):
            self.setUp()
            self.roomy()
            self.with_aliens(raw, archiveAfter=pool.stamp(NOW + 300))
            raw -= min(self.book()['projection']['cycles'].values()) - need
        self.assertEqual(min(self.book()['projection']['cycles'].values()), need)
        self.assertEqual(self.published()['sesiones'][AJENA]['fin'], NOW + 400)
        p, vm = self.authority_pool()
        dos, = (vm for vm in p.candidates() if vm.id == DOS)
        return p, vm, dos

    def test_ajena_que_ya_no_se_lista_vale_hasta_su_fin(self):
        """Después no consta que parara dentro de lo contado, y pide otro corte."""
        p, vm, dos = self.tight()
        self.gone(CI_1, CI_2, t=290)
        self.gone(AJENA, listed=False)
        before = self.book()
        for t in (401, 500):
            self.at(t)
            for call in (lambda: p.authority.expansion(dos, 'resume', 9000),
                         lambda: p.authority.reserve(vm, self.vm(), 'vigilar')):
                with self.subTest(t=t), self.assertRaisesRegex(rules.Refresh, 'Boat no la lista'):
                    call()
        self.assertEqual(self.book(), before)
        self.at(400)
        p.authority.reserve(vm, self.vm(), 'vigilar')
        p.authority.expansion(dos, 'resume', 9000)
        self.assertEqual(len(self.book()['expansions']), 1)

    def test_pedir_corta_otra_vez_si_la_ajena_vencio_sin_listarse(self):
        self.tight()
        self.gone(*AJENAS, listed=False)
        self.at(500)
        code, _, err = self.pedir('vencida')
        self.assertEqual((code, self.book()['cutoff']), (0, NOW + 500), err)

    def test_ajena_que_paro_despues_de_su_fin_pide_otro_corte(self):
        """Con el crédito justo para un arranque: gastó más de lo que se le contó al máximo."""
        p, vm, dos = self.tight()
        self.gone(CI_1, CI_2, t=290)
        self.gone(AJENA, t=450)
        self.at(500)
        code, _, err = self.pedir('tardia', repo='ejemplo/dos')
        self.assertEqual(code, 75, err)
        self.assertEqual([line for line in self.calls() if line.startswith('POST')], [])
        for stop in (pool.stamp(NOW + 450), pool.stamp(NOW + 401), None):
            with self.subTest(stop=stop):
                self.h.api.sandbox(AJENA, state='archived', stoppedAt=stop)
                with self.assertRaisesRegex(rules.Refresh, 'sin parada dentro de su fin acreditado'):
                    p.authority.expansion(dos, 'resume', 9000)
                with self.assertRaisesRegex(rules.Refresh, 'sin parada dentro de su fin acreditado'):
                    p.authority.reserve(vm, self.vm(), 'vigilar')
        book = self.book()
        self.assertEqual((book['cutoff'], book['blocked'], book['expansions']), (NOW + 180, False, {}))
        self.gone(AJENA, t=400)
        p.authority.reserve(vm, self.vm(), 'vigilar')
        p.authority.expansion(dos, 'resume', 9000)
        self.assertEqual(len(self.book()['expansions']), 1)

    def test_lo_ausente_sigue_comprometido(self):
        """Un arranque que sólo cabría descontando las ajenas que terminaron se niega."""
        self.with_aliens()
        need = 2 * (9000 + 100 + authority.RECOUNT)
        self.raw -= min(self.book()['projection']['cycles'].values()) - need + 5000
        self.passed(360)
        free = min(self.book()['projection']['cycles'].values())
        one = 2 * (self.published()['sesiones'][AJENA]['fin'] - NOW - 360)
        self.assertTrue(free < need <= free + one, (free, need, one))
        self.gone(*AJENAS, t=370)
        self.at(380)
        p, _ = self.authority_pool()
        dos, = (vm for vm in p.candidates() if vm.id == DOS)
        with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente: crédito incluido'):
            p.authority.expansion(dos, 'resume', 9000)
        self.assertEqual(self.book()['expansions'], {})

    def test_falta_una_del_pool(self):
        self.with_aliens()
        self.gone(VM)
        self.at(200)
        error = self.missing()
        self.assertEqual(error.rows, [dict(id=VM, nombre=NAME, repo=fixture.REPO, pool=True)])
        self.assertIn(f'faltan 1, 1 del pool y 0 de dueño desconocido: {NAME} ({VM})', str(error))

    def test_faltan_una_ajena_y_una_del_pool(self):
        self.with_aliens()
        self.gone(VM, AJENA)
        self.at(200)
        error = self.missing()
        self.assertEqual({row['id']: (row['nombre'], row['repo'], row['pool']) for row in error.rows},
                         {VM: (NAME, fixture.REPO, True), AJENA: ('ajena', 'otro/repo', False)})
        self.assertIn('faltan 2, 1 del pool y 0 de dueño desconocido', str(error))

    def test_dueno_ilegible_o_ausente(self):
        row = dict(nombre='ajena', repo='otro/repo', fin=NOW)
        data = dict(sesiones={AJENA: row})
        self.assertEqual(rules.physical_inventory(data, [], now=NOW), {})
        for change in (dict(repo=None), dict(repo=''), dict(repo=7), dict(nombre=None), dict(nombre='')):
            with self.subTest(change=change), self.assertRaises(rules.Missing) as caught:
                rules.physical_inventory(dict(sesiones={AJENA: dict(row, **change)}), [], now=NOW)
            self.assertIsNone(caught.exception.rows[0]['pool'])
            self.assertIn('0 del pool y 1 de dueño desconocido', str(caught.exception))
        for field in ('nombre', 'repo'):
            with self.subTest(sin=field), self.assertRaises(rules.Missing) as caught:
                rules.physical_inventory(
                    dict(sesiones={AJENA: {k: v for k, v in row.items() if k != field}}), [], now=NOW)
            self.assertIsNone(caught.exception.rows[0]['pool'])

    def test_al_publicar_se_exige_exacto_y_se_dice_cual_falta(self):
        self.with_aliens()
        sample, before = authority.Authority.sample, self.book()

        def without(auth):
            data, limits, observed = sample(auth)
            return data, limits, [vm for vm in observed if vm['id'] != AJENA]
        self.at(360)
        with patch.object(authority.Authority, 'sample', without):
            code, status, _ = self.inside('cobertura')
        expected = [dict(id=AJENA, nombre='ajena', repo='otro/repo', pool=False)]
        self.assertEqual((code, status['resultado'], status['faltantes']), (75, 'rechazado', expected))
        self.assertIn(AUSENCIA, status['motivo'])
        self.assertEqual(self.book(), before)
        event, = self.events()
        self.assertEqual(event['faltantes'], expected)
        self.passed(361)
        self.assertNotIn('faltantes', self.status())

    def test_los_demas_rechazos_siguen(self):
        """Con otra ajena ausente a la vez, para que la ausencia no los tape."""
        self.with_aliens()
        self.gone(CI_1)
        rows = pool.read_json(self.h.api.path)
        self.at(200)
        p, vm = self.authority_pool()
        for key, change, kind, reason in (
                (AJENA, dict(billingMultiplier=4), rules.Refresh, 'VM ajena cambió'),
                (AJENA, dict(archiveAfter=pool.stamp(NOW + 20000)), rules.Refresh, 'VM ajena cambió'),
                (AJENA, dict(state='misterio'), rules.Refresh, 'estado de Boat desconocido'),
                ('bx_nueva001', dict(name='nadie', type='large', billingMultiplier=2), rules.Refresh, 'ni política'),
                (VM, dict(archiveAfter=pool.stamp(NOW + 20000)), rules.Denied, 'inventario físico incompatible')):
            with self.subTest(vm=key, change=change):
                pool.atomic_json(self.h.api.path, rows)
                self.h.api.sandbox(key, **change)
                with self.assertRaisesRegex(rules.Denied, reason) as caught:
                    p.authority.expansion(vm, 'renew', 9000)
                self.assertIs(type(caught.exception), kind)
                self.assertEqual(self.book()['expansions'], {})


class Arranque(Base):
    """El arranque de la segunda VM encuentra que la primera, del pool, ya paró."""

    def ready(self):
        self.h.config['vms'][1]['lugares'] = 1
        self.h.save()
        # Holgura bajo el tope mensual: aquí no se prueba cuánto reserva un arranque.
        for row in self.operator['movimientos']:
            if row['id'] == 'b':
                row['usd'] = '36.80'
        self.inaugurate(raw=600000)
        self.gone(VM, t=70)
        self.at(80)
        args = list(self.h.args())
        args[2] = 'ejemplo/dos'
        return args

    def cutting(self, after=lambda: None, real=True):
        """Anota cuántos arranques iban enviados en cada corte propio; `after` ocurre entre el corte y el reintento."""
        original, made = pool.Pool.refresh_coverage, []

        def refresh(control):
            made.append(len(self.h.writes()))
            # Un corte posterior a otro: no comparten hora.
            self.at(self.h.api.now - NOW + 1)
            if real:
                original(control)
            after()
        return patch.object(pool.Pool, 'refresh_coverage', refresh), made

    def posts(self):
        return [call[:2] for call in self.h.writes()]

    def test_un_corte_y_un_solo_arranque(self):
        args = self.ready()
        cutting, made = self.cutting()
        with cutting:
            code, out, err = self.inside(*args)
        # Uno antes de encender y el de siempre después, para acreditar la sesión que acaba de nacer.
        self.assertEqual((code, self.posts(), made), (0, [RESUME], [0, 1]), err)
        self.assertEqual(out['id'], DOS)

    def test_dos_rechazos_seguidos_no_encienden(self):
        args = self.ready()
        cutting, made = self.cutting(real=False)
        with cutting:
            code, _, err = self.inside(*args)
        self.assertEqual((code, self.posts(), made, self.book()['expansions']), (75, [], [0], {}), err)
        self.assertIn(f'{AUSENCIA}: faltan 1, 1 del pool y 0 de dueño desconocido: {NAME} ({VM})', err)
        events = [row for row in self.events() if AUSENCIA in row['motivo']]
        self.assertTrue(events)
        for event in events:
            self.assertEqual(event['faltantes'], [dict(id=VM, nombre=NAME, repo=fixture.REPO, pool=True)])
        self.assertFalse((self.h.state / 'vms' / 'vm-dos' / 'operacion.json').exists())

    def test_la_demanda_se_va_durante_el_corte(self):
        self.ready()
        cutting, made = self.cutting()
        asked = []

        def confirm(_):
            asked.append(True)
            if made:
                raise pool.WakeSkipped
        control = pool.Pool(pool.read_json(self.h.config_file), self.h.state, boat_factory=self.h.api.factory,
                            now=lambda: self.h.api.now)
        vm, = (item for item in control.candidates() if item.id == DOS)
        with cutting, pool.lock(vm.path / 'lock'), self.assertRaises(pool.WakeSkipped):
            control.send_power(vm, 'resume', before_resume=confirm)
        self.assertEqual((len(asked), self.posts(), self.book()['expansions']), (2, [], {}))

    def test_una_reserva_toma_la_vm_durante_el_corte(self):
        args, reserved = self.ready(), []

        def reserve():
            code, _, err = self.inside('reservar', '--repo', 'ejemplo/dos', '--lote', 'tren',
                                       '--clases', 'contract', '--ttl', '900')
            reserved.append((code, err))
        cutting, made = self.cutting(reserve)
        with cutting:
            code, _, err = self.inside(*args)
        self.assertEqual(reserved, [(0, '')])
        self.assertEqual((code, self.posts(), made, self.book()['expansions']), (75, [], [0], {}), err)

    def test_vigilar_anota_la_que_para_antes_de_apagarla(self):
        self.inaugurate(raw=600000)
        self.at(80)
        pool.atomic_json(self.h.state / 'vms' / NAME / 'pausa.json', {'desde': pool.stamp(NOW)})
        before_stop = authority.Authority.before_stop

        def late(*args):
            self.gone(VM, t=79)
            return before_stop(*args)
        with patch.object(authority.Authority, 'before_stop', late):
            self.inside('vigilar')
        event, = (row for row in self.events() if AUSENCIA in row['motivo'])
        self.assertEqual(event['faltantes'], [dict(id=VM, nombre=NAME, repo=fixture.REPO, pool=True)])
        self.assertEqual(self.posts(), [])


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for cls in (EntreCortes, Arranque):
        for name in loader.getTestCaseNames(cls):
            if name in vars(cls):
                suite.addTest(cls(name))
    return suite


if __name__ == '__main__':
    unittest.main(verbosity=2)
