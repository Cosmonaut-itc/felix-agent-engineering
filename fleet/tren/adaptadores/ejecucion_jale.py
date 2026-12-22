"""Coordinador desacoplado: reenganche por clave sobre un registro durable POSIX."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


INTENTOS_TRANSPORTE = 3
SALIDAS_TRANSPORTE = {255, 127}
CANCELAR = 'cancelar.json'
ACUSE_CANCELACION = 'cancelacion.json'
SONDEO_CANCELACION_S = .1
REENVIO_INT_S = 1
# Jale sale con 79 cuando suelta la espera y la corrida sigue viva en el host.
SALIDA_ESPERA = 79
# Jale sale con 130 tras cancelar la tarea por INT y confirmarlo.
CANCELADA = 130
# El adaptador lo escribe sólo si el destino declarado deduplica por clave.
DEDUPLICA = 'deduplica.json'
ESPERA_79 = 'espera-79.json'
# Copia del log del 79: prueba la tarea viva aunque un relanzamiento trunque corrida.log.
RESPALDO_79 = 'corrida-79.log'
ESPERA_SOLTADA = 'REMOTE_RUN_ESPERA=soltada'
# Salidas de un relanzamiento sin prueba de reenganche tras las que vale volver a intentar.
SIN_PRUEBA_REINTENTABLES = {255, 127, 75}
PAUSA_79_S = 1
TOPE_PAUSA_79_S = 60
PLAZO_79_MAX_S = 7200


def clave_registro(registro):
    return 'pao-jale-' + hashlib.sha256(os.fsencode(registro.resolve())).hexdigest()


def clave_iniciada(anterior, campo='clave'):
    clave = anterior.get(campo) if isinstance(anterior, dict) else None
    if isinstance(clave, str) and re.fullmatch(r'[A-Za-z0-9._-]{8,128}', clave):
        return clave


def guardar(ruta, valor):
    escribir(ruta, json.dumps(valor, sort_keys=True).encode())


def escribir(ruta, datos):
    temporal = ruta.with_suffix('.tmp')
    with temporal.open('wb') as archivo:
        archivo.write(datos)
        archivo.flush()
        os.fsync(archivo.fileno())
    os.replace(str(temporal), str(ruta))
    descriptor = os.open(str(ruta.parent), os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def par_unico(lineas):
    ids = [l[9:] for l in lineas if l.startswith('PUEUE_ID=')]
    refs = [l[10:] for l in lineas if l.startswith('PUEUE_REF=')]
    if (len(ids) != 1 or len(refs) != 1 or not re.fullmatch('[0-9]+', ids[0])
            or not re.fullmatch('job-[A-Za-z0-9]{8}', refs[0])):
        return None
    i = lineas.index('PUEUE_ID=' + ids[0])
    if lineas[i+1:i+2] == ['PUEUE_REF=' + refs[0]]:
        return ids[0], refs[0]


def tope_confirmado(rapida, primera, sha, modo, filtros):
    if (rapida[-9:-5] != ['PUEUE_RECEIPT=1', 'PUEUE_STATE=Done', 'PUEUE_EXIT=124', 'PUEUE_CORTE=tope']
            or rapida[-5] not in ('PUEUE_LIMITE_S=600', 'PUEUE_LIMITE_S=600.0')
            or rapida[-4:] != ['PUEUE_GRUPO=rapidas', 'PUEUE_CANCEL_ORIGIN=',
                               'PUEUE_CANCEL_ACCEPTED_AT=', 'PUEUE_CANCEL_METADATA_ERROR=']):
        return False
    cuerpo = rapida[:-9]
    if cuerpo and cuerpo[-1].startswith('PUEUE_EXECUTION='):
        cuerpo.pop()
    anuncio = 'Pueue: tarea ' + primera[0]
    inicio = rapida.index('PUEUE_REF=' + primera[1]) + 1
    if (cuerpo[-1:] != [anuncio + ' fallida'] or anuncio + ' estado=Done' not in cuerpo[inicio:-1]
            or any(l.startswith(('PUEUE_', 'RECIBO')) and
                   not l.startswith(('PUEUE_ID=', 'PUEUE_REF=', 'PUEUE_REENGANCHE=')) for l in cuerpo)):
        return False
    # Al recibir TERM la carga puede imprimir su propio 143 antes del 124
    # del supervisor. Sólo ese cierre sin recibo pertenece al tramo cortado.
    resumen = [l for l in cuerpo if l.startswith(('RESULT ', 'EXIT='))]
    if not resumen:
        return True
    if len(resumen) != 2 or resumen[1] != 'EXIT=143' or cuerpo.index(resumen[0])+1 != cuerpo.index(resumen[1]):
        return False
    campos = resumen[0].split()[1:]
    datos = dict(c.partition('=')[::2] for c in campos)
    return (len(datos) == len(campos) and datos.get('exit') == '143'
            and datos.get('requested') == datos.get('ref') == sha and datos.get('executed') in (sha, '-')
            and (modo is None or datos.get('mode') == modo)
            and (filtros is None or datos.get('filters') == ','.join(filtros)))


def tramo_final(lineas, commit=None, modo=None, filtros=None):
    """Aísla la normal sólo tras un tope confirmado y una segunda publicación vinculada."""
    marcas = [i for i, l in enumerate(lineas) if l.startswith('REMOTE_RUN_RELEVO:')]
    if not marcas:
        return None if any(l.startswith(('PUEUE_CORTE=tope', 'CARRIL_RAPIDO_EXCEDIDO:')) for l in lineas) else lineas
    if len(marcas) != 1:
        return None
    i = marcas[0]
    enlace = re.fullmatch(r'REMOTE_RUN_RELEVO: tope de rapidas \(10 min\); reencolo en normal sobre ([0-9a-f]{40})',
                          lineas[i])
    if not enlace or commit is not None and enlace[1] != commit:
        return None
    rapida, normal = lineas[:i], lineas[i+1:]
    primera, segunda = par_unico(rapida), par_unico(normal)
    if not primera or not segunda or primera[0] == segunda[0] or primera[1] == segunda[1]:
        return None
    sha = enlace[1]
    cabeceras = []
    for tramo, (tarea, _), carril in ((rapida, primera, 'rapido'), (normal, segunda, 'normal')):
        alta = tramo.index('PUEUE_ID=' + tarea)
        refs = [l for l in tramo if l.startswith('ref=')]
        if (len(refs) != 1 or refs[0] not in tramo[:alta] or
                not re.fullmatch(f'ref={sha} sha={sha} script=[0-9a-f]{{12}}', refs[0]) or
                any(l.startswith('PUEUE_REENGANCHE=') and l != 'PUEUE_REENGANCHE=' + tarea for l in tramo) or
                any(l.startswith('carril=') and l != 'carril=' + carril for l in tramo) or
                any(l.startswith('Pueue: tarea ') and not l.startswith('Pueue: tarea ' + tarea + ' ')
                    for l in tramo if ' estado=Done' in l or l.endswith(' fallida'))):
            return None
        cabeceras.append(refs[0])
    if cabeceras[0] != cabeceras[1] or any(l.startswith('PUEUE_CORTE=tope') for l in normal):
        return None
    if tope_confirmado(rapida, primera, sha, modo, filtros):
        return normal


def publicacion(lineas):
    return par_unico(tramo_final(lineas) or [])


def pie(lineas):
    """Campos finales obligatorios de pueue_poll para Done sin corte ni cancelación."""
    if lineas[-6:] != ['PUEUE_CORTE=', 'PUEUE_LIMITE_S=', 'PUEUE_GRUPO=', 'PUEUE_CANCEL_ORIGIN=',
                       'PUEUE_CANCEL_ACCEPTED_AT=', 'PUEUE_CANCEL_METADATA_ERROR=']:
        return None
    if lineas[-8:-7] != ['PUEUE_STATE=Done'] or not re.fullmatch('PUEUE_EXIT=[0-9]{1,3}', lineas[-7]):
        return None
    return int(lineas[-7].split('=')[1])


def cancelacion_acreditada(lineas):
    """Pueue confirmó que la carga cancelada terminó: no queda corrida viva ni veredicto."""
    return (lineas[-10:-3] == ['PUEUE_CORTE=', 'PUEUE_LIMITE_S=', 'PUEUE_GRUPO=', 'PUEUE_STATE=Done',
                               'PUEUE_EXIT=130', 'PUEUE_CANCELLED=1', 'PUEUE_RECEIPT=1'] and
            [l.partition('=')[0] for l in lineas[-3:]] == [
                'PUEUE_CANCEL_ORIGIN', 'PUEUE_CANCEL_ACCEPTED_AT', 'PUEUE_CANCEL_METADATA_ERROR'])


def consulta_desk(argv, intencion):
    if not intencion['desktop'] or not intencion['runner']:
        return None
    texto = Path(argv[3]).read_text(errors='replace')
    lineas = texto.splitlines()
    if not texto.endswith('\n') and lineas and lineas[-1].startswith('PUEUE_REF='):
        return None
    tramo = tramo_final(lineas, argv[5], argv[4], argv[6:])
    par = par_unico(tramo or [])
    if not par:
        return None
    i = lineas.index('PUEUE_ID=' + par[0])
    refs = [l for l in tramo[:tramo.index('PUEUE_ID=' + par[0])] if l.startswith('ref=')]
    if len(refs) == 1 and (' sha=' + argv[5] + ' script=') in refs[0]:
        return par, lineas[:i+2]
    return None


def consultar(registro, argv, intencion, entorno, salida):
    """Consulta interna de run-suite.sh. Nunca invocar run-remote para recuperar Desk."""
    vinculada = consulta_desk(argv, intencion)
    if not vinculada or destino(argv, json.loads((registro / 'entorno.json').read_text()),
                                intencion['clave']) != intencion:
        return 75
    tarea, cabecera = vinculada
    runner = Path(argv[1]).with_name('run-suite.sh').read_bytes()
    if hashlib.sha256(runner).hexdigest() != intencion['runner']:
        return 75
    orden = 'set -- --pueue-poll %s %s\n' % tarea
    respuesta = subprocess.run([intencion['ssh'], '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                                '--', intencion['desktop'], 'wsl -d Ubuntu -- timeout 30s bash -s'],
                               input=orden.encode() + runner, stdout=subprocess.PIPE, stderr=salida,
                               env=entorno, timeout=50)
    if respuesta.returncode:
        return respuesta.returncode if respuesta.returncode in SALIDAS_TRANSPORTE | {64} else 75
    lineas = respuesta.stdout.decode(errors='replace').splitlines()
    # El 75 deja el lote en espera; el log con la cancelación autoriza la clave nueva.
    codigo = 75 if cancelacion_acreditada(lineas) else pie(lineas)
    if codigo is None or codigo > 255 or not respuesta.stdout.endswith(b'\n'):
        return 75
    # Conserva el encabezado que liga el resultado al intento, nunca el log incompleto.
    cabecera.append('Pueue: tarea ' + tarea[0] + ' estado=Done')
    log = Path(argv[3])
    temporal = registro / 'consulta.tmp'
    with temporal.open('wb') as f:
        f.write(('\n'.join(cabecera) + '\n').encode() + respuesta.stdout)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporal, log)
    return codigo


def identidad_boat(argv, variables):
    identidad = dict(owner='pao-tren', mode=argv[4], sha=argv[5], filters=argv[6:],
                     repetition=variables['SEN_RUN_ID'])
    cuerpo = json.dumps(identidad, sort_keys=True, separators=(',', ':'))
    return identidad, 'jale-' + hashlib.sha256(cuerpo.encode()).hexdigest()[:40]


def estado_boat(registro, argv, variables, raiz):
    """Lee el estado del dueño, ligado al cuerpo completo de esta corrida."""
    identidad, corrida = identidad_boat(argv, variables)
    carpeta = Path(raiz) / 'runs' / corrida
    peticion = json.loads((carpeta / 'request.json').read_text())
    if (variables['SEN_RUN_OWNER'] != identidad['owner'] or variables.get('SEN_E2E_FRAGMENTO')
            or any(peticion[k] != v for k, v in identidad.items()) or 'fragmento' in peticion):
        return None
    if peticion['environment'] != {'TURBO_FORCE': 'true'} or not peticion['runner_revision']:
        return None
    documento = carpeta / 'state.json'
    estado = json.loads(documento.read_text()) if documento.exists() else {'phase': 'new'}
    fase = estado['phase']
    if fase == 'desk':
        lineas = Path(argv[3]).read_text(errors='replace').splitlines()
        if any(l.startswith('HOST=desktop fallback=') and
               l.endswith(' run_id=' + corrida) for l in lineas):
            return 'desk'
        return None
    pendiente = registro / 'corrida.log.boat-pendiente'
    if pendiente.exists():
        valor = json.loads(pendiente.read_text())
        if valor['run_id'] != corrida or valor['status'] != 'pending':
            return None
        if fase == 'desconocida' and estado.get('cause') and estado.get('en'):
            return 'terminal'
        if (fase == 'new' and valor['cause'].startswith('capacidad-agotada: ')
                and not any((carpeta / f).exists() for f in ('vm.json', 'arriendo.json', 'receipt.json',
                                                            'result.json', 'desktop.log'))):
            return 'sin-despacho'
    if fase == 'dispatched':
        recibo = carpeta / 'receipt.json'
        if recibo.is_file():
            prueba = json.loads(recibo.read_text())
            huella = hashlib.sha256(json.dumps(peticion, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            if prueba.get('run_id') != corrida or prueba.get('digest') != huella:
                return None
            if prueba.get('phase') == 'interrupted' and prueba.get('dispatched') is True:
                return 'terminal'
        if (carpeta / 'vm.json').is_file() and json.loads((carpeta / 'vm.json').read_text()).get('id'):
            return 'consulta'
    return None


def destino(argv, variables, clave):
    raiz = os.environ.get('SEN_BOAT_STATE', str(Path.home() / '.local/state/jale/boat'))
    runner = Path(argv[1]).with_name('run-suite.sh')
    return dict(args=argv[2:], clave=clave, raiz=str(Path(raiz).resolve()),
                desktop=os.environ.get('DESKTOP'), ssh=os.environ.get('SSH') or 'ssh',
                runner=hashlib.sha256(runner.read_bytes()).hexdigest() if runner.is_file() else None,
                launcher=hashlib.sha256(Path(argv[1]).read_bytes()).hexdigest() if argv[2] == 'boat' else None,
                entorno={k: v for k, v in variables.items() if k != 'SEN_BOAT_ESPERAR'})


def recuperacion(registro):
    try:
        argv = json.loads((registro / 'solicitud.json').read_text())
        variables = json.loads((registro / 'entorno.json').read_text())
        clave = clave_iniciada(json.loads((registro / 'iniciado.json').read_text()))
        intencion = json.loads((registro / 'destino.json').read_text())
        if not clave or destino(argv, variables, clave) != intencion:
            return None
        if argv[2] == 'boat':
            estado = estado_boat(registro, argv, variables, intencion['raiz'])
            if estado != 'desk':
                return estado
        elif argv[2] not in ('desktop', 'auto'):
            return None
        if consulta_desk(argv, intencion):
            return 'desk'
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None


def esperar_prueba(registro):
    guardar(registro / 'espera.json', 'Esperar un terminal del mismo intento y destino, sin volver a enviar')
    guardar(registro / 'codigo.json', 75)


def senal_cancelacion(registro, entorno):
    # En un destino que deduplica por clave, TERM sólo suelta la espera de una
    # tarea en ejecución (79) y la corrida sigue en el host. INT la cancela en
    # cualquier estado.
    return signal.SIGINT if plazo_reenganche(registro, entorno) is not None else signal.SIGTERM


def ejecutar(registro, argv, entorno, salida):
    pedido = registro / CANCELAR
    if pedido.exists():
        return 75
    # Sólo el coordinador que tiene el candado puede señalar a su propio hijo.
    # El tick no necesita conocer ni recuperar un PID.
    with subprocess.Popen(argv, env=entorno, stdout=salida, stderr=salida) as lanzador:
        while lanzador.poll() is None:
            if pedido.exists():
                senal = senal_cancelacion(registro, entorno)
                try:
                    lanzador.send_signal(senal)
                    acuse = 'senal-enviada' if lanzador.returncode is None else 'lanzador-terminado'
                except OSError as error:
                    acuse = type(error).__name__
                guardar(registro / ACUSE_CANCELACION, acuse)
                # bash descarta un INT que llega mientras espera a un hijo en primer plano
                # antes de instalar sus trampas; repetido, lo atiende la trampa.
                while senal == signal.SIGINT and lanzador.poll() is None:
                    try:
                        return lanzador.wait(REENVIO_INT_S)
                    except subprocess.TimeoutExpired:
                        lanzador.send_signal(senal)
                return lanzador.wait()
            time.sleep(SONDEO_CANCELACION_S)
        return lanzador.returncode


def plazo_reenganche(registro, entorno):
    """Segundos para reengancharse tras un 79; None si el destino no garantiza deduplicar."""
    try:
        datos = json.loads((registro / DEDUPLICA).read_text())
    except (OSError, ValueError):
        return None
    plazo = datos.get('plazo_79_s') if isinstance(datos, dict) else None
    # Sin la clave en el entorno del lanzador no hay con qué deduplicar.
    if type(plazo) is int and 0 <= plazo <= PLAZO_79_MAX_S and entorno.get('REMOTE_RUN_CLAVE'):
        return plazo


def leer_espera(ruta):
    try:
        espera = json.loads(ruta.read_text())
    except (OSError, ValueError):
        return None
    tarea = espera.get('tarea') if isinstance(espera, dict) else None
    if (isinstance(espera, dict) and type(espera.get('desde')) in (int, float)
            and type(espera.get('reenganches')) is int and espera['reenganches'] >= 0
            and type(espera.get('plazo_s')) is int and type(espera.get('vencida')) is bool
            and espera.get('estado') in ('pausa', 'relanzando', 'cerrada')
            and (espera.get('ultimo') is None or type(espera['ultimo']) is int)
            and isinstance(tarea, list) and len(tarea) == 2 and all(isinstance(t, str) for t in tarea)):
        return espera


def lineas_log(log):
    try:
        return Path(log).read_text(errors='replace').splitlines()
    except OSError:
        return None


def tarea_del_log(log, soltada=False):
    """La tarea (PUEUE_ID, PUEUE_REF) publicada en el log; con soltada, sólo si Jale soltó su espera."""
    lineas = lineas_log(log)
    if lineas is None or soltada and ESPERA_SOLTADA not in lineas:
        return None
    return publicacion(lineas)


def huella(log):
    """Identidad del archivo: el contenido de dos 79 seguidos puede repetirse byte a byte."""
    try:
        estado = os.stat(log)
    except OSError:
        return None
    return estado.st_ino, estado.st_size, estado.st_mtime_ns, estado.st_ctime_ns


def tarea_reenganchada(lineas, tarea):
    """La tarea vigente de un log que run-suite.sh reenganchó a `tarea`, o None.

    El reenganche imprime PUEUE_REENGANCHE=<id> tras publicar la tarea registrada. Si esa tarea
    pasa el tope de rápidas, run-remote.sh la releva al carril normal y la vigente es la del relevo.
    """
    vigente = publicacion(lineas)
    if vigente is None:
        return None
    marca = 'PUEUE_REENGANCHE=' + tarea[0]
    if vigente == tarea:
        return tarea if marca in lineas else None
    relevos = [i for i, l in enumerate(lineas) if l.startswith('REMOTE_RUN_RELEVO:')]
    rapida = lineas[:relevos[0]] if relevos else []
    return vigente if par_unico(rapida) == tarea and marca in rapida else None


def restaurar_respaldo(registro, log, tarea, prefijo):
    """Aparta el log de un relanzamiento que no deja ninguna tarea viva a la vista y repone el del 79.

    Conserva el que sigue publicando la tarea, el que prueba su reenganche aunque haya relevado a
    otra y el que soltó la espera de otra tarea, que sigue viva.
    """
    lineas = lineas_log(log)
    if lineas is not None and (publicacion(lineas) == tarea or tarea_reenganchada(lineas, tarea) or
                               ESPERA_SOLTADA in lineas and publicacion(lineas)):
        return
    log = Path(log)
    if log.exists():
        n = 1
        while (registro / ('%s-%d.log' % (prefijo, n))).exists():
            n += 1
        os.replace(str(log), str(registro / ('%s-%d.log' % (prefijo, n))))
    escribir(log, (registro / RESPALDO_79).read_bytes())


def reenganchar(registro, argv, entorno, salida, plazo):
    """Tras un 79 vuelve a lanzar el mismo argv con la misma clave hasta un terminal o el plazo.

    Cierra con la salida de un relanzamiento que reescribió el log y prueba el reenganche a la
    tarea de la ventana, o al relevo de esa tarea, y con un 130 de una cancelación confirmada.
    Devuelve 79 si venció el plazo, si se pidió cancelar sin confirmación o si un relanzamiento
    sin prueba no admite reintento.
    """
    ruta = registro / ESPERA_79
    log = Path(argv[3])
    if ruta.exists():
        espera = leer_espera(ruta)
        # Una ventana ilegible o con un relanzamiento sin cerrar no se reabre.
        if espera is None or espera['estado'] != 'pausa':
            return SALIDA_ESPERA
    else:
        tarea = tarea_del_log(log, soltada=True)
        # Un 79 sin espera soltada ni tarea publicada no prueba que la tarea siga viva.
        if tarea is None:
            return SALIDA_ESPERA
        escribir(registro / RESPALDO_79, log.read_bytes())
        espera = dict(desde=time.time(), reenganches=0, plazo_s=plazo, vencida=False,
                      estado='pausa', ultimo=SALIDA_ESPERA, tarea=list(tarea))
        guardar(ruta, espera)
    tarea = tuple(espera['tarea'])
    pedido = registro / CANCELAR
    while not espera['vencida']:
        limite = time.monotonic() + min(TOPE_PAUSA_79_S, PAUSA_79_S * 2 ** min(espera['reenganches'], 6))
        while time.monotonic() < limite and not pedido.exists():
            time.sleep(SONDEO_CANCELACION_S)
        if pedido.exists():
            # La corrida sigue en el host y ninguna señal la alcanza desde aquí.
            guardar(registro / ACUSE_CANCELACION, 'espera-soltada')
            return SALIDA_ESPERA
        if time.time() >= espera['desde'] + espera['plazo_s']:
            espera = dict(espera, vencida=True)
            guardar(ruta, espera)
            continue
        espera = dict(espera, reenganches=espera['reenganches'] + 1, estado='relanzando')
        guardar(ruta, espera)
        # Un lanzador desfasado sale 64 sin abrir el log.
        antes = huella(log)
        codigo = ejecutar(registro, argv, entorno, salida)
        vigente = tarea_reenganchada(lineas_log(log) or [], tarea) if huella(log) != antes else None
        if vigente is not None and codigo != SALIDA_ESPERA:
            guardar(ruta, dict(espera, estado='cerrada', ultimo=codigo, tarea=list(vigente)))
            return codigo
        if vigente is not None:
            # Otro 79 reenganchado: su log y su tarea, quizá la de un relevo, son la referencia.
            escribir(registro / RESPALDO_79, log.read_bytes())
            tarea = vigente
        else:
            # 64 de un lanzador desfasado, transporte o 75 sin ID: nada liga la salida a la
            # tarea, que puede seguir viva. El log del 79 conserva su recuperación.
            restaurar_respaldo(registro, log, tarea, 'reenganche')
            if pedido.exists() and codigo == CANCELADA:
                # El INT llegó durante el envío por clave: cancel_launcher tomó el ID del envío y
                # confirmó la cancelación. Con 75 no la confirmó y la tarea puede seguir viva.
                guardar(ruta, dict(espera, estado='cerrada', ultimo=codigo))
                return codigo
        vencida = vigente is None and codigo not in SIN_PRUEBA_REINTENTABLES
        espera = dict(espera, estado='pausa', ultimo=codigo, vencida=vencida, tarea=list(tarea))
        guardar(ruta, espera)
        if pedido.exists():
            guardar(registro / ACUSE_CANCELACION, 'espera-soltada')
            return SALIDA_ESPERA
    return SALIDA_ESPERA


def modo_reanudado(registro, argv, variables, clave, plazo):
    """Al reanudar, sigue la ventana del 79 sólo si quedó en pausa y el destino no cambió."""
    ruta = registro / ESPERA_79
    if not ruta.exists():
        return recuperacion(registro)
    espera = leer_espera(ruta)
    try:
        mismo = destino(argv, variables, clave) == json.loads((registro / 'destino.json').read_text())
    except (OSError, ValueError):
        mismo = False
    if plazo is not None and espera is not None and espera['estado'] == 'pausa' and mismo:
        return 'espera-79'
    # Un relanzamiento cortado pudo truncar el log: la recuperación lee el del 79.
    try:
        respaldo = registro / RESPALDO_79
        tarea = tuple(espera['tarea']) if espera is not None else tarea_del_log(respaldo)
        if tarea is not None and respaldo.exists():
            restaurar_respaldo(registro, argv[3], tarea, 'reenganche-cortado')
    except OSError:
        pass
    return recuperacion(registro)


def coordinar(registro, descriptor=None):
    with (os.fdopen(descriptor, 'a') if descriptor is not None else
          (registro / 'candado').open('a')) as candado:
        if descriptor is None:
            fcntl.flock(candado, fcntl.LOCK_EX)
        if (registro / 'codigo.json').exists():
            return
        if (registro / CANCELAR).exists():
            guardar(registro / 'codigo.json', 75)
            return
        entorno_guardado = registro / 'entorno.json'
        variables = json.loads(entorno_guardado.read_text()) if entorno_guardado.exists() else {}
        iniciado = registro / 'iniciado.json'
        argv = json.loads((registro / 'solicitud.json').read_text())
        modo = None
        reanudado = iniciado.exists()
        if reanudado:
            clave = clave_iniciada(json.loads(iniciado.read_text()))
        else:
            clave = variables.get('SEN_RUN_ID') or clave_registro(registro)
            guardar(registro / 'destino.json', destino(argv, variables, clave))
            guardar(iniciado, {'clave': clave})
        entorno = dict(os.environ, REMOTE_RUN_CLAVE=clave)
        for nombre, valor in variables.items():
            if valor is None:
                entorno.pop(nombre, None)
            else:
                entorno[nombre] = valor
        plazo = plazo_reenganche(registro, entorno)
        if reanudado:
            # Tras un 79 en un destino que deduplica, reengancharse no vuelve a enviar.
            modo = modo_reanudado(registro, argv, variables, clave, plazo)
            if modo not in ('consulta', 'sin-despacho', 'desk', 'espera-79'):
                esperar_prueba(registro)
                return
        try:
            with (registro / 'coordinador.log').open('a') as salida:
                for _ in range(INTENTOS_TRANSPORTE):
                    if modo == 'desk':
                        intencion = json.loads((registro / 'destino.json').read_text())
                        codigo = consultar(registro, argv, intencion, entorno, salida)
                    else:
                        codigo = (SALIDA_ESPERA if modo == 'espera-79'
                                  else ejecutar(registro, argv, entorno, salida))
                        if codigo == SALIDA_ESPERA and plazo is not None:
                            codigo = reenganchar(registro, argv, entorno, salida, plazo)
                    if codigo not in SALIDAS_TRANSPORTE or (registro / CANCELAR).exists():
                        break
                    modo = recuperacion(registro)
                    if modo not in ('consulta', 'desk'):
                        guardar(registro / 'espera.json', 'Esperar un terminal del mismo intento y destino, sin volver a enviar')
                        break
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            codigo = 75 if modo == 'desk' else None
        guardar(registro / 'codigo.json', codigo)


if __name__ == '__main__':
    coordinar(Path(sys.argv[-1]), int(sys.argv[1]) if len(sys.argv) == 3 else None)
