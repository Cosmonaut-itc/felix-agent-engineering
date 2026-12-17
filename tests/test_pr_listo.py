"""Dobles locales. Cada caso usa un diario nuevo."""
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
import signal

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "fleet/tren")]
from unittest.mock import patch
import time
import sqlite3
from dominio import Entrega, clave
import pr_listo

G = dict(repo="example/project", origen="example/project", rama="fix/a",
         head="a"*40, base="main", destino="b"*40, ancestro="c"*40)
P = dict(titulo="fix(parser): aceptar espacios", descripcion="Corrige el lector",
         cambios="Añade cobertura", enlaces=["https://github.com/example/project/actions/runs/42"])
D = dict(nivel="normal", sensible=False, doble=False, pendiente=True,
         gpt="gpt-6.3-astra", ronda=1, perfil="general", verificado=False)
R = dict(head=G["head"], resultado="limpio")
V = dict(modelo=D["gpt"], esfuerzo="high", veredicto="APTO", head=G["head"])
A = dict(head=G["head"], hallazgos_abiertos=0, veredicto="APTO", revisores=[V])
PR = dict(G, numero=7, estado="open", borrador=False)
LIST = dict(candidatos=[], truncated=False, nextCursor=None, completa=True, estados="all", lecturas=[])
REF = dict(apto="/evidence/a", dirigida="/evidence/d")
T = dict(pr=PR, ci="verde", autorizacion=True, watch=True, autorizado_head=G["head"],
         decision=D, dirigida=R, apto=A)
REC = Entrega(G["repo"], 7, G["head"], **REF).recibo
E = dict(recibo=REC, modo="activo", numero=7)


def efecto(path):
    with (path / "effects").open("x") as f:
        f.write("1")


def cortar(path, foto, version, evidencia, limit):
    flujo = Flujo()
    flujo.path, flujo.g = path, foto
    flujo.version, flujo.evidencia = version, evidencia
    flujo.create()
    if limit >= 2:
        efecto(path)
    if limit >= 3:
        flujo.run_step("respuesta", numero=7)
    if limit >= 4:
        flujo.run_step("confirmar", pr=PR)
    os._exit(77)


class Flujo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.g = G
        self.version = 0
        self.intento = None
        self.evidencia = {}
        self.ultimo = {}
        self.run_step("inicio")

    def evaluada(self, clave, datos):
        e = dict(datos=datos, evaluacion=dict(foto=self.g, generacion=self.ultimo["generacion"]))
        if clave != "decision":
            path = self.path / clave
            path.write_text(json.dumps(datos))
            e["ruta"] = str(path)
        return e

    def request(self, op, **data):
        if op in ("respuesta", "timeout", "sin_efecto"):
            data.setdefault("intento", self.intento)
        if op == "respuesta":
            data.setdefault("respuesta", dict(repository=data.pop("repository", self.g["repo"]),
                            headBranch=data.pop("headBranch", self.g["rama"]),
                            created=True, number=data.pop("numero", 7)))
        if op in ("cerrar", "revision", "crear", "confirmar", "conciliar", "entregar"):
            data.setdefault("limpio", True)
            data.setdefault("independiente", True)
            for k in ("decision", "dirigida", "apto"):
                if k in data and "evaluacion" not in data[k]:
                    if op in ("cerrar", "revision"):
                        data[k] = self.evaluada(k, data[k])
                    else:
                        data[k] = dict(self.evidencia.get(k, {}), datos=data[k])
            if op in ("crear", "confirmar", "conciliar", "entregar"):
                data = dict(self.evidencia, **data)
        if "listado" in data:
            lista = data["listado"]
            if lista["lecturas"] and not lista["candidatos"]:
                data["listado"] = dict(lista, candidatos=[pr["numero"] for pr in lista["lecturas"]])
        if op in pr_listo.TREN:
            data.setdefault("estado", op)
            data.setdefault("intento_entrega", self.ultimo["intento_entrega"])
            if op != "custodia":
                data.setdefault("lote", "l1")
        return dict(accion=op, version=self.version, foto=self.g, sesion=data.pop("sesion", "uno"), **data)

    def run_step(self, op, **data):
        q = self.request(op, **data)
        result = pr_listo.registrar(q, self.path)
        if op in ("cerrar", "revision"):
            self.evidencia.update({k:q[k] for k in ("dirigida", "decision", "apto") if k in q})
        if op == "renovar":
            self.evidencia = {}
        self.ultimo = result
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
        if not self.ultimo["hitos"]["commit"]:
            self.run_step("commit", sha=G["head"])
        self.run_step("dirigida")
        self.run_step("preparar", publico=P, nivel=decision["nivel"])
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
        self.assertEqual("numero", self.run_step("confirmar", pr=dict(PR, numero=8))["estado"])
        self.blocked("confirmar", pr=PR)
        self.run_step("conciliar", listado=dict(LIST, lecturas=[dict(PR, borrador=True)]))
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
        self.ready(dict(D, nivel="alto", pendiente=False, verificado=True))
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
        t = dict(T, decision=dict(D, nivel="alto", pendiente=False, verificado=True), apto=apto)
        self.blocked("entregar", **t)
        verified = dict(apto, verificado="Verificado")
        self.run_step("revision", apto=verified)
        self.run_step("entregar", **dict(t, apto=verified))

    def test_sensible(self):
        d = dict(D, sensible=True)
        self.ready(d)
        self.run_step("revision", apto=A)
        self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
        self.blocked("entregar", **dict(T, decision=d, autorizado_head=False))
        self.run_step("entregar", **dict(T, decision=d))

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
        self.blocked("crear", listado=LIST, autorizado=True)
        self.run_step("renovar")
        self.ready()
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
                    dict(pr=dict(PR, borrador=True)),
                    dict(apto=dict(A, hallazgos_abiertos=1))):
            self.blocked("entregar", **dict(T, **bad))
        self.blocked("entregar", **dict(T, decision=dict(D, doble=True)))
        self.setUp()
        self.confirmed()
        primera = self.run_step("entregar", **T)
        self.assertNotIn(str(self.path), json.dumps(primera))
        self.run_step("entregar", **T)
        copia = self.path / "copia"
        copia.write_bytes((self.path / "apto").read_bytes())
        self.blocked("entregar", **dict(T, apto=dict(self.evidencia["apto"], ruta=str(copia))))
        for bad in (dict(recibo="0"*64), dict(numero=8),
                    dict(recibo=Entrega(G["repo"], 7, "d"*40, **REF).recibo),
                    dict(recibo=Entrega(G["repo"], 8, G["head"], **REF).recibo),
                    dict(recibo=Entrega(
                "another/project", 7, G["head"], **REF).recibo)):
            self.blocked("custodia", **dict(E, **bad))
        self.blocked("custodia", **E, intento_entrega=primera["intento_entrega"])
        self.blocked("custodia", **E, estado="simulado")
        self.blocked("custodia", **dict(E, modo="sombra"))
        self.blocked("admision", **E)
        self.run_step("custodia", **E)
        self.blocked("admision", **dict(E, modo="sombra"))
        self.blocked("merge", **E)
        self.run_step("admision", **E)
        self.blocked("merge", **E, promovido=G["destino"])
        self.g = dict(G, destino="e"*40, ancestro=G["head"])
        self.blocked("merge", **E, promovido="d"*40)
        for k in ("head", "base"):
            self.g = dict(G, destino="e"*40, ancestro=G["head"], **{k:"f"*40})
            self.blocked("merge", **E, promovido="e"*40)
        self.g = dict(G, destino="e"*40, ancestro=G["head"])
        self.blocked("merge", **E, promovido=self.g["destino"], lote="otro")
        self.run_step("merge", **E, promovido=self.g["destino"])
        self.blocked("entregar", **T)

    def test_competencia(self):
        self.ready()
        self.competir()

    def competir(self):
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

    def test_cortes(self):
        # Abrir el diario en un intérprete nuevo sin heredar SQLite tras fork.
        ctx = multiprocessing.get_context("spawn")
        for limit in range(1, 5):
            with self.subTest(limit=limit):
                self.setUp()
                self.ready()
                effects = self.path / "effects"
                child = ctx.Process(target=cortar, args=(
                    self.path, self.g, self.version, self.evidencia, limit))
                child.start()
                child.join()
                self.assertEqual(child.exitcode, 77)
                before = self.ultimo
                state = self.run_step("estado")
                for key in ("trabajo", "generacion"):
                    self.assertEqual(state[key], before[key])
                self.assertEqual(state["version"], before["version"] + max(1, limit - 1))
                self.assertTrue(state["hitos"]["crear"])
                self.assertEqual(effects.exists(), limit >= 2)
                self.assertEqual(bool(state["hitos"]["respuesta"]), limit >= 3)
                self.assertEqual(bool(state["hitos"]["listo"]), limit >= 4)
                self.blocked("crear", listado=LIST, autorizado=True)
                if limit <= 2:
                    self.blocked("confirmar", pr=PR)
                if not effects.exists():
                    self.run_step("sin_efecto", push=False, creacion=False)
                    self.run_step("conciliar", listado=LIST)
                    self.run_step("renovar")
                    self.ready()
                    self.create()
                    efecto(self.path)
                out = self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
                self.assertTrue(out["hitos"]["listo"])
                self.blocked("crear", listado=LIST, autorizado=True)
                self.assertEqual("1", effects.read_text())


    def test_evaluacion(self):
        for cambio in (dict(destino="e"*40), dict(ancestro="f"*40), {}):
            with self.subTest(cambio=cambio):
                self.setUp()
                self.confirmed()
                anterior = self.evidencia.copy()
                self.g = dict(G, **cambio)
                self.run_step("renovar")
                self.blocked("confirmar", pr=dict(PR, **self.g))
                self.run_step("dirigida")
                self.run_step("preparar", publico=P, nivel="normal")
                for k in ("decision", "dirigida"):
                    self.blocked("cerrar", **dict(dict(decision=D, dirigida=R, enlaces=[]),
                                                  **{k: anterior[k]}))
                self.run_step("cerrar", decision=D, dirigida=R, enlaces=[])
                pr = dict(PR, **self.g)
                self.blocked("confirmar", pr=pr)
                self.run_step("conciliar", listado=dict(LIST, lecturas=[pr]))
                self.blocked("revision", apto=anterior["apto"])
                self.run_step("revision", apto=A)
                self.blocked("entregar", **dict(T, pr=pr, **anterior))
                self.run_step("entregar", **dict(T, pr=pr))
                self.assertEqual(2, len(self.run_step("estado")["historial"]))

    def test_archivos(self):
        for k in ("dirigida", "apto"):
            with self.subTest(k=k):
                self.setUp()
                self.ready()
                self.run_step("revision", apto=A)
                path = self.path / k
                original = path.read_bytes()
                path.write_bytes(b"{}")
                self.blocked("crear", listado=LIST, autorizado=True)
                path.write_bytes(original)
                self.create()
                self.run_step("respuesta")
                path.write_bytes(original + b" ")
                self.blocked("confirmar", pr=PR)
                path.write_bytes(original)
                self.run_step("confirmar", pr=PR)
                path.write_bytes(b"{}")
                self.blocked("entregar", **T)
                path.write_bytes(original)
                self.run_step("entregar", **T)
                path.write_bytes(original + b" ")
                self.blocked("entregar", **T)

    def test_cierre(self):
        self.prepare()
        r = self.evaluada("dirigida", R)
        (self.path / "dirigida").write_text("{}")
        self.blocked("cerrar", dirigida=r, decision=D, enlaces=[])
        self.blocked("cerrar", dirigida=R, decision=D, enlaces=[], limpio=False)
        for cambio in (dict(nivel="bajo"), dict(ronda=True), dict(gpt="/privado"),
                       dict(extra=True), dict(perfil="evidencia", sensible=True),
                       dict(doble=True, perfil="evidencia"), dict(nivel="alto", verificado=True)):
            self.blocked("cerrar", dirigida=R, decision=dict(D, **cambio), enlaces=[])
        self.run_step("preparar", publico=dict(P, cambios="Final"), nivel="normal")
        self.run_step("cerrar", dirigida=R, decision=D, enlaces=P["enlaces"])
        self.blocked("revision", apto=A, independiente=False)
        a = self.evaluada("apto", A)
        (self.path / "apto").write_text("{}")
        self.blocked("revision", apto=a)
        self.blocked("crear", listado=LIST, autorizado=True, limpio=False)
        self.blocked("crear", listado=LIST, autorizado=True, decision=dict(D, sensible=True))
        self.run_step("estado")
        self.run_step("renovar")
        self.run_step("dirigida")
        self.run_step("preparar", publico=dict(P, cambios="Final"), nivel="normal")
        self.run_step("cerrar", dirigida=R, decision=D, enlaces=P["enlaces"])
        q = self.request("crear", listado=LIST, autorizado=True)
        args = self.create()["argumentos"]
        self.assertEqual({"title", "body", "head", "base", "draft"}, set(args))
        self.assertIn("Final", args["body"])
        self.assertIn(P["enlaces"][0], args["body"])
        self.assertNotIn(str(self.path), str(args))
        with self.assertRaises(ValueError):
            pr_listo.registrar(q, self.path)
        self.assertNotIn("argumentos", json.dumps(self.run_step("estado")))

    def test_listado_y_respuesta(self):
        self.ready()
        self.create()
        for valor in (None, 1, "true"):
            self.blocked("respuesta", respuesta=dict(created=valor, number=7,
                         repository=G["repo"], headBranch=G["rama"]))
        out = self.run_step("respuesta", respuesta=dict(created=False, number=7,
                            repository=G["repo"], headBranch=G["rama"]))
        self.assertIs(out["created"], False)
        self.assertIsNone(out["hitos"]["listo"])
        for cambio in (dict(completa=False), dict(truncated=True), dict(nextCursor="otra"),
                       dict(estados="open"), dict(candidatos=[7], lecturas=[]),
                       dict(lecturas=[dict(PR, origen=None)]), dict(lecturas=[PR, PR]),
                       dict(lecturas=[dict(PR, estado="closed")]),
                       *(dict(lecturas=[dict(PR, **{k:"otra"})]) for k in pr_listo.FOTO)):
            out = self.run_step("conciliar", listado=dict(LIST, **cambio))
            self.assertIsNone(out["hitos"]["listo"])
            self.blocked("confirmar", pr=PR)
        self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
        self.run_step("conciliar", listado=dict(LIST, completa=False))
        self.blocked("confirmar", pr=PR)

    def test_identidad(self):
        for campo in ("base", "rama"):
            for valor in ("refs/heads/tema", "tmp/privado", "origin/tema", "heads/a",
                          "/Users/example", "file:///a", ".git", "a/.b", "a.lock/b", "a"*32):
                with self.assertRaises(ValueError):
                    pr_listo.validar_foto(dict(G, **{campo:valor}))
        for repo in ("o/r.git", "o/r/", "o/..", "/tmp", "o/r."):
            with self.assertRaises(ValueError):
                pr_listo.validar_foto(dict(G, repo=repo, origen=repo))
        self.g = dict(G, origen="fork/demo")
        self.blocked("inicio")
        self.g = dict(G, repo="ExAmple/ProJect", origen="ExAmple/ProJect", rama="Fix/a")
        self.version = 0
        self.run_step("inicio")
        self.run_step("dirigida")
        self.run_step("preparar", publico=dict(P, enlaces=[]), nivel="normal")
        self.run_step("cerrar", dirigida=R, decision=D, enlaces=[])
        self.create()
        self.run_step("respuesta")
        self.run_step("confirmar", pr=dict(PR, **self.g))
        self.run_step("revision", apto=A)
        self.run_step("entregar", **dict(T, pr=dict(PR, **self.g)))
        self.blocked("custodia", **E)
        recibo = Entrega(self.g["repo"], 7, G["head"], **REF).recibo
        self.run_step("custodia", **dict(E, recibo=recibo))
        self.g = dict(G, rama="Fix/a")
        self.version = 0
        self.blocked("inicio")
        self.assertEqual(2, len(list(self.path.rglob("*.sqlite"))))

    def test_politica(self):
        d = dict(D, perfil="evidencia", sensible=True, doble=True, verificado=True)
        self.ready(d)
        self.assertEqual(2, self.create()["argumentos"]["body"].count("pendiente sobre"))
        self.run_step("respuesta")
        self.run_step("confirmar", pr=PR)
        self.blocked("revision", apto=A)
        pair = dict(A, revisores=[V, dict(V, modelo="opus-5.5")], verificado="Verificado")
        for bad in (dict(head="d"*40), dict(hallazgos_abiertos=1),
                    dict(revisores=[V, dict(V, modelo="opus-5.5", veredicto="NO APTO")])):
            self.blocked("revision", apto=dict(pair, **bad))
        self.run_step("revision", apto=pair)
        t = dict(T, decision=d, apto=pair, autorizado_head=None)
        for bad in (dict(limpio=False), dict(independiente=False), dict(ci="desconocida"),
                    dict(pr=dict(PR, estado="closed"))):
            self.blocked("entregar", **dict(t, **bad))
        self.blocked("entregar", **dict(t, decision=dict(d, sensible=False)))
        self.run_step("estado")
        self.run_step("renovar")
        self.ready(d)
        self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
        self.run_step("revision", apto=pair)
        self.run_step("entregar", **t)

    def test_reclasificacion(self):
        self.confirmed()
        anterior = self.evidencia.copy()
        self.run_step("renovar")
        d = dict(D, nivel="alto", verificado=True)
        self.ready(d)
        self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
        self.blocked("revision", apto=anterior["apto"])
        self.blocked("revision", apto=A)
        par = dict(A, revisores=[V, dict(V, modelo="opus-5.5")], verificado="Verificado")
        self.run_step("revision", apto=par)
        t = dict(T, decision=d, apto=par)
        self.blocked("entregar", **dict(t, autorizado_head="e"*40))
        self.blocked("entregar", **dict(t, dirigida=anterior["dirigida"]))
        self.run_step("entregar", **t)
        self.run_step("renovar")
        self.ready(d)
        self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
        nuevo = self.evaluada("apto", par)
        (self.path / "apto").write_text(json.dumps(par) + " ")
        self.run_step("revision", apto=nuevo)
        self.blocked("entregar", **t)

    def test_respaldo(self):
        self.ready(dict(D, gpt="gpt-6.2-sol"))
        voto = dict(V, modelo="gpt-6.2-sol", veredicto="SIN DICTAMEN")
        r = self.run_step("revision", apto=dict(A, revisores=[voto], veredicto="SIN DICTAMEN"))
        self.assertIn("gpt-6.2-sol high, ronda 1, SIN DICTAMEN sobre", r["texto"])
        self.blocked("crear", autorizado=True, listado=LIST)

    def test_reloj(self):
        self.ready()
        a = self.create()
        self.run_step("sin_efecto", push=False, creacion=False, tiempos=dict(cliente=[15, 20]))
        self.run_step("conciliar", listado=LIST)
        old = self.evidencia.copy()
        self.run_step("renovar")
        self.ready()
        self.blocked("crear", listado=LIST, autorizado=True, **old)
        b = self.create()
        self.blocked("respuesta", tiempos=dict(cliente=[30, 20]))
        self.run_step("respuesta", tiempos=dict(cliente=[30, 50]), sesion="otra")
        self.run_step("confirmar", pr=PR)
        self.run_step("revision", apto=A)
        self.run_step("entregar", **T)
        self.run_step("custodia", **E)
        out = self.run_step("estado")
        previo, actual = out["historial"]
        self.assertEqual(a["intento"], previo["intento"])
        self.assertEqual(b["intento"], actual["intento"])
        self.assertEqual(5, previo["duracion_ns"]["cliente"])
        self.assertEqual(20, actual["duracion_ns"]["cliente"])
        self.assertEqual(a["hitos"]["commit"], actual["hitos"]["commit"])
        self.assertIsNone(actual["duracion_ns"]["respuesta"])
        self.assertIsNone(actual["duracion_ns"]["github"])
        self.assertEqual(-1, actual["duracion_ns"]["admision"])
        self.assertEqual(pr_listo.resumir([1, 4, 3, 2, None, -1]),
                         dict(n=4, faltantes=1, censura=1, p50=2, p90=4))
        self.assertIsNone(pr_listo.intervalo(dict(a=("h", "s", 5), b=("h", "s", 3)), "a", "b"))

    def test_push(self):
        for fallo in (True, False):
            self.setUp()
            self.ready()
            self.create()
            if fallo:
                self.run_step("sin_efecto", push=False, creacion=False)
            else:
                self.run_step("timeout")
            self.run_step("conciliar", listado=LIST)
            self.g = dict(G, head="e"*40)
            self.run_step("renovar")
            self.run_step("dirigida")
            self.run_step("preparar", publico=P, nivel="normal")
            self.run_step("cerrar", dirigida=dict(R, head=self.g["head"]), decision=D, enlaces=[])
            self.blocked("crear", listado=LIST, autorizado=True)

    def test_privado_cli(self):
        self.run_step("dirigida")
        for campo in ("titulo", "descripcion", "cambios"):
            for dato in (self.ultimo["trabajo"], REC, "Revisión: APTO", "/tmp/x"):
                self.blocked("preparar", publico=dict(P, **{campo:dato}), nivel="normal")
        p = subprocess.run([sys.executable, "-IB", str(ROOT/"scripts/pr_listo.py")],
                           input=json.dumps(self.request("preparar", nivel="normal",
                                            publico=dict(P, titulo="/tmp/secret"))),
                           capture_output=True, text=True,
                           env=dict(os.environ, XDG_STATE_HOME=str(self.path)))
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("secret", p.stdout)
        self.assertFalse(p.stderr)


    def test_paginas(self):
        for op in ("crear", "conciliar"):
            for renovar in (False, True):
                with self.subTest(op=op, renovar=renovar):
                    self.setUp()
                    self.ready()
                    parcial = dict(LIST, completa=False, truncated=True, nextCursor="dos")
                    self.assertNotIn("argumentos", self.run_step(op, listado=parcial, autorizado=True))
                    self.blocked("crear", listado=LIST, autorizado=True)
                    if renovar:
                        self.run_step("renovar")
                        self.ready()
                    self.assertEqual("libre", self.run_step("conciliar", listado=LIST)["estado"])
                    self.competir()

    def test_incertidumbre(self):
        for rows in ([], [PR], [PR, PR], [dict(PR, origen=None)], [dict(PR, estado="closed")]):
            self.setUp()
            self.ready()
            if not rows:
                self.create()
            self.run_step("conciliar", listado=dict(LIST, lecturas=rows))
            self.run_step("conciliar", listado=dict(LIST, completa=False))
            self.g = dict(G, destino="f"*40)
            self.run_step("renovar")
            self.ready()
            self.run_step("conciliar", listado=LIST)
            self.blocked("crear", listado=LIST, autorizado=True)

    def admitido(self):
        self.confirmed()
        self.run_step("entregar", **T)
        self.run_step("custodia", **E)
        lote = clave("tren", G["repo"], G["destino"], [REC])
        self.run_step("admision", **E, lote=lote)
        return lote

    def test_rearme(self):
        for base, gen in ((G["destino"], 1), ("d"*40, 0)):
            with self.subTest(base=base):
                self.setUp()
                anterior = self.admitido()
                self.g = dict(G, destino=base)
                nuevo = clave("tren", G["repo"], base, [REC], *([gen] if gen else []))
                datos = dict(E, lote=nuevo, relevo=anterior, retirado=True,
                             recibos=[REC], generacion_lote=gen)
                self.blocked("admision", **E, lote=nuevo)
                for bad in (dict(relevo="otro"), dict(retirado=False), dict(recibos=["f"*64]),
                            dict(lote="ajeno"), dict(modo="sombra"), dict(numero=8),
                            dict(generacion_lote=2), dict(recibo="d"*64)):
                    self.blocked("admision", **dict(datos, **bad))
                self.run_step("admision", **datos)
                self.g = dict(G, destino="e"*40, ancestro=G["head"])
                for lote in (anterior, "otro"):
                    self.blocked("merge", **E, lote=lote, promovido=self.g["destino"])
                self.blocked("merge", **E, lote=nuevo, promovido=base)
                self.run_step("merge", **E, lote=nuevo, promovido=self.g["destino"])
                g = self.run_step("estado")["historial"][-1]
                self.assertEqual([anterior, nuevo], g["lotes"])
                self.assertEqual(1, len(g["entregas"]))

    def test_admision_tardia(self):
        for gen in (0, 1):
            with self.subTest(generacion=gen):
                self.setUp()
                if gen:
                    anterior = self.admitido()
                    relevo = dict(relevo=anterior, retirado=True)
                    base = G["destino"]
                else:
                    self.confirmed()
                    self.run_step("entregar", **T)
                    self.run_step("custodia", **E)
                    relevo = {}
                    base = "d"*40
                primero = self.ultimo["hitos"]
                lote = clave("tren", G["repo"], base, [REC], *([gen] if gen else []))
                self.g = dict(G, destino="e"*40, ancestro=G["head"])
                datos = dict(E, lote=lote, base_lote=base, recibos=[REC],
                             generacion_lote=gen, **relevo)
                ingreso = self.run_step("admision", **datos)["hitos"]["admision"]
                self.assertTrue(ingreso)
                if gen:
                    self.assertEqual(primero["admision"], ingreso)
                merge = dict(E, lote=lote, promovido=self.g["destino"], aterrizado=True)
                self.assertEqual("merged", self.run_step("merge", **merge)["estado"])
                final = self.run_step("estado")
                self.assertEqual("merged", final["estado"])
                self.assertEqual(primero["listo"], final["hitos"]["listo"])
                self.assertEqual(ingreso, final["hitos"]["admision"])
                self.assertEqual(1, final["resumen_ns"]["merge"]["n"])
                self.assertEqual(1, len(final["historial"][-1]["entregas"]))

    def test_prueba_lote(self):
        self.confirmed()
        self.run_step("entregar", **T)
        self.run_step("custodia", **E)
        base = "d"*40
        lote = clave("tren", G["repo"], base, [REC])
        datos = dict(E, lote=lote, base_lote=base, recibos=[REC], generacion_lote=0)
        self.g = dict(G, destino="e"*40, ancestro=G["head"])
        for cambio in (dict(lote="otro"), dict(base_lote=G["destino"]), dict(recibos=[]),
                       dict(generacion_lote=1), dict(recibo="f"*64), dict(modo="sombra")):
            self.blocked("admision", **dict(datos, **cambio))
        self.blocked("admision", lote=lote, **E)
        self.run_step("admision", **datos)
        self.blocked("merge", **E, lote=lote, promovido=self.g["destino"])
        self.blocked("merge", **E, lote=lote, promovido=self.g["destino"], aterrizado=False)
        self.g = dict(self.g, destino=base)
        self.blocked("merge", **E, lote=lote, promovido=base, aterrizado=True)
        self.assertIsNone(self.run_step("estado")["hitos"]["merge"])

    def test_admision_historica(self):
        lote = self.admitido()
        self.g = dict(G, destino="e"*40, ancestro=G["head"])
        with sqlite3.connect(next(self.path.rglob("*.sqlite"))) as db:
            entrada, estado = db.execute("SELECT entrada,estado FROM diario WHERE version=?",
                                         (self.version,)).fetchone()
            s = json.loads(estado)
            s.pop("base_explicita", None)
            s["base_lote"] = self.g["destino"]
            db.execute("UPDATE diario SET entrada=?, estado=? WHERE version=?",
                       (json.dumps(dict(json.loads(entrada), foto=self.g)), json.dumps(s), self.version))
        primero = self.run_step("estado")["hitos"]["admision"]
        datos = dict(E, lote=lote, promovido=self.g["destino"], aterrizado=True)
        self.blocked("merge", **datos)
        self.blocked("merge", **datos, base_lote="d"*40, recibos=[REC], generacion_lote=0)
        self.run_step("merge", **datos, base_lote=G["destino"], recibos=[REC], generacion_lote=0)
        self.assertEqual(primero, self.run_step("estado")["hitos"]["admision"])

    def test_estado_privado(self):
        db = next(self.path.rglob("*.sqlite"))
        db.chmod(0o400)
        self.assertEqual(1, self.run_step("estado")["version"])
        for raiz in (self.path/"ausente", self.path/"corrupto"):
            carpeta = raiz/db.parent.name
            carpeta.mkdir(mode=0o700, parents=True)
            archivo = carpeta/db.name
            if raiz.name == "corrupto":
                archivo.write_bytes(b"diario invalido")
            p = subprocess.run([sys.executable, "-IB", str(ROOT/"scripts/pr_listo.py")],
                               input=json.dumps(self.request("estado"))+"\n", capture_output=True,
                               text=True, env=dict(os.environ, XDG_STATE_HOME=str(raiz)))
            self.assertEqual(2, p.returncode)
            self.assertNotIn(str(raiz), p.stdout)
            self.assertFalse(p.stderr)
            self.assertEqual(raiz.name == "corrupto", archivo.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "corte con SIGXFSZ en Linux")
    def test_rollback_cli(self):
        script = str(ROOT/"scripts/pr_listo.py")
        corte = """
import resource, runpy, signal, sys
limite = int(sys.argv[2])
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_FSIZE, (limite, limite))
signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
runpy.run_path(sys.argv[1], run_name="__main__")
"""
        for respuesta in (True, False):
            with self.subTest(respuesta=respuesta):
                self.setUp()
                self.ready()
                self.create()
                if respuesta:
                    self.run_step("respuesta")
                previo = self.run_step("estado")
                self.assertEqual(7 if respuesta else 6, previo["version"])
                db = next(self.path.rglob("*.sqlite"))
                env = dict(os.environ, XDG_STATE_HOME=str(self.path))
                q = (self.request("confirmar", pr=dict(PR, borrador=True)) if respuesta
                     else self.request("respuesta"))
                q["sesion"] = "s" * (2 * db.stat().st_size)
                p = subprocess.run([sys.executable, "-IB", "-c", corte, script, str(db.stat().st_size)],
                                   cwd=self.path, env=env, input=json.dumps(q)+"\n",
                                   capture_output=True, text=True)
                self.assertEqual(-signal.SIGXFSZ, p.returncode, p.stderr)
                journal = Path(str(db)+"-journal")
                self.assertEqual("d9d505f920a163d7", journal.read_bytes()[:8].hex())

                def consultar():
                    p = subprocess.run([sys.executable, "-IB", script], env=env,
                                       input=json.dumps(self.request("estado"))+"\n",
                                       capture_output=True, text=True)
                    self.assertEqual(0, p.returncode, p.stdout)
                    self.assertEqual(previo, json.loads(p.stdout))
                    self.assertNotIn("argumentos", previo)

                if respuesta:
                    consultar()
                else:
                    with ThreadPoolExecutor(2) as pool:
                        lectores = [pool.submit(consultar) for _ in range(2)]
                        for lector in lectores:
                            lector.result()
                consultar()
                self.blocked("crear", listado=LIST, autorizado=True)
                if not respuesta:
                    self.run_step("respuesta")
                self.assertEqual("listo", self.run_step("confirmar", pr=PR)["estado"])

    def test_disponibilidad(self):
        lote = self.admitido()
        version = self.version
        for cambio in (dict(head="d"*40), dict(base="otra")):
            self.g = dict(G, **cambio)
            out = self.run_step("estado")
            self.assertEqual(version, out["version"])
            self.assertTrue(out.get("invalidada"))
            self.assertNotEqual("listo", out["estado"])
            self.assertNotEqual("listo", out["historial"][-1]["estado"])
        self.g = dict(G, destino="e"*40, ancestro=G["head"])
        out = self.run_step("estado")
        self.assertFalse(out.get("invalidada"))
        self.assertIsNone(out["hitos"]["merge"])
        self.assertNotEqual("listo", out["estado"])
        self.assertEqual("merged", self.run_step("merge", **E, lote=lote, promovido=self.g["destino"])["estado"])
        out = self.run_step("estado")
        self.assertEqual("merged", out["estado"])
        self.assertEqual("merged", out["historial"][-1]["estado"])
        self.assertTrue(out["hitos"]["listo"])

    def test_fusion(self):
        lote = self.admitido()
        self.g = dict(G, destino="e"*40, ancestro=G["head"])
        self.run_step("merge", **E, lote=lote, promovido=self.g["destino"])
        self.assertEqual("merged", self.run_step("estado")["estado"])

    def test_trabajo(self):
        for sesion in ("uno", "dos"):
            self.setUp()
            self.g = dict(G, head=G["ancestro"])
            self.version = 0
            self.path = self.path / "otro"
            self.path.mkdir()
            self.run_step("inicio", sesion=sesion)
            self.g = G
            self.run_step("renovar")
            self.confirmed()
            self.run_step("renovar")
            self.ready()
            self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
            out = self.run_step("estado")
            for k in ("trabajo", "hasta_listo"):
                r = out["resumen_ns"][k]
                self.assertEqual((int(sesion == "uno"), int(sesion != "uno"), 0),
                                 (r["n"], r["faltantes"], r["censura"]))
            self.assertEqual(out, self.run_step("estado"))

    def test_intentos(self):
        for sesion in ("uno", "dos"):
            self.setUp()
            self.confirmed()
            self.run_step("renovar")
            self.ready()
            self.run_step("revision", apto=A)
            fuente = "clock_gettime_ns" if sys.platform == "darwin" and sys.version_info < (3, 10) else "monotonic_ns"
            with patch.object(time, fuente, side_effect=[10000, 13000, 135000, 136000]):
                self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
                self.run_step("entregar", **T)
                self.run_step("entregar", **T, sesion=sesion)
                self.run_step("custodia", **E, sesion=sesion)
            out = self.run_step("estado")
            g = out["historial"][-1]
            self.assertEqual(3000, g["duracion_ns"]["entrega"])
            self.assertEqual(1000, g["duracion_ns"]["custodia"])
            self.assertEqual([-1, 1000], [e["custodia_ns"] for e in g["entregas"]])
            self.assertEqual(122000 if sesion == "uno" else None, g["entregas"][1]["reiteracion_ns"])
            self.assertEqual(pr_listo.resumir([-1, 1000]), out["resumen_ns"]["custodia"])

    def test_vigencia(self):
        for op, cambio, datos in (
            ("crear", dict(D, nivel="alto", doble=True, verificado=True, pendiente=False),
             dict(listado=LIST, autorizado=True)),
            ("entregar", dict(D, sensible=True), T)):
            for releer in (True, False):
                with self.subTest(op=op, releer=releer):
                    self.setUp()
                    self.ready() if op == "crear" else self.confirmed()
                    for mala in (dict(D, sensible=1), dict(D, nivel="alto"),
                                 dict(datos=cambio, evaluacion={})):
                        self.blocked(op, **dict(datos, decision=mala))
                    self.assertFalse(self.run_step("estado").get("invalidada"))
                    self.blocked(op, **dict(datos, decision=cambio))
                    if releer:
                        self.run_step("estado")
                    self.blocked(op, **datos)
                    self.assertTrue(self.run_step("estado")["invalidada"])
                    self.run_step("renovar")
                    self.ready(cambio)
                    if op == "crear":
                        self.blocked("crear", **datos, decision=cambio)
                        self.run_step("revision", apto=dict(A, revisores=[V, dict(V, modelo="opus-5.5")],
                                                           verificado="Verificado"))
                        self.assertIn("argumentos", self.create())
                    else:
                        self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
                        self.run_step("revision", apto=A)
                        self.run_step(op, **dict(datos, decision=cambio))

    def test_intencion_pendiente(self):
        self.ready()
        self.create()
        self.blocked("conciliar", listado=LIST, decision=dict(D, sensible=True))
        self.run_step("estado")
        self.run_step("renovar")
        self.ready(dict(D, sensible=True))
        self.run_step("conciliar", listado=LIST)
        self.blocked("crear", listado=LIST, autorizado=True)
        self.run_step("conciliar", listado=dict(LIST, lecturas=[PR]))
        self.run_step("revision", apto=A)
        self.run_step("entregar", **dict(T, decision=dict(D, sensible=True)))
        self.blocked("entregar", **T)
        self.run_step("estado")
        self.run_step("custodia", **E)

    def test_historico(self):
        self.ready()
        self.create()
        self.run_step("respuesta", tiempos=dict(cliente=[100, 140]))
        self.run_step("confirmar", pr=PR)
        db = sqlite3.connect(next(self.path.rglob("*.sqlite")))
        try:
            for version, estado in db.execute("SELECT version, estado FROM diario").fetchall():
                s = json.loads(estado)
                s.pop("reloj", None)
                db.execute("UPDATE diario SET estado=?, mono=? WHERE version=?",
                           (json.dumps(s), version*10, version))
            db.commit()
        finally:
            db.close()
        out = self.run_step("estado")
        self.assertIsNone(out["historial"][0]["duracion_ns"]["hasta_listo"])
        self.assertEqual(40, out["historial"][0]["duracion_ns"]["cliente"])
        self.assertEqual(1, out["resumen_ns"]["trabajo"]["faltantes"])

    def test_cotas_cli(self):
        self.path = self.path / "cli"
        self.path.mkdir()
        self.version = 0
        ventanas = {}

        def paso(op, **datos):
            q = self.request(op, **datos)
            a = time.monotonic_ns()
            p = subprocess.run([sys.executable, "-IB", str(ROOT/"scripts/pr_listo.py")],
                               input=json.dumps(q)+"\n", text=True, capture_output=True,
                               env=dict(os.environ, XDG_STATE_HOME=str(self.path)))
            b = time.monotonic_ns()
            self.assertEqual(0, p.returncode, p.stdout)
            self.ultimo = json.loads(p.stdout)
            self.version = self.ultimo["version"]
            self.intento = self.ultimo.get("intento")
            self.evidencia.update({k:q[k] for k in ("dirigida", "decision", "apto") if k in q})
            for k, utc in self.ultimo["hitos"].items():
                if utc is not None:
                    ventanas.setdefault(k, (a, b))
            return a, b

        paso("inicio")
        paso("commit", sha=G["head"])
        paso("dirigida")
        paso("preparar", publico=P, nivel="normal")
        paso("cerrar", dirigida=R, decision=D, enlaces=[])
        paso("crear", listado=LIST, autorizado=True)
        paso("respuesta", tiempos=dict(cliente=[100, 120]))
        paso("confirmar", pr=dict(PR, borrador=True))
        paso("confirmar", pr=PR)
        paso("revisar")
        paso("revision", apto=A)
        primera = paso("entregar", **T)
        segunda = paso("entregar", **T)
        paso("custodia", **E)
        paso("admision", **E)
        self.g = dict(G, destino="e"*40, ancestro=G["head"])
        paso("merge", **E, promovido=self.g["destino"])
        paso("estado")
        g = self.ultimo["historial"][0]
        self.assertEqual(20, g["duracion_ns"]["cliente"])
        for k, (a, b) in pr_listo.TRAMOS.items():
            with self.subTest(tramo=k):
                inicio = segunda if k == "custodia" else ventanas[a]
                fin = ventanas[b]
                valor = g["duracion_ns"][k]
                self.assertIsNotNone(valor)
                self.assertLessEqual(max(0, fin[0]-inicio[1]), valor)
                self.assertLessEqual(valor, fin[1]-inicio[0])
                self.assertEqual(pr_listo.resumir([valor, -1] if k == "custodia" else [valor]),
                                 self.ultimo["resumen_ns"][k])
        demora = g["entregas"][1].get("reiteracion_ns")
        self.assertIsNotNone(demora)
        self.assertTrue(segunda[0]-primera[1] <= demora <= segunda[1]-primera[0])

if __name__ == "__main__":
    unittest.main()
