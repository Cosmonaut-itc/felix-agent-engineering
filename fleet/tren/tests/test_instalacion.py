"""U7: instalación aislada, sin red ni launchctl real."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[1]
PROYECTO = RAIZ.parents[1]
spec = importlib.util.spec_from_file_location("instalar_tren_u7", RAIZ / "instalar.py")
instalador = importlib.util.module_from_spec(spec)
spec.loader.exec_module(instalador)
REPO = "example/project"


class InstalacionTests(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(tempfile.mkdtemp(prefix="pao-tren-u7-"))
        self.addCleanup(shutil.rmtree, self.raiz)
        self.home = self.raiz / "home con espacios & acentos á"
        self.bin = self.home / ".local/bin"
        self.bin.mkdir(parents=True)
        self.cli = self.bin / "pao-tren"
        self.cli.symlink_to(RAIZ / "pao-tren")
        self.falsos = self.raiz / "herramientas con espacios"
        self.falsos.mkdir()
        self.calls = self.raiz / "llamadas.jsonl"
        self.carga = self.raiz / "cargado"
        self.carga.write_text("no")
        for nombre in ("gh", "git"):
            ruta = self.falsos / nombre
            ruta.write_text("#!/bin/sh\nexit 0\n")
            ruta.chmod(0o755)
        launchctl = self.falsos / "launchctl"
        launchctl.write_text("#!" + sys.executable + "\n" + '''import json, os, sys
from pathlib import Path
with Path(os.environ["LAUNCHCTL_CALLS"]).open("a") as salida:
    salida.write(json.dumps(sys.argv[1:]) + "\\n")
estado = Path(os.environ["LAUNCHCTL_STATE"])
accion = sys.argv[1]
if accion == "print":
    sys.exit(0 if estado.read_text() == "sí" else 3)
if accion == "bootout":
    if os.environ.get("LAUNCHCTL_FAIL_BOOTOUT"):
        sys.exit(5)
    estado.write_text("no")
elif accion == "bootstrap":
    estado.write_text("sí")
else:
    sys.exit(2)
''')
        launchctl.chmod(0o755)
        self.variables = {
            "HOME": str(self.home),
            "XDG_STATE_HOME": str(self.raiz / "state"),
            "XDG_CONFIG_HOME": str(self.raiz / "config"),
            "XDG_DATA_HOME": str(self.raiz / "data"),
            "XDG_CACHE_HOME": str(self.raiz / "cache"),
            "PATH": str(self.falsos) + os.pathsep + os.environ["PATH"],
            "LAUNCHCTL_CALLS": str(self.calls), "LAUNCHCTL_STATE": str(self.carga),
        }
        self.env = patch.dict(os.environ, self.variables)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.plist = self.home / "Library/LaunchAgents" / (instalador.etiqueta(REPO) + ".plist")

    def ejecutar(self, *opciones):
        salida = io.StringIO()
        with redirect_stdout(salida):
            self.assertEqual(instalador.main(["--repo", REPO, *opciones]), 0)
        return salida.getvalue()

    def llamadas(self):
        return [json.loads(s) for s in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def test_plist_sombra_logs_y_path_sin_carga_implicita(self):
        salida = self.ejecutar()
        unidad = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(unidad["Label"], self.plist.stem)
        self.assertEqual(unidad["StartInterval"], 120)
        self.assertIs(unidad["RunAtLoad"], True)
        self.assertEqual(unidad["ProgramArguments"],
                         [str(self.cli), "tick", "--repo", REPO, "--seco"])
        self.assertNotIn("KeepAlive", unidad)
        variables = unidad["EnvironmentVariables"]
        for nombre, valor in self.variables.items():
            if nombre == "HOME" or nombre.startswith("XDG_"):
                self.assertEqual(variables[nombre], valor)
        for nombre in ("python3", "gh", "git"):
            self.assertIsNotNone(shutil.which(nombre, path=variables["PATH"]))
        for nombre in ("gh", "git"):
            self.assertEqual(shutil.which(nombre, path=variables["PATH"]), str(self.falsos / nombre))
        self.assertIn("/usr/bin", variables["PATH"].split(os.pathsep))
        logs = Path(self.variables["XDG_STATE_HOME"]) / "pao-tren/launchd" / self.plist.stem
        self.assertEqual(unidad["StandardOutPath"], str(logs / "stdout.log"))
        self.assertEqual(unidad["StandardErrorPath"], str(logs / "stderr.log"))
        self.assertTrue(logs.is_dir())
        self.assertIn("launchctl bootstrap gui/" + str(os.getuid()), salida)
        self.assertIn(str(self.plist), salida)
        self.assertEqual(self.llamadas(), [])

    def test_activo_quita_seco_respalda_y_vuelve_a_sombra(self):
        self.ejecutar("--cargar")
        sombra = self.plist.read_bytes()
        self.ejecutar("--activo", "--cargar")
        unidad = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(unidad["ProgramArguments"], [str(self.cli), "tick", "--repo", REPO])
        self.assertEqual([p.read_bytes() for p in self.plist.parent.glob("*.bak-*")], [sombra])
        self.assertEqual([c[0] for c in self.llamadas() if c[0] != "print"],
                         ["bootstrap", "bootout", "bootstrap"])
        self.ejecutar("--cargar")
        self.assertEqual(self.plist.read_bytes(), sombra)
        with redirect_stdout(io.StringIO()), patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as salida:
                instalador.main(["--repo", REPO, "--activo", "--retirar"])
        self.assertEqual(salida.exception.code, 2)
        self.assertTrue(self.plist.is_file())

    def test_identica_no_reescribe_y_distinta_respalda_antes(self):
        self.ejecutar()
        anterior = self.plist.read_bytes()
        estado = self.plist.stat()
        self.ejecutar()
        self.assertEqual(self.plist.read_bytes(), anterior)
        self.assertEqual(self.plist.stat().st_ino, estado.st_ino)
        self.assertEqual(self.plist.stat().st_mtime_ns, estado.st_mtime_ns)
        self.assertEqual(list(self.plist.parent.glob("*.bak-*")), [])
        unidad = plistlib.loads(anterior)
        unidad["StartInterval"] = 999
        distinto = plistlib.dumps(unidad)
        self.plist.write_bytes(distinto)
        atomico = instalador.atomico

        def comprobar_respaldo(ruta, contenido):
            self.assertEqual(ruta.read_bytes(), distinto)
            respaldos = list(ruta.parent.glob(ruta.name + ".bak-*"))
            self.assertEqual([p.read_bytes() for p in respaldos], [distinto])
            return atomico(ruta, contenido)

        with patch.object(instalador, "atomico", side_effect=comprobar_respaldo):
            self.ejecutar()
        self.assertEqual(self.plist.read_bytes(), anterior)
        self.assertEqual(list(self.plist.parent.glob("*.tmp")), [])

    def test_fallo_de_reemplazo_conserva_anterior_y_respaldo(self):
        self.ejecutar()
        anterior = self.plist.read_bytes() + b"\n"
        self.plist.write_bytes(anterior)
        with patch.object(instalador, "atomico", side_effect=OSError("fallo simulado")):
            with self.assertRaises(OSError):
                instalador.instalar(REPO)
        self.assertEqual(self.plist.read_bytes(), anterior)
        self.assertEqual([p.read_bytes() for p in self.plist.parent.glob("*.bak-*")], [anterior])

    def test_cargar_es_explicito_y_aplica_cambios_preparados(self):
        self.ejecutar("--cargar")
        bootstrap = [c for c in self.llamadas() if c[0] == "bootstrap"]
        self.assertEqual(bootstrap, [["bootstrap", "gui/" + str(os.getuid()), str(self.plist)]])
        self.plist.write_bytes(self.plist.read_bytes() + b"\n")
        self.ejecutar()
        self.ejecutar("--cargar")
        self.assertEqual([c[0] for c in self.llamadas() if c[0] != "print"],
                         ["bootstrap", "bootout", "bootstrap"])

    def test_retirar_no_borra_plist_logs_ledger_ni_respaldos(self):
        self.ejecutar("--cargar")
        contenido = self.plist.read_bytes()
        unidad = plistlib.loads(contenido)
        log = Path(unidad["StandardOutPath"])
        log.write_text("salida previa\n")
        ledger = Path(self.variables["XDG_STATE_HOME"]) / "pao-tren/ledger.sqlite3"
        ledger.write_bytes(b"ledger previo")
        respaldo = self.plist.with_name(self.plist.name + ".bak-previo")
        respaldo.write_bytes(b"plist previo")
        # Retirar no necesita python3 en PATH ni consultar las dependencias del tick.
        with patch.dict(os.environ, PATH=str(self.falsos)):
            self.ejecutar("--retirar")
        self.assertFalse(self.plist.exists())
        retirados = list(self.plist.parent.glob(self.plist.name + ".retirado-*"))
        self.assertEqual([p.read_bytes() for p in retirados], [contenido])
        self.assertEqual(log.read_text(), "salida previa\n")
        self.assertEqual(ledger.read_bytes(), b"ledger previo")
        self.assertEqual(respaldo.read_bytes(), b"plist previo")
        self.assertTrue(self.cli.is_symlink())
        self.ejecutar("--retirar")
        self.assertEqual(list(self.plist.parent.glob(self.plist.name + ".retirado-*")), retirados)
        self.assertEqual(len([c for c in self.llamadas() if c[0] == "bootout"]), 1)

    def test_bootout_fallido_conserva_plist(self):
        self.ejecutar("--cargar")
        contenido = self.plist.read_bytes()
        with patch.dict(os.environ, LAUNCHCTL_FAIL_BOOTOUT="1"):
            with self.assertRaises(subprocess.CalledProcessError):
                instalador.instalar(REPO, retirar=True)
        self.assertEqual(self.plist.read_bytes(), contenido)
        self.assertEqual(list(self.plist.parent.glob("*.retirado-*")), [])

    def test_repos_aislados(self):
        self.ejecutar()
        with redirect_stdout(io.StringIO()):
            instalador.main(["--repo", "other/project"])
        self.assertEqual(len(list(self.plist.parent.glob("*.plist"))), 2)
        self.assertNotEqual(instalador.etiqueta("a.b/c"), instalador.etiqueta("a/b.c"))
        self.ejecutar("--retirar")
        otro = self.plist.with_name(instalador.etiqueta("other/project") + ".plist")
        self.assertTrue(otro.is_file())

    def test_symlink_del_manifiesto_resuelve_modulos_con_python_aislado(self):
        fila = "file fleet/tren/pao-tren ~/.local/bin/pao-tren"
        self.assertIn(fila, (PROYECTO / "manifest").read_text().splitlines())
        # Un HOME nuevo permite probar la instalación file real sin tocar otras entradas.
        nuevo_home = self.raiz / "otro-home"
        nuevo_home.mkdir()
        manifiesto = self.raiz / "manifest"
        manifiesto.write_text(fila + "\n")
        env = dict(os.environ, HOME=str(nuevo_home), PAO_MANIFEST=str(manifiesto),
                   PATH=self.variables["PATH"].split(os.pathsep, 1)[1])
        resultado = subprocess.run([str(PROYECTO / "bin/pao"), "sync", "--no-plugins", "--no-schedule"],
                                   env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        enlace = nuevo_home / ".local/bin/pao-tren"
        self.assertTrue(enlace.is_symlink())
        self.assertEqual(enlace.resolve(), RAIZ / "pao-tren")
        inscritos = self.raiz / "config/pao-tren/inscritos"
        inscritos.parent.mkdir(parents=True, exist_ok=True)
        inscritos.write_text(REPO + "\n")
        for flags in ([], ["-I"]):
            resultado = subprocess.run([sys.executable, *flags, str(enlace), "estado", "--repo", REPO],
                                       cwd=self.raiz, env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(resultado.returncode, 0, resultado.stderr)
            self.assertIn("estado", json.loads(resultado.stdout))

    def test_defaults_xdg_y_dependencias_ausentes(self):
        with patch.dict(os.environ, {k: "" for k in self.variables if k.startswith("XDG_")}):
            unidad = instalador.renderizar(REPO, self.home)
        self.assertEqual(unidad["EnvironmentVariables"]["XDG_STATE_HOME"],
                         str(self.home / ".local/state"))
        with patch.dict(os.environ, PATH=""):
            with self.assertRaisesRegex(ValueError, "falta en PATH"):
                instalador.renderizar(REPO, self.home)
        with patch.dict(os.environ, XDG_STATE_HOME="relativo"):
            with self.assertRaisesRegex(ValueError, "debe ser absoluto"):
                instalador.renderizar(REPO, self.home)


    def test_activo_con_vigia_instala_y_retira_los_dos_agentes(self):
        dominio = "gui/" + str(os.getuid())
        vigia = self.plist.with_name(self.plist.stem + ".vigia.plist")
        ordenes = []
        cargados = set()

        def launchctl(argv, *, comprobar=True):
            ordenes.append(argv)
            _, accion, destino, *rutas = argv
            if accion == "print":
                return subprocess.CompletedProcess(argv, 0 if destino in cargados else 3)
            if accion == "bootstrap":
                cargados.add(destino + "/" + Path(rutas[0]).stem)
            else:
                self.assertEqual(accion, "bootout")
                cargados.remove(destino)
            return subprocess.CompletedProcess(argv, 0)

        with patch.object(instalador, "ejecutar", side_effect=launchctl):
            self.ejecutar("--activo", "--vigia", "--cargar")
            tick = plistlib.loads(self.plist.read_bytes())
            self.assertEqual(tick["ProgramArguments"], [str(self.cli), "tick", "--repo", REPO])
            logs = Path(tick["StandardOutPath"]).parent.with_name(vigia.stem)
            self.assertTrue(logs.is_dir())
            self.assertEqual(plistlib.loads(vigia.read_bytes()), {
                "Label": vigia.stem,
                "ProgramArguments": [str(self.cli), "vigia", "--repo", REPO],
                "StartInterval": 20, "RunAtLoad": False,
                "EnvironmentVariables": tick["EnvironmentVariables"],
                "StandardOutPath": str(logs / "stdout.log"),
                "StandardErrorPath": str(logs / "stderr.log"),
            })
            self.assertEqual([o for o in ordenes if o[1] == "bootstrap"], [
                ["launchctl", "bootstrap", dominio, str(self.plist)],
                ["launchctl", "bootstrap", dominio, str(vigia)],
            ])
            original = vigia.read_bytes()
            anterior = original + b"\n"
            vigia.write_bytes(anterior)
            self.ejecutar("--activo", "--vigia")
            self.assertEqual(vigia.read_bytes(), original)
            self.assertEqual([p.read_bytes() for p in vigia.parent.glob(vigia.name + ".bak-*")],
                             [anterior])
            self.ejecutar("--retirar")
        self.assertEqual(cargados, set())
        self.assertEqual(list(vigia.parent.glob("*.plist")), [])
        for ruta, contenido in ((self.plist, plistlib.dumps(tick)), (vigia, original)):
            self.assertEqual([p.read_bytes() for p in ruta.parent.glob(ruta.name + ".retirado-*")],
                             [contenido])

    def test_sin_vigia_conserva_archivos_comandos_y_salida_de_la_base(self):
        import shlex

        salida = self.ejecutar("--activo", "--cargar")
        dominio = "gui/" + str(os.getuid())
        estado = Path(self.variables["XDG_STATE_HOME"]) / "pao-tren"
        logs = estado / "launchd" / self.plist.stem
        bootstrap = ["bootstrap", dominio, str(self.plist)]
        self.assertEqual(self.llamadas(), [["print", dominio + "/" + self.plist.stem], bootstrap])
        self.assertEqual(salida, "plist: " + str(self.plist) + "\n" +
                         shlex.join(["launchctl", *bootstrap]) + "\n")
        self.assertEqual(list(self.plist.parent.iterdir()), [self.plist])
        self.assertEqual(set(estado.rglob("*")), {
            logs.parent, logs, estado / (self.plist.stem + ".instalacion.lock"),
        })
        unidad_base = {
            "Label": self.plist.stem,
            "ProgramArguments": [str(self.cli), "tick", "--repo", REPO],
            "StartInterval": 120, "RunAtLoad": True,
            "EnvironmentVariables": instalador.entorno(self.home),
            "StandardOutPath": str(logs / "stdout.log"),
            "StandardErrorPath": str(logs / "stderr.log"),
        }
        self.assertEqual(self.plist.read_bytes(), plistlib.dumps(unidad_base))

    def test_resumen_instala_una_unidad_diaria_y_se_retira_con_su_opcion(self):
        resumen = self.plist.with_name("local.pao.tren.resumen.plist")
        self.ejecutar("--activo", "--resumen")
        tick = plistlib.loads(self.plist.read_bytes())
        logs = Path(tick["StandardOutPath"]).parent.with_name(resumen.stem)
        self.assertEqual(plistlib.loads(resumen.read_bytes()), {
            "Label": resumen.stem,
            "ProgramArguments": [str(self.cli), "resumen", "--dia", "ayer", "--escribir"],
            "StartCalendarInterval": {"Hour": 6, "Minute": 10}, "RunAtLoad": True,
            "EnvironmentVariables": tick["EnvironmentVariables"],
            "StandardOutPath": str(logs / "stdout.log"),
            "StandardErrorPath": str(logs / "stderr.log"),
        })
        original = resumen.read_bytes()
        self.ejecutar("--activo", "--resumen")
        self.assertEqual(resumen.read_bytes(), original)
        self.assertEqual(list(resumen.parent.glob(resumen.name + ".bak-*")), [])
        self.ejecutar("--retirar")
        self.assertTrue(resumen.exists())
        self.ejecutar("--retirar", "--resumen")
        self.assertFalse(resumen.exists())
        self.assertEqual([p.read_bytes() for p in resumen.parent.glob(resumen.name + ".retirado-*")],
                         [original])

    def falso_claude(self):
        ruta = self.falsos / "claude"
        ruta.write_text("#!/bin/sh\nexit 0\n")
        ruta.chmod(0o755)

    def test_guardia_exige_claude_en_el_path_de_la_unidad(self):
        real = shutil.which

        def sin_claude(nombre, path=None):
            return None if nombre == "claude" else real(nombre, path=path)

        salida = io.StringIO()
        with patch.object(instalador.shutil, "which", side_effect=sin_claude), patch("sys.stderr", salida), \
                self.assertRaises(SystemExit) as error:
            instalador.main(["--guardia", "--cargar"])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("falta claude en el PATH de la unidad", salida.getvalue())
        self.assertFalse(self.plist.parent.exists())
        self.assertEqual(self.llamadas(), [])

    def test_guardia_instala_una_unidad_sin_repo_y_la_retira_sin_borrar(self):
        self.falso_claude()
        etiqueta = "local.pao.tren.guardia"
        ruta = self.home / "Library/LaunchAgents" / (etiqueta + ".plist")
        dominio = "gui/" + str(os.getuid())
        salida = io.StringIO()
        with redirect_stdout(salida):
            self.assertEqual(instalador.main(["--guardia", "--cargar"]), 0)
        logs = Path(self.variables["XDG_STATE_HOME"]) / "pao-tren/launchd" / etiqueta
        self.assertEqual(plistlib.loads(ruta.read_bytes()), {
            "Label": etiqueta, "ProgramArguments": [str(self.cli), "guardia"],
            "StartInterval": 300, "RunAtLoad": False,
            "EnvironmentVariables": instalador.entorno(self.home),
            "StandardOutPath": str(logs / "stdout.log"),
            "StandardErrorPath": str(logs / "stderr.log"),
        })
        self.assertTrue(logs.is_dir())
        self.assertEqual(self.llamadas(), [["print", dominio + "/" + etiqueta],
                                           ["bootstrap", dominio, str(ruta)]])
        original = ruta.read_bytes()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(instalador.main(["--guardia", "--retirar"]), 0)
        self.assertFalse(ruta.exists())
        self.assertEqual([p.read_bytes() for p in ruta.parent.glob(ruta.name + ".retirado-*")], [original])
        self.assertEqual(self.llamadas()[-1], ["bootout", dominio + "/" + etiqueta])

    def test_guardia_no_se_combina_con_un_repo_y_el_repo_sigue_siendo_obligatorio(self):
        todas = "--guardia no se combina con --repo, --activo, --vigia, --resumen ni --ventanas"
        for argv, mensaje in ((["--guardia", "--repo", REPO], todas),
                              (["--guardia", "--activo"], todas), (["--guardia", "--vigia"], todas),
                              (["--guardia", "--resumen"], todas), (["--guardia", "--ventanas"], todas),
                              ([], "--repo es obligatorio sin --guardia, --ventanas, --archivables ni --gancho")):
            salida = io.StringIO()
            with patch("sys.stderr", salida), self.assertRaises(SystemExit) as error:
                instalador.main(argv)
            self.assertEqual(error.exception.code, 2)
            self.assertIn(mensaje, salida.getvalue())
        self.assertFalse(self.plist.parent.exists())
        self.assertEqual(self.llamadas(), [])

    def test_ventanas_instala_un_agente_comun_y_lo_retira_sin_borrarlo(self):
        ruta = self.home / "Library/LaunchAgents/local.pao.tren.ventanas.plist"
        dominio = "gui/" + str(os.getuid())

        def correr(*opciones):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(instalador.main(list(opciones)), 0)

        correr("--ventanas")
        self.assertEqual(self.llamadas(), [])
        correr("--ventanas", "--cargar")
        logs = Path(self.variables["XDG_STATE_HOME"]) / "pao-tren/launchd/local.pao.tren.ventanas"
        unidad = {
            "Label": "local.pao.tren.ventanas",
            "ProgramArguments": [str(self.cli), "ventanas"],
            "StartInterval": 120, "RunAtLoad": True,
            "EnvironmentVariables": instalador.entorno(self.home),
            "StandardOutPath": str(logs / "stdout.log"),
            "StandardErrorPath": str(logs / "stderr.log"),
        }
        self.assertEqual(plistlib.loads(ruta.read_bytes()), unidad)
        self.assertTrue(logs.is_dir())
        self.assertEqual([c for c in self.llamadas() if c[0] != "print"], [["bootstrap", dominio, str(ruta)]])
        self.assertEqual(self.plist.exists(), False)
        correr("--ventanas", "--retirar")
        self.assertEqual([c[0] for c in self.llamadas() if c[0] != "print"], ["bootstrap", "bootout"])
        self.assertFalse(ruta.exists())
        self.assertEqual([plistlib.loads(p.read_bytes()) for p in ruta.parent.glob(ruta.name + ".retirado-*")], [unidad])

    def test_ventanas_no_se_combina_y_sin_ella_repo_es_obligatorio(self):
        for opciones in (["--ventanas", "--repo", REPO], ["--ventanas", "--activo"], ["--ventanas", "--vigia"], ["--ventanas", "--resumen"], []):
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as error:
                instalador.main(opciones)
            self.assertEqual(error.exception.code, 2, opciones)
        self.assertEqual(self.llamadas(), [])
        self.assertFalse(self.plist.parent.exists())

    def test_vigia_exige_activo(self):
        salida = io.StringIO()
        with patch("sys.stderr", salida), self.assertRaises(SystemExit) as error:
            instalador.main(["--repo", REPO, "--vigia"])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("--vigia requiere --activo", salida.getvalue())
        self.assertFalse(self.plist.parent.exists())
        self.assertEqual(self.llamadas(), [])


if __name__ == "__main__":
    unittest.main()
