"""Generador del comprobante: entrada instalada, Boat doble y reloj controlado."""
import copy
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

import test_admission as admission_tests
import test_pool as fixture
import admission as rules
import authority
import cobertura

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)
ALIEN = 'bx_ajena123'
MIDNIGHT = int(datetime(2026, 11, 24, tzinfo=timezone.utc).timestamp())
CYCLE_END = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())


class Cut(BaseException):
    """Corte del proceso en un punto exacto."""


def declaration(data):
    """Sólo lo que Boat no informa, una vez por VM del pool. El resto lo lee el generador."""
    result = {key: copy.deepcopy(data[key])
              for key in ('fuentes', 'saldo_inicial', 'movimientos', 'futuros', 'autorizado', 'externos')}
    result.update(version=2, org=data['org'], vigente_hasta=NOW + 30 * 86400, completa=True, drenado=True,
                  garantias={name: dict(factor=2, cola_s=100, prueba='fin-externo', sin_pendientes=True)
                             for name in (NAME, 'vm-dos')})
    return result


def generation(identifier, created, start):
    return 'boat-' + rules.digest([identifier, created, start])[:24]


def reference(data):
    """El comprobante de referencia con la generación que deriva el generador de los hechos de Boat."""
    for identifier, row in data['sesiones'].items():
        row['generacion'] = generation(identifier, row['creada'], row['inicio'])
    data['garantias'] = {NAME: dict(id=VM, tipo='large', factor=2, cola_s=100),
                         'vm-dos': dict(id='bx_abcdefgh', tipo='large', factor=2, cola_s=100)}
    return data


class Generator(unittest.TestCase):
    def setUp(self):
        ledger = self.ledger = admission_tests.Ledger()
        ledger.setUp()
        self.addCleanup(ledger.doCleanups)
        self.h, self.home, self.root, self.proof = ledger.h, ledger.home, ledger.root, ledger.file
        self.operator_file = self.proof.with_name('operador.json')
        self.status_file = self.h.state / 'cobertura-estado.json'
        reference(ledger.data)
        self.operator = declaration(ledger.data)
        self.raw = 193200
        # Nadie escribe el comprobante salvo el generador.
        self.proof.unlink()

    # -- entorno -------------------------------------------------------------
    def clock(self, at, raw=None, consumed=0, limits=None):
        self.raw = self.raw if raw is None else raw
        limits = copy.deepcopy(self.ledger.data['limites']) if limits is None else limits
        remaining = self.raw - consumed
        fixture.at_remaining(limits, remaining)
        self.h.api.now, self.h.api.limits = at, limits
        (self.home / 'clock').write_text(str(at))
        pool.atomic_json(self.home / 'limits', limits)

    def declare(self):
        pool.atomic_json(self.operator_file, self.operator)

    def generate(self, *args, expected=0):
        proc = self.ledger.start('cobertura', *args)
        output, errors = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, expected, errors)
        if expected == 75:
            self.assertTrue(errors.startswith('boat-pool: puerta:'), errors)
        return json.loads(output) if output else None, errors

    def inaugurate(self, at=NOW, raw=193200):
        self.clock(at, raw)
        self.declare()
        status, _ = self.generate('--inicio')
        self.assertEqual(status['resultado'], 'publicado')
        return status

    def book(self):
        return pool.read_json(self.root / 'book.json')

    def published(self):
        return pool.read_json(self.proof)

    def status(self):
        return pool.read_json(self.status_file)

    def notices(self):
        path = self.home / 'notices'
        return path.read_text().splitlines() if path.exists() else []

    def grant(self, expected=0):
        return self.ledger.cli(*self.ledger.args, expected=expected)

    def rejected(self, fragment, *args):
        before = (self.proof.read_bytes(), self.book())
        status, _ = self.generate(*args, expected=75)
        self.assertEqual(status['resultado'], 'rechazado')
        self.assertIn(fragment, status['motivo'])
        self.assertTrue(status['reintento'])
        self.assertEqual(self.status()['aviso'], status['aviso'])
        self.assertIn(status['aviso'], self.notices())
        self.assertEqual((self.proof.read_bytes(), self.book()), before)
        return status

    # -- comprobante válido, conciliado y con plaza -----------------------------
    def test_inaugura_el_contrato_de_referencia(self):
        status = self.inaugurate()
        # El mismo comprobante que el ejemplo reproducible del contrato v1. De una sesión sin corte previo
        # sólo consta que vive al cortar, y el corte trunca el segundo.
        self.ledger.data['lectura']['vivas'] = {
            rules.digest([key, row['generacion']]): (NOW + 1) * 1000 for key, row in self.ledger.data['sesiones'].items()}
        self.assertEqual(self.published(), self.ledger.data)
        book = self.book()
        self.assertEqual((book['revision'], book['proof'], book['blocked']),
                         (1, rules.digest(self.ledger.data), False))
        self.assertEqual((status['corte'], status['vigente_hasta'], status['revision']), (NOW, NOW + 900, 0))
        self.assertEqual(list(status['proyeccion']['cycles'].values()), [1200])
        self.assertIsNone(status['aviso'])
        self.assertTrue(self.grant()['arriendo'])
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_renueva_antes_de_vencer(self):
        self.inaugurate()
        for elapsed in (200, 500, 800):
            self.clock(NOW + elapsed, consumed=2 * elapsed)
            status, _ = self.generate()
            proof = self.published()
            self.assertEqual((proof['corte'], proof['vigente_hasta']), (NOW + elapsed, NOW + elapsed + 900))
            self.assertEqual(proof['revision'], self.book()['revision'] - 1)
            row, = proof['liquidaciones']
            self.assertEqual((row['through'], row['seconds'], row['closed']), (NOW + elapsed, 2 * elapsed, False))
            self.assertEqual(list(status['proyeccion']['cycles'].values()), [1200])
        # El primer comprobante venció a los 900 s. El renovado sigue dando plaza.
        (self.home / 'clock').write_text(str(NOW + 1050))
        token = self.grant()['arriendo']
        self.clock(NOW + 1100, consumed=2200)
        self.assertEqual(self.generate()[0]['corte'], NOW + 1100)
        self.assertEqual(self.grant()['arriendo'], token)

    def test_sin_inaugurar_y_sin_repetir_inicio(self):
        self.clock(NOW)
        self.declare()
        status, _ = self.generate(expected=75)
        self.assertIn('sin inaugurar', status['motivo'])
        self.assertFalse(self.proof.exists() or (self.root / 'book.json').exists())
        self.inaugurate()
        self.clock(NOW + 200, consumed=400)
        self.rejected('ya inaugurada', '--inicio')

    # -- fuentes ausentes, vencidas o contradictorias ---------------------------
    def test_fuentes_ausentes_vencidas_o_contradictorias(self):
        self.inaugurate()
        self.clock(NOW + 200, consumed=400)
        sandbox = pool.read_json(self.h.api.path)[VM]
        boat = lambda **fields: lambda: self.h.api.sandbox(VM, **fields)
        operator = lambda: self.operator
        session = lambda: self.operator['garantias'][NAME]

        def change(target, key, value):
            def apply():
                target()[key] = value
                self.declare()
            return apply

        cases = [
            ('falta la declaración', lambda: self.operator_file.unlink()),
            ('vencida', change(operator, 'vigente_hasta', NOW + 100)),
            ('otra versión u organización', change(operator, 'org', 'otra')),
            ('movimientos completos', change(operator, 'completa', False)),
            ('fuentes del operador', change(operator, 'fuentes', {})),
            ('no pasa la autoridad', change(operator, 'saldo_inicial', '15')),
            ('no pasa la autoridad', change(operator, 'externos',
                                            {k: v for k, v in self.operator['externos'].items() if k != 'ci'})),
            ('sin garantía declarada', change(operator, 'garantias', {})),
            ('sin garantía de cierre', change(session, 'sin_pendientes', False)),
            ('distinto del declarado', change(session, 'factor', 3)),
            ('fin del ciclo', lambda: self.clock(NOW + 200, consumed=400, limits={})),
            ('no pasa la autoridad', lambda: self.clock(NOW + 200, consumed=-100)),
            ('no pasa la autoridad', lambda: self.clock(
                NOW + 200, consumed=400, limits=dict(self.ledger.data['limites'], creditSecondsPerDollar=0))),
            ('multiplicador de vm-pruebas', boat(billingMultiplier=3)),
            ('no pasa la autoridad', boat(archiveAfter=pool.stamp(NOW + 9100))),
            ('sin archiveAfter', boat(archiveAfter=None)),
        ]
        for fragment, apply in cases:
            with self.subTest(fragment=fragment):
                apply()
                self.rejected(fragment)
                self.operator = declaration(self.ledger.data)
                self.declare()
                self.h.api.sandbox(VM, **sandbox)
                self.clock(NOW + 200, consumed=400)
        status, _ = self.generate()
        self.assertEqual(status['resultado'], 'publicado')
        self.assertIsNone(self.status()['aviso'])

    def test_aviso_una_vez_por_motivo(self):
        self.inaugurate()
        self.operator_file.unlink()
        for elapsed in (200, 300):
            self.clock(NOW + elapsed, consumed=2 * elapsed)
            self.generate(expected=75)
        missing = [line for line in self.notices() if 'falta la declaración' in line]
        self.assertEqual(len(missing), 1)
        self.declare()
        self.generate()
        self.operator_file.unlink()
        self.clock(NOW + 400, consumed=800)
        self.generate(expected=75)
        self.assertEqual(len([line for line in self.notices() if 'falta la declaración' in line]), 2)

    def test_deficit_se_asienta_y_no_abre(self):
        self.ledger.pair(193200)
        self.proof.unlink()
        self.operator = declaration(self.ledger.data)
        self.clock(NOW)
        self.declare()
        status, _ = self.generate('--inicio', expected=75)
        self.assertEqual(status['resultado'], 'deficit')
        self.assertIn('crédito insuficiente', status['motivo'])
        book = self.book()
        self.assertEqual((book['revision'], book['blocked'], book['proof']),
                         (1, True, rules.digest(self.published())))
        self.grant(expected=75)

    # -- sesión ajena, cierres e inventario ------------------------------------
    def test_inventario_con_sesion_ajena(self):
        self.inaugurate(raw=211400)
        self.h.api.now = NOW + 200
        self.h.api.sandbox(ALIEN, name='ajena', type='large', billingMultiplier=2)
        self.clock(NOW + 200, consumed=400)
        self.rejected('VM viva sin garantía declarada: ajena')
        alien = dict(cola_s=100, prueba='fin-ajena', sin_pendientes=True)
        self.operator['garantias'][ALIEN] = alien
        self.declare()
        self.rejected('repo de ajena')
        alien['repo'] = 'otro/repo'
        self.declare()
        status, _ = self.generate()
        self.assertEqual(len(self.book()['sessions']), 2)
        self.assertEqual(self.published()['sesiones'][ALIEN]['repo'], 'otro/repo')
        self.assertEqual(list(status['proyeccion']['cycles'].values()), [1200])
        self.assertTrue(self.grant()['arriendo'])

    def test_repo_declarado_distinto_del_pool(self):
        self.inaugurate()
        self.operator['garantias'][NAME]['repo'] = 'otro/repo'
        self.declare()
        self.clock(NOW + 200, consumed=400)
        self.rejected('repo de vm-pruebas distinto del pool')

    def test_cierre_por_parada_en_boat(self):
        self.inaugurate()
        key = rules.digest([VM, self.ledger.data['sesiones'][VM]['generacion']])
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 100))
        self.clock(NOW + 200, consumed=200)
        status, _ = self.generate()
        row, = self.published()['liquidaciones']
        self.assertEqual((row['session'], row['through'], row['seconds'], row['closed']),
                         (key, NOW + 100, 200, True))
        self.assertEqual(list(status['proyeccion']['cycles'].values()), [19200])
        self.clock(NOW + 300, consumed=200)
        self.generate()
        self.assertEqual(self.published()['liquidaciones'], [row])

    def test_cierre_de_vm_borrada_exige_declaracion(self):
        self.inaugurate()
        key = rules.digest([VM, self.ledger.data['sesiones'][VM]['generacion']])
        vms = pool.read_json(self.h.api.path)
        vms.pop(VM)
        pool.atomic_json(self.h.api.path, vms)
        self.clock(NOW + 200, consumed=200)
        self.rejected('sin cierre')
        self.operator['cierres'] = {key: dict(through=NOW + 9200, prueba='cierre-operador')}
        self.declare()
        self.rejected('fuera de la sesión')
        self.operator['cierres'][key]['through'] = NOW + 100
        self.declare()
        self.generate()
        row, = self.published()['liquidaciones']
        self.assertEqual((row['through'], row['closed'], row['proof']), (NOW + 100, True, 'cierre-operador'))

    # -- concurrencia ---------------------------------------------------------
    def test_dos_generadores_y_conciliacion(self):
        self.inaugurate()
        self.clock(NOW + 200, consumed=400)
        before = (self.status_file.read_bytes(), self.proof.read_bytes())
        first = self.ledger.start('cobertura', barrier='cut')
        fixture.wait_for_marker(self.home / 'ready-cut')
        status, errors = self.generate(expected=75)
        self.assertIsNone(status)
        self.assertIn('otro generador', errors)
        self.ledger.cli('conciliar', expected=75)
        self.assertEqual((self.status_file.read_bytes(), self.proof.read_bytes()), before)
        (self.home / 'go').touch()
        output, errors = first.communicate(timeout=15)
        self.assertEqual(first.returncode, 0, errors)
        self.assertEqual(json.loads(output)['revision'], 1)
        self.assertEqual(self.book()['revision'], 2)

    # -- cortes ----------------------------------------------------------------
    def run_inside(self, expected=0):
        code, output, errors = self.h.run_cli('cobertura')
        self.assertEqual(code, expected, errors)
        return json.loads(output)

    def test_corte_antes_de_publicar(self):
        self.inaugurate()
        before = (self.proof.read_bytes(), self.book())
        self.clock(NOW + 200, consumed=400)
        original = cobertura.atomic_json

        def cut(path, value):
            if path == self.proof:
                raise Cut
            original(path, value)
        with patch.object(cobertura, 'atomic_json', cut), self.assertRaises(Cut):
            self.h.run_cli('cobertura')
        self.assertEqual((self.proof.read_bytes(), self.book()), before)
        # El comprobante anterior sigue vigente hasta su vencimiento.
        (self.home / 'clock').write_text(str(NOW))
        self.clock(NOW, consumed=0)
        self.assertTrue(self.grant()['arriendo'])
        self.clock(NOW + 200, consumed=400)
        self.assertEqual(self.run_inside()['resultado'], 'publicado')

    def test_corte_entre_publicar_y_conciliar(self):
        self.inaugurate()
        self.clock(NOW + 200, consumed=400)
        with patch.object(authority.Authority, 'publish', side_effect=Cut), self.assertRaises(Cut):
            self.h.run_cli('cobertura')
        self.assertEqual(self.published()['corte'], NOW + 200)
        self.assertEqual(self.book()['revision'], 1)
        # Sin asentar no concede: el pedido hace su propia pasada y sólo entonces ocupa plaza.
        self.clock(NOW + 230, consumed=460)
        self.assertTrue(self.grant()['arriendo'])
        self.assertEqual(self.published()['corte'], NOW + 230)
        self.assertEqual(self.book()['proof'], rules.digest(self.published()))
        self.assertFalse(self.book()['blocked'])
        self.clock(NOW + 260, consumed=520)
        self.run_inside()
        self.assertEqual(self.published()['corte'], NOW + 260)
        self.assertTrue(self.grant()['arriendo'])

    def test_corte_tras_conciliar(self):
        self.inaugurate()
        self.clock(NOW + 200, consumed=400)
        with patch.object(cobertura, 'record', side_effect=Cut), self.assertRaises(Cut):
            self.h.run_cli('cobertura')
        self.assertEqual(self.book()['revision'], 2)
        self.assertEqual(self.book()['proof'], rules.digest(self.published()))
        self.clock(NOW + 260, consumed=520)
        self.assertEqual(self.run_inside()['revision'], 2)
        self.assertEqual(self.book()['revision'], 3)

    def test_conciliacion_rechazada_restituye_y_reintenta(self):
        self.inaugurate()
        before = (self.proof.read_bytes(), self.book())
        self.clock(NOW + 200, consumed=400)
        with patch.object(authority.Authority, 'publish', side_effect=rules.Denied('revisión simulada')):
            status = self.run_inside(expected=75)
        self.assertEqual((status['resultado'], status['intentos']), ('rechazado', cobertura.ATTEMPTS))
        self.assertEqual((self.proof.read_bytes(), self.book()), before)
        real, calls = authority.Authority.publish, []

        def once(auth, initial):
            calls.append(initial)
            if len(calls) == 1:
                raise rules.Denied('revisión simulada')
            return real(auth, initial)
        with patch.object(authority.Authority, 'publish', once):
            status = self.run_inside()
        self.assertEqual((status['resultado'], status['intentos'], calls), ('publicado', 2, [False, False]))

    # -- día UTC y ciclo -----------------------------------------------------
    def shift(self, at, service=9000):
        self.h.api.now = at
        self.h.api.sandbox(VM, createdAt=pool.stamp(at), archiveAfter=pool.stamp(at + service))
        self.ledger.data['sesiones'][VM].update(inicio=at, servicio_hasta=at + service, creada=pool.stamp(at))
        reference(self.ledger.data)

    def test_cambio_de_dia_utc(self):
        start = MIDNIGHT - 300
        self.shift(start)
        status = self.inaugurate(at=start)
        self.assertEqual(status['vigente_hasta'], MIDNIGHT)
        self.clock(MIDNIGHT + 30)
        self.grant(expected=75)
        self.clock(MIDNIGHT + 60, consumed=720)
        status, _ = self.generate()
        self.assertEqual((status['corte'], status['vigente_hasta']), (MIDNIGHT + 60, MIDNIGHT + 960))
        self.assertTrue(self.grant()['arriendo'])

    def test_fin_de_ciclo_y_de_mes(self):
        # Una sesión nueva debe caber en el ciclo acreditado.
        start = CYCLE_END - 300
        self.shift(start, service=200)
        status = self.inaugurate(at=start)
        self.assertEqual(status['vigente_hasta'], CYCLE_END)
        self.clock(CYCLE_END + 60, consumed=720)
        self.rejected('ciclo de Boat vence')

    def test_ejemplo_del_operador(self):
        example = json.loads((fixture.ROOT / 'operador.example.json').read_text())
        self.assertEqual(set(example['externos']), rules.PRODUCERS)
        self.assertEqual(set(example['fuentes']), {'facturacion', 'garantia', 'derechos', 'drenaje'})
        for name in cobertura.FIELDS + ('vigente_hasta', 'completa', 'drenado', 'garantias', 'politicas'):
            self.assertIn(name, example)

    def test_vigencia_del_operador_acota(self):
        self.operator['vigente_hasta'] = NOW + 300
        status = self.inaugurate()
        self.assertEqual(status['vigente_hasta'], NOW + 300)


if __name__ == '__main__':
    unittest.main()
