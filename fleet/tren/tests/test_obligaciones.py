"""Negativas por recibo, CI y barreras del transporte con Git y API sintéticos."""
from contextlib import contextmanager
import json
import unittest
from unittest.mock import patch

import test_barrera_ci as b
from dominio import (Certificado, Motivo, Rechazado, Retenido, Terminal, admision_entrada,
                     clave, recibo_ci)


@contextmanager
def escenario():
    a = b.Barrera()
    try:
        a.setUp()
        yield a
    finally:
        a.doCleanups()


def certificado(a, custodia):
    if custodia:
        return a.certificar()
    for pr, _ in a.miembros:
        (a.raiz / f"apto-{pr}.json").rename(a.raiz / f"sin-{pr}")
    (a.raiz / "producto-rojo").rename(a.raiz / "ok")
    a.agregar(9)
    for t in range(100, 150, 10):
        a.ctx.tick(t)
    c = a.estado().trenes[-1].fase
    a.assertIsInstance(c, Certificado)
    return c


@contextmanager
def respuestas(a, mutar, pr=9):
    api = a.ctx.observador.api
    vistas = []

    def leer(endpoint, *args, **kwargs):
        doc = api(endpoint, *args, **kwargs)
        if endpoint.endswith(f"/pulls/{pr}"):
            vistas.append(doc)
            mutar(len(vistas), doc)
        return doc

    with patch.object(a.ctx.observador, "api", side_effect=leer):
        yield vistas


def destino(i, doc):
    if i == 2:
        doc["base"]["ref"] = "release"


class Obligaciones(unittest.TestCase):
    def rechazo(self, a, recibo, motivo=Motivo.BASE):
        a.reiniciar()
        for t in range(640, 1960, 120):
            a.ctx.tick(t)
        e = next(e for e in a.estado().entradas if e.entrega.recibo == recibo)
        self.assertEqual(e.admision, Rechazado(motivo))
        self.assertEqual(a.avisos("avisar-caducidad"), [clave("caduca", recibo)])
        a.comprobar_envios(0)

    def test_pausa_y_levantamiento(self):
        for custodia in (True, False):
            for levantar in (False, True):
                with self.subTest(custodia=custodia, levantar=levantar), escenario() as a:
                    certificado(a, custodia)
                    recibo, = a.estado().trenes[-1].recibos
                    a.orden(390 if levantar else 500, "pausa", "--minutos", "10" if levantar else "1")
                    if levantar:
                        a.ctx.tick(400)
                        a.orden(500, "pausa", "--levantar")
                    with respuestas(a, destino) as vistas:
                        a.ctx.tick(520)
                    self.assertEqual([v["base"]["ref"] for v in vistas], ["main", "release"])
                    pausa = a.estado().pausa
                    self.assertEqual(pausa and pausa.hasta, None if levantar else 580)
                    self.rechazo(a, recibo)

    def test_segunda_muerte(self):
        for custodia in (True, False):
            for rechazo in (False, True):
                with self.subTest(custodia=custodia, rechazo=rechazo), escenario() as a:
                    certificado(a, custodia)
                    recibo, = a.estado().trenes[-1].recibos
                    if rechazo:
                        (a.raiz / "rechazar-push").touch()
                    a.cortar(400, "efecto-ejecutado" if rechazo else "antes-ejecutar")
                    if rechazo:
                        (a.raiz / "rechazar-push").rename(a.raiz / "ya")
                    hijo = b.activo.ActivoTests.hijo(a, """
from test_barrera_ci import ContextoR1, cambiar_destino
import os
ctx = ContextoR1(sys.argv[3])
cambiar_destino(ctx, "release", 1)
def frontera(nombre, efecto):
    if nombre == "resultado-guardado" and efecto.tipo == "promover":
        os._exit(78)
ctx.tick(520, frontera=frontera)
""")
                    out, err = hijo.communicate(timeout=60)
                    self.assertEqual(hijo.returncode, 78, out + err)
                    with a.ledger() as diario:
                        fila, = diario.outbox(b.REPO)
                        self.assertEqual(json.loads(fila["resultado"])["observacion"]["main"]["_tipo"], "EnBase")
                    self.rechazo(a, recibo)

    def test_incierto(self):
        from git_ops import FalloGit
        for custodia in (False, True):
            for habilitado in (False, True):
                for lectores in (1, 8):
                    with self.subTest(custodia=custodia, opcion=habilitado, n=lectores), escenario() as a:
                        c = certificado(a, custodia)
                        a.ctx.config["apartar_diagnosticos"] = habilitado
                        tren = a.estado().trenes[-1]
                        a.cortar(400, "antes-ejecutar")
                        a.reiniciar()
                        a.ctx.observador.paralelas = lectores
                        leer = a.ctx.git.leer_ref
                        fallos = []

                        def fallo(ref, *args, **kw):
                            if ref == "refs/heads/main" and len(vistas) == 2:
                                fallos.append(ref)
                                raise FalloGit("sin respuesta")
                            return leer(ref, *args, **kw)

                        with respuestas(a, destino) as vistas, patch.object(a.ctx.git, "leer_ref", fallo):
                            a.ctx.tick(520)
                        self.assertTrue(fallos)
                        self.assertFalse(a.avisos("avisar-caducidad"))
                        self.rechazo(a, tren.recibos[0])
                        if a.estado().pausa:
                            a.orden(1970, "juicio", "--decision", "abortar", "--tren", tren.id)
                            a.ctx.tick(1980)
                        head = a.agregar(9, archivo="nuevo", padre=a.estado().entradas[-1].entrega.head)
                        for t in range(2000, 3400, 120):
                            a.ctx.tick(t)
                        self.assertNotEqual(a.remoto(), c.B)
                        self.assertEqual(a.comando(a.origen, "merge-base", head, "main"), head)
                        self.assertNotIn(tren.recibos[0], a.estado().trenes[-1].recibos)
                        a.comprobar_envios(1)

    def test_rojo_propio(self):
        for cambio in ("apto", "base", "refresco", "estable"):
            with self.subTest(cambio=cambio), escenario() as a:
                a.certificar()
                a.reiniciar()
                anterior = a.ultimo_rojo(400, False)
                ruta = a.raiz / "ci-r1.json"
                ruta.rename(a.raiz / "anterior")
                for t in range(520, 1120, 120):
                    a.ctx.tick(t)
                tren = a.estado().trenes[-1]
                self.assertEqual(a.estado().entradas[-1].rearme_ci, anterior.id)
                ref = f"tren/{tren.id}-ci-1"
                head = tren.fase.C
                self.assertEqual(a.ctx.git.leer_ref("refs/heads/" + ref), head)
                apto = a.raiz / "apto-9.json"
                doc = json.loads(apto.read_text())

                def mover():
                    base = a.commit({"comun": "base\n", "otro": "cambio"}, (a.B,))
                    a.push(base, "refs/heads/main")
                    a.ctx.config["base"] = base
                    doc["dependencias"]["base"] = base
                    apto.write_text(json.dumps(doc))

                def checks(*xs):
                    ruta.write_text(json.dumps(dict(head=head, checks=[
                        dict(b.check(x, 2, i), head_sha=head) for i, x in enumerate(xs, 1)],
                        suites=[dict(id=2, head_sha=head, head_branch=ref)])))

                observar = a.ctx.observador.observar
                lecturas = []

                def observar_ci(*args, **kwargs):
                    if kwargs.get("conservar_transporte"):
                        mover()
                        checks("success", "failure")
                    obs = observar(*args, **kwargs)
                    lecturas.append((obs.ci_recibo, obs.ci_candidato))
                    return obs

                if cambio == "base":
                    mover()
                if cambio == "apto":
                    apto.rename(a.raiz / "ausente")
                checks("success", "failure" if cambio != "refresco" else "success")
                with patch.object(a.ctx.observador, "observar", observar_ci):
                    a.ctx.tick(1240)
                self.assertEqual(lecturas[-1], (recibo_ci(tren), "rojo"))
                if cambio == "refresco":
                    self.assertEqual(lecturas[0], (recibo_ci(tren), "verde"))
                apto.write_text(json.dumps(doc))
                checks("success", "failure", "success")
                a.reiniciar()
                externa = False
                for t in range(1360, 2800, 120):
                    a.ctx.tick(t)
                    if a.estado().pausa and a.estado().pausa.motivo == "escritor-externo":
                        externa = True
                        a.orden(t + 10, "juicio", "--decision", "reanudar", "--tren", tren.id)
                self.assertEqual(externa, cambio == "refresco")
                self.assertEqual(a.original(tren.id).fase, Terminal("DEVUELTO"))
                self.assertEqual(a.avisos("devolver"), [clave("devolver", tren.id, tren.recibos[0])])
                a.sin_envio(a.ctx.config["base"])

    def test_identidad(self):
        with escenario() as a:
            a.certificar()
            estado = a.estado()
            entrada = estado.entradas[-1]
            for n in (1, 2):
                for campo, valor in (("number", 8), ("number", True), ("id", None), ("id", False),
                                     ("state", "unknown"), ("base.ref", "bad..ref"), ("head.sha", "x"),
                                     ("base.sha", "x"), ("base.repo", {"full_name": "otro/proyecto"})):
                    def invalida(i, doc):
                        if i == n:
                            doc["base"]["ref"] = "release"
                            ruta = campo.split(".")
                            objeto = doc if len(ruta) == 1 else doc[ruta[0]]
                            objeto[ruta[-1]] = valor

                    with self.subTest(campo=campo, n=n), respuestas(a, invalida) as vistas:
                        obs = a.ctx.observador.observar(estado, 520)
                        self.assertEqual(len(vistas), n)
                        v, = [v for v in obs.prs if v.pr == 9]
                        self.assertEqual(admision_entrada(entrada, {v.recibo: v}, obs), Retenido(Motivo.INCIERTO))

    def test_ultima_restriccion(self):
        cambios = ({"labels": [{"name": "alto-riesgo"}]}, {"mergeable": None},
                   {"mergeable": False}, {"number": 8}, {"id": 78}, {"labels": [{"name": 5}]},
                   {"state": "unknown"}, {"changed_files": 2})
        for n in (1, 2, 3, 4):
            for cambio in cambios:
                with self.subTest(n=n, cambio=cambio), escenario() as a:
                    a.certificar()
                    a.ctx.observador.paralelas = 1 if n % 2 else 8

                    def alterar(i, doc):
                        doc["head"]["repo"] = {"full_name": "fork/proyecto"}
                        if i == n or (n == 3 and "id" in cambio and i == 4):
                            doc.update(cambio)

                    with respuestas(a, alterar) as vistas:
                        a.ctx.tick(520)
                    self.assertLessEqual(n, len(vistas))
                    self.assertLessEqual(len(vistas), 4)
                    a.comprobar_envios(0)
                    self.assertFalse(a.avisos("avisar-caducidad"))
                    a.reiniciar()
                    for t in range(640, 2200, 120):
                        a.ctx.tick(t)
                    self.assertEqual(a.estado().trenes[-1].fase, Terminal("ATERRIZADO"))
                    a.comprobar_envios(1)

    def test_ventana_oculta(self):
        for indice in range(3):
            for rama in (None, "", "main", "ausente", "futura", "vencida", "ilegible"):
                with self.subTest(indice=indice, rama=rama), escenario() as a:
                    a.preparar()
                    pr, head = a.miembros[indice]
                    a.ctx.config["heads_autorizados"] = [dict(head=head, ventana=dict(
                        inicio="2020-01-01T00:00:00Z", fin="2040-01-01T00:00:00Z"))]

                    ventana = a.ctx.config["heads_autorizados"][0]["ventana"]
                    if rama == "futura":
                        ventana["inicio"] = "2039-01-01T00:00:00Z"
                    if rama == "vencida":
                        ventana["fin"] = "2021-01-01T00:00:00Z"
                    if rama == "ilegible":
                        ventana["fin"] = "ilegible"

                    def cambiar(i, doc):
                        if rama == "ausente":
                            doc["base"].pop("ref")
                        elif rama not in ("futura", "vencida", "ilegible"):
                            doc["base"]["ref"] = rama

                    with respuestas(a, cambiar, pr) as vistas:
                        a.ctx.tick(300)
                    self.assertTrue(vistas)
                    self.assertFalse(a.eventos("liberacion-confirmada"))
                    self.assertIsNotNone(a.estado().pausa)

    def test_recuperar_ci_sin_custodia(self):
        from dominio import ResultadoCI
        for lectura in ("rojo", "pendiente", "ilegible"):
            with self.subTest(lectura=lectura), escenario() as a:
                c = certificado(a, False)
                a.ctx.config.pop("apartar_diagnosticos")
                a.reiniciar()
                tren = a.estado().trenes[-1]
                consultas = []
                ci = a.ctx.observador.ci

                def consultar(repo, head, ref=None):
                    if head == c.C:
                        consultas.append(head)
                        if len(consultas) == 2:
                            return ResultadoCI(lectura, ("gate",) if lectura == "rojo" else ())
                    return ci(repo, head, ref)

                with patch.object(a.ctx.observador, "ci", consultar):
                    a.ctx.tick(400)
                self.assertEqual(len(consultas), 2)
                self.assertEqual(a.eventos("efecto-fallido")[-1]["resultado"]
                                 ["observacion"]["main"]["ci"]["estado"], lectura)
                a.reiniciar()
                with respuestas(a, destino) as vistas:
                    a.ctx.tick(520)
                self.assertEqual([v["base"]["ref"] for v in vistas], ["main", "release"])
                self.rechazo(a, tren.recibos[0])
