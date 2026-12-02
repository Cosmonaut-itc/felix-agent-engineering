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
# Segundos medios entre archivos en los logs de macOS de main del 1-dic.
# Los pesos sólo ordenan el trabajo. Todo test*.py entra al reparto.
PESOS = {
    "test_activo": 207,
    "test_aterrizaje": 18,
    "test_checkout_operador": 70,
    "test_feedback": 20,
    "test_huecos": 52,
    "test_instalar_paquete": 45,
    "test_jale": 152,
    "test_juicio": 133,
    "test_sen_7115": 181,
    "test_sen_7120": 17,
    "test_sen_7280_cadena": 72,
    "test_sen_7280_prelanzar": 134,
    "test_sen_7280_vistas": 16,
    "test_sen_7765_promocion": 70,
    "test_snapshot_operador": 752,
    "test_u13_injerto": 67,
    "test_u14_r1": 43,
    "test_u15_injerto": 26,
    "test_u15_r1": 21,
    "test_u15_r2": 16,
    "test_u16": 59,
    "test_u16_injerto": 38,
    "test_u16_r1": 60,
    "test_u17": 45,
    "test_u18": 79,
    "test_u18_injerto": 37,
    "test_u18_r1": 26,
    "test_u18_r3": 159,
    "test_ventanas": 31,
}
PESO_PREDETERMINADO = 10


def repartir(archivos, partes, procesos):
    """Asigna primero los archivos caros a los cupos con menor carga prevista."""
    cargas = [0] * (partes * procesos)
    reparto = [[] for _ in range(partes)]
    for archivo in sorted(archivos, key=lambda a: (-PESOS.get(a.stem, PESO_PREDETERMINADO), a.name)):
        peso = PESOS.get(archivo.stem, PESO_PREDETERMINADO)
        cupo = min(range(len(cargas)), key=cargas.__getitem__)
        cargas[cupo] += peso
        reparto[cupo % partes].append(archivo)
    return reparto


def probar(archivo):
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
    with ThreadPoolExecutor(max_workers=args.procesos) as ejecutor:
        pendientes = {ejecutor.submit(probar, archivo): archivo for archivo in asignados}
        for pendiente in as_completed(pendientes):
            nombre = pendientes[pendiente].name
            cuenta, segundos, ok, salida = pendiente.result()
            print(f"--- {nombre} ---\n{salida.rstrip()}")
            print(f"Archivo {nombre}: {cuenta} pruebas, {segundos:.3f}s, "
                  f"{'OK' if ok else 'FALLO'}", flush=True)
            total += cuenta
            if not ok:
                fallos.append(nombre)

    print(f"Total parte {args.parte}/{args.partes}: {total} pruebas en {len(asignados)} archivos")
    if fallos:
        print("Archivos fallidos: " + ", ".join(sorted(fallos)))
    return bool(fallos)


if __name__ == "__main__":
    sys.exit(main())
