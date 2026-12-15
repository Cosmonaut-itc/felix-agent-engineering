"""SEN-9671: un PR con una imagen no se descarta como observación incompleta.

Git real y binarios sintéticos que no son UTF-8. El merge-tree legacy de la
admisión imprime el contenido de los archivos que cambian sólo en el PR; con un
PNG esa salida no es texto. La admisión debe seguir de sólo lectura, retener los
conflictos y dejar incompleta la vista ante un fallo de git.
"""
from dataclasses import replace
import json
import subprocess
import unittest

import test_activo as fixtures
from dominio import Entrada, Entrega
from observador import GitHubGit

REPO = fixtures.REPO
PR = 7


def png(semilla):
    """Cabecera PNG, bytes inválidos en UTF-8 y un NUL: nunca decodifica como texto."""
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe\xc3\x28" + semilla + b"\x00\x80\x81"


class PngTests(unittest.TestCase):
    # Reutiliza sólo la construcción del origen, como test_sen_7280_vistas.
    comando = fixtures.ActivoTests.comando
    commit = fixtures.ActivoTests.commit
    push = fixtures.ActivoTests.push
    ledger = fixtures.ActivoTests.ledger
    estado = fixtures.ActivoTests.estado

    def setUp(self):
        fixtures.ActivoTests.setUp(self)
        self.contexto.git.preparar()

    def commit_binario(self, archivos, padre):
        """Árbol plano con bytes arbitrarios; escribe objetos sólo en la fuente."""
        entradas = []
        for nombre, contenido in archivos.items():
            blob = subprocess.run(
                ["git", "-C", str(self.fuente), "hash-object", "-w", "--stdin"],
                input=contenido.encode() if isinstance(contenido, str) else contenido,
                capture_output=True, check=True, timeout=30).stdout.decode().strip()
            entradas.append("100644 blob {}\t{}\0".format(blob, nombre))
        arbol = self.comando(self.fuente, "mktree", "-z", input="".join(entradas))
        return self.comando(self.fuente, "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@example.invalid",
                            "-c", "commit.gpgsign=false", "commit-tree", arbol,
                            "-p", padre, input="fixture\n")

    def escenario(self, base, main=None, pr=None, publicar=True):
        """Base común, main ajeno y el PR 7; devuelve la entrega ya registrada."""
        raiz = self.commit_binario(base, self.B)
        self.push(raiz, "refs/heads/main")
        if main is not None:
            self.push(self.commit_binario(main, raiz), "refs/heads/main")
        head = self.commit_binario(pr, raiz)
        # Sin publicar, el objeto existe en el origen pero la ref del PR no.
        self.push(head, "refs/pull/{}/head".format(PR) if publicar else "refs/heads/ajeno")
        self.contexto.config["miembros"].append([str(PR), head])
        apto = self.raiz / "apto-{}.json".format(PR)
        dirigida = self.raiz / "dirigida-{}.json".format(PR)
        apto.write_text(json.dumps({"head": head, "veredicto": "APTO", "hallazgos_abiertos": 0}))
        dirigida.write_text(json.dumps({"head": head, "resultado": "limpio"}))
        return Entrega(REPO, PR, head, str(apto), str(dirigida))

    def gh(self, mergeable=True):
        def ejecutar(argv, **kwargs):
            resultado = self.contexto.gh(argv, **kwargs)
            if argv[0] == "gh" and argv[4].endswith("/pulls/{}".format(PR)):
                carga = json.loads(resultado.stdout)
                carga["mergeable"] = mergeable
                return subprocess.CompletedProcess(argv, 0, json.dumps(carga), "")
            return resultado
        return ejecutar

    def observadores(self, ejecutar=None):
        """Las dos rutas de lectura: tick activo con bare del tren, y sombra/--seco."""
        c = self.contexto
        ejecutar = ejecutar or self.gh()
        return (
            ("activo", GitHubGit(c.config, ejecutar=ejecutar, activo=True, almacen=c.git)),
            ("activo-paralelo", GitHubGit(c.config, ejecutar=ejecutar, activo=True,
                                          almacen=c.git, paralelas=4)),
            ("sombra", GitHubGit(c.config, ejecutar=ejecutar, sombra=True)))

    def vista(self, observador, entrega):
        estado = replace(self.estado(), entradas=(Entrada(entrega, 100),))
        (vista,) = observador.observar(estado, 100).prs
        return vista

    def test_pr_que_anade_un_png_queda_completo_y_sin_conflicto(self):
        entrega = self.escenario({"comun": "base\n"},
                                 pr={"comun": "base\n", "favicon.png": png(b"pr")})
        for nombre, observador in self.observadores():
            with self.subTest(ruta=nombre):
                vista = self.vista(observador, entrega)
                self.assertTrue(vista.completa)
                self.assertIs(vista.conflicto, False)

    def test_pr_que_modifica_un_png_existente_queda_completo_y_sin_conflicto(self):
        base = {"comun": "base\n", "favicon.png": png(b"base")}
        entrega = self.escenario(base, main={**base, "comun": "main\n"},
                                 pr={**base, "favicon.png": png(b"pr")})
        for nombre, observador in self.observadores():
            with self.subTest(ruta=nombre):
                vista = self.vista(observador, entrega)
                self.assertTrue(vista.completa)
                self.assertIs(vista.conflicto, False)

    def test_conflicto_textual_con_un_png_en_el_mismo_pr_sigue_reteniendo(self):
        base = {"comun": "base\n"}
        entrega = self.escenario(base, main={"comun": "main\n"},
                                 pr={"comun": "pr\n", "favicon.png": png(b"pr")})
        for nombre, observador in self.observadores():
            with self.subTest(ruta=nombre):
                vista = self.vista(observador, entrega)
                self.assertTrue(vista.completa)
                self.assertIs(vista.conflicto, True)

    def test_conflicto_textual_sin_imagenes_sigue_reteniendo(self):
        entrega = self.escenario({"comun": "base\n"}, main={"comun": "main\n"},
                                 pr={"comun": "pr\n"})
        for nombre, observador in self.observadores():
            with self.subTest(ruta=nombre):
                vista = self.vista(observador, entrega)
                self.assertTrue(vista.completa)
                self.assertIs(vista.conflicto, True)

    def test_conflicto_binario_real_retiene_por_la_comprobacion_de_github(self):
        # Ambos lados cambian el mismo PNG. El merge-tree legacy no imprime
        # marcadores para un binario: la certeza la da `mergeable` de GitHub.
        base = {"comun": "base\n", "favicon.png": png(b"base")}
        entrega = self.escenario(base, main={**base, "favicon.png": png(b"main")},
                                 pr={**base, "favicon.png": png(b"pr")})
        for mergeable, esperado in ((False, True), (None, None)):
            for nombre, observador in self.observadores(self.gh(mergeable)):
                with self.subTest(ruta=nombre, mergeable=mergeable):
                    vista = self.vista(observador, entrega)
                    self.assertTrue(vista.completa)
                    self.assertIs(vista.conflicto, esperado)

    def test_fallo_real_de_merge_tree_deja_la_vista_incompleta(self):
        entrega = self.escenario({"comun": "base\n"},
                                 pr={"comun": "base\n", "favicon.png": png(b"pr")})

        def roto(ejecutar):
            def ejecutar_roto(argv, **kwargs):
                if "merge-tree" in argv:
                    # Un árbol inexistente: git real falla con código distinto de cero.
                    argv = [*argv[:-1], "0" * 40]
                return ejecutar(argv, **kwargs)
            return ejecutar_roto

        self.contexto.git.ejecutar = roto(self.contexto.git.ejecutar)
        for nombre, observador in self.observadores(roto(self.gh())):
            with self.subTest(ruta=nombre):
                self.assertFalse(self.vista(observador, entrega).completa)

    def test_head_no_disponible_deja_la_vista_incompleta(self):
        entrega = self.escenario({"comun": "base\n"},
                                 pr={"comun": "base\n", "favicon.png": png(b"pr")},
                                 publicar=False)
        # El activo no puede traer la ref del PR; sombra lee un git sin objetos.
        vacio = self.raiz / "vacio.git"
        subprocess.run(["git", "init", "--bare", "-q", str(vacio)], check=True, timeout=30)
        sombra = GitHubGit({**self.contexto.config, "git": str(vacio)},
                           ejecutar=self.gh(), sombra=True)
        for nombre, observador in (self.observadores()[0], ("sombra", sombra)):
            with self.subTest(ruta=nombre):
                self.assertFalse(self.vista(observador, entrega).completa)

    def test_el_resto_de_lecturas_sigue_estricto_con_bytes_que_no_son_texto(self):
        entrega = self.escenario({"comun": "base\n"},
                                 pr={"comun": "base\n", "favicon.png": png(b"pr")})
        self.contexto.git.traer("refs/pull/{}/head".format(PR))
        blob = self.comando(self.fuente, "rev-parse", entrega.head + ":favicon.png")
        sombra = GitHubGit(self.contexto.config, ejecutar=self.gh(), sombra=True)
        with self.assertRaises(UnicodeDecodeError):
            self.contexto.git.texto("cat-file", "blob", blob)
        with self.assertRaises(UnicodeDecodeError):
            sombra.git("cat-file", "blob", blob)


if __name__ == "__main__":
    unittest.main()
