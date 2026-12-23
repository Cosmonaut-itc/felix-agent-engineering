"""El cruce de saldo compara el tramo entre las dos lecturas de Boat, no entre los dos cortes."""
import copy
import json
import unittest

import test_escenarios as esc
import test_pool as fixture
import admission as rules
import authority

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)
DAY = NOW - NOW % 86400


class Cuenta(unittest.TestCase):
    """`reconcile` a solas: saldo, instantes de lectura y corte puestos a mano."""
    QUOTA = 10_000_000

    def setUp(self):
        self.book = authority.new_book('org')
        self.sessions, self.closed = {}, []
        self.balance = 5_000_000

    def session(self, vm, factor, start):
        session = rules.Session(vm, 'g1', start, start + 80000, factor)
        self.sessions[session.key] = session
        return session

    def cut(self, read, cutoff, *, took=0, stops=None, reading=None, book=None):
        """Un corte con el saldo leído en `read` (s) durante `took` y cerrado en `cutoff`."""
        stops = stops or {}
        rows = list(self.closed)
        for key, s in self.sessions.items():
            through = -(-stops[key] // 1000) if key in stops else cutoff
            if through > s.start:
                rows.append(dict(id=f'{s.vm}-{through}-{key in stops}', session=key, through=through,
                                 closed=key in stops, seconds=rules.weighted(through - s.start, s.factor), proof='uso'))
        live = {key: s for key, s in self.sessions.items() if key not in stops}
        data = dict(corte=cutoff, externos={}, liquidaciones=rows, sesiones={
            s.vm: dict(nombre=s.vm, repo='ejemplo/uno', tipo='large', creada=pool.stamp(s.start))
            for s in live.values()})
        data['lectura'] = reading or dict(desde_ms=round(read * 1000), hasta_ms=round((read + took) * 1000),
                                          paradas=dict(stops))
        cycle = dict(desde=DAY, hasta=DAY + 5 * 86400, saldo=self.balance, usados=self.QUOTA - self.balance,
                     piso=0, externo=0)
        book = copy.deepcopy(self.book)
        authority.reconcile(book, data, dict(cycles=[cycle], bills={rules.month(NOW): 0}, wallet=10**8, floor=0,
                                             authorized=0, starts=9, rate=100000), live)
        self.book = json.loads(json.dumps(book))
        self.closed += [row for row in rows if row['closed'] and row not in self.closed]
        for key in stops:
            del self.sessions[key]

    def begin(self, read, cutoff, **kwargs):
        """El corte de partida, con las sesiones ya conocidas por otro anterior: se les exige desde `read`."""
        self.cut(NOW + 10, NOW + 12)
        self.balance -= 100000
        self.cut(read, cutoff, **kwargs)

    def exact(self, fall, *args, **kwargs):
        """El corte pasa si el saldo baja `fall` y no pasa si baja un segundo menos."""
        before = self.balance
        self.balance = before - fall + 1
        with self.assertRaisesRegex(rules.Denied, 'cruce de saldo incompatible.*faltan 1 s'):
            self.cut(*args, **kwargs)
        self.balance = before - fall
        self.cut(*args, **kwargs)

    # Cinco sesiones propias que gastan 23 por segundo y dos cortes a 71 s: 1,633 entre cortes. El saldo bajó
    # 1,610, lo de 70 s. El rechazo real no guardó la hora de la lectura: aquí se supone que el saldo se leyó
    # 5 s antes del primer corte y 6 s antes del segundo.
    CORTE = NOW + 2000

    def real(self, factors=(4, 4, 5, 5, 5)):
        for i, factor in enumerate(factors):
            self.session(f'vm-{i}', factor, NOW)
        self.begin(self.CORTE - 5, self.CORTE)
        self.balance -= 1610
        self.cut(self.CORTE + 71 - 6, self.CORTE + 71)

    def test_caso_real_1610_contra_1633(self):
        self.real()
        self.assertEqual(self.book['cycle']['saldo'], 4_900_000 - 1610)

    def test_caso_real_con_gasto_mal_contado(self):
        # Un factor 5.2 donde Boat cobra 5: 14 s de más, menos que los 23 del rechazo indebido.
        with self.assertRaisesRegex(rules.Denied, 'faltan 14 s'):
            self.real((4, 4, 5, 5, 5.2))

    def test_el_rechazo_se_explica(self):
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= 150
        with self.assertRaises(rules.Denied) as caught:
            self.cut(NOW + 200, NOW + 206)
        text = str(caught.exception)
        for part in ('bajó 150 s', 'de 4900000 a 4899850', 'al menos 200 s', f'entre {NOW + 100}.0 y {NOW + 200}.0',
                     'faltan 50 s'):
            self.assertIn(part, text)

    def test_serie_sin_perdida_acumulada(self):
        """Demoras distintas entre lectura y corte: lo exigido suma todo el gasto entre la primera y la última."""
        self.session('vm-a', 2, NOW)
        self.session('vm-b', 3, NOW)
        read, first = NOW + 100, NOW + 100
        self.begin(read, read + 5)
        demanded = 0
        for step, delay in ((180, 7), (9, 1), (180, 0), (4, 3), (200, 12), (180, 5)):
            read += step
            self.exact(5 * step, read, read + delay)
            demanded += 5 * step
        self.assertEqual(demanded, 5 * (read - first))
        # También los segundos entre lectura y corte de una sesión que cierra en ese corte.
        stopped, = [s for s in self.sessions.values() if s.vm == 'vm-b']
        self.exact(5 * 100, read + 100, read + 110, stops={stopped.key: (read + 104) * 1000})
        self.exact(2 * 50 + 3 * 4, read + 150, read + 151)
        self.exact(2 * 50, read + 200, read + 201)

    def test_la_lectura_misma_no_se_exige(self):
        # Boat pudo mirar el saldo en cualquier punto de la lectura.
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105, took=2)
        self.exact(2 * 98, NOW + 200, NOW + 205, took=3)
        self.exact(2 * 97, NOW + 300, NOW + 305)

    def test_parada_a_mitad_de_segundo(self):
        session = self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 100)
        self.exact(2 * 50 + 1, NOW + 200, NOW + 200, stops={session.key: (NOW + 150) * 1000 + 500})
        # Lo cobrado sí redondea la parada hacia arriba.
        self.assertEqual(self.book['settled'][session.key]['seconds'], 2 * 151)

    def test_parada_posterior_a_la_lectura(self):
        session = self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 100)
        self.exact(2 * 100, NOW + 200, NOW + 210, stops={session.key: (NOW + 205) * 1000})

    def test_sesion_que_aparece_entre_la_lectura_y_el_corte(self):
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 106)
        self.session('vm-b', 4, NOW + 106)
        self.exact(2 * 100, NOW + 200, NOW + 206)
        # vm-b consta viva desde que acabó el segundo del corte. Antes, no se le exige nada.
        self.exact(2 * 100 + 4 * 93, NOW + 300, NOW + 306)
        self.exact(6 * 100, NOW + 400, NOW + 406)

    def test_ausente_de_boat_no_se_exige_y_no_puede_avanzar(self):
        session = self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        reading = dict(desde_ms=(NOW + 200) * 1000, hasta_ms=(NOW + 200) * 1000, paradas={session.key: None})
        with self.assertRaisesRegex(rules.Denied, 'sin parada conocida'):
            self.cut(NOW + 200, NOW + 205, stops={session.key: (NOW + 150) * 1000}, reading=reading)
        self.cut(NOW + 200, NOW + 205, stops={session.key: (NOW + 105) * 1000}, reading=reading)

    def test_cierre_sin_parada_o_con_otra(self):
        session = self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= 1000
        stops = {session.key: (NOW + 150) * 1000}
        for value, reason in (({}, 'sin el instante de su parada'),
                              ({session.key: (NOW + 149) * 1000}, 'distinta de su cierre'),
                              ({session.key: (NOW + 150) * 1000 + 1}, 'distinta de su cierre')):
            with self.subTest(reason=reason, value=value), self.assertRaisesRegex(rules.Denied, reason):
                self.cut(NOW + 200, NOW + 205, stops=stops, reading=dict(
                    desde_ms=(NOW + 200) * 1000, hasta_ms=(NOW + 200) * 1000, paradas=value))

    def test_gasto_mal_contado_se_rechaza(self):
        cases = dict(factor=(2.5, 200), saldo_quieto=(2, 0), saldo_que_sube=(2, -10))
        for name, (factor, fall) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.session('vm-a', factor, NOW)
                self.begin(NOW + 100, NOW + 105)
                self.balance -= fall
                with self.assertRaisesRegex(rules.Denied, 'cruce de saldo incompatible'):
                    self.cut(NOW + 200, NOW + 205)
        self.setUp()
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= 200
        self.session('inventada', 2, NOW + 105)
        self.cut(NOW + 200, NOW + 205)
        self.balance -= 200
        with self.assertRaisesRegex(rules.Denied, 'cruce de saldo incompatible'):
            self.cut(NOW + 300, NOW + 305)

    def test_consumo_del_ciclo_hasta_la_lectura(self):
        # Todo lo usado en el ciclo es de esta sesión, y Boat lo midió 6 s antes del corte.
        self.session('vm-a', 2, NOW)
        self.balance = self.QUOTA - 200
        self.cut(NOW + 100, NOW + 106)
        self.balance += 1
        self.book = authority.new_book('org')
        with self.assertRaisesRegex(rules.Denied, 'liquidaciones superiores.*suman 200 s.*199 s usados; faltan 1 s'):
            self.cut(NOW + 100, NOW + 106)

    def test_factor_periodico_no_exige_de_mas(self):
        # 50/9 por segundo: el factor de cobro redondea hacia arriba y en 9,000,000 s pediría 4 de más.
        self.session('vm-a', 5.555555555555555, NOW)
        self.begin(NOW + 100, NOW + 100)
        self.balance -= 5 * 9000 + 5000 - 1
        self.cut(NOW + 9100, NOW + 9100)
        self.assertEqual(authority.spent(
            {'k': rules.Session('vm', 'g', 0, 900000, 5.555555555555555)}, {'k'}, {},
            dict(hasta_ms=0, nuevas={}), dict(desde_ms=900000000)), 4999999)

    def test_primer_corte_con_libro_anterior(self):
        """Un libro sin instantes usa la cuenta entre cortes, una sola vez."""
        for fall, passes in ((2 * 106, True), (2 * 106 - 1, False)):
            with self.subTest(fall=fall):
                self.setUp()
                self.session('vm-a', 2, NOW)
                self.cut(NOW + 100, NOW + 105)
                del self.book['cycle']['lectura']
                self.balance -= fall
                if passes:
                    self.cut(NOW + 205, NOW + 211)
                    self.exact(2 * 95, NOW + 300, NOW + 306)
                else:
                    with self.assertRaisesRegex(rules.Denied, f'entre {NOW + 105} y {NOW + 211}; faltan 1 s'):
                        self.cut(NOW + 205, NOW + 211)

    def test_lectura_anterior_a_la_previa(self):
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= 10
        with self.assertRaisesRegex(rules.Denied, 'anterior a la del corte previo'):
            self.cut(NOW + 99, NOW + 205)

    def test_instantes_invalidos(self):
        cut = dict(corte=NOW)
        good = dict(desde_ms=NOW * 1000 - 10, hasta_ms=NOW * 1000 + 200, paradas={})
        authority.check_reading(dict(cut, lectura=good), NOW + 0.2)
        cases = (
            (None, NOW + 1, 'sin los instantes'), ({}, NOW + 1, 'sin los instantes'),
            (dict(good, desde_ms=None), NOW + 1, 'sin los instantes'),
            (dict(good, hasta_ms=float(NOW * 1000)), NOW + 1, 'sin los instantes'),
            (dict(good, paradas=None), NOW + 1, 'sin los instantes'),
            (dict(good, desde_ms=0), NOW + 1, 'invertida'),
            (dict(good, hasta_ms=NOW * 1000 - 11), NOW + 1, 'invertida'),
            (dict(good, hasta_ms=NOW * 1000 + 1001), NOW + 9, 'posterior al corte'),
            (good, NOW + 0.1, 'en el futuro'))
        for reading, now, reason in cases:
            with self.subTest(reading=reading, now=now), self.assertRaisesRegex(rules.Denied, reason):
                authority.check_reading(dict(cut, lectura=reading), now)


class Demoras(esc.Escenario):
    """El generador entero con un Boat que tarda: el saldo se mide al leerlo y el inventario llega después."""

    def setUp(self):
        super().setUp()
        self.delay, self.stop, self.spare = 5, None, 0
        self.h.api.limits = copy.deepcopy(self.ledger.data['limites'])
        transport = self.h.api.transport

        def slow(method, path, headers, body, timeout):
            if path == '/limits':
                until = min(self.h.api.now, self.stop or self.h.api.now)
                fixture.at_remaining(self.h.api.limits, self.raw - int(2 * (until - NOW)) + self.spare)
                return copy.deepcopy(transport(method, path, headers, body, timeout))
            result = transport(method, path, headers, body, timeout)
            if path.startswith('/sandboxes?'):
                self.h.api.now += self.delay
            return result
        self.h.api.transport = slow
        self.declare()

    def run_at(self, t, delay, *args):
        self.h.api.now, self.delay = NOW + t, delay
        return self.inside('cobertura', *args)

    def publish(self, t, delay, *args):
        code, status, err = self.run_at(t, delay, *args)
        self.assertEqual(code, 0, err)
        return status

    def test_demora_mayor_en_la_segunda_lectura(self):
        self.publish(0, 4.8, '--inicio')
        self.assertEqual(self.publish(180, 6.5)['corte'], NOW + 186)
        self.assertEqual(self.published()['lectura'],
                         dict(desde_ms=(NOW + 180) * 1000, hasta_ms=(NOW + 180) * 1000, paradas={}))
        self.publish(360, 8.5)

    def test_demora_menor_y_dos_cortes_seguidos(self):
        self.publish(0, 6.5, '--inicio')
        self.publish(180, 4.8)
        self.publish(200, 5)
        self.publish(214, 6.5)

    def test_parada_a_mitad_de_segundo(self):
        self.publish(0, 0, '--inicio')
        self.stop = NOW + 100.5
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(self.stop))
        self.publish(180, 0)
        row, = self.published()['liquidaciones']
        self.assertEqual((row['through'], row['closed']), (NOW + 101, True))
        self.assertEqual(self.published()['lectura']['paradas'], {row['session']: (NOW + 100) * 1000 + 500})
        self.publish(360, 3)
        self.assertEqual(self.published()['lectura']['paradas'], {})

    def test_el_saldo_no_baja_lo_que_gasta_la_vm(self):
        self.publish(0, 5, '--inicio')
        self.publish(180, 5)
        self.spare = 1
        code, status, _ = self.run_at(360, 5)
        self.assertEqual((code, status['resultado']), (75, 'rechazado'))
        self.assertIn('cruce de saldo incompatible', status['motivo'])
        self.assertIn('faltan 1 s', status['motivo'])

    def test_libro_de_la_version_anterior(self):
        """El libro no trae instantes tras instalar, ni tras volver atrás y volver a instalar."""
        self.publish(0, 5, '--inicio')
        book = self.book()
        del book['cycle']['lectura']
        pool.atomic_json(self.root / 'book.json', book)
        pool.atomic_json(self.root / 'head.json', [book['revision'], rules.digest(book)])
        self.publish(180, 5)
        self.assertIn('lectura', self.book()['cycle'])
        self.publish(360, 6.5)

    def test_corte_a_mano_sin_instantes(self):
        self.publish(0, 5, '--inicio')
        self.h.api.now, self.delay = NOW + 180, 0
        import cobertura
        p, _ = self.authority_pool()
        data, _, _ = cobertura.build(p, False)
        del data['lectura']
        before = self.book()
        pool.atomic_json(self.proof, data)
        code, _, err = self.inside('conciliar')
        self.assertEqual(code, 75)
        self.assertIn('sin los instantes de la lectura', err)
        self.assertEqual(self.book(), before)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for cls in (Cuenta, Demoras):
        for name in loader.getTestCaseNames(cls):
            if name in vars(cls):
                suite.addTest(cls(name))
    return suite


if __name__ == '__main__':
    unittest.main(verbosity=2)
