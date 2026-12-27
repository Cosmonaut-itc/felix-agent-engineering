"""Comprime la evidencia ya entregada y sólo quita un original cuya copia releyó igual."""
import ctypes
import fcntl
import hashlib
import mmap
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

from instalar import atomico


PAQUETE = re.compile(r"evidencia-[A-Za-z0-9._-]+\.tar")
REGISTRO = ".pao-tren-comprimidos.tsv"
LIMITE_S = 120
MS_INVALIDATE = 2


class Desacuerdo(Exception):
    """La copia comprimida no devuelve el original, o el original cambió mientras tanto."""


def buscar_zstd():
    # launchd arranca sin el PATH de Homebrew.
    return shutil.which("zstd") or shutil.which("/opt/homebrew/bin/zstd")


def sacar_de_memoria(ruta):
    """Hace que la siguiente lectura venga del disco y no de la caché. En Linux es sólo un ruego."""
    with ruta.open("rb") as archivo:
        if hasattr(os, "posix_fadvise"):
            os.posix_fadvise(archivo.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            return
        # En macOS F_NOCACHE sigue sirviendo páginas ya cargadas; invalidar el mapa sí las suelta.
        libc = ctypes.CDLL(None, use_errno=True)
        libc.mmap.restype = ctypes.c_void_p
        libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_longlong]
        libc.msync.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        largo = os.fstat(archivo.fileno()).st_size
        mapa = libc.mmap(None, largo, mmap.PROT_READ, mmap.MAP_SHARED, archivo.fileno(), 0)
        if mapa == ctypes.c_void_p(-1).value:
            raise OSError(ctypes.get_errno(), "mmap")
        try:
            if libc.msync(mapa, largo, MS_INVALIDATE):
                raise OSError(ctypes.get_errno(), "msync")
        finally:
            libc.munmap(mapa, largo)


def huella(flujo):
    suma = hashlib.sha256()
    largo = 0
    for bloque in iter(lambda: flujo.read(1 << 20), b""):
        suma.update(bloque)
        largo += len(bloque)
    return suma.hexdigest(), largo


def huella_archivo(ruta):
    with ruta.open("rb") as flujo:
        return huella(flujo)


def huella_descomprimida(zstd, ruta):
    with subprocess.Popen(["nice", "-n", "15", zstd, "-q", "-dc", "--", str(ruta)],
                          stdout=subprocess.PIPE) as proceso:
        resultado = huella(proceso.stdout)
    return resultado if proceso.returncode == 0 else None


def asentar(descriptor):
    # fsync en macOS deja los datos en la caché del disco.
    if hasattr(fcntl, "F_FULLFSYNC"):
        fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
    else:
        os.fsync(descriptor)


def identidad(ruta):
    info = ruta.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def asentar_carpeta(ruta):
    descriptor = os.open(ruta, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def registrar(carpeta, nombre, original, copia):
    """Deja una sola fila por paquete, también al repetir una pasada cortada."""
    registro = carpeta / REGISTRO
    filas = []
    if os.path.lexists(registro):
        info = registro.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Desacuerdo("registro-no-regular")
        filas = [fila for fila in registro.read_bytes().splitlines(keepends=True)
                 if fila.endswith(b"\n") and fila.rstrip(b"\n").split(b"\t")[4:] != [os.fsencode(nombre)]]
    nueva = "\t".join((original[0], str(original[1]), copia[0], str(copia[1]), nombre)) + "\n"
    atomico(registro, b"".join(filas) + os.fsencode(nueva))
    with registro.open("rb") as archivo:
        asentar(archivo.fileno())
    asentar_carpeta(carpeta)


def comprimir(ruta, carpeta, zstd, inspeccionar):
    """Sustituye `ruta` por su .zst. Devuelve los bytes del .zst."""
    antes = identidad(ruta)
    original = huella_archivo(ruta)
    final = ruta.with_name(ruta.name + ".zst")
    # Un final junto a su original es una pasada cortada antes de quitarlo: se vuelve a comprobar.
    copia = final if os.path.lexists(final) else ruta.with_name(final.name + ".parcial")
    if copia != final:
        if os.path.lexists(copia):
            copia.unlink()
        # "x" no sigue un enlace que ocupe el nombre.
        with copia.open("xb") as salida:
            os.fchmod(salida.fileno(), stat.S_IMODE(ruta.stat().st_mode))
            subprocess.run(["nice", "-n", "15", zstd, "-q", "-9", "-T2", "-c", "--", str(ruta)],
                           stdout=salida, stderr=subprocess.DEVNULL, check=True)
        os.utime(copia, ns=(antes[3], antes[3]))
    if not stat.S_ISREG(copia.lstat().st_mode):
        raise Desacuerdo("copia-no-regular")
    with copia.open("rb") as salida:
        asentar(salida.fileno())
    verificada = identidad(copia)
    sacar_de_memoria(copia)
    if huella_descomprimida(zstd, copia) != original:
        raise Desacuerdo("copia-distinta")
    comprimida = huella_archivo(copia)
    if identidad(ruta) != antes or inspeccionar(ruta):
        raise Desacuerdo("original-en-uso")
    if copia != final:
        os.rename(copia, final)
    # El nombre nuevo queda en disco antes de quitar el original.
    asentar_carpeta(ruta.parent)
    registrar(carpeta, str(ruta.relative_to(carpeta)), original, comprimida)
    if identidad(final) != verificada:
        raise Desacuerdo("copia-distinta")
    if identidad(ruta) != antes:
        raise Desacuerdo("original-en-uso")
    ruta.unlink()
    return comprimida[1]


def paquetes(entrega):
    """(carpeta entregada, paquete, bytes) sin seguir enlaces a ningún nivel."""
    if entrega.is_symlink():
        return
    for grupo in sorted(entrega.glob("*")):
        for carpeta in sorted(grupo.glob("*")) if not grupo.is_symlink() else ():
            if carpeta.is_symlink():
                continue
            for padre, _, nombres in os.walk(carpeta):
                for nombre in sorted(filter(PAQUETE.fullmatch, nombres)):
                    ruta = Path(padre, nombre)
                    try:
                        info = ruta.lstat()
                    except FileNotFoundError:
                        # El archivador externo puede llevarse una carpeta a mitad de la pasada.
                        continue
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size:
                        yield carpeta, ruta, info.st_size


def comprimir_entregados(entrega, *, seco, inspeccionar, tren_en_marcha, limite=LIMITE_S):
    informe = {clave: {"cantidad": 0, "bytes": 0} for clave in ("comprimir", "ocupado")}
    informe["bytes_despues"] = 0
    zstd = buscar_zstd()
    if zstd is None:
        return {**informe, "omitida": "sin-zstd"}
    inicio = time.monotonic()
    try:
        for carpeta, ruta, peso in paquetes(entrega):
            motivo = "ocupado" if inspeccionar(ruta) else "comprimir"
            # Después de inspeccionar, que tarda: un tick puede abrir un lote mientras tanto.
            if tren_en_marcha():
                return {**informe, "omitida": "tren-en-marcha"}
            if time.monotonic() - inicio >= limite:
                return {**informe, "omitida": "limite-de-tiempo"}
            if motivo == "comprimir" and not seco:
                try:
                    informe["bytes_despues"] += comprimir(ruta, carpeta, zstd, inspeccionar)
                except (Desacuerdo, OSError, subprocess.SubprocessError) as error:
                    razon = str(error) if isinstance(error, Desacuerdo) else type(error).__name__
                    return {**informe, "omitida": "original-conservado", "razon": razon,
                            "ruta": str(ruta.relative_to(entrega))}
            informe[motivo]["cantidad"] += 1
            informe[motivo]["bytes"] += peso
    except OSError as error:
        return {**informe, "omitida": "entrega-no-verificable", "razon": type(error).__name__}
    return informe
