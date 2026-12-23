"""Entrega de un aviso de la guardia a un hilo de T3 Code, con su CLI.

`t3 thread send` contesta la pregunta pendiente del hilo si la hay y no trae opción para evitarlo.
Por eso sólo se envía a un hilo sin turno en curso ni preguntas, leído justo antes: una pregunta
nueva sólo puede salir de un turno, y el envío lleva un plazo corto.
"""
import json
import os
from pathlib import Path
import signal
import subprocess

ENCABEZADO = "Aviso automático de la guardia del tren. No es respuesta ni autorización de Felix."
PLAZO_LECTURA_S = 10
PLAZO_ENVIO_S = 3
# Tiempo que cada hilo de la lista tiene para poder recibir el aviso antes de probar el siguiente.
RESPALDO_S = 1800
# Mensajes recientes donde se busca un aviso cuyo envío no se confirmó.
MENSAJES = 200


def correr(argumentos, plazo, entrada=""):
    """Objeto JSON que imprimió el CLI, o None si falló, venció el plazo o no se entiende."""
    try:
        proceso = subprocess.Popen([str(Path.home() / ".t3/bin/t3"), "thread", *argumentos],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return None
    try:
        salida, _ = proceso.communicate(entrada.encode("utf-8"), timeout=plazo)
        valor = json.loads(salida) if proceso.returncode == 0 else None
    except (subprocess.TimeoutExpired, OSError, ValueError):
        valor = None
    finally:
        if proceso.poll() is None:
            try:
                os.killpg(proceso.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proceso.communicate()
    return valor if isinstance(valor, dict) else None


def mostrar(hilo, mensajes):
    """(hilo, mensajes) según `t3 thread show`, o None si la lectura no es la esperada."""
    valor = correr(["show", hilo, "--messages", str(mensajes), "--json"], PLAZO_LECTURA_S) or {}
    datos, lista = valor.get("thread"), valor.get("messages")
    if (not isinstance(datos, dict) or datos.get("threadId") != hilo or not isinstance(lista, list)
            or not all(isinstance(m, dict) and isinstance(m.get("text"), str) for m in lista)):
        return None
    return datos, lista


def libre(lectura):
    """True sólo si consta que el hilo puede recibir el aviso sin tomarlo como respuesta."""
    if lectura is None:
        return False
    datos, _ = lectura
    preguntas = datos.get("pendingRequestCount")
    return ("activeRunId" in datos and datos["activeRunId"] is None
            and type(preguntas) is int and preguntas == 0 and datos.get("archived") is False)


def llego(lectura, marca, ancla):
    """Si el aviso está en el hilo; None si la lectura no alcanza a decirlo.

    `ancla` es la corrida del último mensaje que había antes de enviar: si aparece, o si la lectura
    trae el hilo entero, no quedó fuera ningún mensaje posterior.
    """
    if lectura is None:
        return None
    _, mensajes = lectura
    if any(marca in m["text"] for m in mensajes):
        return True
    completa = len(mensajes) < MENSAJES or (ancla and any(m.get("runId") == ancla for m in mensajes))
    return False if completa else None


def entregar(entrega, hilos, texto, ahora, guardar):
    """Un paso de la entrega; deja su `estado` en `entrega`. Llega como mucho a un hilo.

    `guardar` persiste el hilo destino antes de enviar: si el envío no se confirma, o la guardia
    muere a medias, la pasada siguiente busca la marca ahí antes de volver a enviar.
    """
    destino = entrega.get("hilo")
    if destino:
        llegada = llego(mostrar(destino, MENSAJES), entrega["marca"], entrega.get("ancla"))
        if llegada:
            entrega["estado"] = "entregado"
        if llegada is not False:
            return
        fallos = entrega.setdefault("fallos", {})
        fallos[destino] = fallos.get(destino, 0) + 1
        del entrega["hilo"]
    espera = ahora - entrega.setdefault("primer_intento", ahora)
    candidatos = hilos[:1 + int(max(0, espera) // RESPALDO_S)]
    # Primero los hilos con menos envíos fallidos: uno libre que siempre falla no tapa a los demás.
    for hilo in sorted(candidatos, key=lambda h: entrega.get("fallos", {}).get(h, 0)):
        lectura = mostrar(hilo, 1)
        if not libre(lectura):
            continue
        ultimos = lectura[1]
        entrega.update(hilo=hilo, estado="incierto", ancla=ultimos[-1].get("runId") if ultimos else None)
        guardar()
        recibo = correr(["send", hilo, "-", "--json"], PLAZO_ENVIO_S, texto)
        if recibo and recibo.get("threadId") == hilo and recibo.get("delivery"):
            entrega.update(estado="entregado", contesto=recibo["delivery"] == "answered")
        return
    entrega["estado"] = "ocupado"
