"""El cruce de saldo contra una cuenta exacta hecha aparte, con altas, apagados y cortes irregulares al azar."""
import math
import random
import unittest
from fractions import Fraction
from itertools import combinations

import test_cruce
from admission import Denied

NOW = test_cruce.NOW
US = 10**6
FACTORS = (0.1, 0.5, 1, 2, 2, 3.6075, 5.555555555555555, 5.833333333333333)


class Modelo:
    """Qué debe exigir y contar cada corte. No usa el código del pool: sólo fracciones e instantes en µs."""

    def __init__(self):
        self.vms, self.origin, self.last = {}, {}, None

    def spent(self, spans):
        return sum((max(Fraction(0), Fraction(end) - begin) * self.vms[vm][0] for vm, begin, end in spans),
                   Fraction(0)) / US

    def demand(self, begin, seen):
        """Lo que gastaron desde su origen las que ya estaban y siguen vivas."""
        self.due = {vm: at for vm, at in self.origin.items() if vm in seen}
        return math.floor(self.spent((vm, at, begin) for vm, at in self.due.items()))

    def instant(self, fall, end):
        """Hasta dónde paga la baja. Lo gastado es convexo, así que es el primer instante entre los de cada grupo."""
        groups = (group for n in range(1, len(self.due) + 1) for group in combinations(self.due, n))
        return min([Fraction(end)] + [
            (fall * US + sum(self.vms[vm][0] * self.due[vm] for vm in group)) / sum(self.vms[vm][0] for vm in group)
            for group in groups])

    def settle(self, fall, begin, end, through, live, now):
        """Asienta la baja. Devuelve lo que se perdió de cuenta y lo que gastaron las no exigidas, sin redondear."""
        until = self.instant(fall, end)
        mark = max(until, Fraction(begin))
        others = [(vm, max(self.vms[vm][1], self.origin.get(vm, self.last)), min(Fraction(at), mark))
                  for vm, at in through.items() if vm not in self.due]
        extra = self.spent(others)
        lost = min(Fraction(fall), self.spent((vm, at, end) for vm, at in self.due.items())) + extra - fall
        self.origin = {vm: max(self.due[vm], until) if vm in self.due
                       else max(self.origin[vm], mark) if vm in self.origin else Fraction(math.ceil(now * US))
                       for vm in live}
        self.last = mark
        return max(lost, Fraction(0)), extra


class Azar(unittest.TestCase):
    """Cada serie elige con qué Boat se cruza: honesto, el que descuenta lo mínimo admisible o uno cualquiera."""
    SERIES, CORTES = 60, 25

    def start(self, seed):
        self.rng = random.Random(seed)
        self.pool, self.model = test_cruce.Cuenta(), Modelo()
        self.pool.setUp()
        self.count = 0
        for _ in range(self.rng.randint(1, 4)):
            self.power_on(NOW)
        self.pool.begin(NOW + 100, NOW + 105)
        self.model.origin = dict.fromkeys(self.model.vms, Fraction((NOW + 100) * US))
        self.model.last = Fraction((NOW + 100) * US)
        self.cutoff, self.now = NOW + 105, Fraction(NOW + 106)
        self.truth, self.paid = Fraction(self.rng.randrange(1000), 1000), 0

    def power_on(self, at):
        vm = f'vm-{self.count}'
        self.count += 1
        factor = self.rng.choice(FACTORS)
        self.pool.session(vm, factor, at)
        self.model.vms[vm] = Fraction(repr(factor)), at * US

    def real(self, instant):
        """Lo que descontaría un Boat honesto hasta `instant`, con el saldo truncado a segundos."""
        spent = sum((max(Fraction(0), min(Fraction(self.stopped.get(vm, instant)), instant)
                         - max(start, (NOW + 100) * US)) * factor
                     for vm, (factor, start) in self.model.vms.items()), Fraction(0)) / US
        return math.floor(spent + self.truth) - self.paid

    def step(self, boat):
        rng, model = self.rng, self.model
        # En milisegundos. A veces la lectura empieza pegada al corte o a la hora en que se vio a la última.
        base = self.cutoff * 1000 if rng.random() < .1 else max(self.cutoff * 1000, math.ceil(self.now * 1000))
        begin = base + rng.choice((rng.randrange(1, 900), rng.randrange(1000, 20000), rng.randrange(20000, 400000)))
        end = begin + rng.choice((0, rng.randrange(1, 3000)))
        cutoff = end // 1000 + rng.randint(0 if end % 1000 == 0 else 1, 4)
        now = Fraction(cutoff * 1000 + rng.randrange(0, 3000), 1000)
        sessions = self.pool.sessions
        stops = {key: rng.randint(self.cutoff, cutoff) for key, s in sessions.items()
                 if rng.random() < .12 and s.start < self.cutoff}
        self.stopped.update({sessions[key].vm: at * US for key, at in stops.items()})
        while len(sessions) - len(stops) < 6 and rng.random() < .25:
            self.power_on(rng.randint(self.cutoff, max(self.cutoff, cutoff - 1)))
        live = {s.vm for key, s in sessions.items() if key not in stops}
        transit = {vm for vm in live if rng.random() < .08}
        through = {s.vm: stops.get(key, cutoff) * US for key, s in sessions.items()
                   if stops.get(key, cutoff) > s.start}
        # Lo que gastó una que paró después de la lectura anterior cuenta en ésta.
        through.update(self.stopped)
        cut = dict(took=Fraction(end - begin, 1000), stops=stops, transit=transit, now=now)
        demand = model.demand(begin * 1000, live - transit)
        if demand:
            with self.assertRaisesRegex(Denied, 'faltan 1 s'):
                self.pay(demand - 1, begin, cutoff, cut)
        if boat == 'honesto':
            fall = self.real(Fraction(rng.randint(begin, end) * 1000))
            self.assertGreaterEqual(fall, demand, 'se cerraría con un Boat que descuenta todo')
        else:
            fall = demand if boat == 'mínimo' else demand + rng.choice((0, 1, rng.randrange(1, 40), rng.randrange(1, 4000)))
        before, last = dict(model.origin), model.last
        self.pay(fall, begin, cutoff, cut)
        self.paid += fall
        due = set(model.due)
        lost, extra = model.settle(fall, begin * 1000, end * 1000, through, live, now)
        self.conserve(fall, before, last, through, due)
        self.compare(lost, extra)
        self.cutoff, self.now = cutoff, now

    def pay(self, fall, begin, cutoff, cut):
        balance = self.pool.balance
        self.pool.balance -= fall
        try:
            self.pool.cut(Fraction(begin, 1000), cutoff, **cut)
        except Denied:
            self.pool.balance = balance
            raise

    def compare(self, lost, extra):
        """Los instantes del libro son los del modelo, y el evento dice los mismos segundos."""
        reading = self.pool.book['cycle']['lectura']
        self.assertEqual({self.pool.book['sessions'][key]['vm']: Fraction(at)
                          for key, at in reading['vivas_us'].items()}, self.model.origin)
        self.assertEqual(Fraction(reading['cuenta_us']), self.model.last)
        told = reading.get('tapado', dict(faltan=0, tope=math.floor(extra)))
        self.assertEqual((told['faltan'], told['tope']), (math.floor(lost), math.floor(extra)))
        self.assertLessEqual(told['faltan'], told['tope'])

    def conserve(self, fall, before, last, through, due):
        """Con sólo lo que dice el libro: lo que da por contado está en la baja o en el evento. Nada más."""
        book = self.pool.book
        reading = book['cycle']['lectura']
        after = {book['sessions'][key]['vm']: Fraction(at) for key, at in reading['vivas_us'].items()}
        mark = Fraction(reading['cuenta_us'])
        counted = self.model.spent((vm, before[vm], after[vm]) for vm in due)
        others = self.model.spent((vm, max(self.model.vms[vm][1], before.get(vm, last)), min(Fraction(at), mark))
                                  for vm, at in through.items() if vm not in due)
        told = reading.get('tapado', {}).get('faltan', 0)
        if others:
            self.assertLess(counted + others - fall - told, 1)
        else:
            self.assertLessEqual(counted, fall)
            self.assertEqual(told, 0)

    def setUp(self):
        self.stopped = {}

    def test_el_cruce_cuenta_lo_mismo_que_el_modelo(self):
        for number, boat in enumerate(('honesto', 'mínimo', 'cualquiera')):
            for serie in range(self.SERIES):
                with self.subTest(boat=boat, serie=serie):
                    self.setUp()
                    self.start(1000 * number + serie)
                    for _ in range(self.CORTES):
                        self.step(boat)


if __name__ == '__main__':
    unittest.main()
