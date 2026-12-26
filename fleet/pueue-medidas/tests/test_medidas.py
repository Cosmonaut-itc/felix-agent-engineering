import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import medidas

AHORA = datetime(2026, 12, 24, 8, 42, 5, tzinfo=timezone.utc)
PAGINAS_POR_MIB = 2**20 // os.sysconf("SC_PAGE_SIZE")
CORRIDA = "/usr/bin/python3 /home/u/remote-run/runs/20261224-000000-aaaaaa/pueue.py exec"
JALE = "exec bash /home/u/.local/state/jale/pueue/job-AbCd1234/task.sh"


class Desk(unittest.TestCase):
    """Un /proc y un `pueue` de mentira; `main` corre completo contra ellos."""

    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        raiz = Path(temporal.name)
        self.home, self.proc, self.pid = raiz / "home", raiz / "proc", raiz / "pueue.pid"
        self.estado = self.home / ".local/state/pao/pueue-medidas"
        (self.proc / "pressure").mkdir(parents=True)
        self.pid.write_text("100")
        for recurso in ("cpu", "io", "memory"):
            (self.proc / "pressure" / recurso).write_text(
                "some avg10=12.50 avg60=30.25 avg300=1.00 total=9\nfull avg10=1.50 avg60=2.25 avg300=0.00 total=3\n")
        (self.proc / "meminfo").write_text("MemTotal: 32768000 kB\nMemAvailable:   20480000 kB\n")
        (self.proc / "loadavg").write_text("21.50 9.00 8.00 3/900 4242\n")
        self.fila({"rapidas": "Running"}, {})

    def proceso(self, pid, padre, mib, *orden):
        carpeta = self.proc / str(pid)
        carpeta.mkdir()
        (carpeta / "stat").write_text(f"{pid} (raro) nombre) S {padre} 1 1 0")
        (carpeta / "statm").write_text(f"999999 {mib * PAGINAS_POR_MIB} 1 1 0 1 0")
        (carpeta / "cmdline").write_bytes("\0".join(orden).encode() + b"\0")

    def fila(self, grupos, tareas, codigo=0):
        fila = {"groups": {n: {"status": s, "parallel_tasks": 2} for n, s in grupos.items()},
                "tasks": {i: {"group": g, "command": c, "status": {s: {}}, "envs": {"LLAVE": "secreto-x"}}
                          for i, (g, s, c) in tareas.items()}}
        binario = self.home / ".local/bin/pueue"
        binario.parent.mkdir(parents=True, exist_ok=True)
        binario.write_text(f"#!/bin/sh\ncat <<'FIN'\n{json.dumps(fila)}\nFIN\nexit {codigo}\n")
        binario.chmod(0o755)

    def medir(self, ahora=AHORA):
        codigo = medidas.main(self.home, self.proc, self.pid, ahora)
        return codigo, json.loads((self.estado / f"{ahora:%Y-%m-%d}.jsonl").read_text().splitlines()[-1])

    def test_anota_presion_y_carga(self):
        codigo, linea = self.medir()
        self.assertEqual(codigo, 0)
        self.assertEqual(linea["utc"], "2026-12-24T08:42:05Z")
        self.assertEqual(linea["cpu_some"], [12.5, 30.25])
        self.assertEqual(linea["io_full"], [1.5, 2.25])
        self.assertEqual((linea["libre_mib"], linea["carga"]), (20000, 21.5))

    def test_cuenta_por_grupo_y_suma_el_arbol_de_cada_corrida(self):
        self.fila({"hasito": "Paused", "jale": "Running"},
                  {"1": ("hasito", "Running", CORRIDA), "2": ("hasito", "Queued", CORRIDA),
                   "3": ("hasito", "Done", CORRIDA), "4": ("jale", "Running", JALE)})
        self.proceso(100, 1, 50, "pueued")
        self.proceso(201, 100, 1, "sh", "-c", CORRIDA)
        self.proceso(202, 201, 10, "node", "a")
        self.proceso(203, 202, 100, "node", "b")
        # El lanzador de Jale se reemplaza por otro programa que conserva la carpeta.
        self.proceso(301, 100, 7, "python3", "-", "chain", "/home/u/.local/state/jale/pueue/job-AbCd1234/body.sh")
        self.proceso(400, 1, 900, "ajeno", "/home/u/remote-run/runs/20261224-000000-aaaaaa/x")
        codigo, linea = self.medir()
        self.assertEqual(codigo, 0)
        self.assertEqual(linea["grupos"], {
            "hasito": {"abierto": False, "fila": 1, "corren": {"1": 111}},
            "jale": {"abierto": True, "fila": 0, "corren": {"4": 7}}})

    def test_sin_raiz_unica_la_memoria_queda_vacia(self):
        self.fila({"otros": "Running"}, {"1": ("otros", "Running", "sleep 5"), "2": ("otros", "Running", CORRIDA)})
        self.proceso(201, 100, 1, "sh", "-c", CORRIDA)
        self.proceso(202, 100, 1, "sh", "-c", CORRIDA)
        self.assertEqual(self.medir()[1]["grupos"]["otros"]["corren"], {"1": None, "2": None})

    def test_si_pueue_falla_anota_la_presion_y_solo_el_tipo_del_error(self):
        self.fila({"otros": "Running"}, {"1": ("otros", "Running", CORRIDA)}, codigo=3)
        codigo, linea = self.medir()
        self.assertEqual((codigo, linea["error"], linea["cpu_some"]), (1, "CalledProcessError", [12.5, 30.25]))
        self.assertNotIn("grupos", linea)

    def test_no_guarda_ordenes_ni_variables(self):
        self.fila({"otros": "Running"}, {"1": ("otros", "Running", CORRIDA)})
        self.proceso(201, 100, 1, "sh", "-c", CORRIDA)
        self.medir()
        texto = (self.estado / "2026-12-24.jsonl").read_text()
        for privado in ("secreto-x", "remote-run", "/home"):
            self.assertNotIn(privado, texto)

    def test_guarda_catorce_dias_y_no_toca_otros_archivos(self):
        self.estado.mkdir(parents=True)
        for nombre in ("2026-12-09.jsonl", "2026-12-10.jsonl", "apagado", "2026-01-01.txt"):
            (self.estado / nombre).write_text("{}\n")
        self.medir()
        self.medir()
        self.assertEqual(sorted(p.name for p in self.estado.iterdir()),
                         ["2026-01-01.txt", "2026-12-10.jsonl", "2026-12-24.jsonl", "apagado"])
        self.assertEqual(len((self.estado / "2026-12-24.jsonl").read_text().splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
