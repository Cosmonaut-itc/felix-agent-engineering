"""El nombre del repositorio que llega por la CLI se iguala al inscrito o se rechaza."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

PAO_TREN = Path(__file__).resolve().parents[1] / "pao-tren"


class NombreRepoTests(unittest.TestCase):
    def setUp(self):
        temporal = TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name)
        self.inscritos = self.raiz / "config/pao-tren/inscritos"
        self.inscritos.parent.mkdir(parents=True)
        self.inscritos.write_text("Dueno/Proyecto\n")

    def cli(self, *args):
        r = subprocess.run([sys.executable, str(PAO_TREN), *args], capture_output=True, text=True,
                           env={**os.environ, "HOME": str(self.raiz), "XDG_CONFIG_HOME": str(self.raiz / "config"),
                                "XDG_STATE_HOME": str(self.raiz / "estado")})
        return r.returncode, json.loads(r.stdout or r.stderr)

    def entregar(self, repo):
        return self.cli("entregar", "--repo", repo, "--pr", "7", "--head", "a" * 40,
                        "--apto", "https://ejemplo.test/apto", "--dirigida", "https://ejemplo.test/dirigida")

    def entregas(self, repo):
        codigo, salida = self.cli("estado", "--repo", repo)
        self.assertEqual(codigo, 0, salida)
        return [(e["entrega"]["repo"], e["entrega"]["pr"]) for e in salida["estado"]["entradas"]]

    def test_otra_capitalizacion_llega_a_la_fila_del_repo_inscrito(self):
        self.assertEqual(self.entregar("dueno/proyecto")[0], 0)
        self.assertEqual(self.entregas("Dueno/Proyecto"), [("Dueno/Proyecto", 7)])
        self.assertEqual(self.entregas("DUENO/proyecto"), [("Dueno/Proyecto", 7)])

    def test_repo_sin_inscribir_se_rechaza_con_su_nombre(self):
        for salida in (self.entregar("dueno/proyectos"), self.cli("estado", "--repo", "dueno/proyectos")):
            self.assertEqual(salida[0], 2)
            self.assertIn("dueno/proyectos no está inscrito", salida[1]["error"])

    def test_repo_retirado_del_registro_conserva_su_historia_legible(self):
        self.entregar("Dueno/Proyecto")
        self.inscritos.write_text("")
        self.assertEqual(self.entregas("Dueno/Proyecto"), [("Dueno/Proyecto", 7)])

    def test_registro_ilegible_da_el_error_json_sin_su_ruta(self):
        for contenido, clase in ((b"\xff\n", "UnicodeDecodeError"), (None, "IsADirectoryError")):
            self.inscritos.unlink()
            self.inscritos.mkdir() if contenido is None else self.inscritos.write_bytes(contenido)
            for codigo, salida in (self.entregar("Dueno/Proyecto"), self.cli("estado", "--repo", "Dueno/Proyecto")):
                self.assertEqual(codigo, 2)
                self.assertEqual(salida, {"clase": clase, "error": "entrada u observación inválida"})


if __name__ == "__main__":
    unittest.main()
