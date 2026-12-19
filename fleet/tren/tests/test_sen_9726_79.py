"""SEN-9726 U5: el 79 de Jale (espera soltada con la tarea viva) en el coordinador y el adaptador."""
import json
import os
from pathlib import Path
import shlex
import signal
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
from dominio import Efecto, Incompleto, Pausa, clave, paso
from efectos import ejecutar
from operador import lanzamiento_activo

# Destino que deduplica por clave: suelta la espera con 79 las veces que diga soltar.json
# y después ejecuta el productor de test_jale, que publica el recibo de la misma tarea.
SOLTADOR = r'''
import json
import os
from pathlib import Path
import sys
import time
raiz = Path(sys.argv[1])
host, log, modo = sys.argv[2], Path(sys.argv[3]), sys.argv[4]
clave = os.environ.get('SEN_RUN_ID') if host == 'boat' else os.environ.get('REMOTE_RUN_CLAVE')
registro = log.parent
fila = dict(clave=clave or '', host=host, modo=modo, pgid=os.getpgrp(), en=time.time(),
            codigo_presente=(registro / 'codigo.json').exists(),
            espera_presente=(registro / 'espera-79.json').exists())
with (raiz / 'soltador.jsonl').open('a') as archivo:
    archivo.write(json.dumps(fila) + '\n')
filas = [json.loads(l) for l in (raiz / 'soltador.jsonl').read_text().splitlines()]
vez = sum(f['clave'] == fila['clave'] and f['modo'] == modo for f in filas)
soltar = json.loads((raiz / 'soltar.json').read_text())
# En una repetición el registro cuelga del intento: «contract:1» suelta sólo el primero.
if vez <= soltar.get(modo + ':' + registro.parent.name, soltar.get(modo, 0)):
    log.write_text('PUEUE_ID=7\nPUEUE_REF=job-abcdefgh\nPueue: tarea 7 estado=Running\n'
                   'REMOTE_RUN_ESPERA=soltada\n')
    print('REMOTE_RUN_ESPERA=soltada', flush=True)
    sys.exit(79)
os.execv(sys.executable, [sys.executable, str(raiz / 'productor.py'), str(raiz), *sys.argv[2:]])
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
coordinador.senal_cancelacion = lambda entorno: signal.SIGTERM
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
        self.assertEqual(self.lanzamientos(), [])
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
                self.assertEqual(self.lanzamientos(), [])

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
        self.assertEqual(self.lanzamientos(), [])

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
