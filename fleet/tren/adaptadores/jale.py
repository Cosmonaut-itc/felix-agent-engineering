"""Recibos jale-recibo@1; sin juicio contra base ni normalización de firmas."""
import base64
import binascii
from dataclasses import replace
import fcntl
import hashlib
from itertools import chain, combinations, islice
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import time

from adaptadores.ejecucion_jale import (ACUSE_CANCELACION, CANCELAR, DEDUPLICA, ESPERA_79,
                                       ESPERA_SOLTADA, PLAZO_79_MAX_S, SALIDA_ESPERA,
                                       cancelacion_acreditada, clave_iniciada,
                                       clave_registro, escribir, guardar,
                                       identidad_boat as identidad_publicada, pie, publicacion,
                                       recuperacion, tramo_final)
from adaptadores.hasito import ResultadoInvalido, exigir, leer_json
from adaptadores.salud_desk import GRUPOS_DESK, sondear
from atribucion import id_reproduccion, identidad
from dominio import (RECHAZOS_RELANZABLES, RECHAZOS_RELEGABLES, Completo, Diagnosticando, Fallo, Incompleto,
                     Intento, RechazoLanzador, Repeticion, UnidadRepetida, clave)
from git_ops import Publicado, sha
from ledger import directorio_estado
from operador import lanzamiento_activo


# Leído al cargar: el tick lanza su versión aunque el checkout cambie mientras corre.
COORDINADOR = Path(__file__).with_name('ejecucion_jale.py').read_bytes()
MODOS = ('contract', 'e2e')
HOSTS = ('auto', 'mini', 'desktop', 'boat')
ESPERA_BOAT_S = 180
PLAZO_PRELANZAMIENTO_S = 5
PLAZO_CANCELACION_S = 30
PLAZO_79_S = 1800
SIN_IMPEDIMENTO = object()
EN_CURSO = object()
FIN_PUEUE_75 = object()
# 79 en codigo.json: la espera venció o no se pudo reenganchar, y la corrida puede seguir viva.
ESPERA_VENCIDA = object()
CAMPO_DUPLICADO = object()


def especulativa(registro):
    return ((registro / 'prelanzada.json').exists() and
            not (registro / 'confirmada.json').exists())


def con_candado(registro):
    try:
        with (registro / 'candado').open('rb') as candado:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def corrida_en_curso(registro):
    return (lanzamiento_activo(registro / 'candado') and
            not (registro / CANCELAR).exists() and
            not (registro / 'codigo.json').exists())


def aviso_prelanzado(registro, tren_id, modo):
    try:
        iniciado = leer_json(registro / 'iniciado.json')
    except ResultadoInvalido:
        iniciado = None
    return {'tren': tren_id, 'modo': modo, 'clave': clave_iniciada(iniciado),
            'terminada': (registro / 'codigo.json').exists()}


def leer_log_corrida(log, *, errores):
    try:
        with Path(log).open(encoding='utf-8', errors=errores) as archivo:
            mtime = os.fstat(archivo.fileno()).st_mtime_ns
            contenido = archivo.read()
            lineas = contenido.splitlines()
            if contenido and not contenido.endswith('\n') and lineas[-1].startswith('PUEUE_'):
                lineas.append('pie-incompleto')
            return lineas, mtime
    except FileNotFoundError:
        return [], None


def leer_evidencia_75(log):
    lineas, mtime = leer_log_corrida(log, errores='replace')
    sidecar = log.with_name(log.name + '.boat-pendiente')
    try:
        mtime_pendiente = sidecar.stat().st_mtime_ns
    except FileNotFoundError:
        return lineas, None
    # El fallback publica el log sin retirar el pendiente anterior. Un pendiente
    # posterior (o de orden incierto) todavía puede corresponder a otra consulta.
    if (mtime is not None and mtime > mtime_pendiente and es_fallback_desk(lineas) and
            fin_75_pueue(lineas)):
        return lineas, None
    pendiente = leer_json(sidecar)
    exigir(isinstance(pendiente, dict) and pendiente.get('status') == 'pending' and
           isinstance(pendiente.get('cause'), str), 'pendiente-boat-invalido')
    return lineas, pendiente


def salida_boat_pendiente(estado, log):
    return estado == 75 and leer_evidencia_75(log)[1] is not None


def es_fallback_desk(lineas):
    return any(linea.startswith('HOST=desktop fallback=') for linea in lineas)


def cancelacion_anunciada(lineas):
    return ('PUEUE_EXIT=130', 'PUEUE_CANCELLED=1') in zip(lineas, lineas[1:])


def fin_cancelado_pueue(lineas):
    lineas = tramo_final(lineas) or []
    tarea = publicacion(lineas)
    return bool(tarea and cancelacion_acreditada(lineas) and
                lineas[-11] == 'Pueue: tarea ' + tarea[0] + ' cancelada')


def fin_75_pueue(lineas):
    if fin_cancelado_pueue(lineas):
        return True
    lineas = tramo_final(lineas) or []
    tarea = publicacion(lineas)
    if not tarea or pie(lineas) != 75:
        return False
    anuncio = 'Pueue: tarea ' + tarea[0] + ' estado=Done'
    finales = ('Pueue: tarea ' + tarea[0] + ' fallida',
               'Pueue: tarea ' + tarea[0] + ' pendiente de infraestructura')
    i = len(lineas) - 9
    if i < 3:
        return False
    if lineas[i] == 'PUEUE_RECEIPT=1':
        i -= 1
    if lineas[i].startswith('PUEUE_EXECUTION='):
        i -= 1
    inicio = lineas.index('PUEUE_REF=' + tarea[1]) + 1
    return (lineas[i] in finales and anuncio in lineas[inicio:i]
            and not any(l.startswith(('PUEUE_EXIT=', 'PUEUE_STATE=', 'PUEUE_INTERRUPTED=', 'PUEUE_CORTE=',
                                      'PUEUE_CANCEL', 'PUEUE_RECEIPT=', 'PUEUE_LIMITE_S=', 'PUEUE_GRUPO='))
                        for l in lineas[:i]))


def interrumpida(lineas):
    tarea = publicacion(lineas)
    if not tarea or lineas[-1] != 'PUEUE_INTERRUPTED=1':
        return False
    prefijo = 'Pueue: tarea ' + tarea[0]
    return (prefijo + ' estado=Interrupted' in lineas[:-2] and lineas[-2] in (
        prefijo + ': interrupción no recuperada tras 10 min; relanzar es una corrida nueva',
        prefijo + ': el host reinició Pueue; la corrida no volverá sola; relánzala ya como corrida nueva'))


def identidad_boat(registro):
    archivo = registro / 'entorno.json'
    if not archivo.exists():
        return None
    entorno = leer_json(archivo)
    identidad = entorno.get('SEN_RUN_ID') if isinstance(entorno, dict) else None
    if identidad is None:
        return None
    exigir(isinstance(identidad, str) and re.fullmatch(
        r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', identidad), 'pendiente-boat-invalido')
    return identidad


def identidad_boat_pendiente(registro):
    codigo = registro / 'codigo.json'
    if not codigo.exists() or leer_json(codigo) != 75:
        return None
    identidad = identidad_boat(registro)
    if identidad is None:
        return None
    lineas, pendiente = leer_evidencia_75(registro / 'corrida.log')
    if pendiente is not None:
        return identidad if recuperacion(registro) != 'terminal' else None
    # Un 75 incierto del desk en el fallback puede no dejar pendiente ni recibo.
    if (es_fallback_desk(lineas) and
            not any(linea.startswith(('RECIBO ', 'RESULT ')) for linea in lineas) and
            not fin_75_pueue(lineas)):
        return identidad
    return None


def objeto(pares):
    resultado = {}
    for k, v in pares:
        resultado[k] = CAMPO_DUPLICADO if k in resultado else v
    return resultado


def sin_campos_duplicados(valor):
    pendientes = [valor]
    while pendientes:
        actual = pendientes.pop()
        if actual is CAMPO_DUPLICADO:
            return False
        if isinstance(actual, dict):
            pendientes.extend(actual.values())
        elif isinstance(actual, list):
            pendientes.extend(actual)
    return True


def resultados_por_caso(casos):
    if not isinstance(casos, list):
        return None
    resultados = {}
    for caso in casos:
        if not isinstance(caso, dict):
            return None
        identidad_caso = caso.get('caso')
        resultado = caso.get('resultado')
        if (not isinstance(identidad_caso, str) or not identidad_caso or
                identidad_caso in resultados or
                resultado not in ('pasa', 'falla', 'omitida', 'recuperada')):
            return None
        resultados[identidad_caso] = resultado
    return resultados


def producto_75(lineas, commit, modo, filtros):
    resultados = [l for l in lineas if l.startswith('RESULT ')]
    salidas = [l for l in lineas if l.startswith('EXIT=')]
    if not resultados and not salidas:
        return False
    exigir(len(resultados) == 1 and salidas == ['EXIT=75'] and
           lineas.index(resultados[0]) + 1 == lineas.index('EXIT=75') and
           all(l == 'PUEUE_EXIT=75' for l in lineas if l.startswith('PUEUE_EXIT=')),
           'salida-no-corresponde')
    campos = objeto(c.partition('=')[::2] for c in resultados[0].split()[1:])
    esperado = dict(mode=modo, ref=commit, requested=commit, executed=commit, filters=','.join(filtros),
                    scope='partial' if filtros else 'full', exit='75')
    parciales = [l for l in lineas if l.startswith('PARTIAL:')]
    delegada = (parciales == ['PARTIAL: boat types-skipped=tren'] and
                any(l.startswith('HOST=boat fallback=none ') for l in lineas))
    seleccion = (filtros and
                 parciales == [f'PARTIAL: {len(filtros)} file(s) selected; not valid as a final PR gate.'] and
                 not any(l.startswith('HOST=boat ') for l in lineas) and
                 any(l.startswith('RECIBO ') for l in
                     lineas[lineas.index(parciales[0])+1:lineas.index(resultados[0])]))
    exigir(all(campos.get(k) == v for k, v in esperado.items())
           and (not parciales or delegada or seleccion)
           and campos.get('coverage', 'full') == ('partial' if delegada else 'full')
           and sin_campos_duplicados(campos),
           'salida-no-corresponde')
    return True


def leer_recibo(log, codigo, commit, modo, filtros, *, host, lineas=None):
    exigir(type(codigo) is int, 'salida-no-utilizable')
    if codigo == 64:
        return RechazoLanzador(str(Path(log).with_name('coordinador.log')))
    releer = lineas is None and host != 'boat' and codigo == SALIDA_ESPERA
    if lineas is None:
        # Boat, un 75 del desk o un 79 que soltó la espera pueden traer salida de pruebas
        # con bytes no UTF-8.
        errores = 'replace' if host == 'boat' or codigo in (75, SALIDA_ESPERA) else 'strict'
        try:
            lineas, _ = leer_log_corrida(log, errores=errores)
        except UnicodeError:
            lineas, _ = leer_log_corrida(log, errores='replace')
            if not cancelacion_anunciada(lineas):
                return RechazoLanzador(str(log), 'recibo-malformado')
    if codigo == SALIDA_ESPERA:
        # Jale suelta la espera con 79 y la tarea viva.
        if ESPERA_SOLTADA in lineas or not any(l.startswith('RECIBO') for l in lineas):
            return ESPERA_VENCIDA
        # Un 79 con recibo y sin soltar la espera es la salida de la suite: se lee como cualquiera.
        if releer:
            try:
                lineas, _ = leer_log_corrida(log, errores='strict')
            except UnicodeError:
                return RechazoLanzador(str(log), 'recibo-malformado')
    # Una suite cancelada no tiene veredicto, aunque alcanzara a imprimir su recibo. Una consulta
    # fallida conserva ese log con otro código, así que decide el log: o acredita el final o se
    # vuelve a consultar la misma tarea.
    if cancelacion_anunciada(lineas):
        if codigo != 75:
            return RechazoLanzador(str(Path(log).with_name('coordinador.log')), 'salida-sin-recibo')
        return FIN_PUEUE_75 if fin_cancelado_pueue(lineas) else None
    if codigo == 75 and any(l.startswith('REMOTE_RUN_RELEVO:') for l in lineas):
        tramo = tramo_final(lineas, commit, modo, filtros)
        if tramo is None:
            exigir(not any(l.startswith('RECIBO') for l in lineas), 'salida-no-corresponde')
            return None
        exigir(host in ('desktop', 'auto'), 'salida-no-corresponde')
        lineas = tramo
    if any(re.fullmatch(r'PARTIAL: boat omitted=0*[1-9][0-9]*', linea) for linea in lineas):
        return RechazoLanzador(str(log), 'cobertura-parcial-boat')
    recibos = [linea for linea in lineas if linea.startswith('RECIBO')]
    if not recibos:
        if codigo == 75:
            desk = host in ('desktop', 'auto') or host == 'boat' and es_fallback_desk(lineas)
            if desk and fin_75_pueue(lineas):
                return FIN_PUEUE_75
            return None
        coordinador = str(Path(log).with_name('coordinador.log'))
        if codigo == 125 and interrumpida(lineas):
            return RechazoLanzador(coordinador, 'corrida-interrumpida')
        return RechazoLanzador(coordinador, 'salida-sin-recibo')
    exigir(len(recibos) == 1, 'salida-sin-recibo')
    exigir(0 <= codigo <= 255, 'salida-no-utilizable')
    match = re.fullmatch(r'RECIBO jale-recibo@1 ([A-Za-z0-9+/]+={0,2})', recibos[0])
    if match is None:
        return RechazoLanzador(str(log), 'recibo-malformado')
    try:
        r = json.loads(base64.b64decode(match[1], validate=True).decode('utf-8'),
                       object_pairs_hook=objeto)
    except (ValueError, UnicodeError, binascii.Error):
        return RechazoLanzador(str(log), 'recibo-malformado')
    # La evidencia opcional inválida se descarta sin invalidar la unidad.
    unidades = r.get('unidades') if isinstance(r, dict) else None
    if isinstance(unidades, list):
        for u in unidades:
            if isinstance(u, dict) and 'casos' in u and (
                    resultados_por_caso(u['casos']) is None or
                    not sin_campos_duplicados(u['casos'])):
                u.pop('casos')
    if not sin_campos_duplicados(r):
        return RechazoLanzador(str(log), 'recibo-malformado')
    exigir(isinstance(r, dict) and r.get('esquema') == 'jale-recibo@1', 'esquema-desconocido')
    exigir(sha(commit) and r.get('sha') == commit, 'sha-no-corresponde')
    exigir(r.get('modo') == modo, 'modo-no-corresponde')
    exigir(r.get('alcance') == ('parcial' if filtros else 'completo') and
           r.get('filtros') == list(filtros), 'seleccion-no-corresponde')
    exigir(type(r.get('codigo')) is int and r['codigo'] == codigo, 'salida-no-corresponde')
    exigir(type(r.get('completo')) is bool and isinstance(r.get('unidades'), list) and bool(r['unidades']))
    huella = r.get('huella_entorno')
    exigir(isinstance(huella, dict) and {'bun', 'node', 'playwright'}.issubset(huella) and all(
        isinstance(k, str) and k and isinstance(v, str) and v for k, v in huella.items()),
        'entorno-invalido')
    rutas = []
    for u in r['unidades']:
        exigir(isinstance(u, dict))
        ruta = u.get('unidad')
        exigir(isinstance(ruta, str) and ruta and not PurePosixPath(ruta).is_absolute() and
               str(PurePosixPath(ruta)) == ruta and '..' not in PurePosixPath(ruta).parts and
               '\\' not in ruta, 'unidad-invalida')
        exigir((modo == 'contract' and ruta.endswith('.contract.test.ts')) or
               (modo == 'e2e' and ruta.startswith('apps/web/e2e/')), 'unidad-invalida')
        rutas.append(ruta)
        exigir(u.get('resultado') in ('pasa', 'falla', 'no-corrida'))
        falla = u['resultado'] == 'falla'
        duracion = u.get('duracion_s')
        exigir(type(u.get('fallidas')) is int and u['fallidas'] >= 0 and
               (u['fallidas'] > 0) == falla and type(duracion) in (int, float) and
               0 <= duracion <= sys.float_info.max)
        exigir(isinstance(u.get('firma'), str) and
               (bool(re.fullmatch(r'sha256:[0-9a-f]{64}', u['firma'])) if falla else u['firma'] == ''),
               'firma-invalida')
        exigir(u['resultado'] != 'no-corrida' or u['duracion_s'] == 0)
    exigir(rutas == sorted(set(rutas)), 'unidades-desordenadas-o-duplicadas')
    exigir(not filtros or rutas == list(filtros), 'seleccion-no-corresponde')
    completo = all(u['resultado'] != 'no-corrida' for u in r['unidades'])
    fallas = any(u['resultado'] == 'falla' for u in r['unidades'])
    # Enmienda 1: e2e sale 0 cuando sus fallos ya estaban en la base de main.
    exigir(r['completo'] == completo and (codigo != 0 or completo) and
           (not fallas or codigo != 0 or modo == 'e2e'), 'veredicto-incoherente')
    # Un error completo sin fallos no demuestra un resultado de producto.
    exigir(codigo != 2 and (codigo in (0, 75) or fallas or not completo), 'salida-sin-fallo')
    if codigo == 75:
        if producto_75(lineas, commit, modo, filtros) and fallas:
            exigir(completo, 'cobertura-parcial-boat')
            if es_fallback_desk(lineas) or host in ('desktop', 'auto'):
                exigir(fin_75_pueue(lineas), 'salida-no-corresponde')
            return r
        return FIN_PUEUE_75 if fin_75_pueue(lineas) and not fallas else None
    return r


def leer_salida(registro, log, codigo, commit, modo, filtros):
    resultado, _ = leer_salida_con_pendiente(registro, log, codigo, commit, modo, filtros)
    return resultado


def leer_salida_con_pendiente(registro, log, codigo, commit, modo, filtros):
    estado = leer_json(codigo)
    lineas, pendiente = leer_evidencia_75(log) if estado == 75 else (None, None)
    if pendiente is not None:
        return None, pendiente
    solicitud = leer_json(registro / 'solicitud.json')
    host = solicitud[2]
    resultado = leer_recibo(log, estado, commit, modo, filtros, host=host, lineas=lineas)
    if host == 'boat' and estado in (75, 125) and (isinstance(resultado, dict) or resultado is FIN_PUEUE_75
            or isinstance(resultado, RechazoLanzador) and resultado.detalle == 'corrida-interrumpida'):
        entorno = leer_json(registro / 'entorno.json')
        exigir(identidad_boat(registro) and entorno.get('SEN_RUN_OWNER') == 'pao-tren'
               and not entorno.get('SEN_E2E_FRAGMENTO'), 'entorno-invalido')
        exigir(solicitud[4:] == [modo, commit, *filtros] and entorno.get('TURBO_FORCE') == 'true',
               'recibo-no-corresponde')
        intencion = leer_json(registro / 'destino.json')
        exigir(intencion['args'] == solicitud[2:] and intencion['clave'] == entorno['SEN_RUN_ID']
               and intencion['entorno'] == {k: v for k, v in entorno.items() if k != 'SEN_BOAT_ESPERAR'},
               'recibo-no-corresponde')
        _, corrida = identidad_publicada(solicitud, entorno)
        if lineas is None:
            lineas, _ = leer_log_corrida(log, errores='replace')
        encabezados = [l for l in lineas if l.startswith(('HOST=boat ', 'HOST=desktop fallback='))]
        exigir(len(encabezados) == 1 and encabezados[0].endswith(' run_id=' + corrida),
               'recibo-no-corresponde')
    # Tras un reenganche la tarea original puede seguir viva: un 64 no autoriza otra clave.
    if (isinstance(resultado, RechazoLanzador) and resultado.detalle == 'lanzador-rechazo' and
            (any(registro.glob('codigo-reenganche-*.json')) or (registro / ESPERA_79).exists())):
        resultado = RechazoLanzador(resultado.evidencia, 'salida-sin-recibo')
    return resultado, None


def admite_relanzamiento(rechazo):
    return rechazo.relanzable and rechazo.detalle in RECHAZOS_RELANZABLES


def corrida_puede_seguir_viva(registro, commit, modo, filtros, registro_absuelto=''):
    codigo = registro / 'codigo.json'
    if not codigo.exists():
        return True
    log = registro / 'corrida.log'
    try:
        resultado, pendiente = leer_salida_con_pendiente(registro, log, codigo, commit, modo, filtros)
        if resultado is FIN_PUEUE_75:
            return False
        if resultado is ESPERA_VENCIDA:
            return True
        if resultado is None:
            return recuperacion(registro) != 'terminal'
    except ResultadoInvalido:
        return True
    return (isinstance(resultado, RechazoLanzador) and resultado.detalle == 'salida-sin-recibo' and
            resultado.evidencia != registro_absuelto)


def leer_seleccion_corrida(raiz, intento, ronda):
    archivo = raiz / f'efecto-{intento}-{ronda}.json'
    if not archivo.exists():
        return raiz / str(intento), None
    seleccion = leer_json(archivo)
    exigir(isinstance(seleccion, list) and len(seleccion) == 2 and
           type(seleccion[0]) is int and seleccion[0] >= 0 and
           (seleccion[1] is None or isinstance(seleccion[1], str) and
            re.fullmatch(r'[0-9]+(?:-[0-9]+)?', seleccion[1])), 'seleccion-de-intento-invalida')
    registro = raiz / str(seleccion[0])
    marca = seleccion[1]
    return registro, (marca, str(registro / 'coordinador.log')) if marca is not None else None


def leer_intento_completo(cache):
    intento = leer_json(cache)
    exigir(type(intento) is int and intento >= 0, 'cache-invalida')
    return intento


def registro_listo(raiz, intento, ronda=0):
    """Dice si el tick ya recogería la salida; una salida presente e ilegible lanza ValueError."""
    def existe(ruta):
        try:
            ruta.stat()
        except FileNotFoundError:
            return False
        return True

    try:
        cache = raiz / 'completo.json'
        if existe(cache):
            registro = raiz / str(leer_intento_completo(cache))
        else:
            # El efecto relee el registro que fijó para su ronda, igual que corridas_sin_leer.
            registro, _ = leer_seleccion_corrida(raiz, intento, ronda)
        codigo = registro / 'codigo.json'
        if existe(registro / CANCELAR) or not existe(codigo):
            return False
        # Igual que leer_salida: un código que no es entero también es una salida que recoger.
        return not salida_boat_pendiente(leer_json(codigo), registro / 'corrida.log')
    except ResultadoInvalido:
        raise ValueError('salida-ilegible') from None


def repeticion(candidato, suite, fallo, commit, intentos, comando=(), *, existe=True):
    return Repeticion(commit, candidato.C, candidato.B,
        hashlib.sha256(Path(suite).read_bytes()).hexdigest(),
        (UnidadRepetida(fallo.check, fallo.unidad, fallo.parte,
                        fallo.check + ':' + fallo.unidad, intentos, existe),),
        comando)


class Jale:
    firma_distingue_fallo = False

    def __init__(self, lanzador, git=None, host='auto', modos=MODOS, estado=None, *,
                 resolver_lanzador=True, prelanzar=False, boat_esperar_s=ESPERA_BOAT_S,
                 repeticiones_paralelas=1, boat_esperar_no_sano_s=None, desk_host='desk',
                 desk_grupos=GRUPOS_DESK, sonda_desk=subprocess.check_output,
                 deduplica_clave=(), plazo_79_s=PLAZO_79_S):
        if not (isinstance(modos, (tuple, list)) and modos and
                all(m in MODOS for m in modos) and len(set(modos)) == len(modos)):
            raise ValueError('modos-invalidos')
        if not ((isinstance(host, str) and host in HOSTS) or
                (isinstance(host, dict) and set(modos) <= set(host) <= set(MODOS) and
                 all(isinstance(valor, str) and valor in HOSTS for valor in host.values()))):
            raise ValueError('host-invalido')
        if type(prelanzar) is not bool:
            raise ValueError('prelanzar-invalido')
        if type(boat_esperar_s) is not int or not 0 <= boat_esperar_s <= 7200:
            raise ValueError('boat-esperar-invalido')
        if boat_esperar_no_sano_s is not None:
            if (type(boat_esperar_no_sano_s) is not int or
                    not boat_esperar_s <= boat_esperar_no_sano_s <= 7200):
                raise ValueError('boat-esperar-no-sano-invalido')
            if not isinstance(desk_host, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', desk_host):
                raise ValueError('desk-host-invalido')
            if not (isinstance(desk_grupos, (tuple, list)) and desk_grupos and
                    all(isinstance(g, str) and g for g in desk_grupos) and
                    len(set(desk_grupos)) == len(desk_grupos)):
                raise ValueError('desk-grupos-invalidos')
        if type(repeticiones_paralelas) is not int or not 1 <= repeticiones_paralelas <= 8:
            raise ValueError('repeticiones-paralelas-invalidas')
        if not (isinstance(deduplica_clave, (tuple, list)) and
                all(isinstance(h, str) and h in HOSTS for h in deduplica_clave) and
                len(set(deduplica_clave)) == len(deduplica_clave)):
            raise ValueError('deduplica-clave-invalida')
        if type(plazo_79_s) is not int or not 0 <= plazo_79_s <= PLAZO_79_MAX_S:
            raise ValueError('plazo-79-invalido')
        self.deduplica_clave = tuple(deduplica_clave)
        self.plazo_79_s = plazo_79_s
        self.prelanzar_habilitado = prelanzar
        self.boat_esperar_s = boat_esperar_s
        self.boat_esperar_no_sano_s = boat_esperar_no_sano_s
        self.desk_host = desk_host
        self.desk_grupos = desk_grupos
        self.sonda_desk = sonda_desk
        self._salud_desk = None
        self.repeticiones_paralelas = repeticiones_paralelas
        self.lanzador = str(Path(lanzador).resolve()) if resolver_lanzador else str(lanzador)
        self.lanzador_configurado = str(lanzador)
        self.operador = None
        self.limite_cancelacion = None
        self.cancelacion_aplaza_prelanzamiento = False
        self.git = git
        self.host, self.modos = host.copy() if isinstance(host, dict) else host, tuple(modos)
        self.estado = (Path(estado) if estado is not None else
                       directorio_estado() / 'jale').expanduser().resolve()

    def host_de(self, modo):
        return self.host[modo] if isinstance(self.host, dict) else self.host

    @property
    def clases_boat(self):
        return tuple(modo for modo in self.modos if self.host_de(modo) == 'boat')

    def prelanzar(self, candidato, tren_id):
        if not self.prelanzar_habilitado:
            return
        raiz = self.estado / clave('suite', tren_id)
        aplazado = self.archivo_prelanzamiento_aplazado(tren_id)
        if (self.cancelacion_aplaza_prelanzamiento or
                self.operador is not None and self.cancelaciones_en_curso()):
            if not aplazado.exists():
                raiz.mkdir(parents=True, exist_ok=True, mode=0o700)
                guardar(aplazado, True)
            return
        lanzadas = []
        for modo in self.modos:
            self.prelanzar_corrida(raiz / modo, candidato.C, modo, (), tren_id, lanzadas)
        self.esperar_prelanzadas(lanzadas)
        aplazado.unlink(missing_ok=True)

    def archivo_prelanzamiento_aplazado(self, tren_id):
        return self.estado / clave('suite', tren_id) / 'prelanzamiento-aplazado.json'

    def prelanzamiento_aplazado(self, tren_id):
        return (self.prelanzar_habilitado and
                self.archivo_prelanzamiento_aplazado(tren_id).exists())

    def prelanzar_corrida(self, raiz, commit, modo, filtros, tren_id, lanzadas):
        if not (raiz / 'completo.json').exists():
            registro = raiz / '0'
            proceso = self.lanzar(registro, commit, modo, filtros, True, tren_id, prelanzamiento=True)
            if proceso and proceso is not EN_CURSO:
                lanzadas.append((registro / 'candado', proceso))

    def esperar_prelanzadas(self, lanzadas):
        limite = time.monotonic() + PLAZO_PRELANZAMIENTO_S
        for candado, proceso in lanzadas:
            while (proceso.poll() is None and not lanzamiento_activo(candado)
                   and time.monotonic() < limite):
                time.sleep(.01)

    def suite_con_coordinador(self, tren_id):
        """Un coordinador de la suite pudo arrancar: lectura de disco, sin red."""
        raiz = self.estado / clave('suite', tren_id)
        return any((registro / 'iniciado.json').exists() or (registro / 'codigo.json').exists()
                   or lanzamiento_activo(registro / 'candado')
                   for registro in raiz.glob('*/*')
                   if registro.is_dir() and not (registro / CANCELAR).exists())

    def indice_adelantos(self, tren_id):
        return self.estado / clave('adelantos', tren_id)

    def adelantos_anteriores(self, tren_id, fase):
        if not isinstance(fase, Diagnosticando):
            return
        # Registros anteriores al índice. Las claves sobreviven a cambios
        # de tanda y se pueden deducir mientras se conserva el diagnóstico.
        prs = tuple(pr for pr, _, _ in fase.candidato.eslabones)
        objetivos = [('C', ()), ('B', ())]
        objetivos.extend(('subconjunto', grupo) for n in range(1, len(prs))
                         for grupo in combinations(prs, n))
        fallos = {identidad(f): f for f in fase.fallos if f.parte == 'jale' and f.check in MODOS}
        for identidad_fallo in sorted(fallos):
            fallo = fallos[identidad_fallo]
            for objetivo, grupo in objetivos:
                solicitud = id_reproduccion(fallo, objetivo, grupo)
                yield clave('repetir', tren_id, solicitud), fallo.check

    def registros_prelanzados(self, tren_id, fase):
        raiz = self.estado / clave('suite', tren_id)
        for modo in MODOS:
            yield raiz / modo / '0', modo
        adelantos = set(self.adelantos_anteriores(tren_id, fase))
        for archivo in self.indice_adelantos(tren_id).glob('*.json'):
            nombre = re.fullmatch(r'([0-9a-f]{64})\.(contract|e2e)', archivo.stem)
            if nombre is not None:
                adelantos.add(nombre.groups())
        for raiz, modo in sorted(adelantos):
            for n in ('1', '2'):
                yield self.estado / raiz / n / '0', modo

    def recibo_terminal(self, raiz, seleccion, commit, modo, filtros, cache=None):
        intento, ronda = seleccion
        registro, _ = leer_seleccion_corrida(raiz, intento, ronda)
        completo = raiz / 'completo.json'
        if completo.exists():
            elegido = raiz / str(leer_intento_completo(completo))
            if (raiz / f'efecto-{intento}-{ronda}.json').exists() and elegido != registro:
                return None
            registro = elegido
        if cache is not None and cache.exists():
            destino = leer_json(cache)
            if not isinstance(destino, str) or not re.fullmatch(
                    r'[0-9a-f]{64}/' + raiz.name + r'/[0-9]+', destino):
                return None
            registro = self.estado / destino
        for previo in raiz.glob('[0-9]*'):
            if (con_candado(previo) or especulativa(previo) or (previo / CANCELAR).exists()
                    or not (previo / 'codigo.json').is_file()
                    or (previo != registro and corrida_puede_seguir_viva(previo, commit, modo, filtros))):
                return None
        if (not registro.is_dir() or con_candado(registro) or especulativa(registro)
                or (registro / CANCELAR).exists()):
            return None
        for marca in ('prelanzada.json', 'confirmada.json'):
            if (registro / marca).exists() and leer_json(registro / marca) is not True:
                return None
        argv = leer_json(registro / 'solicitud.json')
        log = registro / 'corrida.log'
        if (not isinstance(argv, list) or len(argv) < 6 or argv[0] != 'bash'
                or not isinstance(argv[1], str) or not Path(argv[1]).is_absolute()
                or argv[2] not in HOSTS or argv[3:] != [str(log), modo, commit, *filtros]):
            return None
        recibido = leer_salida(registro, log, registro / 'codigo.json', commit, modo, filtros)
        if isinstance(recibido, dict) and recibido['codigo'] != 75:
            return recibido

    def sin_adelantos_pendientes(self, tren, intentos=None, origen=None):
        """origen: en una continuación, el lote que corrió la suite (SEN-9726 U4).

        La suite es la del origen, y el diario de la continuación no trae su
        selección: decide el completo.json que dejó la recogida del origen.
        Las evidencias heredadas ya las comprobó el apartado de su lote; aquí
        sólo cuentan las propias, y una heredada no puede tener registro propio.
        """
        fase = tren.fase
        continuacion = getattr(fase, 'continua', None) is not None
        if continuacion != (origen is not None):
            return False
        origen = origen or tren.id
        if self.archivo_prelanzamiento_aplazado(origen).exists():
            return False
        candidato = fase.candidato
        suite = self.estado / clave('suite', origen)
        intentos = intentos or {}
        if continuacion and (self.estado / clave('suite', tren.id)).exists():
            return False
        if continuacion or suite.exists() or 'suite' in intentos:
            if Path(fase.suite) != suite / 'suite.json':
                return False
            recibos = leer_json(fase.suite)
            if (not isinstance(recibos, list) or len(recibos) != len(self.modos) or
                    {r['modo'] for r in recibos} != set(self.modos)):
                return False
            for r in recibos:
                modo = r['modo']
                if self.recibo_terminal(suite / modo, intentos.get('suite', (0, 0)),
                                         candidato.C, modo, ()) != r:
                    return False
            if any((suite / m).exists() for m in set(MODOS) - set(self.modos)):
                return False

        pedidos = {clave('repetir', tren.id, e.solicitud.id): e for e in fase.evidencias[fase.heredadas:]}
        bases = {clave('repetir', tren.id, id_reproduccion(f, 'B', ())): f
                 for f in fase.fallos if f.parte == 'jale'}
        indice = self.indice_adelantos(tren.id)
        for archivo in indice.iterdir() if indice.exists() else ():
            nombre = re.fullmatch(r'([0-9a-f]{64})\.(contract|e2e)\.json', archivo.name)
            if not nombre or leer_json(archivo) is not True:
                return False
            llave, modo = nombre.groups()
            if llave in pedidos:
                if pedidos[llave].solicitud.fallo.check != modo:
                    return False
                continue
            # El índice se escribe aun cuando ambos intentos ya estaban
            # en caché y no se lanzó ningún trabajo para este tren.
            fallo = bases.get(llave)
            if not fallo or fallo.check != modo or (self.estado / llave).exists():
                return False
            base = self.cache_de_base(candidato, candidato.B, fallo)
            for n in ('1', '2'):
                cache = base / n / 'registro.json'
                if not self.recibo_terminal(self.estado / llave / n, (0, 0), candidato.B,
                                             modo, (fallo.unidad,), cache):
                    return False
        for llave, _ in self.adelantos_anteriores(tren.id, fase):
            if llave not in pedidos and (self.estado / llave).exists():
                return False
        for llave, evidencia in pedidos.items():
            pedido = evidencia.solicitud
            fallo = pedido.fallo
            if fallo.parte != 'jale':
                if intentos or (self.estado / llave).exists():
                    return False
                continue
            commit = evidencia.resultado.sha
            base = self.cache_de_base(candidato, commit, fallo)
            if not evidencia.resultado.unidades[0].existe and not (self.estado / llave).exists():
                continue
            for n in ('1', '2'):
                cache = base / n / 'registro.json' if base is not None else None
                r = self.recibo_terminal(self.estado / llave / n, intentos.get(pedido.id, (0, 0)),
                                         commit, fallo.check, (fallo.unidad,), cache)
                if not r:
                    return False
                unidad = r['unidades'][0]
                intento = evidencia.resultado.unidades[0].intentos[int(n) - 1]
                veredicto = 'omitida' if unidad['resultado'] == 'no-corrida' else unidad['resultado']
                if (intento.n != int(n) or intento.veredicto != veredicto
                        or intento.firma != unidad['firma'] or intento.duracion_s != unidad['duracion_s']
                        or intento.huella_entorno != json.dumps(r['huella_entorno'], sort_keys=True)):
                    return False
        return True

    def prelanzadas_sin_leer(self, tren_id, fase):
        for registro, modo in self.registros_prelanzados(tren_id, fase):
            if especulativa(registro):
                yield registro, {**aviso_prelanzado(registro, tren_id, modo),
                                 'cancelacion_pedida': False, 'cancelacion_confirmada': False}

    def archivo_cancelaciones(self):
        return self.estado / (clave('cancelaciones', self.operador.repo) + '.json')

    def cancelaciones_en_curso(self):
        archivo = self.archivo_cancelaciones()
        if not archivo.exists():
            return set()
        rutas = leer_json(archivo)
        exigir(isinstance(rutas, list) and all(isinstance(ruta, str) and re.fullmatch(
            r'[a-f0-9]{64}/(?:contract|e2e|1|2)/(?:0|[1-9][0-9]*)', ruta) for ruta in rutas),
            'cancelaciones-invalidas')
        return {ruta for ruta in rutas
                if lanzamiento_activo(self.estado / ruta / 'candado')}

    def cancelar_corridas(self, terminales, confirmadas):
        prelanzadas = [corrida for tren in terminales
                       for corrida in self.prelanzadas_sin_leer(tren.id, tren.fase)]
        activas = {}
        for registro, aviso in chain(prelanzadas, confirmadas):
            codigo = registro / 'codigo.json'
            pedido = registro / CANCELAR
            try:
                if pedido.exists():
                    # La marca se escribe antes de la salida. El reintento
                    # conserva el aviso y vuelve a comprobar el candado.
                    aviso['terminada'] = False
                    if (lanzamiento_activo(registro / 'candado') or codigo.exists() or
                            (registro / ACUSE_CANCELACION).exists()):
                        activas[registro] = aviso
                        aviso['cancelacion_pedida'] = True
                    else:
                        aviso['error_cancelacion'] = 'coordinador-ausente'
                    continue
                if aviso['terminada']:
                    continue
                activa = con_candado(registro)
                if codigo.exists():
                    continue
                if activa:
                    activas[registro] = aviso
                # La marca impide el arranque incluso si el coordinador
                # todavía no tomó el candado o el tick muere tras pedirlo.
                guardar(pedido, True)
                if activa or con_candado(registro):
                    activas[registro] = aviso
                    aviso['cancelacion_pedida'] = True
                elif not codigo.exists():
                    aviso['error_cancelacion'] = 'coordinador-ausente'
            except OSError as error:
                aviso['error_cancelacion'] = type(error).__name__

        # Un plazo común para todos los lanzadores. El candado se conserva
        # hasta que sale el launcher que hace la cancelación en su host.
        pendientes = set(activas)
        limite = time.monotonic() + PLAZO_CANCELACION_S
        if self.limite_cancelacion is not None:
            limite = min(limite, self.limite_cancelacion)
        while pendientes:
            pendientes = {r for r in pendientes if lanzamiento_activo(r / 'candado')}
            restante = limite - time.monotonic()
            if not pendientes or restante <= 0:
                break
            time.sleep(min(.05, restante))
        for registro, aviso in activas.items():
            aviso['cancelacion_confirmada'] = (
                aviso['cancelacion_pedida'] and registro not in pendientes)
            acuse = registro / ACUSE_CANCELACION
            if acuse.exists():
                try:
                    estado = leer_json(acuse)
                except ResultadoInvalido:
                    estado = 'acuse-invalido'
                if estado != 'senal-enviada':
                    aviso['error_cancelacion'] = estado
            elif (registro in pendientes or not (registro / 'codigo.json').exists()) and (
                    'error_cancelacion' not in aviso):
                aviso['error_cancelacion'] = 'coordinador-sin-acuse'
        if pendientes:
            self.cancelacion_aplaza_prelanzamiento = True
            try:
                anteriores = self.cancelaciones_en_curso()
                guardar(self.archivo_cancelaciones(),
                        sorted(anteriores | {str(r.relative_to(self.estado)) for r in pendientes}))
            except (OSError, ResultadoInvalido) as error:
                for registro in pendientes:
                    activas[registro]['error_barrera_cancelacion'] = type(error).__name__
        return [aviso for _, aviso in prelanzadas]

    def salidas_listas(self, efecto):
        """Consulta las salidas durables del efecto sin abrir sus candados.

        Una salida presente que no se puede leer lanza OSError o ValueError.
        """
        tren_id = efecto.datos[0]
        if efecto.tipo == 'repetir':
            raiz = self.estado / clave('repetir', tren_id, efecto.datos[1])
            corridas, intento = ('1', '2'), efecto.datos[2]
            ronda = efecto.datos[3] if len(efecto.datos) > 3 else 0
        else:
            raiz = self.estado / clave('suite', tren_id)
            corridas = self.modos
            intento = efecto.datos[1] if efecto.tipo == 'reanudar-suite' else '0'
            ronda = efecto.datos[2] if len(efecto.datos) > 2 else 0
        return all(registro_listo(raiz / corrida, intento, ronda) for corrida in corridas)

    def corridas_sin_leer(self, efecto):
        tren_id = efecto.datos[0]
        if efecto.tipo == 'repetir':
            raiz = self.estado / clave('repetir', tren_id, efecto.datos[1])
            corridas = ('1', '2')
            intento = efecto.datos[2]
            ronda = efecto.datos[3] if len(efecto.datos) > 3 else 0
        else:
            raiz = self.estado / clave('suite', tren_id)
            corridas = MODOS
            intento = efecto.datos[1] if efecto.tipo == 'reanudar-suite' else '0'
            ronda = efecto.datos[2] if len(efecto.datos) > 2 else 0
        for corrida in corridas:
            registro, _ = leer_seleccion_corrida(raiz / corrida, intento, ronda)
            if especulativa(registro) or (registro.parent / 'completo.json').exists():
                continue
            viva = lanzamiento_activo(registro / 'candado')
            terminada = (registro / 'codigo.json').exists()
            if not (viva or terminada or (registro / CANCELAR).exists()):
                continue
            modo = corrida
            if efecto.tipo == 'repetir':
                try:
                    modo = leer_json(registro / 'solicitud.json')[4]
                except (ResultadoInvalido, IndexError, KeyError, TypeError):
                    continue
                if modo not in MODOS:
                    continue
            id_corrida = clave_registro(registro)
            try:
                iniciado = leer_json(registro / 'iniciado.json')
            except ResultadoInvalido:
                iniciado = None
            try:
                entorno = leer_json(registro / 'entorno.json')
            except ResultadoInvalido:
                entorno = None
            for origen, campo in ((iniciado, 'clave'), (entorno, 'SEN_RUN_ID')):
                valor = clave_iniciada(origen, campo)
                if valor is not None:
                    id_corrida = valor
                    break
            yield registro, {'tren': tren_id, 'modo': modo, 'clave': id_corrida,
                             'terminada': terminada, 'cancelacion_pedida': False,
                             'cancelacion_confirmada': False}

    def espera_boat(self, registro):
        decision = registro / 'salud-desk.json'
        if decision.exists():
            return leer_json(decision)['espera_s']
        if self.boat_esperar_no_sano_s is None:
            return self.boat_esperar_s
        # Cada tick operativo asocia su propia instancia de Snapshots.
        if self._salud_desk is None or self._salud_desk[0] is not self.operador:
            self._salud_desk = (self.operador,
                                sondear(self.desk_host, self.desk_grupos, self.sonda_desk))
        _, salud = self._salud_desk
        espera = self.boat_esperar_s if salud['sano'] else self.boat_esperar_no_sano_s
        guardar(decision, dict(salud, espera_s=espera))
        return espera

    def entorno_boat(self, registro):
        intento = int(registro.name)
        if intento:
            previo = registro.with_name(str(intento - 1))
            if identidad_boat_pendiente(previo):
                decision = previo / 'salud-desk.json'
                if decision.exists():
                    guardar(registro / decision.name, leer_json(decision))
                # Sin sonda previa, la espera sigue la configuración vigente.
                return dict(leer_json(previo / 'entorno.json'),
                            SEN_BOAT_ESPERAR=str(self.espera_boat(registro)))
        return {
            'REMOTE_RUN_CLAVE': None,
            'SEN_E2E_FRAGMENTO': None,
            'SEN_RUN_OWNER': 'pao-tren',
            'SEN_RUN_ID': clave_registro(registro),
            'SEN_BOAT_PRIORIDAD': 'tren',
            'SEN_BOAT_ESPERAR': str(self.espera_boat(registro)),
            'TURBO_FORCE': 'true',
        }

    def lanzar(self, registro, commit, modo, filtros, permitir_lanzar, tren_id=None,
               reenganche=None, *, prelanzamiento=False, reenganche_individual=False,
               solo_recibos=False):
        """Devuelve el coordinador, EN_CURSO, None si hay salida o False si no se autorizó."""
        permitir_lanzar = permitir_lanzar and not solo_recibos
        sin_confirmar = especulativa(registro)
        if (registro / CANCELAR).exists():
            return
        if sin_confirmar and not permitir_lanzar and not solo_recibos:
            return False
        codigo = registro / 'codigo.json'
        if solo_recibos and not codigo.exists():
            return False
        log = registro / 'corrida.log'
        host = self.host_de(modo)
        argv = ['bash', self.lanzador, host, str(log), modo, commit, *filtros]
        solicitud = registro / 'solicitud.json'
        entorno = registro / 'entorno.json'
        candado_corrida = registro / 'candado'
        if solicitud.exists():
            guardado = leer_json(solicitud)
            exigir(isinstance(guardado, list) and len(guardado) == len(argv) and
                   guardado[0] == 'bash' and isinstance(guardado[1], str) and
                   Path(guardado[1]).is_absolute() and guardado[2] in HOSTS and
                   guardado[3:] == argv[3:], 'recibo-no-corresponde')
            if prelanzamiento and not sin_confirmar:
                return
        elif not permitir_lanzar:
            return False
        else:
            registro.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.operador is not None and self.operador.checkout is not None:
                argv[1] = self.operador.lanzador(self.lanzador_configurado, tren_id, codigo)
            variables = leer_json(entorno) if entorno.exists() else None
            # Antes de escribir la solicitud, sólo Boat deja un entorno propio.
            if variables is None or ('SEN_RUN_ID' in variables) != (host == 'boat'):
                guardar(entorno, self.entorno_boat(registro) if host == 'boat' else {})
            if prelanzamiento:
                guardar(registro / 'prelanzada.json', True)
            guardado = argv
            guardar(solicitud, argv)
            # Dato del destino declarado al enviar; sin él, un 79 no se reengancha.
            if host in self.deduplica_clave:
                guardar(registro / DEDUPLICA, {'plazo_79_s': self.plazo_79_s})
        # codigo.json se publica de forma atómica al terminar. La lectura
        # también sirve si el coordinador aún está soltando su candado.
        if solo_recibos:
            return None if codigo.exists() else False
        if sin_confirmar and not prelanzamiento:
            guardar(registro / 'confirmada.json', True)
        reenganchar = reenganche and reenganche[1] == str(registro / 'coordinador.log')
        if codigo.exists() and (prelanzamiento or not reenganchar):
            return
        with candado_corrida.open('a') as candado:
            try:
                fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return EN_CURSO
            if reenganchar:
                anterior = registro / ('codigo-reenganche-' + str(reenganche[0]) + '.json')
                # El archivo conservado también marca el reenganche ya iniciado.
                if not anterior.exists():
                    if reenganche_individual:
                        renovar = corrida_puede_seguir_viva(registro, commit, modo, filtros)
                    else:
                        resultado = (leer_salida(registro, log, codigo, commit, modo, filtros)
                                     if codigo.exists() else None)
                        renovar = (isinstance(resultado, RechazoLanzador) and
                                   resultado.detalle == 'salida-sin-recibo')
                    if renovar:
                        if not permitir_lanzar:
                            return False
                        if recuperacion(registro) not in ('consulta', 'sin-despacho', 'desk'):
                            guardar(registro / 'espera.json',
                                    'Esperar un terminal del mismo intento y destino, sin volver a enviar')
                            return
                        if identidad_boat_pendiente(registro):
                            variables = leer_json(entorno)
                            espera = str(self.espera_boat(registro))
                            if variables.get('SEN_BOAT_ESPERAR') != espera:
                                guardar(entorno, dict(variables, SEN_BOAT_ESPERAR=espera))
                        if codigo.exists():
                            codigo.rename(anterior)
                        else:
                            guardar(anterior, None)
                if not codigo.exists():
                    if not permitir_lanzar:
                        return False
                    # Cada reenganche, también el que recupera un tick muerto, lanza con
                    # el snapshot vigente: uno viejo saldría 64 sin consultar la clave.
                    if self.operador is not None and self.operador.checkout is not None:
                        guardado[1] = self.operador.lanzador(
                            self.lanzador_configurado, tren_id, codigo)
                        guardar(solicitud, guardado)
            if codigo.exists():
                return
            iniciado = registro / 'iniciado.json'
            if iniciado.exists():
                try:
                    if clave_iniciada(leer_json(iniciado)) is None:
                        return
                except ResultadoInvalido:
                    return
            elif not permitir_lanzar:
                return False
            env = None
            if self.operador is not None:
                self.operador.validar_guardado(guardado[1])
                env = self.operador.entorno_lanzador(guardado[1])
                # El export de Boat lee el commit del repositorio del snapshot;
                # un C recién armado sólo existe en el clon del tren.
                if self.operador.checkout is not None:
                    self.operador.disponer(commit)
            # El hijo hereda el candado para que otro tick vea la corrida incluso
            # si este proceso muere antes de que el hijo ejecute Python.
            try:
                descriptor = candado.fileno()
                programa = registro / 'ejecucion_jale.py'
                escribir(programa, COORDINADOR)
                return subprocess.Popen([sys.executable, '-I', str(programa), str(descriptor), str(registro)],
                    start_new_session=True, pass_fds=(descriptor,),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env=env)
            except (OSError, subprocess.SubprocessError):
                raise ResultadoInvalido('lanzador-no-disponible') from None

    def recoger(self, registro, proceso, commit, modo, filtros):
        if proceso is False:
            return False
        exigir(not (registro / CANCELAR).exists(), 'corrida-interrumpida')
        if proceso is EN_CURSO:
            return EN_CURSO
        log = registro / 'corrida.log'
        codigo = registro / 'codigo.json'
        if proceso is not None and proceso.poll() is None and not codigo.exists():
            return EN_CURSO
        exigir(codigo.exists(), 'corrida-interrumpida')
        resultado = leer_salida(registro, log, codigo, commit, modo, filtros)
        # El fin de Pueue autoriza otra clave. La suite todavía carece de recibo.
        return None if resultado is FIN_PUEUE_75 else resultado

    def lanzar_corrida(self, raiz, commit, modo, filtros, intento, permitir_lanzar, tren_id,
                       reenganche, *, reenganche_individual=False, solo_recibos=False):
        cache = raiz / 'completo.json'
        if cache.exists():
            guardado = leer_intento_completo(cache)
            registro = raiz / str(guardado)
            return registro, self.lanzar(registro, commit, modo, filtros, False, solo_recibos=solo_recibos)
        registro = raiz / str(intento)
        return registro, self.lanzar(registro, commit, modo, filtros, permitir_lanzar,
                                     tren_id, reenganche, reenganche_individual=reenganche_individual,
                                     solo_recibos=solo_recibos)

    def recoger_corrida(self, registro, proceso, commit, modo, filtros):
        cache = registro.parent / 'completo.json'
        r = self.recoger(registro, proceso, commit, modo, filtros)
        if isinstance(r, dict) and not cache.exists():
            guardar(cache, int(registro.name))
        return r

    def suite(self, candidato, tren_id, intento=0, reanudar='', permitir_lanzar=True, *,
              reenganche=None, registro_absuelto='', solo_recibos=False):
        permitir_lanzar = permitir_lanzar and not solo_recibos
        raiz = self.estado / clave('suite', tren_id)
        exigir(not reanudar or reanudar == str(raiz), 'reanudar-no-corresponde')
        ronda = reenganche[0] if reenganche else 0
        lanzadas = []
        fallo_al_lanzar = None
        for modo in self.modos:
            raiz_modo = raiz / modo
            registro, reenganche_local = raiz_modo / str(intento), None
            try:
                if (intento or reenganche) and not (raiz_modo / 'completo.json').exists():
                    registro, reenganche_local = self.registro_por_efecto(
                        raiz_modo, intento, ronda, reenganche, candidato.C, modo, (),
                        permitir_lanzar, registro_absuelto, suite=True)
                registro, proceso = self.lanzar_corrida(
                    raiz_modo, candidato.C, modo, (), int(registro.name), permitir_lanzar,
                    tren_id, reenganche_local, reenganche_individual=True, solo_recibos=solo_recibos)
            except ResultadoInvalido as exc:
                fallo_al_lanzar = fallo_al_lanzar or exc
                continue
            lanzadas.append((modo, registro, proceso, reenganche_local))
        recibos = []
        for modo, registro, proceso, _ in lanzadas:
            try:
                recibos.append(self.recoger_corrida(registro, proceso, candidato.C, modo, ()))
            except ResultadoInvalido as exc:
                recibos.append(exc)
        # Un modo sin confirmar puede seguir vivo aunque no se permita recogerlo.
        if EN_CURSO in recibos or any(
                corrida_en_curso(leer_seleccion_corrida(raiz / modo, intento, ronda)[0])
                for modo in self.modos):
            return EN_CURSO
        if fallo_al_lanzar is not None:
            raise fallo_al_lanzar
        rechazos = [r for r in recibos if isinstance(r, RechazoLanzador)]
        invalidos = [r for r in recibos if isinstance(r, ResultadoInvalido)]
        # Sin salida durable, el mismo intento debe poder recuperar la corrida.
        for r in invalidos:
            if r.resultado.codigo == 'corrida-interrumpida':
                raise r
        # Un 79 dice que la tarea puede seguir viva; el inválido de otro modo no lo tapa.
        if invalidos and not rechazos and ESPERA_VENCIDA not in recibos:
            raise invalidos[0]
        if any(proceso is False and reenganche_local
               for _, _, proceso, reenganche_local in lanzadas):
            return None
        # Una corrida que puede seguir viva no admite otra clave ni relanzamientos.
        if ESPERA_VENCIDA in recibos:
            return str(raiz), Incompleto(SALIDA_ESPERA, str(raiz))
        if rechazos:
            # Prioriza el envío incierto: con reanudar conserva su identidad.
            prioridad = {'salida-sin-recibo': 0, 'recibo-malformado': 2}
            elegido = min(rechazos, key=lambda r: prioridad.get(r.detalle, 1))
            # El reenganche puede abrir otra clave para los demás modos.
            admisibles = (RECHAZOS_RELANZABLES if elegido.detalle == 'salida-sin-recibo'
                          else (*RECHAZOS_RELEGABLES, 'recibo-malformado'))
            if any(not r.relanzable or r.detalle not in admisibles for r in rechazos if r is not elegido):
                elegido = replace(elegido, relanzable=False)
            return str(raiz), elegido
        if any(r is False for r in recibos):
            return None
        if any(r is None for r in recibos):
            return str(raiz), Incompleto(75, str(raiz))
        ruta = raiz / 'suite.json'
        guardar(ruta, recibos)
        fallos = tuple(Fallo(u['unidad'], u['firma'], 'solo-candidato', r['modo'],
                            r['modo'], 'jale', u['duracion_s'])
                       for r in recibos for u in r['unidades'] if u['resultado'] == 'falla')
        restantes = tuple(u['unidad'] for r in recibos for u in r['unidades']
                          if u['resultado'] == 'no-corrida')
        return str(ruta), Completo('rojo' if fallos or restantes else 'verde', fallos,
            sum(u['duracion_s'] for r in recibos for u in r['unidades']), restantes)

    def preparar_repeticion(self, candidato, suite, solicitud, commit, tren_id, reanudar='',
                            permitir_lanzar=True, *, intento=0, ronda=0):
        fallo = solicitud.fallo
        exigir(fallo.parte == 'jale' and fallo.check in self.modos, 'seleccion-no-corresponde')
        raiz = self.estado / clave('repetir', tren_id, solicitud.id)
        base = self.cache_de_base(candidato, commit, fallo)
        exigir(not reanudar or reanudar == str(raiz), 'reanudar-no-corresponde')
        origen = leer_json(suite)
        exigir(isinstance(origen, list) and all(isinstance(r, dict) for r in origen),
               'origen-no-corresponde')
        unidades = [u for r in origen if r.get('sha') == candidato.C and
                    r.get('modo') == fallo.check and isinstance(r.get('unidades'), list)
                    for u in r['unidades'] if isinstance(u, dict) and
                    u.get('unidad') == fallo.unidad]
        exigir(bool(unidades), 'origen-no-corresponde')
        resultados = (resultados_por_caso(unidades[0].get('casos'))
                      if len(unidades) == 1 and unidades[0].get('resultado') == 'falla' else None)
        casos_fallidos = {caso for caso, resultado in (resultados or {}).items() if resultado == 'falla'}
        if permitir_lanzar and commit not in (candidato.B, candidato.C) and not any(
                (leer_seleccion_corrida(raiz / n, intento, ronda)[0]
                 / 'solicitud.json').exists() for n in ('1', '2')):
            exigir(self.git is not None, 'subconjunto-sin-git')
            publicado = self.git.publicar('subconjunto-' + clave(tren_id, commit), commit)
            exigir(isinstance(publicado, Publicado), 'subconjunto-no-publicado')
        return raiz, base, casos_fallidos

    def tiene_unidad(self, commit, fallo):
        return self.git is None or self.git.existe_archivo(commit, fallo.unidad)

    def cache_de_base(self, candidato, commit, fallo):
        return (self.estado / clave('base', commit, fallo.check, fallo.unidad)
                if commit == candidato.B else None)

    def adelanto(self, candidato, tren_id, solicitud):
        raiz = self.estado / clave('repetir', tren_id, solicitud.id)
        base = (self.cache_de_base(candidato, candidato.B, solicitud.fallo)
                if solicitud.objetivo == 'B' else None)
        if any(lanzamiento_activo(raiz / n / '0' / 'candado') for n in ('1', '2')):
            return 'vivo'
        return 'terminado' if all(
            (raiz / n / '0' / 'codigo.json').exists() or
            (base is not None and (base / n / 'registro.json').exists())
            for n in ('1', '2')) else ''

    def adelantar_repeticiones(self, candidato, suite, pedidos, tren_id):
        if self.repeticiones_paralelas == 1:
            return
        lanzadas = []
        pedidos = ((s, commit) for s, commit in pedidos if self.tiene_unidad(commit, s.fallo))
        try:
            for solicitud, commit in islice(pedidos, self.repeticiones_paralelas - 1):
                raiz, base, _ = self.preparar_repeticion(candidato, suite, solicitud, commit, tren_id)
                fallo = solicitud.fallo
                indice = self.indice_adelantos(tren_id)
                indice.mkdir(parents=True, exist_ok=True, mode=0o700)
                guardar(indice / (raiz.name + '.' + fallo.check + '.json'), True)
                for n in ('1', '2'):
                    if base is None or not (base / n / 'registro.json').exists():
                        self.prelanzar_corrida(raiz / n, commit, fallo.check,
                                              (fallo.unidad,), tren_id, lanzadas)
        finally:
            self.esperar_prelanzadas(lanzadas)

    def registro_por_efecto(self, raiz, intento, ronda, reenganche, commit, modo, filtros,
                           permitir_lanzar, registro_absuelto, *, suite=False):
        archivo = raiz / f'efecto-{intento}-{ronda}.json'
        if archivo.exists():
            return leer_seleccion_corrida(raiz, intento, ronda)
        registro = raiz / str(intento)
        marca = None
        previo = max((p.parent for p in raiz.glob('*/solicitud.json') if p.parent.name.isdecimal()),
                     key=lambda p: int(p.name), default=None)
        existente = (not ronda and previo == registro and not any(raiz.glob('efecto-*.json')))
        if previo is not None and not existente:
            log_previo = str(previo / 'coordinador.log')
            codigo = previo / 'codigo.json'
            if codigo.exists() and isinstance(leer_salida(
                    previo, previo / 'corrida.log', codigo, commit, modo, filtros), dict):
                # La respuesta pudo sobrevivir al tick que iba a escribir completo.json.
                registro = previo
            elif (suite or self.repeticiones_paralelas == 1) and reenganche and reenganche[1] == log_previo:
                # Conserva el nombre histórico del archivo de la ronda explícita.
                marca = str(ronda) if previo == registro else f'{intento}-{ronda}'
                registro = previo
            elif (reenganche and previo == registro and reenganche[1] == log_previo and
                    (previo / f'codigo-reenganche-{ronda}.json').exists()):
                # El efecto ya pudo haber reenganchado con la versión anterior.
                marca = str(ronda)
            elif corrida_puede_seguir_viva(previo, commit, modo, filtros, registro_absuelto):
                registro, marca = previo, f'{intento}-{ronda}'
            else:
                registro = raiz / str(max(intento, int(previo.name) + 1))
        # Fija la selección antes del lanzamiento. Otro tick del mismo efecto
        # debe leer su salida, aun si esa corrida ya confirmó su fin.
        if permitir_lanzar:
            raiz.mkdir(parents=True, exist_ok=True, mode=0o700)
            guardar(archivo, (int(registro.name), marca))
        return registro, (marca, str(registro / 'coordinador.log')) if marca is not None else None

    def repetir(self, candidato, suite, solicitud, commit, tren_id, intento=0, reanudar='',
                permitir_lanzar=True, *, reenganche=None, registro_absuelto='', solo_recibos=False):
        if not self.tiene_unidad(commit, solicitud.fallo):
            return repeticion(candidato, suite, solicitud.fallo, commit, (), existe=False)
        permitir_lanzar = permitir_lanzar and not solo_recibos
        ronda = reenganche[0] if reenganche else 0
        raiz, base, casos_fallidos = self.preparar_repeticion(candidato, suite, solicitud, commit, tren_id,
                                              reanudar, permitir_lanzar, intento=intento, ronda=ronda)
        fallo = solicitud.fallo
        filtros = (fallo.unidad,)
        fallo_al_lanzar = None
        paralelo = self.repeticiones_paralelas > 1

        def lanzar_intentos():
            nonlocal fallo_al_lanzar
            for n in (1, 2):
                cache = base / str(n) / 'registro.json' if base is not None else None
                cache_disponible = cache is not None and cache.exists()
                raiz_corrida = raiz / str(n)
                registro = raiz_corrida / str(intento)
                reenganche_local = reenganche
                try:
                    if not (raiz_corrida / 'completo.json').exists():
                        registro, reenganche_local = self.registro_por_efecto(
                            raiz_corrida, intento, ronda, reenganche, commit, fallo.check, filtros,
                            permitir_lanzar, registro_absuelto)
                    # Otro tren pudo completar el caché mientras éste estaba pausado.
                    desde_base = cache_disponible and not (
                        reenganche_local and reenganche_local[1] == str(registro / 'coordinador.log') or
                        corrida_en_curso(registro))
                    if desde_base:
                        puntero = leer_json(cache)
                        exigir(isinstance(puntero, str) and re.fullmatch(
                            r'[0-9a-f]{64}/' + str(n) + r'/[0-9]+', puntero), 'cache-invalida')
                        registro = self.estado / puntero
                        proceso = self.lanzar(registro, commit, fallo.check, filtros, False,
                                              solo_recibos=solo_recibos)
                    else:
                        registro, proceso = self.lanzar_corrida(raiz_corrida, commit, fallo.check,
                            filtros, int(registro.name), permitir_lanzar, tren_id, reenganche_local,
                            reenganche_individual=True, solo_recibos=solo_recibos)
                except ResultadoInvalido as exc:
                    fallo_al_lanzar = fallo_al_lanzar or exc
                    if not paralelo:
                        return
                    continue
                yield n, cache, cache_disponible, desde_base, registro, proceso
                if proceso is False:
                    return

        intentos = []
        lanzadas = lanzar_intentos()
        if paralelo:
            lanzadas = list(lanzadas)
        # Con intentos simultáneos los dos ya corren: antes de devolver el primer
        # resultado que impide la repetición se recogen todos, para que un recibo
        # válido quede en la caché y el intento siguiente no lo vuelva a lanzar.
        impedimento = SIN_IMPEDIMENTO
        en_curso = False
        espera_vencida = False
        rechazos = []
        for n, cache, cache_disponible, desde_base, ultimo, proceso in lanzadas:
            try:
                if desde_base:
                    r = self.recoger(ultimo, proceso, commit, fallo.check, filtros)
                    exigir(r is EN_CURSO or isinstance(r, dict),
                           'cache-invalida')
                else:
                    r = self.recoger_corrida(ultimo, proceso, commit, fallo.check, filtros)
                    if isinstance(r, dict):
                        if cache is not None and not cache_disponible:
                            cache.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                            guardar(cache, str(ultimo.relative_to(self.estado)))
            except ResultadoInvalido as exc:
                r = exc
            espera_vencida = espera_vencida or r is ESPERA_VENCIDA
            if isinstance(r, RechazoLanzador):
                rechazos.append(r)
            if r is EN_CURSO:
                en_curso = True
                if not paralelo:
                    break
                continue
            if impedimento is not SIN_IMPEDIMENTO:
                # Un recibo malformado decide aunque el otro intento siga en un 75.
                if isinstance(r, RechazoLanzador) and (impedimento is None
                                                       or isinstance(impedimento, dict)):
                    impedimento = r
                continue
            if isinstance(r, dict):
                u = r['unidades'][0]
                resultados = resultados_por_caso(u.get('casos')) or {}
                intentos.append(Intento(n, 'omitida' if u['resultado'] == 'no-corrida' else
                    u['resultado'], u['firma'], u['duracion_s'], str(ultimo.parent),
                    json.dumps(r['huella_entorno'], sort_keys=True),
                    caso_ejecutado=bool(casos_fallidos) and all(
                        resultados.get(caso) == 'pasa' for caso in casos_fallidos)))
                continue
            impedimento = r
            if not paralelo:
                break
        # Un impedimento puede cortar el recorrido antes de un intento ya lanzado.
        if en_curso or any(corrida_en_curso(leer_seleccion_corrida(raiz / n, intento, ronda)[0])
                           for n in ('1', '2')):
            return EN_CURSO
        if fallo_al_lanzar is not None and (not paralelo or not lanzadas or lanzadas[0][0] == 2):
            raise fallo_al_lanzar
        if paralelo and any(proceso is False for *_, proceso in lanzadas):
            return None
        if isinstance(impedimento, ResultadoInvalido) and not espera_vencida:
            raise impedimento
        if impedimento is False:
            return None
        if impedimento is not SIN_IMPEDIMENTO:
            if espera_vencida:
                return Incompleto(SALIDA_ESPERA, str(raiz))
            for rechazo in rechazos:
                if not admite_relanzamiento(rechazo):
                    return rechazo
            if rechazos:
                return rechazos[0]
            return Incompleto(75, str(raiz))
        if fallo_al_lanzar is not None:
            raise fallo_al_lanzar
        return repeticion(candidato, suite, fallo, commit, tuple(intentos),
                          tuple(leer_json(ultimo / 'solicitud.json')))
