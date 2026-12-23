"""U9: contrato por fixtures; ejecutar sólo en el host de pruebas."""
from dataclasses import replace
import fcntl
import importlib
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time
from unittest.mock import Mock, patch

from test_tren import Aislado, cli, estado, observacion, REPO
from test_hasito import B, C, CANDIDATO
from adaptadores.hasito import Hasito, ResultadoInvalido
from dominio import (Admitido, Certificado, Completo, Corriendo, Decision, Diagnosticando, Efecto, EsperandoCI, Evidencia,
                     Fallo, Incompleto, Intento, Pausa, RechazoLanzador, Repeticion,
                     Reproduccion, Terminal, Tren, clave, datos, desde_datos, intento_suite, paso)
from efectos import EfectoFallido, ejecutar
from atribucion import planificar
from git_ops import ErrorGit, Publicado, RamaOcupada

UNIDAD = 'apps/api/src/a.contract.test.ts'
OTRA = 'apps/api/src/b.contract.test.ts'
FIRMA = 'sha256:' + 'a' * 64
FALLO = Fallo(UNIDAD, FIRMA, 'solo-candidato', 'contract', 'contract', 'jale', 4)
CASO = 'src/a.contract.test.ts › acceso › entra & sale'
SIN_CASOS = object()

# Escribe exclusivamente fixtures del contrato; no depende del productor real.
PRODUCTOR = r'''
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import time
raiz = Path(sys.argv[1])
consulta = sys.argv[2] == '--consulta'
if consulta:
    if (raiz / 'rechazo-sondeo').exists():
        sys.exit(64)
    assert sys.argv[-2] == os.environ['DESKTOP']
    _, _, accion, tarea, ref = sys.stdin.readline().split()
    assert accion == '--pueue-poll' and ref == 'job-abcdefgh' and tarea.isdecimal()
    assert sys.stdin.read() == '# doble del sondeo\n'
    host, log, modo, sha, *filtros = json.loads((raiz / ('tarea-' + tarea)).read_text())
else:
    host, log, modo, sha, *filtros = sys.argv[2:]
contador = raiz / 'lanzamientos.jsonl'
invocaciones = raiz / 'invocaciones.jsonl'
with (raiz / 'candado-productor').open('a') as candado:
    fcntl.flock(candado, fcntl.LOCK_EX)
    previas = invocaciones.read_text().splitlines() if invocaciones.exists() else []
    boat = {k: os.environ.get(k) for k in ('REMOTE_RUN_CLAVE', 'SEN_E2E_FRAGMENTO',
        'SEN_RUN_OWNER', 'SEN_RUN_ID', 'SEN_BOAT_PRIORIDAD', 'SEN_BOAT_ESPERAR', 'TURBO_FORCE')}
    clave = boat['SEN_RUN_ID'] if host == 'boat' else boat['REMOTE_RUN_CLAVE'] or ''
    with invocaciones.open('a') as archivo:
        archivo.write(json.dumps(dict(clave=clave, log=log, pgid=os.getpgrp(), modo=modo,
                                      host=host, boat=boat, consulta=consulta)) + '\n')
    registros = raiz / 'por-clave'
    registros.mkdir(exist_ok=True)
    identidad = clave or 'sin-clave-' + str(len(previas))
    if host == 'boat':
        assert boat['REMOTE_RUN_CLAVE'] is None and boat['SEN_RUN_OWNER'] == 'pao-tren'
        identidad = json.dumps([clave, modo, sha, filtros])
    registro = registros / (hashlib.sha256(identidad.encode()).hexdigest() + '.json')
    conocido = registro.exists()
    if consulta and not conocido:
        sys.exit(75)
    if conocido:
        trabajo = json.loads(registro.read_text())
        print('PUEUE_REENGANCHE=' + str(trabajo['id']), flush=True, file=sys.stderr)
    else:
        previos = contador.read_text().splitlines() if contador.exists() else []
        plan = json.loads((raiz / 'plan.json').read_text())
        indice = len(previos)
        if isinstance(plan, dict):
            indice = sum(json.loads(fila)[2] == modo for fila in previos)
            plan = plan.get(modo, [{}])
        trabajo = dict(id=len(previos), conexiones=0, plan=plan[min(indice, len(plan) - 1)])
        assert not consulta
        (raiz / ('tarea-' + str(trabajo['id']))).write_text(json.dumps(sys.argv[2:]))
        with contador.open('a') as archivo:
            archivo.write(json.dumps([host, log, modo, sha, *filtros]) + '\n')
    trabajo['conexiones'] += 1
    registro.write_text(json.dumps(trabajo))
f = trabajo['plan']
log = Path(log)
if filtros and 'por_intento' in f:
    f = f['por_intento'][log.parent.parent.name]
if f.get('sin_publicar'):
    # Alta aceptada. Corte antes de persistir su clave y de contestar.
    registro.unlink()
    sys.exit(f['sin_publicar'])
sidecar = log.with_name(log.name + '.boat-pendiente')
numero = str(trabajo['id'])
publicacion = f'ref={sha} sha={sha} script=demo\nPUEUE_ID=' + str(trabajo['id']) + '\nPUEUE_REF=job-abcdefgh\n'
if f.get('relevo'):
    ref = f'ref={sha} sha={sha} script=ffffffffffff\n'
    cierre = ''
    if f.get('term'):
        cierre = (f'PARTIAL: {len(filtros)} file(s) selected; not valid as a final PR gate.\n'
                  f'RESULT mode={modo} ref={sha} requested={sha} executed={sha} '
                  f'filters={",".join(filtros)} scope=partial logs=demo exit=143\nEXIT=143\n')
    rapida = (ref + 'PUEUE_ID=900\nPUEUE_REF=job-12345678\ncarril=rapido\nPueue: tarea 900 estado=Done\n'
              + cierre +
              'CARRIL_RAPIDO_EXCEDIDO: reencola sin --carril rapido\n'
              'Pueue: tarea 900 fallida\nPUEUE_EXECUTION=YQ==\nPUEUE_RECEIPT=1\n'
              'PUEUE_STATE=Done\nPUEUE_EXIT=124\nPUEUE_CORTE=tope\nPUEUE_LIMITE_S=600.0\n'
              'PUEUE_GRUPO=rapidas\nPUEUE_CANCEL_ORIGIN=\nPUEUE_CANCEL_ACCEPTED_AT=\n'
              'PUEUE_CANCEL_METADATA_ERROR=\n'
              f'REMOTE_RUN_RELEVO: tope de rapidas (10 min); reencolo en normal sobre {sha}\n')
    publicacion = rapida + publicacion.replace('script=demo', 'script=ffffffffffff') + 'carril=normal\n'
if f.get('sin_publicacion'):
    # Log de un lanzador que no publicó PUEUE_ID ni PUEUE_REF.
    publicacion = ''
if host == 'boat':
    identidad = dict(owner=boat['SEN_RUN_OWNER'], mode=modo, sha=sha, filters=filtros, repetition=clave)
    texto = json.dumps(identidad, sort_keys=True, separators=(',', ':'))
    run_id = 'jale-' + hashlib.sha256(texto.encode()).hexdigest()[:40]
    carpeta = Path.home() / '.local/state/jale/boat/runs' / run_id
    carpeta.mkdir(parents=True, exist_ok=True)
    peticion = dict(identidad, environment={'TURBO_FORCE':'true'}, runner_revision='f'*40)
    (carpeta / 'request.json').write_text(json.dumps(peticion))
    (carpeta / 'vm.json').write_text('{"nombre":"demo","id":"bx_abcdefgh"}')
    previo = 'pendiente' in f and trabajo['conexiones'] <= f.get('pendientes', 1)
    fase = 'desk' if f.get('fallback') and not previo else f.get('fase', 'dispatched')
    (carpeta / 'state.json').write_text(json.dumps(dict(phase=fase, cause='prueba', en=1)))
    if fase == 'new':
        (carpeta / 'vm.json').unlink()
    if f.get('implicito'):
        (carpeta / 'state.json').unlink()
        (carpeta / 'vm.json').unlink(missing_ok=True)
    if f.get('interrupcion_acreditada'):
        digest = hashlib.sha256(json.dumps(peticion, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        (carpeta / 'receipt.json').write_text(json.dumps(dict(phase='interrupted', dispatched=True,
                                                              run_id=run_id, digest=digest)))
elif not consulta:
    log.write_text(publicacion)
if trabajo['conexiones'] <= f.get('transportes', 0) or (
        consulta and trabajo['conexiones'] <= 1 + f.get('transportes_consulta', 0)):
    codigo = f.get('codigo_transporte', 255)
    if codigo == 127:
        if not conocido:
            print('PUEUE_ID=' + str(trabajo['id']), flush=True)
        print('Wsl/Service/WSAETIMEDOUT', file=sys.stderr, flush=True)
    if host == 'boat' and f.get('fallback') and not consulta:
        log.write_text(f'HOST=desktop fallback=sin-lugar run_id={run_id}\n' + publicacion)
    sys.exit(codigo)
if trabajo['conexiones'] <= f.get('transportes', 0) + f.get('consultas_75', 0):
    log.write_text(publicacion + f.get('salida_consulta', ''))
    sys.exit(75)
if 'pendiente' in f and (f.get('pendiente_fijo') or
        trabajo['conexiones'] <= f.get('transportes', 0) + f.get('pendientes', 1)):
    if 'log_anterior' in f:
        log.write_text(f['log_anterior'])
        os.utime(log, ns=(1, 1))
    sidecar.write_text(json.dumps(dict(run_id=run_id, cause=f['pendiente'], status='pending')))
    sys.exit(75)
if f.get('fallback_75') and trabajo['conexiones'] == 1:
    linea = f'HOST=desktop fallback=sin-lugar run_id={run_id}\n'.encode()
    log.write_bytes(linea + publicacion.encode() + (b'salida: \xff\n' if f.get('log_no_utf8') else b''))
    sys.exit(75)
if f.get('barrera'):
    (raiz / ('listo-' + modo)).touch()
    otro = raiz / ('listo-e2e' if modo == 'contract' else 'listo-contract')
    limite = time.monotonic() + 10
    while not otro.exists() and time.monotonic() < limite:
        time.sleep(.02)
    if not otro.exists():
        sys.exit(2)
    (raiz / ('cruzado-' + modo)).touch()
if f.get('esperar'):
    sufijo = '-' + log.parent.parent.name if filtros and f.get('esperar_intento') else ''
    ((log.parent if sufijo else raiz) / 'listo').touch()
    limite = time.monotonic() + f.get('plazo', 20)
    while not (raiz / ('seguir' + sufijo)).exists() and time.monotonic() < limite:
        time.sleep(.02)
rutas = filtros or (["apps/api/src/a.contract.test.ts"] if modo == 'contract'
                     else ['apps/web/e2e/a.spec.ts'])
estados = f.get('estados', ['pasa'] * len(rutas))
if len(estados) > len(rutas):
    rutas.append('apps/api/src/b.contract.test.ts')
unidades = [dict(unidad=u, resultado=e, firma='sha256:' + 'a' * 64 if e == 'falla' else '',
                 fallidas=int(e == 'falla'), duracion_s=0 if e == 'no-corrida' else 4)
            for u, e in zip(rutas, estados)]
if 'casos' in f:
    unidades[0]['casos'] = f['casos']
codigo = f.get('codigo', int('falla' in estados or 'no-corrida' in estados))
r = dict(esquema='jale-recibo@1', sha=sha, modo=modo,
         alcance='parcial' if filtros else 'completo', filtros=filtros, codigo=codigo,
         completo='no-corrida' not in estados,
         huella_entorno={'bun': '1.3.3', 'node': '22.x', 'playwright': '1.57.0'}, unidades=unidades)
r.update(f.get('cambiar', {}))
if f.get('duplicar_unidad'):
    r['unidades'] *= 2
if f.get('invertir'):
    r['unidades'].reverse()
contenido = json.dumps(r)
if f.get('campo_duplicado'):
    campo = json.dumps(f['campo_duplicado']) + ': '
    contenido = contenido.replace(campo, campo + 'null, ' + campo, 1)
linea = 'RECIBO jale-recibo@1 ' + base64.b64encode(contenido.encode()).decode() + '\n'
if f.get('seleccion'):
    linea = f'PARTIAL: {len(rutas)} file(s) selected; not valid as a final PR gate.\n' + linea
if f.get('malformado'):
    linea = 'RECIBO jale-recibo@1 xxx\n'
if f.get('duplicar_recibo'):
    linea *= 2
if f.get('sin_linea') and not (consulta and f.get('recibo_en_consulta')):
    linea = ''
if f.get('interrumpida'):
    linea += (f'Pueue: tarea {numero} estado=Interrupted\n'
              f'Pueue: tarea {numero}: interrupción no recuperada tras 10 min; relanzar es una corrida nueva\n'
              'PUEUE_INTERRUPTED=1\n')
if host != 'boat' or f.get('fallback'):
    linea = publicacion + linea
if host == 'boat':
    encabezado = 'HOST=desktop fallback=sin-lugar' if f.get('fallback') else 'HOST=boat fallback=none'
    linea = f'{encabezado} run_id={run_id}\n' + f.get('cobertura', '') + linea
    if not f.get('conservar_pendiente'):
        sidecar.unlink(missing_ok=True)
if f.get('terminal'):
    codigo_suite = f.get('codigo_suite', codigo)
    linea += f'RESULT mode={modo} exit={codigo_suite}\nEXIT={codigo_suite}\n'
    if codigo_suite != codigo:
        linea += f'PUEUE_EXIT={codigo}\n'
if f.get('canonico'):
    alcance = 'partial' if filtros else 'full'
    linea += (f'RESULT mode={modo} ref={sha} requested={sha} executed={sha} '
              f'filters={",".join(filtros)} scope={alcance} logs=demo exit={codigo}\nEXIT={codigo}\n')
if f.get('delegados'):
    linea = linea.replace('RECIBO ', 'PARTIAL: boat types-skipped=tren\nRECIBO ')
    linea = linea.replace('\nEXIT=', ' coverage=partial\nEXIT=')
pie = ('PUEUE_CORTE=\nPUEUE_LIMITE_S=\nPUEUE_GRUPO=\nPUEUE_CANCEL_ORIGIN=\n'
       'PUEUE_CANCEL_ACCEPTED_AT=\nPUEUE_CANCEL_METADATA_ERROR=\n')
salida_pueue = f.get('salida_pueue', '')
if consulta or salida_pueue == 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n' or (
        f.get('canonico') and not salida_pueue and (host != 'boat' or f.get('fallback'))):
    if consulta:
        linea = linea.split(publicacion, 1)[-1]
    else:
        linea = linea.replace(publicacion, publicacion + f'Pueue: tarea {numero} estado=Done\n')
    if f.get('cancelada'):
        recibo = 'PUEUE_RECEIPT=1\n' if f['cancelada'] == 'acreditada' else ''
        linea += (f'Pueue: tarea {numero} cancelada\nPUEUE_CORTE=\nPUEUE_LIMITE_S=\nPUEUE_GRUPO=\n'
                  f'PUEUE_STATE=Done\nPUEUE_EXIT=130\nPUEUE_CANCELLED=1\n{recibo}'
                  f'PUEUE_CANCEL_ORIGIN={f.get("origen", "")}\nPUEUE_CANCEL_ACCEPTED_AT=\n'
                  'PUEUE_CANCEL_METADATA_ERROR=\n')
        if f.get('origen') and not consulta:
            linea += 'Cancelada desde el panel del rack a las 05:00; no la relances sin preguntar\n'
    elif codigo:
        linea += f'Pueue: tarea {numero} fallida\n'
    if not f.get('cancelada'):
        linea += f'PUEUE_RECEIPT=1\nPUEUE_STATE=Done\nPUEUE_EXIT={codigo}\n' + pie
else:
    linea += salida_pueue
salida = linea.encode()
if f.get('aviso'):
    salida = b'Aviso del lanzador\n' + salida
if f.get('log_no_utf8'):
    salida = b'salida: \xff\n' + salida
if f.get('recibo_no_utf8'):
    salida = salida.replace(b'RECIBO jale-recibo@1 ', b'RECIBO jale-recibo@1 \xff', 1)
if consulta:
    sys.stdout.buffer.write(salida)
    sys.exit(0)
log.write_bytes(salida)
sys.exit(codigo)
'''


def esperar_resultado(llamar, *args, **kwargs):
    from adaptadores.jale import EN_CURSO

    limite = time.monotonic() + 25
    while True:
        resultado = llamar(*args, **kwargs)
        if resultado is not EN_CURSO and not getattr(resultado, 'en_curso', False):
            return resultado
        if time.monotonic() >= limite:
            raise AssertionError('el coordinador no dejó resultado')
        time.sleep(.025)


def instalar_sondeo(caso):
    raiz = caso.raiz
    (raiz / 'run-suite.sh').write_text('# doble del sondeo\n')
    ssh = raiz / 'ssh-doble'
    ssh.write_text('#!/bin/bash\nexec ' + shlex.join([
        sys.executable, str(raiz / 'productor.py'), str(raiz), '--consulta']) + ' "$@"\n')
    ssh.chmod(0o700)
    entorno = patch.dict(os.environ, SSH=str(ssh), DESKTOP='desk.example')
    entorno.start()
    caso.addCleanup(entorno.stop)


class JaleTests(Aislado):
    def setUp(self):
        super().setUp()
        # La ausencia de la implementación es un fallo explícito por caso en la base.
        try:
            modulo = importlib.import_module('adaptadores.jale')
        except ImportError:
            self.fail('U9: la base no tiene el adaptador Jale')
        self.Jale = modulo.Jale
        self.productor = self.raiz / 'productor.py'
        self.productor.write_text(PRODUCTOR)
        self.lanzador = self.raiz / 'run-remote.sh'
        self.lanzador.write_text('#!/bin/bash\nexec ' + shlex.join(
            [sys.executable, str(self.productor), str(self.raiz)]) + ' "$@"\n')
        instalar_sondeo(self)
        self.plan([{}])
        self.adaptador = self.Jale(self.lanzador)

    ejecutar_hasta_resultado = staticmethod(esperar_resultado)

    def plan(self, filas):
        (self.raiz / 'plan.json').write_text(json.dumps(filas))

    def lanzamientos(self):
        ruta = self.raiz / 'lanzamientos.jsonl'
        return [json.loads(l) for l in ruta.read_text().splitlines()] if ruta.exists() else []

    def invocaciones(self):
        ruta = self.raiz / 'invocaciones.jsonl'
        return [json.loads(l) for l in ruta.read_text().splitlines()] if ruta.exists() else []

    def suite(self, tren='lote', **kwargs):
        return esperar_resultado(self.adaptador.suite, CANDIDATO, tren, **kwargs)

    def origen(self):
        self.plan({'contract': [{'estados': ['falla']}]})
        return self.suite()[0]

    def repetir(self, origen, objetivo='C', **kwargs):
        return esperar_resultado(self.adaptador.repetir, CANDIDATO, origen,
            Reproduccion('solicitud-' + objetivo, FALLO, objetivo),
            B if objetivo == 'B' else C, 'lote', **kwargs)

    def invalido(self, fila, codigo=None):
        self.plan({'contract': [fila]})
        with self.assertRaises(ResultadoInvalido) as contexto:
            self.suite()
        if codigo:
            self.assertEqual(contexto.exception.resultado.codigo, codigo)
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

    def configurar_rechazo(self, respuesta, *, interrumpida=False):
        filas = {
            '64': {'codigo': 64, 'sin_linea': True},
            '75': {'codigo': 75, 'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n'},
            '127': {'transportes': 3, 'codigo_transporte': 127},
            '125': {'codigo': 125, 'sin_linea': True, 'interrumpida': interrumpida},
            'rojo': {'estados': ['falla']},
        }
        contract = sum(a[2] == 'contract' for a in self.lanzamientos())
        self.plan({'contract': [{}] * contract + [filas.get(respuesta, {})]})

    def verificar_rechazo(self, tipo, **kwargs):
        from test_hasito import GitFalso, verificar_rechazo
        self.git = GitFalso(self.raiz)
        verificar_rechazo(self, tipo, self.configurar_rechazo, **kwargs)

    def test_sen7030_iniciar(self):
        self.verificar_rechazo("iniciar-suite")

    def test_sen7030_reanudar(self):
        self.verificar_rechazo("reanudar-suite")

    def test_sen7030_repetir(self):
        self.verificar_rechazo("repetir")

    def test_sen7030_recuperar(self):
        self.verificar_rechazo("iniciar-suite", recuperacion=True)

    def test_sen7030_abortar(self):
        self.verificar_rechazo("iniciar-suite", decision="abortar")

    def test_sen7030_recuperar_reanudar(self):
        self.verificar_rechazo("reanudar-suite", recuperacion=True)

    def test_sen7030_recuperar_repetir(self):
        self.verificar_rechazo("repetir", recuperacion=True)

    def test_repeticion_sin_recibo_absuelta_desde_diagnostico(self):
        self.verificar_rechazo('repetir', codigo=127, decision='absolver', relanzamientos_previos=2)

    def test_sen7124_recuperar_repeticion_fallida_y_reanudar(self):
        self.verificar_rechazo('repetir', codigo=127, recuperacion=True)
        rechazados = [log for _, log, *_ in self.lanzamientos()
                      if Path(log).with_name('codigo-reenganche-1.json').is_file()]
        self.assertEqual(len(rechazados), 1)
        invocaciones = [i for i in self.invocaciones() if i['log'] == rechazados[0]]
        self.assertEqual(len(invocaciones), 4)
        self.assertEqual(len({i['clave'] for i in invocaciones}), 1)

    def test_sen7124_pausar_suite_sin_recibo_y_abortar(self):
        self.verificar_rechazo('iniciar-suite', codigo=127, decision='abortar', relanzamientos_previos=2)

    def test_sen7279_reanudar_suite_sin_recibo_en_intento_cero(self):
        self.verificar_rechazo('iniciar-suite', codigo=127)

    def test_sen7279_reanudar_suite_sin_recibo_despues_de_75(self):
        self.verificar_rechazo('reanudar-suite', codigo=127)

    def test_sen7279_125_interrumpido_relega_sin_abrir_otra_clave(self):
        from test_hasito import GitFalso, verificar_rechazo
        self.git = GitFalso(self.raiz)
        verificar_rechazo(self, 'iniciar-suite',
            lambda respuesta: self.configurar_rechazo(respuesta, interrumpida=True),
            codigo=125, detalle='corrida-interrumpida')
        contratos = [i for i in self.invocaciones() if '/contract/' in i['log']]
        self.assertEqual([Path(i['log']).parent.name for i in contratos], ['0'])

    def test_sen7279_125_sin_marcador_pausa_por_salida_sin_recibo(self):
        self.verificar_rechazo('iniciar-suite', codigo=125, decision='abortar', relanzamientos_previos=2)

    def recorrer_interrupcion_sin_publicacion(self, *, sin_destino):
        """Un 125 con PUEUE_INTERRUPTED=1 sin PUEUE_ID ni PUEUE_REF, por ticks reales."""
        from coordinadores import ejecutar_tick
        from dominio import Admitido, Entrada, Entrega, Estado, Observacion, Tren, VistaPR
        from ledger import Ledger
        from observador import Falso
        from operativo import resultado_observacion, tick
        from test_hasito import GitFalso
        self.git = GitFalso(self.raiz)
        self.plan({'contract': [{'codigo': 125, 'sin_linea': True, 'interrumpida': True,
                                 'sin_publicacion': True}], 'e2e': [{}]})
        entradas = tuple(Entrada(Entrega('example/project', pr, head, 'apto', 'dirigida'), pr,
                                 Admitido(), pr, tren='lote') for pr, head, _ in CANDIDATO.eslabones)
        actual = Estado('example/project', entradas, (Tren(
            'lote', tuple(e.entrega.recibo for e in entradas), EsperandoCI(CANDIDATO)),))
        obs = Observacion(100, B, tuple(VistaPR(e.entrega.pr, e.entrega.head, apto=True, hallazgos=0,
                                                dirigida=True, ci='verde', conflicto=False)
                                        for e in entradas),
                          ci_candidato='verde', costo_suite_sana_s=10000, ci_recibo='recibo-ci')
        actual, (efecto,) = paso(actual, obs)
        self.assertEqual(efecto.tipo, 'iniciar-suite')
        ledger = Ledger(self.raiz / 'ledger')
        self.addCleanup(ledger.close)
        for entrada in entradas:
            ledger.entregar(entrada.entrega, entrada.recibida)
        ledger.guardar_paso(actual, (efecto,), obs.ahora)
        llegada = esperar_resultado(ejecutar, efecto, actual, obs, self.git, self.adaptador)
        self.assertEqual(llegada.observacion.resultado_suite,
                         RechazoLanzador(llegada.observacion.resultado_suite.evidencia, 'salida-sin-recibo'))
        ledger.registrar_efecto(actual.repo, efecto, obs.ahora,
            {'observacion': resultado_observacion(efecto, llegada.observacion)}, True)
        registro = Path(next(log for _, log, modo, *_ in self.lanzamientos() if modo == 'contract')).parent
        self.assertNotIn('PUEUE_ID=', (registro / 'corrida.log').read_text())
        if sin_destino:
            # La versión publicada antes del relevo no fijaba la intención de destino.
            (registro / 'destino.json').unlink()
        salida = (registro / 'corrida.log').read_bytes()
        lanzamientos = self.lanzamientos()
        invocaciones = self.invocaciones()
        escritor = Mock()
        escritor.ejecutar_feedback.return_value = {'comentario_url': 'aviso', 'status_sha': None}
        observador = Falso(obs)
        trayecto = []
        for n in range(1, 9):
            ejecutar_tick(tick, ledger, actual.repo, observador, obs.ahora + n, self.git,
                          adaptador=self.adaptador, escritor=escritor)
            final = ledger.estado(actual.repo, operativo=True)
            tren = final.trenes[0]
            trayecto.append((type(tren.fase).__name__, tren.relanzamientos_automaticos,
                             final.pausa and final.pausa.detalle))
            if isinstance(tren.fase, Terminal):
                break
        self.assertEqual(trayecto, [('Corriendo', 1, None), ('Corriendo', 2, None), ('Terminal', 2, None)])
        self.assertEqual(tren.fase, Terminal('RELEGADO'))
        self.assertIsNone(final.pausa)
        self.assertEqual(tren.relanzamientos_automaticos, 2)
        evento = next(r for r in ledger.ultimos_eventos(actual.repo) if r['tipo'] == 'lote-relegado')
        self.assertEqual(json.loads(evento['payload'])['motivo'], 'salida-sin-recibo')
        self.assertTrue(all(e.tren is None and e.relegada_en_base == B for e in final.entradas))
        # Sin interrupción acreditada no se abre otra clave ni otro registro.
        self.assertEqual(self.lanzamientos(), lanzamientos)
        self.assertEqual(self.invocaciones(), invocaciones)
        self.assertEqual((registro / 'corrida.log').read_bytes(), salida)

    def test_sen9731_125_interrumpido_sin_publicacion_relega_tras_dos_reenganches(self):
        self.recorrer_interrupcion_sin_publicacion(sin_destino=False)

    def test_sen9731_125_interrumpido_sin_publicacion_ni_destino_relega(self):
        self.recorrer_interrupcion_sin_publicacion(sin_destino=True)

    def test_suite_verde_dos_modos_y_argv_sin_filtros(self):
        ruta, r = self.suite()
        self.assertEqual(r, Completo('verde', costo_s=8))
        self.assertTrue(Path(ruta).is_file())
        self.assertEqual(sorted((a[0], a[2:]) for a in self.lanzamientos()),
                         [('auto', ['contract', C]), ('auto', ['e2e', C])])
        self.assertEqual(self.suite(), (ruta, r))
        self.assertEqual(len(self.lanzamientos()), 2)

    def test_la_suite_no_lee_el_checkout(self):
        with patch('adaptadores.jale.__file__', '/no/existe/jale.py'):
            _, resultado = self.suite()
        self.assertEqual(resultado.veredicto, 'verde')

    def test_suite_roja_firma_y_no_corrida_sin_preexistentes(self):
        self.plan({'contract': [{'estados': ['falla', 'no-corrida']}]})
        _, r = self.suite()
        self.assertEqual((r.veredicto, r.fallos, r.restantes), ('rojo', (FALLO,), (OTRA,)))

    def test_75_sin_recibo_reanuda_sin_repetir_modo_terminado(self):
        self.plan({'e2e': [{'consultas_75': 1}]})
        _, r = self.suite()
        self.assertIsInstance(r, Incompleto)
        _, final = self.suite(intento=1, reanudar=r.reanudar)
        self.assertEqual(final.veredicto, 'verde')
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])
        primera, segunda = [i for i in self.invocaciones() if i['modo'] == 'e2e']
        self.assertEqual((segunda['log'], segunda['clave']), (primera['log'], primera['clave']))

    def filtered(self, host, mode, **options):
        self.adaptador = self.Jale(self.lanzador, host=host, modos=(mode,))
        self.plan([dict(estados=['falla'])])
        origin, result = self.suite()
        request = Reproduccion('filtrada', result.fallos[0], 'B')
        self.plan([dict(codigo=75, canonico=True, estados=['falla'], fallback=host == 'boat', **options)])
        def repeat(train):
            return esperar_resultado(self.adaptador.repetir, CANDIDATO, origin, request, B, train)
        red = repeat('original')
        self.assertEqual([i.firma for i in red.unidades[0].intentos], [FIRMA, FIRMA])
        self.adaptador = self.Jale(self.lanzador, host=host, modos=(mode,))
        for train in ('original', 'otro'):
            self.assertEqual(repeat(train).unidades, red.unidades)
        self.assertEqual(len(self.invocaciones()), 3)
        return Path(self.lanzamientos()[1][1])

    def test_seleccion_desviada(self):
        self.filtered('boat', 'contract', seleccion=True)

    def test_seleccion_directa(self):
        self.filtered('desktop', 'e2e', seleccion=True)

    def test_relevo_en_cache(self):
        self.filtered('desktop', 'contract', relevo=True)

    def test_relevo_y_seleccion(self):
        self.filtered('desktop', 'contract', seleccion=True, relevo=True, term=True)

    def test_relevo_consulta_segunda_tarea(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        origin = self.origen()
        self.plan([dict(codigo=75, canonico=True, estados=['falla'], consultas_75=1,
                        relevo=True, seleccion=True)])
        self.assertIsInstance(self.repetir(origin, 'B'), Incompleto)
        self.assertIsInstance(self.repetir(origin, 'B', intento=1), Incompleto)
        red = self.repetir(origin, 'B', intento=2)
        self.assertIsInstance(red, Repeticion)
        self.assertEqual([i.firma for i in red.unidades[0].intentos], [FIRMA, FIRMA])
        self.assertEqual([i['consulta'] for i in self.invocaciones()], [False, False, True, False, True])
        self.assertEqual(len(self.lanzamientos()), 3)

    def test_relevo_incompatible(self):
        from adaptadores.ejecucion_jale import publicacion
        from adaptadores.jale import leer_recibo
        log = self.filtered('desktop', 'contract', relevo=True)
        raw = log.read_text()
        self.assertEqual(publicacion(raw.splitlines()), ('1', 'job-abcdefgh'))
        for before, after in (('EXIT=124', 'EXIT=75'), ('600.0', '599'), ('CORTE=tope', 'CORTE='),
                              ('GRUPO=rapidas', 'GRUPO=otro'), ('tarea 900 fallida', 'tarea 7 fallida'),
                              ('carril=normal', 'carril=rapido'), ('carril=rapido', 'carril=normal'),
                              ('PUEUE_RECEIPT=1', 'PUEUE_RECEIPT=0'), ('job-12345678', 'job-abcdefgh'),
                              ('PUEUE_ID=900', 'PUEUE_ID=1'), ('sobre '+B, 'sobre '+C),
                              ('sha='+B, 'sha='+C), ('script=ff', 'script=aa'),
                              ('PUEUE_STATE=Done', 'PUEUE_EXIT=0\nPUEUE_STATE=Done')):
            with self.subTest(before=before):
                lines = raw.replace(before, after, 1).splitlines()
                self.assertIsNone(publicacion(lines))
                with self.assertRaises(ResultadoInvalido):
                    leer_recibo(log, 75, B, 'contract', [UNIDAD], host='desktop', lineas=lines)
        for lines in (raw.splitlines()[:-1], raw.replace('tarea 1 fallida', 'tarea 7 fallida').splitlines()):
            with self.assertRaises(ResultadoInvalido):
                leer_recibo(log, 75, B, 'contract', [UNIDAD], host='desktop', lineas=lines)
        self.assertIsNone(publicacion(raw.split('PUEUE_ID=1\n')[0].splitlines()))

    def test_seleccion_y_omision(self):
        from adaptadores.jale import leer_recibo
        log = self.filtered('desktop', 'contract', seleccion=True)
        raw = log.read_text()
        for bad in (raw.replace('1 file', '2 file'), raw.replace('1 file', 'otro'),
                    raw.replace('RECIBO ', 'PARTIAL: contract attempted=1 total=2 failed_files=1 not_run=1\nRECIBO '),
                    raw.replace('scope=partial', 'scope=partial coverage=partial'),
                    raw.replace('filters='+UNIDAD, 'filters='+OTRA)):
            with self.assertRaises(ResultadoInvalido):
                leer_recibo(log, 75, B, 'contract', [UNIDAD], host='desktop', lineas=bad.splitlines())

    def test_seleccion_sin_ejecucion(self):
        from adaptadores.jale import FIN_PUEUE_75, leer_recibo
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('e2e',))
        self.plan([dict(estados=['falla'])])
        origin, result = self.suite()
        request = Reproduccion('filtrada', result.fallos[0], 'B')
        self.plan([dict(codigo=75, canonico=True, seleccion=True, fallback=True, estados=['no-corrida'])])
        esperar_resultado(self.adaptador.repetir, CANDIDATO, origin, request, B, 'original')
        log = Path(self.lanzamientos()[1][1])
        self.assertIs(leer_recibo(log, 75, B, 'e2e', [result.fallos[0].unidad], host='boat'), FIN_PUEUE_75)
        self.assertFalse(self.adaptador.cache_de_base(CANDIDATO, B, result.fallos[0]).exists())

    def test_recibo_cortado_reapertura_y_orden(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        self.plan([dict(codigo=75, malformado=True), {}])
        for _ in range(2):
            _, result = self.suite()
            self.assertEqual(result.detalle, 'recibo-malformado')
            self.assertEqual(len(self.invocaciones()), 1)
        self.assertIsInstance(self.suite(intento=1)[1], Completo)
        self.assertEqual(len(self.lanzamientos()), 2)

    def test_frontera_delegados(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'codigo': 75, 'estados': ['falla'], 'canonico': True, 'delegados': True}])
        for intento in (0, 1):
            _, rojo = self.suite(intento=intento)
            self.assertEqual(rojo.fallos[0].firma, FIRMA)
        self.assertEqual(len(self.invocaciones()), 1)

    def test_frontera_pie_incompleto(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        self.plan([{'codigo': 75, 'sin_linea': True, 'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\ntexto\n'}, {}])
        self.suite()
        self.suite(intento=1)
        self.assertEqual(len(self.lanzamientos()), 1)
        self.assertTrue(all(i['consulta'] for i in self.invocaciones()[1:]))

    def test_frontera_capacidad_implicita(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'pendiente': 'capacidad-agotada: sin_lugar', 'implicito': True}])
        raiz, _ = self.suite()
        self.assertIsInstance(self.suite(intento=1, reanudar=raiz)[1], Completo)
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_frontera_relevo_y_destino(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        for n, marca in enumerate(('', 'REMOTE_RUN_RELEVO: tope de rapidas\n', 'PUEUE_CORTE=tope\n')):
            with self.subTest(marca=marca):
                self.plan([{'consultas_75': 1, 'salida_consulta': marca}])
                tren = 'relevo-' + str(n)
                raiz, _ = self.suite(tren)
                antes = self.invocaciones()
                with patch.dict(os.environ, DESKTOP='otro.example' if not marca else 'desk.example'):
                    _, r = self.suite(tren, intento=1, reanudar=raiz)
                self.assertIsInstance(r, Incompleto)
                self.assertEqual(self.invocaciones(), antes)
                self.assertEqual(len(self.lanzamientos()), n+1)

    def test_frontera_clave_ausente(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        self.plan([{'consultas_75': 1}])
        raiz, _ = self.suite()
        archivo, = (self.raiz / 'por-clave').glob('*.json')
        archivo.rename(self.raiz / 'anterior')
        self.assertIsInstance(self.suite(intento=1, reanudar=raiz)[1], Incompleto)
        self.assertEqual(len(self.lanzamientos()), 1)
        self.assertEqual([i['consulta'] for i in self.invocaciones()], [False, True])

    def test_frontera_no_corrida_y_omision(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        for n, campos in enumerate((dict(estados=['falla', 'no-corrida']),
                                   dict(cobertura='PARTIAL: boat omitted=1\n'),
                                   dict(cambiar={'huella_entorno': {}}))):
            respuesta = dict(codigo=75, canonico=True, delegados=True, estados=['falla'])
            respuesta.update(campos)
            self.plan([respuesta])
            try:
                _, resultado = self.suite('parcial-' + str(n))
            except ResultadoInvalido:
                continue
            self.assertIsInstance(resultado, RechazoLanzador)
        self.assertFalse(list(self.adaptador.estado.rglob('completo.json')))

    def test_frontera_otra_tarea(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        self.plan([{'codigo': 125, 'sin_linea': True, 'salida_pueue':
                   'Pueue: tarea 999 estado=Interrupted\nPueue: tarea 999: interrupción no recuperada tras 10 min; relanzar es una corrida nueva\nPUEUE_INTERRUPTED=1\n'}])
        _, resultado = self.suite()
        self.assertEqual(resultado.detalle, 'salida-sin-recibo')

    def test_frontera_identidad_y_cuerpo(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        for n, cambiar in enumerate(('run_id', 'filters', 'requested', 'firma')):
            self.plan([dict(codigo=75, canonico=True, delegados=True, estados=['falla'])])
            tren = 'identidad-' + str(n)
            _, resultado = self.suite(tren)
            self.assertEqual(resultado.fallos[0].firma, FIRMA)
            log = Path(self.invocaciones()[-1]['log'])
            texto = log.read_text()
            if cambiar == 'firma':
                import base64
                payload = texto.split('RECIBO jale-recibo@1 ')[1].splitlines()[0]
                modificado = base64.b64decode(payload).replace(FIRMA.encode(), b'invalida')
                texto = texto.replace(payload, base64.b64encode(modificado).decode())
            else:
                texto = texto.replace(cambiar + '=', cambiar + '=otro')
            log.write_text(texto)
            with self.assertRaises(ResultadoInvalido):
                self.suite(tren)
        self.assertEqual(len(self.invocaciones()), 4)

    def test_frontera_delegados_en_repeticion(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        origen = self.origen()
        self.plan([dict(codigo=75, canonico=True, delegados=True, estados=['falla'])])
        resultado = self.repetir(origen, 'B')
        self.assertEqual([i.firma for i in resultado.unidades[0].intentos], [FIRMA, FIRMA])
        self.assertEqual(self.repetir(origen, 'B').unidades, resultado.unidades)
        self.assertEqual(len(self.invocaciones()), 3)

    def test_frontera_producto_75_persiste(self):
        self.plan({'contract': [{'codigo': 75, 'estados': ['falla'], 'canonico': True}, {}]})
        for intento in (0, 1):
            _, resultado = self.suite(intento=intento)
            self.assertIsInstance(resultado, Completo)
            self.assertEqual(resultado.fallos[0].firma, FIRMA)
        self.assertEqual(len(self.lanzamientos()), 2)

    def test_frontera_producto_en_repeticion_y_cache(self):
        origen = self.origen()
        self.plan([{'codigo': 75, 'estados': ['falla'], 'canonico': True}])
        resultado = self.repetir(origen, 'B')
        self.assertIsInstance(resultado, Repeticion)
        self.assertEqual([i.firma for i in resultado.unidades[0].intentos], [FIRMA, FIRMA])
        self.plan([{}])
        self.assertEqual(self.repetir(origen, 'B').unidades, resultado.unidades)
        self.assertEqual(len(self.lanzamientos()), 4)

    def test_frontera_corte_antes_de_cache(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'codigo': 75, 'estados': ['falla'], 'canonico': True}, {}])
        _, rojo = self.suite()
        registro = Path(self.lanzamientos()[0][1]).parent
        (registro.parent / 'completo.json').unlink()
        self.assertEqual(self.suite(intento=1)[1], rojo)
        self.assertEqual(len(self.invocaciones()), 1)

    def test_frontera_recibo_sin_result_en_repeticion(self):
        origen = self.origen()
        self.plan([{'codigo': 75, 'estados': ['falla']}])
        self.assertIsInstance(self.repetir(origen, 'B'), Incompleto)
        self.assertIsInstance(self.repetir(origen, 'B', intento=1), Incompleto)
        self.assertEqual(len(self.lanzamientos()), 3)

    def test_frontera_75_contradictorio(self):
        self.invalido({'codigo': 75, 'estados': ['falla'], 'canonico': True,
                       'salida_pueue': 'EXIT=0\n'}, 'salida-no-corresponde')

    def test_frontera_capacidad_y_fragmento(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        for n, causa in enumerate(('capacidad-agotada: sin_lugar', 'fragmento requiere Boat: puerta')):
            self.plan([{'pendiente': causa, 'fase': 'new'}])
            tren = 'espera' + str(n)
            raiz, resultado = self.suite(tren)
            self.assertIsInstance(resultado, Incompleto)
            _, siguiente = self.suite(tren, intento=1, reanudar=raiz)
            self.assertIsInstance(siguiente, Incompleto if n else Completo)
            self.assertEqual(len(self.lanzamientos()), n + 1)

    def test_frontera_corte_antes_de_publicar_clave(self):
        for codigo in (255, 127, 75, 69, 125):
            with self.subTest(codigo=codigo):
                antes = len(self.lanzamientos())
                self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
                self.plan([{'sin_publicar': codigo}])
                tren = 't-' + str(codigo)
                self.suite(tren)
                self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
                self.suite(tren, intento=1)
                self.assertEqual(len(self.lanzamientos()), antes + 1)

    def test_75_con_recibo_no_se_usa_como_fallo(self):
        self.plan({'contract': [{'codigo': 75, 'estados': ['falla']}]})
        self.assertIsInstance(self.suite()[1], Incompleto)

    def test_paro_64_no_reintenta_ni_cambia_host(self):
        self.plan({'contract': [{'codigo': 64, 'sin_linea': True}]})
        recibo = self.suite()
        contract, = [a for a in self.lanzamientos() if a[2] == 'contract']
        evidencia = str(Path(contract[1]).with_name('coordinador.log'))
        self.assertEqual(recibo[1], RechazoLanzador(evidencia, 'lanzador-rechazo'))
        self.assertEqual(desde_datos({'_tipo': 'RechazoLanzador', 'evidencia': evidencia}),
                         recibo[1])
        self.assertEqual(self.suite(), recibo)
        self.assertCountEqual([(a[0], a[2]) for a in self.lanzamientos()],
                              [('auto', 'contract'), ('auto', 'e2e')])

    def test_sha_ajeno(self):
        self.invalido({'cambiar': {'sha': B}}, 'sha-no-corresponde')

    def test_modo_ajeno(self):
        self.invalido({'cambiar': {'modo': 'e2e'}}, 'modo-no-corresponde')

    def test_esquema_ajeno(self):
        self.invalido({'cambiar': {'esquema': 'otro@1'}}, 'esquema-desconocido')

    def test_alcance_ajeno(self):
        self.invalido({'cambiar': {'alcance': 'parcial'}}, 'seleccion-no-corresponde')

    def test_filtros_ajenos(self):
        self.invalido({'cambiar': {'filtros': [UNIDAD]}}, 'seleccion-no-corresponde')

    def test_codigo_no_corresponde(self):
        self.invalido({'cambiar': {'codigo': 1}}, 'salida-no-corresponde')

    def test_cero_con_falla_es_infraestructura(self):
        self.invalido({'estados': ['falla'], 'codigo': 0}, 'veredicto-incoherente')

    def test_e2e_cero_con_fallos_compartidos_es_rojo_para_atribuir(self):
        self.plan({'e2e': [{'estados': ['falla'], 'codigo': 0}]})
        _, r = self.suite()
        self.assertEqual((r.veredicto, r.fallos), ('rojo', (Fallo(
            'apps/web/e2e/a.spec.ts', FIRMA, 'solo-candidato', 'e2e', 'e2e', 'jale', 4),)))

    def test_cero_incompleto_es_infraestructura(self):
        self.invalido({'estados': ['pasa', 'no-corrida'], 'codigo': 0},
                      'veredicto-incoherente')

    def test_completo_incoherente(self):
        self.invalido({'estados': ['falla', 'no-corrida'], 'cambiar': {'completo': True}},
                      'veredicto-incoherente')

    def test_unidad_duplicada(self):
        self.invalido({'duplicar_unidad': True}, 'unidades-desordenadas-o-duplicadas')

    def test_unidades_desordenadas(self):
        self.invalido({'estados': ['falla', 'pasa'], 'invertir': True},
                      'unidades-desordenadas-o-duplicadas')

    def test_sin_linea_con_salida_cero(self):
        self.plan({'contract': [{'sin_linea': True}]})
        _, resultado = self.suite()
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])
        contract, = [a for a in self.lanzamientos() if a[2] == 'contract']
        evidencia = str(Path(contract[1]).with_name('coordinador.log'))
        self.assertEqual(resultado, RechazoLanzador(evidencia, 'salida-sin-recibo'))

    def test_base64_malformado(self):
        self.plan({'contract': [{'malformado': True}]})
        _, resultado = self.suite()
        contract = next(i for i in self.invocaciones() if i['modo'] == 'contract')
        self.assertEqual(resultado, RechazoLanzador(contract['log'], 'recibo-malformado'))
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

    def test_leer_recibo_malformado_conserva_el_log(self):
        from adaptadores.jale import leer_recibo

        log = self.raiz / 'corrida.log'
        prefijo = b'RECIBO jale-recibo@1 '
        casos = {
            'formato': b'RECIBO jale-recibo@1\n',
            'base64': prefijo + b'xxx\n',
            'cortado con texto pegado': prefijo + b'eyJlc3FRESULT mode=contract exit=0\n',
            'json': prefijo + b'ew==\n',  # {
            'payload no UTF-8': prefijo + b'/w==\n',
            'log no UTF-8': prefijo + b'\xff\n',
        }
        for caso, salida in casos.items():
            with self.subTest(caso=caso):
                log.write_bytes(salida)
                self.assertEqual(leer_recibo(log, 0, C, 'contract', (), host='desktop'),
                                 RechazoLanzador(str(log), 'recibo-malformado'))

    def resolver_recibo_malformado(self, decision):
        from adaptadores.jale import EN_CURSO
        from observador import Falso
        from operativo import tick
        from test_hasito import GitFalso
        from test_tren import vista

        self.plan({'contract': [{'malformado': True}, {}]})
        ledger = self.ledger()
        inicial = estado(len(CANDIDATO.eslabones))
        entradas = tuple(replace(e, entrega=replace(e.entrega, head=head),
                                 admision=Admitido(), tren='lote')
                         for e, (_, head, _) in zip(inicial.entradas, CANDIDATO.eslabones))
        recibos = tuple(e.entrega.recibo for e in entradas)
        tren = Tren('lote', recibos, EsperandoCI(CANDIDATO))
        inicial = replace(inicial, entradas=entradas, trenes=(tren,))
        for entrada in entradas:
            ledger.entregar(entrada.entrega, entrada.recibida)
        obs = observacion(ci_candidato='verde', ci_recibo='recibo-ci')
        obs = replace(obs, prs=tuple(vista(e.entrega.pr, head=e.entrega.head) for e in entradas))
        observador = Falso(obs)
        actual, (efecto,) = paso(inicial, obs)
        ledger.guardar_paso(actual, (efecto,), obs.ahora)

        ejecutados = []
        def avanzar(ahora):
            def frontera(nombre, efecto):
                if nombre == 'antes-ejecutar':
                    ejecutados.append(efecto)
            tick(ledger, REPO, observador, ahora, GitFalso(self.raiz), self.adaptador,
                 frontera=frontera)
            return ledger.estado(REPO, operativo=True)

        def esperar_corrida(modo, intento):
            log = self.adaptador.estado / clave('suite', tren.id) / modo / str(intento) / 'corrida.log'
            esperar_resultado(lambda: log if log.with_name('codigo.json').exists() else EN_CURSO)
            return log

        avanzar(101)
        log = esperar_corrida('contract', 0)
        esperar_corrida('e2e', 0)
        pausado = avanzar(102)
        self.assertEqual(pausado.pausa, Pausa('infraestructura', detalle='recibo-malformado',
                                             archivos=(str(log),)))
        self.assertFalse(ledger.outbox(REPO))
        ejecutados.clear()
        invocaciones = self.invocaciones()
        self.assertEqual(avanzar(103).pausa, pausado.pausa)
        self.assertEqual(ejecutados, [])
        self.assertEqual(self.invocaciones(), invocaciones)

        args = cli.parser().parse_args(['juicio', '--repo', REPO, '--tren', tren.id,
                                        '--decision', decision, '--motivo', 'prueba'])
        with patch.object(cli, 'activacion', return_value='activo'):
            codigo, resultado = cli.ejecutar(args, ahora=104)
        self.assertEqual(codigo, 0, resultado)
        resuelto = avanzar(105)
        self.assertIsNone(resuelto.pausa)
        if decision == 'abortar':
            self.assertEqual(resuelto.trenes[0].fase, Terminal('ABORTADO'))
            self.assertEqual(tuple(e.entrega.recibo for e in resuelto.entradas), recibos)
            self.assertTrue(all(e.tren is None and e.terminal is None for e in resuelto.entradas))
            self.assertEqual(self.invocaciones(), invocaciones)
        else:
            nuevo_log = esperar_corrida('contract', 1)
            final = avanzar(106)
            self.assertIsInstance(final.trenes[0].fase, Certificado)
            self.assertEqual([i['log'] for i in self.invocaciones()[len(invocaciones):]],
                             [str(nuevo_log)])

    def test_recibo_malformado_pausa_y_reanudar_produce_veredicto(self):
        self.resolver_recibo_malformado('reanudar')

    def test_recibo_malformado_pausa_y_abortar_devuelve_la_fila(self):
        self.resolver_recibo_malformado('abortar')

    def test_recibo_duplicado(self):
        self.invalido({'duplicar_recibo': True}, 'salida-sin-recibo')

    def test_campo_duplicado_fuera_de_casos_invalida_recibo(self):
        self.plan({'contract': [{'campo_duplicado': 'codigo'}]})
        _, resultado = self.suite()
        contract = next(i for i in self.invocaciones() if i['modo'] == 'contract')
        self.assertEqual(resultado, RechazoLanzador(contract['log'], 'recibo-malformado'))

    def repeticion_paralela_malformada(self, malformado):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',),
                                   repeticiones_paralelas=2)
        origen = self.origen()
        solicitud = Reproduccion('solicitud-C', FALLO, 'C')
        raiz, _, _ = self.adaptador.preparar_repeticion(CANDIDATO, origen, solicitud, C, 'lote')
        logs = {}
        for n in (1, 2):
            registro = raiz / str(n) / '0'
            registro.mkdir(parents=True)
            log = logs[n] = registro / 'corrida.log'
            (registro / 'solicitud.json').write_text(json.dumps([
                'bash', str(self.lanzador), 'boat', str(log), 'contract', C, FALLO.unidad]))
            (registro / 'codigo.json').write_text('1' if n == malformado else '75')
            if n == malformado:
                log.write_text('RECIBO jale-recibo@1 xxx\nRESULT mode=contract exit=1\nEXIT=1\n')
            else:
                (registro / 'corrida.log.boat-pendiente').write_text(json.dumps(
                    {'status': 'pending', 'cause': 'resultado o transporte no acreditado'}))
        resultado = self.repetir(origen)
        self.assertIsInstance(resultado, RechazoLanzador)
        self.assertEqual(resultado.detalle, 'recibo-malformado')

    def test_repeticion_paralela_malformado_en_el_primer_intento_decide(self):
        self.repeticion_paralela_malformada(1)

    def test_repeticion_paralela_malformado_tras_un_75_decide(self):
        self.repeticion_paralela_malformada(2)

    def test_firma_sin_hash_es_infraestructura(self):
        self.invalido({'codigo': 1, 'cambiar': {'unidades': [dict(unidad=UNIDAD,
            resultado='falla', firma='error privado', fallidas=1, duracion_s=1)]}}, 'firma-invalida')

    def test_salida_uso_no_es_rojo(self):
        self.invalido({'codigo': 2}, 'salida-sin-fallo')

    def test_campos_y_tipos_invalidos_nunca_dan_verde(self):
        casos = [
            {'unidades': []},
            {'completo': 1},
            {'huella_entorno': {}},
            {'huella_entorno': {'bun': '1'}},
            {'unidades': [dict(unidad='../a.contract.test.ts', resultado='pasa',
                              firma='', fallidas=0, duracion_s=1)]},
            {'unidades': [dict(unidad=UNIDAD, resultado='pasa',
                              firma='', fallidas=True, duracion_s=1)]},
            {'unidades': [dict(unidad=UNIDAD, resultado='pasa',
                              firma='', fallidas=0, duracion_s=-1)]},
            {'unidades': [dict(unidad=UNIDAD, resultado='pasa',
                              firma='', fallidas=0, duracion_s=10 ** 400)]},
        ]
        for n, cambiar in enumerate(casos):
            with self.subTest(n=n):
                self.plan([{'cambiar': cambiar}])
                with self.assertRaises(ResultadoInvalido):
                    self.suite(tren='invalido-' + str(n))

    def test_repeticion_dos_intentos_ruta_exacta_y_huella_durable(self):
        origen = self.origen()
        self.plan([{'estados': ['falla']}])
        r = self.repetir(origen)
        self.assertIsInstance(r, Repeticion)
        self.assertEqual(r, desde_datos(datos(r)))
        u = r.unidades[0]
        self.assertEqual((u.check, u.parte, u.unidad), ('contract', 'jale', UNIDAD))
        self.assertEqual([i.n for i in u.intentos], [1, 2])
        self.assertTrue(all(i.veredicto == 'falla' and i.firma == FIRMA and
            i.duracion_s == 4 and json.loads(i.huella_entorno)['bun'] == '1.3.3'
            for i in u.intentos))
        self.assertEqual([a[2:] for a in self.lanzamientos()[2:]],
                         [['contract', C, UNIDAD]] * 2)

    def test_repeticion_omitida_no_acredita_pase(self):
        origen = self.origen()
        self.plan([{'estados': ['no-corrida']}])
        r = self.repetir(origen)
        self.assertEqual([i.veredicto for i in r.unidades[0].intentos], ['omitida', 'omitida'])

    def test_cache_base_reutilizada_en_otro_tren_y_candidato(self):
        origen = self.origen()
        self.plan([{}])
        r = self.repetir(origen, 'B')
        # Misma B, otro candidato y otro origen; reencuadra sólo el sobre.
        nuevo = replace(CANDIDATO, C='e' * 40)
        ruta, _ = esperar_resultado(self.adaptador.suite, nuevo, 'otro')
        antes = len(self.lanzamientos())
        r2 = esperar_resultado(self.Jale(self.lanzador).repetir, nuevo, ruta,
            Reproduccion('otra', FALLO, 'B'), B, 'otro', permitir_lanzar=False)
        self.assertEqual(len(self.lanzamientos()), antes)
        self.assertEqual(r2.unidades, r.unidades)
        self.assertEqual(r2.origen_sha, nuevo.C)
        self.assertNotEqual(r2.origen_sha256, r.origen_sha256)

    def test_repeticion_con_registro_de_base_en_curso(self):
        from adaptadores.jale import EN_CURSO
        origen = self.origen()
        self.plan([{'esperar': True}])
        estado = self.adaptador.estado
        registro = estado / clave('repetir', 'otro', 'solicitud-B') / '1' / '0'
        proceso = self.adaptador.lanzar(registro, B, 'contract', (UNIDAD,), True)
        try:
            cache = estado / clave('base', B, FALLO.check, FALLO.unidad) / '1' / 'registro.json'
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps(str(registro.relative_to(estado))))
            solicitud = Reproduccion('solicitud-B', FALLO, 'B')
            resultado = self.adaptador.repetir(CANDIDATO, origen, solicitud, B, 'lote',
                                              permitir_lanzar=False)
            self.assertIs(resultado, EN_CURSO)
        finally:
            (self.raiz / 'seguir').touch()
            proceso.wait(timeout=10)

    def repeticion_valida(self, candidato, origen, solicitud, commit, tren, **kwargs):
        try:
            r = esperar_resultado(self.adaptador.repetir, candidato, origen, solicitud, commit, tren, **kwargs)
        except ResultadoInvalido as exc:
            self.fail('se esperaba Repeticion, recibido ' + exc.resultado.codigo)
        self.assertIsInstance(r, Repeticion)
        self.assertEqual([i.veredicto for i in r.unidades[0].intentos], ['pasa', 'pasa'])
        return r

    def test_r1_subconjunto_publicado_fetch_real_e_idempotente(self):
        from test_aterrizaje import AterrizajeTests
        from dominio import Candidato
        f = AterrizajeTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        miembros = []
        for pr, fecha in ((4, '2001-01-01T00:00:00+0000'),
                          (5, '2001-01-02T00:00:00+0000')):
            with patch.dict(os.environ, {'GIT_AUTHOR_DATE': fecha, 'GIT_COMMITTER_DATE': fecha}):
                head = f.commit({'comun': 'base\n', UNIDAD: 'prueba\n', 'pr-' + str(pr): 'ticket\n'},
                                (f.B,))
            f.push(head, 'refs/pull/' + str(pr) + '/head')
            miembros.append((pr, head))
        c = f.git.armar(f.B, miembros)
        self.assertIsInstance(c, Candidato)
        self.assertIsInstance(f.git.publicar('lote-r1', c.C), Publicado)
        sub = f.git.armar(f.B, miembros[1:])
        self.assertIsInstance(sub, Candidato)
        ancestro = subprocess.run(['git', '-C', str(f.git.ruta), 'merge-base',
                                  '--is-ancestor', sub.C, c.C], capture_output=True)
        self.assertEqual(ancestro.returncode, 1)
        ausente = subprocess.run(['git', '-C', str(f.origen), 'cat-file', '-e', sub.C],
                                capture_output=True)
        self.assertNotEqual(ausente.returncode, 0)
        host = f.raiz / 'host.git'
        subprocess.run(['git', 'init', '--bare', str(host)], capture_output=True, check=True)
        f.comando(host, 'remote', 'add', 'origin', str(f.origen))
        self.lanzador.write_text('#!/bin/bash\n' + shlex.join(['git', '-C', str(host),
            'fetch', '--no-write-fetch-head', 'origin']) + ' "$4" || exit 1\nexec ' + shlex.join(
            [sys.executable, str(self.productor), str(self.raiz)]) + ' "$@"\n')
        self.adaptador = self.Jale(self.lanzador, f.git)
        origen, _ = esperar_resultado(self.adaptador.suite, c, 'lote-r1')
        solicitud = Reproduccion('sub-5', FALLO, 'subconjunto', (5,))
        with patch.object(f.git, 'publicar', wraps=f.git.publicar) as publicar:
            r = self.repeticion_valida(c, origen, solicitud, sub.C, 'lote-r1')
            self.assertEqual(len(publicar.call_args_list), 1)
            nombre, commit = publicar.call_args.args
            self.assertRegex(nombre, r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
            self.assertEqual(commit, sub.C)
            self.assertEqual(f.remoto('refs/heads/tren/' + nombre), sub.C)
            self.assertEqual(self.repeticion_valida(c, origen, solicitud, sub.C, 'lote-r1'), r)
            self.assertTrue(all(llamada.args == (nombre, sub.C)
                                for llamada in publicar.call_args_list))
            self.assertEqual(len(self.lanzamientos()), 4)
            self.repeticion_valida(c, origen, solicitud, sub.C, 'lote-r1', permitir_lanzar=False)
            antes = publicar.call_count
            self.assertIsNone(esperar_resultado(self.adaptador.repetir, c, origen, replace(solicitud, id='otra'),
                                                    sub.C, 'lote-r1', permitir_lanzar=False))
            self.assertEqual(publicar.call_count, antes)

    def test_sen9602_unidad_nueva_en_c_no_se_repite_en_b(self):
        from test_aterrizaje import AterrizajeTests
        from dominio import Candidato
        from git_ops import FalloGit
        f = AterrizajeTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        head = f.commit({'comun': 'base\n', UNIDAD: 'prueba nueva\n'}, (f.B,))
        f.push(head, 'refs/pull/7/head')
        c = f.git.armar(f.B, ((7, head),))
        self.assertIsInstance(c, Candidato)
        self.assertTrue(f.git.existe_archivo(c.C, UNIDAD))
        self.assertFalse(f.git.existe_archivo(f.B, UNIDAD))
        self.assertFalse(f.git.existe_archivo(c.C, 'apps'))
        with self.assertRaises(FalloGit):
            f.git.existe_archivo('e' * 40, UNIDAD)
        self.adaptador = self.Jale(self.lanzador, f.git, repeticiones_paralelas=2)
        self.plan({'contract': [{'estados': ['falla']}]})
        origen, _ = esperar_resultado(self.adaptador.suite, c, 'lote')
        antes = len(self.lanzamientos())
        en_b = Reproduccion('b', FALLO, 'B')
        self.adaptador.adelantar_repeticiones(c, origen, ((en_b, f.B),), 'lote')
        r = esperar_resultado(self.adaptador.repetir, c, origen, en_b, f.B, 'lote')
        self.assertEqual(len(self.lanzamientos()), antes)
        self.assertIsInstance(r, Repeticion)
        self.assertEqual((r.sha, r.origen_sha, r.base), (f.B, c.C, f.B))
        u, = r.unidades
        self.assertEqual((u.check, u.unidad, u.parte, u.definicion, u.existe, u.intentos),
                         ('contract', UNIDAD, 'jale', 'contract:' + UNIDAD, False, ()))
        self.assertEqual(r, desde_datos(datos(r)))
        r = esperar_resultado(self.adaptador.repetir, c, origen, Reproduccion('c', FALLO, 'C'),
                              c.C, 'lote')
        self.assertTrue(r.unidades[0].existe)
        self.assertEqual([i.veredicto for i in r.unidades[0].intentos], ['falla', 'falla'])
        self.assertEqual(len(self.lanzamientos()), antes + 2)

    def test_r1_publicacion_fallida_no_lanza(self):
        origen = self.origen()
        antes = len(self.lanzamientos())
        git = self.adaptador.git = type('Git', (), {'existe_archivo': lambda self, commit, ruta: True})()
        solicitud = Reproduccion('sub', FALLO, 'subconjunto', (2,))
        for resultado in (ErrorGit('publicacion-rechazada'),
                          RamaOcupada('ref', 'd' * 40, C), None):
            with self.subTest(resultado=resultado), \
                 patch.object(git, 'publicar', create=True, return_value=resultado) as publicar:
                with self.assertRaises(ResultadoInvalido) as contexto:
                    esperar_resultado(self.adaptador.repetir, CANDIDATO, origen, solicitud, 'd' * 40, 'lote')
                self.assertEqual(contexto.exception.resultado.codigo, 'subconjunto-no-publicado')
                publicar.assert_called_once()
                self.assertEqual(len(self.lanzamientos()), antes)

    def test_r1_subconjunto_sin_git_es_infraestructura(self):
        origen = self.origen()
        self.plan([{}])
        antes = len(self.lanzamientos())
        solicitud = Reproduccion('sub', FALLO, 'subconjunto', (2,))
        self.assertIsNone(esperar_resultado(self.adaptador.repetir, CANDIDATO, origen, solicitud, 'd' * 40,
                                               'lote', permitir_lanzar=False))
        with self.assertRaises(ResultadoInvalido) as contexto:
            esperar_resultado(self.adaptador.repetir, CANDIDATO, origen, solicitud, 'd' * 40, 'lote')
        self.assertEqual(contexto.exception.resultado.codigo, 'subconjunto-sin-git')
        self.assertEqual(len(self.lanzamientos()), antes)

    def test_r1_base_transporte_no_envenena_otro_tren(self):
        origen = self.origen()
        nuevo = replace(CANDIDATO, C='e' * 40)
        self.plan([{}])
        ruta, _ = esperar_resultado(self.adaptador.suite, nuevo, 'otro')
        for codigo in (255, None):
            with self.subTest(codigo=codigo):
                estado = self.raiz / ('estado-' + str(codigo))
                self.adaptador = self.Jale(self.lanzador, estado=estado)
                antes = len(self.lanzamientos())
                self.plan([{}] * antes + [{'codigo': 255, 'sin_linea': True}, {}])
                # U9 carga este archivo sobre una base sin RechazoLanzador y exige que
                # su fallo histórico sea el del segundo tren: el primero se afirma al final.
                try:
                    resultado = self.repetir(origen, 'B')
                    primero = (type(resultado).__name__, resultado.evidencia, resultado.detalle)
                except ResultadoInvalido as error:
                    primero = ('ResultadoInvalido', error.resultado.codigo)
                self.assertEqual(len(self.lanzamientos()), antes + 1)
                registro = Path(self.lanzamientos()[-1][1]).parent
                if codigo is None:
                    (registro / 'codigo.json').write_text('null')
                    with self.assertRaises(ResultadoInvalido) as contexto:
                        self.repetir(origen, 'B')
                    self.assertEqual(contexto.exception.resultado.codigo, 'salida-no-utilizable')
                self.adaptador = self.Jale(self.lanzador, estado=estado)
                r = self.repeticion_valida(nuevo, ruta, Reproduccion('otra', FALLO, 'B'), B, 'otro')
                self.assertEqual(len(self.lanzamientos()), antes + 3)
                self.assertEqual(r.origen_sha, nuevo.C)
                antes = len(self.lanzamientos())
                self.assertEqual(self.repeticion_valida(nuevo, ruta,
                    Reproduccion('tercera', FALLO, 'B'), B, 'tercero', permitir_lanzar=False).unidades,
                    r.unidades)
                self.assertEqual(len(self.lanzamientos()), antes)
                self.assertEqual(primero, ('RechazoLanzador', str(registro / 'coordinador.log'),
                                           'salida-sin-recibo'))

    def test_r1_base_75_no_consume_reanudacion_otro_tren(self):
        origen = self.origen()
        nuevo = replace(CANDIDATO, C='e' * 40)
        ruta, _ = esperar_resultado(self.adaptador.suite, nuevo, 'otro')
        antes = len(self.lanzamientos())
        self.plan([{}] * (antes + 1) + [{'codigo': 75, 'estados': ['pasa'],
                                        'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n'}, {}])
        r = self.repetir(origen, 'B')
        self.assertIsInstance(r, Incompleto)
        self.assertIsNone(esperar_resultado(self.adaptador.repetir, nuevo, ruta, Reproduccion('otra', FALLO, 'B'),
                                               B, 'otro', permitir_lanzar=False))
        r2 = self.repeticion_valida(nuevo, ruta, Reproduccion('otra', FALLO, 'B'), B, 'otro')
        self.assertEqual(len(self.lanzamientos()), antes + 3)
        self.assertEqual(self.repetir(origen, 'B', intento=1,
                                    reanudar=r.reanudar).unidades, r2.unidades)
        self.assertEqual(len(self.lanzamientos()), antes + 3)

    def test_repeticion_75_reanuda_sin_repetir_primer_intento(self):
        origen = self.origen()
        self.plan([{}, {}, {}, {'codigo': 75, 'sin_linea': True,
                               'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n'}, {}])
        r = self.repetir(origen)
        self.assertIsInstance(r, Incompleto)
        final = self.repetir(origen, intento=1, reanudar=r.reanudar)
        self.assertEqual([i.veredicto for i in final.unidades[0].intentos], ['pasa', 'pasa'])
        self.assertEqual(len(self.lanzamientos()), 5)

    def test_atribucion_confirma_en_c_y_b_sin_preexistente_prematuro(self):
        origen = self.origen()
        self.plan([{'estados': ['falla']}])
        rc = self.repetir(origen)
        rb = self.repetir(origen, 'B')
        evidencias = tuple(Evidencia(Reproduccion('r' + objetivo, FALLO, objetivo, costo_s=8), r)
                          for objetivo, r in (('C', rc), ('B', rb)))
        p = planificar((FALLO,), (1,), evidencias, 100)
        self.assertTrue(p.terminado)
        self.assertEqual(p.causas, ())

    def atribuir_con_casos(self, casos_suite, casos_repeticion, *, acreditados=False,
                          campo_duplicado=None, casos_base=None, acreditados_base=None):
        previos = sum(a[2] == 'contract' for a in self.lanzamientos())
        tren = 'casos-' + str(previos)
        candidato = replace(CANDIDATO, B=format(previos + 1, '040x'))
        roja = {'estados': ['falla']}
        repeticion = {'campo_duplicado': campo_duplicado}
        if casos_suite is not SIN_CASOS:
            roja['casos'] = casos_suite
        if casos_repeticion is not SIN_CASOS:
            repeticion['casos'] = casos_repeticion
        base = dict(repeticion)
        if casos_base is SIN_CASOS:
            base.pop('casos', None)
        elif casos_base is not None:
            base['casos'] = casos_base
        self.plan({'contract': [{}] * previos + [roja] + [repeticion] * 2 + [base] * 2})
        origen, suite = esperar_resultado(self.adaptador.suite, candidato, tren)
        self.assertEqual(suite, Completo('rojo', (FALLO,), costo_s=8))

        evidencias = ()
        for objetivo, commit in (('C', candidato.C), ('B', candidato.B)):
            plan = planificar(suite.fallos, (1,), evidencias, 100, absolver=True,
                              firma_distingue_fallo=self.adaptador.firma_distingue_fallo)
            self.assertEqual(plan.siguiente.objetivo, objetivo)
            resultado = esperar_resultado(self.adaptador.repetir, candidato, origen,
                                           plan.siguiente, commit, tren)
            self.assertEqual([i.veredicto for i in resultado.unidades[0].intentos], ['pasa'] * 2)
            esperado = acreditados if objetivo == 'C' or acreditados_base is None else acreditados_base
            self.assertEqual([i.caso_ejecutado for i in resultado.unidades[0].intentos],
                             [esperado] * 2)
            evidencias += (Evidencia(plan.siguiente, resultado),)
        return planificar(suite.fallos, (1,), evidencias, 100, absolver=True,
                          firma_distingue_fallo=self.adaptador.firma_distingue_fallo)

    def test_atribucion_absuelve_si_c_y_b_acreditan_el_caso_fallido(self):
        plan = self.atribuir_con_casos([dict(caso=CASO, resultado='falla')],
                                      [dict(caso=CASO, resultado='pasa')], acreditados=True)
        self.assertTrue(plan.terminado)
        self.assertEqual(plan.incierto, '')
        absolucion, = plan.absoluciones
        self.assertEqual((absolucion.fallo, absolucion.caso), (FALLO, 1))

    def test_atribucion_pide_juicio_si_falta_evidencia_del_caso(self):
        falla = dict(caso=CASO, resultado='falla')
        pasa = dict(caso=CASO, resultado='pasa')
        escenarios = (
            ('omitida', [falla], [dict(caso=CASO, resultado='omitida')]),
            ('recuperada', [falla], [dict(caso=CASO, resultado='recuperada')]),
            ('suite vieja', SIN_CASOS, [pasa]),
            ('repetición vieja', [falla], SIN_CASOS),
            ('sin fallos individuales', [dict(caso=CASO, resultado='recuperada')], [pasa]),
            ('segundo caso ausente', [falla, dict(caso=CASO + ' dos', resultado='falla')], [pasa]),
            ('lista malformada', [falla], {'caso': CASO, 'resultado': 'pasa'}),
            ('identidad vacía', [falla], [dict(caso='', resultado='pasa'), pasa]),
            ('resultado desconocido', [falla], [pasa, dict(caso='otro', resultado='verde')]),
            ('identidad duplicada en la suite', [falla, falla], [pasa]),
            ('identidad duplicada en la repetición', [falla], [pasa, pasa]),
        )
        for escenario, casos_suite, casos_repeticion in escenarios:
            with self.subTest(escenario=escenario):
                plan = self.atribuir_con_casos(casos_suite, casos_repeticion)
                self.assertFalse(plan.terminado)
                self.assertEqual(plan.incierto, 'confirmacion-candidato:' + UNIDAD)
                self.assertEqual(plan.absoluciones, ())

    def test_atribucion_pide_juicio_si_b_no_acredita_el_caso(self):
        falla = dict(caso=CASO, resultado='falla')
        pasa = dict(caso=CASO, resultado='pasa')
        for escenario, casos_base in (('omitida', [dict(caso=CASO, resultado='omitida')]),
                                      ('ausente', [dict(caso='otro', resultado='pasa')]),
                                      ('recibo viejo', SIN_CASOS)):
            with self.subTest(escenario=escenario):
                plan = self.atribuir_con_casos([falla], [pasa], acreditados=True,
                                               casos_base=casos_base, acreditados_base=False)
                self.assertFalse(plan.terminado)
                self.assertEqual(plan.incierto, 'confirmacion-candidato:' + UNIDAD)
                self.assertEqual(plan.absoluciones, ())

    def test_clave_duplicada_dentro_de_un_caso_descarta_evidencia_sin_rechazar(self):
        plan = self.atribuir_con_casos([dict(caso=CASO, resultado='falla')],
                                      [dict(caso=CASO, resultado='pasa', n=1)],
                                      campo_duplicado='n')
        self.assertEqual(plan.incierto, 'confirmacion-candidato:' + UNIDAD)

    def test_campo_duplicado_en_casos_solo_descarta_evidencia(self):
        plan = self.atribuir_con_casos([dict(caso=CASO, resultado='falla')],
                                      [dict(caso=CASO, resultado='pasa')], campo_duplicado='caso')
        self.assertEqual(plan.incierto, 'confirmacion-candidato:' + UNIDAD)

    def test_sin_permiso_no_lanza_y_recupera_recibo_existente(self):
        self.assertIsNone(self.suite(permitir_lanzar=False))
        self.assertEqual(self.lanzamientos(), [])
        original = self.suite()
        self.assertEqual(self.suite(permitir_lanzar=False), original)
        self.assertEqual(len(self.lanzamientos()), 2)

    def test_solo_recibos_no_reabre_coordinador_sin_resultado(self):
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        registro = self.adaptador.estado / clave('suite', 'lote') / 'contract' / '0'
        registro.mkdir(parents=True)
        (registro / 'solicitud.json').write_text(json.dumps(['bash', str(self.lanzador.resolve()),
            'auto', str(registro / 'corrida.log'), 'contract', C]))
        (registro / 'iniciado.json').write_text(json.dumps({'clave': 'clave-de-prueba'}))
        with patch('adaptadores.jale.subprocess.Popen') as popen:
            self.assertIsNone(self.suite(permitir_lanzar=False, solo_recibos=True))
        popen.assert_not_called()

    def test_solo_recibos_recoge_un_reenganche_antes_de_que_suelte_el_candado(self):
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        anterior = self.suite()
        raiz_modo = self.adaptador.estado / clave('suite', 'lote') / 'contract'
        registro = raiz_modo / '0'
        (raiz_modo / 'completo.json').unlink()
        (registro / 'codigo-reenganche-1.json').write_text('127')
        (raiz_modo / 'efecto-0-1.json').write_text('[0, "1"]')
        with (registro / 'candado').open('a') as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            resultado = self.adaptador.suite(CANDIDATO, 'lote', permitir_lanzar=False,
                reenganche=(1, str(registro / 'coordinador.log')), solo_recibos=True)
        self.assertEqual(resultado, anterior)
        self.assertEqual(len(self.invocaciones()), 1)

    def test_crash_real_tick_durante_lanzamiento_se_reengancha(self):
        self.plan([{'esperar': True}, {}])
        helper = self.raiz / 'tick.py'
        # En macOS pause() regresa cuando termina un hijo; el bucle deja vivo al auxiliar hasta el kill.
        helper.write_text('import signal, sys\nsys.path.insert(0, ' + repr(str(Path(__file__).resolve().parents[1])) +
            ')\nfrom adaptadores.jale import Jale\nfrom dominio import Candidato\nJale(' +
            repr(str(self.lanzador)) + ').suite(Candidato(' + repr(B) + ', (), ' + repr(C) +
            ', "d" * 40), "lote")\nwhile True:\n    signal.pause()\n')
        proceso = subprocess.Popen([sys.executable, str(helper)])
        try:
            limite = time.monotonic() + 10
            while not (self.raiz / 'listo').exists() and time.monotonic() < limite:
                time.sleep(.02)
            self.assertTrue((self.raiz / 'listo').exists())
            from operador import lanzamiento_activo
            registro = Path(self.lanzamientos()[0][1]).parent
            self.assertTrue(lanzamiento_activo(registro / 'candado'))
            self.assertIsNone(proceso.poll())
        finally:
            if proceso.poll() is None:
                proceso.kill()
            proceso.wait(timeout=5)
            (self.raiz / 'seguir').write_text('seguir')
        self.assertEqual(proceso.returncode, -signal.SIGKILL)
        _, r = self.suite()
        self.assertEqual(r.veredicto, 'verde')
        self.assertEqual(len(self.lanzamientos()), 2)

    def test_coordinador_interrumpido_no_duplica_lanzamiento_incierto(self):
        registro = self.adaptador.estado / clave('suite', 'lote') / 'contract' / '0'
        registro.mkdir(parents=True)
        (registro / 'solicitud.json').write_text(json.dumps(['bash', str(self.lanzador.resolve()),
            'auto', str(registro / 'corrida.log'), 'contract', C]))
        (registro / 'iniciado.json').write_text('true')
        with self.assertRaises(ResultadoInvalido) as contexto:
            self.suite()
        self.assertEqual(contexto.exception.resultado.codigo, 'corrida-interrumpida')
        self.assertEqual([a[2] for a in self.lanzamientos()], ['e2e'])

    def test_u23_muerte_del_grupo_del_coordinador_recupera_el_mismo_trabajo(self):
        self.plan([{'esperar': True}, {}])
        helper = self.raiz / 'tick-u23.py'
        helper.write_text('import sys\nsys.path.insert(0, ' + repr(str(Path(__file__).resolve().parents[1])) +
            ')\nfrom adaptadores.jale import Jale\nfrom dominio import Candidato\nJale(' +
            repr(str(self.lanzador)) + ', modos=("contract",)).suite(Candidato(' + repr(B) + ', (), ' + repr(C) +
            ', "d" * 40), "lote")\n')
        with (self.raiz / 'tick-u23.log').open('w') as salida:
            proceso = subprocess.Popen([sys.executable, str(helper)], stdout=salida, stderr=salida)
            try:
                limite = time.monotonic() + 10
                while not (self.raiz / 'listo').exists() and time.monotonic() < limite:
                    time.sleep(.02)
                self.assertTrue((self.raiz / 'listo').exists())
            finally:
                if proceso.poll() is None:
                    proceso.kill()
                proceso.wait(timeout=5)
                invocaciones = self.invocaciones()
                if invocaciones:
                    grupo = invocaciones[0]['pgid']
                    self.assertNotEqual(grupo, os.getpgrp())
                    try:
                        os.killpg(grupo, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                (self.raiz / 'seguir').write_text('seguir')
        registro = Path(self.lanzamientos()[0][1]).parent
        self.assertFalse((registro / 'codigo.json').exists())
        iniciado = (registro / 'iniciado.json').read_text()
        # Recuperar trabajo autorizado tampoco requiere admisión para lanzar uno nuevo.
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        _, r = self.suite(permitir_lanzar=False)
        self.assertEqual(r.veredicto, 'verde')
        self.assertEqual((registro / 'iniciado.json').read_text(), iniciado)
        self.assertEqual(json.loads(iniciado), {'clave': self.invocaciones()[0]['clave']})
        self.assertEqual(self.invocaciones()[0]['clave'], self.invocaciones()[1]['clave'])
        self.assertEqual(self.invocaciones()[0]['log'], self.invocaciones()[1]['log'])
        self.assertIn('PUEUE_REENGANCHE=0', (registro / 'coordinador.log').read_text())
        self.assertEqual(len(self.invocaciones()), 2)
        self.assertEqual(len(self.lanzamientos()), 1)
        self.assertEqual(json.loads((registro / 'codigo.json').read_text()), 0)
        self.assertEqual(self.suite()[1], r)
        self.assertEqual(len(self.invocaciones()), 2)

    def test_u23_clave_estable_y_distinta_por_intento_modo_y_tren(self):
        self.plan({'contract': [{'codigo': 75, 'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n'}, {}]})
        _, incompleto = self.suite()
        primero = next(i for i in self.invocaciones() if i['modo'] == 'contract')
        registro = Path(primero['log']).parent
        iniciado = json.loads((registro / 'iniciado.json').read_text())
        self.assertEqual(iniciado, {'clave': primero['clave']})
        self.assertIsInstance(incompleto, Incompleto)
        self.assertEqual(self.suite()[1], incompleto)
        self.assertEqual(json.loads((registro / 'iniciado.json').read_text()), iniciado)
        with patch.dict(os.environ, {'REMOTE_RUN_CLAVE': 'clave-del-padre'}):
            ruta, final = self.suite(intento=1, reanudar=incompleto.reanudar)
            self.assertEqual(final.veredicto, 'verde')
            self.assertEqual(self.suite(intento=1), (ruta, final))
            self.assertEqual(self.suite(tren='otro')[1].veredicto, 'verde')
        claves = [i['clave'] for i in self.invocaciones()]
        self.assertEqual(len(claves), 5)
        self.assertEqual(len(set(claves)), 5)
        for valor in claves:
            self.assertRegex(valor, r'^[A-Za-z0-9._-]{8,128}$')
            self.assertNotEqual(valor, 'clave-del-padre')

    def test_u23_transporte_255_reengancha_con_la_misma_clave(self):
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        self.plan([{'transportes': 2}])
        ruta, r = self.suite()
        self.assertEqual(r.veredicto, 'verde')
        invocaciones = self.invocaciones()
        self.assertEqual(len(invocaciones), 3)
        self.assertEqual(len({i['clave'] for i in invocaciones}), 1)
        self.assertRegex(invocaciones[0]['clave'], r'^[A-Za-z0-9._-]{8,128}$')
        self.assertEqual(len(self.lanzamientos()), 1)
        registro = Path(invocaciones[0]['log']).parent
        self.assertEqual(json.loads((registro / 'codigo.json').read_text()), 0)
        self.assertEqual(self.suite(), (ruta, r))
        self.assertEqual(len(self.invocaciones()), 3)

    def test_sen7124_transporte_127_reengancha_con_la_misma_clave(self):
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        self.plan([{'transportes': 1, 'codigo_transporte': 127}])
        _, resultado = self.suite()
        self.assertEqual(resultado, Completo('verde', costo_s=4))
        primera, segunda = self.invocaciones()
        self.assertRegex(primera['clave'], r'^[A-Za-z0-9._-]{8,128}$')
        self.assertEqual((primera['clave'], primera['log']), (segunda['clave'], segunda['log']))
        self.assertEqual(len(self.lanzamientos()), 1)
        log = Path(primera['log'])
        self.assertEqual(log.with_name('coordinador.log').read_text().splitlines(),
                         ['PUEUE_ID=0', 'Wsl/Service/WSAETIMEDOUT', 'PUEUE_REENGANCHE=0'])
        self.assertEqual(json.loads(log.with_name('codigo.json').read_text()), 0)

    def test_sen7279_repite_el_tick_tras_archivar_sin_reabrir_otra_salida(self):
        transporte = {'transportes': 3, 'codigo_transporte': 127}
        self.plan([transporte])
        _, rechazo = self.suite()
        self.assertIsInstance(rechazo, RechazoLanzador)
        self.assertEqual(rechazo.detalle, 'salida-sin-recibo')
        registro = Path(rechazo.evidencia).parent
        codigo = registro / 'codigo.json'
        anterior = registro / 'codigo-reenganche-1.json'
        reenganche = (1, rechazo.evidencia)
        self.assertIsNone(self.suite(reenganche=reenganche, permitir_lanzar=False))
        self.assertEqual(json.loads(codigo.read_text()), 127)
        with patch('adaptadores.jale.subprocess.Popen', side_effect=RuntimeError('tick interrumpido')):
            with self.assertRaisesRegex(RuntimeError, 'tick interrumpido'):
                self.suite(reenganche=reenganche)
        self.assertFalse(codigo.exists())
        self.assertEqual(json.loads(anterior.read_text()), 127)
        self.assertEqual(len(self.invocaciones()), 6)

        _, resultado = self.suite(reenganche=reenganche)
        self.assertEqual(resultado, Completo('verde', costo_s=8))
        invocaciones = self.invocaciones()
        contract = [i for i in invocaciones if i['modo'] == 'contract']
        self.assertEqual({(i['log'], i['clave']) for i in contract},
                         {(str(registro / 'corrida.log'), contract[0]['clave'])})
        self.assertEqual(json.loads(codigo.read_text()), 0)
        self.comprobar_corridas_suite('contract', (1, 1, 4))
        self.comprobar_corridas_suite('e2e', (1, 1, 4))
        self.assertEqual(self.suite(reenganche=reenganche)[1], resultado)
        self.assertEqual(self.invocaciones(), invocaciones)
        self.assertEqual(json.loads(anterior.read_text()), 127)

    def test_sen7279_reengancha_con_el_lanzador_vigente_del_operador(self):
        from unittest.mock import Mock
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        viejo = self.raiz / 'snapshot-viejo.sh'
        vigente = self.raiz / 'snapshot-vigente.sh'
        viejo.write_text(self.lanzador.read_text())
        vigente.write_text(self.lanzador.read_text())
        operador = Mock(checkout=self.raiz)
        operador.lanzador.return_value = str(viejo)
        operador.entorno_lanzador.return_value = None
        self.adaptador.operador = operador
        self.plan([{'transportes': 3, 'codigo_transporte': 127}])
        _, rechazo = self.suite()
        self.assertEqual(rechazo.detalle, 'salida-sin-recibo')
        registro = Path(rechazo.evidencia).parent
        solicitud = registro / 'solicitud.json'
        argv = json.loads(solicitud.read_text())
        self.assertEqual(argv[1], str(viejo))
        iniciado = (registro / 'iniciado.json').read_bytes()
        viejo.write_text('#!/bin/bash\nexit 64\n')
        operador.lanzador.return_value = str(vigente)
        self.adaptador.host = 'desktop'
        reenganche = (1, rechazo.evidencia)

        with patch('adaptadores.jale.subprocess.Popen', side_effect=RuntimeError('tick interrumpido')):
            with self.assertRaisesRegex(RuntimeError, 'tick interrumpido'):
                self.suite(reenganche=reenganche)
        self.assertEqual(json.loads(solicitud.read_text()), [argv[0], str(vigente), *argv[2:]])
        operador.lanzador.assert_called_with(str(self.lanzador), 'lote', registro / 'codigo.json')
        # Entra otro cambio del lanzador antes de que el tick siguiente recupere el reenganche.
        posterior = self.raiz / 'snapshot-posterior.sh'
        posterior.write_text(self.lanzador.read_text())
        vigente.write_text('#!/bin/bash\nexit 64\n')
        operador.lanzador.return_value = str(posterior)
        _, resultado = self.suite(reenganche=reenganche)
        self.assertEqual(json.loads(solicitud.read_text()), [argv[0], str(posterior), *argv[2:]])
        operador.validar_guardado.assert_called_with(str(posterior))
        self.assertEqual(operador.lanzador.call_count, 3)
        self.assertEqual(resultado, Completo('verde', costo_s=4))
        self.assertEqual((registro / 'iniciado.json').read_bytes(), iniciado)
        self.assertEqual(json.loads((registro / 'codigo-reenganche-1.json').read_text()), 127)
        self.assertEqual(json.loads((registro / 'codigo.json').read_text()), 0)
        invocaciones = self.invocaciones()
        self.assertEqual(len(invocaciones), 4)
        self.assertEqual({Path(i['log']).parent.name for i in invocaciones}, {'0'})
        self.assertEqual({i['clave'] for i in invocaciones}, {json.loads(iniciado)['clave']})
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_sen7279_64_dentro_de_un_reenganche_no_autoriza_otra_clave(self):
        from unittest.mock import Mock
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        bueno = self.raiz / 'snapshot-bueno.sh'
        rechaza = self.raiz / 'snapshot-rechaza.sh'
        bueno.write_text(self.lanzador.read_text())
        rechaza.write_text('#!/bin/bash\nexit 64\n')
        operador = Mock(checkout=self.raiz)
        operador.lanzador.return_value = str(bueno)
        operador.entorno_lanzador.return_value = None
        self.adaptador.operador = operador
        self.plan([{'transportes': 3, 'codigo_transporte': 127}])
        _, rechazo = self.suite()
        self.assertEqual(rechazo.detalle, 'salida-sin-recibo')
        registro = Path(rechazo.evidencia).parent
        clave = json.loads((registro / 'iniciado.json').read_text())['clave']
        operador.lanzador.return_value = str(rechaza)
        # El lanzador no vuelve a invocarse. El 64 llega del sondeo por referencia.
        (self.raiz / 'rechazo-sondeo').touch()
        _, segundo = self.suite(reenganche=(1, rechazo.evidencia))
        self.assertEqual(segundo.detalle, 'salida-sin-recibo')
        self.assertEqual(json.loads((registro / 'codigo.json').read_text()), 64)
        operador.lanzador.return_value = str(bueno)
        (self.raiz / 'rechazo-sondeo').unlink()
        _, resultado = self.suite(reenganche=(2, rechazo.evidencia))
        self.assertEqual(resultado, Completo('verde', costo_s=4))
        self.assertEqual(json.loads((registro / 'codigo-reenganche-2.json').read_text()), 64)
        invocaciones = self.invocaciones()
        self.assertEqual({Path(i['log']).parent.name for i in invocaciones}, {'0'})
        self.assertEqual({i['clave'] for i in invocaciones}, {clave})
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_sen7279_reengancha_repeticion_de_base_y_comparte_recibo(self):
        from dominio import RechazoLanzador
        origen = self.origen()
        self.plan([{}, {}, {}, {'transportes': 3, 'codigo_transporte': 127}])
        rechazo = self.repetir(origen, 'B')
        self.assertIsInstance(rechazo, RechazoLanzador)
        self.assertEqual(rechazo.detalle, 'salida-sin-recibo')
        registro = Path(rechazo.evidencia).parent
        self.assertEqual(json.loads((registro / 'codigo.json').read_text()), 127)

        resultado = self.repetir(origen, 'B', reenganche=(1, rechazo.evidencia))
        self.assertIsInstance(resultado, Repeticion)
        self.assertEqual(json.loads((registro / 'codigo-reenganche-1.json').read_text()), 127)
        self.assertEqual(json.loads((registro / 'codigo.json').read_text()), 0)
        invocaciones = self.invocaciones()
        self.assertEqual(len(invocaciones), 7)
        self.assertEqual({(i['log'], i['clave']) for i in invocaciones[-4:]},
                         {(str(registro / 'corrida.log'), invocaciones[-4]['clave'])})
        self.assertEqual(len(self.lanzamientos()), 4)
        otro = esperar_resultado(self.adaptador.repetir, CANDIDATO, origen, Reproduccion('otra', FALLO, 'B'),
                                      B, 'otro', permitir_lanzar=False)
        self.assertEqual(otro.unidades, resultado.unidades)
        self.assertEqual(self.invocaciones(), invocaciones)

    def test_sen7279_reengancha_repeticion_aunque_otro_tren_complete_el_cache(self):
        origen = self.origen()
        self.plan([{}, {}, {}, {'transportes': 3, 'codigo_transporte': 127}, {}])
        rechazo = self.repetir(origen, 'B')
        clave_original = self.invocaciones()[-1]['clave']
        solicitud = Reproduccion('otra', FALLO, 'B')
        otro = self.repeticion_valida(CANDIDATO, origen, solicitud, B, 'otro')
        invocaciones = self.invocaciones()

        resultado = self.repetir(origen, 'B', reenganche=(1, rechazo.evidencia))
        registro = Path(rechazo.evidencia).parent
        self.assertIsInstance(resultado, Repeticion)
        self.assertEqual(json.loads((registro / 'codigo-reenganche-1.json').read_text()), 127)
        reenganchada, = self.invocaciones()[len(invocaciones):]
        self.assertEqual((reenganchada['log'], reenganchada['clave']),
                         (str(registro / 'corrida.log'), clave_original))
        self.assertEqual(len(self.lanzamientos()), 5)
        self.assertEqual(self.repeticion_valida(CANDIDATO, origen, solicitud,
            B, 'tercero', permitir_lanzar=False).unidades, otro.unidades)

    def test_u23_transporte_255_agota_limite_y_conserva_salida(self):
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        self.plan([{'codigo': 255, 'sin_linea': True}])
        recibo = self.suite()
        self.assertEqual(self.suite(), recibo)
        invocaciones = self.invocaciones()
        self.assertEqual(len(invocaciones), 3)
        self.assertEqual(len({i['clave'] for i in invocaciones}), 1)
        self.assertEqual(len(self.lanzamientos()), 1)
        registro = Path(invocaciones[0]['log']).parent
        self.assertEqual(recibo[1], RechazoLanzador(str(registro / 'coordinador.log'),
                                                  'salida-sin-recibo'))
        self.assertEqual(json.loads((registro / 'codigo.json').read_text()), 255)

    def test_u23_125_se_guarda_sin_reintento_con_la_misma_clave(self):
        self.plan({'contract': [{'codigo': 125, 'sin_linea': True}, {}]})
        recibo = self.suite()
        self.assertEqual(self.suite(), recibo)
        self.assertEqual(len(self.invocaciones()), 2)
        registro = Path(next(i['log'] for i in self.invocaciones() if i['modo'] == 'contract')).parent
        self.assertEqual(recibo[1], RechazoLanzador(str(registro / 'coordinador.log'),
                                                  'salida-sin-recibo'))
        self.assertEqual(json.loads((registro / 'codigo.json').read_text()), 125)
        self.assertEqual(self.suite(intento=1), recibo)
        self.assertEqual(len(self.invocaciones()), 3)
        self.assertEqual(len({i['clave'] for i in self.invocaciones()}), 2)

    def test_boat_ejecuta_ambos_modos_en_paralelo_y_agrega_el_fallback(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', boat_esperar_s=42)
        self.plan({'contract': [{'barrera': True, 'fallback': True,
                                 'estados': ['falla', 'no-corrida']}],
                   'e2e': [{'barrera': True, 'estados': ['falla']}]})
        with patch.dict(os.environ, {'REMOTE_RUN_CLAVE': 'clave-heredada',
                                     'SEN_E2E_FRAGMENTO': '1/2', 'TURBO_FORCE': 'false'}):
            ruta, resultado = self.suite()
        e2e = Fallo('apps/web/e2e/a.spec.ts', FIRMA, 'solo-candidato', 'e2e', 'e2e', 'jale', 4)
        self.assertEqual(resultado, Completo('rojo', (FALLO, e2e), 8, (OTRA,)))
        self.assertEqual([r['codigo'] for r in json.loads(Path(ruta).read_text())], [1, 1])
        invocaciones = self.invocaciones()
        self.assertCountEqual([(i['host'], i['modo']) for i in invocaciones],
                             [('boat', 'contract'), ('boat', 'e2e')])
        for i in invocaciones:
            self.assertTrue((self.raiz / ('cruzado-' + i['modo'])).exists())
            variables = dict(i['boat'])
            self.assertRegex(variables.pop('SEN_RUN_ID'), r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$')
            self.assertEqual(variables, {'REMOTE_RUN_CLAVE': None, 'SEN_E2E_FRAGMENTO': None,
                'SEN_RUN_OWNER': 'pao-tren', 'SEN_BOAT_PRIORIDAD': 'tren',
                'SEN_BOAT_ESPERAR': '42', 'TURBO_FORCE': 'true'})
            encabezado = ('HOST=desktop fallback=sin-lugar' if i['modo'] == 'contract'
                          else 'HOST=boat fallback=none')
            self.assertIn(encabezado, Path(i['log']).read_text())
        self.assertNotEqual(*[i['boat']['SEN_RUN_ID'] for i in invocaciones])

    def test_boat_cero_con_recibo_ignora_omisiones_de_tipos(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'cobertura': 'PARTIAL: boat types-omitted=2\n'}])
        ruta, resultado = self.suite()
        self.assertEqual(resultado, Completo('verde', costo_s=4))
        self.assertEqual(json.loads(Path(ruta).read_text())[0]['codigo'], 0)
        self.assertEqual(self.invocaciones()[0]['boat']['SEN_BOAT_ESPERAR'], '180')

    def test_boat_adapta_espera_a_la_salud_del_desk_y_guarda_el_motivo(self):
        from adaptadores import seleccionar
        casos = (
            ('running', '14.00', None, True, 'desk-sano'),
            ('paused', '3.00', None, False, 'grupo-en-pausa'),
            ('running', '14.01', None, False, 'carga-alta'),
            ('running', '3.00', OSError(), False, 'sonda-fallida'),
            ('running', '3.00', subprocess.TimeoutExpired('ssh', 6), False, 'plazo-agotado'),
            ('desconocido', '3.00', None, False, 'grupo-ilegible'),
        )
        for estado_grupo, carga, error, sano, motivo in casos:
            with self.subTest(motivo=motivo):
                self.adaptador = seleccionar({'adaptador': 'jale', 'lanzador': str(self.lanzador),
                    'host': 'boat', 'modos': ['contract'], 'boat_esperar_no_sano_s': 900,
                    'desk_host': 'desk-de-prueba', 'desk_grupos': ['pesadas', 'contratos']}, None)
                sonda = Mock(return_value=(f'Group "pesadas" (3 parallel): {estado_grupo}\n'
                                           'Group "contratos" (1 parallel): running\n'
                                           f'{carga} 1.00 1.00 1/2 3\n14\n'), side_effect=error)
                with patch.object(self.adaptador, 'sonda_desk', sonda):
                    self.assertEqual(self.suite(tren=motivo)[1].veredicto, 'verde')
                invocacion = self.invocaciones()[-1]
                registro = Path(invocacion['log']).parent
                espera = 180 if sano else 900
                self.assertEqual(invocacion['boat']['SEN_BOAT_ESPERAR'], str(espera))
                entorno = json.loads((registro / 'entorno.json').read_text())
                self.assertEqual(entorno['SEN_BOAT_ESPERAR'], str(espera))
                salud = json.loads((registro / 'salud-desk.json').read_text())
                self.assertEqual((salud['sano'], salud['motivo'], salud['espera_s']),
                                 (sano, motivo, espera))
                self.assertEqual(salud['carga_1m'], None if error else float(carga))
                sonda.assert_called_once()
                argv, = sonda.call_args.args
                self.assertIn('desk-de-prueba', argv)
                self.assertIn('BatchMode=yes', argv)
                self.assertNotIn('--json', argv[-1])
                self.assertLessEqual(sonda.call_args.kwargs['timeout'], 8)
        self.assertEqual(len(self.invocaciones()), len(casos))

    def test_boat_sondea_grupos_en_ejecucion_sin_tareas(self):
        def pueue(argv, **opciones):
            grupos = ('Group "pesadas" (3 parallel): running\n'
                      'Group "jale" (7 parallel): running\n')
            # `status` omite las dos cabeceras si los grupos están vacíos.
            cabeceras = grupos if 'pueue group' in argv[-1] else ''
            return cabeceras + '2.00 1.00 1.00 1/2 3\n14\n'

        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',),
                                   boat_esperar_no_sano_s=900, sonda_desk=pueue)
        self.assertEqual(self.suite()[1].veredicto, 'verde')
        invocacion, = self.invocaciones()
        self.assertEqual(invocacion['boat']['SEN_BOAT_ESPERAR'], '180')
        decision = Path(invocacion['log']).with_name('salud-desk.json')
        self.assertEqual(json.loads(decision.read_text())['motivo'], 'desk-sano')

    def test_boat_sondea_solo_con_la_regla_activa_y_en_boat(self):
        for host, opciones in (('boat', {}), ('desktop', {'boat_esperar_no_sano_s': 900})):
            with self.subTest(host=host):
                sonda = Mock()
                self.adaptador = self.Jale(self.lanzador, host=host, modos=('contract',),
                                          sonda_desk=sonda, **opciones)
                self.assertEqual(self.suite(tren=host)[1].veredicto, 'verde')
                sonda.assert_not_called()
                registro = Path(self.invocaciones()[-1]['log']).parent
                entorno = json.loads((registro / 'entorno.json').read_text())
                self.assertEqual(entorno.get('SEN_BOAT_ESPERAR'), '180' if host == 'boat' else None)
                self.assertFalse((registro / 'salud-desk.json').exists())

    def test_boat_recupera_el_entorno_de_un_prelanzamiento_sin_sondear(self):
        sonda = Mock(side_effect=OSError())
        opciones = dict(host='boat', modos=('contract',), prelanzar=True, sonda_desk=sonda)
        self.adaptador = self.Jale(self.lanzador, boat_esperar_no_sano_s=900, **opciones)
        tren = 'prelanzado'
        registro = self.adaptador.estado / clave('suite', tren) / 'contract' / '0'
        registro.mkdir(parents=True)
        entorno = registro / 'entorno.json'
        contenido = json.dumps({'SEN_BOAT_ESPERAR': '420', 'SEN_RUN_ID': 'clave-guardada',
                                'SEN_RUN_OWNER': 'pao-tren', 'REMOTE_RUN_CLAVE': None})
        entorno.write_text(contenido)

        self.adaptador.prelanzar(CANDIDATO, tren)
        self.assertEqual(self.suite(tren=tren)[1].veredicto, 'verde')
        sonda.assert_not_called()
        self.assertEqual(entorno.read_text(), contenido)
        self.assertEqual(self.invocaciones()[0]['boat']['SEN_BOAT_ESPERAR'], '420')

    def test_boat_cambio_a_desktop_tras_guardar_solo_el_entorno_recupera_la_clave(self):
        from adaptadores.jale import guardar

        def interrumpir(ruta, valor):
            if ruta.name == 'solicitud.json':
                raise InterruptedError
            guardar(ruta, valor)

        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        registro = self.adaptador.estado / clave('suite', 'lote') / 'contract' / '0'
        with patch('adaptadores.jale.guardar', side_effect=interrumpir):
            with self.assertRaises(InterruptedError):
                self.suite()
        entorno = registro / 'entorno.json'
        self.assertIn('SEN_RUN_ID', json.loads(entorno.read_text()))
        self.assertFalse((registro / 'solicitud.json').exists())

        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        self.assertEqual(self.suite()[1].veredicto, 'verde')
        invocacion, = self.invocaciones()
        self.assertEqual(invocacion['host'], 'desktop')
        self.assertEqual(json.loads(entorno.read_text()), {})
        self.assertRegex(invocacion['clave'], r'^pao-jale-[0-9a-f]{64}$')

    def test_boat_75_pendiente_conserva_la_decision_entre_ticks(self):
        sana = ('Group "pesadas" (3 parallel): running\n'
                'Group "jale" (7 parallel): running\n'
                '2.00 1.00 1.00 1/2 3\n14\n')
        sonda = Mock(side_effect=[sana.replace('2.00', '15.00'), sana])
        opciones = dict(host='boat', modos=('contract',), boat_esperar_no_sano_s=900,
                        sonda_desk=sonda)
        self.adaptador = self.Jale(self.lanzador, **opciones)
        self.plan([{'pendiente': 'intento desconocido'}, {}])
        raiz, incompleto = self.suite()
        self.assertEqual(incompleto, Incompleto(75, raiz))

        self.adaptador = self.Jale(self.lanzador, **opciones)
        self.assertEqual(self.suite(intento=1, reanudar=incompleto.reanudar)[1].veredicto, 'verde')
        sonda.assert_called_once()
        primera, segunda = self.invocaciones()
        self.assertEqual(primera['boat']['SEN_RUN_ID'], segunda['boat']['SEN_RUN_ID'])
        self.assertEqual([i['boat']['SEN_BOAT_ESPERAR'] for i in (primera, segunda)],
                         ['900', '900'])
        decisiones = [json.loads(Path(i['log']).with_name('salud-desk.json').read_text())
                      for i in (primera, segunda)]
        self.assertEqual(decisiones[0], decisiones[1])
        self.assertEqual(decisiones[0]['motivo'], 'carga-alta')

    def test_boat_75_pendiente_sin_sonda_usa_la_espera_vigente(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',),
                                   boat_esperar_s=180)
        self.plan([{'pendiente': 'intento desconocido'}, {}])
        raiz, incompleto = self.suite()
        self.assertEqual(incompleto, Incompleto(75, raiz))

        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',),
                                   boat_esperar_s=42)
        self.assertEqual(self.suite(intento=1, reanudar=incompleto.reanudar)[1].veredicto, 'verde')
        primera, segunda = self.invocaciones()
        self.assertEqual(primera['boat']['SEN_RUN_ID'], segunda['boat']['SEN_RUN_ID'])
        self.assertEqual([i['boat']['SEN_BOAT_ESPERAR'] for i in (primera, segunda)],
                         ['180', '42'])

    def test_boat_dos_modos_comparten_una_sonda_con_plazo_total(self):
        ssh = self.raiz / 'ssh'
        ssh.write_text('#!/bin/sh\nexec sleep 60\n')
        ssh.chmod(0o700)
        sonda = Mock(wraps=subprocess.check_output)
        self.adaptador = self.Jale(self.lanzador, host='boat', boat_esperar_no_sano_s=900,
                                   sonda_desk=sonda)
        with patch.dict(os.environ, {'PATH': str(self.raiz) + os.pathsep + os.environ['PATH']}):
            inicio = time.monotonic()
            self.adaptador.suite(CANDIDATO, 'lote')
            self.assertLessEqual(time.monotonic() - inicio, 8)
            self.assertEqual(self.suite()[1].veredicto, 'verde')
        sonda.assert_called_once()
        self.assertCountEqual([i['modo'] for i in self.invocaciones()], ['contract', 'e2e'])
        for i in self.invocaciones():
            self.assertEqual(i['boat']['SEN_BOAT_ESPERAR'], '900')
            decision = Path(i['log']).with_name('salud-desk.json')
            self.assertEqual(json.loads(decision.read_text())['motivo'], 'plazo-agotado')

    def test_boat_repeticiones_y_adelantos_comparten_la_sonda_del_tick(self):
        self.adaptador = self.Jale(self.lanzador, modos=('contract',))
        origen = self.origen()
        self.plan([{}])
        sonda = Mock(side_effect=OSError)
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',),
                                   repeticiones_paralelas=3, boat_esperar_no_sano_s=900,
                                   sonda_desk=sonda)
        solicitud = Reproduccion('solicitud-B', FALLO, 'B')
        self.adaptador.adelantar_repeticiones(CANDIDATO, origen, [(solicitud, B)], 'lote')
        self.repetir(origen)
        self.repetir(origen, objetivo='B')
        sonda.assert_called_once()
        self.assertEqual([i['boat']['SEN_BOAT_ESPERAR'] for i in self.invocaciones()[1:]],
                         ['900'] * 4)

        self.adaptador.operador = Mock(checkout=None)
        self.adaptador.operador.entorno_lanzador.return_value = None
        self.assertEqual(self.suite(tren='lote-nuevo')[1].veredicto, 'verde')
        self.assertEqual(sonda.call_count, 2)

    def test_boat_reenganche_conserva_la_espera_del_prelanzamiento(self):
        sonda = Mock(side_effect=OSError())
        opciones = dict(host='boat', modos=('contract',), prelanzar=True, sonda_desk=sonda)
        self.adaptador = self.Jale(self.lanzador, boat_esperar_no_sano_s=900, **opciones)
        self.plan([{'transportes': 3, 'codigo_transporte': 127}])
        self.adaptador.prelanzar(CANDIDATO, 'lote')
        _, rechazo = self.suite()
        registro = Path(rechazo.evidencia).parent
        entorno = registro / 'entorno.json'
        contenido = entorno.read_bytes()
        self.adaptador = self.Jale(self.lanzador, boat_esperar_no_sano_s=600, **opciones)
        self.assertEqual(self.suite(reenganche=(1, rechazo.evidencia))[1].veredicto, 'verde')
        sonda.assert_called_once()
        self.assertEqual(entorno.read_bytes(), contenido)
        self.assertEqual([i['boat']['SEN_BOAT_ESPERAR'] for i in self.invocaciones()], ['900'] * 4)

    def test_boat_75_tras_corte_de_red_conserva_el_host_guardado_y_la_cache(self):
        self.plan({'contract': [{'pendiente': 'resultado o transporte no acreditado'}] * 2})
        for host in ('auto', 'desktop'):
            with self.subTest(host=host):
                antes = len(self.invocaciones())
                trabajos_antes = len(self.lanzamientos())
                self.adaptador = self.Jale(self.lanzador, host='boat')
                raiz, resultado = self.suite(tren=host)
                self.assertEqual(resultado, Incompleto(75, raiz))
                self.assertEqual(json.loads((Path(raiz) / 'e2e' / 'completo.json').read_text()), 0)
                primera = next(i for i in self.invocaciones()[antes:] if i['modo'] == 'contract')
                log = Path(primera['log'])
                self.assertFalse(log.exists())
                self.assertTrue(log.with_suffix('.log.boat-pendiente').exists())
                self.assertEqual(self.suite(tren=host), (raiz, resultado))
                self.assertEqual(len(self.invocaciones()), antes + 2)

                self.adaptador = self.Jale(self.lanzador, host={'contract': host, 'e2e': 'boat'})
                _, final = self.suite(tren=host, intento=1, reanudar=raiz)
                self.assertEqual(final, Completo('verde', costo_s=8))
                segunda, = self.invocaciones()[antes + 2:]
                self.assertEqual((segunda['modo'], segunda['host']), ('contract', 'boat'))
                self.assertEqual((segunda['log'], segunda['clave']), (primera['log'], primera['clave']))
                self.assertEqual(len(self.lanzamientos()), trabajos_antes + 2)

    def test_boat_tres_intentos_pendientes_reenganchan_la_misma_corrida(self):
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.plan({'contract': [{'pendiente': 'intento desconocido', 'pendientes': 3}]})
        reanudar = ''
        for intento in range(3):
            raiz, resultado = self.suite(intento=intento, reanudar=reanudar)
            self.assertEqual(resultado, Incompleto(75, raiz))
            self.assertTrue((Path(raiz) / 'contract' / '0' /
                             'corrida.log.boat-pendiente').is_file())
            reanudar = resultado.reanudar
        self.assertEqual(self.suite(intento=3, reanudar=reanudar)[1], Completo('verde', costo_s=8))
        contratos = [i for i in self.invocaciones() if i['modo'] == 'contract']
        self.assertEqual([Path(i['log']).parent.name for i in contratos], ['0'] * 4)
        identidad = contratos[0]['boat']['SEN_RUN_ID']
        for i in contratos:
            entorno = Path(i['log']).with_name('entorno.json')
            self.assertEqual(json.loads(entorno.read_text())['SEN_RUN_ID'], identidad)
            self.assertEqual(i['boat']['SEN_RUN_ID'], identidad)
        self.assertEqual(sum(i['modo'] == 'e2e' for i in self.invocaciones()), 1)
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

    def test_boat_255_reintenta_transporte_con_la_misma_identidad(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'transportes': 1}])
        self.assertEqual(self.suite()[1], Completo('verde', costo_s=4))
        primera, segunda = self.invocaciones()
        self.assertEqual((primera['log'], primera['boat']), (segunda['log'], segunda['boat']))
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_boat_75_del_fallback_sin_recibo_recupera_el_envio_al_desk(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'fallback': True, 'fallback_75': True}])
        raiz, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(75, raiz))
        primera, = self.invocaciones()
        self.assertIn('HOST=desktop fallback=sin-lugar', Path(primera['log']).read_text())
        self.assertEqual(self.suite(intento=1, reanudar=raiz)[1], Completo('verde', costo_s=4))
        self.assertEqual(self.invocaciones()[-1]['boat']['SEN_RUN_ID'],
                         primera['boat']['SEN_RUN_ID'])
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_boat_75_del_fallback_con_log_no_utf8_conserva_identidad(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'fallback': True, 'fallback_75': True, 'log_no_utf8': True}])
        raiz, resultado = self.suite()
        self.assertEqual(resultado, Incompleto(75, raiz))
        primera, = self.invocaciones()
        self.assertIn(b'\xff', Path(primera['log']).read_bytes())
        self.assertEqual(self.suite(intento=1, reanudar=raiz)[1], Completo('verde', costo_s=4))
        segunda = self.invocaciones()[-1]
        self.assertEqual(segunda['boat']['SEN_RUN_ID'], primera['boat']['SEN_RUN_ID'])
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_boat_prioriza_reenganche_incierto_sobre_rechazo_terminal(self):
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.plan({'contract': [{'codigo': 64, 'sin_linea': True}, {}],
                   'e2e': [{'transportes': 3}]})
        _, incierto = self.suite()
        self.assertEqual(incierto.detalle, 'salida-sin-recibo')
        self.assertFalse(incierto.relanzable)
        _, final = self.suite(reenganche=(1, incierto.evidencia))
        self.assertEqual(final, Completo('verde', costo_s=8))
        self.comprobar_corridas_suite('contract', (2, 2, 2))
        self.comprobar_corridas_suite('e2e', (1, 1, 4))

    def test_boat_75_no_reutiliza_identidad_irrecuperable(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        causas = ('intento interrupted', 'resultado desconocido tras el retiro',
                  'cancelación sin resultado acreditado', 'despacho sin VM registrada en la corrida')
        for n, causa in enumerate(causas):
            with self.subTest(causa=causa):
                tren = 'lote-' + str(n)
                antes = len(self.lanzamientos())
                terminal = n < 2
                self.plan([{}] * antes + [{'pendiente': causa, 'pendiente_fijo': terminal,
                                          'fase': 'desconocida' if n == 1 else 'dispatched',
                                          'interrupcion_acreditada': n == 0}, {}])
                raiz, resultado = self.suite(tren=tren)
                self.assertEqual(resultado, Incompleto(75, raiz))
                self.assertEqual(self.suite(tren=tren, intento=1, reanudar=raiz)[1],
                                 Completo('verde', costo_s=4))
                primera, segunda = self.invocaciones()[-2:]
                self.assertEqual(primera['boat']['SEN_RUN_ID'] != segunda['boat']['SEN_RUN_ID'], terminal)
                self.assertEqual(len(self.lanzamientos()), antes + 1 + int(terminal))

    def test_boat_125_interrumpido_reintenta_con_identidad_nueva(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'fallback': True, 'codigo': 125, 'sin_linea': True, 'interrumpida': True}, {}])
        _, rechazo = self.suite()
        self.assertIsInstance(rechazo, RechazoLanzador)
        self.assertEqual(rechazo.detalle, 'corrida-interrumpida')
        self.assertEqual(self.suite(intento=1)[1], Completo('verde', costo_s=4))
        primera, segunda = self.invocaciones()
        self.assertNotEqual(primera['boat']['SEN_RUN_ID'], segunda['boat']['SEN_RUN_ID'])

    def preparar_suite_de_prueba(self, **kwargs):
        inicial = estado()
        tren = Tren('lote', (inicial.entradas[0].entrega.recibo,), EsperandoCI(CANDIDATO))
        obs = observacion(ci_candidato='verde', **kwargs)
        efecto = Efecto(clave('suite', tren.id), 'iniciar-suite', (tren.id,))
        return replace(inicial, trenes=(tren,)), obs, efecto

    def comprobar_reanudacion_suite_75(self, host, plan_e2e, trabajos_e2e, *, reanudaciones=1):
        self.adaptador = self.Jale(self.lanzador, host=host)
        self.plan({'e2e': [plan_e2e, {}]})
        inicial, obs, efecto = self.preparar_suite_de_prueba()
        actual = inicial
        for numero in range(1, reanudaciones + 1):
            llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
            self.assertIsInstance(llegada.observacion.resultado_suite, Incompleto)
            self.comprobar_corridas_suite('e2e', (1, 1, numero))
            actual, efectos = paso(actual, llegada.observacion)
            self.assertEqual(efectos, ())
            obs = replace(obs, ahora=actual.trenes[0].fase.esperar_hasta)
            actual, (efecto,) = paso(actual, obs)
            self.assertEqual(efecto.tipo, 'reanudar-suite')
        llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
        final, _ = paso(actual, llegada.observacion)
        self.comprobar_corridas_suite('contract', (1, 1, 1))
        self.comprobar_corridas_suite('e2e', (trabajos_e2e, trabajos_e2e, reanudaciones + 1))
        self.assertIsInstance(final.trenes[0].fase, Certificado)

    def comprobar_corridas_suite(self, modo, esperado):
        trabajos = sum(l[2] == modo for l in self.lanzamientos())
        invocaciones = [i for i in self.invocaciones() if i['modo'] == modo]
        claves = {i['clave'] for i in invocaciones}
        self.assertEqual((trabajos, len(claves), len(invocaciones)), esperado, modo)

    def test_r7_suite_75_confirmado_por_pueue_abre_clave(self):
        self.comprobar_reanudacion_suite_75('desktop', {
            'codigo': 75, 'sin_linea': True,
            'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n',
        }, 2)

    def test_r7_suite_75_sin_contacto_conserva_clave(self):
        self.comprobar_reanudacion_suite_75('desktop', {
            'consultas_75': 1,
            'salida_consulta': 'Pueue: fallo tras 2 h sin contacto con el desk\n',
        }, 1)

    def test_r7_suite_75_confirmado_en_fallback_de_boat_abre_clave(self):
        self.comprobar_reanudacion_suite_75('boat', {
            'codigo': 75, 'sin_linea': True, 'fallback': True,
            'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n',
        }, 2)

    def comprobar_suite_cancelada(self, host, cancelada, trabajos, transportes=0, **plan):
        self.adaptador = self.Jale(self.lanzador, host=host)
        self.plan({'e2e': [{'codigo': 130, 'sin_linea': True, 'fallback': True,
                            'cancelada': cancelada, 'transportes_consulta': transportes, **plan}, {}]})
        actual, obs, efecto = self.preparar_suite_de_prueba()
        llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
        self.assertEqual(llegada.observacion.resultado_suite.detalle, 'salida-sin-recibo')
        actual, efectos = paso(actual, llegada.observacion)
        efecto = efectos[-1]
        self.assertEqual(efecto.tipo, 'reanudar-suite')
        llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
        if transportes:
            self.assertEqual(llegada.observacion.resultado_suite.detalle, 'salida-sin-recibo')
            self.comprobar_corridas_suite('e2e', (1, 1, 1 + transportes))
            actual, efectos = paso(actual, llegada.observacion)
            efecto = efectos[-1]
            self.assertEqual(efecto.tipo, 'reanudar-suite')
            llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
        self.assertIsInstance(llegada.observacion.resultado_suite, Incompleto)
        self.comprobar_corridas_suite('e2e', (1, 1, 2 + transportes))
        actual, efectos = paso(actual, llegada.observacion)
        self.assertEqual(efectos, ())
        obs = replace(obs, ahora=actual.trenes[0].fase.esperar_hasta)
        actual, (efecto,) = paso(actual, obs)
        llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
        final, _ = paso(actual, llegada.observacion)
        self.comprobar_corridas_suite('contract', (1, 1, 1))
        self.comprobar_corridas_suite('e2e', (trabajos, trabajos, 3 + transportes))
        self.assertIsInstance(final.trenes[0].fase, Certificado if trabajos == 2 else Corriendo)

    def test_suite_cancelada_en_el_desk_abre_clave(self):
        self.comprobar_suite_cancelada('desktop', 'acreditada', 2)

    def test_suite_cancelada_en_fallback_de_boat_abre_clave(self):
        self.comprobar_suite_cancelada('boat', 'acreditada', 2, origen='rack-panel')

    def test_suite_cancelada_con_recibo_impreso_no_acredita_veredicto(self):
        self.comprobar_suite_cancelada('desktop', 'acreditada', 2, recibo_en_consulta=True)

    def comprobar_cancelada_tras_recibo(self, host, cancelada, trabajos, **plan):
        self.comprobar_suite_cancelada(host, cancelada, trabajos, **{
            'sin_linea': False, 'canonico': True, 'cambiar': {'codigo': 0}, **plan})

    def test_suite_cancelada_tras_imprimir_recibo_abre_clave(self):
        self.comprobar_cancelada_tras_recibo('desktop', 'acreditada', 2)

    def test_suite_cancelada_tras_imprimir_recibo_con_bytes_ilegales_abre_clave(self):
        self.comprobar_cancelada_tras_recibo('desktop', 'acreditada', 2, log_no_utf8=True)

    def test_suite_cancelada_tras_imprimir_recibo_en_fallback_abre_clave(self):
        self.comprobar_cancelada_tras_recibo('boat', 'acreditada', 2, origen='rack-panel',
                                             cobertura='PARTIAL: boat omitted=1\n')

    def test_suite_cancelada_tras_imprimir_recibo_sobrevive_transporte_agotado(self):
        self.comprobar_cancelada_tras_recibo('desktop', 'acreditada', 2, transportes=3,
                                             codigo_transporte=255, log_no_utf8=True)

    def test_suite_cancelada_con_recibo_rojo_no_toma_el_codigo_del_transporte(self):
        self.comprobar_cancelada_tras_recibo('desktop', 'acreditada', 2, transportes=3,
                                             codigo_transporte=127, origen='rack-panel',
                                             cambiar={'codigo': 127}, estados=['falla'])

    def test_suite_cancelada_tras_imprimir_recibo_sin_acreditar_conserva_clave(self):
        self.comprobar_cancelada_tras_recibo('desktop', 'sin-recibo', 1, origen='rack-panel')

    def test_suite_cancelada_sin_acreditar_conserva_clave(self):
        self.comprobar_suite_cancelada('desktop', 'sin-recibo', 1)

    def test_r8_suite_75_confirmado_supera_pendiente_anterior(self):
        self.comprobar_reanudacion_suite_75('boat', {
            'pendiente': 'resultado o transporte no acreditado',
            'codigo': 75, 'sin_linea': True, 'fallback': True, 'conservar_pendiente': True,
            'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n',
        }, 2, reanudaciones=2)

    def test_r8_suite_75_pendiente_posterior_conserva_clave(self):
        self.comprobar_reanudacion_suite_75('boat', {
            'pendiente': 'resultado o transporte no acreditado',
            'log_anterior': 'HOST=desktop fallback=sin-lugar run_id=jale-prueba\n'
                            'PUEUE_STATE=Done\nPUEUE_EXIT=75\n',
        }, 1)

    def verificar_boat_terminal_sin_recibo(self, plan):
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.plan({'e2e': [plan, {}]})
        inicial, obs, efecto = self.preparar_suite_de_prueba()
        git = object()
        llegada = esperar_resultado(ejecutar, efecto, inicial, obs, git, self.adaptador)
        self.assertTrue(llegada.completo)
        actual = inicial
        primera = next(i for i in self.invocaciones() if i['modo'] == 'e2e')
        log = Path(primera['log'])
        pausa = Pausa('infraestructura', detalle='salida-sin-recibo',
                      archivos=(str(log.with_name('coordinador.log')),))
        for numero in (1, 2):
            actual, (_, reanudar) = paso(actual, llegada.observacion)
            self.assertIsNone(actual.pausa)
            reanudado, = actual.trenes
            self.assertEqual(reanudado.relanzamientos_automaticos, numero)
            self.assertEqual(intento_suite(reanudado.fase), 0)
            self.assertEqual(reanudado.fase.reenganches, numero)
            llegada = esperar_resultado(ejecutar, reanudar, actual, obs, git, self.adaptador)
            self.assertTrue(llegada.completo)
            ultima = self.invocaciones()[-1]
            self.assertEqual((ultima['log'], ultima['clave']), (primera['log'], primera['clave']))
            self.assertEqual(json.loads(log.with_name(f'codigo-reenganche-{numero}.json').read_text()),
                             plan['codigo'])
        relegado, efectos = paso(actual, llegada.observacion)
        self.comprobar_relegacion(relegado, efectos, 'salida-sin-recibo')
        self.assertEqual(len(self.invocaciones()), 4)
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

        pausado = replace(actual, pausa=pausa)
        decision = Decision('nuevo-intento', inicial.repo, inicial.trenes[0].id, 'absolver', None,
                            'la corrida terminó', obs.ahora, 'pausa-2', pausa)
        absuelto, (_, reintentar) = paso(pausado, replace(obs, decision=decision, pausa_id='pausa-2'))
        self.assertIsNone(absuelto.pausa)
        fase = absuelto.trenes[0].fase
        self.assertEqual(intento_suite(fase), 1)
        self.assertEqual((fase.reenganches, fase.reanudaciones), (0, 0))
        self.assertEqual(reintentar.tipo, 'reanudar-suite')
        llegada = esperar_resultado(ejecutar, reintentar, absuelto, obs, git, self.adaptador)
        final, _ = paso(absuelto, llegada.observacion)
        self.assertIsInstance(final.trenes[0].fase, Certificado)
        nueva, = self.invocaciones()[4:]
        self.assertEqual(nueva['modo'], 'e2e')
        self.assertEqual([log.parent.name, Path(nueva['log']).parent.name], ['0', '1'])
        self.assertNotEqual(primera['clave'], nueva['clave'])
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e', 'e2e'])
        return log

    def test_boat_terminal_sin_recibo_reengancha_y_absolver_abre_otro_intento(self):
        self.verificar_boat_terminal_sin_recibo({'codigo': 1, 'sin_linea': True, 'terminal': True})

    def test_boat_fallback_cortado_por_pueue_reengancha_y_absolver_abre_otro_intento(self):
        log = self.verificar_boat_terminal_sin_recibo({
            'codigo': 124, 'codigo_suite': 143, 'sin_linea': True,
            'terminal': True, 'fallback': True, 'aviso': True})
        self.assertIn('RESULT mode=e2e exit=143\nEXIT=143\nPUEUE_EXIT=124\n',
                      log.read_text())

    def test_boat_fallback_con_tarea_viva_reengancha_sin_duplicar(self):
        from test_hasito import GitFalso, verificar_rechazo
        self.git = GitFalso(self.raiz)
        self.adaptador = self.Jale(self.lanzador, host='boat')

        def configurar(respuesta):
            if respuesta == '127':
                self.plan({'e2e': [{'transportes': 3, 'codigo_transporte': 127, 'fallback': True}]})
            else:
                e2e = [i for i in self.invocaciones() if i['modo'] == 'e2e']
                self.assertEqual(len(e2e), 3)
                self.assertIn('HOST=desktop fallback=sin-lugar run_id=',
                              Path(e2e[0]['log']).read_text())

        verificar_rechazo(self, 'iniciar-suite', configurar, codigo=127)
        e2e = [i for i in self.invocaciones() if i['modo'] == 'e2e']
        self.assertEqual(len(e2e), 4)
        self.assertEqual(len({(i['log'], i['clave']) for i in e2e}), 1)
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

    def test_desktop_reenganche_automatico_conserva_el_trabajo_aceptado(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop')
        self.plan({'contract': [{'transportes': 3, 'codigo_transporte': 127}, {}], 'e2e': [{}]})
        inicial, obs, efecto = self.preparar_suite_de_prueba()
        llegada = esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.adaptador)
        reanudado, (_, efecto) = paso(inicial, llegada.observacion)
        self.assertIsNone(reanudado.pausa)
        self.assertEqual(reanudado.trenes[0].relanzamientos_automaticos, 1)
        llegada = esperar_resultado(ejecutar, efecto, reanudado, obs, object(), self.adaptador)
        final, _ = paso(reanudado, llegada.observacion)
        self.assertIsInstance(final.trenes[0].fase, Certificado)
        contract = [i for i in self.invocaciones() if i['modo'] == 'contract']
        self.assertEqual(len(contract), 4)
        self.assertEqual(len({(i['log'], i['clave']) for i in contract}), 1)
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

    def test_r7_suite_reengancha_el_incierto_y_relanza_el_hermano_interrumpido(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop')
        self.plan({'contract': [{'transportes': 6, 'codigo_transporte': 127}],
                   'e2e': [{'codigo': 125, 'sin_linea': True, 'interrumpida': True}, {}]})
        actual, obs, efecto = self.preparar_suite_de_prueba()
        for numero in (1, 2):
            llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
            self.assertEqual(llegada.observacion.resultado_suite.detalle, 'salida-sin-recibo')
            actual, (_, efecto) = paso(actual, llegada.observacion)
            self.assertEqual(actual.trenes[0].relanzamientos_automaticos, numero)
            self.comprobar_corridas_suite('contract', (1, 1, 3 * numero))
            self.comprobar_corridas_suite('e2e', (numero, numero, numero))
        llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
        final, _ = paso(actual, llegada.observacion)
        self.comprobar_corridas_suite('contract', (1, 1, 7))
        self.comprobar_corridas_suite('e2e', (2, 2, 2))
        self.assertIsInstance(final.trenes[0].fase, Certificado)

    def test_desktop_64_dentro_del_reenganche_no_abre_otra_clave(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        self.plan([{'transportes': 3, 'codigo_transporte': 127, 'codigo': 64, 'sin_linea': True}])
        actual, obs, efecto = self.preparar_suite_de_prueba()
        for numero in (1, 2):
            llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
            actual, (_, efecto) = paso(actual, llegada.observacion)
            self.assertIsNone(actual.pausa)
            self.assertEqual(actual.trenes[0].fase.reenganches, numero)
        llegada = esperar_resultado(ejecutar, efecto, actual, obs, object(), self.adaptador)
        relegado, efectos = paso(actual, llegada.observacion)
        self.comprobar_relegacion(relegado, efectos, 'salida-sin-recibo')
        self.assertEqual(relegado.trenes[0].relanzamientos_automaticos, 2)
        invocaciones = self.invocaciones()
        self.assertEqual(len(invocaciones), 5)
        self.assertEqual(len({(i['log'], i['clave']) for i in invocaciones}), 1)
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_suite_con_dos_64_relega_sin_relanzar(self):
        self.plan({modo: [{'codigo': 64, 'sin_linea': True}] for modo in ('contract', 'e2e')})
        inicial, obs, efecto = self.preparar_suite_de_prueba()
        llegada = esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.adaptador)
        relegado, efectos = paso(inicial, llegada.observacion)
        self.comprobar_relegacion(relegado, efectos, 'lanzador-rechazo')
        self.assertEqual(relegado.trenes[0].relanzamientos_automaticos, 0)
        self.assertCountEqual([fila[2] for fila in self.lanzamientos()], ['contract', 'e2e'])

    def test_suite_sin_recibo_y_64_pausa_sin_relanzar(self):
        self.adaptador = self.Jale(self.lanzador, host='desktop')
        self.plan({'contract': [{'transportes': 3, 'codigo_transporte': 127}],
                   'e2e': [{'codigo': 64, 'sin_linea': True}]})
        inicial, obs, efecto = self.preparar_suite_de_prueba()
        llegada = esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.adaptador)
        resultado = llegada.observacion.resultado_suite
        self.assertFalse(resultado.relanzable)
        pausado, efectos = paso(inicial, replace(llegada.observacion,
            resultado_suite=desde_datos(datos(resultado))))
        self.assertEqual(efectos, ())
        self.assertEqual(pausado.pausa.detalle, 'salida-sin-recibo')
        self.assertEqual(pausado.trenes[0].relanzamientos_automaticos, 0)
        self.assertEqual(len(self.invocaciones()), 4)

    def test_repeticiones_paralelas_sin_recibo_y_64_relegan_sin_relanzar(self):
        self.verificar_repeticiones_paralelas_relegadas(
            {'transportes': 3, 'codigo_transporte': 127}, {'codigo': 64, 'sin_linea': True},
            'lanzador-rechazo')

    def test_repeticiones_paralelas_75_y_64_relegan_por_rechazo(self):
        self.verificar_repeticiones_paralelas_relegadas(
            {'codigo': 75, 'sin_linea': True}, {'codigo': 64, 'sin_linea': True},
            'lanzador-rechazo')

    def preparar_repeticiones_de_prueba(self, planes, paralelo=True):
        self.adaptador = self.Jale(self.lanzador, host='desktop',
                                   repeticiones_paralelas=2 if paralelo else 1)
        self.adaptador.adelantar_repeticiones = None
        self.plan({'contract': [{'estados': ['falla']}, *planes]})
        inicial, obs, efecto = self.preparar_suite_de_prueba(
            costo_suite_sana_s=10000, repeticiones_en_paralelo=paralelo)
        llegada = esperar_resultado(ejecutar, efecto, inicial, obs, object(), self.adaptador)
        diagnostico, (repetir,) = paso(inicial, llegada.observacion)
        self.assertIsInstance(diagnostico.trenes[0].fase, Diagnosticando)
        return diagnostico, obs, repetir

    def llegada_repeticion(self, efecto, diagnostico, obs):
        llegada = esperar_resultado(ejecutar, efecto, diagnostico, obs, object(), self.adaptador)
        self.assertTrue(llegada.completo)
        return llegada.observacion

    def trabajos_y_claves_por_intento(self):
        return tuple((sum(Path(log).parent.parent.name == n
                          for _, log, _, _, *filtros in self.lanzamientos() if filtros),
                      len({i['clave'] for i in self.invocaciones()
                           if Path(i['log']).parent.parent.name == n})) for n in ('1', '2'))

    def comprobar_absolucion_paralela(self, segundo):
        terminal = {'codigo': 1, 'sin_linea': True, 'terminal': True}
        parte = {'por_intento': {'1': terminal, '2': segundo}}
        estado, obs, efecto = self.preparar_repeticiones_de_prueba([parte, parte, {}])
        tren, = estado.trenes
        estado = replace(estado, trenes=(replace(tren, relanzamientos_automaticos=2),))
        llegada = self.llegada_repeticion(efecto, estado, obs)
        with patch('juicios.resolver_pausa_automatica', side_effect=lambda estado: (estado, ())):
            pausado, efectos = paso(estado, llegada)
        self.assertEqual(efectos, ())
        self.assertEqual(pausado.pausa.detalle, 'salida-sin-recibo')
        evidencia, = pausado.pausa.archivos
        self.assertEqual(Path(evidencia).parent.parent.name, '1')
        decision = Decision('absolver-repeticion', estado.repo, tren.id, 'absolver', None,
                            'el registro confirma el fin', obs.ahora, 'pausa-1', pausado.pausa)
        siguiente, (_, efecto) = paso(pausado, replace(obs, decision=decision, pausa_id='pausa-1'))
        siguiente, efecto = desde_datos(datos(siguiente)), desde_datos(datos(efecto))
        llegada = self.llegada_repeticion(efecto, siguiente, obs)
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((2, 2), (1, 1)))
        self.assertIsInstance(llegada.repeticion, Repeticion)
        registros = {Path(i['log']).parent.name for i in self.invocaciones()
                     if Path(i['log']).parent.parent.name == '1'}
        self.assertEqual(registros, {'0', '1'})

    def test_r6_absolver_repeticion_paralela_abre_clave(self):
        self.comprobar_absolucion_paralela({})

    def test_r6_absolver_repeticion_paralela_con_hermano_incierto(self):
        self.comprobar_absolucion_paralela({'transportes': 3, 'codigo_transporte': 127})

    def comprobar_repeticion_boat_irrecuperable(self, causa, terminal=True):
        pendiente = {'pendiente': causa, 'pendiente_fijo': terminal, 'interrupcion_acreditada': terminal}
        estado, obs, efecto = self.preparar_repeticiones_de_prueba([pendiente, pendiente, {}, {}])
        self.adaptador.host = 'boat'
        llegada = self.llegada_repeticion(efecto, estado, obs)
        self.assertIsInstance(llegada.repeticion, Incompleto)
        self.assertEqual(llegada.repeticion.codigo, 75)
        esperando, efectos = paso(estado, llegada)
        self.assertEqual(efectos, ())
        obs = replace(obs, ahora=esperando.trenes[0].fase.esperar_hasta)
        siguiente, (efecto,) = paso(esperando, obs)
        llegada = self.llegada_repeticion(efecto, siguiente, obs)
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((2, 2) if terminal else (1, 1),) * 2)
        self.assertIsInstance(llegada.repeticion, Repeticion)

    def test_r6_boat_75_paralelo_cancelado_abre_clave(self):
        self.comprobar_repeticion_boat_irrecuperable('cancelación sin resultado acreditado')

    def test_frontera_cancelacion_viva_no_abre_clave(self):
        self.comprobar_repeticion_boat_irrecuperable('cancelación sin resultado acreditado', False)

    def test_r6_boat_75_paralelo_interrumpido_abre_clave(self):
        self.comprobar_repeticion_boat_irrecuperable('intento interrupted')

    def comprobar_suite_interrumpida_y_75(self, *, manual):
        self.adaptador = self.Jale(self.lanzador, host='desktop')
        interrumpida = {'codigo': 125, 'sin_linea': True, 'interrumpida': True}
        self.plan({'contract': [interrumpida, {}], 'e2e': [{'consultas_75': 1}, {}]})
        estado, obs, efecto = self.preparar_suite_de_prueba()
        tren, = estado.trenes
        if manual:
            estado = replace(estado, trenes=(replace(tren, relanzamientos_automaticos=2),))
        llegada = esperar_resultado(ejecutar, efecto, estado, obs, object(), self.adaptador)
        self.assertEqual(llegada.observacion.resultado_suite.detalle, 'corrida-interrumpida')
        siguiente, efectos = paso(estado, llegada.observacion)
        if manual:
            with patch('juicios.resolver_pausa_automatica', side_effect=lambda estado: (estado, ())):
                siguiente, efectos = paso(estado, llegada.observacion)
            self.assertEqual(siguiente.pausa.detalle, 'corrida-interrumpida')
            self.assertEqual(efectos, ())
            siguiente = desde_datos(datos(siguiente))
            decision = Decision('reanudar-suite', estado.repo, tren.id, 'reanudar', None,
                                'consultar el trabajo', obs.ahora, 'pausa-1', siguiente.pausa)
            siguiente, efectos = paso(siguiente, replace(obs, decision=decision, pausa_id='pausa-1'))
            self.assertEqual([e.tipo for e in efectos], ['resolver-juicio', 'reanudar-suite'])
        else:
            self.comprobar_relegacion(siguiente, efectos, 'corrida-interrumpida')
            self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])
            return
        efecto = efectos[-1]
        llegada = esperar_resultado(ejecutar, efecto, siguiente, obs, object(), self.adaptador)
        releida = esperar_resultado(ejecutar, efecto, siguiente, obs, object(), self.adaptador)
        self.assertEqual(releida, llegada)
        for modo, cantidad in (('e2e', 1), ('contract', 2)):
            trabajos = sum(i[2] == modo for i in self.lanzamientos())
            claves = {i['clave'] for i in self.invocaciones() if i['modo'] == modo}
            self.assertEqual((trabajos, len(claves)), (cantidad, cantidad), modo)
        self.assertIsInstance(llegada.observacion.resultado_suite, Completo)

    def test_r6_suite_interrumpida_relega_sin_relanzar_el_75(self):
        self.comprobar_suite_interrumpida_y_75(manual=False)

    def test_r6_suite_interrumpida_reanudada_reengancha_el_75(self):
        self.comprobar_suite_interrumpida_y_75(manual=True)

    def comprobar_relanza_interrumpida_y_reengancha_incierta(self, incierta, *, manual=False):
        interrumpida = {'codigo': 125, 'sin_linea': True, 'interrumpida': True}
        parte = {'por_intento': {'1': interrumpida, '2': incierta}}
        diagnostico, obs, repetir = self.preparar_repeticiones_de_prueba([parte, parte, {}])
        if manual:
            tren, = diagnostico.trenes
            diagnostico = replace(diagnostico, trenes=(replace(tren, relanzamientos_automaticos=2),))
        llegada = self.llegada_repeticion(repetir, diagnostico, obs)
        siguiente, efectos = paso(diagnostico, llegada)
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((1, 1), (1, 1)))
        if manual:
            with patch('juicios.resolver_pausa_automatica', side_effect=lambda estado: (estado, ())):
                siguiente, efectos = paso(diagnostico, llegada)
            self.assertEqual(siguiente.pausa.detalle, 'corrida-interrumpida')
            self.assertEqual(efectos, ())
            # Simula el registro de una instalación anterior a la selección por intento.
            raiz = self.adaptador.estado / clave('repetir', *repetir.datos[:2])
            for seleccion in raiz.glob('*/efecto-*.json'):
                seleccion.unlink()
            siguiente = desde_datos(datos(siguiente))
            decision = Decision('reanudar-repeticion', siguiente.repo, siguiente.trenes[0].id,
                'reanudar', None, 'consultar de nuevo', obs.ahora, 'pausa-1', siguiente.pausa)
            siguiente, efectos = paso(siguiente, replace(obs, decision=decision, pausa_id='pausa-1'))
            self.assertEqual([e.tipo for e in efectos], ['resolver-juicio', 'repetir'])
        elif llegada.repeticion.detalle == 'corrida-interrumpida':
            self.comprobar_relegacion(siguiente, efectos, 'corrida-interrumpida')
            return
        else:
            self.assertEqual([e.tipo for e in efectos], ['registrar-relanzamiento-automatico', 'repetir'])
        self.assertIsNone(siguiente.pausa)
        llegada = self.llegada_repeticion(efectos[-1], siguiente, obs)
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((2, 2), (1, 1)))
        self.assertIsInstance(llegada.repeticion, Repeticion)

    def test_repeticiones_paralelas_interrumpida_y_75_relegan_sin_relanzar(self):
        self.comprobar_relanza_interrumpida_y_reengancha_incierta({'consultas_75': 1})

    def test_repeticiones_paralelas_interrumpida_y_75_reanudan_sin_duplicar(self):
        self.comprobar_relanza_interrumpida_y_reengancha_incierta({'consultas_75': 1}, manual=True)

    def test_repeticiones_paralelas_interrumpida_y_sin_recibo_reenganchan_el_incierto(self):
        self.comprobar_relanza_interrumpida_y_reengancha_incierta(
            {'transportes': 3, 'codigo_transporte': 127})

    def test_repeticiones_paralelas_el_reenganche_agregado_renueva_solo_la_interrumpida(self):
        interrumpida = {'codigo': 125, 'sin_linea': True, 'interrumpida': True}
        parte = {'por_intento': {'1': {'transportes': 3, 'codigo_transporte': 127},
                                 '2': interrumpida}}
        diagnostico, obs, repetir = self.preparar_repeticiones_de_prueba([parte, parte, interrumpida, {}])
        llegada = self.llegada_repeticion(repetir, diagnostico, obs)
        siguiente, (registro, repetir) = paso(diagnostico, llegada)
        self.assertEqual(registro.datos[3], 'salida-sin-recibo')
        self.assertEqual(intento_suite(siguiente.trenes[0].fase), 0)
        llegada = self.llegada_repeticion(repetir, siguiente, obs)
        self.assertEqual(llegada.repeticion.detalle, 'corrida-interrumpida')
        releida = self.llegada_repeticion(repetir, siguiente, obs)
        self.assertEqual(releida.repeticion, llegada.repeticion)
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((1, 1), (2, 2)))
        siguiente, efectos = paso(siguiente, releida)
        self.comprobar_relegacion(siguiente, efectos, 'corrida-interrumpida')
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((1, 1), (2, 2)))

    def test_repeticiones_paralelas_dos_75_sin_recibo_reanudan_ambas_claves(self):
        diagnostico, obs, repetir = self.preparar_repeticiones_de_prueba([{'consultas_75': 1}] * 2)
        llegada = self.llegada_repeticion(repetir, diagnostico, obs)
        self.assertIsInstance(llegada.repeticion, Incompleto)
        self.assertEqual(llegada.repeticion.codigo, 75)
        esperando, efectos = paso(diagnostico, llegada)
        self.assertEqual(efectos, ())
        obs = replace(obs, ahora=esperando.trenes[0].fase.esperar_hasta)
        siguiente, (repetir,) = paso(esperando, obs)
        llegada = self.llegada_repeticion(repetir, siguiente, obs)
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((1, 1), (1, 1)))
        self.assertIsInstance(llegada.repeticion, Repeticion)

    def test_repeticiones_paralelas_dos_interrumpidas_relegan_una_vez(self):
        interrumpida = {'codigo': 125, 'sin_linea': True, 'interrumpida': True}
        diagnostico, obs, repetir = self.preparar_repeticiones_de_prueba([interrumpida] * 2)
        llegada = self.llegada_repeticion(repetir, diagnostico, obs)
        relegado, efectos = paso(diagnostico, llegada)
        self.comprobar_relegacion(relegado, efectos, 'corrida-interrumpida')
        self.assertEqual(relegado.trenes[0].relanzamientos_automaticos, 0)
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((1, 1),) * 2)

    def test_repeticion_en_serie_75_conserva_la_reanudacion(self):
        diagnostico, obs, repetir = self.preparar_repeticiones_de_prueba(
            [{'codigo': 75, 'sin_linea': True, 'salida_pueue': 'PUEUE_STATE=Done\nPUEUE_EXIT=75\n'},
             {}, {}], paralelo=False)
        llegada = self.llegada_repeticion(repetir, diagnostico, obs)
        self.assertIsInstance(llegada.repeticion, Incompleto)
        self.assertEqual(llegada.repeticion.codigo, 75)
        esperando, efectos = paso(diagnostico, llegada)
        self.assertEqual(efectos, ())
        obs = replace(obs, ahora=esperando.trenes[0].fase.esperar_hasta)
        siguiente, (repetir,) = paso(esperando, obs)
        self.assertIsInstance(self.llegada_repeticion(repetir, siguiente, obs).repeticion, Repeticion)
        self.assertEqual(self.trabajos_y_claves_por_intento(), ((2, 2), (1, 1)))

    def comprobar_relegacion(self, estado, efectos, detalle):
        self.assertIsNone(estado.pausa)
        self.assertEqual(estado.trenes[0].fase, Terminal('RELEGADO'))
        self.assertEqual([e.tipo for e in efectos], ['avisar-relegacion', 'lote-relegado'])
        self.assertEqual(json.loads(efectos[-1].datos[1])['motivo'], detalle)

    def verificar_repeticiones_paralelas_relegadas(self, primera, segunda, detalle):
        parte = {'por_intento': {'1': primera, '2': segunda}}
        diagnostico, obs, repetir = self.preparar_repeticiones_de_prueba([parte, parte])
        relegado, efectos = paso(diagnostico, self.llegada_repeticion(repetir, diagnostico, obs))
        self.comprobar_relegacion(relegado, efectos, detalle)
        self.assertEqual(relegado.trenes[0].relanzamientos_automaticos, 0)

    def test_boat_salida_2_sin_publicacion_reengancha_la_misma_identidad(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('e2e',))
        self.plan([{'transportes': 1, 'codigo_transporte': 2}])
        _, rechazo = self.suite()
        primera, = self.invocaciones()
        log = Path(primera['log'])
        self.assertFalse(log.exists())
        self.assertEqual(json.loads(log.with_name('codigo.json').read_text()), 2)
        self.assertEqual(rechazo, RechazoLanzador(str(log.with_name('coordinador.log')),
                                                'salida-sin-recibo'))

        _, resultado = self.suite(reenganche=(1, rechazo.evidencia))
        self.assertEqual(resultado, Completo('verde', costo_s=4))
        segunda = self.invocaciones()[-1]
        self.assertEqual((segunda['log'], segunda['boat']['SEN_RUN_ID']),
                         (primera['log'], primera['boat']['SEN_RUN_ID']))
        self.assertEqual(len(self.lanzamientos()), 1)

    def test_desktop_sin_recibo_absolver_abre_otro_registro_y_clave(self):
        from test_hasito import GitFalso, verificar_rechazo
        self.git = GitFalso(self.raiz)
        self.adaptador = self.Jale(self.lanzador, host='desktop')

        def configurar(_):
            self.plan({'e2e': [{'codigo': 1, 'sin_linea': True, 'terminal': True}, {}]})

        verificar_rechazo(self, 'iniciar-suite', configurar, codigo=1, decision='absolver',
                          relanzamientos_previos=2)
        primera, segunda = [i for i in self.invocaciones() if i['modo'] == 'e2e']
        self.assertEqual([Path(i['log']).parent.name for i in (primera, segunda)], ['0', '1'])
        self.assertNotEqual(primera['clave'], segunda['clave'])
        self.assertRegex(Path(primera['log']).read_text(),
                         r'^ref=[a-f0-9]{40} sha=[a-f0-9]{40} script=demo\nPUEUE_ID=\d+\nPUEUE_REF=job-abcdefgh\nRESULT mode=e2e exit=1\nEXIT=1\n$')
        self.assertCountEqual([i['modo'] for i in self.invocaciones()], ['contract', 'e2e', 'e2e'])

    def test_boat_rechaza_un_recibo_con_bytes_no_utf8(self):
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.plan({'contract': [{'recibo_no_utf8': True}]})
        _, resultado = self.suite()
        contract = next(i for i in self.invocaciones() if i['modo'] == 'contract')
        self.assertEqual(resultado, RechazoLanzador(contract['log'], 'recibo-malformado'))
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

    def test_boat_fallback_sin_recibo_admite_bytes_no_utf8_segun_host_guardado(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        self.plan([{'codigo': 1, 'sin_linea': True, 'fallback': True, 'log_no_utf8': True}])
        raiz, resultado = self.suite()
        primera, = self.invocaciones()
        log = Path(primera['log'])
        self.assertIn(b'\xff', log.read_bytes())
        self.assertEqual(resultado, RechazoLanzador(str(log.with_name('coordinador.log')),
                                                  'salida-sin-recibo'))

        self.adaptador = self.Jale(self.lanzador, host='desktop', modos=('contract',))
        self.assertEqual(self.suite(), (raiz, resultado))
        self.assertEqual(self.invocaciones(), [primera])

    def test_boat_cobertura_parcial_relega_sin_relanzar(self):
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.plan({'contract': [
            {'cobertura': 'PARTIAL: boat types-omitted=2\nPARTIAL: boat omitted=1\n'}, {}]})
        inicial = estado()
        tren = Tren('lote', (inicial.entradas[0].entrega.recibo,), EsperandoCI(CANDIDATO))
        inicial = replace(inicial, trenes=(tren,))
        obs = observacion(ci_candidato='verde')
        git = object()
        efecto = Efecto(clave('suite', tren.id), 'iniciar-suite', (tren.id,))
        llegada = esperar_resultado(ejecutar, efecto, inicial, obs, git, self.adaptador)
        self.assertTrue(llegada.completo)
        relegado, efectos = paso(inicial, llegada.observacion)
        primera = next(i for i in self.invocaciones() if i['modo'] == 'contract')
        self.comprobar_relegacion(relegado, efectos, 'cobertura-parcial-boat')
        self.assertEqual(json.loads(efectos[-1].datos[1])['archivos'], [primera['log']])
        self.assertIn('PARTIAL: boat omitted=1', Path(primera['log']).read_text())
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

    def test_boat_cobertura_parcial_prevalece_sobre_recibo_invalido_del_otro_modo(self):
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.plan({'contract': [{'malformado': True}],
                   'e2e': [{'cobertura': 'PARTIAL: boat omitted=1\n'}]})
        _, resultado = self.suite()
        e2e = next(i for i in self.invocaciones() if i['modo'] == 'e2e')
        self.assertEqual(resultado, RechazoLanzador(e2e['log'], 'cobertura-parcial-boat'))

    def test_boat_sin_recibo_pausa_aunque_el_otro_modo_tenga_recibo_invalido(self):
        from test_hasito import GitFalso, verificar_rechazo
        self.git = GitFalso(self.raiz)
        self.adaptador = self.Jale(self.lanzador, host='boat')

        def configurar(_):
            self.plan({'contract': [{'malformado': True}],
                       'e2e': [{'codigo': 1, 'sin_linea': True}]})

        verificar_rechazo(self, 'iniciar-suite', configurar, codigo=1, detalle='salida-sin-recibo',
                          decision='abortar', relanzamientos_previos=2)

    def test_boat_coordinador_interrumpido_prevalece_y_recupera_el_mismo_intento(self):
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.plan({'contract': [{'cobertura': 'PARTIAL: boat omitted=1\n'}]})
        raiz = self.adaptador.estado / clave('suite', 'lote')
        registro = raiz / 'e2e' / '0'

        recoger = self.adaptador.recoger

        def recoger_sin_codigo_de_e2e(ruta, proceso, *args):
            if ruta == registro:
                proceso.wait(timeout=10)
                (registro / 'codigo.json').unlink()
            return recoger(ruta, proceso, *args)

        with patch.object(self.adaptador, 'recoger', side_effect=recoger_sin_codigo_de_e2e):
            with self.assertRaises(ResultadoInvalido) as contexto:
                self.suite()
        self.assertEqual(contexto.exception.resultado.codigo, 'corrida-interrumpida')
        primera = next(i for i in self.invocaciones() if i['modo'] == 'e2e')
        self.assertEqual(json.loads((registro / 'iniciado.json').read_text()),
                         {'clave': primera['boat']['SEN_RUN_ID']})

        _, resultado = self.suite(permitir_lanzar=False)
        self.assertEqual(resultado, RechazoLanzador(str(raiz / 'contract' / '0' / 'corrida.log'),
                                                    'cobertura-parcial-boat'))
        segunda = self.invocaciones()[-1]
        self.assertEqual((segunda['log'], segunda['boat']['SEN_RUN_ID']),
                         (primera['log'], primera['boat']['SEN_RUN_ID']))
        self.assertCountEqual([a[2] for a in self.lanzamientos()], ['contract', 'e2e'])

    def test_boat_tick_muerto_recupera_los_dos_coordinadores_vivos(self):
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.plan([{'barrera': True, 'esperar': True}])
        arbol = str(Path(__file__).resolve().parents[1])
        script = f'''
import sys
sys.path.insert(0, {arbol!r})
from adaptadores.jale import Jale
from dominio import Candidato
Jale({str(self.lanzador)!r}, host='boat').suite(Candidato({B!r}, (), {C!r}, 'd' * 40), 'lote')
'''
        proceso = subprocess.Popen([sys.executable, '-I', '-c', script])
        try:
            juntos = [self.raiz / ('cruzado-' + modo) for modo in ('contract', 'e2e')]
            limite = time.monotonic() + 10
            while not all(r.exists() for r in juntos) and time.monotonic() < limite:
                time.sleep(.02)
            self.assertTrue(all(r.exists() for r in juntos))
            procesos = self.invocaciones()
            self.assertEqual(len(procesos), 2)
            self.assertTrue(all(not Path(i['log']).with_name('codigo.json').exists()
                                for i in procesos))
        finally:
            if proceso.poll() is None:
                proceso.kill()
            proceso.wait(timeout=5)
            (self.raiz / 'seguir').touch()
        self.assertEqual(self.suite(permitir_lanzar=False)[1], Completo('verde', costo_s=8))
        self.assertEqual(self.invocaciones(), procesos)
        self.assertEqual(len(self.lanzamientos()), 2)

    def test_boat_mapa_por_modo_y_repeticion_filtrada_en_el_host_de_su_modo(self):
        from adaptadores import seleccionar
        config = {'adaptador': 'jale', 'lanzador': str(self.lanzador),
                  'host': {'contract': 'boat', 'e2e': 'desktop'}}
        self.adaptador = seleccionar(config, None)
        origen = self.origen()
        self.assertCountEqual([(a[0], a[2]) for a in self.lanzamientos()],
                             [('boat', 'contract'), ('desktop', 'e2e')])
        self.plan([{}])
        with patch.dict(os.environ, {'REMOTE_RUN_CLAVE': 'clave-heredada',
                                     'SEN_E2E_FRAGMENTO': '1/2', 'TURBO_FORCE': 'false'}):
            self.assertIsInstance(self.repetir(origen), Repeticion)
        self.assertEqual([(a[0], a[4:]) for a in self.lanzamientos()[2:]],
                         [('boat', [UNIDAD]), ('boat', [UNIDAD])])
        repeticiones = self.invocaciones()[2:]
        for i in repeticiones:
            variables = dict(i['boat'])
            self.assertRegex(variables.pop('SEN_RUN_ID'), r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$')
            self.assertEqual(variables, {'REMOTE_RUN_CLAVE': None, 'SEN_E2E_FRAGMENTO': None,
                'SEN_RUN_OWNER': 'pao-tren', 'SEN_BOAT_PRIORIDAD': 'tren',
                'SEN_BOAT_ESPERAR': '180', 'TURBO_FORCE': 'true'})
        self.assertNotEqual(*[i['boat']['SEN_RUN_ID'] for i in repeticiones])

    def test_repeticion_filtrada_fuera_de_boat_conserva_su_host(self):
        self.adaptador = self.Jale(self.lanzador, host={'contract': 'desktop', 'e2e': 'boat'})
        origen = self.origen()
        self.plan([{}])
        self.assertIsInstance(self.repetir(origen), Repeticion)
        self.assertEqual([(a[0], a[4:]) for a in self.lanzamientos()[2:]],
                         [('desktop', [UNIDAD]), ('desktop', [UNIDAD])])

    def test_boat_repeticion_pendiente_reengancha_la_misma_corrida(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        origen = self.origen()
        self.plan([{}, {'pendiente': 'intento desconocido'}, {}])
        resultado = self.repetir(origen)
        self.assertIsInstance(resultado, Incompleto)
        self.assertEqual(resultado.codigo, 75)
        self.assertIsInstance(self.repetir(origen, intento=1, reanudar=resultado.reanudar),
                              Repeticion)
        primera, segunda, tercera = self.invocaciones()[1:]
        self.assertEqual([Path(i['log']).parent.name for i in (primera, segunda, tercera)],
                         ['0', '0', '1'])
        self.assertEqual(Path(primera['log']).parent.parent, Path(segunda['log']).parent.parent)
        self.assertEqual(segunda['boat']['SEN_RUN_ID'], primera['boat']['SEN_RUN_ID'])
        self.assertNotEqual(tercera['boat']['SEN_RUN_ID'], primera['boat']['SEN_RUN_ID'])
        self.assertEqual([a[4:] for a in self.lanzamientos()[1:]], [[UNIDAD], [UNIDAD]])

    def test_boat_repeticion_sin_lugar_lee_el_recibo_del_desk(self):
        self.adaptador = self.Jale(self.lanzador, host='boat', modos=('contract',))
        origen = self.origen()
        self.plan([{'fallback': True}])
        self.assertIsInstance(self.repetir(origen), Repeticion)
        repeticiones = self.invocaciones()[1:]
        self.assertEqual([i['host'] for i in repeticiones], ['boat', 'boat'])
        for i in repeticiones:
            self.assertIn('HOST=desktop fallback=sin-lugar', Path(i['log']).read_text())

    def test_repeticion_lanzada_en_auto_se_recupera_con_el_modo_ya_en_boat(self):
        origen = self.origen()
        self.plan([{}])
        self.assertIsInstance(self.repetir(origen), Repeticion)
        lanzadas = self.lanzamientos()
        self.assertEqual([a[0] for a in lanzadas[2:]], ['auto', 'auto'])
        self.adaptador = self.Jale(self.lanzador, host='boat')
        self.assertIsInstance(self.repetir(origen, permitir_lanzar=False), Repeticion)
        self.assertEqual(self.lanzamientos(), lanzadas)

    def test_boat_config_valida_host_y_espera(self):
        from adaptadores import seleccionar
        config = {'adaptador': 'jale', 'lanzador': str(self.lanzador)}
        for host in ('boat', {'contract': 'auto', 'e2e': 'boat'}):
            self.assertEqual(seleccionar(dict(config, host=host), None).host, host)
            self.assertEqual(self.Jale(self.lanzador, host=host).host, host)
        for host in ('pruebas', ['boat'], {'contract': 'boat'}, {'e2e': 'boat'},
                     {'contract': 'boat', 'e2e': 'pruebas'}, {'contract': 'boat', 'e2e': 1},
                     {'contract': 'boat', 'e2e': 'boat', 'unit': 'auto'},
                     {'contract': 'boat', 'e2e': []}, [], None, {}):
            with self.subTest(host=host):
                with self.assertRaisesRegex(ValueError, '^host-invalido$'):
                    seleccionar(dict(config, host=host), None)
                with self.assertRaisesRegex(ValueError, '^host-invalido$'):
                    self.Jale(self.lanzador, host=host)
        for host in ({'e2e': 'boat'}, {'contract': 'auto', 'e2e': 'boat'}):
            self.assertEqual(seleccionar(dict(config, host=host, modos=['e2e']), None).host, host)
            self.assertEqual(self.Jale(self.lanzador, host=host, modos=('e2e',)).host, host)
        for espera in (-1, 7201, True, '42'):
            with self.subTest(espera=espera), self.assertRaisesRegex(ValueError, '^boat-esperar-invalido$'):
                seleccionar(dict(config, host='boat', boat_esperar_s=espera), None)

    def test_seleccion_configurable_y_hasito_legacy(self):
        from adaptadores import seleccionar
        git = object()
        legacy = seleccionar({'lanzador_hasito': str(self.lanzador)}, git)
        self.assertIsInstance(legacy, Hasito)
        self.assertIs(legacy.git, git)
        self.assertEqual(legacy.lanzador, str(self.lanzador.resolve()))
        jale = seleccionar({'adaptador': 'jale', 'lanzador': str(self.lanzador),
                            'host': 'auto', 'modos': ['e2e']}, git)
        self.assertIsInstance(jale, self.Jale)
        self.assertEqual(jale.modos, ('e2e',))
        self.assertEqual(esperar_resultado(jale.suite, CANDIDATO, 'config')[1].costo_s, 4)
        self.assertIsNone(seleccionar({}, git))
        for config in ({'adaptador': 'otro'}, {'adaptador': 'jale'},
                       {'adaptador': 'jale', 'lanzador': 'relativo'},
                       {'adaptador': 'jale', 'lanzador': str(self.lanzador), 'host': 'invalido'},
                       {'adaptador': 'jale', 'lanzador': str(self.lanzador), 'modos': []}):
            with self.assertRaises(ValueError):
                seleccionar(config, git)

    def test_cli_carga_jale_desde_config_privada(self):
        args = cli.parser().parse_args(['tick', '--repo', REPO])
        config = {'remoto': 'origen', 'adaptador': 'jale', 'lanzador': str(self.lanzador)}
        with patch.object(cli, 'activacion', return_value='activo'), \
             patch.object(cli, 'configuracion', return_value=config), \
             patch.object(cli, 'GitHubGit'), patch('git_ops.GitTren'), \
             patch('operativo.tick', return_value={}) as tick:
            self.assertEqual(cli.ejecutar(args), (0, {}))
        self.assertIsInstance(tick.call_args.args[5], self.Jale)

    def test_efectos_consumen_jale_y_tipan_infraestructura(self):
        inicial = estado()
        tren = Tren('lote', (inicial.entradas[0].entrega.recibo,), EsperandoCI(CANDIDATO))
        inicial = replace(inicial, trenes=(tren,))
        efecto = Efecto(clave('suite', 'lote'), 'iniciar-suite', ('lote',))
        obs = observacion(ci_candidato='verde')
        self.plan([{'cambiar': {'sha': B}}])
        with self.assertRaises(EfectoFallido) as contexto:
            esperar_resultado(ejecutar, efecto, inicial, obs, object(), adaptador=self.adaptador)
        self.assertEqual(contexto.exception.resultado.codigo, 'sha-no-corresponde')
