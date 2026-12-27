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
        self.assertEqual(len(list(podando.iterdir())), 2)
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

    def test_la_cuarentena_con_trabajo_se_conserva_y_la_cortada_se_termina(self):
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        for nombre in ("con trabajo", "a medio borrar"):
            self.con_archivo(nombre)
        with patch("archivables.shutil", Mock(rmtree=Mock(side_effect=OSError))):
            self.pasada()
        # Al fallar el primer borrado, las dos ya estaban en cuarentena.
        una, otra = (p for p in (self.estado / "worktrees/.podando").iterdir() if p.is_dir())
        (una / "nota.txt").write_text("escrita tarde")
        (otra / "dato.txt").unlink()
        (otra / ".git").unlink()
        for seco in (True, False, False):
            informe = self.pasada(seco=seco)
            self.assertEqual(informe["checkouts_saltados"], [
                {"motivo": "con-cambios", "ruta": "worktrees/.podando/" + una.name}])
        self.assertEqual((una / "nota.txt").read_text(), "escrita tarde")
        self.assertFalse(otra.exists())

    def test_un_cambio_justo_antes_del_rename_se_conserva(self):
        wt = self.con_archivo()
        self.lotes(Tren("viejo", (), Terminal("ABORTADO")))
        rename = os.rename

        def tarde(origen, destino):
            if Path(origen).name == wt.name:
                (wt / "nota.txt").write_text("escrita tarde")
            rename(origen, destino)

        with patch("archivables.os.rename", tarde):
            (saltada,) = self.pasada()["checkouts_saltados"]
        self.assertEqual((self.estado / saltada["ruta"] / "nota.txt").read_text(), "escrita tarde")
