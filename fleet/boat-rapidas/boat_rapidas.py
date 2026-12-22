"""Interruptor de las pruebas rápidas en Boat y lanzador de las dirigidas de Hasito."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

REPOS = ('hasito', 'mitote')
SENALES = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
RAPIDAS = ('dirigida-', 'repro-', 'diag-')
ESPERA_S = '240'
# Error del recibo cuando alguien cortó sólo a run.py con SIGINT.
INTERRUMPIDA = 'espera Boat interrumpida'
USO = '''Uso:
  boat-rapidas encender|apagar|estado [hasito|mitote]
  boat-rapidas --worktree RUTA --etiqueta dirigida-… [opciones de scripts/mini/run.sh]'''


def archivo(repo):
    base = os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config'
    return Path(base) / f'{repo}-pruebas' / 'boat'


def encendido(repo):
    try:
        return archivo(repo).read_text().strip() == '1'
    except (OSError, UnicodeError):
        return False


def cambiar(repo, valor):
    destino = archivo(repo)
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporal = destino.with_name(f'.boat.{os.getpid()}')
    temporal.write_text(valor + '\n')
    os.replace(temporal, destino)


def interruptor(accion, repos):
    for repo in repos:
        if accion != 'estado':
            cambiar(repo, '1' if accion == 'encender' else '0')
        print(f'{repo}\t{"encendido" if encendido(repo) else "apagado"}')
    return 0


def opciones(argumentos):
    """Separa lo que decide el lanzador; el resto pasa intacto a run.sh."""
    parser = argparse.ArgumentParser(prog='boat-rapidas', usage=USO, allow_abbrev=False)
    fijas = ('worktree', 'etiqueta', 'evidencia')
    for opcion in fijas:
        parser.add_argument('--' + opcion, required=True)
    parser.add_argument('--entorno', choices=('auto', 'boat', 'desk', 'mini'), default='auto')
    propias, resto = parser.parse_known_args(argumentos)
    for palabra in resto:
        # run.sh sí admite abreviaturas: una llegaría después y cambiaría el host elegido aquí.
        nombre = palabra.split('=')[0]
        if len(nombre) > 2 and any(('--' + opcion).startswith(nombre) for opcion in (*fijas, 'entorno')):
            parser.error(f'escribe completa la opción {nombre}')
    return propias, resto + [f'--{opcion}={getattr(propias, opcion)}' for opcion in fijas]


def intentar(orden, entorno):
    """Corre el intento en Boat. Devuelve (código, líneas de stdout, si llegó una señal)."""
    recibida = []
    proceso = None

    def reenviar(numero, _marco):
        recibida.append(numero)
        if proceso is not None and proceso.poll() is None:
            proceso.send_signal(numero)

    anteriores = {n: signal.signal(n, reenviar) for n in SENALES}
    try:
        proceso = subprocess.Popen(orden, env=entorno, stdout=subprocess.PIPE, text=True)
        if recibida:
            proceso.send_signal(recibida[0])
        lineas = []
        with proceso.stdout:
            for linea in proceso.stdout:
                # La carpeta se anuncia ya, por si alguien corta la espera y debe reanudar.
                print(linea, end='', file=sys.stderr, flush=True)
                lineas.append(linea)
        codigo = proceso.wait()
    finally:
        # Con las señales retenidas no hay hueco: o quedó anotada, o la recibe el manejador anterior.
        signal.pthread_sigmask(signal.SIG_BLOCK, SENALES)
        for numero, anterior in anteriores.items():
            signal.signal(numero, anterior)
        cortada = bool(recibida)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, SENALES)
    return codigo, lineas, cortada


def rechazada(codigo, lineas):
    """¿Consta que Boat no arrancó nada? Devuelve (sí o no, carpeta, motivo).

    run.sh imprime la carpeta antes de pedir lugar: sin carpeta no hubo intento. Con ella, un
    rechazo limpio sale con 75 y un recibo sin ID ni orden para reanudar. Lo demás es ambiguo.
    """
    if not lineas:
        return codigo in (2, 75), None, 'el lanzador de esta rama no admite Boat'
    carpeta = Path(lineas[0].rstrip('\n'))
    try:
        recibo = json.loads((carpeta / 'recibo.json').read_text())
        limpio = (codigo == 75 and recibo['run_id'] is None and recibo['evidencia_completa'] is False
                  and 'resume_command' not in recibo and recibo.get('error') != INTERRUMPIDA)
        return limpio, carpeta, recibo.get('error') or 'sin motivo'
    except (OSError, ValueError, KeyError, TypeError):
        return False, carpeta, 'recibo ilegible'


def lanzar(argumentos):
    propias, resto = opciones(argumentos)
    run = ['bash', str(Path(propias.worktree) / 'scripts/mini/run.sh')]
    respaldo = 'auto' if propias.entorno == 'boat' else propias.entorno
    entorno = dict(os.environ)
    if entorno.get('REMOTE_RUN_HOST') == 'boat':
        del entorno['REMOTE_RUN_HOST']
    if propias.entorno in ('auto', 'boat') and encendido('hasito') and propias.etiqueta.startswith(RAPIDAS):
        en_boat = {k: v for k, v in entorno.items() if k != 'REMOTE_RUN_HOST'}
        en_boat.setdefault('SEN_BOAT_ESPERAR', ESPERA_S)
        codigo, lineas, cortada = intentar([*run, '--entorno', 'boat', *resto], en_boat)
        limpia, carpeta, motivo = rechazada(codigo, lineas)
        if cortada or not limpia:
            sys.stdout.writelines(lineas)
            return codigo if codigo >= 0 else 128 - codigo
        if carpeta is not None:
            # verificar.py lee <evidencia>/*/recibo.json y espera uno solo.
            aparte = carpeta.parent / 'boat-rechazos'
            aparte.mkdir(exist_ok=True)
            carpeta.rename(aparte / carpeta.name)
        print(f'boat-rapidas: Boat no la tomó ({motivo}); sigue en {respaldo}', file=sys.stderr, flush=True)
    orden = [*run, '--entorno', respaldo, *resto]
    sys.stdout.flush()
    os.execvpe(orden[0], orden, entorno)


def main(argumentos):
    if argumentos[:1] and argumentos[0] in ('encender', 'apagar', 'estado'):
        repos = argumentos[1:] or REPOS
        if len(repos) <= len(REPOS) and set(repos) <= set(REPOS):
            return interruptor(argumentos[0], repos)
    elif argumentos[:1] and argumentos[0].startswith('--') and argumentos[0] != '--help':
        return lanzar(argumentos)
    print(USO, file=sys.stderr)
    return 0 if argumentos == ['--help'] else 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
