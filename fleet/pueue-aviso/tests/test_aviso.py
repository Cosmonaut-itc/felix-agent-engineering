import importlib.util
import json
from pathlib import Path
import plistlib
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


BASE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('aviso_fila', BASE / 'aviso.py')
aviso = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(aviso)

INICIO = 100_000
UMBRAL = 30 * 60
URL = 'http://rack.example:8788/api/rack.json'
GIB = 1024**3
MINIMO_DISCO = 25 * GIB
DISCO_BAJO = {'total': 500 * GIB, 'free': 24 * GIB}
DISCO_UMBRAL = {'total': 500 * GIB, 'free': MINIMO_DISCO}
DISCO_SANO = {'total': 500 * GIB, 'free': MINIMO_DISCO + 1}
SIN_DISCO = object()


def control(razones):
    return dict(schema='rack-host-result@1', status='ok', pause_reasons=razones)


def tarea(grupo, estado='Queued'):
    return dict(group=grupo, state=estado)


def foto(host, momento, control_host, tareas, fresh=True, errores=(), abiertos=()):
    # Por omisión Pueue tiene pausado todo grupo con alguna razón de pausa.
    razones = control_host.get('pause_reasons', {}) if isinstance(control_host, dict) else {}
    grupos = [dict(name=g, status='Paused' if motivos and g not in abiertos else 'Running', slots=1)
              for g, motivos in razones.items()]
    return dict(id=host, fresh=fresh, snapshot=dict(schema='rack-host@1', host=host, taken=momento,
                control=control_host, groups=grupos, tasks=tareas, errors=list(errores)))


def rack(*hosts):
    return dict(schema='rack@1', hosts=list(hosts))


class AvisoTests(unittest.TestCase):
    def setUp(self):
        self.estado = {}

    def pasar(self, segundos, razones=None, tareas=(), disponible=True, abiertos=()):
        ahora = INICIO + segundos
        desk = foto('desk', ahora, control(razones or {}), list(tareas), fresh=disponible, abiertos=abiertos)
        mini = foto('mini', ahora, control({}), [])
        self.estado, avisos = aviso.decidir(self.estado, aviso.observar(rack(desk, mini), ahora), ahora, UMBRAL)
        for nota in avisos:
            host = self.estado[nota.host]
            episodio = host['sin_lectura'] if nota.grupo is None else host['grupos'][nota.grupo]
            episodio['avisado'] = True  # Simula una entrega confirmada por osascript.
        return avisos

    def test_manual_solo_despues_del_umbral(self):
        razones = {'hasito': ['manual', 'startup']}
        tareas = [tarea('hasito'), tarea('hasito'), tarea('hasito', 'Paused')]
        for segundos in (0, UMBRAL - 1, UMBRAL):
            self.assertEqual(self.pasar(segundos, razones, tareas), [])
        self.assertEqual(self.pasar(UMBRAL + 1, razones, tareas), [
            aviso.Aviso('desk', 'hasito', 'desk/hasito · manual, startup · 30 min · 2 en fila')])

    def test_ambiguous_solo_despues_del_umbral(self):
        razones = {'otros': ['ambiguous']}
        tareas = [tarea('otros')]
        self.assertEqual(self.pasar(0, razones, tareas), [])
        self.assertEqual(self.pasar(UMBRAL, razones, tareas), [])
        self.assertEqual(self.pasar(UMBRAL + 1, razones, tareas), [
            aviso.Aviso('desk', 'otros', 'desk/otros · ambiguous · 30 min · 1 en fila')])

    def test_sin_cola_o_solo_presion_no_avisa(self):
        razones = {'hasito': ['manual'], 'otros': ['pressure']}
        tareas = [tarea('hasito', 'Running'), tarea('otros')]
        self.assertEqual(self.pasar(0, razones, tareas), [])
        self.assertEqual(self.pasar(UMBRAL + 1, razones, tareas), [])
        self.assertEqual(self.estado['desk']['grupos'], {})

    def test_grupo_abierto_con_razon_guardada_no_avisa_y_cierra_el_episodio(self):
        # pausar guarda la razón antes de la RPC; si la RPC falla, el grupo sigue Running.
        razones, tareas = {'hasito': ['manual']}, [tarea('hasito')]
        self.assertEqual(self.pasar(0, razones, tareas), [])
        self.assertEqual(self.pasar(5, razones, tareas, abiertos=('hasito',)), [])
        self.assertEqual(self.estado['desk']['grupos'], {})
        self.assertEqual(self.pasar(UMBRAL + 6, razones, tareas, abiertos=('hasito',)), [])

    def test_un_aviso_por_episodio_y_otro_al_volver_a_cerrar(self):
        razones, tareas = {'hasito': ['manual']}, [tarea('hasito')]
        self.assertEqual(self.pasar(0, razones, tareas), [])
        primero = self.pasar(UMBRAL + 1, razones, tareas)
        self.assertEqual(len(primero), 1)
        self.assertEqual(self.pasar(UMBRAL + 2, razones, tareas), [])
        self.assertEqual(self.pasar(UMBRAL + 3, {}, tareas), [])
        self.assertEqual(self.pasar(UMBRAL + 4, razones, tareas), [])
        self.assertEqual(self.pasar(2 * UMBRAL + 5, razones, tareas), primero)
        self.assertEqual(self.pasar(2 * UMBRAL + 6, razones, []), [])
        self.assertEqual(self.pasar(2 * UMBRAL + 7, razones, tareas), [])
        self.assertEqual(self.pasar(3 * UMBRAL + 8, razones, tareas), primero)

    def test_fallo_conserva_episodios_y_solo_avisa_una_vez_por_interrupcion(self):
        razones, tareas = {'hasito': ['manual']}, [tarea('hasito')]
        self.assertEqual(self.pasar(0, razones, tareas), [])
        self.assertEqual(self.pasar(5, {'jale': ['manual']}, [tarea('jale')], disponible=False), [])
        self.assertEqual(set(self.estado['desk']['grupos']), {'hasito'})
        self.assertEqual(self.pasar(UMBRAL + 5, disponible=False), [])
        sin_lectura = [aviso.Aviso('desk', None, 'No pude leer desk desde hace 30 min.')]
        self.assertEqual(self.pasar(UMBRAL + 6, disponible=False), sin_lectura)
        self.assertEqual(self.pasar(UMBRAL + 7, disponible=False), [])
        self.assertEqual(self.pasar(UMBRAL + 8, razones, tareas), [
            aviso.Aviso('desk', 'hasito', 'desk/hasito · manual · 30 min · 1 en fila')])
        self.assertEqual(self.pasar(UMBRAL + 9, disponible=False), [])
        self.assertEqual(self.pasar(2 * UMBRAL + 10, disponible=False), sin_lectura)
        self.assertEqual(self.pasar(2 * UMBRAL + 11, razones, tareas), [])

    def test_estado_ausente_o_corrupto_arranca_sin_avisos(self):
        with TemporaryDirectory() as tmp:
            ruta = Path(tmp) / 'estado.json'
            datos = (None, '{', '[]', json.dumps(dict(schema=aviso.ESQUEMA_ESTADO, hosts={
                'mini': {'sin_lectura': None, 'grupos': {}},
                'desk': {'sin_lectura': None, 'grupos': {'hasito': {'inicio': True, 'avisado': False}}}
            })))
            for crudo in datos:
                with self.subTest(crudo=crudo):
                    if crudo is not None:
                        ruta.write_text(crudo, encoding='utf-8')
                    self.estado = aviso.cargar_estado(ruta)
                    self.assertEqual(self.estado, {})
                    self.assertEqual(self.pasar(UMBRAL + 1, {'hasito': ['manual']}, [tarea('hasito')]), [])

    def test_proyeccion_usa_capabilities_reales_de_ambos_hosts(self):
        ruta = Path(__file__).with_name('fixtures') / 'capabilities.json'
        capturas = json.loads(ruta.read_text(encoding='utf-8'))
        # La tarea de default simula fila para la pausa que se observó en desk.
        # Las 13 tareas de rapidas reproducen el conteo observado en el rack de la Mini.
        desk = foto('desk', INICIO, capturas['desk'], [tarea('default')])
        mini = foto('mini', INICIO, capturas['mini'], [tarea('rapidas')] * 13)
        lecturas = aviso.observar(rack(desk, mini), INICIO)
        self.assertEqual(lecturas, ({'desk': {'default': (('ambiguous', 'startup'), 1)}, 'mini': {}}, None, None))
        estado, avisos = aviso.decidir({}, lecturas, INICIO, UMBRAL)
        self.assertEqual(avisos, [])
        _, avisos = aviso.decidir(estado, lecturas, INICIO + UMBRAL + 1, UMBRAL)
        self.assertEqual([(a.host, a.grupo) for a in avisos], [('desk', 'default')])

    def test_rack_antiguo_o_parcial_invalida_solo_al_host_afectado(self):
        mini = foto('mini', INICIO, control({'suites': ['manual']}), [tarea('suites')])
        casos = (
            foto('desk', INICIO - aviso.ANTIGUEDAD_MAXIMA - 1, control({}), []),
            foto('desk', INICIO, control({}), [], fresh=False),
            foto('desk', INICIO, control({}), [], errores=[{'stage': 'pueue'}]),
            foto('desk', INICIO, {'schema': 'rack-host-result@1', 'status': 'busy'}, []),
            foto('desk', INICIO, control({}), [{'group': 'hasito'}]),
            dict(id='desk', fresh=True, snapshot=dict(schema='rack-host@1', host='desk', taken=INICIO,
                 control=control({}), tasks=[], errors=[])),
        )
        for desk in casos:
            with self.subTest(desk=desk):
                lectura = aviso.observar(rack(desk, mini), INICIO)
                self.assertEqual(lectura, ({'desk': None, 'mini': {'suites': (('manual',), 1)}}, None, None))

    def test_entrega_fallida_reintenta_y_entrega_exitosa_persiste(self):
        with TemporaryDirectory() as tmp, patch.object(aviso, 'leer_rack') as leer, \
                patch.object(aviso.time, 'time') as reloj, patch.object(aviso, 'notificar') as enviar, \
                patch('sys.stderr'):
            directorio = Path(tmp)
            enviar.side_effect = [subprocess.TimeoutExpired('osascript', 10), None]
            for segundos, codigo in ((0, 0), (61, 1), (62, 0), (63, 0)):
                ahora = INICIO + segundos
                reloj.return_value = ahora
                leer.return_value = rack(foto('desk', ahora, control({'hasito': ['manual']}), [tarea('hasito')]),
                                          foto('mini', ahora, control({}), []))
                self.assertEqual(aviso.pasada(directorio, URL, 60), codigo)
            self.assertEqual(enviar.call_count, 2)
            self.assertEqual(enviar.call_args_list[0], enviar.call_args_list[1])
            self.assertTrue(aviso.cargar_estado(directorio / 'estado.json')['desk']['grupos']['hasito']['avisado'])

    def test_launchagent_y_umbral_configurable(self):
        ruta = BASE / 'launchagents/local.pao.aviso-fila-cerrada.plist'
        agente = plistlib.loads(ruta.read_bytes())
        self.assertEqual(agente['Label'], ruta.stem)
        self.assertEqual(agente['StartInterval'], 180)
        self.assertTrue(agente['RunAtLoad'])
        self.assertIn('/usr/bin/python3 -I "$HOME/.local/lib/pao-aviso-fila/aviso.py"', agente['ProgramArguments'][2])
        with TemporaryDirectory() as tmp, patch.object(aviso.Path, 'home', return_value=Path(tmp)), \
                patch.object(aviso, 'pasada', return_value=0) as pasada:
            config = Path(tmp) / '.config/pao/aviso-fila-cerrada.json'
            config.parent.mkdir(parents=True)
            casos = (
                ({'rack_url': URL}, 1800, MINIMO_DISCO),
                ({'rack_url': URL, 'minutos': 8, 'disco_minimo_bytes': 30 * GIB}, 480, 30 * GIB),
            )
            for datos, umbral, minimo in casos:
                config.write_text(json.dumps(datos), encoding='utf-8')
                self.assertEqual(aviso.main(), 0)
                pasada.assert_called_with(Path(tmp) / '.local/state/pao/aviso-fila-cerrada', URL, umbral, minimo, None)


class DiscoTests(unittest.TestCase):
    def setUp(self):
        temporal = TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.directorio = Path(temporal.name)
        self.ruta = self.directorio / 'estado.json'

    def pasar(self, segundos, disco=DISCO_BAJO, *, host='mini', fresh=True, errores=(),
              fallo_entrega=False):
        ahora = INICIO + segundos
        fotos = {nombre: foto(nombre, ahora, control({}), []) for nombre in ('desk', 'mini')}
        fotos[host]['fresh'] = fresh
        fotos[host]['snapshot']['errors'] = list(errores)
        if disco is not SIN_DISCO:
            fotos[host]['snapshot']['disk'] = disco
        with patch.object(aviso, 'leer_rack', return_value=rack(*fotos.values())), \
                patch.object(aviso.time, 'time', return_value=ahora), \
                patch.object(aviso, 'notificar') as enviar, patch('sys.stderr'):
            if fallo_entrega:
                enviar.side_effect = subprocess.TimeoutExpired('osascript', 10)
            self.assertEqual(aviso.pasada(self.directorio, URL, UMBRAL), int(fallo_entrega))
        return [llamada.args[0].mensaje for llamada in enviar.call_args_list]

    def test_disco_bajo_avisa_en_la_primera_pasada(self):
        self.assertEqual(self.pasar(0, DISCO_UMBRAL), [])
        self.assertEqual(self.pasar(1, DISCO_SANO), [])
        self.assertEqual(self.pasar(2), ['mini · disco bajo · 24.00 GiB libres · umbral 25.00 GiB'])

    def test_disco_bajo_repite_al_cumplir_el_intervalo(self):
        self.assertEqual(len(self.pasar(0)), 1)
        self.assertEqual(self.pasar(1), [])
        self.assertEqual(self.pasar(UMBRAL - 1), [])
        self.assertEqual(len(self.pasar(UMBRAL)), 1)
        self.assertEqual(self.pasar(UMBRAL + 1), [])
        self.assertEqual(len(self.pasar(2 * UMBRAL)), 1)

    def test_recuperacion_cierra_el_episodio_y_permite_otro_aviso_inmediato(self):
        self.assertEqual(len(self.pasar(0)), 1)
        self.assertEqual(self.pasar(1, DISCO_SANO), [])
        self.assertEqual(len(self.pasar(2)), 1)
        self.assertEqual(self.pasar(3, DISCO_UMBRAL), [])
        self.assertEqual(len(self.pasar(4)), 1)

    def test_lectura_de_disco_invalida_no_abre_ni_cierra_el_episodio(self):
        invalidas = (SIN_DISCO, None, [], {'total': 500 * GIB},
                     *({'total': 500 * GIB, 'free': libre} for libre in (True, '0', 0.0, -1)))
        for disco in invalidas:
            with self.subTest(disco=disco):
                self.assertEqual(self.pasar(0, disco), [])
                self.assertNotIn('disco_bajo', aviso.cargar_estado(self.ruta)['mini'])
        self.assertEqual(len(self.pasar(1)), 1)
        for disco in invalidas:
            with self.subTest(disco=disco):
                self.assertEqual(self.pasar(2, disco), [])
                self.assertEqual(self.pasar(3), [])
        self.assertEqual(self.pasar(UMBRAL + 1, None), [])
        self.assertEqual(len(self.pasar(UMBRAL + 2)), 1)

    def test_disco_del_desk_y_foto_no_fresca_de_la_mini_no_avisan(self):
        self.assertEqual(self.pasar(0, host='desk'), [])
        self.assertEqual(self.pasar(1, fresh=False), [])
        self.assertEqual(len(self.pasar(2)), 1)
        self.assertEqual(self.pasar(3, DISCO_SANO, fresh=False), [])
        self.assertEqual(self.pasar(4), [])

    def test_estado_anterior_se_conserva_sin_inventar_un_aviso(self):
        anterior = {
            'schema': 'pao-aviso-fila@1',
            'hosts': {
                'mini': {'sin_lectura': None, 'grupos': {}},
                'desk': {'sin_lectura': None, 'grupos': {}},
            },
        }
        self.ruta.write_text(json.dumps(anterior), encoding='utf-8')
        self.assertEqual(aviso.cargar_estado(self.ruta), anterior['hosts'])
        self.assertEqual(self.pasar(0, SIN_DISCO), [])
        self.assertEqual(aviso.cargar_estado(self.ruta), anterior['hosts'])

    def test_aviso_de_disco_fallido_se_reintenta_y_la_entrega_se_persiste(self):
        self.assertEqual(len(self.pasar(0, fallo_entrega=True)), 1)
        self.assertEqual(len(self.pasar(1)), 1)
        self.assertEqual(self.pasar(UMBRAL), [])
        self.assertEqual(len(self.pasar(UMBRAL + 1)), 1)

    def test_una_falla_en_la_cola_no_invalida_el_disco_de_una_foto_fresca(self):
        self.assertEqual(len(self.pasar(0, errores=[{'stage': 'pueue'}])), 1)

    def test_umbral_invalido_se_rechaza_como_minutos(self):
        with patch.object(aviso.Path, 'home', return_value=self.directorio), \
                patch.object(aviso, 'pasada') as pasada, patch('sys.stderr') as stderr:
            config = self.directorio / '.config/pao/aviso-fila-cerrada.json'
            config.parent.mkdir(parents=True)
            for clave in ('minutos', 'disco_minimo_bytes'):
                for valor in (0, -1, True, '1', 1.0, None):
                    with self.subTest(clave=clave, valor=valor):
                        config.write_text(json.dumps({'rack_url': URL, clave: valor}), encoding='utf-8')
                        self.assertEqual(aviso.main(), 2)
            pasada.assert_not_called()
            stderr.write.assert_any_call('Revisa ~/.config/pao/aviso-fila-cerrada.json.')


class InteropTests(unittest.TestCase):
    DESDE = '2026-01-01T00:00:00+00:00'
    CAIDO = dict(ok=False, ms=1, detalle='Invalid argument', desde=DESDE)
    SANO = dict(ok=True, ms=1, detalle=None, desde=DESDE)
    AUSENTE = object()

    def setUp(self):
        temporal = TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.directorio = Path(temporal.name)
        self.ruta = self.directorio / 'estado.json'

    def pasar(self, segundos, interop=CAIDO, *, host='desk', fresh=True, antiguedad=0,
              fallo=False, coexistencia=False, errores=()):
        ahora = INICIO + segundos
        razones = {'ejemplo': ['manual']} if coexistencia else {}
        tareas = [tarea('ejemplo')] if coexistencia else []
        fotos = {'desk': foto('desk', ahora, control(razones), tareas),
                 'mini': foto('mini', ahora, control({}), [])}
        fotos[host]['fresh'] = fresh
        fotos[host]['snapshot']['taken'] -= antiguedad
        fotos[host]['snapshot']['errors'] = list(errores)
        if interop is not self.AUSENTE:
            fotos[host]['snapshot']['wsl_interop'] = interop
        if coexistencia and segundos > UMBRAL:
            fotos['mini']['snapshot']['disk'] = DISCO_BAJO
        with patch.object(aviso, 'leer_rack', return_value=rack(*fotos.values())), \
                patch.object(aviso.time, 'time', return_value=ahora), \
                patch.object(aviso, 'notificar') as enviar, patch('sys.stderr'):
            if fallo:
                enviar.side_effect = subprocess.TimeoutExpired('osascript', 10)
            self.assertEqual(aviso.pasada(self.directorio, URL, UMBRAL), int(fallo))
        return [llamada.args[0].mensaje for llamada in enviar.call_args_list]

    def episodio(self):
        return aviso.cargar_estado(self.ruta)['desk'].get('interop_caido')

    def test_interop_avisa_repite_cierra_y_reabre(self):
        esperado = (f'Desk: el interop base de WSL no responde desde {self.DESDE}. '
                    'Las tareas de Pueue no pueden lanzar programas de Windows. '
                    'Remedio: reiniciar WSL con la cola vacía.')
        self.assertEqual(self.pasar(0), [esperado])
        self.assertEqual(self.episodio(), {'ultimo_aviso': INICIO})
        self.assertEqual(self.pasar(UMBRAL - 1), [])
        self.assertEqual(self.pasar(UMBRAL), [esperado])
        self.assertEqual(self.pasar(UMBRAL + 1, self.SANO), [])
        self.assertIsNone(self.episodio())
        mensajes = self.pasar(UMBRAL + 2, dict(self.CAIDO, desde=None))
        self.assertEqual(mensajes, [esperado.replace(self.DESDE, 'hora desconocida')])

    def test_interop_ausente_invalido_viejo_o_de_la_mini_conserva_el_episodio(self):
        irregulares = ((self.AUSENTE, {}), (None, {}), ({'ok': 0}, {}),
                       (self.SANO, {'fresh': False}),
                       (self.SANO, {'antiguedad': aviso.ANTIGUEDAD_MAXIMA + 1}),
                       (self.SANO, {'host': 'mini'}))
        for dato, opciones in irregulares:
            with self.subTest(dato=dato, opciones=opciones):
                self.assertEqual(self.pasar(0, dato, **opciones), [])
                self.assertIsNone(self.episodio())
        self.assertEqual(len(self.pasar(1, errores=[{'stage': 'pueue'}])), 1)
        for dato, opciones in irregulares:
            with self.subTest(dato=dato, opciones=opciones):
                self.assertEqual(self.pasar(2, dato, **opciones), [])
                self.assertEqual(self.episodio(), {'ultimo_aviso': INICIO + 1})

    def test_interop_carga_estado_anterior_y_valida_ultimo_aviso(self):
        anterior = {'mini': dict(sin_lectura=None, grupos={}),
                    'desk': dict(sin_lectura=None, grupos={})}
        aviso.guardar_estado(self.ruta, anterior)
        self.assertEqual(aviso.cargar_estado(self.ruta), anterior)
        for dato in ({}, [], {'ultimo_aviso': True}, {'ultimo_aviso': -1}, {'ultimo_aviso': '0'}):
            with self.subTest(dato=dato):
                aviso.guardar_estado(self.ruta, dict(anterior, desk=dict(anterior['desk'], interop_caido=dato)))
                self.assertEqual(aviso.cargar_estado(self.ruta), {})
        aviso.guardar_estado(self.ruta, anterior)
        self.assertEqual(len(self.pasar(0)), 1)

    def test_interop_reintenta_la_entrega_fallida_y_coexiste_con_disco_y_grupos(self):
        self.assertEqual(self.pasar(0, self.SANO, coexistencia=True), [])
        self.assertEqual(len(self.pasar(1, fallo=True, coexistencia=True)), 1)
        self.assertEqual(self.episodio(), {'ultimo_aviso': None})
        mensajes = self.pasar(UMBRAL + 1, coexistencia=True)
        self.assertEqual(len(mensajes), 3)
        self.assertTrue(any('interop base de WSL' in mensaje for mensaje in mensajes))
        self.assertTrue(any('disco bajo' in mensaje for mensaje in mensajes))
        self.assertTrue(any('desk/ejemplo' in mensaje for mensaje in mensajes))
        estado = aviso.cargar_estado(self.ruta)
        self.assertEqual(estado['desk']['interop_caido'], {'ultimo_aviso': INICIO + UMBRAL + 1})
        self.assertEqual(estado['mini']['disco_bajo'], {'ultimo_aviso': INICIO + UMBRAL + 1})
        self.assertTrue(estado['desk']['grupos']['ejemplo']['avisado'])
        self.assertEqual(self.pasar(UMBRAL + 2, coexistencia=True), [])


class ChequeoTests(unittest.TestCase):
    CHEQUEO = {'repo': 'ejemplo/repo', 'workflow': 'salud.yml', 'minutos': 30}
    NOMBRE = 'salud.yml de ejemplo/repo'

    def setUp(self):
        temporal = TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.directorio = Path(temporal.name)
        self.ruta = self.directorio / 'estado.json'

    def pasar(self, segundos, exito, *, chequeo=CHEQUEO, disco=DISCO_SANO, fallo_entrega=False):
        ahora = INICIO + segundos
        fotos = {nombre: foto(nombre, ahora, control({}), []) for nombre in ('desk', 'mini')}
        fotos['mini']['snapshot']['disk'] = disco
        with patch.object(aviso, 'leer_rack', return_value=rack(*fotos.values())), \
                patch.object(aviso.time, 'time', return_value=ahora), \
                patch.object(aviso, 'ultima_exitosa', return_value=exito) as consultar, \
                patch.object(aviso, 'notificar') as enviar, patch('sys.stderr'):
            if fallo_entrega:
                enviar.side_effect = subprocess.TimeoutExpired('osascript', 10)
            self.assertEqual(aviso.pasada(self.directorio, URL, 60, chequeo=chequeo), int(fallo_entrega))
        self.assertEqual(consultar.call_count, 0 if chequeo is None else 1)
        return [llamada.args[0].mensaje for llamada in enviar.call_args_list]

    def detenido(self, minutos):
        return [f'{self.NOMBRE}: sin corrida exitosa desde hace {minutos} min.']

    def sin_consulta(self, minutos):
        return [f'No pude consultar las corridas de {self.NOMBRE} desde hace {minutos} min.']

    def mini(self):
        return aviso.cargar_estado(self.ruta)['mini']

    def test_corrida_reciente_no_avisa(self):
        self.assertEqual(self.pasar(0, INICIO), [])
        self.assertEqual(self.pasar(UMBRAL, INICIO), [])
        self.assertEqual(self.mini(), {'sin_lectura': None, 'grupos': {}})

    def test_corrida_vieja_avisa_repite_por_intervalo_y_se_rearma_al_recuperarse(self):
        # El intervalo es el del chequeo (30 min), no el general de la pasada (60 s).
        self.assertEqual(self.pasar(UMBRAL + 1, INICIO), self.detenido(30))
        self.assertEqual(self.pasar(2 * UMBRAL, INICIO), [])
        self.assertEqual(self.pasar(2 * UMBRAL + 1, INICIO), self.detenido(60))
        self.assertEqual(self.pasar(2 * UMBRAL + 2, INICIO + 2 * UMBRAL), [])
        self.assertNotIn('chequeo_detenido', self.mini())
        self.assertEqual(self.pasar(3 * UMBRAL + 1, INICIO + 2 * UMBRAL), self.detenido(30))

    def test_sin_ninguna_corrida_exitosa_avisa(self):
        self.assertEqual(self.pasar(0, 0), [f'{self.NOMBRE}: sin corrida exitosa registrada.'])

    def test_consulta_fallida_avisa_otra_cosa_solo_tras_el_umbral(self):
        self.assertEqual(self.pasar(0, None), [])
        self.assertEqual(self.pasar(UMBRAL - 1, None), [])
        self.assertEqual(self.pasar(UMBRAL, None), self.sin_consulta(30))
        self.assertEqual(self.pasar(UMBRAL + 1, None), [])
        self.assertEqual(self.pasar(2 * UMBRAL, None), self.sin_consulta(60))
        # Una consulta que responde cierra el episodio y el umbral vuelve a contar de cero.
        self.assertEqual(self.pasar(2 * UMBRAL + 1, INICIO + 2 * UMBRAL), [])
        self.assertNotIn('chequeo_sin_consulta', self.mini())
        self.assertEqual(self.pasar(2 * UMBRAL + 2, None), [])
        self.assertEqual(self.pasar(3 * UMBRAL + 1, None), [])

    def test_consulta_fallida_conserva_el_episodio_detenido(self):
        self.assertEqual(self.pasar(UMBRAL + 1, INICIO), self.detenido(30))
        self.assertEqual(self.pasar(UMBRAL + 2, None), [])
        self.assertEqual(self.pasar(UMBRAL + 3, INICIO), [])

    def test_entrega_fallida_se_reintenta(self):
        self.assertEqual(self.pasar(UMBRAL + 1, INICIO, fallo_entrega=True), self.detenido(30))
        self.assertEqual(self.pasar(UMBRAL + 2, INICIO), self.detenido(30))
        self.assertEqual(self.pasar(UMBRAL + 3, INICIO), [])

    def test_sin_clave_no_consulta_y_olvida_episodios(self):
        self.assertEqual(self.pasar(UMBRAL + 1, INICIO), self.detenido(30))
        self.assertEqual(self.pasar(UMBRAL + 2, INICIO, chequeo=None), [])
        self.assertEqual(self.mini(), {'sin_lectura': None, 'grupos': {}})

    def test_estado_anterior_sigue_valido(self):
        anterior = {'mini': dict(sin_lectura=None, grupos={}, disco_bajo={'ultimo_aviso': INICIO}),
                    'desk': dict(sin_lectura=None, grupos={})}
        aviso.guardar_estado(self.ruta, anterior)
        self.assertEqual(aviso.cargar_estado(self.ruta), anterior)
        self.assertEqual(self.pasar(1, INICIO - UMBRAL, disco=DISCO_BAJO),
                         self.detenido(30))

    def test_estado_del_chequeo_invalido_no_impide_los_demas_avisos(self):
        malos = (('chequeo_detenido', {}), ('chequeo_detenido', {'ultimo_aviso': '0'}),
                 ('chequeo_sin_consulta', {'ultimo_aviso': None}),
                 ('chequeo_sin_consulta', {'inicio': True, 'ultimo_aviso': None}),
                 ('chequeo_sin_consulta', []))
        for clave, dato in malos:
            with self.subTest(clave=clave, dato=dato):
                aviso.guardar_estado(self.ruta, {'mini': {'sin_lectura': None, 'grupos': {}, clave: dato},
                                                 'desk': {'sin_lectura': None, 'grupos': {}}})
                self.assertEqual(aviso.cargar_estado(self.ruta), {})
        self.assertEqual(len(self.pasar(0, None, disco=DISCO_BAJO)), 1)

    def test_fallo_de_la_consulta_no_impide_el_aviso_de_disco(self):
        self.assertEqual(self.pasar(0, None, disco=DISCO_BAJO),
                         ['mini · disco bajo · 24.00 GiB libres · umbral 25.00 GiB'])

    def test_configuracion_del_chequeo_se_valida(self):
        config = self.directorio / '.config/pao/aviso-fila-cerrada.json'
        config.parent.mkdir(parents=True)
        invalidos = [None, [], {}, *(dict(self.CHEQUEO, minutos=v) for v in (0, -1, True, '1', 1.0, None)),
                     *(dict(self.CHEQUEO, repo=v) for v in (None, '', 'sin-barra', 'a/b/c', 'a/b?x=1')),
                     *(dict(self.CHEQUEO, workflow=v) for v in (None, '', '../x', 'a b'))]
        with patch.object(aviso.Path, 'home', return_value=self.directorio), \
                patch.object(aviso, 'pasada', return_value=0) as pasada, patch('sys.stderr'):
            for valor in invalidos:
                with self.subTest(valor=valor):
                    config.write_text(json.dumps({'rack_url': URL, 'chequeo': valor}), encoding='utf-8')
                    self.assertEqual(aviso.main(), 2)
            pasada.assert_not_called()
            config.write_text(json.dumps({'rack_url': URL, 'chequeo': self.CHEQUEO}), encoding='utf-8')
            self.assertEqual(aviso.main(), 0)
            self.assertEqual(pasada.call_args.args[-1], self.CHEQUEO)

    def consultar_con_gh(self, cuerpo):
        # PATH como el de launchd: sólo las rutas añadidas pueden resolver este gh.
        gh = self.directorio / 'gh'
        gh.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" > "$(dirname "$0")/argv"\n' + cuerpo)
        gh.chmod(0o755)
        with patch.dict(aviso.os.environ, PATH='/usr/bin:/bin'), \
                patch.object(aviso, 'RUTAS_GH', str(self.directorio)):
            return aviso.ultima_exitosa(self.CHEQUEO)

    def test_consulta_usa_updated_at_de_la_ultima_exitosa(self):
        corrida = json.dumps({'workflow_runs': [{'created_at': '2026-01-01T00:00:00Z',
                                                 'updated_at': '1970-01-02T03:46:40Z'}]})
        self.assertEqual(self.consultar_con_gh(f"echo '{corrida}'\n"), INICIO)
        self.assertEqual((self.directorio / 'argv').read_text(),
                         'api repos/ejemplo/repo/actions/workflows/salud.yml/runs?status=success&per_page=1\n')
        self.assertEqual(self.consultar_con_gh('echo \'{"workflow_runs": []}\'\n'), 0)

    def test_consulta_fallida_devuelve_none(self):
        for cuerpo in ('exit 1\n', 'echo no-es-json\n', "echo '{}'\n", "echo '[]'\n",
                       'echo \'{"workflow_runs": null}\'\n', 'echo \'{"workflow_runs": [{}]}\'\n',
                       'echo \'{"workflow_runs": [{"updated_at": 1}]}\'\n'):
            with self.subTest(cuerpo=cuerpo):
                self.assertIsNone(self.consultar_con_gh(cuerpo))
        for error in (FileNotFoundError(), subprocess.TimeoutExpired('gh', 10)):
            with self.subTest(error=error), patch.object(aviso.subprocess, 'run', side_effect=error):
                self.assertIsNone(aviso.ultima_exitosa(self.CHEQUEO))
