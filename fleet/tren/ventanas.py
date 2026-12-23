"""Ventanas de migración y avisos de migración de los repos inscritos activos.

Felix decidió el 2026-11-26 que las ventanas de migración se dan sin
preguntarle y que renumera quien aterriza segundo. Un head vivo que toca los
directorios de `ventanas.migraciones` recibe la ventana [ahora, ahora +
duracion_h] sólo cuando su journal está sincronizado con main, en cada
directorio que toca:
- las entradas de main son un prefijo intacto del journal del head;
- las altas siguen el idx de main y tienen un `when` creciente;
- cada snapshot nuevo encadena su `prevId` al anterior;
- el diff no toca migraciones que main ya tiene.

La ventana no autoriza nada más: un head de `heads_autorizados` también salta
la retención por categorías sensibles y por la etiqueta de alto riesgo. Por
eso sólo se da si el head ya tenía OK, o si no es sensible ni de alto riesgo,
o si su APTO trae el APTO doble (ver apto_doble).

Un head que no cumple no recibe ventana. Si el motivo es del PR, el dueño lo
sabe por un comentario único. La config se escribe bajo su propio candado, sin
esperar a los ticks, con respaldo, reemplazo atómico y modo 0600.
"""
import calendar
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from fnmatch import fnmatchcase
from dataclasses import dataclass
from typing import Optional

from dominio import Rechazado, clave
from feedback import EscritorGitHub
from inscripcion import activacion
from instalar import atomico
from ledger import Ledger, candado_programa, directorio_estado


MARGEN_S = 6 * 3600
DURACION_DEFECTO_H = 72
CANDADO_PLAZO_S = 1500
REINTENTO_S = 2
# Felix 2026-11-27, 2026-11-28 y 2026-12-11 (SEN-8217): asientos del APTO doble.
# El de Opus es un prefijo de `modelo`. El de Sol son nombres exactos (ver `del_asiento_sol`). La regla no vence,
# salvo para los nombres de `ASIENTO_SOL_HASTA`.
ASIENTO_OPUS = "opus"
# Los nombres 5.5 siguen porque hay entregas firmadas con ellos.
ASIENTO_SOL = ("gpt-6.3-astra", "gpt-6.2-sol", "sonnet-5.6", "opus-5.6", "sonnet-5.5", "opus-5.5")
# Felix 2026-12-23: sin cuota de GPT, «Opus y Fable» revisan «En todos los proyectos» hasta que vuelva.
ASIENTO_SOL_HASTA = {"fable-5.2": calendar.timegm((2026, 12, 27, 10, 15, 0))}
ERRORES = (subprocess.SubprocessError, OSError, ValueError, KeyError)
# Motivos que corrige el dueño del PR: el resto (sensibles, alto riesgo, lecturas) no se le avisa.
AVISABLES = {
    "journal-no-sincronizado-con-main":
        "El journal del PR no sigue al de `main`.",
    "toca-drizzle-sin-alta-en-journal":
        "El PR toca archivos de migración pero no agrega ninguna entrada al journal.",
    "idx-no-consecutivo":
        "Los idx nuevos deben seguir al último de `main`, sin saltos.",
    "tag-no-consecutivo":
        "El prefijo del tag de cada migración nueva debe seguir al del último tag de `main`, sin repetirlo ni saltos.",
    "when-no-creciente":
        "El `when` de cada migración nueva debe ser mayor que el de la anterior.",
    "snapshot-mal-encadenado":
        "El `prevId` de cada snapshot nuevo debe ser el `id` del snapshot anterior.",
    "snapshot-id-repetido":
        "Dos snapshots nuevos comparten `id`.",
    "toca-migraciones-de-main":
        "El PR modifica migraciones que `main` ya tiene. Una migración aterrizada no se edita: agrega otra.",
}
REGLA = ("Regla del tren: renumera quien aterriza segundo. Renumera la migración del PR sobre `main`, "
         "reencadena el `prevId` de su snapshot y entrega el head nuevo.")


def utc(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def epoch(texto):
    return calendar.timegm(time.strptime(texto, "%Y-%m-%dT%H:%M:%SZ"))


@dataclass(frozen=True)
class Negada:
    """Por qué un head no recibe ventana. `llave` distingue un aviso de otro para el mismo head."""
    codigo: str
    directorio: str = ""
    detalle: Optional[dict] = None
    llave: str = ""

    @property
    def aviso(self):
        return self.codigo.split(":", 1)[0] in AVISABLES


@dataclass(frozen=True)
class Bloque:
    migraciones: tuple
    duracion_s: float


def bloque(config_repo):
    """Valida `ventanas` de la config del repo. Un bloque inválido no da ventanas."""
    valor = config_repo.get("ventanas")
    if not isinstance(valor, dict) or set(valor) - {"migraciones", "duracion_h"}:
        raise ValueError("ventanas inválido")
    carpetas = valor.get("migraciones")
    if not isinstance(carpetas, list) or not carpetas or not all(
            isinstance(c, str) and c and "\0" not in c and not c.startswith("/")
            and ".." not in c.split("/") for c in carpetas):
        raise ValueError("ventanas.migraciones debe listar rutas relativas")
    horas = valor.get("duracion_h", DURACION_DEFECTO_H)
    if type(horas) not in (int, float) or not math.isfinite(horas) or horas * 3600 <= MARGEN_S:
        raise ValueError("ventanas.duracion_h debe superar el margen de renovación de 6 h")
    return Bloque(tuple(dict.fromkeys(c.rstrip("/") + "/" for c in carpetas)), horas * 3600)


class Checkout:
    def __init__(self, ruta):
        self.ruta = ruta

    def git(self, *args):
        return subprocess.run(["git", "-C", self.ruta, *args], check=True, capture_output=True,
                              text=True, timeout=120).stdout

    def existe(self, commit, ruta):
        return subprocess.run(["git", "-C", self.ruta, "cat-file", "-e", f"{commit}:{ruta}"],
                              capture_output=True, timeout=30).returncode == 0

    def json(self, commit, ruta):
        return json.loads(self.git("show", f"{commit}:{ruta}"))

    def traer_main(self):
        self.git("fetch", "-q", "origin", "+refs/heads/main:refs/ventanas-auto/main")
        return self.git("rev-parse", "refs/ventanas-auto/main").strip()

    def tiene(self, head):
        return subprocess.run(["git", "-C", self.ruta, "cat-file", "-e", f"{head}^{{commit}}"],
                              capture_output=True, timeout=30).returncode == 0


def prefijo(entrada):
    """Número del prefijo del tag (`0047_x` → 47).

    En un journal con una migración manual (Hasito tiene un `0023a`) el prefijo
    va por delante del idx, así que el siguiente número sale del tag, no del idx.
    Un tag sin prefijo numérico cae al idx.
    """
    encontrado = re.match(r"(\d+)(?:_|$)", entrada["tag"])
    return int(encontrado.group(1)) if encontrado else entrada["idx"]


def ruta_snapshot(directorio, numero):
    """Los snapshots se llaman por el prefijo del tag, no por el idx."""
    return directorio + f"meta/{numero:04d}_snapshot.json"


def nuevo_tag(tag, numero):
    return f"{numero:04d}_" + tag.split("_", 1)[1] if "_" in tag else f"{numero:04d}"


def desincronizado(directorio, jm, jh):
    """Qué idx tiene main que el PR también ocupa, y qué número le toca a cada migración propia."""
    comun = next((i for i, (a, b) in enumerate(zip(jm, jh)) if a != b), min(len(jm), len(jh)))
    propias = jh[comun:]
    ultimo = jm[-1]["idx"]
    siguiente = prefijo(jm[-1]) + 1
    detalle = {"main_ultimo": ultimo, "main_ultimo_tag": jm[-1]["tag"],
               "main_ocupa": [{"idx": e["idx"], "tag": e["tag"]} for e in jm[comun:]],
               "pr": [{"idx": e["idx"], "tag": e["tag"], "nuevo": nuevo_tag(e["tag"], siguiente + i)}
                      for i, e in enumerate(propias)]}
    return Negada("journal-no-sincronizado-con-main", directorio, detalle,
                  f"journal-no-sincronizado-con-main@{directorio}@{ultimo}")


def revisar_directorio(co, directorio, main, head, tocados):
    """None si el head es elegible en este directorio; si no, la Negada."""
    def negada(codigo):
        return Negada(codigo, directorio, llave=f"{codigo}@{directorio}")

    jm = co.json(main, directorio + "meta/_journal.json")["entries"]
    jh = co.json(head, directorio + "meta/_journal.json")["entries"]
    if jh[:len(jm)] != jm:
        return desincronizado(directorio, jm, jh)
    altas = jh[len(jm):]
    if not altas:
        return negada("toca-drizzle-sin-alta-en-journal")
    previo_when = jm[-1]["when"]
    # Una migración sólo de datos no trae snapshot; el siguiente se encadena al último que existe.
    previo_id = next((co.json(main, ruta_snapshot(directorio, prefijo(x)))["id"]
                      for x in reversed(jm)
                      if co.existe(main, ruta_snapshot(directorio, prefijo(x)))), None)
    if previo_id is None:
        return Negada("lectura-fallida:sin-snapshot-en-main", directorio)
    ids_nuevos = set()
    permitidos = {directorio + "meta/_journal.json"}
    for i, alta in enumerate(altas):
        # El idx y el prefijo del tag se validan por separado: pueden ir desfasados en main.
        idx = jm[-1]["idx"] + 1 + i
        numero = prefijo(jm[-1]) + 1 + i
        if alta["idx"] != idx:
            return negada(f"idx-no-consecutivo:{alta['tag']}")
        if not alta["tag"].startswith(f"{numero:04d}_"):
            return negada(f"tag-no-consecutivo:{alta['tag']}")
        if alta["when"] <= previo_when:
            return negada(f"when-no-creciente:{alta['tag']}")
        co.git("cat-file", "-e", f"{head}:{directorio}{alta['tag']}.sql")
        permitidos.add(directorio + f"{alta['tag']}.sql")
        previo_when = alta["when"]
        ruta_snap = ruta_snapshot(directorio, numero)
        if not co.existe(head, ruta_snap):
            continue
        snap = co.json(head, ruta_snap)
        if snap.get("prevId") != previo_id or snap.get("id") == previo_id:
            return negada(f"snapshot-mal-encadenado:{numero:04d}")
        if snap["id"] in ids_nuevos:
            return negada(f"snapshot-id-repetido:{numero:04d}")
        ids_nuevos.add(snap["id"])
        permitidos.add(ruta_snap)
        previo_id = snap["id"]
    ajenos = sorted(set(tocados) - permitidos)
    if ajenos:
        return negada("toca-migraciones-de-main:" + ",".join(a.rsplit("/", 1)[-1] for a in ajenos[:3]))
    return None


def nombres(salida):
    """Rutas de `git diff --name-only -z`: sin -z, git entrecomilla las rutas no ASCII y no coinciden
    con los patrones de sensibles que el tick aplica a los nombres de GitHub."""
    return [ruta for ruta in salida.split("\0") if ruta]


def revisar(co, directorios, pr, head, main):
    """None si el head es elegible; si no, la Negada. Cada directorio es un journal propio."""
    if not co.tiene(head):
        co.git("fetch", "-q", "origin", f"+refs/pull/{pr}/head:refs/ventanas-auto/pr-{pr}")
        if co.git("rev-parse", f"refs/ventanas-auto/pr-{pr}").strip() != head:
            return Negada("head-distinto-al-del-pr")
    base = co.git("merge-base", main, head).strip()
    revisados = 0
    for directorio in directorios:
        # Sin detección de renombres: un archivo movido cuenta con su ruta vieja y con la nueva.
        tocados = nombres(co.git("diff", "--no-renames", "--name-only", "-z", base, head, "--",
                                 directorio))
        if not tocados:
            continue
        negada = revisar_directorio(co, directorio, main, head, tocados)
        if negada is not None:
            return negada
        revisados += 1
    return None if revisados else Negada("sin-migracion")


def del_asiento_opus(modelo):
    return modelo.startswith(ASIENTO_OPUS)


def del_asiento_sol(modelo, ahora):
    """El campo entero es un nombre vigente del asiento, quizá con una sola nota cerrada al final.

    Vale `sonnet-5.5 (sustituye gpt-6.2-sol)`. `opus-5.5` no admite `opus-5.50`
    ni `opus-5.5-20261211`.
    """
    vigentes = (*ASIENTO_SOL, *(n for n, hasta in ASIENTO_SOL_HASTA.items() if ahora < hasta))
    return any(re.fullmatch(re.escape(n) + r"(?: \([^()]*\))?", modelo) for n in vigentes)


def revisor_apto(r, head, del_asiento):
    """`r` es un APTO high sobre `head` de un `modelo` que cumple `del_asiento`."""
    return (isinstance(r, dict) and del_asiento(str(r.get("modelo", ""))) and
            r.get("esfuerzo") == "high" and r.get("veredicto") == "APTO" and r.get("head") == head)


def veredictos_distintos(opus, sol):
    """El par no es un veredicto contado dos veces: `sol` no es Opus, o los dos traen `reporte` propio y distinto."""
    if not del_asiento_opus(str(sol.get("modelo", ""))):
        return True
    a, b = (r["reporte"].strip() if isinstance(r.get("reporte"), str) else "" for r in (opus, sol))
    return bool(a and b) and a != b


def apto_doble(apto, head, ahora):
    """Un APTO high de Opus y otro del asiento de Sol sobre el head autorizan alto riesgo y sensibles.

    Felix 2026-11-27, 2026-11-28 y 2026-12-11 (SEN-8217). Si los dos son
    Opus, cada entrada nombra su `reporte` y los dos difieren: un veredicto no
    ocupa dos asientos. Un nombre de `ASIENTO_SOL_HASTA` cuenta sólo si `ahora`
    es anterior a su fecha. El APTO de la entrega es una ruta local o un JSON
    en línea. Una URL o un APTO sin `revisores` no autoriza nada.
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
            type(d.get("hallazgos_abiertos")) is int and d["hallazgos_abiertos"] == 0 and
            d.get("verificado") == "Verificado" and
            isinstance(revisores, list)):
        return False
    opus = [r for r in revisores if revisor_apto(r, head, del_asiento_opus)]
    sol = [r for r in revisores if revisor_apto(r, head, lambda m: del_asiento_sol(m, ahora))]
    return any(veredictos_distintos(o, s) for o in opus for s in sol)


def etiquetas_gh(repo, pr):
    return subprocess.run(["gh", "api", f"repos/{repo}/issues/{pr}/labels", "--jq", ".[].name"],
                          check=True, capture_output=True, text=True, timeout=60).stdout.split()


def permiso(co, repo, config_repo, pr, head, main, previos, etiquetas):
    """La ventana no autoriza nada más: sin OK previo, el PR no debe ser sensible ni alto riesgo.

    En el tren, un head de heads_autorizados también salta la retención por
    categorías sensibles y por la etiqueta de alto riesgo, y eso pide el OK de
    Felix (merge.md, Entrega al tren).
    """
    if head in previos:
        return None
    base = co.git("merge-base", main, head).strip()
    # Sin detección de renombres, como el tick: mover un archivo sensible cuenta su ruta vieja.
    archivos = nombres(co.git("diff", "--no-renames", "--name-only", "-z", base, head))
    categorias = sorted(c for c, patrones in config_repo["sensibles"].items()
                        if any(fnmatchcase(a, p) for p in patrones for a in archivos))
    if categorias:
        return Negada("sensible-sin-ok-de-felix:" + ",".join(categorias))
    if set(etiquetas(repo, pr)) & set(config_repo.get("etiquetas_alto_riesgo", ["alto-riesgo"])):
        return Negada("alto-riesgo-sin-ok-de-felix")
    return None


def cabeza(entrada):
    return entrada if isinstance(entrada, str) else entrada.get("head")


def cubiertos(config_repo, ahora):
    """Heads con ventana que sigue vigente con margen."""
    return {e["head"] for e in config_repo.get("heads_autorizados", [])
            if isinstance(e, dict) and e.get("ventana")
            and epoch(e["ventana"]["fin"]) - ahora > MARGEN_S}


def vivas_ledger(repo):
    ledger = Ledger()
    try:
        with ledger.transaccion(escritura=False):
            estado = ledger.estado(repo, historia=True)
    finally:
        ledger.close()
    return sorted({(e.entrega.pr, e.entrega.head, e.entrega.apto) for e in estado.entradas
                   if e.terminal is None and not isinstance(e.admision, Rechazado)},
                  key=lambda t: (t[0], t[1]))


@dataclass
class Plan:
    main: str
    plan: dict
    sin_ventana: set
    por_apto: dict
    negadas: list
    previos: frozenset = frozenset()

    def resumen(self, repo):
        return {"repo": repo, "main": self.main, "plan": dict(sorted(self.plan.items())),
                "sin_ventana": sorted(self.sin_ventana), "apto_doble": sorted(self.por_apto)}


def planear(repo, config_repo, co, directorios, vivas, ahora, etiquetas):
    main = co.traer_main()
    cubierto = cubiertos(config_repo, ahora)
    previos = {cabeza(e) for e in config_repo.get("heads_autorizados", [])}
    resultado = Plan(main, {}, set(), {}, [], previos)
    for pr, head, apto in vivas:
        doble = head not in previos and apto_doble(apto, head, ahora)
        # Un head de journal mal formado (when no numérico, entries nulo, tag que no es texto)
        # lanza TypeError, AttributeError o IndexError: se niega ese head, no la pasada de todos.
        try:
            negada = revisar(co, directorios, pr, head, main)
            if negada is None and not doble:
                negada = permiso(co, repo, config_repo, pr, head, main, previos, etiquetas)
        except Exception as error:
            negada = Negada(f"lectura-fallida:{type(error).__name__}")
        if head in cubierto:
            # Ya tiene ventana vigente: no se planea nada ni se le quita. Pero si otro PR aterrizó
            # primero y su journal quedó atrás, el dueño debe saberlo ahora, no al vencer la ventana.
            if negada is not None and negada.aviso:
                resultado.negadas.append((pr, head, negada))
            continue
        if negada is None:
            resultado.plan[head] = pr
            if doble:
                resultado.por_apto[head] = apto
        elif negada.codigo == "sin-migracion":
            if doble:
                resultado.plan[head] = pr
                resultado.sin_ventana.add(head)
                resultado.por_apto[head] = apto
        else:
            resultado.negadas.append((pr, head, negada))
    return resultado


def texto_aviso(negada, main):
    codigo = negada.codigo.split(":", 1)[0]
    lineas = [AVISABLES[codigo], ""]
    if negada.detalle is not None:
        d = negada.detalle
        if d["main_ocupa"]:
            ocupa = ", ".join(f"`{e['tag']}`" for e in d["main_ocupa"])
            lineas.append(f"En `{negada.directorio}` `main` ya tiene {ocupa} y llega hasta el idx "
                          f"{d['main_ultimo']} (`{d['main_ultimo_tag']}`).")
        else:
            lineas.append(f"En `{negada.directorio}` `main` llega hasta el idx {d['main_ultimo']} "
                          f"(`{d['main_ultimo_tag']}`) y el PR parte de un `main` más viejo.")
        for e in d["pr"]:
            lineas.append(f"- `{e['tag']}` pasa a `{e['nuevo']}`.")
    else:
        lineas.append(f"Directorio: `{negada.directorio}`. Motivo: `{negada.codigo}`.")
    return "\n".join([*lineas, "", REGLA, "",
                      f"Sin esto el tren no da ventana de migración a este head. `main` revisado: `{main[:9]}`."])


def estado_ruta(repo):
    return directorio_estado() / "ventanas" / (repo.replace("/", "__") + ".json")


def leer_estado(ruta):
    try:
        valor = json.loads(ruta.read_text())
        return valor if isinstance(valor, dict) else {}
    except (OSError, ValueError):
        return {}


def guardar_estado(ruta, estado):
    ruta.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomico(ruta, json.dumps(estado, sort_keys=True).encode())


@contextmanager
def registrando(repo, eventos, ahora):
    """Guarda `eventos` al salir. La transacción se abre antes del cuerpo: si el ledger está ocupado, no corre."""
    ledger = Ledger()
    try:
        with ledger.transaccion():
            yield
            for tipo, payload in eventos:
                ledger.evento(repo, tipo, ahora, payload)
    finally:
        ledger.close()


def registrar(repo, eventos, ahora):
    with registrando(repo, eventos, ahora):
        pass


def avisar(repo, plan, estado, escritor, errores):
    """Un comentario por (head, motivo, main del journal); el marcador reconcilia con GitHub."""
    avisos = estado.setdefault("avisos", {})
    for pr, head, negada in plan.negadas:
        if not negada.aviso or negada.llave in avisos.get(head, []):
            continue
        try:
            escritor.comentario(repo, pr, clave("aviso-migracion", head, negada.llave),
                                texto_aviso(negada, plan.main))
        except ERRORES as error:
            errores.append(f"aviso #{pr}: {type(error).__name__}")
            continue
        avisos.setdefault(head, []).append(negada.llave)


def negar(repo, plan, estado, ahora):
    """Eventos de `ventana-negada`: uno por head, motivo y main."""
    vistos = estado.setdefault("negadas", {})
    eventos = []
    for pr, head, negada in plan.negadas:
        llave = f"{head}:{plan.main}"
        if vistos.get(llave) == negada.codigo:
            continue
        vistos[llave] = negada.codigo
        eventos.append(("ventana-negada", {"pr": pr, "head": head, "main": plan.main,
                                           "motivo": negada.codigo, "directorio": negada.directorio}))
    return eventos


def escribir_config(ruta, repo, plan, ahora, duracion_s):
    """Bajo candado: agrega o renueva las ventanas del plan. Devuelve (heads escritos, inicio, fin)."""
    config = json.loads(ruta.read_text())
    lista = config["repos"][repo].setdefault("heads_autorizados", [])
    inicio, fin = utc(ahora), utc(ahora + duracion_s)
    cubierto = cubiertos(config["repos"][repo], ahora)
    hechos = []
    for head in sorted(plan.plan):
        pos = [i for i, e in enumerate(lista) if cabeza(e) == head]
        if not pos and head in plan.previos:
            # Le quitaron el OK después de planear: la próxima pasada decide sin él.
            continue
        if head in cubierto:
            # Otro le dio ventana después de planear; puede durar más que la de aquí.
            continue
        if head in plan.sin_ventana:
            # APTO doble sin migración: autorización simple.
            if not pos:
                lista.append({"head": head})
                hechos.append(head)
            continue
        entrada = {"head": head, "ventana": {"inicio": inicio, "fin": fin}}
        if pos:
            lista[pos[0]] = entrada
        else:
            lista.append(entrada)
        hechos.append(head)
    if hechos:
        # Dos repos pueden escribir en el mismo segundo: el repo y un contador evitan pisar la copia.
        sello = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ahora)) + "-" + repo.replace("/", "__")
        respaldo, n = ruta.with_name(ruta.name + ".antes-ventanas-" + sello), 1
        while respaldo.exists():
            respaldo, n = ruta.with_name(f"{ruta.name}.antes-ventanas-{sello}-{n}"), n + 1
        shutil.copy2(ruta, respaldo)
        atomico(ruta, (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode())
        os.chmod(ruta, 0o600)
    return hechos, inicio, fin


@contextmanager
def candado_exclusivo(ruta):
    """Nunca espera: rinde falso si otro proceso lo tiene."""
    ruta.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ruta.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


@contextmanager
def candado_config():
    """Un solo escritor de la config, sin una instalación en curso. Nunca espera: rinde falso si está ocupado.

    No excluye a los ticks: cada uno lee la config una vez al empezar, un gancho puede releerla antes del
    push, y el reemplazo es atómico. Agregar o renovar permisos no invalida lo que ninguno de los dos leyó.
    """
    with candado_programa(exclusivo=False) as libre:
        if not libre:
            yield False
            return
        with candado_exclusivo(directorio_estado() / "config.lock") as escritor:
            yield escritor


def candado_pasada(repo):
    """Una pasada por repo: su estado se lee al empezar y se guarda entero al terminar."""
    return candado_exclusivo(estado_ruta(repo).with_suffix(".lock"))


def con_candado(candado, accion, reloj, dormir, limite):
    """Corre `accion` con `candado()`; si sigue ocupado al llegar a `limite`, devuelve (False, None)."""
    while True:
        with candado() as libre:
            if libre:
                return True, accion()
        if reloj() >= limite:
            return False, None
        dormir(REINTENTO_S)


def pasada(repo, ruta_config, *, seco, reloj=time.time, escritor=None, etiquetas=None,
           vivas=None, dormir=time.sleep, plazo_candado_s=CANDADO_PLAZO_S):
    ruta_config = Path(ruta_config)
    limite = reloj() + plazo_candado_s

    def planear_ahora():
        config_repo = json.loads(ruta_config.read_text())["repos"][repo]
        ventanas = bloque(config_repo)
        ahora = reloj()
        return ventanas, ahora, planear(
            repo, config_repo, Checkout(config_repo["git"]), ventanas.migraciones,
            (vivas_ledger if vivas is None else vivas)(repo), ahora, etiquetas_gh if etiquetas is None else etiquetas)

    if seco:
        return 0, planear_ahora()[2].resumen(repo)

    def aplicar():
        ventanas, ahora, plan = planear_ahora()
        return escribir_pasada(repo, ruta_config, plan, ventanas.duracion_s, ahora,
                               escritor or EscritorGitHub(), reloj, dormir, limite)
    corrio, salida = con_candado(lambda: candado_pasada(repo), aplicar, reloj, dormir, limite)
    return salida if corrio else (75, {"repo": repo, "candado": "ocupado"})


def escribir_pasada(repo, ruta_config, plan, duracion_s, ahora, escritor, reloj, dormir, limite):
    """Con el candado de la pasada tomado: avisa, escribe la config y registra. Devuelve (código, resultado)."""
    resultado = plan.resumen(repo)
    ruta_estado = estado_ruta(repo)
    estado = leer_estado(ruta_estado)
    errores = []
    avisar(repo, plan, estado, escritor, errores)
    eventos = negar(repo, plan, estado, ahora)
    codigo = 0
    if plan.plan:
        def escribir():
            escrito = reloj()
            with registrando(repo, eventos, escrito):
                hechos, inicio, fin = escribir_config(ruta_config, repo, plan, escrito, duracion_s)
                registro = estado.setdefault("apto_doble", {})
                for head in hechos:
                    apto = plan.por_apto.get(head)
                    if apto is not None:
                        registro[head] = {"pr": plan.plan[head], "apto": apto, "desde": inicio,
                                          "autorizado_por": "apto-doble"}
                        eventos.append(("autorizado-apto-doble", {"pr": plan.plan[head], "head": head,
                                                                  "con_ventana": head not in plan.sin_ventana,
                                                                  "apto": apto[:500]}))
                    if head not in plan.sin_ventana:
                        eventos.append(("ventana-dada", {"pr": plan.plan[head], "head": head, "inicio": inicio,
                                                         "fin": fin, "main": plan.main,
                                                         "apto_doble": apto is not None}))
            return hechos
        escrito, hechos = con_candado(candado_config, escribir, reloj, dormir, limite)
        if not escrito:
            # La config no se escribió ni se registraron eventos ni se guardó el estado. Los avisos
            # sí pudieron publicarse antes del candado: la próxima pasada los reintenta y el marcador
            # del comentario evita duplicarlos.
            return 75, {**resultado, "candado": "ocupado", "errores": errores}
        resultado["hechos"] = hechos
    elif eventos:
        registrar(repo, eventos, ahora)
    vivos = {head for _, head, _ in plan.negadas}
    for llave in ("avisos", "negadas"):
        estado[llave] = {k: v for k, v in estado[llave].items() if k.split(":", 1)[0] in vivos}
    guardar_estado(ruta_estado, estado)
    if errores:
        resultado["errores"] = errores
        codigo = 2
    return codigo, resultado


def repos_a_recorrer(args, ruta_config):
    contenido = json.loads(Path(ruta_config).read_text())["repos"]
    if args.repo:
        return list(dict.fromkeys(args.repo))
    return [r for r, c in contenido.items() if "ventanas" in c and activacion(r) == "activo"]


def ejecutar(args, ahora=None, escritor=None, etiquetas=None):
    """`pao-tren ventanas`: una pasada por repo. Código 2 si alguno falla, 75 si el candado siguió ocupado."""
    if not (directorio_estado() / "ledger.sqlite3").exists():
        return 2, {"error": "ledger no disponible"}
    ruta_config = args.config or directorio_estado() / "config.json"
    reloj = (lambda: ahora) if ahora is not None else time.time
    resultados, codigo = [], 0
    for repo in repos_a_recorrer(args, ruta_config):
        try:
            if not args.seco and activacion(repo) != "activo":
                resultados.append({"repo": repo, "error": "inscripcion-no-activa"})
                codigo = 2
                continue
            salida, resultado = pasada(repo, ruta_config, seco=args.seco, reloj=reloj,
                                       escritor=escritor, etiquetas=etiquetas)
        except Exception as error:
            # Un repo que falla no corta a los demás. Sólo la clase: el error de un subproceso trae argv y salida.
            resultados.append({"repo": repo, "error": "ventanas-fallidas", "clase": type(error).__name__})
            codigo = 2
            continue
        resultados.append(resultado)
        codigo = 2 if 2 in (codigo, salida) else max(codigo, salida)
    return codigo, {"repos": resultados}
