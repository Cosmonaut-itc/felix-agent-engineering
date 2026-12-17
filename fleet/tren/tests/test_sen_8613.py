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
        git = GitTren(str(self.origen), refs_origen=True)
        self.push(self.B, "refs/tags/base")
        self.armar(git)
        (git.ruta / "pao-tren").rename(self.raiz / "marca")
        return git

    def test_etiquetas_anteriores_al_desactivar_refs_origen(self):
        git = self.anterior()
        self.comando(git.ruta, "pack-refs", "--all")
        nuevo = GitTren(str(self.origen))
        nuevo.preparar()
        self.assertEqual(nuevo.traer(self.avanzar_main()), self.comando(self.origen, "rev-parse", "main"))
        GitTren(str(self.origen)).preparar()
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
