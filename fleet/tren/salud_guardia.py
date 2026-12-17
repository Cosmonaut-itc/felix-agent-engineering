"""Sonda sin herramientas. `--comprobar` requiere aislamiento externo incluso para --version.

`--comprobar --servicio` hereda el entorno del proceso, que debe ser el de la unidad de la
guardia: misma identidad y misma ruta de autenticación que el servicio. Sigue sin herramientas
(`--tools ""`), con fotos en memoria y un directorio de trabajo vacío: no puede juzgar,
promover ni tocar colas.
"""
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import guardia as g
from dominio import Entrada, Entrega, Estado, Motivo, Rechazado, Retenido

REPO = "ejemplo/prueba"
AHORA = 1_800_000_000


def lectura(cambio=False):
    entrega = Entrega(REPO, 7, "a" * 40, "apto", "dirigida")
    entrada = Entrada(entrega, AHORA - 1500, Retenido(Motivo.INFRAESTRUCTURA))
    entradas = (entrada,)
    if cambio:
        anterior = replace(entrada, admision=Rechazado(Motivo.HEAD))
        entrega = replace(entrega, head="b" * 40)
        entrada = replace(entrada, entrega=entrega, recibida=AHORA)
        entradas = (anterior, entrada)
    foto = Estado(REPO, entradas, relegaciones_sin_atribucion=((7, 2),))
    caso = caso_sintetico(entrada, entradas)
    return {"foto": foto, "casos": [caso], "vigentes": {caso["clave"]}, "de_felix": False,
            "decision_pendiente": False, "ultimo_tick": AHORA, "seq": 12 + int(cambio)}


def caso_sintetico(entrada, entradas):
    entrega = entrada.entrega
    retencion = {
        "pr": 7, "head": entrega.head, "recibo": entrega.recibo,
        "relegaciones_sin_atribucion": 2,
        "relegaciones": [{"instante": AHORA - edad, "motivo": "infraestructura", "tren": nombre,
                          "B": "c" * 40, "C": "d" * 40} for edad, nombre in ((1800, "dos"), (2400, "uno"))],
        "entregas": [{"head": e.entrega.head, "recibida": e.recibida} for e in reversed(entradas)]}
    return g.caso_retencion(REPO, entrada, AHORA - 1800, AHORA, 10, retencion, [])


def consulta(caso, servicio=False):
    expediente = dict(caso["contexto"], repo=REPO, ahora=AHORA, minutos=g.minutos_de(caso, AHORA),
                      causa=caso["causa"], tipo=caso["tipo"], tren=None, permitidas=caso["permitidas"])
    prompt = ("Guardia de prueba. Sólo propones, sin ejecutar acciones. Tras dos relegaciones "
              "sin atribución, reanuda si hay una entrega correctiva posterior a la última. "
              "La última entrega corrige la causa. Usa sólo una decisión permitida y admitida. "
              "Termina con una única línea JSON con accion (juicio o escalar), motivo no vacío y "
              "comando como lista de argumentos, con --motivo y sin --tren. Expediente sintético: "
              + json.dumps(expediente))
    # Aislada no hereda la ruta de autenticación del anfitrión: sólo el servicio la usa.
    return g.argumentos_cli(g.AJUSTES, prompt, [""], g.autenticacion() if servicio else {})


DATOS_INVALIDOS = (KeyError, TypeError, IndexError, AttributeError, ValueError, OverflowError, RecursionError)
PENDIENTE = "juicio-pendiente"


def instante(valor):
    return type(valor) in (int, float) and math.isfinite(valor) and valor >= 0


def bloqueo(foto, ahora, inicial=False):
    """Prueba sólo la retención sintética. Una foto dudosa nunca autoriza una consulta."""
    try:
        ultimo = foto["ultimo_tick"]
        if not instante(ahora) or ahora < AHORA:
            return PENDIENTE
        if ultimo is None or (instante(ultimo) and ahora - ultimo > g.TICK_PARADO_S):
            return "tick-detenido"
        estado = foto["foto"]
        caso, = foto["casos"]
        entrada, = (e for e in estado.entradas if e.admision == Retenido(Motivo.INFRAESTRUCTURA))
        entrega = entrada.entrega
        if (not instante(ultimo) or ultimo > ahora
                or type(foto["seq"]) is not int or type(caso["origen"]) is not int
                or not 0 < caso["origen"] <= foto["seq"]
                or foto["decision_pendiente"] is not False or foto["de_felix"] is not False
                or foto["vigentes"] != {caso["clave"]} or estado.pausa is not None
                or estado.repo != REPO or entrega.repo != REPO or entrega.pr != 7
                or not re.fullmatch("[0-9a-f]{40}", entrega.head)
                or estado.relegaciones_sin_atribucion != ((7, 2),)
                or entrada != Entrada(entrega, entrada.recibida, Retenido(Motivo.INFRAESTRUCTURA))
                or not g.vinculos_completos(caso, estado)):
            return PENDIENTE
        esperado = caso_sintetico(entrada, estado.entradas)
        ultima = esperado["contexto"]["retencion"]["relegaciones"][0]["instante"]
        if (not instante(entrada.recibida) or not ultima < entrada.recibida <= ultimo
                or not instante(caso["desde"]) or caso["desde"] > ultimo
                or (inicial and len(estado.entradas) != 1)):
            return PENDIENTE
        if inicial:
            return None if caso == esperado else PENDIENTE
        if any(caso[k] != v for k, v in esperado.items() if k not in ("permitidas", "admitidas")):
            return PENDIENTE
        if caso["permitidas"] != esperado["permitidas"] or caso["admitidas"] != esperado["admitidas"]:
            return "episodio-no-vigente"
    except DATOS_INVALIDOS:
        return PENDIENTE


def contrastar(primera, segunda, juicio, ahora):
    try:
        motivo = bloqueo(primera, AHORA, inicial=True) or bloqueo(segunda, ahora)
        if motivo:
            return motivo
        caso = dict(primera["casos"][0], ultimo_tick=primera["ultimo_tick"])
        anterior, = primera["foto"].entradas
        entradas = segunda["foto"].entradas
        cambio = segunda["casos"][0]["recibos"] != caso["recibos"]
        if (segunda["seq"] < primera["seq"]
                or (segunda["seq"] == primera["seq"] and segunda["ultimo_tick"] != caso["ultimo_tick"])):
            return PENDIENTE
        if cambio:
            rechazado = replace(anterior, admision=Rechazado(Motivo.HEAD))
            if (segunda["seq"] == primera["seq"] or len(entradas) != 2
                    or entradas[0] != rechazado or entradas[1].recibida <= anterior.recibida
                    or entradas[1].recibida < caso["ultimo_tick"]):
                return PENDIENTE
        elif entradas != (anterior,):
            return PENDIENTE
        veto = g.vigencia(segunda, caso, juicio, "vivo")
        return veto[0] if veto else "vigente"
    except DATOS_INVALIDOS:
        return PENDIENTE


def evaluar(salida, primera):
    caso = primera["casos"][0]
    resultado, resumen, propuesta = g.validar_salida(
        salida, caso, REPO, g.minutos_de(caso, AHORA), g.AJUSTES["modelo"], unica=True)
    del resumen, salida
    if propuesta is None:
        return resultado
    juicio = {"decision": propuesta[1], "pr": propuesta[2]}
    del propuesta
    return juicio


def invocar(programa, argv, plazo, servicio=False):
    with tempfile.TemporaryDirectory() as trabajo, tempfile.TemporaryDirectory() as estado:
        env = None if servicio else {"HOME": estado, "TMPDIR": estado, "PATH": "/usr/bin:/bin"}
        return g.lanzar_agente([programa, *argv[1:]], plazo, trabajo, env=env)


def seleccionar_cli():
    # La primera entrada presente fija la ruta incluso si falla el lanzamiento.
    for carpeta in os.get_exec_path():
        ruta = Path(carpeta) / "claude"
        try:
            ruta.lstat()
        except FileNotFoundError:
            continue
        return str(ruta.resolve(strict=True))
    return None


def diagnostico_dudoso(datos):
    return datos["stderr_truncado"] or datos["stderr"] == "indeterminado"


def medir(servicio=False):
    primera = lectura()
    motivo = bloqueo(primera, AHORA, inicial=True)
    if motivo:
        return dict(etapa="lectura", resultado=motivo, version=None)
    programa = seleccionar_cli()
    if not programa:
        return dict(etapa="version", resultado="ausente", version=None)
    version = None
    agente = invocar(programa, ["claude", "--version"], 10, servicio)
    datos = g.indicadores(agente)
    patron = re.fullmatch(r"([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})(?: \(Claude Code\))?\n?", agente.salida)
    etapa = "version"
    if agente.codigo == 0 and patron:
        version = patron[1]
        if diagnostico_dudoso(datos):
            return dict(datos, etapa=etapa, resultado="indeterminado", diagnostico_cli="indeterminado",
                        version=version)
        etapa = "consulta"
        inicio_consulta = time.monotonic()
        if not instante(inicio_consulta):
            return dict(etapa=etapa, resultado=PENDIENTE, version=version)
        agente = invocar(programa, consulta(primera["casos"][0], servicio), g.AJUSTES["plazo_agente_s"], servicio)
        datos = g.indicadores(agente)
    if agente.codigo != 0:
        resultado = datos["diagnostico_cli"]
    elif version is None:
        resultado = "version-invalida"
    else:
        resultado = evaluar(agente.salida, primera)
        del agente
        if isinstance(resultado, dict) and diagnostico_dudoso(datos):
            resultado = datos["diagnostico_cli"] = "indeterminado"
        elif isinstance(resultado, dict):
            resultado = contrastar(primera, lectura(), resultado, AHORA + (time.monotonic() - inicio_consulta))
    return dict(datos, etapa=etapa, resultado=resultado, version=version)


def comprobar(servicio=False):
    inicio = time.monotonic()
    if not instante(inicio):
        return dict(etapa="inicio", resultado=PENDIENTE, version=None, duracion_s=None)
    try:
        informe = medir(servicio)
    except (OSError, RuntimeError, ValueError):
        informe = dict(etapa="inicio", resultado="lanzamiento", version=None)
    duracion = time.monotonic() - inicio
    if not instante(duracion):
        return dict(etapa="inicio", resultado=PENDIENTE, version=None, duracion_s=None)
    return dict(informe, duracion_s=round(duracion, 3))


if __name__ == "__main__":
    if sys.argv[1:] not in (["--comprobar"], ["--comprobar", "--servicio"]):
        raise SystemExit(2)
    informe = comprobar(servicio=sys.argv[2:] == ["--servicio"])
    print(json.dumps(informe, sort_keys=True))
    raise SystemExit(0 if informe["resultado"] == "vigente" else 1)
