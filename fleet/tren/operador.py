"""Worktrees del operador fijados al main que leyó el tren."""
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import time

from dominio import RESULTADOS_CUSTODIA, Terminal, clave
from git_ops import FalloGit, LecturaMain, entorno, sha


RETENCION_SIN_RECIBO_S = 24 * 60 * 60
CAUSA_CHECKOUT = "checkout-operador"
# La recreación que no se sostiene pausa: tras LIMITE_RECREACIONES en la
# ventana, la siguiente falta del checkout ya no se repara sola.
LIMITE_RECREACIONES = 3
VENTANA_RECREACIONES_S = 60 * 60


class FalloSnapshot(Exception):
    """El detalle es un código público, sin rutas ni salida de Git."""


def ruta_configurada(config, campo):
    if campo not in config:
        return None
    ruta = config[campo]
    if not isinstance(ruta, str) or "\0" in ruta or not Path(ruta).is_absolute():
        raise ValueError(campo + " debe ser ruta absoluta")
    return Path(ruta)


def checkout_configurado(config):
    checkout = ruta_configurada(config, "checkout_operador")
    if ruta_configurada(config, "repo_operador") is not None and checkout is None:
        raise ValueError("repo_operador requiere checkout_operador")
    return checkout


class Snapshots:
    def __init__(self, ledger, repo, git, config, ahora=None):
        self.ledger, self.repo, self.git, self.config = ledger, repo, git, config
        self.ahora = ahora
        self.checkout = checkout_configurado(config)
        self.repo_operador = ruta_configurada(config, "repo_operador")
        self.raiz = ledger.directorio.resolve() / "snapshots-operador" / clave("repo", repo)
        self.punta = None
        self.al_disponer_main = None
        self.lanzador_configurado = config.get("lanzador") or config.get("lanzador_hasito")
        self.snapshots_retenidos = set()

    def entorno_lanzador(self, ruta):
        # Los módulos Python importados por el lanzador viven en el worktree.
        if Path(ruta).is_relative_to(self.raiz):
            return dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        return None

    def retener_lanzador(self, ruta):
        ruta = Path(ruta)
        if ruta.is_relative_to(self.raiz):
            arbol = self.raiz.joinpath(*ruta.relative_to(self.raiz).parts[:2])
            self.snapshots_retenidos.add(str(arbol))

    def comando_git(self, ruta, *args, verificar=True):
        env = dict(entorno(True), GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
        comando = ["git", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull,
                   "-c", "core.fsmonitor=false", "-c", "core.symlinks=true", "-C", str(ruta)]
        fd = self.ledger.fd_candado
        r = subprocess.run([*comando, *args], capture_output=True, text=True,
                           timeout=120, check=False, env=env, pass_fds=() if fd is None else (fd,))
        if verificar and r.returncode:
            raise FalloSnapshot("git-del-operador")
        return r

    def main(self):
        if self.punta is None:
            try:
                self.punta = self.git.leer_ref("refs/heads/main")
            except FalloGit as exc:
                if self.config.get("recuperar_main"):
                    raise LecturaMain("operador", str(exc)) from None
                raise FalloSnapshot("main-no-disponible") from None
        if not sha(self.punta):
            if self.config.get("recuperar_main"):
                raise LecturaMain("operador", "main-ausente" if not self.punta else "main-invalido")
            raise FalloSnapshot("main-no-disponible")
        return self.punta

    def traer(self, checkout, commit):
        ref = "refs/pao-tren/operador/" + commit
        objeto = commit + "^{commit}"
        if self.comando_git(checkout, "rev-parse", "--verify", objeto, verificar=False).returncode:
            try:
                self.git.preparar()
                if self.git.git("rev-parse", "--verify", objeto, aislado=True).returncode:
                    try:
                        # Sin destino local. El bloqueo de la ref pertenece a update-ref.
                        self.git.texto("fetch", "--no-tags", "--no-recurse-submodules",
                            "--no-auto-maintenance", "--no-write-fetch-head", self.git.remoto,
                            commit + ":", aislado=False)
                    except FalloGit as exc:
                        if self.config.get("recuperar_main") and commit == self.punta:
                            raise LecturaMain("operador", str(exc), commit) from None
                        raise
                self.git.texto("update-ref", ref, commit)
                # fetch-pack habla con upload-pack por la ruta local. No consulta
                # remotos ni aplica las reglas url.*.insteadOf del operador.
                self.comando_git(checkout, "fetch-pack", "--no-progress",
                                 str(self.git.ruta.resolve()), ref)
            except (FalloGit, FalloSnapshot):
                raise FalloSnapshot("sha-no-disponible") from None
        if self.comando_git(checkout, "rev-parse", "--verify", objeto).stdout.strip() != commit:
            raise FalloSnapshot("sha-no-disponible")
        self.comando_git(checkout, "update-ref", ref, commit)
        self.confirmar_main(commit)

    def confirmar_main(self, commit):
        if self.al_disponer_main and commit == self.punta:
            self.al_disponer_main(commit, self.repo)

    def checkout_valido(self, ruta, principal):
        """El checkout es la raíz de un worktree completo del repositorio principal.

        Un `add` cortado deja el registro con `locked initializing`: no vale.
        """
        r = self.comando_git(ruta, "rev-parse", "--path-format=absolute", "--show-toplevel",
                             "--git-dir", "--git-common-dir", verificar=False)
        lineas = r.stdout.splitlines()
        if r.returncode or len(lineas) != 3 or Path(lineas[0]).resolve() != ruta:
            return False
        comun = Path(lineas[2]).resolve()
        if comun != Path(self.comando_git(principal, "rev-parse", "--path-format=absolute",
                                          "--git-common-dir").stdout.strip()).resolve():
            raise FalloSnapshot("repo-distinto")
        try:
            return (Path(lineas[1]) / "locked").read_text().strip() != "initializing"
        except FileNotFoundError:
            return True

    def asegurar_checkout(self):
        """Recrea el checkout del operador si falta o dejó de ser un worktree.

        Sin `repo_operador` no hace nada y el fallo sigue su camino de siempre.
        Nunca borra un ocupante ni corre `worktree prune`: el repositorio es
        compartido. Un registro huérfano de esta ruta lo sustituye `add --force`.
        Un `add` que murió a medias (`locked initializing`) se descarta como los
        snapshots incompletos; nada distingue el del tren de uno manual en curso.
        """
        if self.repo_operador is None:
            return
        # Un symlink es un ocupante: ni se sigue ni se sustituye.
        if self.checkout.is_symlink():
            raise FalloSnapshot("checkout-ocupado")
        ruta = self.checkout.resolve()
        principal = self.repo_operador.resolve()
        if self.checkout_valido(ruta, principal):
            return
        registro = self.registro_worktree(principal, ruta)
        incompleto = registro is not None and "locked initializing" in registro
        try:
            ruta.lstat()
        except FileNotFoundError:
            pass
        else:
            # Sólo un directorio vacío cuenta como libre; tras un `add` interrumpido, también
            # el worktree a medias que dejó, reconocible por su `.git` de archivo.
            if not ruta.is_dir() or (any(ruta.iterdir()) and not (
                    incompleto and (ruta / ".git").is_file())):
                raise FalloSnapshot("checkout-ocupado")
        if not incompleto and registro is not None and any(
                c == "locked" or c.startswith("locked ") for c in registro):
            raise FalloSnapshot("registro-bloqueado")
        ahora = time.time() if self.ahora is None else self.ahora
        if self.ledger.juicios_automaticos(
                self.repo, CAUSA_CHECKOUT, ahora - VENTANA_RECREACIONES_S) >= LIMITE_RECREACIONES:
            raise FalloSnapshot("recreacion-reincidente")
        main = self.main()
        self.traer(principal, main)
        if incompleto:
            self.comando_git(principal, "worktree", "unlock", str(ruta))
            # Sin éxito garantizado si el directorio ya no existe: el `add --force` lo cubre.
            self.comando_git(principal, "worktree", "remove", "--force", str(ruta), verificar=False)
            registro = self.registro_worktree(principal, ruta)
        self.comando_git(principal, "worktree", "add", *(("--force",) if registro else ()),
                         "--detach", str(ruta), main)
        raiz = Path(self.comando_git(ruta, "rev-parse", "--show-toplevel").stdout.strip()).resolve()
        if (raiz != ruta or self.comando_git(ruta, "rev-parse", "HEAD").stdout.strip() != main
                or not self.limpio(ruta)):
            raise FalloSnapshot("checkout-no-valido")
        self.ledger.registrar_juicio_automatico(self.repo, CAUSA_CHECKOUT, ahora, {
            "decision": "recrear", "ruta": str(ruta), "sha": main,
            "registro_huerfano": registro is not None, "incompleto": incompleto})

    def disponer(self, commit):
        """Trae un commit del clon del tren al repositorio del checkout del operador."""
        try:
            self.asegurar_checkout()
            self.traer(self.checkout.resolve(), commit)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            raise FalloSnapshot("sha-no-disponible") from None

    def relativa(self, valor, checkout):
        if not isinstance(valor, str) or not Path(valor).is_absolute():
            return None
        for raiz in (self.checkout, checkout):
            ruta = Path(valor)
            if ruta.is_relative_to(raiz):
                return ruta.relative_to(raiz)
        return None

    def mapear(self, valor, checkout, arbol):
        relativa = self.relativa(valor, checkout)
        if relativa is None:
            return valor
        ruta = arbol / relativa
        try:
            destino = ruta.resolve()
            if not destino.is_relative_to(arbol):
                raise FalloSnapshot("ruta-fuera-del-snapshot")
            if not destino.exists():
                raise FalloSnapshot("ruta-ausente-del-snapshot")
        except (OSError, RuntimeError):
            raise FalloSnapshot("ruta-no-verificable") from None
        return str(ruta)

    def limpio(self, arbol):
        return not self.comando_git(
            arbol, "status", "--porcelain", "--untracked-files=all", "--ignored").stdout

    def verificar_arbol(self, arbol, checkout, commit):
        def leer(ruta, *args):
            return self.comando_git(ruta, *args).stdout.strip()

        raiz = Path(leer(arbol, "rev-parse", "--show-toplevel")).resolve()
        if (raiz != arbol or leer(arbol, "rev-parse", "HEAD") != commit or
                leer(arbol, "rev-parse", "--abbrev-ref", "HEAD") != "HEAD" or
                leer(arbol, "rev-parse", "--path-format=absolute", "--git-common-dir") !=
                leer(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir") or
                not self.limpio(arbol)):
            raise FalloSnapshot("snapshot-no-verificable")

    def registro_worktree(self, checkout, arbol):
        registrados = self.comando_git(checkout, "worktree", "list", "--porcelain", "-z").stdout
        for ficha in registrados.split("\0\0"):
            campos = ficha.split("\0")
            if campos[0] == "worktree " + str(arbol):
                return campos
        return None

    def descartar_incompleto(self, checkout, arbol, registro):
        # La ruta está reservada por el tren. Git puede morir antes de registrar
        # el worktree, o después de registrarlo y antes de terminar el checkout.
        if registro is not None:
            if "locked initializing" in registro:
                self.comando_git(checkout, "worktree", "unlock", str(arbol))
            quitar = self.comando_git(checkout, "worktree", "remove", str(arbol), verificar=False)
            if quitar.returncode:
                self.comando_git(checkout, "worktree", "remove", "--force", str(arbol))
        elif arbol.is_dir() and not arbol.is_symlink():
            shutil.rmtree(arbol)
        else:
            arbol.unlink(missing_ok=True)

    def preparar(self, commit, lanzador=None):
        try:
            self.asegurar_checkout()
            checkout = self.checkout.resolve()
            raiz = self.comando_git(checkout, "rev-parse", "--show-toplevel").stdout.strip()
            if Path(raiz).resolve() != checkout:
                raise FalloSnapshot("checkout-no-valido")
            arbol = self.raiz / clave(str(checkout)) / commit
            completo = self.ledger.db.execute(
                "SELECT 1 FROM snapshots_operador WHERE ruta=?", (str(arbol),)).fetchone()
            if not completo:
                arbol.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                self.traer(checkout, commit)
                registro = self.registro_worktree(checkout, arbol)
                reserva = self.ledger.db.execute(
                    "SELECT 1 FROM snapshots_reservados WHERE ruta=?", (str(arbol),)).fetchone()
                if reserva:
                    self.descartar_incompleto(checkout, arbol, registro)
                elif registro is not None or ruta_ocupada(arbol):
                    raise FalloSnapshot("ruta-ocupada")
                # El INSERT en autocommit precede al primer cambio del worktree.
                if not reserva:
                    self.ledger.db.execute("INSERT INTO snapshots_reservados VALUES (?)", (str(arbol),))
                self.comando_git(checkout, "worktree", "add", "--detach", str(arbol), commit)
            self.verificar_arbol(arbol, checkout, commit)
            self.confirmar_main(commit)
            if lanzador is not None:
                self.mapear(lanzador, checkout, arbol)
            gancho = self.config.get("pre_aterrizaje")
            if isinstance(gancho, dict) and isinstance(gancho.get("comando"), list):
                for arg in gancho["comando"]:
                    self.mapear(arg, checkout, arbol)
            if not completo:
                with self.ledger.transaccion():
                    self.ledger.db.execute("INSERT INTO snapshots_operador VALUES (?, ?, ?)",
                                           (str(arbol), self.repo, str(checkout)))
                    self.ledger.db.execute("DELETE FROM snapshots_reservados WHERE ruta=?", (str(arbol),))
            return checkout, arbol
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            raise FalloSnapshot("snapshot-no-disponible") from None

    def lanzador(self, ruta, tren, recibo):
        checkout, arbol = self.preparar(self.main(), ruta)
        lanzador = self.mapear(ruta, checkout, arbol)
        if lanzador != ruta:
            # La referencia precede a escribir el argv y a toda ejecución.
            self.ledger.db.execute("INSERT OR IGNORE INTO snapshots_lanzamientos VALUES (?, ?, ?)",
                                   (str(arbol), tren, str(recibo)))
        return lanzador

    def gancho(self, config, commit):
        checkout, arbol = self.preparar(commit, self.lanzador_configurado)
        return dict(config, comando=[self.mapear(arg, checkout, arbol)
                                     for arg in config["comando"]]), str(arbol)

    def validar_guardado(self, *argv):
        """Comprueba el worktree registrado sólo si el argv requiere ejecutarlo."""
        arboles = set()
        try:
            for arg in argv:
                ruta = Path(arg)
                if not ruta.is_relative_to(self.raiz):
                    continue
                relativa = ruta.relative_to(self.raiz)
                if len(relativa.parts) < 2:
                    raise FalloSnapshot("snapshot-no-verificable")
                arbol = self.raiz.joinpath(*relativa.parts[:2])
                if arbol not in arboles:
                    fila = self.ledger.db.execute(
                        "SELECT checkout FROM snapshots_operador WHERE ruta=? AND repo=?",
                        (str(arbol), self.repo)).fetchone()
                    if fila is None:
                        raise FalloSnapshot("snapshot-no-verificable")
                    if self.repo_operador is not None and Path(fila[0]) == self.checkout.resolve():
                        self.asegurar_checkout()
                    self.verificar_arbol(arbol, Path(fila[0]), arbol.name)
                    arboles.add(arbol)
                if not ruta.resolve(strict=True).is_relative_to(arbol):
                    raise FalloSnapshot("ruta-fuera-del-snapshot")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            raise FalloSnapshot("snapshot-no-verificable") from None

    def limpiar(self, estado, diarios, ahora=None):
        filas = self.ledger.db.execute("SELECT ruta, checkout FROM snapshots_operador "
                                       "WHERE repo=? ORDER BY rowid DESC", (self.repo,)).fetchall()
        if len(filas) <= 1:
            return
        vivos = {t.id for t in estado.trenes if not isinstance(t.fase, Terminal)
                 or t.fase.resultado in RESULTADOS_CUSTODIA}
        usadas = self.snapshots_retenidos | {d.get("snapshot") for d in diarios}
        sin_recibo = []
        for ruta, tren, recibo in self.ledger.db.execute(
                "SELECT s.ruta, u.tren, u.recibo FROM snapshots_operador s JOIN ("
                "SELECT ruta, tren, NULL AS recibo FROM snapshots_usados UNION ALL "
                "SELECT ruta, tren, recibo FROM snapshots_lanzamientos) u ON u.ruta=s.ruta "
                "WHERE s.repo=? AND s.ruta<>?", (self.repo, filas[0][0])):
            if ruta in usadas:
                continue
            if tren in vivos or (recibo and lanzamiento_activo(Path(recibo).with_name("candado"))):
                usadas.add(ruta)
            elif not recibo or not recibo_terminal(Path(recibo)):
                sin_recibo.append((ruta, tren))
        if sin_recibo:
            ahora = time.time() if ahora is None else ahora
            previo = self.ledger.estado_operativo_hasta(self.repo, ahora - RETENCION_SIN_RECIBO_S)
            vencidos = {t.id for t in previo.trenes if isinstance(t.fase, Terminal)}
            usadas.update(ruta for ruta, tren in sin_recibo if tren not in vencidos)
        for ruta, checkout in filas[1:]:
            if ruta in usadas:
                continue
            arbol = Path(ruta)
            try:
                if arbol.exists():
                    if not self.limpio(arbol):
                        continue
                    self.comando_git(checkout, "worktree", "remove", ruta)
                elif self.registro_worktree(checkout, arbol) is not None:
                    # El repositorio del operador es compartido: `prune` quitaría
                    # registros ajenos. Sin directorio sólo queda el registro propio.
                    # Sin --force: si el árbol reaparece, Git vuelve a exigir que esté limpio.
                    self.comando_git(checkout, "worktree", "remove", ruta)
            except (FalloSnapshot, OSError, ValueError, subprocess.SubprocessError):
                continue
            self.ledger.db.execute("DELETE FROM snapshots_operador WHERE ruta=?", (ruta,))


def ruta_ocupada(ruta):
    try:
        ruta.lstat()
    except FileNotFoundError:
        return False
    return True


def recibo_terminal(recibo):
    try:
        return recibo.is_file()
    except OSError:
        return False


def lanzamiento_activo(candado):
    try:
        with candado.open("rb") as archivo:
            fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False
