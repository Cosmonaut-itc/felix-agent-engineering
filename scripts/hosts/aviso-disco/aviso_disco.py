#!/usr/bin/python3
"""Avisa una vez en un hilo de T3 cuando a la Mini le queda poco disco.

Lee la medición de mini-vigilante; no mide el disco ni borra nada.
"""
import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aviso_t3  # noqa: E402  (instalar.sh lo copia junto a este archivo)

GIB = 1 << 30
AVISO = 20 * GIB
REARME = 25 * GIB
LECTURAS = 2
VIGENCIA_S = 300
VOLUMEN = '/System/Volumes/Data'
MUESTRA = Path.home() / '.local/state/pao/mini-vigilante/ultimo.json'
ESTADO = Path.home() / '.local/state/pao/aviso-disco/estado.json'
CONFIG = Path.home() / '.config/pao/aviso-disco.json'


def leer_hilos(ruta):
    try:
        hilos = json.loads(ruta.read_text(encoding='utf-8'))['hilos_t3']
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError(f'{ruta}: falta o no trae hilos_t3') from None
    if not isinstance(hilos, list) or not hilos or not all(
            isinstance(h, str) and h and h == h.strip() and not h.startswith('-') for h in hilos):
        raise ValueError(f'{ruta}: hilos_t3 debe ser una lista de identificadores de hilo')
    return hilos


def leer_muestra(ruta, ahora):
    """(ts, bytes libres) de la última medición; ValueError si no sirve o ya no es reciente."""
    try:
        muestra = json.loads(ruta.read_text(encoding='utf-8'))
        ts, libre = muestra['ts'], muestra['volumes'][VOLUMEN]['freeBytes']
        edad = ahora - datetime.fromisoformat(ts.replace('Z', '+00:00')).timestamp()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f'{ruta}: medición ausente o ilegible') from None
    if type(libre) is not int or libre < 0:
        raise ValueError(f'{ruta}: la medición no trae el espacio libre')
    if abs(edad) > VIGENCIA_S:
        raise ValueError(f'{ruta}: la medición tiene {int(edad)} s; revisa mini-vigilante')
    return ts, libre


def observar(estado, medicion):
    """Cuenta lecturas bajas y abre o cierra el episodio.

    Una medición repetida no cuenta dos veces. Una inválida (None) corta la racha y conserva el episodio.
    """
    if medicion is None:
        estado['bajas'] = 0
        return
    ts, libre = medicion
    if libre >= REARME:
        estado.update(bajas=0, entrega=None)
    elif ts != estado.get('ts'):
        estado['bajas'] = estado.get('bajas', 0) + 1 if libre < AVISO else 0
    estado['ts'] = ts
    if not estado.get('entrega') and estado.get('bajas', 0) >= LECTURAS:
        estado['entrega'] = dict(marca='aviso-disco ' + uuid.uuid4().hex[:12], desde=ts)


def texto(entrega, libre):
    return (f'Aviso automático del disco de la Mini. No es respuesta ni autorización de Felix.\n\n'
            f'El espacio libre bajó de {AVISO // GIB} GiB ({entrega["desde"]}). '
            f'Ahora quedan {libre / GIB:.1f} GiB. Este aviso no borra nada y no se repite hasta que '
            f'haya {REARME // GIB} GiB libres y vuelva a bajar.\n\n[{entrega["marca"]}]')


def leer_estado(ruta):
    try:
        estado = json.loads(ruta.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return estado if isinstance(estado, dict) else {}


def guardar(ruta, estado):
    temporal = ruta.with_suffix('.tmp')
    with temporal.open('w', encoding='utf-8') as salida:
        json.dump(estado, salida, ensure_ascii=False)
        salida.flush()
        os.fsync(salida.fileno())
    os.replace(temporal, ruta)


def main(argv=None):
    opciones = argparse.ArgumentParser(description=__doc__)
    opciones.add_argument('--seco', action='store_true', help='dice qué haría, sin enviar ni guardar')
    seco = opciones.parse_args(argv).seco
    ahora = time.time()
    try:
        hilos = leer_hilos(CONFIG)
    except ValueError as error:
        print(f'aviso-disco: {error}', file=sys.stderr)
        return 2
    try:
        medicion = leer_muestra(MUESTRA, ahora)
    except ValueError as error:
        print(f'aviso-disco: {error}', file=sys.stderr)
        medicion = None
    codigo = 0 if medicion else 2
    if seco:
        if not medicion:
            return codigo
        estado = leer_estado(ESTADO)
        observar(estado, medicion)
        libre = medicion[1]
        print(json.dumps(dict(libre_gib=round(libre / GIB, 1), estado=estado), ensure_ascii=False))
        return 0
    ESTADO.parent.mkdir(parents=True, exist_ok=True)
    with ESTADO.with_name('candado').open('a') as candado:
        try:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return codigo
        estado = leer_estado(ESTADO)
        observar(estado, medicion)
        guardar(ESTADO, estado)
        entrega = estado.get('entrega')
        if medicion and entrega and entrega.get('estado') != 'entregado':
            ts, libre = medicion
            aviso_t3.entregar(entrega, hilos, texto(entrega, libre), ahora, lambda: guardar(ESTADO, estado))
            guardar(ESTADO, estado)
            contesto = ', contestó una pregunta abierta' if entrega.get('contesto') else ''
            print(f'{ts} {libre / GIB:.1f} GiB, aviso {entrega["estado"]}{contesto}')
    return codigo


if __name__ == '__main__':
    sys.exit(main())
