"""Una VM del pool que paró después de su fin acreditado se liquida hasta su parada y el corte se publica.

Boat doble, reloj controlado y entrada instalada. Dos VM vivas desde el
inicio: la de `NAME` vence en NOW + 9000 y la otra sigue con plazo.
"""
import json
import unittest
from unittest.mock import patch

import test_escenarios as esc
import test_pool as fixture
import admission as rules
import authority
import boat_api

pool = fixture.pool
NAME, VM, NOW, DOS = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW), esc.DOS
AJENA = 'bx_ajena123'
PLAZO, COLA, FACTOR = 9000, 100, 2
TARDE = PLAZO + COLA + 3000


class ParadaTardia(esc.Escenario):
    # Las dos VM vivas, con multiplicador 2 cada una.
    rate = 4

    def arranca(self, plazo_dos=30000):
        self.h.api.sandbox(DOS, state='ready', archiveAfter=pool.stamp(NOW + plazo_dos))
        self.inaugurate(raw=400000)
        self.passed(100)

    def para(self, t, **change):
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + t), **change)

    def closed(self, vm=VM):
        book = self.book()
        row, = (row for key, row in book['settled'].items() if book['sessions'][key]['vm'] == vm)
        return row['through'] - NOW, row['seconds'], row['closed']

    def renueva(self):
        p, vm = self.authority_pool()
        t = self.h.api.now - NOW
        p.authority.expansion(vm, 'renew', PLAZO).send(self.renew(vm, p, PLAZO))
        return p, vm, t + PLAZO

    def test_incidente_con_apagado_incierto_y_expansion_respondida(self):
        self.arranca()
        p, vm, plazo = self.renueva()
        self.passed(300)
        p.authority.before_stop(vm, dict(id='parada-perdida'))
        self.assertEqual(self.book()['effects']['parada-perdida']['state'], 'incierto')
        # Sigue encendida pasado su plazo: el corte se rechaza, como hasta ahora.
        self.h.api.sandbox(VM, state='idle')
        self.at(plazo + 200)
        self.rejected('no posterior al corte')
        parada = plazo + COLA + 3000
        self.para(parada)
        self.passed(parada + 60)
        self.assertEqual(self.closed(), (parada, FACTOR * parada, True))
        self.assertEqual(self.book()['effects']['parada-perdida']['state'], 'cerrado')
        self.assertFalse(self.book()['blocked'])
        self.at(parada + 90)
        code, out, err = self.pedir('otro-proyecto', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['id'], DOS)
        # El corte siguiente repite el cierre tal cual.
        self.passed(parada + 240)
        self.assertEqual(self.closed(), (parada, FACTOR * parada, True))

    def test_renovacion_respondida_tras_el_ultimo_corte(self):
        for tarde in (-COLA, COLA + 500):
            with self.subTest(parada_desde_el_plazo_nuevo=tarde):
                self.setUp()
                self.arranca()
                self.at(200)
                _, _, plazo = self.renueva()
                self.para(plazo + tarde)
                self.passed(plazo + COLA + 600)
                self.assertEqual(self.closed(), (plazo + tarde, FACTOR * (plazo + tarde), True))
                self.assertEqual(self.book()['expansions'], {})

    def test_un_pedido_tras_la_parada_publica_su_corte(self):
        self.arranca()
        self.passed(PLAZO - 50)
        self.at(PLAZO - 40)
        _, _, plazo = self.renueva()
        parada = PLAZO + 680
        self.para(parada)
        self.at(parada)
        p, _ = self.authority_pool()
        dos = p.vms['vm-dos']
        dos.id, dos.prepared, dos.apt = dos.registration(self.h.api.now)
        with self.assertRaises(rules.Refresh):
            p.authority.reserve(dos, self.vm(DOS), 'vigilar')
        self.assertFalse(p.authority.load()['blocked'])
        self.assertEqual([row['hasta'] - NOW for row in self.book()['expansions'].values()], [plazo])
        # El pedido completo publica por su cuenta el corte que cierra la parada.
        code, _, err = self.pedir('otro-proyecto', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.assertNotIn(VM, [item['vm'] for item in self.book()['expansions'].values()])
        self.assertEqual(self.closed(), (parada, FACTOR * parada, True))
        self.assertFalse(self.book()['blocked'])

    def test_un_pedido_negado_conserva_la_renovacion_que_boat_mostro(self):
        self.arranca(PLAZO)
        self.passed(PLAZO - 50)
        self.at(PLAZO - 40)
        p, vm = self.authority_pool()

        def sin_respuesta():
            p.boat.renew_lifetime(vm, PLAZO)
            raise boat_api.BoatError('petición a Boat no confirmada')
        with self.assertRaises(boat_api.BoatError):
            p.authority.expansion(vm, 'renew', PLAZO).send(sin_respuesta)
        self.at(PLAZO + COLA + 100)
        with patch.object(authority, 'pid_alive', return_value=False):
            info = p.sandbox_info(vm)
            with self.assertRaises(rules.Denied):
                p.authority.reserve(vm, info, 'vigilar')
        item, = self.book()['expansions'].values()
        self.assertEqual((item['state'], item['hasta'] - NOW), ('respondida', 2 * PLAZO - 40))
        self.assertTrue(self.book()['blocked'])
        paradas = {VM: PLAZO + COLA + 120, DOS: PLAZO + COLA + 110}
        for identifier, parada in paradas.items():
            self.h.api.sandbox(identifier, state='archived', stoppedAt=pool.stamp(NOW + parada))
        self.passed(PLAZO + COLA + 180)
        for identifier, parada in paradas.items():
            self.assertEqual(self.closed(identifier), (parada, FACTOR * parada, True))

    def test_parada_sin_fecha_valida_no_libera_la_reserva(self):
        self.arranca()
        p, _, _ = self.renueva()
        self.h.api.sandbox(VM, state='archived', stoppedAt='ayer')
        self.at(200)
        self.assertEqual(self.inside('cobertura')[0], 75)
        self.assertTrue(p.authority.load()['expansions'])

    def test_plazo_nulo_al_archivar(self):
        self.arranca()
        self.para(TARDE, archiveAfter=None)
        self.passed(TARDE + 60)
        self.assertEqual(self.closed(), (TARDE, FACTOR * TARDE, True))

    def test_identidad_o_plazo_que_no_cuadran(self):
        for change, fragment in ((dict(createdAt=pool.stamp(NOW - 5)), 'createdAt'),
                                 (dict(name='otra'), 'nombre'),
                                 (dict(type='xlarge'), 'tipo'),
                                 (dict(billingMultiplier=4), 'multiplicador'),
                                 (dict(billingMultiplier='dos'), 'multiplicador'),
                                 (dict(archiveAfter=pool.stamp(NOW + PLAZO + 20)), 'archiveAfter'),
                                 (dict(archiveAfter='ayer'), 'archiveAfter')):
            with self.subTest(cambio=change):
                self.setUp()
                self.arranca()
                self.para(TARDE, **change)
                self.at(TARDE + 60)
                self.rejected(f'paró después de su fin acreditado y no cuadra: {fragment}')

    def test_una_pendiente_liquida_la_parada_que_explica(self):
        # Reservada en 100: aplicada en 200, paga hasta 9200 más su cola. Aplicada en 99 no la explica.
        for plazo, parada, cierra in ((9200, 9300, True), (9200, 9301, False), (9099, 9150, False)):
            with self.subTest(plazo=plazo, parada=parada):
                self.setUp()
                self.arranca()
                p, vm = self.authority_pool()
                p.authority.expansion(vm, 'renew', PLAZO)
                self.para(parada, archiveAfter=pool.stamp(NOW + plazo))
                if cierra:
                    self.passed(parada + 60)
                    self.assertEqual(self.closed(), (parada, FACTOR * parada, True))
                else:
                    self.at(parada + 60)
                    self.rejected('no cuadra: archiveAfter')
                item, = self.book()['expansions'].values()
                self.assertEqual((item['state'], item['hasta'], item['seconds']), ('pendiente', None, 18200))

    def test_renovacion_aplicada_tras_el_fin_acreditado(self):
        # Aplicada en 9200, con la sesión pagada hasta 9100: encendida se paga entera, y parada también.
        for parada in (None, 18300):
            with self.subTest(parada=parada):
                self.setUp()
                self.roomy()
                self.arranca()
                self.passed(8950)
                self.at(8960)
                p, vm = self.authority_pool()
                p.authority.expansion(vm, 'renew', PLAZO)
                with patch.object(authority, 'pid_alive', return_value=False):
                    self.at(8970)
                    p.authority.reserve(vm, self.vm(), 'vigilar')
                    self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + 18200))
                    if parada:
                        self.para(parada)
                        self.passed(parada + 60)
                        self.assertEqual(self.closed(), (parada, FACTOR * parada, True))
                    else:
                        self.passed(9210)
                        self.assertEqual(self.published()['sesiones'][VM]['fin'], NOW + 18300)
                item, = self.book()['expansions'].values()
                self.assertEqual((item['state'], item['hasta']),
                                 ('pendiente', None) if parada else ('respondida', NOW + 18200))

    def test_dos_renovaciones_sin_respuesta_hasta_el_cierre(self):
        self.roomy()
        self.arranca()
        self.passed(1990)
        p, vm = self.authority_pool()
        with patch.object(authority, 'pid_alive', return_value=False):
            for t in (2000, 2300):
                self.at(t)
                p.authority.expansion(vm, 'renew', PLAZO)
            # Aplicada en 2310: pudo ser cualquiera, y mientras siga encendida no hay corte.
            self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + 11310))
            self.at(2320)
            with self.assertRaises(rules.Refresh):
                p.authority.reserve(vm, self.vm(), 'vigilar')
            self.rejected('plazo alargado sin expansión del libro')
            self.para(11310)
            self.passed(11360)
            self.assertEqual(self.closed(), (11310, FACTOR * 11310, True))
            self.assertEqual([(i['state'], i['hasta']) for i in self.book()['expansions'].values()],
                             [('pendiente', None)] * 2)
            # La segunda se vio muerta en 2320 y vence en 2320 + 600 + 9000 + 100.
            self.passed(12019)
            self.assertEqual(len(self.book()['expansions']), 1)
            self.passed(12020)
        self.assertEqual(self.book()['expansions'], {})

    def test_garantia_que_ya_no_esta(self):
        self.arranca()
        del self.operator['garantias'][NAME]
        self.declare()
        self.para(TARDE)
        self.at(TARDE + 60)
        self.rejected('sin garantía declarada')

    def test_ajena_con_parada_tardia_sigue_rechazada(self):
        self.rate = 3 * FACTOR  # La tercera también factura en el corte de control.
        self.operator['garantias'][AJENA] = dict(repo='otro/repo', tipo='large', factor=FACTOR, cola_s=COLA,
                                                 prueba='garantia-ajena', sin_pendientes=True)
        self.h.api.sandbox(AJENA, name='ajena', type='large', billingMultiplier=FACTOR)
        self.arranca()
        self.h.api.sandbox(AJENA, state='archived', stoppedAt=pool.stamp(NOW + TARDE))
        self.para(PLAZO)
        self.at(TARDE + 60)
        self.rejected('fuera de la sesión acreditada')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ParadaTardia(name) for name in loader.getTestCaseNames(ParadaTardia)
                              if name in vars(ParadaTardia))


if __name__ == '__main__':
    unittest.main(verbosity=2)
