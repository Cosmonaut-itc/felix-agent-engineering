"""Prueba que el almacén puede reproducir una copia y todo su registro de Git."""
from contextlib import contextmanager
import hashlib
import io
import os
from pathlib import Path
import stat
import subprocess
import threading

from disco import abrir, directorio, firma
from git_ops import entorno


class Conservar(Exception):
    """Trabajo local o falta de prueba de que la copia sea reproducible."""


def exigir(condicion, motivo="con-cambios"):
    if not condicion:
        raise Conservar(motivo)


def exigir_alcance(git, commit):
    exigir(not git.texto("rev-list", "--max-count=1", commit, "--not", "--glob=refs/"),
           "commit-sin-copia")


@contextmanager
def objetos(git):
    comando = ["git", "--no-replace-objects", "--git-dir=" + str(git.ruta), "cat-file", "--batch"]
    with subprocess.Popen(comando, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=entorno(True)) as proceso:
        reloj = threading.Timer(120, proceso.kill)
        reloj.start()
        try:
            yield lambda oid, tipo, flujo=None: leer_objeto(proceso, oid, tipo, flujo)
        finally:
            reloj.cancel()
            proceso.kill()


def leer_objeto(proceso, oid, tipo, flujo):
    """Git puede servir bytes dañados con el identificador solicitado."""
    proceso.stdin.write(oid.hex().encode() + b"\n")
    proceso.stdin.flush()
    nombre, clase, largo = proceso.stdout.readline().split()
    exigir(nombre == oid.hex().encode() and clase == tipo, "no-verificable")
    suma = hashlib.sha1(tipo + b" " + largo + b"\0")
    faltan = int(largo)
    datos = bytearray()
    while faltan > 0:
        bloque = proceso.stdout.read(min(faltan, 1 << 20))
        exigir(bloque, "no-verificable")
        suma.update(bloque)
        if flujo is None:
            datos.extend(bloque)
        else:
            exigir(flujo.read(len(bloque)) == bloque)
        faltan -= len(bloque)
    exigir(proceso.stdout.read(1) == b"\n" and suma.digest() == oid, "no-verificable")
    if flujo is not None:
        exigir(not flujo.read(1))
    return bytes(datos)


def esperado(leer, commit):
    """Del árbol real salen los nombres en bytes, las entradas del índice y su caché TREE."""
    archivos, carpetas = {}, set()

    def arbol(oid, prefijo, base):
        datos = leer(oid, b"tree")
        inicio, antes, hijos = 0, len(archivos), {}
        while inicio < len(datos):
            fin = datos.index(b"\0", inicio)
            modo, nombre = datos[inicio:fin].split(b" ", 1)
            objeto = datos[fin + 1:fin + 21]
            inicio = fin + 21
            ruta = prefijo + nombre
            exigir(nombre not in (b"", b".", b"..", b".git") and b"/" not in nombre
                   and ruta not in archivos and ruta not in carpetas and len(objeto) == 20)
            if modo == b"40000":
                carpetas.add(ruta)
                hijos[nombre] = arbol(objeto, ruta + b"/", nombre)
            else:
                exigir(modo in (b"100644", b"100755", b"120000"))
                archivos[ruta] = int(modo, 8), objeto
        cabecera = b"%s\0%d %d\n" % (base, len(archivos) - antes, len(hijos))
        return cabecera + oid + b"".join(hijos[n] for n in sorted(hijos, key=lambda n: (len(n), n)))

    raiz = leer(bytes.fromhex(commit), b"commit").partition(b"\n")[0]
    exigir(raiz.startswith(b"tree ") and len(raiz) == 45)
    cache = arbol(bytes.fromhex(raiz[5:].decode()), b"", b"")
    return archivos, carpetas, cache


def validar_indice(datos, archivos, cache):
    """Sólo DIRC v2 SHA-1 de etapa cero. Incluso una extensión opcional puede guardar trabajo."""
    cuerpo = datos[:-20]
    exigir(hashlib.sha1(cuerpo).digest() == datos[-20:], "no-verificable")
    exigir(cuerpo[:12] == b"DIRC\0\0\0\2" + len(archivos).to_bytes(4, "big"))
    pos = 12
    for nombre, (modo, oid) in sorted(archivos.items()):
        exigir(cuerpo[pos + 24:pos + 28] == modo.to_bytes(4, "big"))
        exigir(cuerpo[pos + 40:pos + 60] == oid)
        # Los cuatro bits altos (marcas y etapa) deben ser cero.
        exigir(cuerpo[pos + 60:pos + 62] == min(len(nombre), 4095).to_bytes(2, "big"))
        relleno = 8 - (62 + len(nombre)) % 8
        fin = pos + 62 + len(nombre) + relleno
        exigir(cuerpo[pos + 62:fin] == nombre + bytes(relleno))
        pos = fin
    exigir(cuerpo[pos:] in (b"", b"TREE" + len(cache).to_bytes(4, "big") + cache))


def exigir_sin_transformar(git, copia, registro, archivos):
    """Git escribe los blobs tal cual si ningún atributo pide otros finales, codificación o $Id$.

    Contesta con lo que vería «worktree add»: el índice, sus macros y también los atributos
    del usuario y del sistema, que el entorno aislado no apaga.
    """
    pedidos = ("eol", "ident", "working-tree-encoding")
    salida = git.git("check-attr", "--cached", "-z", "--stdin", *pedidos, aislado=True, text=False,
                     input=b"".join(ruta + b"\0" for ruta in archivos),
                     env_extra={"GIT_WORK_TREE": str(copia), "GIT_INDEX_FILE": str(registro / "index")})
    valores = salida.stdout.split(b"\0")[2::3]
    exigir(not salida.returncode and len(valores) == len(archivos) * len(pedidos), "no-verificable")
    exigir(set(valores) <= {b"unspecified", b"unset", b"lf"}, "no-verificable")


def leer_archivo(ruta):
    with directorio(ruta.parent) as padre, abrir(ruta.name, padre) as archivo:
        return archivo.read()


def registro_de(git, enlace, commit):
    datos = leer_archivo(enlace)
    ruta = Path(os.fsdecode(datos[8:-1]))
    exigir(datos == b"gitdir: " + os.fsencode(ruta) + b"\n"
           and ruta.parent == git.ruta.resolve() / "worktrees"
           and ruta.name.startswith(commit) and (ruta.name[len(commit):] or "0").isdigit(),
           "no-verificable")
    return ruta


def comparar_registro(registro, commit, enlace, esperado, *, faltantes=False):
    valores = {"HEAD": commit, "ORIG_HEAD": commit, "commondir": "../..", "gitdir": enlace}
    firmas = {}
    with directorio(registro) as fd:
        nombres = set(os.listdir(fd))
        admitidos = {*valores, "index", "refs"}
        exigir(nombres <= admitidos if faltantes else nombres == admitidos)
        for nombre in nombres:
            if nombre == "refs":
                with directorio(nombre, fd) as refs:
                    exigir(not os.listdir(refs))
                continue
            with abrir(nombre, fd) as archivo:
                firmas[nombre] = firma(os.fstat(archivo.fileno()))
                datos = archivo.read()
            if nombre == "index":
                validar_indice(datos, esperado[0], esperado[2])
            else:
                exigir(datos == os.fsencode(valores[nombre]) + b"\n")
    return firmas


def revisar(git, copia, registro, commit, enlace, *, faltantes=False):
    firmas = {}
    exigir_alcance(git, commit)
    with objetos(git) as leer:
        inventario = esperado(leer, commit)
        archivos, carpetas, _ = inventario
        if not faltantes:
            comparar_registro(registro, commit, enlace, inventario)

        def visitar(fd, prefijo):
            for nombre in os.listdir(fd):
                relativa = prefijo + os.fsencode(nombre)
                info = os.stat(nombre, dir_fd=fd, follow_symlinks=False)
                if relativa in carpetas:
                    with directorio(nombre, fd) as hijo:
                        visitar(hijo, relativa + b"/")
                elif relativa == b".git":
                    with abrir(nombre, fd) as archivo:
                        exigir(archivo.read() == b"gitdir: " + os.fsencode(registro) + b"\n")
                else:
                    exigir(relativa in archivos and info.st_nlink == 1)
                    modo, oid = archivos[relativa]
                    if stat.S_ISLNK(info.st_mode):
                        exigir(modo == 0o120000)
                        leer(oid, b"blob", io.BytesIO(os.readlink(os.fsencode(nombre), dir_fd=fd)))
                    else:
                        exigir(stat.S_ISREG(info.st_mode))
                        exigir(modo == (0o100755 if info.st_mode & stat.S_IXUSR else 0o100644))
                        with abrir(nombre, fd) as archivo:
                            leer(oid, b"blob", archivo)
                firmas[relativa] = firma(info)

        with directorio(copia) as fd:
            visitar(fd, b"")
        if not faltantes:
            exigir(len(firmas) == len(archivos) + len(carpetas) + 1)
            exigir_sin_transformar(git, copia, registro, archivos)
    return firmas, inventario
