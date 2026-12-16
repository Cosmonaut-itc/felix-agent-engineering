import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "skills/felix-mode/scripts/decidir-revision"
A, B, C = (letra * 40 for letra in "abc")


def revision(head=A, **extras):
    return {"head": head, "tipo": "delta", "nivel": "normal", "alcance": "acotado",
            "evidencia": "acta", "veredicto": "APTO", **extras}


def prueba():
    return dict(desde=A, sobre=B, critical=False, abiertos=["w1"],
                dirigida_verde="recibo B", comandos={"w1": {
                    "comando": "comprueba", "rojo": "0", "esperada": "1", "después": "1"}})


class Decision(unittest.TestCase):
    def setUp(self):
        self.d = dict(head=B, nivel="normal", doble=False, GPT=None, Claude=None,
                      rondas="continuar", destino=None, evidencia="diff A..B")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = tmp.name

    def plan(self, gpt, claude="omitir"):
        p = subprocess.run([SCRIPT], cwd=self.cwd, text=True, input=json.dumps(self.d),
                           env=dict(os.environ, XDG_STATE_HOME=self.cwd), capture_output=True)
        if gpt is None:
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse(p.stdout)
            self.assertIn("Sin decisión", p.stderr)
            return
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["despachos"], (gpt != "omitir") + (claude != "omitir"))
        for puesto, accion in (("GPT", gpt), ("Claude", claude)):
            fila = out["puestos"][puesto]
            self.assertEqual(fila["acción"], accion, out)
            self.assertTrue(fila["motivo"])
            self.assertEqual(fila["historial"], self.d[puesto])
        return out

    def test_alcance(self):
        self.plan("completa")
        self.d["GPT"] = revision(tipo="completa", evidencia="gpt-6.2-sol high")
        self.plan("delta")
        for motivo in ("enfoque", "comportamiento", "producción"):
            self.d["GPT"] = revision(alcance=motivo)
            self.plan("completa")
        self.d.update(nivel="alto", GPT=revision())
        self.plan("completa", "completa")
        self.d.update(GPT=revision(nivel="alto"), Claude=revision(C, nivel="alto", tipo="completa"))
        self.plan("delta")
        self.d["doble"] = True
        self.plan("delta", "delta")
        self.d["GPT"] = revision(B, nivel="alto")
        self.plan("omitir", "delta")
        self.d["Claude"] = revision(B, nivel="alto")
        self.plan("omitir")

    def test_cierre(self):
        self.d.update(GPT=revision(veredicto="NO APTO"), cierre=prueba())
        self.plan("omitir")
        for cambio in ({"critical": True}, {"critical": None}, {"abiertos": ["w1", "w2"]},
                       {"dirigida_verde": ""}, {"desde": C}, {"sobre": C}, {"comandos": {}}):
            self.d["cierre"] = {**prueba(), **cambio}
            self.plan("delta")
        for campo, valor in (("comando", ""), ("rojo", "1"), ("después", "0"), ("esperada", "")):
            self.d["cierre"] = prueba()
            self.d["cierre"]["comandos"]["w1"][campo] = valor
            self.plan("delta")
        self.d["cierre"] = prueba()
        for tipo in ("completa", "sincronización"):
            self.d["GPT"]["tipo"] = tipo
            self.plan("delta")
        self.d["GPT"]["tipo"] = "delta"
        self.d["doble"] = True
        self.plan("delta", "completa")
        self.d.update(doble=False, nivel="alto", Claude=revision(nivel="alto"))
        self.d["GPT"]["nivel"] = "alto"
        self.plan("delta")

    def test_sin_decision(self):
        for cambio in ({"nivel": None}, {"doble": "false"}, {"rondas": "pausa"},
                       {"GPT": revision(veredicto="SIN DICTAMEN")}, {"GPT": revision(head="")},
                       {"GPT": revision(alcance=None)}, {"GPT": revision(B, veredicto="NO APTO")}):
            with self.subTest(cambio=cambio):
                original = self.d.copy()
                self.d.update(cambio)
                self.plan(None)
                self.d = original

    def test_sincronizacion(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c",
                                            "user.email=test@example.org", *args],
                                           cwd=self.cwd, text=True).strip()

        def commit(nombre, contenido):
            Path(self.cwd, nombre).write_text(contenido)
            git("add", nombre)
            git("commit", "-qm", nombre)
            return git("rev-parse", "HEAD")

        git("init", "-q")
        base = commit("archivo", "base\nmedio\nfin\n")
        anterior = commit("archivo", "cambio\nmedio\nfin\n")
        git("checkout", "-q", "--detach", base)
        destino = commit("otro", "nuevo")
        git("checkout", "-q", "--detach", anterior)
        git("merge", "-qm", "mezcla", destino)
        self.d.update(destino=destino, head=git("rev-parse", "HEAD"),
                      GPT=revision(anterior, tipo="completa", alcance="producción"))
        self.assertIn("APTO vigente", self.plan("omitir")["consulta"])
        self.d["doble"] = True
        self.assertIn("APTO vigente", self.plan("delta", "completa")["consulta"])
        for alcance in ("enfoque", "comportamiento"):
            self.d.update(doble=False, GPT=revision(anterior, alcance=alcance))
            self.plan("completa")
        self.d.update(nivel="alto", GPT=revision(anterior))
        self.plan("completa", "completa")
        self.d["GPT"] = revision(anterior, nivel="alto", tipo="completa")
        self.plan("completa", "completa")
        self.d["Claude"] = revision(anterior, nivel="alto", veredicto="NO APTO")
        self.plan("delta")
        self.d["Claude"] = revision(anterior, nivel="alto")
        self.plan("omitir")
        self.d.update(nivel="normal", GPT=None, Claude=None)
        self.plan("completa")
        self.d.update(doble=False, GPT=revision(veredicto="NO APTO"),
                      constancia_cierre={**prueba(), "sobre": anterior})
        self.assertIn(git("rev-parse", "--short", anterior), self.plan("omitir")["consulta"])
        self.d["destino"] = C
        self.plan("delta")
        git("checkout", "-q", "--detach", destino)
        self.d["destino"] = commit("archivo", "destino")
        self.d["head"] = commit("archivo", "resuelto")
        self.plan("sincronización")

        git("checkout", "-q", "--detach", base)
        destino = commit("archivo", "base\nmedio\ndestino\n")
        git("checkout", "-q", "--detach", anterior)
        git("merge", "-qm", "interacción", destino)
        self.d.pop("constancia_cierre")
        self.d.update(destino=destino, head=git("rev-parse", "HEAD"), doble=True,
                      GPT=revision(anterior, tipo="completa"))
        self.assertIn("Ronda delta:", self.plan("sincronización", "completa")["consulta"])
        self.d["Claude"] = revision(anterior, alcance="enfoque")
        self.plan("sincronización", "completa")
        self.d.update(Claude=revision(anterior), GPT=revision(self.d["head"]))
        puestos = self.plan("omitir", "sincronización")["puestos"]
        self.assertIn("Ronda delta:", puestos["Claude"]["consulta"])


if __name__ == "__main__":
    unittest.main()
