"""Datos con la forma real de Boat: multiplicadores no enteros, estados reales y el modo en seco.

El doble devuelve sandboxes con todos los campos de `boat list --all --json`
y el /limits completo, con valores sintéticos y los mismos tipos: el
multiplicador es entero en large (2) y float en small (0.5) y xlarge
(5.555555555555555), y una VM siempre encendida no trae archiveAfter.
"""
from fractions import Fraction
import hashlib
import json
import math
import unittest
from unittest.mock import patch

import test_escenarios as esc
import test_pool as fixture
import admission as rules
import authority

pool = fixture.pool
NAME, VM, NOW, DOS = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW), esc.DOS
SMALL, LARGE, XLARGE = 0.5, 2, 5.555555555555555
IDLE, BIG = 'bx_peque001', 'bx_grande01'
GATE = 'bx_gate%04d'
CI = dict(nombre='ci-gate-[0-9]+', tope=2, repo='ejemplo/ci', factor=SMALL, cola_s=100, tipo='small',
          prueba='garantia-ci', sin_pendientes=True)


def real_sandbox(identifier, name, kind, factor, state, *, created, after=None, stopped=None, ttl=None):
    """Una fila con los campos de `boat list --all --json` y `cost` de la API, valores sintéticos."""
    vcpu, memory = {'small': (2, 4), 'large': (8, 16), 'xlarge': (16, 64)}[kind]
    row = {
        'access': 'privado', 'archiveAfter': None if after is None else pool.stamp(after),
        'billingMultiplier': factor, 'createdAt': pool.stamp(created), 'createdBy': 'usuario-prueba',
        'createdById': 'usr_prueba', 'dataExpiredAt': None, 'degradedSince': None, 'desktopAvailable': False,
        'desktopUrl': None, 'environment': 'entorno-prueba', 'environmentVersion': 1, 'error': None,
        'health': 'sana', 'healthReason': None, 'holdsCreatorLogins': False, 'hydrated': True,
        'hydratedAt': pool.stamp(created), 'hydration': None, 'id': identifier, 'ip': None, 'labels': {},
        'lastReboot': None, 'lastSnapshotAttemptAt': pool.stamp(created), 'lastSnapshotStatus': 'completa',
        'machineProvider': 'proveedor-prueba', 'memoryGB': memory, 'monitoring': False, 'name': name,
        'network': {'allow': [], 'apiBound': None, 'inbound': 'cerrado', 'mode': 'predeterminado',
                    'source': 'equipo', 'status': 'aplicada', 'updatedAt': None},
        'setupError': None, 'setupStatus': None, 'snapshotAvailable': True,
        'snapshotCompletedAt': pool.stamp(created), 'snapshotVerifiedAt': pool.stamp(created), 'snapshots': True,
        'sshEndpoint': None, 'state': state, 'stoppedAt': None if stopped is None else pool.stamp(stopped),
        'subdomain': name, 'team': {'id': 'equipo-prueba', 'name': 'Equipo de prueba'}, 'ttlSeconds': ttl,
        'type': kind, 'updatedAt': pool.stamp(created), 'url': None, 'vcpu': vcpu, 'visibility': 'equipo',
        'wipePendingUntilRestart': False, 'cost': fixture.monthly_cost(0, 0),
    }
    if stopped is not None:
        row['stop'] = {'endedAt': pool.stamp(stopped), 'error': None, 'forced': False, 'id': 'parada-' + name,
                       'lastAttemptAt': pool.stamp(stopped), 'requestedAt': None, 'status': 'completada'}
    return row


def ceil_weighted(seconds, factor):
    return math.ceil(seconds * rules.multiplier(factor))


class Multiplicador(unittest.TestCase):
    def test_exacto_y_hacia_arriba(self):
        self.assertEqual(rules.multiplier(LARGE), 2)
        self.assertEqual(rules.multiplier(SMALL), Fraction(1, 2))
        self.assertEqual(rules.multiplier(0.1), Fraction(1, 10))
        self.assertEqual(rules.multiplier(XLARGE), Fraction(5555556, 10 ** 6))
        # Nunca por debajo del racional que Boat cobra.
        self.assertGreaterEqual(rules.multiplier(XLARGE), Fraction(50, 9))
        self.assertLess(rules.multiplier(XLARGE) - Fraction(50, 9), Fraction(1, 10 ** 6))
        self.assertTrue(rules.same_factor(XLARGE, 5.555556))
        self.assertFalse(rules.same_factor(XLARGE, 5.56))
        self.assertFalse(rules.same_factor(SMALL, 1))
        for bad in (True, '2', None, float('nan'), float('inf'), 0, 0.0, -1, 86401, 86400.0000001):
            with self.subTest(valor=bad), self.assertRaises(ValueError):
                rules.multiplier(bad)

    def test_segundos_ponderados_hacia_arriba(self):
        self.assertEqual(rules.weighted(9, SMALL), 5)
        self.assertEqual(rules.weighted(8, SMALL), 4)
        self.assertEqual(rules.weighted(9, XLARGE), 51)
        self.assertEqual(rules.weighted(0, XLARGE), 0)
        self.assertEqual(rules.weighted(3600, LARGE), 7200)
        with self.assertRaises(ValueError):
            rules.weighted(-1, LARGE)

    def test_tramos_por_mes_suman_el_total(self):
        cycles = [dict(desde=0, hasta=NOW + 40 * 86400)]
        start = int(pool.epoch('2026-11-30T23:59:57Z'))
        for factor in (SMALL, LARGE, XLARGE):
            session = rules.Session('bx_peque001', 'gen', start, start + 7, factor)
            parts = list(session.split(cycles))
            self.assertEqual([m for m, _, _ in parts], ['2026-11', '2026-12'])
            self.assertEqual(sum(s for _, _, s in parts), session.seconds())
            self.assertEqual(session.seconds(), rules.weighted(7, factor))
            self.assertGreaterEqual(min(s for _, _, s in parts), 0)

    def test_liquidacion_con_float(self):
        session = rules.Session(BIG, 'gen', NOW, NOW + 9000, XLARGE)
        good = rules.Settlement('prefijo-x', session.key, NOW + 1000, ceil_weighted(1000, XLARGE), False, 'p')
        good.check(session, NOW + 2000)
        for seconds in (ceil_weighted(1000, XLARGE) - 1, int(1000 * XLARGE)):
            with self.subTest(segundos=seconds), self.assertRaises(rules.Denied):
                rules.Settlement('prefijo-x', session.key, NOW + 1000, seconds, False, 'p').check(
                    session, NOW + 2000)


class Estados(unittest.TestCase):
    def test_clases_de_estado(self):
        observed = {'idle', 'stopped'}  # los de la lectura real
        known = pool.READY | pool.STOPPED | pool.STARTING | pool.STOPPING | {'error', 'cancelled'}
        self.assertTrue(observed <= known)
        self.assertEqual(pool.READY, set(rules.LIVE))
        self.assertEqual(pool.STOPPED, set(rules.OFF))
        self.assertEqual(pool.STARTING | pool.STOPPING | {'error', 'cancelled'}, set(rules.TRANSIT))
        for state in known:
            self.assertIsNotNone(rules.condition(state), state)
        self.assertEqual(rules.condition('idle'), 'vivo')
        self.assertEqual(rules.condition('stopped'), 'detenido')
        self.assertEqual(rules.condition('provisioning'), 'transicion')
        for unknown in ('hibernating', '', None, 3):
            self.assertIsNone(rules.condition(unknown))
            # Desconocido cuenta como que factura: ninguna reserva se suelta por él.
            self.assertTrue(rules.billing(unknown))


class Real(esc.Escenario):
    """El día de R1 con la forma real de Boat."""
    # Holgado: small + xlarge + dos gates + una large a la vez ≈ 9.06 por segundo.
    rate = 12

    def setUp(self):
        super().setUp()
        api = self.h.api
        # El monedero real es float; el /limits del libro de referencia ya lo trae así.
        assert type(api.limits['wallet']['balanceDollars']) is float
        # VMs del pool large detenidas.
        for identifier, name in ((VM, NAME), (DOS, 'vm-dos')):
            api.sandbox(identifier, **real_sandbox(identifier, name, 'large', LARGE, 'stopped',
                                                   created=NOW - 86400, stopped=NOW - 7200, ttl=9000))
        # Siempre encendida: small `idle`, sin archiveAfter ni ttlSeconds, cubierta por garantía por ID.
        api.sandbox(IDLE, **real_sandbox(IDLE, 'siempre-encendida', 'small', SMALL, 'idle', created=NOW - 3600))
        api.sandbox(BIG, **real_sandbox(BIG, 'grande', 'xlarge', XLARGE, 'running', created=NOW - 1800,
                                        after=NOW + 5000, ttl=6800))
        api.sandbox(GATE % 1, **real_sandbox(GATE % 1, 'ci-gate-1', 'small', SMALL, 'running',
                                             created=NOW - 600, after=NOW + 3000, ttl=3600))
        self.operator['garantias'].update({
            IDLE: dict(repo='otro/siempre', tipo='small', factor=SMALL, cola_s=100, prueba='garantia-siempre',
                       sin_pendientes=True, sin_plazo=True),
            BIG: dict(repo='otro/grande', tipo='xlarge', factor=XLARGE, cola_s=100, prueba='garantia-grande',
                      sin_pendientes=True)})
        self.operator['politicas'] = dict(ci=dict(CI))
        bound = self.operator['externos']['ci']
        bound['incluidos'] = max(bound['incluidos'], 2 * 9100)
        self.declare()

    def start(self):
        self.inaugurate(raw=600000)
        return self.published()

    def release(self, out):
        self.assertEqual(self.cli('soltar', json.loads(out)['arriendo'])[0], 0)

    def stops(self):
        return [line for line in self.calls() if line.startswith('POST') and line.endswith('/stop')] + [
            c for c in self.h.api.calls if c[0] == 'POST' and c[1].endswith('/stop')]

    def test_publica_con_multiplicadores_reales(self):
        proof = self.start()
        rows = proof['sesiones']
        self.assertEqual(sorted(rows), sorted([IDLE, BIG, GATE % 1]))
        self.assertEqual([rows[k]['factor'] for k in (IDLE, BIG, GATE % 1)], [SMALL, XLARGE, SMALL])
        self.assertIs(type(rows[BIG]['factor']), float)
        # La siempre encendida se acredita hasta el fin del corte.
        self.assertTrue(rows[IDLE]['sin_plazo'])
        self.assertEqual(rows[IDLE]['servicio_hasta'], proof['vigente_hasta'])
        # Y se proyecta hasta el horizonte de cualquier expansión de este corte.
        self.assertEqual(rows[IDLE]['fin'], proof['vigente_hasta'] + authority.HORIZON + 100)
        prefix = {row['session']: row for row in proof['liquidaciones']}
        key = rules.digest([BIG, rows[BIG]['generacion']])
        self.assertEqual(prefix[key]['seconds'], ceil_weighted(NOW - rows[BIG]['inicio'], XLARGE))
        gate = rules.digest([GATE % 1, rows[GATE % 1]['generacion']])
        included, = proof['externos']['ci']['incluye']
        self.assertEqual((included['session'], included['segundos']),
                         (gate, ceil_weighted(NOW + 3100 - NOW, SMALL)))
        self.assertEqual(proof['garantias'][NAME]['factor'], LARGE)

    def test_dia_de_r1(self):
        self.roomy()  # El margen de 0.19 del doble no cubre un arranque de 0.1916.
        self.start()
        declared = self.operator_file.read_bytes()
        self.passed(180)
        # 1. pedir enciende una VM del pool detenida: POST con TTL acotado y reserva.
        self.at(200)
        code, out, err = self.pedir('encender', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.assertIn('POST /sandboxes/' + DOS + '/resume', self.calls())
        reservation, = self.book()['expansions'].values()
        self.assertEqual((reservation['vm'], reservation['action'], reservation['state']),
                         (DOS, 'resume', 'respondida'))
        # vigilar no apaga nada mientras el corte esté vigente.
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stops(), [])
        self.passed(360)
        self.assertIn(DOS, self.published()['sesiones'])
        self.release(out)
        # 2. Un gate del CI aparece entre cortes: se cuenta en su política, sin otro corte.
        self.tick(400)
        self.h.api.sandbox(GATE % 2, **real_sandbox(GATE % 2, 'ci-gate-2', 'small', SMALL, 'provisioning',
                                                    created=NOW + 400, after=NOW + 4000, ttl=3600))
        self.at(430)
        code, out, err = self.pedir('ci-entre-cortes', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.release(out)
        self.assertEqual(self.book()['cutoff'], NOW + 360)
        self.assertFalse(self.book()['blocked'])
        self.passed(540)
        self.assertEqual(len(self.published()['externos']['ci']['incluye']), 2)
        # 3. La xlarge para: cierre con stoppedAt y segundos con su multiplicador exacto.
        row = self.published()['sesiones'][BIG]
        self.h.api.sandbox(BIG, state='stopped', stoppedAt=pool.stamp(NOW + 600))
        self.passed(720)
        key = rules.digest([BIG, row['generacion']])
        closed, = [r for r in self.published()['liquidaciones'] if r['session'] == key]
        self.assertEqual((closed['closed'], closed['through']), (True, NOW + 600))
        self.assertEqual(closed['seconds'], ceil_weighted(NOW + 600 - row['inicio'], XLARGE))
        self.assertNotIn(BIG, self.published()['sesiones'])
        # 4. pedir renueva la VM encendida cuando le quedan menos de dos horas.
        self.passed(2000)
        self.at(2100)
        code, out, err = self.pedir('renovar', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.assertIn('PATCH /sandboxes/' + DOS, self.calls())
        self.passed(2200)
        self.tick(2300)
        self.release(out)
        # La siempre encendida sigue acreditada corte tras corte y nadie editó al operador.
        self.passed(2400)
        proof = self.published()
        self.assertEqual(proof['sesiones'][IDLE]['servicio_hasta'], proof['vigente_hasta'])
        self.assertEqual(self.operator_file.read_bytes(), declared)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.vm(IDLE)['state'], 'idle')
        self.assertFalse(self.book()['blocked'])

    def test_siempre_encendida_sin_declararlo_no_publica(self):
        del self.operator['garantias'][IDLE]['sin_plazo']
        self.declare()
        self.clock(NOW, 600000)
        status, _ = self.generate('--inicio', expected=75)
        self.assertIn('siempre-encendida sin archiveAfter', status['motivo'])

    def test_siempre_encendida_que_recibe_plazo_espera_otro_corte(self):
        # Holgura bajo el tope mensual: aquí no se prueba cuánto reserva un arranque.
        for row in self.operator['movimientos']:
            if row['id'] == 'b':
                row['usd'] = '36.80'
        self.start()
        self.passed(180)
        self.h.api.sandbox(IDLE, archiveAfter=pool.stamp(NOW + 3000), ttlSeconds=2800)
        self.at(240)
        args = ('pedir', '--repo', 'ejemplo/dos', '--corrida', 'plazo-nuevo', '--clase', 'contract')
        refresh, sent = pool.Pool.refresh_coverage, []

        def refreshing(control, real=True):
            sent.append(len(self.h.writes()))
            self.at(self.h.api.now - NOW + 1)
            if real:
                refresh(control)
        # Como cualquier VM ajena que cambia entre cortes: sin otro corte no concede, y no bloquea.
        with patch.object(pool.Pool, 'refresh_coverage', lambda control: refreshing(control, False)):
            code, _, err = self.inside(*args)
        self.assertEqual((code, sent, self.h.writes()), (75, [0], []), err)
        self.assertIn('VM ajena cambió desde el corte', err)
        self.assertFalse(self.book()['blocked'])
        # Un corte la acredita con su plazo de Boat, y sólo entonces el arranque sale.
        with patch.object(pool.Pool, 'refresh_coverage', refreshing):
            code, _, err = self.inside(*args)
        self.assertEqual((code, sent), (0, [0, 0, 1]), err)
        self.assertEqual([call[1] for call in self.h.writes()], ['/sandboxes/' + DOS + '/resume'])
        row = self.published()['sesiones'][IDLE]
        self.assertNotIn('sin_plazo', row)
        self.assertEqual(row['servicio_hasta'], NOW + 3000)

    def test_factor_declarado_distinto_de_boat(self):
        for declared in (5.56, 6, 50 / 9 + 1e-5):
            with self.subTest(factor=declared):
                self.operator['garantias'][BIG]['factor'] = declared
                self.declare()
                self.clock(NOW, 600000)
                status, _ = self.generate('--inicio', expected=75)
                self.assertIn('multiplicador de grande sin acreditar o distinto del declarado', status['motivo'])
        # 5.555556 es el mismo multiplicador exacto que Boat informa.
        self.operator['garantias'][BIG]['factor'] = 5.555556
        self.declare()
        self.generate('--inicio')

    def test_politica_con_factor_float_y_tope(self):
        self.operator['politicas']['ci']['factor'] = 2
        self.declare()
        self.clock(NOW, 600000)
        status, _ = self.generate('--inicio', expected=75)
        self.assertIn('multiplicador de ci-gate-1', status['motivo'])
        self.operator['politicas']['ci']['factor'] = SMALL
        self.declare()
        self.generate('--inicio')

    def test_estados_en_transicion_facturan(self):
        self.start()
        # Cada estado en transición factura: el gate entra como sesión viva de su política.
        for i, state in enumerate(sorted(rules.TRANSIT), 1):
            with self.subTest(estado=state):
                self.h.api.sandbox(GATE % 1, state=state)
                self.passed(180 * i)
                self.assertIn(GATE % 1, self.published()['sesiones'])
        t = 180 * (len(rules.TRANSIT) + 1)
        # Sin garantía ni política, una VM en transición bloquea como cualquier viva.
        self.h.api.sandbox(GATE % 3, **real_sandbox(GATE % 3, 'intrusa', 'small', SMALL, 'cancelled',
                                                    created=NOW + t - 60))
        self.at(t)
        self.rejected('VM viva sin garantía declarada: intrusa (bx_gate0003), ni política que la reclame')
        # Detenida: no factura y no se publica.
        self.h.api.sandbox(GATE % 3, state='stopped', stoppedAt=pool.stamp(NOW + t + 30))
        self.passed(t + 60)
        self.assertNotIn(GATE % 3, self.published()['sesiones'])

    def test_estado_desconocido_falla_cerrado(self):
        self.start()
        self.passed(180)
        # Entre cortes: ni bloquea el libro ni apaga; pedir no concede sin un corte que lo explique.
        self.h.api.sandbox(GATE % 1, state='hibernating')
        self.at(240)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stops(), [])
        code, _, err = self.pedir('desconocido', repo='ejemplo/dos')
        self.assertNotEqual(code, 0, err)
        self.assertNotIn('POST /sandboxes/' + DOS + '/resume', self.calls())
        self.assertFalse(self.book()['blocked'])
        # Al cortar: no publica.
        self.at(300)
        self.rejected('estado de Boat desconocido en ci-gate-1 (bx_gate0001): hibernating')
        # Una VM del pool en un estado desconocido: vigilar no la apaga.
        self.h.api.sandbox(GATE % 1, state='running')
        self.h.api.sandbox(DOS, state='hibernating')
        self.at(360)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.stops(), [])


def tree_digest(root):
    """Huella de cada archivo y directorio bajo root: ruta, tipo y contenido."""
    rows = []
    for path in sorted(root.rglob('*')):
        relative = str(path.relative_to(root))
        if path.is_symlink():
            rows.append((relative, 'enlace', str(path.readlink() if hasattr(path, 'readlink') else '')))
        elif path.is_dir():
            rows.append((relative, 'dir', oct(path.stat().st_mode)))
        else:
            data = path.read_bytes()
            rows.append((relative, 'archivo', hashlib.sha256(data).hexdigest(), path.stat().st_mtime_ns))
    return rows


class Seco(Real):
    """`cobertura --seco`: la pasada completa sin escribir nada ni tomar candados."""

    def dry(self, expected):
        roots = [self.home / '.local', self.home / '.config']
        before = [tree_digest(root) for root in roots], self.notices()
        proc = self.ledger.start('cobertura', '--seco')
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, expected, err)
        self.assertEqual(([tree_digest(root) for root in roots], self.notices()), before)
        result = json.loads(out)
        self.assertEqual(err.splitlines(), ['boat-pool: seco: ' + reason for reason in result['motivos']])
        return result

    def test_sin_autoridad_ni_operador(self):
        self.operator_file.unlink()
        self.clock(NOW, 600000)
        result = self.dry(75)
        self.assertEqual(result['resultado'], 'bloqueado')
        self.assertEqual(len(result['motivos']), 1)
        self.assertIn('falta la declaración del operador', result['motivos'][0])
        self.assertIn('sin inaugurar', result['notas'][0])
        self.assertFalse((self.root / 'book.json').exists() or self.proof.exists() or self.status_file.exists())

    def test_operador_incompleto_lista_cada_motivo(self):
        for field in ('autorizado', 'fuentes'):
            del self.operator[field]
        del self.operator['garantias'][BIG]
        self.operator['politicas']['ci']['tope'] = -1
        self.declare()
        self.h.api.sandbox('bx_intrusa1', **real_sandbox('bx_intrusa1', 'intrusa', 'large', LARGE, 'running',
                                                       created=NOW - 60, after=NOW + 900))
        self.clock(NOW, 600000)
        result = self.dry(75)
        for fragment in ('fuentes del operador incompletas', 'falta autorizado en la declaración del operador',
                         'tope de la política de ci inválido',
                         'VM viva sin garantía declarada: grande (bx_grande01), ni política que la reclame',
                         'VM viva sin garantía declarada: intrusa (bx_intrusa1), ni política que la reclame'):
            self.assertTrue(any(fragment in reason for reason in result['motivos']), (fragment, result))

    def test_sin_autoridad_publicaria(self):
        self.clock(NOW, 600000)
        result = self.dry(0)
        self.assertEqual((result['resultado'], result['motivos']), ('publicaria', []))
        self.assertEqual(result['sesiones'], ['ci-gate-1', 'grande', 'siempre-encendida'])
        self.assertFalse((self.root / 'book.json').exists() or self.proof.exists())
        # La publicación real da lo mismo que anunció el seco.
        self.assertEqual(self.start()['corte'], result['corte'])

    def test_inaugurada_con_candados_ajenos_tomados(self):
        self.start()
        self.passed(180)
        self.at(240)
        with pool.lock(self.root / 'org.lock'), pool.lock(self.h.state / 'cobertura.lock'):
            result = self.dry(0)
        self.assertEqual((result['resultado'], result['corte']), ('publicaria', NOW + 240))
        self.assertEqual(self.published()['corte'], NOW + 180)

    def test_corte_repetido_y_deficit(self):
        self.start()
        self.passed(180)
        # Mismo segundo que el corte asentado.
        result = self.dry(75)
        self.assertIn('corte no posterior al asentado', result['motivos'])
        # Sin horas para lo que ya está encendido: no publicaría, y tampoco escribe.
        self.clock(NOW + 300, raw=600000, consumed=600000 - 1000)
        result = self.dry(75)
        self.assertTrue(any(reason.startswith('déficit') or 'no pasa la autoridad' in reason
                            for reason in result['motivos']), result)


def load_tests(loader, tests, pattern):
    """Sólo las pruebas propias de cada clase: las heredadas ya corren en su módulo."""
    suite = unittest.TestSuite()
    for cls in (Multiplicador, Estados, Real, Seco):
        suite.addTests(cls(name) for name in loader.getTestCaseNames(cls) if name in vars(cls))
    return suite


if __name__ == '__main__':
    unittest.main()
