"""Interrumpe la pasada o da turno a otro escritor en cada operación de disco."""
from contextlib import contextmanager
import fcntl
import os
import sys
from unittest.mock import patch


class Corte(BaseException):
    pass


def avisar(evento, argumentos):
    if activo is None:
        return
    if (evento in {"os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.utime", "os.chmod"}
            or evento == "open" and argumentos[2] & (os.O_WRONLY | os.O_RDWR)
            or evento == "fcntl.fcntl" and argumentos[1] == getattr(fcntl, "F_FULLFSYNC", None)):
        activo(evento, argumentos)


activo = None
sys.addaudithook(avisar)


@contextmanager
def vigilar(antes):
    """El movimiento exclusivo no pasa por os.rename. Se avisa como «mover» (nombre, nuevo)."""
    global activo
    import disco
    fsync, exclusivo = os.fsync, disco.sin_reemplazar

    def sincronizar(fd):
        antes("fsync", (fd,))
        fsync(fd)

    def mover(origen, nombre, destino, nuevo):
        if activo:
            antes("mover", (nombre, nuevo))
        exclusivo(origen, nombre, destino, nuevo)

    activo = antes
    try:
        with patch("os.fsync", sincronizar), patch("disco.sin_reemplazar", mover):
            yield
    finally:
        activo = None


def banco(pasada, turno=None, tercero=None, corte=None):
    """El tercero actúa antes de la operación «turno» y el corte llega antes de la suya."""
    if not tercero:
        turno, corte = None, turno
    acciones = []

    def antes(evento, argumentos):
        global activo
        acciones.append(evento)
        if turno == len(acciones):
            activo = None
            try:
                tercero(evento, argumentos)
            finally:
                activo = antes
        if corte is not None and len(acciones) >= corte:
            # Ni siquiera se ejecutan las escrituras de los bloques finally.
            raise Corte

    with vigilar(antes):
        try:
            pasada()
        except Corte:
            pass
    return len(acciones)
