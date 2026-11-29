"""CC3-X: P0, P1, H1 and P2 composed against stock Pueue 4.0.4, Darwin only.

Run on the Mini by remote-run, from a composite folder that holds `git
archive` trees of exact commits:

    /usr/bin/python3 -I -B pao/tests/private_client.py --run-private \
        --hasito hasito --arboles arboles.json

Every case boots its own pueued with its own --config, socket, secret and
state under ./o/<case>. The user's queue, daemon and launchd are never read
or touched. Every Pueue CLI of the run carries the case's --config: the
battery passes it, and the composed code reaches the real binary only through
the case's `pueue` wrapper, which adds it and logs the call. Each case kills
its daemon and workers, also on failure or on SIGTERM (exit 143).

A mutant counts as killed only by an AssertionError of its case; an R3
contradiction is one. A mutant with a DEATH_POINT is killed only by that
assertion; another one is `off-point` and runs again. A wait that the story
bounds as evidence (`until(..., assertion=True)`, `settle`, the runner's
exit) fails as an AssertionError that carries the journal. A story that never
reached its instant (NotReached) runs again in a fresh sandbox, three attempts
in all, each under its own label (`.r1`, `.r2`). A story runs only on an add
that H1 coordinated (unbound()): one that load left ordinary is NotReached,
any other is an assertion. Any other timeout or exception is infrastructure:
the mutant stays alive and the run fails.

Only the whole battery at its default sizes prints `RESULT passed` (exit 0).
--only, --no-mutants, reduced sizes or --hold-kill-sample make a green run
`RESULT diagnostic` (exit 4).
"""
import argparse
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import statistics
import struct
import subprocess
import sys
import time
import traceback
import types

PACKAGE = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()
PUEUE, PUEUED, PYTHON = '/opt/homebrew/bin/pueue', '/opt/homebrew/bin/pueued', '/usr/bin/python3'
RELEASE = '4.0.4'
REF = '20000101-000000-aabbcc'
PATH = '/usr/bin:/bin:/opt/homebrew/bin'
# H1's default is 5 s. A loaded Mini can spend that in two CLI reads, and a
# timeout here only turns every phase into the lost-response story (R1).
# stop-busy runs with H1's real 5 s (ENV_BY_CASE).
CLIENT_RPC_SECONDS = '10'
LIBRARY = ('control.py', 'mini.py', 'client_actions.py', 'client_contract.py', 'client_rpc.py',
           'client_remote_run.py', 'editor_prioridad.py')
FILTERED = ("CLIENT_EXCLUSION = 'coordinated'\n", "CLIENT_EXCLUSION = 'filtered'\n")
# stop-busy: the holder that takes control.lock once the stop's `rack` read has
# released it, and keeps it until the battery opens `lock-release`.
LOCKER = r'''import fcntl, pathlib, sys, time
lock = open(sys.argv[1], 'rb')
fcntl.flock(lock, fcntl.LOCK_EX)
hook = pathlib.Path(sys.argv[2])
(hook / 'lock-held.tmp').write_text(repr(time.time()))
(hook / 'lock-held.tmp').rename(hook / 'lock-held')
end = time.monotonic() + 120
while not (hook / 'lock-release').exists() and time.monotonic() < end:
    time.sleep(.02)
'''
# In the private copy only, and only for a process whose environment names the
# hook: the `rack` read answers after its lock is free, and before H1 sees that
# answer, the holder owns control.lock. The mark makes it fire once.
# Case `unbound` only: the `rack` read outlives H1's client deadline
# (CC3X_RACK_SLEEP seconds), or exits 1 without an answer (CC3X_RACK_FAIL).
RACK_ANCHOR = ("        print(json.dumps(response, allow_nan=False))\n        return\n"
               "    with locked(directory, create=args.command != 'preparar'):\n")
RACK_HOOK = '''        if os.environ.get('CC3X_RACK_SLEEP'):
            time.sleep(float(os.environ['CC3X_RACK_SLEEP']))
        if os.environ.get('CC3X_RACK_FAIL'):
            sys.exit(1)
        if os.environ.get('CC3X_LOCK_AFTER_RACK'):
            _hook = Path(os.environ['CC3X_LOCK_AFTER_RACK'])
            try:
                (_hook / 'lock-after-rack').rename(_hook / 'lock-after-rack.used')
            except FileNotFoundError:
                pass
            else:
                subprocess.Popen([sys.executable, '-I', '-c', %r, str(directory / 'control.lock'), str(_hook)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _end = time.monotonic() + 30
                while not (_hook / 'lock-held').exists() and time.monotonic() < _end:
                    time.sleep(.01)
''' % LOCKER
# Private copy of client_remote_run.py, only for a process whose environment
# names CC3X_OBSERVE: each scoped capabilities records what CC1 read from Pueue
# for the run (`raw`) next to what PAO projected for H1 (`projected`).
OBSERVE_ANCHOR = ("            current = self.project(request, originals, group, daemon, reservation, posterior)\n"
                  "            return dict(group=group, identity=current)\n")
OBSERVE_HOOK = '''            current = self.project(request, originals, group, daemon, reservation, posterior)
            if os.environ.get('CC3X_OBSERVE') and request['op'] == 'capabilities':
                import json as _json, time as _time
                _task = daemon['tasks'].get(str(originals.identity['task_id']))
                _seen = dict(at=_time.time(), ref=request['ref'], task_id=originals.identity['task_id'],
                             attempt=current['attempt'], projected=current['state'],
                             raw=next(iter(_task['status'])) if _task is not None else 'Absent')
                _path = Path(os.environ['CC3X_OBSERVE']) / ('obs-%d.json' % _time.time_ns())
                _path.with_suffix('.tmp').write_text(_json.dumps(_seen))
                _path.with_suffix('.tmp').rename(_path)
            return dict(group=group, identity=current)
'''
# Private copy of client_actions.py. CC3X_CAP_TRACE: every capabilities this
# process receives leaves `cap-<ns>-<scope>.recv`, and `.sent` with the reason
# once CC1 answers (a CC1 killed by H1's deadline never writes it).
# CC3X_DONE_BEFORE_VERIFY: the stop's started cancel-no-payload and its scoped
# capabilities answer only once no task of the case's daemon is Running, so H1
# reads the proof in the same cancel() and verifies it against Pueue's Done.
# The wait runs outside control.lock and ends SYNC_SECONDS after the request
# reached handle(), so CC1's answer keeps most of H1's real 5 s; past that
# bound it answers anyway and leaves `sync-expired-<ns>` in CC3X_OBSERVE. The
# case's daemon holds only this run.
SYNC_SECONDS = 2.5
HANDLE_ANCHOR = "    def handle(self, request):\n        c.validate_request(request)\n"
HANDLE_HOOK = '''    def handle(self, request):
        began = time.monotonic()
        trace = os.environ.get('CC3X_CAP_TRACE') if request.get('op') == 'capabilities' else None
        sync = os.environ.get('CC3X_DONE_BEFORE_VERIFY')
        if trace:
            mark = Path(trace) / ('cap-%d-%s' % (time.time_ns(), 'scoped' if 'launcher' in request else 'global'))
            mark.with_suffix('.recv').write_text(repr(time.time()))
        if sync and request.get('op') == 'capabilities' and 'launcher' in request:
            self._cc3x_until_done(began)
        response = self._cc3x_handle(request)
        if sync and request.get('op') == 'cancel-no-payload' and response.get('status') == 'started':
            self._cc3x_until_done(began)
        if trace:
            mark.with_suffix('.sent').write_text(json.dumps(dict(at=time.time(), reason=response.get('reason'),
                                                                 seen=_CC3X_SEEN)))
        return response

    def _cc3x_until_done(self, began):
        pueue, end = self.engine.pueue, began + SYNC_BOUND
        saved, pueue.deadline = pueue.deadline, None
        try:
            while any(next(iter(task['status'])) == 'Running' for task in pueue.status()['tasks'].values()):
                if time.monotonic() >= end:
                    Path(os.environ['CC3X_OBSERVE'], 'sync-expired-%d' % time.time_ns()).touch()
                    break
                time.sleep(.05)
        finally:
            pueue.deadline = saved

    def _cc3x_handle(self, request):
        c.validate_request(request)
'''.replace('SYNC_BOUND', repr(SYNC_SECONDS))
# Appended to the same copy: what a capabilities met before its answer. CC1
# answers `unsupported` when it never gets control.lock within its wait, and
# also when the observation fails; `seen` tells them apart, with the exception
# that the adapter turned into its reason (for a bounded Pueue read past its
# READ_SECONDS, a TimeoutError).
SEEN_HOOK = '''
_CC3X_SEEN = []
_cc3x_lock_within = lock_within
def lock_within(stream, seconds):
    got = _cc3x_lock_within(stream, seconds)
    _CC3X_SEEN.append(['lock', got])
    return got
_cc3x_observe = ClientActions.observe
def _cc3x_traced_observe(self, r, *args, **kwargs):
    try:
        return _cc3x_observe(self, r, *args, **kwargs)
    except Exception as error:
        _CC3X_SEEN.append(['observe', type(error).__name__, getattr(error, 'reason', None),
                           error.__context__ and type(error.__context__).__name__])
        raise
ClientActions.observe = _cc3x_traced_observe
'''
# Every way the private PAO copy names a Pueue CLI, with its count. Each one is
# redirected to the case's wrapper; a copy that still names a CLI fails setup.
REAL_CLI = re.compile(r"""(['"])(?:/opt/homebrew/bin/pueue|[^'"]*\.local/bin/pueue)\1""")
REDIRECT = {'control.py': (4, ('        self.binary = str(binary or Path.home() / ".local/bin/pueue")\n',
                                "    pueue = pueue or home / '.local/bin/pueue'\n")),
            'mini.py': (1, ())}
WRAPPER = '''#!/bin/sh
printf '%%s\\t%%s\\t%%s\\n' "$PPID" "$PWD" "$*" >> %s
exec %s --config %s "$@"
'''
# H1 messages for the two answers the contract gives under load: CC1 could not
# be reached, or an RPC of the client may still be in flight (Hasito pueue.py
# client_exchange and client_reason). The busy lock is the H1 face of
# deferred/lock_busy. Each message carries the cause H1 chained to it: the
# unconfirmed answer also wraps OSError and c.Invalid (a malformed answer),
# and only its client deadline is load. Any other ControlUnconfirmed is evidence.
UNCONFIRMED = {'Controlador coordinado no disponible; se conserva la corrida': None,
               'Respuesta no confirmada del controlador coordinado': 'TimeoutExpired',
               # Hasito client_host: only its rack read can chain TimeoutExpired.
               'No se pudo negociar el controlador coordinado': 'TimeoutExpired',
               'Controlador coordinado: una RPC del cliente puede seguir en curso': None,
               'Controlador coordinado: controlador ocupado': None}
STAMP = '2000-01-01T00:00:00.000000Z'

# name: (case, file, production text, mutated text, ...). Each production text
# is unique in its file; a mutant may change more than one place of one file.
MUTANTS = {
    'm1': ('lost', 'client_contract.py', '        return False, None, "rpc_unresolved"\n',
           '        return True, False, "rpc_unresolved"\n'),
    # R1 with D alive: a dead emitter without seal settles and clears `uncertain`.
    'm1b': ('lost', 'client_contract.py', '        return False, None, "rpc_unresolved"\n',
            '        if not emitter_alive:\n            return True, None, "evidence_missing"\n'
            '        return False, None, "rpc_unresolved"\n'),
    'm2a': ('crash-closed', 'client_contract.py',
            '        return True, None, "evidence_missing" if life_alive else "startup"\n',
            '        return True, False, "startup"\n'),
    'm2b': ('crash-silent', 'client_contract.py', '            return True, None, "startup"  # S4\n',
            '            return True, False, "startup"  # S4\n'),
    'm3': ('restart', 'client_actions.py',
           "            if (self.daemon_stamp(item['state'], None) != item['daemon_stamp']\n",
           "            if False and (self.daemon_stamp(item['state'], None) != item['daemon_stamp']\n"),
    # R3: only the start, without seal, settles as not applied (deferred) and
    # stops being retained; hold and acceptance still pass.
    'm4': ('late-start', 'client_contract.py', '        return False, None, "rpc_unresolved"\n',
           '        return (True, False, "rpc_unresolved") if record["request"]["op"] == "cancel-no-payload" '
           'else (False, None, "rpc_unresolved")\n'),
    # R6: once the id is in the queue again, a dead emitter without seal reads Q.
    # The adapter projects the new creation (same id, new created_at) as Absent
    # of X for Q, and the remove is credited on it while D lives. With X truly
    # absent, before the add, CC1 still answers unknown/held.
    'm5': ('reuse', 'client_actions.py',
           "            if (posterior is not None and seal is not None and seal['outcome'] == 'replied'\n",
           "            if (posterior is not None and seal is None and claim is not None and not emitter_alive\n"
           "                    and r['op'] in ('retire-held', 'retire-interrupted')\n"
           "                    and str(r['expected']['task_id']) in self.engine.pueue.status()['tasks'] or\n"
           "                    posterior is not None and seal is not None and seal['outcome'] == 'replied'\n",
           "                    post = posterior(seal['receipt'])\n", "                    post = posterior(seal and seal['receipt'])\n",
           "        after = None\n",
           "        after = None\n        if (seal is None and post is not None and r['op'] in ('retire-held', 'retire-interrupted')\n"
           "                and post['identity']['state'] == 'Absent'):\n            verdict = (True, True, None)\n"),
    'm6': ('greeting', 'client_contract.py', '                frame[8:] == PUEUE_PROTOCOL.encode("ascii"), "rpc_greeting")\n',
           '                True, "rpc_greeting")\n'),
    'm7': ('coordinated', 'client_actions.py',
           "        self.exclusion = profile if profile in c.EXCLUSION_PROFILES else 'coordinated'\n",
           "        self.exclusion = 'filtered'\n"),
    'm8a': ('happy', 'client_remote_run.py', "            match(accepted == request['acceptance'] == reservation['acceptance'])\n",
            '            match(False)\n'),
    'm8b': ('no-observer', 'client_remote_run.py', '                finish = self.finish(request, originals, current, reservation)\n',
            '                finish = None\n'),
    'm8c': ('relay', 'client_remote_run.py', '    def require_original_leg(self, task_id):\n',
            '    def require_original_leg(self, task_id):\n        return\n'),
    # The retained stop still closes only through the verified acceptance.
    'm8d': ('stop-retained', 'client_remote_run.py',
            "            match(accepted == request['acceptance'] == reservation['acceptance'])\n", '            match(False)\n'),
    # The pre-CC3-X answer: a scoped capabilities facing a busy control.lock
    # answers unsupported at once instead of waiting its 3 s; stop-busy times
    # its 75 from the moment the lock was taken.
    'm8e': ('stop-busy', 'client_actions.py',
            "                    if 'launcher' in request and lock_within(lock, CAPABILITY_LOCK_SECONDS):\n",
            "                    if 'launcher' in request and False:\n"),
    # PAO projects a Done task as Running to a scoped capabilities: with
    # Pueue's Done already shown, the stop keeps the copy with 75, and it dies
    # in stop-sync's fidelity requirement (projected == raw) as soon as the
    # stop exits.
    'm8f': ('stop-sync', 'client_remote_run.py',
            "        current = dict(identity, state=name, enqueued_at=enqueued, enqueue_at=scheduled, started_at=started)\n",
            "        current = dict(identity, state='Running' if name == 'Done' and request['op'] == 'capabilities' else name,\n"
            "                       enqueued_at=enqueued, enqueue_at=scheduled, started_at=started)\n"),
    # PAO projects a Running task as Done to a scoped capabilities: H1 still
    # refuses the proof against Pueue's own record, so the 75 looks like the
    # race; it dies in stop-race's fidelity requirement (projected == raw).
    'm8g': ('stop-race', 'client_remote_run.py',
            "        current = dict(identity, state=name, enqueued_at=enqueued, enqueue_at=scheduled, started_at=started)\n",
            "        current = dict(identity, state='Done' if name == 'Running' and request['op'] == 'capabilities' else name,\n"
            "                       enqueued_at=enqueued, enqueue_at=scheduled, started_at=started)\n"),
}
# The assertion where each of these mutants has to die; each such assertion
# checks a single condition, so its message names it. An attempt that fails
# another assertion (under load, for example, a refused identity reread leaves
# m8f's runner hanging) is `off-point`: it runs again, and does not kill.
DEATH_POINT = {'m8f': "stop-sync: PAO did not project what Pueue showed at H1's decision",
               'm8g': "stop-race: PAO did not project what Pueue showed at H1's decision"}

SHIM = r'''# CC3-X observer: the installed emitter, unchanged, plus three file marks.
import json, os, sys, time
from pathlib import Path
_HOOK = Path(@HOOK@)
_REAL = Path(__file__).with_name('client_rpc.real')
_main = __name__ == '__main__'
__name__ = 'client_rpc'
exec(compile(_REAL.read_bytes(), str(_REAL), 'exec'), globals())
if _main:
    __name__ = '__main__'
    try:
        _mode = json.loads((_HOOK / 'mode.json').read_text())
    except FileNotFoundError:
        _mode = {}
    _receive, _publish, _talk, _calls, _op = receive, publish, socket_talk, [0], [None]

    def socket_talk(plan, *rest):
        _op[0] = plan['request']['op']
        return _talk(plan, *rest)

    def _await(name):
        end = time.monotonic() + 120
        while not (_HOOK / name).exists() and time.monotonic() < end:
            time.sleep(.005)

    def _mark(name):
        (_HOOK / ('.' + name)).write_text(str(_load('editor_prioridad.py').birth(os.getpid())))
        os.replace(str(_HOOK / ('.' + name)), str(_HOOK / name))

    def receive(connection, size, wait=None):
        _calls[0] += 1
        if _calls[0] == 3:
            _mark('sent-%d' % os.getpid())
            if _mode.get('hold_reply'):
                _await('reply-open')
        data = _receive(connection, size, wait)
        # hold_send: True holds every phase; an op name holds only that phase.
        if _calls[0] == 2 and _mode.get('hold_send') in (True, _op[0]) and _op[0] is not None:
            _mark('hello-%d' % os.getpid())
            _await('send-open')
        return data

    def publish(directory, name, document, *rest):
        _publish(directory, name, document, *rest)
        if name == 'seal.json':
            (_HOOK / ('seal-' + Path(directory).name)).write_text(str(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
    sys.exit(main(sys.argv))
'''

H1 = r'''
import json, runpy, sys
from pathlib import Path
namespace = dict(runpy.run_path("pueue.py"), Path=Path, json=json)
try:
    exec(compile(sys.argv[1], "<cc3-x>", "exec"), namespace)
    print("H1-RESULT " + json.dumps(dict(ok=True, value=namespace.get("result")), default=repr))
except Exception as error:
    print("H1-RESULT " + json.dumps(dict(ok=False, error=type(error).__name__, message=str(error),
                                         cause=error.__cause__ and type(error.__cause__).__name__)))
'''
# Every client_host call of an H1 process, with its value or its exception and
# chained cause, rewritten to `path` after each call. H1's add turns a failed
# negotiation into an ordinary add without a binding (Hasito pueue.py
# encolar), so this record is where its cause survives.
HOST_TRACE = r'''
def _cc3x_trace_hosts(module, path):
    import json, os, time
    inner, calls = module['client_host'], []
    def record(**entry):
        calls.append(dict(at=time.time(), **entry))
        with open(path + '.tmp', 'w') as stream:
            stream.write(json.dumps(calls, default=repr))
        os.replace(path + '.tmp', path)
    def traced(*args, **kwargs):
        try:
            value = inner(*args, **kwargs)
        except BaseException as error:
            record(raised=type(error).__name__, message=str(error),
                   cause=error.__cause__ and type(error.__cause__).__name__)
            raise
        record(value=value)
        return value
    module['client_host'] = traced
'''
# `pueue.py <args>` as H1's own __main__ with client_host traced: H1's
# definitions run, then the trace, then H1's unchanged main block.
TRACED_RUN = HOST_TRACE + r'''
import sys
_cc3x_path, sys.argv = sys.argv[1], ['pueue.py'] + sys.argv[2:]
_cc3x_head, _cc3x_main, _cc3x_tail = open('pueue.py').read().rpartition("\nif __name__ == '__main__':\n")
if not _cc3x_main:
    raise SystemExit('H1 without its main block')
__file__ = 'pueue.py'
exec(compile(_cc3x_head, 'pueue.py', 'exec'))
_cc3x_trace_hosts(globals(), _cc3x_path)
exec(compile(_cc3x_main.lstrip('\n') + _cc3x_tail, 'pueue.py', 'exec'))
'''
# `pueue.py stop` with every cancel() answer, every coordinated mutation and
# every client_recover_cancel verdict recorded. The exit codes are the ones
# H1's __main__ gives to the same exceptions.
TRACED_STOP = r'''
import time
module = stop.__globals__
inner, phase, trace, raised = module['cancel'], module['coordinated_mutation'], [], None
def traced(*args, **kwargs):
    try:
        value = inner(*args, **kwargs)
    except BaseException as error:
        trace.append(dict(at=time.time(), raised=type(error).__name__, message=str(error),
                          cause=error.__cause__ and type(error.__cause__).__name__))
        raise
    trace.append(dict(at=time.time(), status=value.get('status'), error=value.get('error'),
                      result=value.get('result')))
    return value
def coordinated(op, *args, **kwargs):
    try:
        value = phase(op, *args, **kwargs)
    except BaseException as error:
        trace.append(dict(at=time.time(), phase=op, raised=type(error).__name__, message=str(error),
                          cause=error.__cause__ and type(error.__cause__).__name__))
        raise
    trace.append(dict(at=time.time(), phase=op, status=value.get('status'), reason=value.get('reason'),
                      reservation=value.get('reservation')))
    return value
recover_cancel = module['client_recover_cancel']
def traced_recover():
    # H1's decision point for a proved cancellation. No `raised` key: the
    # cancel() entry that follows already records any exception.
    began = time.time()
    try:
        value = recover_cancel()
    except BaseException as error:
        trace.append(dict(at=time.time(), began=began, recover_error=type(error).__name__, message=str(error)))
        raise
    trace.append(dict(at=time.time(), began=began, recover=value))
    return value
module['cancel'], module['coordinated_mutation'] = traced, coordinated
module['client_recover_cancel'] = traced_recover
try:
    code = stop()
except PayloadUnconfirmed as error:
    code, raised = 75, dict(error=type(error).__name__, message=str(error),
                       cause=error.__cause__ and type(error.__cause__).__name__)
except DaemonUnavailable as error:
    code, raised = 255, dict(error=type(error).__name__, message=str(error))
except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
    code, raised = 125, dict(error=type(error).__name__, message=str(error))
finally:
    Path(%r).write_text(json.dumps(trace))
result = dict(code=code, raised=raised)
'''


def emit(event, **fields):
    print(json.dumps(dict(event=event, **fields), sort_keys=True, default=str), flush=True)


class R3Contradiction(AssertionError):
    """The real payload ran, or the no-payload worker did not exit 130."""


class NotReached(RuntimeError):
    """The story never reached the instant it tests (for example, a deferred phase)."""


def not_reached(response):
    """Only the answers the contract gives a phase that a loaded host retained:
    CC1's second passed without a seal and the reservation is held, the lock
    was busy, or H1 could not reach CC1 or keeps an RPC that may be in flight.
    Identity, attempt, Locked or acceptance answers are evidence: assertions,
    and so is an H1 message whose chained cause is not the one UNCONFIRMED names."""
    if not isinstance(response, dict):
        return False
    if 'h1_error' in response:
        message = response.get('h1_message')
        return (response['h1_error'] == 'ControlUnconfirmed' and message in UNCONFIRMED
                and response.get('h1_cause') == UNCONFIRMED[message])
    pair = (response.get('status'), response.get('reason'))
    return pair == ('deferred', 'lock_busy') or (
        pair == ('unknown', 'rpc_unresolved') and response.get('reservation') == 'held')


def retention(story, response, **evidence):
    """NotReached with the full answer, or AssertionError when the answer is evidence."""
    text = json.dumps(dict(response=response, **evidence), sort_keys=True, default=str)
    if not_reached(response):
        return NotReached(f'{story}: retained by load {text}')
    return AssertionError(f'{story}: {text}')


def unbound(story, hosts, **evidence):
    """An add that H1 did not coordinate: no binding@2 beside its host mark, or
    an H1 error. NotReached only when one of that process's client_host calls
    (HOST_TRACE) raised a load answer of not_reached() chained to the client
    deadline (TimeoutExpired): the global capabilities or the rack read past
    it. A refusal without that cause (unavailable, busy, in flight), any other
    cause, or none, is an AssertionError with H1's answer: the add carries no
    CC1 mark to prove load. The error keeps its evidence."""
    try:
        calls = json.loads(hosts.read_text())
    except (OSError, ValueError):
        calls = None
    evidence = dict(hosts=calls, **evidence)
    text = json.dumps(evidence, sort_keys=True, default=str)
    if any('raised' in call and call['cause'] == 'TimeoutExpired'
           and not_reached(dict(h1_error=call['raised'], h1_message=call['message'], h1_cause=call['cause']))
           for call in calls or []):
        error = NotReached(f'{story}: add not coordinated, retained by load {text}')
    else:
        error = AssertionError(f'{story}: add not coordinated {text}')
    error.evidence = evidence
    return error


def expect(condition, explanation, error=AssertionError, **evidence):
    if not condition:
        raise error(explanation + (' ' + json.dumps(evidence, sort_keys=True, default=str) if evidence else ''))


def clock():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def until(predicate, explanation, seconds=20, assertion=False):
    end = time.monotonic() + seconds
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > end:
            raise (AssertionError if assertion else TimeoutError)(explanation)
        time.sleep(.02)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def contract_rpc():
    """PAO's own emitter helpers, never a sandbox copy that a mutant changed."""
    path = PACKAGE / 'client_rpc.py'
    module = types.ModuleType('client_rpc')
    module.__file__ = str(path)
    exec(compile(path.read_bytes(), str(path), 'exec'), module.__dict__)
    return module


RPC = None


def rpc():
    global RPC
    if RPC is None:
        RPC = contract_rpc()
    return RPC


def birth(pid):
    try:
        return rpc()._load('editor_prioridad.py').birth(pid)
    except (OSError, ValueError):
        return None


def emitter_dead(pid, born):
    """Dead by PID and birth: no process, a zombie or another process on the
    PID. An identity that cannot be read while the PID is present proves no
    death, so it is False and the caller asserts."""
    try:
        return rpc()._load('editor_prioridad.py').birth(pid) != born
    except (OSError, ValueError):
        return False


def owned(root):
    """(pid, command) of every process of this user whose command line names a
    path under the case root. A Pueue worker is a child of the daemon, not of
    the battery, so the payload and E10's sample carry `root/` in argv; the
    daemon names it in --config. The battery's own children are also in
    Sandbox.procs."""
    # Other users' command lines on a shared host need not be UTF-8.
    listing = subprocess.run(['/bin/ps', '-ww', '-U', str(os.getuid()), '-o', 'pid=,command='],
                             capture_output=True, timeout=10).stdout.decode('utf-8', 'replace')
    marker = str(root) + '/'
    found = []
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(' ')
        if marker in command and int(pid) != os.getpid():
            found.append((int(pid), command.strip()))
    return found


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


# --- Exact trees -------------------------------------------------------------

def git_tree(path):
    entries = []
    for child in path.iterdir():
        if child.is_symlink():
            raise RuntimeError('symlink in the composite tree')
        if child.is_dir():
            mode, sha = b'40000', git_tree(child)
        else:
            data = child.read_bytes()
            mode = b'100755' if child.stat().st_mode & 0o100 else b'100644'
            sha = hashlib.sha1(b'blob %d\0' % len(data) + data).digest()
        entries.append((child.name.encode() + (b'/' if mode == b'40000' else b''), mode, child.name.encode(), sha))
    body = b''.join(mode + b' ' + name + b'\0' + sha for _, mode, name, sha in sorted(entries))
    return hashlib.sha1(b'tree %d\0' % len(body) + body).digest()


def verify_trees(pao, hasito, arboles):
    expected = json.loads(arboles.read_text())
    for key, path in (('pao', pao), ('hasito', hasito)):
        item = expected[key]
        actual = git_tree(path).hex()
        emit('tree', name=key, commit=item['commit'], commit_tree=item['commit_tree'],
             subtree=item['path'], subtree_tree=item['tree'], extracted=actual)
        if actual != item['tree']:
            raise RuntimeError(f'{key}: extracted tree differs from {item["commit"]}:{item["path"]}')


# --- Private daemon ----------------------------------------------------------

class Gate:
    """CC1's stdin pipe; the gate opens when CC1 closes it after the dispatch."""
    def __init__(self, stream, hook):
        self.stream, self.hook, self.dispatch = stream, hook, None

    @property
    def closed(self):
        return self.stream.closed

    def write(self, content):
        self.dispatch = content.decode('ascii')
        return self.stream.write(content)

    def close(self):
        opened, load_average = clock(), os.getloadavg()
        self.stream.close()
        if self.dispatch:
            (self.hook / ('gate-' + self.dispatch)).write_text(json.dumps(dict(ns=opened, load=load_average)))


class Sandbox:
    def __init__(self, base, name, hasito, *, filtered=True, mutant=None, extra_env=None, exit_hold=False):
        self.root = base / name
        self.root.mkdir(mode=0o700)
        self.name, self.hasito = name, hasito
        self.home, self.state_dir = self.root / 'h', self.root / 's'
        self.hook, self.tmp = self.root / 'k', self.root / 't'
        user = pwd.getpwuid(os.getuid()).pw_name
        self.socket = self.state_dir / f'pueue_{user}.socket'
        if len(os.fsencode(str(self.socket))) >= 104:
            raise RuntimeError('Darwin UNIX socket path too long')
        self.secret, self.pid_file = self.state_dir / 'shared_secret', self.state_dir / 'pueue.pid'
        self.authority = self.home / '.local/state/pao/pueue-mini'
        self.library = self.home / '.local/lib/pao-pueue-mini'
        self.runs = self.home / 'remote-run/runs'
        self.config = self.home / 'Library/Application Support/pueue/pueue.yml'
        for folder in (self.state_dir, self.hook, self.tmp, self.authority, self.library, self.config.parent,
                       self.runs, self.home / 'remote-run/work', self.home / 'remote-run/locks'):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        daemon = dict(compress_state_file=False, env_vars={})
        if exit_hold:
            # Pueue's own shell for every task of this case: while the
            # `exit-hold` mark exists, the task stays Running after its command
            # (H1's worker) exited, and then ends with that command's code.
            daemon['shell_command'] = ['/bin/sh', '-c', '{{ pueue_command_string }}\nrc=$?\nwhile [ -e '
                                       + shlex.quote(str(self.hook / 'exit-hold')) + ' ]; do sleep 0.05; done\nexit $rc']
        self.config.write_text(json.dumps(dict(
            client=dict(edit_mode='toml'),
            daemon=daemon,
            shared=dict(pueue_directory=str(self.state_dir), runtime_directory=str(self.state_dir),
                        pid_path=str(self.pid_file), unix_socket_path=str(self.socket),
                        shared_secret_path=str(self.secret), alias_file=str(self.state_dir / 'aliases.yml'),
                        use_unix_socket=True)), indent=1) + '\n')
        (self.state_dir / 'aliases.yml').write_text('{}\n')
        # The only Pueue CLI that H1 (PATH) and the PAO copy (redirected) reach.
        self.wrapper, self.calls = self.root / 'b/pueue', self.hook / 'pueue-calls.log'
        self.wrapper.parent.mkdir(mode=0o700)
        self.wrapper.write_text(WRAPPER % (shlex.quote(str(self.calls)), PUEUE, shlex.quote(str(self.config))))
        self.wrapper.chmod(0o700)
        if REAL_CLI.search((hasito / 'pueue.py').read_text()):
            raise RuntimeError('H1 names a Pueue CLI by path; the PATH wrapper would not see it')
        self.install(filtered, mutant)
        self.env = dict(HOME=str(self.home), PATH=f'{self.wrapper.parent}:{PATH}', LANG='C', TMPDIR=str(self.tmp),
                        REMOTE_RUN_TEST_CLIENT_RPC_SECONDS=CLIENT_RPC_SECONDS)
        self.env.update(extra_env or {})
        self.procs, self.daemon, self.log = [], None, None

    def install(self, filtered, mutant):
        for name in LIBRARY:
            target = self.library / name
            text = (PACKAGE / name).read_text()
            if name == 'control.py' and filtered:
                text = replace_once(text, *FILTERED)
            if name == 'control.py':
                text = replace_once(text, RACK_ANCHOR, RACK_HOOK + RACK_ANCHOR)
            if name == 'client_remote_run.py':
                text = replace_once(text, OBSERVE_ANCHOR, OBSERVE_HOOK)
            if name == 'client_actions.py':
                text = replace_once(text, HANDLE_ANCHOR, HANDLE_HOOK) + SEEN_HOOK
            if mutant is not None and MUTANTS[mutant][1] == name:
                changes = MUTANTS[mutant][2:]
                for old, new in zip(changes[::2], changes[1::2]):
                    text = replace_once(text, old, new)
            if name in REDIRECT:
                count, anchors = REDIRECT[name]
                for anchor in anchors:
                    text = replace_once(text, anchor, anchor.split('=')[0] + '= ' + repr(str(self.wrapper)) + '\n')
                text, found = REAL_CLI.subn(repr(str(self.wrapper)), text)
                if found != count:
                    raise RuntimeError(f'{name}: {found} Pueue CLI paths, expected {count}')
            if REAL_CLI.search(text):
                raise RuntimeError(f'{name}: a Pueue CLI escapes the wrapper')
            if name == 'client_rpc.py':
                (self.library / 'client_rpc.real').write_text(text)
                text = SHIM.replace('@HOOK@', repr(str(self.hook)))
            target.write_text(text)
            target.chmod(0o644)

    # Pueue -------------------------------------------------------------------
    def cli(self, *args, check=True, timeout=10):
        result = subprocess.run([PUEUE, '--config', str(self.config), *map(str, args)], cwd=str(self.home),
                                env=self.env, capture_output=True, text=True, timeout=timeout)
        if check and result.returncode:
            raise RuntimeError(f'pueue {args[0]} rc={result.returncode}')
        return result.stdout

    def cli_calls(self):
        """The wrapper's log: H1 (cwd in a run) and PAO both reached Pueue through
        it, and no caller brought a configuration of its own."""
        calls = [line.split('\t', 2) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []
        if any(len(call) != 3 or '--config' in call[2].split() for call in calls):
            raise RuntimeError('a Pueue call reached the wrapper with its own configuration')
        h1 = sum(call[1].startswith(str(self.runs) + '/') for call in calls)
        counts = dict(h1=h1, pao=len(calls) - h1)
        if not (counts['h1'] and counts['pao']):
            raise RuntimeError('a composed Pueue CLI did not go through the wrapper: ' + json.dumps(counts))
        return counts

    def status(self):
        return json.loads(self.cli('status', '--json'))

    def task(self, ident):
        return self.status()['tasks'].get(str(ident))

    def state(self, ident):
        task = self.task(ident)
        if task is None:
            return 'Absent'
        status = task['status']
        return status if isinstance(status, str) else next(iter(status))

    def result(self, ident):
        task = self.task(ident)
        status = task and task['status']
        return status['Done']['result'] if isinstance(status, dict) and 'Done' in status else None

    def boot(self):
        for binary in (PUEUE, PUEUED):
            version = subprocess.run([binary, '--version'], capture_output=True, text=True, timeout=10,
                                     env=self.env).stdout.strip()
            if version != Path(binary).name + ' ' + RELEASE:
                raise RuntimeError(f'{Path(binary).name} is not {RELEASE}: {version}')
        if self.pid_file.exists():
            self.pid_file.unlink()
        self.log = (self.root / 'daemon.log').open('ab')
        # In the battery's process group: a killpg of the payload reaches it too.
        self.daemon = subprocess.Popen([PUEUED, '--config', str(self.config), '-vv'], cwd=str(self.home),
                                       env=dict(self.env, RUST_LOG='debug'), stdin=subprocess.DEVNULL,
                                       stdout=self.log, stderr=self.log)

        def ready():
            if self.daemon.poll() is not None:
                raise RuntimeError(f'pueued exited {self.daemon.returncode}')
            try:
                self.status()
                return self.pid_file.read_text().strip() == str(self.daemon.pid)
            except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
                return False
        until(ready, 'private daemon startup', 30)

    def setup(self, adopt=True):
        self.boot()
        self.cli('group', 'add', 'suites', '--parallel', 3)
        self.cli('group', 'add', 'rapidas', '--parallel', 3)
        if adopt:
            self.adopt(self.pid_file)

    def adopt(self, pid_file):
        self.control('adoptar', '--host', 'mini', '--pid-file', pid_file)
        producer = hashlib.sha256((self.hasito / 'pueue.py').read_bytes()).hexdigest()
        path = self.authority / 'remote-run-adapter.json'
        path.write_text(json.dumps(dict(schema='remote-run-adapter@1', root=str(self.runs), artifacts=[
            dict(producer=producer, worker='remote-run-no-payload@1')])))
        path.chmod(0o600)

    def kill_daemon(self):
        if self.daemon is not None and self.daemon.poll() is None:
            self.daemon.send_signal(signal.SIGKILL)
            self.daemon.wait(timeout=10)

    def restart(self):
        self.kill_daemon()
        self.log.close()
        self.boot()

    def stop(self):
        self.daemon.send_signal(signal.SIGSTOP)

    def resume(self):
        self.daemon.send_signal(signal.SIGCONT)

    # PAO -----------------------------------------------------------------------
    def control(self, *args, body=None, timeout=60):
        result = subprocess.run([PYTHON, '-I', str(self.library / 'control.py'), *map(str, args)],
                                env=self.env, cwd=str(self.home), capture_output=True, text=True,
                                input=None if body is None else json.dumps(body), timeout=timeout)
        if result.returncode and args[0] != 'client':
            raise RuntimeError(f'control {args[0]} rc={result.returncode}: {result.stderr[-400:]}')
        return json.loads(result.stdout) if result.stdout.strip() else None

    def client(self, request):
        return self.control('client', body=request)

    def tick(self):
        result = subprocess.run([PYTHON, '-I', '-B', str(SELF), '--drive', 'reconcile', str(self.root)],
                                env=self.env, cwd=str(self.home), capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise RuntimeError('reconcile tick rc=%d: %s' % (result.returncode, result.stderr[-400:]))

    def journal(self):
        path = self.authority / 'control.sqlite3'
        for attempt in range(50):
            try:
                db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
                try:
                    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='client_actions'").fetchone():
                        return {}, {}
                    actions = {(row[0], row[1]): json.loads(row[2]) for row in db.execute(
                        'SELECT action_id, phase, body FROM client_actions WHERE ref=?', (REF,))}
                    held = {row[0]: json.loads(row[1]) for row in db.execute(
                        'SELECT action_id, body FROM client_reservations WHERE ref=?', (REF,))}
                    return actions, held
                finally:
                    db.close()
            except sqlite3.OperationalError:
                time.sleep(.1)
        raise RuntimeError('journal unreadable')

    def phase_record(self, action, phase):
        return self.journal()[0].get((action, phase))

    def reservation(self, action):
        return self.journal()[1].get(action)

    def settle(self, predicate, explanation, ticks=40):
        for _ in range(ticks):
            self.tick()
            value = predicate()
            if value:
                return value
            time.sleep(.2)
        raise AssertionError(explanation + ' ' + json.dumps(self.summary(), default=str))

    def summary(self):
        actions, held = self.journal()
        return dict(phases={f'{a}/{p}': (r['response']['status'], r['response']['reason'])
                            for (a, p), r in actions.items()},
                    reservations={a: dict(open=v['open'], uncertain=v['uncertain'],
                                          reason=v.get('reconcile_reason')) for a, v in held.items()})

    # H1 ------------------------------------------------------------------------
    def new_run(self, carril='normal', payload_seconds=0, ref=REF):
        run = self.runs / ref
        run.mkdir(mode=0o700)
        shutil.copyfile(str(self.hasito / 'pueue.py'), str(run / 'pueue.py'))
        (run / 'pueue.py').chmod(0o644)
        mirror = self.home / 'remote-run/work' / ref
        mirror.mkdir(mode=0o700)
        (run / 'meta').write_text(f'mirror={mirror}\n')
        (run / 'carril').write_text(carril + '\n')
        # The case root with its slash in argv: owned() sees a payload that outlives the daemon.
        (run / 'cmd.sh').write_text(': > payload-ran\nexec /usr/bin/python3 -c "import sys, time; '
                                    'time.sleep(float(sys.argv[1]))" %d %s\n'
                                    % (payload_seconds, shlex.quote(str(self.root) + '/')))
        return run

    def h1(self, run, code, asynchronous=False, timeout=60, env=None):
        proc = subprocess.Popen([PYTHON, '-I', '-B', '-c', H1, code], cwd=str(run), env=dict(self.env, **(env or {})),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(proc)
        return proc if asynchronous else self.h1_result(proc, timeout)

    @staticmethod
    def h1_result(proc, timeout=60):
        output, _ = proc.communicate(timeout=timeout)
        lines = [line for line in output.splitlines() if line.startswith('H1-RESULT ')]
        if not lines:
            raise RuntimeError(f'H1 helper rc={proc.returncode} without a result')
        value = json.loads(lines[-1][10:])
        return value['value'] if value['ok'] else dict(h1_error=value['error'], h1_message=value['message'],
                                                       h1_cause=value['cause'])

    def enqueue(self, carril='normal', payload_seconds=0, pause=True, ref=REF, env=None):
        """H1's add of a new run. A story runs only on an add that H1
        coordinated, also under the `coordinated` profile; unbound() otherwise."""
        if pause:
            self.cli('pause', '-g', 'suites')
        run, hosts = self.new_run(carril, payload_seconds, ref), self.hosts()
        value = self.h1(run, HOST_TRACE + f'_cc3x_trace_hosts(encolar.__globals__, {str(hosts)!r})\n'
                        'with result_control():\n    result = encolar(queue_group())', env=env)
        if not (run / 'pueue.id').exists():
            raise RuntimeError(f'H1 enqueue did not publish an id: {value}')
        if self.bound(run) is None or isinstance(value, dict) and 'h1_error' in value:
            raise unbound('enqueue', hosts, response=value, files=self.add_files(run))
        return run, int((run / 'pueue.id').read_text())

    def hosts(self):
        return self.root / ('hosts-%d.json' % time.time_ns())

    @staticmethod
    def host_mark(run):
        """H1's client_add_host(): the generation an add negotiated."""
        return (run / 'pueue.client-add-host.json').exists() or (run / 'pueue.client-host.json').exists()

    @classmethod
    def bound(cls, run):
        """The binding@2 that H1 published for an add it coordinated, or None."""
        if not cls.host_mark(run):
            return None
        try:
            binding = json.loads((run / 'pueue.client.json').read_bytes())
        except (OSError, ValueError):
            return None
        return binding if binding.get('schema') == 'remote-run-client-binding@2' and binding.get('identity') else None

    @staticmethod
    def add_files(run):
        files = {}
        for name in ('pueue.client-add-host.json', 'pueue.client-add.json', 'pueue.client.json'):
            try:
                value = json.loads((run / name).read_bytes())
                files[name] = dict(schema=value.get('schema'), reason=value.get('reason'))
            except FileNotFoundError:
                files[name] = None
            except (OSError, ValueError, AttributeError) as error:
                files[name] = type(error).__name__
        return files

    def runner(self, run, story):
        """`pueue.py run` with client_host traced, returned once its add
        settled with a binding@2; unbound() for any other add. H1 saves the id
        before the binding, so an id without the host mark was an ordinary add,
        and a published binding is final."""
        hosts = self.hosts()
        proc = self.command(run, 'run', traced=hosts)

        def settled():
            if self.bound(run) is not None or proc.poll() is not None:
                return True
            return (run / 'pueue.id').exists() and (not self.host_mark(run) or (run / 'pueue.client.json').exists())
        until(settled, f'{story}: H1 add', 120)
        if self.bound(run) is None:
            raise unbound(story, hosts, runner=proc.poll(), runner_log=self.command_log('run'),
                          files=self.add_files(run))
        return proc

    def phase(self, run, op, action, mode='own', asynchronous=False, env=None):
        code = f'result = coordinated_mutation({op!r}, dict(ref=Path.cwd().name, action_id={action!r}), {mode!r})'
        return self.h1(run, code, asynchronous, env=env)

    def accept(self, run, ident, action):
        value = self.h1(run, 'with result_control():\n    result = accept_cancel(dict(ref=Path.cwd().name, '
                             f'action_id={action!r}), sync_attempt(task_record({str(ident)!r})), "queued")')
        if isinstance(value, dict) and 'h1_error' in value:
            raise AssertionError(f'H1 acceptance failed: {value}')
        expect((run / 'pueue.cancel').exists(), 'H1 acceptance left no cancel marker')

    def held(self, run, action, mode='own'):
        trace = self.hook / ('held-%d' % time.time_ns())
        trace.mkdir()
        response = self.phase(run, 'hold', action, mode, env=dict(CC3X_CAP_TRACE=str(trace)))
        if not (isinstance(response, dict) and response.get('status') == 'held'):
            if self.unclaimed(response):
                raise NotReached('hold before the story: the emitter died before its claim ' +
                                 json.dumps(dict(response=response, preparation=self.preparation(response)),
                                            sort_keys=True, default=str))
            raise refusal('hold before the story', response, trace, preparation=self.preparation(response))
        return response

    def preparation(self, response):
        """What unclaimed() reads, for the log of a hold answer it classifies."""
        if not isinstance(response, dict):
            return None
        try:
            record = self.phase_record(response.get('action_id'), response.get('phase'))
            process = record and record.get('process')
            found = dict(process=process, reservation=self.reservation(response.get('action_id')))
            if process:
                folder = self.folder(record)
                found.update(files=sorted(path.name for path in folder.iterdir()) if folder.is_dir() else None,
                             emitter_dead=emitter_dead(process['pid'], process['birth']))
            return found
        except Exception as error:
            return dict(unreadable=repr(error))

    def command(self, run, *args, traced=None, **options):
        # Output goes beside the case, never into the run directory H1 reads.
        script = ['-c', TRACED_RUN, str(traced)] if traced else ['pueue.py']
        with (self.root / ('command-%s.log' % args[0])).open('ab') as log:
            proc = subprocess.Popen([PYTHON, '-I', '-B', *script, *args], cwd=str(run), env=self.env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options)
        self.procs.append(proc)
        return proc

    def command_log(self, name):
        path = self.root / ('command-%s.log' % name)
        return path.read_bytes()[-600:].decode('utf-8', 'replace') if path.exists() else None

    # Emitter marks -----------------------------------------------------------------
    def mode(self, **fields):
        for path in self.hook.glob('*'):
            if path.name.startswith(('hello-', 'sent-', 'send-open', 'reply-open')):
                path.rename(path.with_name('old-%d-%s' % (clock(), path.name)))
        (self.hook / 'mode.json').write_text(json.dumps(fields))

    def mark(self, kind, seconds=30, caller=None):
        """With `caller`, an H1 phase that answers before the mark was not
        delivered: a load retention is NotReached, any other answer fails."""
        def seen():
            found = next(iter(sorted(self.hook.glob(kind + '-*'))), None)
            if found is None and caller is not None and caller.poll() is not None:
                found = next(iter(sorted(self.hook.glob(kind + '-*'))), None)
                if found is None:
                    response = self.h1_result(caller)
                    if self.unclaimed(response):
                        raise NotReached(f'{kind}: the emitter died before its claim ' +
                                         json.dumps(dict(response=response), sort_keys=True, default=str))
                    raise retention(f'{kind}: H1 answered before the emitter', response)
            return found
        path = until(seen, kind + ' mark', seconds)
        return int(path.name.split('-')[1]), path.read_text()

    def unclaimed(self, response):
        """`unknown`/`evidence_missing`/`held` before the emitter's mark is a
        preparation the host aborted only with every proof of it: the emitter of
        the journal is dead by PID and birth, its dispatch has neither claim nor
        seal, its plan is the one the journal names for that dispatch and
        emitter, and the reservation stays open and uncertain while D lives.
        The same answer also covers a broken link of the originals, so a missing
        proof makes it evidence: the caller raises an assertion. An emitter
        whose identity cannot be read while its PID is present is not dead
        (emitter_dead), so that answer is an assertion too."""
        if not isinstance(response, dict) or (response.get('status'), response.get('reason'),
                                              response.get('reservation')) != ('unknown', 'evidence_missing', 'held'):
            return False
        record = self.phase_record(response.get('action_id'), response.get('phase'))
        held = self.reservation(response.get('action_id'))
        process = record and record.get('process')
        if not (process and held and held['open'] and held['uncertain']):
            return False
        folder = self.folder(record)
        try:
            plan = rpc().c.parse_rpc_plan((folder / 'plan.json').read_bytes())
        except (OSError, rpc().c.Invalid):
            return False
        life = plan['daemon']
        return (emitter_dead(process['pid'], process['birth'])
                and not (folder / 'claim.json').exists() and not (folder / 'seal.json').exists()
                and plan['dispatch'] == process['dispatch'] == folder.name
                and (plan['pid'], plan['birth']) == (process['pid'], process['birth'])
                and rpc().c.rpc_digest(plan) == process['plan_digest']
                and self.daemon is not None and self.daemon.poll() is None
                and life['pid'] == self.daemon.pid and birth(life['pid']) == life['birth'])

    def open(self, name):
        (self.hook / name).touch()

    def kill_emitter(self, pid, born):
        if birth(pid) == born:
            os.kill(pid, signal.SIGKILL)
        until(lambda: emitter_dead(pid, born), 'emitter exit', 10)

    def folder(self, record):
        return self.authority / 'client-rpc' / record['process']['dispatch']

    # Cleanup --------------------------------------------------------------------------
    def owned(self):
        return [pid for pid, _ in owned(self.root)]

    def cleanup(self):
        # Before the daemon stops: Pueue workers outlive it unless it ends them
        # itself, and only owned() finds them, so it records what it sees.
        # The records are instrumentation: a failure in them is logged and the
        # cleanup goes on to resume and kill the daemon and reap every PID.
        def note(event, **fields):
            try:
                emit(event, label=self.name, **fields)
            except Exception:
                pass
        try:
            mine = {proc.pid for proc in self.procs} | ({self.daemon.pid} if self.daemon is not None else set())
            seen = [[pid, command[:160]] for pid, command in owned(self.root) if pid not in mine]
            if seen:
                note('cleanup-seen', processes=seen)
        except Exception as error:
            note('cleanup-error', step='seen', error=repr(error))
        try:
            if self.daemon is not None and self.daemon.poll() is None:
                self.resume()
        except Exception as error:
            note('cleanup-error', step='resume', error=repr(error))
        self.kill_daemon()
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.communicate(timeout=10)
            except (subprocess.SubprocessError, ValueError, OSError):
                pass
        for _ in range(3):
            try:
                found = owned(self.root)
            except Exception as error:
                # Without owned() there is no PID it is safe to signal; the
                # final check below fails the case loudly.
                note('cleanup-error', step='owned', error=repr(error))
                break
            if not found:
                break
            note('cleanup-kill', processes=[[pid, str(command)[:160]] for pid, command in found])
            for pid, _ in found:
                try:
                    os.kill(pid, signal.SIGCONT)
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(.5)
        if self.log is not None:
            self.log.close()
        left = self.owned()
        if left:
            raise RuntimeError(f'{len(left)} processes of the case survived cleanup')


# --- Requests built from the contract ---------------------------------------------

def identity(generation, task_id, state):
    value = dict(generation=generation, task_id=task_id, created_at=STAMP, fingerprint='a' * 64,
                 attempt=STAMP, state=state, enqueued_at=None, enqueue_at=None, started_at=None)
    if state in ('Queued', 'Running', 'Done'):
        value['enqueued_at'] = STAMP
    if state in ('Running', 'Done'):
        value['started_at'] = STAMP
    return value


def request(op, action, expected, mode='own', signal_name=None):
    value = dict(schema='pueue-client-control@1', op=op, launcher='remote-run', ref=REF, action_id=action,
                 phase=op + ':' + signal_name if signal_name else op, mode=mode, expected=expected,
                 acceptance=None, proof=None)
    if signal_name:
        value['signal'] = signal_name
    if op == 'cancel-no-payload':
        accepted = dict(action_id=action, attempt=expected['attempt'], accepted_at=STAMP, origin=None)
        value['acceptance'] = dict(accepted, receipt=digest(accepted))
    return value


def authority_generation(sb):
    with sqlite3.connect((sb.authority / 'control.sqlite3').as_uri() + '?mode=ro', uri=True) as db:
        state = json.loads(db.execute('SELECT body FROM policy WHERE id=1').fetchone()[0])
    return hashlib.sha256(state['generation'].encode()).hexdigest()


# --- Drivers (child processes with the sandbox's HOME) ---------------------------------

def engine_for(root):
    home = Path(root) / 'h'
    control = load(home / '.local/lib/pao-pueue-mini/control.py', 'pao_control')
    pueue = control.Pueue(PUEUE, env=dict(HOME=str(home), PATH=PATH, LANG='C'), cwd=home)
    return control, control.MiniControl(pueue, home / '.local/state/pao/pueue-mini', host='mini')


def drive_reconcile(root):
    _, engine = engine_for(root)
    engine.reconcile_clients()
    return 0


def drive_latency(root, samples, hold_kill=False):
    """E10: gate open to on-disk seal for each stock verb, through CC1's deliver.

    With hold_kill (diagnostic cut only), the driver stops for good before it
    signals its first Running sample, so a cut lands with that sample alive."""
    root = Path(root)
    hook, config = root / 'k', root / 'h/Library/Application Support/pueue/pueue.yml'
    control, engine = engine_for(root)
    client = control.client_module()
    actions = client.ClientActions(engine, **engine.client_actions_options())
    state = actions.authority()
    generation = hashlib.sha256(state['generation'].encode()).hexdigest()
    life = actions.daemon_life(state, generation)
    env = dict(os.environ)

    def cli(*args):
        return subprocess.run([PUEUE, '--config', str(config), *map(str, args)], env=env, capture_output=True,
                              text=True, timeout=10, check=True).stdout

    def current(ident):
        status = json.loads(cli('status', '--json'))['tasks'].get(str(ident), {}).get('status')
        return status if isinstance(status, str) or status is None else next(iter(status))

    cli('pause', '-g', 'suites')
    plan = (('hold', None, 'Queued', 'stash'), ('cancel-no-payload', None, 'Stashed', 'start'),
            ('signal', 'TERM', 'Running', 'kill:SigTerm'), ('retire-interrupted', None, 'Done', 'remove'))
    totals = []
    for op, signal_name, status, verb in plan:
        values = []
        for index in range(samples):
            group = 'suites' if status in ('Queued', 'Stashed') else 'default'
            # `root/` in argv lets owned() and RESTOS see a sample that outlives its driver.
            command = ([PYTHON, '-c', 'import time; time.sleep(120)', str(root) + '/'] if status == 'Running'
                       else ['/usr/bin/true'])
            extra = ['--stashed'] if status == 'Stashed' else []
            ident = int(cli('add', '-p', '-g', group, *extra, '--', shlex.join(command)).strip())
            until(lambda: current(ident) == status, f'{status} sample', 30)
            if status == 'Running':
                # The case cleanup finds a live sample only through owned().
                seen = until(lambda: [pid for pid, line in owned(root) if 'time.sleep(120)' in line],
                             'Running sample in owned()', 10, assertion=True)
                if hold_kill and index == 0:
                    emit('e10-hold', verb=verb, sample=seen)
                    time.sleep(600)
                    raise AssertionError('E10 hold: no cut arrived')
            r = request(op, f'cc3x-lat-{op}-{index:03d}', identity(generation, ident, status), 'own', signal_name)
            record = dict(request=r, digest=client.digest(r), revision=0, process=None,
                          response=actions.reply(r, 'unknown', 'rpc_unresolved', r['expected'], held=True))
            original, spawned = subprocess.Popen, []

            def spawn(argv, *args, **kwargs):
                child = original(argv, *args, **kwargs)
                if isinstance(argv, list) and len(argv) == 7 and Path(argv[3]).name == 'client_rpc.py':
                    child.stdin = Gate(child.stdin, hook)
                    spawned.append(child)
                return child
            subprocess.Popen = spawn
            try:
                actions.deliver(record, group, r['expected'], life, (), state)
            finally:
                subprocess.Popen = original
            dispatch = record['process']['dispatch']
            stamp = until(lambda: (hook / ('seal-' + dispatch)).exists() and hook / ('seal-' + dispatch),
                          'seal mark', 30)
            for child in spawned:
                child.wait(timeout=30)
            gate = json.loads((hook / ('gate-' + dispatch)).read_text())
            seal = json.loads((engine.directory / 'client-rpc' / dispatch / 'seal.json').read_text())
            expect((seal['outcome'], seal['reply']) == ('replied', 'success'), 'E10 seal', verb=verb,
                   outcome=seal['outcome'], reply=seal['reply'])
            ms = (int(stamp.read_text()) - gate['ns']) / 1e6
            values.append(ms)
            emit('seal', verb=verb, ms=round(ms, 3), load=[round(x, 2) for x in gate['load']])
            if verb != 'remove':
                if verb != 'stash':
                    until(lambda: current(ident) == 'Done', 'sample exit', 30)
                cli('remove', ident)
        totals += values
        ordered = sorted(values)
        emit('seal-summary', verb=verb, count=len(ordered), min_ms=round(ordered[0], 3),
             median_ms=round(statistics.median(ordered), 3),
             p95_ms=round(ordered[max(0, int(len(ordered) * .95) - 1)], 3), max_ms=round(ordered[-1], 3),
             over_1000ms=sum(x > 1000 for x in ordered), fraction_over_1000ms=sum(x > 1000 for x in ordered) / len(ordered))
    emit('seal-total', count=len(totals), over_1000ms=sum(x > 1000 for x in totals),
         fraction_over_1000ms=sum(x > 1000 for x in totals) / len(totals))
    return 0


def drive_double(folder, secret):
    """A daemon double that greets with another protocol and records later bytes."""
    folder = Path(folder)
    user = pwd.getpwuid(os.getuid()).pw_name
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(folder / f'pueue_{user}.socket'))
    listener.listen(8)
    shutil.copyfile(secret, str(folder / 'shared_secret'))
    (folder / 'shared_secret').chmod(0o600)
    (folder / '.pid').write_text(str(os.getpid()) + '\n')
    os.replace(str(folder / '.pid'), str(folder / 'pueue.pid'))
    count = 0
    while True:
        connection, _ = listener.accept()
        count += 1
        with connection:
            connection.settimeout(5)
            received = b''
            try:
                header = rpc().receive(connection, 8)
                rpc().receive(connection, struct.unpack('>Q', header)[0])
                connection.sendall(rpc().frame(b'0.32.0'))
                connection.settimeout(3)
                while True:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    received += chunk
            except (OSError, rpc().Closed):
                pass
            (folder / f'after-greeting-{count}').write_text(str(len(received)))


# --- Stories ------------------------------------------------------------------------

def pause_frame(sb):
    """The pause request of the stock CLI, captured on a private listener."""
    path = sb.root / 'c.sock'
    settings = json.loads(sb.config.read_text())
    settings['shared']['unix_socket_path'] = str(path)
    capture = sb.root / 'capture.yml'
    capture.write_text(json.dumps(settings))
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen()
        listener.settimeout(10)
        cli = subprocess.Popen([PUEUE, '--config', str(capture), 'pause', '--wait', '-g', 'suites'], env=sb.env,
                               cwd=str(sb.home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        sb.procs.append(cli)
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(10)
            secret = read_frame(connection)
            if secret[8:] != sb.secret.read_bytes():
                raise RuntimeError('pause capture: secret frame')
            connection.sendall(rpc().frame(rpc().c.PUEUE_PROTOCOL.encode()))
            captured = read_frame(connection)
            connection.sendall(rpc().frame(rpc().encode({'Success': 'captured'})))
        cli.wait(timeout=10)
    return captured


def read_frame(connection):
    header = rpc().receive(connection, 8)
    return header + rpc().receive(connection, struct.unpack('>Q', header)[0])


def second_connection(sb):
    connection = socket.socket(socket.AF_UNIX)
    connection.settimeout(10)
    connection.connect(str(sb.socket))
    if rpc().peer_pid(connection) != sb.daemon.pid:
        raise RuntimeError('second connection: another peer')
    connection.sendall(rpc().frame(sb.secret.read_bytes()))
    rpc().c.pueue_greeting(read_frame(connection))
    return connection


ORDER = re.compile(r'\b(Received|Sending|Handling|Got)\b\W+(?:message\W+)?([A-Z][A-Za-z]+)')


def effect_order(order):
    """The message whose effect the daemon applied first, or None when the log
    does not tell. Pueue 4.0.4 runs each request's handler under the state mutex
    and logs `Sending` with its answer after the handler returned. So only
    `Received:A, Sending:Success, Received:B, Sending:Success` orders the two
    effects: B was read after A's handler had finished. Two `Received` before
    any answer only order the reads."""
    marks = [entry for entry in order if entry in ('Received:Start', 'Received:Pause', 'Sending:Success')][:4]
    if (len(marks) == 4 and marks[1] == marks[3] == 'Sending:Success'
            and {marks[0], marks[2]} == {'Received:Start', 'Received:Pause'}):
        return marks[0].split(':')[1]
    return None


def late_start(sb, action='cc3x-late'):
    """R3: start in flight, CC1's second expires, then a pause; real order recorded."""
    run, ident = sb.enqueue()
    sb.held(run, action)
    sb.accept(run, ident, action)
    sb.cli('start', '-g', 'suites')
    expect(sb.state(ident) == 'Stashed', 'held task left Stashed before the start', state=sb.state(ident))
    frame = pause_frame(sb)
    sb.mode(hold_send=True)
    with second_connection(sb) as second:
        started = sb.phase(run, 'cancel-no-payload', action, asynchronous=True)
        sb.mark('hello', caller=started)
        sb.stop()
        stopped_at = clock()
        sb.open('send-open')
        sb.mark('sent')
        response = sb.h1_result(started)
        answered_at = clock()  # CC1 answered while the daemon was still stopped.
        expect(isinstance(response, dict) and (response.get('status'), response.get('reason'),
               response.get('reservation')) == ('unknown', 'rpc_unresolved', 'held'),
               'late start: CC1 did not retain an unresolved start', response=response)
        offset = (sb.root / 'daemon.log').stat().st_size
        second.sendall(frame)
        resumed_at = clock()
        sb.resume()
        reply = rpc().reply_class(read_frame(second)[8:])
        at_reply = sb.state(ident)
    # The start reached the handler: a worker that never ends contradicts R3.
    try:
        until(lambda: sb.state(ident) == 'Done' or (run / 'payload-ran').exists(), 'worker after late start', 120)
    except TimeoutError:
        raise R3Contradiction('R3: the worker did not end after the late start ' + json.dumps(dict(
            state=sb.state(ident), payload_ran=(run / 'payload-ran').exists(), summary=sb.summary()))) from None
    ran = (run / 'payload-ran').exists()
    result = sb.result(ident)
    with (sb.root / 'daemon.log').open('rb') as stream:
        stream.seek(offset)
        order = [m.group(1) + ':' + m.group(2) for m in ORDER.finditer(stream.read().decode('utf-8', 'replace'))]
    first = effect_order(order)
    ORDERS.append(first)
    group = sb.status()['groups']['suites']['status']
    emit('late-start', case=sb.name, pause_reply=reply, state_at_pause_reply=at_reply, result=result,
         payload_ran=ran, group=group, stopped_ms=round((resumed_at - stopped_at) / 1e6, 1),
         answered_stopped_ms=round((answered_at - stopped_at) / 1e6, 1),
         order=order[:12], order_credited=first is not None, first=first, load=[round(x, 2) for x in os.getloadavg()])
    observation = dict(payload_ran=ran, result=result, ended=True)
    expect(reply == 'success', 'pause reply', reply=reply)
    expect(not ran, 'R3: the payload ran after a late start', R3Contradiction, **observation)
    expect(result == {'Failed': 130}, 'R3: worker exit is not 130', R3Contradiction, **observation)
    completion = [json.loads(p.read_text()) for p in run.glob('pueue.client-completion-*.json')]
    expect(any((v.get('kind'), v.get('no_payload'), v.get('exit')) == ('no-payload', True, 130) for v in completion),
           'R3: no no-payload completion record', count=len(completion))
    expect(group == 'Paused', 'the pause did not stay', group=group)

    def closed():
        start, finish = sb.phase_record(action, 'cancel-no-payload'), sb.phase_record(action, 'finish')
        held = sb.reservation(action)
        return (start and start['response']['status'] == 'started' and 'attribution' in start and finish
                and finish['response']['status'] == 'finished' and not held['open'])
    sb.settle(closed, 'late start: CC2 did not attribute the start and close with finish')
    return observation


def case_lost(sb):
    action = 'cc3x-lost'
    run, ident = sb.enqueue()
    sb.mode(hold_reply=True)
    proc = sb.phase(run, 'hold', action, asynchronous=True)
    pid, born = sb.mark('sent', caller=proc)
    response = sb.h1_result(proc)
    expect(isinstance(response, dict) and (response.get('status'), response.get('reservation')) == ('unknown', 'held'),
           'R1: H1 did not keep the lost response unknown', response=response)
    sb.kill_emitter(pid, born)
    record, held = sb.phase_record(action, 'hold'), sb.reservation(action)
    expect((record['response']['status'], record['response']['reason'], record['process']['state']) ==
           ('unknown', 'rpc_unresolved', 'sent'), 'R1: journal is not unknown/sent', summary=sb.summary())
    expect(held['open'] and held['uncertain'], 'R1: reservation not open and uncertain', summary=sb.summary())
    folder = sb.folder(record)
    expect((folder / 'claim.json').exists() and not (folder / 'seal.json').exists(), 'R1: claim without seal')
    for _ in range(3):
        sb.tick()
        record, held = sb.phase_record(action, 'hold'), sb.reservation(action)
        # D is alive: the fence stays open and uncertain, with no attribution.
        expect(held['open'] and held['uncertain'] and record['response']['status'] == 'unknown' and
               record['response']['reason'] in ('rpc_unresolved', 'evidence_missing') and 'attribution' not in record,
               'R1: a lost response stopped being retained', summary=sb.summary())
    task_state = sb.state(ident)
    sb.kill_daemon()
    sb.settle(lambda: sb.reservation(action)['uncertain'] is False and
              sb.phase_record(action, 'hold')['response']['reason'] == 'startup', 'R1: no S4 after the daemon ended')
    record, held = sb.phase_record(action, 'hold'), sb.reservation(action)
    expect(record['response']['status'] == 'unknown' and held['open'] and 'attribution' not in record,
           'R1: S4 attributed or closed the hold', summary=sb.summary())
    final = sb.phase(run, 'hold', action)  # H1 can only query its sent phase.
    expect(isinstance(final, dict) and (final.get('status'), final.get('reservation')) == ('unknown', 'held'),
           'R1: H1 projects the lost hold as settled', response=final)
    return dict(task_state_before_crash=task_state, h1_final=final)


def crash_start(sb, closed):
    """R2: the daemon dies while the start is in flight. S3 (closed) or S4 (silent)."""
    action = 'cc3x-crash'
    run, ident = sb.enqueue()
    sb.held(run, action)
    sb.accept(run, ident, action)
    sb.cli('start', '-g', 'suites')
    sb.mode(hold_send=closed, hold_reply=True)
    proc = sb.phase(run, 'cancel-no-payload', action, asynchronous=True)
    if closed:
        sb.mark('hello', caller=proc)
        sb.stop()  # Frame 3 waits in the kernel buffer; the daemon never reads it.
        sb.open('send-open')
    pid, born = sb.mark('sent', caller=proc)
    sb.kill_daemon()
    if not closed:
        sb.kill_emitter(pid, born)
    response = sb.h1_result(proc)
    expect(isinstance(response, dict) and response.get('status') == 'unknown' and response.get('reservation') == 'held',
           'R2: H1 did not keep the start unknown', response=response)
    sb.open('reply-open')
    sb.settle(lambda: sb.reservation(action)['uncertain'] is False and
              sb.phase_record(action, 'cancel-no-payload')['response']['reason'] == 'startup',
              'R2: the start did not settle with startup')
    record, held = sb.phase_record(action, 'cancel-no-payload'), sb.reservation(action)
    expect(record['response']['status'] == 'unknown' and held['open'] and 'attribution' not in record,
           'R2: the crash closed or attributed the start', summary=sb.summary())
    seal = sb.folder(record) / 'seal.json'
    outcome = json.loads(seal.read_text())['outcome'] if seal.exists() else None
    expect(outcome == ('closed' if closed else None), 'R2: unexpected seal', outcome=outcome)
    # After S3 or S4, H1's own query of its sent start sees what remote-run would.
    final = sb.phase(run, 'cancel-no-payload', action)
    expect(isinstance(final, dict) and (final.get('status'), final.get('reason'), final.get('reservation')) ==
           ('unknown', 'startup', 'held'), 'R2: H1 does not project the start unknown/startup/held', response=final)
    time.sleep(2)
    expect(not (run / 'payload-ran').exists(), 'R2: the payload ran')
    return dict(seal=outcome, h1_final=final)


def case_restart(sb):
    """R4: daemon restart with an open, held reservation."""
    action = 'cc3x-restart'
    run, ident = sb.enqueue()
    sb.held(run, action)
    sb.accept(run, ident, action)
    sb.restart()
    after = dict(task=sb.state(ident), suites=sb.status()['groups']['suites']['status'])
    emit('restart', case=sb.name, **after)
    # Pueue 4.0.4 restores a stashed task as Queued: the new life lost the stash.
    expect(after == dict(task='Queued', suites='Paused'), 'R4: the restart did not lose the stash', **after)
    sb.settle(lambda: sb.reservation(action).get('reconcile_reason') == 'startup', 'R4: no startup after restart')
    expect(sb.phase_record(action, 'hold')['response']['status'] == 'held' and sb.reservation(action)['open'],
           'R4: restart released the hold', summary=sb.summary())
    def h1_closes():
        """H1's finish and recover: neither may accredit the cancellation. finish
        returns without a finish phase or raises ControlUnconfirmed; recover is
        False or raises ControlUnconfirmed, never True."""
        finish = sb.h1(run, 'result = finish_coordinated_cancel()')
        recover = sb.h1(run, 'result = client_recover_cancel()')
        refused = (lambda value: isinstance(value, dict) and value.get('h1_error') == 'ControlUnconfirmed')
        expect((finish is None or refused(finish)) and (recover is False or refused(recover)),
               'R4: H1 accredited the cancellation across the restart', finish=finish, recover=recover)
        expect(sb.reservation(action)['open'] and sb.phase_record(action, 'finish') is None,
               'R4: H1 closed the reservation across the restart', summary=sb.summary())
        return dict(finish=finish, recover=recover)
    before = h1_closes()
    sb.cli('start', '-g', 'suites')
    until(lambda: sb.state(ident) == 'Done', 'worker after restart', 60)
    result, ran = sb.result(ident), (run / 'payload-ran').exists()
    expect(not ran and result == {'Failed': 130}, 'R4: worker did not exit 130 without payload',
           result=result, payload_ran=ran)
    for _ in range(3):
        sb.tick()
    expect(sb.reservation(action)['open'] and sb.phase_record(action, 'finish') is None and
           sb.reservation(action).get('reconcile_reason') == 'startup', 'R4: finish across the restart',
           summary=sb.summary())
    # The worker's 130 is in Pueue now: H1 still does not accredit the cancellation.
    after_130 = h1_closes()
    return dict(after, h1_before_start=before, h1_after_130=after_130, result=result)


def case_reuse(sb):
    """R6: a remove with a lost response; the id is reused before reconciliation."""
    action = 'cc3x-reuse'
    run, ident = sb.enqueue()
    sb.held(run, action, 'own-legacy')
    original = sb.task(ident)['created_at']
    sb.mode(hold_reply=True)
    proc = sb.phase(run, 'retire-held', action, 'own-legacy', asynchronous=True)
    pid, born = sb.mark('sent', caller=proc)
    until(lambda: sb.state(ident) == 'Absent', 'remove effect', 30)
    sb.kill_emitter(pid, born)
    response = sb.h1_result(proc)
    expect(isinstance(response, dict) and (response.get('status'), response.get('reservation')) == ('unknown', 'held'),
           'R6: H1 did not keep the remove unknown', response=response)
    record = sb.phase_record(action, 'retire-held')
    folder = sb.folder(record)
    expect((folder / 'claim.json').exists() and not (folder / 'seal.json').exists(), 'R6: claim without seal',
           summary=sb.summary())
    reused = int(sb.cli('add', '-p', '-g', 'suites', '--', '/usr/bin/true').strip())
    if reused != ident:
        raise RuntimeError(f'Pueue did not reuse id {ident}: {reused}')
    created = sb.task(ident)['created_at']
    expect(created != original, 'R6: the reused id kept the identity of X', created=created)
    for _ in range(4):
        sb.tick()
        record, held = sb.phase_record(action, 'retire-held'), sb.reservation(action)
        # The original life D is alive: nothing attributes, credits or frees the remove.
        expect(held['open'] and held['uncertain'] and record['response']['status'] == 'unknown' and
               record['response']['reason'] in ('rpc_unresolved', 'evidence_missing') and 'attribution' not in record,
               'R6: a reused id settled the remove', summary=sb.summary())
    sb.kill_daemon()
    sb.settle(lambda: sb.phase_record(action, 'retire-held')['response']['reason'] == 'startup' and
              sb.reservation(action)['uncertain'] is False, 'R6: no S4 after the daemon ended')
    record, held = sb.phase_record(action, 'retire-held'), sb.reservation(action)
    expect(record['response']['status'] == 'unknown' and held['open'] and 'attribution' not in record,
           'R6: S4 closed or attributed the remove', summary=sb.summary())
    final = sb.phase(run, 'retire-held', action, 'own-legacy')  # H1 can only query its sent phase.
    expect(isinstance(final, dict) and (final.get('status'), final.get('reservation')) == ('unknown', 'held'),
           'R6: H1 projects the lost remove as retired', response=final)
    return dict(reused=reused == ident, h1_final=final)


def python_image():
    buffer = ctypes.create_string_buffer(4096)
    libproc = ctypes.CDLL('/usr/lib/libproc.dylib')
    if libproc.proc_pidpath(os.getpid(), buffer, 4096) <= 0:
        raise RuntimeError('proc_pidpath')
    return buffer.value.decode()


def start_double(sb):
    folder = sb.root / 'd'
    folder.mkdir(mode=0o700)
    argv = [str(folder / 'pueued'), '-I', '-B', str(SELF), '--double', str(folder), str(sb.secret)]
    for attempt in ('argv0', 'link'):
        if attempt == 'link':
            os.symlink(python_image(), str(folder / 'pueued'))
            proc = subprocess.Popen(argv, env=sb.env, cwd=str(sb.home))
        else:
            proc = subprocess.Popen(argv, executable=python_image(), env=sb.env, cwd=str(sb.home))
        sb.procs.append(proc)
        until(lambda: (folder / 'pueue.pid').exists() or proc.poll() is not None, 'double startup', 20)
        command = subprocess.run(['/bin/ps', '-p', str(proc.pid), '-o', 'comm='], capture_output=True,
                                 text=True, timeout=5).stdout.strip()
        emit('double', case=sb.name, attempt=attempt, comm=Path(command).name if command else None)
        if proc.poll() is None and command and Path(command).name == 'pueued':
            return folder
        proc.kill()
        proc.wait(timeout=10)
        for name in ('pueue.pid', 'shared_secret', f'pueue_{pwd.getpwuid(os.getuid()).pw_name}.socket'):
            if (folder / name).exists():
                (folder / name).unlink()
    raise RuntimeError('the double cannot carry the pueued name')


def case_greeting(sb):
    """A daemon that greets with another protocol never receives frame 3."""
    sb.setup(adopt=False)
    folder = start_double(sb)
    sb.adopt(folder / 'pueue.pid')
    run, ident = sb.enqueue()
    response = sb.phase(run, 'hold', 'cc3x-greeting')
    record, held = sb.phase_record('cc3x-greeting', 'hold'), sb.reservation('cc3x-greeting')
    if record is None and not_reached(response):
        raise NotReached('greeting: no delivery ' + json.dumps(response, sort_keys=True))
    expect(record is not None, 'greeting: the hold left no journal record', response=response)
    seal_path = sb.folder(record) / 'seal.json'
    if not_reached(response):
        # CC1's second passed first: the late seal and the double's bytes still decide.
        try:
            until(seal_path.exists, 'late greeting seal', 30)
        except TimeoutError:
            pass
    seal = json.loads(seal_path.read_text()) if seal_path.exists() else None
    after = [int(p.read_text()) for p in folder.glob('after-greeting-*')]
    if (not_reached(response) and after and not any(after) and seal is not None
            and (seal['outcome'], seal['reason']) == ('not-sent', 'unsupported')):
        raise NotReached('greeting: the rejection sealed after CC1 gave up ' + json.dumps(response, sort_keys=True))
    emit('greeting', case=sb.name, response=response, bytes_after_greeting=after)
    expect(isinstance(response, dict) and (response.get('status'), response.get('reason')) == ('rejected', 'unsupported'),
           'another greeting was not rejected as unsupported', response=response)
    expect(seal is not None and (seal['outcome'], seal['reason']) == ('not-sent', 'unsupported'),
           'seal is not not-sent/unsupported', seal=seal and seal['outcome'])
    expect(after and not any(after), 'the double received bytes after its greeting', after=after)
    expect(not held['open'], 'the rejected hold kept a reservation', summary=sb.summary())
    expect(sb.state(ident) == 'Queued', 'the real task changed', state=sb.state(ident))
    return dict(bytes_after_greeting=after)


def case_coordinated(sb):
    """Without `filtered`, every mutating phase of remote-run is unsupported."""
    run, ident = sb.enqueue()
    scoped = sb.client(dict(schema='pueue-client-control@1', op='capabilities', launcher='remote-run', ref=REF))
    expect(scoped['identity'] is None and scoped['reason'] == 'unsupported', 'coordinated scoped capabilities',
           reason=scoped['reason'])
    host = sb.h1(run, 'result = client_host()')
    expect(host is None, 'H1 negotiated a coordinated host', host=host)
    generation = authority_generation(sb)
    requests = [request('hold', 'cc3x-coord-1', identity(generation, ident, 'Queued')),
                request('cancel-no-payload', 'cc3x-coord-2', identity(generation, ident, 'Stashed')),
                request('signal', 'cc3x-coord-3', identity(generation, ident, 'Running'), signal_name='TERM'),
                request('retire-held', 'cc3x-coord-4', identity(generation, ident, 'Stashed'), 'own-legacy'),
                request('retire-interrupted', 'cc3x-coord-5', identity(generation, ident, 'Done'))]
    replies = {}
    for r in requests:
        reply = sb.client(r)
        replies[r['phase']] = (reply['status'], reply['reason'])
        expect((reply['status'], reply['reason']) == ('rejected', 'unsupported'), 'coordinated phase not unsupported',
               phase=r['phase'], reply=replies[r['phase']])
    _, held = sb.journal()
    expect(not held and not (sb.authority / 'client-rpc').exists(), 'coordinated phase left a reservation or RPC')
    expect(sb.state(ident) == 'Queued', 'coordinated phase changed the task', state=sb.state(ident))
    return dict(replies=replies)


RETAINED = 'Controlador coordinado: una RPC del cliente puede seguir en curso'


BUSY_UNSUPPORTED = 'El controlador coordinado no acredita esta corrida: unsupported'
BUSY_STOP = {(BUSY_UNSUPPORTED, None), ('Respuesta no confirmada del controlador coordinado', 'TimeoutExpired')}
# The two loads behind CC1's `unsupported` to a scoped capabilities (SEEN_HOOK):
# control.lock missed for its whole wait, or the bounded Pueue read of the
# observation past READ_SECONDS, which the adapter reports as evidence_missing.
LOCK_MISSED = [['lock', False]]


def read_deadline(entry):
    """The observation failed only because its bounded Pueue read ran out:
    Pueue.call's TimeoutError under the adapter's evidence_missing, or the
    CLI's own TimeoutExpired."""
    return (isinstance(entry, list) and len(entry) == 4 and entry[0] == 'observe'
            and (entry[1:] == ['Unavailable', 'evidence_missing', 'TimeoutError'] or entry[1] == 'TimeoutExpired'))


def refused_by_load(sent):
    """CC1 answered this capabilities unsupported only for one of those loads."""
    if sent is None or sent.get('reason') != 'unsupported':
        return False
    seen = sent.get('seen')
    return seen == LOCK_MISSED or (isinstance(seen, list) and len(seen) in (1, 2) and read_deadline(seen[-1])
                                   and seen[:-1] in ([], [['lock', True]]))


def read_capabilities(trace):
    """The capabilities CC1 received under `trace` (CC3X_CAP_TRACE), in
    arrival order, with its answer if any."""
    caps = []
    for recv in trace.glob('cap-*.recv'):
        sent = recv.with_suffix('.sent')
        caps.append(dict(scope=recv.stem.rsplit('-', 1)[1], at=float(recv.read_text()),
                         sent=json.loads(sent.read_text()) if sent.exists() else None))
    return sorted(caps, key=lambda cap: cap['at'])


def refusal(story, response, cap_trace, **evidence):
    """retention(), plus the load that CC1 gives a scoped capabilities as
    `unsupported`: H1's refusal, whose last scoped request under `cap_trace` CC1
    answered that way only for a missed control.lock or a Pueue read past
    its deadline (refused_by_load). Any other unsupported is evidence."""
    scoped = [cap for cap in read_capabilities(cap_trace) if cap['scope'] == 'scoped']
    if (isinstance(response, dict) and response.get('h1_error') == 'ControlUnconfirmed'
            and response.get('h1_message') == BUSY_UNSUPPORTED and response.get('h1_cause') is None
            and scoped and refused_by_load(scoped[-1]['sent'])):
        text = json.dumps(dict(response=response, capabilities=scoped, **evidence), sort_keys=True, default=str)
        return NotReached(f'{story}: scoped capabilities refused by load {text}')
    return retention(story, response, capabilities=scoped, **evidence)


def stop_story(sb, kill_runner, retained=False, busy=False, sync=False, race=False):
    """Own stop of a queued run with `filtered`.

    Every story requires the first hold `held`, the start `started` under the
    same action, the finish that closes the reservation, both 130s and no
    payload. The stop's exit is classified as soon as the stop ends, before
    the runner ends: 0; `race`, a 75 only when, at H1's decision point
    (client_recover_cancel), CC1 read for that attempt a task that Pueue
    still showed Running and PAO projected exactly that; or `start-retained`
    without an observer. Any other exit is an assertion. A `race` must later
    be closed by the story's closer.

    happy: the stop's first hold answer is `held` while `observe()` plays
    `remote-run wait`. stop-sync: the same stop, but the private CC1 answers
    the stop's start and scoped capabilities only once Pueue shows Done (at
    most SYNC_SECONDS), so the stop must verify the proof and exit 0; that is
    required as soon as the stop ends. stop-race: the same stop, but Pueue's
    shell keeps the task Running after the worker ended, so the stop must
    exit by the race with a faithful projection of Running. no-observer: the happy stop, but the
    start's frame 3 waits behind the emitter's gate while the runner is killed
    and reaped, so the worker can only begin after the observer is dead; then
    only CC2 ticks remain. stop-retained: the hold's reply is held back past
    CC1's second, so the stop keeps the copy with 75 for exactly that cause;
    after CC2 settles the hold, the user's second stop finishes the
    cancellation like the happy path. stop-busy: the run negotiates with the lock free, so
    it is coordinated. Its stop's `rack` read completes, and only then a hook
    of the private control.py copy takes control.lock past CC1's 3 s wait.
    The stop's own scoped capabilities, with H1's real 5 s client, waits and
    answers unsupported (or H1's deadline expires): the stop keeps the copy
    with 75 for that answer and nothing is mutated. Once the lock is free the
    user's second stop goes through CC1 like the happy path."""
    run = sb.new_run()
    sb.cli('pause', '-g', 'suites')
    runner = sb.runner(run, 'stop')
    ident = int((run / 'pueue.id').read_text())
    trace_path = sb.root / 'stop-trace.json'
    if retained:
        sb.mode(hold_reply=True)
    if kill_runner:
        # Only the start's emitter waits at its gate; the hold goes through.
        sb.mode(hold_send='cancel-no-payload')
    stops = []  # One capabilities trace folder per stop process.

    def stop_code(**hooks):
        """Every stop records what CC1 observed for its scoped capabilities,
        and how CC1 answered each capabilities, in its own folder."""
        stops.append(sb.hook / f'caps-{len(stops) + 1}')
        stops[-1].mkdir()
        hooks = dict(CC3X_OBSERVE=str(sb.hook), CC3X_CAP_TRACE=str(stops[-1]), **hooks)
        if sync:
            hooks['CC3X_DONE_BEFORE_VERIFY'] = '1'
        return (''.join("__import__('os').environ[%r] = %r\n" % item for item in hooks.items())
                + TRACED_STOP % str(trace_path))

    def capabilities():
        return read_capabilities(stops[-1])

    def withheld(story, response, **evidence):
        return refusal(story, response, stops[-1], **evidence)
    hooks = {}
    if busy:
        # A run that never negotiated takes `unsupported` as a run outside
        # coordination; only a negotiated (sticky) run keeps its copy for it.
        negotiated = sb.h1(run, 'result = client_host()')
        expect(isinstance(negotiated, str) and (run / 'pueue.client-host.json').exists(),
               'stop-busy: the run did not negotiate with the lock free', negotiated=negotiated)
        (sb.hook / 'lock-after-rack').touch()
        hooks = dict(CC3X_LOCK_AFTER_RACK=str(sb.hook))
    if race:
        # Pueue's shell keeps the task Running after its command ends until
        # the story removes this mark (Sandbox exit_hold).
        (sb.hook / 'exit-hold').touch()
    stopper = sb.h1(run, stop_code(**hooks), asynchronous=True)

    def ended():
        stopped = sb.h1_result(stopper, 10)
        return stopped, json.loads(trace_path.read_text()) if trace_path.exists() else []

    def first_phase(trace, phase):
        return next((entry for entry in trace if entry.get('phase') == phase), None)

    def raised(trace):
        return [(entry['raised'], entry['message']) for entry in trace if 'raised' in entry]
    def answer(trace, phase='hold'):
        """The stop's first answer for `phase`, in the terms not_reached() reads."""
        entry = next((e for e in trace if e.get('phase') == phase or 'raised' in e), None)
        if entry is not None and 'raised' in entry:
            return dict(h1_error=entry['raised'], h1_message=entry['message'], h1_cause=entry.get('cause'),
                        phase=entry.get('phase'))
        return entry
    first = None
    if busy:
        try:
            until(lambda: stopper.poll() is not None, 'busy stop exit', 90, assertion=True)
        finally:
            (sb.hook / 'lock-release').touch()
        stopped, trace = ended()
        held_path = sb.hook / 'lock-held'
        expect(held_path.exists() and (sb.hook / 'lock-after-rack.used').exists(),
               'stop-busy: the stop rack read did not complete before the lock was taken',
               stopped=stopped, trace=trace)
        locked_at = float(held_path.read_text())
        errors = [entry for entry in trace if 'raised' in entry]
        cause = errors and errors[0]
        waited = cause and round(cause['at'] - locked_at, 3)
        # The stop's own scoped capabilities, with H1's real 5 s: CC1 waits its
        # 3 s for the lock and answers unsupported, or H1's deadline expires.
        # Either way the 75 is that answer, by message and chained cause.
        expect(stopped.get('code') == 75 and stopped.get('raised') is None and errors
               and all((e['raised'], e['message'], e.get('cause')) == (cause['raised'], cause['message'],
                                                                      cause.get('cause')) for e in errors)
               and cause['raised'] == 'ControlUnconfirmed' and (cause['message'], cause.get('cause')) in BUSY_STOP,
               'stop-busy: the 75 is not the scoped capabilities refusal', stopped=stopped, trace=trace)
        expect(waited >= 3.0, 'stop-busy: the scoped capabilities did not wait for the lock', waited=waited,
               trace=trace)
        # Which capabilities caused it (H1 client_host): the global one answers
        # before the scoped one arrives, so the 75 is the scoped answer, or the
        # scoped request that CC1 had not answered when H1's deadline expired.
        caps = capabilities()
        after = [cap for cap in caps if cap['at'] >= locked_at]
        expect([cap['scope'] for cap in after] == ['global', 'scoped'] and after[0]['sent'] is not None
               and after[0]['sent']['at'] <= after[1]['at'],
               'stop-busy: after the lock, not the global and then the scoped capabilities',
               caps=caps, locked_at=locked_at)
        scoped = after[1]
        answered = scoped['sent'] if scoped['sent'] is not None and scoped['sent']['at'] <= cause['at'] else None
        if cause['message'] == BUSY_UNSUPPORTED:
            # CC1 missed the lock for its whole wait; it never observed.
            expect(answered is not None and answered['reason'] == 'unsupported'
                   and answered['seen'] == LOCK_MISSED and answered['at'] - locked_at >= 3.0,
                   'stop-busy: unsupported is not the scoped answer after its wait', scoped=scoped,
                   locked_at=locked_at, cause=cause)
        else:
            expect(answered is None, 'stop-busy: H1 timed out on a scoped capabilities that CC1 had answered',
                   scoped=scoped, cause=cause)
        actions, held = sb.journal()
        state = sb.state(ident)
        expect(not actions and not held and state == 'Queued', 'stop-busy: a stop without the lock mutated',
               summary=sb.summary(), task=state)
        intent_path = run / 'pueue.queued-intent.json'
        intent = json.loads(intent_path.read_text()) if intent_path.exists() else None
        # The first stop minted its action (pueue.stop.json) and kept it in the
        # queued intention, the only thing it leaves for the second stop.
        saved = run / 'pueue.stop.json'
        saved = json.loads(saved.read_text()) if saved.exists() else {}
        kept = (intent or {}).get('request') or {}
        expect(isinstance(intent, dict) and intent.get('task_id') == ident and kept.get('ref') == run.name
               and kept.get('action_id') and kept.get('action_id') == saved.get('action_id'),
               'stop-busy: the first stop did not keep its queued intention', intent=intent, saved=saved)
        first = dict(stop=75, cause=[cause['message'], cause.get('cause')], waited=waited, trace=trace,
                     intent=intent, capabilities=after)
        trace_path.unlink()
        # With the lock free, the negotiated run's second stop goes through CC1.
        stopper = sb.h1(run, stop_code(), asynchronous=True)
    if retained:
        until(lambda: any(sb.hook.glob('sent-*')) or stopper.poll() is not None, 'sent mark', 30)
        if not any(sb.hook.glob('sent-*')):
            # The stop exited before its hold reached the emitter: its trace says why.
            stopped, trace = ended()
            raise withheld('stop-retained: exit before the hold was sent', answer(trace),
                           stopped=stopped, trace=trace)
        until(lambda: stopper.poll() is not None, 'retained stop exit', 60, assertion=True)
        stopped, trace = ended()
        hold = first_phase(trace, 'hold')
        # The one 75 the battery accepts for a hold: its reply is still held back.
        expect(stopped.get('code') == 75 and hold is not None and
               (hold.get('status'), hold.get('reason'), hold.get('reservation')) == ('unknown', 'rpc_unresolved', 'held')
               and raised(trace) == [('ControlUnconfirmed', RETAINED)], 'stop-retained: 75 without its cause',
               stopped=stopped, trace=trace)
        first = dict(stop=75, hold=hold, raised=raised(trace))
        sb.open('reply-open')
        retained_action = next(a for (a, phase) in sb.journal()[0] if phase == 'hold')
        # Nothing resumes a kept copy by itself: CC2 settles the hold from its
        # seal, and only the user's second stop advances the cancellation.
        sb.settle(lambda: sb.phase_record(retained_action, 'hold')['response']['status'] == 'held',
                  'stop-retained: CC2 did not settle the retained hold')
        trace_path.unlink()
        stopper = sb.h1(run, stop_code(), asynchronous=True)
    # Only file checks while the stop holds its turn: the battery reads neither
    # the journal nor the queue until the acceptance exists.
    try:
        until(lambda: (run / 'pueue.cancel').exists() or stopper.poll() is not None, 'acceptance', 90)
    except TimeoutError:
        raise AssertionError('stop: no acceptance ' + json.dumps(sb.summary())) from None
    if not (run / 'pueue.cancel').exists():
        stopped, trace = ended()
        raise withheld('stop: exit before the acceptance', answer(trace), stopped=stopped, trace=trace)
    until(lambda: sb.state(ident) == 'Stashed', 'stash after the hold', 30, assertion=True)
    action = next((a for (a, phase) in sb.journal()[0] if phase == 'hold'), None)
    if busy and action is not None:
        # The second stop resumes the first stop's intention, under its action.
        kept = first['intent']['request']['action_id']
        expect(action == kept, 'stop-busy: the second stop held under another action', first=kept, held=action)
    if action is None:
        # A stash with no hold in the journal went around CC1.
        until(lambda: stopper.poll() is not None, 'stop exit without a hold', 60)
        stopped, trace = ended()
        scoped = [cap for cap in capabilities() if cap['scope'] == 'scoped']
        emit('stop-diagnosis', case=sb.name, stopped=stopped, trace=trace, summary=sb.summary(),
             runner_log=sb.command_log('run'), files=sorted(p.name for p in run.iterdir()), capabilities=scoped)
        if scoped and refused_by_load(scoped[-1]['sent']):
            # A run not yet sticky takes that unsupported as outside
            # coordination and keeps H1's pre-CC3 path (Hasito client_host).
            raise NotReached('stop: stashed around CC1 after a scoped capabilities refused by load '
                             + json.dumps(scoped, sort_keys=True))
        raise AssertionError('stop: the task was stashed without a coordinated hold')
    sb.cli('start', '-g', 'suites')
    if kill_runner:
        # The emitter claims after CC1 verified and saved the intent, and greets
        # before frame 3: from the hello mark on, a dead runner can no longer turn
        # the start into a rejection, and the start has not reached the daemon.
        until(lambda: any(sb.hook.glob('hello-*')) or stopper.poll() is not None, 'start hello mark', 60,
              assertion=True)
        if not any(sb.hook.glob('hello-*')):
            stopped, trace = ended()
            raise withheld('no-observer: exit before the start reached the emitter',
                           answer(trace, 'cancel-no-payload'), stopped=stopped, trace=trace)
        record = sb.phase_record(action, 'cancel-no-payload')
        expect(bool(record and record.get('process')) and (sb.folder(record) / 'claim.json').exists(),
               'no-observer: hello without the claim of the start', summary=sb.summary())
        runner.kill()
        runner.wait(timeout=10)
        # The observer is dead and reaped, and the worker has not begun.
        state = sb.state(ident)
        expect(state == 'Stashed' and not (run / 'payload-ran').exists() and
               sb.phase_record(action, 'finish') is None, 'no-observer: the worker began before the observer died',
               task=state, summary=sb.summary())
        sb.open('send-open')
    end = time.monotonic() + 120
    while stopper.poll() is None and time.monotonic() < end:
        if kill_runner:
            sb.tick()
        time.sleep(.3)
    expect(stopper.poll() is not None, 'stop did not finish', summary=sb.summary())
    stopped, trace = ended()
    code = stopped.get('code') if isinstance(stopped, dict) else None
    hold = first_phase(trace, 'hold')
    if hold is None or hold.get('status') != 'held':
        raise withheld('stop: first hold answer', hold, stopped=stopped, trace=trace)
    # The exit is classified as soon as the stop ends, before the runner ends
    # or anyone closes. H1's decision point (client_recover_cancel): its last
    # verdict in this stop, and what CC1 read from Pueue for the scoped
    # capabilities inside it.
    verdicts = [e for e in trace if 'recover' in e or 'recover_error' in e]
    verdict = verdicts[-1] if verdicts else None
    seen = None
    if verdict is not None:
        window = [json.loads(p.read_text()) for p in sb.hook.glob('obs-*.json')]
        window = sorted((s for s in window if s['ref'] == run.name and verdict['began'] <= s['at'] <= verdict['at']),
                        key=lambda s: s['at'])
        seen = window[-1] if window else None
    start_record = sb.phase_record(action, 'cancel-no-payload')
    attempt = ((start_record['response'].get('identity') or {}).get('attempt')
               if start_record and start_record.get('response') else None)
    # What CC1 read at H1's decision is this task and this attempt, and PAO
    # projected for H1 exactly what Pueue showed.
    identified = (seen is not None and seen['task_id'] == ident and attempt is not None
                  and seen['attempt'] == attempt)
    faithful = identified and seen['projected'] == seen['raw']
    starts = [e for e in trace if e.get('phase') == 'cancel-no-payload']
    last = trace[-1] if trace else {}
    start = first_phase(trace, 'cancel-no-payload')
    # Without an observer the stop may still own the start when the runner
    # dies; it keeps the copy with 75 only for that RPC, never for another cause.
    start_kept = (kill_runner and code == 75 and start is not None and
                  (start.get('status'), start.get('reason'), start.get('reservation')) ==
                  ('unknown', 'rpc_unresolved', 'held') and raised(trace) == [('ControlUnconfirmed', RETAINED)])
    if code == 0 and stopped.get('raised') is None and not raised(trace):
        exit_class = '0'
    elif (code == 75 and stopped.get('raised') is None and not raised(trace)
          and len(starts) == 2 and all(e.get('status') == 'started' for e in starts)
          and 'phase' not in last and (last.get('status'), last.get('error')) == ('unknown', None)
          and verdict is not None and verdict.get('recover') is False and faithful and seen['raw'] == 'Running'):
        # The worker finished inside the start's RPC, so the same cancel()
        # read the proof, and at H1's decision Pueue still showed it Running
        # while PAO projected exactly that. In a coordinated run only an
        # observer with a fresh Done publishes the terminal (confirm_cancel):
        # the stop keeps the copy, and the story's closer publishes the 130.
        exit_class = 'race'
    elif start_kept:
        exit_class = 'start-retained'
    else:
        exit_class = None
    scoped = [cap for cap in capabilities() if cap['scope'] == 'scoped']
    # After a mutation H1 rereads the identity (Hasito _queue_mutation); under
    # load CC1 may refuse that scoped capabilities with its proof. That stop
    # still owes the 130s and no payload before it counts as not-reached.
    refused = (exit_class is None and code == 75 and stopped.get('raised') is None
               and raised(trace) == [('ControlUnconfirmed', BUSY_UNSUPPORTED)]
               and all(e.get('cause') is None for e in trace if 'raised' in e)
               and bool(scoped) and refused_by_load(scoped[-1]['sent']))
    expired = sorted(p.name for p in sb.hook.glob('sync-expired-*'))
    emit('stop-exit', case=sb.name, stop=code, exit_class=exit_class, refused=refused, sync_expired=expired,
         verdict=verdict, seen=seen, attempt=attempt, raised=stopped.get('raised'), trace=trace,
         capabilities=scoped)
    # A story that did not reach its instant still owes an admitted exit, both
    # 130s and no payload; only then is it NotReached (end of the story).
    short = None
    if refused:
        short = 'stop: scoped capabilities refused by load after a mutation ' + json.dumps(
            dict(trace=trace, capabilities=scoped), sort_keys=True)
    evidence = dict(code=code, verdict=verdict, seen=seen, attempt=attempt, task_id=ident, trace=trace)
    if sync and not refused and code != 0 and expired:
        # The hook answered at its bound with Pueue still Running: the stop
        # could only exit by the race.
        expect(exit_class == 'race', 'stop-sync: the stop did not exit by the race after the hook bound',
               expired=expired, **evidence)
        short = 'stop-sync: Pueue still showed Running when the hook bound ran out ' + json.dumps(
            dict(expired=expired, trace=trace, seen=seen), sort_keys=True)
    elif sync and not refused:
        # With Done already shown at H1's decision, the stop verifies the
        # proof and publishes the terminal itself. One condition per assertion,
        # so a DEATH_POINT names the condition that failed.
        expect(identified, "stop-sync: no observation of this attempt at H1's decision", **evidence)
        expect(faithful, "stop-sync: PAO did not project what Pueue showed at H1's decision", **evidence)
        expect(seen['raw'] == 'Done' and verdict is not None and verdict.get('recover') is True
               and exit_class == '0', 'stop-sync: the stop did not verify the proof against Done', **evidence)
    if race:
        try:
            if not refused:
                # Pueue's shell keeps the task Running after H1's worker
                # exited, so the stop read the proof before Pueue showed Done.
                task = sb.state(ident)
                expect(task == 'Running' and bool(list(run.glob('pueue.client-completion-*.json'))),
                       'stop-race: the stop did not end while the finished worker was held Running', task=task)
                expect(identified, "stop-race: no observation of this attempt at H1's decision", **evidence)
                expect(faithful, "stop-race: PAO did not project what Pueue showed at H1's decision", **evidence)
                expect(seen['raw'] == 'Running' and verdict is not None and verdict.get('recover') is False,
                       'stop-race: H1 did not refuse the proof against Running', **evidence)
                expect(exit_class == 'race', 'stop-race: the stop did not exit by the race', **evidence)
        finally:
            (sb.hook / 'exit-hold').unlink()
    if not refused:
        expect(exit_class is not None, 'stop exit', code=code, stopped=stopped, trace=trace, verdict=verdict,
               seen=seen, attempt=attempt)
    try:
        until(lambda: sb.state(ident) in ('Done', 'Absent'), 'worker after stop', 60, assertion=True)
    except AssertionError:
        emit('stop-diagnosis', case=sb.name, stop=code, task=sb.state(ident), stopped=stopped, trace=trace,
             runner_log=sb.command_log('run'), summary=sb.summary(),
             files=sorted(p.name for p in run.iterdir()))
        raise
    result, ran = sb.result(ident), (run / 'payload-ran').exists()
    completion = [json.loads(p.read_text()) for p in run.glob('pueue.client-completion-*.json')]
    no_payload = any((v.get('kind'), v.get('no_payload'), v.get('exit')) == ('no-payload', True, 130)
                     for v in completion)

    def closed():
        start, finish = sb.phase_record(action, 'cancel-no-payload'), sb.phase_record(action, 'finish')
        return bool(start and start['response']['status'] == 'started' and finish and
                    finish['response']['status'] == 'finished' and not sb.reservation(action)['open'])
    runner_code = observed = None
    if not kill_runner:
        try:
            runner_code = runner.wait(timeout=120)
        except subprocess.TimeoutExpired:
            raise AssertionError('runner did not end after the stop ' + json.dumps(sb.summary())) from None
        observed = sb.h1(run, 'result = observe()')
    closer = ('cc2' if kill_runner else 'h1') if closed() else None
    if closer is None:
        sb.settle(closed, 'stop: CC2 did not close with finish')
        closer = 'cc2'
    if observed is None:
        observed = sb.h1(run, 'result = observe()')
    if exit_class == 'race':
        # The stop kept the copy, so the 130 is the story's closer's.
        expect(closer == ('cc2' if kill_runner else 'h1'), 'stop: the race was not closed by the story closer',
               closer=closer)
    emit('stop', case=sb.name, observer=not kill_runner, retained=retained, busy=busy, sync=sync, first=first,
         stop=code, exit_class=exit_class, hold=hold, verdict=verdict, seen=seen, attempt=attempt,
         raised=stopped.get('raised'), trace=trace, runner=runner_code, result=result, no_payload=no_payload,
         payload_ran=ran, closer=closer, observed=observed and observed.get('code'), capabilities=scoped,
         files=sorted(p.name for p in run.iterdir() if p.name.startswith('pueue.')))
    expect(runner_code == (None if kill_runner else 130), 'runner exit is not 130', code=runner_code)
    expect(isinstance(observed, dict) and observed.get('code') == 130, 'H1 code is not 130', observed=observed)
    # H1's 130 above is the run's; the worker's is Pueue's result, or its own
    # no-payload completion record when the finish already removed the task.
    expect(not ran and (result == {'Failed': 130} or result is None and no_payload),
           'the worker did not exit 130 without payload', result=result, ran=ran, no_payload=no_payload)
    if short:
        # Only now, with both 130s and no payload, the stop is a story that
        # did not reach its instant.
        raise NotReached(short)
    return dict(first_stop=first, stop=code, exit_class=exit_class, runner=runner_code, result=result,
                closer=closer)


def case_relay(sb):
    """A rapidas relay publishes pueue.tramo-<id>.json: the original leg is identity.

    relevar() writes the marker and then enqueues the successor under the same
    lock, in the runner process. The runner is stopped as soon as the marker
    exists, so it never binds the successor and the binding names the original leg."""
    sb.cli('pause', '-g', 'suites')
    run = sb.new_run('rapido', 30)
    runner = sb.runner(run, 'relay')
    ident = int((run / 'pueue.id').read_text())
    binding = (run / 'pueue.client.json').read_bytes()
    original = json.loads(binding)['identity']
    expect(isinstance(original, dict) and original.get('state') == 'Queued', 'relay: no accredited add binding',
           binding=json.loads(binding).get('schema'))
    expect(original['task_id'] == ident, 'relay: binding names another task', task=original['task_id'])
    marker = str(run / f'pueue.tramo-{ident}.json')
    end = time.monotonic() + 120
    while True:
        try:
            os.stat(marker)
            break
        except FileNotFoundError:
            if time.monotonic() > end:
                raise TimeoutError('relay marker') from None
            time.sleep(.001)
    os.kill(runner.pid, signal.SIGSTOP)
    try:
        if ((run / 'pueue.client.json').read_bytes() != binding or
                int((run / 'pueue.id').read_text()) != ident):
            raise NotReached('relay: the successor was bound before the runner stopped')
        scoped = sb.client(dict(schema='pueue-client-control@1', op='capabilities', launcher='remote-run', ref=REF))
        expect(scoped['identity'] is None and scoped['reason'] == 'identity', 'relay: original leg still accredited',
               reason=scoped['reason'], identity=scoped['identity'] is not None)
        reply = sb.client(request('hold', 'cc3x-relay', original))
        expect((reply['status'], reply['reason']) == ('rejected', 'identity'), 'relay: hold of the original leg',
               reply=(reply['status'], reply['reason']))
        expect(not sb.journal()[1], 'relay: the original leg got a reservation', summary=sb.summary())
    finally:
        os.kill(runner.pid, signal.SIGCONT)
    runner.kill()
    return dict(scoped=scoped['reason'], hold=reply['reason'], state=original['state'])


def case_unbound(sb):
    """The battery's own check of unbound(), with H1 and PAO unchanged: the
    private control.py copy makes H1's add ordinary, without a binding. Its
    `rack` read outlives H1's client deadline, which is load: enqueue is
    NotReached with H1's TimeoutExpired. It exits 1, which is not: enqueue is
    an AssertionError with H1's answer."""
    found = {}
    for ref, env, expected in (
            (REF, dict(CC3X_RACK_SLEEP='3', REMOTE_RUN_TEST_CLIENT_RPC_SECONDS='1'), NotReached),
            ('20000101-000000-aabbcd', dict(CC3X_RACK_FAIL='1'), AssertionError)):
        try:
            sb.enqueue(ref=ref, env=env)
        except (NotReached, AssertionError) as error:
            evidence = getattr(error, 'evidence', None)
            if expected is AssertionError and isinstance(error, NotReached):
                # The host's own load ran the failing read past its deadline.
                raise NotReached('unbound: the failing rack read met load ' + str(error)) from None
            expect(isinstance(error, expected) and evidence is not None, 'unbound: classified otherwise',
                   env=env, error=type(error).__name__, detail=str(error)[:600])
            found[expected.__name__] = evidence
        else:
            raise AssertionError('unbound: a story ran on a forced ordinary add ' + json.dumps(env))
    for name, cause in (('NotReached', 'TimeoutExpired'), ('AssertionError', 'CalledProcessError')):
        evidence = found[name]
        expect(not isinstance(evidence['response'], dict) or 'h1_error' not in evidence['response'],
               'unbound: H1 refused the ordinary add', evidence=evidence)
        expect(evidence['files']['pueue.client-add-host.json'] is None and evidence['files']['pueue.client.json'] is None,
               'unbound: the add was not ordinary', evidence=evidence)
        expect([(call.get('raised'), call.get('cause')) for call in evidence['hosts'] or []]
               == [('ControlUnconfirmed', cause)], 'unbound: H1 negotiated otherwise', evidence=evidence)
    return found


CASES = {
    'lost': (case_lost, 'm1'),
    'crash-closed': (lambda sb: crash_start(sb, True), 'm2a'),
    'crash-silent': (lambda sb: crash_start(sb, False), 'm2b'),
    'restart': (case_restart, 'm3'),
    'late-start': (late_start, 'm4'),
    'reuse': (case_reuse, 'm5'),
    'greeting': (case_greeting, 'm6'),
    'coordinated': (case_coordinated, 'm7'),
    'happy': (lambda sb: stop_story(sb, False), 'm8a'),
    'no-observer': (lambda sb: stop_story(sb, True), 'm8b'),
    'relay': (case_relay, 'm8c'),
    'stop-retained': (lambda sb: stop_story(sb, False, True), 'm8d'),
    'stop-busy': (lambda sb: stop_story(sb, False, busy=True), 'm8e'),
    'stop-sync': (lambda sb: stop_story(sb, False, sync=True), 'm8f'),
    'stop-race': (lambda sb: stop_story(sb, False, race=True), 'm8g'),
    'unbound': (case_unbound, None),
}
SHORT = {'lost': 'c1', 'crash-closed': 'c2a', 'crash-silent': 'c2b', 'restart': 'c3', 'late-start': 'c4',
         'reuse': 'c5', 'greeting': 'c6', 'coordinated': 'c7', 'happy': 'c8a', 'no-observer': 'c8b', 'relay': 'c8c',
         'stop-retained': 'c8d', 'stop-busy': 'c8e', 'stop-sync': 'c8f', 'stop-race': 'c8g', 'unbound': 'c9'}
ATTEMPTS = 3  # Per case or mutant: the first one and two retries.
RETRY = '.r'  # Retry label separator; no case or mutant label may contain it.


def retry_label(label, attempt):
    return label + RETRY + str(attempt) if attempt else label


def check_labels():
    """Every sandbox folder the battery can create has its own name: cases,
    mutants and their retries, E10's `lat` and its `e<NN>` repetitions.
    Sandbox still creates it without exist_ok, so a clash fails loudly."""
    bases = list(SHORT.values()) + list(MUTANTS)
    if any(RETRY in label for label in bases):
        raise RuntimeError('a case or mutant label contains the retry separator ' + repr(RETRY))
    labels = [retry_label(label, attempt) for label in bases for attempt in range(ATTEMPTS)] + ['lat']
    clashes = sorted({label for label in labels if labels.count(label) > 1 or re.fullmatch(r'e\d+', label)})
    if clashes:
        raise RuntimeError('sandbox labels clash: ' + ', '.join(clashes))


check_labels()
SETUP_BY_CASE = {'greeting': False}
CLEANUP_FAILURES = []  # A survivor fails the run, but never rewrites the case outcome.
ORDERS = []  # Effect applied first in each late start, 'Start' or 'Pause'; None when indistinct.
ENV_BY_CASE = {'relay': dict(REMOTE_RUN_TEST_TOPE_SECONDS='2'),
               'stop-busy': dict(REMOTE_RUN_TEST_CLIENT_RPC_SECONDS='5')}


def run_once(base, hasito, name, mutant=None, label=None):
    """passed, assertion, r3 or infrastructure. Cleanup always runs."""
    function, _ = CASES[name]
    label = label or mutant or SHORT[name]  # Short: the socket path must stay under 104 bytes.
    outcome, detail, sb = 'passed', None, None
    started = time.monotonic()
    try:
        sb = Sandbox(base, label, hasito, filtered=name != 'coordinated', mutant=mutant,
                     extra_env=ENV_BY_CASE.get(name), exit_hold=name == 'stop-race')
        if SETUP_BY_CASE.get(name, True):
            sb.setup()
        detail = function(sb)
        # A composed CLI call without the case's --config fails the case as infrastructure.
        detail = dict(story=detail, cli=sb.cli_calls())
    except R3Contradiction as error:
        outcome, detail = 'r3', str(error)[:900]
    except AssertionError as error:
        outcome, detail = 'assertion', str(error)[:900]
        if mutant in DEATH_POINT and not str(error).startswith(DEATH_POINT[mutant]):
            outcome = 'off-point'
    except NotReached as error:
        outcome, detail = 'not-reached', str(error)  # The whole answer that kept the story short.
    except Exception as error:
        outcome, detail = 'infrastructure', type(error).__name__ + ': ' + str(error)[:600]
        traceback.print_exc(limit=4)
    finally:
        cleanup = None
        try:
            if sb is not None:
                sb.cleanup()
        except Exception as error:
            cleanup = type(error).__name__ + ': ' + str(error)[:300]
    emit('case', case=name, label=label, mutant=mutant, outcome=outcome, seconds=round(time.monotonic() - started, 1),
         detail=detail, cleanup=cleanup, load=[round(x, 2) for x in os.getloadavg()])
    if cleanup is not None:
        CLEANUP_FAILURES.append(label)
    return outcome


def run_case(base, hasito, name, mutant=None, attempts=ATTEMPTS):
    """A case that a loaded host kept from reaching its instant runs again, in a
    fresh sandbox, and so does a mutant that died off its DEATH_POINT. Every
    attempt is reported; only the last one counts."""
    label = mutant or SHORT[name]
    for attempt in range(attempts):
        outcome = run_once(base, hasito, name, mutant, retry_label(label, attempt))
        if outcome not in ('not-reached', 'off-point'):
            break
    return outcome


def e10(base, hasito, samples, reps, hold_kill=False):
    sb = Sandbox(base, 'lat', hasito)
    try:
        sb.setup()
        result = subprocess.run([PYTHON, '-I', '-B', str(SELF), '--drive', 'latency', str(sb.root), str(samples),
                                 *(['hold-kill'] if hold_kill else [])],
                                env=sb.env, cwd=str(sb.home), timeout=1800)
        if result.returncode:
            raise RuntimeError(f'latency driver rc={result.returncode}')
        calls = sb.calls.read_text().splitlines() if sb.calls.exists() else []
        if not calls or any('--config' in line.split('\t', 2)[-1].split() for line in calls):
            raise RuntimeError('E10: PAO did not reach Pueue through the wrapper alone')
        emit('cli', label='lat', pao=len(calls))
    finally:
        try:
            sb.cleanup()
        except Exception as error:
            emit('cleanup', label='lat', detail=type(error).__name__ + ': ' + str(error)[:300])
            CLEANUP_FAILURES.append('lat')
    # A repetition that did not observe R3's precondition is reported and
    # replaced, up to fifteen times: its start was never delivered (not-reached),
    # or it passed but the daemon log does not order the two effects
    # (indistinct). Only a repetition that passed with a credited order counts.
    outcomes = []
    for index in range(reps + 15):
        if sum(o not in ('not-reached', 'indistinct') for o in outcomes) == reps:
            break
        before = len(ORDERS)
        outcome = run_once(base, hasito, 'late-start', label=f'e{index:02d}')
        if outcome == 'passed' and (len(ORDERS) == before or ORDERS[-1] is None):
            outcome = 'indistinct'
            emit('e10-indistinct', label=f'e{index:02d}')
        outcomes.append(outcome)
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--run-private', action='store_true', required=True)
    parser.add_argument('--hasito', type=Path, required=True, help='archived Hasito scripts/mini tree')
    parser.add_argument('--arboles', type=Path, required=True, help='commit and tree ids of both archives')
    parser.add_argument('--only', action='append', choices=sorted(CASES) + ['e10'],
                        help='e10 runs the latency sample and the late-start repetitions (case late-start)')
    parser.add_argument('--no-mutants', action='store_true')
    parser.add_argument('--samples', type=int, default=50)
    parser.add_argument('--reps', type=int, default=20)
    parser.add_argument('--diagnostic', action='store_true',
                        help='allows --samples < 50, --reps < 20 or --hold-kill-sample')
    parser.add_argument('--hold-kill-sample', action='store_true',
                        help='E10 stops before signalling its first Running sample, for an external cut')
    args = parser.parse_args()
    if sys.platform != 'darwin':
        raise SystemExit('Darwin only')
    if Path('/etc/pueue/pueue.yml').exists():
        raise SystemExit('/etc/pueue/pueue.yml would precede the private configuration')
    reduced = args.samples < 50 or args.reps < 20 or args.hold_kill_sample
    if reduced and not args.diagnostic:
        parser.error('--samples < 50, --reps < 20 or --hold-kill-sample need --diagnostic')
    # Only the whole battery, at full size, can print `passed`: any other run is
    # a diagnostic that exits 4 even when everything it ran passed.
    partial = reduced or bool(args.only) or args.no_mutants
    # remote-run cuts a payload with killpg(TERM): unwind so every case cleans up.
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit(143)))
    hasito = args.hasito.resolve()
    verify_trees(PACKAGE, hasito, args.arboles)
    base = Path.cwd() / 'o'
    base.mkdir(mode=0o700)
    selected = set(args.only or ['e10', *CASES])
    failures = []
    # E10 is the precondition of X: it runs first, and a contradiction of R3 stops the run.
    if 'e10' in selected:
        selected.add('late-start')
        outcomes = e10(base, hasito, args.samples, args.reps, args.hold_kill_sample)
        counted = [o for o in outcomes if o not in ('not-reached', 'indistinct')]
        credited = [first for first in ORDERS if first is not None]
        emit('E10', reps=len(counted), attempts=len(outcomes),
             orders=dict(credited=len(credited), uncredited=len(ORDERS) - len(credited),
                         start_first=credited.count('Start'), pause_first=credited.count('Pause')),
             **{k: outcomes.count(k) for k in ('passed', 'assertion', 'r3', 'infrastructure', 'not-reached',
                                               'indistinct')})
        if 'r3' in outcomes:
            emit('RESULT', status='BLOCKED', reason='E10 contradicts R3')
            return 3
        # Every counted repetition passed with a credited order: `reps` orders of effects.
        if len(counted) != args.reps or counted.count('passed') != args.reps:
            failures.append('e10')
    for name in CASES:
        if name not in selected or name == 'late-start' and 'e10' in selected:
            continue
        if run_case(base, hasito, name) != 'passed':
            failures.append(name)
    if not args.no_mutants:
        for mutant, (name, *_rest) in MUTANTS.items():
            if name not in selected:
                continue
            outcome = run_case(base, hasito, name, mutant)
            killed = outcome in ('assertion', 'r3')
            emit('mutant', mutant=mutant, case=name, killed=killed, outcome=outcome)
            if not killed:
                failures.append(mutant)
    failures += ['cleanup:' + label for label in CLEANUP_FAILURES]
    if failures:
        emit('RESULT', status='failed', failures=failures)
        return 1
    if partial:
        emit('RESULT', status='diagnostic', samples=args.samples, reps=args.reps, only=args.only,
             mutants=not args.no_mutants)
        return 4
    emit('RESULT', status='passed', failures=[])
    return 0


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise RuntimeError('mutation anchor is not unique: ' + old.strip()[:60])
    return text.replace(old, new)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--drive']:
        kind, root = sys.argv[2], sys.argv[3]
        sys.exit(drive_reconcile(root) if kind == 'reconcile' else
                 drive_latency(root, int(sys.argv[4]), sys.argv[5:] == ['hold-kill']))
    if sys.argv[1:2] == ['--double']:
        sys.exit(drive_double(sys.argv[2], sys.argv[3]))
    sys.exit(main())
