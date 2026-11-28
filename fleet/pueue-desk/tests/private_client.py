"""CC3 integration on Darwin, inside an authorized remote-run mirror."""
import argparse
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import statistics
import struct
import subprocess
import sys
import time

PACKAGE = Path(__file__).resolve().parents[1]
DRIVER = Path(__file__).resolve()
REF = '20000101-000000-aabbcc'
ACTION = 'private-cancel'
GROUP = 'suites'


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def emit(event, **fields):
    print(json.dumps(dict(event=event, **fields), sort_keys=True), flush=True)


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    path.write_text(json.dumps(value) + '\n')
    path.chmod(0o600)


def clock():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def until(predicate, explanation, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = predicate()
        if result:
            return result
        time.sleep(.01)
    raise TimeoutError(explanation)


def frame(socket_, rpc):
    header = rpc.receive(socket_, 8)
    return header + rpc.receive(socket_, struct.unpack('>Q', header)[0])


def hook_environment(root):
    path = root / 'instrument.json'
    return read(path) if path.exists() else {}


def emitter_main(path, args):
    root = Path(args[0]).parent.parent.parent.parent
    rpc = load(path)
    instrument = hook_environment(root)
    original_receive, original_publish = rpc.receive, rpc.publish
    calls = 0

    def receive(connection, size, wait=None):
        nonlocal calls
        calls += 1
        if calls == 3 and instrument.get('fault'):
            (root / 'sent').touch()
            until((root / 'reply-open').exists, 'reply gate', 25)
        result = original_receive(connection, size, wait)
        if calls == 2 and instrument.get('fault'):
            (root / 'hello').touch()
            until((root / 'send-open').exists, 'frame 3 gate', 25)
        return result

    def publish(directory, name, value, *extras):
        original_publish(directory, name, value, *extras)
        if name == 'seal.json':
            (directory / 'stamp').write_text(str(clock()))

    rpc.receive, rpc.publish = receive, publish
    return rpc.main([str(path), *args])


class Gate:
    def __init__(self, stream, authority):
        self.stream, self.authority = stream, authority
        self.dispatch = None

    @property
    def closed(self):
        return self.stream.closed

    def write(self, content):
        self.dispatch = content.decode('ascii')
        return self.stream.write(content)

    def close(self):
        opened = clock()
        loadavg = os.getloadavg()
        self.stream.close()
        if self.dispatch:
            write(self.authority / 'client-rpc' / self.dispatch / 'gate', dict(ns=opened, load=loadavg))


def controller(root, module_path):
    """Install only the private CLI path, profile and timing/fault observers."""
    module = load(module_path)
    instrument = hook_environment(root)
    original_init = module.Pueue.__init__
    original_spawn = subprocess.Popen
    birth = module.priority_helper().birth

    def pueue_init(self, binary=None, env=None, cwd=None):
        original_init(self, root / 'bin/pueue', env=env, cwd=cwd)

    def spawn(argv, *args, **kwargs):
        if not isinstance(argv, list) or len(argv) != 7 or Path(argv[3]).name != 'client_rpc.py':
            return original_spawn(argv, *args, **kwargs)
        authority = Path(argv[4])
        assert authority.is_relative_to(root) and Path(argv[5]).is_relative_to(root)
        assert Path(argv[6]).is_relative_to(root)
        child = original_spawn([*argv[:3], str(DRIVER), '--emitter', *argv[3:]], *args, **kwargs)
        child.stdin = Gate(child.stdin, authority)
        born = birth(child.pid)
        write(root / f'emitter-{child.pid}.json', dict(pid=child.pid, birth=born))
        return child

    module.Pueue.__init__ = pueue_init
    if instrument.get('profile') == 'filtered':
        module.MiniControl.client_exclusion = 'filtered'
    if instrument.get('version_socket'):
        endpoint = module.MiniControl.rpc_endpoint

        def version_endpoint(self, state):
            return Path(instrument['version_socket']), endpoint(self, state)[1]

        module.MiniControl.rpc_endpoint = version_endpoint
    subprocess.Popen = spawn
    try:
        if sys.argv[1:] == ['private-reconcile']:
            p = module.Pueue(env=dict(HOME=str(Path.home()), PATH='/usr/bin:/bin', LANG='C'), cwd=Path.home())
            engine = module.MiniControl(p, authority_dir(Path.home()), host='mini')
            return 0 if engine.reconcile_clients() >= 0 else 1
        return module.main()
    finally:
        subprocess.Popen = original_spawn


def authority_dir(home):
    return home / '.local/state/pao/pueue-mini'


class Private:
    def __init__(self, root, hasito):
        self.root, self.home, self.hasito = root, root / 'h', hasito
        self.authority = authority_dir(self.home)
        self.runs = self.home / 'remote-run/runs'
        self.library = self.home / '.local/lib/pao-pueue-mini'
        self.config, self.data, self.pid_file = root / 'c.json', root / 'd', root / 'p'
        self.sock = root / ('pueue_' + __import__('pwd').getpwuid(os.getuid()).pw_name + '.socket')
        assert len(os.fsencode(self.sock)) < 104, 'Darwin UNIX socket path'
        self.secret = self.data / 'shared_secret'
        self.children = []
        self.daemon = None
        self.binary = shutil.which('pueue')
        self.daemon_binary = shutil.which('pueued')
        if not self.binary or not self.daemon_binary:
            raise RuntimeError('stock pueue and pueued are required')
        for folder in (root / 'bin', self.library, self.data, self.runs, self.authority):
            folder.mkdir(mode=0o700, parents=True)
        self.env = dict(HOME=str(self.home), PATH=str(root / 'bin') + ':/usr/bin:/bin',
                        LANG='C', TMPDIR=str(root))
        write(self.config, dict(client=dict(show_confirmation_questions=False), daemon=dict(
            compress_state_file=False, pause_group_on_failure=False, pause_all_on_failure=False),
            shared=dict(pueue_directory=str(self.data), runtime_directory=str(root),
                        unix_socket_path=str(self.sock), pid_path=str(self.pid_file),
                        use_unix_socket=True, shared_secret_path=str(self.secret),
                        alias_file=str(self.data / 'aliases.yml'))))
        cli = root / 'bin/pueue'
        cli.write_text('#!/bin/sh\nexec ' + shlex.join([self.binary, '--config', str(self.config)]) + ' "$@"\n')
        cli.chmod(0o700)
        for name in ('control.py', 'client_actions.py', 'client_contract.py', 'client_rpc.py',
                     'client_remote_run.py', 'editor_prioridad.py'):
            shutil.copyfile(PACKAGE / name, self.library / ('controller.py' if name == 'control.py' else name))
        self.controller = self.library / 'control.py'
        self.controller.write_text(f'import runpy, sys\nfrom pathlib import Path\n'
                                   f'm = runpy.run_path({str(DRIVER)!r})\n'
                                   f'sys.exit(m["controller"](Path({str(root)!r}), '
                                   f'Path({str(self.library / "controller.py")!r})))\n')
        self.hook(profile='filtered')
        producer = hashlib.sha256((hasito / 'pueue.py').read_bytes()).hexdigest()
        write(self.authority / 'remote-run-adapter.json', dict(schema='remote-run-adapter@1',
              root=str(self.runs), artifacts=[dict(producer=producer, worker='remote-run-no-payload@1')]))
        self.rpc = load(self.library / 'client_rpc.py')
        self.birth = self.rpc._load('editor_prioridad.py').birth
        self.log = (root / 'daemon.log').open('ab')

    def hook(self, **fields):
        write(self.root / 'instrument.json', dict(hook_environment(self.root), **fields))

    def cli(self, *args, check=True, cwd=None):
        return subprocess.run([self.binary, '--config', str(self.config), *map(str, args)],
                              cwd=cwd or self.root, env=self.env, capture_output=True, text=True,
                              timeout=5, check=check)

    def status(self):
        return json.loads(self.cli('status', '--json').stdout)

    def task(self, ident):
        return self.status()['tasks'].get(str(ident))

    def state(self, ident):
        task = self.task(ident)
        if task is None:
            return 'Absent'
        status = task['status']
        return next(iter(status)) if isinstance(status, dict) else status

    def connect(self):
        connection = socket.socket(socket.AF_UNIX)
        connection.settimeout(5)
        try:
            connection.connect(str(self.sock))
            assert self.rpc.peer_pid(connection) == self.daemon.pid, 'wrong daemon peer'
            connection.sendall(self.rpc.frame(self.secret.read_bytes()))
            self.rpc.c.pueue_greeting(frame(connection, self.rpc))
            return connection
        except BaseException:
            connection.close()
            raise

    def boot(self, adopt=True):
        for binary, name in ((self.binary, 'pueue'), (self.daemon_binary, 'pueued')):
            version = subprocess.check_output([binary, '--config', str(self.config), '--version'],
                                              env=self.env, cwd=self.root, text=True, timeout=5).strip()
            assert version == name + ' 4.0.4', version
        self.daemon = subprocess.Popen([self.daemon_binary, '--config', str(self.config), '-v'],
                                       cwd=self.root, env=self.env, stdout=self.log, stderr=self.log)

        def ready():
            if self.daemon.poll() is not None:
                raise RuntimeError(f'daemon exited {self.daemon.returncode}')
            try:
                with self.connect():
                    return self.pid_file.read_text().strip() == str(self.daemon.pid)
            except (FileNotFoundError, ConnectionRefusedError):
                return False

        until(ready, 'private daemon startup')
        if adopt:
            self.cli('group', 'add', GROUP, '--parallel', 3)
            self.cli('group', 'add', 'rapidas', '--parallel', 3)
            self.control('adoptar', '--host', 'mini', '--pid-file', self.pid_file)

    def control(self, *args, body=None):
        result = subprocess.run([sys.executable, '-I', str(self.controller), *map(str, args)],
                                env=self.env, cwd=self.root, input=json.dumps(body), text=True,
                                capture_output=True, timeout=12, check=False)
        if result.returncode:
            raise RuntimeError(f'controller {args[0]} rc={result.returncode}: {result.stderr}')
        return json.loads(result.stdout) if result.stdout else None

    def command(self, run, op, *args, **options):
        return subprocess.Popen([sys.executable, '-I', str(run / 'pueue.py'), op, *args],
                                cwd=run, env=self.env, **options)

    def h1(self, run, expression, *args, asynchronous=False):
        # Call H1 phase entry points without prebuilding H1 evidence.
        source = ('import json, runpy, sys\n'
                  'm = runpy.run_path("pueue.py")\n'
                  'op, *args = sys.argv[1:]\n'
                  'result = eval(op, dict(m, args=args))\n'
                  'print(json.dumps(result))\n')
        proc = subprocess.Popen([sys.executable, '-I', '-c', source, expression, *args],
                                cwd=run, env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.children.append(proc)
        return proc if asynchronous else self.result(proc)

    @staticmethod
    def result(proc):
        output, err = proc.communicate(timeout=12)
        if proc.returncode:
            raise RuntimeError(f'Hasito phase rc={proc.returncode}: {err}')
        return json.loads(output.splitlines()[-1])

    def new_run(self, group=GROUP, start_runner=False):
        self.cli('pause', '-g', group)
        run = self.runs / REF
        run.mkdir(mode=0o700)
        for name in ('pueue.py', 'resource_admission.py'):
            shutil.copyfile(self.hasito / name, run / name)
        (run / 'meta').write_text('mirror=remote-run/work/test\n')
        (run / 'carril').write_text('rapido\n' if group == 'rapidas' else 'normal\n')
        (run / 'cmd.sh').write_text('#!/bin/sh\n: > payload-ran\n')
        if start_runner:
            proc = self.command(run, 'run', stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.children.append(proc)
        else:
            proc = None
            self.h1(run, 'encolar(args[0])', group)
        until((run / 'pueue.client-current.json').exists, 'original H1 add')
        return run, int((run / 'pueue.id').read_text()), proc

    def stop_daemon(self, signum=signal.SIGKILL):
        if self.daemon is not None and self.daemon.poll() is None:
            self.daemon.send_signal(signum)
            self.daemon.wait(timeout=5)

    def stop_emitter(self, pid):
        evidence = read(self.root / f'emitter-{pid}.json')
        if evidence['birth'] is not None and self.birth(pid) == evidence['birth']:
            os.kill(pid, signal.SIGKILL)

    def cleanup(self):
        for proc in self.children:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)
        # Terminate any synthetic workers that survived an assertion in the case.
        if self.daemon is not None and self.daemon.poll() is None:
            self.daemon.send_signal(signal.SIGCONT)
            try:
                state = self.status()
                for ident in state['tasks']:
                    self.cli('kill', '-s', 'SIGKILL', ident, check=False)
                self.stop_daemon(signal.SIGTERM)
            finally:
                self.stop_daemon()
        for path in self.root.glob('emitter-*.json'):
            self.stop_emitter(read(path)['pid'])
        self.log.close()


@contextmanager
def private(root, hasito):
    daemon = Private(root, hasito)
    try:
        daemon.boot()
        yield daemon
    finally:
        daemon.cleanup()


def h1_phase(d, run, op, mode='rack-queued', asynchronous=False):
    return d.h1(run, 'coordinated_mutation(args[0], dict(ref=Path.cwd().name, action_id=args[1]), args[2])',
                op, ACTION, mode, asynchronous=asynchronous)


def accept(d, run, ident):
    return d.h1(run, """accept_cancel(dict(ref=Path.cwd().name, action_id=args[0], origin='rack-panel'),
                sync_attempt(task_record(args[1])), 'queued')""", ACTION, str(ident))


def held_run(d, **options):
    run, ident, observer = d.new_run(**options)
    response = h1_phase(d, run, 'hold')
    assert response['status'] == 'held', response
    return run, ident, observer


def phase(d, run, name):
    return d.h1(run, 'client_phase(dict(ref=Path.cwd().name, action_id=args[0]), args[1])', ACTION, name)


def pause_frame(d, group):
    """Capture a Pause request from the pinned stock CLI, keeping auth private."""
    path = d.root / 'capture'
    config = read(d.config)
    config['shared']['unix_socket_path'] = str(path)
    capture_config = d.root / 'capture.json'
    write(capture_config, config)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen()
        listener.settimeout(5)
        cli = subprocess.Popen([d.binary, '--config', str(capture_config), 'pause', '-g', group],
                               env=d.env, cwd=d.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        d.children.append(cli)
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(5)
            assert frame(connection, d.rpc)[8:] == d.secret.read_bytes(), 'pause client auth'
            connection.sendall(d.rpc.frame(d.rpc.c.PUEUE_PROTOCOL.encode()))
            request = frame(connection, d.rpc)
            connection.sendall(d.rpc.frame(d.rpc.encode({'Success': 'Captured pause'})))
        assert cli.wait(timeout=5) == 0
    return request


def late_start(d, previous_pause_frame=None):
    run, ident, _ = held_run(d)
    accept(d, run, ident)
    d.cli('start', '-g', GROUP)
    pause = previous_pause_frame or pause_frame(d, GROUP)
    d.hook(fault='late')
    with d.connect() as second:
        started = h1_phase(d, run, 'cancel-no-payload', asynchronous=True)
        until((d.root / 'hello').exists, 'start after greeting')
        d.daemon.send_signal(signal.SIGSTOP)
        (d.root / 'send-open').touch()
        until((d.root / 'sent').exists, 'start frame 3 written')
        response = d.result(started)
        assert (response['status'], response['reason'], response['reservation']) == (
            'unknown', 'rpc_unresolved', 'held'), response

        # The first message is in the kernel buffer. Queue Pause with its own
        # authenticated connection and let the daemon choose the handler order.
        second.sendall(pause)
        (d.root / 'reply-open').touch()
        d.daemon.send_signal(signal.SIGCONT)
        assert d.rpc.reply_class(frame(second, d.rpc)[8:]) == 'success', 'pause reply'
        at_pause_reply = d.state(ident)
    until(lambda: d.state(ident) == 'Done' or (run / 'payload-ran').exists(), 'worker after late start')
    assert not (run / 'payload-ran').exists(), 'R3: payload ran after a late start'
    result = d.task(ident)['status']['Done']['result']
    assert result == {'Failed': 130}, ('R3: expected worker exit 130', result)
    completion = read(next(run.glob('pueue.client-completion-*.json')))
    assert (completion['kind'], completion['no_payload'], completion['exit']) == ('no-payload', True, 130), completion
    assert d.status()['groups'][GROUP]['status'] == 'Paused', 'group did not stay paused'
    emit('late-start', state_at_pause_reply=at_pause_reply, result=result,
         loaded=(run / 'payload-ran').exists(), load=os.getloadavg())
    return pause


def latency(d):
    """Measure the real CC1 gate and on-disk seal for each stock RPC verb."""
    module = load(d.library / 'controller.py')
    client = module.client_module()
    pueue = module.Pueue(d.root / 'bin/pueue', env=d.env, cwd=d.root)
    engine = module.MiniControl(pueue, d.authority, host='mini')
    actions = client.ClientActions(engine, birth=d.birth, exclusion='filtered')
    state = actions.authority()
    generation = hashlib.sha256(state['generation'].encode()).hexdigest()
    life = actions.daemon_life(state, generation)
    verbs = dict(hold=('stash', 'Queued'), **{
        'cancel-no-payload': ('start', 'Stashed'),
        'signal-manual:TERM': ('kill:SigTerm', 'Running'),
        'retire-interrupted': ('remove', 'Done'),
    })
    for phase_name, (verb, status) in verbs.items():
        samples = []
        for index in range(50):
            if status in ('Queued', 'Stashed'):
                d.cli('pause', '-g', GROUP)
            cmd = '/bin/sleep 60' if status == 'Running' else '/usr/bin/true'
            options = ['--stashed'] if status == 'Stashed' else []
            ident = int(d.cli('add', '-p', '-g', GROUP if status in ('Queued', 'Stashed') else 'default',
                              *options, '--', cmd).stdout.strip())
            task = until(lambda: d.task(ident) if d.state(ident) == status else None, status)
            stamp = '2000-01-01T00:00:00.000000Z'
            identity = dict(generation=generation, task_id=ident, created_at=stamp, fingerprint='a'*64,
                            attempt=stamp, state=status, enqueued_at=None, started_at=None, enqueue_at=None)
            if status in ('Queued', 'Running', 'Done'):
                identity['enqueued_at'] = stamp
            if status in ('Running', 'Done'):
                identity['started_at'] = stamp
            op = phase_name.partition(':')[0]
            request = dict(schema=client.c.SCHEMA, op=op, phase=phase_name, launcher='remote-run',
                           ref=REF, action_id=f'latency-{index:03d}-{op}', mode='own',
                           expected=identity, acceptance=None, proof=None)
            if op == 'cancel-no-payload':
                accepted = dict(action_id=request['action_id'], attempt=stamp, accepted_at=stamp, origin=None)
                request['acceptance'] = dict(accepted, receipt=client.digest(accepted))
            if ':' in phase_name:
                request['signal'] = 'TERM'
            record = dict(request=request, digest=client.digest(request))
            record['response'] = actions.reply(request, 'unknown', 'rpc_unresolved', held=True)
            # Observe the same physical pipe and emitter publication as the CLI.
            # The sample uses isolated tasks, so it needs no H1 evidence adapter.
            original = subprocess.Popen

            def spawn(argv, *args, **kwargs):
                if len(argv) == 7 and Path(argv[3]).name == 'client_rpc.py':
                    child = original([*argv[:3], str(DRIVER), '--emitter', *argv[3:]], *args, **kwargs)
                    child.stdin = Gate(child.stdin, d.authority)
                    d.children.append(child)
                    return child
                return original(argv, *args, **kwargs)

            subprocess.Popen = spawn
            try:
                actions.deliver(record, GROUP, identity, life, (), state)
            finally:
                subprocess.Popen = original
            folder = d.authority / 'client-rpc' / record['process']['dispatch']
            until((folder / 'stamp').exists, 'seal timestamp')
            gate = read(folder / 'gate')
            seal = read(folder / 'seal.json')
            assert (seal['outcome'], seal['reply']) == ('replied', 'success'), (verb, seal)
            ms = (int((folder / 'stamp').read_text()) - gate['ns']) / 1e6
            samples.append(ms)
            emit('seal', verb=verb, ms=round(ms, 3), load=gate['load'])
            if verb != 'remove':
                if verb != 'stash':
                    until(lambda: d.state(ident) == 'Done', 'sample worker exit')
                d.cli('remove', ident)
        values = sorted(samples)
        emit('seal-summary', verb=verb, count=len(values), min_ms=round(values[0], 3),
             median_ms=round(statistics.median(values), 3), p95_ms=round(values[47], 3),
             max_ms=round(values[-1], 3), over_1000ms=sum(x > 1000 for x in values))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-private', action='store_true', required=True)
    parser.add_argument('--hasito', type=Path, required=True, help='Archived Hasito source tree')
    parser.add_argument('--pao-sha', required=True)
    parser.add_argument('--pao-tree', required=True)
    parser.add_argument('--hasito-sha', required=True)
    parser.add_argument('--hasito-tree', required=True)
    parser.add_argument('--e10-only', action='store_true')
    args = parser.parse_args()
    assert sys.platform == 'darwin', 'Darwin required'
    ident = (Path.cwd() / '.remote-run.lock').read_text().strip()
    assert re.fullmatch(r'[0-9]{8}-[0-9]{6}-[0-9a-f]{6}', ident), 'remote-run mirror required'
    assert args.hasito.resolve().is_relative_to(Path.cwd()), 'Hasito archive must be inside the mirror'
    root = Path.home() / 'remote-run/runs' / ident / 'x'
    root.mkdir(mode=0o700)
    for value in (args.pao_sha, args.pao_tree, args.hasito_sha, args.hasito_tree):
        assert re.fullmatch(r'[0-9a-f]{40}', value), 'commit and tree IDs required'
    emit('trees', pao=args.pao_sha, pao_tree=args.pao_tree,
         hasito=args.hasito_sha, hasito_tree=args.hasito_tree)
    hasito = args.hasito.resolve() / 'scripts/mini'
    with private(root / 'l', hasito) as d:
        latency(d)
    pause = None
    for index in range(20):
        with private(root / f'e{index:02d}', hasito) as d:
            pause = late_start(d, pause)
    emit('E10', status='passed', late_starts=20)
    return 0


if __name__ == '__main__':
    if sys.argv[1:2] == ['--emitter']:
        sys.exit(emitter_main(Path(sys.argv[2]), sys.argv[3:]))
    sys.exit(main())
