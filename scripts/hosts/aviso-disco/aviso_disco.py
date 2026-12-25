#!/usr/bin/python3
"""Avisa una vez en un hilo de T3 cuando a la Mini o al desk les queda poco disco.

En la Mini lee la medición de mini-vigilante. En el desk pregunta por ssh con df,
sólo si la configuración trae «desk». No borra nada.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aviso_t3  # noqa: E402  (instalar.sh lo copia junto a este archivo)

GIB = 1 << 30
AVISO = 20 * GIB
REARME = 25 * GIB
DESK_AVISO = 40 * GIB
DESK_REARME = 50 * GIB
DESK_CADA_S = 600
LECTURAS = 2
VIGENCIA_S = 300
VOLUMEN = '/System/Volumes/Data'
MUESTRA = Path.home() / '.local/state/pao/mini-vigilante/ultimo.json'
ESTADO = Path.home() / '.local/state/pao/aviso-disco/estado.json'
ESTADO_DESK = ESTADO.with_name('estado-desk.json')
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


def leer_desk(ruta):
    """(host, {nombre del disco: punto de montaje}), o None si la configuración no trae «desk»."""
    desk = json.loads(ruta.read_text(encoding='utf-8')).get('desk')
    if desk is None:
        return None
    try:
        host, discos = desk['host'], desk['discos']
        valido = host and not host.startswith('-') and discos and all(
            nombre and montaje.startswith('/') for nombre, montaje in discos.items())
    except (KeyError, TypeError, AttributeError):
        valido = False
    if not valido:
        raise ValueError(f'{ruta}: desk debe traer host y discos')
    return host, discos


def medir_desk(host, discos):
    """{nombre del disco: bytes libres}; ValueError si el desk no contesta por todos."""
    orden = 'df -B1 --output=avail,target ' + shlex.join(discos.values())
    try:
        salida = subprocess.run(['ssh', '-n', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', host, orden],
                                capture_output=True, text=True, timeout=40, check=True).stdout
        libres = {montaje: int(libre) for libre, montaje in
                  (linea.split(None, 1) for linea in salida.splitlines()[1:])}
        return {nombre: libres[montaje] for nombre, montaje in discos.items()}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        raise ValueError(f'desk: no pude leer el espacio libre ({type(error).__name__})') from None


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


def observar(estado, medicion, aviso=AVISO, rearme=REARME):
    """Cuenta lecturas bajas y abre o cierra el episodio.

    Una medición repetida no cuenta dos veces. Una inválida (None) corta la racha y conserva el episodio.
    """
    if medicion is None:
        estado['bajas'] = 0
        return
    ts, libre = medicion
    if libre >= rearme:
        estado.update(bajas=0, entrega=None)
    elif ts != estado.get('ts'):
        estado['bajas'] = estado.get('bajas', 0) + 1 if libre < aviso else 0
    estado['ts'] = ts
    if not estado.get('entrega') and estado.get('bajas', 0) >= LECTURAS:
        estado['entrega'] = dict(marca='aviso-disco ' + uuid.uuid4().hex[:12], desde=ts)


def texto(entrega, libre, disco='de la Mini', aviso=AVISO, rearme=REARME):
    return (f'Aviso automático del disco {disco}. No es respuesta ni autorización de Felix.\n\n'
            f'El espacio libre bajó de {aviso // GIB} GiB ({entrega["desde"]}). '
            f'Ahora quedan {libre / GIB:.1f} GiB. Este aviso no borra nada y no se repite hasta que '
            f'haya {rearme // GIB} GiB libres y vuelva a bajar.\n\n[{entrega["marca"]}]')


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


def entregar(estado, medicion, hilos, ahora, guarda, **disco):
    entrega = estado.get('entrega')
    if not entrega or entrega.get('estado') == 'entregado':
        return
    ts, libre = medicion
    aviso_t3.entregar(entrega, hilos, texto(entrega, libre, **disco), ahora, guarda)
    guarda()
    contesto = ', contestó una pregunta abierta' if entrega.get('contesto') else ''
    print(f'{ts} {disco.get("disco", "Mini")} {libre / GIB:.1f} GiB, aviso {entrega["estado"]}{contesto}')


def revisar_mini(hilos, ahora, seco):
    estado = leer_estado(ESTADO)
    try:
        medicion = leer_muestra(MUESTRA, ahora)
    except ValueError:
        observar(estado, None)
        if not seco:
            guardar(ESTADO, estado)
        raise
    observar(estado, medicion)
    if seco:
        print(json.dumps(dict(libre_gib=round(medicion[1] / GIB, 1), estado=estado), ensure_ascii=False))
        return
    guardar(ESTADO, estado)
    entregar(estado, medicion, hilos, ahora, lambda: guardar(ESTADO, estado))


def revisar_desk(desk, hilos, ahora, seco):
    """Una lectura cada DESK_CADA_S, o en cada pasada si hay un aviso sin entregar."""
    todo = leer_estado(ESTADO_DESK)
    discos = todo.setdefault('discos', {})
    pendiente = any(d.get('entrega') and d['entrega'].get('estado') != 'entregado' for d in discos.values())
    if not seco and not pendiente and 0 <= ahora - todo.get('leido', 0) < DESK_CADA_S:
        return
    todo['leido'] = ahora
    try:
        libres = medir_desk(*desk)
    except ValueError:
        for estado in discos.values():
            observar(estado, None)
        if not seco:
            guardar(ESTADO_DESK, todo)
        raise
    ts = datetime.fromtimestamp(ahora, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    for nombre, libre in libres.items():
        estado = discos.setdefault(nombre, {})
        observar(estado, (ts, libre), DESK_AVISO, DESK_REARME)
        if seco:
            print(json.dumps(dict(disco=nombre, libre_gib=round(libre / GIB, 1), estado=estado), ensure_ascii=False))
            continue
        guardar(ESTADO_DESK, todo)
        entregar(estado, (ts, libre), hilos, ahora, lambda: guardar(ESTADO_DESK, todo),
                 disco=f'{nombre} del desk', aviso=DESK_AVISO, rearme=DESK_REARME)


def revisar(desk, hilos, ahora, seco):
    """Un equipo que no se deja leer no impide revisar el otro."""
    codigo = 0
    for paso in [revisar_mini] + ([lambda *a: revisar_desk(desk, *a)] if desk else []):
        try:
            paso(hilos, ahora, seco)
        except ValueError as error:
            print(f'aviso-disco: {error}', file=sys.stderr)
            codigo = 2
    return codigo


def main(argv=None):
    opciones = argparse.ArgumentParser(description=__doc__)
    opciones.add_argument('--seco', action='store_true', help='dice qué haría, sin enviar ni guardar')
    seco = opciones.parse_args(argv).seco
    ahora = time.time()
    try:
        hilos, desk = leer_hilos(CONFIG), leer_desk(CONFIG)
    except ValueError as error:
        print(f'aviso-disco: {error}', file=sys.stderr)
        return 2
    if seco:
        return revisar(desk, hilos, ahora, seco)
    ESTADO.parent.mkdir(parents=True, exist_ok=True)
    with ESTADO.with_name('candado').open('a') as candado:
        try:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        return revisar(desk, hilos, ahora, seco)


if __name__ == '__main__':
    sys.exit(main())
