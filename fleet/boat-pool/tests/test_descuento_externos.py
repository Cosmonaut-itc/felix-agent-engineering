"""La cota de un productor con política baja con lo que el libro ya le vio gastar.

Boat doble, reloj controlado y entrada instalada. La VM del pool gasta 2
segundos ponderados por segundo; lo de las demás VM se suma en cada corte.
"""
import copy
import json
import unittest
from unittest.mock import patch

import test_cobertura as base
import test_escenarios as esc
import test_pool as fixture
import admission as rules
import authority
import cobertura

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)
CI_VM = 'bx_ci00001'
RAW = 600000
DECLARADO = 200000
# tope × factor × (TTL máximo del pool + cola) de la política de prueba.
PEOR = 2 * 2 * (pool.TTL_MAX + 100)


class Descuento(esc.Escenario):
    def setUp(self):
        super().setUp()
        self.operator['politicas'] = dict(ci=dict(esc.CI))
        self.operator['externos']['ci'].update(incluidos=DECLARADO, desde=NOW - 3600)
        self.declare()

    def enciende(self, t, identifier=CI_VM, name='ci-job-1', ttl=9000, **fields):
        self.tick(t)
        self.h.api.sandbox(identifier, **dict(dict(name=name, type='large', billingMultiplier=2,
                                                   archiveAfter=pool.stamp(NOW + t + ttl)), **fields))

    def para(self, t, identifier=CI_VM):
        self.h.api.sandbox(identifier, state='archived', stoppedAt=pool.stamp(NOW + t))

    def corte(self, t, ajeno=0):
        """Un corte en NOW+t con `ajeno` segundos ponderados gastados fuera del pool."""
        self.clock(NOW + t, raw=RAW, consumed=2 * t + ajeno)
        self.passed()
        return self.cota()

    def cota(self, owner='ci'):
        return self.published()['externos'][owner]

    def libre(self):
        """Saldo vivo del corte menos la cota, sin el gasto de la VM del pool."""
        proof = self.published()
        return (proof['limites']['subscriptionRemainingSeconds'] - proof['externos']['ci']['incluidos']
                + 2 * (proof['corte'] - NOW))

    def acumulado(self, owner='ci'):
        return self.book()['consumido'][owner]['segundos']


class Cortes(Descuento):
    def test_saldo_menos_cota_deja_de_bajar_dos_veces(self):
        self.inaugurate(raw=RAW)
        declared = self.operator_file.read_bytes()
        self.enciende(200)
        self.assertEqual(self.corte(380, 360)['consumido'], 0)
        self.assertEqual(self.corte(560, 720)['consumido'], 0)
        seen = []
        for i, t in enumerate(range(740, 1641, 180), start=1):
            bound = self.corte(t, 2 * (t - 200))
            # El corte descuenta lo asentado hasta el corte anterior.
            self.assertEqual((bound['declarado'], bound['consumido'], bound['incluidos']),
                             (DECLARADO, 360 * i, DECLARADO - 360 * i))
            seen.append(self.libre())
        self.assertEqual(len(set(seen)), 1, seen)
        self.assertEqual(self.operator_file.read_bytes(), declared)

    def test_cierre_cuenta_una_vez(self):
        self.inaugurate(raw=RAW)
        self.enciende(200)
        self.corte(380, 360)
        self.para(500)
        self.corte(560, 600)
        for t in (740, 920, 1100):
            self.assertEqual(self.corte(t, 600)['consumido'], 240)
        self.assertEqual(self.acumulado(), 240)

    def test_pasada_repetida_y_corte_a_medias_no_suman_dos_veces(self):
        self.inaugurate(raw=RAW)
        self.enciende(200)
        self.corte(380, 360)
        for target, name in ((authority.Authority, 'publish'), (cobertura, 'record')):
            self.clock(NOW + 560, raw=RAW, consumed=2 * 560 + 720)
            with patch.object(target, name, side_effect=base.Cut), self.assertRaises(base.Cut):
                self.h.run_cli('cobertura')
        self.assertEqual(self.acumulado(), 360)
        self.assertEqual(self.corte(740, 1080)['consumido'], 360)
        self.assertEqual(self.acumulado(), 720)

    def test_vm_que_nace_y_muere_entre_cortes_no_libera(self):
        self.inaugurate(raw=RAW)
        self.corte(180)
        self.enciende(200)
        self.para(300)
        for t in (360, 540, 720):
            self.assertEqual(self.corte(t, 200)['incluidos'], DECLARADO)

    def test_solo_cuenta_lo_que_cabe_en_la_cota(self):
        """Ni la VM del pool ni una con garantía propia, aunque su nombre case con la política."""
        self.operator['garantias'][base.ALIEN] = dict(repo='otro/repo', factor=2, cola_s=100, prueba='ajena',
                                                      sin_pendientes=True)
        self.operator['externos']['ci']['incluye'] = [VM]
        self.declare()
        self.inaugurate(raw=RAW)
        self.enciende(100, base.ALIEN, 'ci-job-7')
        for t in (200, 400, 600, 800):
            self.assertEqual(self.corte(t, 2 * (t - 100))['consumido'], 0)
        self.assertEqual(self.acumulado(), 0)

    def test_gasto_anterior_a_desde_y_declaracion_nueva(self):
        self.inaugurate(raw=RAW)
        self.enciende(200)
        self.corte(380, 360)
        self.corte(560, 720)
        self.assertEqual(self.corte(740, 1080)['consumido'], 360)
        # Cambiar sólo el total no reinicia lo consumido.
        self.operator['externos']['ci']['incluidos'] = DECLARADO + 5000
        self.declare()
        bound = self.corte(920, 1440)
        self.assertEqual((bound['consumido'], bound['incluidos']), (720, DECLARADO + 5000 - 720))
        # Cambiar desde sí: empieza de cero y sólo cuenta lo posterior.
        self.operator['externos']['ci'].update(incluidos=DECLARADO, desde=NOW + 1000)
        self.declare()
        self.assertEqual(self.corte(1100, 1800)['incluidos'], DECLARADO)
        self.assertEqual(self.corte(1280, 2160)['consumido'], 200)

    def test_productor_sin_politica_sigue_igual(self):
        self.operator['externos']['legado'].update(incluidos=5000, minimo=7)
        self.declare()
        self.inaugurate(raw=RAW)
        self.enciende(200)
        for t in (380, 560, 740):
            self.corte(t, 2 * (t - 200))
        for owner in ('renovaciones', 'alineacion', 'legado'):
            self.assertEqual(self.cota(owner), self.operator['externos'][owner])
        self.assertEqual(set(self.book()['consumido']), {'ci'})

    def test_cambio_de_ciclo_empieza_de_cero(self):
        start = base.CYCLE_END - 1200
        self.shift(start, service=300)
        for bound in self.operator['externos'].values():
            bound['hasta'] = start + 90 * 86400
        self.operator['externos']['ci']['desde'] = start - 3600
        self.inaugurate(at=start, raw=RAW)
        self.h.api.sandbox(CI_VM, name='ci-job-1', type='large', billingMultiplier=2,
                           archiveAfter=pool.stamp(start + 600))
        self.clock(start + 180, raw=RAW, consumed=720)
        self.passed()
        self.h.api.sandbox(CI_VM, state='archived', stoppedAt=pool.stamp(start + 300))
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(start + 300))
        self.clock(start + 360, raw=RAW, consumed=1200)
        self.passed()
        self.assertEqual(self.acumulado(), 240)
        # Boat repone el saldo: lo gastado antes ya no baja el saldo vivo del ciclo nuevo.
        begin, end = pool.stamp(base.CYCLE_END), '2027-01-01T00:00:00Z'
        self.operator.update(saldo_inicial='14.5', futuros=[], movimientos=[
            dict(id='plan-nuevo', tipo='plan', estado='pagado', usd=100, monedero=0, fecha=begin, desde=begin,
                 hasta=end)])
        self.operator.pop('renovacion', None)
        self.declare()
        limits = copy.deepcopy(self.ledger.data['limites'])
        limits.update(subscriptionCurrentPeriodEnd=end)
        limits['planIncluded']['periodEnd'] = end
        self.clock(base.CYCLE_END + 60, raw=RAW, limits=limits)
        self.passed()
        self.assertEqual((self.cota()['consumido'], self.cota()['incluidos']), (0, DECLARADO))
        self.assertEqual(self.acumulado(), 0)

    # -- libros de otra versión ------------------------------------------------
    def rewrite(self, change):
        book = self.book()
        change(book)
        pool.atomic_json(self.root / 'book.json', book)
        pool.atomic_json(self.root / 'head.json', [book['revision'], rules.digest(book)])

    def test_libro_sin_el_campo_y_libro_que_paso_por_la_version_anterior(self):
        self.inaugurate(raw=RAW)
        self.enciende(200)
        self.corte(380, 360)
        self.corte(560, 720)
        self.rewrite(lambda book: book.pop('consumido'))
        self.assertEqual(self.corte(740, 1080)['incluidos'], DECLARADO)
        self.assertEqual(self.corte(920, 1440)['consumido'], 360)
        # La versión anterior conserva el campo sin tocarlo. Si entretanto cambió el ciclo, ya no vale.
        self.rewrite(lambda book: book['consumido']['ci'].update(ciclo=base.CYCLE_END - 1))
        self.assertEqual(self.corte(1100, 1800)['consumido'], 0)

    def test_la_autoridad_rechaza_un_descuento_que_no_sale_del_libro(self):
        self.inaugurate(raw=RAW)
        self.corte(180)
        original = cobertura.externals

        def inflated(*args):
            result = original(*args)
            result['ci'].update(change)
            return result
        for change in (dict(consumido=500, incluidos=DECLARADO - 500), dict(incluidos=DECLARADO - 1)):
            with self.subTest(cambio=change), patch.object(cobertura, 'externals', inflated):
                self.clock(NOW + 300, raw=RAW, consumed=600)
                code, status, err = self.inside('cobertura')
                self.assertEqual(code, 75, err)
                self.assertIn('cota de ci distinta de lo declarado menos lo consumido', status['motivo'])


class Minimo(Descuento):
    def gastado(self, segundos, plazo=0):
        """El libro ya vio gastar `segundos` al CI desde su declaración."""
        book = self.book()
        book['consumido'] = dict(ci=dict(desde=NOW - 3600, ciclo=base.CYCLE_END, segundos=segundos, plazo=plazo))
        pool.atomic_json(self.root / 'book.json', book)
        pool.atomic_json(self.root / 'head.json', [book['revision'], rules.digest(book)])

    def test_sin_minimo_queda_el_peor_caso_de_la_politica(self):
        self.inaugurate(raw=RAW)
        self.gastado(DECLARADO)
        bound = self.corte(180)
        self.assertEqual((bound['minimo'], bound['incluidos']), (PEOR, PEOR))
        # Una VM vista con un plazo mayor que el del pool sube el peor caso, también cuando ya paró.
        self.gastado(DECLARADO, plazo=20100)
        self.assertEqual(self.corte(360)['incluidos'], 2 * 2 * 20100)

    def test_el_plazo_visto_queda_en_el_libro(self):
        self.inaugurate(raw=RAW)
        self.enciende(200, ttl=20000)
        self.assertEqual(self.corte(380, 360)['minimo'], 2 * 2 * 20100)
        self.para(500)
        self.corte(560, 600)
        self.assertEqual(self.corte(740, 600)['minimo'], 2 * 2 * 20100)

    def test_minimo_declarado(self):
        self.operator['externos']['ci']['minimo'] = 30000
        self.declare()
        self.inaugurate(raw=RAW)
        self.gastado(DECLARADO - 30001)
        self.assertEqual(self.corte(180)['incluidos'], 30001)
        self.gastado(DECLARADO)
        self.assertEqual(self.corte(360)['incluidos'], 30000)
        # Nunca por debajo de lo proyectado en incluye.
        self.enciende(400, ttl=16000)
        bound = self.corte(540, 280)
        projected = sum(row['segundos'] for row in bound['incluye'])
        self.assertGreater(projected, 30000)
        self.assertEqual(bound['incluidos'], projected)

    def test_minimo_cero_cubre_lo_que_el_ci_gasta_entre_dos_cortes(self):
        self.operator['externos']['ci']['minimo'] = 0
        self.declare()
        self.inaugurate(raw=RAW)
        self.gastado(DECLARADO)
        self.assertEqual(self.corte(180)['incluidos'], 2 * 2 * (900 + 100))
        # Dos VM que nadie llegó a ver gastan durante casi toda la vigencia del corte.
        self.clock(NOW + 1060, raw=RAW, consumed=2 * 1060 + 2 * 2 * 880)
        code, _, err = self.pedir('tras-gasto-no-visto')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.book()['cutoff'], NOW + 180)
        self.assertFalse(self.book()['blocked'])

    def test_declarado_menor_que_el_peor_caso_no_sube(self):
        self.operator['externos']['ci']['incluidos'] = 20000
        self.declare()
        self.inaugurate(raw=RAW)
        self.gastado(500)
        self.assertEqual(self.corte(180)['incluidos'], 20000)

    def test_minimo_invalido(self):
        self.inaugurate(raw=RAW)
        for value in (-1, 1.5, '30000', True, None):
            with self.subTest(minimo=value):
                self.operator['externos']['ci']['minimo'] = value
                self.declare()
                self.clock(NOW + 180, raw=RAW, consumed=360)
                self.rejected('minimo de la cota de ci inválido')

    def test_seco_muestra_cada_productor(self):
        self.inaugurate(raw=RAW)
        self.gastado(50000)
        self.clock(NOW + 180, raw=RAW, consumed=360)
        code, out, err = self.cli('cobertura', '--seco')
        self.assertEqual(code, 0, err)
        rows = json.loads(out)['externos']
        self.assertEqual(set(rows), rules.PRODUCERS)
        self.assertEqual(rows['ci'], dict(declarado=DECLARADO, consumido=50000, minimo=PEOR,
                                          publicado=DECLARADO - 50000))
        total = self.operator['externos']['legado']['incluidos']
        self.assertEqual(rows['legado'], dict(declarado=total, consumido=0, minimo=None, publicado=total))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(cls(name) for cls in (Cortes, Minimo) for name in loader.getTestCaseNames(cls)
                              if name in vars(cls))


if __name__ == '__main__':
    unittest.main(verbosity=2)
