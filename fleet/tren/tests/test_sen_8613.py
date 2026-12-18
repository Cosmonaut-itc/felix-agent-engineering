"""SEN-8613: origin/main y tags en el bare del tren; git real y sin red."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
from dominio import Candidato
from git_ops import ErrorGit, FalloGit, GitTren
from observador import configuracion


TAG = "refs/tags/herramienta-base"
RECUPERAR = {"recuperar_main": True}


class RefsOrigenTests(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(tempfile.mkdtemp(prefix="pao-tren-8613-")).resolve()
        self.addCleanup(shutil.rmtree, self.raiz)
        home = self.raiz / "home"
        home.mkdir()
        entorno = patch.dict(os.environ, {"HOME": str(home),
            "XDG_STATE_HOME": str(self.raiz / "state"),
            "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"})
        entorno.start()
        self.addCleanup(entorno.stop)
        self.origen = self.raiz / "origen.git"
        self.fuente = self.raiz / "fuente.git"
        for ruta in (self.origen, self.fuente):
            subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(ruta)],
                           capture_output=True, check=True, text=True)
            with (ruta / "config").open("a") as config:
                config.write("[gc]\n\tauto = 0\n[receive]\n\tautogc = false\n")
        self.B = self.commit({"datos.txt": "en main\n"}, mensaje="base")
        self.push(self.B, "refs/heads/main")
        self.head = self.commit({"datos.txt": "en main\n", "pr.txt": "ticket\n"},
                                padres=(self.B,), mensaje="ticket")
        self.push(self.head, "refs/pull/1/head")
        # Otra raíz: ni main ni el candidato la alcanzan, sólo el tag.
        self.lateral = self.commit({"herramienta.txt": "fuera de main\n"}, mensaje="lateral")
        self.push(self.lateral, TAG)

    def comando(self, ruta, *args, input=None):
        return subprocess.run(["git", "-C", str(ruta), *args], input=input,
            capture_output=True, text=True, check=True, timeout=30).stdout.strip()

    def commit(self, archivos, padres=(), mensaje="fixture"):
        entradas = "".join("100644 blob {}\t{}\0".format(
            self.comando(self.fuente, "hash-object", "-w", "--stdin", input=texto), nombre)
            for nombre, texto in sorted(archivos.items()))
        arbol = self.comando(self.fuente, "mktree", "-z", input=entradas)
        args = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "-c", "commit.gpgsign=false", "commit-tree", arbol]
        for padre in padres:
            args += ["-p", padre]
        return self.comando(self.fuente, *args, input=mensaje + "\n")

    def push(self, commit, ref):
        self.comando(self.fuente, "push", "-f", str(self.origen), commit + ":" + ref)

    def avanzar_main(self):
        nuevo = self.commit({"datos.txt": "main avanzó\n"}, padres=(self.B,), mensaje="avanza")
        self.push(nuevo, "refs/heads/main")
        return nuevo

    def refs_del_bare(self, git):
        return self.comando(git.ruta, "for-each-ref", "--format=%(objectname) %(refname)")

    def armar(self, git):
        candidato = git.armar(self.B, [(1, self.head)])
        self.assertIsInstance(candidato, Candidato)
        return candidato

    def test_con_refs_origen_el_worktree_ve_origin_main_en_B_y_el_tag(self):
        git = GitTren(str(self.origen), refs_origen=True)
        wt = git.worktree(self.armar(git).C)
        self.assertEqual(self.comando(wt, "rev-parse", "refs/remotes/origin/main"), self.B)
        self.assertEqual(self.comando(wt, "show", "origin/main:datos.txt"), "en main")
        self.assertEqual(self.comando(wt, "rev-parse", TAG), self.lateral)
        self.assertEqual(self.comando(wt, "cat-file", "-t", self.lateral), "commit")
        self.avanzar_main()
        self.assertEqual(self.comando(wt, "rev-parse", "origin/main"), self.B)

    def test_sin_refs_origen_el_bare_solo_guarda_candidatos(self):
        git = GitTren(str(self.origen))
        candidato = self.armar(git)
        self.assertEqual(self.comando(git.ruta, "for-each-ref", "--format=%(refname)"),
                         "refs/tren/candidatos/" + candidato.C)

    def anterior(self):
        # La procedencia de la copia sólo rige con recuperar_main.
        git = GitTren(str(self.origen), refs_origen=True, config=RECUPERAR)
        self.push(self.B, "refs/tags/base")
        self.armar(git)
        (git.ruta / "pao-tren").rename(self.raiz / "marca")
        return git

    def test_etiquetas_anteriores_al_desactivar_refs_origen(self):
        git = self.anterior()
        self.comando(git.ruta, "pack-refs", "--all")
        nuevo = GitTren(str(self.origen), config=RECUPERAR)
        nuevo.preparar()
        self.assertEqual(nuevo.traer(self.avanzar_main()), self.comando(self.origen, "rev-parse", "main"))
        GitTren(str(self.origen), config=RECUPERAR).preparar()
        self.assertEqual(self.comando(git.ruta, "rev-parse", TAG), self.lateral)

    def test_etiqueta_adicional_en_copia_anterior(self):
        git = self.anterior()
        self.comando(git.ruta, "update-ref", "refs/tags/otra", self.lateral)
        self.comando(git.ruta, "pack-refs", "--all")
        with self.assertRaisesRegex(FalloGit, "almacen-ocupado"):
            git.preparar()
        self.assertFalse((git.ruta / "pao-tren").exists())

    def test_etiqueta_anterior_sustituida(self):
        git = self.anterior()
        self.comando(git.ruta, "update-ref", TAG, self.B)
        with self.assertRaisesRegex(FalloGit, "almacen-ocupado"):
            git.preparar()
        self.assertFalse((git.ruta / "pao-tren").exists())

    # Bare de N (df5667bc): sin marca y con el FETCH_HEAD que deja su uso normal.
    def bare_de_n(self, caso, refs_origen=False):
        git = GitTren(str(self.origen), refs_origen=refs_origen)
        candidato = self.armar(git)
        if caso == "pr-nuevo":
            # El lector del observador trae el head de un PR que no está en
            # ningún candidato, como el bare de Jale.
            otro = self.commit({"otro.txt": "pr nuevo\n"}, padres=(self.B,), mensaje="pr nuevo")
            self.push(otro, "refs/pull/9/head")
            self.assertEqual(git.traer("refs/pull/9/head"), otro)
        elif caso == "base-nueva":
            # El lector trae por SHA la base nueva que todavía no tiene.
            base = self.avanzar_main()
            self.assertEqual(git.traer(base), base)
        elif caso == "c-descargado":
            # C sólo existe en el bare del tren: se publica desde ahí.
            self.comando(git.ruta, "push", "-f", str(self.origen), candidato.C + ":refs/heads/tren/ajeno")
            self.assertEqual(git.traer(candidato.C), candidato.C)
        elif caso == "fetch-fallido":
            with self.assertRaises(FalloGit):
                git.traer("refs/pull/77/head")
        elif caso == "remoto-caido":
            self.origen.rename(self.raiz / "caido")
            try:
                with self.assertRaises(FalloGit):
                    git.traer("refs/pull/1/head")
            finally:
                (self.raiz / "caido").rename(self.origen)
        # N no escribe la marca; se quita también si este código la escribió.
        (git.ruta / "pao-tren").unlink(missing_ok=True)
        return git.ruta, candidato

    def abrir_bare_de_n(self, caso, recuperar, refs_origen=False):
        ruta, candidato = self.bare_de_n(caso, refs_origen)
        try:
            git = GitTren(str(self.origen), refs_origen=refs_origen)
            git.config = {"recuperar_main": recuperar}
            git.preparar()
            self.assertEqual(self.armar(git), candidato)
            self.assertEqual((ruta / "pao-tren").exists(), recuperar)
        finally:
            shutil.rmtree(ruta)

    def test_bare_de_n_abre_con_la_opcion_apagada_y_encendida(self):
        casos = ("control", "pr-nuevo", "base-nueva", "c-descargado", "fetch-fallido", "remoto-caido")
        for recuperar in (False, True):
            for caso in casos:
                if recuperar and caso == "c-descargado":
                    continue
                with self.subTest(recuperar=recuperar, caso=caso):
                    self.abrir_bare_de_n(caso, recuperar)

    def test_bare_de_n_con_refs_origen_tras_el_lector(self):
        for recuperar in (False, True):
            for caso in ("control", "pr-nuevo", "base-nueva"):
                with self.subTest(recuperar=recuperar, caso=caso):
                    self.abrir_bare_de_n(caso, recuperar, refs_origen=True)

    def test_c_descargado_por_sha_no_acredita_la_copia_de_n(self):
        ruta, _ = self.bare_de_n("c-descargado")
        git = GitTren(str(self.origen), config=RECUPERAR)
        with self.assertRaisesRegex(FalloGit, "almacen-ocupado"):
            git.preparar()
        self.assertFalse((ruta / "pao-tren").exists())

    def admision_de_n(self, caso):
        """Bare creado y usado sólo por la admisión de N, como el lector del
        observador: preparar y traer la base y el head de un PR, sin armar."""
        git = GitTren(str(self.origen))
        git.preparar()
        if caso == "admision":
            self.assertEqual(git.traer(self.B), self.B)
            self.assertEqual(git.traer("refs/pull/1/head"), self.head)
        elif caso == "fetch-fallido":
            self.assertEqual(git.traer(self.B), self.B)
            with self.assertRaises(FalloGit):
                git.traer("refs/pull/77/head")
        self.assertEqual(self.refs_del_bare(git), "")
        self.assertFalse((git.ruta / "pao-tren").exists())
        return git.ruta

    def test_bare_de_la_admision_de_n_abre_con_la_opcion_apagada_y_encendida(self):
        for recuperar in (False, True):
            for caso in ("solo-preparado", "admision", "fetch-fallido"):
                with self.subTest(recuperar=recuperar, caso=caso):
                    ruta = self.admision_de_n(caso)
                    try:
                        git = GitTren(str(self.origen), config={"recuperar_main": recuperar})
                        git.preparar()
                        self.armar(git)
                        # Con la opción, el primer fetch vincula la copia acreditada.
                        self.assertEqual((ruta / "pao-tren").exists(), recuperar)
                    finally:
                        shutil.rmtree(ruta)

    def test_bare_sin_candidatos_con_rastros_ajenos_no_acredita(self):
        otro = self.raiz / "otro.git"
        casos = {
            "origin-main": lambda ruta: self.comando(ruta, "update-ref", "refs/remotes/origin/main", self.B),
            "etiqueta": lambda ruta: self.comando(ruta, "update-ref", "refs/tags/ajena", self.B),
            "ref-ajena": lambda ruta: self.comando(ruta, "update-ref", "refs/tren/otra", self.B),
            "otro-remoto": lambda ruta: (ruta / "FETCH_HEAD").write_text(
                "{}\t\t'refs/pull/1/head' of {}\n".format(self.head, otro)),
            "dos-lineas": lambda ruta: (ruta / "FETCH_HEAD").write_text(
                "{0}\t\t'{0}' of {1}\n{2}\t\t'refs/pull/1/head' of {1}\n".format(
                    self.B, str(self.origen).removesuffix(".git"), self.head)),
        }
        for caso, rastro in casos.items():
            with self.subTest(caso=caso):
                ruta = self.admision_de_n("admision")
                try:
                    rastro(ruta)
                    git = GitTren(str(self.origen), config=RECUPERAR)
                    with self.assertRaisesRegex(FalloGit, "almacen-ocupado"):
                        git.preparar()
                    self.assertFalse((ruta / "pao-tren").exists())
                finally:
                    shutil.rmtree(ruta)

    def test_rearmar_el_mismo_lote_converge(self):
        git = GitTren(str(self.origen), refs_origen=True)
        primero = self.armar(git)
        refs = self.refs_del_bare(git)
        self.assertIn(self.B + " refs/remotes/origin/main", refs.splitlines())
        # Aunque main avance, el lote sigue sobre B y su origin/main también.
        self.avanzar_main()
        self.assertEqual(self.armar(git), primero)
        self.assertEqual(self.refs_del_bare(git), refs)

    def test_remoto_sin_tags_arma_igual(self):
        self.comando(self.origen, "update-ref", "-d", TAG)
        git = GitTren(str(self.origen), refs_origen=True)
        self.armar(git)
        self.assertEqual(self.comando(git.ruta, "rev-parse", "refs/remotes/origin/main"), self.B)

    def test_fallo_del_fetch_de_tags_es_error_de_armado_sin_pr(self):
        def ejecutar(argv, **kwargs):
            if "+refs/tags/*:refs/tags/*" in argv:
                return subprocess.CompletedProcess(argv, 128, "", "")
            return subprocess.run(argv, **kwargs)

        git = GitTren(str(self.origen), ejecutar=ejecutar, refs_origen=True)
        self.assertEqual(git.armar(self.B, [(1, self.head)]),
                         ErrorGit("operacion-git-fallida", 0))
        self.assertEqual(self.comando(git.ruta, "for-each-ref", "--format=%(refname)"), "")

    def test_configuracion_exige_booleano(self):
        repo = "owner/project"
        config = json.loads((RAIZ / "config.example.json").read_text())["repos"][repo]
        ruta = self.raiz / "config.json"
        for valor in (True, False, None):
            with self.subTest(valor=valor):
                actual = dict(config)
                if valor is not None:
                    actual["refs_origen"] = valor
                ruta.write_text(json.dumps({"repos": {repo: actual}}))
                self.assertEqual(configuracion(ruta, repo), actual)
        for valor in ("si", 1, None):
            with self.subTest(valor=valor):
                ruta.write_text(json.dumps({"repos": {repo: dict(config, refs_origen=valor)}}))
                with self.assertRaisesRegex(ValueError, "refs_origen"):
                    configuracion(ruta, repo)


if __name__ == "__main__":
    unittest.main()
