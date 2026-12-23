"""Contrato económico a través de la CLI, sin proveedor ni llavero."""
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_pool as fixture
import admission as rules
import authority

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)


class Admission(unittest.TestCase):
    def setUp(self):
        self.h = fixture.PoolFixture()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)

    def test_cuenta_cubre_el_intervalo_con_ambos_redondeos(self):
        for factor, rate, cola, retraso, resto, pendiente in itertools.product(
                (2, 0.5, 1.25), (100000, 73001), (0, 100, 600), (0, 3), (0, 1, 480), (False, True)):
            item = dict(action='resume', creada=80, ttl=9000, cola_s=cola, conteo_s=480, hasta=9131, starts=1,
                        state='pendiente' if pendiente else 'respondida', factor=factor, rate=rate)
            row = dict(inicio=80 + retraso, fin=9560 + cola - resto)
            a = authority.account(item, row)
            projected = rules.weighted(row['fin'] - row['inicio'], factor)
            self.assertEqual(a.limit, 9560)
            self.assertEqual(a.starts, int(pendiente))
            self.assertGreaterEqual(a.seconds + projected, rules.weighted(9480 + cola, factor))
            self.assertGreaterEqual(a.micro + (projected * rules.MICRO + rate - 1) // rate, a.total_micro)
            span = 9480 + cola if pendiente else retraso + resto
            self.assertEqual(a.seconds, rules.weighted(span, factor))
            self.assertEqual(a.micro, (a.seconds * rules.MICRO + rate - 1) // rate)
            if (factor, rate, span) == (0.5, 100000, 1):
                self.assertEqual((a.seconds, a.micro), (1, 10))

    def test_la_cobertura_comun_no_une_tramos_separados(self):
        row = dict(inicio=100, fin=200)
        for creada, hasta, fin in ((80, 250, 250), (50, 90, 200), (201, 300, 200)):
            item = dict(vm='a', action='renew', state='respondida', creada=creada, ttl=10, hasta=hasta, cola_s=0,
                        starts=0, factor=2, rate=100000)
            self.assertEqual(authority.Accounts({}).add(item, row), dict(inicio=100, fin=fin))

    def test_ready_sin_evidencia(self):
        self.h.enable_probe()
        self.h.assert_unavailable('puerta', *self.h.args())
        self.h.assert_unavailable('puerta', *self.h.args('setup', 'preparar', '--vm', NAME))
        self.assertEqual(self.h.probe_calls, [])
        self.assertEqual(self.h.writes(), [])

    def test_no_post_tardio(self):
        self.h.api.sandbox(VM, state='archived')
        self.h.assert_unavailable('puerta', 'encender', '--todas')
        self.assertEqual(self.h.writes(), [])

    def test_no_patch_relativo_ni_con_null(self):
        self.h.config['vms'][0]['inactividad_min'] = None
        self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + 100))
        self.assertEqual(self.h.run_cli('vigilar')[0], 0)
        self.assertFalse([x for x in self.h.writes() if x[0] == 'PATCH'])

    def test_reducir_sin_evidencia(self):
        self.assertEqual(self.h.run_cli('soltar', '0' * 32)[0], 0)
        self.assertEqual(self.h.run_cli('apagar', NAME)[0], 0)
        self.assertEqual([x[1].split('/')[-1] for x in self.h.writes()], ['stop'])

    def test_union_con_hueco_y_generacion(self):
        from admission import Session
        a = Session(VM, 'one', 0, 9000, 2)
        b = a.extend(10200, 2)
        self.assertEqual((b.seconds(), b.seconds() - a.seconds()), (20400, 2400))
        self.assertEqual(Session(VM, 'one', 0, 1300, 2).seconds()
                         + Session(VM, 'two', 1500, 10200, 2).seconds(), 20000)


def movement(key, kind, dollars, status='pagado', when=NOW):
    return dict(id=key, tipo=kind, estado=status, usd=dollars, monedero=0, fecha=pool.stamp(when))


def proof(config, generation):
    begin, end = '2026-11-01T00:00:00Z', '2026-12-01T00:00:00Z'
    plan = dict(movement('plan', 'plan', 100), desde=begin, hasta=end)
    # La forma real de /limits: sin inicio de ciclo, horas en float y paquetes
    # prepagados con saldo; el inicio sale del plan pagado declarado.
    limits = fixture.boat_limits(quota=10500000, remaining=193200, end=end, rate=100000, plan=100,
                                 last24h=1000, wallet=14.5, day=101, packs=1000000)
    data = dict(version=2, instalacion=generation, config=rules.digest(config), revision=0,
                corte=NOW, vigente_hasta=NOW + 900, org=config['org'], moneda='USD', completa=True,
                fuentes=dict(facturacion='a', garantia='b', derechos='c', drenaje='d'),
                drenado=True, politica=rules.POLICY.copy(), limites=limits, saldo_inicial='14.5',
                movimientos=[plan, movement('a', 'paquete', 10), movement('b', 'otro', '136.80'),
                             movement('c', 'otro', 3, 'pendiente')], futuros=[],
                externos={k: dict(desde=NOW, hasta=int(pool.epoch(end)), prueba='hard-' + k,
                                  factura=0, incluidos=0, debito=0, arranques=0)
                          for k in rules.PRODUCERS}, autorizado=0, sesiones={}, liquidaciones=[],
                garantias={})
    data['externos']['otros'].update(factura=10000, incluidos=1000)
    for vm, key in zip(config['vms'], [VM, 'bx_abcdefgh']):
        data['sesiones'][key] = dict(generacion='g1', nombre=vm['nombre'], repo=vm['repo'],
                                    creada=pool.stamp(NOW), tipo='large', inicio=NOW, fin=NOW + 9100,
                                    servicio_hasta=NOW + 9000, cola_s=100, factor=2,
                                    fuente='incluidos', sin_pendientes=True, prueba='fin-externo')
    return data


# El proceso sustituye transporte y reloj. Ejecuta la entrada instalada.
INSTALLED = """
import json, os, runpy, sys, time
from pathlib import Path
command, tests, barrier, *args = sys.argv[1:]
home = Path.home()
time.time = lambda: int((home / 'clock').read_text())
sys.path[:0] = [str(Path(command).resolve().parent), tests]
import pool, boat_api, authority, budget, test_pool
assert all(Path(m.__file__).parent == Path(command).resolve().parent
           for m in (pool, boat_api, authority, budget))
double = test_pool.Double(home / '.local/state/boat-pool')
double.limits = json.loads((home / 'limits').read_text())
double.stop_fails = (home / 'lost-stop').exists()
if barrier.startswith('start-'):
    (home / ('ready-' + barrier)).touch()
    test_pool.wait_for_marker(home / 'go')
    barrier = ''
def probe(argv, timeout):
    name = argv[argv.index('--vm') + 1]
    with (home / 'probes').open('a') as stream:
        print(name, file=stream)
    return test_pool.sick_reply('docker-sin-respuesta') if name == test_pool.NAME else test_pool.HEALTHY
main = pool.main
def notify(message):
    with (home / 'notices').open('a') as stream:
        print(message, file=stream)
real_sleep = time.sleep
def sleep(seconds):
    # Una espera larga (la pasada anclada a medianoche) avanza el reloj simulado.
    if seconds >= 30:
        step = int(seconds + 0.999)
        (home / 'clock').write_text(str(int((home / 'clock').read_text()) + step))
        rate = home / 'consumo'
        if rate.exists():
            # Las VM vivas consumen mientras el proceso espera.
            limits = json.loads((home / 'limits').read_text())
            remaining = limits['subscriptionRemainingSeconds'] - int(rate.read_text()) * step
            limits = test_pool.at_remaining(limits, remaining)
            (home / 'limits').write_text(json.dumps(limits))
            double.limits = limits
    else:
        real_sleep(seconds)
pool.main = lambda: main(probe_runner=probe, notify=notify, sleep=sleep)
resumed = set()
def request(self, method, path, body=None):
    if path == '/limits' and barrier:
        (home / ('ready-' + barrier)).touch()
        test_pool.wait_for_marker(home / 'go')
        double.limits = json.loads((home / 'limits').read_text())
    with (home / ('calls-' + barrier)).open('a') as f:
        print(method, path, file=f)
    double.now = int((home / 'clock').read_text())
    if method == 'GET' and resumed:
        # Lo que este proceso reanudó termina de arrancar en la siguiente lectura.
        vms = json.loads(double.path.read_text())
        for identifier in resumed:
            if vms[identifier]['state'] == 'provisioning':
                vms[identifier]['state'] = 'ready'
        double.path.write_text(json.dumps(vms))
        resumed.clear()
    result = double.transport(method, path, {'Authorization':'Bearer ' + test_pool.MOCK_KEY,
                                            'X-Boat-Org':'org-prueba'}, body, 10)
    if method == 'POST' and path.endswith('/resume'):
        resumed.add(path.split('/')[2])
    return result
boat_api.Boat._request = request
sys.argv = [command, *args]
runpy.run_path(command, run_name='__main__')
"""


class Ledger(unittest.TestCase):
    def setUp(self):
        h = self.h = fixture.PoolFixture()
        h.setUp()
        self.addCleanup(h.doCleanups)
        self.home = h.home
        h.state = h.home / '.local/state/boat-pool'
        h.state.mkdir(parents=True)
        h.config_file = h.home / '.config/boat-pool/pool.json'
        h.config_file.parent.mkdir(parents=True)
        h.api = fixture.Double(h.state)
        h.config['vms'] = []
        h.add_vm(places=2)
        h.add_vm('vm-dos', 'bx_abcdefgh', overrides={'repo': 'ejemplo/dos'})
        h.save()
        self.args = h.args()
        self.root = h.state.parent / 'boat-authority'
        self.command = self.home / '.local/bin/boat-pool'
        self.file = h.config_file.with_name('cobertura.json')
        self.stubs = h.base / 'stubs'
        self.stubs.mkdir()
        for name in ('launchctl', 'plutil'):
            stub = self.stubs / name
            stub.write_text('#!/bin/sh\n[ "$1" != print ]\n')
            stub.chmod(0o700)
        os.environ.update(XDG_CONFIG_HOME=str(h.home / '.config'), XDG_STATE_HOME=str(h.state.parent),
                          PATH=str(self.stubs) + ':' + os.environ['PATH'])
        self.install()
        self.data = proof(h.config, pool.read_json(self.root / 'active.json'))
        for identifier in self.data['sesiones']:
            h.api.sandbox(identifier, type='large', billingMultiplier=2)
        self.second = self.data['sesiones'].pop('bx_abcdefgh')
        h.api.sandbox('bx_abcdefgh', state='archived')
        self.save()
        location = patch.object(authority, '__file__', str(self.command.resolve().parent / 'authority.py'))
        location.start()
        self.addCleanup(location.stop)

    def install(self):
        subprocess.run([str(fixture.ROOT / 'install.sh')], check=True, timeout=10)

    def save(self):
        cutoff = self.data['corte'] * 1000
        self.data['lectura'] = dict(desde_ms=cutoff, hasta_ms=cutoff, vivas={
            rules.digest([key, row.get('generacion')]): cutoff for key, row in self.data.get('sesiones', {}).items()})
        self.h.api.now = self.data['corte']
        self.h.api.limits = self.data['limites']
        (self.home / 'clock').write_text(str(self.h.api.now))
        pool.atomic_json(self.home / 'limits', self.h.api.limits)
        pool.atomic_json(self.file, self.data)

    def book(self):
        return pool.read_json(self.root / 'book.json')

    def start(self, *args, barrier=''):
        proc = subprocess.Popen([sys.executable, '-IB', '-c', INSTALLED, str(self.command),
                                 str(Path(__file__).parent), barrier, *args],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def finish():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)
        self.addCleanup(finish)
        return proc

    def cli(self, *args, expected=0, cause='puerta'):
        proc = self.start(*args)
        output, errors = proc.communicate(timeout=12)
        self.assertEqual(proc.returncode, expected, errors)
        if expected == 75:
            self.assertTrue(errors.startswith('boat-pool: ' + cause + ':'), errors)
        return json.loads(output) if output else None

    def activate(self):
        self.cli('conciliar', '--inicio')

    def pair(self, raw):
        self.h.api.sandbox('bx_abcdefgh', state='ready')
        self.data['sesiones']['bx_abcdefgh'] = self.second
        self.data['limites'] = fixture.at_remaining(self.data['limites'], raw)
        self.save()

    def test_union_desde_el_corte(self):
        self.pair(193200)
        self.cli('conciliar', '--inicio', expected=75)
        self.cli(*self.args, expected=75)
        self.check_deficit(1)
        # El primer corte ya cuenta. No se puede sustituir por otro saldo
        # sobre la revisión cero ni aumentar el crédito del mismo ciclo.
        self.pair(211400)
        self.cli('conciliar', '--inicio', expected=75)
        self.cli('conciliar', expected=75)
        self.assertEqual(self.book()['revision'], 1)
        self.pair(193200)
        self.cli('conciliar', '--inicio', expected=75)
        self.cli('apagar', NAME)
        self.check_deficit(2)
        effect, = self.book()['effects'].values()
        self.assertEqual((effect['action'], effect['state']), ('stop', 'incierto'))
        self.h.api.sandbox(VM, state='ready', stoppedAt=None)
        (self.home / 'clock').write_text(str(NOW+91))
        self.cli('apagar', NAME, expected=75)
        self.cli(*self.args, expected=75)
        self.check_deficit(2)
        self.assertFalse(self.book()['operations'])
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW+100))
        self.advance(100, raw=211400)
        self.data['sesiones'].pop(VM)
        for row in self.data['liquidaciones']:
            row['closed'] = row['session'] == effect['session']
        self.save()
        self.cli('conciliar', expected=75)
        self.assertEqual(self.book()['revision'], 2)
        self.data['limites'] = fixture.at_remaining(self.data['limites'], 192800)
        self.save()
        self.cli('conciliar')
        self.assertEqual(self.book()['revision'], 3)
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1000])
        self.assertEqual(next(iter(self.book()['effects'].values()))['state'], 'cerrado')
        self.cli('pedir', '--repo', 'ejemplo/dos', '--corrida', 'otra', '--clase', 'contract')
        self.assertEqual((self.home / 'calls-').read_text().count('POST '), 1)

    def check_deficit(self, revision):
        self.assertTrue((self.root / 'book.json').is_file())
        book = self.book()
        self.assertEqual(book['revision'], revision)
        self.assertTrue(book['blocked'])
        self.assertIsNone(book['projection'])
        self.assertEqual(book['proof'], rules.digest(self.data))
        self.assertEqual(len(book['sessions']), 2)
        self.assertEqual(book['inventory'].keys(), book['sessions'].keys())
        self.assertEqual(len(book['charges']), 4)
        self.assertEqual(pool.read_json(self.root / 'head.json'), [revision, rules.digest(book)])

    def test_arranques_al_limite(self):
        self.data['limites']['starts']['day']['remaining'] = 100
        self.pair(211400)
        self.activate()
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        self.assertEqual(len(self.book()['sessions']), 2)
        self.assertEqual(self.book()['projection']['starts'], 0)
        self.advance(raw=211400)
        self.cli('conciliar')
        self.assertEqual(self.book()['projection']['starts'], 0)
        self.cli(*self.args)

    def test_deficit_arranques_concurrente(self):
        self.pair(211400)
        self.activate()
        self.advance(raw=211400)
        self.data['limites']['starts']['day']['remaining'] = 99
        self.save()
        self.cli('conciliar', expected=75)
        self.check_deficit(2)
        self.assertEqual(sum(row['seconds'] for row in self.book()['settled'].values()), 800)
        results = self.race(self.args, ('apagar', NAME), ('apagar', NAME))
        self.assertEqual([rc for rc, _, _ in results], [75, 0, 0], results)
        self.assertFalse(self.book()['operations'])
        self.assertEqual((self.home / 'calls-').read_text().count('POST '), 1)
        self.check_deficit(3)

    def test_deficit_arranques_externos_con_arriendo(self):
        self.pair(211400)
        self.activate()
        token = self.cli(*self.args)['arriendo']
        (self.h.state / 'vms' / NAME / 'arriendos' / (token + '.json')).rename(self.home / 'offline')
        self.advance(raw=211400)
        self.data['externos']['ci']['arranques'] = 2
        self.save()
        self.cli('conciliar', expected=75)
        self.check_deficit(4)
        self.cli('apagar', NAME, expected=75, cause='sin_lugar')
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')
        self.cli('soltar', token)
        self.cli('apagar', NAME)
        self.assertEqual((self.home / 'calls-').read_text().count('POST '), 1)

    def test_deficit_libro_perdido(self):
        self.pair(193200)
        self.cli('conciliar', '--inicio', expected=75)
        self.check_deficit(1)
        (self.root / 'book.json').rename(self.home / 'offline')
        self.cli('conciliar', '--inicio', expected=75)
        self.cli('apagar', NAME, expected=75)
        self.assertFalse((self.root / 'book.json').exists())
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_deficit_inicial_sin_prueba(self):
        self.pair(193200)
        self.data['externos']['otros']['incluye'] = []
        for field, key, bad in (
                (self.data, 'liquidaciones', {}), (self.data['externos']['otros'], 'incluye', ''),
                (self.data, 'drenado', False), (self.data, 'fuentes', {}),
                (self.data, 'externos', {}), (self.data, 'sesiones', {}),
                (self.data['sesiones'][VM], 'sin_pendientes', False)):
            with self.subTest(key=key):
                original, field[key] = field[key], bad
                self.save()
                self.cli('conciliar', '--inicio', expected=75)
                self.cli('apagar', NAME, expected=75)
                self.assertFalse((self.root / 'book.json').exists())
                self.assertFalse(self.file.with_name('activated.json').exists())
                field[key] = original
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_deficit_no_valida_datos_incompatibles(self):
        self.pair(211400)
        self.activate()
        before = self.book()
        self.advance(raw=211400)
        self.data['limites']['starts']['day']['remaining'] = 99
        for field, key, bad in (
                (self.data, 'drenado', False), (self.data, 'config', 'otra'),
                (self.data, 'instalacion', 'otra'), (self.data, 'revision', 0),
                (self.data, 'vigente_hasta', NOW+200), (self.data, 'autorizado', -1),
                (self.data['limites']['starts']['day'], 'remaining', -1),
                (self.data['limites']['starts']['day'], 'remaining', '99'),
                (self.data['externos']['otros'], 'debito', 10001),
                (self.data['sesiones'][VM], 'generacion', 'otra'),
                (self.data['sesiones'][VM], 'factor', 1),
                (self.data['liquidaciones'][0], 'seconds', 399)):
            with self.subTest(key=key, bad=bad):
                original, field[key] = field[key], bad
                self.save()
                self.cli('conciliar', expected=75)
                self.cli('apagar', NAME, expected=75)
                self.assertEqual(self.book(), before)
                field[key] = original
        self.save()
        proc = self.start('conciliar', barrier='cut')
        fixture.wait_for_marker(self.home / 'ready-cut')
        self.data['externos']['otros']['incluidos'] += 1
        self.save()
        (self.home / 'go').touch()
        _, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 75, err)
        self.assertIn('cambió el corte', err)
        self.assertEqual(self.book(), before)
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_suma_inicial_de_prefijos(self):
        self.pair(211400)
        self.data.update(corte=NOW+200, vigente_hasta=NOW+1100)
        self.data['liquidaciones'] = [
            dict(id=vm, session=rules.digest([vm, 'g1']), through=NOW+200,
                 seconds=400, closed=False, proof='uso') for vm in self.data['sesiones']]
        used = sum(2 for _ in range(200) for _ in range(2))
        for reported in (used-1, used):
            raw = 10500000 - reported
            self.data['externos']['otros']['incluidos'] = 10500000 - 172800 - 36400
            self.pair(raw)
            if reported < used:
                self.cli('conciliar', '--inicio', expected=75)
                self.assertFalse((self.root / 'book.json').exists())
            else:
                self.activate()
                self.assertEqual(list(self.book()['projection']['cycles'].values()), [0])
                self.cli(*self.args)

    def test_archivada_con_lote(self):
        self.check_archived(False)

    def test_archivada_sin_inactividad(self):
        self.check_archived(True)

    def check_archived(self, idle_null):
        if idle_null:
            self.h.config['vms'][1]['inactividad_min'] = None
            self.h.save()
            self.data['config'] = rules.digest(self.h.config)
            self.save()
        self.activate()
        if not idle_null:
            self.cli('reservar', '--lote', 'b', '--repo', 'ejemplo/dos', '--clases', 'contract', '--ttl', '1800')
        for _ in range(2):
            self.assertEqual(self.h.run_cli('vigilar')[0], 0)
            self.assertFalse(self.book()['blocked'])
            self.assertEqual(self.h.get_grant()['vm'], NAME)
        self.assertFalse(self.h.wake_jobs or self.h.writes())
        self.h.api.sandbox(VM, state='archived')
        self.advance()
        self.data['sesiones'].pop(VM)
        self.save()
        self.cli('conciliar', expected=75)
        self.assertEqual(len(self.book()['sessions']), 1)

    def two_candidates(self):
        self.h.config['vms'].pop()
        self.h.add_vm('vm-dos', 'bx_abcdefgh')
        self.h.enable_probe()
        self.h.save()
        self.second['repo'] = fixture.REPO
        self.data['config'] = rules.digest(self.h.config)
        self.pair(211400)
        self.activate()

    def test_sonda_instalada_segunda_candidata(self):
        self.two_candidates()
        grant = self.cli(*self.args)
        self.assertEqual(grant['vm'], 'vm-dos')
        self.assertEqual(self.cli(*self.args), grant)
        self.cli(*self.h.args(kind='e2e'), expected=75)
        self.assertEqual((self.home / 'probes').read_text().splitlines(), [NAME, 'vm-dos'])
        self.assertEqual(len(self.book()['operations']), 1)
        self.assertEqual(len(self.book()['effects']), 2)
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])

    def test_sonda_corte_antes_de_conceder(self):
        self.two_candidates()
        self.h.probe_replies[NAME] = fixture.sick_reply('docker-sin-respuesta')
        with patch.object(authority.Authority, 'grant', side_effect=OSError):
            self.assertEqual(self.h.run_cli(*self.args)[0], 75)
        self.assertEqual(self.h.probed_vms(), [NAME, 'vm-dos'])
        self.cli(*self.h.args(kind='e2e'), expected=75)
        self.assertFalse(self.book()['operations'])
        self.assertEqual(self.cli(*self.args)['vm'], 'vm-dos')
        self.assertEqual(len(self.book()['operations']), 1)

    def test_sonda_sin_veredicto_no_ata_la_corrida_a_la_vm(self):
        self.two_candidates()
        with patch.object(pool.Pool, 'check_health', side_effect=OSError):
            self.assertEqual(self.h.run_cli(*self.args)[0], 75)
        # Otra solicitud descarta la primera. La que se cortó antes del veredicto no
        # obtuvo nada en ella: conserva su cuerpo y puede concederse en la segunda.
        self.h.sicken()
        self.cli(*self.h.args(kind='e2e'), expected=75)
        self.assertEqual(self.cli(*self.args)['vm'], 'vm-dos')
        self.assertEqual(len(self.book()['operations']), 1)

    def race(self, *commands):
        procs = [self.start(*args, barrier='start-' + str(i)) for i, args in enumerate(commands)]
        for i in range(len(procs)):
            fixture.wait_for_marker(self.home / ('ready-start-' + str(i)))
        (self.home / 'go').touch()
        results = [proc.communicate(timeout=15) for proc in procs]
        return [(proc.returncode, out, err) for proc, (out, err) in zip(procs, results)]

    def test_sonda_dos_procesos_una_plaza(self):
        self.two_candidates()
        results = self.race(self.h.args('a'), self.h.args('b'))
        self.assertEqual(sorted(rc for rc, _, _ in results), [0, 75], results)
        op, = self.book()['operations'].values()
        self.assertEqual(op['vm'], 'vm-dos')
        self.assertEqual(self.cli(*self.h.args(op['lease']['corrida']))['arriendo'], op['lease']['arriendo'])

    def test_parada_nueva_instalacion(self):
        self.activate()
        self.install()
        self.cli(*self.args, expected=75)
        self.cli('apagar', NAME)
        self.assertEqual((self.home / 'calls-').read_text().count('POST '), 1)
        self.assertEqual(len(self.book()['sessions']), 1)

    def test_parada_nueva_instalacion_con_ocupacion(self):
        self.activate()
        token = self.cli(*self.args)['arriendo']
        (self.h.state / 'vms' / NAME / 'arriendos' / (token + '.json')).rename(self.home / 'offline')
        self.install()
        self.cli('apagar', NAME, expected=75, cause='sin_lugar')
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_parada_compite_con_concesion(self):
        self.activate()
        results = self.race(self.args, ('apagar', NAME))
        self.assertEqual(sorted(rc for rc, _, _ in results), [0, 75], results)
        posts = (self.home / 'calls-').read_text().count('POST ')
        self.assertEqual(posts + len(self.book()['operations']), 1)

    def test_parada_generacion_discordante(self):
        self.activate()
        self.data['sesiones'][VM]['generacion'] = 'g2'
        self.save()
        self.cli('apagar', NAME, expected=75)
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_parada_deficit_e_incertidumbre(self):
        self.activate()
        self.advance()
        self.second['inicio'] = NOW + 200
        self.pair(192800)
        self.cli('conciliar', expected=75)
        self.cli(*self.args, expected=75)
        (self.home / 'lost-stop').touch()
        self.h.api.stop_fails = True
        self.assertEqual(self.h.run_cli('apagar', 'vm-dos')[0], 75)
        (self.home / 'clock').write_text(str(NOW+291))
        self.cli('apagar', 'vm-dos', expected=75)
        self.assertEqual(len(self.h.writes()), 1)
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')
        self.assertEqual(len(self.book()['sessions']), 2)
        self.assertTrue(self.book()['blocked'])
        self.h.api.sandbox('bx_abcdefgh', state='archived', stoppedAt=pool.stamp(NOW+300))
        self.advance(300)
        self.data['sesiones'].pop('bx_abcdefgh')
        fixture.at_remaining(self.data['limites'], 192400)
        for row in self.data['liquidaciones']:
            row['id'] += '-final'
            if row['session'] == rules.digest(['bx_abcdefgh', 'g1']):
                row.update(seconds=200, closed=True)
        self.save()
        self.cli('conciliar')
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1000])
        self.assertEqual(next(iter(self.book()['effects'].values()))['state'], 'cerrado')

    def test_capacidad_tras_soltar(self):
        self.activate()
        args = self.h.args('solicitud', 'contract', '--prioridad', 'tren', '--ttl', '900')
        token = self.cli(*args, '--esperar', '180')['arriendo']
        self.cli('soltar', token)
        for _ in range(2):
            self.cli(*args, '--esperar', '80', expected=75, cause='sin_lugar')
        self.cli(*self.h.args('solicitud', 'e2e'), expected=75)
        self.cli('latido', token, expected=69)
        self.assertEqual([op['state'] for op in self.book()['operations'].values()], ['released'])
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_marca_provisional_renovada(self):
        marker = self.file.with_name('activated.json')
        original = authority.atomic_json
        def interrupt(path, value):
            if path == marker and 'initializing' not in value:
                raise OSError
            original(path, value)
        with patch.object(authority, 'atomic_json', interrupt):
            for _ in range(2):
                self.assertEqual(self.h.run_cli('conciliar', '--inicio')[0], 75)
        first = self.book()
        self.assertEqual(first['revision'], 1)
        (self.home / 'clock').write_text(str(NOW+901))
        self.cli('conciliar', '--inicio', expected=75)
        self.advance(901)
        self.cli(*self.args, expected=75)
        for invalid in (dict(org='otra', initializing=True), dict(org=self.data['org'], initializing=1)):
            pool.atomic_json(marker, invalid)
            self.cli('conciliar', expected=75)
            self.assertEqual(self.book(), first)
        pool.atomic_json(marker, dict(org=self.data['org'], initializing=True))
        for name in ('book.json', 'head.json'):
            path = self.root / name
            path.rename(self.home / name)
            self.cli('conciliar', expected=75)
            self.cli('conciliar', '--inicio', expected=75)
            (self.home / name).rename(path)
        self.assertEqual(self.book(), first)
        self.cli('conciliar')
        self.assertEqual(self.book()['revision'], 2)
        self.assertEqual(self.book()['sessions'], first['sessions'])
        self.assertEqual(len(self.book()['receipts']), 1)
        grant = self.cli(*self.args)
        self.assertEqual(self.cli(*self.args), grant)

    def test_fuente_y_factor(self):
        row = self.data['sesiones'][VM]
        for value in (None, 'monedero', 'factura'):
            with self.subTest(source=value):
                row['fuente'] = value
                self.save()
                self.cli('conciliar', '--inicio', expected=75)
        row['fuente'] = 'incluidos'
        self.h.api.sandbox(VM, billingMultiplier=3)
        self.save()
        self.cli('conciliar', '--inicio', expected=75)

    def test_inventario_incompleto(self):
        self.h.api.sandbox('bx_abcdefgh', state='ready')
        self.cli('conciliar', '--inicio', expected=75)

    def test_proyeccion_ausente(self):
        self.activate()
        grant = self.cli(*self.args)
        token = grant['arriendo']
        (self.h.state / 'vms' / NAME / 'arriendos' / (token + '.json')).rename(self.home / 'offline')
        self.h.assert_unavailable('sin_lugar', *self.h.args('otra', 'preparar', '--vm', NAME))
        self.assertEqual(self.cli(*self.args), grant)
        self.cli('latido', token)
        self.cli('soltar', token)
        self.cli(*self.h.args('otra', 'preparar', '--vm', NAME))

    def test_reserva_antes_de_conceder(self):
        self.activate()
        with patch.object(authority.Authority, 'grant', side_effect=OSError):
            self.assertEqual(self.h.run_cli(*self.args)[0], 75)
        self.cli(*self.h.args(kind='e2e'), expected=75)
        self.cli(*self.args)
        self.assertEqual(len(self.book()['operations']), 1)

    def test_stop_incierto(self):
        self.activate()
        self.h.api.stop_fails = True
        self.assertEqual(self.h.run_cli('apagar', NAME)[0], 75)
        self.h.api.now += 91
        self.assertEqual(self.h.run_cli(*self.args)[0], 75)
        self.h.run_cli('vigilar')
        self.h.run_cli('apagar', NAME)
        self.assertEqual(len(self.h.writes()), 1)
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW+100))
        self.advance(100)
        self.data['sesiones'].pop(VM)
        self.data['liquidaciones'][0]['closed'] = True
        self.save()
        self.cli('conciliar')
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [19200])
        self.assertEqual(next(iter(self.book()['effects'].values()))['state'], 'cerrado')

    def test_entrada_instalada_y_reintento(self):
        self.activate()
        grant = self.cli(*self.args)
        self.assertEqual(grant, self.cli(*self.args, '--esperar', '1'))
        self.cli(*self.h.args(kind='e2e'), expected=75)
        self.assertEqual(self.book()['projection']['months'], {'2026-11': 190000})
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')
        token = grant['arriendo']
        (self.home / 'clock').write_text(str(NOW + 600))
        self.cli('latido', token, '--ttl', '3600')
        self.cli('soltar', token)
        self.cli('soltar', token)
        self.cli(*self.args, expected=75, cause='sin_lugar')
        self.cli('latido', token, expected=69)
        self.assertEqual(len(self.book()['sessions']), 1)

    def test_ultimo_margen_y_dos_repos(self):
        # Ambas ya están financiadas. El trabajo no crea una tercera sesión.
        self.pair(211400)
        self.activate()
        procs = [self.start('pedir', '--repo', repo, '--corrida', 'id', '--clase', 'contract', barrier=str(i))
                 for i, repo in enumerate((fixture.REPO, 'ejemplo/dos'))]
        for i in range(2):
            fixture.wait_for_marker(self.home / ('ready-' + str(i)))
        (self.home / 'go').touch()
        outputs = [p.communicate(timeout=15) for p in procs]
        self.assertEqual(sorted(p.returncode for p in procs), [0, 0], outputs)
        self.assertEqual(len(self.book()['operations']), 2)
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])

    def advance(self, elapsed=200, raw=193200):
        rows = []
        for key, s in self.book()['sessions'].items():
            rows.append(dict(id=f'usage-{elapsed}-{key}', session=key, through=NOW + elapsed,
                             seconds=elapsed * 2, closed=False, proof='usage'))
        self.data.update(corte=NOW + elapsed, vigente_hasta=NOW + elapsed + 900,
                         revision=self.book()['revision'], liquidaciones=rows)
        raw -= len(rows) * elapsed * 2
        self.data['limites'] = fixture.at_remaining(self.data['limites'], raw)
        self.save()

    def test_corte_concurrente(self):
        self.activate()
        # El lector toma el comprobante antes del GET. La concesión intercalada cambia la revisión.
        proc = self.start('conciliar', barrier='cut')
        fixture.wait_for_marker(self.home / 'ready-cut')
        token = self.cli(*self.args)['arriendo']
        (self.home / 'go').touch()
        _, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 75, err)
        self.assertIn('revisión', err)
        self.advance()
        self.cli('conciliar')
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        self.assertEqual(self.cli(*self.args)['arriendo'], token)

    def test_pedir_durante_publicacion(self):
        self.activate()
        # El pedido lee el comprobante, y otro proceso publica un corte antes de que reserve.
        proc = self.start(*self.args, barrier='old')
        fixture.wait_for_marker(self.home / 'ready-old')
        self.advance()
        self.cli('conciliar')
        (self.home / 'go').touch()
        out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, err)
        self.assertFalse(self.book()['blocked'])
        self.assertIn(json.loads(out)['arriendo'],
                      [op['lease']['arriendo'] for op in self.book()['operations'].values()])

    def test_pedir_con_corte_sin_asentar(self):
        self.activate()
        self.advance()
        before = self.book()
        # El comprobante nuevo ya está escrito y el libro aún no: no concede ni bloquea la publicación.
        self.cli(*self.args, expected=75)
        self.assertEqual(self.book(), before)
        self.cli('conciliar')
        self.cli(*self.args)

    def test_corte_entre_financiar_y_conceder(self):
        self.activate()
        original = authority.Authority.grant
        calls = []
        def grant(auth, *args):
            calls.append(args)
            if len(calls) <= cuts:
                self.advance(self.data['corte'] - NOW + 1)
                self.cli('conciliar')
            return original(auth, *args)
        retries = pool.REFUND_MAX
        for cuts, expected in ((retries + 1, (75, retries + 1)), (1, (0, 2))):
            with self.subTest(cortes=cuts), patch.object(authority.Authority, 'grant', grant):
                calls.clear()
                # Sin --esperar: el reintento no depende de la espera del pedido.
                code, _, err = self.h.run_cli(*self.args)
                self.assertEqual((code, len(calls)), expected, err)
                self.assertFalse(self.book()['blocked'])
        self.assertEqual(len(self.book()['operations']), 1)

    def test_traspaso_externo(self):
        self.pair(211400)
        key = rules.digest(['bx_abcdefgh', 'g1'])
        external = self.data['externos']['legado']
        row = dict(session=key, desde=NOW, hasta=NOW+9100, segundos=18200)
        external.update(incluidos=18200, incluye=[row])
        self.save()
        self.activate()
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        self.advance(raw=211400)
        row.update(desde=NOW+200, segundos=17800)
        external.update(incluidos=17800)
        self.save()
        self.cli('conciliar')
        self.cli('pedir', '--repo', 'ejemplo/dos', '--corrida', 'dos', '--clase', 'contract')
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        self.assertEqual(sum(x[0]['seconds'] for x in self.book()['projection']['allocations'].values()), 35600)

    def test_omision_y_generacion(self):
        self.activate()
        grant = self.cli(*self.args)
        self.advance()
        row = self.data['sesiones'].pop(VM)
        self.save()
        self.cli('conciliar', expected=75)
        self.data['sesiones'][VM] = dict(row, generacion='g2', inicio=NOW+200)
        self.save()
        self.cli('conciliar', expected=75)
        self.cli(*self.args, expected=75)
        self.cli('latido', grant['arriendo'], expected=69)
        self.data['liquidaciones'][0]['closed'] = True
        self.save()
        self.cli('conciliar', expected=75)
        self.assertEqual(self.book()['settled'], {})

    def test_soltar_sin_libro(self):
        self.activate()
        token = self.cli(*self.args)['arriendo']
        backup = self.home / 'offline'
        backup_path = self.root / 'book.json'
        backup_path.rename(backup)
        self.cli('soltar', token)
        backup.rename(backup_path)
        self.advance()
        self.cli('conciliar')
        self.cli(*self.args, expected=75, cause='sin_lugar')
        self.cli('latido', token, expected=69)
        self.cli(*self.h.args('otra', 'preparar', '--vm', NAME))
        self.assertEqual(sorted(op['state'] for op in self.book()['operations'].values()), ['granted', 'released'])

    def test_latido_durable_antes_de_proyectar(self):
        self.activate()
        token = self.cli(*self.args)['arriendo']
        atomic = pool.atomic_json

        def crash(path, value):
            if path.parent.name == 'arriendos':
                raise OSError()
            atomic(path, value)

        with patch.object(pool, 'atomic_json', crash):
            self.assertEqual(self.h.run_cli('latido', token, '--ttl', '3600')[0], 75)
        (self.home / 'clock').write_text(str(NOW+920))
        self.cli('latido', token, '--ttl', '3600')
        self.assertEqual(len(self.book()['operations']), 1)

    def test_vigia_sin_proyeccion_ni_libro(self):
        self.activate()
        token = self.cli(*self.args, '--ttl', '3600')['arriendo']
        (self.h.state / 'vms' / NAME / 'arriendos' / (token + '.json')).rename(self.home / 'offline')
        (self.root / 'book.json').rename(self.home / 'backup')
        self.h.api.now += 1900
        self.h.run_cli('vigilar')
        self.h.run_cli('apagar', NAME)
        self.assertFalse(self.h.writes())

    def test_corte_y_prefijo(self):
        self.activate()
        self.cli(*self.args)
        self.data.update(corte=NOW + 2000, vigente_hasta=NOW + 2600, revision=1)
        self.data['limites'] = fixture.at_remaining(self.data['limites'], 189200)
        key, = self.book()['sessions']
        self.data['liquidaciones'] = [dict(id='parcial', session=key, through=NOW + 2000, seconds=4000,
                                           closed=False, proof='uso')]
        self.save()
        self.cli('conciliar', expected=75)
        self.data.update(revision=self.book()['revision'])
        self.save()
        self.cli('conciliar')
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        self.data.update(corte=NOW + 2001, revision=self.book()['revision'])
        self.data['liquidaciones'][0].update(id='cierre', closed=True)
        self.h.api.sandbox(VM, state='archived')
        self.data['sesiones'].pop(VM)
        self.save()
        self.cli('conciliar')
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [15400])
        self.data.update(corte=NOW + 2002, revision=self.book()['revision'])
        self.save()
        self.cli('conciliar')
        self.assertEqual(len(self.book()['receipts']), 2)
        self.cli(*self.args, expected=75)

    def test_cortes_antes_y_despues_de_publicar(self):
        self.activate()
        with patch.object(pool.VM, 'change_lease', side_effect=OSError):
            self.assertEqual(self.h.run_cli(*self.args)[0], 75)
        op, = self.book()['operations'].values()
        self.assertEqual(self.h.run_cli('estado', '--json')[0], 0)
        self.h.assert_unavailable('sin_lugar', *self.h.args('otra', 'preparar', '--vm', NAME))
        self.assertEqual(self.cli(*self.args)['arriendo'], op['lease']['arriendo'])
        self.assertEqual(len(self.book()['operations']), 1)
        self.assertEqual(len([e for e in self.h.journal() if e['evento'] == 'concedido']), 1)

    def test_corte_entre_sombra_y_libro(self):
        self.activate()
        real = pool.VM.shadow
        def interrupted(vm, lease):
            real(vm, lease)
            raise OSError
        with patch.object(pool.VM, 'shadow', interrupted):
            self.assertEqual(self.h.run_cli(*self.args)[0], 75)
        self.assertFalse(self.book()['operations'])
        grant = self.cli(*self.args)
        status = self.cli('estado', '--json')
        leases = next(row['arriendos'] for row in status['vms'] if row['vm'] == NAME)
        self.assertEqual([lease['arriendo'] for lease in leases], [grant['arriendo']])

    def test_reinicio_por_escritura(self):
        self.activate()
        real = authority.atomic_json
        for name, after in itertools.product(('intent.json', 'book.json', 'head.json'), (False, True)):
            def interrupt(path, value):
                if path.name != name or after:
                    real(path, value)
                if path.name == name:
                    raise OSError
            with self.subTest(name=name, after=after):
                with patch.object(authority, 'atomic_json', interrupt):
                    self.assertEqual(self.h.run_cli(*self.args)[0], 75)
                self.assertEqual(self.h.run_cli('encender', NAME)[0], 0)
                self.assertLessEqual(len(self.book()['sessions']), 1)
        self.cli(*self.args)
        self.assertEqual(len(self.book()['operations']), 1)

    def test_publicacion_bloquea_escritor_anterior(self):
        self.activate()
        # El proceso antiguo tiene su muestra y paquete cargados antes de instalar.
        proc = self.start(*self.args, barrier='old')
        fixture.wait_for_marker(self.home / 'ready-old')
        self.install()
        (self.home / 'go').touch()
        out, _ = proc.communicate(timeout=12)
        self.assertEqual((proc.returncode, out), (75, ''))
        self.assertEqual(self.book()['revision'], 1)
        self.assertFalse(self.book()['operations'])

    def test_renovacion_y_cargos(self):
        end = '2026-11-25T00:00:00Z'
        self.data['limites']['subscriptionCurrentPeriodEnd'] = end
        self.data['movimientos'][0]['hasta'] = end
        self.data['movimientos'][2]['usd'] = '36.80'
        self.save()
        self.cli('conciliar', '--inicio', expected=75)
        self.data['renovacion'] = 'next'
        self.data['futuros'] = [movement('next', 'plan', 100, 'pendiente', int(pool.epoch(end)))]
        self.save()
        self.activate()
        self.assertEqual(self.book()['projection']['months'], {'2026-11': 190000})
        self.advance()
        self.data['movimientos'][-1]['estado'] = 'pagado'
        self.save()
        self.cli('conciliar')
        self.assertEqual(self.book()['projection']['months'], {'2026-11': 190000})

    def test_otra_raiz_mezcla_rollback_perdida(self):
        self.activate()
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.h.base / 'config')):
            pool.atomic_json(self.h.base / 'config/boat-pool/pool.json', self.h.config)
            self.cli(*self.args, expected=75)
        old = self.command.resolve()
        self.install()
        self.cli(*self.args, expected=75)
        self.command.unlink()
        self.command.symlink_to(old)
        self.cli(*self.args, expected=75)
        (self.root / 'book.json').unlink()
        self.cli('conciliar', '--inicio', expected=75)
        self.cli(*self.args, expected=75)

    def test_faltan_cotas_o_limites(self):
        self.activate()
        for field in ('externos', 'fuentes', 'sesiones', 'politica'):
            with self.subTest(field=field):
                value = self.data.pop(field)
                self.save()
                self.cli(*self.args, expected=75)
                self.data[field] = value
        self.assertEqual(self.book()['operations'], {})

    def test_dos_arriendos_un_presupuesto_y_tope_absoluto(self):
        self.activate()
        first = self.cli(*self.args)
        second = self.cli(*self.h.args('otra'))
        self.assertNotEqual(first['arriendo'], second['arriendo'])
        self.assertEqual(len(self.book()['operations']), 2)
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        for offset in (800, 4100):
            (self.home / 'clock').write_text(str(NOW + offset))
            self.cli('latido', first['arriendo'], '--ttl', '3600')
        (self.home / 'clock').write_text(str(NOW + 7300))
        self.cli('latido', first['arriendo'], '--ttl', '3600', expected=69)
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_lotes_y_clases_no_protegen_sin_presupuesto(self):
        self.activate()
        for repo, code in ((fixture.REPO, 0), ('ejemplo/dos', 75)):
            for kind in ('contract', 'e2e'):
                self.assertEqual(self.h.run_cli('reservar', '--lote', 'b', '--repo', repo,
                                               '--clases', kind, '--ttl', '1800')[0], 0)
                self.assertEqual(self.h.run_cli('despertar', '--repo', repo)[0], code)
        self.assertEqual(len(self.book()['sessions']), 1)
        self.assertEqual(self.book()['operations'], {})
        self.assertFalse(self.h.writes())
        self.assertEqual(self.h.run_cli('vigilar')[0], 0)
        self.assertEqual(len(self.book()['sessions']), 1)

    def test_id_sustituido_no_liquida_la_sesion(self):
        self.activate()
        self.cli('encender', NAME)
        path = self.h.state / 'vms' / NAME / 'registro.json'
        pool.atomic_json(path, dict(pool.read_json(path), id='bx_12345678'))
        self.h.api.sandbox(VM, name='anterior')
        self.h.api.sandbox('bx_12345678', name=NAME)
        self.cli(*self.args, expected=75)
        only, = self.book()['sessions'].values()
        self.assertEqual(only['vm'], VM)
        self.assertEqual(self.book()['settled'], {})

    def test_lectura_contradictoria_cierra_hasta_conciliar(self):
        self.activate()
        pool.atomic_json(self.home / 'limits', dict(self.data['limites'], subscriptionRemainingSeconds=0))
        self.cli(*self.args, expected=75)
        self.save()
        self.cli(*self.args, expected=75)
        self.assertTrue(self.book()['blocked'])

    def test_corte_viejo_y_debito_sin_permiso(self):
        (self.home / 'clock').write_text(str(NOW + 901))
        self.cli('conciliar', '--inicio', expected=75)
        self.data['externos']['ci']['debito'] = 1
        self.save()
        self.cli('conciliar', '--inicio', expected=75)
        self.data['autorizado'] = 5000000
        self.data['externos']['ci']['debito'] = 4500001
        self.save()
        self.cli('conciliar', '--inicio', expected=75)

    def test_demora_y_respuesta_perdida(self):
        self.activate()
        self.h.api.sandbox(VM, state='archived')
        self.h.assert_unavailable('puerta', 'encender', NAME)
        self.h.api.now += 3000
        self.h.assert_unavailable('puerta', 'encender', NAME)
        self.assertFalse(self.h.writes())
        self.assertEqual(self.book()['effects'], {})


class Persistence(unittest.TestCase):
    def test_deficit_inicial_por_fuente(self):
        for source in ('arranques', 'factura', 'piso', 'autorizado', 'saldo'):
            with self.subTest(source=source):
                case = Ledger()
                case.setUp()
                try:
                    data = case.data
                    if source == 'arranques':
                        data['limites']['starts']['day']['remaining'] = 99
                    elif source == 'factura':
                        data['externos']['otros']['factura'] = 200001
                    elif source == 'autorizado':
                        data['externos']['otros']['debito'] = 1
                    else:
                        data['saldo_inicial'] = data['limites']['wallet']['balanceDollars'] = 0
                        if source == 'saldo':
                            data['autorizado'] = data['externos']['otros']['debito'] = 1
                    case.pair(211400)
                    case.cli('conciliar', '--inicio', expected=75)
                    case.check_deficit(1)
                    case.cli(*case.args, expected=75)
                    case.cli('apagar', NAME)
                    self.assertEqual((case.home / 'calls-').read_text().count('POST '), 1)
                finally:
                    case.doCleanups()

    def test_deficit_cortes_de_inicializacion(self):
        writes = ('provisional', 'intent.json', 'book.json', 'head.json', 'activa')
        for name, after in itertools.product(writes, (False, True)):
            with self.subTest(name=name, after=after):
                case = Ledger()
                case.setUp()
                try:
                    case.data['limites']['starts']['day']['remaining'] = 99
                    case.pair(211400)
                    original = authority.atomic_json
                    interrupted = []
                    def interrupt(path, value):
                        step = path.name
                        if step == 'activated.json':
                            step = 'provisional' if value.get('initializing') else 'activa'
                        if step != name or after:
                            original(path, value)
                        if step == name:
                            interrupted.append(step)
                            raise OSError
                    with patch.object(authority, 'atomic_json', interrupt):
                        self.assertEqual(case.h.run_cli('conciliar', '--inicio')[0], 75)
                    self.assertEqual(interrupted, [name])
                    written = name in ('head.json', 'activa') or (name == 'book.json' and after)
                    self.assertEqual((case.root / 'book.json').exists(), written)
                    if written and after:
                        (case.home / 'clock').write_text(str(NOW+901))
                        case.cli('conciliar', '--inicio', expected=75)
                        case.advance(901, raw=211400)
                        case.cli('conciliar', expected=75)
                        case.check_deficit(2)
                    else:
                        case.cli('conciliar', '--inicio', expected=75)
                        case.check_deficit(1)
                    self.assertFalse((case.root / 'intent.json').exists())
                    case.cli('apagar', NAME)
                    self.assertEqual((case.home / 'calls-').read_text().count('POST '), 1)
                finally:
                    case.doCleanups()

    def test_marca_antes_y_despues_de_cada_publicacion(self):
        for number, after in itertools.product((1, 2), (False, True)):
            with self.subTest(number=number, after=after):
                case = Ledger()
                case.setUp()
                try:
                    count = 0
                    original = authority.atomic_json
                    def interrupt(path, value):
                        nonlocal count
                        if path.name == 'activated.json':
                            count += 1
                        hit = path.name == 'activated.json' and count == number
                        if not hit or after:
                            original(path, value)
                        if hit:
                            raise OSError
                    with patch.object(authority, 'atomic_json', interrupt):
                        self.assertEqual(case.h.run_cli('conciliar', '--inicio')[0], 75)
                    if number == 1:
                        self.assertFalse((case.root / 'book.json').exists())
                        case.activate()
                    else:
                        case.advance(901)
                        case.data['revision'] = 0
                        case.save()
                        case.cli('conciliar', expected=75)
                        case.data['revision'] = 1
                        case.save()
                        results = case.race(('conciliar',), ('conciliar',))
                        self.assertEqual(sorted(rc for rc, _, _ in results), [0, 75], results)
                    self.assertEqual(case.book()['revision'], number)
                    self.assertEqual(len(case.book()['sessions']), 1)
                    self.assertEqual(case.cli(*case.args), case.cli(*case.args))
                finally:
                    case.doCleanups()

    def test_inyeccion_de_cortes(self):
        class Crash(BaseException):
            pass

        # Corte en los reemplazos durables de cada transición, no sólo en
        # la reserva previa. Cada subcaso instala en una raíz distinta.
        for phase in ('inicio', 'grant', 'latido', 'soltar'):
            files = ['intent.json', 'book.json', 'head.json']
            if phase == 'inicio':
                files.append('activated.json')
            for name, after in itertools.product(files, (False, True)):
                with self.subTest(phase=phase, name=name, after=after):
                    case = Ledger()
                    case.setUp()
                    try:
                        h = case.h
                        if phase != 'inicio':
                            case.activate()
                        if phase in ('latido', 'soltar'):
                            token = h.get_lease()
                            args = (phase, token, '--ttl', '3600') if phase == 'latido' else (phase, token)
                        else:
                            args = ('conciliar', '--inicio') if phase == 'inicio' else case.args
                        original = authority.atomic_json

                        def interrupt(path, value):
                            # En grant ya se completó la reserva, revisión 2.
                            hit = path.name == name and (phase != 'grant' or
                                (case.book()['revision'] >= 2 and
                                 (name != 'head.json' or value[0] == 3)))
                            if not hit or after:
                                original(path, value)
                            if hit:
                                raise Crash()

                        with patch.object(authority, 'atomic_json', interrupt), self.assertRaises(Crash):
                            h.run_cli(*args)
                        if phase == 'inicio':
                            case.activate()
                            self.assertEqual(case.book()['revision'], 1)
                        elif phase == 'grant':
                            self.assertEqual(h.get_lease(), h.get_lease())
                            self.assertEqual(len(case.book()['operations']), 1)
                        elif phase == 'latido':
                            self.assertEqual(h.run_cli(*args)[0], 0)
                            h.api.now += 920
                            self.assertEqual(h.run_cli(*args)[0], 0)
                        else:
                            self.assertEqual(h.run_cli(*case.args)[0], 75)
                            self.assertEqual(h.run_cli('latido', token)[0], 69)
                            self.assertEqual(h.run_cli(*args)[0], 0)
                    finally:
                        case.doCleanups()


class Pricing(unittest.TestCase):
    def test_prefijo_entre_mes_y_ciclo(self):
        start = int(pool.epoch('2026-12-31T23:50:00Z'))
        session = rules.Session(VM, 'a', start, start+1800, 2)
        cutoff, renewal = start+1000, start+900
        row = dict(id='uso', session=session.key, through=cutoff, seconds=2000, closed=False, proof='uso')
        cut = dict(corte=cutoff, sesiones={VM: dict(nombre=NAME, repo=fixture.REPO, tipo='large',
                   creada=pool.stamp(start), servicio_hasta=start+1700)}, liquidaciones=[row], externos={},
                   lectura=dict(desde_ms=cutoff*1000, hasta_ms=cutoff*1000, vivas={}))
        actual = sum(2 for t in range(start, cutoff) if t >= renewal)
        for used in (actual-1, actual, actual+100):
            book = dict(sessions={}, inventory={}, settled={}, receipts={}, cycle=dict(desde=start, hasta=renewal),
                        pruned=authority.new_book('org')['pruned'])
            current = dict(desde=renewal, hasta=start+2000, saldo=2000-used, usados=used, piso=0, externo=0)
            args = dict(cycles=[current], bills={'2027-01': 0}, wallet=10**7, floor=0,
                        authorized=0, starts=0, rate=100000)
            if used < actual:
                with self.assertRaises(rules.Denied):
                    authority.reconcile(book, cut, args, {session.key: session})
            else:
                authority.reconcile(book, cut, args, {session.key: session})
                self.assertEqual(book['projection']['cycles'][str(renewal)], 2000-used-1600)

    def test_ciclo_y_mes_independientes(self):
        start = int(pool.epoch('2026-12-31T23:50:00Z'))
        s = rules.Session(VM, 'a', start, start + 1800, 2)
        cycles = [dict(desde=t, hasta=t + 900) for t in (start, start + 900)]
        parts = list(s.split(cycles))
        self.assertEqual([x[2] for x in parts], [1200, 600, 1800])
        self.assertEqual([sum(x[2] for x in parts if x[1] == c['desde']) for c in cycles], [1800, 1800])

    def test_oraculo_por_segundo(self):
        for duration, quantum, minimum in itertools.product(range(1, 132), (1, 5, 60), (1, 45)):
            session = rules.Session(VM, 'a', 0, duration, 2, quantum=quantum, minimum=minimum)
            slots = {t // quantum for t in range(max(duration, minimum))}
            self.assertEqual(session.seconds(), sum(2 * quantum for _ in slots))

    def test_oraculo_cambios_de_tamano(self):
        s = rules.Session(VM, 'one', 0, 10200, 2, quantum=61, minimum=9000)
        ends = ((300, 4), (1500, 1), (9000, 2))
        rates = [2]*300 + [4]*1200 + [1]*7500 + [2]*1200
        rates += [2] * (-len(rates) % 61)
        self.assertEqual(s.seconds(ends), sum(rates))
        self.assertGreaterEqual(s.extend(10200, 4).seconds(), sum(rates))

    def test_movimiento_y_pago(self):
        pending = movement('x', 'otro', 3, 'pendiente')
        before = rules.obligations({}, [pending], NOW)
        self.assertEqual(before, rules.obligations(before, [], NOW))
        after = rules.obligations(before, [pending, movement('x', 'otro', 3)], NOW)
        self.assertEqual([x['micro'] for x in after.values()], [3000000])
        with self.assertRaises(rules.Denied):
            rules.obligations(after, [movement('x', 'otro', 2)], NOW)

    def test_ultimo_margen_independiente_por_fuente(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            for scenario in ('factura', 'incluidos', 'monedero', 'arranques', 'enero', 'credito', 'permiso'):
                with self.subTest(scenario=scenario):
                    folder = Path(tmp) / scenario
                    folder.mkdir()
                    procs = [subprocess.Popen([sys.executable, '-IB', '-c',
                               'import sys;sys.path.insert(0,sys.argv[1]);import test_admission as t;'
                               't.compete(*sys.argv[2:])', str(Path(__file__).parent), str(folder), key])
                             for key in ('uno', 'dos')]
                    try:
                        for key in ('uno', 'dos'):
                            fixture.wait_for_marker(folder / key)
                        (folder / 'go').touch()
                        self.assertEqual(sorted(p.wait(timeout=15) for p in procs), [0, 75])
                        book = pool.read_json(folder / '.local/state/boat-authority/book.json')
                        self.assertEqual((len(book['effects']), len(book['sessions'])), (1, 1))
                        out = book['projection']
                        if scenario == 'enero':
                            self.assertEqual(out['months']['2027-01'], 6000)
                        if scenario == 'credito':
                            self.assertEqual(list(out['cycles'].values()), [200, 200])
                        if scenario == 'permiso':
                            self.assertEqual(out['wallet'], 3964000)
                    finally:
                        for p in procs:
                            if p.poll() is None:
                                p.kill()
                            p.wait()

    def test_cambio_de_mes_futuro_y_redondeo(self):
        start = int(pool.epoch('2026-12-31T23:50:00Z'))
        cycles = [dict(desde=start, hasta=start + 1800, saldo=999999, piso=0, externo=0)]
        args = dict(cycles=cycles, bills={'2026-12': 0, '2027-01': 249900000},
                    wallet=10000000, floor=0, authorized=0, starts=0, rate=100000, settled={})
        first = rules.Session(VM, '1', start, start + 1600, 10, 'factura')
        self.assertEqual(rules.project(**args, sessions={first.key: first})['months']['2027-01'], 0)
        with self.assertRaises(rules.Denied):
            rules.project(**args, sessions={first.key: first.extend(start + 1700, 10)})
        with self.assertRaises(rules.Denied):
            rules.project(**args, sessions={first.key: rules.Session(VM, '1', start, start + 1, 1, 'monedero')})


def compete(folder, key):
    # El proveedor de este modelo impone un vencimiento absoluto incluso al emisor suspendido.
    folder = Path(folder)
    # La autoridad sigue XDG: cada escenario con sus raíces bajo su propio HOME.
    os.environ.update(HOME=str(folder), XDG_STATE_HOME=str(folder / '.local/state'),
                      XDG_CONFIG_HOME=str(folder / '.config'))
    auth = authority.Authority(None, {'org': 'demo'})
    pool.private_dir(auth.root)
    scenario = folder.name
    source = {'arranques': 'incluidos', 'enero': 'factura', 'credito': 'incluidos',
              'permiso': 'monedero'}.get(scenario, scenario)
    factor = 201 if source == 'monedero' else 2
    duration = 1000 if source == 'monedero' else 9100
    vm = rules.Session(key, 'g', NOW, NOW + duration, factor, source, int(scenario == 'arranques'))
    options = dict(
        cycles=[dict(desde=NOW, hasta=NOW + 86400, saldo=193200, piso=172800, externo=1000)
                if scenario == 'incluidos' else
                dict(desde=NOW, hasta=NOW + 86400, saldo=500000, piso=0, externo=0)],
        bills={'2026-11': 249810000 if source == 'factura' else 100000000},
        wallet=14000000, floor=10000000, authorized=5000000, starts=1, rate=100000)
    if scenario in ('enero', 'credito', 'permiso'):
        start = int(pool.epoch('2026-12-31T23:50:00Z'))
        vm = rules.Session(key, 'g', start, start + 1800, 2, source)
        # El pago del mismo pendiente no suma dos veces. Renovación en enero a las 00:05.
        items = [movement('cuota', 'plan', 100, when=start),
                 movement('renovacion', 'plan', 100, 'pendiente', start+900),
                 movement('compartido', 'otro', '149.97', 'pendiente', start+600)]
        charges = rules.obligations({}, items, start)
        costs = {month: sum(c['micro'] for c in charges.values() if rules.month(c['date']) == month)
                 for month in ('2026-12', '2027-01')}
        options.update(bills=costs if scenario == 'enero' else {m: 100000000 for m in costs},
                       authorized=40000, cycles=[
                           dict(desde=x, hasta=x+900, saldo=2000, piso=0, externo=0)
                           for x in (start, start+900)])
    (folder / key).touch()
    fixture.wait_for_marker(folder / 'go')
    try:
        with pool.lock(auth.root / 'org.lock'):
            book = auth.load() if auth.file.exists() else dict(version=authority.VERSION, revision=0, org='demo',
                                                               operations={}, effects={}, sessions={},
                                                               expansions={}, pruned=authority.new_book('demo')['pruned'])
            book['sessions'][vm.key] = authority.asdict(vm)
            sessions = {k: rules.Session(**v) for k, v in book['sessions'].items()}
            book['projection'] = rules.project(**options, sessions=sessions, settled={})
            book['effects'][key] = authority.asdict(authority.Effect(vm.key, 'resume', vm.end,
                                                                     'incierto', 'proveedor-acotado'))
            auth.commit(book)
        # Sin respuesta, el rival todavía encuentra este máximo en el libro.
    except rules.Denied:
        sys.exit(75)
