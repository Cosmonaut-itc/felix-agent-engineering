"""Comprime la evidencia ya entregada y sólo quita un original cuya copia releyó igual."""
import contextlib
import ctypes
import hashlib
import mmap
import os
import re
import shutil
import stat
import subprocess
import time
import uuid

from disco import abrir, asentar, crear_carpeta, directorio, existe, firma, intercambiar, mover


PAQUETE = re.compile(r"evidencia-[A-Za-z0-9._-]+\.tar")
REGISTRO = ".pao-tren-comprimidos.tsv"
FILA = re.compile(rb"[0-9a-f]{64}\t[0-9]+\t[0-9a-f]{64}\t[0-9]+\t[^\t\n]+")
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


def huella_descomprimida(zstd, archivo):
    archivo.seek(0)
    with subprocess.Popen(["nice", "-n", "15", zstd, "-q", "-dc"], stdin=archivo,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proceso:
        resultado = huella(proceso.stdout)
    return resultado if proceso.returncode == 0 else None


@contextlib.contextmanager
def parcial(taller):
    # Tras un corte un zstd huérfano puede seguir escribiendo en el descriptor anterior.
    ruta = taller / (uuid.uuid4().hex + ".parcial")
    with open(ruta, "x+b", buffering=0, opener=lambda r, f: os.open(r, f, 0o600)) as archivo:
        yield ruta, archivo
        asentar(archivo.fileno())


def leer_registro(propia, nombre=REGISTRO):
    """El registro se escribe entero o no se escribe: lo que no tenga su formato es de otro."""
    if not existe(propia / nombre):
        return None
    with directorio(propia) as padre, abrir(nombre, padre) as archivo:
        # Un retorno de carro puede ser del nombre.
        *filas, cola = archivo.read().split(b"\n")
    if cola or not all(map(FILA.fullmatch, filas)):
        raise Desacuerdo("registro-ajeno")
    return filas


def contiene(ruta, filas):
    try:
        return leer_registro(ruta.parent, ruta.name) == filas
    except (Desacuerdo, OSError):
        return False


def publicar(ruta, final, previas, filas):
    """Lo desplazado sólo se borra si es lo que se leyó y lo publicado sigue entero."""
    nueva = ruta.lstat()
    try:
        if previas is None:
            mover(ruta, final)
            if contiene(final, filas):
                return
            raise Desacuerdo("archivo-en-uso")
        # recuperar borra los .parcial del taller. Aquí, tras un corte, vuelve con la entrega.
        apartada = final.with_name(f"{REGISTRO}-{ruta.stem}")
        mover(ruta, apartada)
        try:
            intercambiar(apartada, final)
            if not contiene(apartada, previas):
                intercambiar(apartada, final)
            elif contiene(final, filas):
                apartada.unlink()
                return
        finally:
            # Lo que llegó entre los dos intercambios también es de otro, y las sumas
            # anteriores pueden tener las mismas filas que las nuevas.
            if contiene(apartada, filas) and os.path.samestat(apartada.lstat(), nueva):
                apartada.unlink()
    except (FileExistsError, FileNotFoundError):
        pass
    raise Desacuerdo("archivo-en-uso")


def registrar(propia, taller, tar, original, copia):
    nombre = os.fsencode(tar.relative_to(propia))
    previas = leer_registro(propia)
    filas = [f for f in previas or () if f.split(b"\t")[4] != nombre]
    filas.append("\t".join((original[0], str(original[1]), copia[0], str(copia[1]), "")).encode() + nombre)
    datos = b"\n".join(filas) + b"\n"
    with parcial(taller) as (ruta, salida):
        if salida.write(datos) != len(datos):
            raise OSError("registro incompleto")
    publicar(ruta, propia / REGISTRO, previas, filas)


def comprimir(propia, taller, tar, zstd):
    """Verifica también el .zst que quedó junto al original tras un corte."""
    final = tar.with_name(tar.name + ".zst")
    leer_registro(propia)
    with directorio(tar.parent) as padre, abrir(tar.name, padre) as archivo:
        info = os.fstat(archivo.fileno())
        original = huella(archivo)
        previo = existe(final)
        ruta = final
        if not previo:
            archivo.seek(0)
            with parcial(taller) as (ruta, salida):
                subprocess.run(["nice", "-n", "15", zstd, "-q", "-9", "-T2", "-c"], stdin=archivo,
                               stdout=salida, stderr=subprocess.DEVNULL, check=True)
                os.fchmod(salida.fileno(), stat.S_IMODE(info.st_mode))
                os.utime(salida.fileno(), ns=(info.st_mtime_ns, info.st_mtime_ns))
        with directorio(ruta.parent) as base, abrir(ruta.name, base) as copia:
            if previo:
                asentar(copia.fileno())
            vista = firma(os.fstat(copia.fileno()))
            sacar_de_memoria(copia)
            comprimida = huella(copia)
            if huella_descomprimida(zstd, copia) != original or firma(ruta.lstat()) != vista:
                raise Desacuerdo("copia-distinta")
        if previo:
            asentar(padre)
        else:
            mover(ruta, final)
        publicada = firma(final.lstat())
        registrar(propia, taller, tar, original, comprimida)
        if firma(final.lstat()) != publicada or firma(tar.lstat()) != firma(info):
            raise Desacuerdo("archivo-en-uso")
        os.unlink(tar.name, dir_fd=padre)
        asentar(padre)
    return comprimida[1]


def carpetas(raiz):
    with directorio(raiz) as fd:
        for nombre in sorted(os.listdir(fd)):
            try:
                info = os.stat(nombre, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(info.st_mode):
                yield raiz / nombre, info


def paquetes(carpeta):
    def visitar(ruta, fd):
        for nombre in sorted(os.listdir(fd)):
            if "\t" in nombre or "\n" in nombre:
                continue
            try:
                info = os.stat(nombre, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    with directorio(nombre, fd) as hijo:
                        yield from visitar(ruta / nombre, hijo)
                elif (PAQUETE.fullmatch(nombre) and stat.S_ISREG(info.st_mode)
                      and info.st_nlink == 1 and info.st_size):
                    yield ruta / nombre, info.st_size
            except FileNotFoundError:
                continue

    with directorio(carpeta) as fd:
        return list(visitar(carpeta, fd))


def devolver(propia, entrega):
    """No reemplaza nada: con el nombre ocupado busca otro que también quepa en 255 bytes."""
    grupo = entrega / propia.parent.name
    crear_carpeta(entrega)
    crear_carpeta(grupo)
    destino = grupo / propia.name
    n = 0
    while True:
        try:
            mover(propia, destino)
            return
        except FileExistsError:
            n += 1
            sufijo = f"-devuelta-{n}"
            corto = os.fsencode(propia.name)[:255 - len(sufijo)].decode("utf-8", "ignore")
            destino = grupo / (corto + sufijo)


def recuperar(entrega, taller):
    """Devuelve lo tomado. Da las entregas que siguen en el taller, sin frenar a las demás."""
    pendientes = []
    for grupo, _ in carpetas(taller):
        for propia in sorted(grupo.iterdir()):
            try:
                devolver(propia, entrega)
            except OSError as error:
                pendientes.append({"razon": type(error).__name__,
                                   "ruta": str(propia.relative_to(entrega.parent))})
        if not os.listdir(grupo):
            grupo.rmdir()
    for ruta in taller.iterdir():
        if re.fullmatch(r"[a-f0-9]{32}\.parcial", ruta.name) and stat.S_ISREG(ruta.lstat().st_mode):
            ruta.unlink()
    return pendientes


def entregas(entrega):
    if not os.path.lexists(entrega) or entrega.is_symlink():
        return
    for grupo, _ in carpetas(entrega):
        try:
            yield from carpetas(grupo)
        except FileNotFoundError:
            continue


def comprimir_entregados(entrega, taller, *, seco, inspeccionar, tren_en_marcha, limite=LIMITE_S):
    informe = {clave: {"cantidad": 0, "bytes": 0} for clave in ("comprimir", "ocupado")}
    informe.update(bytes_despues=0, entregas_pendientes=[])
    inicio = time.monotonic()

    def pausa():
        if tren_en_marcha():
            return "tren-en-marcha"
        if time.monotonic() - inicio >= limite:
            return "limite-de-tiempo"
        return None

    def contar(motivo, lote):
        informe[motivo]["cantidad"] += len(lote)
        informe[motivo]["bytes"] += sum(peso for _, peso in lote)

    ruta = taller
    try:
        if not seco and os.path.lexists(taller):
            informe["entregas_pendientes"][:] = recuperar(entrega, taller)
            for pendiente in informe["entregas_pendientes"]:
                ruta = entrega.parent / pendiente["ruta"]
                if any(existe(tar.with_name(tar.name + ".zst")) for tar, _ in paquetes(ruta)):
                    # Las sumas de este par pueden no coincidir.
                    raise Desacuerdo("copia-sin-comprobar")
        zstd = buscar_zstd()
        if zstd is None:
            return {**informe, "omitida": "sin-zstd"}
        for ruta, identidad in entregas(entrega):
            try:
                lote = paquetes(ruta)
                if not lote:
                    continue
                ocupada = inspeccionar(ruta)
                if motivo := pausa():
                    return {**informe, "omitida": motivo}
                if ocupada or seco:
                    contar("ocupado" if ocupada else "comprimir", lote)
                    continue
                propia = taller / ruta.parent.name / ruta.name
                crear_carpeta(taller)
                crear_carpeta(propia.parent)
                mover(ruta, propia)
            except FileNotFoundError:
                continue
            try:
                if not os.path.samestat(identidad, propia.lstat()):
                    raise Desacuerdo("entrega-sustituida")
                if inspeccionar(propia):
                    contar("ocupado", lote)
                    continue
                for tar, peso in paquetes(propia):
                    if motivo := pausa():
                        return {**informe, "omitida": motivo}
                    ruta = entrega / propia.parent.name / propia.name / tar.relative_to(propia)
                    informe["bytes_despues"] += comprimir(propia, taller, tar, zstd)
                    contar("comprimir", [(tar, peso)])
            finally:
                informe["entregas_pendientes"][:] = recuperar(entrega, taller)
    except (Desacuerdo, OSError, ValueError, RecursionError, subprocess.SubprocessError) as error:
        razon = str(error) if isinstance(error, Desacuerdo) else type(error).__name__
        motivo = "original-conservado" if ruta.suffix == ".tar" and os.path.lexists(ruta) else "entrega-no-verificable"
        return {**informe, "omitida": motivo, "razon": razon, "ruta": str(ruta.relative_to(entrega.parent))}
    return informe
