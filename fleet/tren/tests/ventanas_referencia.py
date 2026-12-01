"""Copia del guion suelto ventanas-auto.py (2026-11-29), sólo oráculo de equivalencia.

test_ventanas.py compara su plan con el de fleet/tren/ventanas.py sobre los mismos
datos; el test fija GIT, REPO, CONFIG, ESTADO, LOG y vivas() sobre este módulo. Las rutas
de este archivo son marcadores. Se borra cuando se retire el LaunchAgent viejo.

Da ventana de migración a los heads de Jale que esperan en el tren.

Felix decidió el 2026-11-26 que las ventanas de migración se dan sin
preguntarle. El guion recorre las entradas vivas del tren. Un head que toca
apps/api/drizzle/ recibe la ventana [ahora, ahora + 72 h] sólo cuando su
journal está sincronizado con main:
- las entradas de main son un prefijo intacto del journal del head;
- las altas siguen el idx de main y tienen un `when` creciente;
- cada snapshot nuevo encadena su prevId al anterior;
- el diff no toca migraciones que main ya tiene.

Desde el 2026-11-27 (Felix, regla 4) un head sensible o de alto riesgo se
autoriza sin su OK cuando el APTO de la entrega trae, sobre ese head,
`revisores` con un APTO de gpt-6.2-sol high y otro de opus high (ver
apto_doble). Con migración recibe su ventana; sin migración entra como
{"head": SHA}. El tren sólo acepta las claves head y ventana, así que la
procedencia queda en el estado del guion (`apto_doble`) y en decisions.tsv.

Un head que no cumple queda en el log y no recibe ventana. El tren lo retiene
por conflicto o el gancho lo pausa. La config se escribe bajo el candado del
tren, con respaldo, reemplazo atómico y modo 0600.

Uso:
  ventanas-auto.py              recorre y aplica (lanza el candado él mismo)
  ventanas-auto.py --seco       sólo informa
  ventanas-auto.py --escribir   uso interno, bajo candado; lee el plan de stdin
"""
import calendar
import json
import os
import shutil
import subprocess
import sys
import time
from fnmatch import fnmatchcase

REPO = "SEN-HASO/Jale"
GIT = "/sin-checkout"
TREN = "/sin-tren"
CONFIG = "/sin-config.json"
DIR = "/sin-evidencia"
LOG = os.path.join(DIR, "ventanas-auto.log")
ESTADO = os.path.join(DIR, "ventanas-auto.state.json")
DRIZZLE = "apps/api/drizzle/"
DURACION_S = 72 * 3600
MARGEN_S = 6 * 3600
CANDADO_PLAZO_S = 1500
# Felix autorizó el 2026-11-26 los heads renumerados de estos PR hasta esa fecha.
PREAUTORIZADOS = {904, 933, 935, 936, 943, 959}
PREAUTORIZADOS_FIN = "2026-11-29T00:00:00Z"


def utc(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def epoch(texto):
    return calendar.timegm(time.strptime(texto, "%Y-%m-%dT%H:%M:%SZ"))


def log(texto):
    with open(LOG, "a") as f:
        f.write(f"{utc(time.time())} {texto}\n")


def git(*args):
    return subprocess.run(["git", "-C", GIT, *args], check=True, capture_output=True,
                          text=True, timeout=120).stdout


def existe(commit, ruta):
    return subprocess.run(["git", "-C", GIT, "cat-file", "-e", f"{commit}:{ruta}"],
                          capture_output=True, timeout=30).returncode == 0


def show_json(commit, ruta):
    return json.loads(git("show", f"{commit}:{ruta}"))


def vivas():
    salida = subprocess.run([TREN, "estado", "--repo", REPO], check=True,
                            capture_output=True, text=True, timeout=120).stdout
    entradas = json.loads(salida.splitlines()[0])["estado"]["entradas"]
    return sorted({(e["entrega"]["pr"], e["entrega"]["head"], e["entrega"].get("apto"))
                   for e in entradas
                   if e["terminal"] is None and e["admision"]["_tipo"] != "Rechazado"},
                  key=lambda t: (t[0], t[1]))


def cubiertos(config, ahora):
    """Heads con ventana que sigue vigente con margen."""
    resultado = set()
    for e in config["repos"][REPO].get("heads_autorizados", []):
        if isinstance(e, dict) and e.get("ventana"):
            if epoch(e["ventana"]["fin"]) - ahora > MARGEN_S:
                resultado.add(e["head"])
    return resultado


def revisar(pr, head, main):
    """Devuelve None si el head es elegible; si no, el motivo."""
    presente = subprocess.run(["git", "-C", GIT, "cat-file", "-e", f"{head}^{{commit}}"],
                              capture_output=True, timeout=30).returncode == 0
    if not presente:
        git("fetch", "-q", "origin", f"+refs/pull/{pr}/head:refs/ventanas-auto/pr-{pr}")
        if git("rev-parse", f"refs/ventanas-auto/pr-{pr}").strip() != head:
            return "head-distinto-al-del-pr"
    base = git("merge-base", main, head).strip()
    tocados = [r for r in git("diff", "--name-only", base, head, "--", DRIZZLE).split("\n") if r]
    if not tocados:
        return "sin-migracion"
    jm = show_json(main, DRIZZLE + "meta/_journal.json")["entries"]
    jh = show_json(head, DRIZZLE + "meta/_journal.json")["entries"]
    if jh[:len(jm)] != jm:
        return "journal-no-sincronizado-con-main"
    altas = jh[len(jm):]
    if not altas:
        return "toca-drizzle-sin-alta-en-journal"
    previo_when = jm[-1]["when"]
    # Una migración sólo de datos no trae snapshot (main tiene 25); el siguiente
    # snapshot se encadena al último que existe.
    previo_id = next(show_json(main, DRIZZLE + f"meta/{x['idx']:04d}_snapshot.json")["id"]
                     for x in reversed(jm) if existe(main, DRIZZLE + f"meta/{x['idx']:04d}_snapshot.json"))
    ids_main = set()
    permitidos = {DRIZZLE + "meta/_journal.json"}
    for i, alta in enumerate(altas):
        idx = jm[-1]["idx"] + 1 + i
        if alta["idx"] != idx or not alta["tag"].startswith(f"{idx:04d}_"):
            return f"idx-no-consecutivo:{alta['tag']}"
        if alta["when"] <= previo_when:
            return f"when-no-creciente:{alta['tag']}"
        git("cat-file", "-e", f"{head}:{DRIZZLE}{alta['tag']}.sql")
        permitidos |= {DRIZZLE + f"{alta['tag']}.sql"}
        previo_when = alta["when"]
        ruta_snap = DRIZZLE + f"meta/{idx:04d}_snapshot.json"
        if not existe(head, ruta_snap):
            continue
        snap = show_json(head, ruta_snap)
        if snap.get("prevId") != previo_id or snap.get("id") == previo_id:
            return f"snapshot-mal-encadenado:{idx:04d}"
        if snap["id"] in ids_main:
            return f"snapshot-id-repetido:{idx:04d}"
        ids_main.add(snap["id"])
        permitidos.add(ruta_snap)
        previo_id = snap["id"]
    ajenos = sorted(set(tocados) - permitidos)
    if ajenos:
        return "toca-migraciones-de-main:" + ",".join(a.rsplit("/", 1)[-1] for a in ajenos[:3])
    return None


# 2026-12-04 14:38 UTC-6: vuelve la cuota de Codex y termina la excepción de dos Opus.
OPUS_POR_SOL_HASTA = calendar.timegm((2026, 12, 4, 20, 38, 0))


def revisor_apto(r, head, prefijo):
    return (isinstance(r, dict) and str(r.get("modelo", "")).startswith(prefijo) and
            r.get("esfuerzo") == "high" and r.get("veredicto") == "APTO" and r.get("head") == head)


def apto_doble(apto, head):
    """Felix 2026-11-27: APTO de Sol high y de Opus high sobre el head autoriza alto riesgo y sensibles.

    Felix 2026-11-28 (AskUserQuestion, sin plazo): sonnet-5.5 high vale en el
    asiento de Sol, porque Codex se quedó sin fondos.

    El APTO de la entrega es una ruta local o un JSON en línea. Una URL o un
    APTO sin `revisores` no autoriza nada, como antes.
    """
    if not isinstance(apto, str):
        return False
    try:
        if apto.lstrip().startswith("{"):
            d = json.loads(apto)
        elif apto.startswith("/"):
            with open(apto) as f:
                d = json.load(f)
        else:
            return False
    except (OSError, ValueError):
        return False
    if not isinstance(d, dict):
        return False
    revisores = d.get("revisores")
    if not (d.get("head") == head and d.get("veredicto") == "APTO" and
            d.get("hallazgos_abiertos") == 0 and d.get("verificado") == "Verificado" and
            isinstance(revisores, list)):
        return False
    opus = sum(1 for r in revisores if revisor_apto(r, head, "opus"))
    asiento_sol = any(revisor_apto(r, head, "gpt-6.2-sol") or revisor_apto(r, head, "sonnet-5.5")
                      for r in revisores)
    # Felix 2026-11-28 22:44Z (AskUserQuestion, memoria codex-sin-cuota-opus-por-sol):
    # hasta que vuelva Codex, un segundo Opus high independiente ocupa el asiento de Sol.
    return opus >= 1 and (asiento_sol or (opus >= 2 and time.time() < OPUS_POR_SOL_HASTA))


def con_ok(jale, estado):
    """Heads con OK previo; no cuentan los que este guion autorizó por preautorización."""
    propios = set(estado.get("preautorizados_concedidos", []))
    return {e if isinstance(e, str) else e.get("head") for e in jale.get("heads_autorizados", [])} - propios


def permiso(pr, head, main, jale, ahora, previos):
    """La ventana no autoriza nada más: sin OK previo, el PR no debe ser sensible ni alto riesgo.

    En el tren, un head de heads_autorizados también salta la retención por
    categorías sensibles y por la etiqueta de alto riesgo, y eso pide el OK de
    Felix (merge.md, Entrega al tren).
    """
    if head in previos:
        return None
    if pr in PREAUTORIZADOS and ahora < epoch(PREAUTORIZADOS_FIN):
        return None
    base = git("merge-base", main, head).strip()
    archivos = [r for r in git("diff", "--name-only", base, head).split("\n") if r]
    categorias = sorted(c for c, patrones in jale["sensibles"].items()
                        if any(fnmatchcase(a, p) for p in patrones for a in archivos))
    if categorias:
        return "sensible-sin-ok-de-felix:" + ",".join(categorias)
    etiquetas = subprocess.run(["gh", "api", f"repos/{REPO}/issues/{pr}/labels", "--jq", ".[].name"],
                               check=True, capture_output=True, text=True, timeout=60).stdout.split()
    if set(etiquetas) & set(jale.get("etiquetas_alto_riesgo", ["alto-riesgo"])):
        return "alto-riesgo-sin-ok-de-felix"
    return None


def escribir():
    """Bajo candado: agrega o renueva las ventanas del plan."""
    plan = json.load(sys.stdin)
    ahora = time.time()
    inicio, fin = utc(ahora), utc(ahora + DURACION_S)
    config = json.load(open(CONFIG))
    lista = config["repos"][REPO].setdefault("heads_autorizados", [])
    hechos = []
    for item in plan:
        # Un head preautorizado sin otro OK no pasa del tope que fijó Felix.
        head, tope = (item, None) if isinstance(item, str) else item
        pos = [i for i, e in enumerate(lista)
               if (e if isinstance(e, str) else e.get("head")) == head]
        if tope == "sin-ventana":
            # APTO doble sin migración: autorización simple. El tren sólo acepta
            # las claves head y ventana; la procedencia va al estado del guion.
            if not pos:
                lista.append({"head": head})
                hechos.append(head)
            continue
        entrada = {"head": head, "ventana": {"inicio": inicio, "fin": min(fin, tope) if tope else fin}}
        if pos:
            lista[pos[0]] = entrada
        else:
            lista.append(entrada)
        hechos.append(head)
    if not hechos:
        print(json.dumps({"hechos": [], "inicio": inicio, "fin": fin}))
        return
    shutil.copy2(CONFIG, CONFIG + ".antes-ventanas-auto-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    tmp = CONFIG + ".tmp-ventanas-auto"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, CONFIG)
    print(json.dumps({"hechos": hechos, "inicio": inicio, "fin": fin}))


def main():
    if "--escribir" in sys.argv:
        escribir()
        return 0
    seco = "--seco" in sys.argv
    ahora = time.time()
    estado = json.load(open(ESTADO)) if os.path.exists(ESTADO) else {}
    git("fetch", "-q", "origin", "+refs/heads/main:refs/ventanas-auto/main")
    main_ref = git("rev-parse", "refs/ventanas-auto/main").strip()
    config = json.load(open(CONFIG))
    cubierto = cubiertos(config, ahora)
    plan = {}
    topes = {}
    previos = con_ok(config["repos"][REPO], estado)
    sin_ventana = set()
    por_apto = {}
    for pr, head, apto in vivas():
        if head in cubierto:
            continue
        doble = head not in previos and apto_doble(apto, head)
        try:
            motivo = revisar(pr, head, main_ref)
            if motivo is None and not doble:
                motivo = permiso(pr, head, main_ref, config["repos"][REPO], ahora, previos)
        except (subprocess.SubprocessError, ValueError, KeyError, json.JSONDecodeError) as error:
            motivo = f"lectura-fallida:{type(error).__name__}"
        if motivo is None:
            plan[head] = pr
            if doble:
                por_apto[head] = apto
            elif pr in PREAUTORIZADOS and head not in previos:
                topes[head] = PREAUTORIZADOS_FIN
        elif motivo == "sin-migracion":
            if doble:
                plan[head] = pr
                sin_ventana.add(head)
                por_apto[head] = apto
        else:
            clave = f"{head}:{main_ref}"
            if estado.get(clave) != motivo:
                log(f"#{pr}@{head[:9]} sin ventana: {motivo} (main {main_ref[:9]})")
                estado[clave] = motivo
    if seco:
        print(json.dumps({"main": main_ref, "plan": plan, "sin_ventana": sorted(sin_ventana),
                          "apto_doble": sorted(por_apto)}))
        return 0
    if plan:
        fin = time.time() + CANDADO_PLAZO_S
        entrada = [[h, "sin-ventana"] if h in sin_ventana else [h, topes[h]] if h in topes else h
                   for h in sorted(plan)]
        while True:
            r = subprocess.run([TREN, "candado", "--", sys.executable, "-I", os.path.abspath(__file__),
                                "--escribir"], input=json.dumps(entrada), capture_output=True,
                               text=True, timeout=120)
            if r.returncode != 75 or time.time() > fin:
                break
            time.sleep(2)
        if r.returncode == 0:
            # candado imprime su propia línea tras la del guion: busca la que trae «hechos».
            hecho = json.loads(next(l for l in reversed(r.stdout.splitlines()) if l.startswith('{"hechos"')))
            hechos = set(hecho["hechos"])
            estado["preautorizados_concedidos"] = sorted(
                set(estado.get("preautorizados_concedidos", [])) | (hechos & set(topes)))
            registro = estado.setdefault("apto_doble", {})
            for h in sorted(hechos & set(por_apto)):
                registro[h] = {"pr": plan[h], "apto": por_apto[h], "desde": hecho["inicio"],
                               "autorizado_por": "apto-doble"}
            filas = []
            ventanas = sorted(hechos - sin_ventana)
            if ventanas:
                prs = ",".join(f"#{plan[h]}@{h[:9]}" + (" (apto-doble)" if h in por_apto else "")
                               for h in ventanas)
                log(f"ventana {hecho['inicio']}..{hecho['fin']} a {prs}" + (f" (tope {PREAUTORIZADOS_FIN} para preautorizados)" if topes else ""))
                filas.append([hecho["inicio"], "ventana-auto",
                              f"ventana de migración a {prs} hasta {hecho['fin']}",
                              "Felix 2026-11-26: las ventanas de migración se dan solas"
                              + ("; 2026-11-27: alto riesgo y sensibles con APTO doble" if set(ventanas) & set(por_apto) else ""),
                              "journal sincronizado con main " + main_ref[:9], "aplicado"])
            simples = sorted(hechos & sin_ventana)
            if simples:
                prs = ",".join(f"#{plan[h]}@{h[:9]}" for h in simples)
                log(f"autorizado por apto-doble sin migración: {prs}")
                filas.append([hecho["inicio"], "ventana-auto", f"autorizo {prs} en heads_autorizados",
                              "Felix 2026-11-27: alto riesgo y sensibles con APTO de Sol high y Opus high sobre el head",
                              "; ".join(por_apto[h] for h in simples)[:500], "aplicado"])
            with open(os.path.join(DIR, "decisions.tsv"), "a") as f:
                for fila in filas:
                    f.write("\t".join(x.replace("\t", " ").replace("\n", " ") for x in fila) + "\n")
        elif r.returncode == 75:
            log(f"candado ocupado; reintenta en la próxima pasada ({len(plan)} heads)")
        else:
            log(f"escritura falló rc={r.returncode}: {r.stderr.strip()[-300:]}")
    tmp = ESTADO + ".tmp"
    with open(tmp, "w") as f:
        json.dump(estado, f)
    os.replace(tmp, ESTADO)
    return 0


if __name__ == "__main__":
    sys.exit(main())
