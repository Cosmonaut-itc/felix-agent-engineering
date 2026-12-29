"""Entrega evidencia fuera de uso y recupera espacio de checkouts regenerables."""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import time

from compresion import comprimir_entregados
from disco import directorio, existe
from dominio import RESULTADOS_CUSTODIA, clave
from git_ops import FalloGit, GitTren, sha
from instalar import atomico
from ledger import (CandadoOcupado, EventosHistoria, candado_programa, candado_repo,
                    directorio_estado, lectura_medicion)
from operador import lanzamiento_activo
from poda import Apartado, ERRORES
from revision import Conservar, registro_de, revisar


ENTREGA = "archivables"
HORA = 3600
EDAD_MINIMA = 24 * HORA
UMBRAL_LOG = 64 * 1024 * 1024
PLAZO_CANDADO = .2
SELLO = r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z(?:-[0-9]+)?"
ROTADO = re.compile(r"(stdout|stderr)-(" + SELLO + r")\.log")
APARTADOS = ".podando"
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


def con_sufijo(ruta, ahora, *, extension=""):
    sello = datetime.fromtimestamp(ahora, timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    destino = ruta.with_name(ruta.name + "-" + sello + extension)
    indice = 0
    while os.path.lexists(destino):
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


def conservar(raiz, conteo, saltadas, motivo, ruta, seco):
    """Por edad, uso o referencia sólo se cuenta, salvo lo que sigue apartado."""
    relativa = ruta.relative_to(raiz)
    if APARTADOS in relativa.parts or motivo not in ("menos-de-24h", "referencia-viva", "ocupado"):
        saltadas.append({"motivo": motivo, "ruta": str(relativa)})
    conteo[motivo]["cantidad"] += 1
    if seco:
        try:
            conteo[motivo]["bytes"] += bytes_logicos(ruta)
        except (OSError, RecursionError):
            pass


def con_enlaces(ruta):
    with os.scandir(ruta) as entradas:
        return any(e.is_symlink() or e.is_dir(follow_symlinks=False) and con_enlaces(e.path)
                   for e in entradas)


def podar(raiz, git, referencias, shas, ahora, seco, conteo, inspeccionar, saltadas, mirados):
    worktrees = raiz / "worktrees"
    pendientes = worktrees / APARTADOS
    almacen = clave(str(git.ruta.resolve()))
    copias, apartados = worktrees / almacen, pendientes / almacen
    if any(p.is_symlink() for p in (worktrees, pendientes, copias, apartados)):
        raise ValueError("worktrees enlazado")
    # Sólo validar la copia existente, incluso para recuperar una poda.
    git.comprobar_ruta()
    if git.procedencia:
        if not (git.ruta / "pao-tren").is_file():
            raise FalloGit("almacen-sin-marca")
        git.validar_almacen()
    else:
        git.validar_config()
    # Igual que con alternates, un objeto prestado puede faltar mañana.
    if con_enlaces(git.ruta / "objects"):
        raise FalloGit("objetos-enlazados")

    def intentar(ruta, pendiente):
        origen, carpeta = copias / ruta.name, apartados / ruta.name
        apartado = Apartado(git, carpeta, origen)

        def retener():
            return origen.name in shas or referenciada(origen, referencias)

        try:
            if not sha(ruta.name):
                raise Conservar("dueno-desconocido")
            if git.procedencia:
                git.comprobar_copia()
            if pendiente:
                peso = bytes_logicos(ruta, worktrees.stat().st_dev)
            else:
                metadatos = ruta.lstat()
                if existe(carpeta) or not stat.S_ISDIR(metadatos.st_mode):
                    raise Conservar("no-verificable")
                if retener():
                    raise Conservar("referencia-viva")
                if ahora - getattr(metadatos, "st_birthtime", metadatos.st_ctime) < EDAD_MINIMA:
                    raise Conservar("menos-de-24h")
                registro = registro_de(git, ruta / ".git", ruta.name)
                if inspeccionar(ruta) or inspeccionar(registro):
                    raise Conservar("ocupado")
                revisar(git, ruta, registro, ruta.name, ruta / ".git")
                peso = bytes_logicos(ruta, worktrees.stat().st_dev)
                if not seco:
                    apartado.apartar(registro, metadatos)
                    pendiente = True
            if (seco and not pendiente) or apartado.terminar(retener, inspeccionar, seco):
                conteo["borrar"]["cantidad"] += 1
                conteo["borrar"]["bytes"] += peso
            return
        except Conservar as error:
            motivo = str(error)
        except ERRORES:
            motivo = "no-verificable"
        if pendiente or not existe(origen):
            ruta = carpeta if existe(carpeta) else origen
        conservar(raiz, conteo, saltadas, motivo, ruta, seco)

    for raiz_copias, pendiente in ((apartados, True), (copias, False)):
        if existe(raiz_copias):
            with directorio(raiz_copias) as fd:
                nombres = sorted(os.listdir(fd))
            for nombre in nombres:
                intentar(raiz_copias / nombre, pendiente)
                mirados.add(raiz_copias / nombre)
        # Aunque no existiera: los apartados que cree esta pasada ya salen por su cuenta.
        mirados.add(raiz_copias)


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
    mirados = set()
    informe = {"seco": seco, "estado": estado, "checkouts": checkouts,
               "logs": logs, "repos_omitidos": omitidos,
               "checkouts_saltados": saltadas, "apartados_retenidos": []}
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
                                   saltadas, mirados)
                except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
                    informe["estado_omitido"] = "inventario-no-verificable"
                for ruta in apartados_sin_mirar(raiz / "worktrees" / APARTADOS, mirados):
                    conservar(raiz, checkouts, saltadas, "no-verificable", ruta, seco)
                informe["apartados_retenidos"] = [
                    s["ruta"] for s in saltadas if APARTADOS in Path(s["ruta"]).parts
                    and s["motivo"] not in ("ocupado", "referencia-viva")]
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


def apartados_sin_mirar(raiz, mirados):
    """Restos de otra versión y apartados de un almacén que esta pasada no pudo abrir.

    No depende del inventario. Una carpeta que no se deja leer cuenta como un apartado.
    """
    try:
        almacenes = directorios(raiz)
    except (OSError, ValueError):
        return [raiz]
    rutas = []
    for almacen in almacenes:
        if almacen not in mirados:
            try:
                contenido = sorted(set(almacen.iterdir()) - mirados)
                propias = any(sha(p.name) for p in directorios(almacen))
            except (OSError, ValueError):
                contenido, propias = [almacen], False
            # Una poda completa deja vacío su almacén, que se llama como una clave.
            podado = not contenido and re.fullmatch(r"[0-9a-f]{64}", almacen.name)
            rutas.extend(contenido if propias or podado else [almacen])
    return rutas


def archivar_repos(raiz, ahora, seco, inspeccionar, estado, checkouts, omitidos, saltadas, mirados):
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
    nombres = {repo: clave(str(git.ruta.resolve())) for repo, git in almacenes.items()}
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
                              saltadas, mirados)
            except CandadoOcupado:
                omitidos[repo] = "candado-ocupado"
                if repo in nombres:
                    mirados.add(raiz / "worktrees" / APARTADOS / nombres[repo])
            except (OSError, sqlite3.Error, FalloGit, ValueError, IndexError, KeyError, TypeError):
                omitidos[repo] = "estado-o-git-no-verificable"
    if not omitidos:
        for resto in carpetas - conocidos:
            informar(estado, "dueno-desconocido", resto, medir=seco)
    for almacen in directorios(raiz / "worktrees"):
        if almacen.name != APARTADOS and almacen.name not in nombres.values():
            for ruta in directorios(almacen):
                conservar(raiz, checkouts, saltadas, "dueno-desconocido", ruta, seco)
