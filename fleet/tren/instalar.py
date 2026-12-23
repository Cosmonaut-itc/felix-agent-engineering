#!/usr/bin/env python3
"""Prepara LaunchAgents del tren; cargar es explícito."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import tempfile
from typing import Iterator, Optional
import uuid


def repositorio(valor: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", valor):
        raise argparse.ArgumentTypeError("repo debe ser owner/repo")
    return valor


def etiqueta(repo: str) -> str:
    # El hash evita colisiones entre nombres con puntos, guiones o barras.
    return "local.pao.tren." + hashlib.sha256(repo.encode("utf-8")).hexdigest()


def entorno(home: Path) -> dict[str, str]:
    detectadas = set()
    for programa in ("python3", "gh", "git"):
        ruta = shutil.which(programa)
        if ruta is None:
            raise ValueError("falta en PATH: " + programa)
        detectadas.add(str(Path(ruta).absolute().parent))
    # Mantener la precedencia original: el directorio de python3 también puede
    # contener otros gh/git y no debe adelantarse a los ejecutables detectados.
    rutas = [str(Path(p).absolute()) for p in os.get_exec_path()
             if str(Path(p).absolute()) in detectadas]
    rutas.extend(str(p) for p in (home / ".local/bin", Path("/opt/homebrew/bin"),
                  Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin"),
                  Path("/usr/sbin"), Path("/sbin")))
    resultado = {"HOME": str(home), "PATH": os.pathsep.join(dict.fromkeys(rutas))}
    for variable, defecto in (("XDG_STATE_HOME", ".local/state"),
                              ("XDG_CONFIG_HOME", ".config"),
                              ("XDG_DATA_HOME", ".local/share"),
                              ("XDG_CACHE_HOME", ".cache")):
        ruta = Path(os.environ.get(variable) or home / defecto)
        if not ruta.is_absolute():
            raise ValueError(variable + " debe ser absoluto")
        resultado[variable] = str(ruta)
    return resultado


def renderizar(repo: str, home: Path, activo: bool = False) -> dict:
    variables = entorno(home)
    logs = Path(variables["XDG_STATE_HOME"]) / "pao-tren/launchd" / etiqueta(repo)
    return {
        "Label": etiqueta(repo),
        "ProgramArguments": [str(home / ".local/bin/pao-tren"),
                             "tick", "--repo", repo, *([] if activo else ["--seco"])],
        "StartInterval": 120,
        "RunAtLoad": True,
        "StandardOutPath": str(logs / "stdout.log"),
        "StandardErrorPath": str(logs / "stderr.log"),
        "EnvironmentVariables": variables,
    }


def sello() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid.uuid4().hex


def atomico(ruta: Path, contenido: bytes, modo: int = 0o600) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporal = tempfile.mkstemp(prefix=ruta.name + ".", suffix=".tmp",
                                           dir=str(ruta.parent))
    # Si falla la escritura se conserva el temporal para inspección; no se borra nada.
    with os.fdopen(descriptor, "wb") as salida:
        os.fchmod(salida.fileno(), modo)
        salida.write(contenido)
        salida.flush()
        os.fsync(salida.fileno())
    os.replace(temporal, ruta)


@contextmanager
def bloquear(estado: Path, label: str) -> Iterator[None]:
    estado.mkdir(parents=True, exist_ok=True)
    with (estado / (label + ".instalacion.lock")).open("a") as candado:
        fcntl.flock(candado, fcntl.LOCK_EX)
        yield


def ejecutar(argv: list[str], *, comprobar: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(argv, check=comprobar, capture_output=True, text=True, timeout=30)


def detener(servicio: str) -> bool:
    cargado = ejecutar(["launchctl", "print", servicio], comprobar=False).returncode == 0
    if cargado:
        ejecutar(["launchctl", "bootout", servicio])
    return cargado


def retirar_unidad(ruta: Path, dominio: str) -> None:
    detener(dominio + "/" + ruta.stem)
    if ruta.exists():
        destino = ruta.with_name(ruta.name + ".retirado-" + sello())
        ruta.rename(destino)
        print("retirado: " + str(destino))


def instalar_unidad(unidad: dict, ruta: Path, dominio: str, cargar: bool) -> None:
    contenido = plistlib.dumps(unidad, sort_keys=True)
    cambiado = not ruta.exists() or ruta.read_bytes() != contenido
    Path(unidad["StandardOutPath"]).parent.mkdir(parents=True, exist_ok=True)
    if cambiado:
        if ruta.exists():
            respaldo = ruta.with_name(ruta.name + ".bak-" + sello())
            shutil.copy2(ruta, respaldo)
            print("respaldo: " + str(respaldo))
        atomico(ruta, contenido)
    bootstrap = ["launchctl", "bootstrap", dominio, str(ruta)]
    print("plist: " + str(ruta))
    print(shlex.join(bootstrap))
    if cargar:
        # El servicio puede seguir con un plist anterior preparado sin --cargar.
        detener(dominio + "/" + unidad["Label"])
        ejecutar(bootstrap)


def instalar(repo: str, retirar: bool = False, cargar: bool = False, activo: bool = False,
             vigia: bool = False, resumen: bool = False) -> None:
    if vigia and not activo:
        raise ValueError("--vigia requiere --activo")
    home = Path.home()
    label = etiqueta(repo)
    ruta = home / "Library/LaunchAgents" / (label + ".plist")
    label_vigia = label + ".vigia"
    ruta_vigia = ruta.with_name(label_vigia + ".plist")
    label_resumen = "local.pao.tren.resumen"
    ruta_resumen = ruta.with_name(label_resumen + ".plist")
    estado = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "pao-tren"
    if not estado.is_absolute():
        raise ValueError("XDG_STATE_HOME debe ser absoluto")
    dominio = "gui/" + str(os.getuid())
    with bloquear(estado, label):
        if retirar:
            if ruta_vigia.exists():
                retirar_unidad(ruta_vigia, dominio)
            retirar_unidad(ruta, dominio)
            if resumen and ruta_resumen.exists():
                retirar_unidad(ruta_resumen, dominio)
            return
        unidad = renderizar(repo, home, activo)
        binario = Path(unidad["ProgramArguments"][0])
        if not binario.is_file() or not os.access(binario, os.X_OK):
            raise ValueError("instala primero pao-tren con bin/pao sync --no-plugins --no-schedule")
        instalar_unidad(unidad, ruta, dominio, cargar)
        if vigia:
            logs = Path(unidad["StandardOutPath"]).parent.with_name(label_vigia)
            unidad_vigia = dict(unidad, Label=label_vigia,
                               ProgramArguments=[str(binario), "vigia", "--repo", repo],
                               StartInterval=20, RunAtLoad=False,
                               StandardOutPath=str(logs / "stdout.log"),
                               StandardErrorPath=str(logs / "stderr.log"))
            instalar_unidad(unidad_vigia, ruta_vigia, dominio, cargar)
        if resumen:
            logs = Path(unidad["StandardOutPath"]).parent.with_name(label_resumen)
            # Una vez al día a las 06:10 locales y al cargar: escribe el día UTC anterior.
            unidad_resumen = dict(unidad, Label=label_resumen,
                                  ProgramArguments=[str(binario), "resumen", "--dia", "ayer", "--escribir"],
                                  StartCalendarInterval={"Hour": 6, "Minute": 10},
                                  StandardOutPath=str(logs / "stdout.log"),
                                  StandardErrorPath=str(logs / "stderr.log"))
            del unidad_resumen["StartInterval"]
            instalar_unidad(unidad_resumen, ruta_resumen, dominio, cargar)


ETIQUETA_GUARDIA = "local.pao.tren.guardia"


def instalar_guardia(retirar: bool = False, cargar: bool = False) -> None:
    """Una sola unidad para todos los repos: la guardia recorre los inscritos activos."""
    home = Path.home()
    ruta = home / "Library/LaunchAgents" / (ETIQUETA_GUARDIA + ".plist")
    estado = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "pao-tren"
    if not estado.is_absolute():
        raise ValueError("XDG_STATE_HOME debe ser absoluto")
    dominio = "gui/" + str(os.getuid())
    with bloquear(estado, ETIQUETA_GUARDIA):
        if retirar:
            retirar_unidad(ruta, dominio)
            return
        variables = entorno(home)
        binario = home / ".local/bin/pao-tren"
        if not binario.is_file() or not os.access(binario, os.X_OK):
            raise ValueError("instala primero pao-tren con bin/pao sync --no-plugins --no-schedule")
        # Sin `claude` en el PATH de la unidad, cada episodio gastaría sus dos intentos en error-agente.
        if shutil.which("claude", path=variables["PATH"]) is None:
            raise ValueError("falta claude en el PATH de la unidad: " + variables["PATH"])
        logs = Path(variables["XDG_STATE_HOME"]) / "pao-tren/launchd" / ETIQUETA_GUARDIA
        unidad = {"Label": ETIQUETA_GUARDIA, "ProgramArguments": [str(binario), "guardia"],
                  "StartInterval": 300, "RunAtLoad": False,
                  "StandardOutPath": str(logs / "stdout.log"),
                  "StandardErrorPath": str(logs / "stderr.log"),
                  "EnvironmentVariables": variables}
        instalar_unidad(unidad, ruta, dominio, cargar)


ETIQUETA_VENTANAS = "local.pao.tren.ventanas"
ETIQUETA_ARCHIVABLES = "local.pao.tren.archivables"


def instalar_archivables(retirar=False, cargar=False):
    home = Path.home()
    variables = entorno(home)
    estado = Path(variables["XDG_STATE_HOME"]) / "pao-tren"
    ruta = home / "Library/LaunchAgents" / (ETIQUETA_ARCHIVABLES + ".plist")
    dominio = "gui/" + str(os.getuid())
    with bloquear(estado, ETIQUETA_ARCHIVABLES):
        if retirar:
            retirar_unidad(ruta, dominio)
            return
        binario = home / ".local/bin/pao-tren"
        if not binario.is_file() or not os.access(binario, os.X_OK):
            raise ValueError("instala primero pao-tren con bin/pao sync --no-plugins --no-schedule")
        logs = estado / "launchd" / ETIQUETA_ARCHIVABLES
        unidad = {"Label": ETIQUETA_ARCHIVABLES,
                  "ProgramArguments": [str(binario), "archivables"],
                  "StartInterval": 3600,
                  "StandardOutPath": str(logs / "stdout.log"),
                  "StandardErrorPath": str(logs / "stderr.log"),
                  "EnvironmentVariables": variables}
        instalar_unidad(unidad, ruta, dominio, cargar)


def renderizar_ventanas(home: Path) -> dict:
    """Un solo agente para todos los repos: `pao-tren ventanas` recorre los inscritos activos."""
    variables = entorno(home)
    logs = Path(variables["XDG_STATE_HOME"]) / "pao-tren/launchd" / ETIQUETA_VENTANAS
    return {
        "Label": ETIQUETA_VENTANAS,
        "ProgramArguments": [str(home / ".local/bin/pao-tren"), "ventanas"],
        "StartInterval": 120,
        "RunAtLoad": True,
        "StandardOutPath": str(logs / "stdout.log"),
        "StandardErrorPath": str(logs / "stderr.log"),
        "EnvironmentVariables": variables,
    }


def instalar_ventanas(retirar: bool = False, cargar: bool = False) -> None:
    home = Path.home()
    ruta = home / "Library/LaunchAgents" / (ETIQUETA_VENTANAS + ".plist")
    estado = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "pao-tren"
    if not estado.is_absolute():
        raise ValueError("XDG_STATE_HOME debe ser absoluto")
    dominio = "gui/" + str(os.getuid())
    with bloquear(estado, ETIQUETA_VENTANAS):
        if retirar:
            retirar_unidad(ruta, dominio)
            return
        unidad = renderizar_ventanas(home)
        binario = Path(unidad["ProgramArguments"][0])
        if not binario.is_file() or not os.access(binario, os.X_OK):
            raise ValueError("instala primero pao-tren con bin/pao sync --no-plugins --no-schedule")
        instalar_unidad(unidad, ruta, dominio, cargar)


MARCA_GANCHO = "# pao-tren: gancho del candado del programa".encode()
# Con 2.43, un `pull --rebase` divergente llama al gancho cuando ya cambió los archivos. 2.51 llama antes.
GIT_MINIMO = (2, 51)


def version_git() -> tuple:
    return tuple(int(n) for n in ejecutar(["git", "version"]).stdout.split()[2].split(".")[:2])


def instalar_gancho(retirar: bool = False) -> None:
    """Copia el gancho que exige el candado: un enlace moriría al volver a una versión sin él."""
    checkout = (Path.home() / ".local/bin/pao-tren").resolve(strict=True).parents[2]
    origen = checkout / "fleet/tren/ganchos/reference-transaction"
    if not (checkout / ".git").is_dir():
        raise ValueError("pao-tren no enlaza a un checkout principal: " + str(checkout))
    ruta = checkout / ".git/hooks/reference-transaction"
    efectiva = checkout / ejecutar(["git", "-C", str(checkout), "rev-parse", "--git-path",
                                    "hooks/reference-transaction"]).stdout.strip()
    if efectiva != ruta:
        raise ValueError("core.hooksPath desvía los ganchos a " + str(efectiva.parent))
    propio = ruta.is_file() and not ruta.is_symlink() and MARCA_GANCHO in ruta.read_bytes().splitlines()
    if os.path.lexists(ruta) and not propio:
        raise ValueError("ya hay otro gancho y no se toca: " + str(ruta))
    if retirar:
        if propio:
            ruta.unlink()
        print("gancho retirado: " + str(ruta))
        return
    if version_git() < GIT_MINIMO:
        raise ValueError("el gancho necesita Git %d.%d o posterior" % GIT_MINIMO)
    if not origen.is_file():
        raise ValueError("el checkout instalado no trae el gancho: " + str(origen))
    atomico(ruta, origen.read_bytes(), 0o755)
    print("gancho: " + str(ruta))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=repositorio)
    accion = parser.add_mutually_exclusive_group()
    accion.add_argument("--retirar", action="store_true", help="bootout y renombrar, sin borrar")
    accion.add_argument("--cargar", action="store_true", help="ejecutar también launchctl bootstrap")
    parser.add_argument("--activo", action="store_true", help="tick activo, sin --seco")
    parser.add_argument("--vigia", action="store_true", help="instalar el vigía del tick activo")
    parser.add_argument("--resumen", action="store_true",
                        help="instalar el resumen diario (con --retirar, retirarlo)")
    parser.add_argument("--guardia", action="store_true",
                        help="instalar o retirar la guardia (sin --repo): despierta un agente sólo "
                             "si el tren queda detenido sin regla")
    parser.add_argument("--ventanas", action="store_true",
                        help="instalar el agente de ventanas de migración, común a todos los repos")
    parser.add_argument("--archivables", action="store_true",
                        help="instalar o retirar la pasada horaria (sin --repo)")
    parser.add_argument("--gancho", action="store_true",
                        help="exigir el candado para actualizar el checkout instalado (sin --repo)")
    args = parser.parse_args(argv)
    if args.gancho:
        if (args.repo or args.activo or args.vigia or args.resumen or args.ventanas or args.guardia
                or args.archivables or args.cargar):
            parser.error("--gancho sólo se combina con --retirar")
        try:
            instalar_gancho(args.retirar)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            parser.exit(2, "error de instalación: " + str(exc) + "\n")
        return 0
    if args.archivables:
        if args.repo or args.activo or args.vigia or args.resumen or args.ventanas or args.guardia:
            parser.error("--archivables se instala por separado")
        try:
            instalar_archivables(args.retirar, args.cargar)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            parser.exit(2, "error de instalación: " + str(exc) + "\n")
        return 0
    if args.guardia:
        if args.repo or args.activo or args.vigia or args.resumen or args.ventanas:
            parser.error("--guardia no se combina con --repo, --activo, --vigia, --resumen ni --ventanas")
        try:
            instalar_guardia(args.retirar, args.cargar)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            parser.exit(2, "error de instalación: " + str(exc) + "\n")
        return 0
    if args.ventanas and (args.repo or args.activo or args.vigia or args.resumen):
        parser.error("--ventanas no se combina con --repo, --activo, --vigia ni --resumen")
    if not args.ventanas and args.repo is None:
        parser.error("--repo es obligatorio sin --guardia, --ventanas, --archivables ni --gancho")
    if args.activo and args.retirar:
        parser.error("--activo no se combina con --retirar")
    if args.vigia and not args.activo:
        parser.error("--vigia requiere --activo")
    try:
        if args.ventanas:
            instalar_ventanas(args.retirar, args.cargar)
            return 0
        instalar(args.repo, args.retirar, args.cargar, args.activo, args.vigia, args.resumen)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(2, "error de instalación: " + str(exc) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
