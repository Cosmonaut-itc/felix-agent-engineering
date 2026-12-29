"""Aparta la copia, deja su registro al alcance de Git y revisa antes de borrar."""
import os
from pathlib import Path
import stat
import subprocess

from disco import asentar, crear_carpeta, directorio, existe, firma, mover
from git_ops import FalloGit
from revision import (Conservar, comparar_registro, exigir, exigir_alcance, leer_archivo,
                      registro_de, revisar)


ERRORES = (OSError, FalloGit, ValueError, RecursionError, subprocess.SubprocessError)


def quitar(raiz, firmas):
    """Las firmas están en postorden. rmdir también protege lo que apareció tras la revisión."""
    with directorio(raiz) as base:
        for relativa, vista in firmas.items():
            ruta = Path(os.fsdecode(relativa))
            with directorio(ruta.parent, base) as fd:
                info = os.stat(ruta.name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    exigir((info.st_dev, info.st_ino) == vista[:2])
                    os.rmdir(ruta.name, dir_fd=fd)
                else:
                    exigir(firma(info) == vista)
                    os.unlink(ruta.name, dir_fd=fd)
        asentar(base)


class Apartado:
    """Una copia apartada no vuelve a su ruta: se termina de borrar o se queda aquí.

    Mientras gitdir nombre el centinela, ni prune ni gc se llevan su registro y su índice.
    """

    def __init__(self, git, carpeta, origen):
        self.git, self.carpeta, self.origen = git, carpeta, origen
        self.commit = origen.name
        self.centinela = carpeta / ".git"
        self.copia = carpeta / "copia"
        self.borrando = carpeta / "borrando"
        self.retirado = carpeta / "registro"

    def fijar(self, ruta, datos):
        temporal = self.carpeta / "nuevo"
        with temporal.open("xb") as archivo:
            archivo.write(datos)
            archivo.flush()
            asentar(archivo.fileno())
        mover(temporal, ruta, reemplazar=ruta.name == "gitdir")

    def nombra(self, registro, enlace):
        return leer_archivo(registro / "gitdir") == os.fsencode(enlace) + b"\n"

    def apartar(self, registro, identidad):
        for carpeta in (self.carpeta.parents[1], self.carpeta.parent, self.carpeta):
            crear_carpeta(carpeta)
        self.fijar(self.centinela, b"gitdir: " + os.fsencode(registro) + b"\n")
        self.fijar(registro / "gitdir", os.fsencode(self.centinela) + b"\n")
        mover(self.origen, self.copia)
        exigir(os.path.samestat(self.copia.lstat(), identidad), "no-verificable")

    def restaurar(self, registro, seco):
        """La copia no llegó a moverse, o ya se borró entera."""
        enlace = self.origen / ".git"
        if registro and existe(registro) and self.nombra(registro, self.centinela):
            exigir(registro_de(self.git, enlace, self.commit) == registro, "no-verificable")
            if not seco:
                self.fijar(registro / "gitdir", os.fsencode(enlace) + b"\n")
        if not seco:
            self.soltar()

    def soltar(self):
        self.centinela.unlink(missing_ok=True)
        self.carpeta.rmdir()
        with directorio(self.carpeta.parent) as padre:
            asentar(padre)

    def terminar(self, retener, inspeccionar, seco=False):
        """True si borró la copia. En seco sólo comprueba si podría."""
        with directorio(self.carpeta) as fd:
            fase = set(os.listdir(fd))
            exigir(fase <= {".git", "nuevo", "copia", "borrando", "registro"}
                   and not fase >= {"copia", "borrando"}, "no-verificable")
            if "nuevo" in fase and not seco:
                os.unlink("nuevo", dir_fd=fd)
        registro = registro_de(self.git, self.centinela, self.commit) if ".git" in fase else None
        # El nombre de Git queda libre para el tick y nadie más encuentra el reservado.
        reserva = registro and registro.with_name("podando-" + registro.name)
        entera = "copia" in fase
        if not entera and "borrando" not in fase:
            exigir("registro" not in fase and not (reserva and existe(reserva)), "no-verificable")
            self.restaurar(registro, seco)
            return False

        exigir(registro is not None and not (entera and "registro" in fase), "no-verificable")
        if entera and retener():
            raise Conservar("referencia-viva")
        lugar = next(filter(existe, (self.retirado, reserva, registro)), None)
        if not entera and lugar == registro and not self.nombra(registro, self.centinela):
            # El propio ya se quitó y otro tick reutilizó su nombre.
            exigir(registro_de(self.git, self.origen / ".git", self.commit) == registro, "no-verificable")
            lugar = None
        # Inspeccionar tarda: el alcance y el contenido se miran después.
        raiz = self.copia if entera else self.borrando
        exigir(not inspeccionar(raiz) and not (lugar and inspeccionar(lugar)), "ocupado")
        firmas, inventario = revisar(self.git, raiz, registro, self.commit, self.centinela,
                                     faltantes=not entera)
        if lugar and not entera:
            comparar_registro(lugar, self.commit, self.centinela, inventario,
                              faltantes=lugar == self.retirado)
        if seco:
            return False

        if entera:
            mover(self.copia, self.borrando)
        quitar(self.borrando, firmas)
        if lugar:
            self.borrar_registro(lugar, reserva, inventario, inspeccionar)
        self.borrando.rmdir()
        with directorio(self.carpeta) as fd:
            asentar(fd)
        self.soltar()
        return True

    def borrar_registro(self, lugar, reserva, inventario, inspeccionar):
        if lugar != self.retirado:
            if lugar != reserva:
                mover(lugar, reserva)
            exigir(not inspeccionar(reserva), "ocupado")
            comparar_registro(reserva, self.commit, self.centinela, inventario)
            # Hasta aquí su HEAD protege el commit aunque ya no quede otra referencia.
            exigir_alcance(self.git, self.commit)
            mover(reserva, self.retirado)
        firmas = comparar_registro(self.retirado, self.commit, self.centinela, inventario, faltantes=True)
        quitar(self.retirado, firmas)
        if existe(self.retirado / "refs"):
            (self.retirado / "refs").rmdir()
        self.retirado.rmdir()
        with directorio(self.carpeta) as padre:
            asentar(padre)
