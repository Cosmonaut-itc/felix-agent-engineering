import contextlib
import hashlib
import io
import json
import os
import subprocess
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import inventario as inv


class InventarioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'runs').mkdir()
        (self.root / 'work').mkdir()
        self.now = 1800000000
        self.procesos = {}

    def vieja(self, path, dias):
        epoch = self.now - dias * 86400
        os.utime(path, (epoch, epoch))
        return epoch

    def copia(self, name='copia', dias=8):
        p = self.root / 'work' / name
        p.mkdir()
        self.vieja(p, dias)
        return p

    def corrida(self, name='20261001-120000-abcdef', dias=31, pid=None,
                started=True, fin=False, mirror='copia'):
        p = self.root / 'runs' / name
        p.mkdir()
        if mirror is not None:
            (p / 'meta').write_text('src=/src\nhost=mini\nmirror=remote-run/work/'
                                    + mirror + '\nsub=.\ncmd=true\n')
        if pid is not None:
            (p / 'pid').write_text(str(pid))
        if started:
            (p / 'started').write_text(str(self.now - dias * 86400))
        if fin:
            (p / 'exit').write_text('0')
        self.vieja(p, dias)
        return p

    def inventario(self, **kwargs):
        with patch.object(inv, 'consultar_inicio', side_effect=lambda pid: self.procesos[pid]):
            return inv.inventariar(self.root, ahora=self.now, **kwargs)

    def test_clases_corridas_y_frontera(self):
        for dias, borrable in [(29.99, False), (30, False), (30.01, True)]:
            with self.subTest(dias=dias):
                p = self.corrida(name=str(dias), dias=dias, fin=True)
                item = next(x for x in self.inventario()['corridas'] if x['ruta'] == str(p))
                self.assertEqual((item['clase'], item['borrable']), ('terminal', borrable))
        self.corrida(name='viva', pid=12)
        self.procesos[12] = self.now - 31 * 86400 + 120
        self.corrida(name='dudosa', pid=13, started=False)
        clases = {Path(x['ruta']).name: x['clase'] for x in self.inventario()['corridas']}
        self.assertEqual(clases['viva'], 'viva')
        self.assertEqual(clases['dudosa'], 'dudosa')

    def test_copias_frontera_y_ocultas(self):
        for name, dias in [('corta', 6.99), ('justa', 7), ('.oculta', 8)]:
            self.copia(name, dias)
        items = {Path(x['ruta']).name: x for x in self.inventario()['copias']}
        self.assertEqual(items['corta']['clase'], 'reciente')
        self.assertFalse(items['corta']['borrable'])
        for name in ('justa', '.oculta'):
            self.assertEqual(items[name]['clase'], 'inactiva')
            self.assertTrue(items[name]['borrable'])

    def test_sen_3284(self):
        p = self.copia()
        (p / 'phasefailed').write_text('fallo cliente')
        self.vieja(p, 40)
        self.corrida(pid=12)
        self.procesos[12] = self.now - 31 * 86400
        self.assertEqual((self.inventario()['copias'][0]['clase'], self.inventario()['copias'][0]['borrable']), ('en-uso', False))
        (self.root / 'runs/20261001-120000-abcdef/started').unlink()
        item = self.inventario()['copias'][0]
        self.assertEqual(item['clase'], 'protegida-dudosa')
        self.assertFalse(item['borrable'])

    def test_reuso_pid_y_stop(self):
        self.corrida(name='reuso', pid=12)
        self.procesos[12] = self.now
        self.corrida(name='stop', pid=13)
        self.procesos[13] = None
        self.assertTrue(all(x['clase'] == 'terminal' for x in self.inventario()['corridas']))

    def test_preparaciones(self):
        for dias, borrable in [(29.99, False), (30, False), (31, True)]:
            self.corrida(name=str(dias), dias=dias, started=False, mirror=None)
        for x in self.inventario()['corridas']:
            self.assertEqual(x['clase'], 'preparacion-abortada')
            self.assertEqual(x['borrable'], Path(x['ruta']).name == '31')

    def test_lock_huerfano_y_reciente(self):
        p = self.copia()
        r = self.corrida(fin=True)
        lock = p / '.remote-run.lock'
        lock.write_text(r.name)
        for dias, clase, borrable in [(6.99, 'reciente', False), (7, 'lock-huerfano', True)]:
            self.vieja(lock, dias)
            self.vieja(p, dias)
            x = self.inventario()['copias'][0]
            self.assertEqual((x['clase'], x['borrable']), (clase, borrable))
            self.assertIn('huérfano', x['motivo'])

    def test_lock_vivo_dudoso_o_inexistente(self):
        p = self.copia()
        r = self.corrida(pid=12, mirror='otra')
        lock = p / '.remote-run.lock'
        lock.write_text(r.name)
        self.procesos[12] = self.now - 31 * 86400
        self.assertEqual((self.inventario()['copias'][0]['clase'], self.inventario()['copias'][0]['borrable']), ('en-uso', False))
        (r / 'started').unlink()
        self.assertEqual(self.inventario()['copias'][0]['clase'], 'protegida-dudosa')
        lock.write_text('inexistente')
        self.assertEqual(self.inventario()['copias'][0]['clase'], 'protegida-dudosa')

    def test_fallos_meta_symlinks_y_ps(self):
        self.copia()
        (self.root / 'work/enlace').symlink_to('/no-existe')
        r = self.corrida(pid=12)
        (r / 'meta').write_text('mirror=../../escape\n')
        data = self.inventario()
        self.assertEqual(data['corridas'][0]['clase'], 'dudosa')
        self.assertTrue(all(x['clase'] == 'protegida-dudosa' for x in data['copias']))
        (r / 'meta').write_text('mirror=remote-run/work/copia\ncmd=true\n')
        with patch.object(inv, 'consultar_inicio', side_effect=OSError('ps falló')):
            self.assertEqual(inv.inventariar(self.root, ahora=self.now)['corridas'][0]['clase'], 'dudosa')

    def test_started_solo_y_datos_invalidos(self):
        self.corrida(name='solo')
        r = self.corrida(name='nan', pid=12)
        (r / 'started').write_text('nan')
        self.assertTrue(all(x['clase'] == 'dudosa' for x in self.inventario()['corridas']))

    def test_meta_cmd_con_bytes_no_utf8(self):
        r = self.corrida(fin=True)
        (r / 'meta').write_bytes(b'src=/src\nhost=mini\nmirror=remote-run/work/copia\n'
                                 b"sub=.\ncmd=$'l\xc3\\255\notra linea\xff'\n")
        item, mirror, _ = inv.corrida(r, self.now)
        self.assertEqual(mirror, 'copia')
        self.assertEqual(item['clase'], 'terminal')
        self.assertIn('existe exit', item['motivo'])
        self.assertEqual(self.inventario()['proteccionCopias']['bloqueoGlobal'], [])

    def test_lector_bytes_seguro(self):
        ruta = self.root / 'dato'
        self.assertIsNone(inv.leer_bytes(ruta))
        ruta.write_bytes(b'\xff')
        self.assertEqual(inv.leer_bytes(ruta), b'\xff')
        with self.assertRaises(UnicodeError):
            inv.leer(ruta)
        enlace = self.root / 'enlace'
        enlace.symlink_to(ruta)
        with self.assertRaises(ValueError):
            inv.leer_bytes(enlace)
        ruta.unlink()
        with self.assertRaisesRegex(ValueError, 'symlink colgante'):
            inv.leer_bytes(enlace)
        os.mkfifo(ruta)
        with self.assertRaisesRegex(ValueError, 'no es archivo regular'):
            inv.leer_bytes(ruta)
        with self.assertRaises((OSError, ValueError)):
            inv.leer_bytes(self.root)

    def test_leer_normaliza_cr_como_el_modo_texto(self):
        ruta = self.root / 'dato'
        ruta.write_bytes(b'a\r\nb\rc\n')
        self.assertEqual(inv.leer(ruta), 'a\nb\nc\n')
        p = self.copia(dias=40)
        r = self.corrida(name='r\r1', dias=40, fin=True, mirror='otra')
        lock = p / '.remote-run.lock'
        lock.write_bytes(os.fsencode(r.name))
        self.vieja(lock, 40)
        self.vieja(p, 40)
        x = self.inventario()['copias'][0]
        self.assertEqual((x['clase'], x['borrable']), ('protegida-dudosa', False))

    def test_meta_mirror_con_byte_no_utf8_sigue_dudoso(self):
        r = self.corrida(fin=True)
        (r / 'meta').write_bytes(b'src=/src\nhost=mini\nmirror=remote-run/work/co\xc3pia\n'
                                 b'sub=.\ncmd=true\n')
        item, mirror, _ = inv.corrida(r, self.now)
        self.assertIsNone(mirror)
        self.assertEqual((item['clase'], item['borrable']), ('dudosa', False))
        self.assertEqual(self.inventario()['proteccionCopias']['bloqueoGlobal'], [r.name])

    def test_meta_sin_cmd(self):
        r = self.corrida(fin=True)
        for contenido in (
                b'src=/src\nhost=mini\nmirror=remote-run/work/copia\nsub=.\n',
                b'mirror=remote-run/work/co',
                b'mirror=remote-run/work/copia\nsub=cmd=true\n'):
            with self.subTest(contenido=contenido):
                (r / 'meta').write_bytes(contenido)
                with self.assertRaisesRegex(ValueError, 'meta sin línea cmd='):
                    inv.espejo(r / 'meta')
                item, mirror, _ = inv.corrida(r, self.now)
                self.assertIsNone(mirror)
                self.assertEqual((item['clase'], item['borrable']), ('dudosa', False))
                self.assertEqual(self.inventario()['proteccionCopias']['bloqueoGlobal'], [r.name])

    def test_meta_cmd_con_terminadores(self):
        r = self.corrida(fin=True)
        for fin in (b'\n', b'\r', b'\r\n'):
            with self.subTest(fin=fin):
                (r / 'meta').write_bytes(b'mirror=remote-run/work/copia' + fin + b'cmd=\xff')
                self.assertEqual(inv.espejo(r / 'meta'), 'copia')
        (r / 'meta').write_bytes(b'cmd=mirror=remote-run/work/copia')
        with self.assertRaisesRegex(ValueError, 'meta sin mirror válido'):
            inv.espejo(r / 'meta')

    def test_meta_con_carril_y_limites_de_bodega(self):
        r = self.corrida(fin=True)
        base = b'src=/src\nhost=mini\nmirror=remote-run/work/copia\nsub=.\n'
        for extra in (b'carril=normal\n',
                      b'carril=rapido\ntope_min=\nsilencio_min=15\n',
                      b'carril=rapido\netiqueta=dirigida-x\ncarril_origen=implicito\n'
                      b'tope_min=60\nsilencio_min=15\n'):
            with self.subTest(extra=extra):
                (r / 'meta').write_bytes(base + extra + b'cmd=true\n')
                item, mirror, _ = inv.corrida(r, self.now)
                self.assertEqual((item['clase'], mirror), ('terminal', 'copia'))
                self.assertEqual(self.inventario()['proteccionCopias']['bloqueoGlobal'], [])
        for extra in (b'otra=1\n', b'carril=normal\ncarril=rapido\n'):
            with self.subTest(extra=extra):
                (r / 'meta').write_bytes(base + extra + b'cmd=true\n')
                with self.assertRaisesRegex(ValueError, 'meta mal formado'):
                    inv.espejo(r / 'meta')

    def test_ilegible_y_symlink_corrida(self):
        self.copia()
        (self.root / 'runs/enlace').symlink_to('/no-existe')
        with patch.object(inv, 'listar', side_effect=PermissionError('sin permiso')):
            data = self.inventario()
        self.assertFalse(any(x['borrable'] for x in data['copias'] + data['corridas']))
        self.assertEqual(self.inventario()['corridas'][0]['clase'], 'dudosa')

    def test_ultimo_uso_y_tamanos_sin_seguir_enlaces(self):
        p = self.copia()
        (p / 'dato').write_bytes(b'x' * 8192)
        (p / 'enlace').symlink_to('/no-existe')
        self.vieja(p, 8)
        with patch.object(inv, 'tamano', wraps=inv.tamano) as size:
            self.assertIsNone(self.inventario()['copias'][0]['tamanoBytes'])
            size.assert_not_called()
            self.assertGreater(self.inventario(tamanos=True)['copias'][0]['tamanoBytes'], 0)
        self.corrida(dias=1, fin=True)
        self.assertEqual(self.inventario()['copias'][0]['clase'], 'reciente')

    def test_json_y_solo_lectura(self):
        self.copia()
        self.corrida(fin=True)
        def foto():
            return {str(p): (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in [self.root] + list(self.root.rglob('*'))}
        antes = foto()
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            self.assertEqual(inv.main(['--raiz', str(self.root)]), 0)
        data = json.loads(salida.getvalue())
        self.assertEqual(data['schema'], 'remote-run-inventario@1')
        self.assertEqual(data['reglas']['copiaDias'], 7)
        for x in data['copias'] + data['corridas']:
            self.assertEqual(set(x), {'ruta', 'clase', 'borrable', 'motivo', 'ultimoUso',
                                      'corridasAsociadas', 'tamanoBytes'})
        self.assertEqual(antes, foto())

    def test_ps_epoch_entorno_y_zona_padre(self):
        anterior = os.environ.get('TZ')
        try:
            for zona in ('UTC0', 'America/New_York', 'Asia/Tokyo'):
                with self.subTest(zona=zona), patch.dict(os.environ, TZ=zona):
                    time.tzset()
                    with patch.object(inv.subprocess, 'run') as run:
                        run.return_value = subprocess.CompletedProcess([], 0, 'Fri Oct 23 12:00:00 2026\n', '')
                        self.assertEqual(inv.consultar_inicio(12), 1792756800)
                        self.assertEqual(run.call_args.args[0], ['ps', '-o', 'lstart=', '-p', '12'])
                        self.assertEqual(run.call_args.kwargs['env']['TZ'], 'UTC0')
                        self.assertEqual(run.call_args.kwargs['env']['LC_ALL'], 'C')
                        self.assertEqual(run.call_args.kwargs['timeout'], 5)
        finally:
            if anterior is None:
                os.environ.pop('TZ', None)
            else:
                os.environ['TZ'] = anterior
            time.tzset()

    def test_ps_dos_identidades_hora_repetida(self):
        self.copia()
        r = self.corrida(pid=12)
        for salida, epoch in [('Sun Nov  1 05:30:00 2026', 1793511000),
                              ('Sun Nov  1 06:30:00 2026', 1793514600)]:
            with self.subTest(epoch=epoch), patch.object(inv.subprocess, 'run') as run:
                run.return_value = subprocess.CompletedProcess([], 0, salida, '')
                (r / 'started').write_text(str(epoch))
                self.assertEqual(inv.consultar_inicio(12), epoch)
                data = inv.inventariar(self.root, ahora=epoch + 40 * inv.DIA)
                self.assertEqual((data['corridas'][0]['clase'], data['corridas'][0]['borrable']), ('viva', False))
                self.assertEqual((data['copias'][0]['clase'], data['copias'][0]['borrable']), ('en-uso', False))

    def test_ps_ausencia_errores_y_timeout(self):
        self.corrida(pid=12)
        with patch.object(inv.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', '')):
            self.assertIsNone(inv.consultar_inicio(12))
            item = inv.inventariar(self.root, ahora=self.now)['corridas'][0]
            self.assertEqual((item['clase'], item['borrable']), ('terminal', True))
        for resultado in (subprocess.CompletedProcess([], 1, '', 'permiso denegado'),
                          subprocess.CompletedProcess([], 0, 'salida inválida', ''),
                          subprocess.TimeoutExpired(['ps'], 5)):
            with self.subTest(resultado=resultado), patch.object(inv.subprocess, 'run') as run:
                if isinstance(resultado, Exception):
                    run.side_effect = resultado
                else:
                    run.return_value = resultado
                item = inv.inventariar(self.root, ahora=self.now)['corridas'][0]
                self.assertEqual((item['clase'], item['borrable']), ('dudosa', False))

    def test_ventana_ambos_signos(self):
        for pid, delta in enumerate((-121, -120, 120, 121), 10):
            self.corrida(name=str(delta), pid=pid)
            self.procesos[pid] = self.now - 31 * inv.DIA + delta
        for x in self.inventario()['corridas']:
            delta = int(Path(x['ruta']).name)
            self.assertEqual((x['clase'], x['borrable']),
                             ('terminal', True) if abs(delta) == 121 else ('viva', False))

    def test_stop_libera_copia_asociada_sin_lock(self):
        p = self.copia(dias=40)
        r = self.corrida(pid=12)
        self.procesos[12] = None
        self.assertFalse((p / '.remote-run.lock').exists())
        data = self.inventario()
        self.assertEqual((data['corridas'][0]['clase'], data['corridas'][0]['borrable']), ('terminal', True))
        x = data['copias'][0]
        self.assertEqual(x['corridasAsociadas'], [r.name])
        self.assertEqual((x['clase'], x['borrable']), ('inactiva', True))

    def test_ultimo_uso_maximo_lock_directorio_y_started(self):
        p = self.copia(dias=40)
        r = self.corrida(fin=True)
        lock = p / '.remote-run.lock'
        lock.write_text(r.name)
        for edad_dir, edad_lock in ((40, 1), (1, 40)):
            with self.subTest(directorio=edad_dir, lock=edad_lock):
                self.vieja(lock, edad_lock)
                self.vieja(p, edad_dir)
                x = self.inventario()['copias'][0]
                self.assertEqual(x['ultimoUso'], self.now - inv.DIA)
                self.assertEqual((x['clase'], x['borrable']), ('reciente', False))
        self.vieja(lock, 40)
        self.vieja(p, 40)
        self.corrida(name='a-reciente', dias=2, fin=True)
        self.corrida(name='z-vieja', dias=20, fin=True)
        x = self.inventario()['copias'][0]
        self.assertEqual(len(x['corridasAsociadas']), 3)
        self.assertEqual(x['ultimoUso'], self.now - 2 * inv.DIA)
        self.assertEqual((x['clase'], x['borrable']), ('reciente', False))

    def test_hijo_ilegible_no_oculta_hermano(self):
        mala = self.corrida(name='mala', started=False)
        buena = self.corrida(name='buena', fin=True)
        self.copia('copia')
        self.copia('hermana')
        listar = inv.listar
        def lectura(p):
            if p == mala:
                raise PermissionError('hijo ilegible')
            return listar(p)
        with patch.object(inv, 'listar', side_effect=lectura):
            data = self.inventario()
        items = {Path(x['ruta']).name: x for x in data['corridas']}
        self.assertEqual((items[mala.name]['clase'], items[mala.name]['borrable']), ('dudosa', False))
        self.assertEqual((items[buena.name]['clase'], items[buena.name]['borrable']), ('terminal', True))

    def test_preparaciones_con_artefactos_y_contracasos(self):
        for nombre, archivos, dirs in (
                ('legada', ('cmd.sh',), ('git-input', 'git-preparado')),
                ('20261018-113929-4f1d61', ('log', 'manifest-helper.sh'), ('manifest',)),
                ('20261022-223247-52eb43', ('log', 'manifest-helper.sh', 'script.sh'), ('manifest', 'git-input'))):
            r = self.corrida(name=nombre, started=False, mirror='copia' if nombre == 'legada' else None)
            for d in dirs:
                (r / d).mkdir()
            if 'manifest' in dirs:
                (r / 'manifest/files.jsonl').write_text('')
            for a in archivos:
                (r / a).write_text('contenido')
            self.vieja(r, 31)
        for archivo in ('runner.sh', 'desconocido', 'log', 'exit.tmp'):
            r = self.corrida(name=archivo, started=False, mirror=None)
            (r / archivo).write_text('contenido')
            self.vieja(r, 31)
        for x in self.inventario()['corridas']:
            nombre = Path(x['ruta']).name
            esperado = ('dudosa', False) if nombre in ('runner.sh', 'desconocido', 'log', 'exit.tmp') else ('preparacion-abortada', True)
            self.assertEqual((x['clase'], x['borrable']), esperado)
            if esperado[0] == 'preparacion-abortada':
                self.assertIn('artefactos de preparación; runner no transferido; sin identidad de ejecución', x['motivo'])

    def test_preparacion_rechaza_tipos_meta_y_ilegibilidad(self):
        for nombre in ('tipo', 'meta', 'enlace', 'ilegible', 'manifest-vacio'):
            r = self.corrida(name=nombre, started=False, mirror=None)
            if nombre == 'tipo':
                (r / 'git-input').write_text('no directorio')
            elif nombre == 'meta':
                (r / 'meta').write_text('incorrecto')
            elif nombre == 'enlace':
                (r / 'cmd.sh').symlink_to('/no-existe')
            elif nombre == 'manifest-vacio':
                (r / 'manifest').mkdir()
                (r / 'log').write_text('')
            else:
                (r / 'cmd.sh').write_text('')
        leer = inv.leer
        def lectura(p):
            if p == self.root / 'runs/ilegible/cmd.sh':
                raise PermissionError('sin permiso')
            return leer(p)
        with patch.object(inv, 'leer', side_effect=lectura):
            data = self.inventario()
        self.assertEqual(len(data['corridas']), 5)
        for x in data['corridas']:
            self.assertEqual((x['clase'], x['borrable']), ('dudosa', False))

    def test_alcance_global_y_lock_preparacion(self):
        a = self.copia('a', dias=40)
        self.copia('b', dias=40)
        r = self.corrida(started=False, mirror=None)
        def copias():
            return {Path(x['ruta']).name: x for x in self.inventario()['copias']}
        self.assertTrue(all(x['borrable'] for x in copias().values()))
        lock = a / '.remote-run.lock'
        lock.write_text(r.name)
        self.vieja(lock, 40)
        self.vieja(a, 40)
        items = copias()
        self.assertEqual((items['a']['clase'], items['a']['borrable']), ('protegida-dudosa', False))
        self.assertIn('preparación reconocida', items['a']['motivo'])
        self.assertTrue(items['b']['borrable'])
        lock.unlink()
        self.vieja(a, 40)
        (r / 'runner.sh').write_text('runner')
        (r / 'meta').write_text('mirror=remote-run/work/a\ncmd=true\n')
        items = copias()
        self.assertFalse(items['a']['borrable'])
        self.assertTrue(items['b']['borrable'])
        (r / 'meta').unlink()
        for x in copias().values():
            self.assertEqual((x['clase'], x['borrable']), ('protegida-dudosa', False))
            self.assertIn('ejecución no descartable', x['motivo'])
        (r / 'pid').write_text('12')
        (r / 'started').write_text(str(self.now - 31 * inv.DIA))
        self.procesos[12] = self.now - 31 * inv.DIA
        self.assertTrue(all(not x['borrable'] for x in copias().values()))

    def test_runs_ilegible_protege_globalmente(self):
        self.copia('a')
        self.copia('b')
        listar = inv.listar
        def lectura(p):
            if p == self.root / 'runs':
                raise PermissionError('runs ilegible')
            return listar(p)
        with patch.object(inv, 'listar', side_effect=lectura):
            data = self.inventario()
        self.assertEqual(len(data['copias']), 2)
        self.assertTrue(all(x['clase'] == 'protegida-dudosa' and not x['borrable'] for x in data['copias']))

    def marcador(self, copia, dueno='20261001-120000-abcdef', segundos=0):
        ruta = copia / '.remote-run.lock'
        ruta.write_text(dueno + '\n')
        epoch = self.now - segundos
        os.utime(ruta, (epoch, epoch))
        return ruta

    def test_reserva_sin_corrida_publicada_vale_la_ventana_de_reclamo(self):
        p = self.copia('hermano-1a2b3c4d', dias=8)
        for segundos, clase, borrable, motivo in [
                (100, 'protegida-dudosa', False, 'lock sin corrida terminal verificable'),
                (300, 'protegida-dudosa', False, 'lock sin corrida terminal verificable'),
                (301, 'reciente', False, 'reserva sin corrida publicada'),
                (8 * 86400, 'lock-huerfano', True, 'reserva sin corrida publicada')]:
            with self.subTest(segundos=segundos):
                self.marcador(p, segundos=segundos)
                x = self.inventario()['copias'][0]
                self.assertEqual((x['clase'], x['borrable']), (clase, borrable))
                self.assertIn(motivo, x['motivo'])

    def test_preparacion_en_curso_protege_la_reserva_sin_corrida(self):
        p = self.copia('hermano-1a2b3c4d', dias=8)
        self.marcador(p, segundos=8 * 86400)
        preparacion = self.root / '.start-20261001-120000-abcdef'
        preparacion.mkdir()
        owner = preparacion / 'owner'
        owner.write_text('turno\n')
        for segundos, clase in [(3600, 'protegida-dudosa'), (3601, 'lock-huerfano')]:
            with self.subTest(segundos=segundos):
                os.utime(owner, (self.now - segundos,) * 2)
                self.assertEqual(self.inventario()['copias'][0]['clase'], clase)

    def test_reserva_con_corrida_viva_o_marcador_ajeno_sigue_protegida(self):
        p = self.copia('hermano-1a2b3c4d', dias=8)
        self.marcador(p, 'otra-cosa', 8 * 86400)
        self.assertEqual(self.inventario()['copias'][0]['clase'], 'protegida-dudosa')
        r = self.corrida(pid=12, mirror='hermano-1a2b3c4d')
        self.procesos[12] = self.now - 31 * 86400
        self.marcador(p, r.name, 8 * 86400)
        x = self.inventario()['copias'][0]
        self.assertEqual((x['clase'], x['borrable']), ('en-uso', False))

    def test_reserva_viva_replica_viva_de_remote_run(self):
        raiz = self.root
        marcador = raiz / 'work' / 'marcador'
        marcador.write_text('x')
        dueno = '20261001-120000-abcdef'
        corrida = raiz / 'runs' / dueno
        corrida.mkdir()
        vivos = {12}
        with patch.object(inv, 'proceso_vivo', side_effect=lambda pid: int(pid) in vivos):
            def viva():
                return inv.reserva_viva(raiz, dueno, marcador, self.now)
            os.utime(marcador, (self.now - 301,) * 2)
            os.utime(corrida, (self.now - 301,) * 2)
            self.assertFalse(viva())            # publicada sin pid, pasada la ventana
            os.utime(corrida, (self.now - 300,) * 2)
            self.assertTrue(viva())             # despachada sin pid todavía
            (corrida / 'pid').write_text('12 \n')
            self.assertTrue(viva())             # runner vivo
            vivos.clear()
            self.assertFalse(viva())            # runner muerto
            vivos.add(12)
            (corrida / 'exit').write_text('0')
            os.utime(corrida / 'exit', (self.now - 300,) * 2)
            self.assertTrue(viva())             # el runner aún retira el marcador
            os.utime(corrida / 'exit', (self.now - 301,) * 2)
            self.assertFalse(viva())            # pasada la ventana, un pid vivo es de otro proceso
            (corrida / 'pid').unlink()
            self.assertFalse(viva())            # exit sin pid
            self.assertTrue(inv.reserva_viva(raiz, 'sin-corrida', raiz / 'no-existe', self.now))  # cambió al leer

    def test_estados_y_candados_huerfanos(self):
        copia = self.copia('hermano-1a2b3c4d', dias=8)
        estados = self.root / 'espejos-estado'
        candados = self.root / 'locks'
        estados.mkdir()
        candados.mkdir()

        def archivo(carpeta, nombre, dias=None, segundos=None):
            ruta = carpeta / nombre
            ruta.write_text('x')
            edad = dias * 86400 if segundos is None else segundos
            os.utime(ruta, (self.now - edad,) * 2)

        clave = hashlib.sha256(os.path.realpath(copia).encode()).hexdigest()
        ajena, ajena2, ajena3 = ('%064x' % n for n in (1, 2, 3))
        archivo(estados, 'hermano-1a2b3c4d.deps', 30)
        archivo(estados, 'fantasma-deadbeef.deps', 8)
        archivo(estados, 'fantasma-deadbeef.deps.tmp', 8)
        archivo(estados, 'reciente-cafebabe.deps', 1)
        archivo(estados, 'otro.txt', 30)
        archivo(candados, clave + '.lock', 30)
        archivo(candados, ajena + '.lock', 8)
        archivo(candados, ajena2 + '.lock', 1)
        archivo(candados, ajena + '.owner', 8)
        archivo(candados, ajena3 + '.20261001-120000-abcdef', segundos=3601)
        archivo(candados, ajena3 + '.20261001-120001-abcdef', segundos=600)
        archivo(candados, 'basura', 30)

        def clases(datos, tipo):
            return {Path(x['ruta']).name: (x['clase'], x['borrable']) for x in datos[tipo]}
        datos = self.inventario()
        self.assertEqual(clases(datos, 'estados'), {
            'hermano-1a2b3c4d.deps': ('asociado', False),
            'fantasma-deadbeef.deps': ('huerfano', True),
            'fantasma-deadbeef.deps.tmp': ('huerfano', True),
            'reciente-cafebabe.deps': ('huerfano', False),
            'otro.txt': ('desconocido', False)})
        self.assertEqual(clases(datos, 'candados'), {
            clave + '.lock': ('asociado', False),
            ajena + '.lock': ('huerfano', False),  # el candado se conserva siempre
            ajena2 + '.lock': ('huerfano', False),
            ajena + '.owner': ('huerfano', True),
            ajena3 + '.20261001-120000-abcdef': ('temporal', True),
            ajena3 + '.20261001-120001-abcdef': ('temporal', False),
            'basura': ('desconocido', False)})
        self.assertEqual(datos['totales']['estados']['borrables'], 2)
        self.assertEqual(datos['totales']['candados']['borrables'], 2)
        emergencia = self.inventario(copia_minutos=360)
        self.assertTrue(clases(emergencia, 'estados')['reciente-cafebabe.deps'][1])
        self.assertEqual(clases(emergencia, 'candados')[ajena2 + '.lock'], ('huerfano', False))
        self.assertIn('se conserva', next(x['motivo'] for x in datos['candados'] if x['ruta'].endswith(ajena + '.lock')))

    def test_sin_carpetas_de_estado_ni_candados_no_inventaria_nada(self):
        datos = self.inventario()
        self.assertEqual((datos['estados'], datos['candados']), ([], []))

    def test_work_ilegible_no_acredita_huerfanos(self):
        (self.root / 'espejos-estado').mkdir()
        viejo = self.root / 'espejos-estado' / 'fantasma-deadbeef.deps'
        viejo.write_text('x')
        self.vieja(viejo, 30)
        listar = inv.listar

        def lectura(p):
            if p == self.root / 'work':
                raise PermissionError('work ilegible')
            return listar(p)
        with patch.object(inv, 'listar', side_effect=lectura):
            datos = self.inventario()
        self.assertEqual([(x['clase'], x['borrable']) for x in datos['estados']], [('desconocido', False)])
