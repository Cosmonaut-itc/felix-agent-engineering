#!/usr/bin/python3 -I
"""Anota una vez por minuto la carga del desk, qué corre en cada grupo de Pueue y cuánta memoria usa.

Sólo lee. No decide, no pausa y no comparte estado con la guardia.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

DIAS = 14
NOMBRE = re.compile(r"\d{4}-\d{2}-\d{2}\.jsonl")
PRESIONES = (("cpu", "some"), ("io", "some"), ("io", "full"), ("memory", "some"))


def presion(proc):
    """PSI a 10 y 60 s, memoria libre en MiB y carga de 1 minuto."""
    medida = {}
    for recurso, clase in PRESIONES:
        for linea in (proc / "pressure" / recurso).read_text().splitlines():
            nombre, *campos = linea.split()
            if nombre == clase:
                valores = dict(campo.split("=") for campo in campos)
                medida[f"{recurso}_{clase}"] = [float(valores["avg10"]), float(valores["avg60"])]
    libre = next(linea for linea in (proc / "meminfo").read_text().splitlines() if linea.startswith("MemAvailable:"))
    medida["libre_mib"] = int(libre.split()[1]) // 1024
    medida["carga"] = float((proc / "loadavg").read_text().split()[0])
    return medida


def procesos(proc):
    """{pid: (padre, MiB residentes, orden)}. Omite el que termina durante la lectura."""
    pagina, vivos = os.sysconf("SC_PAGE_SIZE"), {}
    for carpeta in proc.iterdir():
        if not carpeta.name.isdigit():
            continue
        try:
            padre = int((carpeta / "stat").read_text().rpartition(")")[2].split()[1])
            residente = int((carpeta / "statm").read_text().split()[1]) * pagina / 2**20
            orden = (carpeta / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        except (OSError, IndexError, ValueError):
            continue
        vivos[int(carpeta.name)] = (padre, residente, orden)
    return vivos


def memoria(vivos, daemon, orden):
    """MiB del árbol cuya raíz es el hijo del daemon que corre `orden`; None si no hay uno solo."""
    # El proceso puede reemplazarse al arrancar, pero conserva la carpeta propia de su corrida.
    carpetas = re.findall(r"/\S+/", orden)
    raices = [pid for pid, (padre, _, suya) in vivos.items()
              if padre == daemon and carpetas and carpetas[-1] in suya]
    if len(raices) != 1:
        return None
    hijos = {}
    for pid, (padre, _, _) in vivos.items():
        hijos.setdefault(padre, []).append(pid)
    total, cola = 0, raices
    while cola:
        pid = cola.pop()
        total += vivos[pid][1]
        cola += hijos.get(pid, ())
    return round(total)


def grupos(fila, vivos, daemon):
    """Por grupo: si está abierto, cuántas esperan y la memoria de cada tarea que corre."""
    resumen = {nombre: {"abierto": grupo["status"] == "Running", "fila": 0, "corren": {}}
               for nombre, grupo in fila["groups"].items()}
    for ident, tarea in fila["tasks"].items():
        grupo = resumen.get(tarea["group"])
        if grupo is None:
            continue
        if "Queued" in tarea["status"]:
            grupo["fila"] += 1
        elif "Running" in tarea["status"]:
            grupo["corren"][ident] = memoria(vivos, daemon, tarea["command"])
    return resumen


def anotar(carpeta, medida, ahora):
    """Añade una línea al archivo del día y quita los de más de DIAS días."""
    carpeta.mkdir(parents=True, exist_ok=True)
    with (carpeta / f"{ahora:%Y-%m-%d}.jsonl").open("a") as archivo:
        archivo.write(json.dumps(medida, separators=(",", ":")) + "\n")
    limite = f"{ahora - timedelta(days=DIAS):%Y-%m-%d}.jsonl"
    for viejo in carpeta.iterdir():
        if NOMBRE.fullmatch(viejo.name) and viejo.name < limite:
            viejo.unlink()


def main(home=Path.home(), proc=Path("/proc"), pid=Path(f"/run/user/{os.getuid()}/pueue.pid"), ahora=None):
    ahora = ahora or datetime.now(timezone.utc)
    medida, codigo = {"utc": f"{ahora:%Y-%m-%dT%H:%M:%SZ}", **presion(proc)}, 0
    try:
        salida = subprocess.run([home / ".local/bin/pueue", "status", "--json"], check=True,
                                capture_output=True, text=True, timeout=20).stdout
        daemon = int(pid.read_text())
        medida["grupos"] = grupos(json.loads(salida), procesos(proc), daemon)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        # El error puede citar la fila, que guarda variables de entorno: sólo se anota su tipo.
        medida["error"], codigo = type(error).__name__, 1
    anotar(home / ".local/state/pao/pueue-medidas", medida, ahora)
    return codigo


if __name__ == "__main__":
    sys.exit(main())
