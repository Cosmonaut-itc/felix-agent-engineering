"""Interruptor de las pruebas rápidas en Boat y lanzador de las dirigidas de Hasito y Jale."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

REPOS = ('hasito', 'jale', 'mitote')
SENALES = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
RAPIDAS = ('dirigida-', 'repro-', 'diag-')
ESPERA_S = '240'
# Error del recibo cuando alguien cortó sólo a run.py con SIGINT.
INTERRUMPIDA = 'espera Boat interrumpida'
JALE_MODOS = ('api-unit', 'web-unit', 'contract', 'e2e')
# Ajustes que sólo entiende el desk de Jale: Boat no los lleva a la VM.
JALE_SOLO_DESK = ('REMOTE_RUN_', 'SIMULACION_AZAR_', 'E2E_WORKERS', 'CONTRACT_FAILURE_POLICY', 'CONTRACT_SHARDS')
# Causa que el lanzador de Jale escribe sólo cuando venció la espera sin despachar nada.
JALE_SIN_LUGAR = 'capacidad-agotada: '
USO = '''Uso:
  boat-rapidas encender|apagar|estado [hasito|jale|mitote]
  boat-rapidas --worktree RUTA --etiqueta dirigida-… [opciones de scripts/mini/run.sh]
  boat-rapidas jale [--worktree RUTA] LOG api-unit|web-unit|contract|e2e SHA FILTRO…'''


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


def intentar(orden, entorno, capturar=True):
    """Corre el intento en Boat. Devuelve (código, líneas de stdout si se captura, si llegó una señal)."""
    recibida = []
    proceso = None

    def reenviar(numero, _marco):
        recibida.append(numero)
        if proceso is not None and proceso.poll() is None:
            proceso.send_signal(numero)

    anteriores = {n: signal.signal(n, reenviar) for n in SENALES}
    try:
        proceso = subprocess.Popen(orden, env=entorno, stdout=subprocess.PIPE if capturar else None, text=True)
        if recibida:
            proceso.send_signal(recibida[0])
        lineas = []
        with proceso.stdout or nullcontext(()) as salida:
            for linea in salida:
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


def jale_solo_desk(run, pedido, entorno):
    """Por qué esta corrida no va a Boat; vacío si cabe. No usa la red de Boat ni reserva nada."""
    _log, modo, sha, *filtros = pedido
    if not encendido('jale'):
        return 'interruptor apagado'
    if modo not in JALE_MODOS or not filtros:
        return 'sólo van a Boat api-unit, web-unit, contract y e2e con filtro'
    if not re.fullmatch('[0-9a-f]{40}', sha):
        return 'Boat pide el SHA completo'
    if entorno.get('SEN_RUN_OWNER') == 'pao-tren':
        return 'el tren usa su propio camino'
    fijados = sorted(k for k, v in entorno.items() if v and k.startswith(JALE_SOLO_DESK))
    if fijados:
        return 'Boat no lleva ' + ', '.join(fijados)
    if subprocess.run([*run, '--comprobar-lanzador'], env=entorno, stdout=sys.stderr).returncode:
        return 'el lanzador de Jale está atrasado'
    return ''


def reservar(ruta):
    """Crea la marca del log o falla si ya existe. Vuelve cuando está en disco."""
    for abrir in ((ruta, os.O_CREAT | os.O_EXCL | os.O_WRONLY), (ruta.parent, os.O_RDONLY)):
        descriptor = os.open(*abrir, 0o600)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def lanzar_jale(argumentos):
    parser = argparse.ArgumentParser(prog='boat-rapidas jale', usage=USO, allow_abbrev=False)
    parser.add_argument('--worktree', default='.')
    parser.add_argument('pedido', nargs=argparse.REMAINDER)
    propias = parser.parse_args(argumentos)
    pedido = propias.pedido
    if len(pedido) < 3:
        parser.error('faltan LOG, MODO o SHA')
    log = Path(pedido[0])
    pendiente = Path(pedido[0] + '.boat-pendiente')
    rechazo = Path(pedido[0] + '.boat-rechazo')
    # Va antes de elegir host: el desk vacía el log, y una corrida pendiente puede seguir en Boat.
    if any(ruta.exists() for ruta in (log, pendiente, rechazo)):
        print(f'boat-rapidas: {log} ya tiene una corrida; usa otro log', file=sys.stderr)
        return 2
    # Con un ID repetido, Boat admitiría otra vez la corrida que ya bajó al desk.
    if os.environ.get('SEN_RUN_ID'):
        print('boat-rapidas: quita SEN_RUN_ID; cada lanzamiento es una corrida nueva', file=sys.stderr)
        return 2
    # Queda aunque Jale no logre escribir su recibo: sin ella, un reintento correría la prueba dos veces.
    try:
        reservar(Path(pedido[0] + '.boat-rapidas'))
    except OSError as error:
        print(f'boat-rapidas: no pude reservar {log} ({error.strerror}); usa otro log', file=sys.stderr)
        return 2
    run = ['bash', str(Path(propias.worktree) / 'scripts/test-hosts/run-remote.sh')]
    entorno = dict(os.environ)
    en_boat = {**entorno, 'SEN_BOAT_PRIORIDAD': 'otra'}
    en_boat.setdefault('SEN_RUN_OWNER', 'boat-rapidas')
    en_boat.setdefault('SEN_BOAT_ESPERAR', ESPERA_S)
    # Sin un ID propio, Jale devolvería el resultado anterior de la misma solicitud.
    en_boat['SEN_RUN_ID'] = f'rapidas-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}-{os.getpid()}'
    motivo = jale_solo_desk(run, pedido, en_boat)
    if not motivo:
        codigo, _, cortada = intentar([*run, 'boat', *pedido], en_boat, capturar=False)
        try:
            recibo = json.loads(pendiente.read_text())
            causa, corrida = str(recibo['cause']), recibo['run_id']
        except (OSError, ValueError, KeyError, TypeError):
            causa = corrida = ''
        if cortada or codigo != 75 or log.exists() or not causa.startswith(JALE_SIN_LUGAR):
            if codigo == 75 and corrida and not log.exists():
                print('boat-rapidas: puede seguir en Boat; no la relances. Recupérala con: python3 -I -B '
                      f'{run[1].replace("run-remote.sh", "boat-pilot.py")} recover {corrida} {log}', file=sys.stderr)
            return codigo if codigo >= 0 else 128 - codigo
        pendiente.rename(rechazo)
        motivo = causa + '; no la reintentes, ya sigue ahí'
    # Con `auto`, Jale puede volver a elegir Boat; `desktop` respeta el interruptor.
    print(f'boat-rapidas: va al desk ({motivo})', file=sys.stderr, flush=True)
    orden = [*run, 'desktop', *pedido]
    os.execvpe(orden[0], orden, entorno)


def main(argumentos):
    if argumentos[:1] and argumentos[0] in ('encender', 'apagar', 'estado'):
        repos = argumentos[1:] or REPOS
        if len(repos) <= len(REPOS) and set(repos) <= set(REPOS):
            return interruptor(argumentos[0], repos)
    elif argumentos[:1] == ['jale']:
        return lanzar_jale(argumentos[1:])
    elif argumentos[:1] and argumentos[0].startswith('--') and argumentos[0] != '--help':
        return lanzar(argumentos)
    print(USO, file=sys.stderr)
    return 0 if argumentos == ['--help'] else 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
