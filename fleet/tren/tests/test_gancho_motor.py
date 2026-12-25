"""El checkout instalado sólo se actualiza con `pao-tren candado`. Git real, repositorio desechable."""
from contextlib import redirect_stderr, redirect_stdout
import fcntl
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("instalar_tren_gancho", RAIZ / "instalar.py")
instalador = importlib.util.module_from_spec(spec)
spec.loader.exec_module(instalador)
GANCHO = "fleet/tren/ganchos/reference-transaction"
GIT_VIEJO = instalador.version_git() < instalador.GIT_MINIMO


@unittest.skipIf(GIT_VIEJO, "el gancho no se instala con este Git")
class GanchoTests(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(tempfile.mkdtemp(prefix="pao-tren-gancho-")).resolve()
        self.addCleanup(shutil.rmtree, self.raiz)
        home = self.raiz / "home con espacios"
        (home / ".local/bin").mkdir(parents=True)
        self.env = patch.dict(os.environ, {
            "HOME": str(home), "XDG_STATE_HOME": str(self.raiz / "estado"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@example.com",
            "GIT_COMMITTER_NAME": "x", "GIT_COMMITTER_EMAIL": "x@example.com"})
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("GIT_REFLOG_ACTION", None)
        self.origen = self.raiz / "origen"
        self.git("init", "-q", "-b", "main", str(self.origen), en=self.raiz)
        shutil.copytree(RAIZ, self.origen / "fleet/tren",
                        ignore=shutil.ignore_patterns("__pycache__", "tests"))
        self.viejo = self.confirmar("viejo")
        # El motor instalado, con otra copia de trabajo del mismo repositorio.
        self.motor = self.raiz / "motor con espacios"
        self.git("clone", "-q", str(self.origen), str(self.motor), en=self.raiz)
        (self.motor / ".git/info/exclude").write_text("__pycache__/\n")
        self.copia = self.raiz / "copia"
        self.git("worktree", "add", "-q", "-b", "rama", str(self.copia))
        self.nuevo = self.confirmar("nuevo")
        self.git("fetch", "-q")
        self.cli = home / ".local/bin/pao-tren"
        self.cli.symlink_to(self.motor / "fleet/tren/pao-tren")
        self.estado = self.raiz / "estado/pao-tren"
        self.estado.mkdir(parents=True)
        (self.estado / "ledger.sqlite3").touch()
        self.candado = self.estado / "programa.lock"
        self.candado.touch()

    def git(self, *argv, en=None, comprobar=True):
        return subprocess.run(["git", *argv], cwd=en or self.motor, check=comprobar,
                              capture_output=True, text=True)

    def confirmar(self, version):
        for nombre in ("a-version", "z-version"):
            (self.origen / nombre).write_text(version + "\n")
        self.git("add", "-A", en=self.origen)
        self.git("commit", "-qm", version, en=self.origen)
        return self.git("rev-parse", "HEAD", en=self.origen).stdout.strip()

    def instalar(self, *opciones):
        salida, error = io.StringIO(), io.StringIO()
        codigo = 0
        with redirect_stdout(salida), redirect_stderr(error):
            try:
                instalador.main(["--gancho", *opciones])
            except SystemExit as fin:
                codigo = fin.code
        return codigo, salida.getvalue() + error.getvalue()

    def avanzar(self):
        """Lo que hace `pao-tren candado`, sin sus 5 s de gracia."""
        with self.candado.open("a") as candado:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.git("merge", "-q", "--ff-only", self.nuevo, comprobar=False)

    def versiones(self, en=None):
        en = en or self.motor
        archivos = (en / nombre for nombre in ("a-version", "z-version"))
        return (self.git("log", "-1", "--format=%s", en=en).stdout.strip(),
                *(a.read_text().strip() if a.exists() else None for a in archivos))

    def rechazado(self, resultado, *textos):
        self.assertNotEqual(resultado.returncode, 0)
        for texto in ("actualización rechazada", "pao-tren candado -- git -C '%s' merge" % self.motor, *textos):
            self.assertIn(texto, resultado.stderr)
        self.assertEqual(self.versiones(), ("viejo",) * 3)
        self.assertEqual(self.git("status", "--porcelain").stdout, "")

    def test_pull_y_merge_sin_candado_se_rechazan_sin_cambiar_nada(self):
        self.assertEqual(self.instalar()[0], 0)
        for orden in (("pull", "--ff-only"), ("pull", "-q", "--ff-only", "origin", "main"),
                      ("pull", "-q", "--rebase"), ("merge", "--ff-only", self.nuevo)):
            with self.subTest(orden=orden):
                self.rechazado(self.git(*orden, comprobar=False), "nadie tiene el candado")

    def test_con_un_tick_vivo_tambien_se_rechaza(self):
        self.instalar()
        tick = subprocess.Popen([sys.executable, "-c", "import fcntl,sys; f=open(sys.argv[1]); "
                                 "fcntl.flock(f, fcntl.LOCK_SH); print('ya', flush=True); sys.stdin.read()",
                                 str(self.candado)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(tick.communicate)
        self.assertEqual(tick.stdout.readline(), "ya\n")
        self.rechazado(self.git("merge", "--ff-only", self.nuevo, comprobar=False), "nadie tiene el candado")

    def test_con_pao_tren_candado_la_actualizacion_pasa(self):
        self.instalar()
        resultado = subprocess.run([sys.executable, str(self.cli), "candado", "--", "git", "-C", str(self.motor),
                                    "merge", "-q", "--ff-only", self.nuevo], capture_output=True, text=True)
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(self.versiones(), ("nuevo",) * 3)

    def test_fetch_y_otra_copia_de_trabajo_siguen_igual(self):
        self.instalar()
        tercero = self.confirmar("tercero")
        self.git("fetch", "-q")
        self.assertEqual(self.git("rev-parse", "origin/main").stdout.strip(), tercero)
        self.git("merge", "-q", "--ff-only", self.nuevo, en=self.copia)
        self.assertEqual(self.versiones(self.copia), ("nuevo",) * 3)
        self.git("pull", "-q", "--ff-only", "origin", "main", en=self.copia)
        self.assertEqual(self.versiones(self.copia), ("tercero",) * 3)
        self.assertEqual(self.versiones(), ("viejo",) * 3)

    def test_un_pull_con_rebase_y_divergencia_se_rechaza_antes_de_tocar_nada(self):
        self.instalar()
        local = self.motor / "local.txt"
        local.write_text("local\n")
        self.git("add", "local.txt")
        self.git("commit", "-qm", "viejo")
        for opcion, texto, estado in ((), "local\n", ""), (("--autostash",), "edición\n", " M local.txt\n"):
            with self.subTest(opcion):
                local.write_text(texto)
                resultado = self.git("pull", "--rebase", *opcion, comprobar=False)
                self.assertNotEqual(resultado.returncode, 0)
                self.assertIn("nadie tiene el candado", resultado.stderr)
                self.assertEqual(self.versiones(), ("viejo",) * 3)
                self.assertEqual(local.read_text(), texto)
                self.assertEqual(self.git("status", "--porcelain").stdout, estado)
                self.assertFalse((self.motor / ".git/rebase-merge").exists())
        resultado = self.git("merge", "--autostash", self.nuevo, comprobar=False)
        self.assertNotEqual(resultado.returncode, 0)
        self.assertEqual(self.versiones(), ("viejo",) * 3)
        self.assertEqual(local.read_text(), "edición\n")

    def test_sigue_activo_al_volver_a_una_version_sin_gancho(self):
        self.git("rm", "-q", GANCHO, en=self.origen)
        self.git("commit", "-qm", "viejo", en=self.origen)
        for nombre in ("a-version", "z-version"):
            (self.origen / nombre).write_text("viejo\n")
        self.git("commit", "-qam", "viejo", en=self.origen)
        self.instalar()
        self.git("fetch", "-q")
        self.git("reset", "-q", "--keep", "origin/main")
        self.assertFalse((self.motor / GANCHO).exists())
        self.nuevo = self.confirmar("nuevo")
        self.git("fetch", "-q")
        self.rechazado(self.git("merge", "--ff-only", self.nuevo, comprobar=False), "nadie tiene el candado")

    def test_un_clon_que_ya_no_es_el_instalado_queda_libre(self):
        for destino in (self.origen / "fleet/tren/pao-tren", None):
            with self.subTest(destino):
                self.cli.unlink()
                self.cli.symlink_to(self.motor / "fleet/tren/pao-tren")
                self.instalar()
                self.git("reset", "-q", "--hard", self.viejo)
                self.rechazado(self.git("pull", "--ff-only", comprobar=False))
                self.cli.unlink()
                if destino:
                    self.cli.symlink_to(destino)
                self.git("pull", "-q", "--ff-only")
                self.assertEqual(self.versiones(), ("nuevo",) * 3)
                self.cli.unlink(missing_ok=True)
                self.cli.symlink_to(self.motor / "fleet/tren/pao-tren")

    def test_volver_atras_con_reset_queda_exceptuado(self):
        self.instalar()
        self.assertEqual(self.avanzar().returncode, 0)
        self.git("reset", "-q", "--keep", self.viejo)
        self.assertEqual(self.versiones(), ("viejo",) * 3)
        self.assertEqual(self.git("status", "--porcelain").stdout, "")

    def test_si_no_puede_leer_el_candado_rechaza_y_dice_por_que(self):
        self.instalar()
        self.candado.rename(self.raiz / "aparte")
        self.rechazado(self.git("merge", "--ff-only", self.nuevo, comprobar=False),
                       "no se puede saber si el candado está tomado", "programa.lock")
        (self.raiz / "aparte").rename(self.candado)
        falsos = self.raiz / "falsos"
        falsos.mkdir()
        (falsos / "python3").write_text("#!/bin/sh\nexit 3\n")
        (falsos / "python3").chmod(0o755)
        with patch.dict(os.environ, PATH=str(falsos) + os.pathsep + os.environ["PATH"]):
            self.rechazado(self.git("merge", "--ff-only", self.nuevo, comprobar=False),
                           "no se puede saber si el candado está tomado", "python3 falló")

    def test_actualizacion_cortada_a_la_mitad_sigue_exigiendo_el_candado(self):
        self.instalar()
        # El filtro mata a git al escribir z-version: a-version ya es nuevo y z-version falta.
        (self.motor / ".git/info/attributes").write_text("z-version filter=corte\n")
        self.git("config", "filter.corte.smudge", "kill -9 $PPID; cat")
        self.assertNotEqual(self.avanzar().returncode, 0)
        self.assertEqual(self.versiones(), ("viejo", "nuevo", None))
        self.git("config", "--unset", "filter.corte.smudge")
        (self.motor / ".git/index.lock").unlink()
        # ORIG_HEAD ya quedó escrito por el intento cortado: la limpieza no abre la puerta.
        self.git("reset", "-q", "--hard")
        self.rechazado(self.git("merge", "--ff-only", self.nuevo, comprobar=False), "nadie tiene el candado")
        self.assertEqual(self.avanzar().returncode, 0)
        self.assertEqual(self.versiones(), ("nuevo",) * 3)

    def test_un_corte_que_deja_ausente_el_ejecutable_no_abre_la_puerta(self):
        self.instalar()
        cli = "fleet/tren/pao-tren"
        with (self.origen / cli).open("a") as archivo:
            archivo.write("\n# otra version\n")
        self.nuevo = self.confirmar("nuevo")
        self.git("fetch", "-q")
        (self.motor / ".git/info/attributes").write_text(cli + " filter=corte\n")
        self.git("config", "filter.corte.smudge", "kill -9 $PPID; cat")
        self.assertNotEqual(self.avanzar().returncode, 0)
        self.assertFalse(self.cli.exists())
        self.git("config", "--unset", "filter.corte.smudge")
        (self.motor / ".git/index.lock").unlink()
        antes = self.versiones(), self.git("status", "--porcelain").stdout
        for orden in (("pull", "--rebase", "--autostash"), ("merge", "--autostash", "--ff-only", self.nuevo)):
            with self.subTest(orden):
                resultado = self.git(*orden, comprobar=False)
                self.assertNotEqual(resultado.returncode, 0)
                self.assertIn("nadie tiene el candado", resultado.stderr)
                self.assertEqual((self.versiones(), self.git("status", "--porcelain").stdout), antes)
                self.assertFalse((self.motor / ".git/MERGE_AUTOSTASH").exists())

    def test_instalar_repite_sin_cambiar_y_retirar_quita_solo_el_propio(self):
        ruta = self.motor / ".git/hooks/reference-transaction"
        for _ in range(2):
            self.assertEqual(self.instalar()[0], 0)
            self.assertEqual(ruta.read_bytes(), (self.motor / GANCHO).read_bytes())
            self.assertTrue(os.access(ruta, os.X_OK))
            ruta.write_bytes(instalador.MARCA_GANCHO + b"\n# de otra version\n")
        self.assertEqual(self.instalar("--retirar")[0], 0)
        self.assertFalse(os.path.lexists(ruta))
        self.assertEqual(self.instalar("--retirar")[0], 0)
        self.git("merge", "-q", "--ff-only", self.nuevo)

    def test_reinstalar_no_deja_un_instante_sin_gancho(self):
        self.assertEqual(self.instalar()[0], 0)
        publicar, intentos = os.replace, []

        def y_actualizar(*rutas):
            publicar(*rutas)
            intentos.append(self.git("pull", "--ff-only", comprobar=False))

        with patch("os.replace", y_actualizar):
            self.assertEqual(self.instalar()[0], 0)
        self.assertEqual(len(intentos), 1)
        self.rechazado(intentos[0], "nadie tiene el candado")

    def test_con_un_git_viejo_no_se_instala_y_si_se_retira(self):
        ruta = self.motor / ".git/hooks/reference-transaction"
        falsos = self.raiz / "falsos"
        falsos.mkdir()
        (falsos / "git").write_text('#!/bin/sh\n[ "$1" = version ] && { echo git version 2.43.0; exit; }\n'
                                    'exec "%s" "$@"\n' % shutil.which("git"))
        (falsos / "git").chmod(0o755)
        with patch.dict(os.environ, PATH=str(falsos) + os.pathsep + os.environ["PATH"]):
            codigo, texto = self.instalar()
            self.assertEqual(codigo, 2)
            self.assertIn("necesita Git 2.51 o posterior", texto)
            self.assertFalse(os.path.lexists(ruta))
        self.assertEqual(self.instalar()[0], 0)
        with patch.dict(os.environ, PATH=str(falsos) + os.pathsep + os.environ["PATH"]):
            self.assertEqual(self.instalar("--retirar")[0], 0)
        self.assertFalse(os.path.lexists(ruta))

    def test_un_gancho_ajeno_no_se_toca(self):
        ruta = self.motor / ".git/hooks/reference-transaction"

        def huella():
            # Sin la hora de lectura: el instalador lee el gancho para reconocerlo.
            s = os.lstat(ruta)
            return (s.st_mode, s.st_ino, s.st_dev, s.st_nlink, s.st_uid, s.st_gid,
                    s.st_size, s.st_mtime_ns, s.st_ctime_ns)

        for ajeno in ("archivo", "enlace roto"):
            with self.subTest(ajeno):
                if ajeno == "archivo":
                    ruta.write_text("#!/bin/sh\n")
                else:
                    ruta.unlink()
                    ruta.symlink_to(self.raiz / "no existe")
                antes = huella()
                for opciones in ((), ("--retirar",)):
                    codigo, texto = self.instalar(*opciones)
                    self.assertEqual(codigo, 2)
                    self.assertIn("ya hay otro gancho y no se toca: " + str(ruta), texto)
                    self.assertEqual(huella(), antes)

    def test_no_se_instala_donde_git_no_lo_leeria(self):
        self.git("config", "core.hooksPath", str(self.raiz / "otros"))
        codigo, texto = self.instalar()
        self.assertEqual(codigo, 2)
        self.assertIn("core.hooksPath desvía los ganchos a " + str(self.raiz / "otros"), texto)
        self.assertFalse(os.path.lexists(self.motor / ".git/hooks/reference-transaction"))
        self.git("config", "--unset", "core.hooksPath")
        self.cli.unlink()
        self.cli.symlink_to(self.copia / "fleet/tren/pao-tren")
        codigo, texto = self.instalar()
        self.assertEqual(codigo, 2)
        self.assertIn("no enlaza a un checkout principal", texto)
        for opcion in ("--cargar", "--guardia", "--ventanas"):
            self.assertEqual(self.instalar(opcion)[0], 2)


if __name__ == "__main__":
    unittest.main()
