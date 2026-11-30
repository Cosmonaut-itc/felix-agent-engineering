"""Resumen de un día UTC por repo, proyectado del ledger en sólo lectura."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import json

from inscripcion import inscritos
from instalar import atomico
from latencia import indexar_recibos, medir_latencia, proyectar
from ledger import directorio_estado, filas_latencia, filas_pausas
from pausas import medir_pausas

# Retenciones del propio tren (aún sin observar): no esperan a nadie.
INTERNAS = ("custodia", "observacion-incompleta")


def ventana_dia(dia):
    inicio = datetime.strptime(dia, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return inicio.timestamp(), (inicio + timedelta(days=1)).timestamp()


def retenidas_al_cierre(events, repo, hasta):
    """Entradas vivas que el tren retiene en el último estado operativo antes de `hasta`."""
    for fila in reversed(events):
        if fila["tipo"] == "operativo" and fila["repo"] == repo and fila["instante"] < hasta:
            entradas = json.loads(fila["payload"])["estado"]["entradas"]
            vivas = [(e["entrega"]["pr"], e["admision"].get("motivo")) for e in entradas
                     if e["admision"]["_tipo"] == "Retenido"
                     and e.get("terminal") is None and e.get("caducada") is None]
            return [{"pr": pr, "motivo": motivo} for pr, motivo in sorted(vivas)
                    if motivo not in INTERNAS]
    return []


def resumen_repo(repo, modo, desde, hasta):
    with filas_latencia(repo, hasta) as (requests, events, effects):
        requests, events, effects = list(requests), list(events), list(effects)
    entregas = sum(1 for r in requests if desde <= r["recibida"] < hasta)
    if modo == "sombra":
        return {"repo": repo, "modo": modo, "entregas": entregas,
                "nota": "sombra: sin lotes reales"}
    _, pr_de, recibo_de = indexar_recibos(requests, repo, hasta)
    lotes = proyectar(events, repo, hasta, pr_de, recibo_de)[1]
    cerrados = [lote for lote in lotes
                if lote.resultado != "EN CURSO" and desde <= lote.fin < hasta]
    aterrizados = sorted({pr for lote in cerrados if lote.resultado == "ATERRIZADO"
                          for pr in lote.miembros})
    filas, juicios, automaticos = filas_pausas(repo, desde, hasta)
    pausas = medir_pausas(filas, juicios, automaticos, repo, desde, hasta)
    latencia = medir_latencia(requests, events, effects, repo, desde, hasta)["resumen"]
    return {"repo": repo, "modo": modo, "entregas": entregas,
            "lotes": dict(sorted(Counter(lote.resultado for lote in cerrados).items())),
            "prs_aterrizados": aterrizados,
            "pausas": pausas["por_causa"],
            "pausas_abiertas": [{"clase": e["clase"], "pr": e["pr"], "minutos": round(e["minutos"], 1)}
                                for e in pausas["episodios"] if e["resolvio"] == "abierta"],
            "juicios": pausas["juicios_sesion"],
            "automaticos": dict(sorted(Counter(
                tipo for instante, tipo in automaticos if desde <= instante < hasta).items())),
            "espera_tren_h": {"n": latencia["n"], "p50": latencia["p50"], "p90": latencia["p90"]},
            "retenidas": retenidas_al_cierre(events, repo, hasta)}


def horas(valor):
    return "—" if valor is None else f"{valor:.1f} h"


def contados(conteo):
    return ", ".join(f"{k} {n}" for k, n in conteo.items()) or "ninguno"


def markdown(informe):
    lineas = [f"# Tren — resumen del {informe['dia']} (UTC)", ""]
    for r in informe["repos"]:
        lineas += [f"## {r['repo']} ({r['modo']})", ""]
        if "nota" in r:
            lineas += [f"- {r['nota']} ({r['entregas']} entregas ese día)", ""]
            continue
        espera = r["espera_tren_h"]
        lineas += [
            f"- Lotes cerrados: {contados(r['lotes'])}",
            "- PRs aterrizados: " + (", ".join(f"#{pr}" for pr in r["prs_aterrizados"]) or "ninguno"),
            f"- Juicios manuales (debe ser 0): {sum(r['juicios'].values())}"
            + (f" ({contados(r['juicios'])})" if r["juicios"] else ""),
            f"- Eventos automáticos: {contados(r['automaticos'])}",
            f"- Espera en tren por PR aterrizado: p50 {horas(espera['p50'])}, "
            f"p90 {horas(espera['p90'])} (n={espera['n']})",
            "", "### Pausas", ""]
        if r["pausas"]:
            lineas += ["| causa | episodios | minutos | sesión | regla | tick | abierta |",
                       "|---|---|---|---|---|---|---|"]
            lineas += [f"| {causa} | {f['n']} | {f['minutos']} | {f['sesion']} | {f['regla']} "
                       f"| {f['tick']} | {f['abierta']} |" for causa, f in r["pausas"].items()]
        else:
            lineas.append("Sin pausas.")
        lineas += ["", "### Retenidas al cierre del día", ""]
        if r["retenidas"]:
            lineas += ["| PR | motivo |", "|---|---|"]
            lineas += [f"| #{e['pr']} | {e['motivo']} |" for e in r["retenidas"]]
        else:
            lineas.append("Ninguna.")
        lineas.append("")
    return "\n".join(lineas)


def resumir(dia, repos=None, ahora=None, escribir=False):
    desde, fin_dia = ventana_dia(dia)
    hasta = min(fin_dia, ahora) if ahora is not None else fin_dia
    if desde >= hasta:
        raise ValueError("el día no ha empezado")
    registro = dict(inscritos())
    if repos:
        faltan = [r for r in repos if r not in registro]
        if faltan:
            raise ValueError("repo no inscrito: " + ", ".join(faltan))
        registro = {r: registro[r] for r in repos}
    informe = {"dia": dia, "hasta": hasta,
               "repos": [resumen_repo(repo, modo, desde, hasta)
                         for repo, modo in sorted(registro.items())]}
    informe["archivo"] = None
    if escribir:
        ruta = directorio_estado() / "resumen" / (dia + ".md")
        atomico(ruta, markdown(informe).encode("utf-8"))
        informe["archivo"] = str(ruta)
    return informe
