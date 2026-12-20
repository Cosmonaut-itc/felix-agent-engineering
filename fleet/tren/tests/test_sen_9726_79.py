"""SEN-9726 U5: el 79 de Jale (espera soltada con la tarea viva) en el coordinador y el adaptador."""
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import test_jale as jale
from test_hasito import CANDIDATO
from test_tren import Aislado
import vigia
from adaptadores import ejecucion_jale, seleccionar
from adaptadores import jale as modulo_jale
from adaptadores.jale import ESPERA_VENCIDA, Jale, corrida_puede_seguir_viva, leer_recibo, registro_listo
from dominio import Efecto, Incompleto, Pausa, RechazoLanzador, clave, paso
from efectos import ejecutar
from operador import lanzamiento_activo

# Destino que deduplica por clave. Cada llamada sigue guion.json (por número de llamada) o,
# sin guion, suelta la espera con 79 las veces que diga soltar.json y después deja publicar
# el recibo al productor de test_jale. Como run-remote.sh (a0b9974a), el log de un reenganche
# a la clave registrada lleva PUEUE_REENGANCHE tras la publicación de la tarea.
SOLTADOR = r'''
import json
import os
from pathlib import Path
import subprocess
import sys
import time
raiz = Path(sys.argv[1])
host, log, modo = sys.argv[2], Path(sys.argv[3]), sys.argv[4]
clave = os.environ.get('SEN_RUN_ID') if host == 'boat' else os.environ.get('REMOTE_RUN_CLAVE')
registro = log.parent
fila = dict(clave=clave or '', host=host, modo=modo, pgid=os.getpgrp(), en=time.time(),
            codigo_presente=(registro / 'codigo.json').exists(),
            espera_presente=(registro / 'espera-79.json').exists(), desktop=os.environ.get('DESKTOP'))
with (raiz / 'soltador.jsonl').open('a') as archivo:
    archivo.write(json.dumps(fila) + '\n')
filas = [json.loads(l) for l in (raiz / 'soltador.jsonl').read_text().splitlines()]
vez = sum(f['clave'] == fila['clave'] and f['modo'] == modo for f in filas)
soltar = json.loads((raiz / 'soltar.json').read_text())
guion = json.loads((raiz / 'guion.json').read_text()) if (raiz / 'guion.json').exists() else []
accion = guion[len(filas) - 1] if len(filas) <= len(guion) else None
# En una repetición el registro cuelga del intento: «contract:1» suelta sólo el primero.
if accion is None:
    accion = ('79' if vez <= soltar.get(modo + ':' + registro.parent.name, soltar.get(modo, 0))
              else 'productor')

def productor():
    hecho = subprocess.run([sys.executable, str(raiz / 'productor.py'), str(raiz), *sys.argv[2:]],
                           stderr=subprocess.PIPE)
    sys.stderr.buffer.write(hecho.stderr)
    sys.stderr.flush()
    return hecho.returncode, [l for l in hecho.stderr.decode(errors='replace').splitlines()
                              if l.startswith('PUEUE_REENGANCHE=')]

def alta(reenganche):
    lineas = log.read_text(errors='replace').splitlines()
    fin = next(i for i, l in enumerate(lineas) if l.startswith('PUEUE_REF=')) + 1
    return lineas[:fin] + reenganche, lineas[fin - 2][len('PUEUE_ID='):]

if accion == '79':
    if host == 'boat':
        log.write_text('PUEUE_ID=7\nPUEUE_REF=job-abcdefgh\nPueue: tarea 7 estado=Running\n'
                       'REMOTE_RUN_ESPERA=soltada\n')
    else:
        # La tarea queda admitida y en ejecución cuando Jale suelta la espera.
        _, reenganche = productor()
        lineas, tarea = alta(reenganche)
        log.write_text('\n'.join(lineas + ['Pueue: tarea %s estado=Running' % tarea,
                                           'REMOTE_RUN_ESPERA=soltada']) + '\n')
    (raiz / ('log-%d' % len(filas))).write_bytes(log.read_bytes())
    print('REMOTE_RUN_ESPERA=soltada', flush=True)
    sys.exit(79)
if accion == '79-rapida':
    # La tarea 900 del carril rápido sigue en ejecución, antes de su tope, cuando Jale suelta la espera.
    sha = sys.argv[5]
    log.write_text('ref=%s sha=%s script=ffffffffffff\nPUEUE_ID=900\nPUEUE_REF=job-12345678\ncarril=rapido\n'
                   'Pueue: tarea 900 estado=Running\nREMOTE_RUN_ESPERA=soltada\n' % (sha, sha))
    sys.exit(79)
if accion in ('relevo', 'relevo-79', 'relevo-dormir', 'relevo-sin-aviso', 'relevo-otra-ref'):
    # El reenganche a la tarea 900 la encuentra pasada de su tope: relevar_jale imprime
    # REMOTE_RUN_RELEVO y envía la fase relevo de la clave, nueva o ya registrada (a0b9974a).
    # El productor escribe el relevo con la tarea normal y su recibo. Sin aviso, la 900 se
    # publica como un envío nuevo, que imprime carril=. Con otra ref, la 900 es otra tarea
    # con el mismo ID de Pueue.
    codigo, reenganche = productor()
    lineas = log.read_text().splitlines()
    if accion != 'relevo-sin-aviso':
        lineas.insert(lineas.index('PUEUE_REF=job-12345678') + 1, 'PUEUE_REENGANCHE=900')
        lineas.remove('carril=rapido')
    if accion == 'relevo-otra-ref':
        lineas[lineas.index('PUEUE_REF=job-12345678')] = 'PUEUE_REF=job-87654321'
    fin = len(lineas) - lineas[::-1].index('PUEUE_REF=job-abcdefgh')
    lineas[fin:fin] = reenganche
    tarea = lineas[fin - 2][len('PUEUE_ID='):]
    publicada = lineas[:fin + len(reenganche)]
    if accion == 'relevo-79':
        # Otro TERM suelta la espera de la tarea normal, que sigue en ejecución.
        lineas = publicada + ['Pueue: tarea %s estado=Running' % tarea, 'REMOTE_RUN_ESPERA=soltada']
        codigo = 79
    if accion == 'relevo-dormir':
        # El corte llega con la tarea del relevo publicada y en ejecución.
        log.write_text('\n'.join(publicada + ['Pueue: tarea %s estado=Running' % tarea]) + '\n')
        (registro / 'dormido').touch()
        limite = time.monotonic() + 30
        while not (raiz / 'salir').exists() and time.monotonic() < limite:
            time.sleep(.02)
        sys.exit(0)
    log.write_text('\n'.join(lineas) + '\n')
    sys.exit(codigo)
if accion in ('ajena', 'ajena-79'):
    # Otra tarea junto al aviso de reenganche de la del 79; con 79, viva tras soltar su espera.
    sha = sys.argv[5]
    cola = 'Pueue: tarea 5 estado=Running\nREMOTE_RUN_ESPERA=soltada\n' if accion == 'ajena-79' else ''
    log.write_text('ref=%s sha=%s script=demo\nPUEUE_ID=5\nPUEUE_REF=job-ajena555\nPUEUE_REENGANCHE=0\n%s'
                   % (sha, sha, cola))
    sys.exit(79 if cola else 1)
if accion in ('envio-130', 'envio-75'):
    # Envío por clave en curso: run-remote.sh truncó el log y espera la respuesta del desk.
    # cancel_launcher toma el ID de SUBMIT_LOG y sale 130 si confirmó la cancelación, 75 si no.
    import signal
    def cancelar(signum, frame):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        (registro / 'senal').write_text(signal.Signals(signum).name)
        sys.exit(int(accion[len('envio-'):]))
    signal.signal(signal.SIGINT, cancelar)
    log.write_text('')
    (registro / 'enviando').touch()
    limite = time.monotonic() + 30
    while not (raiz / 'salir').exists() and time.monotonic() < limite:
        time.sleep(.02)
    sys.exit(0)
if accion == '130':
    # Un 130 sin que el coordinador pidiera cancelar no prueba que Jale cancelara la tarea.
    log.write_text('')
    sys.exit(130)
if accion == '64':
    # Lanzador desfasado: comprobar_lanzador sale antes de abrir el log o consultar la clave.
    print('lanzador desfasado', file=sys.stderr, flush=True)
    sys.exit(64)
if accion in ('255', '127', '75'):
    # El desk trunca el log antes del envío y el transporte cae sin publicar la tarea.
    log.write_text('')
    sys.exit(int(accion))
if accion == '255-reenganchado':
    _, reenganche = productor()
    lineas, _ = alta(reenganche)
    log.write_text('\n'.join(lineas) + '\n')
    sys.exit(255)
if accion == 'sin-reenganche':
    # Publica la tarea del 79 sin que run-suite.sh avise el reenganche a esa clave.
    lineas, _ = alta([])
    log.write_text('\n'.join(lineas + ['salida de otro lanzador']) + '\n')
    sys.exit(1)
if accion == 'dormir':
    log.write_text('')
    (registro / 'dormido').touch()
    limite = time.monotonic() + 30
    while not (raiz / 'salir').exists() and time.monotonic() < limite:
        time.sleep(.02)
    sys.exit(0)
codigo, reenganche = productor()
if reenganche and log.exists():
    lineas = log.read_text(errors='replace').splitlines()
    for i, l in enumerate(lineas):
        if l.startswith('PUEUE_REF='):
            lineas[i + 1:i + 1] = reenganche
            log.write_text('\n'.join(lineas) + '\n')
            break
sys.exit(codigo)
'''

# Lanzador con la semántica de señales de run-remote.sh (a0b9974a): con clave, INT cancela
# la tarea y TERM tras «Running» sólo suelta la espera (79); sin clave, ambas cancelan.
CANCELABLE = r'''
import os
from pathlib import Path
import signal
import sys
import time
raiz, registro = Path(sys.argv[1]), Path(sys.argv[3]).parent

def senal(signum, frame):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    (registro / 'senal').write_text(signal.Signals(signum).name)
    if signum == signal.SIGTERM and os.environ.get('REMOTE_RUN_CLAVE'):
        sys.exit(79)
    (registro / 'tarea-cancelada').touch()
    sys.exit(130 if signum == signal.SIGINT else 143)

signal.signal(signal.SIGINT, senal)
signal.signal(signal.SIGTERM, senal)
(registro / 'listo').touch()
limite = time.monotonic() + 15
while not (raiz / 'salir').exists() and time.monotonic() < limite:
    time.sleep(.01)
'''

# bash instala sus trampas después de un hijo en primer plano, como el preludio de run-remote.sh.
PRELUDIO = '''#!/bin/bash
registro=$(dirname "$2")
sh -c ': > "$1/preludio"; sleep 1.5' sh "$registro"
trap 'touch "$registro/tarea-cancelada"; exit 130' INT
touch "$registro/listo"
for _ in $(seq 300); do [ -e {raiz}/salir ] && exit 0; sleep .05; done
'''

# Un coordinador anterior a U5 (cdef1dc3): ignora el dato de deduplicación y cancela con TERM.
COORDINADOR_ANTERIOR = '''import signal
import sys
from pathlib import Path
sys.path.insert(0, {adaptadores!r})
import ejecucion_jale as coordinador
coordinador.plazo_reenganche = lambda registro, entorno: None
coordinador.senal_cancelacion = lambda registro, entorno: signal.SIGTERM
coordinador.coordinar(Path(sys.argv[-1]), int(sys.argv[1]) if len(sys.argv) == 3 else None)
'''

ADAPTADORES = Path(ejecucion_jale.__file__).resolve().parent


class Espera79(Aislado):
    plan = jale.JaleTests.plan
    lanzamientos = jale.JaleTests.lanzamientos
    preparar_suite_de_prueba = jale.JaleTests.preparar_suite_de_prueba

    def setUp(self):
        super().setUp()
        (self.raiz / 'productor.py').write_text(jale.PRODUCTOR)
        jale.instalar_sondeo(self)
        self.plan([{}])
        self.soltar({})
        self.lanzador = self.raiz / 'run-remote.sh'
        self.instalar('soltador.py', SOLTADOR)
        self.addCleanup(self.liberar, self.raiz)

    def instalar(self, nombre, codigo):
        (self.raiz / nombre).write_text(codigo)
        self.lanzador.write_text('#!/bin/bash\nexec ' + shlex.join(
            [sys.executable, str(self.raiz / nombre), str(self.raiz)]) + ' "$@"\n')

    def soltar(self, veces):
        (self.raiz / 'soltar.json').write_text(json.dumps(veces))

    def adaptador(self, host, **kwargs):
        self.jale = Jale(self.lanzador, host=host, modos=('contract',), **kwargs)
        self.registro = self.jale.estado / clave('suite', 'lote') / 'contract' / '0'
        return self.jale

    def suite(self):
        return jale.esperar_resultado(self.jale.suite, CANDIDATO, 'lote')

    def soltadas(self):
        ruta = self.raiz / 'soltador.jsonl'
        return [json.loads(l) for l in ruta.read_text().splitlines()] if ruta.exists() else []

    def esperar(self, condicion, plazo=15):
        limite = time.monotonic() + plazo
        while not condicion() and time.monotonic() < limite:
            time.sleep(.02)
        self.assertTrue(condicion())

    @staticmethod
    def liberar(raiz):
        # Ningún coordinador sobrevive a la prueba: la cancelación corta también la espera del 79.
        (raiz / 'salir').touch()
        for candado in raiz.rglob('candado'):
            if lanzamiento_activo(candado):
                ejecucion_jale.guardar(candado.parent / 'cancelar.json', True)
                limite = time.monotonic() + 10
                while lanzamiento_activo(candado) and time.monotonic() < limite:
                    time.sleep(.02)

    def comprobar_una_clave(self, invocaciones):
        filas = self.soltadas()
        self.assertEqual(len(filas), invocaciones)
        self.assertEqual(len({f['clave'] for f in filas}), 1)
        self.assertTrue(filas[0]['clave'])
        return filas


class CoordinadorTests(Espera79):
    def test_79_79_0_reengancha_dos_veces_con_un_solo_envio(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.soltar({'contract': 2})
        _, resultado = self.suite()
        self.assertEqual(resultado.veredicto, 'verde')
        filas = self.comprobar_una_clave(3)
        # Ningún codigo.json intermedio: el tick no ve un terminal hasta el reenganche final.
        self.assertEqual([f['codigo_presente'] for f in filas], [False] * 3)
        self.assertEqual([f['espera_presente'] for f in filas], [False, True, True])
        # Entre reenganches espera 1 s y luego 2 s: no martillea al host.
        self.assertGreaterEqual(filas[1]['en'] - filas[0]['en'], ejecucion_jale.PAUSA_79_S)
        self.assertGreaterEqual(filas[2]['en'] - filas[1]['en'], 2 * ejecucion_jale.PAUSA_79_S)
        self.assertEqual(len(self.lanzamientos()), 1)
        espera = json.loads((self.registro / 'espera-79.json').read_text())
        self.assertEqual((espera['reenganches'], espera['vencida']), (2, False))
        self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), 0)

    def test_79_hasta_el_plazo_pausa_sin_clave_nueva_ni_relanzamientos(self):
        self.adaptador('desktop', deduplica_clave=('desktop',), plazo_79_s=3)
        self.soltar({'contract': 99})
        inicial, obs, efecto = self.preparar_suite_de_prueba()
        llegada = jale.esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.jale)
        self.assertEqual(llegada.observacion.resultado_suite, Incompleto(79, str(self.registro.parent.parent)))
        self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), 79)
        self.assertTrue(json.loads((self.registro / 'espera-79.json').read_text())['vencida'])
        # Reenganchó dentro del plazo con la misma clave y nunca envió otra tarea.
        self.comprobar_una_clave(2)
        self.assertEqual(len(self.lanzamientos()), 1)
        final, efectos = paso(inicial, llegada.observacion)
        self.assertEqual(efectos, ())
        self.assertEqual(final.pausa, Pausa('necesita-juicio', detalle='incompleto-invalido'))
        self.assertEqual(final.trenes[0].relanzamientos_automaticos, 0)
        # El mismo efecto releído no abre clave ni registro nuevos.
        otra = jale.esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.jale)
        self.assertEqual(otra.observacion.resultado_suite, llegada.observacion.resultado_suite)
        self.comprobar_una_clave(2)
        self.assertEqual(sorted(p.name for p in self.registro.parent.iterdir() if p.is_dir()), ['0'])

    def test_79_sin_deduplicacion_no_reengancha_y_vence_al_instante(self):
        for host, declarados in (('mini', ()), ('desktop', ()), ('boat', ('boat',))):
            with self.subTest(host=host):
                self.setUp()
                self.adaptador(host, deduplica_clave=declarados)
                self.soltar({'contract': 99})
                inicio = time.monotonic()
                _, resultado = self.suite()
                self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
                self.assertLess(time.monotonic() - inicio, ejecucion_jale.PAUSA_79_S + 10)
                self.assertEqual(len(self.soltadas()), 1)
                self.assertFalse((self.registro / 'espera-79.json').exists())
                self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), 79)
                # Boat se declara, pero sin clave en el entorno del lanzador no hay con qué deduplicar.
                self.assertEqual((self.registro / 'deduplica.json').exists(), bool(declarados))
                self.assertEqual(len(self.lanzamientos()), 0 if host == 'boat' else 1)

    def test_suite_79_gana_al_rechazo_del_otro_modo(self):
        self.jale = Jale(self.lanzador, host='desktop')
        self.plan({'e2e': [{'codigo': 1, 'sin_linea': True}]})
        self.soltar({'contract': 99})
        _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.jale.estado / clave('suite', 'lote'))))

    def test_repeticion_79_gana_al_rechazo_del_otro_intento(self):
        self.jale = Jale(self.lanzador, host='desktop', repeticiones_paralelas=2)
        self.jale.adelantar_repeticiones = None
        self.plan({'contract': [{'estados': ['falla']},
                                {'por_intento': {'1': {}, '2': {'codigo': 1, 'sin_linea': True}}}]})
        self.soltar({'contract:1': 99})
        inicial, obs, efecto = self.preparar_suite_de_prueba(
            costo_suite_sana_s=10000, repeticiones_en_paralelo=True)
        llegada = jale.esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.jale)
        diagnostico, (repetir,) = paso(inicial, llegada.observacion)
        llegada = jale.esperar_resultado(ejecutar, repetir, diagnostico, obs, object(), self.jale)
        self.assertTrue(llegada.completo)
        raiz = self.jale.estado / clave('repetir', *repetir.datos[:2])
        self.assertEqual(llegada.observacion.repeticion, Incompleto(79, str(raiz)))
        final, efectos = paso(diagnostico, llegada.observacion)
        self.assertEqual(efectos, ())
        self.assertEqual(final.pausa, Pausa('necesita-juicio', detalle='incompleto-invalido'))
        self.assertEqual(final.trenes[0].relanzamientos_automaticos, 0)

    def test_reiniciar_durante_la_espera_reengancha_sin_reenviar(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.soltar({'contract': 1})
        self.assertIs(self.jale.suite(CANDIDATO, 'lote'), modulo_jale.EN_CURSO)
        self.esperar(lambda: (self.registro / 'espera-79.json').exists())
        # El coordinador muere en la pausa antes del reenganche, con su lanzador.
        os.killpg(self.soltadas()[0]['pgid'], signal.SIGKILL)
        self.esperar(lambda: not lanzamiento_activo(self.registro / 'candado'))
        self.assertFalse((self.registro / 'codigo.json').exists())
        _, resultado = self.suite()
        self.assertEqual(resultado.veredicto, 'verde')
        self.comprobar_una_clave(2)
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_ventana_vencida_no_se_reabre_tras_un_corte(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.soltar({'contract': 99})
        self.assertIs(self.jale.suite(CANDIDATO, 'lote'), modulo_jale.EN_CURSO)
        ventana = self.registro / 'espera-79.json'
        self.esperar(ventana.exists)
        os.killpg(self.soltadas()[0]['pgid'], signal.SIGKILL)
        self.esperar(lambda: not lanzamiento_activo(self.registro / 'candado'))
        # El corte llegó entre vencer la ventana y publicar codigo.json.
        ejecucion_jale.guardar(ventana, dict(json.loads(ventana.read_text()), vencida=True))
        _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
        self.comprobar_una_clave(1)

    def test_coordinador_anterior_escribe_79_y_el_adaptador_nuevo_lo_lee(self):
        anterior = self.raiz / 'anterior'
        anterior.mkdir()
        (anterior / 'ejecucion_jale.py').write_text(COORDINADOR_ANTERIOR.format(adaptadores=str(ADAPTADORES)))
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.soltar({'contract': 99})
        with patch.object(modulo_jale, '__file__', str(anterior / 'jale.py')):
            _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
        self.assertEqual(len(self.soltadas()), 1)
        self.assertTrue((self.registro / 'deduplica.json').exists())
        self.assertFalse((self.registro / 'espera-79.json').exists())
        log = self.registro / 'corrida.log'
        self.assertIs(leer_recibo(log, 79, CANDIDATO.C, 'contract', [], host='desktop'), ESPERA_VENCIDA)
        self.assertTrue(corrida_puede_seguir_viva(self.registro, CANDIDATO.C, 'contract', []))
        # El adaptador nuevo relee el mismo registro: ni coordinador nuevo ni otra clave.
        self.assertEqual(self.suite()[1], resultado)
        self.assertEqual(len(self.soltadas()), 1)
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_el_vigia_no_patea_un_registro_en_espera_de_79(self):
        config = {'adaptador': 'jale', 'lanzador': str(self.lanzador), 'host': 'desktop',
                  'modos': ['contract'], 'deduplica_clave': ['desktop'], 'plazo_79_s': 2}
        self.adaptador('desktop', deduplica_clave=('desktop',), plazo_79_s=2)
        self.soltar({'contract': 99})
        efecto = Efecto(clave('suite', 'lote'), 'iniciar-suite', ('lote',))
        tren = SimpleNamespace(id='lote')
        self.assertIs(self.jale.suite(CANDIDATO, 'lote'), modulo_jale.EN_CURSO)
        with patch('vigia.efectos_en_ejecucion', return_value=[efecto]):
            # Ya reenganchó y espera la ventana siguiente: nada que recoger, el vigía calla.
            self.esperar(lambda: len(self.soltadas()) >= 2)
            self.assertTrue(lanzamiento_activo(self.registro / 'candado'))
            self.assertFalse(registro_listo(self.registro.parent, '0'))
            self.assertEqual(vigia.suites_listas('example/project', tren, config), [])
            # Vencido el plazo queda el 79 que el tick debe leer para pausar.
            self.esperar(lambda: (self.registro / 'codigo.json').exists())
            self.assertEqual(vigia.suites_listas('example/project', tren, config), [efecto.clave])

    def test_cancelar_en_la_espera_no_se_confirma(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.soltar({'contract': 99})
        self.assertIs(self.jale.suite(CANDIDATO, 'lote'), modulo_jale.EN_CURSO)
        self.esperar(lambda: (self.registro / 'espera-79.json').exists())
        aviso = {'terminada': False}
        self.jale.cancelar_corridas((), [(self.registro, aviso)])
        # La tarea sigue en el host: ninguna señal la alcanza desde la pausa del reenganche.
        self.assertEqual(aviso.get('error_cancelacion'), 'espera-soltada')
        self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), 79)
        self.assertEqual(len(self.soltadas()), 1)
        # Cancelar en la pausa no cuenta un relanzamiento ni registra una salida que no hubo.
        espera = json.loads((self.registro / 'espera-79.json').read_text())
        self.assertEqual((espera['reenganches'], espera['estado'], espera['ultimo']), (0, 'pausa', 79))

    def test_configuracion_del_destino(self):
        config = {'adaptador': 'jale', 'lanzador': str(self.lanzador)}
        self.assertEqual(seleccionar(config, None).deduplica_clave, ())
        elegido = seleccionar(dict(config, deduplica_clave=['desktop'], plazo_79_s=60), None)
        self.assertEqual((elegido.deduplica_clave, elegido.plazo_79_s), (('desktop',), 60))
        for invalido in ({'deduplica_clave': 'desktop'}, {'deduplica_clave': ['desk']},
                         {'deduplica_clave': ['mini', 'mini']}, {'plazo_79_s': -1},
                         {'plazo_79_s': ejecucion_jale.PLAZO_79_MAX_S + 1}, {'plazo_79_s': 1.5}):
            with self.subTest(invalido=invalido), self.assertRaises(ValueError):
                seleccionar(dict(config, **invalido), None)


INVALIDO = {'cambiar': {'unidades': [dict(unidad=jale.UNIDAD, resultado='pasa', firma='',
                                             fallidas=0, duracion_s=-1)]}}


class ReengancheProbadoTests(Espera79):
    """C-U5-1: sólo un relanzamiento reenganchado a la tarea del 79 cierra la ventana."""

    def guion(self, acciones):
        (self.raiz / 'guion.json').write_text(json.dumps(acciones))

    def cortar(self):
        # El coordinador muere con su lanzador, como un tick o un host que se cae.
        os.killpg(self.soltadas()[0]['pgid'], signal.SIGKILL)
        self.esperar(lambda: not lanzamiento_activo(self.registro / 'candado'))
        self.assertFalse((self.registro / 'codigo.json').exists())

    def espera(self):
        return json.loads((self.registro / 'espera-79.json').read_text())

    def en_pausa(self, **kwargs):
        self.adaptador('desktop', deduplica_clave=('desktop',), **kwargs)
        self.assertIs(self.jale.suite(CANDIDATO, 'lote'), modulo_jale.EN_CURSO)
        self.esperar(lambda: (self.registro / 'espera-79.json').exists())

    def test_64_de_un_lanzador_desfasado_pausa_sin_otra_clave(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.guion(['79', '64'])
        inicial, obs, efecto = self.preparar_suite_de_prueba()
        llegada = jale.esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.jale)
        self.assertEqual(llegada.observacion.resultado_suite, Incompleto(79, str(self.registro.parent.parent)))
        self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), 79)
        self.assertEqual((self.espera()['ultimo'], self.espera()['vencida']), (64, True))
        self.assertIn('PUEUE_ID=0', (self.registro / 'corrida.log').read_text().splitlines())
        self.assertTrue(corrida_puede_seguir_viva(self.registro, CANDIDATO.C, 'contract', []))
        final, efectos = paso(inicial, llegada.observacion)
        self.assertEqual(efectos, ())
        self.assertEqual(final.pausa, Pausa('necesita-juicio', detalle='incompleto-invalido'))
        self.assertEqual(final.trenes[0].relanzamientos_automaticos, 0)
        otra = jale.esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.jale)
        self.assertEqual(otra.observacion.resultado_suite, llegada.observacion.resultado_suite)
        self.comprobar_una_clave(2)
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_64_tras_un_79_reenganchado_no_cierra_la_ventana(self):
        # El 64 deja intacto el log del segundo 79, que sí prueba un reenganche.
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.guion(['79', '79', '64'])
        _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
        self.assertEqual((self.espera()['reenganches'], self.espera()['ultimo'], self.espera()['vencida']),
                         (2, 64, True))
        self.assertIn('PUEUE_REENGANCHE=0', (self.registro / 'corrida.log').read_text().splitlines())
        self.comprobar_una_clave(3)
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_tarea_publicada_sin_aviso_de_reenganche_no_cierra_la_ventana(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.guion(['79', 'sin-reenganche'])
        _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
        self.assertEqual((self.espera()['estado'], self.espera()['ultimo'], self.espera()['vencida']),
                         ('pausa', 1, True))
        self.comprobar_una_clave(2)
        # El log sigue publicando la tarea del 79: no hay nada que apartar.
        self.assertIn('salida de otro lanzador', (self.registro / 'corrida.log').read_text().splitlines())
        self.assertEqual(list(self.registro.glob('reenganche-*.log')), [])

    def test_salida_sin_prueba_de_transporte_reintenta_en_la_ventana(self):
        for codigo in ('255', '127', '75'):
            with self.subTest(codigo=codigo):
                self.setUp()
                self.adaptador('desktop', deduplica_clave=('desktop',))
                self.guion(['79', codigo])
                _, resultado = self.suite()
                self.assertEqual(resultado.veredicto, 'verde')
                self.comprobar_una_clave(3)
                self.assertEqual(len(self.lanzamientos()), 1)
                self.assertEqual((self.registro / 'reenganche-1.log').read_text(), '')
                self.assertEqual((self.espera()['estado'], self.espera()['ultimo']), ('cerrada', 0))

    def test_255_que_trunca_el_log_conserva_la_recuperacion(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.guion(['79', '255', '64'])
        _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
        lineas = (self.registro / 'corrida.log').read_text().splitlines()
        self.assertIn('PUEUE_ID=0', lineas)
        self.assertTrue(any(l.startswith('ref=') for l in lineas))
        self.assertEqual((self.registro / 'reenganche-1.log').read_text(), '')
        self.assertEqual(ejecucion_jale.recuperacion(self.registro), 'desk')
        self.comprobar_una_clave(3)

    def test_corte_durante_un_relanzamiento_recupera_sin_inventar_un_79(self):
        self.guion(['79', 'dormir'])
        self.en_pausa()
        self.esperar(lambda: (self.registro / 'dormido').exists())
        self.cortar()
        self.assertEqual(self.espera()['estado'], 'relanzando')
        self.assertEqual((self.registro / 'corrida.log').read_text(), '')
        _, resultado = self.suite()
        # La tarea sigue en el host: la consulta la recoge sin otro relanzamiento.
        self.assertEqual(resultado.veredicto, 'verde')
        self.comprobar_una_clave(2)
        self.assertEqual(len(self.lanzamientos()), 1)
        self.assertEqual((self.registro / 'reenganche-cortado-1.log').read_text(), '')

    def test_destino_distinto_al_reanudar_no_relanza(self):
        self.soltar({'contract': 1})
        self.en_pausa()
        self.cortar()
        with patch.dict(os.environ, DESKTOP='otro.example'):
            self.jale.suite(CANDIDATO, 'lote')
            self.esperar(lambda: (self.registro / 'codigo.json').exists())
        self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), 75)
        self.assertEqual(len(self.soltadas()), 1)

    def test_79_con_recibo_y_sin_espera_soltada_es_la_salida_de_la_suite(self):
        for declarados in ((), ('desktop',)):
            with self.subTest(declarados=declarados):
                self.setUp()
                self.adaptador('desktop', deduplica_clave=declarados)
                # La suite falló y su código de salida es 79: el recibo decide.
                self.plan([{'estados': ['falla'], 'codigo': 79}])
                _, resultado = self.suite()
                self.assertEqual(resultado.veredicto, 'rojo')
                log = self.registro / 'corrida.log'
                self.assertIsInstance(leer_recibo(log, 79, CANDIDATO.C, 'contract', [], host='desktop'), dict)
                self.assertEqual(len(self.soltadas()), 1)
                self.assertFalse((self.registro / 'espera-79.json').exists())
                # Con la espera soltada el mismo recibo no decide: la tarea sigue viva.
                log.write_text(log.read_text() + 'REMOTE_RUN_ESPERA=soltada\n')
                self.assertIs(leer_recibo(log, 79, CANDIDATO.C, 'contract', [], host='desktop'),
                              ESPERA_VENCIDA)

    def test_79_con_recibo_y_bytes_no_utf8_es_un_recibo_malformado(self):
        # Como en cdef1dc3. Soltar la espera no depende del recibo y tolera la salida de pruebas.
        self.plan([{'estados': ['falla'], 'codigo': 79}])
        log = self.raiz / 'r' / 'corrida.log'
        log.parent.mkdir()
        hecho = subprocess.run([sys.executable, str(self.raiz / 'productor.py'), str(self.raiz), 'desktop',
                                str(log), 'contract', CANDIDATO.C], stderr=subprocess.DEVNULL)
        self.assertEqual(hecho.returncode, 79)
        completo = log.read_bytes()
        self.assertTrue(any(l.startswith('RECIBO') for l in completo.decode().splitlines()))
        publicado = b''.join(l for l in completo.splitlines(True) if l.startswith((b'ref=', b'PUEUE_')))
        leer = lambda codigo=79: leer_recibo(log, codigo, CANDIDATO.C, 'contract', [], host='desktop')
        for datos, esperado in (
                (completo + b'salida de pruebas: \xff\n', RechazoLanzador(str(log), 'recibo-malformado')),
                (completo + b'salida de pruebas: \xff\nREMOTE_RUN_ESPERA=soltada\n', ESPERA_VENCIDA),
                (publicado + b'salida de pruebas: \xff\n', ESPERA_VENCIDA)):
            with self.subTest(datos=datos[-40:]):
                log.write_bytes(datos)
                self.assertEqual(leer(), esperado)
        log.write_bytes(completo + b'salida de pruebas: \xff\n')
        self.assertEqual(leer(1), RechazoLanzador(str(log), 'recibo-malformado'))
        # Boat lee su salida con reemplazo, también con 79.
        self.assertIsInstance(leer_recibo(log, 79, CANDIDATO.C, 'contract', [], host='boat'), dict)

    def test_dato_de_deduplicacion_ilegible_al_reanudar_no_relanza(self):
        self.soltar({'contract': 1})
        self.en_pausa()
        self.cortar()
        (self.registro / 'deduplica.json').write_text('{')
        _, resultado = self.suite()
        self.assertEqual(resultado.veredicto, 'verde')
        self.comprobar_una_clave(1)

    def test_reanudar_conserva_el_inicio_de_la_ventana(self):
        self.soltar({'contract': 99})
        self.en_pausa(plazo_79_s=5)
        self.cortar()
        # El corte duró más que el plazo: al reanudar la ventana ya venció.
        desde = self.espera()['desde'] - 10
        ejecucion_jale.guardar(self.registro / 'espera-79.json', dict(self.espera(), desde=desde))
        _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
        self.assertEqual(self.espera()['desde'], desde)
        self.comprobar_una_clave(1)

    def test_ventana_ilegible_al_reanudar_no_se_recrea(self):
        self.soltar({'contract': 1})
        self.en_pausa()
        self.cortar()
        (self.registro / 'espera-79.json').write_text('{')
        _, resultado = self.suite()
        self.assertEqual(resultado.veredicto, 'verde')
        self.comprobar_una_clave(1)
        self.assertEqual((self.registro / 'espera-79.json').read_text(), '{')

    def publica(self, nombre='corrida.log'):
        return ejecucion_jale.publicacion((self.registro / nombre).read_text().splitlines())

    def test_relevo_tras_el_reenganche_cierra_la_ventana_con_su_recibo(self):
        # El 79 llega en el carril rápido; el relanzamiento se reengancha a la 900, que pasa el
        # tope, y Jale la releva al carril normal con una tarea nueva.
        for estados, veredicto in ((['pasa'], 'verde'), (['falla'], 'rojo')):
            with self.subTest(veredicto=veredicto):
                self.setUp()
                self.adaptador('desktop', deduplica_clave=('desktop',))
                self.plan([dict(estados=estados, relevo=True)])
                self.guion(['79-rapida', 'relevo'])
                _, resultado = self.suite()
                self.assertEqual(resultado.veredicto, veredicto)
                self.comprobar_una_clave(2)
                self.assertEqual(len(self.lanzamientos()), 1)
                self.assertEqual((self.espera()['estado'], self.espera()['tarea']),
                                 ('cerrada', ['0', 'job-abcdefgh']))
                self.assertEqual(self.publica(), ('0', 'job-abcdefgh'))
                self.assertEqual(list(self.registro.glob('reenganche-*.log')), [])

    def test_79_tras_el_relevo_deja_a_la_vista_la_tarea_viva(self):
        # La 900 terminó en su tope; la tarea del relevo sigue viva tras soltar su espera.
        for ultima, esperado in (('64', None), ('relevo', 'verde')):
            with self.subTest(ultima=ultima):
                self.setUp()
                self.adaptador('desktop', deduplica_clave=('desktop',))
                self.plan([dict(relevo=True)])
                self.guion(['79-rapida', 'relevo-79', ultima])
                _, resultado = self.suite()
                self.comprobar_una_clave(3)
                self.assertEqual(len(self.lanzamientos()), 1)
                self.assertEqual(self.espera()['tarea'], ['0', 'job-abcdefgh'])
                if esperado:
                    # El siguiente relanzamiento se reengancha al relevo y cierra con su recibo.
                    self.assertEqual(resultado.veredicto, esperado)
                    continue
                self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
                self.assertEqual(self.publica(), ('0', 'job-abcdefgh'))
                self.assertEqual(self.publica('corrida-79.log'), ('0', 'job-abcdefgh'))
                self.assertEqual(ejecucion_jale.recuperacion(self.registro), 'desk')
                self.assertTrue(corrida_puede_seguir_viva(self.registro, CANDIDATO.C, 'contract', []))
                self.assertEqual(list(self.registro.glob('reenganche-*.log')), [])

    def test_otra_tarea_sin_la_cadena_del_reenganche_no_lo_prueba(self):
        # Ni el aviso de la tarea del 79 junto a otra publicada, ni un relevo cuya tarea rápida
        # no se reenganchó o es otra con el mismo ID, ligan la salida a la ventana. El log que
        # queda no apunta a una tarea terminada si la otra sigue viva tras soltar su espera.
        rapida, normal, ajena = ('900', 'job-12345678'), ('0', 'job-abcdefgh'), ('5', 'job-ajena555')
        for primera, accion, publicada, apartada in (('79', 'ajena', normal, ajena),
                                                     ('79', 'ajena-79', ajena, None),
                                                     ('79-rapida', 'relevo-sin-aviso', rapida, normal),
                                                     ('79-rapida', 'relevo-otra-ref', rapida, normal)):
            with self.subTest(accion=accion):
                self.setUp()
                self.adaptador('desktop', deduplica_clave=('desktop',))
                self.plan([dict(relevo=True)] if primera == '79-rapida' else [{}])
                self.guion([primera, accion])
                _, resultado = self.suite()
                self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
                tarea = list(rapida if primera == '79-rapida' else normal)
                self.assertEqual((self.espera()['vencida'], self.espera()['tarea']), (True, tarea))
                self.assertEqual(self.publica(), publicada)
                apartados = [self.publica(p.name) for p in self.registro.glob('reenganche-*.log')]
                self.assertEqual(apartados, [apartada] if apartada else [])
                self.comprobar_una_clave(2)

    def test_corte_tras_el_relevo_recupera_la_tarea_del_relevo(self):
        # El coordinador muere con el relevo publicado y antes de guardar la tarea nueva.
        self.plan([dict(relevo=True)])
        self.guion(['79-rapida', 'relevo-dormir'])
        self.en_pausa()
        self.esperar(lambda: (self.registro / 'dormido').exists())
        self.cortar()
        self.assertEqual((self.espera()['estado'], self.espera()['tarea']),
                         ('relanzando', ['900', 'job-12345678']))
        _, resultado = self.suite()
        # La consulta recoge la tarea del relevo, viva en el host, sin otro relanzamiento.
        self.assertEqual(resultado.veredicto, 'verde')
        self.comprobar_una_clave(2)
        self.assertEqual(len(self.lanzamientos()), 1)
        self.assertEqual(self.publica(), ('0', 'job-abcdefgh'))
        self.assertEqual(list(self.registro.glob('reenganche-cortado-*.log')), [])

    def test_79_repetidos_con_el_mismo_log_siguen_en_la_ventana(self):
        # run-suite.sh imprime el reenganche y los cambios de estado sin marcas de tiempo, y
        # soltar_espera un aviso fijo: dos 79 seguidos dejan el mismo log byte a byte.
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.soltar({'contract': 3})
        _, resultado = self.suite()
        self.assertEqual(resultado.veredicto, 'verde')
        self.comprobar_una_clave(4)
        self.assertEqual((self.raiz / 'log-2').read_bytes(), (self.raiz / 'log-3').read_bytes())
        self.assertEqual(len(self.lanzamientos()), 1)
        self.assertEqual((self.espera()['reenganches'], self.espera()['estado'], self.espera()['ultimo']),
                         (3, 'cerrada', 0))

    def test_cancelar_durante_el_envio_acusa_lo_que_paso(self):
        # El INT llega antes de que el log publique la tarea. Con 130 Jale la canceló; con 75 no
        # lo confirmó y la tarea puede seguir viva.
        for accion, codigo, acuse in (('envio-130', 130, 'senal-enviada'), ('envio-75', 79, 'espera-soltada')):
            with self.subTest(accion=accion):
                self.setUp()
                self.guion(['79', accion])
                self.en_pausa()
                self.esperar(lambda: (self.registro / 'enviando').exists())
                aviso = {'terminada': False}
                self.jale.limite_cancelacion = time.monotonic() + 15
                self.jale.cancelar_corridas((), [(self.registro, aviso)])
                self.assertEqual((self.registro / 'senal').read_text(), 'SIGINT')
                self.assertEqual(json.loads((self.registro / 'cancelacion.json').read_text()), acuse)
                self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), codigo)
                self.assertTrue(aviso['cancelacion_confirmada'])
                self.assertEqual(aviso.get('error_cancelacion'), None if codigo == 130 else acuse)
                self.assertEqual(self.espera()['estado'], 'cerrada' if codigo == 130 else 'pausa')
                # El log del 79 conserva la tarea para quien revise la cancelación.
                self.assertEqual(self.publica(), ('0', 'job-abcdefgh'))
                self.comprobar_una_clave(2)

    def test_130_sin_cancelacion_pedida_no_cierra_la_ventana(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.guion(['79', '130'])
        _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.registro.parent.parent)))
        self.assertEqual((self.espera()['estado'], self.espera()['ultimo'], self.espera()['vencida']),
                         ('pausa', 130, True))
        self.assertEqual(self.publica(), ('0', 'job-abcdefgh'))
        self.assertFalse((self.registro / 'cancelacion.json').exists())
        self.comprobar_una_clave(2)

    def test_salida_reenganchada_distinta_de_79_deja_la_ventana(self):
        self.adaptador('desktop', deduplica_clave=('desktop',))
        self.guion(['79', '255-reenganchado'])
        _, resultado = self.suite()
        self.assertEqual(resultado.veredicto, 'verde')
        self.comprobar_una_clave(2)
        self.assertEqual(len(self.lanzamientos()), 1)
        self.assertEqual((self.espera()['estado'], self.espera()['ultimo']), ('cerrada', 255))

    def test_suite_79_gana_al_invalido_del_otro_modo(self):
        self.jale = Jale(self.lanzador, host='desktop')
        self.plan({'e2e': [INVALIDO]})
        self.soltar({'contract': 99})
        _, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(79, str(self.jale.estado / clave('suite', 'lote'))))

    def test_repeticion_79_gana_al_invalido_del_otro_intento(self):
        self.jale = Jale(self.lanzador, host='desktop', repeticiones_paralelas=2)
        self.jale.adelantar_repeticiones = None
        # El inválido llega primero: es el impedimento que el 79 del otro intento no debe dejar pasar.
        self.plan({'contract': [{'estados': ['falla']}, {'por_intento': {'1': INVALIDO, '2': {}}}]})
        self.soltar({'contract:2': 99})
        inicial, obs, efecto = self.preparar_suite_de_prueba(
            costo_suite_sana_s=10000, repeticiones_en_paralelo=True)
        llegada = jale.esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.jale)
        diagnostico, (repetir,) = paso(inicial, llegada.observacion)
        llegada = jale.esperar_resultado(ejecutar, repetir, diagnostico, obs, object(), self.jale)
        raiz = self.jale.estado / clave('repetir', *repetir.datos[:2])
        self.assertEqual(llegada.observacion.repeticion, Incompleto(79, str(raiz)))


class CancelacionTests(Espera79):
    def cancelar(self, plazo=10):
        self.assertIs(self.jale.suite(CANDIDATO, 'lote'), modulo_jale.EN_CURSO)
        self.esperar(lambda: (self.registro / 'listo').exists() or (self.registro / 'preludio').exists())
        aviso = {'terminada': False}
        self.jale.limite_cancelacion = time.monotonic() + plazo
        self.jale.cancelar_corridas((), [(self.registro, aviso)])
        return aviso

    def test_el_destino_que_deduplica_cancela_con_int_y_la_tarea_se_cancela(self):
        for host, senal, codigo in (('desktop', 'SIGINT', 130), ('auto', 'SIGINT', 130),
                                    ('boat', 'SIGTERM', 143)):
            with self.subTest(host=host):
                self.setUp()
                self.instalar('cancelable.py', CANCELABLE)
                self.adaptador(host, deduplica_clave=(host,))
                aviso = self.cancelar()
                self.assertTrue(aviso['cancelacion_confirmada'])
                self.assertNotIn('error_cancelacion', aviso)
                self.assertEqual((self.registro / 'senal').read_text(), senal)
                self.assertTrue((self.registro / 'tarea-cancelada').exists())
                self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), codigo)

    def test_sin_deduplicacion_declarada_cancela_con_term_como_antes(self):
        # Igual que cdef1dc3: con clave y sin el dato del destino, TERM sólo suelta la espera.
        # Boat quita la clave del entorno, así que TERM cancela.
        for host, codigo, cancelada in (('desktop', 79, False), ('auto', 79, False), ('mini', 79, False),
                                        ('boat', 143, True)):
            with self.subTest(host=host):
                self.setUp()
                self.instalar('cancelable.py', CANCELABLE)
                self.adaptador(host)
                self.cancelar()
                self.assertEqual((self.registro / 'senal').read_text(), 'SIGTERM')
                self.assertEqual((self.registro / 'tarea-cancelada').exists(), cancelada)
                self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), codigo)

    def test_int_perdido_en_el_preludio_se_repite_hasta_la_trampa(self):
        self.lanzador.write_text(PRELUDIO.format(raiz=shlex.quote(str(self.raiz))))
        self.lanzador.chmod(0o700)
        self.adaptador('desktop', deduplica_clave=('desktop',))
        aviso = self.cancelar()
        self.assertTrue(aviso['cancelacion_confirmada'])
        self.assertTrue((self.registro / 'tarea-cancelada').exists())
        self.assertEqual(json.loads((self.registro / 'codigo.json').read_text()), 130)


class DatoDelDestinoTests(Aislado):
    def test_el_registro_decide_si_el_79_se_reengancha(self):
        con_clave, sin_clave = {'REMOTE_RUN_CLAVE': 'clave-de-prueba'}, {}
        dato = self.raiz / 'deduplica.json'
        self.assertIsNone(ejecucion_jale.plazo_reenganche(self.raiz, con_clave))
        for contenido, esperado in (({'plazo_79_s': 60}, 60), ({'plazo_79_s': 0}, 0),
                                    ({'plazo_79_s': ejecucion_jale.PLAZO_79_MAX_S}, ejecucion_jale.PLAZO_79_MAX_S),
                                    ({'plazo_79_s': ejecucion_jale.PLAZO_79_MAX_S + 1}, None),
                                    ({'plazo_79_s': -1}, None), ({'plazo_79_s': 1.5}, None),
                                    ({'plazo_79_s': True}, None), ([60], None), ({}, None)):
            with self.subTest(contenido=contenido):
                dato.write_text(json.dumps(contenido))
                self.assertEqual(ejecucion_jale.plazo_reenganche(self.raiz, con_clave), esperado)
                self.assertIsNone(ejecucion_jale.plazo_reenganche(self.raiz, sin_clave))
        dato.write_text('{')
        self.assertIsNone(ejecucion_jale.plazo_reenganche(self.raiz, con_clave))


class LecturaDel79Tests(Aislado):
    def test_reenganchar_no_reabre_una_ventana_ilegible_o_sin_cerrar(self):
        # Un reinicio en consulta o sin-despacho vuelve a ejecutar y, con otro 79, llega aquí
        # con el archivo de la ventana anterior.
        registro = self.raiz / 'registro'
        registro.mkdir()
        log = registro / 'corrida.log'
        log.write_text('PUEUE_ID=7\nPUEUE_REF=job-abcdefgh\nREMOTE_RUN_ESPERA=soltada\n')
        argv = ['sh', '-c', ': > "$0.relanzado"', str(log)]
        base = dict(desde=time.time(), reenganches=1, plazo_s=60, vencida=False, ultimo=None,
                    tarea=['7', 'job-abcdefgh'])
        for contenido in ('{', json.dumps(dict(base, estado='relanzando')),
                          json.dumps(dict(base, estado='cerrada', ultimo=0))):
            with self.subTest(contenido=contenido):
                (registro / 'espera-79.json').write_text(contenido)
                with (registro / 'coordinador.log').open('a') as salida, \
                        patch.object(ejecucion_jale, 'PAUSA_79_S', 0):
                    codigo = ejecucion_jale.reenganchar(registro, argv, dict(os.environ), salida, 60)
                self.assertEqual(codigo, 79)
                self.assertFalse(Path(str(log) + '.relanzado').exists())
                self.assertEqual((registro / 'espera-79.json').read_text(), contenido)

    def test_79_sin_recibo_es_espera_soltada_aunque_falte_la_linea(self):
        log = self.raiz / 'corrida.log'
        log.write_text('PUEUE_ID=7\nPUEUE_REF=job-abcdefgh\nPueue: tarea 7 estado=Running\n')
        self.assertIs(leer_recibo(log, 79, CANDIDATO.C, 'contract', [], host='desktop'), ESPERA_VENCIDA)

    def test_64_con_la_ventana_abierta_no_es_un_rechazo_relegable(self):
        registro = self.raiz / 'registro'
        registro.mkdir()
        ejecucion_jale.guardar(registro / 'solicitud.json',
                               ['run-remote.sh', 'desktop', str(registro / 'corrida.log'), 'contract', CANDIDATO.C])
        ejecucion_jale.guardar(registro / 'codigo.json', 64)
        (registro / 'corrida.log').write_text('')
        leer = lambda: modulo_jale.leer_salida_con_pendiente(
            registro, registro / 'corrida.log', registro / 'codigo.json', CANDIDATO.C, 'contract', [])[0].detalle
        self.assertEqual(leer(), 'lanzador-rechazo')
        ejecucion_jale.guardar(registro / 'espera-79.json', {})
        self.assertEqual(leer(), 'salida-sin-recibo')
