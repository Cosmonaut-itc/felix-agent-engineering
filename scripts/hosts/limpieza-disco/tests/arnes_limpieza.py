"""Arnés compartido: sólo la regla 1, HOME temporal, nunca ~/remote-run real.

La costura de df existe únicamente en la copia temporal creada aquí. Para
comparar con main: LIMPIEZA_TEST_SOURCE=/ruta/a/git-archive-origin-main.
"""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest


REPO = Path(__file__).resolve().parents[4]
SOURCE = Path(os.environ.get('LIMPIEZA_TEST_SOURCE', REPO))
HOSTS = SOURCE / 'scripts/hosts'
spec = importlib.util.spec_from_file_location('inventario_emergencia', HOSTS / 'inventario/inventario.py')
inv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inv)


class ArnesLimpieza(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        self.rr = self.home / 'remote-run'
        (self.rr / 'work').mkdir(parents=True)
        (self.rr / 'runs').mkdir()
        self.rr.chmod(0o700)
        (self.rr / 'work').chmod(0o700)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.now = time.time()
        self.config = {'free': [39], 'cwd': 'ok', 'hook': ''}
        self.executable('lsof', '''#!/usr/bin/python3 -B
import json, os, subprocess, sys
from pathlib import Path
root = Path(os.environ['HARNESS'])
c = json.loads((root / 'config.json').read_text())
args = sys.argv[1:]
with (root / 'lsof.calls').open('a') as f:
    f.write(json.dumps(args) + '\\n')
if args == ['-a', '-d', 'cwd', '-Fn']:
    if c['cwd'] == 'fail':
        sys.exit(2)
    if c['cwd'] == 'warning':
        print('captura parcial', file=sys.stderr)
    if c['cwd'] == 'empty':
        sys.exit(0)
    if c['cwd'] == 'malformed':
        print('p123\\nnno-verificable')
        sys.exit(0)
    if 'cwd_records' in c:
        print(c['cwd_records'].replace('$FIXTURE', str(root)))
        sys.exit(0)
    if 'pid' in c:
        r = subprocess.run(['/usr/sbin/lsof', '-a', '-p', str(c['pid']), '-d', 'cwd', '-Fn'],
                           capture_output=True, text=True)
        print(r.stdout, end='')
        print(r.stderr, end='', file=sys.stderr)
        sys.exit(r.returncode)
    print('p123\\nfcwd\\nn' + c.get('cwd_path', str(root)))
elif '+D' in args:
    if c['hook'] == 'lock':
        (Path(args[-1]) / '.remote-run.lock').write_text('nuevo')
    sys.exit(1)  # la nueva capa cwd debe vetar incluso si +D no lo detecta
else:
    if c.get('uso_falla'):
        sys.exit(2)
    if c.get('uso_real'):
        seleccion = ['-d', 'cwd'] if '-d' in args else []
        os.execv('/usr/sbin/lsof', ['lsof', '-a', '-p', str(c['pid'])] + seleccion + ['-Fn'])
    print('p123\\nn' + str(root))
''')
        self.executable('ps', '''#!/usr/bin/python3 -B
import json, os, sys
from pathlib import Path
if sys.argv[1] == '-axww':
    root = Path(os.environ['HARNESS'])
    c = json.loads((root / 'config.json').read_text())
    if 'ps_instalador_ajeno' in c:
        comando = c['ps_instalador_ajeno']
        if sys.argv[3] == 'uid=,command=':
            comando = str(os.stat(Path(os.environ['HOME']) / 'remote-run').st_uid + 1) + ' ' + comando
        print(comando)
    elif 'ps_instalador' in c:
        import subprocess
        r = subprocess.run(['/bin/ps', '-p', str(c['ps_instalador']), '-ww', '-o', sys.argv[3]],
                           capture_output=True)
        (root / 'ps.instalador').write_bytes(r.stdout)
        sys.stdout.buffer.write(r.stdout)
        sys.stderr.buffer.write(r.stderr)
        sys.exit(r.returncode)
    sys.exit(0)
if sys.argv[1] in ('-U', '-ax'):
    root = Path(os.environ['HARNESS'])
    c = json.loads((root / 'config.json').read_text())
    p = root / 'ps.index'
    i = int(p.read_text()) if p.exists() else 0
    p.write_text(str(i + 1))
    snapshots = c.get('ps_snapshots', [str(c.get('pid', 123)) + ' S'])
    propio = os.stat(Path(os.environ['HOME']) / 'remote-run').st_uid
    # Filas "pid estado" son del uid propio; "pid uid estado" fijan el uid.
    # ps -U lista además las filas de ps_ruid_propio (uid real propio, uid
    # efectivo ajeno), como hace ps con el login de Terminal.app.
    for linea in snapshots[min(i, len(snapshots) - 1)].split('\\n'):
        campos = linea.split()
        if sys.argv[1] == '-ax':
            print(campos[0], propio, campos[1]) if len(campos) == 2 else print(linea)
        elif len(campos) == 3 and campos[1].lstrip('-').isdigit():
            if int(campos[1]) == propio or campos[0] in c.get('ps_ruid_propio', []):
                print(campos[0], campos[2])
        else:
            print(linea)
    sys.exit(c.get('ps_rc', 0))
os.execv('/bin/ps', ['ps'] + sys.argv[1:])
''')
        self.executable('find', '''#!/usr/bin/python3 -B
import json, os, subprocess, sys
from pathlib import Path
root = Path(os.environ['HARNESS'])
c = json.loads((root / 'config.json').read_text())
r = subprocess.run(['/usr/bin/find'] + sys.argv[1:])
hook = c['hook']
if sys.argv[1].startswith('./') and hook.startswith('run-'):
    home = Path(os.environ['HOME'])
    state = home / 'Library/Application Support/limpieza-disco'
    marca = next(state.glob('MARCA.*')).stat().st_mtime_ns
    run = home / 'remote-run/runs/nueva'
    if hook == 'run-inventariada-mtime':
        os.utime(run, ns=(marca + 2_000_000_000,) * 2)
    elif not run.exists():
        provisional = root / 'publicando'
        provisional.mkdir()
        if hook in ('run-mirror', 'run-mirror-viejo'):
            (provisional / 'meta').write_text('mirror=remote-run/work/copia\\ncmd=true\\n')
        elif hook == 'run-meta-invalido-viejo':
            (provisional / 'meta').write_text('cmd=true\\n')
        fecha = marca + (-2 if hook.endswith('-viejo') else 2) * 1_000_000_000
        os.utime(provisional, ns=(fecha,) * 2)
        provisional.rename(run)
sys.exit(r.returncode)
''')
        self.executable('stat', '''#!/usr/bin/python3 -B
import json, os, sys, time
from pathlib import Path
c = json.loads((Path(os.environ['HARNESS']) / 'config.json').read_text())
if sys.argv[1:3] == ['-f', '%m']:
    if c['hook'] == 'mtime':
        os.utime(sys.argv[3], None)
os.execv('/usr/bin/stat', ['stat'] + sys.argv[1:])
''')
        # Regla temporal hasta SEN-7602: la fila de Pueue sale de un falso, nunca del real.
        self.executable('pueue', '''#!/usr/bin/python3 -B
import json, os, sys
from pathlib import Path
c = json.loads((Path(os.environ['HARNESS']) / 'config.json').read_text())
if c.get('pueue_rc'):
    sys.exit(c['pueue_rc'])
print(c.get('pueue', '{"tasks": {}}'))
''')
        (self.root / 'free.py').write_text('''import json, os
from pathlib import Path
root = Path(os.environ['HARNESS'])
p = root / 'free.index'
i = int(p.read_text()) if p.exists() else 0
values = json.loads((root / 'config.json').read_text())['free']
p.write_text(str(i + 1))
print(values[min(i, len(values) - 1)])
''')
        script = (HOSTS / 'limpieza-disco/limpieza-disco.sh').read_text()
        script = script.split('# 3. remote-run/runs:', 1)[0]
        script = script.replace(
            'export PATH="$HOME/.bun/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"',
            'export PATH=' + shlex.quote(str(self.bin)) + ':/usr/bin:/bin:/usr/sbin:/sbin')
        script = script.replace('/opt/homebrew/bin/pueue', str(self.bin / 'pueue'))
        old_free = "libre_gb() { df -g /System/Volumes/Data | awk 'NR==2{print $4}'; }"
        self.assertIn(old_free, script)
        script = script.replace(old_free, 'libre_gb() { /usr/bin/python3 -B "$HARNESS/free.py"; }')
        script += '\nprintf "HARNESS_UMBRALES=%s,%s,%s,%s\\n" "$EMERG" "$PYTEST_MIN" "$CODEX_MIN" "$CLAUDE_MIN"\n'
        self.script = self.root / 'regla1.sh'
        self.script.write_text(script)
        shutil.copyfile(HOSTS / 'inventario/inventario.py', self.root / 'pao-inventario.py')

    def executable(self, name, text):
        p = self.bin / name
        p.write_text(text)
        p.chmod(0o755)

    def edad(self, p, horas):
        os.utime(p, (self.now - horas * 3600,) * 2)

    def copia(self, name='copia', horas=7):
        p = self.rr / 'work' / name
        p.mkdir()
        (p / 'dato').write_bytes(b'x' * 8192)
        self.edad(p / 'dato', horas)
        self.edad(p, horas)
        return p

    def ejecutar(self, dry=True, rc=0, stderr_esperado=False):
        (self.root / 'config.json').write_text(json.dumps(self.config))
        result = subprocess.run(['bash', str(self.script)] + (['--dry-run'] if dry else []),
                                env=dict(os.environ, HOME=str(self.home), HARNESS=str(self.root)),
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, rc, result.stdout + result.stderr)
        if not stderr_esperado:
            self.assertEqual(result.stderr, '', result.stderr)
        self.log = result.stdout
        self.seleccion = [line.split(' (', 1)[0].rsplit('/work/', 1)[1]
                          for line in self.log.splitlines() if '[dry-run] borraría ' in line]
        return self.seleccion

    def tamanos_simulados(self, tamanos):
        # Sólo la copia temporal: nunca asignar decenas de GB para probar el freno.
        with (self.root / 'pao-inventario.py').open('a') as f:
            f.write('\n\ndef tamano(ruta):\n    return ' + repr(tamanos) + '[ruta.name]\n')
