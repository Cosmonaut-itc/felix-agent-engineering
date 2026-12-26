"""El cruce de saldo compara el tramo entre las dos lecturas de Boat, no entre los dos cortes."""
import copy
import json
import unittest

import test_escenarios as esc
import test_pool as fixture
import admission as rules
import authority
import cobertura

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)
DAY = NOW - NOW % 86400
CI = 'bx_ci00001'
# Lo que un libro anterior guardaba además de los instantes.
ANTERIOR = dict(paradas={}, nuevas={})


def previous_form(book, form):
    """El libro como lo dejó una versión anterior: sin `lectura`, o con otra forma."""
    reading = book['cycle'].pop('lectura')
    if form is not None:
        book['cycle']['lectura'] = dict(desde_ms=reading['desde_ms'], hasta_ms=reading['hasta_ms'], **form)


class Cuenta(unittest.TestCase):
    """`reconcile` a solas: saldo, instantes de lectura y corte puestos a mano."""
    QUOTA = 10_000_000

    def setUp(self):
        self.book = authority.new_book('org')
        self.sessions, self.closed = {}, []
        self.balance = 5_000_000

    def session(self, vm, factor, start, generation='g1'):
        session = rules.Session(vm, generation, start, start + 80000, factor)
        self.sessions[session.key] = session
        return session

    def cut(self, read, cutoff, *, took=0, stops=None, transit=(), proof='uso', created=NOW):
        """Un corte con el saldo leído en `read` (s) durante `took` y cerrado en `cutoff`.

        `stops` da la parada de cada sesión que cierra, `proof` su prueba y `transit` las VM que se apagan.
        """
        stops = stops or {}
        rows = list(self.closed)
        for key, s in self.sessions.items():
            through = stops.get(key, cutoff)
            if through > s.start:
                rows.append(dict(id=f'{s.vm}-{through}-{key in stops}', session=key, through=through,
                                 closed=key in stops, seconds=rules.weighted(through - s.start, s.factor),
                                 proof=proof if key in stops else 'uso'))
        live = {key: s for key, s in self.sessions.items() if key not in stops}
        data = dict(corte=cutoff, externos={}, liquidaciones=rows, sesiones={
            s.vm: dict(nombre=s.vm, repo='ejemplo/uno', tipo='large', creada=pool.stamp(created),
                        estado='archiving' if s.vm in transit else 'idle')
            for s in live.values()})
        data['lectura'] = dict(desde_ms=round(read * 1000), hasta_ms=round((read + took) * 1000))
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

    def test_la_lectura_misma_no_se_exige(self):
        # Boat pudo mirar el saldo en cualquier punto de la lectura.
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105, took=2)
        self.exact(2 * 98, NOW + 200, NOW + 205, took=3)
        self.exact(2 * 97, NOW + 300, NOW + 305)

    def test_la_que_se_apaga_no_se_exige(self):
        """Sigue en el inventario sin que Boat la descuente, y su parada es posterior al último descuento."""
        self.session('vm-a', 2, NOW)
        session = self.session('vm-b', 3, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.exact(2 * 100, NOW + 200, NOW + 205, transit=('vm-b',))
        self.exact(2 * 100, NOW + 300, NOW + 305, transit=('vm-b',))
        self.exact(2 * 100, NOW + 400, NOW + 405, stops={session.key: NOW + 390})
        self.exact(2 * 100, NOW + 500, NOW + 505)
        # Lo cobrado sí llega a la parada de Boat.
        self.assertEqual(self.book['settled'][session.key]['seconds'], 3 * 390)

    def two_with_one_stopping(self, fall):
        """vm-a sigue viva y gasta 200 s; Boat para vm-b en NOW+150, pero dejó de descontarla en NOW+143 (129 s)."""
        self.session('vm-a', 2, NOW)
        session = self.session('vm-b', 3, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= fall
        self.cut(NOW + 200, NOW + 205, stops={session.key: NOW + 150})
        return session

    def test_una_se_apaga_con_desfase_y_la_otra_sigue(self):
        session = self.two_with_one_stopping(200 + 129)
        self.assertEqual(self.book['settled'][session.key]['through'], NOW + 150)
        self.exact(2 * 100, NOW + 300, NOW + 305)

    def test_a_las_vivas_se_les_sigue_exigiendo_todo(self):
        def alive(*factors, fall):
            for i, factor in enumerate(factors):
                self.session(f'vm-{i}', factor, NOW)
            self.begin(NOW + 100, NOW + 105)
            self.balance -= fall
            self.cut(NOW + 200, NOW + 205)

        cases = dict(
            una_viva_y_baja_menos=(lambda: alive(2, fall=199), 199, 200),
            dos_vivas_y_solo_una_descontada=(lambda: alive(2, 3, fall=300), 300, 500),
            una_se_apaga_y_la_viva_no_se_descuenta=(lambda: self.two_with_one_stopping(129), 129, 200))
        for name, (run, fall, demanded) in cases.items():
            with self.subTest(name):
                self.setUp()
                with self.assertRaisesRegex(rules.Denied, f'cruce de saldo incompatible: el saldo bajó {fall} s .*'
                                            f'al menos {demanded} s .*faltan {demanded - fall} s'):
                    run()

    def test_la_que_vuelve_a_estar_viva_se_exige_desde_el_corte_que_la_vio(self):
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.cut(NOW + 200, NOW + 205, transit=('vm-a',))
        self.cut(NOW + 300, NOW + 305)
        self.exact(2 * 94, NOW + 400, NOW + 405)

    def test_sesion_que_aparece_entre_la_lectura_y_el_corte(self):
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 106)
        self.session('vm-b', 4, NOW + 106)
        self.exact(2 * 100, NOW + 200, NOW + 206)
        # vm-b consta viva desde que acabó el segundo del corte. Antes, no se le exige nada.
        self.exact(2 * 100 + 4 * 93, NOW + 300, NOW + 306)
        self.exact(6 * 100, NOW + 400, NOW + 406)

    def followed(self, fall, *, vm='vm-a', proof='boat-tramo-vm-a-', factor=2, start=NOW + 205, **kwargs):
        """La sesión de vm-a cierra en NOW+205 y en ese mismo corte vive otra que empieza en `start`."""
        self.setUp()
        old = self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.session(vm, factor, start, 'g2')
        self.balance -= fall
        self.cut(NOW + 200, NOW + 206, stops={old.key: NOW + 205}, proof=f'{proof}{NOW + 205}', **kwargs)

    def test_solo_un_tramo_partido_hereda_lo_que_se_exige(self):
        with self.assertRaisesRegex(rules.Denied, 'cruce de saldo incompatible.*faltan 1 s'):
            self.followed(199)
        self.followed(200)
        self.exact(2 * 100, NOW + 300, NOW + 306)
        # Paró y arrancó en el mismo segundo: es otra sesión, y se exige desde el corte que la vio viva.
        self.followed(0, proof='boat-parada-vm-a-')
        self.exact(2 * 93, NOW + 300, NOW + 306)
        # Un tramo cuya VM se apaga no exige nada, como cualquier otra en tránsito.
        self.followed(0, transit=('vm-a',))

    def test_se_parte_una_de_dos_vivas(self):
        self.session('vm-b', 3, NOW)
        old = self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.session('vm-a', 2, NOW + 205, 'g2')
        self.exact(5 * 100, NOW + 200, NOW + 206, stops={old.key: NOW + 205}, proof=f'boat-tramo-vm-a-{NOW + 205}')
        self.exact(5 * 100, NOW + 300, NOW + 306)

    def test_un_tramo_partido_sin_continuidad_se_rechaza(self):
        for name, change in dict(factor=dict(factor=3), hueco=dict(start=NOW + 206), otra_vm=dict(vm='vm-b'),
                                 identidad=dict(created=NOW - 1)).items():
            with self.subTest(name), self.assertRaisesRegex(rules.Denied, 'tramo de vm-a partido sin otro'):
                self.followed(5000, **change)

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
            {'k': rules.Session('vm', 'g', 0, 900000, 5.555555555555555)},
            {'k': 0}, {'k': 900000000}, 900000000), 4999999)

    def test_primer_corte_con_libro_anterior(self):
        """Un libro sin las vivas usa la cuenta entre cortes, una sola vez."""
        for form, fall, passes in ((None, 2 * 106, True), (None, 2 * 106 - 1, False), (ANTERIOR, 2 * 106, True)):
            with self.subTest(form=form, fall=fall):
                self.setUp()
                self.session('vm-a', 2, NOW)
                self.cut(NOW + 100, NOW + 105)
                previous_form(self.book, form)
                self.balance -= fall
                if passes:
                    self.cut(NOW + 205, NOW + 211)
                    self.exact(2 * 88, NOW + 300, NOW + 306)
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
        cut = dict(corte=NOW, sesiones=dict(a=dict(nombre='vm-a', estado='idle'), b=dict(nombre='vm-b', estado='init')))
        good = dict(desde_ms=NOW * 1000 - 10, hasta_ms=NOW * 1000 + 200)
        authority.check_reading(dict(cut, lectura=good), NOW + 0.2)
        cases = (
            (None, NOW + 1, 'sin los instantes'), ({}, NOW + 1, 'sin los instantes'),
            (dict(good, desde_ms=None), NOW + 1, 'sin los instantes'),
            (dict(good, hasta_ms=float(NOW * 1000)), NOW + 1, 'sin los instantes'),
            (dict(good, desde_ms=0), NOW + 1, 'invertida'),
            (dict(good, hasta_ms=NOW * 1000 - 11), NOW + 1, 'invertida'),
            (dict(good, hasta_ms=NOW * 1000 + 1001), NOW + 9, 'posterior al corte'),
            (good, NOW + 0.1, 'en el futuro'))
        for reading, now, reason in cases:
            with self.subTest(reading=reading, now=now), self.assertRaisesRegex(rules.Denied, reason):
                authority.check_reading(dict(cut, lectura=reading), now)
        for row in (dict(), dict(estado=None), dict(estado='misterio'), dict(estado='archived')):
            bad = dict(cut['sesiones'], b=dict(row, nombre='vm-b'))
            with self.subTest(row=row), self.assertRaisesRegex(rules.Denied, 'sin decir si vm-b está viva'):
                authority.check_reading(dict(cut, lectura=good, sesiones=bad), NOW + 1)


class Demoras(esc.Escenario):
    """El generador entero con un Boat que tarda: el saldo se mide al leerlo y el inventario llega después."""

    def setUp(self):
        super().setUp()
        self.delay, self.stop, self.spare = 5, None, 0
        self.after_reading = lambda: None
        self.h.api.limits = copy.deepcopy(self.ledger.data['limites'])
        transport = self.h.api.transport

        def slow(method, path, headers, body, timeout):
            if path == '/limits':
                until = min(self.h.api.now, self.stop or self.h.api.now)
                fixture.at_remaining(self.h.api.limits, self.raw - int(2 * (until - NOW)) + self.spare)
                limits = copy.deepcopy(transport(method, path, headers, body, timeout))
                self.after_reading()
                return limits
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
        key, = self.book()['sessions']
        self.assertEqual(self.book()['cycle']['lectura'], dict(
            desde_ms=(NOW + 180) * 1000, hasta_ms=(NOW + 180) * 1000, vivas={key: (NOW + 180) * 1000}))
        self.publish(360, 8.5)

    def test_demora_menor_y_dos_cortes_seguidos(self):
        self.publish(0, 6.5, '--inicio')
        self.publish(180, 4.8)
        self.publish(200, 5)
        self.publish(214, 6.5)

    def test_vm_que_se_apaga_sin_que_boat_la_descuente(self):
        self.publish(0, 5, '--inicio')
        self.stop = NOW + 100
        self.h.api.sandbox(VM, state='archiving')
        self.publish(180, 5)
        self.publish(360, 5)
        self.assertEqual(self.book()['cycle']['lectura']['vivas'], {})
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 460))
        self.publish(540, 5)
        row, = self.published()['liquidaciones']
        self.assertEqual((row['through'], row['closed']), (NOW + 460, True))

    def test_la_unica_vm_se_apaga_y_el_pool_sigue_publicando(self):
        """Boat dejó de descontarla 7 s antes de su `stoppedAt`: ese gasto no llega nunca al saldo."""
        self.publish(0, 5, '--inicio')
        self.publish(180, 5)
        self.stop = NOW + 293
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 300))
        balance = self.book()['cycle']['saldo']
        for t in (360, 540, 720):
            self.publish(t, 5)
            self.assertEqual(balance - self.book()['cycle']['saldo'], 2 * (293 - 180))
            row, = self.published()['liquidaciones']
            self.assertEqual((row['through'], row['closed']), (NOW + 300, True))

    def test_lo_gastado_entre_la_lectura_y_el_corte_no_es_credito(self):
        """El saldo leído deja libre lo justo para un arranque, y 6 s × 2 ya se gastaron al cortar."""
        need = 2 * (9000 + 100 + authority.RECOUNT)
        for spare, free in ((0, need - 12), (12, need)):
            with self.subTest(free=free):
                self.setUp()
                self.roomy()
                self.raw = 191648 + need + 2 * 170 + spare
                self.publish(0, 0, '--inicio')
                self.publish(100, 5)
                self.publish(170, 6)
                self.assertEqual(min(self.book()['projection']['cycles'].values()), free)
                self.delay = 0
                p, _ = self.authority_pool()
                dos, = (vm for vm in p.candidates() if vm.id == esc.DOS)
                if free < need:
                    with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente: crédito incluido'):
                        p.authority.expansion(dos, 'resume', 9000)
                else:
                    p.authority.expansion(dos, 'resume', 9000)
                self.assertEqual(len(self.book()['expansions']), int(free == need))

    def closes_after_reading(self, change, closing):
        """La VM de una política cambia con el saldo ya leído. `closing` son sus segundos ponderados sin leer."""
        self.raw = self.with_policies(600000, ci=esc.CI)
        self.h.api.sandbox(CI, name='ci-job-1', type='large', billingMultiplier=2)
        self.publish(0, 5, '--inicio')
        bound = sum(row['incluidos'] for row in self.operator['externos'].values())
        self.after_reading = change
        self.publish(180, 6)
        row, = (row for row in self.published()['liquidaciones'] if row['closed'])
        self.assertEqual(self.book()['sessions'][row['session']]['vm'], CI)
        # La del pool gasta 6 s × 2 entre cada lectura y su corte.
        self.assertEqual(self.book()['cycle']['externo'], bound + 12 + closing)
        self.publish(360, 6)
        self.assertIn(row, self.published()['liquidaciones'])
        self.assertEqual(self.book()['cycle']['externo'], bound + 12)
        return row['through']

    def test_la_que_desaparece_tras_la_lectura_se_descuenta_una_vez(self):
        def vanish():
            rows = pool.read_json(self.h.api.path)
            rows.pop(CI, None)
            pool.atomic_json(self.h.api.path, rows)
        # El cierre sigue declarando sólo lo liquidado en el corte anterior.
        self.assertEqual(self.closes_after_reading(vanish, 2 * 6), NOW + 5)

    def test_la_que_para_tras_la_lectura_se_descuenta_hasta_su_parada(self):
        def stop():
            self.h.api.sandbox(CI, state='archived', stoppedAt=pool.stamp(NOW + 183))
        self.assertEqual(self.closes_after_reading(stop, 2 * 3), NOW + 183)

    def test_el_saldo_no_baja_lo_que_gasta_la_vm(self):
        self.publish(0, 5, '--inicio')
        self.publish(180, 5)
        self.spare = 1
        code, status, _ = self.run_at(360, 5)
        self.assertEqual((code, status['resultado']), (75, 'rechazado'))
        self.assertIn('cruce de saldo incompatible', status['motivo'])
        self.assertIn('faltan 1 s', status['motivo'])

    def test_libro_de_la_version_anterior(self):
        """El libro no trae las vivas tras instalar, ni tras volver atrás y volver a instalar."""
        for form in (None, ANTERIOR):
            with self.subTest(form=form):
                self.setUp()
                self.publish(0, 5, '--inicio')
                book = self.book()
                previous_form(book, form)
                pool.atomic_json(self.root / 'book.json', book)
                pool.atomic_json(self.root / 'head.json', [book['revision'], rules.digest(book)])
                self.publish(180, 5)
                self.assertEqual(self.book()['cycle']['lectura'].keys(), {'desde_ms', 'hasta_ms', 'vivas'})
                self.assertFalse(self.book()['blocked'])
                self.publish(360, 6.5)

    def with_ci(self):
        """Una VM del pool y una de CI, las dos vivas y a 2 por segundo, con dos cortes asentados."""
        self.raw = self.with_policies(600000, ci=esc.CI)
        self.h.api.sandbox(CI, name='ci-job-1', type='large', billingMultiplier=2)
        self.publish(0, 0, '--inicio')
        self.spare = -2 * 180
        self.publish(180, 0)

    def fallen(self, fall):
        """El saldo leído en NOW+360 baja `fall` desde el corte de NOW+180."""
        self.spare = -fall

    def test_un_comprobante_que_calla_una_viva_se_rechaza(self):
        """Con el saldo que sólo cuadraría si las calladas no gastaran."""
        for silent, fall in (((VM, CI), 0), ((CI,), 2 * 180)):
            for field in ('estado', 'vivas'):
                with self.subTest(calla=silent, campo=field):
                    self.setUp()
                    self.with_ci()
                    self.fallen(fall)
                    self.h.api.now, self.delay, before = NOW + 360, 0, self.book()
                    data, _, _ = cobertura.build(self.authority_pool()[0], False)
                    if field == 'estado':
                        for vm in silent:
                            data['sesiones'][vm].pop('estado', None)
                        reason = 'sin decir si .* está viva'
                    else:
                        # El comprobante no fija a quién se exige.
                        data['lectura']['vivas'] = {key: (NOW + 360) * 1000 for key, row in before['sessions'].items()
                                                    if row['vm'] not in silent}
                        reason = f'cruce de saldo incompatible.*faltan {4 * 180 - fall} s'
                    pool.atomic_json(self.proof, data)
                    code, _, err = self.inside('conciliar')
                    self.assertEqual(code, 75, err)
                    self.assertRegex(err, reason)
                    self.assertEqual(self.book(), before)

    def test_dos_vivas_se_exigen_enteras(self):
        self.with_ci()
        self.fallen(4 * 180 - 1)
        code, status, _ = self.run_at(360, 0)
        self.assertEqual(code, 75)
        self.assertIn('faltan 1 s', status['motivo'])
        self.fallen(4 * 180)
        self.publish(360, 0)

    def test_en_transito_entre_varias(self):
        self.with_ci()
        self.h.api.sandbox(CI, state='archiving')
        self.fallen(2 * 180 - 1)
        self.assertEqual(self.run_at(360, 0)[0], 75)
        self.fallen(2 * 180)
        self.publish(360, 0)
        rows = self.published()['sesiones']
        self.assertEqual((rows[CI]['estado'], rows[VM]['estado']), ('archiving', self.vm()['state']))
        alive, = self.book()['cycle']['lectura']['vivas']
        self.assertEqual(self.book()['sessions'][alive]['vm'], VM)

    def test_corte_a_mano_sin_instantes(self):
        self.publish(0, 5, '--inicio')
        self.h.api.now, self.delay = NOW + 180, 0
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
