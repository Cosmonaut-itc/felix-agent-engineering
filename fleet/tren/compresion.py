"""Comprime la evidencia ya entregada y sólo quita un original cuya copia releyó igual."""
import contextlib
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
        self.ruta = Path(raiz, *partes)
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

    def mover(self, nombre, otra, nuevo):
        os.rename(nombre, nuevo, src_dir_fd=self.fd, dst_dir_fd=otra.fd)

    def entregar(self, nombre, otra, nuevo):
        """Mueve sin pisar. Un corte entre los dos pasos deja el mismo archivo con dos nombres."""
        try:
            os.link(nombre, nuevo, src_dir_fd=self.fd, dst_dir_fd=otra.fd, follow_symlinks=False)
        except FileExistsError:
            if not os.path.samestat(self.info(nombre), otra.info(nuevo)):
                raise Desacuerdo("destino-repetido") from None
        self.quitar(nombre)

    def asentar(self):
        os.fsync(self.fd)


class Taller(Carpeta):
    """Carpeta propia, fuera de lo entregado, donde se escribe cada copia y se retira cada original.

    Trabaja un paquete a la vez. `ORIGEN` dice a dónde vuelve el original si la pasada se corta.
    """
    COPIA, FILAS, ORIGINAL, ORIGEN = "copia.zst", "filas.tsv", "original.tar", "origen"

    def __init__(self, ruta):
        ruta.mkdir(mode=0o700, exist_ok=True)
        super().__init__(ruta)
        os.fchmod(self.fd, 0o700)

    def retomar(self, entrega):
        """Ordena lo que dejó una pasada cortada."""
        for nombre in (self.COPIA, self.FILAS):
            if self.info(nombre) is not None:
                self.quitar(nombre)
        if self.info(self.ORIGINAL) is not None:
            with self.abrir(self.ORIGEN, "original-sin-destino") as archivo:
                ruta = Path(os.fsdecode(archivo.read()))
            with Carpeta(entrega, ruta.parts[:-1]) as padre:
                self.entregar(self.ORIGINAL, padre, ruta.name)


def registrar(entregada, taller, nombre, original, copia):
    """Deja una sola fila por paquete, también al repetir una pasada cortada."""
    filas = []
    if entregada.info(REGISTRO) is not None:
        with entregada.abrir(REGISTRO, "registro-no-regular") as archivo:
            # Lo que sigue al último salto es una fila cortada.
            filas = archivo.read().split(b"\n")[:-1]
    nombre = os.fsencode(nombre)
    filas = [fila for fila in filas if fila.split(b"\t")[4:] != [nombre]]
    filas.append("\t".join((original[0], str(original[1]), copia[0], str(copia[1]), "")).encode() + nombre)
    datos = b"\n".join(filas) + b"\n"
    with taller.crear(taller.FILAS) as archivo:
        if archivo.write(datos) != len(datos):
            raise OSError("registro a medias")
        asentar(archivo.fileno())
    taller.mover(taller.FILAS, entregada, REGISTRO)
    entregada.asentar()


def retirar(entrega, ruta, padre, taller, original, comprimida, inspeccionar):
    """Quita el original si nadie lo tiene abierto y todavía es lo que se comprimió."""
    with taller.crear(taller.ORIGEN) as archivo:
        archivo.write(os.fsencode(ruta.relative_to(entrega)))
        asentar(archivo.fileno())
    taller.asentar()
    # En el taller nadie más lo encuentra: lo que se comprueba es lo que se quita.
    padre.mover(ruta.name, taller, taller.ORIGINAL)
    try:
        if inspeccionar(taller.ruta / taller.ORIGINAL):
            raise Desacuerdo("original-en-uso")
        with taller.abrir(taller.ORIGINAL, "original-en-uso") as archivo:
            if huella(archivo) != original:
                raise Desacuerdo("original-en-uso")
        # Lo último, porque leer el original tarda.
        with padre.abrir(ruta.name + ".zst", "copia-no-regular") as publicada:
            if huella(publicada) != comprimida:
                raise Desacuerdo("copia-distinta")
    except (Desacuerdo, OSError):
        taller.entregar(taller.ORIGINAL, padre, ruta.name)
        raise
    taller.quitar(taller.ORIGINAL)


def comprimir(entrega, ruta, taller, zstd, inspeccionar):
    """Sustituye `ruta` por su .zst. Devuelve los bytes del .zst."""
    partes = ruta.relative_to(entrega).parts
    nombre, final = ruta.name, ruta.name + ".zst"
    with Carpeta(entrega, partes[:2]) as entregada, Carpeta(entrega, partes[:-1]) as padre:
        # Un final junto a su original es una pasada cortada antes de quitarlo: se vuelve a comprobar.
        previo = padre.info(final) is not None
        with (padre.abrir(final, "copia-no-regular") if previo else taller.crear(taller.COPIA)) as copia:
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
            # Antes de descomprimir: si la copia cambia después, `retirar` ve otra suma.
            comprimida = huella_archivo(copia)
            if huella_descomprimida(zstd, copia) != original:
                raise Desacuerdo("copia-distinta")
        if not previo:
            taller.entregar(taller.COPIA, padre, final)
        try:
            # El nombre nuevo queda en disco antes de quitar el original.
            padre.asentar()
            registrar(entregada, taller, str(Path(*partes[2:])), original, comprimida)
            retirar(entrega, ruta, padre, taller, original, comprimida, inspeccionar)
        except Desacuerdo:
            if not previo:
                # La próxima pasada la rehace con lo que tenga entonces el original.
                padre.mover(final, taller, taller.COPIA)
            raise
    return comprimida[1]


def paquetes(entrega):
    """(paquete, bytes) sin seguir enlaces a ningún nivel."""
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
                for nombre in sorted(filter(PAQUETE.fullmatch, nombres)):
                    ruta = Path(padre, nombre)
                    try:
                        info = ruta.lstat()
                    except FileNotFoundError:
                        # El archivador externo puede llevarse una carpeta a mitad de la pasada.
                        continue
                    if stat.S_ISREG(info.st_mode) and info.st_size and info.st_nlink == 1:
                        yield ruta, info.st_size


def comprimir_entregados(entrega, taller, *, seco, inspeccionar, tren_en_marcha, limite=LIMITE_S):
    informe = {clave: {"cantidad": 0, "bytes": 0} for clave in ("comprimir", "ocupado")}
    informe["bytes_despues"] = 0
    zstd = buscar_zstd()
    if zstd is None:
        return {**informe, "omitida": "sin-zstd"}
    inicio = time.monotonic()

    def conservado(error, ruta):
        razon = str(error) if isinstance(error, Desacuerdo) else type(error).__name__
        return {**informe, "omitida": "original-conservado", "razon": razon, "ruta": str(ruta)}

    with contextlib.ExitStack() as abiertas:
        if not seco:
            try:
                propio = abiertas.enter_context(Taller(taller))
                propio.retomar(entrega)
            except (Desacuerdo, OSError) as error:
                return conservado(error, Path(taller.name, Taller.ORIGINAL))
        try:
            for ruta, peso in paquetes(entrega):
                motivo = "ocupado" if inspeccionar(ruta) else "comprimir"
                # Después de inspeccionar, que tarda: un tick puede abrir un lote mientras tanto.
                if tren_en_marcha():
                    return {**informe, "omitida": "tren-en-marcha"}
                if time.monotonic() - inicio >= limite:
                    return {**informe, "omitida": "limite-de-tiempo"}
                if motivo == "comprimir" and not seco:
                    try:
                        informe["bytes_despues"] += comprimir(entrega, ruta, propio, zstd, inspeccionar)
                    except (Desacuerdo, OSError, subprocess.SubprocessError) as error:
                        return conservado(error, ruta.relative_to(entrega))
                informe[motivo]["cantidad"] += 1
                informe[motivo]["bytes"] += peso
        except OSError as error:
            return {**informe, "omitida": "entrega-no-verificable", "razon": type(error).__name__}
    return informe
