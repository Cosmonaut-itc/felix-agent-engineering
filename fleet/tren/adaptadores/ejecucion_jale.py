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


def clave_registro(registro):
    return 'pao-jale-' + hashlib.sha256(os.fsencode(registro.resolve())).hexdigest()


def clave_iniciada(anterior, campo='clave'):
    clave = anterior.get(campo) if isinstance(anterior, dict) else None
    if isinstance(clave, str) and re.fullmatch(r'[A-Za-z0-9._-]{8,128}', clave):
        return clave


def guardar(ruta, valor):
    temporal = ruta.with_suffix('.tmp')
    with temporal.open('w', encoding='utf-8') as archivo:
        json.dump(valor, archivo, sort_keys=True)
        archivo.flush()
        os.fsync(archivo.fileno())
    os.replace(str(temporal), str(ruta))
    descriptor = os.open(str(ruta.parent), os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def publicacion(lineas):
    """El productor emite el par sólo después del fsync del registro por clave."""
    ids = [i for i, linea in enumerate(lineas) if linea.startswith('PUEUE_ID=')]
    if len(ids) != 1:
        return False
    i = ids[0]
    return (i + 1 < len(lineas) and bool(re.fullmatch(r'PUEUE_ID=[0-9]+', lineas[i]))
            and bool(re.fullmatch(r'PUEUE_REF=job-[A-Za-z0-9]{8}', lineas[i + 1])))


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
    estado = json.loads((carpeta / 'state.json').read_text())
    fase = estado['phase']
    if (carpeta / 'result.json').is_file():
        return 'consulta'
    if fase == 'desk':
        lineas = Path(argv[3]).read_text(errors='replace').splitlines()
        if publicacion(lineas) and any(l.startswith('HOST=desktop fallback=') and
                                       l.endswith(' run_id=' + corrida) for l in lineas):
            return 'consulta'
        return None
    pendiente = registro / 'corrida.log.boat-pendiente'
    if pendiente.exists():
        valor = json.loads(pendiente.read_text())
        if valor['run_id'] != corrida or valor['status'] != 'pending':
            return None
        if fase == 'desconocida' and estado.get('cause') and estado.get('en'):
            return 'terminal'
        if fase == 'new' and valor['cause'].startswith('capacidad-agotada: '):
            return 'sin-despacho'
    if fase == 'dispatched':
        recibo = carpeta / 'receipt.json'
        if recibo.is_file():
            prueba = json.loads(recibo.read_text())
            if prueba.get('phase') == 'interrupted' and prueba.get('dispatched') is True:
                return 'terminal'
        if (carpeta / 'vm.json').is_file():
            return 'consulta'
    return None


def destino(argv, variables, clave):
    raiz = os.environ.get('SEN_BOAT_STATE', str(Path.home() / '.local/state/jale/boat'))
    return dict(args=argv[2:], clave=clave, raiz=str(Path(raiz).resolve()),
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
            return estado_boat(registro, argv, variables, intencion['raiz'])
        if argv[2] in ('desktop', 'auto') and publicacion(
                Path(argv[3]).read_text(errors='replace').splitlines()):
            return 'consulta'
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None


def esperar_prueba(registro):
    guardar(registro / 'espera.json', 'Conservar identidad hasta acreditar alta por clave o cierre')
    guardar(registro / 'codigo.json', 75)


def ejecutar(registro, argv, entorno, salida):
    pedido = registro / CANCELAR
    if pedido.exists():
        return 75
    # Sólo el coordinador que tiene el candado puede señalar a su propio hijo.
    # El tick no necesita conocer ni recuperar un PID.
    with subprocess.Popen(argv, env=entorno, stdout=salida, stderr=salida) as lanzador:
        while lanzador.poll() is None:
            if pedido.exists():
                try:
                    lanzador.send_signal(signal.SIGTERM)
                    acuse = 'senal-enviada' if lanzador.returncode is None else 'lanzador-terminado'
                except OSError as error:
                    acuse = type(error).__name__
                guardar(registro / ACUSE_CANCELACION, acuse)
                return lanzador.wait()
            time.sleep(SONDEO_CANCELACION_S)
        return lanzador.returncode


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
        if iniciado.exists():
            clave = clave_iniciada(json.loads(iniciado.read_text()))
            if recuperacion(registro) not in ('consulta', 'sin-despacho'):
                esperar_prueba(registro)
                return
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
        try:
            with (registro / 'coordinador.log').open('a') as salida:
                for _ in range(INTENTOS_TRANSPORTE):
                    codigo = ejecutar(registro, argv, entorno, salida)
                    if codigo not in SALIDAS_TRANSPORTE or (registro / CANCELAR).exists():
                        break
                    if recuperacion(registro) != 'consulta':
                        guardar(registro / 'espera.json', 'Falta acreditar alta por clave o cierre')
                        break
        except (OSError, subprocess.SubprocessError):
            codigo = None
        guardar(registro / 'codigo.json', codigo)


if __name__ == '__main__':
    coordinar(Path(sys.argv[-1]), int(sys.argv[1]) if len(sys.argv) == 3 else None)
