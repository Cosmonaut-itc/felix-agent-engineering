"""Entrega evidencia fuera de uso y recupera espacio de checkouts regenerables."""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import time

from compresion import comprimir_entregados
from dominio import RESULTADOS_CUSTODIA, clave
from git_ops import FalloGit, GitTren, sha
from instalar import atomico
from ledger import (CandadoOcupado, EventosHistoria, candado_programa, candado_repo,
                    directorio_estado, lectura_medicion)
from operador import lanzamiento_activo


ENTREGA = "archivables"
HORA = 3600
EDAD_MINIMA = 24 * HORA
UMBRAL_LOG = 64 * 1024 * 1024
PLAZO_CANDADO = .2
SELLO = r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z(?:-[0-9]+)?"
ROTADO = re.compile(r"(stdout|stderr)-(" + SELLO + r")\.log")
EN_PODA = re.compile(r"([0-9a-f]{40})-" + SELLO)
CANDADO_PODA = "pao-tren archivables\n"
ADAPTADORES_WORKTREE = ("hasito", "caja", "mitote")


def directorios(raiz):
    if raiz.is_symlink():
        raise ValueError("directorio enlazado")
    try:
        return [p for p in raiz.iterdir() if stat.S_ISDIR(p.lstat().st_mode)]
    except FileNotFoundError:
        if raiz.exists():
            raise
        return []


def con_sufijo(ruta, ahora, *, extension="", reservado=""):
    sello = datetime.fromtimestamp(ahora, timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    destino = ruta.with_name(ruta.name + "-" + sello + extension)
    indice = 0
    while os.path.lexists(destino) or (reservado and
                                      os.path.lexists(destino.with_name(destino.name + reservado))):
        indice += 1
        destino = ruta.with_name(ruta.name + "-" + sello + f"-{indice}" + extension)
    return destino


def bytes_logicos(ruta, dispositivo=None):
    metadatos = ruta.lstat()
    if dispositivo is not None and metadatos.st_dev != dispositivo:
        raise ValueError("checkout cruza sistemas de archivos")
    if not stat.S_ISDIR(metadatos.st_mode):
        return metadatos.st_size
    with os.scandir(ruta) as entradas:
        return sum(bytes_logicos(Path(entrada.path), dispositivo) for entrada in entradas)


def informar(datos, clave, ruta, medir=True):
    datos[clave]["cantidad"] += 1
    if medir:
        datos[clave]["bytes"] += bytes_logicos(ruta)


def clase(acciones=()):
    motivos = ("tren-vivo", "referencia-viva", "dueno-desconocido",
               "menos-de-24h", "cache", "ocupado", "error", "jale-excluido")
    return {clave: {"cantidad": 0, "bytes": 0} for clave in (*acciones, *motivos)}


def valores(objeto):
    if isinstance(objeto, dict):
        for valor in objeto.values():
            yield from valores(valor)
    elif isinstance(objeto, list):
        for valor in objeto:
            yield from valores(valor)
    elif isinstance(objeto, str):
        yield objeto


def carpeta_adelantos(raiz, repo, tren):
    return raiz / "adelantos" / clave("repo", repo) / clave("suite", tren)


def dueños(raiz, db, repo):
    trenes = {fila["id"]: json.loads(fila["payload"])["fase"] for fila in db.execute(
        "SELECT id, payload FROM trains WHERE repo=?", (repo,))}
    carpetas = {ruta: tren for tren in trenes for ruta in (
        raiz / clave("suite", tren), carpeta_adelantos(raiz, repo, tren))}
    efectos = [json.loads(fila[0]) for fila in db.execute(
        "SELECT payload FROM effects WHERE repo=?", (repo,))]
    for efecto in efectos:
        if efecto["tipo"] == "repetir":
            tren, solicitud = efecto["datos"][:2]
            if tren in trenes:
                carpetas[raiz / clave("repetir", tren, solicitud)] = tren
    return trenes, carpetas, efectos


def cierres(eventos, pendientes):
    # La proyección trains no lleva fecha de cierre. El primer snapshot terminal
    # fija el instante, aun si ticks posteriores vuelven a guardar el mismo tren.
    fechas = {}
    anterior = None
    for fila in eventos:
        bruto = fila["payload"]
        if bruto == anterior:
            continue
        anterior = bruto
        for tren in json.loads(bruto).get("estado", {}).get("trenes", ()):
            ident = tren["id"]
            if ident in pendientes and tren["fase"]["_tipo"] == "Terminal":
                fechas[ident] = fila["instante"]
                pendientes.remove(ident)
        if not pendientes:
            break
    return fechas


def referencias_vivas(raiz, db, trenes, carpetas, efectos, repo):
    """Rutas originales y SHAs que todavía puede abrir el tren."""
    vivos = {tren for tren, fase in trenes.items() if fase["_tipo"] != "Terminal"
             or fase.get("resultado") in RESULTADOS_CUSTODIA}
    rutas = {ruta for ruta, tren in carpetas.items() if tren in vivos}
    shas = set()
    datos = [trenes[tren] for tren in vivos]
    datos.extend(e["datos"] for e in efectos if e["datos"] and e["datos"][0] in vivos)
    for valor in valores(datos):
        if sha(valor):
            shas.add(valor)
        elif valor.startswith("/"):
            rutas.add(Path(valor))
    for ruta, checkout, recibo in db.execute(
            "SELECT s.ruta, s.checkout, l.recibo FROM snapshots_operador s "
            "LEFT JOIN snapshots_lanzamientos l ON l.ruta=s.ruta"):
        rutas.update(Path(p) for p in (ruta, checkout, recibo) if p)

    # Jale usa otro árbol y su argv no acepta --worktree. Al conservar todo
    # el árbol se conservan sus cancelaciones, bases y destinos de punteros.
    rutas.add(raiz / "jale")
    for adaptador in ADAPTADORES_WORKTREE:
        adelantos = raiz / adaptador / "adelantos" / clave("repo", repo)
        for lote in directorios(adelantos):
            for registro in directorios(lote):
                pendiente = ((registro / "cancelar.json").exists()
                             and not (registro / "cancelacion.json").exists())
                ejecutando = any(lanzamiento_activo(registro / candado)
                                  for candado in ("prelanzando", "cancelando", "candado"))
                if not (pendiente or ejecutando or lote in rutas):
                    continue
                solicitud = registro / "solicitud.json"
                if not solicitud.exists() and not (pendiente or ejecutando):
                    continue
                argv = json.loads(solicitud.read_text(encoding="utf-8"))["argv"]
                rutas.add(registro)
                for opcion in ("--evidencia", "--worktree"):
                    ruta = Path(argv[argv.index(opcion) + 1])
                    if not ruta.is_absolute():
                        raise ValueError("ruta de cancelación no absoluta")
                    rutas.add(ruta)
                shas.update(valor for valor in argv if sha(valor))
    # Un recibo puede llegar por un enlace. Tanto la ruta escrita como su
    # destino necesitan seguir abriendo después de la pasada.
    return rutas | {ruta.resolve() for ruta in rutas}, shas


def referenciada(ruta, referencias):
    return any(ref == candidata or candidata in ref.parents or ref in candidata.parents
               for candidata in {ruta, ruta.resolve()} for ref in referencias)


def destino_seguro(raiz, destino):
    # Un enlace en la bandeja de entrega no puede redirigir un rename.
    if any(p.is_symlink() for p in (destino, *destino.parents) if p != raiz and raiz in p.parents):
        raise ValueError("destino enlazado")
    destino.parent.mkdir(parents=True, exist_ok=True)


def grupo_entrega(repo):
    # El archivador externo toma cada archivables/<grupo>/<carpeta>; owner/nombre
    # como dos niveles le daría el repo entero como una sola carpeta.
    return repo.replace("/", "__")


def archivar_estado(raiz, repo, ruta, tren, ahora):
    destino = raiz / ENTREGA / grupo_entrega(repo) / ruta.name
    # Un adelanto puede compartir basename con su suite.
    if os.path.lexists(destino):
        destino = con_sufijo(destino, ahora)
    destino_seguro(raiz, destino)
    origen = {"ruta_original": str(ruta), "repo": repo, "tren": tren,
              "motivo": "tren-terminal-sin-referencias", "instante": ahora}
    atomico(ruta / ".pao-tren-origen.json", json.dumps(origen).encode("utf-8"))
    os.rename(ruta, destino)


def ocupado(ruta):
    """Un fallo de inspección equivale a una ruta ocupada."""
    argumentos = ["+D", str(ruta)] if ruta.is_dir() else ["--", str(ruta)]
    try:
        salida = subprocess.run(["lsof", "-nP", *argumentos],
                                capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return True
    # lsof devuelve 1 y ninguna salida cuando la selección no tiene coincidencias.
    return salida.returncode != 1 or bool(salida.stdout or salida.stderr)


def motivo_para_conservar(git, ruta, commit, *, registro, faltantes=True):
    """None si borrar el checkout y su registro no pierde nada que el almacén no tenga."""
    if registro is None:
        return "no-verificable"
    try:
        # Un submódulo desmontado deja sus commits en el registro, no en el checkout.
        if directorios(registro / "modules"):
            return "commit-sin-copia"
        # Un commit hecho aquí y abandonado sólo consta en el reflog o en refs propias del checkout.
        pasados = (git.en_checkout(ruta, registro, "log", "-g", "--format=%H", "HEAD")
                   + git.en_checkout(ruta, registro, "for-each-ref", "--format=%(objectname)",
                                     "refs/worktree", "refs/bisect", "refs/rewritten")).split()
        # Sólo referencias: el HEAD del propio checkout desaparece con él.
        if git.texto("rev-list", "--max-count=1", commit, *pasados, "--not", "--glob=refs/"):
            return "commit-sin-copia"
        if (git.pendiente_en(ruta, commit, faltantes=faltantes)
                or git.en_checkout(ruta, registro, "diff-index", "--cached", "--name-only", commit)):
            return "con-cambios"
    except (FalloGit, OSError, ValueError):
        return "no-verificable"
    return None


def trasladar(registro, ruta, destino):
    """Mueve un checkout sin que un `worktree prune` pueda llevarse su índice y su reflog."""
    atomico(registro / "locked", CANDADO_PODA.encode())
    os.rename(ruta, destino)
    atomico(registro / "gitdir", os.fsencode(destino / ".git") + b"\n")


def soltar(registro):
    candado = registro / "locked"
    if candado.is_file() and candado.read_text(encoding="utf-8") == CANDADO_PODA:
        candado.unlink()


def podar(raiz, git, referencias, shas, ahora, seco, conteo, inspeccionar, saltadas):
    worktrees = raiz / "worktrees"
    pendientes = worktrees / ".podando"
    if worktrees.is_symlink() or pendientes.is_symlink():
        raise ValueError("worktrees enlazado")
    almacen = clave(str(git.ruta.resolve()))
    # Sólo validar la copia existente, incluso para recuperar una poda.
    if git.procedencia:
        git.validar_almacen()

    def conservar(motivo, ruta):
        if motivo in ("con-cambios", "commit-sin-copia", "no-verificable"):
            saltadas.append({"motivo": motivo, "ruta": str(ruta.relative_to(raiz))})
        informar(conteo, motivo, ruta, medir=seco)

    def en_cuarentena():
        for marca in sorted(pendientes.glob("*.json")):
            destino = marca.with_suffix("")
            if not EN_PODA.fullmatch(destino.name):
                continue
            datos = json.loads(marca.read_text(encoding="utf-8"))
            if isinstance(datos, str):
                # Marca de una versión anterior, que no anotaba el registro ni la fase.
                datos = {"almacen": datos, "registro": None, "revisada": False}
            if datos["almacen"] == almacen:
                registro = Path(datos["registro"]) if datos["registro"] else git.registro_de(destino)
                yield (marca, destino, worktrees / almacen / destino.name.partition("-")[0],
                       registro if registro and registro.is_dir() else None, datos["revisada"])

    def marcar(marca, registro, revisada):
        atomico(marca, json.dumps({"almacen": almacen, "registro": str(registro),
                                   "revisada": revisada}).encode("utf-8"))

    def devolver(marca, destino, origen, registro):
        trasladar(registro, destino, origen)
        soltar(registro)
        marca.unlink()

    def borrar(marca, destino, registro, peso):
        # Desde aquí lo que falta es que ya se borró. El registro cae el último.
        marcar(marca, registro, True)
        shutil.rmtree(destino)
        soltar(registro)
        git.texto("worktree", "prune", "--expire=now")
        marca.unlink()
        conteo["borrar"]["cantidad"] += 1
        conteo["borrar"]["bytes"] += peso

    if not seco:
        for marca, destino, origen, registro, revisada in en_cuarentena():
            if not os.path.lexists(destino):
                # Cortada antes de mover la copia, al devolverla o después de borrarla.
                if registro:
                    if git.registro_de(origen) == registro:
                        atomico(registro / "gitdir", os.fsencode(origen / ".git") + b"\n")
                    soltar(registro)
                marca.unlink()
            elif registro and not revisada and not os.path.lexists(origen):
                devolver(marca, destino, origen, registro)

    for ruta in directorios(worktrees / almacen):
        metadatos = ruta.stat()
        if not sha(ruta.name) or not git.checkout_registrado(ruta, para_poda=True):
            motivo = "dueno-desconocido"
        elif ruta.name in shas or referenciada(ruta, referencias):
            motivo = "referencia-viva"
        elif ahora - getattr(metadatos, "st_birthtime", metadatos.st_ctime) < EDAD_MINIMA:
            motivo = "menos-de-24h"
        elif inspeccionar(ruta):
            motivo = "ocupado"
        else:
            registro = git.registro_de(ruta)
            motivo = motivo_para_conservar(git, ruta, ruta.name, registro=registro)
        if motivo:
            conservar(motivo, ruta)
            continue
        peso = bytes_logicos(ruta, worktrees.stat().st_dev)
        if seco:
            conteo["borrar"]["cantidad"] += 1
            conteo["borrar"]["bytes"] += peso
            continue
        destino = con_sufijo(pendientes / ruta.name, ahora, reservado=".json")
        marca = pendientes / (destino.name + ".json")
        if git.procedencia:
            git.comprobar_copia()
        destino_seguro(raiz, destino)
        marcar(marca, registro, False)
        trasladar(registro, ruta, destino)
        # Ya nadie la encuentra por su ruta: lo que cambió hasta aquí todavía cuenta.
        motivo = ("ocupado" if inspeccionar(destino) else
                  motivo_para_conservar(git, destino, ruta.name, registro=registro))
        if motivo:
            devolver(marca, destino, ruta, registro)
            conservar(motivo, ruta)
        else:
            borrar(marca, destino, registro, peso)

    for marca, destino, origen, registro, revisada in en_cuarentena():
        if not os.path.lexists(destino):
            continue
        if referenciada(destino, referencias) or inspeccionar(destino):
            motivo = "ocupado"
        else:
            motivo = motivo_para_conservar(git, destino, origen.name, registro=registro,
                                           faltantes=not revisada)
        if motivo:
            conservar(motivo, destino)
            continue
        peso = bytes_logicos(destino, pendientes.stat().st_dev)
        if seco:
            conteo["borrar"]["cantidad"] += 1
            conteo["borrar"]["bytes"] += peso
        else:
            borrar(marca, destino, registro, peso)


def rotar_logs(raiz, ahora, seco, conteo, umbral, inspeccionar):
    for etiqueta in directorios(raiz / "launchd"):
        if not etiqueta.name.startswith("local.pao.tren."):
            continue
        for ruta in list(etiqueta.iterdir()):
            info = ruta.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            rotado = ROTADO.fullmatch(ruta.name)
            if rotado:
                if ahora - info.st_mtime <= HORA:
                    motivo = "menos-de-1h"
                elif inspeccionar(ruta):
                    motivo = "ocupado"
                else:
                    motivo = "mover"
                informar(conteo, motivo, ruta)
                if motivo == "mover" and not seco:
                    destino = (raiz / ENTREGA / "launchd" / (etiqueta.name + "-" + rotado[2])
                               / ruta.name)
                    if os.path.lexists(destino):
                        destino = con_sufijo(destino.parent, ahora) / ruta.name
                    destino_seguro(raiz, destino)
                    os.rename(ruta, destino)
            elif ruta.name in ("stdout.log", "stderr.log") and info.st_size > umbral:
                informar(conteo, "rotar", ruta)
                if not seco:
                    os.rename(ruta, con_sufijo(ruta.with_suffix(""), ahora, extension=".log"))


def pasada(*, seco=False, ahora=None, umbral=UMBRAL_LOG, inspeccionar=ocupado):
    raiz = directorio_estado().resolve()
    ahora = time.time() if ahora is None else ahora
    estado = clase(("mover",))
    checkouts = clase(("borrar", "con-cambios", "commit-sin-copia", "no-verificable"))
    logs = clase(("rotar", "mover", "menos-de-1h"))
    omitidos = {}
    saltadas = []
    informe = {"seco": seco, "estado": estado, "checkouts": checkouts,
               "logs": logs, "repos_omitidos": omitidos,
               "checkouts_saltados": saltadas}
    if not raiz.is_dir():
        return informe
    with candado_programa(exclusivo=False, solo_lectura=seco) as libre:
        if not libre:
            return {**informe, "omitido": "instalacion-en-curso"}
        try:
            # Serializa también las pasadas manuales con el LaunchAgent.
            with candado_repo(raiz, "archivables", PLAZO_CANDADO, solo_lectura=seco):
                try:
                    archivar_repos(raiz, ahora, seco, inspeccionar, estado, checkouts, omitidos,
                                   saltadas)
                except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
                    informe["estado_omitido"] = "inventario-no-verificable"
                rotar_logs(raiz, ahora, seco, logs, umbral, inspeccionar)
                # Los candados de los repos ya están libres: los ticks no esperan a zstd.
                informe["compresion"] = comprimir_entregados(
                    raiz / ENTREGA, raiz / "comprimiendo", seco=seco, inspeccionar=inspeccionar,
                    tren_en_marcha=lambda: tren_en_marcha(raiz))
        except CandadoOcupado:
            return {**informe, "omitido": "pasada-en-curso"}
    return informe


def tren_en_marcha(raiz):
    """Un ledger que no se puede leer cuenta como tren en marcha."""
    if not (raiz / "ledger.sqlite3").is_file():
        return False
    try:
        with lectura_medicion(raiz) as db:
            return any(json.loads(fila["payload"])["fase"]["_tipo"] != "Terminal"
                       for fila in db.execute("SELECT payload FROM trains"))
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        return True


def archivar_repos(raiz, ahora, seco, inspeccionar, estado, checkouts, omitidos, saltadas):
    hasito = raiz / "hasito"
    carpetas = set(directorios(hasito)) - {hasito / "adelantos"}
    for repo in directorios(hasito / "adelantos"):
        carpetas.update(directorios(repo))
    for carpeta in directorios(raiz / "jale"):
        informar(estado, "jale-excluido", carpeta, medir=seco)
    config = raiz / "config.json"
    repos = json.loads(config.read_text(encoding="utf-8"))["repos"] if config.exists() else {}
    remotos = Counter(c.get("remoto") for c in repos.values())
    almacenes = {r: GitTren(c["remoto"], config=c)
                 for r, c in repos.items() if c.get("remoto") and remotos[c["remoto"]] == 1}
    conocidos = set()
    if (raiz / "ledger.sqlite3").is_file():
        with lectura_medicion(raiz) as db:
            repos = {**dict.fromkeys(fila[0] for fila in db.execute("SELECT DISTINCT repo FROM trains")),
                     **repos}
        for repo in repos:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or (
                    {".", ".."} & set(repo.split("/"))):
                continue
            try:
                with candado_repo(raiz, repo, PLAZO_CANDADO, solo_lectura=seco):
                    with lectura_medicion(raiz) as db:
                        trenes, dueños_repo, efectos = dueños(hasito, db, repo)
                        propios = carpetas.intersection(dueños_repo)
                        conocidos.update(propios)
                        referencias, shas = referencias_vivas(
                            raiz, db, trenes, dueños_repo, efectos, repo)
                        terminales = {dueños_repo[ruta] for ruta in propios
                                      if trenes[dueños_repo[ruta]]["_tipo"] == "Terminal"}
                        eventos = (EventosHistoria(db, repo, raiz, filtro="AND tipo='operativo'")
                                   if terminales else ())
                    fechas = cierres(eventos, terminales)
                    for ruta in sorted(propios, key=lambda ruta: (len(ruta.parts), ruta)):
                        tren = dueños_repo[ruta]
                        if trenes[tren]["_tipo"] != "Terminal":
                            motivo = "tren-vivo"
                        elif referenciada(ruta, referencias):
                            motivo = "referencia-viva"
                        elif tren not in fechas:
                            motivo = "dueno-desconocido"
                        elif ahora - fechas[tren] < EDAD_MINIMA:
                            motivo = "menos-de-24h"
                        else:
                            motivo = "mover"
                        if motivo == "mover" and not seco:
                            peso = bytes_logicos(ruta)
                            archivar_estado(raiz, repo, ruta, tren, ahora)
                            estado[motivo]["cantidad"] += 1
                            estado[motivo]["bytes"] += peso
                        else:
                            informar(estado, motivo, ruta, medir=seco)
                    git = almacenes.get(repo)
                    if git is not None and not git.ruta.is_symlink() and git.ruta.is_dir():
                        podar(raiz, git, referencias, shas, ahora, seco, checkouts, inspeccionar,
                              saltadas)
            except CandadoOcupado:
                omitidos[repo] = "candado-ocupado"
            except (OSError, sqlite3.Error, FalloGit, ValueError, IndexError, KeyError, TypeError):
                omitidos[repo] = "estado-o-git-no-verificable"
    if not omitidos:
        for resto in carpetas - conocidos:
            informar(estado, "dueno-desconocido", resto, medir=seco)
    almacenes_conocidos = {clave(str(git.ruta.resolve())) for git in almacenes.values()}
    for almacen in directorios(raiz / "worktrees"):
        if almacen.name != ".podando" and almacen.name not in almacenes_conocidos:
            for ruta in directorios(almacen):
                informar(checkouts, "dueno-desconocido", ruta, medir=seco)
