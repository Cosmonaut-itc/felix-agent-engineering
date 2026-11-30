"""Pausas del carril por causa y por quién las resolvió.

Un episodio es un tramo de ticks operativos con la misma pausa. Lo resolvió
la sesión si hubo un juicio manual dentro del tramo, una regla si el tren
registró un evento automático, y el propio tick en otro caso.
"""
from collections import defaultdict
import json

from latencia import tipo_pausa

AUTOMATICOS = ("relanzamiento-automatico", "lote-relegado", "intermitente-absuelto")
HOLGURA_S = 300


def episodios(filas, hasta):
    """`filas`: (instante, pausa JSON o None) en orden de seq."""
    abiertos = []
    actual = None
    for instante, crudo in filas:
        pausa = json.loads(crudo) if crudo else None
        firma = json.dumps(pausa, sort_keys=True) if pausa else None
        if actual is not None and actual["firma"] != firma:
            actual["fin"] = instante
            abiertos.append(actual)
            actual = None
        if actual is None and pausa is not None:
            actual = {"firma": firma, "pausa": pausa, "inicio": instante, "fin": None}
    if actual is not None:
        abiertos.append(actual)
    resultado = []
    for ep in abiertos:
        fin = ep["fin"]
        resultado.append({"inicio": ep["inicio"], "fin": fin,
                          "minutos": ((fin if fin is not None else hasta) - ep["inicio"]) / 60,
                          "clase": tipo_pausa(ep["pausa"]),
                          "motivo": ep["pausa"]["motivo"],
                          "detalle": ep["pausa"].get("detalle") or "",
                          "pr": ep["pausa"].get("pr")})
    return resultado


def resolutor(ep, juicios, automaticos):
    """`juicios`: (instante, decision); `automaticos`: (instante, tipo)."""
    fin = ep["fin"]
    if fin is None:
        return "abierta", None
    for instante, decision in juicios:
        if ep["inicio"] <= instante <= fin and decision != "pausar":
            return "sesion", decision
    for instante, tipo in automaticos:
        if ep["inicio"] <= instante <= fin + HOLGURA_S:
            return "regla", tipo
    return "tick", None


def medir_pausas(filas, juicios, automaticos, repo, desde, hasta):
    eps = [e for e in episodios(filas, hasta)
           if (e["fin"] is None or e["fin"] > desde) and e["inicio"] < hasta]
    por_causa = defaultdict(lambda: {"n": 0, "minutos": 0.0, "sesion": 0, "regla": 0,
                                     "tick": 0, "abierta": 0})
    for ep in eps:
        quien, como = resolutor(ep, juicios, automaticos)
        ep["resolvio"], ep["como"] = quien, como
        fila = por_causa[ep["clase"]]
        fila["n"] += 1
        fila["minutos"] += max(0.0, min(ep["fin"] or hasta, hasta) - max(ep["inicio"], desde)) / 60
        fila[quien] += 1
    decisiones = defaultdict(int)
    for instante, decision in juicios:
        if desde <= instante < hasta:
            decisiones[decision] += 1
    return {"repo": repo, "desde": desde, "hasta": hasta,
            "por_causa": {k: dict(v, minutos=round(v["minutos"], 1))
                          for k, v in sorted(por_causa.items(), key=lambda kv: -kv[1]["minutos"])},
            "juicios_sesion": dict(sorted(decisiones.items())),
            "automaticos": sum(1 for i, _ in automaticos if desde <= i < hasta),
            "episodios": eps}
