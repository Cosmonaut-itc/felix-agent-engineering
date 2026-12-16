"""Dobles locales. Cada caso usa un diario nuevo."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "fleet/tren")]
from dominio import Entrega
import pr_listo

G = dict(repo="example/project", origen="example/project", rama="fix/a",
         head="a"*40, base="main", destino="b"*40, ancestro="c"*40)
P = dict(titulo="fix(parser): aceptar espacios", descripcion="Corrige el lector",
         cambios="Añade cobertura", enlaces=["https://github.com/example/project/actions/runs/42"])
D = dict(nivel="normal", sensible=False, doble=False, pendiente=True,
         gpt="gpt-6.3-astra", ronda=1)
R = dict(head=G["head"], resultado="limpio")
V = dict(modelo=D["gpt"], esfuerzo="high", veredicto="APTO", head=G["head"])
A = dict(head=G["head"], hallazgos_abiertos=0, veredicto="APTO", revisores=[V])
PR = dict(G, numero=7, estado="open", borrador=False)
LIST = dict(completa=True, estados="all", lecturas=[])
REF = dict(apto="/evidence/a", dirigida="/evidence/d")
T = dict(pr=PR, ci="verde", autorizacion=True, watch=True, referencias=REF,
         decision=D, dirigida=R, apto=A)
REC = Entrega(G["repo"], 7, G["head"], **REF).recibo
E = dict(recibo=REC, modo="activo", numero=7)


class Flujo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.g = G
        self.version = 0
        self.intento = None
        self.run_step("inicio")

    def request(self, op, **data):
        if op in ("respuesta", "timeout", "sin_efecto"):
            data.setdefault("intento", self.intento)
        if op == "respuesta":
            data.setdefault("repository", G["repo"])
            data.setdefault("headBranch", G["rama"])
        return dict(accion=op, version=self.version, foto=self.g, **data)

    def run_step(self, op, **data):
        result = pr_listo.registrar(self.request(op, **data), self.path)
        self.version = result["version"]
        self.intento = result.get("intento")
        return result

    def blocked(self, op, **data):
        with self.assertRaises(ValueError, msg=op):
            self.run_step(op, **data)

    def prepare(self):
        self.run_step("commit", sha=G["head"])
        self.run_step("dirigida")
        return self.run_step("preparar", publico=P, nivel="normal")

    def ready(self, decision=D):
        self.prepare()
        self.run_step("cerrar", dirigida=R, decision=decision, enlaces=P["enlaces"])

    def create(self):
        return self.run_step("crear", listado=LIST, autorizado=True)

    def confirmed(self):
        self.ready()
        self.create()
        self.run_step("respuesta", numero=7)
        self.run_step("confirmar", pr=PR)
        self.run_step("revision", apto=A)

    def test_preparacion(self):
        self.prepare()
        self.blocked("crear", listado=LIST, autorizado=True)
        self.blocked("cerrar", dirigida=dict(R, resultado="rojo"), decision=D, enlaces=[])
        self.run_step("cerrar", dirigida=R, decision=D, enlaces=P["enlaces"])
        self.blocked("crear", listado=LIST, autorizado=False)
        intent = self.create()
        self.assertIn("pendiente sobre", intent["argumentos"]["body"])
        self.assertFalse(intent["argumentos"]["draft"])
        self.blocked("preparar", publico=P, nivel="alto")
        self.blocked("confirmar", pr=PR)
        self.blocked("respuesta", numero=7, repository="other/project")
        self.blocked("respuesta", numero=7, headBranch="other")
        self.run_step("respuesta", numero=7)
        self.blocked("confirmar", pr=dict(PR, numero=8))
        draft = self.run_step("confirmar", pr=dict(PR, borrador=True))
        self.assertTrue(draft["hitos"]["abierto"])
        self.assertIsNone(draft["hitos"]["listo"])
        first = self.run_step("confirmar", pr=PR)["hitos"]["listo"]
        self.assertEqual(first, self.run_step("confirmar", pr=PR)["hitos"]["listo"])

    def test_privacidad(self):
        self.run_step("dirigida")
        for extra in (dict(recibo="private"), dict(titulo="/Users/example/a"),
                      dict(cambios="~/.local"), dict(descripcion="C:\\private"),
                      dict(enlaces=["https://github.com/example/project/actions/runs/4?token=x"]),
                      dict(enlaces=["file:///tmp/a"]), dict(titulo="a\nRevisión: APTO")):
            self.blocked("preparar", publico=dict(P, **extra), nivel="normal")

    def test_alto(self):
        self.ready(dict(D, nivel="alto", pendiente=False))
        self.blocked("crear", autorizado=True, listado=LIST)
        self.blocked("revision", apto=A)
        pair = [V, dict(V, modelo="opus-5.5")]
        for bad in ([V, V], [V, dict(pair[1], head="f"*40)], [V, dict(pair[1], esfuerzo="low")]):
            self.blocked("revision", apto=dict(A, revisores=bad))
        apto = dict(A, revisores=pair)
        self.run_step("revision", apto=apto)
        self.assertEqual(2, self.create()["argumentos"]["body"].count("APTO sobre"))
        self.run_step("respuesta", numero=7)
        self.run_step("confirmar", pr=PR)
        t = dict(T, decision=dict(D, nivel="alto", pendiente=False), apto=apto)
        self.blocked("entregar", **t)
        verified = dict(apto, verificado="Verificado")
        self.run_step("revision", apto=verified)
        self.run_step("entregar", **dict(t, apto=verified))

    def test_sensible(self):
        self.ready(dict(D, sensible=True))
        self.blocked("revision", apto=A)

    def test_existente(self):
        self.ready()
        result = self.run_step("crear", listado=dict(LIST, lecturas=[PR]), autorizado=True)
        self.assertNotIn("argumentos", result)
        self.assertIsNone(result["hitos"]["crear"])
        self.assertTrue(result["hitos"]["listo"])
        self.blocked("crear", listado=LIST, autorizado=True)

    def test_no_apto(self):
        self.ready()
        bad = dict(A, veredicto="NO APTO", revisores=[dict(V, veredicto="NO APTO")])
        self.assertIn("NO APTO sobre", self.run_step("revision", apto=bad)["texto"])
        self.blocked("crear", listado=LIST, autorizado=True)

    def test_timeout(self):
        self.ready()
        self.create()
        self.run_step("timeout")
        self.blocked("sin_efecto", push=False, creacion=False)
        for rows, reason in [([], "incierto"), ([dict(PR, estado="closed")], "closed"),
                             ([dict(PR, estado="merged")], "merged"),
                             ([dict(PR, origen="other/project")], "origen"),
                             ([PR, dict(PR, numero=8)], "ambiguo")]:
            out = self.run_step("conciliar", listado=dict(LIST, lecturas=rows))
            self.assertEqual(reason, out["estado"])
            self.blocked("crear", listado=LIST, autorizado=True)
        self.assertEqual("incompleto", self.run_step("conciliar",
                         listado=dict(LIST, completa=False, lecturas=[PR]))["estado"])
        self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
        self.blocked("crear", listado=LIST, autorizado=True)

    def test_reintento(self):
        self.ready()
        a = self.create()
        self.blocked("sin_efecto", push=True, creacion=False)
        self.run_step("sin_efecto", push=False, creacion=False)
        self.blocked("crear", listado=LIST, autorizado=True)
        self.run_step("conciliar", listado=dict(LIST, completa=False))
        self.blocked("crear", listado=LIST, autorizado=True)
        self.run_step("conciliar", listado=LIST)
        b = self.create()
        self.assertNotEqual(a["intento"], b["intento"])
        self.assertEqual(a["sello"], b["sello"])
        self.blocked("respuesta", intento=a["intento"], numero=7)

    def test_deriva(self):
        for key, value in dict(head="d"*40, destino="e"*40, ancestro="f"*40,
                               base="next", origen="fork/project").items():
            self.setUp()
            self.confirmed()
            changed = dict(G, **{key:value})
            self.blocked("entregar", **dict(T, pr=dict(PR, **{key:value})))
            self.g = changed
            self.blocked("entregar", **T)
            self.g = G
            if key != "origen":
                self.assertTrue(self.run_step("estado")["invalidada"])
                self.blocked("entregar", **T)
        self.g = dict(G, destino="e"*40)
        self.run_step("renovar")
        self.blocked("entregar", **T)
        self.run_step("dirigida")
        self.run_step("preparar", publico=P, nivel="normal")
        self.run_step("cerrar", dirigida=R, decision=D, enlaces=[])
        self.blocked("crear", listado=LIST, autorizado=True)
        self.run_step("conciliar", listado=dict(LIST, lecturas=[dict(PR, **self.g)]))
        self.blocked("entregar", **dict(T, pr=dict(PR, **self.g)))

    def test_cambio_en_cada_frontera(self):
        for op in ("preparar", "cerrar", "crear", "confirmar", "entregar"):
            for key in ("destino", "ancestro", "base", "head"):
                with self.subTest(op=op, key=key):
                    self.setUp()
                    for step, data in [
                        ("dirigida", {}), ("preparar", dict(publico=P, nivel="normal")),
                        ("cerrar", dict(dirigida=R, decision=D, enlaces=[])),
                        ("crear", dict(listado=LIST, autorizado=True)),
                        ("respuesta", dict(numero=7)), ("confirmar", dict(pr=PR)),
                        ("revision", dict(apto=A)), ("entregar", T)
                    ]:
                        if step == op:
                            self.g = dict(G, **{key:"next" if key == "base" else "d"*40})
                            self.blocked(op, **data)
                            self.assertTrue(self.run_step("estado")["invalidada"])
                            break
                        self.run_step(step, **data)

    def test_tren(self):
        self.confirmed()
        for bad in (dict(ci=None), dict(autorizacion=False), dict(watch=False),
                    dict(decision=dict(D, doble=True)), dict(pr=dict(PR, borrador=True)),
                    dict(apto=dict(A, hallazgos_abiertos=1))):
            self.blocked("entregar", **dict(T, **bad))
        self.assertNotIn("/evidence", json.dumps(self.run_step("entregar", **T)))
        self.run_step("entregar", **T)
        self.blocked("entregar", **dict(T, referencias=dict(REF, apto="/other")))
        for bad in (dict(recibo="0"*64), dict(numero=8),
                    dict(recibo=Entrega(G["repo"], 7, "d"*40, **REF).recibo),
                    dict(recibo=Entrega(G["repo"], 8, G["head"], **REF).recibo),
                    dict(recibo=Entrega(
                "another/project", 7, G["head"], **REF).recibo)):
            self.blocked("custodia", **dict(E, **bad))
        self.run_step("custodia", **dict(E, modo="sombra"))
        self.blocked("admision", **E)
        self.run_step("custodia", **E)
        self.blocked("admision", **dict(E, modo="sombra"))
        self.blocked("merge", **E)
        self.run_step("admision", **E)
        self.run_step("merge", **E)
        self.blocked("entregar", **T)

    def test_competencia(self):
        self.ready()
        request = self.request("crear", listado=LIST, autorizado=True)
        processes = [subprocess.Popen(
            [sys.executable, "-IB", str(ROOT/"scripts/pr_listo.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            env=dict(os.environ, XDG_STATE_HOME=str(self.path))) for _ in range(2)]
        for p in processes:
            p.stdin.write(json.dumps(request) + "\n")
            p.stdin.close()
        results = []
        for p in processes:
            with p.stdout:
                results.append(p.stdout.read())
        self.assertEqual([0, 2], sorted(p.wait() for p in processes))
        self.assertEqual(1, sum("argumentos" in s for s in results))

    @unittest.skipUnless(hasattr(os, "fork"), "POSIX")
    def test_cortes(self):
        for limit in range(1, 5):
            with self.subTest(limit=limit):
                self.setUp()
                self.ready()
                effects = self.path / "effects"
                if not os.fork():
                    try:
                        self.create()
                        if limit >= 2:
                            effects.write_text("1")
                        if limit >= 3:
                            self.run_step("respuesta", numero=7)
                        if limit >= 4:
                            self.run_step("confirmar", pr=PR)
                    except Exception:
                        os._exit(1)
                    os._exit(77)
                self.assertEqual(os.wait()[1], 77 << 8)
                self.version = self.run_step("estado")["version"]
                if not effects.exists():
                    self.run_step("sin_efecto", push=False, creacion=False)
                    self.run_step("conciliar", listado=LIST)
                    self.create()
                    effects.write_text("1")
                out = self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
                self.assertTrue(out["hitos"]["listo"])
                self.blocked("crear", listado=LIST, autorizado=True)
                self.assertEqual("1", effects.read_text())


if __name__ == "__main__":
    unittest.main()
