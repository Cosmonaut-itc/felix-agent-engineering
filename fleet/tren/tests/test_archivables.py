"""SEN-8939: prueba la pasada sobre un ledger y checkouts de Git reales."""
from contextlib import redirect_stdout
from functools import partial
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time
import zlib
from unittest import skipUnless
from unittest.mock import patch

from cortes import banco, vigilar
from test_tren import Aislado, BASE, REPO, cli
from dominio import Congelado, Efecto, Estado, Terminal, Tren, clave
from git_ops import GitTren
from instalar import main as instalar
from ledger import lectura_medicion


class ArchivablesTests(Aislado):
    def setUp(self):
        super().setUp()
        self.db = self.ledger()
        self.estado = self.db.directorio
        self.hasito = self.estado / "hasito"
        self.ahora = time.time() + 3 * 86400
        self.git = GitTren(str(self.raiz / "remoto"))
        (self.estado / "config.json").write_text(json.dumps(
            {"repos": {REPO: {"remoto": self.git.remoto}}}))

    def pasada(self, **opciones):
        from archivables import pasada
        return pasada(ahora=self.ahora, inspeccionar=lambda ruta: False, **opciones)

    def lotes(self, *trenes, hace=48, efectos=()):
        self.db.guardar_paso(Estado(REPO, trenes=trenes), efectos, self.ahora - hace * 3600)

    def escribir(self, ruta, valor="evidencia"):
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(valor)
        return ruta

    def evidencia(self, tren):
        return self.escribir(self.hasito / clave("suite", tren) / "evidencia/recibo.json")

    firma = {f"GIT_{q}_{d}": v for q in ("AUTHOR", "COMMITTER")
             for d, v in (("NAME", "T"), ("EMAIL", "t@example.invalid"))}

    def checkout(self, mensaje="candidato", anclado=True):
        self.git.preparar()
        arbol = self.git.texto("mktree", input="")
        commit = self.git.texto("commit-tree", arbol, "-m", mensaje, env_extra=self.firma)
        # Como en el tren, donde cada candidato queda anclado en el almacén.
        if anclado:
            self.git.texto("update-ref", "refs/tren/candidatos/" + commit, commit)
        return self.git.worktree(commit)

    def test_mueve_suite_repeticion_y_adelanto_con_manifiesto_y_conserva_los_demas(self):
        viejo = Tren("viejo", (), Terminal("ABORTADO"))
        joven = Tren("joven", (), Terminal("ABORTADO"))
        vivo = Tren("vivo", (), Congelado(BASE))
        efecto = Efecto("efecto", "repetir", (viejo.id, "diagnostico"))
        self.lotes(viejo, vivo, efectos=(efecto,))
        self.lotes(viejo, vivo, joven, hace=2)
        suite = self.evidencia(viejo.id)
        rep = self.escribir(self.hasito / clave("repetir", viejo.id, "diagnostico") / "recibo.json")
        adelanto = self.escribir(self.hasito / "adelantos" / clave("repo", REPO) /
                                 clave("suite", viejo.id) / "registro/recibo.json")
        entrega = self.estado / "archivables" / REPO.replace("/", "__")
        conservar = [self.evidencia(i) for i in ("vivo", "joven", "desconocido")]
        jale = self.escribir(self.estado / "jale" / clave("suite", viejo.id) / "recibo.json")
        self.pasada()
        for origen in (suite.parent.parent, rep.parent, adelanto.parent.parent):
            self.assertFalse(origen.exists())
        # El archivador externo toma exactamente archivables/*/*.
        manifiestos = [json.loads(ruta.read_text()) for ruta in
                       (self.estado / "archivables").glob("*/*/.pao-tren-origen.json")]
        # La pasada resuelve la raíz del estado; en macOS /var es un enlace a /private/var.
        self.assertEqual({m["ruta_original"] for m in manifiestos},
                         {str(ruta.resolve()) for ruta in
                          (suite.parent.parent, rep.parent, adelanto.parent.parent)})
        self.assertTrue((entrega / suite.parent.parent.name / "evidencia/recibo.json").is_file())
        self.assertTrue(all(p.is_file() for p in [*conservar, jale]))

    def test_cancelacion_sin_acuse_conserva_evidencia_y_checkout_hasta_el_acuse(self):
        wt = self.checkout()
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        evidencia = self.evidencia("viejo")
        registro = self.hasito / "adelantos" / clave("repo", REPO) / clave("suite", "viejo") / "r"
        self.escribir(registro / "cancelar.json", "true")
        self.escribir(registro / "solicitud.json", json.dumps({"argv": [
            "bash", "/lanzador", "--suite", wt.name,
            "--worktree", str(wt), "--evidencia", str(evidencia.parent)]}))
        self.pasada()
        self.assertTrue(evidencia.is_file())
        self.assertTrue(wt.is_dir())
        self.assertTrue(registro.is_dir())
        self.escribir(registro / "cancelacion.json", "true")
        self.pasada()
        self.assertFalse(evidencia.exists())
        self.assertFalse(wt.exists())
        self.assertFalse(registro.exists())
        self.assertTrue(self.git.worktree(wt.name).is_dir())

    def test_referencia_del_operador_protege_el_recibo(self):
        evidencia = self.evidencia("referenciado")
        self.lotes(Tren("referenciado", (), Terminal("ABORTADO")))
        self.db.db.execute("INSERT INTO snapshots_operador VALUES (?, ?, ?)",
                           ("/operador/arbol", REPO, "/operador/checkout"))
        self.db.db.execute("INSERT INTO snapshots_lanzamientos VALUES (?, ?, ?)",
                           ("/operador/arbol", "referenciado", str(evidencia)))
        self.pasada()
        self.assertTrue(evidencia.is_file())

    def test_checkout_vivo_reciente_y_ocupado(self):
        from archivables import pasada
        wt = self.checkout()
        self.lotes(Tren("vivo", (), Congelado(wt.name)))
        self.pasada()
        self.assertTrue(wt.is_dir())
        self.lotes(Tren("vivo", (), Terminal("ABORTADO")))
        joven = pasada(ahora=time.time(), inspeccionar=lambda ruta: False)
        self.assertEqual(joven["checkouts"]["menos-de-24h"]["cantidad"], 1)
        self.assertTrue(wt.is_dir())
        ocupado = pasada(ahora=self.ahora, inspeccionar=lambda ruta: ruta == wt.resolve())
        self.assertEqual(ocupado["checkouts"]["ocupado"]["cantidad"], 1)
        self.assertTrue(wt.is_dir())

    def test_git_worktree_repara_el_registro_cuando_falta_el_checkout(self):
        wt = self.checkout()
        anterior = wt.with_name("interrumpido")
        wt.rename(anterior)
        self.assertEqual(self.git.worktree(wt.name), wt)
        self.assertTrue(anterior.is_dir())
        self.assertTrue(wt.is_dir())

    @skipUnless(shutil.which("lsof"), "requiere lsof")
    def test_detecta_archivo_abierto_y_cwd_dentro_del_checkout(self):
        from archivables import ocupado
        wt = self.checkout()
        archivo = self.escribir(wt / "carpeta/abierto")
        with archivo.open():
            self.assertTrue(ocupado(wt))
        anterior = Path.cwd()
        try:
            os.chdir(archivo.parent)
            self.assertTrue(ocupado(wt))
        finally:
            os.chdir(anterior)
        self.assertFalse(ocupado(wt))

    def test_rotacion_conserva_el_inode_y_espera_una_hora_para_entregar(self):
        carpeta = self.estado / "launchd/local.pao.tren.prueba"
        log = self.escribir(carpeta / "stdout.log", "abcde")
        with log.open("a") as salida:
            self.pasada(umbral=4)
            self.assertFalse(log.exists())
            (rotado,) = carpeta.glob("stdout-*.log")
            salida.write("f")
        self.assertEqual(rotado.read_text(), "abcdef")
        salida = self.estado / "archivables/launchd"
        os.utime(rotado, (self.ahora - 1,) * 2)
        self.pasada(umbral=4)
        self.assertTrue(rotado.is_file())
        self.assertFalse(salida.exists())
        os.utime(rotado, (self.ahora - 3601,) * 2)
        self.pasada(umbral=4)
        self.assertFalse(rotado.exists())
        self.assertEqual([p.read_text() for p in salida.glob("*/*.log")], ["abcdef"])

    def test_modo_seco_y_candado(self):
        archivo = self.evidencia("viejo")
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        antes = {p.relative_to(self.estado): p.stat().st_mtime_ns
                 for p in self.estado.rglob("*")}
        resultado = self.pasada(seco=True)
        self.assertEqual(resultado["estado"]["mover"], {"cantidad": 1, "bytes": 9})
        self.assertEqual(antes, {p.relative_to(self.estado): p.stat().st_mtime_ns
                                for p in self.estado.rglob("*")})
        with self.db.candado(REPO):
            resultado = self.pasada()
        self.assertEqual(resultado["repos_omitidos"], {REPO: "candado-ocupado"})
        self.assertTrue(archivo.exists())
        self.assertFalse((self.estado / "archivables").exists())

    def test_cli_y_launchagent_horario_sin_ejecucion_al_cargar(self):
        salida = self.cli("archivables", "--seco")
        self.assertEqual(salida.returncode, 0, salida.stdout + salida.stderr)
        self.assertTrue(json.loads(salida.stdout)["seco"])
        binario = self.home / ".local/bin/pao-tren"
        binario.parent.mkdir(parents=True)
        binario.symlink_to(Path(cli.__file__))
        with patch("instalar.shutil.which", return_value="/usr/bin/git"), redirect_stdout(io.StringIO()):
            self.assertEqual(instalar(["--archivables"]), 0)
        plist = self.home / "Library/LaunchAgents/local.pao.tren.archivables.plist"
        unidad = plistlib.loads(plist.read_bytes())
        self.assertEqual(unidad["ProgramArguments"], [str(binario), "archivables"])
        self.assertEqual(unidad["StartInterval"], 3600)
        self.assertNotIn("RunAtLoad", unidad)

    def recuperar(self):
        # La marca de la copia sólo rige con recuperar_main.
        self.git.config = {"recuperar_main": True}
        (self.estado / "config.json").write_text(json.dumps(
            {"repos": {REPO: {"remoto": self.git.remoto, "recuperar_main": True}}}))

    def test_poda_una_vez_y_omite_solo_la_copia_dudosa(self):
        self.recuperar()
        wt = self.checkout()
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        propio = self.git
        self.git = GitTren(str(self.raiz / "otro"), config={"recuperar_main": True})
        otro = self.checkout()
        (self.git.ruta / "pao-tren").write_text("otra copia")
        (self.estado / "config.json").write_text(json.dumps({"repos": {
            REPO: {"remoto": propio.remoto, "recuperar_main": True},
            "example/other": {"remoto": self.git.remoto, "recuperar_main": True}}}))

        def inventario():
            return {p.relative_to(self.estado): p.stat().st_mtime_ns for p in self.estado.rglob("*")}

        antes = inventario()
        seco = self.pasada(seco=True)
        self.assertEqual(antes, inventario())
        for informe, cantidad in ((seco, 1), (self.pasada(), 1), (self.pasada(), 0)):
            self.assertEqual(informe["repos_omitidos"], {"example/other": "estado-o-git-no-verificable"})
            self.assertEqual(informe["checkouts"]["borrar"]["cantidad"], cantidad)
        self.assertTrue(otro.is_dir())
        self.assertFalse(wt.exists())
        self.assertFalse(list((self.estado / "worktrees/.podando").glob("*/*")))
        self.assertEqual(propio.worktree(wt.name), wt)

    def test_conserva_solo_las_copias_con_algo_que_el_almacen_no_tiene(self):
        limpia, suelta, ignorada, huerfana, rota = (
            self.checkout(n, anclado=n != "huerfana")
            for n in ("limpia", "suelta", "ignorada", "huerfana", "rota"))
        self.escribir(suelta / "nota.txt")
        self.escribir(self.git.ruta / "info/exclude", "*.local\n")
        self.escribir(ignorada / "ajustes.local")
        registro = Path((rota / ".git").read_text().strip().removeprefix("gitdir: "))
        (registro / "index").write_text("roto")
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        esperado = {("con-cambios", suelta.name), ("con-cambios", ignorada.name),
                    ("commit-sin-copia", huerfana.name), ("no-verificable", rota.name)}
        for seco in (True, False):
            informe = self.pasada(seco=seco)
            self.assertEqual({(s["motivo"], Path(s["ruta"]).name)
                              for s in informe["checkouts_saltados"]}, esperado)
            self.assertEqual(informe["checkouts"]["borrar"]["cantidad"], 1)
            self.assertEqual(informe["repos_omitidos"], {})
            self.assertEqual(limpia.exists(), seco)
        self.assertTrue(all(p.is_dir() for p in (suelta, ignorada, huerfana, rota)))
        self.assertEqual((suelta / "nota.txt").read_text(), "evidencia")

    def test_un_archivo_versionado_y_cambiado_conserva_la_copia(self):
        wt = self.con_archivo()
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        for texto in ("distinto", "original y más"):
            with self.subTest(texto):
                (wt / "dato.txt").write_text(texto)
                self.assertEqual([s["motivo"] for s in self.pasada()["checkouts_saltados"]], ["con-cambios"])
                self.assertEqual((wt / "dato.txt").read_text(), texto)

    def con_atributos(self, atributos, *, carpeta=False):
        """La copia queda con los bytes del blob, aunque Git haya escrito otros al crearla."""
        self.git.preparar()
        texto = "café $Id$\n"
        arbol = self.git.texto("mktree", input=f"100644 blob {self.blob(atributos)}\t.gitattributes\n"
                                               f"100644 blob {self.blob(texto)}\tdato.txt\n")
        if carpeta:
            arbol = self.git.texto("mktree", input=f"040000 tree {arbol}\tsub\n")
        commit = self.git.texto("commit-tree", arbol, "-m", atributos, env_extra=self.firma)
        self.git.texto("update-ref", "refs/tren/candidatos/" + commit, commit)
        wt = self.git.worktree(commit)
        dato = wt / ("sub/dato.txt" if carpeta else "dato.txt")
        transformado = dato.read_bytes() != texto.encode()
        dato.write_bytes(texto.encode())
        return wt, transformado

    def test_un_atributo_que_transforma_conserva_la_copia_igual_al_blob(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        for atributos, carpeta in (("*.txt working-tree-encoding=ISO-8859-1\n", False),
                                   ("*.txt text eol=crlf\n", False), ("*.txt ident\n", False),
                                   ("[attr]raro eol=crlf\n*.txt raro\n", False),
                                   ("*.txt text eol=crlf\n", True)):
            with self.subTest(atributos=atributos, carpeta=carpeta):
                wt, transformado = self.con_atributos(atributos, carpeta=carpeta)
                self.assertTrue(transformado)
                for seco in (True, False):
                    self.assertIn({"motivo": "no-verificable", "ruta": str(wt.relative_to(self.estado))},
                                  self.pasada(seco=seco)["checkouts_saltados"])
                self.assertTrue(wt.is_dir())

    def test_un_atributo_del_usuario_tambien_conserva_la_copia(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.home / ".config")):
            self.escribir(self.home / ".config/git/attributes", "*.txt eol=crlf\n")
            wt, transformado = self.con_atributos("*.md linguist-documentation\n")
            self.assertTrue(transformado)
            self.assertEqual(self.pasada()["checkouts"]["no-verificable"]["cantidad"], 1)
        self.assertTrue(wt.is_dir())

    def test_los_atributos_inocuos_no_impiden_la_poda(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        wt, transformado = self.con_atributos(
            "* text=auto eol=lf\n*.txt linguist-documentation -ident diff=texto\n*.png binary\n")
        self.assertFalse(transformado)
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)
        self.assertFalse(wt.exists())

    def test_sin_respuesta_de_git_sobre_los_atributos_se_conserva(self):
        wt = self.con_archivo()
        real = GitTren.git
        for codigo, recorte in ((1, None), (0, -40)):
            def fallar(git, *args, **opciones):
                salida = real(git, *args, **opciones)
                if args[0] == "check-attr":
                    salida.returncode, salida.stdout = codigo, salida.stdout[:recorte]
                return salida

            with self.subTest(codigo=codigo), patch.object(GitTren, "git", fallar):
                self.assertEqual(self.pasada()["checkouts"]["no-verificable"]["cantidad"], 1)
                self.assertTrue(wt.is_dir())

    def con_archivo(self, mensaje="c"):
        self.git.preparar()
        blob = self.git.texto("hash-object", "-w", "--stdin", input="original")
        arbol = self.git.texto("mktree", input=f"100644 blob {blob}\tdato.txt\n"
                                               f"100644 blob {blob}\totro.txt\n")
        commit = self.git.texto("commit-tree", arbol, "-m", mensaje, env_extra=self.firma)
        self.git.texto("update-ref", "refs/tren/candidatos/" + commit, commit)
        return self.git.worktree(commit)

    def en(self, wt, *args):
        subprocess.run(["git", "-C", str(wt), *args], check=True, capture_output=True,
                       env={**os.environ, **self.firma})

    def test_ve_el_trabajo_que_git_status_no_ensena(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        casos = {}
        for marca in ("--skip-worktree", "--assume-unchanged"):
            wt = self.con_archivo(marca)
            self.en(wt, "update-index", marca, "dato.txt")
            (wt / "dato.txt").write_text("distinto")
            casos[wt.name] = "con-cambios"
        preparado = self.con_archivo("preparado")
        (preparado / "dato.txt").write_text("preparado")
        self.en(preparado, "add", "dato.txt")
        (preparado / "dato.txt").write_text("original")
        casos[preparado.name] = "con-cambios"
        abandonado = self.con_archivo("abandonado")
        (abandonado / "dato.txt").write_text("en un commit")
        self.en(abandonado, "commit", "-am", "suelto")
        self.en(abandonado, "checkout", "--detach", abandonado.name)
        casos[abandonado.name] = "con-cambios"
        saltados = self.pasada()["checkouts_saltados"]
        self.assertEqual({Path(s["ruta"]).name: s["motivo"] for s in saltados}, casos)
        self.assertTrue(all((preparado.parent / nombre).is_dir() for nombre in casos))

    def test_el_trabajo_dentro_de_un_submodulo_conserva_la_copia(self):
        self.git.preparar()
        arbol = self.git.texto("mktree", "--missing", input=f"160000 commit {BASE}\tmod\n")
        copias = []
        for nombre in ("vacio", "suelto", "poblado"):
            commit = self.git.texto("commit-tree", arbol, "-m", nombre, env_extra=self.firma)
            self.git.texto("update-ref", "refs/tren/candidatos/" + commit, commit)
            copias.append(self.git.worktree(commit))
        vacio, suelto, poblado = copias
        self.escribir(suelto / "mod/nota.txt")
        self.en(poblado / "mod", "init")
        self.escribir(poblado / "mod/dato.txt")
        self.en(poblado / "mod", "add", ".")
        self.en(poblado / "mod", "commit", "-m", "sólo aquí")
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        self.assertEqual({(s["motivo"], Path(s["ruta"]).name) for s in
                          self.pasada()["checkouts_saltados"]},
                         {("con-cambios", p.name) for p in copias})
        self.assertEqual([p.exists() for p in copias], [True, True, True])

    def test_ve_lo_que_git_no_enumera(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        anidado, borrado = self.con_archivo("anidado"), self.con_archivo("borrado")
        self.escribir(anidado / "sub/.git/nota")
        (borrado / "dato.txt").unlink()
        blob = self.git.texto("hash-object", "-w", "--stdin", input="original")
        raras = []
        for nombre in ("a\nb", "a\rb"):
            arbol = self.git.texto("mktree", "-z", input=f"100644 blob {blob}\t{nombre}\0")
            commit = self.git.texto("commit-tree", arbol, "-m", "raro", env_extra=self.firma)
            self.git.texto("update-ref", "refs/tren/candidatos/" + commit, commit)
            raras.append(self.git.worktree(commit))
        salto, limpia = raras
        (salto / "a\nb").rename(salto / "a\rb")
        self.assertEqual({(s["motivo"], Path(s["ruta"]).name) for s in
                          self.pasada()["checkouts_saltados"]},
                         {("con-cambios", p.name) for p in (anidado, borrado, salto)})
        self.assertFalse(limpia.exists())

    def test_compara_bytes_modo_y_enlaces_y_no_lo_que_git_normaliza(self):
        self.git.preparar()
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        def blob(texto):
            return self.git.texto("hash-object", "-w", "--stdin", input=texto)
        arbol = self.git.texto("mktree", input=(
            f"100644 blob {blob('*.txt ident')}\t.gitattributes\n100644 blob {blob('$Id$')}\tdato.txt\n"
            f"120000 blob {blob('dato.txt')}\tenlace\n100755 blob {blob('orden')}\torden\n"
            f"100644 blob {blob('')}\tvacio\n"))
        sin_ident = self.git.texto("mktree", input=(
            f"120000 blob {blob('dato.txt')}\tenlace\n100755 blob {blob('orden')}\torden\n"))

        def ident(wt):
            (wt / "dato.txt").write_text("$Id: notas-locales $")

        def enlace(wt):
            (wt / "enlace").unlink()
            (wt / "enlace").symlink_to("otro")

        def archivo_por_enlace(wt):
            (wt / "enlace").unlink()
            (wt / "enlace").write_text("dato.txt")

        def modo(wt):
            (wt / "orden").chmod(0o644)

        def cola(wt):
            os.mkfifo(wt / "cola")

        copias = {}
        for cambio in (ident, enlace, archivo_por_enlace, modo, cola, None):
            commit = self.git.texto("commit-tree", arbol if cambio is ident else sin_ident,
                                    "-m", str(cambio), env_extra=self.firma)
            self.git.texto("update-ref", "refs/tren/candidatos/" + commit, commit)
            copias[cambio] = self.git.worktree(commit)
            if cambio:
                cambio(copias[cambio])
        limpia = copias.pop(None)
        self.assertEqual({(s["motivo"], Path(s["ruta"]).name) for s in self.pasada()["checkouts_saltados"]},
                         {("con-cambios", p.name) for p in copias.values()})
        self.assertFalse(limpia.exists())

    def registro(self, wt):
        return Path((wt / ".git").read_text().strip()[8:])

    def reserva(self, wt, registro):
        return registro.with_name("podando-" + registro.name)

    def apartado(self, wt):
        return wt.parent.parent / ".podando" / wt.parent.name / wt.name

    def test_solo_un_indice_reproducible(self):
        wt = self.con_archivo()
        indice = self.registro(wt) / "index"
        datos = indice.read_bytes()[:-20]
        for nombre, cuerpo in {
            "version": datos[:7] + b"\3" + datos[8:],
            "cantidad": datos[:11] + b"\1" + datos[12:],
            "modo": datos[:36] + bytes(4) + datos[40:],
            "objeto": datos[:52] + bytes(20) + datos[72:],
            "marca": datos[:72] + b"\x80" + datos[73:],
            "etapa": datos[:72] + b"\x10" + datos[73:],
            "nombre": datos.replace(b"dato", b"otra"),
            "relleno": datos[:83] + b"!" + datos[84:],
            "extension": datos + b"XTRA\0\0\0\1!",
            "cortado": datos[:-1],
            "cola": datos + b"!",
            "suma": datos,
        }.items():
            with self.subTest(nombre):
                indice.write_bytes(cuerpo + (hashlib.sha1(cuerpo).digest() if nombre != "suma" else bytes(20)))
                self.assertEqual(len(self.pasada()["checkouts_saltados"]), 1)
                self.assertTrue(wt.exists())
        indice.write_bytes(datos + hashlib.sha1(datos).digest())
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)

    def test_solo_objetos_integros_sin_reemplazos(self):
        wt = self.con_archivo()
        blob = self.git.texto("rev-parse", wt.name + ":dato.txt")
        otro = self.git.texto("hash-object", "-w", "--stdin", input="distinto")
        self.git.texto("replace", blob, otro)
        arbol = self.git.texto("rev-parse", wt.name + "^{tree}")
        for oid in (wt.name, arbol, blob):
            archivo = self.git.ruta / "objects" / oid[:2] / oid[2:]
            original = archivo.read_bytes()
            bruto = zlib.decompress(original)
            alterado = bruto[:-1] + b"!"
            if oid == arbol:
                # Mismas entradas, pero intercambiadas. Sólo la suma detecta la diferencia.
                cabecera, entradas = bruto.split(b"\0", 1)
                mitad = len(entradas) // 2
                alterado = cabecera + b"\0" + entradas[mitad:] + entradas[:mitad]
            for contenido in (None, b"roto", zlib.compress(alterado)):
                with self.subTest(oid=oid, contenido=contenido):
                    archivo.unlink(missing_ok=True)
                    if contenido:
                        archivo.write_bytes(contenido)
                    if oid == blob:
                        (wt / "dato.txt").write_text("origina!")
                        (wt / "otro.txt").write_text("origina!")
                    self.assertEqual(len(self.pasada()["checkouts_saltados"]), 1)
                    self.assertTrue(wt.is_dir())
            archivo.write_bytes(original)
        for nombre in ("dato.txt", "otro.txt"):
            (wt / nombre).write_text("original")
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)

    def test_lo_inesperado_en_disco_o_registro_conserva(self):
        wt = self.con_archivo()
        registro = self.registro(wt)
        (registro / "refs").rmdir()
        self.assertTrue(self.pasada()["checkouts_saltados"])
        (registro / "refs").mkdir()
        for ruta in (wt / "vacia", registro / "inventado", registro / "modules",
                     registro / "rebase-merge", registro / "refs/propia"):
            ruta.mkdir()
            self.assertEqual(len(self.pasada()["checkouts_saltados"]), 1)
            ruta.rmdir()
        os.link(wt / "dato.txt", self.raiz / "otro")
        self.assertEqual(len(self.pasada()["checkouts_saltados"]), 1)
        (self.raiz / "otro").unlink()
        self.en(wt, "update-ref", "refs/worktree/mia", self.git.texto("rev-parse", wt.name + ":dato.txt"))
        self.assertEqual(len(self.pasada()["checkouts_saltados"]), 1)
        self.assertTrue(wt.exists())

    def test_sin_marca_o_con_una_cuarentena_anterior(self):
        wt = self.checkout(anclado=False)
        self.recuperar()
        self.assertIn(REPO, self.pasada()["repos_omitidos"])
        self.assertTrue(wt.is_dir())
        anterior = self.apartado(wt).parent.parent / (wt.name + "-20261111T113000.000000Z")
        anterior.parent.mkdir()
        wt.rename(anterior)
        marca = anterior.with_name(anterior.name + ".json")
        marca.write_text(json.dumps(wt.parent.name))
        self.assertIn({"motivo": "no-verificable", "ruta": str(anterior.relative_to(self.estado))},
                      self.pasada()["checkouts_saltados"])
        self.assertTrue(marca.exists() and anterior.is_dir())

    def al_mover(self, wt, accion):
        def antes(evento, args):
            if evento == "mover" and args[0] == wt.name:
                accion()

        with vigilar(antes):
            return self.pasada()

    def test_indice_unico_sigue_protegido_sin_git(self):
        wt = self.con_archivo()
        registro = self.registro(wt)
        objeto = self.git.texto("hash-object", "-w", "--stdin", input="trabajo")
        os.utime(self.git.ruta / "objects" / objeto[:2] / objeto[2:], (1e9, 1e9))

        def preparar():
            self.en(wt, "update-index", "--cacheinfo", f"100644,{objeto},dato.txt")
            (wt / ".git").unlink()

        informe = self.al_mover(wt, preparar)
        self.assertEqual(len(informe["checkouts_saltados"]), 1)
        self.assertTrue((self.apartado(wt) / "copia").is_dir())
        self.git.worktree(wt.name)
        self.git.texto("gc", "--quiet")
        self.pasada()
        self.assertIn(bytes.fromhex(objeto), (registro / "index").read_bytes())
        self.assertEqual(self.git.texto("cat-file", "blob", objeto), "trabajo")
        self.assertTrue(Path((registro / "gitdir").read_text().strip()).exists())

    @skipUnless(shutil.which("lsof"), "requiere lsof")
    def test_descriptor_abierto_al_mover_o_inspeccion_fallida(self):
        from archivables import pasada
        wt = self.con_archivo()
        for ruta in (wt / "dato.txt", self.registro(wt) / "index"):
            with ruta.open():
                self.assertEqual(pasada(ahora=self.ahora)["checkouts"]["ocupado"]["cantidad"], 1)
            self.assertTrue(wt.exists())
        # Sin lsof no se puede inspeccionar.
        sin_lsof = self.raiz / "bin/git"
        self.escribir(sin_lsof, f'#!/bin/sh\nexec "{shutil.which("git")}" "$@"\n').chmod(0o700)
        with patch.dict(os.environ, PATH=str(sin_lsof.parent)):
            self.assertTrue(pasada(ahora=self.ahora)["checkouts"]["ocupado"]["cantidad"])
        self.assertTrue(wt.exists())

    def test_registro_cambiado_al_final_se_conserva(self):
        wt = self.con_archivo()
        registro = self.registro(wt)

        def tarde(evento, args):
            if evento == "os.remove" and args[0] == "dato.txt":
                (registro / "index").write_text("trabajo")

        with vigilar(tarde):
            self.assertTrue(self.pasada()["checkouts_saltados"])
        self.assertEqual((self.reserva(wt, registro) / "index").read_text(), "trabajo")

    def test_seco_del_cli_no_deja_bytecode(self):
        destino = self.raiz / "motor"
        shutil.copytree(Path(cli.__file__).parent, destino, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        subprocess.run([sys.executable, "-I", str(destino / "pao-tren"), "archivables", "--seco"],
                       capture_output=True, check=True)
        self.assertFalse(list(destino.rglob("*.pyc")))

    # Simulamos muerte del proceso en cada barrera. El orden y el vaciado real se prueban aparte.
    @patch("disco.fcntl", object())
    @patch("os.fsync", lambda fd: None)
    def test_cortes_con_tick_y_terceros(self):
        import archivables
        self.recuperar()
        otro = self.checkout("otro").name
        self.pasada()
        wt = self.con_archivo()
        registro = self.registro(wt)
        muestra = self.raiz / "muestra"
        shutil.copytree(wt, muestra / "copia")
        shutil.copytree(registro, muestra / "registro")

        def preparar():
            for ruta in (wt.parent, self.apartado(wt).parent.parent, registro.parent):
                if ruta.exists():
                    shutil.rmtree(ruta)
            shutil.copytree(muestra / "copia", wt)
            shutil.copytree(muestra / "registro", registro)

        def podar():
            conteo = archivables.clase(("borrar", "con-cambios", "no-verificable"))
            archivables.podar(self.estado.resolve(), self.git, set(), set(), self.ahora,
                              False, conteo, lambda ruta: False, [], set())

        total = banco(podar)
        self.assertFalse(wt.exists() or self.apartado(wt).exists())
        for tick in (None, otro, wt.name):
            for paso in range(1, total + 1):
                with self.subTest(tick=tick, paso=paso):
                    preparar()
                    banco(podar, paso)
                    if tick:
                        self.git.worktree(tick)
                    podar()
                    podar()
                    self.assertFalse(list(wt.parent.iterdir()))
                    self.assertFalse(list(registro.parent.iterdir()))
                    self.assertFalse(self.apartado(wt).exists())

    def test_no_descarga_un_objeto_ausente_ni_en_seco(self):
        wt = self.con_archivo()
        blob = self.git.texto("rev-parse", wt.name + ":dato.txt")
        remoto = self.raiz / "origen"
        shutil.copytree(self.git.ruta, remoto)
        self.git.texto("config", "remote.origen.url", str(remoto))
        self.git.texto("config", "remote.origen.promisor", "true")
        (self.git.ruta / "objects" / blob[:2] / blob[2:]).unlink()
        for seco in (True, False):
            self.assertIn(REPO, self.pasada(seco=seco)["repos_omitidos"])
            self.assertTrue(wt.exists())
            self.assertFalse(list((self.git.ruta / "objects/pack").glob("*.pack")))

    def test_el_registro_permanece_en_el_almacen_hasta_la_segunda_revision(self):
        wt = self.con_archivo()
        registro = self.registro(wt)
        abiertos = []

        def vigia(evento, args):
            if evento == "mover" and args[1] == "borrando":
                abiertos.append(registro.is_dir())

        with vigilar(vigia):
            self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)
        self.assertEqual(abiertos, [True])

    def test_una_copia_sustituida_al_mover_no_se_borra(self):
        wt = self.con_archivo()

        def sustituir():
            wt.rename(self.raiz / "antes")
            shutil.copytree(self.raiz / "antes", wt)

        informe = self.al_mover(wt, sustituir)
        self.assertTrue(informe["checkouts_saltados"])
        self.assertTrue((self.apartado(wt) / "copia").exists())

    def test_revalida_la_firma_antes_de_cada_borrado(self):
        wt = self.con_archivo()
        borrando = self.apartado(wt) / "borrando"
        modificados = []

        def cambiar(evento, args):
            if evento == "os.remove" and borrando.exists() and not modificados:
                nombre = "dato.txt" if args[0] != "dato.txt" else "otro.txt"
                ruta = borrando / nombre
                ruta.write_text("distinto")
                modificados.append(ruta)

        with vigilar(cambiar):
            self.assertTrue(self.pasada()["checkouts_saltados"])
        self.assertEqual(modificados[0].read_text(), "distinto")
        self.assertTrue(self.pasada()["checkouts_saltados"])
        self.assertEqual(modificados[0].read_text(), "distinto")

    def mantenimiento(self):
        self.git.texto("worktree", "prune", "--expire=now")
        self.git.texto("gc", "--quiet", "--prune=now")

    def blob(self, texto):
        return self.git.texto("hash-object", "-w", "--stdin", input=texto)

    def esta(self, objeto):
        return not self.git.git("cat-file", "-e", objeto).returncode

    def preparar_indice(self, registro, objeto):
        self.git.texto("update-index", "--add", "--cacheinfo", f"100644,{objeto},nota",
                       env_extra={"GIT_INDEX_FILE": str(registro / "index")})

    def antes_de_mover(self, condicion, accion, inspeccionar=lambda ruta: False):
        """El otro escritor actúa entre la última comprobación y el movimiento."""
        import archivables
        import poda
        real = poda.mover

        def mover(origen, destino, **opciones):
            if condicion(origen, destino):
                accion()
            real(origen, destino, **opciones)

        with patch.object(poda, "mover", mover):
            return archivables.pasada(ahora=self.ahora, inspeccionar=inspeccionar)

    def cortar_apartada(self, wt):
        """La pasada muere con la copia ya apartada y sin revisar."""
        import archivables

        def cortar(ruta):
            if ".podando" in ruta.parts:
                raise KeyboardInterrupt
            return False

        with self.assertRaises(KeyboardInterrupt):
            archivables.pasada(ahora=self.ahora, inspeccionar=cortar)
        self.assertFalse(wt.exists())
        return self.apartado(wt)

    def retenidos(self):
        """Lo que informan --seco y la pasada normal, que deben coincidir."""
        informes = []
        for opciones in (("--seco",), ()):
            salida = self.cli("archivables", *opciones)
            informe = json.loads(salida.stdout)
            informes.append((salida.returncode, informe["apartados_retenidos"], informe.get("estado_omitido")))
        self.assertEqual(*informes)
        return informes[0]

    def test_un_inventario_ilegible_no_calla_los_apartados(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        self.assertEqual(self.retenidos(), (0, [], None))
        apartado = self.cortar_apartada(self.con_archivo())
        nota = self.escribir(apartado / "copia/nota")
        esperado = 65, [str(apartado.relative_to(self.estado))], "inventario-no-verificable"
        config = self.estado / "config.json"
        bueno = config.read_text()
        for malo in ("{", "[]", '{"repos": []}'):
            with self.subTest(malo):
                config.write_text(malo)
                self.assertEqual(self.retenidos(), esperado)
        config.write_text(bueno)
        self.db.db.execute("BEGIN EXCLUSIVE")
        try:
            # El bloqueo es real; sólo se acorta lo que SQLite espera.
            with patch("archivables.lectura_medicion", partial(lectura_medicion, timeout=.05)):
                for seco in (True, False):
                    informe = self.pasada(seco=seco)
                    self.assertEqual((informe["apartados_retenidos"], informe["estado_omitido"]), esperado[1:])
        finally:
            self.db.db.execute("ROLLBACK")
        self.assertEqual(nota.read_text(), "evidencia")

    def sin_permiso(self, nombre):
        import archivables
        real = archivables.directorios

        def directorios(ruta):
            if ruta.name == nombre:
                raise PermissionError
            return real(ruta)

        return patch.object(archivables, "directorios", directorios)

    def test_un_fallo_a_mitad_no_repite_ni_calla_un_apartado(self):
        import archivables
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        primero, segundo = sorted(self.apartado(self.con_archivo(m)) for m in "ab")
        archivables.pasada(ahora=self.ahora, inspeccionar=lambda ruta: ".podando" in ruta.parts)
        for apartado in (primero, segundo):
            self.escribir(apartado / "copia/nota")
        esperado = [str(a.relative_to(self.estado)) for a in (primero, segundo)]
        ajena = self.estado / "worktrees/ajeno"
        ajena.mkdir()

        def romper(ruta):
            if segundo.name in ruta.parts:
                raise KeyError
            return False

        for seco in (True, False):
            with self.subTest("tras mirar los apartados", seco=seco), self.sin_permiso("ajeno"):
                informe = self.pasada(seco=seco)
                self.assertEqual(informe["estado_omitido"], "inventario-no-verificable")
                self.assertEqual(informe["apartados_retenidos"], esperado)
            with self.subTest("entre dos apartados", seco=seco):
                informe = archivables.pasada(ahora=self.ahora, inspeccionar=romper, seco=seco)
                self.assertEqual(informe["repos_omitidos"], {REPO: "estado-o-git-no-verificable"})
                self.assertEqual(informe["apartados_retenidos"], esperado)
        ajena.rmdir()
        # Un almacén que no se deja leer se informa entero y no calla a los demás.
        (self.estado / "config.json").write_text("{")
        cerrado = self.estado / "worktrees/.podando/cerrado"
        cerrado.mkdir()
        with self.sin_permiso("cerrado"):
            self.assertEqual(set(self.pasada()["apartados_retenidos"]),
                             {*esperado, "worktrees/.podando/cerrado"})
        cerrado.rmdir()
        fuera = self.estado / "fuera"
        (self.estado / "worktrees/.podando").rename(fuera)
        (self.estado / "worktrees/.podando").symlink_to(fuera)
        self.assertEqual(self.pasada()["apartados_retenidos"], ["worktrees/.podando"])

    def test_un_almacen_vacio_tras_podar_no_cuenta_como_retenido(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        wt = self.con_archivo()
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)
        almacen = self.apartado(wt).parent
        self.assertEqual(list(almacen.iterdir()), [])
        (self.estado / "config.json").write_text("{")
        self.assertEqual(self.retenidos(), (0, [], "inventario-no-verificable"))

    def test_una_cuarentena_anterior_vacia_se_informa(self):
        anterior = self.estado / "worktrees/.podando" / (BASE + "-20260101T000000.000000Z")
        anterior.mkdir(parents=True)
        ruta = str(anterior.relative_to(self.estado))
        self.assertEqual(self.retenidos(), (65, [ruta], None))
        (self.estado / "config.json").write_text("{")
        self.assertEqual(self.retenidos(), (65, [ruta], "inventario-no-verificable"))
        self.assertTrue(anterior.is_dir())

    def test_un_almacen_ilegible_o_con_algo_desconocido_se_informa(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        (self.estado / "config.json").write_text("{")
        almacen = self.estado / "worktrees/.podando/almacen"
        almacen.mkdir(parents=True)
        entero = 65, ["worktrees/.podando/almacen"], "inventario-no-verificable"
        almacen.chmod(0)
        try:
            self.assertEqual(self.retenidos(), entero)
        finally:
            almacen.chmod(0o700)
        nota = self.escribir(almacen / "nota")
        self.assertEqual(self.retenidos(), entero)
        # Junto a un apartado, lo desconocido sale con su propia ruta.
        apartado = almacen / ("a" * 40)
        apartado.mkdir()
        self.assertEqual(self.retenidos(), (65, [str(p.relative_to(self.estado)) for p in (apartado, nota)],
                                            entero[2]))

    def test_un_repo_con_el_candado_ocupado_no_se_mira_aunque_falle_el_resto(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        self.escribir(self.cortar_apartada(self.con_archivo()) / "copia/nota")
        (self.estado / "worktrees/ajeno").mkdir()
        with self.db.candado(REPO), self.sin_permiso("ajeno"):
            for seco in (True, False):
                informe = self.pasada(seco=seco)
                self.assertEqual(informe["estado_omitido"], "inventario-no-verificable")
                self.assertEqual(informe["repos_omitidos"], {REPO: "candado-ocupado"})
                self.assertEqual(informe["apartados_retenidos"], [])

    def test_una_copia_apartada_no_vuelve_sigue_siendo_de_git_y_se_termina_despues(self):
        from archivables import pasada
        wt = self.con_archivo()
        registro, apartado = self.registro(wt), self.apartado(wt)
        informe = pasada(ahora=self.ahora, inspeccionar=lambda ruta: ".podando" in ruta.parts)
        self.assertEqual(informe["checkouts"]["ocupado"]["cantidad"], 1)
        self.assertEqual([s["ruta"] for s in informe["checkouts_saltados"]],
                         [str(apartado.relative_to(self.estado))])
        self.assertFalse(wt.exists())
        # Quien rescate su trabajo tiene ahí un checkout normal, y el tick otro en su ruta.
        (apartado / "copia/dato.txt").write_text("trabajo")
        self.assertEqual(self.git.worktree(wt.name), wt)
        self.assertEqual(self.pasada()["apartados_retenidos"], [str(apartado.relative_to(self.estado))])
        self.mantenimiento()
        self.en(apartado / "copia", "diff", "--exit-code", "--cached")
        self.en(apartado / "copia", "stash")
        self.en(apartado / "copia", "stash", "drop")
        self.assertTrue(registro.is_dir())
        self.pasada()
        self.pasada()
        self.assertFalse(apartado.exists() or wt.exists() or registro.exists())

    def test_un_indice_cambiado_al_retirar_el_registro_no_pierde_sus_objetos(self):
        wt = self.con_archivo().resolve()
        registro, objeto = self.registro(wt), self.blob("único")
        informe = self.antes_de_mover(lambda origen, destino: origen == registro,
                                      lambda: self.preparar_indice(registro, objeto))
        for _ in range(2):
            self.assertEqual(informe["apartados_retenidos"],
                             [str(self.apartado(wt).relative_to(self.estado.resolve()))])
            self.mantenimiento()
            self.assertTrue(self.esta(objeto))
            self.assertIn(bytes.fromhex(objeto), (self.reserva(wt, registro) / "index").read_bytes())
            # El nombre anterior queda libre.
            self.git.worktree(wt.name)
            informe = self.pasada()

    def test_el_nombre_reservado_no_se_reemplaza(self):
        wt = self.con_archivo()
        registro = self.registro(wt)
        informe = self.antes_de_mover(lambda origen, destino: origen == registro,
                                      self.reserva(wt, registro).mkdir)
        self.assertEqual(len(informe["apartados_retenidos"]), 1)
        self.assertEqual(list(self.reserva(wt, registro).iterdir()), [])
        self.assertTrue((registro / "index").is_file())

    def test_un_registro_en_uso_tras_apartar_espera_a_la_pasada_siguiente(self):
        from archivables import pasada
        for reservado in (False, True):
            with self.subTest(reservado=reservado):
                wt = self.con_archivo(str(reservado)).resolve()
                registro, apartado = self.registro(wt), self.apartado(wt)
                en_uso = self.reserva(wt, registro) if reservado else registro
                informe = pasada(ahora=self.ahora,
                                 inspeccionar=lambda ruta: ruta == en_uso and not wt.exists())
                self.assertEqual(informe["checkouts"]["ocupado"]["cantidad"], 1)
                self.assertEqual(informe["apartados_retenidos"], [])
                self.assertTrue((en_uso / "index").is_file())
                self.assertEqual((apartado / "copia/dato.txt").exists(), not reservado)
                self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)
                self.assertFalse(apartado.exists() or en_uso.exists())

    def test_la_ultima_referencia_perdida_a_mitad_conserva_el_commit(self):
        from archivables import pasada
        for cuando in ("al inspeccionar", "al borrar"):
            with self.subTest(cuando):
                wt = self.con_archivo(cuando).resolve()
                hecho = []

                def soltar():
                    if not hecho:
                        hecho.append(True)
                        self.git.texto("update-ref", "-d", "refs/tren/candidatos/" + wt.name)

                def inspeccionar(ruta):
                    if ".podando" in ruta.parts:
                        soltar()
                    return False

                if cuando == "al inspeccionar":
                    informe = pasada(ahora=self.ahora, inspeccionar=inspeccionar)
                    self.assertTrue((self.apartado(wt) / "copia/dato.txt").is_file())
                else:
                    informe = self.antes_de_mover(lambda origen, destino: destino.name == "borrando", soltar)
                for _ in range(2):
                    self.assertIn(("commit-sin-copia", str(self.apartado(wt).relative_to(self.estado.resolve()))),
                                  [(s["motivo"], s["ruta"]) for s in informe["checkouts_saltados"]])
                    self.mantenimiento()
                    self.assertTrue(self.esta(wt.name))
                    informe = self.pasada()

    def test_un_error_al_leer_el_registro_no_suelta_el_centinela(self):
        wt = self.con_archivo().resolve()
        registro, apartado = self.registro(wt), self.cortar_apartada(wt)
        (apartado / "copia").rename(wt)
        objeto, abrir = self.blob("único"), os.open
        self.preparar_indice(registro, objeto)

        def fallar(ruta, *args, **opciones):
            if ruta == "gitdir":
                raise OSError("EIO")
            return abrir(ruta, *args, **opciones)

        with patch("os.open", fallar):
            self.assertTrue(self.pasada()["apartados_retenidos"])
        self.mantenimiento()
        self.assertTrue(self.esta(objeto) and (apartado / ".git").is_file())
        # La copia no se movió: vuelve a tener su vínculo, y con trabajo no se aparta.
        self.assertEqual(self.pasada()["apartados_retenidos"], [])
        self.assertEqual((registro / "gitdir").read_text(), f"{wt}/.git\n")
        self.assertTrue(wt.is_dir() and not apartado.exists())

    def test_objetos_prestados_por_un_enlace_conservan_la_copia(self):
        wt = self.con_archivo()
        objetos = self.git.ruta / "objects"
        blob = self.git.texto("rev-parse", wt.name + ":dato.txt")
        suelto, prefijo = objetos / blob[:2] / blob[2:], objetos / blob[:2]

        def conserva(ruta):
            fuera = self.raiz / "prestado"
            ruta.rename(fuera)
            ruta.symlink_to(fuera)
            for seco in (True, False):
                self.assertIn(REPO, self.pasada(seco=seco)["repos_omitidos"])
                self.assertTrue(wt.is_dir())
            ruta.unlink()
            fuera.rename(ruta)

        for ruta in (objetos, prefijo, suelto):
            with self.subTest(ruta=ruta.name):
                conserva(ruta)
        self.git.texto("gc", "--quiet")
        with self.subTest("pack"):
            conserva(next((objetos / "pack").glob("*.pack")))
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)

    def test_no_poda_ni_retoma_lo_que_el_tick_no_podria_recrear(self):
        nueva, pendiente = self.con_archivo("nueva"), self.con_archivo("pendiente")
        atributos = self.git.ruta / "info/attributes"
        for caso in ("nueva", "pendiente"):
            if caso == "pendiente":
                self.cortar_apartada(pendiente if pendiente < nueva else nueva)
            self.escribir(atributos, "*.txt text")
            informe = self.pasada()
            self.assertEqual(informe["repos_omitidos"], {REPO: "estado-o-git-no-verificable"})
            self.assertEqual(informe["checkouts"]["borrar"]["cantidad"], 0)
            self.assertEqual(len(informe["apartados_retenidos"]), caso == "pendiente")
            atributos.unlink()
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 2)

    def test_sin_movimiento_exclusivo_no_se_toca_la_copia(self):
        wt = self.con_archivo()
        with patch("disco.ctypes.CDLL", return_value=object()):
            self.assertTrue(self.pasada()["checkouts_saltados"])
        self.assertEqual((self.registro(wt) / "gitdir").read_text(), f"{wt.resolve()}/.git\n")
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)

    def test_el_mantenimiento_no_borra_lo_que_solo_nombra_el_indice_apartado(self):
        for sin_git in (False, True):
            wt = self.con_archivo(str(sin_git))
            apartado = self.cortar_apartada(wt)
            objeto = self.blob(f"único {sin_git}")
            self.en(apartado / "copia", "update-index", "--add", "--cacheinfo", f"100644,{objeto},nota")
            if sin_git:
                (apartado / "copia/.git").unlink()
            for _ in range(2):
                self.mantenimiento()
                self.assertTrue(self.esta(objeto))
                self.assertIn(str(apartado.relative_to(self.estado)), self.pasada()["apartados_retenidos"])
            self.assertFalse(wt.exists())
            shutil.rmtree(apartado)

    def test_informa_de_lo_apartado_que_no_reconoce_y_de_almacenes_sin_configurar(self):
        worktrees = self.estado / "worktrees"
        anterior = self.escribir(worktrees / ".podando" / (BASE + "-20260101T000000.000000Z") / "dato")
        ajeno = self.escribir(worktrees / ".podando" / clave("otro") / BASE / "copia/dato")
        suelto = self.escribir(worktrees / clave("otro") / BASE / "dato")
        for seco in (True, False):
            informe = self.pasada(seco=seco)
            self.assertEqual(
                {(s["motivo"], self.estado / s["ruta"]) for s in informe["checkouts_saltados"]},
                {("no-verificable", anterior.parent), ("no-verificable", ajeno.parents[1]),
                 ("dueno-desconocido", suelto.parent)})
            self.assertEqual(len(informe["apartados_retenidos"]), 2)
        self.assertTrue(anterior.is_file() and ajeno.is_file() and suelto.is_file())

    def test_el_cli_sale_con_65_mientras_haya_un_apartado_retenido(self):
        def correr(*args):
            # El reloj del CLI es el real: se quita el filtro de edad y el resto corre entero.
            programa = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); import archivables; "
                        "archivables.EDAD_MINIMA = 0; sys.argv = ['pao-tren', 'archivables', *sys.argv[2:]]; "
                        "runpy.run_path(archivables.__file__.replace('archivables.py', 'pao-tren'), "
                        "run_name='__main__')")
            salida = subprocess.run([sys.executable, "-I", "-c", programa,
                                     str(Path(cli.__file__).parent), *args], capture_output=True, text=True)
            return salida.returncode, json.loads(salida.stdout)

        con_trabajo, limpia = self.con_archivo("con trabajo"), self.con_archivo("limpia")
        limpia_aparte = self.raiz / "limpia"
        limpia.rename(limpia_aparte)
        apartado = self.cortar_apartada(con_trabajo)
        limpia_aparte.rename(limpia)
        ruta = str(apartado.relative_to(self.estado))
        # Pendiente, pero sin nada que lo retenga.
        self.assertEqual(correr("--seco")[0], 0)
        with (apartado / "copia/dato.txt").open():
            codigo, informe = correr("--seco")
            self.assertEqual((codigo, informe["checkouts"]["ocupado"]["cantidad"]), (0, 1))
        self.escribir(apartado / "copia/nota")
        paquete = self.escribir(self.estado / "archivables/launchd/lote/evidencia-desk.tar")
        codigo, informe = correr("--seco")
        self.assertEqual((codigo, informe["apartados_retenidos"]), (65, [ruta]))
        self.assertTrue(limpia.exists())
        codigo, informe = correr()
        self.assertEqual((codigo, informe["apartados_retenidos"]), (65, [ruta]))
        self.assertIn({"motivo": "con-cambios", "ruta": ruta}, informe["checkouts_saltados"])
        self.assertFalse(limpia.exists())
        if shutil.which("zstd"):
            self.assertFalse(paquete.exists())
        self.assertEqual((apartado / "copia/nota").read_text(), "evidencia")
        (apartado / "copia/nota").unlink()
        self.assertEqual(correr()[0], 0)
        self.assertFalse(apartado.exists())

    # Como en el banco anterior, y además otro escritor antes del corte.
    @patch("disco.fcntl", object())
    @patch("os.fsync", lambda fd: None)
    def test_otro_escritor_y_un_corte_con_prune_y_gc(self):
        import archivables
        wt = self.con_archivo()
        registro, apartado = self.registro(wt), self.apartado(wt)
        reserva, ref = self.reserva(wt, registro), "refs/tren/candidatos/" + wt.name
        muestra = self.raiz / "muestra"
        partes = (wt.parent, registro.parent, self.git.ruta / "objects")
        for i, ruta in enumerate(partes):
            shutil.copytree(ruta, muestra / str(i))

        def preparar():
            for ruta in (*partes, apartado.parent.parent):
                shutil.rmtree(ruta, ignore_errors=True)
            for i, ruta in enumerate(partes):
                shutil.copytree(muestra / str(i), ruta)
            self.git.texto("update-ref", ref, wt.name)

        def podar():
            archivables.podar(self.estado.resolve(), self.git, set(), set(), self.ahora, False,
                              archivables.clase(("borrar", "con-cambios", "commit-sin-copia", "no-verificable")),
                              lambda ruta: False, [], set())

        def suelto(evento, args):
            for copia in (wt, apartado / "copia", apartado / "borrando"):
                if copia.is_dir():
                    (copia / "nota").write_text("trabajo")
                    return lambda: any(p.read_text() == "trabajo" for p in wt.parent.parent.rglob("nota"))

        def indice(evento, args):
            if registro.is_dir():
                objeto = self.blob("trabajo")
                self.preparar_indice(registro, objeto)
                return lambda: self.esta(objeto) and any(
                    bytes.fromhex(objeto) in p.read_bytes() for p in registro.parent.glob("*/index"))

        def sin_referencia(evento, args):
            self.git.texto("update-ref", "-d", ref)
            # Tras la última comprobación del alcance ya nada puede protegerlo.
            if (registro.is_dir() or reserva.is_dir()) and (evento, args[-1]) != ("mover", "registro"):
                return lambda: self.esta(wt.name)

        total = banco(podar)
        self.assertFalse(apartado.exists())
        for tercero in (suelto, indice, sin_referencia):
            llegadas = 0
            for paso in range(1, total + 1):
                corte = paso + 1 + paso % 3
                with self.subTest(tercero=tercero.__name__, paso=paso, corte=corte):
                    preparar()
                    conservado = []
                    banco(podar, paso, lambda *evento: conservado.append(tercero(*evento)), corte)
                    if conservado[0] is None:
                        continue
                    llegadas += 1
                    for _ in range(2):
                        self.mantenimiento()
                        self.assertTrue(conservado[0]())
                        podar()
                    self.assertTrue(conservado[0]())
            self.assertGreater(llegadas, total // 2)
