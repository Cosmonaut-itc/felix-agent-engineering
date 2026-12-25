#!/usr/bin/env python3
"""Avisa en macOS de problemas en el rack de pruebas y en un workflow vigilado."""

from collections import Counter
from datetime import datetime
from decimal import Decimal
import fcntl
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Literal, NamedTuple, Optional
from urllib.parse import urlsplit
from urllib.request import urlopen


HOSTS = ('desk', 'mini')
MOTIVOS = ('manual', 'ambiguous')
ESTADOS_TAREA = ('Queued', 'Stashed', 'Locked', 'Running', 'Paused', 'Done')
ANTIGUEDAD_MAXIMA = 120  # El rack sondea cada 15 s y admite hasta 25 s por host.
ESQUEMA_ESTADO = 'pao-aviso-fila@1'
UMBRAL_MINUTOS = 30
GIB = 1024**3
DISCO_MINIMO_BYTES = 25 * GIB
EPISODIOS_REPETIBLES = {'disco': 'disco_bajo', 'interop': 'interop_caido',
                        'chequeo': 'chequeo_detenido', 'sin_consulta': 'chequeo_sin_consulta'}
RUTAS_GH = '/opt/homebrew/bin:/usr/local/bin'  # El PATH de un LaunchAgent no las trae.


class Aviso(NamedTuple):
    host: str
    grupo: Optional[str]
    mensaje: str
    tipo: Literal['fila', 'disco', 'interop', 'chequeo', 'sin_consulta'] = 'fila'


def grupos_con_fila(control, tareas, grupos):
    if (not isinstance(control, dict) or control.get('schema') != 'rack-host-result@1'
            or control.get('status') != 'ok'):
        raise ValueError('Control no disponible')
    razones = control['pause_reasons']
    if not isinstance(razones, dict) or not isinstance(tareas, list) or not isinstance(grupos, list):
        raise ValueError('Pausas, tareas o grupos inválidos')
    # Una razón guardada no cierra la fila si Pueue no llegó a pausar el grupo.
    pausados = set()
    for grupo in grupos:
        nombre, estado = grupo['name'], grupo['status']
        if not isinstance(nombre, str) or not isinstance(estado, str):
            raise ValueError('Grupo inválido')
        if estado == 'Paused':
            pausados.add(nombre)
    for grupo, motivos in razones.items():
        if (not isinstance(grupo, str) or not grupo.isprintable() or not isinstance(motivos, list)
                or any(not isinstance(motivo, str) for motivo in motivos)):
            raise ValueError('Pausa inválida')
    conteos = Counter()
    for tarea in tareas:
        grupo, estado = tarea['group'], tarea['state']
        if not isinstance(grupo, str) or estado not in ESTADOS_TAREA:
            raise ValueError('Tarea inválida')
        if estado == 'Queued':
            conteos[grupo] += 1
    return {grupo: (tuple(motivos), conteos[grupo]) for grupo, motivos in razones.items()
            if grupo in pausados and conteos[grupo] and any(motivo in motivos for motivo in MOTIVOS)}


def observar(documento, ahora):
    """Devuelve los grupos, el espacio libre de la Mini y el interop del desk."""
    lecturas, disco_mini, interop_desk = dict.fromkeys(HOSTS), None, None
    if not isinstance(documento, dict) or documento.get('schema') != 'rack@1':
        return lecturas, disco_mini, interop_desk
    hosts = documento.get('hosts')
    if not isinstance(hosts, list):
        return lecturas, disco_mini, interop_desk
    for host in HOSTS:
        filas = [fila for fila in hosts if isinstance(fila, dict) and fila.get('id') == host]
        if len(filas) != 1 or filas[0].get('fresh') is not True:
            continue
        try:
            foto = filas[0]['snapshot']
            tomada = foto['taken']
            if (foto['schema'] != 'rack-host@1' or foto['host'] != host
                    or type(tomada) not in (int, float) or not math.isfinite(tomada)
                    or abs(ahora - tomada) > ANTIGUEDAD_MAXIMA):
                continue
            if host == 'mini':
                disco = foto.get('disk')
                libre = disco.get('free') if isinstance(disco, dict) else None
                if type(libre) is int and libre >= 0:
                    disco_mini = libre
            if host == 'desk':
                interop = foto.get('wsl_interop')
                if isinstance(interop, dict) and type(interop.get('ok')) is bool:
                    desde = interop.get('desde')
                    interop_desk = interop['ok'], desde if isinstance(desde, str) else None
            if any(error['stage'] in ('control', 'pueue') for error in foto['errors']):
                continue
            lecturas[host] = grupos_con_fila(foto['control'], foto['tasks'], foto['groups'])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return lecturas, disco_mini, interop_desk


def episodio_nuevo(ahora):
    return {'inicio': ahora, 'avisado': False}


def vence(episodio, ahora, umbral):
    return ahora - episodio['inicio'] > umbral and not episodio['avisado']


def vence_repetible(episodio, ahora, umbral):
    ultimo = episodio['ultimo_aviso']
    return ultimo is None or ahora - ultimo >= umbral


def decidir_chequeo(anterior, chequeo, exito, ahora):
    """Devuelve episodios y avisos; `exito` es None sin consulta y 0 sin corridas exitosas."""
    umbral = chequeo['minutos'] * 60
    nombre = f'{chequeo["workflow"]} de {chequeo["repo"]}'
    detenido = anterior.get('chequeo_detenido')
    sin_consulta = anterior.get('chequeo_sin_consulta')
    avisos = []
    if exito is None:
        # No saber si corrió no cierra ni abre el episodio de detenido.
        sin_consulta = sin_consulta or {'inicio': ahora, 'ultimo_aviso': None}
        transcurrido = ahora - sin_consulta['inicio']
        if transcurrido >= umbral and vence_repetible(sin_consulta, ahora, umbral):
            mensaje = f'No pude consultar las corridas de {nombre} desde hace {transcurrido // 60} min.'
            avisos.append(Aviso('mini', None, mensaje, tipo='sin_consulta'))
    else:
        sin_consulta = None
        if ahora - exito <= umbral:
            detenido = None
        else:
            detenido = detenido or {'ultimo_aviso': None}
            if vence_repetible(detenido, ahora, umbral):
                edad = f'desde hace {(ahora - exito) // 60} min' if exito else 'registrada'
                mensaje = f'{nombre}: sin corrida exitosa {edad}.'
                avisos.append(Aviso('mini', None, mensaje, tipo='chequeo'))
    episodios = {'chequeo_detenido': detenido, 'chequeo_sin_consulta': sin_consulta}
    return {clave: episodio for clave, episodio in episodios.items() if episodio}, avisos


def decidir(estado, observacion, ahora, umbral, disco_minimo_bytes=DISCO_MINIMO_BYTES, chequeo=None):
    """Devuelve los episodios vigentes y los avisos pendientes de entrega."""
    lecturas, disco_mini, interop_desk = observacion
    siguiente, avisos = {}, []
    for host in HOSTS:
        anterior = estado.get(host, {})
        grupos = anterior.get('grupos', {})
        sin_lectura = anterior.get('sin_lectura')
        lectura = lecturas[host]
        if lectura is None:
            sin_lectura = sin_lectura or episodio_nuevo(ahora)
            siguiente[host] = dict(grupos=dict(grupos), sin_lectura=sin_lectura)
            if vence(sin_lectura, ahora, umbral):
                minutos = (ahora - sin_lectura['inicio']) // 60
                avisos.append(Aviso(host, None, f'No pude leer {host} desde hace {minutos} min.'))
            continue
        vigentes = {}
        for grupo, (motivos, cantidad) in lectura.items():
            episodio = grupos.get(grupo) or episodio_nuevo(ahora)
            vigentes[grupo] = episodio
            if vence(episodio, ahora, umbral):
                minutos = (ahora - episodio['inicio']) // 60
                razon = ', '.join(motivos)
                mensaje = f'{host}/{grupo} · {razon} · {minutos} min · {cantidad} en fila'
                avisos.append(Aviso(host, grupo, mensaje))
        siguiente[host] = dict(grupos=vigentes, sin_lectura=None)

    disco_bajo = estado.get('mini', {}).get('disco_bajo')
    if disco_mini is not None:
        if disco_mini < disco_minimo_bytes:
            disco_bajo = disco_bajo or {'ultimo_aviso': None}
            if vence_repetible(disco_bajo, ahora, umbral):
                libre_gib = Decimal(disco_mini) / GIB
                minimo_gib = Decimal(disco_minimo_bytes) / GIB
                mensaje = f'mini · disco bajo · {libre_gib:.2f} GiB libres · umbral {minimo_gib:.2f} GiB'
                avisos.append(Aviso('mini', None, mensaje, tipo='disco'))
        else:
            disco_bajo = None
    if disco_bajo is not None:
        siguiente['mini']['disco_bajo'] = disco_bajo

    anterior_desk = estado.get('desk', {})
    interop_caido = anterior_desk.get('interop_caido')
    if interop_desk is not None:
        ok, desde = interop_desk
        if ok:
            interop_caido = None
        else:
            interop_caido = interop_caido or {'ultimo_aviso': None}
            if vence_repetible(interop_caido, ahora, umbral):
                mensaje = (f'Desk: el interop base de WSL no responde desde {desde or "hora desconocida"}. '
                           'Las tareas de Pueue no pueden lanzar programas de Windows. '
                           'Remedio: reiniciar WSL con la cola vacía.')
                avisos.append(Aviso('desk', None, mensaje, tipo='interop'))
    if interop_desk is not None or 'interop_caido' in anterior_desk:
        siguiente['desk']['interop_caido'] = interop_caido

    if chequeo is not None:
        episodios, nuevos = decidir_chequeo(estado.get('mini', {}), *chequeo, ahora)
        siguiente['mini'].update(episodios)
        avisos.extend(nuevos)
    return siguiente, avisos


def episodio_valido(episodio):
    return (isinstance(episodio, dict) and type(episodio.get('inicio')) is int
            and episodio['inicio'] >= 0 and type(episodio.get('avisado')) is bool)


def cargar_estado(ruta):
    try:
        documento = json.loads(ruta.read_text(encoding='utf-8'))
        estado = documento['hosts']
        if documento['schema'] != ESQUEMA_ESTADO or not isinstance(estado, dict) or set(estado) != set(HOSTS):
            return {}
        for host in estado.values():
            sin_lectura, grupos = host['sin_lectura'], host['grupos']
            if (sin_lectura is not None and not episodio_valido(sin_lectura)
                    or not isinstance(grupos, dict) or any(not episodio_valido(e) for e in grupos.values())):
                return {}
        sin_consulta = estado['mini'].get('chequeo_sin_consulta')
        if sin_consulta is not None and (type(sin_consulta['inicio']) is not int or sin_consulta['inicio'] < 0):
            return {}
        for host, clave in (('mini', 'disco_bajo'), ('desk', 'interop_caido'),
                            ('mini', 'chequeo_detenido'), ('mini', 'chequeo_sin_consulta')):
            episodio = estado[host].get(clave)
            if episodio is not None:
                ultimo_aviso = episodio['ultimo_aviso']
                if ultimo_aviso is not None and (type(ultimo_aviso) is not int or ultimo_aviso < 0):
                    return {}
        return estado
    except (KeyError, TypeError, ValueError, FileNotFoundError):
        return {}


def guardar_estado(ruta, estado):
    temporal = ruta.with_suffix('.nuevo')
    fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as archivo:
        json.dump(dict(schema=ESQUEMA_ESTADO, hosts=estado), archivo)
        archivo.flush()
        os.fsync(archivo.fileno())
    temporal.replace(ruta)


def leer_rack(url):
    try:
        with urlopen(url, timeout=10) as respuesta:
            return json.load(respuesta)
    except (HTTPException, OSError, ValueError):
        return None


def chequeo_valido(chequeo):
    return (isinstance(chequeo, dict) and type(chequeo.get('minutos')) is int and chequeo['minutos'] > 0
            and isinstance(chequeo.get('repo'), str)
            and re.fullmatch(r'[\w.-]+/[\w.-]+', chequeo['repo']) is not None
            and isinstance(chequeo.get('workflow'), str)
            and re.fullmatch(r'[\w.-]+', chequeo['workflow']) is not None)


def ultima_exitosa(chequeo):
    """Devuelve la hora de la última corrida exitosa, 0 si no hay ninguna o None si no se pudo consultar."""
    ruta = f'repos/{chequeo["repo"]}/actions/workflows/{chequeo["workflow"]}/runs?status=success&per_page=1'
    entorno = dict(os.environ, PATH=f'{os.environ.get("PATH", os.defpath)}:{RUTAS_GH}')
    try:
        salida = subprocess.run(['gh', 'api', ruta], env=entorno, check=True, timeout=10,
                                stdin=subprocess.DEVNULL, capture_output=True).stdout
        corridas = json.loads(salida)['workflow_runs']
        if corridas == []:
            return 0
        # El python3 de macOS no admite la Z en fromisoformat.
        return int(datetime.fromisoformat(corridas[0]['updated_at'].replace('Z', '+00:00')).timestamp())
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None


def notificar(aviso):
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "Pueue"\nend run'
    subprocess.run(['/usr/bin/osascript', '-e', script, aviso.mensaje], check=True, timeout=10,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def pasada(directorio, url, umbral, disco_minimo_bytes=DISCO_MINIMO_BYTES, chequeo=None):
    directorio.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directorio / 'pasada.lock').open('a') as candado:
        try:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        ruta = directorio / 'estado.json'
        estado = cargar_estado(ruta)
        documento = leer_rack(url)
        ahora = int(time.time())
        consulta = None if chequeo is None else (chequeo, ultima_exitosa(chequeo))
        siguiente, avisos = decidir(estado, observar(documento, ahora), ahora, umbral,
                                    disco_minimo_bytes, consulta)
        if siguiente != estado:
            guardar_estado(ruta, siguiente)
        resultado = 0
        for aviso in avisos:
            try:
                notificar(aviso)
            except (OSError, subprocess.SubprocessError):
                print(f'Falló la notificación de {aviso.host}. Se reintentará.', file=sys.stderr)
                resultado = 1
                continue
            host = siguiente[aviso.host]
            if aviso.tipo in EPISODIOS_REPETIBLES:
                host[EPISODIOS_REPETIBLES[aviso.tipo]]['ultimo_aviso'] = int(time.time())
            else:
                episodio = host['sin_lectura'] if aviso.grupo is None else host['grupos'][aviso.grupo]
                episodio['avisado'] = True
            guardar_estado(ruta, siguiente)
        return resultado


def main():
    home = Path.home()
    try:
        config = json.loads((home / '.config/pao/aviso-fila-cerrada.json').read_text(encoding='utf-8'))
        url = config['rack_url']
        minutos = config.get('minutos', UMBRAL_MINUTOS)
        disco_minimo_bytes = config.get('disco_minimo_bytes', DISCO_MINIMO_BYTES)
        chequeo = config.get('chequeo')
        parsed = urlsplit(url)
        if (not isinstance(url, str) or parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.path != '/api/rack.json' or parsed.username is not None
                or type(minutos) is not int or minutos <= 0
                or type(disco_minimo_bytes) is not int or disco_minimo_bytes <= 0
                or ('chequeo' in config and not chequeo_valido(chequeo))):
            raise ValueError('Configuración inválida')
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        print('Revisa ~/.config/pao/aviso-fila-cerrada.json.', file=sys.stderr)
        return 2
    try:
        return pasada(home / '.local/state/pao/aviso-fila-cerrada', url, minutos * 60,
                      disco_minimo_bytes, chequeo)
    except OSError:
        print('No se pudo leer o guardar el estado local del vigía.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
