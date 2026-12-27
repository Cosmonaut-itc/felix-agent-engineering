"""Cadena reproducible, publicación con lease y CAS; nunca usa un checkout.

Los objetos se construyen sin configuración global/sistema. El transporte
conserva esa configuración para credenciales, pero desactiva hooks y tags.
No se guardan argv ni stderr de transporte: pueden contener datos privados.
"""
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from urllib.parse import urlsplit

from dominio import (Aterrizado, Candidato, ConflictoCadena, EnBase,
                     EscritorExterno, Incierto, RamaOcupada, clave)
from ledger import directorio_estado


IDENTIDAD_TREN = ("PAO Tren", "tren@example.invalid")
CRUD_GIT = frozenset(" .,:;<>\"\\'")


def identidad_commits(config):
    """(nombre, email) de autor y committer de los merges del tren.

    Sin la clave conserva la identidad fija. Un deploy que verifica al autor
    (Vercel) bloquea una cuenta inexistente, así que el repo puede nombrar una.
    """
    if "identidad_commits" not in config:
        return IDENTIDAD_TREN
    valor = config["identidad_commits"]
    if not isinstance(valor, dict) or set(valor) != {"nombre", "email"}:
        raise ValueError("identidad_commits requiere sólo nombre y email")
    nombre, email = valor["nombre"], valor["email"]
    # git quita de los extremos lo que ident.c llama crud y no admite <, > ni
    # controles: el commit llevaría otra identidad que la configurada.
    if not all(isinstance(v, str) and v and v[0] not in CRUD_GIT and v[-1] not in CRUD_GIT
               and not re.search(r"[<>\x00-\x1f\x7f]", v) for v in (nombre, email)):
        raise ValueError("identidad_commits inválida")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", email):
        raise ValueError("identidad_commits requiere un email")
    return nombre, email


@dataclass(frozen=True)
class ErrorGit:
    codigo: str
    pr: int = 0
    base_leida: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class Publicado:
    ref: str
    C: str


def rechazo_push(resultado, C):
    """Único lector del rechazo: la fila porcelain de la actualización exacta."""
    if resultado is None or resultado.returncode == 0:
        return False
    filas = [f for f in (resultado.stdout or "").splitlines() if "\t" in f]
    return len(filas) == 1 and any(
        filas[0].startswith("!\t" + C + ":refs/heads/main\t[" + motivo + "]")
        for motivo in ("rejected", "remote rejected"))


class LecturaMain(Exception):
    """Interrumpe el tick sin convertir una lectura de main en fallo del PR."""
    def __init__(self, origen, causa, identidad="", apertura=0):
        super().__init__(causa)
        self.origen, self.identidad, self.apertura = origen, identidad, apertura


class FalloGit(Exception):
    """Sólo lleva un código público, nunca comandos o credenciales."""


def sha(valor):
    return isinstance(valor, str) and re.fullmatch(r"[0-9a-f]{40}", valor) is not None


def entorno(aislado=False):
    env = os.environ.copy()
    # Never inherit another checkout's object store, index, namespace or replace refs.
    for nombre in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                   "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                   "GIT_NAMESPACE", "GIT_SHALLOW_FILE", "GIT_REPLACE_REF_BASE",
                   "GIT_CONFIG"):
        env.pop(nombre, None)
    if aislado:
        for nombre in tuple(env):
            if nombre.startswith(("GIT_CONFIG_", "GIT_AUTHOR_", "GIT_COMMITTER_")):
                env.pop(nombre, None)
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   LC_ALL="C", TZ="UTC")
    return env


def verificar_publicado(git, B, C, arbol, heads, main, recuperacion=None):
    """Sólo reconstruye objetos del bare privado y de la publicación exacta."""
    try:
        if main is not None and git.procedencia:
            git.validar_almacen()
        git.verificar(B, C, arbol, heads)
        return
    except FalloGit:
        if (not recuperacion or
                git.ruta != directorio_estado() / "git" / (clave("git", git.remoto) + ".git")):
            raise
    if main is None:
        main = B
    rama, descargas, restante = recuperacion
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", rama)
            or not all(sha(s) for s in (B, C, main, arbol, *heads))):
        raise FalloGit("identidad-discordante")
    try:
        git.preparar()
    except OSError:
        raise FalloGit("almacen-no-disponible") from None
    if not git.git("cat-file", "-e", C + "^{commit}", aislado=True).returncode:
        raise FalloGit("certificado-no-verificable")
    limite = time.monotonic() + restante

    def plazo():
        segundos = limite - time.monotonic()
        if segundos <= 0:
            raise FalloGit("transporte-agotado")
        return segundos

    def descargar(objeto):
        if objeto not in descargas:
            descargas[objeto] = False
            descargas[objeto] = git.traer(objeto, timeout=plazo()) == objeto
        if not descargas[objeto]:
            raise FalloGit("objeto-no-coincide")

    # Si ya llegó, main también acredita la fuente, incluso cuando se ha
    # retirado la rama de CI. La ref sola nunca acredita la ascendencia.
    if main != B:
        descargar(main)
    if main == B or git.git("cat-file", "-e", C + "^{commit}", aislado=True).returncode:
        if git.leer_ref("refs/heads/tren/" + rama, timeout=plazo()) != C:
            raise FalloGit("publicacion-no-coincide")
        descargar(C)
    git.verificar(B, C, arbol, heads)


def modo_y_blob(entrada):
    """Modo e identificador que Git daría a este archivo sin convertir su contenido."""
    info = entrada.stat(follow_symlinks=False)
    suma = hashlib.sha1(b"blob %d\0" % info.st_size)
    if stat.S_ISLNK(info.st_mode):
        suma.update(os.fsencode(os.readlink(entrada.path)))
        return "120000", suma.hexdigest()
    if not stat.S_ISREG(info.st_mode):
        return None
    with open(entrada.path, "rb") as archivo:
        for bloque in iter(lambda: archivo.read(1 << 20), b""):
            suma.update(bloque)
    return "100755" if info.st_mode & stat.S_IXUSR else "100644", suma.hexdigest()


class GitTren:
    """Un almacén bare propio por remoto; serializar con el candado del carril.

    ejecutar tiene el contrato de subprocess.run y permite simular ACK perdido.
    Métodos públicos devuelven datos tipados, incluidos errores de git/versión.
    """
    def __init__(self, remoto, ruta=None, ejecutar=None, identidad=IDENTIDAD_TREN,
                 refs_origen=False, config=None):
        if not isinstance(remoto, str) or not remoto or remoto.startswith("-"):
            raise ValueError("remoto explícito inválido")
        url = urlsplit(remoto)
        if url.scheme in ("http", "https") and (url.username or url.password or url.query):
            raise ValueError("usar credenciales de git, nunca en el remoto")
        self.remoto = remoto
        self.ruta = Path(ruta) if ruta is not None else (
            directorio_estado() / "git" / (clave("git", remoto) + ".git"))
        self.ejecutar = ejecutar or subprocess.run
        self.identidad = identidad
        self.refs_origen = refs_origen
        self.config = config
        self._validado = None
        self._origen = clave("git", remoto)

    @property
    def procedencia(self):
        """Marca y procedencia del bare sólo rigen con recuperar_main; apagada, como N."""
        return self.config is not None and self.config.get("recuperar_main") is True

    def git(self, *args, aislado=False, input=None, env_extra=None, timeout=120, text=True, pass_fds=()):
        # El candado serializa el carril, pero otra copia puede aparecer
        # entre admisión, el gancho y el envío. No hereda la validación.
        if self.procedencia and args[0] in ("fetch", "push", "update-ref", "worktree", "-c"):
            self.comprobar_copia(para_fetch=args[0] == "fetch")
        env = entorno(aislado)
        env.update(env_extra or {})
        comando = ["git", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull]
        if args[0] == "ls-remote":
            comando.extend(("-C", os.path.abspath(os.sep)))
        else:
            comando.append("--git-dir=" + str(self.ruta))
        comando.extend(args)
        try:
            return self.ejecutar(comando, capture_output=True, text=text,
                                 timeout=timeout, check=False, input=input, env=env,
                                 **({"pass_fds": pass_fds} if pass_fds else {}))
        except (OSError, subprocess.SubprocessError):
            raise FalloGit("git-no-disponible") from None

    def texto(self, *args, aislado=True, **kwargs):
        resultado = self.git(*args, aislado=aislado, **kwargs)
        if resultado.returncode:
            raise FalloGit("operacion-git-fallida")
        return resultado.stdout.strip()

    def archivos_entre(self, B, C, *, solo_borrados=False):
        if not sha(B) or not sha(C):
            raise FalloGit("sha-invalido")
        filtro = ("--diff-filter=D",) if solo_borrados else ()
        resultado = self.git("diff", "--no-renames", "--no-ext-diff", "--name-only",
                             *filtro, "-z", B, C, "--", aislado=True, text=False)
        if resultado.returncode:
            raise FalloGit("operacion-git-fallida")
        return tuple(os.fsdecode(ruta) for ruta in resultado.stdout.split(b"\0")[:-1])

    def existe_archivo(self, commit, ruta):
        """Un error de git nunca se lee como ausencia: lanza FalloGit."""
        if not sha(commit) or not isinstance(ruta, str) or not ruta:
            raise FalloGit("entradas-invalidas")
        resultado = self.git("ls-tree", "-z", commit, "--", ruta, aislado=True, text=False)
        if resultado.returncode:
            raise FalloGit("operacion-git-fallida")
        entradas = (os.fsdecode(e).split("\t", 1) for e in resultado.stdout.split(b"\0")[:-1])
        return any(meta.split()[1] == "blob" and nombre == ruta for meta, nombre in entradas)

    def archivos_lote(self, candidato):
        """Diffs propios de los PR y rutas modificadas entre B y C."""
        heads = tuple(head for _, head, _ in candidato.eslabones)
        if not heads or not sha(candidato.B) or not all(map(sha, heads)):
            raise FalloGit("entradas-invalidas")
        archivos = set()
        for head in heads:
            bases = self.texto("merge-base", "--all", candidato.B, head).splitlines()
            if len(bases) != 1:
                raise FalloGit("base-de-pr-no-unica")
            base = bases[0]
            propios = set(self.archivos_entre(base, head))
            borrados = self.archivos_entre(base, candidato.B, solo_borrados=True)
            if not propios.isdisjoint(borrados):
                raise FalloGit("ruta-del-pr-borrada-en-base")
            archivos.update(propios)
        archivos.update(self.archivos_entre(candidato.B, candidato.C))
        return tuple(sorted(archivos))

    def comprobar_ruta(self):
        # La ruta por defecto está bajo el estado privado del tren. Un enlace
        # en git/ también desviaría el init de una copia que aún no existe.
        try:
            if self.ruta.parent == directorio_estado() / "git":
                for ruta in (directorio_estado(), self.ruta.parent, self.ruta):
                    if ruta.is_symlink() or (ruta.exists() and ruta.stat().st_uid != os.getuid()):
                        raise FalloGit("almacen-ocupado")
            for nombre in ("HEAD", "config", "FETCH_HEAD", "packed-refs", "pao-tren",
                           "refs/heads", "refs/tren", "refs/tren/candidatos", "refs/pao-tren",
                           "refs/pao-tren/operador", "objects", "objects/info",
                           "objects/pack", "info", "refs", "worktrees"):
                if (self.ruta / nombre).is_symlink():
                    raise FalloGit("almacen-ocupado")
            for nombre in ("objects/info/alternates", "info/grafts"):
                if os.path.lexists(self.ruta / nombre):
                    raise FalloGit("almacen-ocupado")
        except OSError:
            raise FalloGit("almacen-no-disponible") from None

    def preparar(self):
        version = self.texto("version")
        numeros = re.search(r"git version (\d+)\.(\d+)", version)
        if not numeros or tuple(map(int, numeros.groups())) < (2, 38):
            raise FalloGit("requiere-git-2.38-merge-tree-write-tree")
        if not self.procedencia:
            self.ruta.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not (self.ruta / "HEAD").exists():
                self.texto("init", "--bare", "--object-format=sha1", str(self.ruta))
            self.validar_config()
            return
        self.comprobar_ruta()
        if self.ruta.is_symlink() or (self.ruta.exists() and not self.ruta.is_dir()):
            raise FalloGit("almacen-ocupado")
        try:
            if not self.ruta.exists():
                self.ruta.mkdir(parents=True, mode=0o700)
                identidad = self.identidad_copia()
                self.texto("init", "--bare", "--object-format=sha1", str(self.ruta))
                if self.identidad_copia() != identidad:
                    raise FalloGit("almacen-ocupado")
                with (self.ruta / "pao-tren").open("x") as archivo:
                    archivo.write(identidad)
            self.validar_almacen()
        except OSError:
            raise FalloGit("almacen-no-disponible") from None

    def identidad_copia(self):
        info = self.ruta.stat()
        return clave(self._origen, str(self.ruta.absolute()), info.st_dev, info.st_ino)

    def firma_copia(self):
        # Ninguna operación del tren escribe HEAD, la marca o la configuración.
        def firma(nombre):
            ruta = self.ruta / nombre
            if not ruta.exists():
                return None
            info = ruta.stat()
            return info.st_ino, info.st_ctime_ns

        return (self.identidad_copia(), firma("config"), firma("HEAD"), firma("pao-tren"),
                firma("refs/heads"))

    def comprobar_firma(self):
        self.comprobar_ruta()
        try:
            if self._validado != self.firma_copia() or clave("git", self.remoto) != self._origen:
                raise FalloGit("almacen-ocupado")
        except OSError:
            raise FalloGit("almacen-no-disponible") from None

    def comprobar_copia(self, *, para_fetch=False):
        if self._validado is None:
            # La opción pudo encenderse tras preparar la copia como N.
            self.validar_almacen()
        self.comprobar_firma()
        identidad, _, _, marca, _ = self._validado
        if marca is not None:
            return
        # Una ref nueva puede invalidar la atribución sin cambiar el inodo.
        try:
            if not self.copia_anterior():
                raise FalloGit("almacen-ocupado")
            self.comprobar_firma()
            if para_fetch:
                # El fetch va a sustituir la prueba de procedencia. Vincular
                # sólo la copia acreditada, nunca por abrirla.
                with (self.ruta / "pao-tren").open("x") as archivo:
                    archivo.write(identidad)
                self.validar_almacen()
        except (OSError, UnicodeError):
            raise FalloGit("almacen-no-disponible") from None

    def copia_anterior(self):
        # N construía C en local y sólo traía heads de PR, bases y etiquetas.
        # Descargar C y anclarlo por su nombre no acredita la copia.
        if self.ruta != directorio_estado() / "git" / (self._origen + ".git"):
            return False
        candidatos = set()
        origen = None
        etiquetas = {}
        formato = "--format=%(objectname) %(refname)%00%(symref)"
        for fila in self.texto("for-each-ref", formato).splitlines():
            directa, _, simbolica = fila.partition("\0")
            objeto, _, ref = directa.partition(" ")
            if simbolica:
                return False
            if ref == "refs/tren/candidatos/" + objeto and sha(objeto):
                candidatos.add(objeto)
            elif ref == "refs/remotes/origin/main":
                origen = objeto
            elif ref.startswith("refs/tags/"):
                etiquetas[ref.removeprefix("refs/tags/")] = objeto
            elif ref != "refs/pao-tren/operador/" + objeto:
                return False
        fetch = self.ruta / "FETCH_HEAD"
        if not candidatos:
            # La admisión de N (lector del observador) prepara el bare y trae
            # base y heads por SHA o por su ref antes de armar: sin candidatos
            # no deja origin/main ni etiquetas, y un fetch de N o ninguno.
            if origen is not None or etiquetas:
                return False
        elif not fetch.is_file():
            return False

        # Un checkout puede haberse podado o no haberse creado. Si existe,
        # su vínculo con el bare es otra prueba que debe concordar.
        carpeta = directorio_estado() / "worktrees" / clave(str(self.ruta.resolve()))
        if carpeta.parent.is_symlink() or carpeta.is_symlink():
            return False
        try:
            existentes = list(carpeta.iterdir())
        except FileNotFoundError:
            existentes = ()
        if any(sha(ruta.name) and not self.checkout_registrado(ruta) for ruta in existentes):
            return False

        # Una sola consulta de los merges anclados, sin recorrer la historia.
        merges = self.texto("log", "--no-walk=unsorted", "--format=%H %P%n%B%x00",
                            "--stdin", input="\n".join(candidatos) + "\n") if candidatos else None
        anclados = {os.fsencode(c) for c in candidatos}
        bases = set()
        for entrada in merges.rstrip("\0").split("\0") if merges is not None else ():
            merge = re.fullmatch(r"([0-9a-f]{40}) [0-9a-f]{40} ([0-9a-f]{40})\n"
                                 r"pao-tren merge PR ([1-9]\d*)\n\nbase ([0-9a-f]{40})\n"
                                 r"head \2\neslabon [1-9]\d*", entrada.strip())
            if not merge or merge[1] not in candidatos:
                return False
            candidatos.remove(merge[1])
            bases.add(merge[4])
        if candidatos:
            return False

        remoto = self.remoto.rstrip("/").removesuffix(".git")
        lineas = fetch.read_bytes().splitlines() if os.path.lexists(fetch) else []
        # Armar, el lector del observador y el gancho de N dejan una sola línea:
        # el head de un PR por su ref o un objeto por su SHA. Un fetch fallido
        # puede dejarla vacía. Ninguno trae por SHA un C anclado.
        traido = len(lineas) == 1 and re.fullmatch(
            rb"([0-9a-f]{40})\t\t'(refs/pull/[1-9][0-9]*/head|[0-9a-f]{40})' of (.+)", lineas[0])
        fetch_de_n = not lineas or bool(
            traido and traido[3] == os.fsencode(remoto) and traido[1] not in anclados
            and (traido[2].startswith(b"refs/") or traido[2] == traido[1]))
        if origen is None:
            return not etiquetas and fetch_de_n
        # refs_origen pudo cambiar. El productor anterior fijaba B y traía
        # todas las etiquetas, incluso las que no descienden de main.
        esperadas = {os.fsencode(f"{objeto}\t\ttag '{nombre}' of {remoto}")
                     for nombre, objeto in etiquetas.items()}
        return origen in bases and (fetch_de_n or (
            len(lineas) == len(esperadas) and set(lineas) == esperadas))

    def validar_almacen(self):
        self._validado = None
        self.comprobar_ruta()
        try:
            if not self.ruta.exists():
                raise FalloGit("almacen-no-disponible")
            if self.ruta.is_symlink() or not (self.ruta / "HEAD").is_file():
                raise FalloGit("almacen-ocupado")
            firma = self.firma_copia()
            self.validar_config()
            marca = self.ruta / "pao-tren"
            if marca.exists():
                if not marca.is_file() or marca.read_bytes() != firma[0].encode():
                    raise FalloGit("almacen-ocupado")
            elif not self.copia_anterior():
                raise FalloGit("almacen-ocupado")
            # HEAD queda sin nacer. Armar y publicar nunca crean ramas locales.
            ramas = self.ruta / "refs/heads"
            if (not (self.ruta / "HEAD").read_bytes().startswith(b"ref: refs/heads/") or
                    (ramas.exists() and any(ramas.iterdir()))):
                raise FalloGit("almacen-ocupado")
            packed = self.ruta / "packed-refs"
            if packed.exists() and b" refs/heads/" in packed.read_bytes():
                raise FalloGit("almacen-ocupado")
            self._validado = firma
            self.comprobar_firma()
        except (OSError, UnicodeError):
            raise FalloGit("almacen-no-disponible") from None

    def validar_config(self):
        # Sólo configuración escrita por init, incluidos sus probes de filesystem.
        # No seguir includes: su propia clave se rechaza antes de leer su destino.
        permitidos = {"core.repositoryformatversion": {"0"},
                      "core.filemode": {"true", "false"}, "core.bare": {"true"},
                      "core.ignorecase": {"true", "false"},
                      "core.precomposeunicode": {"true", "false"}}
        config = self.texto("config", "--local", "--no-includes", "--null", "--list")
        vistos = set()
        for entrada in config.split("\0"):
            if not entrada:
                continue
            nombre, separador, valor = entrada.partition("\n")
            if (not separador or nombre in vistos or
                    valor not in permitidos.get(nombre, ())):
                raise FalloGit("config-local-no-permitida")
            vistos.add(nombre)
        atributos = self.ruta / "info" / "attributes"
        if atributos.exists() or atributos.is_symlink():
            raise FalloGit("atributos-locales-no-permitidos")
        if self.texto("rev-parse", "--is-bare-repository") != "true":
            raise FalloGit("repositorio-del-tren-debe-ser-bare")

    def traer(self, ref, timeout=120):
        self.texto("fetch", "--no-tags", "--no-recurse-submodules",
                   "--no-auto-maintenance", self.remoto, ref,
                   aislado=False, timeout=timeout)
        return self.texto("rev-parse", "--verify", "FETCH_HEAD^{commit}")

    def armar(self, B, miembros, *, lectura_main=None):
        """Fecha UTC = max(committer timestamp de B y todos los H) + índice (1..N).

        Los timestamps son parte de los objetos identificados por SHA; ningún
        reloj local, identidad/configuración del usuario o firma participa.
        """
        pr_actual = 0
        base_leida = False
        try:
            miembros = tuple(miembros)
            if (not sha(B) or not miembros or
                    any(type(pr) is not int or pr <= 0 or not sha(head)
                        for pr, head in miembros) or
                    len({pr for pr, _ in miembros}) != len(miembros)):
                return ErrorGit("entradas-invalidas")
            self.preparar()
            try:
                base = self.traer(B)
            except FalloGit as exc:
                if lectura_main:
                    raise LecturaMain("armado", str(exc), lectura_main) from None
                raise
            if base != B:
                if lectura_main:
                    raise LecturaMain("armado", "base-no-coincide", lectura_main)
                return ErrorGit("base-no-coincide")
            base_leida = True
            for pr_actual, head in miembros:
                if self.traer("refs/pull/{}/head".format(pr_actual)) != head:
                    return ErrorGit("head-no-coincide", pr_actual, base_leida)
            fecha = max(int(self.texto("show", "-s", "--format=%ct", commit))
                        for commit in (B,) + tuple(h for _, h in miembros))
            C = B
            eslabones = []
            for indice, (pr_actual, head) in enumerate(miembros, 1):
                fusion = self.git("-c", "core.attributesFile=" + os.devnull,
                    "-c", "merge.renormalize=false", "-c", "merge.renames=true",
                    "merge-tree", "--write-tree", "--name-only", "-z", C, head,
                    aislado=True)
                campos = fusion.stdout.split("\0")
                if fusion.returncode == 1:
                    # -z emits tree NUL paths NUL NUL structured conflict messages.
                    archivos = []
                    for archivo in campos[1:]:
                        if not archivo:
                            break
                        archivos.append(archivo)
                    return ConflictoCadena(pr_actual, tuple(archivos))
                if fusion.returncode or not sha(campos[0]):
                    return ErrorGit("merge-tree-fallido", pr_actual, base_leida)
                arbol = campos[0]
                instante = "{} +0000".format(fecha + indice)
                nombre, email = self.identidad
                identidad = {"GIT_AUTHOR_NAME": nombre,
                    "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": instante,
                    "GIT_COMMITTER_NAME": nombre,
                    "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": instante}
                mensaje = "pao-tren merge PR {}\n\nbase {}\nhead {}\neslabon {}\n".format(
                    pr_actual, B, head, indice)
                C = self.texto("-c", "commit.gpgsign=false", "-c", "i18n.commitEncoding=UTF-8",
                    "commit-tree", arbol, "-p", C, "-p", head, input=mensaje, env_extra=identidad)
                if not sha(C):
                    return ErrorGit("commit-tree-fallido", pr_actual, base_leida)
                eslabones.append((pr_actual, head, C))
            if self.refs_origen:
                # Para pruebas que leen origin/main o un tag: la copia de la suite
                # ve B, no la punta de main. Ningún PR causa un fallo aquí.
                pr_actual = 0
                self.texto("fetch", "--no-recurse-submodules", "--no-auto-maintenance",
                           self.remoto, "+refs/tags/*:refs/tags/*", aislado=False)
                self.texto("update-ref", "refs/remotes/origin/main", B)
            self.texto("update-ref", "refs/tren/candidatos/" + C, C)
            return Candidato(B, tuple(eslabones), C, arbol)
        except (FalloGit, ValueError) as exc:
            return ErrorGit(str(exc) if isinstance(exc, FalloGit) else "entradas-invalidas", pr_actual, base_leida)

    def leer_ref(self, ref, *, timeout=120):
        remoto = self.remoto
        # Conservar URL, helper y sintaxis SCP. Git trata ':' tras una barra como ruta.
        if ":" not in remoto.split("/", 1)[0]:
            remoto = os.path.abspath(remoto)
        lectura = self.git("ls-remote", "--refs", remoto, ref, timeout=timeout)
        if lectura.returncode:
            raise FalloGit("lectura-remota-fallida")
        lineas = lectura.stdout.splitlines()
        if not lineas:
            return ""
        if len(lineas) != 1:
            raise FalloGit("lectura-remota-invalida")
        campos = lineas[0].split("\t")
        if len(campos) != 2 or campos[1] != ref or not sha(campos[0]):
            raise FalloGit("lectura-remota-invalida")
        return campos[0]

    def checkout_registrado(self, ruta, *, para_poda=False):
        """Comprueba ambos sentidos del vínculo sin ejecutar Git en el checkout."""
        try:
            archivo = ruta / ".git"
            if ruta.is_symlink() or archivo.is_symlink() or not archivo.is_file():
                return False
            prefijo = "gitdir: "
            gitfile = archivo.read_text(encoding="utf-8").strip()
            if not gitfile.startswith(prefijo):
                return False
            registro = Path(gitfile[len(prefijo):])
            bare = self.ruta.resolve()
            if (registro.parent != bare / "worktrees" or registro.parent.is_symlink()
                    or registro.is_symlink() or para_poda and os.path.lexists(registro / "locked")):
                return False
            for nombre in ("HEAD", "gitdir", "commondir"):
                campo = registro / nombre
                if campo.is_symlink() or not campo.is_file():
                    return False
            return ((registro / "HEAD").read_text().strip() == ruta.name
                    and Path((registro / "gitdir").read_text().strip()).resolve() == archivo.resolve()
                    and (registro / (registro / "commondir").read_text().strip()).resolve() == bare)
        except (OSError, ValueError, RuntimeError):
            return False

    def registro_de(self, ruta):
        """Carpeta del almacén que guarda el índice y el reflog del checkout, o None."""
        try:
            registro = Path((ruta / ".git").read_text(encoding="utf-8").strip().partition("gitdir: ")[2])
            propio = registro.parent == self.ruta.resolve() / "worktrees"
            return registro if propio and (registro / "gitdir").is_file() else None
        except (OSError, ValueError):
            return None

    def en_checkout(self, ruta, almacen, *args):
        # Con --git-dir explícito Git no reescribe el vínculo de un checkout en cuarentena.
        try:
            resultado = self.ejecutar(["git", "--no-replace-objects", "--no-optional-locks",
                "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false",
                "--git-dir=" + str(almacen), "--work-tree=.", *args],
                cwd=str(ruta), capture_output=True, timeout=120, check=False, env=entorno(True))
        except (OSError, subprocess.SubprocessError):
            raise FalloGit("worktree-no-disponible") from None
        if resultado.returncode:
            raise FalloGit("worktree-no-valido")
        # Sin text=True, que confunde un retorno de carro en un nombre con un salto.
        return os.fsdecode(resultado.stdout)

    def pendiente_en(self, ruta, commit, *, faltantes):
        """Archivos del checkout que no son, byte por byte, los del commit.

        No pregunta a Git qué cambió: calla lo que normaliza al comparar, lo marcado
        skip-worktree, lo que hay en un submódulo y las carpetas .git anidadas.
        """
        commiteados = {}
        for entrada in self.en_checkout(ruta, self.ruta.resolve(), "ls-tree", "-rz", commit).split("\0"):
            datos, _, nombre = entrada.partition("\t")
            if datos and not datos.startswith("160000 "):
                modo, _, blob = datos.split(" ")
                commiteados[nombre] = modo, blob
        presentes, distintos, carpetas = set(), set(), [""]
        while carpetas:
            carpeta = carpetas.pop()
            with os.scandir(os.path.join(ruta, carpeta)) as contenido:
                for entrada in contenido:
                    nombre = carpeta + entrada.name
                    if entrada.is_dir(follow_symlinks=False):
                        carpetas.append(nombre + "/")
                    elif nombre != ".git":
                        presentes.add(nombre)
                        if nombre not in commiteados or modo_y_blob(entrada) != commiteados[nombre]:
                            distintos.add(nombre)
        return sorted(distintos | (commiteados.keys() - presentes if faltantes else set()))

    def worktree(self, commit):
        """Checkout desacoplado por almacén/SHA, recreable tras la poda."""
        if not sha(commit):
            raise FalloGit("worktree-sha-invalido")
        self.preparar()
        ruta = directorio_estado() / "worktrees" / clave(str(self.ruta.resolve())) / commit
        ruta.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not ruta.exists():
            self.texto("worktree", "prune", "--expire=now")
            self.texto("worktree", "add", "--detach", str(ruta), commit)
        def leer(*args):
            resultado = self.ejecutar(["git", "--no-replace-objects", "-c",
                "core.hooksPath=" + os.devnull, "-C", str(ruta), *args],
                capture_output=True, text=True, timeout=120, check=False,
                env=entorno(True))
            if resultado.returncode:
                raise FalloGit("worktree-no-valido")
            return resultado.stdout.strip()
        try:
            if (leer("rev-parse", "HEAD") != commit or
                    Path(leer("rev-parse", "--git-common-dir")).resolve() != self.ruta.resolve() or
                    leer("status", "--porcelain", "--untracked-files=no") or
                    leer("rev-parse", "--abbrev-ref", "HEAD") != "HEAD"):
                raise FalloGit("worktree-no-valido")
        except (OSError, subprocess.SubprocessError):
            raise FalloGit("worktree-no-disponible") from None
        return ruta

    def publicar(self, tren_id, C):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", tren_id) or not sha(C):
            return ErrorGit("publicacion-invalida")
        ref = "refs/heads/tren/" + tren_id
        try:
            self.preparar()
            actual = self.leer_ref(ref)
            if not actual:
                try:
                    self.git("push", "--porcelain", "--no-verify", "--no-follow-tags",
                        "--recurse-submodules=no", "--force-with-lease=" + ref + ":",
                        self.remoto, C + ":" + ref)
                except FalloGit:
                    pass
                actual = self.leer_ref(ref)
            if actual == C:
                return Publicado(ref, C)
            if actual:
                return RamaOcupada(ref, C, actual)
            return ErrorGit("publicacion-rechazada")
        except FalloGit as exc:
            return ErrorGit(str(exc))

    def verificar(self, B, C, arbol, heads):
        if not all(sha(s) for s in (B, C, arbol, *heads)):
            raise FalloGit("postcondicion-invalida")
        if self.texto("rev-parse", "--verify", C + "^{tree}") != arbol:
            raise FalloGit("arbol-no-coincide")
        for head in (B, *heads):
            self.texto("merge-base", "--is-ancestor", head, C)

    def reconciliar(self, B, C, arbol, heads, *, recuperacion=None):
        try:
            main = self.leer_ref("refs/heads/main")
            if main == C:
                verificar_publicado(self, B, C, arbol, tuple(heads), main, recuperacion)
                if self.texto("rev-parse", "--verify", main + "^{tree}") != arbol:
                    raise FalloGit("postcondicion-arbol")
                return Aterrizado(B, C, arbol)
            if main == B:
                return EnBase(B, C)
            if main:
                return EscritorExterno(B, C, main)
            return Incierto(B, C, "main-ausente")
        except FalloGit as exc:
            return Incierto(B, C, str(exc))

    def promover(self, B, C, arbol, heads, antes_push=None, envio=None, *, recuperacion=None):
        heads = tuple(heads)
        try:
            self.preparar()
            # A lease alone would allow a non-descendant C: prove fast-forward first.
            verificar_publicado(self, B, C, arbol, heads, None, recuperacion)
        except FalloGit as exc:
            return Incierto(B, C, str(exc))
        if antes_push is not None:
            impedimento = antes_push()
            if impedimento is not None:
                return impedimento
        # La copia se comprueba antes de marcar un posible envío.
        try:
            if self.procedencia:
                self.comprobar_copia()
        except FalloGit as exc:
            return Incierto(B, C, str(exc))
        opciones = {"env_extra": {"LC_ALL": "C"}}
        if envio:
            impedimento = envio.abrir()
            if impedimento:
                return impedimento
            opciones["pass_fds"] = (envio.descriptor,)
            if envio.local:
                opciones["env_extra"]["GIT_ALLOW_PROTOCOL"] = "file"
        try:
            resultado = self.git("push", "--porcelain", "--no-verify", "--no-follow-tags",
                "--recurse-submodules=no", "--force-with-lease=refs/heads/main:" + B,
                self.remoto, C + ":refs/heads/main", **opciones)
        except FalloGit:
            resultado = None
        if envio:
            envio.retornar(resultado)
        # La salida del proceso nunca acredita la llegada.
        if recuperacion is None:
            return self.reconciliar(B, C, arbol, heads)
        return self.reconciliar(B, C, arbol, heads, recuperacion=recuperacion)
