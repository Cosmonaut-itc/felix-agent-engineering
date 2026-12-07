"""instalar-paquete.sh contra un checkout y un estado temporales, con launchctl y gh falsos."""
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import unittest

from test_tren import Aislado, REPO

RAIZ = Path(__file__).resolve().parents[1]
SCRIPT = RAIZ / "instalar-paquete.sh"
GIT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


class InstalarPaqueteTests(Aislado):
    def setUp(self):
        super().setUp()
        self.ledger()
        config = self.home / ".config/pao-tren"
        config.mkdir(parents=True)
        (config / "inscritos").write_text(f"{REPO} activo\nexample/sombra sombra\n", encoding="utf-8")
        self.estado = self.raiz / "state/pao-tren"
        (self.estado / "config.json").write_text("{}", encoding="utf-8")
        self.checkout = self.raiz / "checkout"
        shutil.copytree(RAIZ, self.checkout / "fleet/tren", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        # Como el repo real: el pao-tren que corre dentro del candado deja __pycache__.
        (self.checkout / ".gitignore").write_text("__pycache__/\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a")
        self.antes = self.git("rev-parse", "HEAD")
        (self.checkout / "marca.txt").write_text("paquete\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "b")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "--detach", self.antes)
        bin_ = self.home / ".local/bin"
        bin_.mkdir(parents=True)
        (bin_ / "pao-tren").symlink_to(self.checkout / "fleet/tren/pao-tren")
        self.falsos = self.raiz / "falsos"
        self.falsos.mkdir()
        self.llamadas = self.raiz / "llamadas"
        self.escribir("launchctl", f'#!/bin/sh\necho "$@" >> "{self.llamadas}"\n'
                      '[ "$1" = print ] && exit 3\nexit 0\n')
        self.ci = self.raiz / "ci"
        self.cabeza = self.raiz / "cabeza"
        self.cabeza.write_text(self.sha)
        self.ci.write_text("0")
        self.escribir("gh", f'#!/bin/sh\nif [ "$2" = view ]; then cat "{self.cabeza}"; exit 0; fi\n'
                      f'if [ "$2" = checks ]; then exit "$(cat "{self.ci}")"; fi\nexit 0\n')
        self.espera = self.raiz / "espera"
        self.espera.mkdir()
        self.ps = self.raiz / "ps"
        self.ps.write_text("")
        self.escribir("ps-falso", f'#!/bin/sh\ncat "{self.ps}"\n')
        self.entorno = {**os.environ, **GIT,
                        "PATH": f"{self.falsos}{os.pathsep}{os.environ['PATH']}",
                        "XDG_CONFIG_HOME": str(self.home / ".config"),
                        "PAO_TREN_CHECKOUT": str(self.checkout),
                        "PAO_TREN_ESPERA_POOL": str(self.espera),
                        "PAO_TREN_PS": str(self.falsos / "ps-falso"),
                        "PAO_TREN_PLAZO_HUECO_S": "2", "PAO_TREN_PLAZO_CI_S": "2",
                        "PAO_TREN_SONDEO_S": "1"}

    def escribir(self, nombre, contenido):
        ruta = self.falsos / nombre
        ruta.write_text(contenido)
        ruta.chmod(0o755)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.checkout), *args], check=True, env={**os.environ, **GIT},
                              capture_output=True, text=True).stdout.strip()

    def instalar(self, *args, sha=None):
        return subprocess.run(["bash", str(SCRIPT), sha or self.sha, *args], env=self.entorno,
                              capture_output=True, text=True, timeout=60)

    def head(self):
        return self.git("rev-parse", "HEAD")

    def test_instala_el_sha_y_deja_tick_vigia_y_resumen_cargados(self):
        salida = self.instalar()
        self.assertEqual(salida.returncode, 0, salida.stdout + salida.stderr)
        self.assertRegex(salida.stdout.splitlines()[-1], rf"^INSTALADO tren={self.sha} antes={self.antes} a \d{{4}}-")
        self.assertEqual(self.head(), self.sha)
        respaldos = list(self.estado.glob("config.json.bak-*"))
        self.assertEqual([r.name[-7:] for r in respaldos], [self.sha[:7]])
        agentes = self.home / "Library/LaunchAgents"
        resumen = plistlib.loads((agentes / "local.pao.tren.resumen.plist").read_bytes())
        self.assertEqual(resumen["ProgramArguments"][1:], ["resumen", "--dia", "ayer", "--escribir"])
        archivables = plistlib.loads((agentes / "local.pao.tren.archivables.plist").read_bytes())
        self.assertEqual(archivables["ProgramArguments"][1:], ["archivables"])
        self.assertEqual(archivables["StartInterval"], 3600)
        self.assertNotIn("RunAtLoad", archivables)
        self.assertEqual(len(list(agentes.glob("*.vigia.plist"))), 1)
        cargas = [l for l in self.llamadas.read_text().splitlines() if l.startswith("bootstrap")]
        self.assertEqual(len(cargas), 4)
        # El repo en sombra no se instala.
        self.assertEqual(len(list(agentes.glob("*.plist"))), 4)

    def test_sin_hueco_sale_con_75_sin_tocar_el_checkout(self):
        (self.espera / "reserva").write_text("x")
        salida = self.instalar()
        self.assertEqual(salida.returncode, 75, salida.stdout + salida.stderr)
        self.assertEqual(self.head(), self.antes)
        self.assertFalse(self.llamadas.exists())

    def test_coordinador_de_jale_vivo_cuenta_como_sin_hueco(self):
        self.ps.write_text("123 python3 /x/ejecucion_jale.py --lote\n")
        self.assertEqual(self.instalar().returncode, 75)
        self.assertEqual(self.head(), self.antes)

    def test_candado_ocupado_sale_con_75(self):
        import fcntl
        with (self.estado / "programa.lock").open("a") as candado:
            fcntl.flock(candado, fcntl.LOCK_SH)
            salida = self.instalar()
        self.assertEqual(salida.returncode, 75, salida.stdout + salida.stderr)
        self.assertEqual(self.head(), self.antes)

    def test_espera_ci_verde_instala(self):
        self.assertEqual(self.instalar("--esperar-ci", "7").returncode, 0)
        self.assertEqual(self.head(), self.sha)

    def test_ci_rojo_no_instala(self):
        self.ci.write_text("1")
        salida = self.instalar("--esperar-ci", "7")
        self.assertEqual(salida.returncode, 1, salida.stdout + salida.stderr)
        self.assertEqual(self.head(), self.antes)

    def test_ci_pendiente_al_vencer_el_plazo_sale_con_75(self):
        self.ci.write_text("8")
        self.assertEqual(self.instalar("--esperar-ci", "7").returncode, 75)
        self.assertEqual(self.head(), self.antes)

    def test_pr_con_otro_head_no_instala(self):
        self.cabeza.write_text("f" * 40)
        self.assertEqual(self.instalar("--esperar-ci", "7").returncode, 1)
        self.assertEqual(self.head(), self.antes)

    def test_comprobaciones_previas_salen_con_2(self):
        (self.checkout / "sucio.txt").write_text("x")
        self.assertEqual(self.instalar().returncode, 2)
        (self.checkout / "sucio.txt").unlink()
        self.assertEqual(self.instalar(sha="e" * 40).returncode, 2)
        self.assertEqual(self.instalar("--repo", "example/sombra").returncode, 2)
        self.assertEqual(self.instalar(sha="corto").returncode, 2)
        self.git("checkout", "-q", "--detach", self.sha)
        # HEAD ya está en el SHA: es ancestro de sí mismo y se reinstala sin error.
        self.assertEqual(self.instalar().returncode, 0)
        self.assertEqual(self.instalar(sha=self.antes).returncode, 2)

    def test_inscripcion_dudosa_no_se_instala_como_activa(self):
        (self.home / ".config/pao-tren/inscritos").write_text(
            f"{REPO} activo\nexample/dudoso sombra\nexample/dudoso\n", encoding="utf-8")
        self.assertEqual(self.instalar("--repo", "example/dudoso").returncode, 2)
        self.assertEqual(self.head(), self.antes)
        self.assertEqual(self.instalar().returncode, 0)
        agentes = self.home / "Library/LaunchAgents"
        self.assertEqual(len(list(agentes.glob("*.plist"))), 3)

    def test_otro_paquete_instalado_durante_la_espera_no_se_deshace(self):
        # Un paquete más nuevo llega mientras este espera: la primera consulta del hueco lo instala.
        self.git("checkout", "-q", "--detach", self.sha)
        (self.checkout / "marca.txt").write_text("otro paquete\n")
        self.git("commit", "-q", "-am", "c")
        nuevo = self.head()
        self.git("checkout", "-q", "--detach", self.antes)
        marca = self.raiz / "movido"
        self.escribir("ps-falso", f'#!/bin/sh\n[ -e "{marca}" ] || {{ touch "{marca}"; '
                      f'git -C "{self.checkout}" checkout -q --detach {nuevo}; }}\n')
        salida = self.instalar()
        self.assertEqual(salida.returncode, 2, salida.stdout + salida.stderr)
        self.assertEqual(self.head(), nuevo)
        self.assertFalse(list(self.estado.glob("config.json.bak-*")))

    def test_fallo_tras_el_checkout_sale_con_3_y_dice_que_falto(self):
        self.escribir("launchctl", f'#!/bin/sh\necho "$@" >> "{self.llamadas}"\n'
                      '[ "$1" = print ] && exit 3\n[ "$1" = bootstrap ] && exit 5\nexit 0\n')
        salida = self.instalar()
        self.assertEqual(salida.returncode, 3, salida.stdout + salida.stderr)
        self.assertIn(f"ANTES tren={self.antes}", salida.stdout)
        self.assertIn(f"A_MEDIAS tren={self.sha} antes={self.antes} paso=instalar faltan={REPO}",
                      salida.stderr)
        self.assertEqual(self.head(), self.sha)


if __name__ == "__main__":
    unittest.main()
