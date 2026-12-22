"""Pruebas de la regla 1 de limpieza-disco sobre el arnés compartido.

Para comparar con main: LIMPIEZA_TEST_SOURCE=/ruta/a/git-archive-origin-main.
"""
import json
import os
from pathlib import Path
import select
from shlex import quote
import stat
import subprocess
import time
import unittest

from arnes_limpieza import ArnesLimpieza, inv


class EmergenciaWorkTest(ArnesLimpieza):
    def tarea(self, estado, corrida='en-fila', meta='mirror=remote-run/work/copia\ncmd=true\n'):
        run = self.rr / 'runs' / corrida
        run.mkdir()
        if meta is not None:
            (run / 'meta').write_text(meta)
        # Terminal para el inventario: sólo la fila puede proteger la copia.
        (run / 'exit').write_text('0')
        self.config['pueue'] = json.dumps({'tasks': {'7': {'status': estado, 'path': str(run)}}})

    def test_ventana_de_una_hora(self):
        self.copia('reciente', horas=0.8)
        self.copia('vieja', horas=1.2)
        self.assertEqual(self.ejecutar(), ['vieja'])
        self.assertIn('sin cambios 1 h', self.log)

    def test_tarea_no_terminal_protege_solo_su_copia(self):
        for estado in ({'Queued': {}}, {'Stashed': {'enqueue_at': None}}, {'Running': {}}, 'Locked'):
            with self.subTest(estado=estado):
                self.setUp()
                self.copia()
                self.copia('otra')
                self.tarea(estado)
                self.assertEqual(self.ejecutar(), ['otra'])
                self.assertIn('work/copia: copia de una tarea no terminal', self.log)
                self.assertIn('1 copias de tareas no terminales excluidas', self.log)

    def test_tarea_terminada_o_ajena_no_protege(self):
        self.copia()
        self.tarea({'Done': {'result': 'Success'}})
        self.assertEqual(self.ejecutar(), ['copia'])
        self.config['pueue'] = json.dumps({'tasks': {'7': {'status': {'Queued': {}}, 'path': '/tmp'}}})
        self.assertEqual(self.ejecutar(), ['copia'])

    def test_fila_ilegible_vuelve_a_siete_dias(self):
        for caso in ('codigo', 'vacia', 'sin-meta', 'sin-mirror', 'dos-mirror', 'ruta'):
            with self.subTest(caso=caso):
                self.setUp()
                self.copia('horas', horas=7)
                self.copia('dias', horas=8 * 24)
                if caso == 'codigo':
                    self.config['pueue_rc'] = 1
                    self.config['pueue'] = ''
                elif caso == 'vacia':
                    self.config['pueue'] = ''
                else:
                    self.tarea({'Queued': {}}, meta={
                        'sin-meta': None, 'sin-mirror': 'cmd=true\n',
                        'dos-mirror': 'mirror=remote-run/work/a\nmirror=remote-run/work/b\ncmd=true\n',
                        'ruta': 'mirror=remote-run/work/a/b\ncmd=true\n'}[caso])
                seleccion = self.ejecutar(stderr_esperado=caso not in ('codigo', 'vacia'))
                self.assertNotIn('horas', seleccion)
                # Sin una corrida dudosa de por medio, la regla de 7 días sí borra.
                if caso in ('codigo', 'vacia'):
                    self.assertEqual(seleccion, ['dias'])
                self.assertIn('sigo con la regla de 7 días', self.log)

    def test_fila_con_error_o_tarea_sin_ruta_vuelve_a_siete_dias(self):
        for caso in ('codigo-con-json', 'sin-path', 'path-relativo'):
            with self.subTest(caso=caso):
                self.setUp()
                self.copia('horas')
                self.copia('dias', horas=8 * 24)
                if caso == 'codigo-con-json':
                    self.config['pueue_rc'] = 1
                else:
                    tarea = {'status': {'Queued': {}}}
                    if caso == 'path-relativo':
                        tarea['path'] = 'remote-run/runs/x'
                    self.config['pueue'] = json.dumps({'tasks': {'7': tarea}})
                self.assertEqual(self.ejecutar(stderr_esperado=True), ['dias'])
                self.assertIn('sigo con la regla de 7 días', self.log)

    def test_tarea_no_verificable_conserva_la_proteccion_de_las_demas(self):
        self.copia(horas=8 * 24)
        self.copia('dias', horas=8 * 24)
        self.tarea({'Queued': {}})
        fila = json.loads(self.config['pueue'])
        # La ilegible va antes: no debe cortar la lectura de las siguientes.
        fila['tasks'] = {'1': {'status': {'Queued': {}},
                               'path': str(self.rr / 'runs' / 'ausente')}, **fila['tasks']}
        self.config['pueue'] = json.dumps(fila)
        self.assertEqual(self.ejecutar(stderr_esperado=True), ['dias'])
        self.assertIn('sigo con la regla de 7 días', self.log)
        self.assertIn('work/copia: copia de una tarea no terminal', self.log)

    def test_fila_ilegible_conserva_copia_con_cambio_profundo(self):
        p = self.copia(horas=8 * 24)
        hondo = p / 'a' / 'b' / 'c'
        hondo.mkdir(parents=True)
        (hondo / 'dato').write_text('reciente')
        self.edad(hondo / 'dato', 24)
        for carpeta in (hondo, hondo.parent, hondo.parent.parent, p):
            self.edad(carpeta, 8 * 24)
        self.config['pueue_rc'] = 1
        self.assertEqual(self.ejecutar(stderr_esperado=True), [])
        self.assertIn('algo cambió en los últimos 7 días', self.log)

    def test_lista_de_la_fila_ilegible_no_borra(self):
        p = self.copia()
        self.tarea({'Queued': {}})
        self.executable('grep', '''#!/bin/bash
if [[ "$*" == *excluir-pueue.txt ]]; then exit 2; fi
exec /usr/bin/grep "$@"
''')
        self.ejecutar(dry=False)
        self.assertTrue((p / 'dato').exists(), self.log)
        self.assertIn('falló lectura de las copias de la fila (estado 2)', self.log)

    def test_lista_de_la_fila_a_medias_no_borra(self):
        self.copia(horas=8 * 24)
        self.tarea({'Queued': {}})
        # work/ deja de poder listarse sólo mientras se construye la lista.
        self.executable('pueue', '#!/bin/bash\nchmod 300 "$HOME/remote-run/work"\n'
                                 'echo ' + quote(self.config['pueue']) + '\n')
        self.executable('mktemp', '#!/bin/bash\nchmod 700 "$HOME/remote-run/work"\n'
                                  'exec /usr/bin/mktemp "$@"\n')
        self.assertEqual(self.ejecutar(stderr_esperado=True), [])
        self.assertIn('la lista de copias de la fila quedó incompleta', self.log)

    def test_lista_de_la_fila_que_no_se_puede_reescribir_no_borra(self):
        self.copia(horas=8 * 24)
        self.tarea({'Queued': {}})
        anterior = self.home / 'Library/Application Support/limpieza-disco/excluir-pueue.txt'
        anterior.parent.mkdir(parents=True, exist_ok=True)
        anterior.touch()
        os.chflags(anterior, stat.UF_IMMUTABLE)
        self.addCleanup(os.chflags, anterior, 0)
        self.assertEqual(self.ejecutar(stderr_esperado=True), [])
        self.assertIn('la lista de copias de la fila quedó incompleta', self.log)

    def test_fila_protege_la_copia_con_otra_escritura_del_nombre(self):
        for real, citada in (('Copia', 'copia'), ('a\u0301rbol', '\u00e1rbol')):
            with self.subTest(real=real):
                self.setUp()
                self.copia(real)
                self.copia('otra')
                self.tarea({'Queued': {}}, meta=f'mirror=remote-run/work/{citada}\ncmd=true\n')
                self.assertEqual(self.ejecutar(), ['otra'])
                self.assertIn('copia de una tarea no terminal', self.log)

    def test_meta_con_cmd_no_utf8_protege_su_copia(self):
        self.copia()
        self.copia('otra')
        self.tarea({'Queued': {}})
        (self.rr / 'runs' / 'en-fila' / 'meta').write_bytes(
            b'mirror=remote-run/work/copia\ncmd=echo \xff\n')
        self.assertEqual(self.ejecutar(), ['otra'])
        self.assertNotIn('sigo con la regla de 7 días', self.log)

    def test_proceso_de_otro_usuario_no_deja_incompleta_la_captura(self):
        self.copia()
        self.config['ps_otro_uid'] = 456
        self.assertEqual(self.ejecutar(), ['copia'])
        self.assertNotIn('cobertura', self.log)

    def test_captura_parcial_completa_seguida_de_incompleta_veta_todo(self):
        p = self.copia()
        process = subprocess.Popen(['/bin/sleep', '120'], cwd=p)
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        real = subprocess.run(['/usr/sbin/lsof', '-a', '-p', str(process.pid), '-d', 'cwd', '-Fn'],
                              capture_output=True, text=True, check=True)
        self.assertIn(str(p), real.stdout)
        self.config['cwd_records'] = 'p123\nfcwd\nn$FIXTURE\np456\nfcwd'
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('EMERGENCIA work sin borrar', self.log)
        self.assertIn('captura', self.log)
        self.assertNotIn('[dry-run] borraría', self.log)

    def test_captura_campos_sueltos_duplicados_y_rutas_invalidas_vetan(self):
        self.copia()
        for registro in ('n$FIXTURE', 'fcwd\nn$FIXTURE', 'p123', 'p123\nn$FIXTURE',
                         'p123\nfcwd\nn', 'p123\nfcwd\nnrelativa',
                         'p123\nfcwd\nn$FIXTURE\nn$FIXTURE',
                         'p123\nfcwd\nn$FIXTURE\np123\nfcwd\nn$FIXTURE',
                         'p123\nfcwd\nn$FIXTURE\np456\nfcwd\nn',
                         'p123\nfcwd\nn$FIXTURE\nfotro', 'pno-pid\nfcwd\nn$FIXTURE'):
            with self.subTest(registro=registro):
                self.config['cwd_records'] = registro
                self.assertEqual(self.ejecutar(), [])
                self.assertIn('captura', self.log)

    def test_pid_propio_ausente_y_aun_vivo_cierra(self):
        self.copia()
        self.config['ps_snapshots'] = ['123 S\n456 S']
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('cobertura', self.log)
        self.assertIn('456', self.log)
        self.assertEqual((self.root / 'ps.index').read_text(), '2')

    def test_pid_ausente_terminado_y_zombie_no_vetan(self):
        self.copia()
        self.config['ps_snapshots'] = ['123 S\n456 S\n789 Z', '123 S']
        self.assertEqual(self.ejecutar(), ['copia'])
        self.assertEqual((self.root / 'ps.index').read_text(), '2')

    def test_emergencia_ps_estado_transitorio_desaparece_y_borra(self):
        copia = self.copia(horas=7)
        self.config['ps_snapshots'] = ['123 S\n456 ?   \n789 ?E', '123 S']
        self.ejecutar(dry=False)
        self.assertFalse(copia.exists(), self.log)
        self.assertIn('borrado ', self.log)
        self.assertEqual((self.root / 'ps.index').read_text(), '2')

    def test_emergencia_ps_estado_transitorio_persiste_y_veta(self):
        copia = self.copia(horas=7)
        self.config['ps_snapshots'] = ['123 S\n456 ?\n789 ?E'] * 2
        self.ejecutar(dry=False)
        self.assertTrue(copia.exists(), self.log)
        self.assertIn('EMERGENCIA work sin borrar: cobertura de cwd incompleta', self.log)
        self.assertIn('pids vivos ausentes 456,789', self.log)
        self.assertEqual((self.root / 'ps.index').read_text(), '2')

    def test_ps_no_verificable_cierra(self):
        self.copia()
        formato_invalido = 'captura ps no verificable'
        for cambios, motivo in (
                ({'ps_rc': 2}, 'falló consulta ps'),
                ({'ps_snapshots': ['']}, formato_invalido),
                ({'ps_snapshots': ['123 S\nno-pid ?']}, formato_invalido),
                ({'ps_snapshots': ['123 S\n456']}, formato_invalido),
                ({'ps_snapshots': ['123 S\n456 ?!']}, formato_invalido),
                ({'ps_snapshots': ['123 S\n456 ?E extra']}, formato_invalido),
                ({'ps_snapshots': ['123 S\n456 S', 'salida parcial']}, formato_invalido)):
            with self.subTest(cambios=cambios):
                self.config = dict(free=[39], cwd='ok', hook='', **cambios)
                (self.root / 'ps.index').unlink(missing_ok=True)
                self.assertEqual(self.ejecutar(), [])
                self.assertIn('EMERGENCIA work sin borrar: ' + motivo, self.log)

    def test_permisos_remote_run_y_work_cierran(self):
        self.copia()
        for ruta in (self.rr, self.rr / 'work'):
            for bit in (0o040, 0o010, 0o004, 0o001):
                with self.subTest(ruta=ruta.name, bit=oct(bit)):
                    ruta.chmod(0o700 | bit)
                    try:
                        self.assertEqual(self.ejecutar(), [])
                        self.assertIn('permisos', self.log)
                    finally:
                        ruta.chmod(0o700)

    def test_r3_df_fijo_no_frena_por_estimacion_y_rename(self):
        for nombre, horas in (('vieja', 9), ('intermedia', 8), ('nueva', 7)):
            self.copia(nombre, horas)
        self.tamanos_simulados(dict.fromkeys(('vieja', 'intermedia', 'nueva'), 11 * 1073741824))
        self.config['free'] = [39]
        self.ejecutar(dry=False)
        self.assertEqual(list((self.rr / 'work').iterdir()), [])
        self.assertEqual(self.log.count('renombrada '), 3)
        self.assertEqual(self.log.count('borrado '), 3)
        self.assertLess(self.log.index('/work/vieja a '), self.log.index('/work/intermedia a '))
        self.assertIn('3 copias; total 35433480192 bytes', self.log)
        self.assertNotIn('freno', self.log)
        self.assertIn('libre 39 GB', self.log)
        self.assertEqual((self.root / 'free.index').read_text(), '7')
        state = self.home / 'Library/Application Support/limpieza-disco'
        self.assertEqual(list(state.glob('borrando-*')), [])

    def test_freno_real_df_llega_antes_que_estimacion(self):
        for nombre, horas in (('vieja', 9), ('intermedia', 8), ('nueva', 7)):
            self.copia(nombre, horas)
        self.config['free'] = [39, 39, 60]
        self.ejecutar(dry=False)
        self.assertEqual(sorted(p.name for p in (self.rr / 'work').iterdir()), ['intermedia', 'nueva'])
        self.assertEqual(self.log.count('renombrada '), 1)
        self.assertIn('freno en 60 GB', self.log)
        self.assertEqual((self.root / 'free.index').read_text(), '3')

    def test_r3_estimacion_supera_objetivo_pero_sigue_hasta_df_60(self):
        for nombre, horas in (('vieja', 9), ('intermedia', 8), ('nueva', 7)):
            self.copia(nombre, horas)
        self.tamanos_simulados(dict.fromkeys(('vieja', 'intermedia', 'nueva'), 11 * 1073741824))
        self.config['free'] = [39, 39, 41, 41, 41, 41, 60]
        self.ejecutar(dry=False)
        self.assertEqual(list((self.rr / 'work').iterdir()), [])
        self.assertEqual(self.log.count('borrado '), 3)
        self.assertIn('freno en 60 GB (df)', self.log)
        self.assertEqual((self.root / 'free.index').read_text(), '7')

    def test_r3_dry_run_enumera_todo_sin_promesa_de_recuperacion(self):
        for nombre, horas in (('vieja', 9), ('intermedia', 8), ('nueva', 7)):
            self.copia(nombre, horas)
        self.tamanos_simulados(dict.fromkeys(('vieja', 'intermedia', 'nueva'), 11 * 1073741824))
        self.assertEqual(self.ejecutar(), ['vieja', 'intermedia', 'nueva'])
        self.assertEqual(len(list((self.rr / 'work').iterdir())), 3)
        self.assertNotIn('freno', self.log)

    def test_r3_solo_index_reciente_se_borra_en_emergencia(self):
        p = self.copia()
        git = p / '.git'
        git.mkdir()
        (git / 'index').write_text('refresco de stat')
        # Crear/reemplazar index también cambia el directorio .git.
        self.edad(p, 7)
        self.ejecutar(dry=False)
        self.assertFalse(p.exists(), self.log)
        self.assertIn('borrado ', self.log)

    def test_r3_metadatos_git_ignorados_sin_cambiar_modo_normal(self):
        p = self.copia(horas=8 * 24)
        git = p / '.git'
        git.mkdir()
        for nombre in ('index', 'FETCH_HEAD', 'ORIG_HEAD', 'index.lock'):
            (git / nombre).write_text('metadatos')
        self.edad(p, 8 * 24)
        self.assertEqual(self.ejecutar(), ['copia'])
        self.config['free'] = [40]
        (self.root / 'free.index').unlink()
        self.assertEqual(self.ejecutar(), [])

    def test_r3_cambio_reciente_fuera_de_git_incluso_profundo_se_conserva(self):
        p = self.copia()
        sub = p / 'src' / 'profundo'
        sub.mkdir(parents=True)
        for nombre in ('index', 'FETCH_HEAD', 'ORIG_HEAD', 'index.lock'):
            (sub / nombre).write_text('trabajo real')
        self.edad(sub, 7)
        self.edad(sub.parent, 7)
        self.edad(p, 7)
        self.ejecutar(dry=False)
        self.assertTrue(p.exists(), self.log)
        self.assertIn('algo cambió', self.log)

    def test_r3_git_head_reciente_sigue_vetando(self):
        p = self.copia()
        git = p / '.git'
        git.mkdir()
        (git / 'HEAD').write_text('ref: refs/heads/main')
        self.edad(p, 7)
        self.ejecutar(dry=False)
        self.assertTrue(p.exists(), self.log)
        self.assertIn('algo cambió', self.log)

    def test_r3_git_symlink_reciente_no_es_refresco_de_metadatos(self):
        p = self.copia()
        (p / '.git').symlink_to(self.root / 'git-externo')
        self.edad(p, 7)
        self.ejecutar(dry=False)
        self.assertTrue(p.exists(), self.log)
        self.assertIn('algo cambió', self.log)

    def test_r3_nombre_con_glob_no_oculta_git_anidado(self):
        p = self.copia('copia*')
        git = p / 'src' / '.git'
        git.mkdir(parents=True)
        (git / 'index').write_text('cambio fuera del .git de la copia')
        for ruta in (git, git.parent, p):
            self.edad(ruta, 7)
        self.ejecutar(dry=False)
        self.assertTrue(p.exists(), self.log)
        self.assertIn('algo cambió', self.log)

    def test_r3_nombre_con_metacaracteres_admite_index_reciente(self):
        p = self.copia('copia*[x]?')
        git = p / '.git'
        git.mkdir()
        (git / 'index').write_text('refresco de metadatos')
        self.edad(p, 7)
        self.ejecutar(dry=False)
        self.assertFalse(p.exists(), self.log)

    def test_r3_lock_en_subdirectorio_git_sigue_vetando(self):
        p = self.copia()
        refs = p / '.git' / 'refs'
        refs.mkdir(parents=True)
        (refs / 'main.lock').write_text('actualizando refs')
        self.edad(refs, 7)
        self.edad(refs.parent, 7)
        self.edad(p, 7)
        self.ejecutar(dry=False)
        self.assertTrue(p.exists(), self.log)
        self.assertIn('algo cambió', self.log)

    def test_log_normal_conserva_7_dias(self):
        self.config['free'] = [41]
        p = self.copia(horas=8 * 24)
        self.edad(p / 'dato', 48)
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('algo cambió en los últimos 7 días', self.log)
        self.edad(p / 'dato', 8 * 24)
        self.config['hook'] = 'mtime'
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('el mtime directo tiene menos de 7 días', self.log)

    def test_df_inicial_no_numerico_sale_1_antes_de_reglas(self):
        self.copia(horas=8 * 24)
        self.config['free'] = ['desconocido']
        self.assertEqual(self.ejecutar(rc=1), [])
        self.assertIn('sin borrar: espacio libre no verificable', self.log)
        self.assertNotIn('inicio (', self.log)
        self.assertFalse((self.root / 'lsof.calls').exists())

    def test_normal_y_frontera_40_conservan_siete_dias(self):
        for gb in (41, 40):
            with self.subTest(gb=gb):
                self.config['free'] = [gb]
                if not (self.rr / 'work/copia').exists():
                    self.copia()
                    self.copia('vieja', 8 * 24)
                self.assertEqual(self.ejecutar(), ['vieja'])
                self.assertNotIn('EMERGENCIA work', self.log)
                calls = (self.root / 'lsof.calls').read_text()
                self.assertNotIn('["-a", "-d", "cwd", "-Fn"]', calls)

    def test_emergencia_7h_si_media_hora_no_y_registro(self):
        vieja = self.copia('siete', 7)
        self.copia('media', 0.5)
        self.assertEqual(self.ejecutar(), ['siete'])
        self.assertIn('EMERGENCIA work', self.log)
        self.assertIn('último uso', self.log)
        self.assertIn('tamaño', self.log)
        self.assertIn('1 copias; total', self.log)
        self.assertIn('rename previo', self.log)
        self.assertTrue((vieja / 'dato').exists())
        calls = [json.loads(x) for x in (self.root / 'lsof.calls').read_text().splitlines()]
        self.assertEqual(calls.count(['-a', '-d', 'cwd', '-Fn']), 1)

    def test_lock_no_borrable(self):
        p = self.copia(horas=8 * 24)
        (p / '.remote-run.lock').write_text('desconocida')
        self.edad(p, 8 * 24)
        self.copia('libre')
        self.assertEqual(self.ejecutar(), ['libre'])

    def test_mirror_vivo_y_dudoso_protegidos(self):
        self.copia('viva', 8 * 24)
        self.copia('dudosa', 8 * 24)
        self.copia('libre')
        for nombre in ('viva', 'dudosa'):
            run = self.rr / 'runs' / nombre
            run.mkdir()
            (run / 'meta').write_text('mirror=remote-run/work/' + nombre + '\ncmd=true\n')
            (run / 'started').write_text(str(self.now))
            if nombre == 'viva':
                (run / 'pid').write_text(str(os.getpid()))
        self.assertEqual(self.ejecutar(), ['libre'])

    def test_cwd_real_descendiente_y_prefijo_hermano(self):
        p = self.copia(horas=8 * 24)
        sub = p / 'sub'
        sub.mkdir()
        self.edad(sub, 8 * 24)
        self.edad(p, 8 * 24)
        self.copia('copia-hermana')
        process = subprocess.Popen(['/bin/sleep', '120'], cwd=sub)
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        self.config['pid'] = process.pid
        self.assertEqual(self.ejecutar(), ['copia-hermana'])
        self.assertIn('cwd visible dentro', self.log)

    def test_cwd_real_directo(self):
        p = self.copia(horas=8 * 24)
        process = subprocess.Popen(['/bin/sleep', '120'], cwd=p)
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        self.config['pid'] = process.pid
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('cwd visible dentro', self.log)

    def test_cwd_realpath_resuelve_alias(self):
        p = self.copia(horas=8 * 24)
        alias = self.root / 'alias'
        alias.symlink_to(p, target_is_directory=True)
        self.config['cwd_path'] = str(alias)
        self.copia('libre')
        self.assertEqual(self.ejecutar(), ['libre'])

    def test_otros_umbrales_sin_cambios(self):
        for gb, umbrales in ((14, '1,180,1440,1440'), (15, '0,720,4320,4320'),
                             (39, '0,720,4320,4320'), (40, '0,720,4320,4320')):
            with self.subTest(gb=gb):
                self.config['free'] = [gb]
                self.ejecutar()
                self.assertIn('HARNESS_UMBRALES=' + umbrales, self.log)

    def test_cwd_falla_cerrado(self):
        self.copia(horas=8 * 24)
        for fallo in ('fail', 'warning', 'empty', 'malformed'):
            with self.subTest(fallo=fallo):
                self.config['cwd'] = fallo
                self.assertEqual(self.ejecutar(), [])

    def test_orden_ultimo_uso_y_freno_60_medido_tras_cada_copia(self):
        self.copia('a-mas-nueva', 7)
        self.copia('z-mas-vieja', 9)
        self.copia('m-intermedia', 8)
        # inicio, antes/después del primero, antes/después del segundo.
        self.config['free'] = [39, 39, 59, 59, 60]
        self.assertEqual(self.ejecutar(), ['z-mas-vieja', 'm-intermedia'])
        self.assertIn('freno en 60 GB', self.log)
        self.assertEqual((self.root / 'free.index').read_text(), '5')

    def test_freno_si_ya_se_recuperaron_60(self):
        self.copia()
        self.config['free'] = [39, 60]
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('freno en 60 GB', self.log)

    def test_espacio_no_verificable_detiene(self):
        self.copia()
        self.config['free'] = [39, 'desconocido']
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('espacio libre no verificable', self.log)

    def test_bloqueo_global_no_borra(self):
        self.copia(horas=8 * 24)
        run = self.rr / 'runs/dudosa'
        run.mkdir()
        (run / 'started').write_text(str(self.now))
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('bloqueo global', self.log)

    def test_emergencia_preparacion_sin_meta_20_min_no_bloquea(self):
        p = self.copia(horas=7)
        run = self.rr / 'runs' / 'preparacion'
        run.mkdir()
        self.edad(run, 20 / 60)
        self.ejecutar(dry=False)
        self.assertFalse(p.exists(), self.log)
        self.assertIn('borrado ', self.log)
        self.assertNotIn('regla 1 sin borrar: preparación', self.log)

    def test_emergencia_preparacion_sin_meta_5_min_bloquea(self):
        p = self.copia(horas=7)
        run = self.rr / 'runs' / 'preparacion'
        run.mkdir()
        self.edad(run, 5 / 60)
        self.ejecutar(dry=False)
        self.assertTrue((p / 'dato').exists(), self.log)
        self.assertNotIn('borrado ', self.log)
        self.assertIn('regla 1 sin borrar: preparación de menos de 15 min', self.log)
        self.assertIn('copia desconocida', self.log)

    def instalador(self, run, copia):
        # Así llega la invocación al intérprete de la Mini: código multilinea
        # seguido de la acción, la caché, el directorio de corrida, la copia y HEAD.
        codigo = 'import time\nprint("listo", flush=True)\ntime.sleep(120)\n'
        proceso = subprocess.Popen(['/usr/bin/python3', '-c', codigo,
                                    'instalar', 'remote-run/git-cache/' + 'a' * 64 + '.git',
                                    'remote-run/runs/' + run.name, 'remote-run/work/' + copia.name,
                                    'b' * 40], cwd=self.root, stdout=subprocess.PIPE)
        self.addCleanup(proceso.stdout.close)
        self.addCleanup(proceso.wait)
        self.addCleanup(proceso.terminate)
        self.assertTrue(select.select([proceso.stdout], [], [], 10)[0], 'instalador no arrancó')
        self.assertEqual(proceso.stdout.readline(), b'listo\n')
        self.config['ps_instalador'] = proceso.pid

    def test_emergencia_preparacion_5_min_con_copia_identificada_por_instalador(self):
        self.config['free'] = [14]
        activa = self.copia('activa-a1b2c3d4')
        libre = self.copia('libre')
        run = self.rr / 'runs' / '20000101-000000-a1b2c3'
        (run / 'git-input').mkdir(parents=True)
        self.edad(run, 5 / 60)
        self.instalador(run, activa)

        self.ejecutar(dry=False)
        self.assertTrue(activa.exists(), self.log)
        captura = (self.root / 'ps.instalador').read_bytes()
        self.assertFalse(libre.exists(), self.log + repr(captura))
        self.assertIn('conservo work/activa-a1b2c3d4: argumentos de git-cache instalar', self.log)

    def test_emergencia_instalador_de_otro_uid_conserva_veto(self):
        self.config['free'] = [14]
        activa = self.copia('activa')
        otra = self.copia('otra-a1b2c3d4')
        run = self.rr / 'runs' / '20000101-000000-a1b2c3'
        (run / 'git-input').mkdir(parents=True)
        self.edad(run, 5 / 60)
        self.config['ps_instalador_ajeno'] = (
            '/usr/bin/python3 -c codigo instalar remote-run/git-cache/' + 'a' * 64 + '.git '
            f'remote-run/runs/{run.name} remote-run/work/{otra.name} ' + 'b' * 40)

        self.ejecutar(dry=False)
        self.assertTrue(activa.exists() and otra.exists(), self.log)
        self.assertIn(f'en runs/{run.name} (copia desconocida)', self.log)

    def test_emergencia_instalador_vivo_protege_despues_de_una_hora(self):
        self.config['free'] = [14]
        activa = self.copia('activa-a1b2c3d4')
        libre = self.copia('libre')
        run = self.rr / 'runs' / '20000101-000000-a1b2c3'
        (run / 'git-preparado').mkdir(parents=True)
        # El meta de la misma corrida apunta a otra copia y su ventana expiró.
        (run / 'meta').write_text(f'mirror=remote-run/work/{libre.name}\ncmd=true\n')
        self.edad(run, 8)
        self.instalador(run, activa)

        self.ejecutar(dry=False)
        self.assertTrue(activa.exists(), self.log)
        self.assertFalse(libre.exists(), self.log)
        self.assertIn(f'conservo work/{activa.name}: argumentos de git-cache instalar', self.log)

    def test_emergencia_instalador_de_otra_corrida_conserva_veto(self):
        self.config['free'] = [14]
        activa = self.copia('activa-a1b2c3d4')
        libre = self.copia('libre')
        run = self.rr / 'runs' / '20000101-000000-a1b2c3'
        (run / 'git-preparado').mkdir(parents=True)
        self.edad(run, 2)
        otra = self.rr / 'runs' / '20000101-000000-ffffff'
        (otra / 'git-input').mkdir(parents=True)
        self.edad(otra, 5 / 60)
        self.instalador(run, activa)

        self.ejecutar(dry=False)
        self.assertTrue(activa.exists() and libre.exists(), self.log)
        self.assertIn(f'en runs/{otra.name} (copia desconocida)', self.log)
        self.assertIn(f'conservo work/{activa.name}: argumentos de git-cache instalar', self.log)

    def test_emergencia_fallo_al_leer_identidad_conserva_veto(self):
        self.config['free'] = [14]
        activa = self.copia('activa-a1b2c3d4')
        libre = self.copia('libre')
        run = self.rr / 'runs' / '20000101-000000-a1b2c3'
        (run / 'git-preparado').mkdir(parents=True)
        self.edad(run, 2)
        otra = self.rr / 'runs' / 'lectura-fallida'
        otra.mkdir()
        (otra / 'meta').write_text(f'mirror=remote-run/work/{activa.name}\ncmd=true\n')
        self.edad(otra, 5 / 60)
        self.instalador(run, activa)
        # El inventario inicial lee meta. La segunda lectura, desde el guion,
        # falla sólo para esta preparación, antes de poder atribuirle una copia.
        with (self.root / 'pao-inventario.py').open('a') as archivo:
            archivo.write('''
if __name__ == '<run_path>':
    espejo_original = espejo

    def espejo(ruta):
        if ruta.parent.name == 'lectura-fallida':
            raise OSError('lectura de meta fallida')
        return espejo_original(ruta)
''')

        self.ejecutar(dry=False)
        self.assertTrue(activa.exists() and libre.exists(), self.log)
        self.assertIn(f'no pude verificar la copia de la preparación en runs/{otra.name}', self.log)
        self.assertIn(f'conservo work/{activa.name}: argumentos de git-cache instalar', self.log)

    def test_emergencia_preparacion_20_min_con_copia_identificada_sin_procesos(self):
        self.config['free'] = [14]
        activa = self.copia('activa')
        libre = self.copia('libre')
        run = self.rr / 'runs' / 'preparacion'
        run.mkdir()
        (run / 'meta').write_text('mirror=remote-run/work/ACTIVA\ncmd=true\n')
        self.edad(run, 20 / 60)

        self.ejecutar(dry=False)
        self.assertTrue(activa.exists(), self.log)
        self.assertFalse(libre.exists(), self.log)
        self.assertIn('conservo work/ACTIVA: mirror de meta', self.log)

    def test_emergencia_preparacion_20_min_con_git_y_copia_desconocida_bloquea(self):
        self.config['free'] = [14]
        a = self.copia('a')
        b = self.copia('b')
        run = self.rr / 'runs' / 'preparacion'
        (run / 'git-input').mkdir(parents=True)
        self.edad(run, 20 / 60)

        self.ejecutar(dry=False)
        self.assertTrue(a.exists() and b.exists(), self.log)
        self.assertIn('preparación con artefactos de git en runs/preparacion (copia desconocida)', self.log)

    def test_preparacion_con_copia_identificada_y_otra_desconocida_bloquean(self):
        self.config['free'] = [14]
        activa = self.copia('activa')
        libre = self.copia('libre')
        run = self.rr / 'runs' / 'identificada'
        run.mkdir()
        (run / 'meta').write_text('mirror=remote-run/work/activa\ncmd=true\n')
        self.edad(run, 5 / 60)
        otra = self.rr / 'runs' / 'desconocida'
        otra.mkdir()
        self.edad(otra, 5 / 60)

        self.ejecutar(dry=False)
        self.assertTrue(activa.exists() and libre.exists(), self.log)
        self.assertIn('en runs/desconocida (copia desconocida)', self.log)

    def test_normal_preparacion_con_copia_identificada_solo_protege_su_copia(self):
        self.config['free'] = [40]
        activa = self.copia('activa', horas=8 * 24)
        otra_activa = self.copia('otra-activa', horas=8 * 24)
        libre = self.copia('libre', horas=8 * 24)
        for copia, minutos in ((activa, 5), (otra_activa, 20)):
            run = self.rr / 'runs' / copia.name
            run.mkdir()
            (run / 'meta').write_text(f'mirror=remote-run/work/{copia.name}\ncmd=true\n')
            self.edad(run, minutos / 60)

        self.ejecutar(dry=False)
        self.assertTrue(activa.exists() and otra_activa.exists(), self.log)
        self.assertFalse(libre.exists(), self.log)
        self.assertIn('conservo work/activa: mirror de meta', self.log)
        self.assertIn('conservo work/otra-activa: mirror de meta', self.log)

    def preparador(self, run, archivo_abierto=False):
        codigo = '''import sys
with open(sys.argv[1]) as archivo:
    print('listo', flush=True)
    sys.stdin.read()
'''
        directorio = run / 'git-input' if archivo_abierto else self.root
        if archivo_abierto:
            directorio.mkdir()
        archivo = directorio / 'history.bundle'
        archivo.write_text('preparando')
        process = subprocess.Popen(
            ['/usr/bin/python3', '-B', '-c', codigo, str(archivo)],
            cwd=self.root if archivo_abierto else run,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True)

        def terminar():
            if process.poll() is None:
                process.terminate()
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=10)

        self.addCleanup(terminar)
        # communicate no sirve aquí: cerraría stdin y terminaría el preparador.
        self.assertTrue(select.select([process.stdout], [], [], 10)[0], 'preparador no arrancó')
        self.assertEqual(process.stdout.readline(), 'listo\n')
        self.assertIsNone(process.poll())
        self.config.update(pid=process.pid, uso_real=True)
        self.edad(run, 20 / 60)
        datos = inv.inventariar(self.rr, copia_minutos=360)
        self.assertEqual(datos['corridas'][0]['clase'], 'preparacion-abortada')
        self.assertEqual(datos['proteccionCopias']['bloqueoGlobal'], [])
        return process

    def test_emergencia_preparacion_20_min_cwd_vivo_bloquea(self):
        p = self.copia()
        run = self.rr / 'runs' / 'preparacion'
        run.mkdir()
        self.preparador(run)
        self.ejecutar(dry=False)
        self.assertTrue((p / 'dato').exists(), self.log)
        self.assertIn('preparación con procesos vivos en runs/preparacion', self.log)
        self.assertNotIn('borrado ', self.log)

    def test_emergencia_preparacion_20_min_archivo_abierto_bloquea(self):
        p = self.copia()
        run = self.rr / 'runs' / 'preparacion'
        run.mkdir()
        self.preparador(run, archivo_abierto=True)
        self.ejecutar(dry=False)
        self.assertTrue((p / 'dato').exists(), self.log)
        self.assertIn('preparación con procesos vivos en runs/preparacion', self.log)
        self.assertNotIn('borrado ', self.log)

    def test_emergencia_preparacion_20_min_uso_no_verificable_bloquea(self):
        p = self.copia()
        run = self.rr / 'runs' / 'preparacion'
        run.mkdir()
        self.edad(run, 20 / 60)
        # Simula una lectura fallida de EN_USO al consultar la preparación.
        # Las consultas de otras guardas siguen funcionando.
        self.executable('grep', '''#!/bin/bash
if [[ "$*" == *'/runs/preparacion'* ]]; then exit 2; fi
exec /usr/bin/grep "$@"
''')
        self.ejecutar(dry=False)
        self.assertTrue((p / 'dato').exists(), self.log)
        self.assertIn('falló lectura de EN_USO (estado 2)', self.log)
        self.assertIn('preparación con procesos vivos en runs/preparacion', self.log)

    def test_emergencia_preparacion_20_min_captura_fallida_bloquea(self):
        p = self.copia()
        run = self.rr / 'runs' / 'preparacion'
        run.mkdir()
        self.edad(run, 20 / 60)
        self.config['uso_falla'] = True
        self.ejecutar(dry=False)
        self.assertTrue((p / 'dato').exists(), self.log)
        self.assertIn('para EN_USO o emitió diagnósticos', self.log)
        self.assertNotIn('borrado ', self.log)

    def test_normal_preparacion_sin_meta_20_min_bloquea(self):
        self.config['free'] = [40]
        p = self.copia(horas=8 * 24)
        run = self.rr / 'runs' / 'preparacion'
        run.mkdir()
        self.edad(run, 20 / 60)
        self.ejecutar(dry=False)
        self.assertTrue((p / 'dato').exists(), self.log)
        self.assertNotIn('borrado ', self.log)
        self.assertIn('regla 1 sin borrar: preparación de menos de 1 h', self.log)
        self.assertIn('copia desconocida', self.log)

    def test_corrida_nueva_sigue_vetando(self):
        self.copia()
        self.config['hook'] = 'run-mirror'
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('corrida nueva asociada', self.log)

    def test_corrida_nueva_sin_meta_sigue_vetando(self):
        self.copia()
        self.config['hook'] = 'run-sin-meta'
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('corrida nueva sin meta', self.log)

    def comprobar_corrida_publicada_con_mtime_viejo(self, libre, horas):
        propia = self.copia(horas=horas)
        ajena = self.copia('otra', horas=horas)
        self.config.update(free=[libre], hook='run-mirror-viejo')
        self.ejecutar(dry=False)
        self.assertTrue(propia.exists(), self.log)
        self.assertFalse(ajena.exists(), self.log)
        self.assertIn(f'no borro {propia}', self.log)
        self.assertIn('runs/nueva (fuera del inventario)', self.log)

    def test_corrida_publicada_con_mtime_viejo_emergencia(self):
        self.comprobar_corrida_publicada_con_mtime_viejo(libre=39, horas=8)

    def test_corrida_publicada_con_mtime_viejo_normal(self):
        self.comprobar_corrida_publicada_con_mtime_viejo(libre=40, horas=8 * 24)

    def test_corrida_fuera_del_inventario_con_meta_invalido_veta_todas(self):
        copias = (self.copia(), self.copia('otra'))
        self.config['hook'] = 'run-meta-invalido-viejo'
        self.ejecutar(dry=False)
        for copia in copias:
            self.assertTrue(copia.exists(), self.log)
            self.assertIn(f'no borro {copia}', self.log)
        self.assertIn('lectura o formato de meta no válido', self.log)
        self.assertIn('runs/nueva (fuera del inventario)', self.log)

    def corrida_terminal_vieja(self):
        run = self.rr / 'runs' / 'nueva'
        run.mkdir()
        (run / 'meta').write_text('mirror=remote-run/work/copia\ncmd=true\n')
        (run / 'exit').write_text('0\n')
        self.edad(run, 48)

    def test_corrida_inventariada_y_vieja_no_veta(self):
        copias = (self.copia(), self.copia('otra'))
        self.corrida_terminal_vieja()
        self.ejecutar(dry=False)
        for copia in copias:
            self.assertFalse(copia.exists(), self.log)
        self.assertNotIn('corrida nueva', self.log)

    def test_corrida_inventariada_mas_nueva_que_marca_veta_solo_su_copia(self):
        propia = self.copia()
        ajena = self.copia('otra')
        self.corrida_terminal_vieja()
        self.config['hook'] = 'run-inventariada-mtime'
        self.ejecutar(dry=False)
        self.assertTrue(propia.exists(), self.log)
        self.assertFalse(ajena.exists(), self.log)
        self.assertIn(f'no borro {propia}', self.log)
        self.assertIn('runs/nueva (mtime)', self.log)

    def test_find_hijo_reciente_veta(self):
        p = self.copia()
        self.edad(p / 'dato', 0.5)
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('algo cambió', self.log)

    def test_mtime_directo_repetido_veta(self):
        self.copia()
        self.config['hook'] = 'mtime'
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('mtime directo tiene menos', self.log)

    def test_lock_tardio_veta(self):
        self.copia()
        self.config['hook'] = 'lock'
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('apareció un lock', self.log)

    def test_inventario_umbral_explicito_y_sin_filtracion(self):
        self.copia('siete', 7)
        self.copia('cinco', 5)
        default = inv.inventariar(self.rr)
        self.assertTrue(all(x['clase'] == 'reciente' for x in default['copias']))
        emergencia = inv.inventariar(self.rr, copia_minutos=360)
        clases = {Path(x['ruta']).name: x['clase'] for x in emergencia['copias']}
        self.assertEqual(clases, {'siete': 'inactiva', 'cinco': 'reciente'})
        self.assertEqual(emergencia['reglas']['copiaDias'], .25)
        una_hora = inv.inventariar(self.rr, copia_minutos=60)
        self.assertEqual({x['clase'] for x in una_hora['copias']}, {'inactiva'})
        self.assertEqual(inv.inventariar(self.rr)['reglas']['copiaDias'], 7)
        with self.assertRaises(ValueError):
            inv.inventariar(self.rr, copia_minutos=1)


if __name__ == '__main__':
    unittest.main()
