"""SEN-8939: prueba la pasada sobre un ledger y checkouts de Git reales."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import time
from unittest import skipUnless
from unittest.mock import Mock, patch

from test_tren import Aislado, BASE, REPO, cli
from dominio import Congelado, Efecto, Estado, Terminal, Tren, clave
from git_ops import FalloGit, GitTren
from instalar import main as instalar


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

    def test_poda_interrumpida_recrea_el_checkout_y_limpia_la_cuarentena(self):
        wt = self.checkout()
        self.lotes(Tren("vivo", (), Congelado(BASE)))
        texto = GitTren.texto

        def interrumpir(git, *args, **opciones):
            if args[:2] == ("worktree", "prune"):
                raise FalloGit("prune-interrumpido")
            return texto(git, *args, **opciones)

        with patch.object(GitTren, "texto", interrumpir):
            self.pasada()
        self.assertFalse(wt.exists())
        podando = self.estado / "worktrees" / ".podando"
        self.assertEqual([p.suffix for p in podando.iterdir()], [".json"])
        self.assertEqual(self.git.worktree(wt.name), wt)
        self.lotes(Tren("vivo", (), Congelado(wt.name)))
        self.pasada()
        self.assertEqual(list(podando.iterdir()), [])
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
        self.assertFalse(list((self.estado / "worktrees/.podando").glob("*")))
        self.assertEqual(propio.worktree(wt.name), wt)

    def test_no_limpia_la_cuarentena_con_almacen_sustituido(self):
        self.recuperar()
        wt = self.checkout()
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        with patch("archivables.shutil", Mock(rmtree=Mock(side_effect=OSError))):
            self.pasada()
        pendientes = self.estado / "worktrees/.podando"
        antes = set(pendientes.iterdir())
        self.assertEqual(len(antes), 2)
        marca = self.git.ruta / "pao-tren"
        identidad = marca.read_bytes()
        marca.write_text("otra copia")
        self.assertIn(REPO, self.pasada()["repos_omitidos"])
        self.assertEqual(antes, set(pendientes.iterdir()))
        marca.write_bytes(identidad)
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)
        self.assertFalse(wt.exists())
        self.assertFalse(list(pendientes.iterdir()))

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
        (wt / "dato.txt").write_text("corregido a mano")
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        self.assertEqual([s["motivo"] for s in self.pasada()["checkouts_saltados"]], ["con-cambios"])
        self.assertEqual((wt / "dato.txt").read_text(), "corregido a mano")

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
            (wt / "dato.txt").write_text("corregido a mano")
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
        casos[abandonado.name] = "commit-sin-copia"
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
                         {("con-cambios", suelto.name), ("con-cambios", poblado.name)})
        self.assertEqual([p.exists() for p in copias], [False, True, True])

    def test_un_cambio_justo_antes_del_rename_devuelve_la_copia(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))

        def suelto(wt):
            (wt / "nota.txt").write_text("escrita tarde")

        def preparado(wt):
            (wt / "dato.txt").write_text("preparado")
            self.en(wt, "add", "dato.txt")
            (wt / "dato.txt").write_text("original")

        def abandonado(wt):
            self.en(wt, "commit", "--allow-empty", "-m", "suelto")
            self.en(wt, "checkout", "--detach", wt.name)

        rename = os.rename
        for cambio, motivo in ((suelto, "con-cambios"), (preparado, "con-cambios"),
                               (abandonado, "commit-sin-copia")):
            wt = self.con_archivo(cambio.__name__)

            def tarde(origen, destino):
                if Path(origen) == wt.resolve():
                    cambio(wt)
                rename(origen, destino)

            with patch("archivables.os.rename", tarde):
                saltados = self.pasada()["checkouts_saltados"]
            self.assertTrue(wt.is_dir())
            # La pasada siguiente la encuentra en su sitio, con su índice y su reflog.
            for lista in (saltados, self.pasada()["checkouts_saltados"]):
                self.assertIn({"motivo": motivo, "ruta": str(wt.relative_to(self.estado))}, lista)

    def test_sin_el_registro_de_la_copia_no_la_borra(self):
        wt = self.con_archivo()
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        with patch("git_ops.GitTren.registro_de", return_value=None):
            informe = self.pasada()
        self.assertEqual(informe["checkouts_saltados"][0]["motivo"], "no-verificable")
        self.assertTrue(wt.is_dir())

    def test_una_copia_ocupada_justo_despues_del_rename_vuelve_a_su_sitio(self):
        from archivables import pasada
        wt = self.con_archivo()
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        informe = pasada(ahora=self.ahora, inspeccionar=lambda ruta: ".podando" in ruta.parts)
        self.assertEqual(informe["checkouts"]["ocupado"]["cantidad"], 1)
        self.assertTrue(wt.is_dir())

    def test_retoma_la_cuarentena_de_una_pasada_cortada(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        podando = self.estado / "worktrees/.podando"
        sin_soltar = self.con_archivo("sin soltar")
        with patch("archivables.motivo_para_conservar", Mock(side_effect=(None, OSError))):
            self.pasada()
        self.assertFalse(sin_soltar.exists())
        (cortada,) = (p for p in podando.iterdir() if p.is_dir())
        self.en(cortada, "commit", "--allow-empty", "-m", "sólo en su reflog")
        self.en(cortada, "checkout", "--detach", sin_soltar.name)
        (saltada,) = self.pasada(seco=True)["checkouts_saltados"]
        self.assertEqual(saltada["motivo"], "commit-sin-copia")
        self.assertTrue(cortada.is_dir())
        (saltada,) = self.pasada()["checkouts_saltados"]
        self.assertEqual(self.estado / saltada["ruta"], sin_soltar)

        a_medias = self.con_archivo("a medio borrar")
        with patch("archivables.shutil", Mock(rmtree=Mock(side_effect=OSError))):
            self.pasada()
        (cortada,) = (p for p in podando.iterdir() if p.is_dir())
        (cortada / "dato.txt").unlink()
        (cortada / "nota.txt").write_text("escrita tarde")
        saltados = self.pasada()["checkouts_saltados"]
        self.assertIn({"motivo": "con-cambios", "ruta": "worktrees/.podando/" + cortada.name}, saltados)
        (cortada / "nota.txt").unlink()
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)
        self.assertFalse(cortada.exists() or a_medias.exists())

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

    def cortar_tras_el_rename(self):
        """Pasada cortada con la copia ya movida y sin revisar otra vez. Devuelve la copia."""
        with patch("archivables.motivo_para_conservar", Mock(side_effect=(None, RuntimeError))):
            with self.assertRaises(RuntimeError):
                self.pasada()
        (cortada,) = (p for p in (self.estado / "worktrees/.podando").iterdir() if p.is_dir())
        return cortada

    def sitio(self, cortada):
        almacen = json.loads(cortada.with_name(cortada.name + ".json").read_text())["almacen"]
        return self.estado / "worktrees" / almacen / cortada.name.partition("-")[0]

    def test_un_tick_entre_dos_pasadas_no_suelta_el_registro_de_la_cuarentena(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        for mismo in (False, True):
            self.con_archivo(f"preparado {mismo}")
            cortada = self.cortar_tras_el_rename()
            wt = self.sitio(cortada)
            (cortada / "dato.txt").write_text("sólo en el índice")
            self.en(cortada, "add", "dato.txt")
            (cortada / "dato.txt").write_text("original")
            # Crear cualquier checkout corre `git worktree prune`.
            self.git.worktree(wt.name) if mismo else self.con_archivo("otro")
            saltados = self.pasada()["checkouts_saltados"]
            guardada = cortada if mismo else wt
            self.assertIn({"motivo": "con-cambios", "ruta": str(guardada.relative_to(self.estado))}, saltados)
            self.assertIn("sólo en el índice", subprocess.run(
                ["git", "-C", str(guardada), "diff", "--cached"], capture_output=True, text=True).stdout)
            if not mismo:
                self.en(wt, "reset", "--hard")
        # Sin la segunda revisión, un archivo que falta es un cambio y no un resto.
        self.en(cortada, "reset", "--hard")
        (cortada / "dato.txt").unlink()
        self.git.worktree(wt.name)
        self.assertIn({"motivo": "con-cambios", "ruta": str(cortada.relative_to(self.estado))},
                      self.pasada()["checkouts_saltados"])

    def test_no_toca_la_cuarentena_de_otro_almacen(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        self.con_archivo()
        cortada = self.cortar_tras_el_rename()
        marca = cortada.with_name(cortada.name + ".json")
        marca.write_text(json.dumps({**json.loads(marca.read_text()), "almacen": "otro"}))
        self.assertEqual(self.pasada()["checkouts_saltados"], [])
        self.assertTrue(cortada.is_dir() and marca.is_file())

    def test_una_cuarentena_ilegible_no_se_toma_por_restos(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        wt = self.con_archivo()
        cortada = self.cortar_tras_el_rename()
        (cortada / ".git").write_text("ilegible")
        self.assertEqual(self.pasada()["checkouts"]["dueno-desconocido"]["cantidad"], 1)
        self.assertTrue(wt.is_dir())

    def test_cada_corte_al_mover_deja_la_copia_en_su_sitio(self):
        import archivables
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        wt = self.con_archivo()
        (wt / "nota.txt").write_text("trabajo")
        registro = self.git.registro_de(wt)
        real = archivables.atomico
        for vuelta in (False, True):
            for corte in ("locked", "gitdir"):
                cuenta = {"locked": 0, "gitdir": 0}

                def cortar(ruta, contenido):
                    real(ruta, contenido) if ruta.name == "locked" else None
                    if ruta.name in cuenta:
                        cuenta[ruta.name] += 1
                        if ruta.name == corte and cuenta[corte] == 1 + vuelta:
                            raise RuntimeError
                    real(ruta, contenido)

                with patch("archivables.atomico", cortar), self.assertRaises(RuntimeError), \
                        patch("archivables.motivo_para_conservar", Mock(side_effect=(None, "con-cambios"))):
                    self.pasada()
                self.assertEqual([s["motivo"] for s in self.pasada()["checkouts_saltados"]], ["con-cambios"])
                self.assertTrue(wt.is_dir())
                self.assertTrue(self.git.checkout_registrado(wt, para_poda=True))
                self.assertEqual(self.git.registro_de(wt), registro)
        self.assertFalse(list((self.estado / "worktrees/.podando").iterdir()))

    def test_termina_un_borrado_a_medias_aunque_ya_no_tenga_su_git(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        wt = self.con_archivo()
        registro = self.git.registro_de(wt)
        with patch("archivables.shutil", Mock(rmtree=Mock(side_effect=OSError))):
            self.pasada()
        (cortada,) = (p for p in (self.estado / "worktrees/.podando").iterdir() if p.is_dir())
        (cortada / ".git").unlink()
        (cortada / "dato.txt").unlink()
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)
        self.assertFalse(cortada.exists() or registro.exists())
        self.assertFalse(list(cortada.parent.iterdir()))

    def test_una_marca_anterior_sin_registro_se_conserva_y_se_dice(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        wt = self.con_archivo()
        cortada = self.cortar_tras_el_rename()
        marca = cortada.with_name(cortada.name + ".json")
        almacen = json.loads(marca.read_text())["almacen"]
        marca.write_text(json.dumps(almacen))
        git_file = (cortada / ".git").read_text()
        ajeno = self.escribir(self.raiz / "ajeno/gitdir")
        for apunta in ("ilegible", f"gitdir: {ajeno.parent}"):
            (cortada / ".git").write_text(apunta)
            (saltada,) = self.pasada()["checkouts_saltados"]
            self.assertEqual((saltada["motivo"], self.estado / saltada["ruta"]), ("no-verificable", cortada))
        self.assertEqual([p.name for p in ajeno.parent.iterdir()], ["gitdir"])
        (cortada / ".git").write_text(git_file)
        self.assertEqual(self.pasada()["checkouts"]["borrar"]["cantidad"], 1)
        self.assertFalse(cortada.exists() or wt.exists())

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

    def test_lo_que_solo_guarda_el_registro_conserva_la_copia(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        desmontado, referencia = self.con_archivo("desmontado"), self.con_archivo("referencia")
        self.escribir(self.git.registro_de(desmontado) / "modules/mod/HEAD")
        suelto = self.git.texto("commit-tree", self.git.texto("rev-parse", referencia.name + "^{tree}"),
                                "-m", "suelto", env_extra=self.firma)
        self.en(referencia, "update-ref", "refs/worktree/mio", suelto)
        self.assertEqual({(s["motivo"], Path(s["ruta"]).name) for s in self.pasada()["checkouts_saltados"]},
                         {("commit-sin-copia", p.name) for p in (desmontado, referencia)})
