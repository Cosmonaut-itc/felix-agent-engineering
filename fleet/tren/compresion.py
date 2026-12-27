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


PAQUETE = re.compile(r"evidencia-[A-Za-z0-9._-]+\.tar")
APARTADO = ".quitando"
REGISTRO = ".pao-tren-comprimidos.tsv"
LIMITE_S = 120
MS_INVALIDATE = 2


class Desacuerdo(Exception):
    """La copia comprimida no devuelve el original, o el original cambió mientras tanto."""


def buscar_zstd():
    # launchd arranca sin el PATH de Homebrew.
    return shutil.which("zstd") or shutil.which("/opt/homebrew/bin/zstd")


def sacar_de_memoria(archivo):
    """Hace que la siguiente lectura venga del disco y no de la caché. En Linux es sólo un ruego."""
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


def huella_archivo(archivo):
    archivo.seek(0)
    return huella(archivo)


def huella_descomprimida(zstd, archivo):
    archivo.seek(0)
    with subprocess.Popen(["nice", "-n", "15", zstd, "-q", "-dc"], stdin=archivo,
                          stdout=subprocess.PIPE) as proceso:
        resultado = huella(proceso.stdout)
    return resultado if proceso.returncode == 0 else None


def asentar(descriptor):
    # fsync en macOS deja los datos en la caché del disco.
    if hasattr(fcntl, "F_FULLFSYNC"):
        fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
    else:
        os.fsync(descriptor)


class Carpeta:
    """Carpeta abierta sin seguir enlaces: mover o enlazar su ruta no cambia dónde se escribe.

    Sus archivos van sin búfer, porque zstd comparte la posición del descriptor.
    """

    def __init__(self, raiz, partes=()):
        self.fd = os.open(raiz, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for parte in partes:
                siguiente = os.open(parte, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
                os.close(self.fd)
                self.fd = siguiente
        except OSError:
            os.close(self.fd)
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        os.close(self.fd)

    def info(self, nombre):
        """None si no existe."""
        try:
            return os.stat(nombre, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def abrir(self, nombre, razon):
        info = self.info(nombre)
        if info is None or not stat.S_ISREG(info.st_mode):
            raise Desacuerdo(razon)
        archivo = os.fdopen(os.open(nombre, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.fd), "rb", 0)
        info = os.fstat(archivo.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            archivo.close()
            raise Desacuerdo(razon)
        return archivo

    def crear(self, nombre):
        if self.info(nombre) is not None:
            self.quitar(nombre)
        return os.fdopen(os.open(nombre, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=self.fd),
                         "w+b", 0)

    def quitar(self, nombre):
        os.unlink(nombre, dir_fd=self.fd)

    def renombrar(self, nombre, nuevo):
        os.rename(nombre, nuevo, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def asentar(self):
        os.fsync(self.fd)


def registrar(entregada, nombre, original, copia):
    """Deja una sola fila por paquete, también al repetir una pasada cortada."""
    filas = []
    if entregada.info(REGISTRO) is not None:
        with entregada.abrir(REGISTRO, "registro-no-regular") as archivo:
            # Lo que sigue al último salto es una fila cortada.
            filas = archivo.read().split(b"\n")[:-1]
    nombre = os.fsencode(nombre)
    filas = [fila for fila in filas if fila.split(b"\t")[4:] != [nombre]]
    filas.append("\t".join((original[0], str(original[1]), copia[0], str(copia[1]), "")).encode() + nombre)
    parcial = REGISTRO + ".parcial"
    datos = b"\n".join(filas) + b"\n"
    with entregada.crear(parcial) as archivo:
        if archivo.write(datos) != len(datos):
            raise OSError("registro a medias")
        asentar(archivo.fileno())
    entregada.renombrar(parcial, REGISTRO)
    entregada.asentar()


def devolver(padre, nombre):
    """Deshace `retirar` sin pisar un original que haya aparecido mientras tanto."""
    try:
        os.link(nombre + APARTADO, nombre, src_dir_fd=padre.fd, dst_dir_fd=padre.fd,
                follow_symlinks=False)
    except FileExistsError:
        if not os.path.samestat(padre.info(nombre + APARTADO), padre.info(nombre)):
            raise Desacuerdo("original-repetido") from None
    padre.quitar(nombre + APARTADO)


def retirar(padre, ruta, original, inspeccionar):
    """Quita el original si nadie lo tiene abierto y todavía es lo que se comprimió."""
    # Apartado, nadie más lo abre por su nombre: lo que se comprueba es lo que se quita.
    padre.renombrar(ruta.name, ruta.name + APARTADO)
    try:
        if inspeccionar(ruta.with_name(ruta.name + APARTADO)):
            raise Desacuerdo("original-en-uso")
        with padre.abrir(ruta.name + APARTADO, "original-en-uso") as archivo:
            if huella(archivo) != original:
                raise Desacuerdo("original-en-uso")
    except (Desacuerdo, OSError):
        devolver(padre, ruta.name)
        raise
    padre.quitar(ruta.name + APARTADO)


def comprimir(entrega, ruta, zstd, inspeccionar):
    """Sustituye `ruta` por su .zst. Devuelve los bytes del .zst."""
    partes = ruta.relative_to(entrega).parts
    nombre, final = ruta.name, ruta.name + ".zst"
    parcial = final + ".parcial"
    with Carpeta(entrega, partes[:2]) as entregada, Carpeta(entrega, partes[:-1]) as padre:
        if padre.info(nombre + APARTADO) is not None:
            devolver(padre, nombre)
        # Un final junto a su original es una pasada cortada antes de quitarlo: se vuelve a comprobar.
        previo = padre.info(final) is not None
        with (padre.abrir(final, "copia-no-regular") if previo else padre.crear(parcial)) as copia:
            with padre.abrir(nombre, "original-en-uso") as archivo:
                original = huella(archivo)
                if not previo:
                    archivo.seek(0)
                    subprocess.run(["nice", "-n", "15", zstd, "-q", "-9", "-T2", "-c"], stdin=archivo,
                                   stdout=copia, stderr=subprocess.DEVNULL, check=True)
                    info = os.fstat(archivo.fileno())
                    os.fchmod(copia.fileno(), stat.S_IMODE(info.st_mode))
                    os.utime(copia.fileno(), ns=(info.st_mtime_ns, info.st_mtime_ns))
            asentar(copia.fileno())
            sacar_de_memoria(copia)
            if huella_descomprimida(zstd, copia) != original:
                raise Desacuerdo("copia-distinta")
            comprimida = huella_archivo(copia)
        if not previo:
            padre.renombrar(parcial, final)
        try:
            # El nombre nuevo queda en disco antes de quitar el original.
            padre.asentar()
            registrar(entregada, str(Path(*partes[2:])), original, comprimida)
            with padre.abrir(final, "copia-no-regular") as publicada:
                if huella(publicada) != comprimida:
                    raise Desacuerdo("copia-distinta")
            retirar(padre, ruta, original, inspeccionar)
        except Desacuerdo:
            if not previo:
                # La próxima pasada la rehace con lo que tenga entonces el original.
                padre.renombrar(final, parcial)
            raise
    return comprimida[1]


def paquetes(entrega):
    """(paquete, ruta que hoy lo guarda, bytes) sin seguir enlaces a ningún nivel."""
    if entrega.is_symlink():
        return
    for grupo in sorted(entrega.glob("*")):
        for carpeta in sorted(grupo.glob("*")) if not grupo.is_symlink() else ():
            if carpeta.is_symlink():
                continue
            for padre, _, nombres in os.walk(carpeta):
                # Una ruta así no cabe en una fila del registro.
                if re.search(r"[\t\n]", padre):
                    continue
                apartados = {n[:-len(APARTADO)] for n in nombres if n.endswith(APARTADO)}
                for nombre in sorted(filter(PAQUETE.fullmatch, apartados.union(nombres))):
                    ruta = Path(padre, nombre)
                    actual = ruta.with_name(nombre + APARTADO) if nombre in apartados else ruta
                    try:
                        info = actual.lstat()
                    except FileNotFoundError:
                        # El archivador externo puede llevarse una carpeta a mitad de la pasada.
                        continue
                    if (stat.S_ISREG(info.st_mode) and info.st_size
                            and (info.st_nlink == 1 or nombre in apartados)):
                        yield ruta, actual, info.st_size


def comprimir_entregados(entrega, *, seco, inspeccionar, tren_en_marcha, limite=LIMITE_S):
    informe = {clave: {"cantidad": 0, "bytes": 0} for clave in ("comprimir", "ocupado")}
    informe["bytes_despues"] = 0
    zstd = buscar_zstd()
    if zstd is None:
        return {**informe, "omitida": "sin-zstd"}
    inicio = time.monotonic()
    try:
        for ruta, actual, peso in paquetes(entrega):
            motivo = "ocupado" if inspeccionar(actual) else "comprimir"
            # Después de inspeccionar, que tarda: un tick puede abrir un lote mientras tanto.
            if tren_en_marcha():
                return {**informe, "omitida": "tren-en-marcha"}
            if time.monotonic() - inicio >= limite:
                return {**informe, "omitida": "limite-de-tiempo"}
            if motivo == "comprimir" and not seco:
                try:
                    informe["bytes_despues"] += comprimir(entrega, ruta, zstd, inspeccionar)
                except (Desacuerdo, OSError, subprocess.SubprocessError) as error:
                    razon = str(error) if isinstance(error, Desacuerdo) else type(error).__name__
                    return {**informe, "omitida": "original-conservado", "razon": razon,
                            "ruta": str(ruta.relative_to(entrega))}
            informe[motivo]["cantidad"] += 1
            informe[motivo]["bytes"] += peso
    except OSError as error:
        return {**informe, "omitida": "entrega-no-verificable", "razon": type(error).__name__}
    return informe
