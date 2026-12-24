from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import errno
import fcntl
from hashlib import sha256
from itertools import chain
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from boat_api import Boat, BoatError
from admission import LIVE, OFF, Behind, Denied, Moved, Refresh


POOL_TYPES = ('default', 'large', 'xlarge')
PRIORITY = {'preparar': 0, 'tren': 1, 'suite': 2, 'otra': 3}
RESERVATION_EXEMPT_PRIORITIES = {'preparar', 'tren'}
# Las clases de estado son las de admission: vivo, en transición y detenido.
READY = set(LIVE)
STOPPED = set(OFF)
STARTING = {'init', 'provisioning', 'provisioned', 'cloning', 'resuming'}
STOPPING = {'archiving', 'stopping'}
VM_ID = re.compile(r'bx_[a-z0-9]{8}')
TOKEN = re.compile(r'[a-f0-9]{32}')
ISO_DATETIME = re.compile(
    r'([0-9]{4})(?P<date_sep>-?)([0-9]{2})(?P=date_sep)([0-9]{2})[T ]'
    r'([0-9]{2})(?:(?P<time_sep>:?)([0-9]{2})(?:(?P=time_sep)([0-9]{2}))?)?'
    r'(?:[.,]([0-9]+))?'
    r'(Z|[+-][0-9]{2}(?::?[0-9]{2})?)'
)
GATES = {
    'reserva_arranques': ('starts', 'day', 'remaining'),
    'horas_plan': ('planIncluded', 'vmHoursRemaining'),
    'monedero_usd': ('wallet', 'balanceDollars'),
}
POWER_TIMEOUT = 90
RESUME_TIMEOUT = 420
POWER_UNCONFIRMED = 'Boat no confirmó el cambio de estado'
SUITE_MAX = 7200
RESERVATION_TTL_MAX = 3600
AUTO_STOP_CLOCK_TOLERANCE = 60
# TTL relativo máximo de un POST/PATCH a Boat. Cubre una suite (SUITE_MAX) más
# la inactividad de una VM con auto-stop, y deja a `vigilar` (cada 300 s) más
# de veinte pasadas para renovar una VM siempre encendida antes de que venza.
TTL_MAX = 3 * 3600
RENEW_BEFORE = 2 * 3600
STOPPED_NOTICE = 12 * 86400
# Ocupación de disco, en por ciento: avisa por encima de la primera y calla por debajo de la segunda.
DISK_NOTICE, DISK_CLEAR = 80, 75
DISK_FRESH = 6 * 3600
LOCK_WAIT = 10
# Cortes que un pedido absorbe entre financiar y conceder antes de salir con 75.
REFUND_MAX = 3
# Hasta cuándo, desde que entra, un pedido reintenta cuando sólo le falta un corte, y la pausa entre intentos.
# El lanzador corta a `pedir`: con espera, a los 690 s de vencerla; sin ella, a los 480 o 600 s. Con la VM apagada
# aún falta el arranque (RESUME_TIMEOUT), y ahí sólo pasa de `--esperar` en 35 s.
CUT_WAIT = 300
CUT_WAIT_NO_QUEUE = 120
CUT_WAIT_STOPPED = 35
CUT_PAUSE = 15
INCIERTO = 1.0
# preparada_en sale del reloj del lanzador y createdAt del de Boat. El 2026-11-29
# una VM recién creada se vio 0,88 s «creada después»; 60 s deja margen (SEN-7745).
RELOJ_BOAT = 60.0
# Tope que fijó Felix el 2026-12-22 para lo que un agente abre sin preguntarle.
TOPE_ABIERTAS = 4
UNREADABLE_POWER_EVENT = object()
PROBE_MODES = ('sombra', 'activa')
PROBE_KEYS = {'modo', 'sondar', 'preparar', 'plazo_s'}
PROBE_TIMEOUT = 150
PROBE_TIMEOUT_RANGE = (30, 600)
PROBE_BUSY_MAX = 15
PROBE_REUSE = 300
PROBE_OUTPUT_MAX = 64 * 1024
PROBE_CAUSE = re.compile(r'[a-z0-9-]{1,64}')
PROBE_ENVIRONMENT = ('PATH', 'HOME', 'TMPDIR')


class Unavailable(RuntimeError):
    def __init__(self, cause, detail):
        super().__init__(detail)
        self.cause = cause


class JournalError(Unavailable):
    def __init__(self, name):
        super().__init__('apagado', 'diario ilegible en ' + name)


def print_unavailable(error):
    cause = error.cause if isinstance(error, (Unavailable, Denied)) else 'api'
    print(f'boat-pool: {cause}: {error}', file=sys.stderr)


def launch_wake(repo, state):
    command = Path(__file__).resolve().with_name('boat-pool')
    try:
        fd = os.open(state / 'launchd.err.log', os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'ab') as log:
            subprocess.Popen([sys.executable, '-IB', str(command), 'despertar', '--repo', repo],
                             start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=log, cwd='/')
    except OSError:
        print_unavailable(Unavailable('lanzamiento', 'no se pudo lanzar despertar'))


class InvalidUse(ValueError):
    pass


class WakeSkipped(Exception):
    pass


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace('+00:00', 'Z')


def iso_datetime(value):
    match = ISO_DATETIME.fullmatch(value)
    if match is None:
        raise ValueError('fecha ISO con zona inválida')
    year, _, month, day, hour, _, minute, second, fraction, zone = match.groups()
    offset = timezone.utc
    if zone != 'Z':
        digits = zone[1:].replace(':', '')
        hours, minutes = int(digits[:2]), int(digits[2:] or '0')
        if hours > 23 or minutes > 59:
            raise ValueError('zona ISO inválida')
        sign = -1 if zone[0] == '-' else 1
        offset = timezone(sign * timedelta(hours=hours, minutes=minutes))
    micros = int((fraction or '')[:6].ljust(6, '0'))
    return datetime(int(year), int(month), int(day), int(hour), int(minute or '0'),
                    int(second or '0'), micros, offset)


def epoch(value):
    return iso_datetime(value).timestamp() if isinstance(value, str) else number(value)


def resume_deadline(operation):
    if operation and operation['accion'] == 'resume':
        return epoch(operation.get('inicio', operation['desde'])) + RESUME_TIMEOUT
    return None


def resume_replaced(followed_until, until):
    # El inicio de la marca nueva cae fuera del intento que seguía este pedido.
    return followed_until is not None and until is not None and until - RESUME_TIMEOUT >= followed_until


def creation_midnight(created):
    midnight = round(created / 86400) * 86400
    if abs(created - midnight) < INCIERTO:
        return midnight
    return None


def creation_start(created):
    midnight = creation_midnight(created)
    return created if midnight is None else midnight - INCIERTO


def number(value, minimum=None):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('número inválido')
    if minimum is not None and value < minimum:
        raise ValueError('número fuera de rango')
    return value


def integer(value, minimum):
    if type(value) is not int:
        raise ValueError('entero inválido')
    return number(value, minimum)


def label(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError('texto inválido')
    return value


def reserved_name(name):
    return name.startswith('ci-') or name == 'hasito-sen' or VM_ID.fullmatch(name)


def safe_name(name):
    if reserved_name(name):
        raise Unavailable('sin_vm', 'nombre de VM reservado')
    if name in ('.', '..') or '/' in name or not name.isprintable() or not name.strip():
        raise ValueError('nombre de VM inválido')


def check_id(identifier):
    if not isinstance(identifier, str) or not VM_ID.fullmatch(identifier):
        raise ValueError('ID de VM inválido')


def read_prohibited(entries):
    if not isinstance(entries, list):
        raise ValueError('prohibidos debe ser una lista')
    prohibited = {}
    for entry in entries:
        identifier, until = (entry, math.inf) if isinstance(entry, str) else (entry['id'], epoch(entry['hasta']))
        check_id(identifier)
        prohibited[identifier] = max(until, prohibited.get(identifier, -math.inf))
    return prohibited


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_dir(path):
    if not path.is_dir():
        private_dir(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
        sync_dir(path.parent)
    return path


def read_json(path):
    with path.open(encoding='utf-8') as stream:
        return json.load(stream)


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as temp:
        pending = Path(temp.name)
        try:
            json.dump(value, temp, ensure_ascii=False, allow_nan=False)
            temp.write('\n')
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(pending, path)
            sync_dir(path.parent)
        finally:
            pending.unlink(missing_ok=True)


def remove(path):
    if path.exists():
        path.unlink()
        sync_dir(path.parent)


@contextmanager
def lock(path, *, wait=True):
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        flags = fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(fd, flags)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def append_line(path, line):
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, 'r+b') as stream:
        if stream.seek(0, os.SEEK_END):
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b'\n':
                stream.seek(0)
                stream.truncate(stream.read().rfind(b'\n') + 1)
                stream.seek(0, os.SEEK_END)
        stream.write(line.encode() + b'\n')
        stream.flush()
        os.fsync(stream.fileno())
    sync_dir(path.parent)


def append_event(path, event):
    append_line(path, json.dumps(event, ensure_ascii=False, allow_nan=False))


def events(path):
    try:
        with path.open('rb') as stream:
            return [json.loads(line) for line in stream if line.endswith(b'\n')]
    except FileNotFoundError:
        return []


def events_from_end(stream, end):
    fragments = []
    found_newline = False
    while end:
        size = min(end, 8192)
        end -= size
        stream.seek(end)
        first, *lines = stream.read(size).split(b'\n')
        if not lines:
            if found_newline:
                fragments.append(first)
            continue
        # Como en events(), el texto después del último salto está incompleto.
        if found_newline:
            yield json.loads(b''.join(chain((lines[-1],), reversed(fragments))))
        found_newline = True
        for line in reversed(lines[:-1]):
            yield json.loads(line)
        fragments = [first]
    if found_newline:
        yield json.loads(b''.join(reversed(fragments)))


@dataclass(frozen=True)
class ProbeConfig:
    mode: str
    probe: tuple
    prepare: tuple | None
    timeout: int


@dataclass(frozen=True)
class Verdict:
    kind: str
    cause: str
    ms: int


def probe_command(value):
    if type(value) is not list or not value:
        raise ValueError('comando de sonda inválido')
    command = tuple(label(part) for part in value)
    if not os.path.isabs(command[0]):
        raise ValueError('el comando de sonda necesita una ruta absoluta')
    return command


def read_probes(entries, repos):
    if type(entries) is not dict:
        raise ValueError('sondas debe ser un objeto')
    probes = {}
    for repo, data in entries.items():
        if repo not in repos:
            raise ValueError('sonda de un repositorio sin VMs')
        if not set(data) <= PROBE_KEYS:
            raise ValueError('clave de sonda desconocida')
        if data['modo'] not in PROBE_MODES:
            raise ValueError('modo de sonda inválido')
        timeout = integer(data.get('plazo_s', PROBE_TIMEOUT), PROBE_TIMEOUT_RANGE[0])
        if timeout > PROBE_TIMEOUT_RANGE[1]:
            raise ValueError('plazo de sonda fuera de rango')
        prepare = data.get('preparar')
        probes[repo] = ProbeConfig(data['modo'], probe_command(data['sondar']),
                                   None if prepare is None else probe_command(prepare), timeout)
    return probes


def stop_probe(number, frame):
    raise SystemExit(128 + number)


def run_probe(argv, timeout):
    deadline = time.monotonic() + timeout
    environment = {key: value for key, value in os.environ.items()
                   if key in PROBE_ENVIRONMENT or key.startswith('XDG_')}
    environment['LC_ALL'] = 'C'
    handlers = {}
    try:
        # Una señal a `pedir` termina también el grupo de la sonda, que puede estar reparando la VM.
        for number in (signal.SIGTERM, signal.SIGINT):
            if signal.getsignal(number) is not signal.SIG_IGN:
                handlers[number] = signal.signal(number, stop_probe)
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              cwd='/', env=environment, start_new_session=True) as process:
            output = bytearray()
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(argv, timeout)
                        if selector.select(remaining):
                            chunk = os.read(process.stdout.fileno(), 65536)
                            if not chunk:
                                break
                            output += chunk[:PROBE_OUTPUT_MAX + 1 - len(output)]
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except BaseException as error:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                if isinstance(error, subprocess.TimeoutExpired):
                    return None, b''
                raise
        return process.returncode, bytes(output)
    finally:
        for number, handler in handlers.items():
            signal.signal(number, handler)


def read_verdict(code, output):
    if code is None:
        return 'indeterminada', 'plazo'
    if code != 0:
        return 'indeterminada', f'codigo-{code}'
    try:
        if len(output) > PROBE_OUTPUT_MAX:
            raise ValueError('salida de sonda demasiado grande')
        data = json.loads(output)
        integer(data['ms'], 0)
        if data['veredicto'] == 'sana':
            return 'sana', ''
        if data['veredicto'] == 'enferma' and PROBE_CAUSE.fullmatch(label(data['causa'])):
            return 'enferma', data['causa']
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    return 'indeterminada', 'salida-ilegible'


@dataclass
class VM:
    name: str
    repo: str
    tipo: str
    places: int
    classes: dict
    weights: dict
    idle: float | None
    path: Path
    prohibited: dict
    id: str = ''
    prepared: float = 0
    apt: bool = False
    probing: bool = False
    recorded_ids: set = field(default_factory=set)
    _power_event: tuple | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def journal(self):
        return self.path / 'eventos.jsonl'

    @property
    def auto_stop_ttl(self):
        return None if self.idle is None else min(SUITE_MAX + int(self.idle), TTL_MAX)

    @property
    def resume_ttl(self):
        # Siempre un TTL acotado: sin él, un arranque no tendría fin propio.
        return self.auto_stop_ttl or TTL_MAX

    def read_registration(self):
        record = read_json(self.path / 'registro.json')
        identifier = record['id']
        check_id(identifier)
        if (record['nombre'], record['repo'], record['tipo']) != (self.name, self.repo, self.tipo):
            raise ValueError('registro no coincide con el pool')
        if type(record['apta']) is not bool:
            raise ValueError('aptitud inválida')
        number(record['cpu_robada_pct'], 0)
        return identifier, epoch(record['preparada_en']), record['apta']

    def registration(self, now):
        current = self.read_registration()
        if now < self.prohibited.get(current[0], -math.inf):
            raise Unavailable('sin_vm', 'ID de VM reservado')
        return current

    def validate(self, now):
        try:
            current = self.registration(now)
        except (FileNotFoundError, KeyError, TypeError, ValueError, OverflowError):
            raise Unavailable('sin_vm', 'VM sin registro válido') from None
        if current != (self.id, self.prepared, self.apt):
            raise Unavailable('sin_vm', 'registro de VM cambió')

    def read_power_operation(self):
        try:
            operation = read_json(self.path / 'operacion.json')
        except FileNotFoundError:
            return None
        sandbox_id = operation['sandbox_id']
        check_id(sandbox_id)
        if sandbox_id == self.id:
            label(operation['id'])
            if operation['accion'] not in ('resume', 'stop'):
                raise ValueError('acción inválida')
            epoch(operation['desde'])
            if operation['accion'] == 'resume' and 'inicio' in operation:
                epoch(operation['inicio'])
        return operation

    def last_power_event(self):
        try:
            stream = self.journal.open('rb')
        except FileNotFoundError:
            return None
        except OSError:
            raise JournalError(self.name) from None
        with stream:
            stat = os.fstat(stream.fileno())
            version = (self.id, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            if self._power_event is None or self._power_event[0] != version:
                try:
                    kind = next((item['evento'] for item in events_from_end(stream, stat.st_size)
                                 if item['evento'] in ('arranque', 'encendida', 'apagada')
                                 and item.get('id') == self.id), None)
                except (OSError, KeyError, TypeError, ValueError, OverflowError):
                    kind = UNREADABLE_POWER_EVENT
                self._power_event = (version, kind)
            _, kind = self._power_event
            if kind is UNREADABLE_POWER_EVENT:
                raise JournalError(self.name)
            return kind

    def read_events(self):
        try:
            return events(self.journal)
        except (OSError, ValueError):
            raise JournalError(self.name) from None

    def event(self, kind, when, **fields):
        identity = {'id': self.id} if self.id else {}
        return {'evento': kind, 'en': stamp(when), 'vm': self.name, 'tipo': self.tipo, **identity, **fields}

    def lease_path(self, token):
        return private_dir(self.path / 'arriendos') / (token + '.json')

    def pending_lease_change(self):
        try:
            return read_json(self.path / 'arriendo-pendiente.json')
        except FileNotFoundError:
            return None

    def finish_lease_change(self):
        change = self.pending_lease_change()
        if change is None:
            return
        event = change['evento']
        if not any(item.get('cambio') == event['cambio'] for item in self.read_events()):
            append_event(self.journal, event)
        path = self.lease_path(event['arriendo'])
        if change['arriendo'] is None:
            remove(path)
        else:
            atomic_json(path, change['arriendo'])
        remove(self.path / 'arriendo-pendiente.json')

    def change_lease(self, kind, when, lease):
        event = self.event(kind, when, arriendo=lease['arriendo'], repo=lease['repo'],
                           corrida=lease['corrida'], cambio=uuid4().hex)
        atomic_json(self.path / 'arriendo-pendiente.json', {
            'evento': event,
            'arriendo': lease if kind == 'concedido' else None,
        })
        self.finish_lease_change()

    def lease_files(self):
        for path in (self.path / 'arriendos').glob('*.json'):
            try:
                yield path.stem, read_json(path)
            except FileNotFoundError:
                continue

    def lease_snapshot(self, now):
        # espera.lock serializa los cambios vivos. La VM puede estar recuperando un cambio pendiente.
        change = self.pending_lease_change()
        leases = dict(self.lease_files())
        self.include_grant(leases)
        if change is not None:
            token = change['evento']['arriendo']
            if change['arriendo'] is None:
                leases.pop(token, None)
            else:
                leases[token] = change['arriendo']
        return [lease for lease in leases.values() if epoch(lease['vence']) > now]

    def include_grant(self, leases):
        for path in (self.path / 'concesiones').glob('*.json'):
            try:
                grant = read_json(path)
            except FileNotFoundError:
                continue
            token = grant['arriendo']
            if token not in leases or epoch(grant['vence']) > epoch(leases[token]['vence']):
                leases[token] = grant

    def leases(self, now, *, expire=False):
        self.finish_lease_change()
        live = []
        files = dict(self.lease_files())
        self.include_grant(files)
        for lease in files.values():
            expiry = epoch(lease['vence'])
            if expiry > now:
                live.append(lease)
            elif expire:
                self.change_lease('vencido', expiry, lease)
                self.clear_grant(lease)
        return live

    def clear_grant(self, lease):
        remove(self.path / 'concesiones' / (lease['arriendo'] + '.json'))

    def shadow(self, lease):
        atomic_json(private_dir(self.path / 'concesiones') / (lease['arriendo'] + '.json'), lease)

    def used_places(self, leases):
        return sum(self.weights.get(lease['clase'], 1) for lease in leases)

    def fits(self, leases, kind):
        if kind == 'preparar':
            return not leases
        return (self.used_places(leases) + self.weights.get(kind, 1) <= self.places
                and not any(lease['clase'] == 'preparar' for lease in leases)
                and sum(lease['clase'] == kind for lease in leases) < self.classes.get(kind, self.places))

    def sick(self):
        if not self.probing:
            return None
        try:
            mark = read_json(self.path / 'enferma.json')
            label(mark['causa'])
            label(mark['fase'])
            if mark['id'] == self.id and epoch(mark['desde']) >= self.prepared:
                return mark
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            pass
        return None

    @property
    def paused(self):
        # Fuera de pool.json: editarlo invalida el corte de cobertura vigente.
        return (self.path / 'pausa.json').exists()

    def usable(self):
        return self.apt and self.sick() is None

    def open(self):
        return self.usable() and not self.paused

    def accepts(self, turn):
        if turn['repo'] != self.repo or self.name in turn.get('descartadas', ()):
            return False
        if turn['clase'] == 'preparar':
            return turn['vm'] == self.name
        if 'candidatas' in turn and self.name not in turn['candidatas']:
            return False
        return self.open() and self.fits([], turn['clase'])

    def covered_by_batch(self, reservations):
        return self.open() and any(
            item['repo'] == self.repo and 'vence_solicitado' not in item
            and any(self.classes.get(kind, self.places) > 0 for kind in item['clases'])
            for item in reservations)

    def blocks_wake(self, operation):
        return ((self.path / 'aviso-credenciales.json').exists()
                or (operation is not None and (operation['sandbox_id'] != self.id
                                               or operation['accion'] != 'stop'
                                               or operation.get('credenciales'))))


def fits_reservations(vm, kind, pending, capacity):
    # Una VM que ni vacía admite lo pendiente no le quita lugar, aunque las clases reservadas no quepan juntas.
    if not any(vm.fits([], reserved) for reserved in pending):
        return True
    loads = [(candidate, leases + ([{'clase': kind}] if candidate is vm else []))
             for candidate, leases in capacity]
    if len(pending) > sum(max(0, vm.places - vm.used_places(leases)) for vm, leases in loads):
        return False

    def place(index):
        if index == len(pending):
            return True
        kind = pending[index]
        for vm, leases in loads:
            if vm.fits(leases, kind):
                leases.append({'clase': kind})
                matched = place(index + 1)
                leases.pop()
                if matched:
                    return True
        return False

    return place(0)


@dataclass
class UsagePeriod:
    identifier: str
    prepared: float
    retired: float | None = None
    last_event_without_retirement: float | None = None
    created: float | None = None
    creation_error: str | None = None
    retirement_invalid: bool = False


def unix_notify(message):
    try:
        subprocess.run(
            ['/usr/bin/osascript', '-e', 'on run argv',
             '-e', 'display notification (item 1 of argv) with title "Boat pool"',
             '-e', 'end run', message],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def pid_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError as error:
        return error.errno == errno.EPERM
    return True


class Pool:
    def __init__(self, config, state, *, boat_factory=Boat, notify=unix_notify,
                 now=time.time, sleep=time.sleep, wake_launcher=launch_wake, probe_runner=run_probe,
                 readonly=False):
        if integer(config['version'], 1) != 1:
            raise ValueError('versión del pool inválida')
        self.now = now
        self.sleep = sleep
        self.notify = notify
        self.wake_launcher = wake_launcher
        self.probe_runner = probe_runner
        self.host = socket.gethostname()
        self.prohibited = read_prohibited(config['prohibidos'])
        # En seco (`cobertura --seco`) no se crea ni el directorio de estado.
        self.state = state if readonly else private_dir(state)
        from authority import Authority
        self.authority = Authority(self, config)
        self.boat = boat_factory(label(config['org']), label(config['llavero']))
        default_idle = number(config['inactividad_min'], 0)
        self.thresholds = {
            'reserva_arranques': integer(config['reserva_arranques'], 0),
            'horas_plan': number(config['piso']['horas_plan'], 0),
            'monedero_usd': number(config['piso']['monedero_usd'], 0),
        }
        self.vms = {}
        for data in config['vms']:
            name = label(data['nombre'])
            safe_name(name)
            if name in self.vms or data['tipo'] not in POOL_TYPES:
                raise ValueError('VM duplicada o tipo inválido')
            places = integer(data['lugares'], 1)
            classes = {label(kind): integer(limit, 0) for kind, limit in data.get('limite_clase', {}).items()}
            weights = data.get('peso_clase', {})
            if not isinstance(weights, dict):
                raise ValueError('peso_clase debe ser un objeto')
            weights = {label(kind): integer(weight, 1) for kind, weight in weights.items()}
            if any(weight > places for weight in weights.values()):
                raise ValueError('peso_clase supera los lugares de la VM')
            idle = data.get('inactividad_min', default_idle)
            idle = None if idle is None else number(idle, 0) * 60
            self.vms[name] = VM(name, label(data['repo']), data['tipo'], places,
                                classes, weights, idle, state / 'vms' / name, self.prohibited)
        self.probes = read_probes(config.get('sondas', {}), {vm.repo for vm in self.vms.values()})
        for vm in self.vms.values():
            vm.probing = vm.repo in self.probes and self.probes[vm.repo].mode == 'activa'

    def candidates(self, *, name=None, repo=None):
        if name is not None:
            safe_name(name)
            if name not in self.vms:
                raise Unavailable('sin_vm', 'VM fuera del pool')
        selected = []
        ids = Counter()
        for vm in self.vms.values():
            wanted = (name is None or name == vm.name) and (repo is None or repo == vm.repo)
            try:
                vm.id, vm.prepared, vm.apt = vm.registration(self.now())
            except Unavailable as error:
                if name == vm.name:
                    raise
                if wanted:
                    self.reject(str(error), nombre=vm.name)
                continue
            except (FileNotFoundError, KeyError, TypeError, ValueError, OverflowError):
                continue
            ids[vm.id] += 1
            if wanted:
                selected.append(vm)
        return [vm for vm in selected if ids[vm.id] == 1]

    def reject(self, reason, vm=None, **fields):
        if vm is not None:
            append_event(vm.journal, vm.event('rechazo', self.now(), motivo=reason, **fields))
            return
        with lock(self.state / 'eventos.lock'):
            append_event(self.state / 'eventos.jsonl',
                         {'evento': 'rechazo', 'en': stamp(self.now()), 'motivo': reason, **fields})

    def gates(self):
        values = self.boat.limits()
        gates = {}
        for name, keys in GATES.items():
            current = values
            try:
                for key in keys:
                    current = current[key]
                current = number(current)
            except (KeyError, TypeError, ValueError):
                current = None
            threshold = self.thresholds[name]
            gates[name] = {'valor': current, 'minimo': threshold,
                           'abierta': current is not None and current >= threshold}
        return gates

    def check_gates(self, vm):
        closed = [name for name, gate in self.gates().items() if not gate['abierta']]
        for gate in closed:
            self.reject('puerta cerrada', vm, puerta=gate)
        if closed:
            raise Unavailable('puerta', 'puerta cerrada: ' + ', '.join(closed))

    def check_query_id(self, name, identifier, *, now=None):
        safe_name(name)
        check_id(identifier)
        if now is None:
            now = self.now()
        if now < self.prohibited.get(identifier, -math.inf):
            raise BoatError('ID de VM reservado')

    def fetch_creation(self, name, identifier, prepared, *, now=None):
        self.check_query_id(name, identifier, now=now)
        info = self.boat.sandbox(identifier)
        if not isinstance(info, dict) or (info.get('id'), info.get('name')) != (identifier, name):
            raise BoatError('VM de Boat no coincide con el registro')
        try:
            created_at = label(info.get('createdAt'))
            created = epoch(created_at)
            if created > prepared + RELOJ_BOAT:
                raise ValueError('creación posterior a la preparación')
        except (TypeError, ValueError, OverflowError):
            raise BoatError('Boat no confirmó createdAt a menos de 60 s después de preparada_en') from None
        return created_at, created

    def validate(self, vm):
        vm.validate(self.now())
        if vm.id in vm.recorded_ids:
            return
        if not any(item['evento'] == 'registro' and item.get('id') == vm.id
                   for item in vm.read_events()):
            event = vm.event('registro', vm.prepared)
            try:
                event['creada_en'], _ = self.fetch_creation(vm.name, vm.id, vm.prepared)
            except BoatError:
                pass
            append_event(vm.journal, event)
        vm.recorded_ids.add(vm.id)

    def check_identity(self, vm):
        self.validate(vm)
        matching = [item for item in self.boat.find(vm.name)
                    if isinstance(item, dict) and item.get('name') == vm.name]
        if len(matching) != 1 or matching[0].get('id') != vm.id:
            raise Unavailable('api', 'VM de Boat no coincide con el registro')

    def sandbox_info(self, vm):
        self.validate(vm)
        info = self.boat.sandbox(vm.id)
        if not isinstance(info, dict) or (info.get('id'), info.get('name')) != (vm.id, vm.name):
            raise Unavailable('api', 'VM de Boat no coincide con el registro')
        return info

    def observe(self, vm, info=None):
        if info is None:
            info = self.sandbox_info(vm)
        state = info.get('state')
        states = READY | STOPPED | STARTING | STOPPING | {'error', 'cancelled'}
        if not isinstance(state, str) or state not in states:
            raise BoatError('estado de VM desconocido')
        if state == 'error':
            self.warn_vm(vm, 'error', 'Boat informa un error en ' + vm.name)
        else:
            remove(vm.path / 'aviso-error.json')
        pending = self.power_operation(vm)
        if pending and pending['accion'] == 'resume' and state in READY | STARTING:
            self.record_power_event(vm, pending, 'arranque', epoch(pending['desde']))
        if pending and pending['accion'] == 'stop' and state in STOPPED:
            self.record_power_event(vm, pending, 'apagada', self.now())
            remove(vm.path / 'operacion.json')
        if state in READY and self.stop_pending(pending):
            return 'archiving'
        stop = info.get('stop')
        if state in READY and isinstance(stop, dict) and stop.get('status') in ('pending', 'failing'):
            return 'archiving'
        if state in READY and vm.last_power_event() == 'apagada':
            append_event(vm.journal, vm.event('encendida', self.now()))
        return state

    def stop_pending(self, operation):
        return bool(operation and operation['accion'] == 'stop' and (
            operation.get('credenciales') or self.now() - epoch(operation['desde']) < POWER_TIMEOUT
        ))

    def power_operation(self, vm):
        path = vm.path / 'operacion.json'
        marker = vm.path / 'aviso-operacion.json'
        try:
            operation = vm.read_power_operation()
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            message = 'Operación pendiente sin identificar en ' + vm.name
            self.warn_vm(vm, 'operacion', message)
            raise BoatError(message) from None
        remove(marker)
        if operation is None or operation['sandbox_id'] == vm.id:
            return operation
        append_event(vm.journal, vm.event('operacion_descartada', self.now(), operacion=operation.get('id')))
        remove(path)
        return None

    def record_power_event(self, vm, operation, kind, when):
        if not any(item['evento'] == kind and item.get('operacion') == operation['id']
                   for item in vm.read_events()):
            append_event(vm.journal, vm.event(kind, when, operacion=operation['id']))

    def send_power(self, vm, action, *, restart=False, before_resume=None):
        self.validate(vm)
        previous = self.power_operation(vm)
        operation = {'id': uuid4().hex, 'sandbox_id': vm.id, 'accion': action, 'desde': stamp(self.now())}
        until = resume_deadline(previous) if action == 'resume' else None

        def mark():
            # La espera de un corte no cuenta como envío, y el plazo de una reanudación adoptada puede vencer en ella.
            now = self.now()
            operation['desde'] = operation['inicio'] = stamp(now)
            if until is not None and not restart:
                if now >= until:
                    raise BoatError(POWER_UNCONFIRMED)
                operation['inicio'] = previous.get('inicio', previous['desde'])
        if action == 'resume':
            mark()
            if until is not None and self.now() - epoch(previous['desde']) < POWER_TIMEOUT:
                raise BoatError('reanudación anterior sin confirmar')
        if action == 'stop' and previous and (previous['accion'] == 'resume' or previous.get('credenciales')):
            operation['credenciales'] = True
        if action == 'stop':
            if (previous and previous['accion'] == 'stop' and previous.get('enviado')):
                raise Denied('apagado pendiente de cierre')
            if self.authority.root.exists():
                operation['enviado'] = True
            self.authority.before_stop(vm, operation)
        ticket = ttl = None
        if action == 'resume':
            ttl = vm.resume_ttl

            def confirm():
                mark()
                if before_resume is not None:
                    before_resume(resume_deadline(operation))
                    mark()  # Confirmar espera un candado: el plazo pudo vencer ahí.

            def reserve():
                # Se confirma antes de reservar y otra vez justo antes de enviar: mientras entraba otro corte o
                # contestaba Boat pudo irse la demanda, o una reserva pudo tomar la VM.
                confirm()
                ticket = self.authority.expansion(vm, 'resume', ttl)
                try:
                    confirm()
                except Exception:
                    self.authority.forget(ticket.key)
                    raise
                return ticket
            ticket = self.recut(reserve, Moved)

        def submit():
            # La marca va pegada al envío: un boleto vencido no deja constancia de un arranque que nadie pidió.
            atomic_json(vm.path / 'operacion.json', operation)
            remove(vm.path / 'auto-stop.json')
            return self.boat.power(vm, action, ttl=ttl)
        if ticket is None:
            submit()
        else:
            ticket.send(submit)
        if action == 'resume':
            self.record_power_event(vm, operation, 'arranque', epoch(operation['desde']))
        return operation

    def wait_power(self, vm, target, pending, *, timeout=POWER_TIMEOUT):
        deadline = time.monotonic() + timeout
        while True:
            info = self.sandbox_info(vm)
            state = self.observe(vm, info)
            if state in target:
                return info
            if state not in pending or time.monotonic() >= deadline:
                raise BoatError(POWER_UNCONFIRMED)
            self.sleep(1)

    def check_start_credentials(self, vm, state, info, pending, *, wait):
        if pending and pending.get('credenciales'):
            self.stop_unverified(vm, self.sandbox_info(vm)['state'], wait=wait)
            raise BoatError('Boat no acreditó la ausencia de credenciales al reanudar')
        if state in READY and resume_deadline(pending) is not None:
            self.check_resumed(vm, info, pending, wait=wait)

    def resume_step(self, vm, state, pending, *, send, requested_at, deadline, before_resume=None):
        until = resume_deadline(pending)
        can_restart = False
        if until is not None:
            now = self.now()
            retry_at = epoch(pending['desde']) + POWER_TIMEOUT
            if state not in STARTING | STOPPED:
                raise BoatError(POWER_UNCONFIRMED)
            if now >= until:
                can_restart = send and state in STOPPED and requested_at > until and now >= retry_at
                if until < requested_at < retry_at:
                    remaining = deadline - time.monotonic()
                    if not can_restart and remaining > 0:
                        # El último POST aún puede confirmarse dentro de la espera del pedido.
                        return None
                    can_restart = can_restart and remaining >= 0
                if not can_restart:
                    raise BoatError(POWER_UNCONFIRMED)
            elif state in STARTING or not send or now < retry_at:
                return until
        if state in STOPPED and send:
            with lock(self.state / 'arranques.lock'):
                self.check_gates(vm)
                operation = self.send_power(vm, 'resume', restart=can_restart, before_resume=before_resume)
            return resume_deadline(operation)
        if state not in STARTING | STOPPED:
            raise BoatError('estado de VM no reanudable')
        return None

    def start(self, vm, state, info, *, before_resume=None):
        pending = self.power_operation(vm)
        self.check_start_credentials(vm, state, info, pending, wait=True)
        if state in READY:
            self.authority.reserve(vm, info, 'encender')
            return info
        if state in STOPPING and resume_deadline(pending) is None:
            self.wait_power(vm, STOPPED, STOPPING)
            state = 'archived'
        requested_at = self.now()
        deadline = time.monotonic() + RESUME_TIMEOUT
        while state not in READY:
            until = self.resume_step(vm, state, pending, send=True, requested_at=requested_at,
                                     deadline=deadline, before_resume=before_resume)
            if until is not None or resume_deadline(pending) is None:
                timeout = RESUME_TIMEOUT if until is None else until - self.now()
                info = self.wait_power(vm, READY, STARTING | STOPPED, timeout=timeout)
                break
            self.sleep(min(1, max(0, deadline - time.monotonic())))
            info = self.sandbox_info(vm)
            state = self.observe(vm, info)
            pending = self.power_operation(vm)
        pending = self.power_operation(vm)
        self.check_start_credentials(vm, 'ready', info, pending, wait=True)
        return info

    def check_resumed(self, vm, info, pending, *, wait):
        if info.get('state') in READY and info.get('holdsCreatorLogins') is False:
            remove(vm.path / 'operacion.json')
            remove(vm.path / 'aviso-credenciales.json')
            return
        atomic_json(vm.path / 'operacion.json', {**pending, 'accion': 'stop', 'credenciales': True})
        self.stop_unverified(vm, info['state'], wait=wait)
        raise BoatError('Boat no acreditó la ausencia de credenciales al reanudar')

    def stop_unverified(self, vm, state, *, wait):
        self.warn_vm(vm, 'credenciales', 'Boat no acreditó la ausencia de credenciales en ' + vm.name)
        self.stop(vm, state, wait=wait)

    def stop(self, vm, state, *, wait):
        if state in STOPPED:
            return
        if state in READY:
            self.send_power(vm, 'stop')
        elif state not in STOPPING:
            raise BoatError('VM aún no se puede detener')
        if wait:
            self.wait_power(vm, STOPPED, READY | STOPPING)
        else:
            self.observe(vm)

    def flush_reservation_events(self, data, *, recover=False):
        journal = self.state / 'eventos.jsonl'
        with lock(self.state / 'eventos.lock'):
            recorded = {event.get('cambio') for event in events(journal)} if recover else set()
            for event in data['eventos_pendientes']:
                if event['cambio'] not in recorded:
                    append_event(journal, event)
        atomic_json(self.state / 'reservas.json', {'reservas': data['reservas']})

    def write_reservations(self, reservations, changes):
        data = {'reservas': reservations, 'eventos_pendientes': [
            {'evento': kind, 'en': when, 'cambio': uuid4().hex, **self.reservation_data(reservation)}
            for kind, when, reservation in changes
        ]}
        atomic_json(self.state / 'reservas.json', data)
        self.flush_reservation_events(data)

    @staticmethod
    def reservation_data(reservation):
        return {key: reservation[key] for key in ('repo', 'lote', 'clases', 'vence')}

    def reservations(self, now, *, include_expired=False):
        # El lector y las escrituras de reservas comparten espera.lock.
        try:
            data = read_json(self.state / 'reservas.json')
        except FileNotFoundError:
            return []
        if data.get('eventos_pendientes'):
            self.flush_reservation_events(data, recover=True)
        kept, expired = [], []
        for item in data['reservas']:
            end = epoch(item['vence'])
            if end > now and not item.get('vencida'):
                kept.append(item)
                continue
            if not item.get('vencida'):
                expired.append(('reserva-vencida', item['vence'], item))
            # Un reintento tardío de --vence puede traer un EPOCH posterior.
            if 'vence_solicitado' in item and end + RESERVATION_TTL_MAX > now:
                kept.append({**item, 'vencida': True})
        if expired or len(kept) != len(data['reservas']):
            self.write_reservations(kept, expired)
        return kept if include_expired else [item for item in kept if not item.get('vencida')]

    def reservation_command(self, repo, batch, classes=None, ttl=None, *, until=None):
        with lock(self.state / 'espera.lock'):
            now = self.now()
            reserve = classes is not None and (until is None or until > now)
            if reserve and not any(vm.repo == repo for vm in self.vms.values()):
                raise InvalidUse('repositorio sin VMs en el pool')
            reservations = self.reservations(now, include_expired=True)
            previous = next((item for item in reservations if (item['repo'], item['lote']) == (repo, batch)), None)
            if previous is not None and previous.get('vencida') and (not reserve or until is not None):
                return
            if previous is not None:
                reservations.remove(previous)
            if reserve:
                end = now + ttl if until is None else min(until, now + RESERVATION_TTL_MAX)
                if until is not None and previous is not None and 'vence_solicitado' in previous:
                    end = min(end, epoch(previous['vence']))
                    until = min(until, previous['vence_solicitado'])
                reservation = {'repo': repo, 'lote': batch, 'clases': classes, 'vence': stamp(end)}
                if until is not None:
                    reservation['vence_solicitado'] = until
                reservations.append(reservation)
                self.write_reservations(reservations, [('reservado', stamp(now), reservation)])
            elif previous is not None:
                if 'vence_solicitado' in previous:
                    # Un pool anterior que siga en espera decide sólo por `vence`: la marca ya venció para él.
                    reservations.append({**previous, 'vence': stamp(now), 'vencida': True})
                self.write_reservations(reservations, [('reserva-liberada', stamp(now), previous)])
        if reserve and until is None and (previous is None or previous.get('vencida')):
            self.wake_launcher(repo, self.state)

    def reservation_loads(self, repo, now):
        pending = Counter(kind for item in self.reservations(now) if item['repo'] == repo
                          for kind in item['clases'])
        if not pending:
            return [], []
        capacity = []
        for vm in self.candidates(repo=repo):
            current = {l['arriendo']: l for l in vm.lease_snapshot(now)}
            current.update(self.authority.occupancy(vm))
            leases = list(current.values())
            if vm.open():
                capacity.append((vm, leases))
            for lease in leases:
                if lease.get('prioridad') == 'tren' and lease.get('repo') == repo:
                    pending[lease['clase']] -= 1
        return list(pending.elements()), capacity

    def turns(self):
        waiting = []
        now = self.now()
        for path in private_dir(self.state / 'espera').glob('*.json'):
            turn = read_json(path)
            if ('vence' not in turn
                    or max(epoch(turn['vence']), epoch(turn.get('comprobando_hasta', 0))) <= now
                    or turn['host'] != self.host or not pid_alive(turn['pid'])):
                remove(path)
            else:
                waiting.append(turn)
        return sorted(waiting, key=lambda item: (PRIORITY[item['prioridad']], item['orden'], item['turno']))

    def ask_order(self, candidates, kind):
        if len(candidates) < 2:
            return candidates
        now = self.now()
        order = {}
        for vm in candidates:
            try:
                with lock(vm.path / 'lock', wait=False) as acquired:
                    if not acquired:
                        continue
                    leases = vm.leases(now)
                    fits = vm.fits(leases, kind)
                    operation = vm.read_power_operation()
                    if operation and operation['sandbox_id'] != vm.id:
                        operation = None
                    resuming = resume_deadline(operation) is not None
                    stopped = vm.last_power_event() == 'apagada'
                    stopping = self.stop_pending(operation)
                    order[vm.name] = (not fits, (stopped or stopping) and not resuming, resuming,
                                      vm.used_places(leases) / vm.places)
            except (JournalError, OSError, KeyError, TypeError, ValueError, OverflowError):
                continue
        return sorted(candidates, key=lambda vm: order.get(vm.name, (True, True, True, math.inf)))

    def registered_resume_deadline(self, vm):
        try:
            operation = vm.read_power_operation()
            if operation and operation['sandbox_id'] == vm.id:
                return resume_deadline(operation)
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            pass  # La validación con el candado registra y avisa de las marcas ilegibles.
        return None

    def accepting(self, vm, turn, leases, queue, blocked):
        """Turnos de la fila que caben en la VM y no ceden ante `turn`. Anota en `blocked` si lo frena una reserva."""
        priority = PRIORITY[turn['prioridad']]
        accepting = [item for item in queue
                     if PRIORITY[item['prioridad']] <= priority and vm.accepts(item)
                     and (not item.get('sin_corte') or item['turno'] == turn['turno'])
                     and (item['clase'] == 'preparar' or vm.fits(leases, item['clase']))]
        other_classes = {item['clase'] for item in accepting
                         if item['prioridad'] not in RESERVATION_EXEMPT_PRIORITIES}
        if not other_classes:
            return accepting
        pending, capacity = self.reservation_loads(turn['repo'], self.now())
        refused = {kind for kind in other_classes if not fits_reservations(vm, kind, pending, capacity)}
        if (turn['prioridad'] not in RESERVATION_EXEMPT_PRIORITIES
                and turn['clase'] in refused and vm.fits(leases, turn['clase'])):
            blocked.add(vm.name)
        return [item for item in accepting if item['prioridad'] in RESERVATION_EXEMPT_PRIORITIES
                or item['clase'] not in refused]

    @staticmethod
    def may_start(vm, turn, accepting):
        # Un turno que sigue otra VM conserva su lugar para conceder cuando esté lista.
        starter = next((item for item in accepting if item.get('reanudando') in (None, vm.name)), None)
        return starter is not None and starter['turno'] == turn['turno']

    def claim(self, candidates, turn, path, followed, reclaim_by, locks, blocked):
        contended = False
        eligible = False
        locked_until = -math.inf
        with lock(self.state / 'espera.lock'):
            queue = self.turns()
            for vm in candidates:
                if vm.paused and turn.get('reanudando') == vm.name and not vm.accepts(turn):
                    # La VM que seguía se cerró: el turno recupera su derecho a encender otra.
                    del turn['reanudando']
                    atomic_json(path, turn)
                    continue
                if not locks.enter_context(lock(vm.path / 'lock', wait=False)):
                    locks.close()
                    contended = True
                    until = self.registered_resume_deadline(vm)
                    if until is not None:
                        followed_until = followed.get(vm.id)
                        if resume_replaced(followed_until, until):
                            until = followed_until
                        elif until > self.now():
                            followed[vm.id] = until
                        locked_until = max(locked_until, until + LOCK_WAIT)
                    elif vm.id in followed:
                        until = reclaim_by.setdefault(vm.id, self.now() + LOCK_WAIT)
                        locked_until = max(locked_until, until)
                    continue
                try:
                    identifier, prepared, apt = vm.registration(self.now())
                except Unavailable as error:
                    self.reject(str(error), vm)
                    locks.close()
                    continue
                except (FileNotFoundError, KeyError, TypeError, ValueError, OverflowError):
                    locks.close()
                    continue
                if identifier != vm.id:
                    vm = next((item for item in self.candidates() if item.name == vm.name), None)
                    if vm is None:
                        locks.close()
                        continue
                else:
                    vm.prepared, vm.apt = prepared, apt
                if not vm.accepts(turn):
                    locks.close()
                    continue
                try:
                    self.authority.repair_shadows(vm)
                    leases = vm.leases(self.now())
                except JournalError:
                    eligible = True
                    locks.close()
                    continue
                accepting = self.accepting(vm, turn, leases, queue, blocked)
                fits = vm.fits(leases, turn['clase'])
                first = accepting[0] if accepting else None
                can_grant = fits and first is not None and first['turno'] == turn['turno']
                can_resume = fits and self.may_start(vm, turn, accepting)
                if (can_grant or can_resume or vm.id in followed
                        or self.registered_resume_deadline(vm) is not None):
                    if can_resume and not turn.get('reanudando'):
                        # El turno sigue vivo mientras se comprueba si hace falta el primer POST.
                        turn['comprobando_hasta'] = stamp(self.now() + RESUME_TIMEOUT)
                        atomic_json(path, turn)
                    return vm, leases, can_grant, can_resume, contended, eligible, locked_until
                eligible = True
                locks.close()
        return None, [], False, False, contended, eligible, locked_until

    def ask_resume(self, vm, state, pending, waits, *, send, requested_at, deadline, before_resume):
        if resume_deadline(pending) is None and state in STARTING | STOPPING:
            # Boat también puede iniciar una transición sin una marca local.
            timeout = RESUME_TIMEOUT if state in STARTING else POWER_TIMEOUT
            until = waits.setdefault((vm.id, timeout), self.now() + timeout)
            if self.now() >= until:
                raise BoatError(POWER_UNCONFIRMED)
            return until
        return self.resume_step(vm, state, pending, send=send, requested_at=requested_at, deadline=deadline,
                                before_resume=before_resume)

    def extend_turn(self, turn, path, expiry, resuming):
        current = epoch(turn['vence'])
        if expiry > current or resuming != turn.get('reanudando') or 'comprobando_hasta' in turn:
            with lock(self.state / 'espera.lock'):
                turn.pop('comprobando_hasta', None)
                turn.update(vence=stamp(max(current, expiry)), reanudando=resuming)
                atomic_json(path, turn)

    def confirm_resume(self, vm, turn, path, expiry, blocked):
        """Prolonga el turno justo antes de encender. Cede si, desde `claim`, otro turno o una reserva tomó la VM."""
        with lock(self.state / 'espera.lock'):
            now = self.now()
            turn['vence'] = stamp(max(epoch(turn['vence']), expiry + LOCK_WAIT))
            atomic_json(path, turn)
            leases = vm.leases(now)
            if not (vm.fits(leases, turn['clase'])
                    and self.may_start(vm, turn, self.accepting(vm, turn, leases, self.turns(), blocked))):
                raise WakeSkipped
            turn.pop('comprobando_hasta', None)
            turn['reanudando'] = vm.name
            atomic_json(path, turn)

    def ask(self, args):
        if args.vm in self.vms and self.vms[args.vm].repo != args.repo:
            raise InvalidUse('la VM pertenece a otro repositorio')
        turn = {'turno': uuid4().hex, 'repo': args.repo, 'corrida': args.corrida,
                'clase': args.clase, 'vm': args.vm, 'prioridad': args.prioridad,
                'orden': time.time_ns(), 'host': self.host, 'pid': os.getpid(), 'descartadas': []}
        if args.candidatas is not None:
            for name in args.candidatas:
                if name not in self.vms:
                    raise InvalidUse(f'VM fuera del pool: {name}')
                if self.vms[name].repo != args.repo:
                    raise InvalidUse(f'la VM pertenece a otro repositorio: {name}')
            turn['candidatas'] = args.candidatas
        key = self.authority.request(args).key
        with lock(private_dir(self.state / 'solicitudes') / (key + '.lock')):
            op = self.recut(lambda: self.authority.recover(args), Moved)
            if op:
                vm = self.vms[op['vm']]
                with lock(vm.path / 'lock'):
                    vm.id, vm.prepared, vm.apt = vm.registration(self.now())
                    op = self.recut(lambda: self.authority.recover(args), Moved)
                    if op['id'] != vm.id:
                        raise Denied('VM sustituida')
                    lease = op['lease']
                    vm.finish_lease_change()
                    path = vm.lease_path(lease['arriendo'])
                    if not path.exists():
                        vm.change_lease('concedido', epoch(lease['desde']), lease)
                    elif read_json(path) != lease:
                        atomic_json(path, lease)
                    vm.clear_grant(lease)
                    return self.grant_result(vm, lease)
            return self.wait_for_place(args, turn)

    def wait_for_place(self, args, turn):
        registered = self.candidates(repo=args.repo, name=args.vm)
        candidates = [vm for vm in registered if vm.accepts(turn)]
        if not candidates:
            raise self.sick_or(registered, turn, Unavailable('sin_vm', 'sin VM apta o registrada'))
        closed = [vm for vm in registered if vm.paused and vm not in candidates]
        path = private_dir(self.state / 'espera') / (turn['turno'] + '.json')
        with lock(self.state / 'espera.lock'):
            started = time.monotonic()
            requested_at = self.now()
            turn.update(desde=stamp(requested_at), vence=stamp(requested_at + args.esperar + LOCK_WAIT))
            atomic_json(path, turn)
        deadline = started + args.esperar
        last_error = None
        rechecked = False
        waits = {}
        followed = {}
        ready_by = {}
        reclaim_by = {}
        blocked = set()
        reservation_delayed = False
        probed_until = {}
        discard_causes = set()
        parent = os.getppid()
        retried = started
        cut_until = started + (CUT_WAIT if args.esperar else CUT_WAIT_NO_QUEUE)
        cut_missed, own, kept = False, True, set()
        try:
            while candidates:
                # `mas` y `reanudar` también sirven a los turnos que ya esperan.
                reopened = {vm.name for vm in closed if not vm.paused}
                if reopened:
                    # Su registro pudo cambiar en pausa: una preparación la deja apta o le da otro id.
                    closed = [vm for vm in closed if vm.name not in reopened]
                    candidates += [vm for vm in self.candidates(repo=args.repo)
                                   if vm.name in reopened and vm.accepts(turn)]
                blocked.clear()
                ordered = iter(self.ask_order(candidates, turn['clase']))
                contended = eligible = False
                resume_until = turn_until = -math.inf
                wait_before_resume = -math.inf
                waiting_to_restart = False
                adopted = None
                released = False
                missing = None
                while True:
                    error = None
                    followed_vm = turn.get('reanudando')
                    with ExitStack() as locks:
                        vm, leases, can_grant, can_resume, busy, accepted, locked_until = self.claim(
                            ordered, turn, path, followed, reclaim_by, locks, blocked)
                        contended |= busy
                        eligible |= accepted
                        released |= followed_vm is not None and 'reanudando' not in turn
                        resume_until = max(resume_until, locked_until)
                        turn_until = max(turn_until, locked_until)
                        if vm is None:
                            break
                        resuming = turn.get('reanudando')
                        try:
                            self.check_identity(vm)
                            info = self.sandbox_info(vm)
                            state = self.observe(vm, info)
                            pending = self.power_operation(vm)
                            pending_until = resume_deadline(pending)
                            if resume_replaced(followed.get(vm.id), pending_until):
                                raise BoatError(POWER_UNCONFIRMED)
                            if can_grant or (can_resume and state not in READY):
                                if leases and state not in READY:
                                    raise BoatError('VM con arriendos vivos fuera de servicio')
                                self.check_start_credentials(vm, state, info, pending, wait=False)
                            if state in READY:
                                if can_grant:
                                    probe = self.probes.get(args.repo) if args.clase != 'preparar' else None
                                    request = self.authority.request(args)
                                    funded = ('pedir:' + request.key, args.ttl + (probe.timeout if probe else 0),
                                              request)
                                    args.funding, info = self.fund(vm, info, *funded, own=own)
                                if (not can_grant and vm.name not in blocked
                                        and (pending_until is not None or vm.id in followed)
                                        and vm.fits(leases, turn['clase'])):
                                    # El primero de la fila también tiene que observar READY.
                                    until = ready_by.setdefault(vm.id, self.now() + LOCK_WAIT)
                                    resume_until = max(resume_until, until)
                                    turn_until = max(turn_until, until)
                                    wait_before_resume = max(wait_before_resume, until)
                                if resuming == vm.name:
                                    resuming = None
                                if can_grant and args.clase != 'preparar':
                                    self.check_health(vm, leases, args, probed_until, lambda timeout: self.extend_turn(
                                        turn, path, self.now() + timeout + LOCK_WAIT, resuming))
                            elif (cut_missed and vm.id not in kept
                                    and time.monotonic() > deadline + CUT_WAIT_STOPPED):
                                raise Denied('sin tiempo para encender la VM tras esperar un corte')
                            else:
                                ready_by.pop(vm.id, None)
                                send = can_resume and (self.now() >= wait_before_resume or pending_until is not None)
                                try:
                                    until = self.ask_resume(
                                        vm, state, pending, waits, send=send, requested_at=requested_at,
                                        deadline=deadline, before_resume=lambda expiry: self.confirm_resume(
                                            vm, turn, path, expiry, blocked),
                                    )
                                except WakeSkipped:
                                    # Cede sin descartar la VM. Un envío anterior conserva su plazo y se sigue.
                                    can_resume = False
                                    until = pending_until if (pending_until or 0) > self.now() else None
                                if until is not None:
                                    if state in STARTING | STOPPED:
                                        kept.add(vm.id)
                                        if pending_until is not None or state in STOPPED:
                                            followed[vm.id] = until
                                        else:
                                            followed.setdefault(vm.id, None)
                                        if can_resume:
                                            resuming = vm.name
                                        elif adopted is None:
                                            # Primero busca una VM que este turno pueda arrancar.
                                            adopted = vm.name
                                    else:
                                        wait_before_resume = max(wait_before_resume, until)
                                    resume_until = max(resume_until, until)
                                    turn_until = max(turn_until, until + LOCK_WAIT)
                                else:
                                    waiting_to_restart |= pending_until is not None
                                    if resuming == vm.name:
                                        resuming = None
                        except JournalError as rejected:
                            self.reject(str(rejected), nombre=vm.name, repo=args.repo, corrida=args.corrida)
                            error = rejected
                        except Moved:
                            raise  # El corte es de la organización: otra VM no lo evita, sólo gastaría un arranque.
                        except Refresh as stale:
                            missing = stale
                        except (Unavailable, BoatError, Denied) as rejected:
                            self.reject(str(rejected), vm, repo=args.repo, corrida=args.corrida)
                            error = rejected
                        else:
                            eligible = True
                            if can_grant and state in READY:
                                if vm.idle is not None:
                                    self.try_renew_vm(vm, info)
                                for refunds in range(REFUND_MAX, -1, -1):
                                    try:
                                        grant = self.place(vm, args, turn, path, blocked)
                                    except Moved:
                                        if not refunds:
                                            raise
                                    else:
                                        if grant is None:
                                            break
                                        return grant
                                    # Entró otro corte tras financiar. Financia de nuevo sin soltar esta VM: pasar a
                                    # otra podría encenderla sin necesidad.
                                    try:
                                        args.funding, _ = self.fund(vm, self.sandbox_info(vm), *funded)
                                    except Moved:
                                        raise
                                    except Refresh as stale:
                                        missing = stale
                                        break
                        if missing is not None:
                            clock = time.monotonic()
                            limit = cut_until if state in READY else min(cut_until, deadline + CUT_WAIT_STOPPED)
                            # La última pasada y el último intento también caben en el tope.
                            if (clock + CUT_PAUSE + LOCK_WAIT > limit or not self.recent_cut()
                                    or isinstance(missing, Behind) and len(candidates) > 1):
                                self.reject(str(missing), vm, repo=args.repo, corrida=args.corrida)
                                error, missing = missing, None
                            elif not cut_missed:
                                append_event(vm.journal, vm.event('espera_corte', self.now(), motivo=str(missing),
                                                                  repo=args.repo, corrida=args.corrida))
                                cut_missed = True
                    if missing is not None:
                        break
                    if error is not None:
                        last_error = error
                        discard_causes.add(getattr(error, 'cause', 'api'))
                        blocked.discard(vm.name)
                        turn['descartadas'].append(vm.name)
                        rechecked = False
                        candidates.remove(vm)
                        with lock(self.state / 'espera.lock'):
                            turn.pop('comprobando_hasta', None)
                            if turn.get('reanudando') == vm.name:
                                turn.pop('reanudando')
                            atomic_json(path, turn)
                    else:
                        self.extend_turn(turn, path, turn_until, resuming)
                if missing is not None:
                    # Sin el candado de ninguna VM: el siguiente intento repite todas las comprobaciones.
                    # La pasada de la espera, si la hizo este pedido, vale por la propia del intento que sigue.
                    own = not self.wait_cut(registered, candidates, turn, path, limit - clock, parent)
                    retried = time.monotonic()
                    rechecked = False
                    continue
                # Tras hacer fila o encender una VM puede faltar otro corte: cada intento tiene su pasada.
                own = True
                if released:
                    # Las candidatas anteriores en esta vuelta aún lo veían siguiendo la VM cerrada.
                    continue
                # Una candidata ocupada aún podría dar a este turno su propio arranque.
                resuming = turn.get('reanudando') or (adopted if not contended else None)
                self.extend_turn(turn, path, turn_until, resuming)
                reservation_delayed |= bool(blocked)
                if not candidates:
                    break
                if not (contended or eligible or rechecked):
                    registered = self.candidates(repo=args.repo, name=args.vm)
                    candidates = [vm for vm in registered if vm.accepts(turn)]
                    if not candidates:
                        raise self.sick_or(registered, turn, Unavailable('sin_vm', 'sin VM apta o registrada'))
                    closed = [vm for vm in registered if vm.paused and vm not in candidates]
                    rechecked = True
                    continue
                attempt_until = deadline
                if retried > started or contended and args.esperar == 0:
                    # Quienes esperaban el mismo corte reintentan a la vez y se turnan el candado y la fila.
                    attempt_until = max(deadline, retried + LOCK_WAIT)
                resume_remaining = resume_until - self.now()
                remaining = max(attempt_until - time.monotonic(), resume_remaining)
                if remaining <= 0:
                    break
                self.sleep(min(1 if resume_remaining > 0 or waiting_to_restart else 0.25, remaining))
                rechecked = False
            # Sin candidatas, el último error explica la salida. Al vencer la espera, que ninguna reciba ya pruebas
            # o la reserva que frenó al turno.
            if candidates and not any(vm.accepts(turn) for vm in candidates):
                raise self.sick_or(registered, turn, Unavailable('sin_vm', 'sin VM apta o registrada'))
            if candidates and reservation_delayed:
                raise Unavailable('sin_lugar', 'sin lugar al vencer la espera (una reserva del tren frenó el turno)')
            if last_error is not None:
                raise self.sick_or(registered, turn, last_error) if discard_causes == {'enferma'} else last_error
            raise Unavailable('sin_lugar', 'sin lugar al vencer la espera')
        finally:
            with lock(self.state / 'espera.lock'):
                remove(path)

    def recent_cut(self):
        """Con el último corte ya vencido la falla no es de paso: el pedido sale como siempre, sin esperar."""
        try:
            return self.now() < number(read_json(self.authority.proof)['vigente_hasta'])
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            return False

    def wait_cut(self, registered, candidates, turn, path, remaining, parent):
        """Pausa y pasada de un pedido al que sólo le falta un corte. Sale en cuanto nadie lo aceptaría.

        :returns: Si la pasada fue propia, y no la que otro terminó durante la pausa.
        """
        def check():
            if not any(vm.accepts(turn) for vm in candidates):
                raise self.sick_or(registered, turn, Unavailable('sin_vm', 'sin VM apta o registrada'))
            if os.getppid() != parent:
                raise Unavailable('sin_lugar', 'murió quien pedía el lugar')
        check()
        seen = self.last_pass().get('en')
        with lock(self.state / 'espera.lock'):
            turn.pop('comprobando_hasta', None)
            # Mientras espera cede su puesto en la fila: ni retiene un lugar ni el derecho a encender una VM.
            turn.update(vence=stamp(max(epoch(turn['vence']), self.now() + remaining + LOCK_WAIT)),
                        reanudando=None, sin_corte=True)
            atomic_json(path, turn)
        until = time.monotonic() + CUT_PAUSE
        while (left := until - time.monotonic()) > 0:
            self.sleep(min(1, left))
            check()
        own = self.refresh_coverage(seen)
        check()
        with lock(self.state / 'espera.lock'):
            del turn['sin_corte']
            # Igual que en `place`: el turno no vence por lo que tardó la pasada.
            turn['vence'] = stamp(max(epoch(turn['vence']), self.now() + LOCK_WAIT))
            atomic_json(path, turn)
        return own

    def fund(self, vm, info, action, duration, request, *, own=True):
        """Reserva el plazo de un arriendo. Renueva el TTL y, si hace falta y `own`, pide otro corte."""
        fresh = [info]
        return self.recut(lambda: self.fund_once(vm, fresh.pop() if fresh else self.sandbox_info(vm),
                                                 action, duration, request), own=own)

    def recut(self, step, retry=Refresh, *, own=True):
        """Repite `step` si el corte le cambia a mitad. Quien llama conserva el candado de su VM.

        Un corte ajeno sólo se espera, hasta REFUND_MAX veces: publicar otro movería el de los demás pedidos.
        Si el corte no sirve, o quien publicaba murió sin asentarlo, hace una sola pasada propia, salvo sin `own`.
        """
        moves = REFUND_MAX
        while True:
            try:
                return step()
            except retry as stale:
                if isinstance(stale, Moved) and moves:
                    moves -= 1
                    with lock(self.state / 'cobertura.lock'):
                        pass
                elif own:
                    own = False
                    self.refresh_coverage()
                else:
                    raise

    def fund_once(self, vm, info, action, duration, request):
        try:
            remaining = epoch(info['archiveAfter']) - self.now()
        except (KeyError, TypeError, ValueError, OverflowError):
            remaining = math.inf
        if remaining <= duration + LOCK_WAIT:
            self.renew_vm(vm, info)
            info = self.sandbox_info(vm)
        return self.authority.reserve(vm, info, action, duration, request), info

    def last_pass(self):
        from cobertura import STATUS
        with suppress(OSError, ValueError):
            status = read_json(self.state / STATUS)
            if isinstance(status, dict):
                return status
        return {}

    def refresh_coverage(self, seen=None):
        # Mismo candado que el generador periódico: a lo sumo una pasada a la vez. Quien espera un corte da la
        # última pasada que vio: si ya hay otra, prueba antes con ella, y así no se mueven el corte entre ellos.
        from cobertura import attempt
        with lock(self.state / 'cobertura.lock'):
            own = seen is None or self.last_pass().get('en') == seen
            if own:
                attempt(self, False)
        return own

    @staticmethod
    def sick_or(registered, turn, error):
        causes = [f"{vm.name}: {mark['causa']}" for vm in registered
                  if vm.apt and not vm.paused and vm.name in turn.get('candidatas', (vm.name,))
                  for mark in (vm.sick(),) if mark is not None]
        return Unavailable('enferma', '; '.join(causes)) if causes else error

    def check_health(self, vm, leases, args, probed_until, extend):
        config = self.probes.get(args.repo)
        if config is None or probed_until.get(vm.id, -math.inf) > self.now():
            return
        repair = not leases
        timeout = config.timeout if repair else min(config.timeout, PROBE_BUSY_MAX)
        extend(timeout)
        verdict = self.probe_vm(vm, config, repair, timeout, args.corrida)
        if verdict.kind == 'indeterminada':
            self.warn_vm(vm, 'sonda', f'Sonda sin conclusión en {vm.name}: {verdict.cause}')
        else:
            remove(vm.path / 'aviso-sonda.json')
        if verdict.kind == 'enferma' and config.mode == 'activa':
            self.mark_sick(vm, verdict, args)
            raise Unavailable('enferma', f'{vm.name}: {verdict.cause}')
        probed_until[vm.id] = self.now() + PROBE_REUSE

    def probe_vm(self, vm, config, repair, timeout, run):
        argv = [*config.probe, '--vm', vm.name, '--id', vm.id, *(['--reparar'] if repair else [])]
        started = time.monotonic()
        try:
            kind, cause = read_verdict(*self.probe_runner(argv, timeout))
        except OSError:
            kind, cause = 'indeterminada', 'lanzamiento'
        verdict = Verdict(kind, cause, max(0, round((time.monotonic() - started) * 1000)))
        detail = {'causa': cause} if cause else {}
        append_event(vm.journal, vm.event('sonda', self.now(), veredicto=kind, **detail, ms=verdict.ms,
                                          modo=config.mode, reparar=repair, corrida=run))
        return verdict

    def mark_sick(self, vm, verdict, args):
        atomic_json(vm.path / 'enferma.json', {
            'version': 1, 'id': vm.id, 'desde': stamp(self.now()), 'causa': verdict.cause,
            'repo': args.repo, 'corrida': args.corrida, 'fase': 'fuera', 'intentos': 0, 'repreparacion': None,
        })
        append_event(vm.journal, vm.event('enferma', self.now(), causa=verdict.cause, fase='fuera'))

    def place(self, vm, args, turn, path, blocked):
        """Única puerta de una concesión: decide y concede sin soltar `espera.lock`. None si el turno cede.

        Lo que `claim` vio en la fila, los arriendos y las reservas ya caducó: entre medias hubo Boat, sonda y cortes.
        Quien toma espera.lock primero nunca espera el candado de una VM.
        """
        with lock(self.state / 'espera.lock'):
            now = self.now()
            # El turno no vence por lo que tardó en financiarse, y conserva su orden en la fila.
            turn['vence'] = stamp(max(epoch(turn['vence']), now + LOCK_WAIT))
            atomic_json(path, turn)
            line = self.accepting(vm, turn, vm.leases(now), self.turns(), blocked)
            if not line or line[0]['turno'] != turn['turno']:
                return None
            grant = self.grant(vm, args, now)
            remove(path)
            return grant

    def grant(self, vm, args, now):
        lease = {'arriendo': uuid4().hex, 'repo': args.repo, 'corrida': args.corrida,
                 'host': self.host, 'pid': os.getpid(), 'clase': args.clase,
                 'prioridad': args.prioridad,
                 'desde': stamp(now), 'latido': stamp(now), 'vence': stamp(now + args.ttl)}
        self.authority.grant(vm, args, lease, args.funding)
        vm.change_lease('concedido', now, lease)
        vm.clear_grant(lease)
        return self.grant_result(vm, lease)

    @staticmethod
    def grant_result(vm, lease):
        return {'arriendo': lease['arriendo'], 'vm': vm.name, 'id': vm.id, 'vence': lease['vence']}

    def lease_command(self, token, ttl=None):
        if not TOKEN.fullmatch(token):
            return 0 if ttl is None else 69
        for vm in self.candidates():
            try:
                confirmed = self.authority.occupancy(vm)
            except Denied:
                if ttl is not None:
                    return 69
                confirmed = {}
            if (token not in confirmed and not (vm.path / 'arriendos' / (token + '.json')).exists()
                    and not (vm.path / 'arriendo-pendiente.json').exists()
                    and not (vm.path / 'concesiones' / (token + '.json')).exists()):
                continue
            with lock(vm.path / 'lock'):
                self.validate(vm)
                vm.finish_lease_change()
                path = vm.lease_path(token)
                leases = {token: read_json(path)} if path.exists() else {}
                vm.include_grant(leases)
                try:
                    leases.update(self.authority.occupancy(vm))
                except Denied:
                    if ttl is not None:
                        return 69
                if token not in leases:
                    continue
                lease = leases[token]
                expiry = epoch(lease['vence'])
                if ttl is not None and expiry > self.now():
                    try:
                        self.power_operation(vm)
                    except BoatError:
                        return 69

                def change():
                    # Cada intento toma `espera.lock` de nuevo: quien espera un corte no detiene la fila.
                    with lock(self.state / 'espera.lock'):
                        now = self.now()
                        if expiry <= now:
                            vm.change_lease('vencido', expiry, lease)
                            vm.clear_grant(lease)
                            return 0 if ttl is None else 69
                        if ttl is None:
                            atomic_json(private_dir(vm.path / 'sueltos') / (token + '.json'), True)
                            with suppress(Denied):
                                self.authority.update(vm, lease, True)
                            vm.change_lease('soltado', now, lease)
                            vm.clear_grant(lease)
                        else:
                            renewed = dict(lease, latido=stamp(now), vence=stamp(now + ttl))
                            if not self.authority.update(vm, renewed, False):
                                return 69
                            atomic_json(path, renewed)
                            vm.clear_grant(renewed)
                        return 0
                try:
                    # Un latido que cae mientras se asienta otro corte no perdió su arriendo.
                    code = self.recut(change, Moved)
                except Denied:
                    return 69
                if code == 0 and ttl is not None and vm.idle is not None:
                    self.try_renew_vm(vm)
                return code
        if ttl is None:
            self.authority.release_unknown(token)
        return 0 if ttl is None else 69

    def power_vm(self, vm, command, *, before_resume=None):
        try:
            self.authority.repair_shadows(vm)
            leases = vm.leases(self.now(), expire=True)
            if command == 'apagar' and leases:
                raise Unavailable('sin_lugar', 'VM con arriendos vivos')
            self.check_identity(vm)
            info = self.sandbox_info(vm)
            state = self.observe(vm, info)
            if command == 'apagar':
                pending = self.power_operation(vm)
                if pending and pending.get('credenciales'):
                    state = info['state']
                self.stop(vm, state, wait=True)
            elif command == 'despertar' and state in READY:
                before_resume(None)
                self.authority.reserve(vm, info, 'lote')
            elif command != 'despertar' or state in STOPPED | STOPPING:
                if leases and state not in READY:
                    raise BoatError('VM con arriendos vivos fuera de servicio')
                self.start(vm, state, info, before_resume=before_resume)
        except (Unavailable, BoatError, Denied) as error:
            self.reject(str(error), vm)
            print_unavailable(error)
            return False
        return True

    def power_command(self, args):
        selected = self.candidates(name=args.nombre)
        if args.command == 'encender':
            if args.nombre and any(vm.paused for vm in selected):
                raise Unavailable('sin_vm', f'{args.nombre} está en pausa; ábrela con reanudar {args.nombre}')
            selected = [vm for vm in selected if not vm.paused]
        if not selected:
            raise Unavailable('sin_vm', 'sin VM con registro válido')

        def confirm(_):
            # Encender las anteriores tarda minutos: pudo pausarse mientras tanto.
            if vm.paused:
                raise WakeSkipped

        failed = False
        for vm in selected:
            with lock(vm.path / 'lock'):
                try:
                    if args.command == 'encender':
                        confirm(None)
                    failed |= not self.power_vm(vm, args.command, before_resume=confirm)
                except WakeSkipped:
                    print(f'{vm.name}\ten pausa\tno se enciende')
                    failed |= args.nombre is not None
        return 75 if failed else 0

    def fleet(self, target):
        """VMs registradas de un proyecto (`hasito` o `dueño/Hasito`), o la VM con ese nombre."""
        key = target.lower()
        selected = [vm for vm in self.candidates()
                    if key in (vm.name.lower(), vm.repo.lower(), vm.repo.lower().rsplit('/', 1)[-1])]
        if not selected:
            raise Unavailable('sin_vm', f'ningún proyecto ni VM registrada se llama {target}')
        if len({vm.repo for vm in selected}) > 1:
            raise InvalidUse(f'{target} nombra varios proyectos; usa dueño/proyecto')
        return selected

    def pause_command(self, args):
        """`menos` cierra una VM y `pausar` todas. Lo que ya corre termina."""
        fleet = self.fleet(args.objetivo)
        # place concede con este mismo candado: tras la marca no entra ninguna prueba.
        with lock(self.state / 'espera.lock'):
            now = self.now()
            running = {vm.name: vm.lease_snapshot(now) for vm in fleet}
            if args.command == 'menos':
                usable = [vm for vm in fleet if vm.open()]
                if not usable:
                    raise Unavailable('sin_vm', f'{args.objetivo} no tiene VM abiertas')
                fleet = [min(reversed(usable), key=lambda vm: vm.used_places(running[vm.name]))]
            for vm in fleet:
                if not vm.paused:
                    atomic_json(vm.path / 'pausa.json', {'desde': stamp(now)})
        for vm in fleet:
            if running[vm.name]:
                print(f'{vm.name}\ten pausa\tse apaga al terminar lo que corre')
                continue
            with lock(vm.path / 'lock'):
                stopped = self.power_vm(vm, 'apagar')
            print(f"{vm.name}\ten pausa\t{'apagada' if stopped else 'el vigía reintentará apagarla'}")

    def resume_command(self, args):
        """`mas` abre una VM en pausa y `reanudar` todas, hasta el tope de VMs abiertas del proyecto."""
        fleet = self.fleet(args.objetivo)
        with lock(self.state / 'espera.lock'):
            paused = [vm for vm in fleet if vm.usable() and vm.paused]
            if not paused:
                raise Unavailable('sin_vm', f'{args.objetivo} no tiene VM aptas y sanas en pausa')
            # Una enferma sin pausa vuelve sola al sanar, así que ocupa el tope.
            used = sum(vm.apt and not vm.paused for vm in self.candidates(repo=fleet[0].repo))
            room = max(0, args.tope - used)
            opened = paused[:min(room, 1) if args.command == 'mas' else room]
            for vm in opened:
                remove(vm.path / 'pausa.json')
        for vm in opened:
            print(f'{vm.name}\tabierta\tse enciende con la primera prueba')
        self.print_balance()
        if not opened or (args.command == 'reanudar' and len(opened) < len(paused)):
            raise Unavailable('puerta', f'tope de {args.tope} VM abiertas por proyecto; '
                                        'para pasarlo pide permiso a Felix y usa --tope')

    def print_balance(self):
        try:
            limits = self.boat.limits()
            left = number(limits['subscriptionRemainingSeconds'], 0)
            daily = number(limits['last24hUsageSeconds'], 0)
        except (BoatError, KeyError, TypeError, ValueError):
            print('saldo\tdesconocido')
            return
        days = f'{left / daily:.1f} días al ritmo de las últimas 24 h' if daily else 'sin gasto en las últimas 24 h'
        print(f'saldo\t{left / 7200:.0f} h de VM large\t{days}')

    def can_wake(self, vm):
        with lock(self.state / 'espera.lock'):
            now = self.now()
            return (vm.covered_by_batch(self.reservations(now))
                    and not vm.lease_snapshot(now)
                    and not any(vm.accepts(turn) for turn in self.turns())
                    and not vm.blocks_wake(vm.read_power_operation()))

    def wake_vm(self, vm):
        def confirm(_):
            if not self.can_wake(vm):
                raise WakeSkipped

        with lock(vm.path / 'lock', wait=False) as acquired:
            try:
                if not acquired or not self.can_wake(vm):
                    return True
                return self.power_vm(vm, 'despertar', before_resume=confirm)
            except WakeSkipped:
                return True
            except (KeyError, ValueError, TypeError, OverflowError):
                error = BoatError('datos de Boat inválidos')
                self.reject(str(error), vm)
                print_unavailable(error)
                return False

    def wake(self, repo):
        key = sha256(repo.encode()).hexdigest()
        with lock(self.state / f'despertar-{key}.lock', wait=False) as acquired:
            if not acquired:
                return 0
            candidates = self.candidates(repo=repo)
            if not candidates:
                return 0
            with ThreadPoolExecutor(max_workers=len(candidates)) as workers:
                results = list(workers.map(self.wake_vm, candidates))
        return 0 if all(results) else 75

    def status(self):
        # Si Boat no contesta los límites, no se le pregunta otra vez por cada VM: el resto del estado es local.
        answers = True
        try:
            gates = self.gates()
        except BoatError:
            answers = False
            gates = {name: {'valor': None, 'minimo': minimum, 'abierta': False}
                     for name, minimum in self.thresholds.items()}
        candidates = {vm.name: vm for vm in self.candidates()}
        rows = []
        for vm in self.vms.values():
            row = {'vm': vm.name, 'repo': vm.repo, 'tipo': vm.tipo,
                   'apta': False, 'estado': 'sin registro válido',
                   'arriendos': [], 'lugares_libres': 0}
            if vm.name in candidates:
                with lock(vm.path / 'lock'):
                    try:
                        self.authority.repair_shadows(vm)
                    except Denied:
                        row['estado'] = 'ocupación sin confirmar'
                        rows.append(row)
                        continue
                    row.update(apta=vm.apt, estado='desconocido', arriendos=vm.leases(self.now()))
                    try:
                        if answers:
                            self.check_identity(vm)
                            row['estado'] = self.observe(vm)
                    except (Unavailable, BoatError):
                        pass
                    mark = vm.sick()
                    if vm.paused:
                        row['pausada'] = True
                    elif mark is not None:
                        row['enferma'] = {key: mark[key] for key in ('causa', 'desde', 'fase')}
                    elif vm.apt and all(lease['clase'] != 'preparar' for lease in row['arriendos']):
                        row['lugares_libres'] = max(0, vm.places - vm.used_places(row['arriendos']))
            rows.append(row)
        with lock(self.state / 'espera.lock'):
            reservations = [self.reservation_data(item) for item in self.reservations(self.now())]
        return {'vms': rows, 'puertas': gates, 'reservas': reservations}

    def cache_auto_stop(self, vm, info):
        path = vm.path / 'auto-stop.json'
        try:
            deadline = epoch(info.get('archiveAfter'))
        except (ValueError, OverflowError):
            remove(path)
            return None
        atomic_json(path, {'id': vm.id, 'archiveAfter': deadline, 'ttlSeconds': info.get('ttlSeconds')})
        return deadline

    def cached_auto_stop(self, vm, seconds):
        try:
            cached = read_json(vm.path / 'auto-stop.json')
            if cached['id'] == vm.id and cached.get('ttlSeconds') == seconds:
                return epoch(cached['archiveAfter'])
        except (FileNotFoundError, KeyError, ValueError, TypeError, OverflowError):
            pass
        return None

    def renew_vm(self, vm, info):
        seconds = vm.auto_stop_ttl
        if seconds is None:
            seconds, minimum = TTL_MAX, RENEW_BEFORE
            if info.get('archiveAfter') is None or epoch(info['archiveAfter']) - self.now() >= minimum:
                return
        else:
            minimum = SUITE_MAX
            if info is None:
                deadline = self.cached_auto_stop(vm, seconds)
                if deadline is None or deadline <= self.now():
                    info = self.sandbox_info(vm)
                    if self.observe(vm, info) not in READY:
                        return
            if info is not None:
                deadline = self.cache_auto_stop(vm, info)
            if deadline is not None:
                remaining = deadline - self.now()
                if (minimum <= remaining <= seconds
                        and (info is None or info.get('ttlSeconds') == seconds)):
                    return
        self.validate(vm)
        ticket = self.authority.expansion(vm, 'renew', seconds)
        now = self.now()
        result = ticket.send(lambda: self.boat.renew_lifetime(vm, seconds))
        if (not isinstance(result, dict)
                or (result.get('id'), result.get('name')) != (vm.id, vm.name)
                or epoch(result.get('archiveAfter')) - now < minimum):
            raise BoatError('Boat no confirmó la renovación')
        if vm.idle is not None:
            deadline = self.cache_auto_stop(vm, result)
            if (result.get('ttlSeconds') != seconds
                    or deadline > self.now() + seconds + AUTO_STOP_CLOCK_TOLERANCE):
                raise BoatError('Boat no confirmó el auto-stop')

    def try_renew_vm(self, vm, info=None):
        try:
            self.renew_vm(vm, info)
        except (Unavailable, BoatError, Denied, KeyError, ValueError, TypeError, OverflowError):
            return False
        return True

    def watch_vm(self, vm, notices, *, floor_open):
        with ExitStack() as locks:
            with lock(self.state / 'espera.lock'):
                queue = self.turns()
                if not locks.enter_context(lock(vm.path / 'lock', wait=False)):
                    return
                self.authority.repair_shadows(vm)
                busy = bool(vm.leases(self.now(), expire=True))
                waiting = any(vm.accepts(turn) for turn in queue)
            self.check_identity(vm)
            info = self.sandbox_info(vm)
            state = self.observe(vm, info)
            pending = self.power_operation(vm)
            if pending and pending.get('credenciales'):
                self.stop_unverified(vm, info['state'], wait=False)
                return
            if pending and pending['accion'] == 'resume' and info['state'] in READY:
                self.check_resumed(vm, info, pending, wait=False)
            if state in STOPPED and info.get('stoppedAt') is not None:
                if self.now() - epoch(info['stoppedAt']) >= STOPPED_NOTICE:
                    notices['disco:' + vm.name] = 'Retención de disco cerca del límite para ' + vm.name
            with lock(self.state / 'espera.lock'):
                covered = floor_open and vm.covered_by_batch(self.reservations(self.now()))
            protect = (vm.idle is None and not vm.paused) or waiting or covered
            if protect and not busy:
                try:
                    if self.authority.reserve(vm, info, 'vigilar') is False:
                        return
                except Refresh:
                    # Corte vencido o anterior a una expansión acotada: la sesión
                    # sigue proyectada hasta su fin. Se mantiene hasta el próximo corte.
                    return
                except Denied as error:
                    notices['ttl:' + vm.name] = str(error)
                    protect = False
            if busy or protect:
                if state in READY and not self.try_renew_vm(vm, info):
                    notices['ttl:' + vm.name] = 'No se pudo renovar el plazo de Boat de ' + vm.name
                return covered and not busy and state in STOPPED | STOPPING and not vm.blocks_wake(pending)
            if info['state'] not in READY:
                return
            if vm.idle is None or vm.paused:
                if state in READY:
                    self.stop(vm, state, wait=False)
                return
            try:
                deadline = epoch(info.get('archiveAfter'))
            except (ValueError, OverflowError):
                deadline = None
            limit = SUITE_MAX + vm.idle + AUTO_STOP_CLOCK_TOLERANCE
            if deadline is None or deadline - self.now() > limit:
                notices['ttl:' + vm.name] = 'Plazo de Boat sin acotar para ' + vm.name
                if state in READY:
                    self.stop(vm, state, wait=False)
                return
            if state not in READY:
                return
            activity = (epoch(item['en']) for item in events(vm.journal)
                        if item['evento'] in ('soltado', 'vencido', 'arranque'))
            last = max(chain((vm.prepared,), activity))
            if self.now() - last >= vm.idle:
                self.stop(vm, state, wait=False)

    def watch_disk(self, vm, notices, previous):
        # Sin el candado de la VM: si está ocupada, el aviso vigente no debe perderse y repetirse.
        # Por lo mismo, una medida que no cuenta deja el aviso como estaba.
        key = 'disco-lleno:' + vm.name
        full = key in previous
        try:
            measure = read_json(vm.path / 'disco.json')
            occupied, measured = number(measure['ocupado_pct'], 0), number(measure['medido'], 0)
            if measured >= max(vm.prepared, self.now() - DISK_FRESH):
                full = occupied >= DISK_CLEAR if full else occupied > DISK_NOTICE
        except (OSError, KeyError, TypeError, ValueError):
            pass
        if full:
            notices[key] = f'Disco de {vm.name} por encima de {DISK_NOTICE} % en espacio o en inodos'

    def watch(self):
        candidates = self.candidates()
        with lock(self.state / 'vigilar.lock', wait=False) as acquired:
            if not acquired:
                return
            with lock(self.state / 'espera.lock'):
                self.reservations(self.now())
            notices = {}
            floor_open = False
            try:
                gates = self.gates()
                floor_open = True
                for gate in ('horas_plan', 'monedero_usd'):
                    if not gates[gate]['abierta']:
                        floor_open = False
                        notices[gate] = 'Piso del pool sin acreditar: ' + gate
            except BoatError:
                notices['limites'] = 'No se pudo comprobar el piso del pool'
            wake_repos = set()
            previous = self.previous_notices()
            for vm in candidates:
                self.watch_disk(vm, notices, previous)
                try:
                    if self.watch_vm(vm, notices, floor_open=floor_open):
                        wake_repos.add(vm.repo)
                except (Unavailable, BoatError, Denied, ValueError, TypeError, OverflowError) as error:
                    detail = str(error) if isinstance(error, (Unavailable, BoatError)) else 'datos de Boat inválidos'
                    with lock(self.state / 'eventos.lock'):
                        append_event(self.state / 'eventos.jsonl',
                                     vm.event('rechazo', self.now(), motivo=detail))
            for repo in sorted(wake_repos):
                self.wake_launcher(repo, self.state)
            try:
                raw = self.boat.key_expiration()
                if raw is not None and epoch(raw) - self.now() <= 3 * 86400:
                    notices['llave'] = 'La llave de Boat vence (UTC): ' + stamp(epoch(raw))
            except (BoatError, ValueError, TypeError, OverflowError):
                notices['llave'] = 'No se pudo comprobar el vencimiento de la llave de Boat'
            self.warn(notices)

    def warn_vm(self, vm, key, message):
        marker = vm.path / ('aviso-' + key + '.json')
        if not marker.exists():
            self.deliver_notice(message)
            atomic_json(marker, {'en': stamp(self.now())})

    def deliver_notice(self, message):
        with lock(self.state / 'avisos.lock'):
            append_line(self.state / 'avisos.log', stamp(self.now()) + ' ' + message)
        self.notify(message)

    def previous_notices(self):
        try:
            return read_json(self.state / 'avisos.json')
        except FileNotFoundError:
            return {}

    def warn(self, notices):
        previous = self.previous_notices()
        for key, message in notices.items():
            if previous.get(key) != message:
                self.deliver_notice(message)
        if notices != previous:
            atomic_json(self.state / 'avisos.json', notices)

    def monthly_org_cost(self, month, inventory, deleted):
        start = datetime.combine(month, datetime.min.time(), tzinfo=timezone.utc).timestamp()
        seconds = dollars = 0
        try:
            for cost in chain((deleted,), (sandbox.get('cost') for sandbox in inventory)):
                if epoch(cost['since']) != start:
                    raise ValueError('mes distinto')
                seconds += integer(cost['seconds'], 0)
                dollars += number(cost['dollars'], 0)
        except (KeyError, TypeError, ValueError, OverflowError):
            raise BoatError('Boat no confirmó el consumo del mes UTC en curso') from None
        return f'{seconds / 3600:.6f}', f'{dollars:.6f}'

    def report_periods(self, directory, journal, day_start, now):
        path = directory / 'eventos.jsonl'
        name = directory.name
        prepared = {}
        creations = {}
        registered = set()
        latest_event = {}
        for item in journal:
            identifier = item.get('id')
            moment = epoch(item['en'])
            if item['evento'] != 'creacion':
                latest_event[identifier] = max(moment, latest_event.get(identifier, -math.inf))
            if item['evento'] == 'registro':
                prepared[identifier] = min(moment, prepared.get(identifier, math.inf))
                registered.add(identifier)
            if item['evento'] in ('registro', 'creacion') and 'creada_en' in item:
                creations[identifier] = epoch(item['creada_en'])

        current = None
        current_type = None
        retired = {}
        invalid_retirements = set()
        for record_path in chain((directory / 'registro.json',), directory.glob('registro.retirado-*.json')):
            try:
                record = read_json(record_path)
                if record['nombre'] != name:
                    raise ValueError('registro no coincide con el directorio')
                identifier = record['id']
                check_id(identifier)
                moment = epoch(record['preparada_en'])
            except FileNotFoundError:
                continue
            prepared[identifier] = min(moment, prepared.get(identifier, math.inf))
            if record_path.name == 'registro.json':
                current = identifier
                current_type = record.get('tipo')
            else:
                try:
                    closure = int(record_path.stem.removeprefix('registro.retirado-')) / 1e9
                except (ValueError, OverflowError):
                    invalid_retirements.add(identifier)
                    continue
                if closure < max(moment, creations.get(identifier, moment)) + INCIERTO:
                    invalid_retirements.add(identifier)
                    continue
                retired.setdefault(identifier, []).append(closure)

        periods = []
        for identifier, moment in prepared.items():
            closure = max(retired.get(identifier, ()), default=None)
            invalid = identifier in invalid_retirements or (closure is not None and closure > now)
            period = UsagePeriod(identifier, moment, created=creations.get(identifier),
                                 retirement_invalid=invalid)
            if identifier != current and not period.retirement_invalid:
                period.retired = closure
                if closure is None:
                    last_event = max(moment, latest_event.get(identifier, -math.inf))
                    if len(prepared) == 1:
                        last_event = max(last_event, latest_event.get(None, -math.inf))
                    period.last_event_without_retirement = last_event
            periods.append(period)
            if period.created is not None:
                continue
            if (day_start is not None and period.retired is not None
                    and period.retired <= day_start - INCIERTO):
                continue
            try:
                created_at, period.created = self.fetch_creation(name, identifier, moment, now=now)
            except (Unavailable, BoatError) as error:
                period.creation_error = str(error)
            except (TypeError, ValueError):
                period.creation_error = 'ID inválido'
            new_registration = identifier == current and identifier not in registered
            if new_registration or period.created is not None:
                kind = 'registro' if new_registration else 'creacion'
                event = {'evento': kind, 'en': stamp(moment), 'vm': name, 'id': identifier}
                if new_registration:
                    event['tipo'] = current_type
                if period.created is not None:
                    event['creada_en'] = created_at
                append_event(path, event)
        return periods

    def daily_pool_cost(self, registrations, unregistered, start, end, now):
        until = min(end, math.floor(now * 1000) / 1000)
        since_stamp, until_stamp = stamp(start), stamp(until)
        hours = Counter()
        dollars = 0
        queried = set()
        errors = [reason for created, reason in unregistered
                  if (created is None and start <= now)
                  or (created is not None and creation_start(created) < end
                      and (start <= now or creation_midnight(created) == start))]
        for name, first_event, periods in registrations:
            # Con el reloj de Boat adelantado, el registro propio cae antes de createdAt.
            first_registration = min((p.prepared if p.created is None else min(p.created, p.prepared)
                                      for p in periods), default=math.inf)
            if start < until and first_event < min(first_registration, until) and start < first_registration:
                errors.append(f'{name}: diario histórico sin ID de Boat')
            for period in periods:
                created = period.created
                uncertain_creation = (created is not None and created <= now
                                      and creation_midnight(created) in (start, end))
                if uncertain_creation:
                    errors.append(f'{name}: creación cerca de medianoche UTC')
                if period.retirement_invalid and start <= now and (created is None or created < end):
                    errors.append(f'{name}: cierre de retiro inválido')
                    continue
                if uncertain_creation or start >= until:
                    continue
                if period.retired is not None and period.retired <= start - INCIERTO:
                    continue
                if created is not None and (created >= end or created > now):
                    continue
                if (period.last_event_without_retirement is not None
                        and period.last_event_without_retirement < start):
                    errors.append(f'{name}: falta registro de retiro después del último evento')
                    continue
                if created is None:
                    errors.append(f'{name}: creación sin acreditar: {period.creation_error}')
                    continue
                identifier = period.identifier
                try:
                    self.check_query_id(name, identifier, now=now)
                    if identifier in queried:
                        continue
                    queried.add(identifier)
                    usage = self.boat.usage(identifier, since_stamp, until_stamp)
                    tipo = usage['sandboxType']
                    if (usage.get('ok') is not True or usage.get('type') != 'sandbox.usage'
                            or usage['sandboxId'] != identifier or tipo not in POOL_TYPES
                            or epoch(usage['since']) != start or epoch(usage['until']) != until
                            or type(usage['running']) is not bool):
                        raise ValueError('respuesta inválida')
                    integer(usage['secondsPerDollar'], 1)
                    multiplier = number(usage['billingMultiplier'])
                    if multiplier <= 0:
                        raise ValueError('multiplicador inválido')
                    hours[tipo] += integer(usage['seconds'], 0) / multiplier / 3600
                    dollars += number(usage['dollars'], 0)
                    number(hours[tipo])
                    number(dollars)
                except (Unavailable, BoatError) as error:
                    errors.append(f'{name}: {error}')
                except (KeyError, TypeError, ValueError, OverflowError):
                    errors.append(f'{name}: respuesta de uso inválida o ID inválido')
        if errors:
            raise BoatError(', '.join(errors))
        return (*(f'{hours[tipo]:.6f}' for tipo in POOL_TYPES), f'{dollars:.6f}')

    def report(self, day):
        now = self.now()
        today = datetime.fromtimestamp(now, timezone.utc).date()
        month = today.replace(day=1)
        known_ids = {name: set() for name in self.vms}
        include_month = day is None or day.replace(day=1) == month
        inventory, deleted = (), None
        inventory_error = None
        # Un retiro durante la consulta puede aparecer sólo en el estado local.
        if include_month or known_ids:
            try:
                inventory, deleted = self.boat.org_inventory()
            except BoatError as error:
                inventory_error = f'inventario de Boat sin acreditar: {error}'
            else:
                if deleted is None:
                    inventory_error = 'inventario de Boat sin acreditar: falta deletedCost'

        history = []
        registrations = []
        day_start = epoch(day.isoformat() + 'T00:00:00Z') if day else None
        for directory in (self.state / 'vms').glob('*'):
            if not directory.is_dir():
                continue
            vm = self.vms.get(directory.name)
            with lock(directory / 'lock'):
                if vm is not None:
                    vm.finish_lease_change()
                journal = events(directory / 'eventos.jsonl')
                periods = self.report_periods(directory, journal, day_start, now)
                if vm is not None:
                    known_ids[vm.name].update(period.identifier for period in periods)
                    known_ids[vm.name].update(item['id'] for item in journal if item.get('id') is not None)
                first_event = min((epoch(item['en']) for item in journal), default=math.inf)
                registrations.append((directory.name, first_event, periods))
                history.extend((item, directory.name, periods) for item in journal)
        monthly_cost = ('NA', 'NA')
        monthly_error = None
        unregistered = []
        for sandbox in inventory:
            name = sandbox.get('name')
            identifier = sandbox['id']
            if (not isinstance(name, str) or name not in known_ids
                    or now < self.prohibited.get(identifier, -math.inf) or identifier in known_ids[name]):
                continue
            reason = f'{name}: VM de Boat sin registro ({identifier})'
            try:
                created = epoch(label(sandbox.get('createdAt')))
                if created > now:
                    raise ValueError('fecha futura')
            except (ValueError, OverflowError):
                created = None
                reason += ', creación sin acreditar'
            unregistered.append((created, reason))
        if include_month and inventory_error is None:
            try:
                monthly_cost = self.monthly_org_cost(month, inventory, deleted)
            except BoatError as error:
                monthly_error = str(error)

        first_time = min(chain(
            (first_event for _, first_event, _ in registrations),
            (creation_start(period.created) if period.created is not None else period.prepared
             for _, _, periods in registrations for period in periods),
            (creation_start(created) for created, _ in unregistered if created is not None),
            (now,),
        ))
        first = datetime.fromtimestamp(first_time, timezone.utc).date()
        days = [day] if day else [first + timedelta(days=i) for i in range((today - first).days + 1)]
        writer = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
        for day in days:
            start = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc).timestamp()
            end = start + 86400
            try:
                pool_cost = self.daily_pool_cost(registrations, unregistered, start, end, now)
            except BoatError as error:
                pool_cost = ('NA',) * 4
                print(f'boat-pool: reporte {day}: {error}', file=sys.stderr)
            if inventory_error is not None:
                pool_cost = ('NA',) * 4
                print(f'boat-pool: reporte {day}: {inventory_error}', file=sys.stderr)
            daily = []
            unlocated = set()
            for item, name, periods in history:
                moment = epoch(item['en'])
                if not start <= moment < end:
                    continue
                if moment <= now:
                    daily.append(item)
                if item.get('id') is not None or item['evento'] not in (
                        'arranque', 'encendida', 'apagada', 'concedido', 'soltado', 'vencido'):
                    continue
                if not any(p.created is not None and p.created <= moment <= now
                           and not p.retirement_invalid
                           and (p.retired is None or moment <= p.retired)
                           and (p.last_event_without_retirement is None
                                or moment <= p.last_event_without_retirement)
                           for p in periods):
                    unlocated.add(name)
            if unlocated:
                pool_cost = ('NA',) * 4
                for name in sorted(unlocated):
                    print(f'boat-pool: reporte {day}: {name}: actividad sin ID fuera de todo periodo',
                          file=sys.stderr)
            starts = sum(item['evento'] == 'arranque' for item in daily)
            runs = {(item['repo'], item['corrida']) for item in daily if item['evento'] == 'concedido'}
            org_cost, error = monthly_cost, monthly_error
            if day.replace(day=1) != month:
                org_cost, error = ('NA', 'NA'), 'Boat sólo informa el mes UTC en curso'
            if error is not None:
                print(f'boat-pool: reporte {day}: {error}', file=sys.stderr)
            writer.writerow([day.isoformat(), *pool_cost, starts, len(runs), *org_cost])


class Usage(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(64, f'{self.prog}: uso inválido: {message}\n')


def seconds(value, *, minimum, maximum):
    try:
        result = number(float(value), minimum)
        if result <= maximum:
            return result
    except (ValueError, OverflowError):
        pass
    raise argparse.ArgumentTypeError(f'usa entre {minimum} y {maximum} segundos')


def ttl(value):
    return seconds(value, minimum=300, maximum=3600)


def deadline(value):
    try:
        return number(float(value))
    except ValueError:
        raise argparse.ArgumentTypeError('usa un instante Unix en segundos') from None


def wait_seconds(value):
    return seconds(value, minimum=0, maximum=7200)


def iso_day(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except ValueError:
        pass
    raise argparse.ArgumentTypeError('usa AAAA-MM-DD')


def parser():
    cli = Usage(prog='boat-pool')
    commands = cli.add_subparsers(dest='command', required=True)
    cmd = commands.add_parser('pedir')
    for field in ('repo', 'corrida', 'clase'):
        cmd.add_argument('--' + field, required=True)
    cmd.add_argument('--prioridad', choices=PRIORITY)
    cmd.add_argument('--vm')
    cmd.add_argument('--candidatas')
    cmd.add_argument('--esperar', type=wait_seconds, default=0)
    cmd.add_argument('--ttl', type=ttl, default=900)
    cmd = commands.add_parser('latido')
    cmd.add_argument('arriendo')
    cmd.add_argument('--ttl', type=ttl, default=900)
    commands.add_parser('soltar').add_argument('arriendo')
    for name in ('reservar', 'liberar-reserva'):
        cmd = commands.add_parser(name)
        cmd.add_argument('--repo', required=True)
        cmd.add_argument('--lote', required=True)
        if name == 'reservar':
            cmd.add_argument('--clases', required=True)
            expiration = cmd.add_mutually_exclusive_group(required=True)
            expiration.add_argument('--ttl', type=ttl)
            expiration.add_argument('--vence', type=deadline, metavar='EPOCH')
    commands.add_parser('estado').add_argument('--json', action='store_true')
    for name in ('encender', 'apagar'):
        cmd = commands.add_parser(name)
        target = cmd.add_mutually_exclusive_group(required=True)
        target.add_argument('nombre', nargs='?')
        target.add_argument('--todas', action='store_true')
    for name, text in (('mas', 'abrir una VM en pausa del proyecto'),
                       ('menos', 'poner en pausa la VM menos ocupada del proyecto'),
                       ('pausar', 'poner en pausa todas las VMs del proyecto'),
                       ('reanudar', 'abrir todas las VMs en pausa del proyecto')):
        cmd = commands.add_parser(name, help=text)
        cmd.add_argument('objetivo', metavar='PROYECTO|VM', type=label)
        if name in ('mas', 'reanudar'):
            cmd.add_argument('--tope', type=int, default=TOPE_ABIERTAS,
                             help=f'VMs abiertas por proyecto (por omisión {TOPE_ABIERTAS}); subirlo pide permiso de Felix')
    commands.add_parser('despertar').add_argument('--repo', required=True)
    commands.add_parser('vigilar')
    commands.add_parser('conciliar').add_argument('--inicio', action='store_true')
    mode = commands.add_parser('cobertura').add_mutually_exclusive_group()
    mode.add_argument('--inicio', action='store_true')
    mode.add_argument('--seco', action='store_true',
                      help='validar el corte sin escribir nada: imprime cada motivo que bloquearía la publicación')
    commands.add_parser('reporte').add_argument('--dia', type=iso_day)
    cmd = commands.add_parser('presupuesto', help='consultar el gasto mensual de la organización sin modificar el pool')
    cmd.add_argument('--datos', type=Path, help='JSON privado de cargos y atribución mensual en UTC')
    cmd.add_argument('--json', action='store_true', help='emitir JSON con null para datos desconocidos')
    return cli


def main(argv=None, **pool_options):
    args = parser().parse_args(argv)
    try:
        if args.command == 'pedir':
            for value in (args.repo, args.corrida, args.clase):
                label(value)
            preparing = args.clase == 'preparar'
            if preparing != (args.vm is not None) or (args.prioridad == 'preparar' and not preparing):
                raise InvalidUse('--vm y la prioridad preparar corresponden a la clase preparar')
            if args.candidatas is not None:
                if preparing:
                    raise InvalidUse('--candidatas no se admite con la clase preparar')
                args.candidatas = [label(name) for name in args.candidatas.split(',')]
            args.prioridad = 'preparar' if preparing else (args.prioridad or 'otra')
        elif args.command in ('reservar', 'liberar-reserva'):
            label(args.repo)
            label(args.lote)
            if args.command == 'reservar':
                args.clases = [label(kind) for kind in args.clases.split(',')]
                if 'preparar' in args.clases or len(set(args.clases)) != len(args.clases):
                    raise InvalidUse('--clases no admite preparar ni clases repetidas')
        elif args.command == 'despertar':
            label(args.repo)
        config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'boat-pool' / 'pool.json'
        state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'boat-pool'
        try:
            declaration = read_json(config)
        except FileNotFoundError:
            if args.command == 'pedir':
                raise Unavailable('apagado', 'falta pool.json') from None
            raise
        if args.command == 'presupuesto':
            from budget import report
            return report(args, label(declaration['org']), label(declaration['llavero']),
                          pool_options.get('boat_factory'), pool_options.get('now', time.time))
        dry = args.command == 'cobertura' and args.seco
        pool = Pool(declaration, state, readonly=dry, **pool_options)
    except InvalidUse as error:
        print(str(error), file=sys.stderr)
        return 64
    except Unavailable as error:
        print_unavailable(error)
        return 75
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        print('configuración o argumentos del pool inválidos', file=sys.stderr)
        return 64
    try:
        if dry:
            from cobertura import dry_run
            return dry_run(pool)
        if args.command == 'cobertura':
            from cobertura import run
            return run(pool, args.inicio)
        if args.command == 'conciliar':
            # El generador de cobertura toma el mismo candado durante todo su ciclo.
            with lock(pool.state / 'cobertura.lock', wait=False) as held:
                if not held:
                    raise Unavailable('puerta', 'generador de cobertura en curso. Reintentar al terminar')
                print(json.dumps(pool.authority.publish(args.inicio)))
        elif args.command == 'pedir':
            print(json.dumps(pool.ask(args), ensure_ascii=False))
        elif args.command == 'latido':
            return pool.lease_command(args.arriendo, args.ttl)
        elif args.command == 'soltar':
            return pool.lease_command(args.arriendo)
        elif args.command == 'reservar':
            pool.reservation_command(args.repo, args.lote, args.clases, args.ttl, until=args.vence)
        elif args.command == 'liberar-reserva':
            pool.reservation_command(args.repo, args.lote)
        elif args.command in ('encender', 'apagar'):
            return pool.power_command(args)
        elif args.command in ('menos', 'pausar'):
            pool.pause_command(args)
        elif args.command in ('mas', 'reanudar'):
            pool.resume_command(args)
        elif args.command == 'despertar':
            return pool.wake(args.repo)
        elif args.command == 'estado':
            status = pool.status()
            if args.json:
                print(json.dumps(status, ensure_ascii=False))
            else:
                for vm in status['vms']:
                    print(f"{vm['vm']}\t{vm['estado']}\t{vm['lugares_libres']}")
                    if 'pausada' in vm:
                        print('\ten pausa')
                    if 'enferma' in vm:
                        sick = vm['enferma']
                        print(f"\tenferma\t{sick['causa']}\t{sick['fase']}\t{sick['desde']}")
                    for lease in vm['arriendos']:
                        fields = ('arriendo', 'corrida', 'clase', 'vence')
                        print('\t' + '\t'.join(str(lease.get(field, '')) for field in fields))
                for name, gate in status['puertas'].items():
                    print(f"{name}\t{'abierta' if gate['abierta'] else 'cerrada'}")
                for item in status['reservas']:
                    classes = ','.join(item['clases'])
                    print(f"reserva\t{item['repo']}\t{item['lote']}\t{classes}\t{item['vence']}")
        elif args.command == 'vigilar':
            pool.watch()
        else:
            pool.report(args.dia)
    except InvalidUse as error:
        print(str(error), file=sys.stderr)
        return 64
    except (Unavailable, BoatError, Denied) as error:
        print_unavailable(error)
        pool.reject(str(error))
        return 75
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        print_unavailable(Unavailable('apagado', 'estado del pool inválido o no disponible'))
        return 75
    return 0
