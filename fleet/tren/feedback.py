"""Feedback D6: escritor separado, reconciliación del comentario antes del POST.

El flock del tick serializa los escritores del repo. La clave viaja a GitHub,
no depende del ACK local para sobrevivir a una muerte tras publicar.
"""
import hashlib
import json
import re
import shlex
import subprocess

from adaptadores.jale import HOSTS, MODOS
from dominio import LANZADOR_JALE, Rechazado, argv_repetir_publico, clave
from observador import sha


STATUS_SOLO = {"avisar-en-tren": ("pending", "En el tren; lote {}"),
               "avisar-aterrizaje": ("success", "Aterrizado; lote {}")}
AVISOS_CONFLICTO = frozenset(("avisar-conflicto-en-cadena", "avisar-conflicto-main"))
FEEDBACK = (frozenset(("devolver", "avisar-caducidad", "avisar-relegacion",
                       "avisar-head-cambiado")) |
            frozenset(STATUS_SOLO) | AVISOS_CONFLICTO)
CONTEXTO = "pao-tren/resultado"


def pr_feedback(efecto, estado):
    """Ordenar por dueño, incluso si la caducidad aún no conoce su head."""
    recibo = efecto.datos[0 if efecto.tipo in ("avisar-caducidad", "avisar-conflicto-main") else 1]
    return next(e.entrega.pr for e in estado.entradas if e.entrega.recibo == recibo)


def comando_publico(fallo):
    argv = shlex.split(fallo["comando"])
    if len(argv) < 3 or argv[0] != "bash":
        raise ValueError("Comando de reproducción desconocido")
    args = argv[2:]
    carril = args[:2] if args[:2] == ["--carril", "rapido"] else []
    posicionales = args[len(carril):]
    if posicionales[:1] and posicionales[0] in HOSTS:
        if len(posicionales) != 5:
            raise ValueError("Comando de reproducción de Jale inválido")
        host, _, modo, commit, unidad = posicionales
        if modo not in MODOS or modo != fallo["check"] or unidad != fallo["unidad"]:
            raise ValueError("Comando de reproducción de Jale inválido")
        if not sha(commit):
            raise ValueError("SHA de reproducción inválido")
        comando = shlex.join(["bash", LANZADOR_JALE, *carril, host, "<log>", modo, commit, unidad])
        # Boat sólo admite corridas con un dueño válido; el lector pone el suyo.
        return ("SEN_RUN_OWNER=" + shlex.quote("<agente>") + " " + comando
                if host == "boat" else comando)
    if args[0] == "--repetir":
        args = args[2:]
    elif args[0] != "--sha":
        raise ValueError("Comando de reproducción desconocido")
    indice = args.index("--sha") + 1
    commit = args[indice] if indice < len(args) else None
    if not sha(commit):
        raise ValueError("SHA de reproducción inválido")
    return shlex.join(argv_repetir_publico(fallo.get("parte"), fallo["check"], fallo["unidad"],
                                           commit, "<resultado.json>", "<worktree-en-" + commit + ">"))


def atasco_publico(atasco):
    return {k: atasco[k] for k in ("lote", "B", "C", "motivo", "referencia") if atasco[k]}


class EscritorGitHub:
    def __init__(self, ejecutar=None):
        self.ejecutar = ejecutar or subprocess.run

    def api(self, endpoint, payload=None, paginado=False):
        argv = ["gh", "api", "--method", "POST" if payload is not None else "GET", endpoint]
        opciones = {}
        if payload is not None:
            argv += ["--input", "-"]
            opciones["input"] = json.dumps(payload, ensure_ascii=True)
        if paginado:
            argv += ["--paginate", "--slurp"]
        return json.loads(self.ejecutar(argv, check=True, capture_output=True,
            text=True, timeout=60, **opciones).stdout)

    def comentario(self, repo, pr, clave, texto):
        marcador = "<!-- pao-tren/efecto:{} -->".format(clave)
        endpoint = "repos/{}/issues/{}/comments".format(repo, pr)
        paginas = self.api(endpoint + "?per_page=100", paginado=True)
        for pagina in paginas:
            for comentario in pagina:
                if marcador in comentario["body"]:
                    return comentario["html_url"]
        return self.api(endpoint, {"body": marcador + "\n" + texto})["html_url"]

    def ejecutar_feedback(self, efecto, estado, frontera):
        if efecto.tipo in AVISOS_CONFLICTO:
            return self.avisar_conflicto(efecto, estado, frontera)
        if efecto.tipo == "avisar-relegacion":
            _, recibo, payload = efecto.datos
            entrega = next(e.entrega for e in estado.entradas if e.entrega.recibo == recibo)
            aviso = json.loads(payload)
            detalle = json.dumps(atasco_publico(aviso), sort_keys=True, indent=2)
            mensaje = ("El tren relegó esta entrega. La infraestructura falló dos veces con este PR. Queda retenida "
                       "hasta que se emita un juicio." if aviso.get("requiere_juicio") else
                       "El tren relegó esta entrega y volverá a intentarla. No hace falta hacer nada.")
            texto = mensaje + "\n\n" + "\n".join("    " + linea for linea in detalle.splitlines())
            url = self.comentario(estado.repo, entrega.pr, efecto.clave, texto)
            frontera("comentario-publicado", efecto)
            return {"comentario_url": url, "status_sha": None}
        if efecto.tipo == "avisar-head-cambiado":
            _, recibo, payload = efecto.datos
            entrega = next(e.entrega for e in estado.entradas if e.entrega.recibo == recibo)
            aviso = json.loads(payload)
            detalle = json.dumps({k: aviso[k] for k in ("lote", "B", "C", "head") if aviso[k]},
                                 sort_keys=True, indent=2)
            texto = ("El head de esta entrega cambió mientras estaba en un lote del tren, así que "
                     "el tren la sacó del lote sin contarlo como fallo del PR. Si el lote tenía "
                     "otras entregas, siguió sin ella. Para volver a la fila hay que entregar "
                     "el head nuevo.\n\n"
                     + "\n".join("    " + linea for linea in detalle.splitlines()))
            url = self.comentario(estado.repo, entrega.pr, efecto.clave, texto)
            frontera("comentario-publicado", efecto)
            return {"comentario_url": url, "status_sha": None}

        def status(head, payload, url=None, reconciliar=False):
            if head is not None:
                publicado = False
                if reconciliar:
                    paginas = self.api("repos/{}/commits/{}/statuses?per_page=100".format(
                        estado.repo, head), paginado=True)
                    ultimo = next((s for pagina in paginas for s in pagina
                                   if s["context"] == CONTEXTO), None)
                    publicado = ultimo is not None and all(
                        ultimo.get(k) == v for k, v in payload.items())
                if not publicado:
                    self.api("repos/{}/statuses/{}".format(estado.repo, head), payload)
            return {"comentario_url": url, "status_sha": head}

        if efecto.tipo in STATUS_SOLO:
            lote, recibo = efecto.datos
            entrega = next(e.entrega for e in estado.entradas if e.entrega.recibo == recibo)
            if not sha(entrega.head) or not re.fullmatch(r"[0-9a-f]{64}", lote):
                raise ValueError("head o lote inválido")
            valor, descripcion = STATUS_SOLO[efecto.tipo]
            return status(entrega.head, {
                "state": valor, "context": CONTEXTO,
                "description": descripcion.format(lote)})
        if efecto.tipo == "devolver":
            payload = json.loads(efecto.datos[2])
            pr, head = payload["pr"], payload["head"]
            # Lista explícita: nunca serializar la configuración ni argv privado.
            publico = {k: payload[k] for k in ("lote", "B", "C", "pr", "head")}
            publico["fallos"] = [{**{k: f[k] for k in (
                "unidad", "check", "conjunto_causal")},
                "firma": "sha256:" + hashlib.sha256(f["firma"].encode("utf-8")).hexdigest()[:16],
                "comando": comando_publico(f)} for f in payload["fallos"]]
            if "juicio" in payload:
                publico["juicio"] = payload["juicio"]
            if "ci_rojos" in payload:
                nombres = payload["ci_rojos"]
                if not isinstance(nombres, list) or not nombres or not all(
                        isinstance(n, str) and n.strip() for n in nombres):
                    raise ValueError("CI rojo sin nombres de checks válidos")
                publico["ci_rojos"] = nombres
            if payload.get("motivo") == "atasco-reincidente":
                publico["motivo"] = payload["motivo"]
                publico["atascos"] = [atasco_publico(a) for a in payload["atascos"]]
            detalle = json.dumps(publico, ensure_ascii=True, sort_keys=True, indent=2)
            texto = ("Entrega devuelta por CI rojo sobre el candidato individual.\n\n"
                     if "ci_rojos" in payload else
                     "Entrega devuelta por juicio.\n\n" if "juicio" in payload else
                     "Entrega devuelta por un atasco reincidente.\n\n" if "atascos" in publico else
                     "Entrega devuelta por fallos atribuidos al PR.\n\n") + "\n".join(
                "    " + linea for linea in detalle.splitlines())
            descripcion = "Entrega devuelta; detalle y reproducción en el comentario"
            if "ci_rojos" in payload:
                descripcion = "CI rojo sobre candidato individual; checks en el comentario"
            if "atascos" in publico:
                descripcion = "Atasco reincidente; detalle en el comentario"
        elif efecto.tipo == "avisar-caducidad":
            entrada = next(e for e in estado.entradas if e.entrega.recibo == efecto.datos[0])
            if not isinstance(entrada.admision, Rechazado):
                raise ValueError("caducidad sin rechazo")
            pr, head = entrada.entrega.pr, None
            texto = ("La entrega {} sobre {} caducó: {}. "
                     "Hay que volver a entregar el head vigente con APTO y dirigida limpia."
                     ).format(entrada.entrega.recibo, entrada.entrega.head,
                              entrada.admision.motivo.value)
            descripcion = "Entrega caducada; volver a entregar. Detalle en el comentario"
        else:
            raise ValueError("feedback desconocido")
        if head is not None and not sha(head):
            raise ValueError("head inválido")
        url = self.comentario(estado.repo, pr, efecto.clave, texto)
        frontera("comentario-publicado", efecto)
        if efecto.tipo == "avisar-caducidad":
            # El observador omite rechazados y trenes terminales. Leer aquí,
            # después del comentario, incluso durante recuperación o pausa.
            actual = self.api("repos/{}/pulls/{}".format(estado.repo, pr))
            if actual["state"] == "open" and not actual["merged"]:
                head = actual["head"]["sha"]
                if not sha(head):
                    raise ValueError("head vigente inválido")
        return status(head, {"state": "failure", "context": CONTEXTO,
                             "description": descripcion, "target_url": url}, url,
                      reconciliar=efecto.tipo == "devolver" and (
                          "ci_rojos" in payload or payload.get("motivo") == "atasco-reincidente"))

    def avisar_conflicto(self, efecto, estado, frontera):
        if efecto.tipo == "avisar-conflicto-en-cadena":
            _, recibo, detalle = efecto.datos
            payload = json.loads(detalle)
            anteriores = ", ".join("#{}".format(pr) for pr in payload["anteriores"])
            contra = "los PR anteriores del lote (" + anteriores + ")" if anteriores else "`main`"
            archivos = "\n".join("    " + json.dumps(ruta, ensure_ascii=False)
                                 for ruta in payload["archivos"])
            texto = ("El tren aplazó esta entrega por un conflicto con {}. "
                     "El tren la reintentará en otro lote.\n\n"
                     "Archivos en conflicto:\n\n{}").format(contra, archivos or "Sin detalle de Git.")
        else:
            recibo, = efecto.datos
            texto = ("El tren retuvo esta entrega por un conflicto con `main`. "
                     "Haz rebase sobre `main`, resuelve los conflictos y vuelve a entregar el nuevo head.")
        entrega = next(e.entrega for e in estado.entradas if e.entrega.recibo == recibo)
        # El evento es por lote; el marcador del comentario es por entrega.
        url = self.comentario(estado.repo, entrega.pr, clave(efecto.tipo, recibo), texto)
        frontera("comentario-publicado", efecto)
        return {"comentario_url": url, "status_sha": None}
