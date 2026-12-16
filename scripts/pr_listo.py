"""Diario local de PR. Una petición JSON por invocación, sin transporte."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import time
import uuid

FOTO = {"repo", "origen", "rama", "head", "base", "destino", "ancestro"}
HITOS = ("inicio commit dirigida preparar cerrar revision apto crear respuesta abierto "
         "listo entregar custodia admision merge github_solicitud github_respuesta").split()
GPT = ("gpt-6.3-astra", "gpt-6.2-sol")
NIVELES = ("normal", "alto")


def exigir(condicion):
    if not condicion:
        raise ValueError("dato o transición inválida")


def canon(valor):
    return json.dumps(valor, sort_keys=True, allow_nan=False)


def huella(valor):
    return hashlib.sha256(canon(valor).encode()).hexdigest()


def entero(n):
    return type(n) is int and n > 0


def sha(s):
    return re.fullmatch("[0-9a-f]{40}", s) and s != "0"*40


def validar_foto(f):
    exigir(set(f) == FOTO and f["repo"] == f["origen"])
    exigir(re.fullmatch(r"[a-z0-9_-][a-z0-9_.-]*/[a-z0-9_-][a-z0-9_.-]*", f["repo"]))
    for k in ("rama", "base"):
        exigir(re.fullmatch(r"[\w][\w./-]*", f[k]) and ".." not in f[k]
               and not f[k].endswith(("/", ".", ".lock")) and "//" not in f[k])
    exigir(f["rama"] != f["base"] and all(sha(f[k]) for k in ("head", "destino", "ancestro")))


def publico(p, repo):
    exigir(set(p) == {"titulo", "descripcion", "cambios", "enlaces"})
    for k in ("titulo", "descripcion", "cambios"):
        exigir(re.fullmatch(r"[\w ,.:;()¡!¿?+-]{1,500}", p[k]) and p[k].strip()
               and not re.search("[0-9a-fA-F]{64}", p[k]))
    exigir(type(p["enlaces"]) is list)
    for url in p["enlaces"]:
        exigir(re.fullmatch("https://github.com/" + re.escape(repo)
                            + r"/(?:actions/runs|issues|pull)/[1-9][0-9]*", url))


def modelos(d):
    exigir(set(d) == {"nivel", "sensible", "doble", "pendiente", "gpt", "ronda"})
    exigir(d["nivel"] in NIVELES and d["gpt"] in GPT and entero(d["ronda"]))
    exigir(all(type(d[k]) is bool for k in ("sensible", "doble", "pendiente")))
    doble = d["doble"] or d["sensible"] or d["nivel"] == "alto"
    return [d["gpt"], "opus-5.5"] if doble else [d["gpt"]]


def validar_revision(a, d, head):
    exigir(a["head"] == head and a["veredicto"] in ("APTO", "NO APTO", "SIN DICTAMEN"))
    exigir(type(a["hallazgos_abiertos"]) is int and a["hallazgos_abiertos"] >= 0)
    exigir(sorted(r["modelo"] for r in a["revisores"]) == sorted(modelos(d)))
    for r in a["revisores"]:
        exigir(r["head"] == head and r["esfuerzo"] == "high"
               and r["veredicto"] in ("APTO", "NO APTO", "SIN DICTAMEN"))
    if a["veredicto"] == "APTO":
        exigir(not a["hallazgos_abiertos"] and all(
            r["veredicto"] == "APTO" for r in a["revisores"]))


def argumentos(s):
    p, f = s["publico"], s["foto"]
    d = s.get("decision")
    lineas = [p["descripcion"], p["cambios"], "Riesgo: " + s["nivel"], *p["enlaces"]]
    if d:
        votos = {r["modelo"]: r["veredicto"] for r in s.get("revision", {}).get("revisores", [])}
        for modelo in modelos(d):
            lineas.append(f"Revisión: {modelo} high, ronda {d['ronda']}, "
                          f"{votos.get(modelo, 'pendiente')} sobre {f['head']}")
    return dict(title=p["titulo"], body="\n".join(lineas), head=f["rama"],
                base=f["base"], draft=False)


def marcar(s, k, ahora):
    if s["hitos"][k] is None:
        s["hitos"][k] = ahora


def coincidencia(s, pr):
    if pr.get("origen") != s["foto"]["repo"]:
        return "origen"
    if any(pr.get(k) != s["foto"][k] for k in FOTO):
        return "deriva"
    if not entero(pr.get("numero")) or s.get("numero", pr["numero"]) != pr["numero"]:
        return "numero"
    if pr.get("estado") in ("closed", "merged"):
        return pr["estado"]
    if pr.get("estado") != "open" or type(pr.get("borrador")) is not bool:
        return "incompleto"
    return "borrador" if pr["borrador"] else "listo"


def confirmar(s, listado, ahora):
    filas = listado["lecturas"]
    exigir(type(filas) is list)
    if filas:
        s.pop("sin_efecto", None)
    if listado["completa"] is not True or listado["estados"] != "all":
        return "incompleto"
    if not filas:
        return "libre" if s.get("sin_efecto") or s["estado"] == "libre" else "incierto"
    if len(filas) != 1:
        return "ambiguo"
    pr = filas[0]
    resultado = coincidencia(s, pr)
    if resultado in ("listo", "borrador"):
        s["numero"] = pr["numero"]
        marcar(s, "abierto", ahora)
        if resultado == "listo":
            marcar(s, "listo", ahora)
    return resultado


def entrega(s, q):
    f = s["foto"]
    exigir(s["estado"] == "listo" and f["base"] == "main"
           and coincidencia(s, q["pr"]) == "listo")
    exigir(q["ci"] == "verde" and q["autorizacion"] is True and q["watch"] is True)
    exigir("revision" in s and canon(q["decision"]) == canon(s["decision"])
           and canon(q["dirigida"]) == canon(s["dirigida"])
           and canon(q["apto"]) == canon(s["revision"]))
    a = q["apto"]
    exigir(a["veredicto"] == "APTO")
    if len(modelos(s["decision"])) > 1:
        exigir(a.get("verificado") == "Verificado")
    refs = q["referencias"]
    exigir(set(refs) == {"apto", "dirigida"} and refs["apto"] != refs["dirigida"]
           and all(Path(r).is_absolute() and ".." not in Path(r).parts for r in refs.values()))
    # Mismo contrato que dominio.Entrega.recibo, sin cargar el cliente.
    recibo = huella(["entrega", f["repo"], s["numero"], f["head"]])
    sello = huella([refs, a, q["dirigida"]])
    exigir(s["entregas"].setdefault(recibo, sello) == sello)
    s["recibo"] = recibo


def aplicar(s, q, ahora):
    op, f = q["accion"], q["foto"]
    h = s["hitos"]
    out = {}
    exigir(not h["merge"])
    if op == "inicio":
        exigir(not h["inicio"])
    elif op == "renovar":
        anterior = s
        s = nuevo(f, s["trabajo"], s["entregas"])
        s["hitos"].update(inicio=h["inicio"], commit=h["commit"])
        if anterior["estado"] != "libre":
            s["estado"] = "incierto"
        if "numero" in anterior:
            s["numero"] = anterior["numero"]
    elif op == "commit":
        exigir(sha(q["sha"]) and not h["commit"])
    elif op == "dirigida":
        exigir(not h["dirigida"])
    elif op == "preparar":
        exigir(h["dirigida"] and not h["cerrar"] and q["nivel"] in NIVELES)
        publico(q["publico"], f["repo"])
        s.update(publico=q["publico"], nivel=q["nivel"])
    elif op == "cerrar":
        exigir(h["preparar"] and not h["cerrar"])
        exigir(q["dirigida"]["head"] == f["head"] and q["dirigida"]["resultado"] == "limpio")
        modelos(q["decision"])
        s["publico"]["enlaces"] = q["enlaces"]
        publico(s["publico"], f["repo"])
        s.update(decision=q["decision"], dirigida=q["dirigida"], nivel=q["decision"]["nivel"])
    elif op == "revision":
        exigir(h["cerrar"] and not h["entregar"])
        validar_revision(q["apto"], s["decision"], f["head"])
        s["revision"] = q["apto"]
        if q["apto"]["veredicto"] == "APTO":
            marcar(s, "apto", ahora)
    elif op == "crear":
        exigir(h["cerrar"] and s["estado"] == "libre" and q["autorizado"] is True)
        exigir(s.get("revision", {}).get("veredicto") == "APTO"
               or s["decision"]["pendiente"] and "revision" not in s)
        s["estado"] = confirmar(s, q["listado"], ahora)
        if s["estado"] == "libre":
            args = argumentos(s)
            s.pop("sin_efecto", None)
            s.update(estado="intencion", intento=uuid.uuid4().hex, sello=huella([f, args]))
            h["crear"], h["respuesta"] = ahora, None
            out.update(argumentos=args, sello=s["sello"])
    elif op in ("timeout", "sin_efecto", "respuesta"):
        exigir(s["estado"] == "intencion" and q["intento"] == s["intento"])
        if op == "respuesta":
            exigir(entero(q["numero"]) and q["repository"] == f["repo"]
                   and q["headBranch"] == f["rama"])
            s["numero"] = q["numero"]
        elif op == "sin_efecto":
            exigir(q["push"] is False and q["creacion"] is False)
            s["sin_efecto"] = True
        s["estado"] = op
    elif op == "confirmar":
        exigir("numero" in s)
        exigir(coincidencia(s, q["pr"]) in ("listo", "borrador"))
        s["estado"] = confirmar(s, dict(completa=True, estados="all", lecturas=[q["pr"]]), ahora)
    elif op == "conciliar":
        exigir(h["cerrar"])
        s["estado"] = confirmar(s, q["listado"], ahora)
    elif op == "entregar":
        entrega(s, q)
        s["intento_entrega"] = uuid.uuid4().hex
    elif op in ("custodia", "admision", "merge"):
        exigir(h["entregar"] and q["recibo"] == s["recibo"] and entero(q["numero"])
               and q["numero"] == s["numero"])
        if op == "custodia" and q["modo"] == "sombra":
            return s, dict(simulacion=True)
        exigir(q["modo"] == "activo")
        exigir(op == "custodia" or h["custodia"] and (op == "admision" or h["admision"]))
    else:
        raise ValueError
    if op in h and op != "crear":
        marcar(s, op, ahora)
    if op in ("preparar", "cerrar", "revision"):
        out["texto"] = argumentos(s)["body"]
    return s, out


def nuevo(f, trabajo, entregas):
    return dict(trabajo=trabajo, generacion=uuid.uuid4().hex, foto=f, estado="libre",
                hitos=dict.fromkeys(HITOS), entregas=entregas)


def registrar(q, raiz):
    f = q["foto"]
    validar_foto(f)
    carpeta = raiz / "pao-pr-listo"
    carpeta.mkdir(mode=0o700, parents=True, exist_ok=True)
    exigir(not carpeta.is_symlink() and not carpeta.stat().st_mode & 0o077)
    db = sqlite3.connect(carpeta / (huella([f["repo"], f["rama"]]) + ".sqlite"))
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS diario(version INTEGER PRIMARY KEY, "
                   "utc INTEGER, mono INTEGER, host TEXT, entrada TEXT, estado TEXT)")
        row = db.execute("SELECT version,estado FROM diario ORDER BY version DESC LIMIT 1").fetchone()
        version, s = (row[0], json.loads(row[1])) if row else (0, nuevo(f, uuid.uuid4().hex, {}))
        out = {}
        if q["accion"] != "estado":
            exigir(type(q["version"]) is int and version == q["version"])
            exigir((version == 0) == (q["accion"] == "inicio"))
            ahora = time.time_ns()
            deriva = f != s["foto"] and q["accion"] != "renovar"
            if deriva:
                s["invalidada"] = True
            else:
                exigir(not s.get("invalidada") or q["accion"] == "renovar")
                s, out = aplicar(s, q, ahora)
            version += 1
            db.execute("INSERT INTO diario VALUES(?,?,?,?,?,?)",
                       (version, ahora, time.monotonic_ns(), socket.gethostname(), canon(q), canon(s)))
            db.commit()
            exigir(not deriva)
        else:
            exigir(version)
            if f != s["foto"]:
                out["invalidada"] = True
        for k in ("trabajo", "generacion", "estado", "hitos", "intento", "numero",
                  "intento_entrega", "invalidada"):
            if k in s:
                out[k] = s[k]
        return dict(out, version=version)
    finally:
        db.close()


if __name__ == "__main__":
    try:
        raiz = Path(os.getenv("XDG_STATE_HOME") or Path.home()/".local/state")
        exigir(raiz.is_absolute())
        print(json.dumps(registrar(json.loads(input()), raiz), ensure_ascii=False))
    except (KeyError, TypeError, ValueError, AttributeError, EOFError, OSError, sqlite3.Error):
        print('{"error":"entrada, estado o diario inválido"}')
        sys.exit(2)
