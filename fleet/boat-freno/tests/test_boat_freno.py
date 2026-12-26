import contextlib
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

RAIZ = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('boat_freno', RAIZ / 'boat_freno.py')
freno = importlib.util.module_from_spec(spec)
spec.loader.exec_module(freno)

HORA = 3600
PAUSA_REAL = freno.PAUSA_S
PISO = 10
REPO = 'org-ejemplo/proyecto'
AVISO = 20
FLUJOS = ['nocturno.yml', 'a.yml']  # El orden es el de la configuración, no el alfabético.
FLUJO, FLUJO_2 = (f'workflow:{REPO}/{archivo}' for archivo in FLUJOS)
TOPES = {'org-ejemplo/uno': 4, 'org-ejemplo/dos': 2}
# Espaciado irregular: restaurar debe devolver el mismo archivo, byte por byte.
CONFIG_GESTOR = '''{ "boat": "/x/boat", "repos": [
  {"repo": "org-ejemplo/uno", "tope":4, "etiquetas": {"a": "large"}},
    {"repo": "org-ejemplo/dos",   "tope" : 2}],
  "nota": "ñ"}
'''
# Doble del gestor instalado: expone lo que el freno usa del real. MINIMO imita la versión que rechaza 0.
GESTOR = '''
from types import SimpleNamespace
class Archivos: pass
def configuracion(ruta, archivos):
    archivos.leer_llave(ruta)
    repos = [SimpleNamespace(tope=repo['tope']) for repo in archivos.leer_config(ruta)['repos']]
    if any(type(repo.tope) is not int or repo.tope < MINIMO for repo in repos): raise ValueError
    return SimpleNamespace(repos=repos)
'''
# Un solo doble para boat, boat-pool, gh y osascript. Todo su estado vive en $DOBLES.
DOBLE = r'''
import json, os, sys, time
from pathlib import Path
base, nombre, args = Path(os.environ['DOBLES']), Path(sys.argv[0]).name, sys.argv[1:]
with (base / 'llamadas').open('a') as registro:
    registro.write(' '.join([nombre, *args]).replace('\n', ' ') + '\n')
if (base / ('cuelga-' + nombre)).exists():
    time.sleep(8)
if (base / ('falla-' + nombre)).exists():
    sys.exit(f'fallo del doble {time.time_ns()}')
if (base / ('miente-' + nombre)).exists():
    sys.exit()
if nombre == 'boat':
    lecturas = (base / 'saldos').read_text().split('\n')
    if len(lecturas) > 1:
        (base / 'saldos').write_text('\n'.join(lecturas[1:]))
    print(lecturas[0])
elif nombre == 'boat-pool' and '--help' not in args:
    vms = json.loads((Path(os.environ['XDG_CONFIG_HOME']) / 'boat-pool/pool.json').read_text())['vms']
    for vm in vms:
        carpeta = Path(os.environ['XDG_STATE_HOME']) / 'boat-pool/vms' / vm['nombre']
        marca = carpeta / 'pausa.json'
        if args[1] not in (vm['nombre'], vm['repo']) or not (carpeta / 'registro.json').exists():
            continue
        if args[0] == 'pausar' and not marca.exists():
            marca.write_text(json.dumps({'desde': str(time.time_ns())}))
        elif args[0] == 'reanudar':
            marca.unlink()
elif nombre == 'gh':
    estado = base / 'workflow'
    if '/contents/' in args[-1]:
        print((base / 'gestor-en-main').read_text())
        sys.exit()
    if '/a.yml' in ' '.join(args):
        estado = base / 'workflow-2'
    if args[:3] == ['api', '-X', 'PUT']:
        estado.write_text({'disable': 'disabled_manually', 'enable': 'active'}[args[3].rsplit('/', 1)[1]])
    elif args[-1] == '.state':
        print(estado.read_text())
    else:
        print((base / 'permiso').read_text())
'''


class Interrupcion(BaseException):
    pass


def lectura(horas):
    return json.dumps({'creditBalanceSeconds': int(horas * HORA)})


class Base(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.base = Path(temporal.name).resolve()
        self.dobles, bin_ = self.base / 'dobles', self.base / 'bin'
        self.config = self.base / 'config/boat-freno/freno.json'
        self.pool_json = self.base / 'config/boat-pool/pool.json'
        self.estado = self.base / 'state/boat-freno'
        self.vms = self.base / 'state/boat-pool/vms'
        self.gestor = self.base / 'gestor/config.json'
        for carpeta in (self.dobles, bin_, self.config.parent, self.pool_json.parent, self.gestor.parent):
            carpeta.mkdir(parents=True)
        for nombre in ('boat', 'boat-pool', 'gh', 'osascript'):
            (bin_ / nombre).write_text(f'#!{sys.executable} -IB\n{DOBLE}')
            (bin_ / nombre).chmod(0o755)
        self.privado(self.gestor, CONFIG_GESTOR)
        self.programa(minimo=0)
        self.ajustes = {'piso_horas': PISO, 'aviso_horas': AVISO, 'org': 'org-ejemplo',
                        'gestor': {'programa': str(self.base / 'gestor/programa.py'),
                                   'configuraciones': [{'archivo': str(self.gestor), 'guiones_en_main': {}}]},
                        'workflows': [{'repo': REPO, 'archivo': archivo} for archivo in FLUJOS]}
        self.privado(self.config, json.dumps(self.ajustes))
        self.declarar('vm-1', 'vm-2')
        for nombre in ('workflow', 'workflow-2'):
            (self.dobles / nombre).write_text('active')
        (self.dobles / 'permiso').write_text('true')
        self.saldo(PISO - 1)
        self.g = f'gestor:{self.gestor}'
        for parche in (mock.patch.dict(os.environ, {
                'HOME': str(self.base), 'DOBLES': str(self.dobles), 'XDG_CONFIG_HOME': str(self.base / 'config'),
                'XDG_STATE_HOME': str(self.base / 'state'), 'PATH': f"{bin_}:{os.environ['PATH']}"}),
                mock.patch.object(freno, 'PAUSA_S', 0), mock.patch.object(freno, 'OSASCRIPT', str(bin_ / 'osascript'))):
            parche.start()
            self.addCleanup(parche.stop)

    def privado(self, ruta, texto):
        ruta.write_text(texto, encoding='utf-8')
        ruta.chmod(0o600)

    def programa(self, minimo):
        (self.base / 'gestor/programa.py').write_text(f'MINIMO = {minimo}\n{GESTOR}')

    def exigir_main(self, minimo):
        """La CI de un repo lee la configuración con el gestor de su `main`. Hay otro archivo que nadie más lee."""
        (self.dobles / 'gestor-en-main').write_text(f'MINIMO = {minimo}\n{GESTOR}')
        self.otro = self.gestor.with_name('otro.json')
        self.privado(self.otro, CONFIG_GESTOR)
        self.ajustes['gestor']['configuraciones'] = [
            {'archivo': str(self.gestor), 'guiones_en_main': {'org-ejemplo/uno': 'scripts/gestor.py'}},
            {'archivo': str(self.otro), 'guiones_en_main': {}}]
        self.privado(self.config, json.dumps(self.ajustes))

    def declarar(self, *nombres):
        self.privado(self.pool_json, json.dumps({'vms': [{'nombre': vm, 'repo': REPO} for vm in nombres]}))
        for vm in nombres:
            (self.vms / vm).mkdir(parents=True, exist_ok=True)
            (self.vms / vm / 'registro.json').write_text('{}')

    def saldo(self, *horas):
        self.lecturas(*map(lectura, horas))

    def lecturas(self, *textos):
        (self.dobles / 'saldos').write_text('\n'.join(textos))

    def correr(self, *args):
        self.salida, self.errores = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(self.salida), contextlib.redirect_stderr(self.errores):
            return freno.main(args)

    def llamadas(self, texto=''):
        ruta = self.dobles / 'llamadas'
        return [linea for linea in ruta.read_text().splitlines() if texto in linea] if ruta.exists() else []

    def piezas(self):
        return json.loads((self.estado / 'diario.json').read_text())['piezas']

    def topes(self):
        return {repo['repo']: repo['tope'] for repo in json.loads(self.gestor.read_text())['repos']}

    def pausadas(self):
        return sorted(ruta.parent.name for ruta in self.vms.glob('*/pausa.json'))

    def workflow(self):
        return (self.dobles / 'workflow').read_text()

    def avisos(self, texto):
        return len([linea for linea in self.llamadas('osascript') if texto in linea])

    def abrir(self):
        """Alguien enciende todo sin `boat-freno soltar`."""
        self.privado(self.gestor, CONFIG_GESTOR)
        for vm in self.pausadas():
            (self.vms / vm / 'pausa.json').unlink()
        for nombre in ('workflow', 'workflow-2'):
            (self.dobles / nombre).write_text('active')

    def recargar(self):
        """El saldo sube y una pasada lo confirma. La siguiente vuelve a encontrarlo en el piso."""
        self.saldo(AVISO + 1)
        self.assertEqual(self.correr('revisar'), 0, self.errores.getvalue())
        self.saldo(PISO - 1)

    def arbol(self):
        return {str(ruta.relative_to(self.base)): (ruta.lstat().st_mode, ruta.lstat().st_mtime_ns,
                                                  ruta.read_bytes() if ruta.is_file() else None)
                for ruta in self.base.rglob('*') if ruta != self.dobles / 'llamadas' and ruta != self.dobles}

    def assert_cortado(self):
        self.assertEqual(self.topes(), dict.fromkeys(TOPES, 0))
        self.assertEqual(self.pausadas(), ['vm-1', 'vm-2'])
        self.assertEqual(self.workflow(), 'disabled_manually')

    def assert_abierto(self):
        self.assertEqual(self.gestor.read_text(encoding='utf-8'), CONFIG_GESTOR)
        self.assertEqual(self.pausadas(), [])
        self.assertEqual(self.workflow(), 'active')


class Saldo(Base):
    def test_encima_no_corta(self):
        self.lecturas(json.dumps({'creditBalanceSeconds': PISO * HORA + 1}))
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_abierto()

    def test_justo_en_el_piso_corta_todo_en_orden(self):
        self.saldo(PISO)
        self.assertEqual(self.correr('revisar'), 0, self.errores.getvalue())
        self.assert_cortado()
        self.assertEqual(list(self.piezas()), [self.g, 'pool:vm-1', 'pool:vm-2', FLUJO, FLUJO_2])
        self.assertEqual([linea.split('/')[-2] for linea in self.llamadas('PUT')], FLUJOS)
        self.assertEqual(self.piezas()[self.g]['valor'], TOPES)
        self.assertEqual(self.gestor.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.gestor.read_text(encoding='utf-8'),
                         CONFIG_GESTOR.replace('"tope":4', '"tope":0').replace('"tope" : 2', '"tope" : 0'))
        self.assertEqual(self.llamadas('boat ')[0], 'boat --org org-ejemplo limits --json --no-update')
        self.assertEqual(len(self.llamadas('boat-pool')), 1, 'el proyecto se pausa con una sola orden')

    def test_debajo_corta_con_cero(self):
        self.saldo(0)
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()

    def test_una_sola_lectura_baja_no_corta(self):
        self.saldo(PISO - 1, PISO + 1)
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_abierto()
        self.lecturas(lectura(PISO - 1), '{}')
        self.assertEqual(self.correr('revisar'), 1)
        self.assert_abierto()

    def test_las_dos_lecturas_van_separadas(self):
        with mock.patch.object(freno, 'PAUSA_S', 7), mock.patch.object(freno.time, 'sleep') as dormir:
            self.correr('revisar')
        # `subprocess` también duerme mientras espera a sus hijos.
        self.assertEqual(dormir.call_args_list.count(mock.call(7)), 1)
        self.assertGreaterEqual(PAUSA_REAL, 1)

    def test_un_dato_malo_no_corta_y_sale_distinto_de_cero(self):
        for texto in ('', 'x', '[]', 'null', '{}', *('{"creditBalanceSeconds": %s}' % valor for valor in
                      ('null', '-1', '"5"', 'true', 'false', 'NaN', '-Infinity', '[]', '1' + '0' * 400))):
            with self.subTest(texto[:40]):
                self.lecturas(texto)
                self.assertEqual(self.correr('revisar'), 1)
                self.assertIn('sin lectura buena', self.errores.getvalue())
                self.assert_abierto()

    def test_boat_falla_o_se_cuelga(self):
        (self.dobles / 'falla-boat').touch()
        self.assertEqual(self.correr('revisar'), 1)
        (self.dobles / 'falla-boat').unlink()
        (self.dobles / 'cuelga-boat').touch()
        with mock.patch.object(freno.orden, '__defaults__', (1, '')):
            self.assertEqual(self.correr('revisar'), 1)
        self.assertIn('no terminó en 1 s', self.errores.getvalue())
        self.assert_abierto()

    def test_al_vencer_el_plazo_terminan_tambien_los_hijos(self):
        huella = self.base / 'huella'
        with self.assertRaises(freno.Fallo):
            freno.orden(['/bin/sh', '-c', '(sleep 2; touch "$0") & wait', str(huella)], 0.5)
        time.sleep(2)
        self.assertFalse(huella.exists())

    def test_avisa_una_vez_a_los_30_min_sin_lectura(self):
        self.lecturas('x')
        with mock.patch.object(freno.time, 'time') as reloj:
            for minuto, avisos in ((0, 0), (29, 0), (30, 1), (35, 1)):
                reloj.return_value = 1e9 + minuto * 60
                self.assertEqual(self.correr('revisar'), 1)
                self.assertEqual(len(self.llamadas('osascript')), avisos, minuto)
            self.saldo(AVISO + 1)
            self.assertEqual(self.correr('revisar'), 0)
            self.lecturas('x')
            reloj.return_value += 29 * 60
            self.correr('revisar')
            self.assertEqual(len(self.llamadas('osascript')), 1)

    def test_aviso_previo_una_sola_vez_y_sin_cortar(self):
        for horas, avisos in ((AVISO + 1, 0), (AVISO, 1), (PISO + 1, 1), (AVISO + 1, 1), (AVISO - 1, 2)):
            self.saldo(horas)
            self.assertEqual(self.correr('revisar'), 0)
            self.assertEqual(len(self.llamadas('osascript')), avisos, horas)
            self.assert_abierto()


class Corte(Base):
    def test_segunda_pasada_sin_efectos(self):
        self.correr('revisar')
        antes, avisos = self.arbol(), len(self.llamadas('osascript'))
        self.assertEqual(self.correr('revisar'), 0)
        despues = self.arbol()
        for arbol in (antes, despues):
            arbol.pop('state/boat-freno/estado.json')
            arbol.pop('state/boat-freno')
        self.assertEqual(despues, antes)
        self.assertEqual((len(self.llamadas('osascript')), avisos), (1, 1))
        self.assertEqual(len(self.llamadas('PUT')), 2)

    def test_gestor_que_no_acepta_cero(self):
        self.programa(minimo=1)
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual(self.gestor.read_text(encoding='utf-8'), CONFIG_GESTOR)
        self.assertEqual((self.pausadas(), self.workflow()), (['vm-1', 'vm-2'], 'disabled_manually'))
        self.assertNotIn(self.g, self.piezas())
        self.assertEqual(len(self.llamadas('no acepta tope 0')), 1)
        self.correr('revisar')
        self.assertEqual(len(self.llamadas('no acepta tope 0')), 1)
        self.programa(minimo=0)
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()

    def test_main_que_no_acepta_cero_deja_intacto_ese_archivo_y_corta_lo_demas(self):
        self.exigir_main(minimo=1)
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual(self.gestor.read_text(encoding='utf-8'), CONFIG_GESTOR)
        self.assertNotIn('"tope":4', self.otro.read_text(encoding='utf-8'))
        self.assertEqual((self.pausadas(), self.workflow()), (['vm-1', 'vm-2'], 'disabled_manually'))
        self.assertEqual(len(self.llamadas('main de org-ejemplo/uno no acepta tope 0')), 1)
        self.assertEqual(self.llamadas('/contents/')[0].split()[-1],
                         'repos/org-ejemplo/uno/contents/scripts/gestor.py?ref=main')
        self.exigir_main(minimo=0)
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()

    def test_main_que_no_se_pudo_leer_deja_intacto_ese_archivo(self):
        self.exigir_main(minimo=0)
        (self.dobles / 'gestor-en-main').unlink()
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual(self.gestor.read_text(encoding='utf-8'), CONFIG_GESTOR)

    def test_solo_da_ordenes_que_dejan_de_conceder(self):
        self.exigir_main(minimo=0)
        for orden in (['revisar', '--seco'], ['revisar'], ['estado'], ['soltar']):
            self.assertEqual(self.correr(*orden), 0, self.errores.getvalue())
        permitidas = ('boat --org org-ejemplo limits --json --no-update', 'boat-pool pausar ', 'boat-pool reanudar ',
                      'gh api repos/', 'gh api -H Accept: ', 'osascript ')
        flujo = f'gh api -X PUT repos/{REPO}/actions/workflows/'
        for llamada in self.llamadas():
            self.assertTrue(llamada.startswith(permitidas) or llamada.startswith(flujo)
                            and llamada.endswith(('/disable', '/enable')), llamada)

    def test_no_toca_nada_mas_del_pool(self):
        def resto():
            return {ruta: datos for ruta, datos in self.arbol().items() if 'boat-pool' in ruta
                    and not ruta.endswith(('/pausa.json', '/vm-1', '/vm-2'))}
        (self.vms.parent / 'cobertura.json').write_text('{}')
        antes = resto()
        self.assertIn('config/boat-pool/pool.json', antes)
        self.correr('revisar')
        self.assertEqual(self.pausadas(), ['vm-1', 'vm-2'])
        self.correr('soltar')
        self.assertEqual(resto(), antes)

    def test_lo_ya_apagado_se_anota_sin_valor_y_no_se_reabre(self):
        self.privado(self.gestor, CONFIG_GESTOR.replace('"tope":4', '"tope":0'))
        (self.vms / 'vm-1/pausa.json').write_text('{"desde": "ajena"}')
        (self.dobles / 'workflow').write_text('disabled_inactivity')
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual({nombre: registro.get('valor') for nombre, registro in self.piezas().items()},
                         {self.g: {'org-ejemplo/dos': 2}, 'pool:vm-1': None, 'pool:vm-2': {'pausa': False},
                          FLUJO: None, FLUJO_2: {'state': 'active'}})
        self.assertEqual(self.correr('estado'), 0)
        self.assertIn('pool:vm-1\tajena\tahora apagada\n', self.salida.getvalue())
        self.assertIn('sí, 3 piezas', self.salida.getvalue())
        self.assertEqual(self.correr('soltar'), 0)
        self.assertEqual(self.topes(), {'org-ejemplo/uno': 0, 'org-ejemplo/dos': 2})
        self.assertEqual((self.pausadas(), self.workflow()), (['vm-1'], 'disabled_inactivity'))

    def test_una_pieza_rota_no_frena_a_las_demas(self):
        for rota, intactas in (('falla-boat-pool', 'pool'), ('falla-gh', 'workflow')):
            with self.subTest(rota):
                self.setUp()
                (self.dobles / rota).touch()
                self.assertEqual(self.correr('revisar'), 1)
                self.assertEqual(self.topes(), dict.fromkeys(TOPES, 0))
                self.assertEqual(self.pausadas(), [] if intactas == 'pool' else ['vm-1', 'vm-2'])
                self.assertEqual(self.workflow(), 'active' if intactas == 'workflow' else 'disabled_manually')
                (self.dobles / rota).unlink()
                self.assertEqual(self.correr('revisar'), 0)
                self.assert_cortado()
        self.setUp()
        self.gestor.chmod(0o644)
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual((self.pausadas(), self.workflow()), (['vm-1', 'vm-2'], 'disabled_manually'))

    def test_pool_json_ilegible_avisa_y_corta_lo_demas(self):
        self.privado(self.pool_json, '{')
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual((self.topes(), self.workflow()), (dict.fromkeys(TOPES, 0), 'disabled_manually'))
        self.assertEqual(len(self.llamadas('osascript')), 2)

    def test_una_vm_declarada_despues_tambien_se_pausa_sin_tocar_la_soltada(self):
        self.correr('revisar')
        (self.vms / 'vm-1/pausa.json').unlink()
        self.declarar('vm-1', 'vm-2', 'vm-3')
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.pausadas(), ['vm-2', 'vm-3'])
        self.assertEqual(self.avisos('Cortado: pool:vm-3'), 1)

    def test_una_vm_sin_registro_no_se_toca_hasta_que_la_registran(self):
        (self.vms / 'vm-1/registro.json').unlink()
        self.assertEqual(self.correr('revisar'), 0, self.errores.getvalue())
        self.assertNotIn('pool:vm-1', self.piezas())
        self.declarar('vm-1', 'vm-2')
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()

    def test_una_pausa_ilegible_no_impide_pausar_las_demas(self):
        # Para el pool basta con que el archivo exista.
        (self.vms / 'vm-1/pausa.json').write_text('{')
        self.assertEqual(self.correr('revisar'), 0, self.errores.getvalue())
        self.assert_cortado()
        self.assertEqual(self.correr('soltar'), 0)
        self.assertEqual(self.pausadas(), ['vm-1'])

    def test_una_vm_que_no_quedo_en_pausa_no_cuenta_como_cortada(self):
        (self.dobles / 'miente-boat-pool').touch()
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual(self.piezas()['pool:vm-1']['estado'], 'cortando')
        self.assertEqual(self.avisos('no dejó la VM en pausa'), 2)

    def test_un_gestor_que_lee_otro_tope_no_vale(self):
        programa = self.base / 'gestor/programa.py'
        programa.write_text(programa.read_text().replace("tope=repo['tope']", "tope=max(1, repo['tope'])"))
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual(self.gestor.read_text(encoding='utf-8'), CONFIG_GESTOR)

    def test_cambio_del_gestor_durante_el_corte_no_se_pisa(self):
        ajena = CONFIG_GESTOR.replace('"tope":4', '"tope":9')
        original = freno.Freno.anotar

        def cambiar(objeto, nombre, **campos):
            original(objeto, nombre, **campos)
            if nombre == self.g and self.gestor.read_text(encoding='utf-8') == CONFIG_GESTOR:
                self.privado(self.gestor, ajena)
        with mock.patch.object(freno.Freno, 'anotar', cambiar):
            self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual(self.gestor.read_text(encoding='utf-8'), ajena)
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.piezas()[self.g]['valor'], {**TOPES, 'org-ejemplo/uno': 9})

    def test_un_candado_evita_dos_pasadas(self):
        self.estado.mkdir(parents=True)
        with (self.estado / 'candado').open('a') as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            self.assertEqual(self.correr('revisar'), 75)
            self.assertEqual(self.correr('soltar'), 75)
        self.assert_abierto()

    def test_configuracion_mala_no_corta_y_avisa_una_vez(self):
        enlace = self.base / 'otro.json'
        self.privado(enlace, json.dumps(self.ajustes))

        def enlazar():
            self.config.unlink()
            self.config.symlink_to(enlace)
        for nombre, romper in (
                ('permisos', lambda: self.config.chmod(0o640)), ('enlace', enlazar), ('ausente', lambda: self.config.unlink()),
                ('json', lambda: self.config.write_text('{')),
                *((f'piso {valor}', lambda valor=valor: self.config.write_text(
                    json.dumps({**self.ajustes, 'piso_horas': valor}))) for valor in (None, 0, -1, '10', True, AVISO)),
                ('org', lambda: self.config.write_text(json.dumps({**self.ajustes, 'org': '--org'}))),
                ('clave', lambda: self.config.write_text(json.dumps({**self.ajustes, 'otra': 1})))):
            with self.subTest(nombre):
                self.setUp()
                romper()
                self.assertEqual((self.correr('revisar'), self.correr('revisar')), (2, 2))
                self.assertEqual(len(self.llamadas('osascript')), 1)
                self.assertFalse(self.llamadas('boat '))
                self.assert_abierto()

    def test_diario_danado_no_corta(self):
        self.estado.mkdir(parents=True)
        for pieza in ('"x": {}', '"pool:vm-1": {"estado": "cortada"}'):
            with self.subTest(pieza):
                self.privado(self.estado / 'diario.json', '{"soltado": false, "piezas": {%s}}' % pieza)
                self.assertEqual(self.correr('revisar'), 2)
                self.assert_abierto()

    def test_aviso_sin_entregar_se_reintenta(self):
        self.privado(self.config, '{')
        (self.dobles / 'falla-osascript').touch()
        self.correr('revisar')
        (self.dobles / 'falla-osascript').unlink()
        self.correr('revisar')
        self.correr('revisar')
        self.assertEqual(len(self.llamadas('osascript')), 2)


class Episodios(Base):
    def test_lo_abierto_por_fuera_se_corta_otra_vez_y_se_avisa(self):
        self.correr('revisar')
        self.abrir()
        self.privado(self.gestor, CONFIG_GESTOR.replace('"tope":4', '"tope":9'))
        self.recargar()
        self.assertEqual((self.pausadas(), self.workflow()), ([], 'active'))
        self.assertEqual(self.correr('revisar'), 0, self.errores.getvalue())
        self.assert_cortado()
        self.assertEqual(self.avisos('Saldo en el piso'), 2)
        self.assertEqual(self.correr('soltar'), 0)
        self.assertEqual(self.topes(), {**TOPES, 'org-ejemplo/uno': 9})
        self.assertEqual((self.pausadas(), self.workflow()), ([], 'active'))

    def test_lo_soltado_se_corta_otra_vez_y_se_avisa(self):
        self.correr('revisar')
        self.correr('soltar')
        self.recargar()
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()
        self.assertEqual(self.avisos('Saldo en el piso'), 2)

    def test_un_gestor_encendido_en_parte_se_corta_y_restaura_entero(self):
        self.correr('revisar')
        self.privado(self.gestor, CONFIG_GESTOR.replace('"tope":4', '"tope":9').replace('"tope" : 2', '"tope" : 0'))
        self.recargar()
        self.recargar()
        self.assertEqual(self.topes(), {'org-ejemplo/uno': 9, 'org-ejemplo/dos': 0})
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.topes(), dict.fromkeys(TOPES, 0))
        self.assertEqual(self.piezas()[self.g]['valor'], {'org-ejemplo/uno': 9, 'org-ejemplo/dos': 2})
        self.assertEqual(self.avisos('Saldo en el piso'), 2)
        self.assertEqual(self.correr('soltar'), 0)
        self.assertEqual(self.topes(), {'org-ejemplo/uno': 9, 'org-ejemplo/dos': 2})

    def test_un_repo_que_alguien_abrio_y_volvio_a_cerrar_no_se_reabre(self):
        self.correr('revisar')
        cerrado = self.gestor.read_text(encoding='utf-8')
        self.privado(self.gestor, cerrado.replace('"tope":0', '"tope":4'))
        self.recargar()
        self.privado(self.gestor, cerrado)
        self.correr('revisar')
        self.assertEqual(self.correr('soltar'), 0)
        self.assertEqual(self.topes(), {'org-ejemplo/uno': 0, 'org-ejemplo/dos': 2})

    def test_lo_que_sigue_apagado_conserva_su_registro(self):
        self.correr('revisar')
        antes = self.piezas()
        self.recargar()
        self.assertEqual(self.piezas(), antes)
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.piezas(), antes)
        self.assertEqual(self.correr('soltar'), 0)
        self.assert_abierto()

    def test_una_sola_lectura_alta_no_empieza_otro_episodio(self):
        self.correr('revisar')
        self.abrir()
        self.saldo(PISO + 1, PISO - 1)
        lecturas = len(self.llamadas('boat '))
        self.correr('revisar')
        self.assertEqual(len(self.llamadas('boat ')) - lecturas, 2)
        self.correr('revisar')
        self.assert_abierto()

    def test_lo_que_no_se_pudo_leer_al_recargar_conserva_su_registro(self):
        self.correr('revisar')
        antes = self.piezas()
        self.abrir()
        (self.dobles / 'falla-gh').touch()
        self.recargar()
        self.assertEqual(self.piezas(), {flujo: antes[flujo] for flujo in (FLUJO, FLUJO_2)})
        (self.dobles / 'falla-gh').unlink()
        self.recargar()
        self.assertEqual(self.piezas(), {})

    def test_el_segundo_corte_pausa_el_proyecto_con_una_sola_orden(self):
        self.declarar('vm-1', 'vm-2', 'vm-3')
        self.correr('revisar')
        for vm in ('vm-1', 'vm-3'):
            (self.vms / vm / 'pausa.json').unlink()
        self.recargar()
        self.correr('revisar')
        self.assertEqual(self.pausadas(), ['vm-1', 'vm-2', 'vm-3'])
        self.assertEqual(self.llamadas('boat-pool pausar'), [f'boat-pool pausar {REPO}'] * 2)

    def test_el_aviso_de_corte_sin_entregar_se_reintenta(self):
        (self.dobles / 'falla-osascript').touch()
        self.correr('revisar')
        (self.dobles / 'falla-osascript').unlink()
        for _ in range(2):
            self.assertEqual(self.correr('revisar'), 0)
            self.assertEqual(self.avisos('Saldo en el piso'), 2)

    def test_una_pieza_que_no_se_puede_cortar_avisa_en_cada_episodio(self):
        # Sin nada en el diario, sólo los avisos dicen que hubo un episodio.
        self.programa(minimo=1)
        self.declarar()
        self.privado(self.config, json.dumps({**self.ajustes, 'workflows': []}))
        self.correr('revisar')
        self.saldo(PISO + 1, PISO - 1)
        self.correr('revisar')
        self.correr('revisar')
        self.assertEqual(self.avisos('no acepta tope 0'), 1)
        self.recargar()
        self.correr('revisar')
        self.assertEqual(self.avisos('no acepta tope 0'), 2)

    def test_respeta_lo_que_ya_estaba_apagado_y_alguien_abre(self):
        (self.vms / 'vm-1/pausa.json').write_text('{"desde": "ajena"}')
        (self.dobles / 'workflow').write_text('disabled_manually')
        self.correr('revisar')
        (self.vms / 'vm-1/pausa.json').unlink()
        (self.dobles / 'workflow').write_text('active')
        for _ in range(2):
            self.assertEqual(self.correr('revisar'), 0)
            self.assertEqual((self.pausadas(), self.workflow()), (['vm-2'], 'active'))
            for nombre in ('pool:vm-1', FLUJO):
                self.assertEqual(self.avisos(f'Sigue encendido y no se corta: {nombre}'), 1)
        self.correr('revisar', '--seco')
        self.assertIn('sin_lugar: sigue abierta pool:vm-1', self.salida.getvalue())
        self.assertEqual(self.correr('soltar', 'pool:vm-1'), 0)
        self.assertEqual(self.pausadas(), ['vm-2'])
        self.assertEqual(self.correr('soltar'), 0, self.errores.getvalue())
        self.assert_abierto()
        self.recargar()
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()

    def test_avisa_una_vez_por_episodio_de_lo_que_sigue_encendido(self):
        nuevo = '"repos": [{"repo": "org-ejemplo/tres", "tope": 3},'
        self.correr('revisar')
        self.privado(self.gestor, self.gestor.read_text(encoding='utf-8').replace('"repos": [', nuevo))
        (self.vms / 'vm-1/pausa.json').unlink()
        self.correr('soltar', 'pool:vm-2')
        for _ in range(2):
            self.assertEqual(self.correr('revisar'), 0)
            self.assertEqual(self.avisos('Sigue encendido'), 2)
        for nombre in (f'{self.g} (org-ejemplo/tres)', 'pool:vm-1'):
            self.assertEqual(self.avisos(f'Sigue encendido y no se corta: {nombre}'), 1)
        self.assertEqual((self.topes()['org-ejemplo/tres'], self.pausadas()), (3, []))
        self.recargar()
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.piezas()[self.g]['valor'], {**TOPES, 'org-ejemplo/tres': 3})
        self.assertEqual((set(self.topes().values()), self.pausadas()), ({0}, ['vm-1', 'vm-2']))
        (self.vms / 'vm-1/pausa.json').unlink()
        self.correr('revisar')
        self.assertEqual(self.avisos('Sigue encendido y no se corta: pool:vm-1'), 2)

    def test_avisa_de_cada_repo_abierto_en_un_mismo_gestor(self):
        self.correr('revisar')
        self.privado(self.gestor, CONFIG_GESTOR)
        for _ in range(2):
            self.assertEqual(self.correr('revisar'), 0)
            self.assertEqual(self.avisos('Sigue encendido'), 2)

    def test_un_error_de_texto_variable_avisa_una_vez_por_pieza(self):
        self.correr('revisar')
        (self.dobles / 'falla-gh').touch()
        for _ in range(3):
            self.assertEqual(self.correr('revisar'), 1)
            self.assertEqual(self.avisos('No se pudo comprobar'), 2)
        ultimo = self.errores.getvalue().strip().rsplit('fallo del doble ', 1)[1]
        self.correr('estado')
        self.assertIn(f'fallo del doble {ultimo}\n', self.salida.getvalue())

    def test_un_fallo_que_vuelve_tras_recuperarse_la_pieza_avisa_otra_vez(self):
        self.correr('revisar')
        for avisos in (2, 4):
            (self.dobles / 'falla-gh').touch()
            self.correr('revisar')
            self.assertEqual(self.avisos('No se pudo comprobar'), avisos)
            (self.dobles / 'falla-gh').unlink()
            self.assertEqual(self.correr('revisar'), 0)

    def test_no_poder_cortar_y_no_poder_comprobar_son_avisos_distintos(self):
        self.programa(minimo=1)
        self.correr('revisar')
        self.programa(minimo=0)
        olvidar = freno.Freno.olvidar

        def interrumpir(objeto, clave):
            if self.g in clave:
                raise Interrupcion
            olvidar(objeto, clave)
        with mock.patch.object(freno.Freno, 'olvidar', interrumpir), self.assertRaises(Interrupcion):
            self.correr('revisar')
        self.gestor.chmod(0o644)
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual((self.avisos('No se pudo cortar'), self.avisos('No se pudo comprobar')), (1, 1))

    def test_un_rearme_interrumpido_tras_el_diario_no_calla_el_corte_siguiente(self):
        self.correr('revisar')
        self.abrir()
        self.saldo(AVISO + 1)
        guardar = freno.Freno.guardar

        def interrumpir(objeto, nombre, valor):
            guardar(objeto, nombre, valor)
            if nombre == 'diario.json':
                raise Interrupcion
        with mock.patch.object(freno.Freno, 'guardar', interrumpir), self.assertRaises(Interrupcion):
            self.correr('revisar')
        self.saldo(PISO - 1)
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()
        self.assertEqual(self.avisos('Saldo en el piso'), 2)

    def test_un_soltar_que_fallo_entero_no_sigue_vigente_tras_la_recarga(self):
        self.ajustes['gestor']['configuraciones'], self.ajustes['workflows'] = [], []
        self.privado(self.config, json.dumps(self.ajustes))
        self.correr('revisar')
        (self.dobles / 'falla-boat-pool').touch()
        self.assertEqual(self.correr('soltar'), 1)
        (self.dobles / 'falla-boat-pool').unlink()
        self.recargar()
        self.declarar('vm-1', 'vm-2', 'vm-3')
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.pausadas(), ['vm-1', 'vm-2', 'vm-3'])

    def test_avisa_si_no_puede_comprobar_lo_cortado(self):
        self.correr('revisar')
        self.gestor.chmod(0o644)
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual(self.avisos('No se pudo comprobar gestor:'), 1)

    def test_lee_un_diario_del_formato_anterior(self):
        self.correr('revisar')
        ruta = self.estado / 'diario.json'
        self.privado(ruta, json.dumps({'soltado': False, 'piezas': {
            nombre: {'estado': 'cortada', 'valor': registro['valor'], 'marca': registro['marca'], 'avisada': True}
            for nombre, registro in self.piezas().items()}}))
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.correr('soltar'), 0)
        self.assert_abierto()


class Interrupciones(Base):
    def interrumpir(self, orden, limite, despues):
        """Corta la ejecución antes o después de su efecto número `limite`. Devuelve si llegó a cortarla."""
        cuenta = iter(range(limite + 1))
        reales = {nombre: getattr(freno, nombre) for nombre in ('escribir', 'orden')}

        def envolver(real):
            def efecto(*args, **kwargs):
                ultimo = next(cuenta) == limite
                if ultimo and not despues:
                    raise Interrupcion
                resultado = real(*args, **kwargs)
                if ultimo:
                    raise Interrupcion
                return resultado
            return efecto
        with mock.patch.multiple(freno, **{nombre: envolver(real) for nombre, real in reales.items()}):
            try:
                self.correr(orden)
            except Interrupcion:
                return True
        return False

    def recorrer(self, orden, comprobar, despues, preparar=lambda: None):
        for limite in range(100):
            with self.subTest(limite=limite):
                self.setUp()
                preparar()
                if not self.interrumpir(orden, limite, despues):
                    self.assertGreater(limite, 8)
                    return
                comprobar()
        self.fail('la orden no terminó')

    def corte_reanudado(self):
        self.assertEqual(self.correr('revisar'), 0, self.errores.getvalue())
        self.assert_cortado()
        self.assertEqual(self.piezas()[self.g]['valor'], TOPES)
        self.assertEqual({registro['estado'] for registro in self.piezas().values()}, {'cortada'})
        self.assertEqual(self.correr('soltar'), 0, self.errores.getvalue())
        self.assert_abierto()

    def suelta_reanudada(self):
        # La pasada del LaunchAgent puede llegar antes que la persona: no debe volver a cortar.
        antes = self.topes(), self.pausadas(), self.workflow()
        soltado = json.loads((self.estado / 'diario.json').read_text())['soltado']
        self.correr('revisar')
        self.assertEqual((self.topes(), self.pausadas(), self.workflow()), antes, soltado)
        self.assertEqual(self.correr('soltar'), 0, self.errores.getvalue())
        self.assert_abierto()

    def test_corte_interrumpido_antes_de_cada_paso(self):
        self.recorrer('revisar', self.corte_reanudado, despues=False)

    def test_corte_interrumpido_despues_de_cada_paso(self):
        self.recorrer('revisar', self.corte_reanudado, despues=True)

    def test_soltar_interrumpido_antes_de_cada_paso(self):
        self.recorrer('soltar', self.suelta_reanudada, False, lambda: self.correr('revisar'))

    def test_soltar_interrumpido_despues_de_cada_paso(self):
        self.recorrer('soltar', self.suelta_reanudada, True, lambda: self.correr('revisar'))

    def test_soltar_una_pieza_a_medias_e_interrumpirse_no_la_vuelve_a_cortar(self):
        with mock.patch.object(freno.Gestor, 'marca', side_effect=Interrupcion), self.assertRaises(Interrupcion):
            self.correr('revisar')
        self.assertEqual(self.piezas()[self.g]['estado'], 'cortando')
        with mock.patch.object(freno.Gestor, 'encender', autospec=True, side_effect=freno.Gestor.encender) as encender:
            real = encender.side_effect

            def restaurar(*args):
                real(*args)
                raise Interrupcion
            encender.side_effect = restaurar
            with self.assertRaises(Interrupcion):
                self.correr('soltar', self.g)
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.topes(), TOPES)

    def test_un_reemplazo_fallido_deja_el_archivo_entero(self):
        antes = self.arbol()
        with mock.patch.object(freno.os, 'replace', side_effect=OSError), self.assertRaises(OSError):
            freno.escribir(self.gestor, 'a medias')
        self.assertEqual(self.gestor.read_text(encoding='utf-8'), CONFIG_GESTOR)
        self.assertEqual(self.arbol().keys(), antes.keys())


class Soltar(Base):
    def test_soltar_todo_restaura_y_no_vuelve_a_cortar(self):
        self.correr('revisar')
        self.assertEqual(self.correr('soltar'), 0)
        self.assert_abierto()
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_abierto()
        self.assertEqual(self.correr('soltar'), 0)
        self.assertIn('nada que soltar', self.salida.getvalue())
        # También vale para lo que aún no estaba en el diario.
        self.declarar('vm-1', 'vm-2', 'vm-3')
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.pausadas(), [])

    def test_soltar_sin_nada_cortado_no_desarma_el_freno(self):
        for vm in ('vm-1', 'vm-2'):
            (self.vms / vm / 'pausa.json').write_text('{"desde": "ajena"}')
        for nombre in ('workflow', 'workflow-2'):
            (self.dobles / nombre).write_text('disabled_manually')
        self.programa(minimo=1)
        self.assertEqual(self.correr('revisar'), 1)
        self.assertEqual({registro['estado'] for registro in self.piezas().values()}, {'ajena'})
        self.assertEqual(self.correr('soltar'), 0)
        self.assertIn('nada que soltar', self.salida.getvalue())
        self.programa(minimo=0)
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()

    def test_soltar_una_deja_las_demas_cortadas(self):
        self.correr('revisar')
        self.assertEqual(self.correr('soltar', 'pool:vm-1'), 0)
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.pausadas(), ['vm-2'])
        self.assertEqual((self.topes(), self.workflow()), (dict.fromkeys(TOPES, 0), 'disabled_manually'))
        self.assertEqual(self.correr('soltar', 'pool:vm-1'), 64)

    def test_no_pisa_un_cambio_ajeno(self):
        self.correr('revisar')
        self.privado(self.gestor, self.gestor.read_text(encoding='utf-8').replace('"tope":0', '"tope":9'))
        (self.vms / 'vm-1/pausa.json').write_text('{"desde": "ajena"}')
        (self.dobles / 'workflow').write_text('disabled_inactivity')
        self.assertEqual(self.correr('soltar'), 0)
        self.assertEqual(self.topes(), {'org-ejemplo/uno': 9, 'org-ejemplo/dos': 2})
        self.assertEqual((self.pausadas(), self.workflow()), (['vm-1'], 'disabled_inactivity'))
        self.assertEqual(self.salida.getvalue().count('no se toca'), 3)

    def test_respeta_lo_que_alguien_solto_por_fuera(self):
        self.correr('revisar')
        self.privado(self.gestor, CONFIG_GESTOR)
        (self.vms / 'vm-1/pausa.json').unlink()
        (self.dobles / 'workflow').write_text('active')
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.gestor.read_text(encoding='utf-8'), CONFIG_GESTOR)
        self.assertEqual((self.pausadas(), self.workflow()), (['vm-2'], 'active'))

    def test_el_saldo_alto_rearma_lo_soltado_y_no_suelta_lo_cortado(self):
        self.correr('revisar')
        self.correr('soltar', 'pool:vm-1')
        self.saldo(PISO + 1, PISO - 1)
        self.correr('revisar')
        self.assertIn('pool:vm-1', self.piezas(), 'una sola lectura alta no rearma')
        self.saldo(PISO + 1)
        self.assertEqual(self.correr('revisar'), 0)
        self.assertEqual(self.pausadas(), ['vm-2'])
        self.assertEqual(self.workflow(), 'disabled_manually')
        self.saldo(PISO - 1)
        self.assertEqual(self.correr('revisar'), 0)
        self.assert_cortado()
        # El rearme conservó los valores anteriores de lo que seguía cortado.
        self.assertEqual(self.correr('soltar'), 0)
        self.assert_abierto()

    def test_soltar_no_necesita_la_configuracion(self):
        self.correr('revisar')
        self.config.unlink()
        self.assertEqual(self.correr('soltar'), 0)
        self.assert_abierto()

    def test_lo_que_no_se_pudo_soltar_sigue_cortado(self):
        self.correr('revisar')
        (self.dobles / 'falla-gh').touch()
        self.assertEqual(self.correr('soltar'), 1)
        (self.dobles / 'falla-gh').unlink()
        self.assertEqual(self.workflow(), 'disabled_manually')
        self.assertEqual(self.correr('soltar'), 0)
        self.assert_abierto()


class Consulta(Base):
    def test_seco_no_escribe_nada(self):
        cortar = lambda: self.correr('revisar')
        for nombre, preparar, horas, codigo, texto in (
                ('bajo', lambda: None, PISO - 1, 0, 'ahora cortaría'),
                ('alto', lambda: None, PISO + 1, 0, 'ahora no cortaría'),
                ('cortado', cortar, PISO - 1, 0, 'cortada'),
                ('ya apagada', lambda: (self.vms / 'vm-1/pausa.json').write_text('{}'), PISO - 1, 0, 'ya estaba apagada'),
                ('recargado', lambda: (cortar(), self.correr('soltar', 'pool:vm-1')), AVISO + 1, 0, 'ahora no cortaría'),
                ('gestor viejo', lambda: self.programa(minimo=1), PISO - 1, 1, ''),
                ('main atrasado', lambda: self.exigir_main(minimo=1), PISO + 1, 1, ''),
                ('aviso', lambda: None, AVISO - 5, 0, 'faltan 0.0 h para el aviso (20 h) y 5.0 h para el corte (10 h)'),
                ('sin permiso', lambda: (self.dobles / 'permiso').write_text('false'), PISO - 1, 1, ''),
                ('configuración mala', lambda: self.config.chmod(0o644), PISO - 1, 2, '')):
            with self.subTest(nombre):
                self.setUp()
                preparar()
                self.saldo(horas)
                antes, avisos = self.arbol(), len(self.llamadas('osascript'))
                self.assertEqual(self.correr('revisar', '--seco'), codigo, self.errores.getvalue())
                self.assertEqual(self.arbol(), antes)
                self.assertEqual(len(self.llamadas('osascript')), avisos)
                self.assertIn(texto, self.salida.getvalue())
        self.setUp()
        self.lecturas('x')
        self.assertEqual(self.correr('revisar', '--seco'), 1)
        self.assertIn('se cortaría', self.salida.getvalue())

    def test_seco_falla_si_no_puede_escribir_junto_al_gestor(self):
        self.gestor.parent.chmod(0o500)
        self.addCleanup(self.gestor.parent.chmod, 0o700)
        self.assertEqual(self.correr('revisar', '--seco'), 1)
        self.assertIn('sin permiso para escribir', self.errores.getvalue())

    def test_seco_dice_que_contestaria_el_pool(self):
        self.correr('revisar', '--seco')
        self.assertIn(f'{REPO}\t2 VM\tun pedido recibiría sin_vm', self.salida.getvalue())
        (self.vms / 'vm-1/enferma.json').touch()
        self.correr('revisar', '--seco')
        self.assertIn('recibiría enferma', self.salida.getvalue())
        self.correr('revisar')
        self.correr('soltar', 'pool:vm-1')
        self.correr('revisar', '--seco')
        self.assertIn('sin_lugar: sigue abierta pool:vm-1', self.salida.getvalue())

    def test_seco_falla_si_no_puede_saber_las_vm(self):
        self.pool_json.unlink()
        self.assertEqual(self.correr('revisar', '--seco'), 1)

    def test_estado(self):
        self.assertEqual(self.correr('estado'), 0)
        self.assertIn('cortado\tno', self.salida.getvalue())
        self.programa(minimo=1)
        self.correr('revisar')
        antes = self.arbol()
        self.assertEqual(self.correr('estado'), 0)
        self.assertEqual(self.arbol(), antes)
        texto = self.salida.getvalue()
        for parte in ('saldo 9.0 h', '0.0 h para el corte (10 h)', 'cortado\tsí, 4 piezas', f'{self.g}\tsin cortar\tahora encendida',
                      'pool:vm-1\tcortada\tahora apagada\tantes {"pausa": false}', 'aviso\tNo se pudo cortar'):
            self.assertIn(parte, texto)


class Instalador(Base):
    def setUp(self):
        super().setUp()
        for nombre in ('launchctl', 'plutil'):
            ruta = self.base / 'bin' / nombre
            ruta.write_text('#!/bin/sh\necho "$(basename "$0") $*" >> "$DOBLES/llamadas"\n[ "$1" != print ]\n')
            ruta.chmod(0o755)
        self.agente = self.base / 'Library/LaunchAgents/local.pao.boat-freno.plist'
        self.enlace = self.base / '.local/bin/boat-freno'

    def instalar(self, *args):
        return subprocess.run([str(RAIZ / 'instalar.sh'), *args], capture_output=True, text=True)

    def test_instala_versiones_sin_activar(self):
        versiones = []
        for _ in range(2):
            proceso = self.instalar()
            self.assertEqual(proceso.returncode, 0, proceso.stderr)
            versiones.append(self.enlace.resolve())
        self.assertNotEqual(*versiones)
        self.assertTrue(all(ruta.exists() for ruta in versiones))
        self.assertIn(str(versiones[0]), proceso.stdout)
        self.assertFalse(self.agente.exists())
        self.assertEqual(self.llamadas('launchctl'), self.llamadas('launchctl print '), 'sólo consulta')

    def test_con_el_agente_cargado_revisa_el_codigo_nuevo_antes_de_enlazarlo(self):
        origen = self.base / 'origen'
        shutil.copytree(RAIZ, origen)
        (origen / 'boat_freno.py').write_text('#!/bin/sh\necho "freno $*" >> "$DOBLES/llamadas"\nexit "${SECO:-0}"\n')

        def instalar(seco):
            with mock.patch.dict(os.environ, SECO=seco):
                return subprocess.run([str(origen / 'instalar.sh')], capture_output=True, text=True).returncode
        self.assertEqual(instalar('1'), 0)
        self.assertFalse(self.llamadas('freno '), 'sin agente cargado no hace falta')
        anterior = self.enlace.resolve()
        (self.base / 'bin/launchctl').write_text('#!/bin/sh\n')
        self.assertNotEqual(instalar('1'), 0)
        self.assertEqual(self.enlace.resolve(), anterior)
        self.assertEqual(self.llamadas('freno '), ['freno revisar --seco'])
        guion = origen / 'boat_freno.py'
        guion.write_text(guion.read_text().replace('freno', 'nuevo'))
        self.assertEqual(instalar('0'), 0)
        self.assertEqual(self.llamadas('nuevo '), ['nuevo revisar --seco'], 'no el que estaba enlazado')
        self.assertNotEqual(self.enlace.resolve(), anterior)

    def test_activar_exige_una_revision_en_seco_limpia(self):
        self.instalar()
        # El shebang usa el Python del sistema; aquí basta comprobar que sin él verde no se activa.
        self.enlace.resolve().write_text('#!/bin/sh\nexit "${SECO:-0}"\n')
        with mock.patch.dict(os.environ, SECO='1'):
            self.assertNotEqual(self.instalar('--activar').returncode, 0)
        self.assertFalse(self.agente.exists())
        proceso = self.instalar('--activar')
        self.assertEqual(proceso.returncode, 0, proceso.stderr)
        self.assertTrue(self.agente.exists())
        self.assertEqual(len(self.llamadas('launchctl bootstrap')), 1)
        self.assertEqual(self.instalar('--desactivar').returncode, 0)
        self.assertFalse(self.agente.exists())


if __name__ == '__main__':
    unittest.main()
