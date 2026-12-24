"""Un pedido al que sólo le falta un corte espera y reintenta, sin candado, sin lugar y sin puesto en la fila.

Autoridad, generador y libro reales sobre Boat doble. El reloj avanza en cada sueño del pedido, y cada prueba
cambia el mundo a mitad de la espera con `at_nap`.
"""
import os
import time
import unittest
from unittest.mock import patch

import test_entre_cortes as entre
import test_escenarios as esc
import test_pool as fixture

import authority
import cobertura

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)
CI, OTHER = 'bx_ci00001', 'bx_abcdefgh'


class EsperaCorte(entre.Base):
    rate = 10
    charged = False

    def setUp(self):
        super().setUp()
        self.slept, self.changes = 0, {}
        real = time.monotonic
        for patched in (patch.multiple(pool, CUT_WAIT=300, CUT_WAIT_NO_QUEUE=120),
                        patch.object(pool.time, 'monotonic', lambda: real() + self.slept)):
            patched.start()
            self.addCleanup(patched.stop)
        self.h.api.sleep = self.nap

    def nap(self, seconds):
        self.slept += seconds
        elapsed = self.h.api.now - NOW + seconds
        self.tick(elapsed)
        if self.charged:
            self.clock(NOW + elapsed, consumed=int(self.rate * elapsed))
        for moment in [m for m in self.changes if m <= self.slept]:
            self.changes.pop(moment)()

    def at_nap(self, seconds, change):
        self.changes[seconds] = change

    def cut_missing(self, elapsed=230):
        """Una VM de CI terminó tras el corte y el generador no puede publicar otro."""
        raw = self.with_policies(600000, ci=esc.CI)
        self.inaugurate(raw=raw)
        self.tick(150)
        self.h.api.sandbox(CI, name='ci-job-1', type='large', billingMultiplier=2)
        self.passed(180)
        self.at(elapsed)
        self.h.api.sandbox(CI, state='archived', stoppedAt=pool.stamp(NOW + 200))
        self.operator_file.unlink()

    def ci_stopped(self):
        """Una VM de CI paró tras el corte y la del pool está apagada. El generador sí puede publicar."""
        self.roomy()
        self.cut_missing()
        self.declare()
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 200))

    def slow_passes(self, seconds, after=lambda: None):
        """Cada pasada tarda `seconds`. `after` ocurre al terminar cada una."""
        attempt = cobertura.attempt

        def slow(*args):
            self.nap(seconds)
            result = attempt(*args)
            after()
            return result
        patched = patch.object(cobertura, 'attempt', slow)
        patched.start()
        self.addCleanup(patched.stop)

    def boots_in(self, seconds):
        """Boat confirma el arranque `seconds` después de recibirlo."""
        nap, sent = self.h.api.sleep, []

        def boot(slept):
            nap(slept)
            if self.vm()['state'] == 'provisioning':
                sent.append(self.slept)
                if self.slept - sent[0] >= seconds:
                    self.h.api.sandbox(VM, state='ready')
        self.h.api.sleep = boot

    def add_other(self, **state):
        """Otra VM del mismo proyecto."""
        self.h.config['vms'][1]['repo'] = fixture.REPO
        path = self.h.state / 'vms/vm-dos/registro.json'
        pool.atomic_json(path, dict(pool.read_json(path), repo=fixture.REPO))
        self.h.save()
        self.ledger.install()
        patched = patch.object(authority, '__file__', str(self.ledger.command.resolve().parent / 'authority.py'))
        patched.start()
        self.addCleanup(patched.stop)
        self.h.api.sandbox(OTHER, type='large', billingMultiplier=2, **state)

    def resumes(self):
        return [call[1].split('/')[2] for call in self.h.writes() if call[1].endswith('/resume')]

    def ask(self, run='espera', *extra):
        return self.inside('pedir', '--repo', fixture.REPO, '--corrida', run, '--clase', 'contract', *extra)

    def waits(self):
        return [item for item in self.h.journal() if item['evento'] == 'espera_corte']

    def turns(self):
        return [pool.read_json(path) for path in (self.h.state / 'espera').glob('*.json')]

    def assert_rejected(self, cause, code, out, err):
        self.assertEqual(code, 75, err)
        self.assertFalse(out)
        self.assertTrue(err.startswith(f'boat-pool: {cause}: '), err)
        self.assertEqual(self.turns(), [])
        self.assertNotIn(('concedido', 'espera'),
                         [(item['evento'], item.get('corrida')) for item in self.h.journal()])

    def test_el_corte_se_arregla_a_tiempo(self):
        self.cut_missing()
        seen = []

        def look():
            turn, = self.turns()
            with pool.lock(self.h.state / 'vms' / NAME / 'lock', wait=False) as free:
                seen.append((free, turn['sin_corte'], turn['reanudando'],
                             pool.epoch(turn['vence']) > self.h.api.now + 60))
            self.assertFalse(list((self.h.state / 'vms' / NAME / 'arriendos').glob('*.json')))
        self.at_nap(5, look)
        self.at_nap(40, self.declare)
        code, out, err = self.ask()
        self.assertEqual(code, 0, err)
        self.assertEqual(out['vm'], NAME)
        self.assertEqual(seen, [(True, True, None, True)])
        self.assertTrue(40 <= self.slept <= 46, self.slept)
        event, = self.waits()
        self.assertEqual((event['corrida'], event['repo']), ('espera', fixture.REPO))
        self.assertIn('sesiones sin correspondencia física', event['motivo'])
        self.assertFalse([item for item in self.h.journal() if item['evento'] == 'rechazo'])

    def check_never_fixed(self, least, most, *extra):
        self.cut_missing()
        self.slow_passes(1)
        code, out, err = self.ask('espera', *extra)
        self.assert_rejected('puerta', code, out, err)
        self.assertIn('sesiones sin correspondencia física', err)
        self.assertTrue(least <= self.slept <= most, self.slept)
        self.assertEqual(len(self.waits()), 1)
        self.assertEqual(len([item for item in self.h.journal() if item['evento'] == 'rechazo']), 1)

    def test_el_corte_no_se_arregla(self):
        self.check_never_fixed(90, 110)

    def test_el_corte_no_se_arregla_y_el_pedido_admite_espera(self):
        # Los 300 s cuentan desde que entra el pedido: no se suman a los 180 de `--esperar`.
        self.check_never_fixed(270, 290, '--esperar', '180')

    def test_con_el_ultimo_corte_vencido_no_espera(self):
        self.cut_missing(elapsed=180 + 901)
        code, out, err = self.ask()
        self.assert_rejected('puerta', code, out, err)
        self.assertEqual((self.slept, self.waits()), (0, []))

    def test_el_freno_entra_mientras_espera(self):
        self.cut_missing()
        self.at_nap(20, lambda: self.assertEqual(self.h.run_cli('pausar', NAME)[0], 0))
        self.assert_rejected('sin_vm', *self.ask())
        self.assertTrue(20 <= self.slept <= 21, self.slept)

    def test_el_bloqueo_entra_mientras_espera(self):
        self.cut_missing()

        def block():
            limits = self.live()
            limits['subscriptionQuotaSeconds'] += 3600
            self.at(self.h.api.now - NOW, limits=limits)
            self.declare()
        self.at_nap(20, block)
        self.assert_rejected('puerta', *self.ask())
        self.assertTrue(self.book()['blocked'])
        self.assertTrue(20 <= self.slept <= 31, self.slept)

    def test_el_saldo_se_acaba_mientras_espera(self):
        self.cut_missing()

        def spend():
            self.clock(self.h.api.now, raw=2000)
            self.declare()
        self.at_nap(20, spend)
        self.assert_rejected('puerta', *self.ask())
        self.assertEqual(self.status()['resultado'], 'deficit')
        self.assertTrue(20 <= self.slept <= 31, self.slept)

    def test_quien_espera_cede_su_puesto(self):
        self.h.config['vms'][0]['lugares'] = 1
        self.h.save()
        self.cut_missing()
        other = []

        def arrive():
            self.declare()
            other.append(self.ask('otra'))
        self.at_nap(3, arrive)
        self.assert_rejected('sin_lugar', *self.ask())
        self.assertEqual(other[0][0], 0, other[0][2])

    def test_con_la_vm_apagada_espera_menos(self):
        self.cut_missing()
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 200))
        code, out, err = self.ask()
        self.assert_rejected('puerta', code, out, err)
        self.assertTrue(14 <= self.slept <= 35, self.slept)
        self.assertEqual(self.h.writes(), [])

    def check_worst_case(self, fixed, launcher, *extra):
        """El corte llega en el último intento y Boat no confirma nunca el arranque."""
        self.roomy()
        self.cut_missing()
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 200))
        self.slow_passes(10)
        self.at_nap(fixed, self.declare)
        code, out, err = self.ask('espera', *extra)
        self.assert_rejected('api', code, out, err)
        self.assertIn(pool.POWER_UNCONFIRMED, err)
        self.assertTrue([call for call in self.h.writes() if call[1].endswith('/resume')])
        self.assertTrue(fixed + pool.RESUME_TIMEOUT <= self.slept <= launcher, self.slept)

    def test_la_peor_suma_cabe_en_el_lanzador_sin_espera(self):
        self.check_worst_case(12, 480)

    def test_la_peor_suma_cabe_en_el_lanzador_con_espera(self):
        self.check_worst_case(192, 870, '--esperar', '180')

    def test_tras_encender_la_vm_conserva_su_pasada(self):
        # El arranque pasa del tope de la espera: el corte que siempre falta después lo publica la pasada propia.
        for boot, extra in ((100, ()), (280, ('--esperar', '180'))):
            with self.subTest(boot=boot):
                self.ci_stopped()
                self.boots_in(boot)
                code, out, err = self.ask('espera', *extra)
                self.assertEqual((code, out and out['vm']), (0, NAME), err)
                self.assertEqual(self.resumes(), [VM])
                self.assertEqual(len(self.waits()), 1)
                self.doCleanups()
                self.setUp()

    def test_la_pasada_del_ultimo_intento_no_vence_el_turno(self):
        self.cut_missing()
        self.slow_passes(38)
        self.at_nap(100, self.declare)
        code, out, err = self.ask()
        self.assertEqual((code, out and out['vm']), (0, NAME), err)
        self.assertTrue(130 < self.slept, self.slept)

    def test_con_pasadas_lentas_la_causa_sigue_siendo_el_corte(self):
        self.cut_missing()
        passes = []
        self.slow_passes(38, lambda: passes.append(round(self.slept)))
        self.assert_rejected('puerta', *self.ask())
        # Una por intento: la de la espera vale por la propia del reintento.
        self.assertEqual(passes, [38, 91, 144])
        self.assertEqual(len([item for item in self.h.journal() if item['evento'] == 'rechazo']), 1)

    def test_el_candado_ocupado_al_reintentar_no_lo_rechaza(self):
        self.cut_missing()
        self.at_nap(10, self.declare)
        held = []

        def take():
            if self.slept and not held:
                held.append(pool.lock(self.h.state / 'vms' / NAME / 'lock'))
                held[0].__enter__()
                self.at_nap(self.slept + 5, lambda: held[0].__exit__(None, None, None))
        self.slow_passes(0, take)
        code, out, err = self.ask()
        self.assertEqual((code, out and out['vm']), (0, NAME), err)
        self.assertTrue(held)

    def test_otro_turno_delante_al_reintentar_no_lo_rechaza(self):
        # Los pedidos que esperan el mismo corte reintentan a la vez y sólo uno va primero en la fila.
        self.cut_missing()
        self.at_nap(10, self.declare)
        path = self.h.state / 'espera' / ('f' * 32 + '.json')

        def arrive():
            if self.slept and not path.exists():
                turn, = self.turns()
                turn.pop('sin_corte')
                pool.atomic_json(path, dict(turn, turno=path.stem, corrida='delante', orden=turn['orden'] - 1))
                self.at_nap(self.slept + 5, path.unlink)
        self.slow_passes(0, arrive)
        code, out, err = self.ask()
        self.assertEqual((code, out and out['vm']), (0, NAME), err)
        self.assertTrue(19 <= self.slept <= 22, self.slept)

    def test_no_enciende_una_vm_pasado_el_tope_del_arranque(self):
        self.roomy()
        self.cut_missing()

        def off():
            self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(self.h.api.now - 1))
            self.declare()
        self.at_nap(80, off)
        code, out, err = self.ask()
        self.assert_rejected('puerta', code, out, err)
        self.assertIn('sin tiempo para encender', err)
        self.assertEqual(self.resumes(), [])

    def started_after_the_cut(self):
        """La VM encendió después del corte, sigue lista y el generador no puede publicar otro."""
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW - 5), type='large', billingMultiplier=2)
        self.inaugurate(raw=600000)
        self.passed(100)
        self.at(130)
        self.inside('encender', NAME)
        self.h.api.sandbox(VM, state='ready')
        self.at(135)
        self.inside('encender', NAME)
        self.at(200)
        self.operator_file.unlink()
        self.slept = 0

    def test_el_corte_que_falta_a_una_vm_no_detiene_a_la_otra(self):
        self.roomy()
        self.add_other(state='ready', stoppedAt=None)
        self.started_after_the_cut()
        code, out, err = self.ask()
        self.assertEqual((code, out and out['vm'], self.slept), (0, 'vm-dos', 0), err)

    def test_si_no_hay_otra_vm_espera_el_corte_que_le_falta(self):
        self.roomy()
        self.started_after_the_cut()
        self.at_nap(20, self.declare)
        code, out, err = self.ask()
        self.assertEqual((code, out and out['vm']), (0, NAME), err)
        self.assertIn('expansión posterior al corte', self.waits()[0]['motivo'])

    def test_tras_hacer_fila_conserva_su_pasada(self):
        # Su pasada arregla el corte, otro pedido llena la VM y, al vaciarse, vuelve a faltar un corte pasado el tope.
        self.charged = True
        self.h.config['vms'][0]['lugares'] = 1
        self.h.save()
        self.cut_missing()
        other, refresh = [], pool.Pool.refresh_coverage

        def arrive(*args):
            own = refresh(*args)
            if self.slept and not other:
                other.append(self.ask('otra'))
            return own
        self.at_nap(3, self.declare)
        self.at_nap(200, lambda: self.h.api.sandbox('bx_ci00002', name='ci-job-2', type='large',
                                                    billingMultiplier=2))
        for moment in (210, 390):
            self.at_nap(moment, lambda: self.inside('cobertura'))
        self.at_nap(420, lambda: self.h.api.sandbox('bx_ci00002', state='archived',
                                                    stoppedAt=pool.stamp(self.h.api.now - 1)))
        self.at_nap(425, lambda: self.inside('soltar', other[0][1]['arriendo']))
        with patch.object(pool.Pool, 'refresh_coverage', arrive):
            code, out, err = self.ask('espera', '--esperar', '1800')
        self.assertEqual([code for code, _, _ in other], [0], other)
        self.assertEqual((code, out and out['vm']), (0, NAME), err)
        self.assertTrue(425 <= self.slept <= 427, self.slept)

    def two_vms(self):
        """Dos VM del mismo proyecto, la segunda apagada, y Boat cobra durante la espera."""
        self.charged = True
        self.roomy()
        self.h.config['vms'][0]['lugares'] = 1
        self.h.save()
        raw = self.with_policies(600000, ci=esc.CI)
        self.add_other(state='archived', stoppedAt=pool.stamp(NOW - 5))
        self.inaugurate(raw=raw)
        self.tick(150)
        self.h.api.sandbox(CI, name='ci-job-1', type='large', billingMultiplier=2)
        self.passed(180)
        self.at(230)

    def ci_stops(self):
        self.h.api.sandbox(CI, state='archived', stoppedAt=pool.stamp(NOW + 229))
        self.operator_file.unlink()

    def other_starts(self, sleep):
        """Otra corrida enciende la segunda VM y la sigue con `sleep`."""
        with patch.object(self.h.api, 'sleep', sleep):
            return self.inside('encender', 'vm-dos')

    def test_una_pasada_ajena_no_gasta_la_propia(self):
        self.two_vms()
        self.assertEqual(self.ask('ocupa')[0], 0)
        self.ci_stops()

        def publish():
            self.declare()
            self.inside('cobertura')
        self.at_nap(3, publish)
        self.at_nap(8, lambda: self.other_starts(lambda _: self.h.api.sandbox(OTHER, state='ready')))
        code, out, err = self.ask('espera', '--esperar', '180')
        self.assertEqual((code, out and out['vm']), (0, 'vm-dos'), err)
        self.assertTrue(14 <= self.slept <= 16, self.slept)

    def test_no_sigue_un_arranque_ajeno_pasado_el_tope(self):
        # Quien enciende tiene el candado justo cuando este pedido reintenta.
        class Cut(BaseException):
            pass

        def cut(_):
            raise Cut
        self.two_vms()
        self.ci_stops()
        held, waited = [], pool.Pool.wait_cut

        def start():
            self.declare()
            self.assertEqual(self.ask('ocupa')[0], 0)
            with self.assertRaises(Cut):
                self.other_starts(cut)
            held.append(pool.lock(self.h.state / 'vms/vm-dos/lock'))

        def collide(*args):
            own = waited(*args)
            if held and not held[1:]:
                held.append(held[0].__enter__())
                self.at_nap(self.slept + 0.1, lambda: held[0].__exit__(None, None, None))
            return own
        self.at_nap(80, start)
        with patch.object(pool.Pool, 'wait_cut', collide):
            code, out, err = self.ask()
        self.assert_rejected('puerta', code, out, err)
        self.assertIn('sin tiempo para encender', err)
        self.assertEqual(len(held), 2)
        self.assertLess(self.slept, 110)

    def test_muere_quien_pidio_durante_la_pasada(self):
        self.addCleanup(patch.stopall)
        self.ci_stopped()
        self.slow_passes(0, lambda: patch.object(pool.os, 'getppid', return_value=1).start())
        self.assert_rejected('sin_lugar', *self.ask())
        self.assertEqual((self.resumes(), round(self.slept)), ([], 15))

    def test_muere_quien_pidio(self):
        self.cut_missing()
        self.at_nap(20, lambda: patch.object(pool.os, 'getppid', return_value=1).start())
        self.addCleanup(patch.stopall)
        self.assert_rejected('sin_lugar', *self.ask())
        self.assertTrue(20 <= self.slept <= 21, self.slept)

    def test_muere_el_pedido_que_espera(self):
        self.cut_missing()
        with patch.dict(os.environ, PRUEBA_CUT_WAIT='300'):
            dead = self.ledger.start('pedir', '--repo', fixture.REPO, '--corrida', 'muerta', '--clase', 'contract')
        limit = time.monotonic() + 10
        while not any(turn.get('sin_corte') for turn in self.turns()):
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.05)
        dead.kill()
        dead.communicate(timeout=5)
        self.declare()
        code, _, err = self.ask('viva')
        self.assertEqual((code, self.slept, self.turns()), (0, 0, []), err)


# Las del generador ya corren en test_cobertura.py.
for inherited in dir(entre.Base):
    if inherited.startswith('test_'):
        setattr(EsperaCorte, inherited, None)

if __name__ == '__main__':
    unittest.main()
