from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import plistlib
from queue import Queue
import re
import signal
import socket
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pool
import authority
from boat_api import Boat, BoatError


NAME = 'vm-pruebas'
REPO = 'ejemplo/proyecto'


def fake_id(suffix):
    return 'bx_' + suffix


FAKE_ID = fake_id('abcd2345')
NOW = datetime(2026, 11, 23, 12, tzinfo=timezone.utc).timestamp()
MONTH = '2026-11-01T00:00:00Z'
MOCK_KEY = 'boat_demo_local'
def plan_hours(seconds):
    """Horas como las informa Boat: float redondeado a centésimas (18 s)."""
    return round(seconds / 3600, 2)


def boat_limits(*, quota=10500000, remaining=48 * 3600, end='2026-12-01T00:00:00Z', rate=100000, plan=100,
                last24h=1000, wallet=10, day=100, packs=1250000):
    """La forma completa del /limits real de Boat, con valores sintéticos.

    Los tipos son los de una lectura real: horas y dólares en float, segundos
    en int. No trae subscriptionCurrentPeriodStart, como Boat.
    """
    pack_usd = packs / rate
    return {
        'accessTier': 'pago', 'accountPlan': 'equipo', 'activeSandboxPlanKey': 'plan-prueba',
        'activeSandboxes': 1, 'activeStates': ['init', 'provisioning', 'ready', 'idle', 'running'],
        'billingStatus': 'active', 'blockedReason': None, 'canStart': True, 'checkoutRequired': False,
        'contactMessage': 'contacto de prueba',
        'creditBalanceHours': plan_hours(packs), 'creditBalanceSeconds': packs,
        'creditPurchasedSeconds': 2 * packs, 'creditSecondsPerDollar': rate, 'creditUsedSeconds': packs,
        'currentLimits': {'activeSandboxes': 10, 'creationRatePerMinute': 15, 'creationRequestsPerDay': 240,
                          'creationRequestsPerHour': 90},
        'features': [{'available': True, 'kept': True, 'key': 'instantaneas', 'label': 'Instantáneas',
                      'minPlanDollars': 0, 'newAccountMinPlanDollars': 0}],
        'giftLimit': None, 'hasPaymentHistory': True, 'hasSeatPlan': False, 'hasSubscription': True,
        'keepGoing': {'available': True, 'capDollars': 80, 'capReached': False, 'command': 'boat keep-going',
                      'enabled': False, 'enabledAt': None, 'mode': 'manual', 'summary': ['resumen'],
                      'terms': 'condiciones', 'usedDollars': 0, 'usedUnits': 0},
        'last24hUsageSeconds': last24h, 'liveUsageSeconds': 0,
        'machineTypes': [{'available': True, 'reason': None, 'type': 'large'}],
        'maxActiveSandboxes': 10, 'maxCreationRequestsPerDay': 240, 'maxCreationRequestsPerMinute': 15,
        'nextStartDollars': 0,
        'overagePrices': {'savedSnapshotDayDollars': 0.05,
                          'startBrackets': [{'aboveMultiple': 1, 'dollars': 0.01, 'upToMultiple': 1.25}],
                          'startLimitMultiplier': 2, 'startMinuteLimitMultiplier': 2, 'vmHourDollars': 0.18},
        'packBalanceDollars': pack_usd, 'packBalanceHours': plan_hours(packs), 'packBalanceSeconds': packs,
        'plan': None,
        'planIncluded': {'periodEnd': end, 'vmHours': plan_hours(quota), 'vmHoursRemaining': plan_hours(remaining)},
        'planName': None, 'planNudge': None, 'sandboxPlanDollars': plan, 'sandboxPlanKey': 'plan-prueba',
        'sandboxPlanTiers': [{'displayPrice': '$100', 'dollars': 100, 'includedSeconds': quota, 'key': 'plan-prueba',
                              'maxActiveSandboxes': 10, 'purchasable': True, 'startsPerDay': 240,
                              'startsPerHour': 90, 'startsPerMinute': 15}],
        'scheduledPlanKey': None, 'serviceAccount': False,
        'standardLimits': {'activeSandboxes': 10, 'creationRatePerMinute': 15, 'creationRequestsPerDay': 240,
                           'creationRequestsPerHour': 90},
        'startBlockedReason': None,
        'startLimits': {'perDay': 240, 'perHour': 90, 'perMinute': 15},
        'startLimitsWithWallet': {'perDay': 480, 'perHour': 180, 'perMinute': 30},
        'startWindowFull': None,
        'starts': {'day': {'limit': 240, 'remaining': day, 'used': 240 - day},
                   'hour': {'limit': 90, 'remaining': 90, 'used': 0},
                   'minute': {'limit': 15, 'remaining': 15, 'used': 0}, 'unlimited': False},
        'subscriptionCancelAtPeriodEnd': False, 'subscriptionCurrentPeriodEnd': end,
        'subscriptionQuotaSeconds': quota, 'subscriptionRemainingSeconds': remaining,
        'subscriptionStatus': 'active', 'subscriptionTrialEndsAt': None, 'teamId': 'equipo-prueba',
        'teamRole': 'owner', 'trialComputeCapSeconds': None, 'trialComputeUsedSeconds': None,
        'trialLimits': {'activeSandboxes': 1, 'creationRatePerMinute': 1, 'creationRequestsPerDay': 10,
                        'creationRequestsPerHour': 5},
        'trialLine': None, 'unlimited': False,
        'upgradeEffects': {'endTrialOrFirstPayment': {'activeSandboxes': 10, 'creationRequestsPerDay': 240,
                                                      'note': 'nota'},
                           'startTrial': {'activeSandboxes': 1, 'canCreate': True, 'creationRequestsPerDay': 10,
                                          'note': 'nota'}},
        'wallet': {'balanceDollars': wallet},
    }


def at_remaining(limits, remaining):
    """Cambia en su sitio el saldo incluido; las horas del plan lo acompañan."""
    limits['subscriptionRemainingSeconds'] = remaining
    limits.setdefault('planIncluded', {})['vmHoursRemaining'] = plan_hours(remaining)
    return limits


LIMITS = boat_limits()
LIMITS['planIncluded']['vmHoursRemaining'] = 48
RESERVATION_VM = {
    'lugares': 2, 'peso_clase': {'contract': 2, 'e2e': 2},
    'paralelismo_clase': {'contract': 6, 'e2e': 4},
    'limite_clase': {'e2e': 1, 'e2e-filtrada': 1},
}
PROBE_COMMAND = ['/usr/bin/python3', '-I', '/ruta/boat-pilot.py', 'sondar']
HEALTHY = (0, b'{"veredicto": "sana", "ms": 5}\n')


def sick_reply(cause):
    return 0, json.dumps({'veredicto': 'enferma', 'causa': cause, 'ms': 9}).encode()


def monthly_cost(seconds, dollars):
    return {'since': MONTH, 'seconds': seconds, 'dollars': dollars}


class Double:
    def __init__(self, state):
        self.path = state / 'api-falsa.json'
        self.now = NOW
        self.calls = []
        self.keys = [{'keyPrefix': 'boat_demo', 'keyLastFour': MOCK_KEY[-4:], 'expiresAt': None}]
        self.limits = json.loads(json.dumps(LIMITS))
        self.stop_fails = False
        self.extend_fails = False
        self.sleeps = 0
        self.resume_fields = {'holdsCreatorLogins': False}
        self.page_size = 200
        self.deleted = monthly_cost(0, 0)
        self.usage = {}

    def factory(self, org, service):
        return Boat(org, service, transport=self.transport, key_reader=lambda _: MOCK_KEY)

    def sandbox(self, identifier, **fields):
        vms = pool.read_json(self.path) if self.path.exists() else {}
        vms.setdefault(identifier, {'id': identifier, 'name': NAME, 'state': 'ready',
                                    'createdAt': pool.stamp(self.now),
                                    'archiveAfter': pool.stamp(self.now + 9000),
                                    'ttlSeconds': 9000,
                                    'cost': monthly_cost(0, 0)})
        vms[identifier].update(fields)
        pool.atomic_json(self.path, vms)

    def transport(self, method, path, headers, body, timeout):
        if headers['Authorization'] != 'Bearer ' + MOCK_KEY or headers['X-Boat-Org'] != 'org-prueba':
            raise AssertionError('credenciales del doble')
        self.calls.append((method, path, body))
        if path == '/limits':
            return self.limits
        if path == '/api-keys':
            return {'apiKeys': self.keys}
        vms = pool.read_json(self.path) if self.path.exists() else {}
        url = urlsplit(path)
        query = parse_qs(url.query)
        if url.path == '/sandboxes':
            if 'name' in query:
                return {'sandboxes': [vm for vm in vms.values() if vm['name'] in query['name']]}
            start = int(query.get('cursor', ['0'])[0])
            end = start + self.page_size
            has_more = end < len(vms)
            result = {'sandboxes': list(vms.values())[start:end],
                      'pageInfo': {'hasMore': has_more, 'nextCursor': str(end) if has_more else None}}
            if self.deleted is not None:
                result['deletedCost'] = self.deleted
            return result
        _, group, identifier, *operation = url.path.split('/')
        if group != 'sandboxes':
            raise AssertionError('ruta inesperada')
        if identifier not in vms:
            raise HTTPError(path, 404, 'sandbox no encontrado', None, None)
        if method == 'GET' and operation == ['usage']:
            since, = query['since']
            until, = query['until']
            return {
                'ok': True, 'type': 'sandbox.usage', 'sandboxId': identifier,
                'sandboxType': 'large', 'billingMultiplier': 2,
                'since': since, 'until': until, 'seconds': 0, 'dollars': 0,
                'secondsPerDollar': 100000, 'running': True,
                **self.usage.get((identifier, since), {}),
            }
        vm = vms[identifier]
        if method == 'GET' and not operation:
            return {'sandbox': vm}
        if method == 'PATCH' and not operation:
            if self.extend_fails:
                raise BoatError(MOCK_KEY)
            vm.update(ttlSeconds=body['ttlSeconds'],
                      archiveAfter=pool.stamp(self.now + body['ttlSeconds']))
        elif method == 'POST' and operation == ['resume']:
            vm.update({'state': 'provisioning', 'stoppedAt': None, **self.resume_fields})
            if 'ttlSeconds' in body:
                vm.update(ttlSeconds=body['ttlSeconds'],
                          archiveAfter=pool.stamp(self.now + body['ttlSeconds']))
        elif method == 'POST' and operation == ['stop']:
            if self.stop_fails:
                raise BoatError(MOCK_KEY)
            vm.update(state='archived', stoppedAt=pool.stamp(self.now))
        else:
            raise AssertionError('mutación inesperada')
        pool.atomic_json(self.path, vms)
        return {'sandbox': vm}

    def sleep(self, seconds):
        self.sleeps += 1
        vms = pool.read_json(self.path)
        for vm in vms.values():
            if vm['state'] == 'provisioning':
                vm['state'] = 'ready'
        pool.atomic_json(self.path, vms)


class Sent:
    def send(self, call):
        return call()


class CoveredProvider(authority.Authority):
    """Las pruebas históricas aíslan fila, transporte y TTL con cobertura ilimitada."""
    def expansion(self, *args):
        return Sent()

    def reserve(self, *args):
        pass

    def recover(self, args):
        pass

    def grant(self, *args):
        pass

    def update(self, *args):
        return True


@patch.object(authority, 'Authority', CoveredProvider)
def worker():
    state = Path(os.environ['XDG_STATE_HOME']) / 'boat-pool'
    double = Double(state)
    return pool.main(sys.argv[2:], boat_factory=double.factory, now=lambda: NOW,
                     notify=lambda _: None, wake_launcher=lambda *_: None)


def wait_for_marker(path):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise AssertionError('no apareció ' + path.name)


@patch.object(authority, 'Authority', CoveredProvider)
def launchd_worker():
    state = Path(os.environ['XDG_STATE_HOME']) / 'boat-pool'
    double = Double(state)
    options = {'boat_factory': double.factory, 'now': lambda: NOW, 'sleep': double.sleep}
    if sys.argv[1] == 'padre-launchd':
        with patch.object(pool, '__file__', str(state / 'pool.py')):
            code = pool.main(sys.argv[2:], **options)
        if code == 0:
            (state / 'padre-listo').touch()
            signal.pause()
        return code

    (state / 'hijo-listo').touch()
    wait_for_marker(state / 'continuar-despertar')
    code = pool.main(sys.argv[1:], **options)
    pool.atomic_json(state / 'despertar-terminado.json', code)
    return code


class PoolFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # authority.roots() resuelve los enlaces: en macOS /tmp y /var son enlaces a /private/*.
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.state = self.base / 'state' / 'boat-pool'
        self.config_file = self.base / 'config' / 'boat-pool' / 'pool.json'
        self.state.mkdir(parents=True)
        self.config_file.parent.mkdir(parents=True)
        self.home.mkdir()
        self.env = {
            'HOME': str(self.home), 'XDG_STATE_HOME': str(self.state.parent),
            'XDG_CONFIG_HOME': str(self.config_file.parent.parent),
        }
        environment = patch.dict(os.environ, self.env)
        environment.start()
        self.addCleanup(environment.stop)
        # Sólo test_espera_corte.py espera un corte que falta: en las demás, el pedido sale en el primer intento.
        impatient = patch.multiple(pool, CUT_WAIT=0, CUT_WAIT_NO_QUEUE=0)
        impatient.start()
        self.addCleanup(impatient.stop)
        self.config = {
            'version': 1, 'org': 'org-prueba', 'llavero': 'servicio-prueba',
            'prohibidos': [],
            'inactividad_min': 30, 'reserva_arranques': 100,
            'piso': {'horas_plan': 48, 'monedero_usd': 10}, 'vms': [],
        }
        self.api = Double(self.state)
        self.notices = []
        self.wake_jobs = []
        self.probe_replies = {}
        self.probe_calls = []
        self.add_vm()

    def fake_probe(self, argv, timeout):
        self.probe_calls.append((argv, timeout))
        reply = self.probe_replies.get(argv[argv.index('--vm') + 1], HEALTHY)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def enable_probe(self, mode='activa'):
        self.config['sondas'] = {REPO: {'modo': mode, 'sondar': PROBE_COMMAND, 'plazo_s': 150}}

    def probed_vms(self):
        return [argv[argv.index('--vm') + 1] for argv, _ in self.probe_calls]

    def probe_events(self, name=NAME):
        return [item for item in self.journal(name) if item['evento'] == 'sonda']

    def sicken(self, cause='docker-sin-respuesta', name=NAME):
        self.probe_replies[name] = sick_reply(cause)
        self.assert_unavailable('enferma', *self.args('sondeo', 'contract', '--candidatas', name))
        del self.probe_replies[name]
        self.probe_calls.clear()

    def add_vm(self, name=NAME, identifier=FAKE_ID, *, apt=True, places=1,
               overrides=None, created=NOW, remote_state='ready'):
        declaration = {'nombre': name, 'repo': REPO, 'tipo': 'large', 'lugares': places,
                       'limite_clase': {'e2e': 1}, **(overrides or {})}
        self.config['vms'].append(declaration)
        folder = pool.private_dir(self.state / 'vms' / name)
        pool.atomic_json(folder / 'registro.json', {
            'nombre': name, 'id': identifier, 'repo': declaration['repo'],
            'tipo': declaration['tipo'], 'preparada_en': pool.stamp(created),
            'revision_runner': 'rev-vieja', 'cpu_robada_pct': 1, 'apta': apt,
        })
        self.api.sandbox(identifier, name=name, state=remote_state, createdAt=pool.stamp(created))

    def save(self):
        pool.atomic_json(self.config_file, self.config)

    def run_cli(self, *args, factory=None, wake_launcher=None):
        self.save()
        stdout, stderr = io.StringIO(), io.StringIO()
        if wake_launcher is None:
            wake_launcher = lambda repo, _: self.wake_jobs.append(repo)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = pool.main(args, boat_factory=factory or self.api.factory,
                                 now=lambda: self.api.now, sleep=self.api.sleep, notify=self.notices.append,
                                 wake_launcher=wake_launcher, probe_runner=self.fake_probe)
            except SystemExit as error:
                code = error.code
        return code, stdout.getvalue(), stderr.getvalue()

    def args(self, run='corrida', kind='contract', *extra):
        return 'pedir', '--repo', REPO, '--corrida', run, '--clase', kind, *extra

    def get_lease(self, *args):
        return self.get_grant(*args)['arriendo']

    def get_grant(self, *args):
        code, output, stderr = self.run_cli(*self.args(*args))
        self.assertEqual(code, 0, stderr)
        return json.loads(output)

    def assert_unavailable(self, cause, *args, **kwargs):
        code, output, stderr = self.run_cli(*args, **kwargs)
        self.assertEqual(code, 75, stderr)
        self.assertFalse(output)
        self.assertTrue(stderr.startswith(f'boat-pool: {cause}: '), stderr)

    def start_worker(self, *args, mode='worker', start_new_session=False):
        self.save()
        process = subprocess.Popen(
            [sys.executable, '-IB', __file__, mode, *args], start_new_session=start_new_session,
            env={**os.environ, **self.env}, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

        def cleanup():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

        self.addCleanup(cleanup)
        return process

    def queue(self, run):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            for path in (self.state / 'espera').glob('*.json'):
                try:
                    if pool.read_json(path)['corrida'] == run:
                        return
                except FileNotFoundError:
                    pass
            time.sleep(0.02)
        self.fail('no llegó a la fila: ' + run)

    def result(self, process, expected):
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, expected, stderr)
        return stdout

    def journal(self, name=NAME):
        return pool.events(self.state / 'vms' / name / 'eventos.jsonl')

    def writes(self):
        return [call for call in self.api.calls if call[0] in ('POST', 'PATCH')]

    def usage_calls(self):
        return [route for method, route, _ in self.api.calls if method == 'GET' and '/usage?' in route]

class Harness(PoolFixture):
    def setUp(self):
        super().setUp()
        provider = patch.object(authority, 'Authority', CoveredProvider)
        provider.start()
        self.addCleanup(provider.stop)

    def test_solo_un_lugar_con_dos_procesos(self):
        requests = [self.start_worker(*self.args(run, 'contract', '--esperar', '1'))
                    for run in ('primera', 'segunda')]
        outputs = [process.communicate(timeout=8) for process in requests]
        self.assertCountEqual([process.returncode for process in requests], [0, 75], outputs)
        self.assertEqual(sum(event['evento'] == 'concedido' for event in self.journal()), 1)

    def test_prioridad_tren_y_fifo(self):
        original = self.get_lease()
        jobs = []
        for name, priority in (('suite', 'suite'), ('tren-viejo', 'tren'), ('tren-nuevo', 'tren')):
            process = self.start_worker(*self.args(name, 'contract', '--esperar', '8', '--prioridad', priority))
            jobs.append(process)
            self.queue(name)
        self.assertEqual(self.run_cli('soltar', original)[0], 0)
        for process in (jobs[1], jobs[2], jobs[0]):
            output = self.result(process, 0)
            self.assertEqual(self.run_cli('soltar', json.loads(output)['arriendo'])[0], 0)
        delivered = [item['corrida'] for item in self.journal() if item['evento'] == 'concedido']
        self.assertEqual(delivered, ['corrida', 'tren-viejo', 'tren-nuevo', 'suite'])

    def test_turno_muerto_no_bloquea(self):
        lease = self.get_lease()
        process = self.start_worker(*self.args('muerto', 'contract', '--esperar', '5', '--prioridad', 'tren'))
        self.queue('muerto')
        process.kill()
        process.communicate(timeout=5)
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        self.get_lease('vivo')

    def test_q1_un_turno_no_bloquea_una_vm_que_ya_descarto(self):
        other = 'vm-ocupada'
        self.add_vm(other, fake_id('efgh2345'))
        self.config['vms'].reverse()
        busy_lease = self.get_lease('ocupante')
        self.config['vms'].reverse()
        transport = self.api.transport
        timed_out = False
        outcomes = []
        watch_writes = []

        def intermittent_transport(method, route, headers, body, timeout):
            nonlocal timed_out
            if (not timed_out and method == 'GET'
                    and parse_qs(urlsplit(route).query).get('name') == [NAME]):
                timed_out = True
                raise TimeoutError('primer GET de identidad agotó el tiempo')
            return transport(method, route, headers, body, timeout)

        def allow_second_turn(_):
            self.assertFalse(outcomes, 'el primer turno debe obtener la VM liberada')
            queued, = (self.state / 'espera').glob('*.json')
            self.assertEqual(pool.read_json(queued)['corrida'], 'tren-en-espera')
            self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['state'], 'ready')
            self.assertFalse(list((self.state / 'vms' / NAME / 'arriendos').glob('*.json')))
            self.api.sandbox(FAKE_ID, archiveAfter=pool.stamp(NOW + 3600))
            self.api.calls.clear()
            self.assertEqual(self.run_cli('vigilar')[0], 0)
            watch_writes.extend(self.writes())
            code, output, stderr = self.run_cli(
                *self.args('suite-segunda', 'contract', '--prioridad', 'suite', '--esperar', '0'))
            outcomes.append((code, json.loads(output)['vm'] if output else None, stderr.strip()))
            self.assertEqual(self.run_cli('soltar', busy_lease)[0], 0)

        with patch.object(self.api, 'transport', side_effect=intermittent_transport), \
                patch.object(self.api, 'sleep', side_effect=allow_second_turn):
            code, output, stderr = self.run_cli(
                *self.args('tren-en-espera', 'contract', '--prioridad', 'tren', '--esperar', '1800'))
        self.assertTrue(timed_out)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['vm'], other)
        with self.subTest(comprobacion='concesión'):
            self.assertEqual(outcomes, [(0, NAME, '')])
        with self.subTest(comprobacion='renovación'):
            self.assertEqual(watch_writes, [])

    def test_q2_pid_reutilizado_no_mantiene_viva_la_vm(self):
        queue = pool.private_dir(self.state / 'espera')
        since = NOW - 86400
        expired = {
            'turno': 'f' * 32, 'repo': REPO, 'corrida': 'proceso-terminado',
            'clase': 'contract', 'vm': None, 'prioridad': 'tren',
            'desde': pool.stamp(since), 'vence': pool.stamp(since + 1800 + pool.LOCK_WAIT),
            'orden': int(since) * 10**9, 'host': pool.socket.gethostname(), 'pid': os.getpid(),
        }
        legacy = dict(expired, turno='e' * 32, corrida='version-anterior')
        del legacy['vence']
        for turn in (expired, legacy):
            pool.atomic_json(queue / (turn['turno'] + '.json'), turn)
        initial_deadline = pool.read_json(self.api.path)[FAKE_ID]['archiveAfter']

        for cycle in range(1, 33):
            self.api.now = NOW + cycle * 300
            self.assertEqual(self.run_cli('vigilar')[0], 0)

        sandbox = pool.read_json(self.api.path)[FAKE_ID]
        with self.subTest(comprobacion='fila'):
            self.assertEqual(list(queue.glob('*.json')), [])
        with self.subTest(comprobacion='apagado'):
            self.assertEqual(sandbox['state'], 'archived')
            self.assertEqual(sandbox['archiveAfter'], initial_deadline)
        with self.subTest(comprobacion='escrituras'):
            self.assertEqual(self.writes(), [('POST', f'/sandboxes/{FAKE_ID}/stop', None)])

    def test_limite_por_clase_y_latido(self):
        self.config['vms'][0]['lugares'] = 2
        lease = self.get_lease('primera', 'e2e')
        self.assertEqual(self.run_cli(*self.args('segunda', 'e2e'))[0], 75)
        self.get_lease('tercera', 'contract')
        self.api.now += 10
        self.assertEqual(self.run_cli('latido', lease, '--ttl', '3600')[0], 0)
        data = pool.read_json(self.state / 'vms' / NAME / 'arriendos' / (lease + '.json'))
        self.assertEqual(pool.epoch(data['vence']), self.api.now + 3600)

    def test_pedir_reparte_dos_corridas_entre_vms(self):
        self.config['vms'][0]['lugares'] = 2
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), places=2)
        self.assertEqual(self.get_grant('primera')['vm'], NAME)
        self.assertEqual(self.get_grant('segunda')['vm'], other)

    def test_pedir_limita_candidatas_y_ordena_por_carga_dentro_de_la_lista(self):
        self.config['vms'][0]['lugares'] = 3
        other = 'vm-otra'
        self.get_lease('ocupante')
        self.add_vm(other, fake_id('efgh2345'), places=3)

        self.assertEqual(self.get_grant('limitada', 'contract', '--candidatas', NAME)['vm'], NAME)
        self.assertEqual(self.get_grant('ambas', 'contract', '--candidatas', f'{NAME},{other}')['vm'], other)

    def test_pedir_rechaza_candidatas_invalidas(self):
        other = 'vm-ajena'
        self.add_vm(other, fake_id('efgh2345'), overrides={'repo': 'otro/proyecto'})
        for names, options, message in (
            (f'{NAME},vm-desconocida', ('contract',), 'VM fuera del pool'),
            (f'{NAME},{other}', ('contract',), 'pertenece a otro repositorio'),
            (NAME, ('preparar', '--vm', NAME), 'no se admite con la clase preparar'),
            (f'{NAME},', ('contract',), 'argumentos del pool inválidos'),
            (f'{NAME},vm\ninválida', ('contract',), 'argumentos del pool inválidos'),
        ):
            with self.subTest(names=names, options=options):
                code, output, stderr = self.run_cli(*self.args('suite', *options, '--candidatas', names))
                self.assertEqual(code, 64, stderr)
                self.assertIn(message, stderr)
                self.assertFalse(output)
        self.assertFalse(self.api.calls)

    def test_pedir_espera_y_vence_si_la_unica_candidata_esta_llena(self):
        self.get_lease('ocupante')
        self.add_vm('vm-otra', fake_id('efgh2345'))
        self.api.calls.clear()

        def advance_clock(seconds):
            self.api.now += seconds

        with patch.object(pool.time, 'monotonic', side_effect=lambda: self.api.now - NOW), \
                patch.object(self.api, 'sleep', side_effect=advance_clock):
            self.assert_unavailable(
                'sin_lugar', *self.args('limitada', 'contract', '--candidatas', NAME, '--esperar', '0.25'))
        self.assertEqual(self.api.now, NOW + 0.25)
        self.assertFalse(self.api.calls)

    def test_turno_con_candidatas_no_bloquea_una_vm_fuera_de_su_lista(self):
        token = self.get_lease('ocupante')
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'))
        restricted = self.start_worker(
            *self.args('tren', 'contract', '--candidatas', NAME, '--prioridad', 'tren', '--esperar', '8'))
        self.queue('tren')

        self.assertEqual(self.get_grant('suite', 'contract', '--prioridad', 'suite')['vm'], other)
        self.assertIsNone(restricted.poll())
        self.assertEqual(self.run_cli('soltar', token)[0], 0)
        self.assertEqual(json.loads(self.result(restricted, 0))['vm'], NAME)

    def test_pedir_no_prueba_vm_fuera_de_la_lista_si_rechaza_el_arranque(self):
        self.add_vm('vm-otra', fake_id('efgh2345'))
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.limits['starts']['day']['remaining'] = 0

        self.assert_unavailable('puerta', *self.args('limitada', 'contract', '--candidatas', NAME))
        self.assertFalse(self.journal('vm-otra'))

    def test_contract_elige_otra_vm_si_una_e2e_ocupa_un_lugar(self):
        self.config['vms'][0].update(lugares=2, peso_clase={'contract': 2})
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), places=2,
                    overrides={'peso_clase': {'contract': 2}})
        self.assertEqual(self.get_grant('fragmento', 'e2e')['vm'], NAME)
        code, _, stderr = self.run_cli('apagar', other)
        self.assertEqual(code, 0, stderr)

        self.assertEqual(self.get_grant('contrato')['vm'], other)

    def test_ejemplo_declara_el_peso_en_las_dos_vms_de_jale(self):
        example_path = Path(pool.__file__).with_name('pool.example.json')
        first, second = json.loads(example_path.read_text())['vms'][:2]
        for declaration in (first, second):
            declaration.pop('nombre')
            declaration.pop('repo')
        self.config['vms'][0].update(first)
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), overrides=second)
        code, _, stderr = self.run_cli('apagar', NAME)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.get_grant('contrato')['vm'], other)

        self.assertEqual(self.get_grant('fragmento', 'e2e')['vm'], NAME)

    def test_e2e_agota_la_espera_con_una_contract_en_cada_vm(self):
        self.config['vms'][0].update(lugares=2, peso_clase={'contract': 2})
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), places=2,
                    overrides={'peso_clase': {'contract': 2}})
        self.assertEqual(self.get_grant('primera')['vm'], NAME)
        self.assertEqual(self.get_grant('segunda')['vm'], other)

        def advance_clock(seconds):
            self.api.now += seconds

        with patch.object(pool.time, 'monotonic', side_effect=lambda: self.api.now - NOW), \
                patch.object(self.api, 'sleep', side_effect=advance_clock):
            self.assert_unavailable('sin_lugar', *self.args('fragmento', 'e2e', '--esperar', '0.25'))
        self.assertEqual(self.api.now, NOW + 0.25)

    def reservation_vms(self):
        self.config['vms'][0].update(RESERVATION_VM)
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), overrides=RESERVATION_VM)
        return other

    def reserve(self, batch='lote', classes='contract,e2e', ttl='900'):
        code, _, stderr = self.run_cli('reservar', '--repo', REPO, '--lote', batch,
                                       '--clases', classes, '--ttl', ttl)
        self.assertEqual(code, 0, stderr)

    def test_reserva_nueva_lanza_despertar_sin_esperar_el_arranque(self):
        self.api.sandbox(FAKE_ID, state='archived')

        def spawn(command, *, start_new_session, stdin, stdout, stderr, cwd):
            self.assertEqual(command[:-3], [sys.executable, '-IB', str(ROOT / 'boat-pool')])
            self.assertEqual(command[-3:], ['despertar', '--repo', REPO])
            self.assertTrue(start_new_session)
            self.assertEqual(cwd, '/')
            self.assertEqual((stdin, stdout), (subprocess.DEVNULL, subprocess.DEVNULL))
            stderr.write(b'error del proceso de prueba\n')
            with pool.lock(self.state / 'espera.lock', wait=False) as acquired:
                self.assertTrue(acquired)
                reserved, = pool.events(self.state / 'eventos.jsonl')
                self.assertEqual(reserved['evento'], 'reservado')
            return object()

        with patch.object(pool.subprocess, 'Popen', side_effect=spawn) as launch:
            code, _, stderr = self.run_cli('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e',
                                           '--ttl', '900', wake_launcher=pool.launch_wake)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(launch.call_count, 1)
        self.assertEqual((self.state / 'launchd.err.log').read_text(), 'error del proceso de prueba\n')
        self.assertFalse(self.api.calls)
        self.assertEqual(self.api.sleeps, 0)

        self.assertEqual(self.run_cli(*launch.call_args[0][0][-3:])[0], 0)
        self.assertEqual(self.resume_posts(), [('/sandboxes/' + FAKE_ID + '/resume',
                                               {'noEnv': True, 'type': 'large', 'ttlSeconds': 9000})])
        self.assertEqual(self.api.sleeps, 1)
        self.assertIn('arranque', [item['evento'] for item in self.journal()])

    def test_reservar_distingue_fallo_de_lanzamiento_y_conserva_la_reserva(self):
        with patch.object(pool.subprocess, 'Popen', side_effect=OSError):
            code, _, stderr = self.run_cli('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e',
                                           '--ttl', '900', wake_launcher=pool.launch_wake)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, 'boat-pool: lanzamiento: no se pudo lanzar despertar\n')
        self.assertEqual([event['evento'] for event in pool.events(self.state / 'eventos.jsonl')], ['reservado'])

    def test_despertar_termina_tras_term_al_grupo_del_padre(self):
        self.api.sandbox(FAKE_ID, state='archived')
        # El lanzador usa su Popen real. Este ejecutable inyecta el Boat falso en el hijo.
        (self.state / 'boat-pool').symlink_to(Path(__file__).resolve())
        parent = self.start_worker('reservar', '--repo', REPO, '--lote', 'lote',
                                   '--clases', 'e2e', '--ttl', '900',
                                   mode='padre-launchd', start_new_session=True)
        wait_for_marker(self.state / 'padre-listo')
        wait_for_marker(self.state / 'hijo-listo')

        os.killpg(parent.pid, signal.SIGTERM)
        self.result(parent, -signal.SIGTERM)
        (self.state / 'continuar-despertar').touch()

        finished = self.state / 'despertar-terminado.json'
        wait_for_marker(finished)
        self.assertEqual(pool.read_json(finished), 0)
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['state'], 'ready')
        self.assertIn('arranque', [item['evento'] for item in self.journal()])

    def test_renovar_lote_no_lanza_otro_despertar(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='e2e')
        self.api.now += 60
        self.reserve(classes='e2e', ttl='1800')

        self.assertEqual(self.wake_jobs, [REPO])
        reserved, renewed = pool.events(self.state / 'eventos.jsonl')
        self.assertEqual((reserved['evento'], renewed['evento']), ('reservado', 'reservado'))
        self.assertEqual(renewed['vence'], pool.stamp(NOW + 1860))
        self.assertFalse(self.api.calls)

    def test_reservar_mismo_lote_durante_el_primer_lanzamiento_no_duplica_despertar(self):
        args = ('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e', '--ttl', '900')

        def launch(repo, _):
            self.wake_jobs.append(repo)
            if len(self.wake_jobs) == 1:
                self.assertEqual(self.run_cli(*args, wake_launcher=launch)[0], 0)

        self.assertEqual(self.run_cli(*args, wake_launcher=launch)[0], 0)
        self.assertEqual(self.wake_jobs, [REPO])
        self.assertEqual([event['evento'] for event in pool.events(self.state / 'eventos.jsonl')],
                         ['reservado', 'reservado'])

    def test_reserva_de_relevo_no_despierta(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.assertEqual(self.run_cli('reservar', '--repo', REPO, '--lote', 'relevo', '--clases', 'e2e',
                                      '--vence', str(NOW + 900))[0], 0)
        self.assertFalse(self.wake_jobs)
        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertFalse(self.api.calls)

    def test_despertar_solo_reanuda_vms_aptas_del_repo_y_clase(self):
        other_repo = 'ejemplo/otro'
        self.api.sandbox(FAKE_ID, state='archived')
        self.add_vm('vm-otro-repo', fake_id('efgh2345'), remote_state='archived',
                    overrides={'repo': other_repo})
        self.add_vm('vm-clase-cerrada', fake_id('nprt2345'), remote_state='archived',
                    overrides={'limite_clase': {'e2e': 0}})
        self.add_vm('vm-no-apta', fake_id('zyxw2345'), remote_state='archived', apt=False)
        self.reserve(classes='e2e')

        self.assertEqual(self.run_cli('despertar', '--repo', other_repo)[0], 0)
        self.assertFalse(self.api.calls)
        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertEqual([route for route, _ in self.resume_posts()], ['/sandboxes/' + FAKE_ID + '/resume'])

    def test_despertar_cubre_contract_sin_limite_de_clase_declarado(self):
        del self.config['vms'][0]['limite_clase']
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='contract')

        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertEqual([route for route, _ in self.resume_posts()], ['/sandboxes/' + FAKE_ID + '/resume'])

    def test_despertar_envia_ambos_resume_antes_del_primer_ready(self):
        other = fake_id('efgh2345')
        self.add_vm('vm-otra', other, remote_state='archived')
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='e2e')
        finish_resume = self.api.sleep

        def check_before_ready():
            self.assertCountEqual([route for route, _ in self.resume_posts()],
                                  ['/sandboxes/' + identifier + '/resume' for identifier in (FAKE_ID, other)])
            vms = pool.read_json(self.api.path)
            self.assertEqual([vms[identifier]['state'] for identifier in (FAKE_ID, other)],
                             ['provisioning', 'provisioning'])

        starting = Barrier(2, action=check_before_ready, timeout=5)

        def wait_for_both_resumes(seconds):
            starting.wait()
            finish_resume(seconds)

        with patch.object(self.api, 'sleep', side_effect=wait_for_both_resumes):
            self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertTrue(all('arranque' in [event['evento'] for event in self.journal(name)]
                            for name in (NAME, 'vm-otra')))

    def test_despertar_rechaza_datos_invalidos_por_vm_y_reanuda_la_sana(self):
        bad = {FAKE_ID: ValueError, fake_id('efgh2345'): TypeError, fake_id('kmnp2345'): OverflowError}
        self.api.sandbox(FAKE_ID, state='archived')
        self.add_vm('vm-tipo-invalido', fake_id('efgh2345'), remote_state='archived')
        self.add_vm('vm-desbordada', fake_id('kmnp2345'), remote_state='archived')
        healthy = fake_id('nprt2345')
        self.add_vm('vm-sana', healthy, remote_state='archived')
        self.reserve(classes='e2e')

        def factory(org, service):
            boat = self.api.factory(org, service)
            sandbox = boat.sandbox

            def sandbox_info(identifier):
                if identifier in bad:
                    raise bad[identifier]('payload inválido de prueba')
                return sandbox(identifier)

            boat.sandbox = sandbox_info
            return boat

        code, _, stderr = self.run_cli('despertar', '--repo', REPO, factory=factory)
        self.assertEqual(code, 75, stderr)
        self.assertEqual(stderr.count('boat-pool: api: datos de Boat inválidos'), 3)
        self.assertEqual([route for route, _ in self.resume_posts()], ['/sandboxes/' + healthy + '/resume'])
        for name in (NAME, 'vm-tipo-invalido', 'vm-desbordada'):
            self.assertEqual([item['motivo'] for item in self.journal(name)], ['datos de Boat inválidos'])

    def test_despertar_respeta_las_puertas_de_gasto(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='e2e')

        for category, key in (('planIncluded', 'vmHoursRemaining'), ('wallet', 'balanceDollars')):
            with self.subTest(category=category), patch.dict(self.api.limits[category], {key: 0}):
                self.assert_unavailable('puerta', 'despertar', '--repo', REPO)
        self.assertFalse(self.resume_posts())
        self.assertEqual([item['puerta'] for item in self.journal() if 'puerta' in item],
                         ['horas_plan', 'monedero_usd'])

    def test_despertar_omite_lote_vencido_antes_de_ejecutarse(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='e2e', ttl='300')
        self.api.now += 300

        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertFalse(self.api.calls)
        self.assertEqual([item['evento'] for item in pool.events(self.state / 'eventos.jsonl')],
                         ['reservado', 'reserva-vencida'])

    def test_despertar_espera_el_apagado_en_curso_antes_de_reanudar(self):
        self.api.sandbox(FAKE_ID, state='archiving')
        self.reserve(classes='e2e')
        pool.atomic_json(self.state / 'vms' / NAME / 'operacion.json', {
            'id': 'apagado-previo', 'sandbox_id': FAKE_ID, 'accion': 'stop', 'desde': pool.stamp(NOW),
        })

        def finish_stop():
            self.assertFalse(self.resume_posts())
            self.api.sandbox(FAKE_ID, state='archived')

        with self.resume_clock({1: finish_stop, 2: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
            self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertEqual(len(self.resume_posts()), 1)
        self.assertEqual(self.api.now, NOW + 2)

    def test_despertar_observa_stop_cumplido_y_reanuda_en_la_misma_pasada(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='e2e')
        pool.atomic_json(self.state / 'vms' / NAME / 'operacion.json', {
            'id': 'apagado-previo', 'sandbox_id': FAKE_ID, 'accion': 'stop', 'desde': pool.stamp(NOW),
        })

        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertEqual([route for route, _ in self.resume_posts()], ['/sandboxes/' + FAKE_ID + '/resume'])
        self.assertEqual([item['evento'] for item in self.journal()], ['registro', 'apagada', 'arranque'])

    def test_despertar_omite_resume_si_la_pausa_libera_el_lote_en_plena_espera(self):
        self.api.sandbox(FAKE_ID, state='archiving')
        self.reserve(classes='e2e')

        def release_during_stop():
            self.assertEqual(self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'lote')[0], 0)
            self.api.sandbox(FAKE_ID, state='archived')

        with self.resume_clock({1: release_during_stop,
                                2: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
            self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertFalse(self.writes())
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['state'], 'archived')

    def test_despertar_con_otro_despertar_del_repo_sale_sin_consultar_boat(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='e2e')
        finish_resume = self.api.sleep

        def check_competing_wake(seconds):
            # La primera ejecución ya tomó su lista y sigue esperando la VM original.
            self.add_vm('vm-otra', fake_id('efgh2345'))
            calls = self.api.calls.copy()
            self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
            self.assertEqual(self.api.calls, calls)
            finish_resume(seconds)

        with patch.object(self.api, 'sleep', side_effect=check_competing_wake) as sleep:
            self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(len(self.resume_posts()), 1)

    def test_despertar_salta_la_vm_con_candado_y_reanuda_la_siguiente(self):
        self.api.sandbox(FAKE_ID, state='archived')
        other = fake_id('efgh2345')
        self.add_vm('vm-otra', other, remote_state='archived')
        self.reserve(classes='e2e')

        with pool.lock(self.state / 'vms' / NAME / 'lock'):
            self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertEqual([route for route, _ in self.resume_posts()], ['/sandboxes/' + other + '/resume'])
        self.assertFalse(self.journal())
        self.assertFalse(any(FAKE_ID in route or NAME in route for _, route, _ in self.api.calls))

    def test_despertar_no_toca_vm_con_arriendo_vivo(self):
        self.get_lease('medicion', 'contract')
        self.reserve(classes='e2e')
        self.api.sandbox(FAKE_ID, state='archived')
        journal = self.journal()
        self.api.calls.clear()

        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertFalse(self.api.calls)
        self.assertEqual(self.journal(), journal)

    def test_despertar_no_toca_vm_con_turno_que_acepta(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='e2e')
        queue = pool.private_dir(self.state / 'espera')
        pool.atomic_json(queue / 'preparacion.json', {
            'turno': 'preparacion', 'repo': REPO, 'corrida': 'alinear', 'clase': 'preparar',
            'prioridad': 'preparar', 'vm': NAME, 'host': socket.gethostname(),
            'pid': os.getpid(), 'orden': 0, 'vence': pool.stamp(NOW + 300),
        })

        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertFalse(self.api.calls)
        self.assertFalse(self.journal())

    def test_despertar_no_toca_vm_con_operacion_de_energia_pendiente(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.reserve(classes='e2e')
        marker = self.state / 'vms' / NAME / 'operacion.json'

        for action, credentials in (('stop', True), ('resume', False)):
            with self.subTest(action=action):
                operation = {'id': 'energia-previa', 'sandbox_id': FAKE_ID, 'accion': action,
                             'desde': pool.stamp(NOW), 'credenciales': credentials}
                pool.atomic_json(marker, operation)
                self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
                self.assertFalse(self.api.calls)
                self.assertFalse(self.journal())
                self.assertEqual(pool.read_json(marker), operation)

    def assert_reservation_blocked(self, *args):
        code, output, stderr = self.run_cli(*args)
        self.assertEqual(code, 75, stderr)
        self.assertFalse(output)
        self.assertTrue(stderr.startswith('boat-pool: sin_lugar: '), stderr)
        self.assertIn('reserva del tren', stderr)

    def test_sin_reserva_entra_una_e2e_ajena(self):
        self.reservation_vms()
        token = self.get_lease('e2e-ajena', 'e2e', '--prioridad', 'suite')
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        status = json.loads(output)
        self.assertEqual(status['reservas'], [])
        lease, = [lease for vm in status['vms'] for lease in vm['arriendos'] if lease['arriendo'] == token]
        self.assertEqual(lease['prioridad'], 'suite')

    def test_reserva_frena_una_e2e_ajena_hasta_vencer_su_espera(self):
        self.reservation_vms()
        self.reserve()
        for priority in ('suite', 'otra'):
            with self.subTest(priority=priority), self.resume_clock({}):
                started = self.api.now
                self.assert_reservation_blocked(*self.args(
                    'ajena', 'e2e', '--prioridad', priority, '--esperar', '0.5'))
                self.assertEqual(self.api.now, started + 0.5)
        self.assertFalse(self.api.calls)

    def test_reserva_permite_la_contract_y_la_e2e_del_tren(self):
        other = self.reservation_vms()
        self.reserve()
        contract = self.get_grant('tren-contract', 'contract', '--prioridad', 'tren')
        e2e = self.get_grant('tren-e2e', 'e2e', '--prioridad', 'tren')
        self.assertEqual({contract['vm'], e2e['vm']}, {NAME, other})

    def test_reserva_ya_cubierta_deja_otorgar_los_lugares_que_sobran(self):
        other = self.reservation_vms()
        third = 'vm-tercera'
        self.add_vm(third, fake_id('kmnp2345'), overrides=RESERVATION_VM)
        self.reserve()
        self.get_lease('tren-contract', 'contract', '--prioridad', 'tren', '--candidatas', NAME)
        self.get_lease('tren-e2e', 'e2e', '--prioridad', 'tren', '--candidatas', other)
        self.get_lease('filtrada-1', 'contract-filtrada', '--prioridad', 'suite', '--candidatas', third)
        self.get_lease('filtrada-2', 'contract-filtrada', '--prioridad', 'suite', '--candidatas', third)
        self.assert_unavailable('sin_lugar', *self.args(
            'filtrada-3', 'contract-filtrada', '--prioridad', 'suite', '--candidatas', third))

    def test_reserva_deja_entrar_una_e2e_ajena_con_una_tercera_vm(self):
        self.reservation_vms()
        third = 'vm-tercera'
        self.add_vm(third, fake_id('kmnp2345'), overrides=RESERVATION_VM)
        self.reserve()
        self.assertEqual(self.get_grant('ajena', 'e2e', '--prioridad', 'suite', '--candidatas', third)['vm'], third)

    def test_reserva_deja_compartir_vm_a_dos_clases_pendientes(self):
        other = self.reservation_vms()
        self.reserve(classes='contract-filtrada,e2e-filtrada')
        self.assertEqual(self.get_grant('ajena', 'e2e', '--prioridad', 'suite', '--candidatas', other)['vm'], other)

    def test_reserva_vencida_deja_entrar_al_turno_en_espera(self):
        self.reservation_vms()
        self.reserve(ttl='300')
        self.api.now = NOW + 299.75
        with self.resume_clock({}):
            self.get_lease('ajena', 'e2e', '--prioridad', 'suite', '--esperar', '1')
        self.assertEqual(self.api.now, NOW + 300)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [])
        self.assertEqual([event['evento'] for event in pool.events(self.state / 'eventos.jsonl')],
                         ['reservado', 'reserva-vencida'])

    def test_reserva_liberada_deja_entrar_al_turno_en_espera(self):
        self.reservation_vms()
        self.reserve()

        def release():
            code, _, stderr = self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'lote')
            self.assertEqual(code, 0, stderr)

        with self.resume_clock({0.25: release}):
            self.get_lease('ajena', 'e2e', '--prioridad', 'suite', '--esperar', '1')
        self.assertEqual(self.api.now, NOW + 0.25)

    def test_reserva_no_afecta_a_otro_repo(self):
        self.reservation_vms()
        other = 'otro/proyecto'
        name = 'vm-otro-repo'
        self.add_vm(name, fake_id('kmnp2345'), overrides={**RESERVATION_VM, 'repo': other})
        self.reserve()
        code, output, stderr = self.run_cli('pedir', '--repo', other, '--corrida', 'ajena',
                                            '--clase', 'e2e', '--prioridad', 'suite')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['vm'], name)

    def test_reserva_renueva_el_lote_y_liberarla_es_idempotente(self):
        self.reserve()
        self.api.now += 15
        self.reserve(classes='e2e', ttl='3600')
        expected = {'repo': REPO, 'lote': 'lote', 'clases': ['e2e'], 'vence': pool.stamp(NOW + 3615)}
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [expected])
        code, output, stderr = self.run_cli('estado')
        self.assertEqual(code, 0, stderr)
        self.assertIn(f"reserva\t{REPO}\tlote\te2e\t{expected['vence']}\n", output)

        for _ in range(2):
            code, _, stderr = self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'lote')
            self.assertEqual(code, 0, stderr)
            self.assertEqual(pool.read_json(self.state / 'reservas.json')['reservas'], [])
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [])
        self.assertEqual([event['evento'] for event in pool.events(self.state / 'eventos.jsonl')],
                         ['reservado', 'reservado', 'reserva-liberada'])

    def test_reserva_absoluta_conserva_el_vencimiento_al_repetirla(self):
        self.reservation_vms()
        until = NOW + 120.5
        args = ('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'contract,e2e',
                '--vence', str(until))
        self.assertEqual(self.run_cli(*args)[0], 0)
        self.api.now += 60
        self.assertEqual(self.run_cli(*args)[0], 0)
        events = list(pool.events(self.state / 'eventos.jsonl'))
        self.assertEqual([(e['evento'], e['vence']) for e in events],
                         [('reservado', pool.stamp(until))] * 2)
        self.api.now = until - 0.25
        self.assert_reservation_blocked(*self.args('ajena', 'e2e', '--prioridad', 'suite'))
        self.api.now = until
        self.get_lease('ajena', 'e2e', '--prioridad', 'suite')

    def test_reserva_absoluta_mantiene_el_tope_original_al_reintentar(self):
        args = ('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e',
                '--vence', str(NOW + 3660))
        self.assertEqual(self.run_cli(*args)[0], 0)
        self.api.now += 120
        self.assertEqual(self.run_cli(*args)[0], 0)
        events = list(pool.events(self.state / 'eventos.jsonl'))
        self.assertEqual([e['vence'] for e in events], [pool.stamp(NOW + 3600)] * 2)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [
            {'repo': REPO, 'lote': 'lote', 'clases': ['e2e'], 'vence': pool.stamp(NOW + 3600)}])

    def test_reserva_absoluta_no_se_extiende_con_un_epoch_posterior(self):
        args = ('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e', '--vence')
        self.assertEqual(self.run_cli(*args, str(NOW + 300))[0], 0)
        self.api.now = NOW + 120
        self.assertEqual(self.run_cli(*args, str(NOW + 420))[0], 0)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual([r['vence'] for r in json.loads(output)['reservas']], [pool.stamp(NOW + 300)])

    def test_reserva_absoluta_se_recorta_con_un_epoch_anterior(self):
        args = ('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e', '--vence')
        self.assertEqual(self.run_cli(*args, str(NOW + 420))[0], 0)
        self.api.now = NOW + 120
        self.assertEqual(self.run_cli(*args, str(NOW + 300))[0], 0)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual([r['vence'] for r in json.loads(output)['reservas']], [pool.stamp(NOW + 300)])

    def test_ttl_renueva_una_reserva_absoluta(self):
        self.assertEqual(self.run_cli('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e',
                                      '--vence', str(NOW + 300))[0], 0)
        self.api.now = NOW + 120
        self.reserve(ttl='1800')
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [
            {'repo': REPO, 'lote': 'lote', 'clases': ['contract', 'e2e'],
             'vence': pool.stamp(NOW + 1920)}])

    def test_reserva_absoluta_liberada_no_se_recrea_con_vence(self):
        self.reservation_vms()
        args = ('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'contract,e2e', '--vence')
        until = NOW + 300
        self.assertEqual(self.run_cli(*args, str(until))[0], 0)
        self.api.now = NOW + 120
        for _ in range(2):
            self.assertEqual(self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'lote')[0], 0)
        stored = pool.read_json(self.state / 'reservas.json')['reservas']
        self.assertEqual([r for r in stored if pool.epoch(r['vence']) > self.api.now], [])
        self.assertEqual(self.run_cli(*args, str(NOW + 420))[0], 0)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [])
        self.get_lease('ajena', 'e2e', '--prioridad', 'suite')
        self.api.now = until
        self.assertEqual(self.run_cli('estado', '--json')[0], 0)
        events = list(pool.events(self.state / 'eventos.jsonl'))
        self.assertEqual([(e['evento'], e['vence']) for e in events],
                         [('reservado', pool.stamp(until)), ('reserva-liberada', pool.stamp(until))])

    def test_ttl_reemplaza_una_reserva_absoluta_liberada(self):
        self.assertEqual(self.run_cli('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e',
                                      '--vence', str(NOW + 300))[0], 0)
        self.api.now = NOW + 120
        self.assertEqual(self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'lote')[0], 0)
        self.reserve(ttl='1800')
        self.assertEqual(self.wake_jobs, [REPO])
        expected = {'repo': REPO, 'lote': 'lote', 'clases': ['contract', 'e2e'],
                    'vence': pool.stamp(NOW + 1920)}
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [expected])
        self.assertEqual(pool.read_json(self.state / 'reservas.json')['reservas'], [expected])

    def test_marca_de_reserva_absoluta_liberada_caduca_a_las_3600_s(self):
        args = ('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e', '--vence')
        until = NOW + 300
        self.assertEqual(self.run_cli(*args, str(until))[0], 0)
        released = NOW + 120
        self.api.now = released
        self.assertEqual(self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'lote')[0], 0)
        path = self.state / 'reservas.json'
        self.api.now = released + 3599.75
        self.assertEqual(self.run_cli(*args, str(until + 4000))[0], 0)
        mark, = pool.read_json(path)['reservas']
        self.assertTrue(mark['vencida'])
        self.assertEqual(mark['vence'], pool.stamp(released))

        self.api.now = released + 3600
        self.assertEqual(self.run_cli('estado', '--json')[0], 0)
        self.assertEqual(pool.read_json(path)['reservas'], [])
        self.assertEqual(self.run_cli(*args, str(until + 4000))[0], 0)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [
            {'repo': REPO, 'lote': 'lote', 'clases': ['e2e'], 'vence': pool.stamp(until + 4000)}])

    def test_reserva_absoluta_vencida_libera_solo_su_lote(self):
        self.reserve()
        self.reserve('otro-lote')
        for until in (NOW, NOW - 1):
            self.assertEqual(self.run_cli('reservar', '--repo', REPO, '--lote', 'lote',
                                          '--clases', 'e2e', '--vence', str(until))[0], 0)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual([r['lote'] for r in json.loads(output)['reservas']], ['otro-lote'])
        self.assertEqual([(e['evento'], e['lote']) for e in pool.events(self.state / 'eventos.jsonl')],
                         [('reservado', 'lote'), ('reservado', 'otro-lote'), ('reserva-liberada', 'lote')])

    def test_reserva_rechaza_argumentos_invalidos(self):
        for flag, value in (('--repo', 'otro/proyecto'), ('--repo', '\t'), ('--lote', '\nlote'),
                            ('--clases', 'preparar'), ('--clases', 'e2e,contract,e2e'),
                            ('--clases', 'contract,'), ('--clases', 'e2e,\t'),
                            ('--ttl', '299'), ('--ttl', '3601'), ('--ttl', 'nan')):
            with self.subTest(flag=flag, value=value):
                options = {'--repo': REPO, '--lote': 'lote', '--clases': 'contract,e2e', '--ttl': '900'}
                options[flag] = value
                args = [part for pair in options.items() for part in pair]
                self.assertEqual(self.run_cli('reservar', *args)[0], 64)
        args = ('reservar', '--repo', REPO, '--lote', 'lote', '--clases', 'e2e')
        for expiration in ((), ('--vence', 'nan'), ('--vence', 'inf'),
                           ('--ttl', '300', '--vence', str(NOW + 300))):
            with self.subTest(expiration=expiration):
                self.assertEqual(self.run_cli(*args, *expiration)[0], 64)
        self.assertEqual(self.run_cli('liberar-reserva', '--repo', REPO, '--lote', '\t')[0], 64)
        self.reserve()
        self.assertFalse(self.api.calls)

    def reservation_with_failing_resume(self):
        self.config['vms'][0].update(RESERVATION_VM)
        failing_id = fake_id('kmnp2345')
        self.add_vm('vm-caida', failing_id, overrides=RESERVATION_VM, remote_state='error')
        # El turno consulta una VM que arranca aunque la reserva la frene, y Boat la rechaza.
        pool.atomic_json(self.state / 'vms' / 'vm-caida' / 'operacion.json', {
            'id': 'reanudacion-local', 'sandbox_id': failing_id, 'accion': 'resume', 'desde': pool.stamp(NOW),
        })
        self.reserve()

    def test_reserva_conserva_su_motivo_aunque_otra_candidata_falle(self):
        self.reservation_with_failing_resume()
        take_vm = lambda: self.get_lease('tren-contract', 'contract', '--prioridad', 'tren', '--candidatas', NAME)
        with self.resume_clock({1: take_vm}):
            self.assert_reservation_blocked(*self.args('ajena', 'e2e', '--prioridad', 'suite', '--esperar', '2'))
        self.assertEqual([event['corrida'] for event in self.journal() if event['evento'] == 'concedido'],
                         ['tren-contract'])

    def test_reserva_no_oculta_el_error_si_fallan_todas_las_candidatas(self):
        self.reservation_with_failing_resume()

        def release_and_fail():
            self.assertEqual(self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'lote')[0], 0)
            self.api.sandbox(FAKE_ID, state='error')

        with self.resume_clock({1: release_and_fail}):
            self.assert_unavailable('api', *self.args('ajena', 'e2e', '--prioridad', 'suite', '--esperar', '5'))
        self.assertLess(self.api.now, NOW + 5)

    def test_reserva_cuenta_un_arriendo_sin_prioridad_como_ajeno(self):
        other = self.reservation_vms()
        token = self.get_lease('anterior', 'e2e', '--prioridad', 'tren', '--candidatas', NAME)
        path = self.state / 'vms' / NAME / 'arriendos' / (token + '.json')
        lease = pool.read_json(path)
        lease.pop('prioridad')
        pool.atomic_json(path, lease)
        self.reserve(classes='e2e')
        self.assert_reservation_blocked(*self.args('ajena', 'e2e', '--prioridad', 'suite', '--candidatas', other))

    def test_reservas_suman_pendientes_y_cuentan_dos_intentos_del_tren(self):
        other = self.reservation_vms()
        third = 'vm-tercera'
        self.add_vm(third, fake_id('kmnp2345'), overrides=RESERVATION_VM)
        self.reserve('lote-a', 'contract')
        self.reserve('lote-b', 'contract')
        self.get_lease('tren-1', 'contract', '--prioridad', 'tren', '--candidatas', NAME)
        spare = self.get_lease('ajena-1', 'e2e', '--prioridad', 'suite', '--candidatas', other)
        self.assert_reservation_blocked(*self.args('ajena-2', 'e2e', '--prioridad', 'suite', '--candidatas', third))
        self.assertEqual(self.run_cli('soltar', spare)[0], 0)
        self.get_lease('tren-2', 'contract', '--prioridad', 'tren', '--candidatas', other)
        self.get_lease('ajena-3', 'e2e', '--prioridad', 'suite', '--candidatas', third)

    def test_reserva_busca_otro_encaje_y_respeta_limites_de_clase(self):
        self.reservation_vms()
        self.config['vms'][1]['limite_clase'] = {'e2e': 0}
        third = 'vm-tercera'
        self.add_vm(third, fake_id('kmnp2345'), overrides=RESERVATION_VM)
        self.reserve()
        token = self.get_lease('ajena-tercera', 'contract', '--prioridad', 'suite', '--candidatas', third)
        self.assertEqual(self.run_cli('soltar', token)[0], 0)
        self.config['vms'][2]['limite_clase'] = {'e2e': 0}
        self.assert_reservation_blocked(*self.args('ajena-primera', 'contract', '--prioridad', 'suite',
                                                  '--candidatas', NAME))

    def reservation_that_never_fits(self):
        """`contract` y `e2e` sólo van en la segunda VM, y ahí no caben juntas."""
        other = self.reservation_vms()
        self.config['vms'][0]['limite_clase'] = {'contract': 0, 'e2e': 0}
        self.config['vms'][1].update(lugares=2, limite_clase={}, peso_clase={'contract': 2})
        self.reserve()
        return other

    def test_reserva_imposible_deja_pasar_donde_no_puede_usar_nada(self):
        self.reservation_that_never_fits()
        self.assertEqual(self.get_grant('ajena', 'lint', '--prioridad', 'otra')['vm'], NAME)

    def test_reserva_imposible_protege_la_vm_que_el_tren_puede_usar(self):
        other = self.reservation_that_never_fits()
        foreign = self.args('ajena', 'lint', '--prioridad', 'suite', '--candidatas', other)
        self.assert_reservation_blocked(*foreign)
        for first in ('e2e', 'contract'):
            with self.subTest(first=first):
                token = self.get_lease(f'tren-{first}', first, '--prioridad', 'tren')
                self.assertNotEqual(self.run_cli(*foreign)[0], 0)
                self.assertEqual(self.run_cli('soltar', token)[0], 0)

    def test_reserva_imposible_corre_las_clases_del_tren_una_tras_otra(self):
        other = self.reservation_that_never_fits()
        for first, second in (('contract', 'e2e'), ('e2e', 'contract')):
            with self.subTest(first=first):
                grant = self.get_grant(f'primera-{first}', first, '--prioridad', 'tren')
                self.assertEqual(grant['vm'], other)
                self.assert_unavailable('sin_lugar', *self.args(f'segunda-{second}', second, '--prioridad', 'tren'))
                self.assertEqual(self.run_cli('soltar', grant['arriendo'])[0], 0)
                grant = self.get_grant(f'segunda-{second}', second, '--prioridad', 'tren')
                self.assertEqual(grant['vm'], other)
                self.assertEqual(self.run_cli('soltar', grant['arriendo'])[0], 0)

    def test_reserva_deja_preparar_la_vm_entera_y_se_conserva(self):
        self.reservation_vms()
        self.reserve()
        self.api.now += 1

        self.assertEqual(self.get_grant('alinear', 'preparar', '--vm', NAME)['vm'], NAME)
        self.assert_unavailable('sin_lugar', *self.args('tren', 'contract-filtrada', '--prioridad', 'tren',
                                                       '--candidatas', NAME))
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['reservas'], [
            {'repo': REPO, 'lote': 'lote', 'clases': ['contract', 'e2e'], 'vence': pool.stamp(NOW + 900)},
        ])

    def test_preparar_en_fila_con_reserva_espera_a_que_drene_su_vm(self):
        self.reservation_vms()
        train_args = ('contract-filtrada', '--prioridad', 'tren', '--candidatas', NAME)
        lease = self.get_lease('vigente', *train_args)
        self.reserve()

        def drain_vm():
            self.assert_unavailable('sin_lugar', *self.args('tren', *train_args))
            self.assertEqual(self.run_cli('soltar', lease)[0], 0)
            code, _, stderr = self.run_cli(*self.args('prep-segunda', 'preparar', '--vm', NAME))
            self.assertEqual(code, 75, stderr)
            self.assertEqual(stderr.strip(), 'boat-pool: sin_lugar: sin lugar al vencer la espera')

        with self.resume_clock({0.25: drain_vm}):
            grant = self.get_grant('prep-primera', 'preparar', '--vm', NAME, '--esperar', '0.5')
        self.assertEqual(grant['vm'], NAME)
        self.assertEqual(self.api.now, NOW + 0.25)

    def test_reserva_cuenta_una_vm_apagada_o_arrancando(self):
        other = self.reservation_vms()
        self.assertEqual(self.run_cli('apagar', NAME)[0], 0)
        self.reserve(classes='contract')
        for state in ('archived', 'resuming'):
            with self.subTest(state=state):
                if state == 'resuming':
                    self.api.sandbox(FAKE_ID, state=state)
                    self.mark_resume()
                with pool.lock(self.state / 'vms' / NAME / 'lock'):
                    token = self.get_lease('ajena', 'e2e', '--prioridad', 'suite', '--candidatas', other)
                self.assertEqual(self.run_cli('soltar', token)[0], 0)

    def test_reserva_frena_al_turno_que_ya_seguia_una_reanudacion(self):
        self.reservation_vms()
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        with self.resume_clock({1: self.reserve, 3: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
            self.assert_reservation_blocked(*self.args('ajena', 'e2e', '--prioridad', 'suite', '--candidatas', NAME))
        self.assertEqual(self.api.now, NOW + 3)
        self.assertEqual(len(self.resume_posts()), 1)
        self.assertNotIn('concedido', [event['evento'] for event in self.journal()])

    def test_reserva_serializa_concesiones_ajenas_en_vms_distintas(self):
        other = self.reservation_vms()
        self.reserve(classes='contract')
        renew = pool.Pool.try_renew_vm
        change = pool.VM.change_lease
        grants = []

        def interleave(instance, vm, info=None):
            if vm.name == NAME:
                with pool.lock(self.state / 'espera.lock', wait=False) as free:
                    self.assertTrue(free)
                grants.append(self.get_grant('segunda', 'contract', '--prioridad', 'suite', '--candidatas', other))
            return renew(instance, vm, info)

        def confirm_lock(vm, kind, when, lease):
            with pool.lock(self.state / 'espera.lock', wait=False) as free:
                self.assertFalse(free)
            return change(vm, kind, when, lease)

        with patch.object(pool.Pool, 'try_renew_vm', interleave), patch.object(pool.VM, 'change_lease', confirm_lock):
            self.assert_reservation_blocked(*self.args('primera', 'contract', '--prioridad', 'suite', '--candidatas', NAME))
        self.assertEqual([grant['vm'] for grant in grants], [other])
        self.assertNotIn('concedido', [event['evento'] for event in self.journal()])

    def test_reserva_cuenta_una_concesion_interrumpida_en_otra_vm(self):
        other = self.reservation_vms()
        self.reserve(classes='contract')
        path = self.state / 'vms' / NAME / 'arriendo-pendiente.json'
        token = '0' * 32
        pool.atomic_json(path, {
            'evento': {'evento': 'concedido', 'cambio': 'interrumpido', 'arriendo': token},
            'arriendo': {'arriendo': token, 'repo': REPO, 'clase': 'e2e', 'prioridad': 'suite',
                         'vence': pool.stamp(NOW + 900)},
        })
        self.assert_reservation_blocked(*self.args('ajena', 'e2e', '--prioridad', 'suite', '--candidatas', other))
        self.assertTrue(path.exists())

    def test_reserva_recupera_el_diario_sin_duplicar_eventos(self):
        path = self.state / 'reservas.json'
        write = pool.atomic_json

        def interrupt_cleanup(target, data):
            if target == path and 'eventos_pendientes' not in data:
                raise OSError('escritura interrumpida')
            write(target, data)

        with patch.object(pool, 'atomic_json', side_effect=interrupt_cleanup):
            code, _, stderr = self.run_cli('reservar', '--repo', REPO, '--lote', 'lote',
                                            '--clases', 'contract', '--ttl', '900')
        self.assertEqual(code, 75, stderr)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual([item['lote'] for item in json.loads(output)['reservas']], ['lote'])
        self.assertEqual([event['evento'] for event in pool.events(self.state / 'eventos.jsonl')], ['reservado'])
        self.assertNotIn('eventos_pendientes', pool.read_json(path))

    def test_estado_descuenta_el_peso_de_la_contract(self):
        self.config['vms'][0].update(lugares=2, peso_clase={'contract': 2})
        self.assertEqual(self.get_grant('contrato')['vm'], NAME)

        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['vms'][0]['lugares_libres'], 0)

    def test_sin_peso_clase_caben_dos_contracts_en_la_misma_vm(self):
        declaration = self.config['vms'][0]
        declaration.update(lugares=2, peso_clase={'contract': 2})
        self.assertEqual(self.get_grant('primera')['vm'], NAME)
        self.assert_unavailable('sin_lugar', *self.args('segunda'))

        del declaration['peso_clase']
        self.assertEqual(self.get_grant('segunda')['vm'], NAME)

    def test_rechaza_peso_clase_invalido(self):
        declaration = self.config['vms'][0]
        declaration['lugares'] = 2
        for weights in ({'contract': 0}, {'contract': 3}, {'contract': '2'},
                        {'contract': 2.0}, {'contract': True}, None):
            with self.subTest(peso_clase=weights):
                declaration['peso_clase'] = weights
                code, _, stderr = self.run_cli(*self.args())
                self.assertEqual(code, 64, stderr)

    def test_pedir_ordena_por_el_peso_de_los_arriendos(self):
        self.config['vms'][0].update(lugares=3, peso_clase={'contract': 2})
        self.assertEqual(self.get_grant('contrato')['vm'], NAME)
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), places=3)
        self.assertEqual(self.get_grant('fragmento', 'e2e')['vm'], other)

        self.assertEqual(self.get_grant('integracion', 'integracion')['vm'], other)

    def test_pedir_elige_la_primera_si_la_segunda_esta_llena(self):
        first = self.config['vms'].pop()
        first['lugares'] = 2
        self.add_vm('vm-otra', fake_id('efgh2345'), places=2)
        self.get_lease('ocupante-uno')
        self.get_lease('ocupante-dos')
        self.config['vms'].insert(0, first)
        self.assertEqual(self.get_grant('siguiente')['vm'], NAME)

    def test_pedir_desempata_por_orden_del_pool(self):
        self.config['vms'][0]['lugares'] = 2
        self.add_vm('vm-antes-alfabeticamente', fake_id('efgh2345'), places=2)
        self.assertEqual(self.get_grant()['vm'], NAME)

    def test_pedir_respeta_limite_de_clase_en_la_vm_menos_cargada(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('contrato')
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), places=3)
        self.config['vms'].reverse()
        self.assertEqual(self.get_grant('e2e-activa', 'e2e')['vm'], other)
        self.assertEqual(self.get_grant('e2e-nueva', 'e2e')['vm'], NAME)

    def test_pedir_compara_la_proporcion_de_lugares_ocupados(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('ocupante')
        other = 'vm-grande'
        self.add_vm(other, fake_id('efgh2345'), places=5)
        for i in range(3):
            self.assertEqual(self.get_grant(f'corrida-{i}')['vm'], other)
        self.assertEqual(self.get_grant('siguiente')['vm'], NAME)

    def test_pedir_prefiere_la_vm_encendida_con_cupo(self):
        other = 'vm-encendida'
        self.add_vm(other, fake_id('efgh2345'), places=2)
        self.api.sandbox(FAKE_ID, state='archived')
        marker = self.state / 'vms' / NAME / 'operacion.json'
        pool.atomic_json(marker, {
            'id': 'apagado-local', 'sandbox_id': FAKE_ID, 'accion': 'stop', 'desde': pool.stamp(NOW),
        })
        self.assertEqual(self.get_grant('primera')['vm'], other)
        self.assertEqual(self.get_grant('segunda')['vm'], other)
        self.assertEqual(self.writes(), [])
        self.assertTrue(marker.exists())
        self.assertEqual(self.get_grant('tercera')['vm'], NAME)
        self.assertFalse(marker.exists())
        self.assertEqual(self.writes(), [
            ('POST', '/sandboxes/' + FAKE_ID + '/resume',
             {'noEnv': True, 'type': 'large', 'ttlSeconds': 9000}),
        ])

    def test_pedir_concede_sin_sondear_otra_vm_lenta(self):
        other = fake_id('efgh2345')
        self.add_vm('vm-otra', other)
        transport = self.api.transport

        def slow_transport(method, route, headers, body, timeout):
            if method == 'GET' and route == '/sandboxes/' + other:
                self.api.now += timeout
                raise TimeoutError('agotó su plazo la consulta de la otra VM')
            return transport(method, route, headers, body, timeout)

        ask_order = pool.Pool.ask_order
        queries = []

        def record_order(instance, candidates, kind):
            before = mocked_transport.call_count
            ordered = ask_order(instance, candidates, kind)
            queries.append(mocked_transport.call_count - before)
            return ordered

        with patch.object(self.api, 'transport', side_effect=slow_transport) as mocked_transport, \
                patch.object(pool.Pool, 'ask_order', record_order), \
                patch.object(pool.time, 'monotonic', side_effect=lambda: self.api.now - NOW):
            for wait in (0, 1800):
                with self.subTest(esperar=wait):
                    queries.clear()
                    before = self.api.now
                    code, output, stderr = self.run_cli(*self.args(
                        'solicitud', 'e2e', '--esperar', str(wait)))
                    vm = json.loads(output)['vm'] if output else None
                    self.assertEqual((code, vm, self.api.now - before), (0, NAME, 0), stderr)
                    self.assertEqual(queries, [0])
                    self.assertEqual(self.run_cli('soltar', json.loads(output)['arriendo'])[0], 0)

    def test_pedir_prefiere_una_vm_lista_a_un_apagado_local_pendiente(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('contrato', 'contract')
        other = fake_id('efgh2345')
        self.add_vm('vm-otra', other, created=NOW - 1800)
        transport = self.api.transport
        delayed_stop = False

        def accept_stop(method, route, headers, body, timeout):
            nonlocal delayed_stop
            if method == 'POST' and route == '/sandboxes/' + other + '/stop':
                delayed_stop = True
                return {'ok': True}
            return transport(method, route, headers, body, timeout)

        sleep = self.api.sleep

        def finish_stop_on_poll(seconds):
            nonlocal delayed_stop
            if delayed_stop:
                delayed_stop = False
                self.api.sandbox(other, state='archived')
            sleep(seconds)

        with patch.object(self.api, 'transport', side_effect=accept_stop), \
                patch.object(self.api, 'sleep', side_effect=finish_stop_on_poll):
            self.assertEqual(self.run_cli('vigilar')[0], 0)
            self.assertTrue(delayed_stop)
            local = self.state / 'vms' / 'vm-otra' / 'operacion.json'
            self.assertEqual(pool.read_json(local)['accion'], 'stop')
            remote = pool.read_json(self.api.path)[other]
            self.assertEqual(remote['state'], 'ready')
            self.assertNotIn('stop', remote)
            self.api.calls.clear()
            grant = self.get_grant('fragmento', 'e2e')

        resumes = sum(method == 'POST' and route.endswith('/resume')
                      for method, route, _ in self.api.calls)
        self.assertEqual((grant['vm'], resumes), (NAME, 0))

    def test_pedir_pospone_la_vm_con_un_arriendo_sin_clase(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('ocupante')
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), places=3)
        leases = pool.private_dir(self.state / 'vms' / other / 'arriendos')
        pool.atomic_json(leases / 'dañado.json', {'vence': pool.stamp(NOW + 900)})

        self.assertEqual(self.get_grant('siguiente')['vm'], NAME)

    def test_pedir_prefiere_la_vm_lista_despues_de_un_apagado_confirmado(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('contrato', 'contract')
        other = 'vm-otra'
        other_id = fake_id('efgh2345')
        self.add_vm(other, other_id, places=2, created=NOW - 1800)
        self.assertEqual(self.run_cli('vigilar')[0], 0)

        directory = self.state / 'vms' / other
        self.assertEqual(pool.read_json(self.api.path)[other_id]['state'], 'archived')
        self.assertFalse((directory / 'operacion.json').exists())
        self.assertTrue(any(event['evento'] == 'apagada' and event.get('id') == other_id
                            for event in pool.events(directory / 'eventos.jsonl')))

        self.api.calls.clear()
        grant = self.get_grant('fragmento', 'e2e', '--esperar', '1800')
        resumes = sum(method == 'POST' and route.endswith('/resume')
                      for method, route, _ in self.api.calls)
        self.assertEqual((grant['vm'], resumes), (NAME, 0))

    def test_pedir_vuelve_a_considerar_la_vm_reanudada_con_encender(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('contrato', 'contract')
        other = 'vm-otra'
        other_id = fake_id('efgh2345')
        self.add_vm(other, other_id, places=2)
        self.assertEqual(self.run_cli('apagar', other)[0], 0)
        self.assertEqual(self.run_cli('encender', other)[0], 0)
        power = [event['evento'] for event in self.journal(other) if event.get('id') == other_id]
        self.assertEqual(power, ['registro', 'apagada', 'arranque'])

        self.assertEqual(self.get_grant('fragmento', 'e2e')['vm'], other)

    def test_pedir_busca_el_ultimo_evento_completo_del_id_vigente(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('contrato', 'contract')
        other = 'vm-otra'
        other_id = fake_id('efgh2345')
        self.add_vm(other, other_id, places=2)
        self.assertEqual(self.run_cli('apagar', other)[0], 0)
        journal = self.state / 'vms' / other / 'eventos.jsonl'
        pool.append_event(journal, {'evento': 'encendida', 'id': fake_id('prev2345'), 'en': pool.stamp(NOW)})
        pool.append_event(journal, {'evento': 'rechazo', 'id': other_id, 'en': pool.stamp(NOW),
                                    'motivo': 'á' * 8192})
        with journal.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'evento': 'encendida', 'id': other_id, 'en': pool.stamp(NOW)}))

        self.assertEqual(self.get_grant('fragmento', 'e2e')['vm'], NAME)

    def test_pedir_pospone_la_vm_con_un_diario_ilegible(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('contrato', 'contract')
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), places=2)
        journal = self.state / 'vms' / other / 'eventos.jsonl'
        journal.write_text('no es JSON\n', encoding='utf-8')

        self.assertEqual(self.get_grant('fragmento', 'e2e')['vm'], NAME)

    def test_pedir_reconsidera_la_vm_que_vigilar_vio_reanudada(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('contrato', 'contract')
        other = 'vm-otra'
        other_id = fake_id('efgh2345')
        self.add_vm(other, other_id, places=2, overrides={'inactividad_min': None})
        self.assertEqual(self.run_cli('apagar', other)[0], 0)
        self.api.sandbox(other_id, state='ready', stoppedAt=None, holdsCreatorLogins=False)
        self.assertEqual(self.run_cli('vigilar')[0], 0)

        self.assertEqual(self.get_grant('fragmento', 'e2e')['vm'], other)
        self.assertEqual(self.run_cli('encender', other)[0], 0)
        power = [event['evento'] for event in self.journal(other)
                 if event.get('id') == other_id and event['evento'] in ('apagada', 'arranque', 'encendida')]
        self.assertEqual(power, ['apagada', 'encendida'])

    def test_pedir_descarta_el_diario_danado_antes_del_ultimo_evento(self):
        self.config['vms'][0]['lugares'] = 2
        self.get_lease('contrato', 'contract')
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'), places=2)
        self.assertEqual(self.run_cli('apagar', other)[0], 0)
        self.assertEqual(self.run_cli('encender', other)[0], 0)
        journal = self.state / 'vms' / other / 'eventos.jsonl'
        journal.write_bytes(b'no es JSON\n' + journal.read_bytes())

        self.assertEqual(self.get_grant('fragmento', 'e2e')['vm'], NAME)

    def test_orden_de_pedir_reutiliza_el_fallo_hasta_que_cambia_el_diario(self):
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'))
        instance = pool.Pool(self.config, self.state, boat_factory=self.api.factory, now=lambda: NOW)
        candidates = instance.candidates(repo=REPO)
        vm = instance.vms[NAME]
        vm.journal.write_bytes(b'no es JSON\n')

        with patch.object(pool, 'events_from_end', wraps=pool.events_from_end) as scan:
            for _ in range(2):
                self.assertEqual(instance.ask_order(candidates, 'e2e')[0].name, other)
            self.assertEqual(scan.call_count, 1)

            vm.journal.write_text(json.dumps(vm.event('encendida', NOW)) + '\n', encoding='utf-8')
            self.assertEqual(instance.ask_order(candidates, 'e2e')[0].name, NAME)
            self.assertEqual(scan.call_count, 2)

    def test_arriendo_vencido_y_soltar_idempotente(self):
        lease = self.get_lease('caduca', 'contract', '--ttl', '300')
        self.api.now += 301
        second = self.get_lease('segunda')
        self.assertEqual(self.run_cli('latido', lease)[0], 69)
        self.assertEqual(self.run_cli('soltar', second)[0], 0)
        self.assertEqual(self.run_cli('soltar', second)[0], 0)
        self.assertEqual(sum(item['evento'] == 'vencido' for item in self.journal()), 1)
        self.assertEqual(sum(item['evento'] == 'soltado' for item in self.journal()), 1)

    def test_apagar_protege_arriendo_vivo_sin_http(self):
        self.get_lease()
        self.api.calls.clear()
        self.assertEqual(self.run_cli('apagar', NAME)[0], 75)
        self.assertFalse(self.api.calls)

    def test_pausar_apaga_la_vm_y_pedir_no_la_vuelve_a_encender(self):
        self.assertEqual(self.run_cli('pausar', 'proyecto')[0], 0)
        self.assertEqual([call[1] for call in self.writes()], [f'/sandboxes/{FAKE_ID}/stop'])
        self.api.calls.clear()
        self.assert_unavailable('sin_vm', *self.args())
        self.assert_unavailable('sin_vm', 'encender', NAME)
        self.assertEqual(self.run_cli('reservar', '--repo', REPO, '--lote', 'l1', '--clases', 'contract',
                                      '--ttl', '600')[0], 0)
        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertFalse(self.writes())
        row = json.loads(self.run_cli('estado', '--json')[1])['vms'][0]
        self.assertEqual((row['pausada'], row['lugares_libres']), (True, 0))
        self.assertEqual(self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'l1')[0], 0)
        self.assertEqual(self.run_cli('reanudar', 'proyecto')[0], 0)
        self.assertFalse(self.writes())
        self.get_lease()

    def test_pausar_con_una_prueba_viva_la_deja_terminar_y_vigilar_apaga(self):
        lease = self.get_lease()
        self.api.calls.clear()
        code, output, stderr = self.run_cli('pausar', REPO)
        self.assertEqual(code, 0, stderr)
        self.assertIn('se apaga al terminar', output)
        self.assertEqual(self.run_cli('latido', lease)[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertNotIn('/stop', str(self.writes()))
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertIn('/stop', str(self.writes()))

    def test_vigilar_apaga_en_pausa_una_vm_siempre_encendida(self):
        self.config['vms'][0]['inactividad_min'] = None
        lease = self.get_lease()
        self.assertEqual(self.run_cli('pausar', NAME)[0], 0)
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        self.api.calls.clear()
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertIn('/stop', str(self.writes()))

    def test_un_turno_en_espera_sale_al_pausar(self):
        self.get_lease()
        process = self.start_worker(*self.args('espera', 'contract', '--esperar', '8'))
        self.queue('espera')
        self.assertEqual(self.run_cli('pausar', NAME)[0], 0)
        _, stderr = process.communicate(timeout=6)
        self.assertEqual(process.returncode, 75, stderr)
        self.assertTrue(stderr.startswith('boat-pool: sin_vm: '), stderr)

    def test_un_turno_que_vence_ya_en_pausa_sale_con_sin_vm(self):
        # Otro comando tiene el candado de la VM hasta el final: el turno vence sin volver a leer su registro.
        def pause(_):
            pool.atomic_json(self.state / 'vms' / NAME / 'pausa.json', {'desde': pool.stamp(NOW)})
            time.sleep(1.1)
        with pool.lock(self.state / 'vms' / NAME / 'lock'), patch.object(self.api, 'sleep', pause):
            self.assert_unavailable('sin_vm', *self.args('frenado', 'contract', '--esperar', '1'))

    def test_una_vm_enferma_en_pausa_sale_con_sin_vm(self):
        self.enable_probe()
        self.sicken()
        self.assert_unavailable('enferma', *self.args())
        self.assertEqual(self.run_cli('pausar', REPO)[0], 0)
        self.assert_unavailable('sin_vm', *self.args())

    def test_estado_pregunta_una_vez_si_boat_no_contesta(self):
        self.add_vm('vm-dos', fake_id('dos22222'))
        self.assertEqual(self.run_cli('estado', '--json')[0], 0)
        calls = []

        def silent(*request):
            calls.append(request[:2])
            raise TimeoutError
        with patch.object(self.api, 'transport', silent):
            code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual((code, calls), (0, [('GET', '/limits')]), stderr)
        state = json.loads(output)
        self.assertEqual([row['estado'] for row in state['vms']], ['desconocido'] * 2)
        self.assertFalse(any(gate['abierta'] for gate in state['puertas'].values()))

    def test_menos_pausa_la_menos_ocupada_y_mas_abre_una(self):
        self.add_vm('vm-dos', fake_id('dos22222'))
        self.add_vm('vm-tres', fake_id('tres3333'), overrides={'repo': 'ejemplo/otro'})
        self.get_lease('uno', 'contract', '--candidatas', 'vm-dos')
        paused = lambda: [name for name in (NAME, 'vm-dos', 'vm-tres')
                          if (self.state / 'vms' / name / 'pausa.json').exists()]
        self.assertEqual(self.run_cli('menos', 'proyecto')[0], 0)
        self.assertEqual(paused(), [NAME])
        self.assertEqual(self.run_cli('menos', 'proyecto')[0], 0)
        self.assertEqual(paused(), [NAME, 'vm-dos'])
        self.assert_unavailable('sin_vm', 'menos', 'proyecto')
        code, output, _ = self.run_cli('mas', 'proyecto')
        self.assertEqual((code, paused()), (0, ['vm-dos']))
        self.assertIn('saldo\t', output)

    def test_mas_abre_una_sana_antes_que_una_enferma(self):
        self.add_vm('vm-dos', fake_id('dos22222'))
        self.enable_probe()
        self.sicken()
        self.assertEqual(self.run_cli('pausar', REPO)[0], 0)
        self.assertIn('vm-dos\tabierta', self.run_cli('mas', REPO)[1])
        self.assert_unavailable('sin_vm', 'mas', REPO)
        self.assertEqual(self.get_grant()['vm'], 'vm-dos')

    def test_encender_todas_respeta_una_pausa_que_llega_a_mitad(self):
        self.add_vm('vm-dos', fake_id('dos22222'))
        self.api.sandbox(FAKE_ID, state='archived')
        sleep = self.api.sleep

        def pause_second(seconds):
            if not self.api.sleeps:
                self.assertEqual(self.run_cli('pausar', 'vm-dos')[0], 0)
            sleep(seconds)
        self.api.sleep = pause_second
        code, output, _ = self.run_cli('encender', '--todas')
        self.assertEqual(code, 0)
        self.assertIn('vm-dos\ten pausa', output)
        self.assertNotIn(f"/sandboxes/{fake_id('dos22222')}/resume", str(self.writes()))

    def test_pausar_la_vm_que_seguia_un_turno_le_deja_encender_otra(self):
        self.add_vm('vm-dos', fake_id('dos22222'), remote_state='archived')
        self.api.sandbox(FAKE_ID, state='archived')
        sleep = self.api.sleep

        def pause_first(seconds):
            sleep(seconds)
            if self.api.sleeps == 1:
                self.assertEqual(self.run_cli('pausar', NAME)[0], 0)
        self.api.sleep = pause_first
        self.assertEqual(self.get_grant()['vm'], 'vm-dos')

    def test_mas_sirve_a_un_turno_que_ya_esperaba(self):
        self.add_vm('vm-dos', fake_id('dos22222'))
        self.get_lease('uno', 'contract', '--candidatas', NAME)
        # Con una prueba viva la pausa no la apaga: el proceso aparte no simula el arranque.
        lease = self.get_lease('dos', 'contract', '--candidatas', 'vm-dos')
        self.assertEqual(self.run_cli('pausar', 'vm-dos')[0], 0)
        process = self.start_worker(*self.args('cola', 'contract', '--esperar', '8'))
        self.queue('cola')
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        self.assertEqual(self.run_cli('mas', REPO)[0], 0)
        output, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(json.loads(output)['vm'], 'vm-dos')

    def test_mas_sirve_a_un_turno_que_esperaba_mientras_la_vm_se_preparaba(self):
        self.add_vm('vm-dos', fake_id('dos22222'), apt=False)
        self.get_lease('ocupada', 'contract', '--candidatas', NAME)
        lease = self.get_lease('prep', 'preparar', '--vm', 'vm-dos')
        self.assertEqual(self.run_cli('pausar', 'vm-dos')[0], 0)
        process = self.start_worker(*self.args('cola', 'contract', '--esperar', '8'))
        self.queue('cola')
        path = self.state / 'vms/vm-dos/registro.json'
        pool.atomic_json(path, dict(pool.read_json(path), apta=True, preparada_en=pool.stamp(NOW + 1)))
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        self.assertEqual(self.run_cli('mas', 'vm-dos')[0], 0)
        output, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(json.loads(output)['vm'], 'vm-dos')

    def test_mas_y_reanudar_respetan_el_tope_y_no_cuentan_las_no_aptas(self):
        self.add_vm('vm-dos', fake_id('dos22222'))
        self.add_vm('vm-rota', fake_id('rota2222'), apt=False)
        self.assertEqual(self.run_cli('pausar', 'proyecto')[0], 0)
        code, _, stderr = self.run_cli('reanudar', 'proyecto', '--tope', '1')
        self.assertEqual(code, 75)
        self.assertIn('permiso a Felix', stderr)
        marks = lambda: [name for name in (NAME, 'vm-dos', 'vm-rota')
                         if (self.state / 'vms' / name / 'pausa.json').exists()]
        self.assertEqual(marks(), ['vm-dos', 'vm-rota'])
        self.assertEqual(self.run_cli('mas', 'proyecto', '--tope', '1')[0], 75)
        self.assertEqual(marks(), ['vm-dos', 'vm-rota'])
        self.assertEqual(self.run_cli('mas', 'proyecto')[0], 0)
        self.assertEqual(marks(), ['vm-rota'])
        self.assert_unavailable('sin_vm', 'reanudar', 'vm-rota')
        self.assert_unavailable('sin_vm', 'encender', 'vm-rota')
        self.assert_unavailable('sin_vm', 'mas', 'inexistente')

    def test_enciende_y_espera_ready_con_puertas_iguales_al_piso(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.get_lease()
        self.assertEqual(self.writes(), [
            ('POST', '/sandboxes/' + FAKE_ID + '/resume',
             {'noEnv': True, 'type': 'large', 'ttlSeconds': 9000}),
        ])
        self.assertEqual(self.api.sleeps, 1)
        self.assertEqual([item['evento'] for item in self.journal()], ['registro', 'arranque', 'concedido'])

    @contextlib.contextmanager
    def resume_clock(self, transitions):
        def advance_clock(seconds):
            self.api.now += seconds
            self.assertLessEqual(self.api.now - NOW, 2 * pool.RESUME_TIMEOUT)
            transition = transitions.get(self.api.now - NOW)
            if transition is not None:
                transition()

        with patch.object(pool.time, 'monotonic', side_effect=lambda: self.api.now - NOW), \
                patch.object(self.api, 'sleep', side_effect=advance_clock):
            yield

    def request_archived_vm(self, *, transition_at=None, state='ready'):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        with self.resume_clock({transition_at: lambda: self.api.sandbox(FAKE_ID, state=state)}):
            return self.run_cli(*self.args())

    def mark_resume(self):
        pool.atomic_json(self.state / 'vms' / NAME / 'operacion.json', {
            'id': 'reanudacion-local', 'sandbox_id': FAKE_ID, 'accion': 'resume', 'desde': pool.stamp(NOW),
        })

    def resume_posts(self):
        return [(route, body) for method, route, body in self.api.calls
                if method == 'POST' and route.endswith('/resume')]

    def test_pedir_concede_cuando_la_reanudacion_tarda_mas_de_90_s(self):
        code, output, stderr = self.request_archived_vm(transition_at=213)

        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['vm'], NAME)
        self.assertEqual(self.api.now, NOW + 213)

    def test_encender_espera_la_reanudacion_aunque_tarde_mas_de_90_s(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'

        with self.resume_clock({213: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
            code, _, stderr = self.run_cli('encender', NAME)

        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.api.now, NOW + 213)
        self.assertEqual(len(self.resume_posts()), 1)

    def test_pedir_rechaza_si_la_vm_sigue_reanudando_a_los_420_s(self):
        code, output, stderr = self.request_archived_vm()

        self.assertEqual((code, output), (75, ''), stderr)
        self.assertEqual(stderr, 'boat-pool: api: Boat no confirmó el cambio de estado\n')
        self.assertEqual(self.api.now, NOW + 420)

    def test_pedir_acota_los_reenvios_si_boat_sigue_mostrando_archivada(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'archived'

        with self.resume_clock({}):
            code, output, stderr = self.run_cli(*self.args())

        self.assertEqual((code, output), (75, ''), stderr)
        self.assertEqual(stderr, 'boat-pool: api: Boat no confirmó el cambio de estado\n')
        self.assertEqual(self.api.now, NOW + 420)
        self.assertEqual(len(self.resume_posts()), 5)
        starts = [event['en'] for event in self.journal() if event['evento'] == 'arranque']
        self.assertEqual(starts, [pool.stamp(NOW + offset) for offset in (0, 90, 180, 270, 360)])
        marker = pool.read_json(self.state / 'vms' / NAME / 'operacion.json')
        self.assertEqual(marker['inicio'], pool.stamp(NOW))
        self.assertEqual(marker['desde'], pool.stamp(NOW + 360))

    def test_pedir_puede_observar_el_vencimiento_tras_soltar_el_candado(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'

        with contextlib.ExitStack() as held:
            def occupy_vm():
                self.assertTrue(held.enter_context(pool.lock(self.state / 'vms' / NAME / 'lock', wait=False)))

            with self.resume_clock({420: occupy_vm, 423: held.close}):
                code, output, stderr = self.run_cli(*self.args())

        self.assertEqual((code, output), (75, ''), stderr)
        self.assertEqual(stderr, 'boat-pool: api: Boat no confirmó el cambio de estado\n')
        self.assertEqual(self.api.now, NOW + 423)
        self.assertEqual(len(self.resume_posts()), 1)

    def test_pedir_rechaza_un_intento_nuevo_en_el_ultimo_sondeo(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        marker = self.state / 'vms' / NAME / 'operacion.json'

        with contextlib.ExitStack() as held:
            def occupy_vm():
                self.assertTrue(held.enter_context(pool.lock(marker.parent / 'lock', wait=False)))

            def publish_restart():
                pool.atomic_json(marker, {**pool.read_json(marker), 'id': 'reanudacion-nueva',
                                          'inicio': pool.stamp(self.api.now), 'desde': pool.stamp(self.api.now)})

            with self.resume_clock({420: occupy_vm, 421: publish_restart, 423: held.close,
                                    424: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
                code, output, stderr = self.run_cli(*self.args())

        self.assertEqual((code, output), (75, ''), stderr)
        self.assertEqual(stderr, 'boat-pool: api: Boat no confirmó el cambio de estado\n')
        self.assertEqual(self.api.now, NOW + 423)
        self.assertEqual(pool.read_json(marker)['inicio'], pool.stamp(NOW + 421))

    def test_pedir_rechaza_en_cuanto_boat_informa_error_al_reanudar(self):
        code, output, stderr = self.request_archived_vm(transition_at=120, state='error')

        self.assertEqual((code, output), (75, ''), stderr)
        self.assertEqual(stderr, 'boat-pool: api: Boat no confirmó el cambio de estado\n')
        self.assertEqual(self.api.now, NOW + 120)
        self.assertEqual(self.notices, ['Boat informa un error en ' + NAME])

    def test_pedir_no_repite_una_reanudacion_sin_confirmar_a_los_120_s(self):
        self.api.sandbox(FAKE_ID, state='resuming', holdsCreatorLogins=False)
        self.mark_resume()
        self.api.now += 120

        with self.resume_clock({213: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
            self.assertEqual(self.get_grant('segundo-pedido')['vm'], NAME)

        self.assertFalse(self.resume_posts())
        self.assertEqual(self.api.now, NOW + 213)

    def test_pedir_concede_otra_vm_mientras_arranca_la_primera(self):
        other = 'vm-ocupada'
        self.add_vm(other, fake_id('efgh2345'))
        busy = self.get_lease('ocupante', 'contract', '--candidatas', other)
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'

        def release_other():
            self.assertEqual(self.run_cli('soltar', busy)[0], 0)

        with self.resume_clock({150: release_other}):
            grant = self.get_grant('tren', 'contract', '--esperar', '180')
            self.assertEqual(grant['vm'], other)
            self.assertEqual(self.api.now, NOW + 150)

            # El tren ya recibió B. Otro pedido sigue el mismo arranque de A hasta que vence.
            self.assert_unavailable('api', *self.args('solo-primera', 'contract', '--candidatas', NAME))

        self.assertEqual(len(self.resume_posts()), 1)
        self.assertEqual(self.api.now, NOW + 420)
        rejected, = [item for item in self.journal() if item['evento'] == 'rechazo']
        self.assertEqual(rejected['motivo'], 'Boat no confirmó el cambio de estado')
        self.assertEqual(rejected['en'], pool.stamp(NOW + 420))

    @contextlib.contextmanager
    def resume_requests(self):
        pauses = Queue()
        done = Event()
        gates = []

        def request(run, wait, kind):
            def pause(_):
                gate = Event()
                gates.append(gate)
                pauses.put((run, gate))
                if done.is_set() or not gate.wait(5):
                    raise AssertionError('el reloj simulado no avanzó para ' + run)

            instance = pool.Pool(self.config, self.state, boat_factory=self.api.factory,
                                 now=lambda: self.api.now, sleep=pause, notify=self.notices.append)
            args = pool.parser().parse_args(self.args(run, kind, '--esperar', str(wait),
                                                     '--prioridad', 'tren'))
            return instance.ask(args)

        def paused(run):
            sleeping_run, gate = pauses.get(timeout=5)
            self.assertEqual(sleeping_run, run)
            return gate

        with patch.object(pool.time, 'monotonic', side_effect=lambda: self.api.now - NOW), \
                ThreadPoolExecutor(max_workers=2) as executor:
            def start(run, wait=180, kind='contract'):
                return executor.submit(request, run, wait, kind)

            try:
                yield start, paused
            finally:
                done.set()
                for gate in gates:
                    gate.set()

    def check_two_requests_resume(self, wait):
        self.config['vms'][0]['lugares'] = 2
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        with self.resume_requests() as (start, paused):
            first = start('primero')
            first_gate = paused('primero')
            with pool.lock(self.state / 'vms' / NAME / 'lock', wait=False) as acquired:
                self.assertTrue(acquired, 'el primer pedido duerme sin candado')
            self.api.now = NOW + 130
            second = start('segundo', wait)
            second_gate = paused('segundo')
            queued = [pool.read_json(path) for path in (self.state / 'espera').glob('*.json')]
            self.assertEqual({turn['corrida'] for turn in queued}, {'primero', 'segundo'})
            self.assertTrue(all(pool.epoch(turn['vence']) >= NOW + 420 for turn in queued))

            self.api.now = NOW + 213
            self.api.sandbox(FAKE_ID, state='ready')
            # El segundo ve READY primero y cede el paso al turno FIFO.
            second_gate.set()
            second_ready = paused('segundo')
            first_gate.set()
            first_grant = first.result(timeout=5)
            second_ready.set()
            second_grant = second.result(timeout=5)

        self.assertEqual((first_grant['vm'], second_grant['vm']), (NAME, NAME))
        self.assertNotEqual(first_grant['arriendo'], second_grant['arriendo'])
        self.assertEqual(len(self.resume_posts()), 1)
        self.assertEqual([item['corrida'] for item in self.journal() if item['evento'] == 'concedido'],
                         ['primero', 'segundo'])

    def test_dos_pedidos_adoptan_el_arranque_con_espera_cero(self):
        self.check_two_requests_resume(0)

    def test_dos_pedidos_adoptan_el_arranque_con_espera_del_tren(self):
        self.check_two_requests_resume(180)

    def check_second_request_after_marker_cleanup(self, *, see_ready_first=False):
        self.config['vms'][0]['lugares'] = 2
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        marker = self.state / 'vms' / NAME / 'operacion.json'
        marker_cleared = Event()
        release_first = Event()
        check_resumed = pool.Pool.check_resumed

        def hold_after_marker_cleanup(instance, vm, info, pending, *, wait):
            check_resumed(instance, vm, info, pending, wait=wait)
            marker_cleared.set()
            if not release_first.wait(5):
                raise AssertionError('el primer pedido no pudo continuar tras limpiar la marca')

        with patch.object(pool.Pool, 'check_resumed', hold_after_marker_cleanup), \
                self.resume_requests() as (start, paused):
            try:
                first = start('primero')
                first_gate = paused('primero')
                second = start('segundo')
                second_gate = paused('segundo')

                self.api.now = NOW + 213
                self.api.sandbox(FAKE_ID, state='ready')
                if see_ready_first:
                    second_gate.set()
                    second_gate = paused('segundo')
                    self.api.now = NOW + 220
                first_gate.set()
                self.assertTrue(marker_cleared.wait(5))
                self.assertFalse(marker.exists())
                with pool.lock(marker.parent / 'lock', wait=False) as free:
                    self.assertFalse(free)
                with pool.lock(self.state / 'espera.lock', wait=False) as free:
                    self.assertTrue(free)
                self.assertNotIn('concedido', [event['evento'] for event in self.journal()])
                second_gate.set()
                second_contended = paused('segundo')

                if see_ready_first:
                    self.api.now = NOW + 223
                    second_contended.set()
                    second_contended = paused('segundo')
                self.api.now += 1
                release_first.set()
                first_grant = first.result(timeout=5)
                second_contended.set()
                second_grant = second.result(timeout=5)
            finally:
                release_first.set()

        self.assertEqual((first_grant['vm'], second_grant['vm']), (NAME, NAME))
        self.assertNotEqual(first_grant['arriendo'], second_grant['arriendo'])
        self.assertEqual(len(self.resume_posts()), 1)

    def test_segundo_pedido_espera_el_candado_si_el_primero_ya_limpio_la_marca(self):
        self.check_second_request_after_marker_cleanup()

    def test_segundo_pedido_conserva_el_margen_del_candado_tras_esperar_fifo(self):
        self.check_second_request_after_marker_cleanup(see_ready_first=True)

    def test_dos_modos_del_tren_reanudan_en_paralelo_una_vm_cada_uno(self):
        other, other_id = 'vm-otra', fake_id('efgh2345')
        self.add_vm(other, other_id, remote_state='archived')
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        first_route = '/sandboxes/' + FAKE_ID + '/resume'
        second_route = '/sandboxes/' + other_id + '/resume'

        with self.resume_requests() as (start, paused):
            contract = start('contrato')
            contract_gate = paused('contrato')
            self.assertEqual([route for route, _ in self.resume_posts()], [first_route])

            # Un lock breve obliga a e2e a observar el arranque ajeno antes de poder iniciar el suyo.
            with pool.lock(self.state / 'vms' / other / 'lock'):
                e2e = start('e2e', kind='e2e')
                e2e_gate = paused('e2e')
            self.api.now = NOW + 1
            e2e_gate.set()
            e2e_gate = paused('e2e')
            self.assertEqual([route for route, _ in self.resume_posts()], [first_route, second_route])

            self.api.now = NOW + 213
            self.api.sandbox(FAKE_ID, state='ready')
            contract_gate.set()
            self.assertEqual(contract.result(timeout=5)['vm'], NAME)
            self.api.now = NOW + 214
            self.api.sandbox(other_id, state='ready')
            e2e_gate.set()
            self.assertEqual(e2e.result(timeout=5)['vm'], other)

        self.assertEqual([route for route, _ in self.resume_posts()], [first_route, second_route])

    def test_pedir_solo_reanuda_una_vm_si_la_primera_sigue_arrancando(self):
        self.add_vm('vm-otra', fake_id('efgh2345'), remote_state='archived')
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'

        with self.resume_clock({213: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
            self.assertEqual(self.get_grant('tren', 'contract', '--esperar', '180')['vm'], NAME)

        self.assertEqual([route for route, _ in self.resume_posts()], ['/sandboxes/' + FAKE_ID + '/resume'])

    def test_pedir_conserva_el_turno_con_espera_cero_durante_el_primer_post(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        observer = pool.Pool(self.config, self.state, boat_factory=self.api.factory, now=lambda: self.api.now)
        transport = self.api.transport
        queued = []

        def slow_resume(method, route, headers, body, timeout):
            result = transport(method, route, headers, body, timeout)
            if method == 'GET' and route.startswith('/sandboxes?') and self.api.now == NOW:
                self.api.now += 12
            elif method == 'GET' and route == '/limits':
                self.api.now += 3
            elif method == 'POST' and route.endswith('/resume'):
                self.api.now += 15
            else:
                return result
            with pool.lock(self.state / 'espera.lock'):
                queued.append(observer.turns())
            return result

        with self.resume_clock({31: lambda: self.api.sandbox(FAKE_ID, state='ready')}), \
                patch.object(self.api, 'transport', side_effect=slow_resume):
            self.assertEqual(self.get_grant('solicitud', 'contract', '--esperar', '0')['vm'], NAME)

        self.assertEqual([[turn['corrida'] for turn in snapshot] for snapshot in queued],
                         [['solicitud'], ['solicitud'], ['solicitud']])
        self.assertEqual(pool.epoch(queued[-1][0]['vence']), NOW + 15 + pool.RESUME_TIMEOUT + pool.LOCK_WAIT)
        self.assertNotIn('comprobando_hasta', queued[-1][0])

    def test_pedir_adopta_una_marca_joven_con_boat_aun_archivada(self):
        self.api.sandbox(FAKE_ID, state='archived', holdsCreatorLogins=False)
        self.mark_resume()
        self.api.now = NOW + 60

        with self.resume_clock({
            80: lambda: self.api.sandbox(FAKE_ID, state='resuming'),
            200: lambda: self.api.sandbox(FAKE_ID, state='ready'),
        }):
            self.assertEqual(self.get_grant('adopta')['vm'], NAME)

        self.assertFalse(self.resume_posts())
        self.assertEqual(self.api.now, NOW + 200)

    def test_pedir_reenvia_una_marca_vieja_con_boat_aun_archivada(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        self.mark_resume()
        self.api.now = NOW + 120

        with self.resume_clock({213: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
            self.assertEqual(self.get_grant('reintenta')['vm'], NAME)

        self.assertEqual(len(self.resume_posts()), 1)
        started, = [item for item in self.journal() if item['evento'] == 'arranque']
        self.assertEqual(started['en'], pool.stamp(NOW + 120))
        self.assertEqual(self.api.now, NOW + 213)

    def expired_resume(self, last_post):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        marker = self.state / 'vms' / NAME / 'operacion.json'
        self.mark_resume()
        pool.atomic_json(marker, {**pool.read_json(marker), 'inicio': pool.stamp(NOW),
                                  'desde': pool.stamp(NOW + last_post)})
        self.api.now = NOW + 421
        return marker

    def test_pedir_inicia_otra_reanudacion_si_la_marca_ya_habia_vencido(self):
        marker = self.expired_resume(331)

        def ready():
            operation = pool.read_json(marker)
            self.assertEqual(operation['inicio'], pool.stamp(NOW + 421))
            self.assertEqual(operation['desde'], operation['inicio'])
            self.api.sandbox(FAKE_ID, state='ready')

        with self.resume_clock({422: ready}):
            self.assertEqual(self.get_grant('nuevo-arranque')['vm'], NAME)

        self.assertEqual(len(self.resume_posts()), 1)

    def check_restart_waits_for_last_post(self, *args):
        marker = self.expired_resume(360)

        def still_waiting():
            self.assertFalse(self.resume_posts())
            self.assertEqual(pool.read_json(marker)['inicio'], pool.stamp(NOW))

        def ready():
            operation = pool.read_json(marker)
            self.assertEqual(operation['inicio'], pool.stamp(NOW + 450))
            self.assertEqual(operation['desde'], operation['inicio'])
            self.api.sandbox(FAKE_ID, state='ready')

        with self.resume_clock({449: still_waiting, 451: ready}):
            code, output, stderr = self.run_cli(*args)

        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.resume_posts()), 1)
        self.assertEqual(self.api.now, NOW + 451)
        return output

    def test_pedir_espera_90_s_desde_el_ultimo_post_antes_de_reiniciar(self):
        output = self.check_restart_waits_for_last_post(*self.args('nuevo-arranque', 'contract', '--esperar', '60'))
        self.assertEqual(json.loads(output)['vm'], NAME)

    def test_encender_espera_90_s_desde_el_ultimo_post_antes_de_reiniciar(self):
        self.check_restart_waits_for_last_post('encender', NAME)

    def test_pedir_agota_su_espera_si_el_reinicio_aun_no_puede_enviar(self):
        self.expired_resume(360)

        with self.resume_clock({435: lambda: self.api.sandbox(FAKE_ID, state='ready')}):
            code, output, stderr = self.run_cli(*self.args('nuevo-arranque', 'contract', '--esperar', '9'))

        self.assertEqual((code, output), (75, ''), stderr)
        self.assertEqual(stderr, 'boat-pool: api: Boat no confirmó el cambio de estado\n')
        self.assertFalse(self.resume_posts())
        self.assertEqual(self.api.now, NOW + 430)

    def test_pedir_reenvia_solo_al_cumplir_90_s_si_boat_vuelve_a_archivada(self):
        self.api.sandbox(FAKE_ID, state='resuming', holdsCreatorLogins=False)
        self.api.resume_fields['state'] = 'resuming'
        self.mark_resume()
        self.api.now = NOW + 60

        with self.resume_clock({
            80: lambda: self.api.sandbox(FAKE_ID, state='archived'),
            213: lambda: self.api.sandbox(FAKE_ID, state='ready'),
        }):
            self.assertEqual(self.get_grant('reintenta')['vm'], NAME)

        self.assertEqual(len(self.resume_posts()), 1)
        starts = [item['en'] for item in self.journal() if item['evento'] == 'arranque']
        self.assertEqual(starts, [pool.stamp(NOW), pool.stamp(NOW + 90)])

    def test_pedir_descarta_el_error_tardio_y_concede_otra_vm(self):
        other = 'vm-ocupada'
        self.add_vm(other, fake_id('efgh2345'))
        busy = self.get_lease('ocupante', 'contract', '--candidatas', other)
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields['state'] = 'resuming'
        transport = self.api.transport

        def release_other_on_error(method, route, headers, body, timeout):
            result = transport(method, route, headers, body, timeout)
            if (method == 'GET' and route == '/sandboxes/' + FAKE_ID
                    and result['sandbox']['state'] == 'error'):
                self.assertEqual(self.run_cli('soltar', busy)[0], 0)
            return result

        with self.resume_clock({120: lambda: self.api.sandbox(FAKE_ID, state='error')}), \
                patch.object(self.api, 'transport', side_effect=release_other_on_error):
            self.assertEqual(self.get_grant('tren', 'contract', '--esperar', '30')['vm'], other)

        self.assertEqual(self.api.now, NOW + 120)
        self.assertEqual(self.notices, ['Boat informa un error en ' + NAME])
        rejected, = [item for item in self.journal() if item['evento'] == 'rechazo']
        self.assertEqual(rejected['motivo'], 'Boat no confirmó el cambio de estado')
        self.assertEqual(rejected['en'], pool.stamp(NOW + 120))

    def test_cada_puerta_cerrada_se_registra_y_no_reanuda(self):
        self.api.sandbox(FAKE_ID, state='archived')
        for gate, section, field, value in (
            ('reserva_arranques', 'starts', 'day', {'remaining': 99}),
            ('horas_plan', 'planIncluded', 'vmHoursRemaining', 47),
            ('monedero_usd', 'wallet', 'balanceDollars', 9),
        ):
            with self.subTest(gate=gate):
                self.api.limits = json.loads(json.dumps(LIMITS))
                self.api.limits[section][field] = value
                self.assert_unavailable('puerta', *self.args())
                self.assertIn(gate, {item.get('puerta') for item in self.journal()})
                self.assertEqual(self.writes(), [])

    def test_no_llama_http_con_nombre_o_id_prohibido(self):
        for name in ('ci-pruebas', 'hasito-sen', FAKE_ID, 'ajena'):
            with self.subTest(name=name):
                self.assert_unavailable('sin_vm', 'encender', name)
                self.assertFalse(self.api.calls)
        self.config['prohibidos'] = [FAKE_ID]
        self.assert_unavailable('sin_vm', *self.args())
        self.assertFalse(self.api.calls)
        self.config['prohibidos'] = [{'id': FAKE_ID, 'hasta': pool.stamp(NOW + 1)}]
        self.assert_unavailable('sin_vm', 'apagar', NAME)
        self.assertFalse(self.api.calls)
        self.api.now += 1
        self.assertEqual(self.run_cli('apagar', NAME)[0], 0)

    def test_un_registro_prohibido_no_bloquea_soltar_ni_vigilar(self):
        other = fake_id('efgh2345')
        self.add_vm('vm-reservada', other)
        token = self.get_lease()
        self.config['prohibidos'] = [other]
        self.api.calls.clear()
        self.assertEqual(self.run_cli('soltar', token)[0], 0)
        self.assertFalse((self.state / 'vms' / NAME / 'arriendos' / (token + '.json')).exists())
        self.api.now += 30 * 60
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [('POST', '/sandboxes/' + FAKE_ID + '/stop', None)])
        self.assertFalse(any(other in route or 'vm-reservada' in route for _, route, _ in self.api.calls))
        self.assertIn('vm-reservada', {e['nombre'] for e in pool.events(self.state / 'eventos.jsonl')})

    def test_causas_de_salida_y_lista_obligatoria(self):
        self.assert_unavailable('sin_vm', 'encender', 'ajena')
        self.get_lease()
        self.assert_unavailable('sin_lugar', *self.args('otra'))
        self.assert_unavailable('sin_lugar', 'apagar', NAME)
        self.add_vm('vm-caida', fake_id('kmnp2345'), remote_state='error')
        self.assert_unavailable('api', *self.args('otra'))
        with patch.object(self, 'save'):
            self.config_file.unlink()
            self.assert_unavailable('apagado', *self.args())
        del self.config['prohibidos']
        self.api.calls.clear()
        self.assertEqual(self.run_cli(*self.args())[0], 64)
        self.assertFalse(self.api.calls)

    def test_error_de_boat_no_reanuda_y_avisa_una_vez(self):
        self.api.sandbox(FAKE_ID, state='error')
        for _ in range(2):
            self.assert_unavailable('api', *self.args())
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertFalse(self.writes())
        self.assertEqual(self.notices, ['Boat informa un error en ' + NAME])

    def test_reanudacion_sin_acreditar_credenciales_apaga_y_no_concede(self):
        for fields in ({'holdsCreatorLogins': True}, {}):
            with self.subTest(fields=fields):
                self.api.sandbox(FAKE_ID, state='archived', environment=None)
                vms = pool.read_json(self.api.path)
                vms[FAKE_ID].pop('holdsCreatorLogins', None)
                pool.atomic_json(self.api.path, vms)
                self.api.resume_fields = fields
                self.api.calls.clear()
                self.assert_unavailable('api', *self.args())
                self.assertEqual(self.writes(), [
                    ('POST', '/sandboxes/' + FAKE_ID + '/resume',
                     {'noEnv': True, 'type': 'large', 'ttlSeconds': 9000}),
                    ('POST', '/sandboxes/' + FAKE_ID + '/stop', None),
                ])
        self.assertEqual(len(self.notices), 1)
        self.assertNotIn('concedido', {event['evento'] for event in self.journal()})

    def test_reintento_tras_apagado_inseguro_fallido_no_concede(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields = {'holdsCreatorLogins': True}
        self.api.stop_fails = True
        self.assert_unavailable('api', *self.args())
        self.assertEqual(self.run_cli('estado')[0], 0)
        self.api.stop_fails = False
        self.assert_unavailable('api', *self.args())
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['state'], 'archived')
        self.assertNotIn('concedido', {event['evento'] for event in self.journal()})

    def test_lote_no_repite_arranque_inseguro_y_encender_puede_recuperar_vm(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields = {'holdsCreatorLogins': True}
        self.reserve(classes='e2e')
        wake = ('despertar', '--repo', REPO)
        self.assert_unavailable('api', *wake)
        path = '/sandboxes/' + FAKE_ID
        self.assertEqual([(method, route) for method, route, _ in self.writes()],
                         [('POST', path + '/resume'), ('POST', path + '/stop')])

        self.api.calls.clear()
        self.wake_jobs.clear()
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertFalse(self.writes())
        self.assertFalse(self.wake_jobs)
        self.api.calls.clear()
        self.assertEqual(self.run_cli(*wake)[0], 0)
        self.assertFalse(self.api.calls)

        self.api.resume_fields = {'holdsCreatorLogins': False}
        self.assertEqual(self.run_cli('encender', NAME)[0], 0)
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['state'], 'ready')
        self.api.sandbox(FAKE_ID, state='archived')
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.wake_jobs, [REPO])

    def test_vigilar_reintenta_apagado_inseguro_sin_renovar(self):
        self.config['vms'][0]['inactividad_min'] = None
        deadline = pool.stamp(NOW + 3600)
        self.api.sandbox(FAKE_ID, state='archived', archiveAfter=deadline)
        self.api.resume_fields = {}
        self.api.stop_fails = True
        resumed = self.api.now
        self.assert_unavailable('api', *self.args())
        # Sin apagado automático, el arranque lleva el TTL máximo acotado.
        deadline = pool.stamp(resumed + pool.TTL_MAX)
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['archiveAfter'], deadline)
        for fails in (True, False):
            self.api.stop_fails = fails
            self.api.calls.clear()
            self.api.now += 300
            self.assertEqual(self.run_cli('vigilar')[0], 0)
            self.assertEqual(self.writes(), [('POST', '/sandboxes/' + FAKE_ID + '/stop', None)])
            vm = pool.read_json(self.api.path)[FAKE_ID]
            self.assertEqual(vm['archiveAfter'], deadline)
            self.assertEqual(vm['state'], 'ready' if fails else 'archived')
        self.assertEqual(self.notices, ['Boat no acreditó la ausencia de credenciales en ' + NAME])

    def test_apagar_reintenta_post_con_pendiente_por_credenciales(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields = {'holdsCreatorLogins': True}
        self.api.stop_fails = True
        self.assert_unavailable('api', *self.args())
        pending = self.state / 'vms' / NAME / 'operacion.json'
        self.assertTrue(pool.read_json(pending)['credenciales'])

        self.api.stop_fails = False
        self.api.now += pool.POWER_TIMEOUT + 5
        self.api.calls.clear()
        with patch.object(pool.time, 'monotonic', side_effect=[0, 2 * pool.POWER_TIMEOUT]):
            code, _, stderr = self.run_cli('apagar', NAME)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.writes(), [('POST', '/sandboxes/' + FAKE_ID + '/stop', None)])
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['state'], 'archived')
        self.assertFalse(pending.exists())

    def test_ronda5_operacion_de_otro_id_se_descarta(self):
        self.config['vms'][0]['inactividad_min'] = None
        self.api.sandbox(FAKE_ID, state='archived')
        self.api.resume_fields = {'holdsCreatorLogins': True}
        self.api.stop_fails = True
        self.assert_unavailable('api', *self.args())
        directory = self.state / 'vms' / NAME
        pending = directory / 'operacion.json'
        operation = pool.read_json(pending)
        replacement = fake_id('kmnp2345')
        self.api.now += 300
        self.add_vm(NAME, replacement, created=self.api.now)
        self.config['vms'].pop(0)
        sandboxes = pool.read_json(self.api.path)
        del sandboxes[FAKE_ID]
        pool.atomic_json(self.api.path, sandboxes)
        self.api.stop_fails = False

        for index, command in enumerate((('vigilar',), ('encender', NAME), self.args(),
                                         ('apagar', NAME)), start=1):
            with self.subTest(command=command):
                if command == ('apagar', NAME):
                    self.api.sandbox(replacement, state='archived')
                else:
                    self.api.sandbox(replacement, state='ready')
                pool.atomic_json(pending, operation)
                self.api.calls.clear()
                code, output, stderr = self.run_cli(*command)
                self.assertEqual(code, 0, stderr)
                self.assertFalse(self.writes())
                self.assertFalse(pending.exists())
                discards = [item for item in self.journal() if item['evento'] == 'operacion_descartada']
                self.assertEqual(len(discards), index)
                self.assertEqual(discards[-1]['operacion'], operation['id'])
                if command[0] == 'pedir':
                    self.assertEqual(self.run_cli('soltar', json.loads(output)['arriendo'])[0], 0)
        self.assertEqual(operation['sandbox_id'], FAKE_ID)

    def test_ronda6_pendiente_sin_identidad_o_ilegible_bloquea_y_avisa_una_vez(self):
        self.config['vms'][0].update(lugares=2, inactividad_min=None)
        token = self.get_lease('en-curso')
        directory = self.state / 'vms' / NAME
        lease_path = directory / 'arriendos' / (token + '.json')
        original_lease = pool.read_json(lease_path)
        pending = directory / 'operacion.json'
        self.api.now += 60
        self.api.sandbox(FAKE_ID, archiveAfter=pool.stamp(self.api.now + 3600))
        legacy = json.dumps({'id': 'f' * 32, 'accion': 'stop', 'credenciales': True,
                             'desde': pool.stamp(self.api.now)})
        for raw in (legacy, '{'):
            with self.subTest(pending=raw):
                pending.write_text(raw)
                self.api.sandbox(FAKE_ID, state='ready')
                self.assertEqual(self.run_cli('vigilar')[0], 0)
                self.assert_unavailable('api', *self.args('nueva'))
                self.assertEqual(self.run_cli('latido', token)[0], 69)
                self.assertEqual(pool.read_json(lease_path), original_lease)
                self.api.sandbox(FAKE_ID, state='archived')
                self.assert_unavailable('api', 'encender', NAME)
                self.assertEqual(pending.read_text(), raw)
                self.assertFalse(self.writes())
        self.assertNotIn('operacion_descartada', {event['evento'] for event in self.journal()})
        self.assertEqual(self.notices, ['Operación pendiente sin identificar en ' + NAME])
        self.assertEqual(self.run_cli('soltar', token)[0], 0)

    def test_ronda6_apagar_registra_una_vez_el_stop_pendiente(self):
        self.api.stop_fails = True
        self.assert_unavailable('api', 'apagar', NAME)
        pending = self.state / 'vms' / NAME / 'operacion.json'
        operation = pool.read_json(pending)
        self.api.sandbox(FAKE_ID, state='archived')
        for _ in range(2):
            code, _, stderr = self.run_cli('apagar', NAME)
            self.assertEqual(code, 0, stderr)
        self.assertFalse(pending.exists())
        self.assertEqual([event.get('operacion') for event in self.journal()
                          if event['evento'] == 'apagada'], [operation['id']])

    def test_reporte_respeta_medidor_pausado_tras_stop_rechazado(self):
        self.assertEqual(self.run_cli('estado')[0], 0)
        self.api.now += 60
        self.api.sandbox(FAKE_ID, state='archiving', stop={'status': 'pending'})
        self.assertEqual(self.run_cli('estado')[0], 0)
        self.api.sandbox(FAKE_ID, state='ready', stop={'status': 'failing'})
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.api.now += 600
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.api.sandbox(FAKE_ID, state='archived', stoppedAt=pool.stamp(self.api.now))
        self.assertEqual(self.run_cli('estado')[0], 0)

        self.api.usage[(FAKE_ID, '2026-11-23T00:00:00Z')] = {
            'seconds': 120, 'dollars': 0.0012, 'running': False,
        }
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split('\t')[2:5], ['0.016667', '0.000000', '0.001200'])
        self.assertEqual(len(self.usage_calls()), 1)

    def test_registro_ajeno_o_invalido_no_recibe_mutaciones(self):
        self.api.sandbox(FAKE_ID, name='ci-ajena')
        self.assertEqual(self.run_cli('apagar', NAME)[0], 75)
        self.assertEqual(self.writes(), [])
        path = self.state / 'vms' / NAME / 'registro.json'
        record = pool.read_json(path)
        record['repo'] = 'otro/repo'
        pool.atomic_json(path, record)
        self.api.calls.clear()
        self.assertEqual(self.run_cli('encender', NAME)[0], 75)
        self.assertFalse(self.api.calls)

    def test_preparar_exclusivo_con_apta_false_y_revision_vieja(self):
        path = self.state / 'vms' / NAME / 'registro.json'
        record = pool.read_json(path)
        record['apta'] = False
        pool.atomic_json(path, record)
        self.assertEqual(self.run_cli(*self.args())[0], 75)
        lease = self.get_lease('prep', 'preparar', '--vm', NAME)
        record.update(apta=True, preparada_en=pool.stamp(NOW + 1), revision_runner='rev-nueva')
        pool.atomic_json(path, record)
        self.assertEqual(self.run_cli(*self.args())[0], 75)
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        self.get_lease()

    def test_preparar_ajeno_o_sin_vm_es_uso_invalido(self):
        for args in (
            ('pedir', '--repo', 'otro/repo', '--corrida', 'prep', '--clase', 'preparar', '--vm', NAME),
            self.args('prep', 'preparar'),
            self.args('normal', 'contract', '--vm', NAME),
            self.args('normal', 'contract', '--prioridad', 'preparar'),
        ):
            self.assertEqual(self.run_cli(*args)[0], 64)
            self.assertFalse(self.api.calls)

    def test_turno_preparar_vivo_bloquea_hasta_que_drene_la_vm(self):
        self.config['vms'][0]['lugares'] = 2
        lease = self.get_lease()
        prepare = self.start_worker(*self.args('prep', 'preparar', '--vm', NAME, '--esperar', '7'))
        self.queue('prep')
        self.assertEqual(self.run_cli(*self.args('tren', 'contract', '--prioridad', 'tren'))[0], 75)
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        token = json.loads(self.result(prepare, 0))['arriendo']
        self.assertEqual(self.run_cli(*self.args('suite'))[0], 75)
        self.assertEqual(self.run_cli('soltar', token)[0], 0)
        self.get_lease('siguiente')

    def test_turno_en_fila_sobrevive_a_registro_reescrito(self):
        token = self.get_lease('prep', 'preparar', '--vm', NAME)
        worker = self.start_worker(*self.args('en-fila', 'contract', '--esperar', '5'))
        self.queue('en-fila')
        path = self.state / 'vms' / NAME / 'registro.json'
        record = pool.read_json(path)
        record.update(preparada_en=pool.stamp(NOW + 1), revision_runner='rev-nueva')
        pool.atomic_json(path, record)
        self.assertEqual(self.run_cli('soltar', token)[0], 0)
        self.assertEqual(json.loads(self.result(worker, 0))['vm'], NAME)

    def test_turno_en_fila_sale_sin_vm_si_prepare_la_deja_no_apta(self):
        token = self.get_lease('prep', 'preparar', '--vm', NAME)
        worker = self.start_worker(*self.args('en-fila', 'contract', '--esperar', '3'))
        self.queue('en-fila')
        path = self.state / 'vms' / NAME / 'registro.json'
        record = pool.read_json(path)
        record.update(apta=False, cpu_robada_pct=9)
        pool.atomic_json(path, record)
        self.assertEqual(self.run_cli('soltar', token)[0], 0)
        stdout, stderr = worker.communicate(timeout=8)
        self.assertEqual(worker.returncode, 75, stderr)
        self.assertFalse(stdout)
        self.assertTrue(stderr.startswith('boat-pool: sin_vm: '), stderr)

    def test_turno_en_fila_conserva_candidatas_al_releer_registros(self):
        self.get_lease('ocupante')
        self.add_vm('vm-otra', fake_id('efgh2345'))
        path = self.state / 'vms' / NAME / 'registro.json'

        def mark_unfit(seconds):
            self.api.now += seconds
            pool.atomic_json(path, {**pool.read_json(path), 'apta': False})

        with patch.object(pool.time, 'monotonic', side_effect=lambda: self.api.now - NOW), \
                patch.object(self.api, 'sleep', side_effect=mark_unfit):
            self.assert_unavailable(
                'sin_vm', *self.args('limitada', 'contract', '--candidatas', NAME, '--esperar', '1'))
        self.assertFalse(self.journal('vm-otra'))

    def test_turno_en_fila_encuentra_otra_vm_que_prepare_deja_apta(self):
        other = 'vm-recién-preparada'
        self.add_vm(other, fake_id('kmnp2345'), apt=False)
        first = self.get_lease('prep-primera', 'preparar', '--vm', NAME)
        second = self.get_lease('prep-segunda', 'preparar', '--vm', other)
        suite = self.start_worker(*self.args('suite-en-fila', 'contract', '--esperar', '5'))
        self.queue('suite-en-fila')
        for name, apt, token in ((other, True, second), (NAME, False, first)):
            path = self.state / 'vms' / name / 'registro.json'
            record = pool.read_json(path)
            record.update(apta=apt, cpu_robada_pct=1 if apt else 9)
            pool.atomic_json(path, record)
            self.assertEqual(self.run_cli('soltar', token)[0], 0)
        self.assertEqual(json.loads(self.result(suite, 0))['vm'], other)

    def test_pedir_sin_espera_tolera_lock_breve(self):
        with contextlib.ExitStack() as locks:
            locks.enter_context(pool.lock(self.state / 'vms' / NAME / 'lock'))
            with patch.object(self.api, 'sleep', lambda _: locks.close()):
                self.get_lease()

    def test_estado_texto_muestra_arriendos_vivos(self):
        token = self.get_lease('suite-visible')
        code, output, stderr = self.run_cli('estado')
        self.assertEqual(code, 0, stderr)
        self.assertIn(f'{token}\tsuite-visible\tcontract', output)

    def test_rangos_de_ttl_y_espera(self):
        for flag, invalid in (('--ttl', '299'), ('--ttl', '3601'), ('--ttl', 'nan'),
                              ('--esperar', '-1'), ('--esperar', '7201'), ('--esperar', 'inf')):
            with self.subTest(flag=flag, invalid=invalid):
                self.assertEqual(self.run_cli(*self.args('corrida', 'contract', flag, invalid))[0], 64)
        self.assertEqual(self.run_cli('latido', 'inventado', '--ttl', '3599')[0], 69)
        self.assertEqual(self.run_cli('latido', 'inventado', '--ttl', '3601')[0], 64)
        self.assertFalse(self.api.calls)
        self.get_lease('maxima', 'contract', '--esperar', '7200', '--ttl', '3600')

    def test_vigilar_apaga_solo_registradas_tras_vencimiento_e_inactividad(self):
        other = fake_id('zyxw2345')
        self.api.sandbox(other, name='ajena')
        self.get_lease('caduca', 'contract', '--ttl', '300')
        self.api.now += 300 + 30 * 60 - 1
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [])
        self.api.now += 1
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [('POST', '/sandboxes/' + FAKE_ID + '/stop', None)])
        self.assertEqual(sum(item['evento'] == 'apagada' for item in self.journal()), 1)
        self.assertTrue(all(other not in route and 'ajena' not in route for _, route, _ in self.api.calls))

    def test_vigilar_renueva_vm_ociosa_con_lote_y_la_apaga_al_liberarlo(self):
        self.api.now += 30 * 60 + 1
        self.reserve(classes='e2e')
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        path = '/sandboxes/' + FAKE_ID
        self.assertEqual(self.writes(), [('PATCH', path, {'ttlSeconds': 9000})])
        self.assertNotIn('apagada', [item['evento'] for item in self.journal()])

        self.api.calls.clear()
        self.assertEqual(self.run_cli('liberar-reserva', '--repo', REPO, '--lote', 'lote')[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [('POST', path + '/stop', None)])
        self.assertIn('apagada', [item['evento'] for item in self.journal()])

    def test_vigilar_apaga_vm_ociosa_con_lote_si_no_puede_acreditar_el_piso(self):
        self.api.now += 30 * 60 + 1
        self.reserve(classes='e2e')
        path = '/sandboxes/' + FAKE_ID
        for limits in ({**LIMITS, 'wallet': {'balanceDollars': 0}},
                       {**LIMITS, 'planIncluded': {'vmHoursRemaining': 0}}, {'ok': False}):
            with self.subTest(limits=limits), patch.object(self.api, 'limits', limits):
                self.api.sandbox(FAKE_ID, state='ready', archiveAfter=pool.stamp(NOW + 9000))
                self.api.calls.clear()
                self.assertEqual(self.run_cli('vigilar')[0], 0)
                self.assertEqual(self.writes(), [('POST', path + '/stop', None)])
                self.assertEqual(self.api.calls[0][:2], ('GET', '/limits'))
                self.assertEqual(sum(route == '/limits' for _, route, _ in self.api.calls), 1)

    def test_vigilar_lanza_despertar_para_vm_cubierta_sin_esperar_el_arranque(self):
        self.reserve(classes='e2e')
        self.api.sandbox(FAKE_ID, state='archived')
        self.wake_jobs.clear()

        def launch(repo, state):
            with pool.lock(state / 'vms' / NAME / 'lock', wait=False) as acquired:
                self.assertTrue(acquired)
            self.wake_jobs.append(repo)

        self.assertEqual(self.run_cli('vigilar', wake_launcher=launch)[0], 0)
        self.assertEqual(self.wake_jobs, [REPO])
        self.assertFalse(self.writes())
        self.assertEqual(self.api.sleeps, 0)

        repo, = self.wake_jobs
        self.assertEqual(self.run_cli('despertar', '--repo', repo)[0], 0)
        self.assertEqual([route for route, _ in self.resume_posts()], ['/sandboxes/' + FAKE_ID + '/resume'])

    def test_vigilar_apaga_vm_ociosa_con_reserva_de_relevo_viva(self):
        self.api.now += 30 * 60 + 1
        self.assertEqual(self.run_cli('reservar', '--repo', REPO, '--lote', 'relevo', '--clases', 'e2e',
                                      '--vence', str(self.api.now + 900))[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [('POST', '/sandboxes/' + FAKE_ID + '/stop', None)])
        self.assertIn('apagada', [item['evento'] for item in self.journal()])
        self.assertFalse(self.wake_jobs)

    def test_vigilar_doble_apagado_concurrente(self):
        self.config['vms'][0]['inactividad_min'] = 0
        workers = [self.start_worker('vigilar') for _ in range(2)]
        for worker_process in workers:
            self.result(worker_process, 0)
        self.assertEqual(sum(item['evento'] == 'apagada' for item in self.journal()), 1)
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['state'], 'archived')

    def test_ronda5_encendida_legacy_no_reinicia_inactividad(self):
        self.api.now += 1800
        journal = self.state / 'vms' / NAME / 'eventos.jsonl'
        pool.append_event(journal, {'evento': 'encendida', 'en': pool.stamp(self.api.now)})
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [('POST', '/sandboxes/' + FAKE_ID + '/stop', None)])

    def test_inactividad_nula_y_plazo_propio(self):
        self.config['vms'][0]['inactividad_min'] = None
        self.api.sandbox(FAKE_ID, archiveAfter=None)
        shortened = fake_id('kmnp2345')
        self.add_vm('vm-plazo-propio', shortened, overrides={'inactividad_min': 10})
        self.api.sandbox(shortened, ttlSeconds=7800, archiveAfter=pool.stamp(NOW + 7800))
        self.api.now += 599
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [])
        self.api.now += 1
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.api.now += 31 * 60
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [('POST', '/sandboxes/' + shortened + '/stop', None)])
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['state'], 'ready')

    def test_renueva_ttl_de_vm_activa_con_menos_de_dos_horas(self):
        archived = fake_id('efgh2345')
        limit = fake_id('nprt2345')
        self.add_vm('vm-detenida', archived, remote_state='archived')
        self.add_vm('vm-en-limite', limit)
        for vm in self.config['vms']:
            vm['inactividad_min'] = None
        for identifier, remaining in ((FAKE_ID, 3600), (archived, 600), (limit, pool.RENEW_BEFORE)):
            self.api.sandbox(identifier, archiveAfter=pool.stamp(self.api.now + remaining))
        self.get_lease()
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        # Sólo una VM viva renueva, y nunca más allá del TTL máximo.
        self.assertEqual(self.writes(), [('PATCH', '/sandboxes/' + FAKE_ID, {'ttlSeconds': pool.TTL_MAX})])
        self.assertEqual(pool.read_json(self.api.path)[archived]['state'], 'archived')

    def test_avisa_si_falla_renovacion_o_no_hay_endpoint_de_retencion(self):
        self.api.sandbox(FAKE_ID, archiveAfter=pool.stamp(NOW + 3600))
        self.api.extend_fails = True
        self.get_lease()
        archived = fake_id('kmnp2345')
        self.add_vm('vm-detenida', archived, remote_state='archived')
        self.api.sandbox(archived, stoppedAt=pool.stamp(NOW - 13 * 86400))
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        log = (self.state / 'avisos.log').read_text()
        self.assertIn('No se pudo renovar el plazo de Boat de ' + NAME, log)
        self.assertIn('Retención de disco cerca del límite para vm-detenida', log)
        self.assertNotIn(MOCK_KEY, log)

    def test_aviso_retencion_se_mide_desde_stopped_at(self):
        self.api.sandbox(FAKE_ID, state='archived', archiveAfter=pool.stamp(NOW + 7 * 86400),
                         stoppedAt=pool.stamp(NOW - 12 * 86400 + 1))
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertFalse(self.notices)
        self.api.now += 1
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.notices, ['Retención de disco cerca del límite para ' + NAME])
        self.assertFalse(self.writes())

    def measure_disk(self, occupied, *, age=0):
        pool.atomic_json(self.state / 'vms' / NAME / 'disco.json',
                         {'ocupado_pct': occupied, 'medido': self.api.now - age})
        self.assertEqual(self.run_cli('vigilar')[0], 0)

    def test_aviso_de_disco_al_pasar_de_80_y_resuelto_al_bajar_de_75(self):
        notice = 'Disco de ' + NAME + ' por encima de 80 % en espacio o en inodos'
        self.api.now += 60
        for occupied, delivered in ((80, 0), (81, 1), (93, 1), (76, 1), (75, 1), (81, 1), (74, 1), (80, 1), (81, 2)):
            with self.subTest(occupied=occupied, delivered=delivered):
                self.measure_disk(occupied)
                self.assertEqual(self.notices, [notice] * delivered)

    def test_aviso_de_disco_se_mantiene_con_la_vm_ocupada(self):
        self.api.now += 60
        self.measure_disk(90)
        with pool.lock(self.state / 'vms' / NAME / 'lock'):
            self.measure_disk(90)
        self.measure_disk(90)
        self.assertEqual(len(self.notices), 1)

    def test_aviso_de_disco_ignora_una_medida_vieja_o_anterior_a_preparar(self):
        self.measure_disk(90, age=1)
        self.api.now += 86400
        self.measure_disk(90, age=pool.DISK_FRESH + 1)
        self.assertFalse(self.notices)
        self.measure_disk(90, age=pool.DISK_FRESH)
        self.assertEqual(len(self.notices), 1)

    def test_aviso_de_disco_no_se_repite_tras_una_medida_que_no_cuenta(self):
        path = self.state / 'vms' / NAME / 'disco.json'
        def expire():
            self.api.now += pool.DISK_FRESH + 1
        for name, lose in (('vencida', expire), ('ilegible', lambda: path.write_text('[]')), ('ausente', path.unlink)):
            with self.subTest(name):
                self.api.now += 60
                self.measure_disk(74)
                self.notices.clear()
                self.measure_disk(90)
                lose()
                self.assertEqual(self.run_cli('vigilar')[0], 0)
                self.measure_disk(90)
                self.assertEqual(len([notice for notice in self.notices if 'Disco' in notice]), 1)

    def test_medida_de_disco_danada_no_detiene_la_vigilancia(self):
        self.api.limits['wallet']['balanceDollars'] = 9
        path = self.state / 'vms' / NAME / 'disco.json'
        for damaged in ('', '[]', '{}', '{"ocupado_pct": "90", "medido": 1}', '{"ocupado_pct": 90, "medido": NaN}'):
            with self.subTest(damaged=damaged):
                path.write_text(damaged)
                self.assertEqual(self.run_cli('vigilar')[0], 0)
                self.assertEqual(len(self.notices), 1)
                self.assertIn('monedero_usd', self.notices[0])

    def test_ronda10_auto_stop_acotado_al_conceder_y_reanudar(self):
        self.api.sandbox(FAKE_ID, archiveAfter=pool.stamp(NOW + 3600))
        lease = self.get_lease()
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        self.api.now += 60
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        path = '/sandboxes/' + FAKE_ID
        self.assertEqual(self.writes(), [('PATCH', path, {'ttlSeconds': 9000})])
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['archiveAfter'], pool.stamp(NOW + 9000))

        self.api.sandbox(FAKE_ID, state='archived')
        self.api.calls.clear()
        self.get_lease()
        self.assertEqual(self.writes(), [
            ('POST', path + '/resume', {'noEnv': True, 'type': 'large', 'ttlSeconds': 9000}),
        ])

    def test_ronda10_latido_reusa_auto_stop_y_tolera_patch_fallido(self):
        lease = self.get_lease('suite', 'contract', '--ttl', '3600')
        self.api.calls.clear()
        self.api.now += 1800
        self.assertEqual(self.run_cli('latido', lease, '--ttl', '3600')[0], 0)
        self.assertFalse(self.api.calls)

        path = '/sandboxes/' + FAKE_ID
        self.api.now += 1
        self.api.extend_fails = True
        self.assertEqual(self.run_cli('latido', lease)[0], 0)
        self.assertEqual(self.api.calls, [('PATCH', path, {'ttlSeconds': 9000})])
        self.api.extend_fails = False
        self.api.calls.clear()
        self.assertEqual(self.run_cli('latido', lease)[0], 0)
        self.assertEqual(self.run_cli('latido', lease)[0], 0)
        self.assertEqual(self.api.calls, [('PATCH', path, {'ttlSeconds': 9000})])

    def test_ronda10_vigilar_renueva_auto_stop_mientras_acepta_un_turno(self):
        self.api.sandbox(FAKE_ID, archiveAfter=pool.stamp(NOW + 604800))
        turn = {'repo': REPO, 'clase': 'contract'}
        with patch.object(pool.Pool, 'turns', return_value=[turn]):
            self.assertEqual(self.run_cli('vigilar')[0], 0)
        path = '/sandboxes/' + FAKE_ID
        self.assertEqual(self.writes(), [('PATCH', path, {'ttlSeconds': 9000})])

        self.api.sandbox(FAKE_ID, archiveAfter=pool.stamp(NOW + 3600))
        self.api.calls.clear()
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertFalse(self.writes())

    def test_ronda11_vigilar_comprueba_auto_stop_de_vm_ociosa(self):
        stop = ('POST', '/sandboxes/' + FAKE_ID + '/stop', None)
        for ttl, remaining, should_stop in (
            (604800, 9061, True),
            (604800, 8500, False),
            (9000, 9061, True),
            (9000, 3000, False),
        ):
            with self.subTest(ttl=ttl, remaining=remaining):
                deadline = pool.stamp(NOW + remaining)
                self.api.sandbox(FAKE_ID, state='ready', ttlSeconds=ttl, archiveAfter=deadline)
                self.api.calls.clear()
                code, _, stderr = self.run_cli('vigilar')
                self.assertEqual(code, 0, stderr)
                self.assertEqual(self.writes(), [stop] if should_stop else [])
                vm = pool.read_json(self.api.path)[FAKE_ID]
                self.assertEqual(vm['state'], 'archived' if should_stop else 'ready')
                self.assertEqual(vm['ttlSeconds'], ttl)
                self.assertEqual(vm['archiveAfter'], deadline)

    def test_ronda13_vigilar_apaga_en_el_primer_ciclo_con_siete_dias_restantes(self):
        deadline = pool.stamp(NOW + 604800)
        self.api.sandbox(FAKE_ID, ttlSeconds=604800, archiveAfter=deadline)
        code, _, stderr = self.run_cli('vigilar')
        self.assertEqual(code, 0, stderr)
        vm = pool.read_json(self.api.path)[FAKE_ID]
        self.assertEqual(vm['state'], 'archived')
        self.assertEqual(vm['archiveAfter'], deadline)
        self.assertEqual(self.writes(), [('POST', '/sandboxes/' + FAKE_ID + '/stop', None)])
        self.assertEqual(self.notices, ['Plazo de Boat sin acotar para ' + NAME])

    def test_ronda13_vigilar_reintenta_apagado_sin_alargar_plazo_omitido(self):
        deadline = pool.stamp(NOW + 604800)
        self.api.sandbox(FAKE_ID, ttlSeconds=604800, archiveAfter=deadline)
        transport = self.api.transport
        path = '/sandboxes/' + FAKE_ID
        stop_path = path + '/stop'

        def omit_deadline_and_timeout_stop(method, route, headers, body, timeout):
            if route == stop_path and method == 'POST':
                self.api.calls.append((method, route, body))
                raise TimeoutError('POST no llegó a Boat')
            result = transport(method, route, headers, body, timeout)
            if route == path and method == 'GET':
                del result['sandbox']['archiveAfter']
            return result

        deadlines = []
        with patch.object(self.api, 'transport', side_effect=omit_deadline_and_timeout_stop):
            for cycle in range(1, 33):
                self.api.now = NOW + cycle * 300
                self.assertEqual(self.run_cli('vigilar')[0], 0)
                deadlines.append(pool.read_json(self.api.path)[FAKE_ID]['archiveAfter'])
            writes = self.writes()
            self.api.now += 1
            self.assertEqual(self.run_cli('vigilar')[0], 0)
        warning = 'Plazo de Boat sin acotar para ' + NAME
        with self.subTest(comprobacion='plazos'):
            self.assertEqual((min(deadlines), max(deadlines)), (deadline, deadline))
        with self.subTest(comprobacion='peticiones'):
            self.assertEqual(sum(method == 'PATCH' for method, _, _ in writes), 0)
            self.assertEqual(writes, [('POST', stop_path, None)] * 32)
            self.assertEqual(self.writes(), writes)
        self.assertEqual(self.notices, [warning])
        self.assertEqual(pool.read_json(self.state / 'avisos.json'), {'ttl:' + NAME: warning})

    def test_ronda13_vigilar_no_hace_patch_ocioso_en_30_ciclos(self):
        no_deadline = fake_id('nprt2345')
        patch_timeout = fake_id('efgh2345')
        self.add_vm('vm-sin-plazo', no_deadline)
        self.add_vm('vm-timeout-patch', patch_timeout)
        deadlines = {identifier: pool.stamp(NOW + remaining) for identifier, remaining in (
            (FAKE_ID, 8500), (no_deadline, 8500), (patch_timeout, 604800),
        )}
        for identifier, deadline in deadlines.items():
            self.api.sandbox(identifier, ttlSeconds=604800, archiveAfter=deadline)
        self.api.stop_fails = True
        transport = self.api.transport

        def partial_response(method, path, headers, body, timeout):
            if method == 'PATCH' and path == '/sandboxes/' + patch_timeout:
                self.api.calls.append((method, path, body))
                raise TimeoutError('PATCH no llegó a Boat')
            result = transport(method, path, headers, body, timeout)
            if method == 'GET' and path == '/sandboxes/' + no_deadline:
                del result['sandbox']['archiveAfter']
            if method in ('GET', 'PATCH') and path == '/sandboxes/' + FAKE_ID:
                del result['sandbox']['ttlSeconds']
            return result

        with patch.object(self.api, 'transport', side_effect=partial_response):
            for cycle in range(30):
                self.api.now = NOW + cycle * 300
                self.assertEqual(self.run_cli('vigilar')[0], 0)
        sandboxes = pool.read_json(self.api.path)
        for identifier, deadline in deadlines.items():
            with self.subTest(vm=identifier):
                path = '/sandboxes/' + identifier
                writes = [call for call in self.writes() if call[1] in (path, path + '/stop')]
                stop_count = 24 if identifier == FAKE_ID else 30
                self.assertEqual(sum(method == 'PATCH' for method, _, _ in writes), 0)
                self.assertEqual(writes, [('POST', path + '/stop', None)] * stop_count)
                self.assertEqual(sandboxes[identifier]['archiveAfter'], deadline)

    def test_ronda13_vigilar_comprueba_tolerancia_y_plazo_invalido(self):
        over_limit = fake_id('nprt2345')
        malformed = fake_id('efgh2345')
        self.add_vm('vm-limite-61', over_limit)
        self.add_vm('vm-plazo-invalido', malformed)
        self.api.sandbox(FAKE_ID, archiveAfter=pool.stamp(NOW + 9060))
        self.api.sandbox(over_limit, archiveAfter=pool.stamp(NOW + 9061))
        self.api.sandbox(malformed, archiveAfter='fecha inválida')
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertCountEqual(self.writes(), [
            ('POST', '/sandboxes/' + identifier + '/stop', None)
            for identifier in (over_limit, malformed)
        ])
        self.assertCountEqual(self.notices, [
            'Plazo de Boat sin acotar para vm-limite-61',
            'Plazo de Boat sin acotar para vm-plazo-invalido',
        ])

    def test_ronda13_vigilar_mide_tolerancia_al_recibir_el_get(self):
        deadline = pool.stamp(NOW + 9061)
        self.api.sandbox(FAKE_ID, archiveAfter=deadline)
        transport = self.api.transport

        def delayed_get(method, path, headers, body, timeout):
            if method == 'GET' and path == '/sandboxes/' + FAKE_ID:
                self.api.now = NOW + 1
            return transport(method, path, headers, body, timeout)

        with patch.object(self.api, 'transport', side_effect=delayed_get):
            code, _, stderr = self.run_cli('vigilar')
        self.assertEqual(code, 0, stderr)
        self.assertFalse(self.writes())
        self.assertFalse(self.notices)
        self.assertEqual(pool.read_json(self.api.path)[FAKE_ID]['archiveAfter'], deadline)

    def test_r14_control_vm_recien_preparada_con_inactividad_de_20_minutos(self):
        self.config['vms'][0]['inactividad_min'] = 20
        target = f'/sandboxes/{FAKE_ID}'
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [('POST', target + '/stop', None)])
        self.assertEqual(self.notices, ['Plazo de Boat sin acotar para ' + NAME])
        self.api.calls.clear()
        token = self.get_lease()
        self.assertEqual(self.writes(), [('POST', target + '/resume', {
            'noEnv': True, 'type': 'large', 'ttlSeconds': 8400,
        })])
        self.api.calls.clear()
        self.api.now += 600
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertFalse(self.writes())
        self.assertEqual(self.run_cli('latido', token)[0], 0)
        self.assertEqual(self.run_cli('soltar', token)[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertFalse(self.writes())
        self.api.now += 1200
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.writes(), [('POST', target + '/stop', None)])

    def assert_r14_apagado_tras_inactividad(self):
        self.api.calls.clear()
        stopped = [('POST', f'/sandboxes/{FAKE_ID}/stop', None)]
        for elapsed in range(300, 1801, 300):
            self.api.now += 300
            deadline = pool.read_json(self.api.path)[FAKE_ID]['archiveAfter']
            self.assertLessEqual(pool.epoch(deadline) - self.api.now, pool.SUITE_MAX + 1800 + 60)
            self.assertEqual(self.run_cli('vigilar')[0], 0)
            self.assertEqual(self.writes(), [] if elapsed < 1800 else stopped)
        self.assertEqual(self.notices, [])

    def test_r14_control_ocupada_a_ociosa(self):
        token = self.get_lease('suite', 'contract', '--ttl', '900')
        for _ in range(24):
            self.api.now += 300
            self.assertEqual(self.run_cli('latido', token, '--ttl', '900')[0], 0)
            self.assertEqual(self.run_cli('vigilar')[0], 0)
            deadline = pool.read_json(self.api.path)[FAKE_ID]['archiveAfter']
            self.assertGreaterEqual(pool.epoch(deadline) - self.api.now, pool.SUITE_MAX - 300)
        self.assertEqual(self.run_cli('soltar', token)[0], 0)
        self.assert_r14_apagado_tras_inactividad()

    def test_r14_control_encender_a_ociosa(self):
        self.api.sandbox(FAKE_ID, state='archived', archiveAfter=None)
        self.assertEqual(self.run_cli('encender', NAME)[0], 0)
        self.assert_r14_apagado_tras_inactividad()

    def test_ronda11_pedir_corrige_ttl_heredado(self):
        self.api.sandbox(FAKE_ID, ttlSeconds=604800, archiveAfter=pool.stamp(NOW + 8500))
        self.get_lease()
        self.assertEqual(self.writes(), [('PATCH', '/sandboxes/' + FAKE_ID, {'ttlSeconds': 9000})])

    def test_ronda11_latido_corrige_ttl_omitido(self):
        lease = self.get_lease()
        cache = self.state / 'vms' / NAME / 'auto-stop.json'
        pool.atomic_json(cache, {'id': FAKE_ID, 'archiveAfter': NOW + 8500})
        sandboxes = pool.read_json(self.api.path)
        del sandboxes[FAKE_ID]['ttlSeconds']
        pool.atomic_json(self.api.path, sandboxes)
        self.api.calls.clear()
        code, _, stderr = self.run_cli('latido', lease)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.writes(), [('PATCH', '/sandboxes/' + FAKE_ID, {'ttlSeconds': 9000})])
        self.assertEqual(pool.read_json(cache)['ttlSeconds'], 9000)

    def test_aviso_de_llave_correcta_y_piso_sin_duplicar(self):
        expire = pool.stamp(NOW + 3 * 86400)
        self.api.keys = [
            {'keyPrefix': 'otro', 'keyLastFour': MOCK_KEY[-4:], 'expiresAt': pool.stamp(NOW + 10000)},
            {'keyPrefix': 'boat_demo', 'keyLastFour': MOCK_KEY[-4:], 'expiresAt': expire},
        ]
        self.api.limits['wallet']['balanceDollars'] = 9
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        log = (self.state / 'avisos.log').read_text()
        self.assertEqual(len(log.splitlines()), 2)
        self.assertEqual(len(self.notices), 2)
        self.assertIn(expire, log)
        self.assertIn('monedero_usd', log)
        self.assertNotIn(MOCK_KEY, log)
        self.api.keys = []
        self.assertEqual(self.run_cli('vigilar')[0], 0)
        self.assertIn('No se pudo comprobar el vencimiento', (self.state / 'avisos.log').read_text())

    def test_corte_diario_de_uso_y_contadores_tras_concesion_concurrente(self):
        self.api.now += 60
        cutoff = self.api.now
        self.api.sandbox(FAKE_ID, state='archived')
        transport = self.api.transport
        triggered = False

        def ask_while_reading_inventory(method, route, headers, body, timeout):
            nonlocal triggered
            if 'include=cost' in route and not triggered:
                triggered = True
                self.api.now += 2
                self.get_lease('concedida-despues-del-corte')
            return transport(method, route, headers, body, timeout)

        with patch.object(self.api, 'transport', side_effect=ask_while_reading_inventory):
            code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        route, = self.usage_calls()
        until, = parse_qs(urlsplit(route).query)['until']
        self.assertEqual(pool.epoch(until), cutoff)
        self.assertEqual(output.split()[5:7], ['0', '0'])

    def test_reporte_consulta_ventanas_utc_y_todos_los_ids_del_dia(self):
        day_before = '2026-11-22T00:00:00Z'
        today = '2026-11-23T00:00:00Z'
        start = pool.epoch(today)
        next_id = fake_id('efgh2345')
        xlarge = fake_id('nprt2345')
        record_path = self.state / 'vms' / NAME / 'registro.json'
        record = pool.read_json(record_path)
        record['preparada_en'] = pool.stamp(start - 3600)
        pool.atomic_json(record_path, record)
        self.api.now = start
        self.api.sandbox(FAKE_ID, state='archived', createdAt=record['preparada_en'])
        lease = self.get_lease('misma')
        self.assertEqual(self.run_cli('soltar', lease)[0], 0)
        self.get_lease('misma')

        self.api.now = NOW
        self.add_vm('vm-grande', xlarge, overrides={'tipo': 'xlarge'}, created=start + 10)
        record.update(id=next_id, preparada_en=pool.stamp(start + 3600))
        pool.atomic_json(record_path, record)
        self.api.sandbox(next_id, createdAt=record['preparada_en'])
        self.api.usage = {
            (FAKE_ID, day_before): {'seconds': 7200, 'dollars': 0.072},
            (FAKE_ID, today): {'seconds': 7200, 'dollars': 0.072},
            (next_id, today): {'seconds': 14400, 'dollars': 0.144},
            (xlarge, today): {'sandboxType': 'xlarge', 'billingMultiplier': 50 / 9,
                              'seconds': 20000, 'dollars': 0.20},
        }
        self.api.calls.clear()
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        self.assertFalse(stderr)
        self.assertEqual([row.split('\t') for row in output.splitlines()], [
            ['2026-11-22', '0.000000', '1.000000', '0.000000', '0.072000', '0', '0', '0.000000', '0.000000'],
            ['2026-11-23', '0.000000', '3.000000', '1.000000', '0.416000', '1', '1', '0.000000', '0.000000'],
        ])
        calls = [(urlsplit(route).path.split('/')[2], parse_qs(urlsplit(route).query))
                 for route in self.usage_calls()]
        self.assertCountEqual(calls, [
            (FAKE_ID, {'since': [day_before], 'until': [today]}),
            *((identifier, {'since': [today], 'until': [pool.stamp(NOW)]})
              for identifier in (FAKE_ID, next_id, xlarge)),
        ])
        self.assertEqual([event['id'] for event in self.journal() if event['evento'] == 'registro'],
                         [FAKE_ID, next_id])

    def test_reporte_marca_pool_na_si_un_id_historico_ya_no_existe(self):
        self.get_lease()
        self.api.now += 300
        next_id = fake_id('efgh2345')
        path = self.state / 'vms' / NAME / 'registro.json'
        record = pool.read_json(path)
        record.update(id=next_id, preparada_en=pool.stamp(self.api.now))
        pool.atomic_json(path, record)
        self.api.sandbox(next_id)
        sandboxes = pool.read_json(self.api.path)
        del sandboxes[FAKE_ID]
        pool.atomic_json(self.api.path, sandboxes)
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0)
        self.assertEqual(output.split()[1:], ['NA', 'NA', 'NA', 'NA', '0', '1', '0.000000', '0.000000'])
        self.assertIn(f'{NAME}: Boat devolvió HTTP 404', stderr)
        self.assertCountEqual([urlsplit(route).path for route in self.usage_calls()],
                              [f'/sandboxes/{identifier}/usage' for identifier in (FAKE_ID, next_id)])

    def test_ronda6_dia_posterior_sin_registro_de_retiro_da_na(self):
        self.get_lease()
        record = self.state / 'vms' / NAME / 'registro.json'
        record.unlink()
        self.api.now += 86400
        self.api.calls.clear()
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-24')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn('falta registro de retiro', stderr)
        self.assertFalse(self.usage_calls())

    def retire(self, *, delete_sandbox=True):
        self.assertEqual(self.run_cli('apagar', NAME)[0], 0)
        record = self.state / 'vms' / NAME / 'registro.json'
        record.rename(record.with_name(f'registro.retirado-{int(self.api.now * 10**9)}.json'))
        if delete_sandbox:
            sandboxes = pool.read_json(self.api.path)
            del sandboxes[FAKE_ID]
            pool.atomic_json(self.api.path, sandboxes)
        self.api.calls.clear()

    def test_ronda5_dia_posterior_al_retiro_sin_consultas(self):
        self.api.now += 2
        self.retire()
        self.api.now += 86400
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-24')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:7], ['0.000000'] * 4 + ['0', '0'])
        self.assertFalse(stderr)
        self.assertFalse(any(FAKE_ID in route for _, route, _ in self.api.calls))

    def test_ronda6_retiro_despues_de_medianoche_consulta_hasta_el_dia_del_retiro(self):
        day = '2026-11-24'
        midnight = int(pool.epoch(day + 'T00:00:00Z'))
        self.api.now = midnight - 300
        self.assertEqual(self.run_cli('soltar', self.get_lease())[0], 0)
        self.api.now = midnight + 300
        self.api.sandbox(FAKE_ID, state='archived', stoppedAt=pool.stamp(midnight + 120))
        directory = self.state / 'vms' / NAME
        (directory / 'registro.json').rename(
            directory / f'registro.retirado-{self.api.now * 10**9}.json')
        self.config['vms'].clear()
        self.api.usage[FAKE_ID, day + 'T00:00:00Z'] = {'seconds': 240, 'dollars': 0.0024}
        for deleted in (False, True):
            if deleted:
                pool.atomic_json(self.api.path, {})
            self.api.calls.clear()
            code, output, stderr = self.run_cli('reporte', '--dia', day)
            self.assertEqual(code, 0, stderr)
            self.assertEqual(output.split()[4], 'NA' if deleted else '0.002400')
            self.assertEqual(len(self.usage_calls()), 1)
            if deleted:
                self.assertIn('HTTP 404', stderr)
            else:
                self.assertFalse(stderr)
        self.api.now += 86400
        self.api.calls.clear()
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-25')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['0.000000'] * 4)
        self.assertFalse(stderr)
        self.assertFalse(self.usage_calls())

    def test_ronda7_cierre_invalido_marca_na_desde_preparada(self):
        directory = self.state / 'vms' / NAME
        record = directory / 'registro.json'
        previous_day = '2026-11-22'
        other_id = fake_id('efgh2345')
        self.add_vm('vm-anterior', other_id, created=NOW - 86400)
        self.api.usage[other_id, previous_day + 'T00:00:00Z'] = {'seconds': 240, 'dollars': 0.0024}
        self.api.now = NOW + 86400
        for reason, suffix in (
                ('segundos', int(NOW)),
                ('milisegundos', int(NOW) * 1000),
                ('no entero', 'fecha-invalida'),
                ('antes de preparada_en', (int(NOW) - 2) * 10**9),
                ('posterior a ahora', (int(self.api.now) + 2) * 10**9)):
            with self.subTest(reason=reason):
                marker = record.with_name(f'registro.retirado-{suffix}.json')
                record.rename(marker)
                try:
                    self.api.calls.clear()
                    code, output, stderr = self.run_cli('reporte')
                    self.assertEqual(code, 0, stderr)
                    rows = [row.split()[:5] for row in output.splitlines()]
                    self.assertEqual(rows, [
                        [previous_day, '0.000000', '0.033333', '0.000000', '0.002400'],
                        ['2026-11-23'] + ['NA'] * 4,
                        ['2026-11-24'] + ['NA'] * 4,
                    ])
                    for day in ('2026-11-23', '2026-11-24'):
                        self.assertIn(f'reporte {day}: {NAME}: cierre de retiro inválido', stderr)
                    self.assertFalse(any(FAKE_ID in route for route in self.usage_calls()))
                    code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-24')
                    self.assertEqual(code, 0, stderr)
                    self.assertEqual(output.split()[:5], rows[-1])
                finally:
                    marker.rename(record)

    def test_cierre_con_medio_segundo_de_margen_da_na(self):
        record = self.state / 'vms' / NAME / 'registro.json'
        pool.atomic_json(record, {**pool.read_json(record), 'preparada_en': NOW})
        record.rename(record.with_name(f'registro.retirado-{int(NOW) * 10**9 + 500_000_000}.json'))
        self.api.now += 60
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn('cierre de retiro inválido', stderr)
        self.assertFalse(self.usage_calls())

    def test_cierre_con_dos_segundos_de_margen_es_valido(self):
        record = self.state / 'vms' / NAME / 'registro.json'
        pool.atomic_json(record, {**pool.read_json(record), 'preparada_en': NOW})
        record.rename(record.with_name(f'registro.retirado-{(int(NOW) + 2) * 10**9}.json'))
        self.api.now += 86400 + 60
        self.api.usage[FAKE_ID, '2026-11-23T00:00:00Z'] = {'seconds': 600, 'dollars': 0.006}
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        self.assertEqual([row.split()[4] for row in output.splitlines()], ['0.006000', '0.000000'])
        self.assertFalse(stderr)
        self.assertEqual(len(self.usage_calls()), 1)

    def test_cierre_con_margen_insuficiente_para_created_at_da_na(self):
        directory = self.state / 'vms' / NAME
        record = directory / 'registro.json'
        pool.atomic_json(record, {**pool.read_json(record), 'preparada_en': NOW - 2})
        pool.append_event(directory / 'eventos.jsonl', {
            'evento': 'registro', 'en': pool.stamp(NOW), 'id': FAKE_ID,
            'creada_en': pool.stamp(NOW),
        })
        record.rename(record.with_name(f'registro.retirado-{int(NOW) * 10**9 + 500_000_000}.json'))
        self.api.now += 60
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn('cierre de retiro inválido', stderr)
        self.assertFalse(self.usage_calls())

    def test_cierre_cerca_de_medianoche_conserva_consulta_del_dia_siguiente(self):
        day = '2026-11-24'
        midnight = int(pool.epoch(day + 'T00:00:00Z'))
        record = self.state / 'vms' / NAME / 'registro.json'
        record.rename(record.with_name(f'registro.retirado-{midnight * 10**9 + 1}.json'))
        self.api.now = midnight + 60
        self.api.usage[FAKE_ID, day + 'T00:00:00Z'] = {'seconds': 1, 'dollars': 0.001}
        code, output, stderr = self.run_cli('reporte', '--dia', day)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[4], '0.001000')
        self.assertEqual(len(self.usage_calls()), 1)
        self.assertFalse(stderr)

    def test_ronda8_diario_conserva_fraccion_de_created_at(self):
        created = '2026-11-23T11:59:59.999999831Z'
        self.api.sandbox(FAKE_ID, createdAt=created)
        self.api.now = NOW + 3600
        code, _, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertFalse(stderr)
        event, = self.journal()
        self.assertEqual(event['creada_en'], created)

    def test_reporte_valida_retiro_con_el_corte_inicial(self):
        record = self.state / 'vms' / NAME / 'registro.json'
        retired_at = int(NOW) + 1
        marker = record.with_name(f'registro.retirado-{retired_at * 10**9}.json')
        record.rename(marker)
        read_json = pool.read_json

        def read_after_retirement(path):
            if path == marker:
                self.api.now = retired_at
            return read_json(path)

        with patch.object(pool, 'read_json', side_effect=read_after_retirement):
            code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn('cierre de retiro inválido', stderr)
        self.assertFalse(self.usage_calls())

        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['0.000000'] * 4)
        self.assertFalse(stderr)
        self.assertEqual(len(self.usage_calls()), 1)

    def test_ronda7_actividad_sin_id_entre_periodos_marca_na(self):
        self.api.now = NOW + 60
        self.retire(delete_sandbox=False)
        next_id = fake_id('efgh2345')
        self.api.now = NOW + 2 * 86400 + 60
        self.config['vms'].clear()
        self.add_vm(identifier=next_id, created=NOW + 2 * 86400)
        journal = self.state / 'vms' / NAME / 'eventos.jsonl'
        original = journal.read_text()
        for kind, counts in (('concedido', ['0', '1']), ('arranque', ['1', '0'])):
            with self.subTest(kind=kind):
                journal.write_text(original)
                event = {'evento': kind, 'en': pool.stamp(NOW + 86400), 'repo': REPO, 'corrida': 'legada'}
                pool.append_event(journal, event)
                self.api.calls.clear()
                code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-24')
                self.assertEqual(code, 0, stderr)
                self.assertEqual(output.split()[1:7], ['NA'] * 4 + counts)
                self.assertIn(f'{NAME}: actividad sin ID fuera de todo periodo', stderr)
                self.assertFalse(self.usage_calls())

                pool.append_event(journal, {**event, 'en': pool.stamp(NOW + 2 * 86400)})
                code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-25')
                self.assertEqual(code, 0, stderr)
                self.assertEqual(output.split()[1:7], ['0.000000'] * 4 + counts)
                self.assertFalse(stderr)

    def test_ronda5_vm_quitada_del_pool_conserva_uso_y_corridas(self):
        self.api.sandbox(FAKE_ID, state='archived')
        self.assertEqual(self.run_cli('soltar', self.get_lease())[0], 0)
        self.api.now += 60
        self.retire(delete_sandbox=False)
        self.config['vms'].clear()
        # Un registro retirado también documenta el ID de un diario anterior.
        journal = self.state / 'vms' / NAME / 'eventos.jsonl'
        legacy = [item for item in self.journal() if item['evento'] != 'registro']
        journal.write_text(''.join(json.dumps({key: val for key, val in item.items() if key != 'id'})
                                   + '\n' for item in legacy))
        self.api.usage[FAKE_ID, '2026-11-23T00:00:00Z'] = {'seconds': 120, 'dollars': 0.0012}
        for expected in (['0.000000', '0.016667', '0.000000', '0.001200'], ['NA'] * 4):
            code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
            self.assertEqual(code, 0, stderr)
            self.assertEqual(output.split()[1:7], expected + ['1', '1'])
            if expected[0] == 'NA':
                self.assertIn('HTTP 404', stderr)
            else:
                self.assertFalse(stderr)
                pool.atomic_json(self.api.path, {})
            self.assertIn(FAKE_ID, self.usage_calls()[-1])

    def test_ronda5_creacion_antes_de_medianoche_amplia_reporte(self):
        created = '2026-11-22T23:50:00Z'
        self.api.sandbox(FAKE_ID, createdAt=created)
        self.api.usage[FAKE_ID, '2026-11-22T00:00:00Z'] = {'seconds': 1200, 'dollars': 0.012}
        self.assertEqual(self.run_cli('estado')[0], 0)
        self.api.calls.clear()
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        self.assertFalse(stderr)
        self.assertEqual(output.splitlines()[0].split()[:5],
                         ['2026-11-22', '0.000000', '0.166667', '0.000000', '0.012000'])
        event, = [item for item in self.journal() if item['evento'] == 'registro']
        self.assertEqual(event['creada_en'], created)
        self.assertFalse(any(route == '/sandboxes/' + FAKE_ID for _, route, _ in self.api.calls))

    def test_creacion_cerca_de_medianoche_da_na_en_ambos_dias(self):
        for created in ('2026-11-22T23:59:59.6Z', '2026-11-23T00:00:00.4Z'):
            with self.subTest(created=created):
                journal = self.state / 'vms' / NAME / 'eventos.jsonl'
                journal.write_text('')
                self.api.sandbox(FAKE_ID, createdAt=created)
                code, output, stderr = self.run_cli('reporte')
                self.assertEqual(code, 0, stderr)
                days = ('2026-11-22', '2026-11-23')
                self.assertEqual([row.split()[:5] for row in output.splitlines()],
                                 [[day] + ['NA'] * 4 for day in days])
                for day in days:
                    self.assertIn(f'reporte {day}: {NAME}: creación cerca de medianoche UTC', stderr)
                self.assertFalse(self.usage_calls())

    def test_creacion_dos_segundos_antes_de_medianoche_se_factura(self):
        self.api.sandbox(FAKE_ID, createdAt='2026-11-22T23:59:58Z')
        self.api.usage[FAKE_ID, '2026-11-22T00:00:00Z'] = {'seconds': 2, 'dollars': 0.002}
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        self.assertEqual([row.split()[4] for row in output.splitlines()], ['0.002000', '0.000000'])
        self.assertFalse(stderr)

    def test_creacion_de_boat_con_reloj_adelantado_se_acredita(self):
        record = self.state / 'vms' / NAME / 'registro.json'
        prepared = pool.epoch(pool.read_json(record)['preparada_en'])
        day = pool.stamp(prepared)[:10]
        self.api.usage[FAKE_ID, day + 'T00:00:00Z'] = {'seconds': 3600, 'dollars': 0.036}
        self.api.now += 300
        # Como en el pool real, el registro propio ya está en el diario con la hora de preparada_en.
        pool.append_event(self.state / 'vms' / NAME / 'eventos.jsonl',
                          {'evento': 'registro', 'en': pool.stamp(prepared), 'vm': NAME, 'id': FAKE_ID})
        # Primero el caso rechazado: una creación acreditada queda en el diario.
        for skew, accredited in ((pool.RELOJ_BOAT + 1, False), (0.884, True)):
            with self.subTest(skew=skew):
                self.api.sandbox(FAKE_ID, createdAt=pool.stamp(prepared + skew))
                code, output, stderr = self.run_cli('reporte', '--dia', day)
                self.assertEqual(code, 0, stderr)
                if accredited:
                    self.assertEqual(output.split()[4], '0.036000', stderr)
                    self.assertFalse(stderr)
                else:
                    self.assertEqual(output.split()[1:5], ['NA'] * 4)
                    self.assertIn('creación sin acreditar', stderr)

    def test_ronda5_creacion_no_acreditada_se_reintenta_en_diario_viejo(self):
        journal = self.state / 'vms' / NAME / 'eventos.jsonl'
        pool.append_event(journal, {'evento': 'registro', 'en': pool.stamp(NOW), 'id': FAKE_ID})
        self.api.sandbox(FAKE_ID, createdAt=None)
        for day in ('2026-11-22', '2026-11-23'):
            code, output, stderr = self.run_cli('reporte', '--dia', day)
            self.assertEqual(code, 0, stderr)
            self.assertEqual(output.split()[1:5], ['NA'] * 4)
            self.assertIn('creación sin acreditar', stderr)
        self.assertFalse(self.usage_calls())
        self.api.sandbox(FAKE_ID, createdAt='2026-11-22T23:50:00Z')
        self.api.usage[FAKE_ID, '2026-11-22T00:00:00Z'] = {'seconds': 1200, 'dollars': 0.012}
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-22')
        self.assertEqual(code, 0, stderr)
        self.assertFalse(stderr)
        self.assertEqual(output.split()[4], '0.012000')

    def test_ronda5_reporte_documenta_atribucion_al_tamano_actual(self):
        self.api.usage[FAKE_ID, '2026-11-23T00:00:00Z'] = {
            'sandboxType': 'xlarge', 'billingMultiplier': 50 / 9, 'seconds': 27200, 'dollars': 0.272,
        }
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[2:5], ['0.000000', '1.360000', '0.272000'])
        self.assertIn('se atribuyen al tamaño actual', (ROOT / 'README.md').read_text())

    def test_ronda6_reporte_exige_identidad_confirmada_despues_de_preparar(self):
        self.config['vms'].clear()
        self.api.sandbox(FAKE_ID, name='vm-ajena')
        self.api.now += 86400 + 300
        day = '2026-11-24'
        self.api.usage[FAKE_ID, day + 'T00:00:00Z'] = {'seconds': 7200, 'dollars': 0.072}
        for confirmed in (False, False, True):
            with self.subTest(confirmed=confirmed):
                if confirmed:
                    self.api.sandbox(FAKE_ID, name=NAME)
                self.api.calls.clear()
                code, output, stderr = self.run_cli('reporte', '--dia', day)
                self.assertEqual(code, 0, stderr)
                self.assertIn(('GET', '/sandboxes/' + FAKE_ID, None), self.api.calls)
                if confirmed:
                    self.assertEqual(output.split()[4], '0.072000')
                    self.assertFalse(stderr)
                    self.assertEqual(len(self.usage_calls()), 1)
                else:
                    self.assertEqual(output.split()[1:5], ['NA'] * 4)
                    self.assertIn('creación sin acreditar', stderr)
                    self.assertFalse(self.usage_calls())

    def test_reporte_marca_pool_na_si_uso_invalido(self):
        self.api.now += 300
        for fields in ({'billingMultiplier': 0}, {'seconds': -1}, {'sandboxId': None},
                       {'dollars': '0'}, {'until': '2026-11-23T00:00:00Z'}):
            with self.subTest(fields=fields):
                self.api.usage[(FAKE_ID, '2026-11-23T00:00:00Z')] = fields
                code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
                self.assertEqual(code, 0)
                self.assertEqual(output.split()[1:5], ['NA'] * 4)
                self.assertIn('respuesta de uso inválida', stderr)

    def test_reporte_no_consulta_id_reservado_ni_id_de_diario_invalido(self):
        self.get_lease()
        self.api.now += 300
        self.config['prohibidos'] = [FAKE_ID]
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn('ID de VM reservado', stderr)
        self.assertFalse(self.usage_calls())

        self.config['prohibidos'] = []
        journal = self.state / 'vms' / NAME / 'eventos.jsonl'
        pool.append_event(journal, {'evento': 'registro', 'en': pool.stamp(NOW - 60), 'id': '../invalido'})
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn('ID inválido', stderr)
        self.assertEqual([urlsplit(route).path for route in self.usage_calls()],
                         [f'/sandboxes/{FAKE_ID}/usage'])

    def test_reporte_conserva_corridas_del_diario_anterior_sin_inventar_costo(self):
        year_month_day = '2026-11-22'
        journal = self.state / 'vms' / NAME / 'eventos.jsonl'
        pool.append_event(journal, {'evento': 'concedido', 'en': year_month_day + 'T12:00:00Z',
                                    'repo': REPO, 'corrida': 'antigua'})
        code, output, stderr = self.run_cli('reporte', '--dia', year_month_day)
        self.assertEqual(code, 0)
        self.assertEqual(output.split()[1:7], ['NA', 'NA', 'NA', 'NA', '0', '1'])
        self.assertIn('diario histórico sin ID de Boat', stderr)
        self.assertFalse(self.usage_calls())

    def test_reporte_suma_la_org_paginada_con_reservadas_y_borradas(self):
        other = fake_id('kmnp2345')
        self.api.sandbox(FAKE_ID, cost=monthly_cost(3600, 0.036))
        self.api.sandbox(other, name='ci-ejemplo', cost=monthly_cost(7200, 0.072))
        self.api.deleted = monthly_cost(3600, 0.036)
        self.api.page_size = 1
        self.get_lease()
        self.api.now += 86400
        self.api.calls.clear()
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        self.assertFalse(stderr)
        self.assertEqual([row.split('\t')[7:] for row in output.splitlines()],
                         [['4.000000', '0.144000']] * 2)
        self.assertEqual([call for call in self.api.calls if '/usage?' not in call[1]], [
            ('GET', '/sandboxes?limit=200&include=cost%2CdeletedCost', None),
            ('GET', '/sandboxes?limit=200&include=cost%2CdeletedCost&cursor=1', None),
        ])

    def test_reporte_otro_mes_da_na_para_la_org(self):
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-10-31')
        self.assertEqual(code, 0, stderr)
        self.assertTrue(output.endswith('\tNA\tNA\n'))
        self.assertIn('reporte 2026-10-31: Boat sólo informa el mes UTC en curso', stderr)
        self.assertEqual(self.api.calls, [
            ('GET', '/sandboxes?limit=200&include=cost%2CdeletedCost', None),
            ('GET', '/sandboxes/' + FAKE_ID, None),
        ])

    def test_reporte_da_na_si_boat_no_acredita_el_total_del_mes(self):
        for cost in (monthly_cost(None, 0.036), {**monthly_cost(3600, 0.036), 'since': '2026-10-01T00:00:00Z'}):
            with self.subTest(cost=cost):
                self.api.sandbox(FAKE_ID, cost=cost)
                code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
                self.assertEqual(code, 0, stderr)
                self.assertTrue(output.endswith('\tNA\tNA\n'))
                self.assertIn('reporte 2026-11-23: Boat no confirmó el consumo del mes UTC en curso', stderr)

    def test_vm_declarada_sin_registro_da_na_desde_created_at(self):
        name = 'vm-preparandose'
        self.config['vms'].append({**self.config['vms'][0], 'nombre': name})
        self.api.sandbox(fake_id('efgh2345'), name=name, createdAt='2026-11-22T12:00:00Z',
                         cost=monthly_cost(7200, 0.072))
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        days = ('2026-11-22', '2026-11-23')
        self.assertEqual([row.split()[:5] for row in output.splitlines()],
                         [[day] + ['NA'] * 4 for day in days])
        for day in days:
            self.assertIn(f'reporte {day}: {name}: VM de Boat sin registro', stderr)
        self.assertTrue(all(row.split()[8] == '0.072000' for row in output.splitlines()))
        self.assertEqual([route for _, route, _ in self.api.calls if route.startswith('/sandboxes?')],
                         ['/sandboxes?limit=200&include=cost%2CdeletedCost'])

        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-21')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['0.000000'] * 4)
        self.assertFalse(stderr)

    def test_vm_declarada_ausente_en_boat_conserva_costo_del_pool(self):
        self.config['vms'].append({**self.config['vms'][0], 'nombre': 'vm-ausente'})
        self.api.now += 3600
        self.api.usage[FAKE_ID, '2026-11-23T00:00:00Z'] = {'seconds': 600, 'dollars': 0.006}
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[4], '0.006000')
        self.assertFalse(stderr)

    def test_vm_declarada_sin_registro_y_sin_inventario_da_na(self):
        name = 'vm-preparandose'
        self.config['vms'].append({**self.config['vms'][0], 'nombre': name})
        for day in ('2026-11-23', '2026-10-31'):
            with self.subTest(day=day):
                with patch.object(Boat, 'org_inventory', side_effect=BoatError('inventario inaccesible')) as inventory:
                    code, output, stderr = self.run_cli('reporte', '--dia', day)
                inventory.assert_called_once_with()
                self.assertEqual(code, 0, stderr)
                self.assertEqual(output.split()[1:5], ['NA'] * 4)
                self.assertIn('inventario de Boat sin acreditar: inventario inaccesible', stderr)

    def test_ronda10_nombre_reutilizado_se_concilia_por_id(self):
        self.api.now += 60
        self.retire()
        replacement = fake_id('efgh2345')
        reserved = fake_id('kmnp2345')
        self.config['prohibidos'] = [reserved]
        self.api.now += 2 * 86400
        self.api.sandbox(replacement, createdAt='2026-11-25T08:00:00Z')
        self.api.sandbox(reserved, createdAt='2026-11-01T08:00:00Z')
        self.api.sandbox(fake_id('nprt2345'), name='vm-ajena', createdAt='2026-11-01T08:00:00Z')
        for created, expected in (('2026-11-25T08:00:00Z', ['0.000000', 'NA']),
                                  ('fecha inválida', ['NA', 'NA'])):
            with self.subTest(created=created):
                self.api.sandbox(replacement, createdAt=created)
                for day, cost in zip(('2026-11-24', '2026-11-25'), expected):
                    code, output, stderr = self.run_cli('reporte', '--dia', day)
                    self.assertEqual(code, 0, stderr)
                    self.assertEqual(output.split()[1:5], [cost] * 4)
                    if cost == 'NA':
                        self.assertIn(f'{NAME}: VM de Boat sin registro ({replacement})', stderr)
                    else:
                        self.assertFalse(stderr)

    def test_ronda10_inventario_sin_deleted_cost_da_na_en_todos_los_dias(self):
        self.config['vms'].append({**self.config['vms'][0], 'nombre': 'vm-fuera-del-alcance'})
        self.api.now += 86400
        self.api.deleted = None
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        rows = [row.split() for row in output.splitlines()]
        self.assertEqual([row[0] for row in rows], ['2026-11-23', '2026-11-24'])
        for row in rows:
            self.assertEqual(row[1:5] + row[7:], ['NA'] * 6)
            self.assertIn(f'reporte {row[0]}: inventario de Boat sin acreditar', stderr)

    def test_ronda10_reintenta_si_hay_retiro_entre_paginas(self):
        other = fake_id('efgh2345')
        self.api.sandbox(FAKE_ID, cost=monthly_cost(3600, 0.036))
        vms = pool.read_json(self.api.path)
        for i in range(199):
            identifier = fake_id(f'{i:08d}')
            vms[identifier] = {'id': identifier, 'name': 'vm-ajena', 'cost': monthly_cost(0, 0)}
        vms[other] = {'id': other, 'name': 'vm-otra', 'cost': monthly_cost(7200, 0.072)}
        transport = self.api.transport
        self.api.now += 60

        for persistent in (False, True):
            with self.subTest(persistent=persistent):
                pool.atomic_json(self.api.path, vms)
                self.api.deleted = monthly_cost(0, 0)
                pages = []

                def retire_between_pages(method, path, headers, body, timeout):
                    if 'include=' in path:
                        later_page = 'cursor=' in path
                        pages.append(later_page)
                        if later_page:
                            if persistent:
                                self.api.deleted = monthly_cost(7200 * len(pages), 0.072 * len(pages))
                            else:
                                self.api.deleted = monthly_cost(7200, 0.072)
                                remaining = pool.read_json(self.api.path)
                                del remaining[other]
                                pool.atomic_json(self.api.path, remaining)
                    return transport(method, path, headers, body, timeout)

                with patch.object(self.api, 'transport', side_effect=retire_between_pages):
                    code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
                self.assertEqual(code, 0, stderr)
                row = output.split()
                if persistent:
                    self.assertEqual(pages, [False, True, False, True])
                    self.assertEqual(row[1:5] + row[7:], ['NA'] * 6)
                    self.assertIn('inventario de Boat sin acreditar: deletedCost cambió', stderr)
                else:
                    self.assertEqual(pages, [False, True, False])
                    self.assertEqual(row[7:], ['3.000000', '0.108000'])
                    self.assertFalse(stderr)

    def test_ronda10_fecha_iso_basica_y_fracciones_con_zona(self):
        for value, offset in (
            ('2026-11-23T12:00:00.4Z', 0.4),
            ('2026-11-23T12:00:00.123456789Z', 0.123456),
            ('20261123T120000Z', 0),
            ('20261123T143000.123456789+0230', 0.123456),
            ('2026-11-23T09:30:00-02:30', 0),
            ('2026-11-23T13:00:00+01', 0),
        ):
            with self.subTest(value=value):
                self.assertEqual(pool.epoch(value), NOW + offset)
        with self.assertRaises(ValueError):
            pool.epoch('2026-11-23T12:00:00.4')

    def test_ronda10_marcador_sin_registro_previo_acredita_el_id_del_retiro(self):
        folder = self.state / 'vms' / NAME
        (folder / 'registro.json').unlink()
        retired = int(NOW + 60)
        pool.atomic_json(folder / f'registro.retirado-{retired * 10**9}.json', {
            'id': FAKE_ID, 'nombre': NAME, 'tipo': 'large',
            'preparada_en': '2026-11-22T08:00:00Z', 'apta': False,
        })
        pool.atomic_json(self.api.path, {})
        self.api.now += 86400
        code, output, stderr = self.run_cli('reporte')
        self.assertEqual(code, 0, stderr)
        rows = [row.split()[:5] for row in output.splitlines()]
        self.assertEqual(rows, [
            ['2026-11-22'] + ['NA'] * 4,
            ['2026-11-23'] + ['NA'] * 4,
            ['2026-11-24'] + ['0.000000'] * 4,
        ])
        for day in ('2026-11-22', '2026-11-23'):
            self.assertIn(f'reporte {day}: {NAME}: creación sin acreditar: Boat devolvió HTTP 404', stderr)

        self.api.sandbox(FAKE_ID, createdAt='2026-11-22T08:00:00Z')
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-24')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['0.000000'] * 4)
        self.assertFalse(stderr)

        replacement = fake_id('efgh2345')
        self.api.sandbox(replacement, createdAt='2026-11-24T08:00:00Z')
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-24')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn(f'VM de Boat sin registro ({replacement})', stderr)

    def test_reporte_ignora_archivos_en_vms(self):
        (self.state / 'vms' / '.DS_Store').touch()
        self.assertEqual(self.run_cli('reporte')[0], 0)

    def test_ronda11_reporte_concilia_id_al_vencer_reserva(self):
        replacement = fake_id('efgh2345')
        self.api.sandbox(replacement, createdAt=pool.stamp(NOW - 3600), cost=monthly_cost(7200, 0.072))
        self.config['prohibidos'] = [{'id': replacement, 'hasta': pool.stamp(NOW + 60)}]
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['0.000000'] * 4)
        self.assertFalse(stderr)

        self.api.now = NOW + 60
        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn(f'VM de Boat sin registro ({replacement})', stderr)

    def test_ronda11_reporte_lee_marcador_escrito_al_consultar_inventario(self):
        directory = self.state / 'vms' / NAME
        (directory / 'registro.json').unlink()
        self.api.sandbox(FAKE_ID, createdAt=pool.stamp(NOW - 3600), cost=monthly_cost(7200, 0.072))
        self.api.now = NOW + 60
        transport = self.api.transport

        def retire_on_inventory(method, path, headers, body, timeout):
            if 'include=cost' in path:
                pool.atomic_json(self.api.path, {})
                self.api.deleted = monthly_cost(7200, 0.072)
                stamp = int(self.api.now) * 10**9
                pool.atomic_json(directory / f'registro.retirado-{stamp}.json', {
                    'id': FAKE_ID, 'nombre': NAME, 'tipo': 'large', 'apta': False,
                    'preparada_en': NOW - 3600,
                })
            return transport(method, path, headers, body, timeout)

        with patch.object(self.api, 'transport', side_effect=retire_on_inventory):
            code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)
        self.assertIn('Boat devolvió HTTP 404', stderr)

    def test_ronda12_m1_vm_creada_despues_del_inventario(self):
        name = 'vm-otra-prueba'
        identifier = fake_id('efgh2345')
        self.config['vms'].append({'nombre': name, 'repo': REPO, 'tipo': 'large', 'lugares': 1})
        cutoff = NOW + 60
        self.api.now = cutoff
        transport = self.api.transport

        def create_during_local_read(method, path, headers, body, timeout):
            if path == '/sandboxes/' + FAKE_ID:
                self.api.sandbox(identifier, name=name, createdAt=pool.stamp(NOW + 61),
                                 cost=monthly_cost(120, 0.0012))
                self.api.now = NOW + 121
            return transport(method, path, headers, body, timeout)

        with patch.object(self.api, 'transport', side_effect=create_during_local_read):
            code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['0.000000'] * 4)
        self.assertEqual(sum('include=cost' in path for _, path, _ in self.api.calls), 1)
        self.assertEqual([parse_qs(urlsplit(route).query)['until'] for route in self.usage_calls()],
                         [[pool.stamp(cutoff)]])

        code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-23')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output.split()[1:5], ['NA'] * 4)

    def test_ronda12_m2_mes_cambia_durante_el_reporte(self):
        midnight = datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()
        self.api.now = midnight - 2
        self.api.sandbox(FAKE_ID, cost=monthly_cost(7200, 0.072))
        transport = self.api.transport

        def cross_month(method, path, headers, body, timeout):
            if path == '/sandboxes/' + FAKE_ID:
                self.api.now = midnight + 2
            return transport(method, path, headers, body, timeout)

        with patch.object(self.api, 'transport', side_effect=cross_month):
            code, output, stderr = self.run_cli('reporte', '--dia', '2026-11-30')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.api.now, midnight + 2)
        self.assertEqual(sum('include=cost' in path for _, path, _ in self.api.calls), 1)
        self.assertEqual(output.split()[-2:], ['2.000000', '0.072000'])
        self.assertFalse(stderr)
        self.assertEqual([parse_qs(urlsplit(route).query)['until'] for route in self.usage_calls()],
                         [[pool.stamp(midnight - 2)]])

    def test_recupera_concesion_interrumpida_sin_evento_duplicado(self):
        path = self.state / 'vms' / NAME
        token = '0' * 32
        lease = {'arriendo': token, 'clase': 'contract', 'vence': pool.stamp(NOW + 900)}
        event = {'evento': 'concedido', 'cambio': 'incompleto', 'arriendo': token}
        pool.atomic_json(path / 'arriendo-pendiente.json', {'evento': event, 'arriendo': lease})
        pool.append_event(path / 'eventos.jsonl', event)
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(output)['vms'][0]['lugares_libres'], 0)
        self.assertEqual(sum(item['evento'] == 'concedido' for item in self.journal()), 1)

    def test_sonda_vm_sana_se_concede(self):
        self.enable_probe()
        self.assertEqual(self.get_grant()['vm'], NAME)
        (argv, timeout), = self.probe_calls
        self.assertEqual(argv, [*PROBE_COMMAND, '--vm', NAME, '--id', FAKE_ID, '--reparar'])
        self.assertEqual(timeout, 150)
        probe, = self.probe_events()
        self.assertEqual({key: probe[key] for key in ('veredicto', 'modo', 'reparar', 'corrida', 'id')},
                         {'veredicto': 'sana', 'modo': 'activa', 'reparar': True, 'corrida': 'corrida', 'id': FAKE_ID})
        self.assertNotIn('causa', probe)
        self.assertIs(type(probe['ms']), int)
        self.assertEqual([item['evento'] for item in self.journal() if item['evento'] in ('sonda', 'concedido')],
                         ['sonda', 'concedido'])
        self.assertFalse((self.state / 'vms' / NAME / 'enferma.json').exists())

    def test_sonda_docker_caido_concede_la_otra(self):
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'))
        self.enable_probe()
        self.probe_replies[NAME] = sick_reply('docker-sin-respuesta')

        lease = self.get_grant('primera')
        self.assertEqual(lease['vm'], other)
        self.assertEqual(self.probed_vms(), [NAME, other])
        mark = pool.read_json(self.state / 'vms' / NAME / 'enferma.json')
        self.assertEqual(mark, {
            'version': 1, 'id': FAKE_ID, 'desde': pool.stamp(NOW), 'causa': 'docker-sin-respuesta',
            'repo': REPO, 'corrida': 'primera', 'fase': 'fuera', 'intentos': 0, 'repreparacion': None,
        })
        events = {item['evento']: item for item in self.journal()}
        self.assertEqual((events['enferma']['causa'], events['enferma']['fase']), ('docker-sin-respuesta', 'fuera'))
        self.assertEqual(events['rechazo']['motivo'], f'{NAME}: docker-sin-respuesta')
        self.assertNotIn('concedido', events)

        self.assertEqual(self.run_cli('soltar', lease['arriendo'])[0], 0)
        self.probe_calls.clear()
        self.assertEqual(self.get_grant('segunda')['vm'], other)
        self.assertEqual(self.probed_vms(), [other])

    def test_sonda_dos_enfermas_sale_75_con_la_causa(self):
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'))
        self.enable_probe()
        self.probe_replies.update({NAME: sick_reply('docker-sin-respuesta'),
                                   other: sick_reply('contenedor-no-arranca')})
        expected = f'boat-pool: enferma: {NAME}: docker-sin-respuesta; {other}: contenedor-no-arranca'

        code, output, stderr = self.run_cli(*self.args())
        self.assertEqual((code, output), (75, ''))
        self.assertEqual(stderr.splitlines()[0], expected)
        self.assertEqual(self.probed_vms(), [NAME, other])
        self.assertFalse(any(item['evento'] == 'concedido' for name in (NAME, other) for item in self.journal(name)))

        self.probe_calls.clear()
        code, output, stderr = self.run_cli(*self.args('despues'))
        self.assertEqual((code, output), (75, ''))
        self.assertEqual(stderr.splitlines()[0], expected)
        self.assertFalse(self.probe_calls)

    def test_sonda_indeterminada_concede_y_avisa_una_vez(self):
        self.enable_probe()
        for reply, cause in (
            ((None, b''), 'plazo'),
            ((0, b'no es JSON'), 'salida-ilegible'),
            ((2, b''), 'codigo-2'),
            (OSError('sin intérprete'), 'lanzamiento'),
            (sick_reply('Docker caído'), 'salida-ilegible'),
            ((0, b'{"veredicto": "sana", "ms": true}'), 'salida-ilegible'),
            ((0, b' ' * (pool.PROBE_OUTPUT_MAX + 1)), 'salida-ilegible'),
            ((0, b'[' * 60000), 'salida-ilegible'),
        ):
            with self.subTest(cause=cause):
                self.probe_replies[NAME] = reply
                lease = self.get_lease('indeterminada')
                self.assertEqual(self.run_cli('soltar', lease)[0], 0)
                probe = self.probe_events()[-1]
                self.assertEqual((probe['veredicto'], probe['causa']), ('indeterminada', cause))
        self.assertEqual(self.notices, [f'Sonda sin conclusión en {NAME}: plazo'])
        marker = self.state / 'vms' / NAME / 'aviso-sonda.json'
        self.assertTrue(marker.exists())
        self.assertFalse((self.state / 'vms' / NAME / 'enferma.json').exists())

        del self.probe_replies[NAME]
        self.get_lease('sana')
        self.assertFalse(marker.exists())
        self.assertEqual(len(self.notices), 1)

    def test_sonda_en_sombra_registra_y_no_bloquea(self):
        self.enable_probe('sombra')
        self.probe_replies[NAME] = sick_reply('contenedor-no-arranca')
        self.assertEqual(self.get_grant()['vm'], NAME)
        probe, = self.probe_events()
        self.assertEqual({key: probe[key] for key in ('veredicto', 'causa', 'modo')},
                         {'veredicto': 'enferma', 'causa': 'contenedor-no-arranca', 'modo': 'sombra'})
        self.assertFalse((self.state / 'vms' / NAME / 'enferma.json').exists())
        self.assertFalse(self.notices)

    def test_sin_sonda_configurada_no_ejecuta_nada(self):
        self.add_vm('vm-otra', fake_id('efgh2345'))
        self.probe_replies[NAME] = sick_reply('docker-sin-respuesta')
        self.assertEqual(self.get_grant()['vm'], NAME)
        self.assertFalse(self.probe_calls)
        self.assertFalse(self.probe_events())

    def test_sonda_sin_reparar_con_un_arriendo_vivo(self):
        self.config['vms'][0]['lugares'] = 2
        self.enable_probe()
        self.get_lease('primera')
        self.get_lease('segunda')
        (first, _), (second, timeout) = self.probe_calls
        self.assertEqual(first[-1], '--reparar')
        self.assertNotIn('--reparar', second)
        self.assertEqual(timeout, pool.PROBE_BUSY_MAX)
        self.assertEqual([probe['reparar'] for probe in self.probe_events()], [True, False])

    def test_preparar_no_sondea_y_obtiene_la_vm_enferma(self):
        self.enable_probe()
        self.sicken()
        self.assert_unavailable('enferma', *self.args())
        self.assertEqual(self.get_grant('prep', 'preparar', '--vm', NAME)['vm'], NAME)
        self.assertFalse(self.probe_calls)

    def test_preparacion_posterior_rehabilita_la_vm(self):
        self.enable_probe()
        self.sicken()
        path = self.state / 'vms' / NAME / 'registro.json'
        pool.atomic_json(path, {**pool.read_json(path), 'preparada_en': pool.stamp(NOW + 1)})
        self.assertEqual(self.get_grant()['vm'], NAME)
        self.assertEqual(self.probed_vms(), [NAME])
        self.assertTrue((self.state / 'vms' / NAME / 'enferma.json').exists())

    def test_reserva_no_despierta_una_vm_enferma(self):
        other = fake_id('efgh2345')
        self.add_vm('vm-otra', other)
        self.enable_probe()
        self.sicken()
        for identifier in (FAKE_ID, other):
            self.api.sandbox(identifier, state='archived')
        self.reserve(classes='e2e')
        self.api.calls.clear()
        self.assertEqual(self.run_cli('despertar', '--repo', REPO)[0], 0)
        self.assertEqual([route for route, _ in self.resume_posts()], [f'/sandboxes/{other}/resume'])

    def test_reserva_no_cuenta_la_capacidad_de_una_vm_enferma(self):
        other = 'vm-otra'
        self.add_vm(other, fake_id('efgh2345'))
        self.enable_probe()
        self.sicken()
        self.reserve(classes='contract')
        with self.resume_clock({}):
            self.assert_reservation_blocked(*self.args('ajena', 'contract', '--prioridad', 'suite', '--esperar', '0.5'))
        self.assertEqual(self.get_grant('tren', 'contract', '--prioridad', 'tren')['vm'], other)

    def test_marca_sin_sonda_activa_no_cuenta(self):
        self.enable_probe()
        self.sicken()
        for mode in ('sombra', None):
            with self.subTest(mode=mode):
                if mode is None:
                    del self.config['sondas']
                else:
                    self.enable_probe(mode)
                lease = self.get_grant(f'sin-activa-{mode}')
                self.assertEqual(lease['vm'], NAME)
                self.assertEqual(self.run_cli('soltar', lease['arriendo'])[0], 0)
                code, output, stderr = self.run_cli('estado', '--json')
                self.assertEqual(code, 0, stderr)
                self.assertNotIn('enferma', json.loads(output)['vms'][0])
        self.enable_probe()
        self.assert_unavailable('enferma', *self.args('activa-otra-vez'))

    def test_estado_muestra_la_vm_enferma(self):
        self.enable_probe()
        self.sicken()
        code, output, stderr = self.run_cli('estado', '--json')
        self.assertEqual(code, 0, stderr)
        row, = json.loads(output)['vms']
        self.assertEqual(row['enferma'], {'causa': 'docker-sin-respuesta', 'desde': pool.stamp(NOW), 'fase': 'fuera'})
        self.assertEqual(row['lugares_libres'], 0)
        code, output, stderr = self.run_cli('estado')
        self.assertEqual(code, 0, stderr)
        self.assertIn(f'\tenferma\tdocker-sin-respuesta\tfuera\t{pool.stamp(NOW)}\n', output)

    def test_sonda_una_vez_por_pedido_mientras_la_reserva_frena(self):
        self.enable_probe()
        answers = iter([True, False, True, False, True, True])
        with patch.object(pool, 'fits_reservations', side_effect=lambda *_: next(answers)), self.resume_clock({}):
            self.assertEqual(self.get_grant('frenada', 'contract', '--esperar', '2')['vm'], NAME)
        self.assertIsNone(next(answers, None))
        self.assertEqual(self.probed_vms(), [NAME])

    def test_configuracion_de_sondas_invalida_sale_64(self):
        example = json.loads(Path(pool.__file__).with_name('pool.example.json').read_text())
        probe, = example['sondas'].values()
        self.config['sondas'] = {REPO: probe}
        self.assertEqual(self.get_grant()['vm'], NAME)
        self.assertEqual(self.probe_calls[0][0][:len(probe['sondar'])], probe['sondar'])
        for change in ({'modo': 'apagada'}, {'sondar': ['python3', 'boat-pilot.py', 'sondar']},
                       {'sondar': []}, {'preparar': ['boat-pilot.py', 'prepare']},
                       {'plazo_s': 29}, {'plazo_s': 601}, {'plazo_s': 150.0}, {'plazo': 60}):
            with self.subTest(change=change):
                self.config['sondas'] = {REPO: {**probe, **change}}
                self.api.calls.clear()
                code, output, stderr = self.run_cli(*self.args('invalida'))
                self.assertEqual((code, output), (64, ''), stderr)
                self.assertFalse(self.api.calls)
        self.config['sondas'] = {'otro/proyecto': probe}
        self.assertEqual(self.run_cli(*self.args('ajena'))[0], 64)

    def test_run_probe_corta_por_plazo_y_limpia_el_entorno(self):
        with patch.dict(os.environ, {'SECRETO': 'x', 'XDG_STATE_HOME': '/estado'}):
            result = pool.run_probe(
                ['/bin/sh', '-c', 'printf "%s|%s|%s|%s" "$LC_ALL" "${SECRETO-}" "$XDG_STATE_HOME" "$(pwd)"'], 5)
        self.assertEqual(result, (0, b'C||/estado|/'))
        witness = self.base / 'testigo'
        self.assertEqual(pool.run_probe(
            ['/bin/sh', '-c', '(sleep 1; touch "$0") & printf x; wait', str(witness)], 0.3), (None, b''))
        time.sleep(1.5)
        self.assertFalse(witness.exists())

    def test_run_probe_no_acumula_mas_del_tope(self):
        code, output = pool.run_probe(['/bin/sh', '-c', 'head -c 4194304 /dev/zero'], 10)
        self.assertEqual((code, len(output)), (0, pool.PROBE_OUTPUT_MAX + 1))
        self.assertEqual(pool.read_verdict(code, output), ('indeterminada', 'salida-ilegible'))

    def test_senal_a_pedir_termina_el_grupo_de_la_sonda(self):
        script = ('import signal, sys; signal.signal(signal.SIGINT, signal.default_int_handler); '
                  'sys.path.insert(0, sys.argv[1]); import pool; '
                  'pool.run_probe(["/bin/sh", "-c", "(sleep 2; touch \\"$1\\") & echo $$ > \\"$0\\"; wait", '
                  'sys.argv[2], sys.argv[3]], 60)')
        for number in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=number):
                started, witness = self.base / f'sonda-{number}', self.base / f'testigo-{number}'
                child = subprocess.Popen([sys.executable, '-IB', '-c', script, str(ROOT), str(started), str(witness)])
                deadline = time.monotonic() + 10
                while not (started.exists() and started.read_text().endswith('\n')):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                child.send_signal(number)
                self.assertEqual(child.wait(timeout=10), 128 + number)
                time.sleep(3)
                self.assertFalse(witness.exists())

    def test_grep_operaciones_prohibidas(self):
        forbidden = re.compile(
            r'extra[-_ ]starts|wallet[ /_-]+pay|auto[-_ ]top[-_ ]up|billing[ /_-]+plan',
            re.IGNORECASE,
        )
        sources = [ROOT / 'boat-pool', ROOT / 'boat_api.py', ROOT / 'pool.py']
        for source in sources:
            self.assertIsNone(forbidden.search(source.read_text()), source.name)
        client = (ROOT / 'boat_api.py').read_text()
        self.assertNotRegex(client, r"""['"]DELETE['"]|_request\(['"]POST['"],\s*['"]/sandboxes['"]""")


class Install(unittest.TestCase):
    @contextlib.contextmanager
    def install(self, *, loaded=False):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            home, stubs = base / 'home', base / 'stubs'
            config = base / 'xdg-config'
            state = base / 'xdg-state'
            log = base / 'commands.txt'
            stubs.mkdir()
            (config / 'boat-pool').mkdir(parents=True)
            (config / 'boat-pool' / 'pool.json').write_text('{"org":"org-prueba"}')
            for binary in ('plutil', 'launchctl', 'sleep'):
                command = stubs / binary
                command.write_text(
                    '#!/bin/sh\n'
                    'printf "%s %s\\n" "${0##*/}" "$*" >> "$STUB_LOG"\n'
                    'if [ "${0##*/}:${1:-}" = launchctl:print ]; then\n'
                    '  [ "$STUB_LOADED" = 1 ] && [ "$(grep -c "^launchctl print " "$STUB_LOG")" -le 3 ]\n'
                    'fi\n'
                )
                command.chmod(0o700)
            result = subprocess.run(
                [str(ROOT / 'install.sh')],
                env={**os.environ, 'HOME': str(home), 'STUB_LOG': str(log),
                     'STUB_LOADED': str(int(loaded)),
                     'XDG_CONFIG_HOME': str(config), 'XDG_STATE_HOME': str(state),
                     'PATH': str(stubs) + ':/usr/bin:/bin'},
                text=True, capture_output=True, timeout=5,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            yield home, state, log.read_text().splitlines()

    def test_instalador_y_launch_agent(self):
        with self.install() as (home, state, commands):
            link = home / '.local/bin/boat-pool'
            self.assertTrue(link.is_symlink())
            self.assertTrue(os.access(link, os.X_OK))
            self.assertTrue((link.resolve().parent / 'pool.py').is_file())
            self.assertTrue((state / 'boat-pool').is_dir())
            agent = home / 'Library/LaunchAgents/local.pao.boat-pool.plist'
            parsed = plistlib.loads(agent.read_bytes())
            self.assertEqual(parsed['StartInterval'], 300)
            self.assertIn('boat-pool" vigilar', parsed['ProgramArguments'][-1])
            cover = agent.with_name('local.pao.boat-cobertura.plist')
            parsed = plistlib.loads(cover.read_bytes())
            self.assertEqual((parsed['Label'], parsed['StartInterval'], parsed['RunAtLoad']),
                             ('local.pao.boat-cobertura', 180, True))
            self.assertIn('boat-pool" cobertura 2>>', parsed['ProgramArguments'][-1])
            self.assertNotIn('--inicio', parsed['ProgramArguments'][-1])
            self.assertTrue((link.resolve().parent / 'cobertura.py').is_file())
            self.assertEqual(commands[:2], ['plutil -lint ' + str(agent), 'plutil -lint ' + str(cover)])
            self.assertEqual(commands[-2:], [f'launchctl bootstrap gui/{os.getuid()} {agent}',
                                             f'launchctl bootstrap gui/{os.getuid()} {cover}'])

    def test_recarga_espera_bootout(self):
        with self.install(loaded=True) as (home, _, commands):
            domain = f'gui/{os.getuid()}'
            agent = home / 'Library/LaunchAgents/local.pao.boat-pool.plist'
            cover = agent.with_name('local.pao.boat-cobertura.plist')
            inspect = f'launchctl print {domain}/local.pao.boat-cobertura'
            # El generador se descarga antes que vigilar y antes de cambiar el enlace.
            self.assertEqual(commands[2:], [
                inspect, f'launchctl bootout {domain} {cover}',
                inspect, 'sleep 1', inspect, 'sleep 1', inspect,
                f'launchctl print {domain}/local.pao.boat-pool',
                f'launchctl bootstrap {domain} {agent}',
                f'launchctl bootstrap {domain} {cover}',
            ])


if __name__ == '__main__':
    if sys.argv[1:2] == ['worker']:
        sys.exit(worker())
    if sys.argv[1:2] in (['padre-launchd'], ['despertar']):
        sys.exit(launchd_worker())
    unittest.main()
