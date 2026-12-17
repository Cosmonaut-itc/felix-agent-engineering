"""SEN-9725: el escritor publicado deja un envío a main en vuelo y el checkout avanza sin candado.

La versión publicada sale de la historia Git y corre como proceso real. El
checkout sintético avanza con las órdenes de `pao update` hacia el árbol bajo
prueba, cuya primera apertura migra el diario.
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import test_aterrizaje as fixtures
from almacenamiento_eventos import VERSION_ACTUAL  # noqa: E402
from sqlar import registrar_sqlar  # noqa: E402  (test_aterrizaje pone el tren en sys.path)

RAIZ = Path(__file__).resolve().parents[1]
REPOSITORIO = RAIZ.parents[1]
PUBLICADO = "e374dbe7af60564b3a4f59b2ed4fb6eb09ba7077"
REPO = "example/project"
IDENTIDAD = ("-c", "user.name=Demo", "-c", "user.email=demo@example.invalid")


def publicado_disponible():
    return subprocess.run(["git", "-C", str(REPOSITORIO), "cat-file", "-e", PUBLICADO + "^{commit}"],
                          capture_output=True).returncode == 0


GANCHO = """#!/bin/sh
read viejo nuevo ref
[ "$ref" = refs/heads/main ] || exit 0
d={raiz}
echo "$viejo $nuevo" >> "$d/ordenes"
if mkdir "$d/primero" 2>/dev/null; then
  : > "$d/listo"
  i=0
  while [ ! -f "$d/salir" ] && [ "$i" -lt 6000 ]; do sleep 0.05; i=$((i+1)); done
  : > "$d/hook-fin"
  if [ "$(cat "$d/salir" 2>/dev/null)" = corte ]; then kill -9 $PPID; fi
  exit 1
fi
exit 0
"""


@unittest.skipUnless(publicado_disponible(), "falta la versión publicada en la historia Git")
class RelevoEnvioPrevio(unittest.TestCase):
    comando = fixtures.AterrizajeTests.comando
    commit = fixtures.AterrizajeTests.commit
    push = fixtures.AterrizajeTests.push
    remoto = fixtures.AterrizajeTests.remoto

    def setUp(self):
        fixtures.AterrizajeTests.setUp(self)
        extra = patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.raiz / "config"),
                                        "XDG_CACHE_HOME": str(self.raiz / "cache"),
                                        "XDG_DATA_HOME": str(self.raiz / "data")})
        extra.start()
        self.addCleanup(extra.stop)
        inscritos = self.raiz / "config/pao-tren/inscritos"
        inscritos.parent.mkdir(parents=True)
        inscritos.write_text(REPO + " activo\n")
        self.checkout = self.preparar_checkout()
        self.tren = self.checkout / "fleet/tren"
        ejecutables = self.raiz / "bin"
        ejecutables.mkdir()
        lanzador = self.raiz / "run.sh"
        config = {"git": str(self.fuente), "remoto": str(self.origen), "base": self.B,
                  "miembros": [[str(pr), head] for pr, head in self.miembros],
                  "sensibles": {"ci": [".github/*"], "gobierno": ["AGENTS.md"], "lockfiles": ["*lock*"]},
                  "lanzador_hasito": str(lanzador)}
        contexto = self.raiz / "contexto.json"
        contexto.write_text(json.dumps(config))
        # El doble de GitHub y del coordinador sale del checkout: avanza con él.
        helper = self.raiz / "frontera.py"
        helper.write_text("import sys\nsys.path[:0] = " + repr([str(self.tren), str(self.tren / "tests")]) + "\n"
            "from test_activo import Contexto\nc = Contexto(" + repr(str(contexto)) + ")\n"
            "if sys.argv[1] == 'gh':\n    kwargs = {'input': sys.stdin.read()} if '--input' in sys.argv else {}\n"
            "    r = c.feedback_gh(['gh'] + sys.argv[2:], **kwargs)\n"
            "else:\n    r = c.lanzador(['bash', c.config['lanzador_hasito']] + sys.argv[2:])\n"
            "print(r.stdout, end='')\nsys.exit(r.returncode)\n")
        for ruta, modo in ((ejecutables / "gh", "gh"), (lanzador, "suite")):
            ruta.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, "-IB", str(helper), modo]) + ' "$@"\n')
            ruta.chmod(0o700)
        self.privada = self.raiz / "config.json"
        self.privada.write_text(json.dumps({"repos": {REPO: config}}))
        self.env = dict(os.environ, PATH=str(ejecutables) + os.pathsep + os.environ["PATH"])
        self.entregar_con_publicado()
        self.assertEqual(self.version_diario(), 4)
        self.comando(self.origen, "config", "core.logAllRefUpdates", "true")
        gancho = self.origen / "hooks" / "pre-receive"
        gancho.write_text(GANCHO.format(raiz=shlex.quote(str(self.raiz))))
        gancho.chmod(0o755)
        self.procesos = []
        self.addCleanup(self.liberar)

    def liberar(self):
        if not (self.raiz / "salir").exists():
            (self.raiz / "salir").write_text("rechazo")
        for proceso in self.procesos:
            if proceso.poll() is None:
                proceso.kill()
            proceso.communicate()
        self.esperar_sin_envio()

    def preparar_checkout(self):
        base = self.raiz / "sint"
        semilla = base / "semilla"
        (semilla / "fleet").mkdir(parents=True)
        archivo = subprocess.run(["git", "-C", str(REPOSITORIO), "archive", "--format=tar", PUBLICADO,
                                  "fleet/tren"], capture_output=True, check=True, timeout=60).stdout
        subprocess.run(["tar", "-x", "-C", str(semilla)], input=archivo, check=True, timeout=60)
        git = ["git", *IDENTIDAD, "-C", str(semilla)]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "publicado"], check=True)
        self.previo = self.comando(semilla, "rev-parse", "HEAD")
        shutil.rmtree(semilla / "fleet/tren")
        shutil.copytree(RAIZ, semilla / "fleet/tren", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "nueva"], check=True)
        self.nueva = self.comando(semilla, "rev-parse", "HEAD")
        subprocess.run(["git", "clone", "-q", "--bare", str(semilla), str(base / "origin.git")], check=True)
        checkout = base / "checkout"
        subprocess.run(["git", "clone", "-q", str(base / "origin.git"), str(checkout)], check=True)
        subprocess.run(["git", "-C", str(checkout), "reset", "-q", "--hard", self.previo], check=True)
        return checkout

    def avanzar(self):
        # Las mismas órdenes Git que `pao update`, sin el candado del programa.
        subprocess.run(["git", "-C", str(self.checkout), "fetch", "-q", "origin"], check=True, timeout=60)
        subprocess.run(["git", "-C", str(self.checkout), "merge", "-q", "--ff-only", "origin/main"],
                       check=True, timeout=60)
        self.assertEqual(self.comando(self.checkout, "rev-parse", "HEAD"), self.nueva)

    def entregar_con_publicado(self):
        filas = []
        for pr, head in self.miembros:
            apto, dirigida = self.raiz / f"apto-{pr}.json", self.raiz / f"dirigida-{pr}.json"
            apto.write_text(json.dumps({"head": head, "veredicto": "APTO", "hallazgos_abiertos": 0}))
            dirigida.write_text(json.dumps({"head": head, "resultado": "limpio"}))
            filas.append([pr, head, str(apto), str(dirigida)])
        codigo = ("import json, sys\nsys.path[:0] = [sys.argv[1]]\nfrom ledger import Ledger\n"
                  "from dominio import Entrega\nl = Ledger()\n"
                  "for pr, head, apto, dirigida in json.loads(sys.argv[3]):\n"
                  "    l.entregar(Entrega(sys.argv[2], pr, head, apto, dirigida), pr)\nl.close()\n")
        subprocess.run([sys.executable, "-IB", "-c", codigo, str(self.tren), REPO, json.dumps(filas)],
                       env=self.env, check=True, timeout=60)

    def diario(self):
        ruta = self.raiz / "state/pao-tren/ledger.sqlite3"
        db = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)
        # La vista de eventos del diario migrado descomprime con esta función.
        registrar_sqlar(db)
        return db

    def version_diario(self):
        db = self.diario()
        try:
            return db.execute("PRAGMA user_version").fetchone()[0]
        finally:
            db.close()

    def cli(self, *args, timeout=120):
        return subprocess.run([sys.executable, "-IB", str(self.tren / "pao-tren"), *args],
                              env=self.env, capture_output=True, text=True, timeout=timeout)

    def tick(self):
        proc = self.cli("tick", "--repo", REPO, "--config", str(self.privada))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def lanzar_tick(self):
        proceso = subprocess.Popen([sys.executable, "-IB", str(self.tren / "pao-tren"), "tick", "--repo", REPO,
                                    "--config", str(self.privada)], env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procesos.append(proceso)
        return proceso

    def estado(self):
        proc = self.cli("estado", "--repo", REPO)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def ordenes(self):
        ruta = self.raiz / "ordenes"
        return ruta.read_text().splitlines() if ruta.exists() else []

    def movimientos_main(self):
        return self.comando(self.origen, "reflog", "show", "--format=%H", "main").splitlines()

    def envio_en_vuelo(self):
        """Ticks del escritor publicado hasta que su envío a main queda retenido en el gancho."""
        for _ in range(15):
            viejo = self.lanzar_tick()
            limite = time.monotonic() + 120
            while time.monotonic() < limite and viejo.poll() is None and not (self.raiz / "listo").exists():
                time.sleep(0.05)
            if (self.raiz / "listo").exists():
                return viejo
            salida, error = viejo.communicate(timeout=60)
            self.assertEqual(viejo.returncode, 0, salida + error)
        self.fail("el escritor publicado no llegó a enviar a main")

    def esperar_sin_envio(self):
        """Hasta que ningún proceso nombre el remoto: el envío heredado terminó."""
        limite = time.monotonic() + 60
        while time.monotonic() < limite:
            procesos = subprocess.run(["ps", "-A", "-ww", "-o", "args="], capture_output=True, text=True).stdout
            if str(self.origen) not in procesos:
                return
            time.sleep(0.1)
        self.fail("el envío heredado sigue vivo")

    def migrar(self):
        self.avanzar()
        self.estado()
        self.assertEqual(self.version_diario(), VERSION_ACTUAL)

    def tren_promovido(self, estado):
        return next(t for t in estado["estado"]["trenes"] if t["recibos"])

    def avisos(self):
        db = self.diario()
        try:
            return [json.loads(p) for p, in db.execute(
                "SELECT payload FROM events WHERE repo=? AND tipo='envio-previo-no-llegado'", (REPO,))]
        finally:
            db.close()

    def aterrizar(self):
        for _ in range(25):
            trenes = self.tick()["estado"]["trenes"]
            if any(t["fase"] == {"_tipo": "Terminal", "resultado": "ATERRIZADO"} for t in trenes):
                return
        self.fail("el lote no volvió a aterrizar")

    def comprobar_replanificacion(self, inicial):
        estado = self.estado()
        tren = next(t for t in estado["estado"]["trenes"] if t["id"] == inicial["id"])
        self.assertEqual(tren["fase"], {"_tipo": "Terminal", "resultado": "REARMAR"})
        self.assertEqual(self.remoto(), self.B)
        aviso, = self.avisos()
        self.assertEqual((aviso["tren"], aviso["main"]), (inicial["id"], self.B))
        self.assertEqual(len(self.ordenes()), 1)
        self.aterrizar()
        # Un solo movimiento de main y un único envío nuevo: el intento heredado no se repite.
        self.assertEqual(len(self.movimientos_main()), 1)
        self.assertEqual(len(self.ordenes()), 2)
        self.assertEqual(len(self.avisos()), 1)
        final = self.estado()
        self.assertEqual(final["envios_retenidos"], [])
        db = self.diario()
        try:
            filas = db.execute("SELECT o.estado FROM outbox o JOIN effects e USING(clave) WHERE e.repo=? "
                               "AND json_extract(e.payload,'$.tipo')='promover' "
                               "AND json_extract(e.payload,'$.datos[0]')=?", (REPO, inicial["id"])).fetchall()
            self.assertEqual(filas, [("cancelado",)])
            self.assertFalse(db.execute("SELECT 1 FROM obligaciones WHERE repo=?", (REPO,)).fetchone())
        finally:
            db.close()

    def relevo(self, salida):
        viejo = self.envio_en_vuelo()
        self.migrar()
        inicial = self.tren_promovido(self.estado())
        self.assertEqual(inicial["fase"]["_tipo"], "Promoviendo")
        nuevo = self.lanzar_tick()
        time.sleep(1)
        self.assertIsNone(nuevo.poll(), "el tick nuevo debe esperar el carril del escritor publicado")
        (self.raiz / "salir").write_text(salida)
        _, error = viejo.communicate(timeout=180)
        self.assertNotEqual(viejo.returncode, 0, error)
        salida_nuevo, error = nuevo.communicate(timeout=180)
        self.assertEqual(nuevo.returncode, 0, salida_nuevo + error)
        self.esperar_sin_envio()
        self.comprobar_replanificacion(inicial)

    def test_envio_cortado_sin_respuesta(self):
        self.relevo("corte")

    def test_envio_rechazado(self):
        self.relevo("rechazo")

    def test_control_sin_avance_reintenta(self):
        viejo = self.envio_en_vuelo()
        (self.raiz / "salir").write_text("rechazo")
        salida, error = viejo.communicate(timeout=180)
        self.assertEqual(viejo.returncode, 0, salida + error)
        for _ in range(10):
            proc = self.cli("tick", "--repo", REPO, "--config", str(self.privada))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            trenes = json.loads(proc.stdout)["estado"]["trenes"]
            if any(t["fase"] == {"_tipo": "Terminal", "resultado": "ATERRIZADO"} for t in trenes):
                break
        else:
            self.fail("la versión publicada no reintentó")
        self.assertEqual(self.version_diario(), 4)
        self.assertEqual(len(self.movimientos_main()), 1)
        self.assertEqual(len(self.ordenes()), 2)

    def test_emisor_vivo_no_reenvia(self):
        viejo = self.envio_en_vuelo()
        # El tick publicado muere y suelta el carril; su git push sigue en el gancho.
        viejo.kill()
        viejo.communicate(timeout=60)
        self.migrar()
        inicial = self.tren_promovido(self.estado())
        for _ in range(2):
            self.tick()
            estado = self.estado()
            self.assertEqual(self.tren_promovido(estado)["fase"]["_tipo"], "Promoviendo")
            self.assertEqual([(r["tren"], r["estado"], r["motivo"]) for r in estado.get("envios_retenidos", ())],
                             [(inicial["id"], "incierto", "emisor-previo-activo")])
        self.assertEqual(len(self.ordenes()), 1)
        self.assertEqual(self.remoto(), self.B)
        self.assertEqual(self.avisos(), [])
        (self.raiz / "salir").write_text("rechazo")
        self.esperar_sin_envio()
        self.tick()
        self.comprobar_replanificacion(inicial)


if __name__ == "__main__":
    unittest.main()
