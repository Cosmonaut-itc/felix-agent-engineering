"""Operaciones de la pasada sobre carpetas que pueden cambiar de dueño."""
from contextlib import contextmanager
import ctypes
import errno
import fcntl
import os
from pathlib import Path
import stat
import sys


def asentar(fd):
    # En macOS fsync deja los datos en la caché del disco.
    if hasattr(fcntl, "F_FULLFSYNC"):
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    else:
        os.fsync(fd)


@contextmanager
def directorio(ruta, padre=None):
    """Abre cada componente sin seguir enlaces. La raíz del estado ya es absoluta y real."""
    fd = None
    try:
        for parte in Path(ruta).parts:
            base = padre if fd is None else fd
            siguiente = os.open(parte, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base)
            if fd is not None:
                os.close(fd)
            fd = siguiente
        yield padre if fd is None else fd
    finally:
        if fd is not None:
            os.close(fd)


def crear_carpeta(ruta):
    with directorio(ruta.parent) as padre:
        try:
            os.mkdir(ruta.name, 0o700, dir_fd=padre)
        except FileExistsError:
            if not stat.S_ISDIR(os.stat(ruta.name, dir_fd=padre, follow_symlinks=False).st_mode):
                raise
        else:
            asentar(padre)


def existe(ruta):
    try:
        ruta.lstat()
        return True
    except FileNotFoundError:
        return False


def firma(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def abrir(nombre, padre):
    info = os.stat(nombre, dir_fd=padre, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("archivo irregular")
    fd = os.open(nombre, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=padre)
    with os.fdopen(fd, "rb", buffering=0) as archivo:
        if firma(info) != firma(os.fstat(fd)):
            raise OSError("archivo sustituido")
        yield archivo


def sin_reemplazar(origen, nombre, destino, nuevo):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        mover, bandera = getattr(libc, "renameatx_np", None), 4  # RENAME_EXCL
    else:
        mover, bandera = getattr(libc, "renameat2", None), 1  # RENAME_NOREPLACE
    if mover is None:
        raise OSError(errno.ENOSYS, "movimiento exclusivo no disponible")
    if mover(origen, os.fsencode(nombre), destino, os.fsencode(nuevo), bandera):
        codigo = ctypes.get_errno()
        raise OSError(codigo, os.strerror(codigo))


def mover(origen, destino, *, reemplazar=False):
    """Sólo se reemplaza un archivo administrativo propio."""
    with directorio(origen.parent) as antes, directorio(destino.parent) as despues:
        if reemplazar:
            os.rename(origen.name, destino.name, src_dir_fd=antes, dst_dir_fd=despues)
        else:
            sin_reemplazar(antes, origen.name, despues, destino.name)
        asentar(despues)
        if origen.parent != destino.parent:
            asentar(antes)
