"""VM sin plazo de más de 31 días, horizonte de expansión, fechas con milisegundos, seco antes de instalar y XDG.

Los escenarios P1, P1b, P2 y P3 de la revisión, con la salida exigida, y un
día con la forma completa de los datos reales de Boat: fechas con
milisegundos, runners de CI efímeros de tipo `default` con multiplicador no
entero, una VM sin plazo encendida hace más de 31 días y VMs del pool
archivadas. Valores sintéticos.
"""
from fractions import Fraction
import json
import math
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_admission as admission_tests
import test_datos_reales as real
import test_pool as fixture
import admission as rules
import authority
import budget
import cobertura

pool = fixture.pool
NOW, NAME, VM, DOS = real.NOW, real.NAME, real.VM, real.DOS
IDLE, BIG, GATE, SMALL = real.IDLE, real.BIG, real.GATE, real.SMALL
DAY = 86400
# El tipo `default` de los runners de CI: 4 vCPU, multiplicador no entero.
DEFAULT = 5.833333333333333
CI_TTL = 23400
CI = dict(nombre='ci-plataforma-[0-9]+', tope=2, repo='ejemplo/plataforma', factor=DEFAULT, cola_s=100,
          tipo='default', prueba='garantia-ci', sin_pendientes=True)


def ms(t, millis):
    """Fecha de Boat con milisegundos: `2026-11-23T12:00:00.734Z`."""
    return pool.stamp(t).replace('Z', '.%03dZ' % millis)


def keys_of(book, identifier):
    return sorted((s['start'], k) for k, s in book['sessions'].items() if s['vm'] == identifier)


class Redondeo(unittest.TestCase):
    def test_una_funcion_en_contra_del_gasto(self):
        whole = int(pool.epoch('2030-01-02T03:04:05Z'))
        self.assertEqual(budget.boat_second('2030-01-02T03:04:05.203Z', False), whole)
        self.assertEqual(budget.boat_second('2030-01-02T03:04:05.203Z', True), whole + 1)
        for exact in ('2030-01-02T03:04:05Z', '2030-01-02T03:04:05.000Z', '2030-01-02T03:04:05+00:00'):
            self.assertEqual((budget.boat_second(exact, False), budget.boat_second(exact, True)), (whole, whole))
        # Uno, dos o seis decimales, también con el Python 3.9 de macOS.
        self.assertEqual(budget.boat_second('2030-01-02T03:04:05.2Z', True), whole + 1)
        self.assertEqual(budget.boat_second('2030-01-02T03:04:05.000001Z', True), whole + 1)
        for bad in ('2030-01-02T03:04:05.2034567Z', '2030-01-02T03:04:05-03:00', 1893553445, None):
            with self.subTest(fecha=bad), self.assertRaises(ValueError):
                budget.boat_second(bad, True)


class Motivos(unittest.TestCase):
    def test_session_nombra_vm_regla_y_valor(self):
        with self.assertRaises(rules.Denied) as caught:
            rules.Session(IDLE, 'g', NOW, NOW + 31 * DAY + 1, SMALL)
        self.assertIn(f'sesión de {IDLE}: dura {31 * DAY + 1} s, más que el máximo de {31 * DAY} s', str(caught.exception))
        with self.assertRaises(rules.Denied) as caught:
            rules.Session(IDLE, 'g', NOW, NOW, SMALL)
        self.assertIn(f'sesión de {IDLE}: fin {NOW} no posterior al inicio {NOW}', str(caught.exception))

    def test_regla_sin_motivo_explicito(self):
        with self.assertRaises(rules.Denied) as caught:
            rules.Settlement('x', 'otra', NOW, 1, False, 'p').check(rules.Session(IDLE, 'g', NOW, NOW + 9, 1), NOW)
        message = str(caught.exception)
        self.assertIn('regla check (admission.py:', message)
        self.assertNotIn('evidencia incoherente', message)


class Propiedades(unittest.TestCase):
    def test_p3_multiplicador_nunca_por_debajo_del_racional(self):
        below = [(p, q) for q in range(1, 201) for p in range(1, 10 * q + 1)
                 if math.gcd(p, q) == 1 and rules.multiplier(p / q) < Fraction(p, q)]
        self.assertEqual(below, [])
        self.assertGreaterEqual(rules.multiplier(DEFAULT), Fraction(35, 6))


class SinPlazo(real.Real):
    """P1, P1b y P2: sólo factura la VM sin plazo; la xlarge y el gate ya pararon."""

    def setUp(self):
        super().setUp()
        for identifier in (BIG, GATE % 1):
            self.h.api.sandbox(identifier, state='stopped', stoppedAt=pool.stamp(NOW - 10))

    def cut(self, t):
        self.at(t)
        code, status, err = self.inside('cobertura')
        return code, status, err

    def dry(self):
        proc = self.ledger.start('cobertura', '--seco')
        out, err = proc.communicate(timeout=20)
        return proc.returncode, json.loads(out), err

    def test_p1_sin_plazo_mas_de_31_dias(self):
        created = NOW - 31 * DAY + 7200
        self.h.api.sandbox(IDLE, createdAt=pool.stamp(created))
        self.start()
        for t in (180, 3600, 6000, 6300, 6600):
            code, status, err = self.cut(t)
            self.assertEqual(code, 0, (t, status, err))
        # Ninguna sesión pasa de 31 días, y los tramos se encadenan sin hueco ni solape.
        book = self.book()
        tramos = keys_of(book, IDLE)
        self.assertGreaterEqual(len(tramos), 2)
        for (start, key), (following, _) in zip(tramos, tramos[1:]):
            closed = book['settled'][key]
            self.assertEqual((closed['closed'], closed['through']), (True, following))
        for _, key in tramos:
            session = book['sessions'][key]
            self.assertLessEqual(session['end'] - session['start'], rules.SESSION_MAX)
        live = self.published()['sesiones'][IDLE]
        self.assertEqual(live['inicio'], tramos[-1][0])
        # Un cierre declarado de la sesión viva no publica y el motivo lo dice.
        _, open_key = tramos[-1]
        self.operator.setdefault('cierres', {})[open_key] = dict(through=NOW + 6000, prueba='cierre-declarado')
        self.declare()
        code, status, err = self.cut(6900)
        self.assertEqual(code, 75, err)
        self.assertIn('cierre declarado de la sesión viva', status['motivo'])
        self.assertIn(IDLE, status['motivo'])
        del self.operator['cierres'][open_key]
        self.declare()
        self.assertEqual(self.cut(7200)[0], 0)
        self.at(7500)
        code, out, err = self.dry()
        self.assertEqual((code, out['resultado'], out['instalacion']), (0, 'publicaria', 'conforme'), err)

    def burned(self, t, consumed):
        self.clock(NOW + t, consumed=consumed)
        code, status, _ = self.inside('cobertura')
        return code, status['motivo'] or ''

    def test_partida_a_los_31_dias_se_exige_entera(self):
        """El corte que la parte y el siguiente, sin perder un segundo; también tras un hueco entre cortes."""
        for split in (360, 180 + authority.HORIZON + 2000):
            with self.subTest(parte=split):
                self.setUp()
                self.h.api.sandbox(IDLE, createdAt=pool.stamp(NOW - rules.SESSION_MAX + authority.HORIZON + 1270))
                self.start()
                self.assertEqual(self.burned(180, 90)[0], 0)
                self.assertEqual(len(keys_of(self.book(), IDLE)), 1)
                last = 180
                for t in (split, split + 180):
                    spent = (t - last) // 2
                    for fall in (0, spent - 1):
                        code, reason = self.burned(t, last // 2 + fall)
                        self.assertEqual(code, 75, (t, fall))
                        self.assertIn('cruce de saldo incompatible', reason)
                        self.assertIn(f'faltan {spent - fall} s', reason)
                    self.assertEqual(self.burned(t, t // 2), (0, ''))
                    self.assertEqual(len(keys_of(self.book(), IDLE)), 2)
                    last = t

    def test_partida_con_otra_referencia_se_exige_igual(self):
        """Que la VM sigue lo dicen los dos tramos contiguos, no el texto con que se cierra el primero."""
        self.h.api.sandbox(IDLE, createdAt=pool.stamp(NOW - rules.SESSION_MAX + authority.HORIZON + 1270))
        self.start()
        self.assertEqual(self.burned(180, 90)[0], 0)
        before = self.book()
        for consumed, code in ((90, 75), (179, 75), (180, 0)):
            self.clock(NOW + 360, consumed=consumed)
            data, _, _ = cobertura.build(self.authority_pool()[0], False)
            old, = data['liquidaciones']
            self.assertEqual(old['proof'], rules.partition(IDLE, NOW + 360))
            old['proof'] = 'cierre-verificado'
            pool.atomic_json(self.proof, data)
            got, _, err = self.inside('conciliar')
            self.assertEqual(got, code, err)
            if code:
                self.assertIn(f'faltan {180 - consumed} s', err)
                self.assertEqual(self.book(), before)

    def test_partida_de_una_vista_en_transito_se_exige_igual(self):
        self.h.api.sandbox(IDLE, state='error',
                           createdAt=pool.stamp(NOW - rules.SESSION_MAX + authority.HORIZON + 1270))
        self.start()
        self.assertEqual(self.burned(180, 90)[0], 0)
        self.h.api.sandbox(IDLE, state='idle')
        code, reason = self.burned(360, 179)
        self.assertEqual(code, 75)
        self.assertIn('faltan 1 s', reason)
        self.assertEqual(self.burned(360, 180), (0, ''))
        self.assertEqual(len(keys_of(self.book(), IDLE)), 2)

    def test_medio_segundo_por_corte_no_se_pierde(self):
        """A 0.5 por segundo y con tramos impares, el saldo entero baja 90 o 91."""
        self.start()
        self.assertEqual(self.burned(180, 90)[0], 0)
        for t, consumed in ((361, 180), (542, 271), (723, 361), (904, 452)):
            code, reason = self.burned(t, consumed - 1)
            self.assertEqual(code, 75, t)
            self.assertIn('faltan 1 s', reason)
            self.assertEqual(self.burned(t, consumed), (0, ''))

    def test_parada_y_arranque_no_heredan(self):
        self.start()
        self.assertEqual(self.burned(180, 90)[0], 0)
        self.h.api.sandbox(IDLE, state='archived', stoppedAt=pool.stamp(NOW + 300))
        self.assertEqual(self.burned(360, 150), (0, ''))
        self.h.api.sandbox(IDLE, state='idle', stoppedAt=None)
        # Recién vista viva: hasta este corte no se le exige nada, y desde él sí.
        self.assertEqual(self.burned(540, 150), (0, ''))
        self.assertEqual(len(keys_of(self.book(), IDLE)), 2)
        code, reason = self.burned(720, 150 + 89)
        self.assertEqual(code, 75)
        self.assertIn('faltan 1 s', reason)
        self.assertEqual(self.burned(720, 150 + 90), (0, ''))

    def test_p1b_creada_hace_mas_de_31_dias(self):
        self.h.api.sandbox(IDLE, createdAt=pool.stamp(NOW - 40 * DAY))
        self.clock(NOW, 600000)
        self.declare()
        status, _ = self.generate('--inicio')
        row = self.published()['sesiones'][IDLE]
        self.assertEqual(status['resultado'], 'publicado')
        self.assertEqual(row['inicio'], row['fin'] - rules.SESSION_MAX)
        self.assertEqual(self.cut(180)[0], 0)

    def test_p1b_inicio_declarado(self):
        self.h.api.sandbox(IDLE, createdAt=pool.stamp(NOW - 40 * DAY))
        self.operator['garantias'][IDLE]['inicio'] = NOW - 3600
        self.clock(NOW, 600000)
        self.declare()
        self.generate('--inicio')
        self.assertEqual(self.published()['sesiones'][IDLE]['inicio'], NOW - 3600)

    def test_p2_horizonte_de_expansion(self):
        self.roomy()  # El margen de 0.19 del doble no cubre un arranque de 0.1916.
        self.start()
        self.passed(180)
        self.at(200)
        code, out, err = self.pedir('encender', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        small = self.published()['sesiones'][IDLE]
        items = list(self.book()['expansions'].values())
        self.assertTrue(items)
        horizon = max(e['creada'] + e['ttl'] + e['cola_s'] for e in items)
        self.assertEqual(rules.weighted(max(0, horizon - small['fin']), small['factor']), 0)
        self.assertGreaterEqual(small['fin'], self.published()['vigente_hasta'] + authority.HORIZON)


def start_from(case, command):
    """Un proceso de boat-pool desde `command`, con el doble y el reloj de la prueba."""
    proc = subprocess.Popen([sys.executable, '-IB', '-c', admission_tests.INSTALLED, str(command),
                             str(Path(admission_tests.__file__).parent), ''] + ['cobertura', '--seco'],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def finish():
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)
    case.addCleanup(finish)
    return proc


class FormaReal(real.Real):
    """Un día con la forma completa de los datos reales de Boat."""
    rate = 14

    def setUp(self):
        super().setUp()
        api = self.h.api
        # VMs del pool archivadas, con parada y alta con milisegundos.
        for identifier, name in ((VM, NAME), (DOS, 'vm-dos')):
            api.sandbox(identifier, state='archived', createdAt=ms(NOW - DAY, 734),
                        stoppedAt=ms(NOW - 7200, 203), archiveAfter=None)
        # La xlarge y el gate ya pararon.
        api.sandbox(BIG, state='stopped', stoppedAt=ms(NOW - 60, 410))
        api.sandbox(GATE % 1, state='archived', stoppedAt=ms(NOW - 30, 999))
        # Sin plazo, encendida hace 40 días.
        api.sandbox(IDLE, createdAt=ms(NOW - 40 * DAY, 734))
        self.runner(1, created=NOW - 300, millis=734)
        self.operator['politicas'] = dict(ci=dict(CI))
        bound = self.operator['externos']['ci']
        bound['incluidos'] = 2 * rules.weighted(CI_TTL + 100, DEFAULT)
        self.declare()

    def runner(self, n, *, created, millis, state='running'):
        identifier = 'bx_ci%06d' % n
        row = real.real_sandbox(identifier, 'ci-plataforma-%d' % (154000000 + n), 'small', DEFAULT, state,
                                created=created, ttl=CI_TTL)
        row.update(type='default', vcpu=4, memoryGB=8, createdAt=ms(created, millis),
                   archiveAfter=ms(created + CI_TTL, millis),
                   labels={'ci': 'github', 'ci-job': str(n), 'ci-repo': 'ejemplo/plataforma'})
        self.h.api.sandbox(identifier, **row)
        return identifier

    def test_publica_cortes_seguidos(self):
        proof = self.start()
        rows = proof['sesiones']
        first = 'bx_ci%06d' % 1
        self.assertEqual(sorted(rows), sorted([IDLE, first]))
        # createdAt hacia abajo y archiveAfter hacia arriba.
        self.assertEqual(rows[first]['inicio'], NOW - 300)
        self.assertEqual(rows[first]['servicio_hasta'], NOW - 300 + CI_TTL + 1)
        self.assertEqual(rows[first]['creada'], ms(NOW - 300, 734))
        self.assertEqual(rows[first]['factor'], DEFAULT)
        # La sin plazo de 40 días inaugura sin `inicio` con un tramo de 31 días.
        self.assertEqual(rows[IDLE]['inicio'], rows[IDLE]['fin'] - rules.SESSION_MAX)
        # Corte tras corte: un runner nuevo aparece, el primero para con milisegundos.
        self.passed(180)
        second = self.runner(2, created=NOW + 200, millis=17, state='provisioning')
        self.passed(360)
        self.assertIn(second, self.published()['sesiones'])
        self.assertEqual(self.published()['sesiones'][second]['inicio'], NOW + 200)
        key = rules.digest([first, self.published()['sesiones'][first]['generacion']])
        self.h.api.sandbox(first, state='stopped', stoppedAt=ms(NOW + 400, 203))
        self.passed(540)
        closed, = [r for r in self.published()['liquidaciones'] if r['session'] == key]
        self.assertEqual((closed['closed'], closed['through']), (True, NOW + 401))
        self.passed(720)
        # La sin plazo sigue en tramos de 31 días como mucho.
        book = self.book()
        for _, k in keys_of(book, IDLE):
            self.assertLessEqual(book['sessions'][k]['end'] - book['sessions'][k]['start'], rules.SESSION_MAX)
        self.assertGreaterEqual(len(keys_of(book, IDLE)), 2)
        self.assertFalse(book['blocked'])

    def test_seco_antes_de_instalar(self):
        self.clock(NOW, 600000)
        roots = [self.home / '.local', self.home / '.config']
        before = [real.tree_digest(root) for root in roots]
        proc = start_from(self, fixture.ROOT / 'boat-pool')
        out, err = proc.communicate(timeout=20)
        result = json.loads(out)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual((result['resultado'], result['motivos'], result['instalacion']),
                         ('publicaria', [], 'pendiente'))
        self.assertEqual(result['instalacion_motivo'], 'faltan ' + str(fixture.ROOT.resolve() / 'release.json'))
        self.assertEqual(sorted(result['sesiones']), ['ci-plataforma-154000001', 'siempre-encendida'])
        self.assertEqual(err.splitlines(), ['boat-pool: seco: instalación pendiente: ' + result['instalacion_motivo']])
        self.assertEqual([real.tree_digest(root) for root in roots], before)
        # La pasada real con el paquete instalado publica el mismo corte.
        self.assertEqual(self.start()['corte'], result['corte'])

    def test_seco_instalado_y_divergente(self):
        self.clock(NOW, 600000)
        proc = self.ledger.start('cobertura', '--seco')
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, json.loads(out)['instalacion']), (0, 'conforme'), err)
        (self.root / 'active.json').write_text(json.dumps('otra'))
        proc = self.ledger.start('cobertura', '--seco')
        out, err = proc.communicate(timeout=20)
        result = json.loads(out)
        self.assertEqual((proc.returncode, result['resultado'], result['instalacion']),
                         (75, 'publicaria', 'divergente'), err)
        self.assertIn('active.json es de otra generación', result['instalacion_motivo'])


class Raices(unittest.TestCase):
    def test_la_autoridad_sigue_xdg(self):
        with patch.dict(os.environ, HOME='/casa', XDG_CONFIG_HOME='/otra/config', XDG_STATE_HOME='/otra/estado'):
            auth = authority.Authority(None, {'org': 'demo'})
            self.assertEqual((auth.config_dir, auth.root),
                             (Path('/otra/config/boat-pool').resolve(), Path('/otra/estado/boat-authority').resolve()))
            for path in (auth.file, auth.head, auth.intent, auth.proof, auth.marker):
                self.assertTrue(str(path).startswith(('/otra/', str(Path('/otra').resolve()))), path)
        with patch.dict(os.environ, HOME='/casa'):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            auth = authority.Authority(None, {'org': 'demo'})
            self.assertEqual((auth.config_dir, auth.root), (Path('/casa/.config/boat-pool').resolve(),
                                                            Path('/casa/.local/state/boat-authority').resolve()))


class RaicesAparte(real.Real):
    def test_seco_con_raices_aparte_no_lee_ni_escribe_las_reales(self):
        self.clock(NOW, 600000)
        real_roots = [self.home / '.local', self.home / '.config']
        before = [real.tree_digest(root) for root in real_roots]
        other = self.h.base / 'otras'
        env = dict(XDG_CONFIG_HOME=str(other / 'config'), XDG_STATE_HOME=str(other / 'state'))
        (other / 'config/boat-pool').mkdir(parents=True)
        pool.atomic_json(other / 'config/boat-pool/pool.json', pool.read_json(self.h.config_file))
        with patch.dict(os.environ, env):
            proc = self.ledger.start('cobertura', '--seco')
            out, err = proc.communicate(timeout=20)
        result = json.loads(out)
        self.assertEqual(proc.returncode, 75, err)
        self.assertEqual(result['instalacion'], 'pendiente')
        # Busca la declaración bajo las raíces aparte, no la real.
        self.assertTrue(any(str(other.resolve() / 'config/boat-pool/operador.json') in reason
                            for reason in result['motivos']), result)
        self.assertEqual([real.tree_digest(root) for root in real_roots], before)
        # Y en seco no escribe nada bajo las raíces aparte: sólo el pool.json que puso la prueba.
        self.assertEqual([p for p in other.rglob('*') if p.is_file()], [other / 'config/boat-pool/pool.json'])


def load_tests(loader, tests, pattern):
    """Sólo las pruebas propias de cada clase: las heredadas ya corren en su módulo."""
    suite = unittest.TestSuite()
    for cls in (Redondeo, Motivos, Propiedades, SinPlazo, FormaReal, Raices, RaicesAparte):
        suite.addTests(cls(name) for name in loader.getTestCaseNames(cls) if name in vars(cls))
    return suite


if __name__ == '__main__':
    unittest.main()
