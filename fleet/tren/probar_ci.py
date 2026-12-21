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
# Segundos medios por archivo de los dos Python en la corrida macOS 50702591850 (PR 345).
# Los pesos sólo ordenan el trabajo. Todo test*.py entra al reparto.
PESOS = {
    "test_activo": 330,
    "test_apartados": 827,
    "test_aterrizaje": 25,
    "test_barrera_ci": 663,
    "test_caducidades": 138,
    "test_checkout_operador": 851,
    "test_conciliacion": 383,
    "test_continuaciones_caidas": 442,
    "test_continuaciones_gancho": 247,
    "test_continuaciones_ledger": 40,
    "test_continuaciones_propiedad": 190,
    "test_continuaciones_tick": 174,
    "test_continuidad": 406,
    "test_continuidad_main": 212,
    "test_feedback": 32,
    "test_guardas_recuperacion": 23,
    "test_huecos": 99,
    "test_instalar_paquete": 49,
    "test_jale": 182,
    "test_juicio": 247,
    "test_juicio_promocion": 394,
    "test_noche": 126,
    "test_obligaciones": 754,
    "test_reanudacion": 185,
    "test_reconciliacion_ci": 190,
    "test_recuperacion_main": 369,
    "test_recuperacion_obligaciones": 217,
    "test_revision_r1": 18,
    "test_sen_7115": 411,
    "test_sen_7120": 66,
    "test_sen_7280_cadena": 40,
    "test_sen_7280_espera": 40,
    "test_sen_7280_prelanzar": 180,
    "test_sen_7280_vistas": 21,
    "test_sen_7683": 28,
    "test_sen_7765_promocion": 107,
    "test_sen_8613": 27,
    "test_sen_8623": 49,
    "test_sen_9726_79": 95,
    "test_snapshot_operador": 641,
    "test_u13_injerto": 112,
    "test_u14_r1": 65,
    "test_u14_r2": 17,
    "test_u15_injerto": 41,
    "test_u15_r1": 31,
    "test_u15_r2": 33,
    "test_u16": 106,
    "test_u16_injerto": 55,
    "test_u16_r1": 97,
    "test_u17": 88,
    "test_u18": 117,
    "test_u18_injerto": 54,
    "test_u18_r1": 35,
    "test_u18_r2": 19,
    "test_u18_r3": 591,
    "test_ventanas": 60,
    "test_vigencia": 366,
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
