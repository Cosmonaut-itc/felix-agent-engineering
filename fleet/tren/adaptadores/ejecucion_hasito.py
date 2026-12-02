"""Confirma la cancelación de un adelanto fuera del tick."""
import fcntl
from pathlib import Path
import subprocess
import sys
import time

from ejecucion_jale import guardar


def cancelar(registro, argv, descriptores):
    with (registro / "prelanzando").open("a") as vivo:
        while True:
            codigo = subprocess.run(argv, check=False, pass_fds=descriptores).returncode
            if codigo != 0:
                return codigo
            try:
                fcntl.flock(vivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # El hijo pudo tomar el despacho después del primer 0.
                time.sleep(.1)
            else:
                guardar(registro / "cancelacion.json", 0)
                return 0


if __name__ == "__main__":
    sys.exit(cancelar(Path(sys.argv[1]), sys.argv[3:], tuple(map(int, sys.argv[2].split(",")))))
