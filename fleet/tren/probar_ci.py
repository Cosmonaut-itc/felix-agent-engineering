"""Reparte el discover del tren en procesos aislados y mide cada archivo."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic


PRUEBAS = Path(__file__).resolve().with_name("tests")
# Segundos medios por archivo de los dos Python en la corrida macOS 46817455631.
# Los pesos sólo ordenan el trabajo. Todo test*.py entra al reparto.
PESOS = {
    "test_activo": 332,
    "test_aterrizaje": 26,
    "test_checkout_operador": 598,
    "test_feedback": 34,
    "test_huecos": 89,
    "test_instalar_paquete": 48,
    "test_jale": 148,
    "test_juicio": 229,
    "test_revision_r1": 21,
    "test_sen_7115": 297,
    "test_sen_7120": 52,
    "test_sen_7280_cadena": 36,
    "test_sen_7280_espera": 44,
    "test_sen_7280_prelanzar": 204,
    "test_sen_7280_vistas": 21,
    "test_sen_7683": 16,
    "test_sen_7765_promocion": 107,
    "test_snapshot_operador": 579,
    "test_u13_injerto": 105,
    "test_u14_r1": 77,
    "test_u14_r2": 16,
    "test_u15_injerto": 30,
    "test_u15_r1": 30,
    "test_u15_r2": 20,
    "test_u16": 94,
    "test_u16_injerto": 46,
    "test_u16_r1": 98,
    "test_u17": 72,
    "test_u18": 131,
    "test_u18_injerto": 78,
    "test_u18_r1": 49,
    "test_u18_r2": 22,
    "test_u18_r3": 275,
    "test_ventanas": 68,
}
PESO_PREDETERMINADO = 10
# Todos heredan el gancho real de ContextoU18, con plazo de un segundo: corren sin compartir CPU.
EXCLUSIVAS = {"test_u18", "test_u18_injerto", "test_u18_r1", "test_u18_r2"}


def repartir(archivos, partes, procesos):
    """Asigna primero los archivos caros a los cupos con menor carga prevista."""
    cargas = [0] * (partes * procesos)
    reparto = [[] for _ in range(partes)]
    pesos = {a: PESOS.get(a.stem, PESO_PREDETERMINADO) for a in archivos}
    orden = sorted(archivos, key=lambda a: (
        -pesos[a] * (procesos if a.stem in EXCLUSIVAS else 1), a.name))
    for archivo in orden:
        cupo = min(range(len(cargas)), key=cargas.__getitem__)
        parte = cupo % partes
        cupos = range(parte, len(cargas), partes) if archivo.stem in EXCLUSIVAS else (cupo,)
        for i in cupos:
            cargas[i] += pesos[archivo]
        reparto[parte].append(archivo)
    return reparto


def probar(archivo):
    print(f"Arranca {archivo.name}", flush=True)
    inicio = monotonic()
    try:
        with TemporaryDirectory(prefix="tren-") as directorio:
            raiz = Path(directorio)
            entorno = dict(os.environ, HOME=directorio)
            for variable in ("CONFIG", "STATE", "DATA", "CACHE", "RUNTIME"):
                ruta = raiz / variable.lower()
                ruta.mkdir(mode=0o700)
                entorno[f"XDG_{variable}_HOME" if variable != "RUNTIME" else "XDG_RUNTIME_DIR"] = str(ruta)
            temporal = raiz / "tmp"
            temporal.mkdir()
            entorno["TMPDIR"] = str(temporal)
            resultado = subprocess.run(
                [sys.executable, "-I", "-m", "unittest", "discover",
                 "-s", str(PRUEBAS), "-p", archivo.name, "-v"],
                env=entorno, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace",
            )
    except OSError as error:
        return 0, monotonic() - inicio, False, str(error)
    resumen = re.findall(r"^Ran (\d+) tests? in [\d.]+s$", resultado.stdout, re.MULTILINE)
    cuenta = int(resumen[-1]) if resumen else 0
    return cuenta, monotonic() - inicio, resultado.returncode == 0 and cuenta > 0, resultado.stdout


def ejecutar(archivos, procesos):
    paralelos = []
    for archivo in archivos:
        if archivo.stem in EXCLUSIVAS:
            yield archivo, probar(archivo)
        else:
            paralelos.append(archivo)
    with ThreadPoolExecutor(max_workers=procesos) as ejecutor:
        pendientes = {ejecutor.submit(probar, archivo): archivo for archivo in paralelos}
        for pendiente in as_completed(pendientes):
            yield pendientes[pendiente], pendiente.result()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parte", type=int, default=1)
    parser.add_argument("--partes", type=int, default=1)
    parser.add_argument("--procesos", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.parte <= args.partes or args.procesos < 1:
        parser.error("se requiere 1 <= parte <= partes y procesos >= 1")

    archivos = [a for a in PRUEBAS.glob("test*.py") if a.is_file()]
    asignados = repartir(archivos, args.partes, args.procesos)[args.parte - 1]
    if not asignados:
        parser.error("la parte no tiene archivos de pruebas")

    print(f"Python {sys.version.split()[0]}, parte {args.parte}/{args.partes}, "
          f"{args.procesos} procesos, {len(asignados)} archivos", flush=True)
    total = 0
    fallos = []
    for archivo, (cuenta, segundos, ok, salida) in ejecutar(asignados, args.procesos):
        print(f"--- {archivo.name} ---\n{salida.rstrip()}")
        print(f"Archivo {archivo.name}: {cuenta} pruebas, {segundos:.3f}s, "
              f"{'OK' if ok else 'FALLO'}", flush=True)
        total += cuenta
        if not ok:
            fallos.append(archivo.name)

    print(f"Total parte {args.parte}/{args.partes}: {total} pruebas en {len(asignados)} archivos")
    if fallos:
        print("Archivos fallidos: " + ", ".join(sorted(fallos)))
    return bool(fallos)


if __name__ == "__main__":
    sys.exit(main())
