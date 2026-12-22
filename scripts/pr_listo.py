"""Diario local de PR. Una petición JSON por invocación, sin transporte."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fleet.tren.dominio import Entrega, clave

FOTO = {"repo", "origen", "rama", "head", "base", "destino", "ancestro"}
HITOS = ("inicio commit dirigida preparar cerrar revisar revision apto crear respuesta abierto "
         "listo entregar custodia admision merge github_solicitud github_respuesta").split()
GPT = ("gpt-6.3-astra", "gpt-6.2-sol")
NIVELES = ("normal", "alto")


def exigir(condicion):
    if not condicion:
        raise ValueError("dato o transición inválida")


def sin_duplicados(pares):
    datos = dict(pares)
    exigir(len(datos) == len(pares))
    return datos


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
    exigir(re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/[A-Za-z0-9_][A-Za-z0-9_.-]*", f["repo"])
           and not f["repo"].lower().endswith((".", ".git")))
    for k in ("rama", "base"):
        ref = f[k]
        exigir(re.fullmatch(r"[\w][\w./-]*", ref) and ".." not in ref
               and not ref.startswith(("refs/", "heads/", "tags/", "remotes/", "origin/", "home/", "Users/", "tmp/"))
               and ref != "HEAD" and not re.search("[0-9a-fA-F]{32}", ref)
               and all(part and not part.startswith(".") and not part.endswith((".", ".lock"))
                       for part in ref.split("/")))
    exigir(f["rama"] != f["base"] and all(sha(f[k]) for k in ("head", "destino", "ancestro")))


def publico(p, repo):
    exigir(set(p) == {"titulo", "descripcion", "cambios", "enlaces"})
    for k in ("titulo", "descripcion", "cambios"):
        exigir(re.fullmatch(r"[\w ,.:;()¡!¿?+-]{1,500}", p[k]) and p[k].strip()
               and not re.search(r"[0-9a-fA-F]{32}|Revisión:|\.\.", p[k], re.I))
    exigir(type(p["enlaces"]) is list)
    for url in p["enlaces"]:
        exigir(re.fullmatch(r"https://github\.com/" + re.escape(repo)
                            + r"/(?:actions/runs|issues|pull)/[1-9][0-9]*", url))


def modelos(d):
    exigir(set(d) == {"nivel", "sensible", "doble", "pendiente", "gpt", "ronda", "perfil", "verificado"})
    exigir(d["nivel"] in NIVELES and d["gpt"] in GPT and entero(d["ronda"]))
    exigir(all(type(d[k]) is bool for k in ("sensible", "doble", "pendiente", "verificado")))
    exigir(d["perfil"] in ("general", "evidencia"))
    alto = d["nivel"] == "alto"
    if d["perfil"] == "evidencia" and (alto or d["sensible"]):
        exigir(d["doble"])
    exigir(not (alto or d["perfil"] == "evidencia" and d["doble"]) or d["verificado"])
    doble = d["doble"] or alto
    return [d["gpt"], "opus-5.6"] if doble else [d["gpt"]]


def validar_revision(a, d, head):
    exigir(a["head"] == head and a["veredicto"] in ("APTO", "NO APTO", "SIN DICTAMEN"))
    exigir(type(a["hallazgos_abiertos"]) is int and a["hallazgos_abiertos"] >= 0)
    exigir(type(a["revisores"]) is list)
    exigir(sorted(r["modelo"] for r in a["revisores"]) == sorted(modelos(d)))
    for r in a["revisores"]:
        exigir(set(r) == {"modelo", "head", "esfuerzo", "veredicto"})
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
    filas, ids = listado.get("lecturas"), listado.get("candidatos")
    if filas or ids:
        s["inicial"] = False
        s.pop("sin_efecto", None)
    if (listado.get("completa") is not True or listado.get("estados") != "all"
            or listado.get("truncated") is not False or listado.get("nextCursor", True) is not None
            or type(filas) is not list or not all(isinstance(pr, dict) for pr in filas)
            or type(ids) is not list or not all(entero(n) for n in ids)
            or ids != [pr.get("numero") for pr in filas]):
        return "incompleto"
    if not filas:
        return "libre" if s.get("sin_efecto") or s.get("inicial", s["estado"] == "libre") else "incierto"
    if len(filas) != 1:
        return "ambiguo"
    return registrar_pr(s, filas[0], ahora)


def registrar_pr(s, pr, ahora):
    resultado = coincidencia(s, pr)
    if resultado in ("listo", "borrador"):
        s["numero"] = pr["numero"]
        marcar(s, "abierto", ahora)
        if resultado == "listo":
            marcar(s, "listo", ahora)
    return resultado


def evaluar(s, q, clave):
    e = q[clave]
    exigir(e["evaluacion"] == dict(foto=s["foto"], generacion=s["generacion"]))
    return e["datos"]


def archivo(ruta, datos=None):
    p = Path(ruta)
    exigir(p.is_absolute() and p.is_file() and str(p.resolve()) == ruta)
    contenido = p.read_bytes()
    if datos is not None:
        exigir(canon(json.loads(contenido.decode(), object_pairs_hook=sin_duplicados)) == canon(datos))
    return [ruta, hashlib.sha256(contenido).hexdigest()]


def vigente(s, q):
    exigir(q["limpio"] is True and canon(evaluar(s, q, "decision")) == canon(s["decision"]))
    for clave, referencia in s["archivos"].items():
        datos = evaluar(s, q, clave)
        exigir(isinstance(datos, dict) and archivo(q[clave]["ruta"], datos) == referencia)
        if clave == "apto":
            exigir(q["independiente"] is True)


def entrega(s, q):
    f, d = s["foto"], s["decision"]
    exigir(s["estado"] == "listo" and f["base"] == "main"
           and coincidencia(s, q["pr"]) == "listo" and not s["hitos"]["custodia"])
    exigir(q["ci"] == "verde" and q["autorizacion"] is True and q["watch"] is True)
    exigir(s.get("revision", {}).get("veredicto") == "APTO")
    if d["verificado"]:
        exigir(s["revision"].get("verificado") == "Verificado")
    if d["perfil"] == "general" and (d["sensible"] or d["nivel"] == "alto"):
        exigir(q.get("autorizado_head") == f["head"])
    refs = {k: v[0] for k, v in s["archivos"].items()}
    recibo = Entrega(f["repo"], s["numero"], f["head"], **refs).recibo
    exigir(s["entregas"].setdefault(recibo, s["archivos"]) == s["archivos"])
    s["recibo"] = recibo


TREN = ("custodia", "admision", "merge")


def comprobar_lote(s, q, base):
    recibos, gen = q.get("recibos"), q.get("generacion_lote")
    exigir(sha(base) and type(gen) is int and gen >= 0 and type(recibos) is list
           and all(re.fullmatch("[a-f0-9]{64}", r) for r in recibos)
           and len(set(recibos)) == len(recibos) and s["recibo"] in recibos)
    exigir(q["lote"] == clave("tren", s["foto"]["repo"], base,
                              recibos, *([gen] if gen else [])))


def admitir(s, q):
    lote = q["lote"]
    destino = q["foto"]["destino"]
    base = q.get("base_lote", destino)
    lotes = s.setdefault("lotes", [])
    if s["hitos"]["admision"]:
        if not lotes:
            lotes.append(s["lote"])
        exigir(q.get("relevo") == s["lote"] and q.get("retirado") is True and lote not in lotes)
    elif destino != s["foto"]["destino"]:
        exigir("base_lote" in q)
    if lotes or {"base_lote", "recibos", "generacion_lote"} & q.keys():
        comprobar_lote(s, q, base)
    lotes.append(lote)
    s["lote"] = lote
    s["base_lote"] = base
    s["base_explicita"] = "base_lote" in q


def observar(s, q):
    op, f, h = q["accion"], q["foto"], s["hitos"]
    exigir(h["entregar"] and q["recibo"] == s["recibo"] and entero(q["numero"])
           and q["numero"] == s["numero"] and q["estado"] == op
           and q["intento_entrega"] == s["intento_entrega"])
    exigir(all(f[k] == s["foto"][k] for k in FOTO - {"destino", "ancestro"}))
    exigir(q["modo"] == "activo" and (op == "admision" or not h[op]))
    if op != "custodia":
        exigir(h["custodia"] and re.fullmatch(r"[a-zA-Z0-9_-]+", q["lote"]))
        if op == "admision":
            admitir(s, q)
        else:
            exigir(h["admision"] and q["lote"] == s["lote"] and q["promovido"] == f["destino"]
                   and f["ancestro"] == f["head"])
            if "base_lote" in q:
                comprobar_lote(s, q, q["base_lote"])
                exigir(not s.get("base_explicita") or s["base_lote"] == q["base_lote"])
                s.update(base_lote=q["base_lote"], base_explicita=True)
            base = s.get("base_lote", s["foto"]["destino"])
            if "base_explicita" not in s and len(s.get("lotes", [])) == 1:
                # Una primera observación antigua pudo guardar C en lugar de B.
                exigir(base == s["foto"]["destino"])
            if s.get("base_explicita") or "aterrizado" in q:
                exigir(q.get("aterrizado") is True)
            exigir(f["destino"] != base)
            s["estado"] = "merged"


def aplicar(s, q, ahora):
    op, f = q["accion"], q["foto"]
    h = s["hitos"]
    out = {}
    exigir(not h["merge"])
    if "sesion" in q:
        exigir(isinstance(q["sesion"], str) and q["sesion"])
    for k, par in q.get("tiempos", {}).items():
        exigir(q["sesion"] and type(par) is list and len(par) == 2
               and all(entero(n) for n in par) and par[0] <= par[1])
        exigir((k == "cliente" and op in ("respuesta", "timeout", "sin_efecto"))
               or (k in ("espera", "preparacion") and op == "cerrar"))
    if op in ("crear", "entregar", "confirmar", "conciliar"):
        exigir(h["cerrar"])
        vigente(s, q)
    if op == "inicio":
        exigir(not h["inicio"])
    elif op == "renovar":
        anterior = s
        s = nuevo(f, s["trabajo"], s["entregas"])
        s["hitos"].update(inicio=h["inicio"], commit=h["commit"])
        reintento = (anterior["estado"] == "sin_efecto_confirmado"
                     and f == anterior["foto"] and not anterior.get("invalidada"))
        s["inicial"] = reintento or anterior.get("inicial", anterior["estado"] == "libre")
        if reintento or anterior.get("reintento"):
            s["reintento"] = True
            if f != anterior["foto"] or anterior.get("invalidada"):
                s["inicial"] = False
                s["estado"] = "incierto"
        if anterior["estado"] != "libre" and not reintento:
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
        r, d = evaluar(s, q, "dirigida"), evaluar(s, q, "decision")
        exigir(q["limpio"] is True and r["head"] == f["head"] and r["resultado"] == "limpio")
        modelos(d)
        exigir(s["nivel"] == d["nivel"])
        s["archivos"] = dict(dirigida=archivo(q["dirigida"]["ruta"], r))
        s["publico"]["enlaces"] = q["enlaces"]
        publico(s["publico"], f["repo"])
        s["decision"] = d
    elif op == "revisar":
        exigir(h["cerrar"] and not h["revision"] and not h["revisar"])
    elif op == "revision":
        exigir(h["cerrar"] and not h["entregar"] and q["independiente"] is True)
        ruta = s["archivos"]["dirigida"][0]
        exigir(archivo(ruta) == s["archivos"]["dirigida"])
        a = evaluar(s, q, "apto")
        validar_revision(a, s["decision"], f["head"])
        exigir(q["apto"]["ruta"] != ruta)
        s["archivos"]["apto"] = archivo(q["apto"]["ruta"], a)
        s["revision"] = a
        if a["veredicto"] == "APTO":
            marcar(s, "apto", ahora)
    elif op == "crear":
        exigir(s["estado"] == "libre" and q["autorizado"] is True)
        exigir(s.get("revision", {}).get("veredicto") == "APTO"
               or s["decision"]["pendiente"] and "revision" not in s)
        s["estado"] = confirmar(s, q["listado"], ahora)
        if s["estado"] == "libre":
            args = argumentos(s)
            s.pop("sin_efecto", None)
            s.update(inicial=False, estado="intencion", intento=uuid.uuid4().hex, sello=huella([f, args]))
            h["crear"], h["respuesta"] = ahora, None
            out.update(argumentos=args, sello=s["sello"])
    elif op in ("timeout", "sin_efecto", "respuesta"):
        exigir(s["estado"] == "intencion" and q["intento"] == s["intento"])
        if op == "respuesta":
            r = q["respuesta"]
            exigir(entero(r["number"]) and r["repository"] == f["repo"]
                   and r["headBranch"] == f["rama"] and type(r["created"]) is bool)
            s.update(numero=r["number"], created=r["created"])
        elif op == "sin_efecto":
            exigir(q["push"] is False and q["creacion"] is False)
            s["sin_efecto"] = True
        s["estado"] = op
    elif op == "confirmar":
        exigir(s["estado"] in ("respuesta", "borrador", "listo"))
        s["estado"] = registrar_pr(s, q["pr"], ahora)
    elif op == "conciliar":
        s["estado"] = confirmar(s, q["listado"], ahora)
        if s.get("sin_efecto") and s["estado"] == "libre":
            s["estado"] = "sin_efecto_confirmado"
    elif op == "entregar":
        entrega(s, q)
        s["intento_entrega"] = uuid.uuid4().hex
    elif op in TREN:
        observar(s, q)
    else:
        raise ValueError
    if op in h and op != "crear":
        marcar(s, op, ahora)
    if op in ("preparar", "cerrar", "revision"):
        out["texto"] = argumentos(s)["body"]
    return s, out


def nuevo(f, trabajo, entregas):
    return dict(trabajo=trabajo, generacion=uuid.uuid4().hex, foto=f, estado="libre", inicial=True,
                hitos=dict.fromkeys(HITOS), entregas=entregas)


TRAMOS = dict(trabajo=("inicio", "commit"), dirigida=("dirigida", "cerrar"),
              creacion=("cerrar", "crear"), revision=("revisar", "revision"),
              apto=("revisar", "apto"), respuesta=("crear", "respuesta"),
              apertura=("crear", "abierto"), listo=("abierto", "listo"),
              hasta_listo=("inicio", "listo"), entrega=("listo", "entregar"),
              custodia=("entregar", "custodia"), admision=("custodia", "admision"),
              merge=("admision", "merge"))


def intervalo(hitos, inicio, fin):
    if inicio not in hitos:
        return None
    if fin not in hitos:
        return -1
    a, b = hitos[inicio], hitos[fin]
    if a[:2] == b[:2] and a[1] and b[2] >= a[2]:
        return b[2] - a[2]


def resumir(valores):
    muestra = sorted(v for v in valores if v is not None and v >= 0)
    n = len(muestra)
    return dict(n=n, faltantes=valores.count(None), censura=valores.count(-1),
                p50=muestra[math.ceil(.5*n)-1] if n else None,
                p90=muestra[math.ceil(.9*n)-1] if n else None)


def reloj():
    if sys.platform == "darwin" and sys.version_info < (3, 10):
        return time.clock_gettime_ns(time.CLOCK_MONOTONIC), "clock_gettime"
    return time.monotonic_ns(), time.get_clock_info("monotonic").implementation


def disponibilidad(s, foto):
    if any(foto[k] != s["foto"][k] for k in FOTO - {"destino", "ancestro"}):
        return "invalidada"
    if s["hitos"]["merge"]:
        return "merged"
    if s.get("invalidada"):
        return "invalidada"
    if s["hitos"]["entregar"] and s["estado"] == "listo":
        return "entregada"
    return s["estado"] if foto == s["foto"] else "invalidada"


def historial(db, foto):
    grupos, primeras = {}, {}
    for utc, mono, host, entrada, estado in db.execute(
            "SELECT utc,mono,host,entrada,estado FROM diario ORDER BY version"):
        s, q = json.loads(estado), json.loads(entrada)
        g = grupos.setdefault(s["generacion"], dict(marcas={}, entregas=[]))
        marca = ((host, s.get("reloj")), q.get("sesion") if s.get("reloj") else None, mono)
        for k in ("generacion", "intento", "created", "numero", "estado", "hitos", "lotes"):
            if k in s:
                g[k] = s[k]
        g["estado"] = disponibilidad(s, foto)
        for k, t in s["hitos"].items():
            if t == utc:
                g["marcas"].setdefault(k, marca)
                primeras.setdefault(k, marca)
        if s.get("invalidada") and q["accion"] not in TREN:
            continue
        if q["accion"] == "entregar":
            marcas = g["marcas"]
            marcas["actual"] = marca
            g["entregas"].append(dict(intento=s["intento_entrega"], utc=utc,
                                      reiteracion_ns=intervalo(marcas, "ultimo", "actual"),
                                      custodia_ns=-1))
            marcas["ultimo"] = marca
        elif q["accion"] == "custodia":
            g["entregas"][-1]["custodia_ns"] = intervalo(g["marcas"], "ultimo", "custodia")
        for k, par in q.get("tiempos", {}).items():
            g[k] = par[1] - par[0]
    for g in grupos.values():
        if g["generacion"] != s["generacion"] and g["estado"] == "listo":
            g["estado"] = "anterior"
        marcas = g.pop("marcas")
        ns = {k: intervalo(marcas, *par) for k, par in TRAMOS.items()}
        if g["entregas"]:
            ns["custodia"] = g["entregas"][-1]["custodia_ns"]
        ns.update(cliente=g.get("cliente"), espera=g.get("espera"),
                  preparacion=g.get("preparacion"), github=None)
        g["duracion_ns"] = ns
    resumen = {k: resumir([g["duracion_ns"][k] for g in grupos.values()]) for k in ns}
    trabajo = {k: intervalo(primeras, *TRAMOS[k]) for k in ("trabajo", "hasta_listo")}
    for k, valor in trabajo.items():
        resumen[k] = resumir([valor])
    resumen["custodia"] = resumir([e["custodia_ns"] for g in grupos.values() for e in g["entregas"]])
    return dict(historial=list(grupos.values()), resumen_ns=resumen, trabajo_ns=trabajo)


def registrar(q, raiz):
    f = q["foto"]
    validar_foto(f)
    carpeta = raiz / "pao-pr-listo"
    consulta = q["accion"] == "estado"
    if not consulta:
        carpeta.mkdir(mode=0o700, parents=True, exist_ok=True)
    exigir(carpeta.is_dir())
    exigir(not carpeta.is_symlink() and not carpeta.stat().st_mode & 0o077)
    diario = carpeta / (huella([f["repo"].lower(), f["rama"]]) + ".sqlite")
    exigir(not diario.is_symlink())
    exigir(not consulta or diario.is_file())
    uri = diario.absolute().as_uri()
    db = sqlite3.connect(uri + "?mode=ro", uri=True) if consulta else sqlite3.connect(diario)
    try:
        ultimo = "SELECT version,estado FROM diario ORDER BY version DESC LIMIT 1"
        if consulta:
            db.execute("BEGIN")
            try:
                row = db.execute(ultimo).fetchone()
            except sqlite3.OperationalError as error:
                # Python anterior a 3.11 no expone el código extendido de SQLite.
                nombre = getattr(error, "sqlite_errorname", None)
                if nombre != "SQLITE_READONLY_ROLLBACK" and not (
                        nombre is None and str(error) == "attempt to write a readonly database"):
                    raise
                db.close()
                db = sqlite3.connect(uri + "?mode=rw", uri=True)
                db.execute("BEGIN")
                row = db.execute(ultimo).fetchone()
        else:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS diario(version INTEGER PRIMARY KEY, "
                       "utc INTEGER, mono INTEGER, host TEXT, entrada TEXT, estado TEXT)")
            row = db.execute(ultimo).fetchone()
        version, s = (row[0], json.loads(row[1])) if row else (0, nuevo(f, uuid.uuid4().hex, {}))
        out = {}
        exigir(f["repo"] == s["foto"]["repo"])
        if not consulta:
            exigir(type(q["version"]) is int and version == q["version"])
            exigir((version == 0) == (q["accion"] == "inicio"))
            ahora = time.time_ns()
            deriva = f != s["foto"] and q["accion"] not in (*TREN, "renovar")
            if not deriva and "decision" in s and q["accion"] in ("crear", "entregar", "confirmar", "conciliar"):
                decision = evaluar(s, q, "decision")
                modelos(decision)
                deriva = canon(decision) != canon(s["decision"])
            if deriva:
                s["invalidada"] = True
            else:
                exigir(not s.get("invalidada") or q["accion"] in (*TREN, "renovar"))
                s, out = aplicar(s, q, ahora)
            version += 1
            mono, fuente = reloj()
            s["reloj"] = [sys.executable, sys.version, fuente]
            db.execute("INSERT INTO diario VALUES(?,?,?,?,?,?)",
                       (version, ahora, mono, socket.gethostname(), canon(q), canon(s)))
            db.commit()
            exigir(not deriva)
        else:
            exigir(version)
            out.update(historial(db, f))

        for k in ("trabajo", "generacion", "estado", "hitos", "intento", "numero",
                  "intento_entrega", "invalidada", "created"):
            if k in s:
                out[k] = s[k]
        out["estado"] = disponibilidad(s, f)
        if out["estado"] == "invalidada":
            out["invalidada"] = True
        return dict(out, version=version)
    finally:
        db.close()


if __name__ == "__main__":
    try:
        raiz = Path(os.getenv("XDG_STATE_HOME") or Path.home()/".local/state")
        exigir(raiz.is_absolute())
        solicitud = json.loads(input(), object_pairs_hook=sin_duplicados)
        print(json.dumps(registrar(solicitud, raiz), ensure_ascii=False))
    except (KeyError, TypeError, ValueError, AttributeError, EOFError, RecursionError, OSError, sqlite3.Error):
        print('{"error":"entrada, estado o diario inválido"}')
        sys.exit(2)
