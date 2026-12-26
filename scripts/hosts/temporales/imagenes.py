#!/usr/bin/env python3
"""Borra las imágenes de REPOS con más de 7 días que ningún contenedor usa. Ver README.md."""
import datetime
import json
import os
import subprocess
import sys
import time

REPOS = {'hasito-tool-origin-p', 'jale-r2-probe'}
DIAS = 7
PRESION_MAXIMA = 20
PS_S = 5
TOPE = 1 << 20
ESTADO = os.path.expanduser('~/.local/state/pao/imagenes')
PRESION = '/proc/pressure/io'


class Parar(Exception):
    """Docker no contesta o la máquina está apretada: la pasada termina."""


def docker(*argv, plazo=60):
    try:
        r = subprocess.run(['docker', *argv], capture_output=True, text=True, errors='replace', timeout=plazo)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Parar(f'docker {argv[0]}: {type(error).__name__}')
    return r.returncode, r.stdout, ' '.join(r.stderr.split())[-200:]


def anotar(accion, imagen='', motivo=''):
    ruta = ESTADO + '/registro.tsv'
    if os.path.exists(ruta) and os.path.getsize(ruta) > TOPE:
        with open(ruta, 'rb') as f:
            f.seek(-TOPE // 2, os.SEEK_END)
            cola = f.read().split(b'\n', 1)[-1]
        with open(ruta + '.nuevo', 'wb') as f:
            f.write(cola)
        os.replace(ruta + '.nuevo', ruta)
    with open(ruta, 'a') as f:
        f.write('\t'.join([time.strftime('%FT%TZ', time.gmtime()), accion, imagen, motivo]) + '\n')


def fecha(texto):
    # A segundos: Docker da nanosegundos.
    zona = '+00:00' if texto.endswith('Z') else texto[-6:]
    return datetime.datetime.fromisoformat(texto[:19] + zona).timestamp()


def usada_por(ident):
    """Contenedores, también detenidos, de una imagen. Es además la sonda de antes de cada borrado."""
    try:
        with open(PRESION) as f:
            presion = float(f.readline().split('avg10=')[1].split()[0])
    except (OSError, IndexError, ValueError) as error:
        raise Parar(f'presión de E/S ilegible: {error}')
    if presion > PRESION_MAXIMA:
        raise Parar(f'io some avg10 en {presion}')
    rc, salida, error = docker('ps', '-aq', '--no-trunc', '--filter', 'ancestor=' + ident, plazo=PS_S)
    if rc:
        raise Parar(f'docker ps salió {rc}: {error}')
    return salida.split()


def borrar(ident):
    """(acción, imagen, motivo), o None si todavía es reciente."""
    rc, salida, error = docker('image', 'inspect', ident)
    if rc:
        return 'saltada', ident, 'inspect: ' + error
    datos = json.loads(salida)[0]
    etiquetas = datos.get('RepoTags') or []
    nombre = ','.join(etiquetas) or ident
    repos = {e.rsplit(':', 1)[0] for e in etiquetas} | {d.split('@')[0] for d in datos.get('RepoDigests') or []}
    if len(repos) != 1 or not repos <= REPOS:
        return 'saltada', nombre, 'tiene otro nombre'
    fechas = [datos.get('Created'), (datos.get('Metadata') or {}).get('LastTagTime')]
    ultima = max((fecha(f) for f in fechas if f), default=0)
    if ultima <= 0:
        return 'saltada', nombre, 'sin fecha'
    if time.time() - ultima <= DIAS * 86400:
        return None
    if usada_por(ident):
        return 'saltada', nombre, 'la usa un contenedor'
    rc, _, error = docker('image', 'rm', ident, plazo=120)
    if rc:
        return 'saltada', nombre, 'Docker se negó: ' + error
    return 'borrada', nombre, ident


def pasada():
    rc, salida, error = docker('image', 'ls', '--no-trunc', '--format', '{{.Repository}} {{.ID}}')
    if rc:
        raise Parar(f'docker image ls salió {rc}: {error}')
    # Docker lista primero las más nuevas, así que las hijas se van antes que su base.
    ids = dict.fromkeys(i for repo, i in (linea.split() for linea in salida.splitlines()) if repo in REPOS)
    cuenta = dict(borrada=0, saltada=0, reciente=0)
    for ident in ids:
        if os.path.exists(ESTADO + '/apagado'):
            break
        resultado = borrar(ident)
        cuenta[resultado[0] if resultado else 'reciente'] += 1
        if resultado:
            anotar(*resultado)
    anotar('pasada', motivo='; '.join(f'{n} {que}s' for que, n in cuenta.items()))


def main():
    os.makedirs(ESTADO, exist_ok=True)
    if os.path.exists(ESTADO + '/apagado'):
        return 0
    try:
        pasada()
    except Parar as error:
        anotar('parada', motivo=str(error))
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
