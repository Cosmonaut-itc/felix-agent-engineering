"""Pasadas completas de temporales.py sobre una raíz, una casa, git y sqlite propios. Se mira el disco y el registro."""
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest

GUION = Path(__file__).resolve().parents[1] / 'temporales.py'
GIT = shutil.which('git')
# El ctime no se puede envejecer: se adelanta el reloj de la pasada.
ARRANQUE = """
import importlib.util, os, sys, time
spec = importlib.util.spec_from_file_location('temporales', sys.argv[1])
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)
t.RAIZ = sys.argv[2]
real, salto = time.time, float(sys.argv[3]) * 3600
time.time = lambda: real() + salto
# `vencido` acaba el plazo de la pasada en cuanto aparece.
cronometro, vencido = time.monotonic, os.path.join(os.environ['HOME'], 'vencido')
time.monotonic = lambda: cronometro() + 3600 * os.path.exists(vencido)
os.nice = lambda n: 0
os.getloadavg = lambda: (float(os.environ.get('PRUEBA_CARGA', 0)),) * 3
if 'PRUEBA_UID' in os.environ: os.getuid = lambda: int(os.environ['PRUEBA_UID'])
sys.exit(t.main())
"""


class Base(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.base = Path(temporal.name).resolve()
        self.raiz, self.casa, self.falsos = self.base / 'raiz', self.base / 'casa', self.base / 'falsos'
        self.estado = self.casa / '.local/state/pao/temporales'
        self.encargos = self.casa / '.claude/encargos'
        self.hilos = self.casa / '.t3/userdata/statev2.sqlite'
        for carpeta in (self.raiz, self.falsos, self.estado, self.encargos,
                        self.casa / '.claude/orchestrate', self.hilos.parent):
            carpeta.mkdir(parents=True)
        (self.estado / 'protegidos.txt').write_text('# de esta máquina\npt-fijo*\n')
        self.env = dict(HOME=str(self.casa), PATH=f"{self.falsos}:{os.environ['PATH']}", GIT_CONFIG_NOSYSTEM='1',
                        GIT_AUTHOR_NAME='p', GIT_AUTHOR_EMAIL='p@example.com',
                        GIT_COMMITTER_NAME='p', GIT_COMMITTER_EMAIL='p@example.com')
        base = sqlite3.connect(self.hilos)
        base.execute('create table orchestration_v2_projection_threads (thread_id text, payload_json text)')
        for tabla in ('messages', 'turn_items'):
            base.execute(f'create table orchestration_v2_projection_{tabla} (thread_id text, payload_json text)')
        base.commit()
        base.close()
        self.hilo('abierto')
        self.pueue()
        self.docker('')
        self.origen = self.base / 'origen.git'
        self.git('init', '-q', '--bare', '-b', 'main', self.origen)
        self.nuestro = self.clon(self.casa / 'VSCODE/nuestro')
        self.escribir(self.nuestro / 'scripts/a.py', 'print(1)\n')
        self.git('-C', self.nuestro, 'add', '.')
        self.git('-C', self.nuestro, 'commit', '-qm', 'a')
        self.git('-C', self.nuestro, 'push', '-q', 'origin', 'HEAD:main')

    def git(self, *args):
        subprocess.run([GIT, *map(str, args)], env=self.env, check=True, capture_output=True)

    def clon(self, destino):
        self.git('clone', '-q', self.origen, destino)
        return destino

    def escribir(self, ruta, texto='x'):
        ruta = self.raiz / ruta
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(texto)
        return ruta

    def queda(self, nombre):
        return os.path.lexists(self.raiz / nombre)

    def hilo(self, hilo, archivado=None):
        base = sqlite3.connect(self.hilos)
        base.execute('insert into orchestration_v2_projection_threads values (?,?)',
                     (hilo, json.dumps({'updatedAt': '1', 'archivedAt': archivado, 'deletedAt': None})))
        base.commit()
        base.close()

    def mensaje(self, texto, hilo='abierto', tabla='messages'):
        base = sqlite3.connect(self.hilos)
        base.execute(f'insert into orchestration_v2_projection_{tabla} values (?,?)', (hilo, json.dumps({'text': texto})))
        base.commit()
        base.close()

    def pueue(self, *tareas, salida=0):
        """Cada tarea es (grupo, estado), con las dos formas que da Pueue 4: texto u objeto."""
        dato = {'tasks': {str(i): {'group': g, 'status': e if e == 'Queued' else {e: {}}} for i, (g, e) in enumerate(tareas)}}
        falso = self.falsos / 'pueue'
        falso.write_text(f"#!/bin/sh\ncat <<'E'\n{json.dumps(dato)}\nE\nexit {salida}\n")
        falso.chmod(0o755)

    def docker(self, montaje, ps='', inspect=''):
        """`ps` e `inspect` son el error con que contesta cada orden, si falla."""
        falso = self.falsos / 'docker'
        falso.write_text('#!/bin/sh\nfalla() { [ -z "$1" ] || { echo "$1" >&2; exit 1; }; }\n'
                         f'[ "$*" = "ps -q" ] && {{ falla "{ps}"; echo c1; }}\n'
                         f'[ "$1 $4" = "inspect c1" ] && {{ falla "{inspect}"; echo "{montaje}"; }}\nexit 0\n')
        falso.chmod(0o755)

    def encender(self):
        (self.estado / 'encendido').touch()

    def pasar(self, horas=25, codigo=0, **env):
        r = subprocess.run([sys.executable, '-I', '-B', '-c', ARRANQUE, str(GUION), str(self.raiz), str(horas)],
                           env={**self.env, **env}, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, codigo, r.stderr + str(self.registro()))

    def registro(self, accion=None):
        ruta = self.estado / 'registro.tsv'
        lineas = [l.split('\t') for l in ruta.read_text().splitlines()] if ruta.exists() else []
        return [l[3] or l[4] for l in lineas if l[1] == accion] if accion else lineas

    def motivos(self):
        lineas = (self.estado / 'ultima.tsv').read_text().splitlines()
        return {nombre: motivo for motivo, _, nombre in (l.split('\t') for l in lineas)}

    def git_falso(self, patron, despues):
        """Hace `despues` justo después de que la pasada consulte el estado de una copia que case con `patron`."""
        falso = self.falsos / 'git'
        falso.write_text(f'#!/bin/sh\n"{GIT}" "$@"\nr=$?\n'
                         f'case "$2 $*" in {patron}" "*" status "*) {despues} ;; esac\nexit $r\n')
        falso.chmod(0o755)


@unittest.skipUnless(sys.platform == 'darwin', 'corre en la Mini: depende de su lsof y de /private/tmp')
class Plazos(Base):
    def test_ensayo_propone_una_sola_vez_y_no_borra(self):
        self.escribir('pt-carpeta/a')
        self.escribir('pt-suelto')
        for _ in range(3):
            self.pasar()
        self.assertTrue(self.queda('pt-carpeta/a') and self.queda('pt-suelto'))
        self.assertEqual(sorted(self.registro('borraría')), ['pt-carpeta', 'pt-suelto'])
        self.assertEqual(self.registro('borrada'), [])

    def test_encendido_borra_lo_viejo_y_deja_lo_reciente(self):
        self.encender()
        self.escribir('pt-viejo/a')
        self.escribir('pt-suelto')
        hondo = self.escribir('pt-hondo/b/c/d/nuevo')
        reciente = hondo.stat().st_mtime + 47 * 3600
        os.utime(hondo, (reciente, reciente))
        self.pasar(48)
        self.assertFalse(self.queda('pt-viejo') or self.queda('pt-suelto'))
        self.assertTrue(self.queda('pt-hondo/b/c/d/nuevo'))
        self.assertEqual(sorted(self.registro('borrada')), ['pt-suelto', 'pt-viejo'])

    def test_basta_un_ctime_reciente(self):
        self.encender()
        extraido = self.escribir('pt-extraido/a')
        for ruta in (extraido, extraido.parent):
            os.utime(ruta, (0, 0))
        self.pasar(0)
        self.assertTrue(self.queda('pt-extraido/a'))
        self.pasar(25)
        self.assertFalse(self.queda('pt-extraido'))

    def test_lo_nombrado_aguanta_72_horas(self):
        self.encender()
        # Un enlace a carpeta necesita que su destino exista, con la forma /tmp/<nombre>.
        destino = tempfile.TemporaryDirectory(prefix='pt-enlace-', dir='/private/tmp')
        self.addCleanup(destino.cleanup)
        enlazado = os.path.basename(destino.name)
        os.symlink('/tmp/' + enlazado, self.encargos / 'enlace')
        pegados = ['pt-tras-color', 'pt-tras-opcion', 'pt-doble-barra']
        self.mensaje('\x1b[36m/tmp/pt-tras-color\x1b[0m')
        self.mensaje('tar -C/tmp/pt-tras-opcion y /tmp//pt-doble-barra')
        nombrados = pegados + ['pt-en-mensaje', 'pt-en-turno', 'pt-en-encargo', 'pt-en-la-frontera', enlazado]
        # Al inicio de una línea: en el JSON queda como \n/tmp/.
        self.mensaje('Mira:\n/tmp/pt-en-mensaje/x y sigue.')
        self.mensaje('salida en /private/tmp/pt-en-turno.', tabla='turn_items')
        (self.encargos / 'brief.md').write_text('Trabaja en `/tmp/pt-en-encargo`.\n')
        # Los archivos se leen de 1 MiB en 1 MiB: este nombre queda partido entre dos trozos.
        (self.encargos / 'largo.log').write_text(' ' * (2**20 - 9) + '/tmp/pt-en-la-frontera')
        self.hilo('cerrado', archivado='2026-01-01')
        self.mensaje('/tmp/pt-de-archivado', hilo='cerrado')
        (self.casa / '.claude/orchestrate/units.tsv').write_text('/tmp/pt-en-programa')
        nombrados.append('pt-en-programa')
        for nombre in nombrados + ['pt-de-archivado']:
            self.escribir(nombre + '/a')
        self.pasar(71)
        self.assertEqual([n for n in nombrados if self.queda(n)], nombrados)
        self.assertFalse(self.queda('pt-de-archivado'))
        for nombre in nombrados:
            self.assertEqual(self.motivos()[nombre], 'lo nombra un hilo abierto o un encargo')
        self.pasar(73)
        self.assertEqual([n for n in nombrados if self.queda(n)], [])


@unittest.skipUnless(sys.platform == 'darwin', 'corre en la Mini: depende de su lsof y de /private/tmp')
class SeQuedan(Base):
    def test_en_uso(self):
        self.encender()
        abierto = open(self.escribir('pt-abierto/a'))
        self.addCleanup(abierto.close)
        self.escribir('pt-orden/a')
        proceso = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(120)', '/tmp/pt-orden/a'])
        self.addCleanup(proceso.wait)
        self.addCleanup(proceso.kill)
        self.escribir('pt-libre/a')
        self.pasar()
        self.assertTrue(self.queda('pt-abierto/a') and self.queda('pt-orden/a'))
        self.assertFalse(self.queda('pt-libre'))
        self.assertEqual(self.motivos(), {'pt-abierto': 'en uso', 'pt-orden': 'en uso', 'pt-libre': 'borrada'})

    def test_montado_en_un_contenedor_en_marcha(self):
        self.encender()
        self.escribir('pt-montado/datos/a')
        self.escribir('pt-libre/a')
        self.escribir('pt-por-enlace/a')
        os.symlink(self.raiz / 'pt-por-enlace', self.base / 'atajo')
        self.docker(f"{self.raiz / 'pt-montado/datos'}\n{self.base / 'atajo'}")
        self.pasar()
        self.assertEqual(self.motivos(), {'pt-montado': 'en uso', 'pt-por-enlace': 'en uso', 'pt-libre': 'borrada'})
        self.assertTrue(self.queda('pt-montado/datos/a'))

    def test_sockets_creados_por_un_enlace(self):
        # La ruta de un socket cabe en 104 bytes: la raíz va directo en /private/tmp.
        with tempfile.TemporaryDirectory(dir='/private/tmp') as corta:
            self.raiz = Path(corta) / 'raiz'
            self.encender()
            for nombre in ('pt-tmp', 'pt-enlace', 'pt-libre'):
                self.escribir(nombre + '/a')
            (Path(corta) / 'l').symlink_to(self.raiz)
            with socket.socket(socket.AF_UNIX) as uno, socket.socket(socket.AF_UNIX) as otro:
                uno.bind(str(self.raiz / 'pt-tmp/s').replace('/private/tmp/', '/tmp/', 1))
                otro.bind(corta + '/l/pt-enlace/s')
                self.pasar()
            self.assertEqual(self.motivos(), {'pt-tmp': 'en uso', 'pt-enlace': 'en uso', 'pt-libre': 'borrada'})

    def test_git(self):
        self.encender()
        sucio = self.clon(self.raiz / 'pt-sucio')
        (sucio / 'scripts/a.py').write_text('print(2)\n')
        oculto = self.clon(self.raiz / 'pt-sin-seguimiento')
        self.git('-C', oculto, 'config', 'status.showUntrackedFiles', 'no')
        (oculto / 'nuevo.py').write_text('print(3)\n')
        commits = self.clon(self.raiz / 'pt-commits')
        self.git('-C', commits, 'commit', '-qm', 'local', '--allow-empty')
        stash = self.clon(self.raiz / 'pt-stash')
        (stash / 'scripts/a.py').write_text('print(4)\n')
        self.git('-C', stash, 'stash')
        self.git('clone', '-q', '--bare', self.origen, self.raiz / 'pt-bare')
        self.git('clone', '-q', self.raiz / 'pt-bare', self.raiz / 'pt-origen-temporal')
        self.git('clone', '-q', f"file://{self.raiz / 'pt-bare'}", self.raiz / 'pt-origen-temporal-url')
        reflog = self.clon(self.raiz / 'pt-reflog')
        self.git('-C', reflog, 'commit', '-qm', 'local', '--allow-empty')
        self.git('-C', reflog, 'reset', '-q', '--hard', 'origin/main')
        self.git('-C', self.nuestro, 'worktree', 'add', '-q', '--detach', self.raiz / 'pt-worktree')
        compartido = self.clon(self.raiz / 'pt-con-copias')
        self.git('-C', compartido, 'worktree', 'add', '-q', '--detach', self.base / 'fuera')
        self.escribir('pt-codigo/copia/scripts/a.py', 'print("sólo aquí")\n')
        self.escribir('pt-codigo-igual/scripts/a.py', 'print(1)\n')
        self.clon(self.raiz / 'pt-limpio')
        ido = self.base / 'ido.git'
        self.git('clone', '-q', '--bare', self.origen, ido)
        self.git('clone', '-q', ido, self.raiz / 'pt-origen-ido')
        shutil.rmtree(ido)
        self.pasar()
        esperados = {
            'pt-sucio': 'Git: cambios sin guardar',
            'pt-sin-seguimiento': 'Git: cambios sin guardar',
            'pt-commits': 'Git: commits que su origen no tiene',
            'pt-stash': 'Git: commits que su origen no tiene',
            'pt-reflog': 'Git: commits que su origen no tiene',
            'pt-bare': 'Git: commits que su origen no tiene',
            'pt-origen-temporal': 'Git: su origen también es temporal',
            'pt-origen-temporal-url': 'Git: su origen también es temporal',
            'pt-origen-ido': 'Git: su origen ya no existe',
            'pt-worktree': 'Git: worktree de otro repositorio',
            'pt-con-copias': 'Git: otras copias dependen de ella',
            'pt-codigo': 'copia nuestra con algo que Git no tiene: pt-codigo/copia/scripts/a.py',
            'pt-codigo-igual': 'borrada',
            'pt-limpio': 'borrada',
        }
        motivos = self.motivos()
        self.assertEqual({n: motivos[n] for n in esperados}, esperados)
        for nombre, motivo in esperados.items():
            self.assertEqual(self.queda(nombre), motivo != 'borrada', nombre)

    def test_codigo_suelto_de_un_clon_a_cualquiera_de_las_profundidades(self):
        self.encender()
        for i, donde in enumerate(('.t3/projects/p', '.t3/projects/grupo/p', 'VSCODE/GRUPO/p', '.local/share/personal-agent-orchestration')):
            otro = self.casa / donde
            self.git('init', '-q', otro)
            self.escribir(otro / f'src{i}/a.py', f'print({i}, "nuestro")\n')
            self.git('-C', otro, 'add', '.')
            self.escribir(f'pt-{i}/src{i}/a.py', 'print("sólo aquí")\n')
            self.escribir(f'pt-igual-{i}/src{i}/a.py', f'print({i}, "nuestro")\n')
        self.pasar()
        self.assertEqual(self.motivos(), {**{f'pt-{i}': f'copia nuestra con algo que Git no tiene: pt-{i}/src{i}/a.py' for i in range(4)},
                                          **{f'pt-igual-{i}': 'borrada' for i in range(4)}})

    def test_codigo_suelto_en_la_raiz_del_repositorio_o_de_tmp(self):
        self.encender()
        self.escribir(self.nuestro / 'package.json', '{}')
        self.git('-C', self.nuestro, 'add', '.')
        self.git('-C', self.nuestro, 'commit', '-qm', 'b')
        self.escribir('scripts/a.py', 'print("sólo aquí")\n')
        self.escribir('pt-raiz/copia/scripts/a.py', 'print(1)\n')
        self.escribir('pt-raiz/copia/package.json', '{"a": 1}')
        self.escribir('pt-otra-cosa/package.json', '{"b": 1}')
        self.pasar()
        self.assertEqual(self.motivos(), {'scripts': 'copia nuestra con algo que Git no tiene: scripts/a.py',
                                          'pt-raiz': 'copia nuestra con algo que Git no tiene: pt-raiz/copia/package.json',
                                          'pt-otra-cosa': 'borrada'})

    def test_codigo_nuevo_o_sin_el_principio_de_su_ruta_en_una_copia_nuestra(self):
        self.encender()
        largo = 'print("un archivo nuestro")\n' * 20
        self.escribir(self.nuestro / 'packages/caja/caja/calculo.py', largo)
        self.escribir(self.nuestro / 'packages/caja/caja/semana.py', largo + '1')
        self.escribir(self.nuestro / 'packages/caja/caja/corto.py', '1\n')
        self.git('-C', self.nuestro, 'add', '.')
        self.git('-C', self.nuestro, 'commit', '-qm', 'b')
        self.escribir('pt-nuevo/head/scripts/a.py', 'print(1)\n')
        self.escribir('pt-nuevo/head/scripts/otra/nuevo.py', 'print("sólo aquí")\n')
        self.escribir('pt-paquete/caja/calculo.py', largo)
        self.escribir('pt-paquete/caja/semana.py', largo + 'sólo aquí')
        self.escribir('pt-paquete-igual/caja/calculo.py', largo)
        self.escribir('pt-ajeno/caja/corto.py', '1\n')
        self.escribir('pt-ajeno/otro.py', 'print("de otro proyecto")\n')
        self.pasar()
        self.assertEqual(self.motivos(), {
            'pt-nuevo': 'copia nuestra con algo que Git no tiene: pt-nuevo/head/scripts/otra/nuevo.py',
            'pt-paquete': 'copia nuestra con algo que Git no tiene: pt-paquete/caja/semana.py',
            'pt-paquete-igual': 'borrada', 'pt-ajeno': 'borrada'})

    def test_en_una_copia_nuestra_protege_cualquier_archivo(self):
        self.encender()
        largo = 'x = "un archivo nuestro"\n' * 20
        self.escribir(self.nuestro / 'src/matriz.ts', largo)
        self.escribir(self.nuestro / 'docs/base.json', largo + '1')
        self.git('-C', self.nuestro, 'add', '.')
        self.git('-C', self.nuestro, 'commit', '-qm', 'b')
        esperados = {}
        # Reconocida por un contenido que está en Git con otra extensión, o por una ruta nuestra.
        for i, (nuestro, texto) in enumerate((('matriz.txt', largo), ('oficial.json', largo + '1'), ('scripts/a.py', 'print(1)\n'))):
            for nuevo in ('lanzar', 'mapa.mjs', 'nuevo.ps1', 'Dockerfile', 'nota.txt', 'datos.sqlite3'):
                nombre = f'pt-{i}-{nuevo}'
                self.escribir(f'{nombre}/{nuestro}', texto)
                self.escribir(f'{nombre}/otra/{nuevo}', 'sólo aquí')
                esperados[nombre] = f'copia nuestra con algo que Git no tiene: {nombre}/otra/{nuevo}'
        self.escribir('pt-grande/scripts/a.py', 'print(1)\n')
        with open(self.escribir('pt-grande/video'), 'wb') as f:
            f.truncate(2**24)
        esperados['pt-grande'] = 'copia nuestra con algo que Git no tiene: pt-grande/video'
        self.escribir('pt-limpia/matriz.txt', largo)
        self.escribir('pt-limpia/vacio.txt', '')
        self.escribir('pt-limpia/__pycache__/a.pyc', 'se rehace')
        self.escribir('pt-limpia/node_modules/a/b.js', 'se rehace')
        esperados['pt-limpia'] = 'borrada'
        self.pasar()
        self.assertEqual(self.motivos(), esperados)

    def test_una_copia_nuestra_de_miles_de_archivos(self):
        self.encender()
        largo = 'x = "un archivo nuestro"\n' * 20
        self.escribir(self.nuestro / 'src/matriz.ts', largo)
        self.git('-C', self.nuestro, 'add', '.')
        self.git('-C', self.nuestro, 'commit', '-qm', 'b')
        # Lo que la hace nuestra y lo que Git no tiene caen en lotes distintos, en los dos órdenes.
        for nombre, primero, ultimo in (('pt-uno', largo, 'sólo aquí'), ('pt-dos', 'sólo aquí', largo), ('pt-ajena', 'sólo aquí', 'print(1)\n')):
            self.escribir(f'{nombre}/a', primero)
            for i in range(2000):
                self.escribir(f'{nombre}/b/{i}', 'print(1)\n')
            self.escribir(f'{nombre}/b/c/z', ultimo)
        self.pasar()
        aviso = 'copia nuestra con algo que Git no tiene: '
        self.assertEqual(self.motivos(), {'pt-uno': aviso + 'pt-uno/b/c/z', 'pt-dos': aviso + 'pt-dos/a', 'pt-ajena': 'borrada'})

    def test_las_llaves_que_git_ya_tiene_se_quedan_y_se_cuentan_aparte(self):
        self.encender()
        self.escribir(self.nuestro / 'pruebas/token.txt', 'de mentira')
        self.git('-C', self.nuestro, 'add', '.')
        self.git('-C', self.nuestro, 'commit', '-qm', 'b')
        self.escribir('pt-en-git/token.txt', 'de mentira')
        self.escribir('pt-en-git/relleno', 'x' * 2**25)
        self.escribir('pt-mezcla/token.txt', 'de mentira')
        self.escribir('pt-mezcla/otro/token.txt', 'de verdad')
        # Sin la llave tampoco se borraría: no cuenta como espacio que se ganaría.
        sucio = self.clon(self.raiz / 'pt-sucio')
        self.escribir(sucio / 'token.txt', 'de mentira')
        self.pasar()
        self.assertEqual(self.motivos(), {
            'pt-en-git': 'posible llave que Git ya tiene: pt-en-git/token.txt',
            'pt-mezcla': 'posible llave: pt-mezcla/otro/token.txt', 'pt-sucio': 'Git: cambios sin guardar'})
        self.assertTrue(self.queda('pt-en-git/token.txt'))
        self.assertIn('1 posible llave que Git ya tiene (0.03 GiB)', self.registro('pasada')[0])
        self.assertIn('1 posible llave (0.00 GiB)', self.registro('pasada')[0])

    def test_nombres_que_la_regla_no_sabe_buscar(self):
        self.encender()
        nombres = ('pt con espacio', 'pt-año', 'pt,coma', 'pt=igual', 'pt~virgulilla', 'pt-punto.')
        for nombre in nombres:
            self.escribir(nombre + '/a')
        self.pasar(73)
        self.assertEqual([n for n in nombres if not self.queda(n)], [])

    def test_no_corre_lo_que_configure_una_copia(self):
        self.encender()
        sonda = self.falsos / 'sonda'
        sonda.write_text(f'#!/bin/sh\ntouch {self.base}/corrió\n')
        sonda.chmod(0o755)
        self.git('-C', self.clon(self.raiz / 'pt-clon'), 'config', 'core.fsmonitor', sonda)
        self.pasar()
        self.assertFalse((self.base / 'corrió').exists())

    def test_un_clon_parcial_no_sale_a_la_red(self):
        self.encender()
        # El primero de la lista es el que contesta la consulta.
        parcial = self.casa / 'VSCODE/aparcial'
        self.git('-C', self.origen, 'config', 'uploadpack.allowFilter', 'true')
        self.git('clone', '-q', '--filter=blob:none', f'file://{self.origen}', parcial)
        sonda = self.falsos / 'sonda'
        sonda.write_text(f'#!/bin/sh\ntouch {self.base}/red\nexit 1\n')
        sonda.chmod(0o755)
        self.git('-C', parcial, 'config', 'remote.origin.uploadpack', sonda)
        self.escribir('pt-propio/scripts/a.py', 'print(2)\n')
        self.pasar(80)
        self.assertFalse((self.base / 'red').exists())
        self.assertTrue(self.queda('pt-propio'))
        self.assertIn('copia nuestra con algo que Git no tiene', self.motivos()['pt-propio'])

    def test_posibles_llaves(self):
        self.encender()
        llaves = ['.env', '.env.local', 'a.pem', 'a.p12', 'a.pfx', 'a.key', 'a.keystore', 'a.jks', 'a.mobileprovision',
                  'id_rsa', 'id_ed25519', 'id_ecdsa', '.netrc', '.pgpass', '.npmrc', 'auth.json', 'credentials',
                  'credential.json', 'storage-state.json', 'storagestate.json', 'cookies.sqlite', 'session.db', 'token',
                  'api-token.txt', 'secret', 'secreto.env', 'secretos.yaml', 'password', 'contraseña.txt',
                  'contrasena', 'db_key.json', 'prod.env', '.envrc', '.env.sh', '.dev.vars', '.git-credentials',
                  'gcp-credentials.json', 'application_default_credentials.json', '.pypirc', '.htpasswd', 'kubeconfig',
                  'AuthKey_ABC123.p8', 'a.ppk', 'a.gpg', 'id_dsa', 'service-account.json', 'serviceAccountKey.json',
                  'cookies.txt', 'cookiejar', 'Cookies', 'tokens.json', 'accessToken.json', 'apikey.txt', 'keys.json',
                  'client_secret_1-a.apps.googleusercontent.com.json', 'clientSecret.json', 'p-firebase-adminsdk-a-0.json',
                  'privatekey.txt', 'secretkey.txt', 'github_ed25519', 'deploy_rsa', 'a.kdbx', 'idToken.txt', 'jwt.txt',
                  'jwt-nube', 'passwd', 'cookies.jar', 'cookies-prod.txt', 'storageState-admin.json', 'session-admin.json',
                  'prod.env.local', 'prod.env.bak', 'passwords.txt', 'contraseñas.txt', 'claves.txt', 'llave.txt', 'secrets.sh', 'token-prod.sh',
                  'credenciales.json', 'creds.json', 'keyfile.json', 'firma.keychain-db', 'keystore.properties',
                  'llave-privada.asc', '.env2', '.env~', '.envlocal', '.envrc~', 'id_rsa2', 'id_rsa~', 'id_ed25519bak', 'mysession.json',
                  'authSession.json', 'chromesession.db',
                  *(f'{a}{b}{c}.txt' for a in ('api', 'access', 'auth', 'refresh', 'account') for b in ('', '-') for c in ('key', 'token', 'claves', 'llave'))]
        for n, llave in enumerate(llaves):
            self.escribir(f'pt-llave-{n}/dentro/{llave}')
        self.escribir('pt-suelta.pem')
        self.escribir('pt-no-es/.env.example')
        self.escribir('pt-no-es/token.ts')
        self.escribir('pt-no-es/monkey.json')
        self.escribir('pt-no-es/environment.txt')
        self.escribir('pt-no-es/vacio/.env', '')
        self.pasar()
        self.assertEqual([l for n, l in enumerate(llaves) if not self.queda(f'pt-llave-{n}/dentro/{l}')], [])
        self.assertTrue(self.queda('pt-suelta.pem'))
        self.assertFalse(self.queda('pt-no-es'))

    def test_protegidos_enlaces_y_ocultos(self):
        self.encender()
        fuera = self.base / 'fuera'
        fuera.write_text('x')
        for nombre in ('pt-fijo-1/a', '.oculto/a', 'claude-pt/a', 'com.apple.pt/a', 'pt-con-enlace/a'):
            self.escribir(nombre)
        os.symlink(fuera, self.raiz / 'pt-enlace')
        os.symlink(self.base, self.raiz / 'pt-con-enlace/arriba')
        self.pasar()
        for nombre in ('pt-fijo-1/a', '.oculto/a', 'claude-pt/a', 'com.apple.pt/a', 'pt-enlace'):
            self.assertTrue(self.queda(nombre), nombre)
        # Se borra la carpeta sin seguir el enlace que lleva dentro.
        self.assertFalse(self.queda('pt-con-enlace'))
        self.assertTrue(fuera.exists())

    def test_de_otro_dueno(self):
        self.encender()
        self.escribir('pt-ajeno/a')
        self.pasar(PRUEBA_UID=str(os.getuid() + 1))
        self.assertTrue(self.queda('pt-ajeno/a'))

    def test_otro_volumen_montado_dentro(self):
        self.encender()
        punto = self.raiz / 'pt-volumen/disco'
        punto.mkdir(parents=True)
        imagen = str(self.base / 'disco.dmg')
        subprocess.run(['hdiutil', 'create', '-quiet', '-size', '2m', '-fs', 'HFS+', imagen], check=True)
        subprocess.run(['hdiutil', 'attach', '-quiet', '-nobrowse', '-mountpoint', str(punto), imagen], check=True)
        self.addCleanup(subprocess.run, ['hdiutil', 'detach', '-quiet', '-force', str(punto)], check=True)
        (punto / 'a').write_text('x')
        self.pasar()
        self.assertTrue((punto / 'a').exists())
        self.assertIn('otro volumen montado dentro', self.motivos()['pt-volumen'])


@unittest.skipUnless(sys.platform == 'darwin', 'corre en la Mini: depende de su lsof y de /private/tmp')
class Frenos(Base):
    def setUp(self):
        super().setUp()
        self.encender()
        self.escribir('pt-viejo/a')

    def assert_sin_lectura(self):
        self.pasar(codigo=3)
        self.assertTrue(self.queda('pt-viejo/a'))
        self.assertEqual([l[1] for l in self.registro()][-1], 'sin-lectura')

    def test_sin_la_base_de_hilos(self):
        self.hilos.unlink()
        self.assert_sin_lectura()

    def test_sin_carpeta_de_encargos(self):
        self.encargos.rmdir()
        self.assert_sin_lectura()

    def test_con_la_carpeta_de_encargos_ilegible(self):
        self.encargos.chmod(0)
        self.addCleanup(self.encargos.chmod, 0o755)
        self.assert_sin_lectura()

    def test_un_encargo_suelto_ilegible_se_salta_y_se_cuenta(self):
        self.escribir('pt-citado/a')
        (self.encargos / 'a.md').write_text('x')
        (self.encargos / 'a.md').chmod(0)
        cerrada = self.encargos / 'b'
        cerrada.mkdir(mode=0)
        self.addCleanup(cerrada.chmod, 0o755)
        (self.encargos / 'c.md').write_text('/tmp/pt-citado')
        self.pasar()
        self.assertFalse(self.queda('pt-viejo'))
        self.assertTrue(self.queda('pt-citado/a'))
        self.assertIn('2 encargos ilegibles', self.registro('pasada')[0])

    def test_una_lectura_que_falla_conserva_lo_leido(self):
        self.mensaje('/tmp/pt-viejo')
        self.encargos.rmdir()
        self.assert_sin_lectura()
        self.assertEqual(json.loads((self.estado / 'menciones.json').read_text())['hilo abierto'][1], ['pt-viejo'])

    def test_si_lsof_falla(self):
        (self.falsos / 'lsof').write_text('#!/bin/sh\nexit 2\n')
        (self.falsos / 'lsof').chmod(0o755)
        self.assert_sin_lectura()
        (self.falsos / 'lsof').write_text('#!/bin/sh\necho n/una\n')
        self.assert_sin_lectura()

    def test_si_ps_no_da_nada(self):
        (self.falsos / 'ps').write_text('#!/bin/sh\nexit 0\n')
        (self.falsos / 'ps').chmod(0o755)
        self.assert_sin_lectura()

    def test_con_docker_apagado_la_pasada_sigue(self):
        for i, error in enumerate(('failed to connect to the docker API at unix:///x.sock; check if the path is correct',
                                   'Cannot connect to the Docker daemon at tcp://127.0.0.1:1. Is the docker daemon running?')):
            self.escribir(f'pt-{i}/a')
            self.docker('', ps=error)
            self.pasar()
            self.assertFalse(self.queda(f'pt-{i}'))

    def test_si_docker_contesta_con_un_error(self):
        for ordenes in (dict(ps='Error response from daemon: interno'), dict(inspect='Error response from daemon: interno'),
                        dict(ps='permission denied while trying to connect to the docker API at unix:///x.sock')):
            self.docker(self.raiz / 'pt-viejo', **ordenes)
            self.assert_sin_lectura()

    def test_si_un_contenedor_monta_la_raiz_o_algo_de_arriba(self):
        os.symlink(self.raiz, self.base / 'atajo')
        for montaje in (self.raiz, self.base, '/', self.base / 'atajo'):
            self.docker(montaje)
            self.assert_sin_lectura()

    def test_sin_ningun_hilo_abierto(self):
        base = sqlite3.connect(self.hilos)
        base.execute('delete from orchestration_v2_projection_threads')
        base.commit()
        base.close()
        self.assert_sin_lectura()

    def test_sin_ningun_clon(self):
        shutil.rmtree(self.nuestro)
        self.assert_sin_lectura()

    def test_sin_protegidos(self):
        (self.estado / 'protegidos.txt').unlink()
        self.assert_sin_lectura()

    def test_con_una_parte_del_tren_en_marcha_o_en_cola(self):
        for estado in ('Running', 'Queued'):
            self.pueue(('default', 'Done'), ('suites', estado))
            self.pasar()
        self.assertTrue(self.queda('pt-viejo/a'))
        self.assertEqual([l[1] for l in self.registro()], ['sin-pasada'] * 2)

    def test_lo_terminado_lo_apartado_y_otros_grupos_no_frenan(self):
        self.pueue(('suites', 'Done'), ('suites', 'Stashed'), ('rapidas', 'Running'))
        self.pasar()
        self.assertFalse(self.queda('pt-viejo'))

    def test_si_pueue_falla(self):
        self.pueue(salida=1)
        self.assert_sin_lectura()

    def test_si_pueue_contesta_otra_cosa(self):
        (self.falsos / 'pueue').write_text('#!/bin/sh\necho "{}"\n')
        self.assert_sin_lectura()

    def test_sin_tiempo_para_leer(self):
        falso = self.falsos / 'pueue'
        falso.write_text(falso.read_text().replace('exit 0', f'touch {self.casa}/vencido'))
        self.assert_sin_lectura()

    def test_al_acabarse_el_minuto_corta_y_la_siguiente_empieza_por_las_que_faltaban(self):
        self.clon(self.raiz / 'pt-lenta')
        self.git_falso('*pt-lenta', f'touch {self.casa}/vencido')
        self.pasar()
        self.assertTrue(self.queda('pt-lenta') and self.queda('pt-viejo/a'))
        self.assertIn('faltan 2', self.registro('pasada')[-1])
        (self.casa / 'vencido').unlink()
        self.pasar()
        self.assertTrue(self.queda('pt-lenta'))
        self.assertFalse(self.queda('pt-viejo'))
        self.assertIn('faltan 1', self.registro('pasada')[-1])

    def test_avisa_cada_seis_horas_sin_pasada_y_no_se_cuela(self):
        falso = self.falsos / 'osascript'
        falso.write_text(f'#!/bin/sh\necho "$3" >> {self.base}/avisos\n')
        falso.chmod(0o755)
        self.pueue(('suites', 'Running'))
        for hora in (25, 30, 31.1, 32, 37.2):
            self.pasar(hora)
        self.assertTrue(self.queda('pt-viejo/a'))
        avisos = (self.base / 'avisos').read_text().splitlines()
        self.assertEqual([a.split(' sin ')[0] for a in avisos], ['6 h', '12 h'])
        self.pueue()
        self.pasar(38)
        self.assertFalse(self.queda('pt-viejo'))
        self.pueue(salida=1)
        self.pasar(45, codigo=3)
        self.pasar(51.1, codigo=3)
        self.assertEqual(len((self.base / 'avisos').read_text().splitlines()), 3)

    def test_un_aviso_que_no_sale_se_repite_en_la_siguiente(self):
        falso = self.falsos / 'osascript'
        falso.write_text('#!/bin/sh\nexit 1\n')
        falso.chmod(0o755)
        for hora in (25, 31.1, 32.1):
            self.pasar(hora, PRUEBA_CARGA='50')
        self.assertEqual(len(self.registro('aviso-sin-entregar')), 2)

    def test_con_carga_alta(self):
        self.pasar(PRUEBA_CARGA='50')
        self.assertTrue(self.queda('pt-viejo/a'))
        self.assertEqual([l[1] for l in self.registro()], ['sin-pasada'])

    def test_apagado(self):
        (self.estado / 'apagado').touch()
        self.pasar()
        self.assertTrue(self.queda('pt-viejo/a'))
        self.assertEqual(self.registro(), [])

    def test_apagado_a_la_mitad(self):
        shutil.rmtree(self.raiz / 'pt-viejo')
        for nombre in ('pt-uno', 'pt-dos'):
            self.clon(self.raiz / nombre)
        # Da igual cuál se consulte primero: cualquiera de los dos apaga.
        self.git_falso(f'"{self.raiz}"/*', f': > "{self.estado}/apagado"')
        self.pasar()
        self.assertTrue(self.queda('pt-uno') and self.queda('pt-dos'))
        self.assertEqual(self.registro('borrada'), [])

    def test_un_borrado_que_falla_a_la_mitad_queda_anotado(self):
        cerrada = self.escribir('pt-medias/z/a').parent
        self.escribir('pt-medias/b')
        cerrada.chmod(0o555)
        self.addCleanup(cerrada.chmod, 0o755)
        self.pasar()
        self.assertTrue(self.queda('pt-medias/z/a'))
        self.assertEqual(self.registro('borrada-a-medias'), ['pt-medias'])
        self.assertIn('borrada a medias: PermissionError', self.motivos()['pt-medias'])

    def test_lo_que_se_abre_entre_medir_y_borrar_se_queda(self):
        clon = self.clon(self.raiz / 'pt-se-abre')
        # Abrir para leer no cambia ninguna fecha: sólo lo ve una lectura de uso posterior.
        self.git_falso(f'"{clon}"', f'(exec 3<"{clon}/scripts/a.py"; exec sleep 20) >/dev/null 2>&1 & echo $! > {self.base}/pid')
        self.pasar()
        os.kill(int((self.base / 'pid').read_text()), 15)
        self.assertTrue(self.queda('pt-se-abre/scripts/a.py'))
        self.assertEqual(self.motivos()['pt-se-abre'], 'cambió durante la pasada')

    def test_lo_que_un_proceso_nombra_entre_medir_y_borrar_se_queda(self):
        clon = self.clon(self.raiz / 'pt-se-nombra')
        self.git_falso(f'"{clon}"', f'(exec sh -c "sleep 20; :" /tmp/pt-se-nombra) >/dev/null 2>&1 & echo $! > {self.base}/pid')
        self.pasar()
        os.kill(int((self.base / 'pid').read_text()), 15)
        self.assertTrue(self.queda('pt-se-nombra'))
        self.assertEqual(self.motivos()['pt-se-nombra'], 'cambió durante la pasada')

    def test_lo_que_cambia_entre_medir_y_borrar_se_queda(self):
        clon = self.clon(self.raiz / 'pt-cambia')
        # Vacío, para que sólo lo vea la segunda medida.
        self.git_falso(f'"{clon}"', f': > "{clon}/llegó"')
        self.pasar()
        self.assertTrue(self.queda('pt-cambia/llegó'))
        self.assertEqual(self.motivos()['pt-cambia'], 'cambió durante la pasada')


@unittest.skipUnless(sys.platform == 'darwin', 'corre en la Mini: depende de su lsof y de /private/tmp')
class Ensayo(Base):
    def test_anota_la_propuesta_que_despues_se_usa(self):
        tocado = self.escribir('pt-tocado/a')
        abierto = self.escribir('pt-abierto/a')
        self.pasar(25)
        reciente = tocado.stat().st_mtime + 47 * 3600
        os.utime(tocado, (reciente, reciente))
        with open(abierto):
            self.pasar(48)
            self.pasar(48)
        self.assertEqual(sorted(self.registro('usada-después')), ['pt-abierto', 'pt-tocado'])

    def test_una_pasada_cortada_no_olvida_lo_propuesto(self):
        self.clon(self.raiz / 'pt-lenta')
        self.escribir('pt-viejo')
        self.pasar()
        self.git_falso('*pt-lenta', f'touch {self.casa}/vencido')
        self.pasar()
        (self.casa / 'vencido').unlink()
        (self.falsos / 'git').unlink()
        self.pasar()
        self.assertEqual(sorted(self.registro('borraría')), ['pt-lenta', 'pt-viejo'])

    def test_el_plazo_tambien_corta_lo_que_no_lanza_ordenes(self):
        self.escribir('pt-suelto')
        falso = self.falsos / 'ps'
        falso.write_text(f'#!/bin/sh\n/bin/ps "$@"\ntouch {self.casa}/vencido\n')
        falso.chmod(0o755)
        self.pasar()
        self.assertEqual(self.registro('borraría'), [])
        self.assertIn('faltan 1', self.registro('pasada')[0])


if __name__ == '__main__':
    unittest.main()
