"""Sonda temporal de SEN-8134: ¿regresa `signal.pause()` cuando termina un hijo, sin manejador de SIGCHLD?

No es una prueba: `discover` no lo recoge. Cada caso lanza N auxiliares que quedan en `signal.pause()`
y cuenta cuántos salen solos con 0 antes de 2 s. Uso: python3 -I diag_pause_sen_8134.py [N]
"""
import json
import os
import platform
import subprocess
import sys
import time

CASOS = {
    'sin-hijo': 'import signal\nsignal.pause()\n',
    'hijo-termina': ('import signal, subprocess, sys\n'
                     'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"],\n'
                     '                     start_new_session=True)\n'
                     'signal.pause()\n'),
    'hijo-termina-sigchld-ignorada': ('import signal, subprocess, sys\n'
                                      'signal.signal(signal.SIGCHLD, signal.SIG_IGN)\n'
                                      'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"],\n'
                                      '                     start_new_session=True)\n'
                                      'signal.pause()\n'),
    'hijo-vive': ('import signal, subprocess, sys\n'
                  'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"],\n'
                  '                     start_new_session=True)\n'
                  'signal.pause()\n'),
    'hijo-termina-bucle': ('import signal, subprocess, sys\n'
                           'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"],\n'
                           '                     start_new_session=True)\n'
                           'while True:\n'
                           '    signal.pause()\n'),
}


def caso(codigo, repeticiones):
    """:param codigo: Programa del auxiliar. :param repeticiones: Cuántos lanzar. :returns: (salieron solos, códigos)."""
    procesos = [subprocess.Popen([sys.executable, '-c', codigo]) for _ in range(repeticiones)]
    time.sleep(2)
    codigos = [p.poll() for p in procesos]
    for p in procesos:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=5)
    return sum(c is not None for c in codigos), sorted(set(str(c) for c in codigos))


def main():
    """:returns: 0. Imprime una línea JSON por caso."""
    repeticiones = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    for nombre, codigo in CASOS.items():
        solos, codigos = caso(codigo, repeticiones)
        print(json.dumps({'sonda': nombre, 'python': platform.python_version(), 'sistema': platform.platform(),
                          'lanzados': repeticiones, 'salieron_solos': solos, 'codigos': codigos,
                          'carga': os.getloadavg()[0]}), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
