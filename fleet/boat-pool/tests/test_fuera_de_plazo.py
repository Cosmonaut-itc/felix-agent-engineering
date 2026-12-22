"""Una VM del pool cuyo plazo de Boat pasó y que sigue facturando no deja sin corte a las demás.

Boat doble, reloj controlado y entrada instalada. Dos VM vivas desde el
inicio: la de `NAME` vence en NOW + 9000 y la otra sigue con plazo.
"""
import json
import unittest
from unittest.mock import patch

import test_cobertura as base
import test_escenarios as esc
import test_pool as fixture
import admission as rules
import authority

pool = fixture.pool
NAME, VM, NOW, DOS = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW), esc.DOS
PLAZO, COLA, FACTOR = 9000, 100, 2


class FueraDePlazo(esc.Escenario):
    # Las dos VM vivas, con multiplicador 2 cada una.
    rate = 4

    def arranca(self, raw=400000):
        self.h.api.sandbox(DOS, state='ready', archiveAfter=pool.stamp(NOW + 20000))
        self.inaugurate(raw=raw)
        self.passed(PLAZO - 100)

    def vence(self, state='idle', t=PLAZO + 180):
        self.h.api.sandbox(VM, state=state)
        self.passed(t)

    def row(self):
        return self.published()['sesiones'][VM]

    def settled(self, vm=VM):
        row, = (item for item in self.published()['liquidaciones']
                if self.book()['sessions'][item['session']]['vm'] == vm)
        return row

    def sent_to(self, vm):
        writes = [line for line in self.calls() if line.split()[0] in ('POST', 'PATCH')]
        writes += [' '.join(call[:2]) for call in self.h.api.calls if call[0] in ('POST', 'PATCH')]
        return [line for line in writes if '/sandboxes/' + vm in line]

    def test_vencida_encendida_no_frena_a_la_otra(self):
        self.arranca()
        self.vence()
        self.assertTrue(self.row()['vencida'])
        self.assertEqual(self.row()['servicio_hasta'], NOW + PLAZO)
        self.at(PLAZO + 200)
        code, out, err = self.pedir('sana', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['id'], DOS)
        # Conceder renovó el plazo de la sana.
        self.assertIn('PATCH /sandboxes/' + DOS, self.calls())
        code, _, err = self.pedir('vencida')
        self.assertEqual(code, 75)
        self.assertIn('boat-pool: sin_lugar:', err)
        self.assertIn(NAME + ' fuera de plazo', err)
        self.assertEqual(self.sent_to(VM), [])
        self.assertFalse(self.book()['blocked'])
        self.passed(PLAZO + 360)

    def test_estado_y_encender_dicen_el_motivo(self):
        self.arranca()
        self.vence()
        self.at(PLAZO + 200)
        code, out, err = self.inside('estado', '--json')
        self.assertEqual(code, 0, err)
        rows = {row['vm']: row for row in out['vms']}
        self.assertIn('fuera de plazo', rows[NAME]['fuera_de_plazo'])
        self.assertEqual(rows[NAME]['lugares_libres'], 0)
        self.assertNotIn('fuera_de_plazo', rows['vm-dos'])
        self.assertEqual(rows['vm-dos']['lugares_libres'], 1)
        code, _, err = self.inside('encender', NAME)
        self.assertEqual(code, 75)
        self.assertIn(NAME + ' fuera de plazo', err)
        self.assertEqual(self.sent_to(VM), [])
        self.assertFalse(self.book()['blocked'])

    def test_vigilar_no_bloquea_ni_renueva_la_vencida(self):
        for row in self.h.config['vms']:
            row['inactividad_min'] = None
        self.h.save()
        self.arranca()
        self.vence()
        self.at(PLAZO + 200)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.sent_to(VM), [])
        self.assertEqual(self.vm(DOS)['state'], 'ready')
        self.assertFalse(self.book()['blocked'])
        self.assertTrue([n for n in self.h.notices if NAME + ' fuera de plazo' in n], self.h.notices)

    def test_entre_el_fin_acreditado_y_el_corte_siguiente(self):
        """El último corte vio el plazo vigente; la VM ya pasó de su cola. Pedir la otra corta y concede."""
        self.arranca()
        self.h.api.sandbox(VM, state='idle')
        self.at(PLAZO + COLA + 50)
        code, _, err = self.pedir('sana', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.published()['corte'], NOW + PLAZO + COLA + 50)
        self.assertFalse(self.book()['blocked'])

    def test_gasto_crece_se_proyecta_y_se_liquida_hasta_la_parada(self):
        self.arranca()
        self.vence()
        first, cut = self.settled(), self.published()
        self.assertEqual((first['through'], first['seconds'], first['closed']),
                         (NOW + PLAZO + 180, FACTOR * (PLAZO + 180), False))
        self.assertEqual(self.row()['fin'], cut['vigente_hasta'] + authority.HORIZON + COLA)
        self.passed(PLAZO + 360)
        second, cut = self.settled(), self.published()
        self.assertEqual(second['seconds'] - first['seconds'], FACTOR * 180)
        self.assertEqual(self.row()['fin'], cut['vigente_hasta'] + authority.HORIZON + COLA)
        parts = self.book()['projection']['allocations'][second['session']]
        self.assertEqual(sum(part['seconds'] for part in parts), FACTOR * (900 + authority.HORIZON + COLA))
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + PLAZO + 400))
        self.passed(PLAZO + 540)
        last = self.settled()
        self.assertEqual((last['through'], last['seconds'], last['closed']),
                         (NOW + PLAZO + 400, FACTOR * (PLAZO + 400), True))
        self.assertNotIn(VM, self.published()['sesiones'])
        self.passed(PLAZO + 720)
        self.assertEqual(self.settled(), last)

    def test_parada_tras_el_fin_acreditado_sin_corte_en_medio(self):
        self.arranca()
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + PLAZO + COLA + 50))
        self.passed(PLAZO + 180)
        row = self.settled()
        self.assertEqual((row['through'], row['seconds'], row['closed']),
                         (NOW + PLAZO + COLA + 50, FACTOR * (PLAZO + COLA + 50), True))

    def test_parada_tardia_de_otra_identidad_no_se_cobra_a_la_sesion(self):
        for change in (dict(createdAt=pool.stamp(NOW - 5)), dict(archiveAfter=pool.stamp(NOW + PLAZO + 20)),
                       dict(billingMultiplier=4), dict(type='xlarge')):
            with self.subTest(cambio=change):
                self.setUp()
                self.arranca()
                self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + PLAZO + COLA + 50), **change)
                self.at(PLAZO + 180)
                self.rejected('parada posterior al fin acreditado')

    def test_vencida_apagandose(self):
        self.arranca()
        self.vence('stopping')
        self.assertTrue(self.row()['vencida'])
        self.at(PLAZO + 200)
        code, _, err = self.pedir('sana', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        code, out, err = self.inside('estado', '--json')
        self.assertIn('stopping', {row['vm']: row for row in out['vms']}[NAME]['fuera_de_plazo'])
        self.assertEqual(self.sent_to(VM), [])

    def test_lo_que_no_cuadra_se_rechaza(self):
        cases = ((dict(archiveAfter=pool.stamp(NOW + PLAZO - 500)), 'distinto del plazo acreditado'),
                 (dict(archiveAfter=pool.stamp(NOW + 20000)), 'plazo alargado sin expansión del libro'),
                 (dict(archiveAfter=None), 'sin archiveAfter o createdAt de Boat legibles'),
                 (dict(archiveAfter='ayer'), 'sin archiveAfter o createdAt de Boat legibles'),
                 (dict(createdAt=pool.stamp(NOW - 5)), 'identidad física cambió'),
                 (dict(billingMultiplier=4), 'multiplicador de ' + NAME),
                 (dict(type='xlarge'), 'tipo de ' + NAME))
        for ya_vencida in (False, True):
            for change, fragment in cases:
                with self.subTest(cambio=change, ya_vencida=ya_vencida):
                    self.setUp()
                    self.arranca()
                    if ya_vencida:
                        self.vence()
                    self.h.api.sandbox(VM, state='idle', **change)
                    self.at(PLAZO + 360)
                    self.rejected(fragment)

    def test_plazo_nuevo_dentro_de_lo_proyectado_exige_expansion(self):
        """El fin proyectado de la vencida llega más lejos que el plazo nuevo: no basta comparar fines."""
        self.arranca()
        self.vence()
        self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + PLAZO + 5000))
        self.at(PLAZO + 360)
        self.rejected('plazo alargado sin expansión del libro')

    def test_expansion_en_vuelo_la_devuelve_al_trato_normal(self):
        self.arranca()
        self.at(PLAZO - 50)
        p, vm = self.authority_pool()
        ticket = p.authority.expansion(vm, 'renew', 9000)

        def tarde():
            self.vence()
            self.assertTrue(self.row()['vencida'])
            self.at(PLAZO + 200)
            return p.boat.renew_lifetime(vm, 9000)
        ticket.send(tarde)
        self.passed(PLAZO + 360)
        self.assertNotIn('vencida', self.row())
        self.assertEqual(self.row()['servicio_hasta'], NOW + PLAZO + 200 + 9000)
        code, _, err = self.pedir('de-vuelta')
        self.assertEqual(code, 0, err)

    def test_no_se_pide_otro_plazo_para_la_vencida(self):
        self.arranca()
        self.vence()
        p, vm = self.authority_pool()
        with self.assertRaisesRegex(rules.Denied, 'fuera de plazo'):
            p.authority.expansion(vm, 'renew', 9000)
        self.assertEqual(self.book()['expansions'], {})

    def test_sin_credito_para_la_proyeccion(self):
        # Alcanza para las dos sesiones con su plazo, no para proyectar la vencida.
        self.arranca(raw=235000)
        self.h.api.sandbox(VM, state='idle')
        self.at(PLAZO + 180)
        code, status, _ = self.inside('cobertura')
        self.assertEqual(code, 75)
        self.assertEqual(status['resultado'], 'deficit')
        self.assertIn('crédito insuficiente', status['motivo'])
        self.assertTrue(self.book()['blocked'])

    def test_libro_de_la_version_anterior(self):
        self.arranca()
        book = self.book()
        del book['plazos']
        pool.atomic_json(self.root / 'book.json', book)
        pool.atomic_json(self.root / 'head.json', [book['revision'], rules.digest(book)])
        self.vence()
        self.assertTrue(self.row()['vencida'])

    def test_observacion_repetida_y_corte_interrumpido(self):
        self.arranca()
        self.vence()
        self.at(PLAZO + 360)
        for name in ('intent.json', 'book.json', 'head.json'):
            with self.subTest(interrumpido=name):
                before = self.book()['revision']
                write = pool.atomic_json

                def cut(path, value):
                    if path == self.root / name:
                        raise base.Cut
                    write(path, value)
                with patch.object(authority, 'atomic_json', cut), self.assertRaises(base.Cut):
                    self.inside('cobertura')
                t = self.h.api.now - NOW + 60
                self.passed(t)
                self.assertIn(self.book()['revision'], (before + 1, before + 2))
                self.assertEqual(self.settled()['seconds'], FACTOR * t)
                self.at(t + 60)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(FueraDePlazo(name) for name in loader.getTestCaseNames(FueraDePlazo)
                              if name in vars(FueraDePlazo))


if __name__ == '__main__':
    unittest.main(verbosity=2)
