"""El cruce de saldo compara el tramo entre las dos lecturas de Boat, no entre los dos cortes."""
import copy
import itertools
import json
import math
import random
import unittest
from fractions import Fraction
from unittest.mock import patch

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

    def cut(self, read, cutoff, *, took=0, stops=None, transit=(), proof='uso', created=NOW, now=None):
        """Un corte con el saldo leído en `read` (s) durante `took` y cerrado en `cutoff`.

        `stops` da la parada de cada sesión que cierra, `proof` su prueba y `transit` las VM que la autoridad
        ve apagarse en `now`, un segundo después del corte si no se dice otra cosa.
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
            s.vm: dict(nombre=s.vm, repo='ejemplo/uno', tipo='large', creada=pool.stamp(created))
            for s in live.values()})
        data['lectura'] = dict(desde_ms=round(read * 1000), hasta_ms=round((read + took) * 1000))
        cycle = dict(desde=DAY, hasta=DAY + 5 * 86400, saldo=self.balance, usados=self.QUOTA - self.balance,
                     piso=0, externo=0)
        book = copy.deepcopy(self.book)
        authority.reconcile(book, data, dict(cycles=[cycle], bills={rules.month(NOW): 0}, wallet=10**8, floor=0,
                                             authorized=0, starts=9, rate=100000), live,
                            {s.vm for s in live.values()} - set(transit), cutoff + 1 if now is None else now)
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

    def test_la_lectura_acaba_donde_la_baja_deja_de_cubrir(self):
        """Dos cortes no pueden repartirse el mismo rato de lectura, y el fin de la lectura es lo más que se espera."""
        for fall, start in ((2 * 98, 200), (2 * 99, 201), (2 * 98 + 1, 200.5), (2 * 101, 203), (2 * 150, 203)):
            with self.subTest(fall=fall):
                self.setUp()
                self.session('vm-a', 2, NOW)
                self.begin(NOW + 100, NOW + 105, took=2)
                self.balance -= fall
                self.cut(NOW + 200, NOW + 205, took=3)
                self.exact(math.floor(2 * (300 - start)), NOW + 300, NOW + 305)

    def test_el_instante_no_exige_de_mas_por_redondeo(self):
        """A 35/6 por segundo casi ningún instante cae en un microsegundo, y el gasto exacto roza el entero."""
        self.session('vm-a', 5.833333333333333, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= 526
        self.cut(NOW + 190, NOW + 195, took=3)
        self.exact(1049 - 526, NOW + 280, NOW + 285)

    def test_el_redondeo_del_instante_no_se_acumula(self):
        """600 cortes medidos siempre en el mismo punto de la lectura exigen, sumados, todo lo gastado."""
        self.session('vm-a', 7, NOW)
        self.begin(NOW + 100, NOW + 105, took=1)
        for n in range(1, 601):
            # 76 s a factor 7 son 10.857142… s: redondear a milisegundos perdonaría 0.006 s en cada corte.
            self.balance -= 76
            read = NOW + 101 + Fraction(76 * n, 7)
            self.cut(read - 1, math.ceil(read) + 1, took=2)
        self.exact(7 * (6620 - 101) - 600 * 76, NOW + 6620, NOW + 6625)

    def origins(self):
        """Desde qué instante (µs) se exige a cada VM."""
        return {self.book['sessions'][key]['vm']: Fraction(at)
                for key, at in self.book['cycle']['lectura']['vivas_us'].items()}

    def paid(self, fall, *args, **kwargs):
        """Un corte que acepta `fall`: los orígenes avanzan justo lo que se pagó, sin adelantar ni atrasar a nadie."""
        before, factors = self.origins(), {s.vm: Fraction(repr(s.factor)) for s in self.sessions.values()}
        self.balance -= fall
        self.cut(*args, **kwargs)
        after = self.origins()
        self.assertEqual(sum((after[vm] - at) * factors[vm] for vm, at in before.items()), fall * 10**6)
        self.assertTrue(all(after[vm] >= at for vm, at in before.items()), (before, after))
        # Exacto no puede ser creciente: el libro se escribe entero en cada corte.
        self.assertLess(max(len(str(at)) for at in after.values()), 50)

    def test_el_resto_del_instante_se_exige(self):
        """1081 a 6 por segundo caen entre dos microsegundos: quedan 1079, y un corte que baje 1078 cierra."""
        for i in range(3):
            self.session(f'vm-{i}', 2, NOW)
        self.begin(NOW + 179.75, NOW + 180, took=0.25)
        self.paid(1081, NOW + 360, NOW + 360, took=0.5)
        self.exact(1079, NOW + 540, NOW + 540, took=0.25)
        for n in range(1, 100):
            self.exact(1080, NOW + 540 + 180 * n, NOW + 540 + 180 * n, took=0.25)

    def test_el_resto_no_se_pierde_aunque_se_repita(self):
        """Tres xlarge y cortes cada 6 s: el resto es casi un microsegundo cada vez y nunca se perdona."""
        for i in range(3):
            self.session(f'vm-{i}', 5.555555555555555, NOW)
        self.begin(NOW + 100, NOW + 105)
        for n in range(1, 400):
            self.paid(100, NOW + 100 + 6 * n, NOW + 101 + 6 * n, took=0.25)

    def test_el_resto_no_se_va_con_la_que_se_apaga(self):
        """602 a 6 por segundo acaban entre dos microsegundos. Pare un grupo o el otro, los que siguen deben 299."""
        for factors, stopped in itertools.product(((2, 0.5, 0.5), (3,)), (0, 1)):
            for fall, covered in ((298, 'rechazado'), (299, (14, 14)), (300, (13, 14)), (313, None)):
                with self.subTest(factors=factors, stopped=stopped, fall=fall):
                    self.setUp()
                    groups = [[self.session(f'vm-{n}{i}', factor, NOW) for i, factor in enumerate(factors)]
                              for n in (0, 1)]
                    self.begin(NOW + 100, NOW + 105)
                    self.balance -= 602
                    self.cut(NOW + 200, NOW + 201, took=0.5)
                    stops = {session.key: NOW + 205 for session in groups[stopped]}
                    self.balance -= fall
                    if covered == 'rechazado':
                        with self.assertRaisesRegex(rules.Denied, 'faltan 1 s'):
                            self.cut(NOW + 300, NOW + 301, stops=stops)
                        continue
                    self.cut(NOW + 300, NOW + 301, stops=stops)
                    told = self.covered()
                    self.assertEqual(told and (*told[:2], sorted(told[2])),
                                     covered and (*covered, [s.vm for s in groups[stopped]]))

    def test_un_instante_demasiado_largo_cierra_con_su_motivo(self):
        """El libro no redondea ni crece sin fin: rechaza el corte, y pasa el que cubre toda la lectura."""
        session = self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        for bits, passes in ((authority.EXACT_BITS, True), (authority.EXACT_BITS + 1, False)):
            with self.subTest(bits=bits):
                at = (NOW + 100) * 10**6 + Fraction(1, 2**(bits - 1))
                self.book['cycle']['lectura']['vivas_us'][session.key] = str(at)
                before, balance = copy.deepcopy(self.book), self.balance
                self.balance = balance - 199
                if passes:
                    self.cut(NOW + 200, NOW + 205)
                    self.assertEqual(self.origins()['vm-a'] - at, 199 * 10**6 // 2)
                    self.book, self.balance = before, balance
                    continue
                with self.assertRaisesRegex(rules.Denied, f'exacto de vm-a ocupa {bits} bits y el máximo es 12000'):
                    self.cut(NOW + 200, NOW + 205)
                self.assertEqual(self.book, before)
                self.balance = balance - 200
                self.cut(NOW + 200, NOW + 205)
                self.assertEqual(self.origins(), {'vm-a': (NOW + 200) * 10**6})

    def test_una_vm_nueva_no_recorta_lo_que_debia_otra(self):
        """La lectura empieza justo cuando se vio a vm-b y a vm-a le faltaba medio segundo: los 402 se exigen."""
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.session('vm-b', 2, NOW + 105)
        self.exact(2 * 100, NOW + 200, NOW + 205, now=NOW + 299.75)
        self.exact(199, NOW + 299.75, NOW + 300)
        self.exact(402, NOW + 400.125, NOW + 401)
        for n in range(1, 100):
            self.exact(400, NOW + 400.125 + 100 * n, NOW + 401 + 100 * n)

    def test_la_misma_vm_nueva_en_dos_cortes_seguidos(self):
        """Dos lecturas a menos de un segundo de verla, con bajas de 2 y de 1: lo que vm-a debía se exige entero."""
        self.session('vm-a', 0.5, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.session('vm-b', 0.5, NOW + 175)
        self.exact(50, NOW + 200, NOW + 201, now=NOW + 205.8)
        self.paid(2, NOW + 205.85, NOW + 206)
        self.assertEqual(self.origins(), {'vm-a': (NOW + 204) * 10**6, 'vm-b': (NOW + 205.8) * 10**6})
        self.exact(1, NOW + 206.15, NOW + 207)
        self.assertEqual(self.origins(), dict.fromkeys(('vm-a', 'vm-b'), (NOW + 205.9) * 10**6))
        self.exact(97, NOW + 302.9, NOW + 303)

    def test_varias_altas_seguidas_no_suman_perdida(self):
        """Cinco altas, cada una leída 50 ms después de verla y con la baja truncada: se exige todo lo gastado."""
        self.session('vm-0', 0.5, NOW)
        self.begin(NOW + 100, NOW + 105)
        reads, seen, spent = [NOW + 200], [], 0
        for n in range(1, 6):
            self.session(f'vm-{n}', 0.5, NOW + 190 + n)
            seen.append(reads[-1] + Fraction(6 + n % 2, 1) + Fraction(150 + 7 * n, 1000))
            owed = sum((reads[-1] - at) / 2 for at in [NOW + 200, *seen[:-1]])
            fall = 50 if n == 1 else math.floor(owed) - spent
            spent += fall if n > 1 else 0
            self.exact(fall, reads[-1], math.floor(reads[-1]) + 1, now=seen[-1])
            reads.append(seen[-1] + Fraction(1, 20))
        owed = sum((reads[-1] - at) / 2 for at in [NOW + 200, *seen])
        self.exact(math.floor(owed) - spent, reads[-1], math.floor(reads[-1]) + 1)

    def test_la_fraccion_que_falta_se_arrastra(self):
        """Medio segundo por corte: la baja truncada pasa siempre, y perderlo en cada corte no."""
        self.session('vm-a', 0.5, NOW)
        self.begin(NOW + 100, NOW + 105)
        for n, fall in enumerate((90, 91, 90, 91, 90, 91), 1):
            self.exact(fall, NOW + 100 + 181 * n, NOW + 105 + 181 * n)

    def test_lo_que_se_vio_vivo_mas_tarde_no_se_adelanta(self):
        """La autoridad vio viva a vm-b mucho después del corte: una lectura previa a eso no le exige antes."""
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.session('vm-b', 3, NOW + 105)
        self.exact(2 * 100, NOW + 200, NOW + 205, now=NOW + 700)
        self.exact(2 * 100, NOW + 300, NOW + 305)
        self.exact(2 * 500 + 3 * 100, NOW + 800, NOW + 805)

    def serie(self, seed, *, lost=0, cuts=250):
        """Cortes con el saldo exacto de Boat truncado a segundos, medido en un punto al azar de cada lectura.

        Factores distintos y sesiones que nacen, se apagan o pasan un corte en tránsito sin dejar de gastar. Con
        `lost`, segundos sin descontar en cada corte, todas siguen vivas, la lectura dura 2 s y la medida es la de su
        mitad. Devuelve en qué corte se rechaza, o None.
        """
        self.setUp()
        self.QUOTA, balance = 10**8, 9 * 10**7
        r, t = random.Random(seed), NOW + 100
        rows = [(self.session(f'vm-{i}', factor, NOW), NOW, None)
                for i, factor in enumerate(r.sample((0.5, 1.3, 2, 5.555555555555555, 0.1, 7), 3))]

        def real(at):
            return sum(Fraction(repr(s.factor)) * max(0, min(at, end or at) - begin) for s, begin, end in rows)
        for n in range(cuts):
            took = 2 if lost else r.choice((0, Fraction(r.randrange(1, 2000), 1000)))
            measured = t + took * Fraction(500 if lost else r.randrange(0, 1001), 1000)
            self.balance = math.floor(balance + Fraction(1, 3) - real(measured)) + lost * n
            cutoff = math.floor(t + took) + r.randrange(1, 6)
            stops, transit = {}, ()
            if not lost:
                gone = next((row for row in rows if row[2] and row[0].key in self.sessions), None)
                if gone:
                    # El libro ya la contó hasta el corte que la vio apagarse, y no la cierra antes.
                    stops = {gone[0].key: last - 1}
                elif n % 7 == 3 and len(self.sessions) > 1:
                    # Deja de descontarse tras la lectura anterior, y Boat da la parada al segundo siguiente.
                    k = r.randrange(len(rows))
                    s, begin, end = rows[k]
                    if s.key in self.sessions and not end and begin < last:
                        rows[k] = s, begin, last + 3
                        self.balance = math.floor(balance + Fraction(1, 3) - real(measured))
                        transit = (s.vm,)
                elif n % 5 == 1:
                    transit = (r.choice([s.vm for s in self.sessions.values()]),)
                if n % 9 == 2:
                    born = cutoff - 1
                    rows.append((self.session(f'vm-n{n}', r.choice((0.5, 2, 5.555555555555555)), born), born, None))
            try:
                self.cut(t, cutoff, took=took, stops=stops, transit=transit)
            except rules.Denied as error:
                self.assertIn('cruce de saldo incompatible', str(error))
                return n
            row = self.book['cycle']['lectura'].get('tapado')
            self.assertTrue(row is None or not lost and row['vms'] and 0 < row['faltan'] <= row['tope'], row)
            last, t = cutoff + 1, cutoff + 1 + Fraction(r.randrange(1, 180_000), 1000)
        return None

    def test_serie_larga_de_saldo_truncado(self):
        """Truncar el saldo no se acumula: ningún corte honesto se rechaza, y perder un segundo en cada uno, sí."""
        for seed in range(4):
            with self.subTest(seed=seed):
                self.assertIsNone(self.serie(seed))
                self.assertIsNotNone(self.serie(seed, lost=1, cuts=200))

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

    def two_with_one_stopping(self, fall, took=0):
        """vm-a sigue viva y gasta 200 s; Boat para vm-b en NOW+150, pero dejó de descontarla en NOW+143 (129 s)."""
        self.session('vm-a', 2, NOW)
        session = self.session('vm-b', 3, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= fall
        self.cut(NOW + 200, NOW + 205, took=took, stops={session.key: NOW + 150})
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

    def test_la_que_vuelve_a_estar_viva_se_exige_desde_el_corte_anterior(self):
        """El corte que la vio en tránsito no le exige nada, y el siguiente, todo lo gastado desde él."""
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.cut(NOW + 200, NOW + 205, transit=('vm-a',))
        self.exact(2 * 100, NOW + 300, NOW + 305)
        self.exact(2 * 100, NOW + 400, NOW + 405)

    def test_la_recien_vista_en_transito_se_exige_desde_que_se_vio(self):
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.session('vm-b', 3, NOW + 190)
        self.exact(2 * 100, NOW + 200, NOW + 205, transit=('vm-b',))
        self.exact(2 * 100 + 3 * 94, NOW + 300, NOW + 305)

    def test_un_tramo_partido_tras_un_transito_se_exige_igual(self):
        old = self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105, transit=('vm-a',))
        self.session('vm-a', 2, NOW + 205, 'g2')
        self.exact(2 * 100, NOW + 200, NOW + 206, stops={old.key: NOW + 205}, proof=f'boat-tramo-vm-a-{NOW + 205}')
        self.exact(2 * 100, NOW + 300, NOW + 306)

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
        # Lo dicen los hechos y no la referencia del cierre.
        with self.assertRaisesRegex(rules.Denied, 'cruce de saldo incompatible.*faltan 1 s'):
            self.followed(199, proof='cierre-')
        self.followed(200, proof='cierre-')
        self.exact(2 * 100, NOW + 300, NOW + 306)
        # Si no empieza donde acaba la otra, es otra sesión, y se exige desde que la autoridad la vio viva.
        self.followed(0, proof='boat-parada-vm-a-', start=NOW + 206)
        self.exact(2 * 93, NOW + 300, NOW + 306)
        # Tampoco sigue en la de otra VM que empieza en ese segundo.
        self.followed(0, vm='vm-b', proof='cierre-')
        # Un tramo cuya VM se apaga no exige nada, como cualquier otra en tránsito.
        self.followed(0, transit=('vm-a',))

    def test_la_que_cierra_sin_durar_nada_no_se_sigue_a_si_misma(self):
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        session = self.session('vm-b', 3, NOW + 205)
        self.exact(2 * 100, NOW + 200, NOW + 205)
        self.closed.append(dict(id='vm-b-nada', session=session.key, through=NOW + 205, closed=True, seconds=0,
                                proof='boat-parada-vm-b'))
        self.exact(2 * 100, NOW + 300, NOW + 305, stops={session.key: NOW + 205})

    def test_un_tramo_que_no_duro_nada_no_es_su_propia_continuacion(self):
        self.session('vm-a', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        session = self.session('vm-b', 3, NOW + 205)
        self.exact(2 * 100, NOW + 200, NOW + 205)
        self.closed.append(dict(id='vm-b-nada', session=session.key, through=NOW + 205, closed=True, seconds=0,
                                proof=f'boat-tramo-vm-b-{NOW + 205}'))
        self.balance -= 2 * 100
        with self.assertRaisesRegex(rules.Denied, 'vm-b'):
            self.cut(NOW + 300, NOW + 305, stops={session.key: NOW + 205})

    def covered(self):
        """Lo que el último corte dejó pasar con una no exigida de por medio: segundos que faltan, tope y VM."""
        row = self.book['cycle']['lectura'].get('tapado')
        return row and (row['faltan'], row['tope'], [vm['id'] for vm in row['vms']])

    def test_lo_tapado_no_pasa_de_lo_que_gasto_la_apagada(self):
        """vm-a gasta 200 s y sigue; vm-b, 3 × 50 = 150 s hasta su parada."""
        for fall, covered in ((349, (1, 150, ['vm-b'])), (350, None), (351, None), (200, (150, 150, ['vm-b']))):
            with self.subTest(fall=fall):
                self.setUp()
                self.two_with_one_stopping(fall)
                self.assertEqual(self.covered(), covered)
        self.setUp()
        with self.assertRaisesRegex(rules.Denied, 'faltan 1 s'):
            self.two_with_one_stopping(199)

    def test_lo_tapado_se_redondea_una_vez(self):
        """Cada una gasta 360.75 s: juntas, 721 enteros y no dos veces 360."""
        for fall, covered in ((720, (1, 360, ['vm-b'])), (721, None), (360, (360, 360, ['vm-b']))):
            with self.subTest(fall=fall):
                self.setUp()
                self.session('vm-a', 3.6075, NOW)
                self.session('vm-b', 3.6075, NOW)
                self.begin(NOW + 100, NOW + 105)
                self.balance -= fall
                self.cut(NOW + 200, NOW + 205, transit=('vm-b',))
                self.assertEqual(self.covered(), covered)

    def test_lo_tapado_no_pasa_del_tope_por_redondeo(self):
        """vm-b gasta 49.999… s, y el instante de vm-a se redondea al microsegundo siguiente."""
        self.session('vm-a', 7, NOW)
        session = self.session('vm-b', 5.555555555555555, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= 7 * 100 + 1
        self.cut(NOW + 200, NOW + 205, took=1, stops={session.key: NOW + 109})
        self.assertEqual(self.covered(), (49, 49, ['vm-b']))

    def test_lo_tapado_cuenta_el_rato_de_la_lectura(self):
        """Lo que se atribuye a vm-a dentro de la lectura no se le exige luego: si lo tapó vm-b, se dice."""
        for fall, covered, rest in ((350, (4, 150, ['vm-b']), 196), (353, (1, 150, ['vm-b']), 196), (354, None, 196),
                                    (202, (150, 150, ['vm-b']), 198)):
            with self.subTest(fall=fall):
                self.setUp()
                self.two_with_one_stopping(fall, took=2)
                self.assertEqual(self.covered(), covered)
                self.exact(rest, NOW + 300, NOW + 305)

    def test_lo_tapado_acaba_donde_empieza_el_corte_siguiente(self):
        """vm-a paga sola hasta NOW+305, porque vm-b se vio mucho después. Lo de vm-c hasta ahí es lo tapado."""
        self.session('vm-a', 2, NOW)
        self.session('vm-c', 1, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.session('vm-b', 3, NOW + 105)
        self.exact(3 * 100, NOW + 200, NOW + 205, now=NOW + 700)
        self.balance -= 210
        self.cut(NOW + 300, NOW + 311, took=10, transit=('vm-c',))
        self.assertEqual(self.covered(), (105, 105, ['vm-c']))
        self.exact(3 * 95, NOW + 400, NOW + 405)

    def test_lo_tapado_se_cuenta_una_sola_vez(self):
        """vm-b gasta de NOW+100 a NOW+402: dos cortes en tránsito y uno que para dentro de la lectura."""
        self.session('vm-a', 2, NOW)
        session = self.session('vm-b', 3, NOW)
        self.begin(NOW + 100, NOW + 105)
        total = 0
        for read, took, fall, cap, how in ((200, 2, 202, 303, dict(transit=('vm-b',))),
                                           (300, 2, 200, 300, dict(transit=('vm-b',))),
                                           (400, 2, 200, 300, dict(stops={session.key: NOW + 402})),
                                           (500, 0, 198, 3, {})):
            self.balance -= fall
            self.cut(NOW + read, NOW + read + 5, took=took, **how)
            # El saldo sólo baja por vm-a: falta todo lo de vm-b.
            self.assertEqual(self.covered(), (cap, cap, ['vm-b']))
            total += cap
        self.assertEqual(total, 3 * (402 - 100))
        self.exact(2 * 100, NOW + 600, NOW + 605)
        self.assertIsNone(self.covered())

    def test_la_fraccion_de_una_no_se_le_exige_a_otra(self):
        """A vm-a le falta medio segundo desde NOW+200. vm-b, en tránsito, ya se contó hasta la lectura, en NOW+201."""
        self.session('vm-a', 0.5, NOW)
        self.session('vm-b', 2, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.balance -= 50
        self.cut(NOW + 201, NOW + 206, transit=('vm-b',))
        self.assertEqual(self.covered(), (202, 202, ['vm-b']))
        self.exact(50 + 2 * 100, NOW + 301, NOW + 306)

    def test_lo_tapado_distingue_la_nueva(self):
        """vm-b para y vuelve a encenderse, con otra sesión, entre dos cortes."""
        self.session('vm-a', 2, NOW)
        old = self.session('vm-b', 3, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.session('vm-b', 3, NOW + 160, 'g2')
        self.balance -= 200
        self.cut(NOW + 200, NOW + 205, stops={old.key: NOW + 150})
        self.assertEqual(self.covered(), (270, 270, ['vm-b', 'vm-b']))
        self.assertEqual(sorted(vm['nueva'] for vm in self.book['cycle']['lectura']['tapado']['vms']), [False, True])

    def test_lo_tapado_de_la_recien_vista_cuenta_desde_que_se_vio(self):
        """vm-b apareció en el corte anterior, visto en NOW+206, y ahora se apaga: antes de eso no se le exigía nada."""
        for split in (False, True):
            with self.subTest(split=split):
                self.setUp()
                self.session('vm-a', 2, NOW)
                self.begin(NOW + 100, NOW + 105)
                new = self.session('vm-b', 3, NOW + 150)
                self.exact(200, NOW + 200, NOW + 205)
                if split:
                    self.session('vm-b', 3, NOW + 305, 'g2')
                self.balance -= 200
                self.cut(NOW + 300, NOW + 306, stops={new.key: NOW + 305} if split else {}, transit=('vm-b',))
                self.assertEqual(self.covered(), (3 * 94, 3 * 94, ['vm-b']))

    def test_lo_que_tapa_una_recien_encendida(self):
        """vm-b no estaba en el corte anterior. Cuenta desde que nació o, si es posterior, desde la otra lectura."""
        for start, gasto in ((150, 150), (90, 300)):
            for missing in (0, 1, gasto):
                with self.subTest(start=start, missing=missing):
                    self.setUp()
                    self.session('vm-a', 2, NOW)
                    self.begin(NOW + 100, NOW + 105)
                    self.session('vm-b', 3, NOW + start)
                    self.balance -= 200 + gasto - missing
                    self.cut(NOW + 200, NOW + 205)
                    self.assertEqual(self.covered(), (missing, gasto, ['vm-b']) if missing else None)

    def test_lo_tapado_en_transito_y_al_partirse(self):
        self.session('vm-a', 2, NOW)
        self.session('vm-b', 3, NOW)
        self.begin(NOW + 100, NOW + 105)
        self.exact(200, NOW + 200, NOW + 205, transit=('vm-b',))
        self.assertEqual(self.covered(), (300, 300, ['vm-b']))
        self.balance -= 500
        self.cut(NOW + 300, NOW + 305, transit=('vm-b',))
        self.assertIsNone(self.covered())
        # Se parte mientras se apaga: cuenta el tramo entero. Si sigue viva, se exige y no hay nada tapado.
        self.followed(0, transit=('vm-a',))
        self.assertEqual(self.covered(), (200, 200, ['vm-a']))
        self.followed(200)
        self.assertIsNone(self.covered())
        self.exact(200, NOW + 300, NOW + 306)
        self.assertIsNone(self.covered())

    def test_lo_tapado_cuenta_desde_donde_se_exigia(self):
        """La lectura anterior duró 2 s y su baja sólo llegó al principio: desde ahí gastó la que se apaga."""
        for split in (False, True):
            with self.subTest(split=split):
                self.setUp()
                old = self.session('vm-a', 2, NOW)
                self.begin(NOW + 100, NOW + 105)
                self.exact(200, NOW + 200, NOW + 205, took=2)
                if split:
                    self.session('vm-a', 2, NOW + 305, 'g2')
                self.cut(NOW + 300, NOW + 306, stops={old.key: NOW + 305} if split else {}, transit=('vm-a',))
                self.assertEqual(self.covered(), (200, 200, ['vm-a']))

    def test_lo_tapado_no_se_acumula(self):
        """El tramo siguiente se exige entero, y entre los dos la baja cubre al menos todo lo de la viva."""
        for took, fall in ((0, 200), (0, 349), (2, 200), (2, 202), (2, 204), (2, 300)):
            with self.subTest(took=took, fall=fall):
                self.setUp()
                self.session('vm-a', 2, NOW)
                session = self.session('vm-b', 3, NOW)
                self.begin(NOW + 100, NOW + 105)
                self.balance -= fall
                self.cut(NOW + 200, NOW + 205, took=took, stops={session.key: NOW + 150})
                self.assertIsNotNone(self.covered())
                rest = 2 * 100 - min(2 * took, fall - 200)
                self.assertGreaterEqual(fall + rest, 2 * 200)
                self.exact(rest, NOW + 300, NOW + 305)
                self.assertIsNone(self.covered())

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
        self.assertEqual(math.floor(authority.spent(
            {'k': rules.Session('vm', 'g', 0, 900000, 5.555555555555555)}, {'k': (0, 900000 * 10**6)})), 4999999)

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

    def test_lectura_anterior_a_la_del_corte_previo(self):
        begin = NOW * 1000
        for cutoff, last, passes in ((NOW, None, True), (NOW, begin - 1, True), (NOW, begin, False),
                                     (NOW, begin + 5, False), (NOW + 1, begin - 1, False), (NOW + 1, None, False)):
            with self.subTest(cutoff=cutoff - NOW, last=last):
                book = dict(cutoff=cutoff, cycle=dict(lectura=dict(hasta_ms=last)) if last else dict())
                cut = dict(corte=NOW + 9, lectura=dict(desde_ms=begin, hasta_ms=begin + 5))
                if passes:
                    authority.check_reading(cut, NOW + 9, book)
                else:
                    with self.assertRaisesRegex(rules.Denied, 'anterior a la del corte previo'):
                        authority.check_reading(cut, NOW + 9, book)

    def test_instantes_invalidos(self):
        cut, book = dict(corte=NOW), authority.new_book('org')
        good = dict(desde_ms=NOW * 1000 - 10, hasta_ms=NOW * 1000 + 200)
        authority.check_reading(dict(cut, lectura=good), NOW + 0.2, book)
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
                authority.check_reading(dict(cut, lectura=reading), now, book)


class Demoras(esc.Escenario):
    """El generador entero con un Boat que tarda: el saldo se mide al leerlo y el inventario llega después."""

    def setUp(self):
        super().setUp()
        self.delay, self.took, self.stop, self.spare = 5, 0, None, 0
        self.after_reading = lambda: None
        self.h.api.limits = copy.deepcopy(self.ledger.data['limites'])
        transport = self.h.api.transport

        def slow(method, path, headers, body, timeout):
            if path == '/limits':
                until = min(self.h.api.now, self.stop or self.h.api.now)
                fixture.at_remaining(self.h.api.limits, self.raw - int(2 * (until - NOW)) + self.spare)
                limits = copy.deepcopy(transport(method, path, headers, body, timeout))
                self.after_reading()
                self.h.api.now += self.took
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
            desde_ms=(NOW + 180) * 1000, hasta_ms=(NOW + 180) * 1000,
            cuenta_us=(NOW + 180) * 10**6, vivas_us={key: (NOW + 180) * 10**6}))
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
        key, = self.book()['sessions']
        self.assertEqual(self.book()['cycle']['lectura']['vivas_us'], {key: (NOW + 360) * 10**6})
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
                reading = self.book()['cycle']['lectura']
                self.assertEqual(reading.keys(), {'desde_ms', 'hasta_ms', 'cuenta_us', 'vivas_us'})
                self.assertEqual(reading['cuenta_us'], reading['hasta_ms'] * 1000)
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
            for field in ('estado', 'vivas_us'):
                with self.subTest(calla=silent, campo=field):
                    self.setUp()
                    self.with_ci()
                    self.fallen(fall)
                    self.h.api.now, self.delay, before = NOW + 360, 0, self.book()
                    data, _, _ = cobertura.build(self.authority_pool()[0], False)
                    # El comprobante no fija a quién se exige: Boat las sigue dando por vivas.
                    if field == 'estado':
                        for vm in silent:
                            data['sesiones'][vm]['estado'] = 'archiving'
                    else:
                        data['lectura']['vivas_us'] = {
                            key: (NOW + 360) * 10**6 for key, row in before['sessions'].items() if row['vm'] not in silent}
                    pool.atomic_json(self.proof, data)
                    code, _, err = self.inside('conciliar')
                    self.assertEqual(code, 75, err)
                    self.assertRegex(err, f'cruce de saldo incompatible.*faltan {4 * 180 - fall} s')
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
        # Vuelve a estar viva: se le exige desde ese corte.
        self.h.api.sandbox(CI, state='ready')
        self.fallen(4 * 180 - 1)
        code, status, _ = self.run_at(540, 0)
        self.assertEqual(code, 75)
        self.assertIn('faltan 1 s', status['motivo'])
        self.fallen(4 * 180)
        self.publish(540, 0)

    def test_la_recien_encendida_sale_en_el_evento_y_se_exige_despues(self):
        """Boat la lista desde NOW+180 sin que el saldo baje por ella."""
        for state in ('provisioning', 'ready'):
            with self.subTest(state=state):
                self.setUp()
                self.raw = self.with_policies(600000, ci=esc.CI)
                self.publish(0, 0, '--inicio')
                self.publish(180, 0)
                self.h.api.sandbox(CI, name='ci-job-1', type='large', billingMultiplier=2, state=state)
                self.publish(360, 0)
                event, = self.journal()
                self.assertEqual((event['faltan'], event['tope'], event['vms']),
                                 (360, 360, [dict(id=CI, nombre='ci-job-1', nueva=True)]))
                self.h.api.sandbox(CI, state='ready')
                self.fallen(2 * 180 - 1)
                code, status, _ = self.run_at(540, 0)
                self.assertEqual(code, 75)
                self.assertIn('faltan 1 s', status['motivo'])
                self.fallen(2 * 180)
                self.publish(540, 0)
                self.assertEqual(len(self.journal()), 1)

    def test_dos_cortes_no_comparten_el_rato_de_una_lectura(self):
        """Cada lectura dura 2 s. La tercera sólo cuadra con la primera si la segunda midió en dos instantes."""
        for last, code in ((4, 75), (3, 75), (0, 0), (-4, 0)):
            with self.subTest(sin_descontar=last):
                self.setUp()
                self.took = 2
                self.publish(0, 0, '--inicio')
                self.spare = -4
                self.publish(180, 0)
                self.spare = 0
                self.publish(360, 0)
                self.spare = last
                got, status, _ = self.run_at(540, 0)
                self.assertEqual(got, code, status['motivo'])
                if code:
                    self.assertIn(f'faltan {last} s', status['motivo'])

    def by_hand(self, t, change=lambda data: None, when=None):
        """Un candidato del generador en `t`, cambiado a mano y conciliado en `when`."""
        self.h.api.now = NOW + t
        data, _, _ = cobertura.build(self.authority_pool()[0], False)
        change(data)
        pool.atomic_json(self.proof, data)
        if when:
            self.h.api.now = NOW + when
        return self.inside('conciliar')

    def test_una_lectura_de_antes_del_corte_asentado_no_sirve(self):
        self.publish(0, 5, '--inicio')
        self.publish(180, 5)
        before, reading = self.book(), self.published()['lectura']
        self.spare = 2 * 180
        code, _, err = self.by_hand(360, lambda data: data.update(lectura=reading))
        self.assertEqual(code, 75)
        self.assertIn('lectura del saldo anterior a la del corte previo', err)
        self.assertEqual(self.book(), before)

    def test_la_nueva_se_exige_desde_que_la_autoridad_la_vio(self):
        """Un corte a medias que se concilia mucho después no dice desde cuándo estaba viva la nueva."""
        self.raw = self.with_policies(600000, ci=esc.CI)
        self.publish(0, 0, '--inicio')
        self.publish(180, 0)
        self.h.api.sandbox(CI, name='ci-job-1', type='large', billingMultiplier=2)
        self.delay = 0
        code, _, err = self.by_hand(360, when=700)
        self.assertEqual(code, 0, err)
        before = self.book()
        for missing, code in ((1, 75), (0, 0)):
            self.spare = missing - 2 * 200
            self.assertEqual(self.run_at(900, 0)[0], code)
        since = {before['sessions'][key]['vm']: at for key, at in before['cycle']['lectura']['vivas_us'].items()}
        self.assertEqual(since, {VM: (NOW + 360) * 10**6, CI: (NOW + 700) * 10**6})

    def journal(self):
        return [row for row in pool.events(self.h.state / 'eventos.jsonl') if row['evento'] == 'baja_tapada']

    def stopping(self, fall):
        """La de CI para en NOW+300, a 2 por segundo; el saldo baja `fall` hasta NOW+360."""
        self.with_ci()
        self.h.api.sandbox(CI, state='archived', stoppedAt=pool.stamp(NOW + 300))
        self.fallen(fall)

    def test_lo_tapado_deja_un_solo_evento_por_corte(self):
        self.stopping(2 * 180 - 1)
        self.assertEqual(self.run_at(360, 0)[0], 75)
        self.assertEqual(self.journal(), [])
        self.fallen(2 * 180 + 200)
        self.publish(360, 0)
        event, = self.journal()
        self.assertEqual(event, dict(evento='baja_tapada', en=pool.stamp(NOW + 360), corte=NOW + 360, faltan=40, tope=240,
                                     vms=[dict(id=CI, nombre='ci-job-1', nueva=False)]))
        self.publish(540, 0)
        self.assertEqual(len(self.journal()), 1)

    def test_una_que_para_dentro_de_la_lectura_sale_en_el_evento(self):
        """Lectura de NOW+360 a NOW+362. A la viva se le atribuyen 364 s, hasta el final."""
        for stop, missing in ((360, 0), (361, 2), (362, 4)):
            with self.subTest(para=stop):
                self.setUp()
                self.with_ci()
                self.h.api.sandbox(CI, state='archived', stoppedAt=pool.stamp(NOW + stop))
                self.took = 2
                self.fallen(724)
                self.publish(360, 1)
                self.assertEqual([(row['faltan'], row['tope']) for row in self.journal()],
                                 [(missing, 2 * (stop - 180))] if missing else [])
                # Desde NOW+362 sólo gasta la viva.
                self.took = 0
                for last, code in ((355, 75), (356, 0)):
                    self.fallen(724 - 360 + last)
                    self.assertEqual(self.run_at(540, 0)[0], code)
                self.assertEqual(len(self.journal()), int(missing > 0))

    def test_sin_faltante_no_hay_evento(self):
        self.stopping(2 * 180 + 2 * 120)
        self.publish(360, 0)
        self.assertEqual(self.journal(), [])

    def test_lo_tapado_con_deficit_tambien_se_ve(self):
        self.stopping(2 * 180)
        with patch.object(authority, 'project', side_effect=rules.Deficit('crédito insuficiente')):
            code, status, _ = self.run_at(360, 0)
        self.assertEqual((code, status['resultado']), (75, 'deficit'))
        self.assertEqual([row['faltan'] for row in self.journal()], [240])

    def test_sin_poder_escribir_el_evento_el_corte_sigue_publicado(self):
        self.stopping(2 * 180)
        with patch.object(pool.Pool, 'record', side_effect=OSError('disco lleno')):
            code, status, err = self.run_at(360, 0)
        self.assertEqual((code, status['resultado'], self.book()['cutoff']), (0, 'publicado', NOW + 360))
        self.assertEqual(self.book()['proof'], rules.digest(self.published()))
        for said in (err, self.h.notices[-1]):
            self.assertIn(f'corte {NOW + 360} publicado sin su evento baja_tapada', said)
            self.assertIn('disco lleno', said)
        self.assertEqual(self.journal(), [])

    def test_un_corte_que_no_se_asienta_no_deja_evento(self):
        self.stopping(2 * 180)
        with patch.object(authority.Authority, 'commit', side_effect=OSError('disco lleno')):
            self.assertEqual(self.run_at(360, 0)[0], 75)
        self.assertEqual(self.journal(), [])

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
