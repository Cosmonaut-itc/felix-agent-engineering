"""Recuperar el juicio de CI y la preparación tras perder un proceso."""
import json
import sys
import unittest
from unittest.mock import patch

import test_barrera_ci as b
from compactacion_ledger import compactar
from dominio import Motivo, Rechazado, Terminal, clave, rama_ci
from obligaciones import pendientes
from test_obligaciones import certificado, escenario


def cortar(a, cuando, punto):
    a.reiniciar()
    hijo = b.activo.ActivoTests.hijo(a, """
from test_barrera_ci import ContextoR1
import os
def frontera(nombre, efecto):
    if nombre == sys.argv[5]:
        os._exit(78)
ContextoR1(sys.argv[3]).tick(int(sys.argv[4]), frontera=frontera)
""", str(cuando), punto)
    a.addCleanup(lambda: hijo.poll() is None and hijo.kill())
    out, err = hijo.communicate(timeout=60)
    a.assertEqual(hijo.returncode, 78, out + err)


def suite(a, producto, lote=False):
    if producto == "rojo":
        for pr, _ in a.miembros[::2]:
            (a.raiz / f"apto-{pr}.json").rename(a.raiz / f"sin-{pr}")
        pulsos = (420, 540, 660)
    else:
        a.preparar()
        a.agregar(9)
        if lote:
            a.agregar(10)
        pulsos = (300, 420, 540, 660)
    for t in pulsos:
        a.ctx.tick(t)
    if producto == "incompleto":
        (a.raiz / "suite-75").touch()
    a.ctx.tick(780)
    if producto == "incompleto":
        (a.raiz / "suite-75").rename(a.raiz / "anterior")
    with a.ledger() as diario:
        fila, = diario.outbox(b.REPO)
        obs = json.loads(fila["resultado"])["observacion"]
        a.assertEqual(obs["ci_candidato"], "verde")
        resultado = obs["resultado_suite"]
        a.assertEqual(resultado.get("veredicto", resultado["_tipo"].lower()), producto)
    tren = a.estado().trenes[-1]
    a.assertEqual(tren.fase_desde, 780)
    return tren


def rojo(a, tren):
    a.reiniciar()
    c = tren.fase.candidato.C
    ref = "tren/" + rama_ci(tren)
    a.assertEqual(a.ctx.git.leer_ref("refs/heads/" + ref), c)
    ruta = a.raiz / "ci-r1.json"
    ruta.write_text(json.dumps(dict(head=c, checks=[dict(b.check("timed_out"), head_sha=c)],
                                    suites=[dict(id=1, head_sha=c, head_branch=ref)])))
    a.assertEqual(a.ctx.observador.ci_candidato(a.estado())[1].estado, "rojo")
    return ruta


class Recuperacion(unittest.TestCase):
    def test_suite_sin_acuse_al_vencer(self):
        with escenario() as a:
            for t in (100, 110, 120):
                a.ctx.tick(t)
            a.cortar(130, "efecto-ejecutado", "iniciar-suite")
            tren = a.estado().trenes[-1]
            rojo(a, tren)
            a.ctx.tick(90000)
            self.assertEqual(a.original(tren.id).fase, Terminal("REARMAR"))
            self.assertEqual([e.rearme_ci for e in a.estado().entradas], [tren.id] * 3)
            self.assertFalse(a.avisos("avisar-relegacion"))

    def test_rojo_al_recoger_suite(self):
        for producto, hora, muerte in (("verde", 6779, False), ("rojo", 6780, False),
                                       ("verde", 6781, False), ("incompleto", 6900, False),
                                       ("rojo", 6900, True)):
            with self.subTest(producto=producto, hora=hora, muerte=muerte), escenario() as a:
                tren = suite(a, producto)
                ruta = rojo(a, tren)
                if muerte:
                    cortar(a, 900, "evidencia-guardada")
                    with a.ledger() as diario:
                        self.assertIn(("rojo", tren.id), pendientes(diario.db, b.REPO))
                    ruta.rename(a.raiz / "primera")
                a.reiniciar()
                a.ctx.tick(hora)
                if not muerte:
                    ruta.rename(a.raiz / "primera")
                self.assertEqual(a.original(tren.id).fase, Terminal("REARMAR"))
                entrada, = [e for e in a.estado().entradas if e.entrega.recibo in tren.recibos]
                self.assertEqual(entrada.rearme_ci, tren.id)
                self.assertFalse(a.avisos("avisar-relegacion"))
                for paso in (120, 240, 360):
                    a.ctx.tick(hora + paso)
                segundo = a.estado().trenes[-1]
                self.assertEqual((segundo.recibos, segundo.fase.solicitud), (tren.recibos, 1))
                rojo(a, segundo)
                a.ctx.tick(hora + 480)
                ruta.rename(a.raiz / "segunda")
                for paso in range(600, 1800, 120):
                    a.reiniciar()
                    a.ctx.tick(hora + paso)
                self.assertEqual(a.original(segundo.id).fase, Terminal("DEVUELTO"))
                self.assertEqual(a.avisos("devolver"), [clave("devolver", segundo.id, tren.recibos[0])])
                a.sin_envio(a.B)

    def test_abortar_rama_ocupada_con_rechazo_y_reincidencia(self):
        for lote in (False, True):
            with self.subTest(lote=lote), escenario() as a:
                self.comprobar_aborto(a, lote)

    def comprobar_aborto(self, a, lote):
        primero = suite(a, "incompleto", lote)
        self.assertEqual(len(primero.recibos), 2 if lote else 1)
        ruta = rojo(a, primero)
        a.ctx.tick(900)
        ruta.rename(a.raiz / "primera")
        for t in (1020, 1140):
            a.ctx.tick(t)
        a.cortar(1260, "efecto-ejecutado", "solicitar-ci")
        a.reiniciar()
        segundo = a.estado().trenes[-1]
        c = segundo.fase.candidato.C
        ref = "refs/heads/tren/" + rama_ci(segundo)
        api = a.ctx.observador.api

        def consultar(ep, *args, **kwargs):
            doc = api(ep, *args, **kwargs)
            if ep.endswith("/pulls/9"):
                doc["base"]["ref"] = "release"
            if f"/commits/{c}/check-runs?" in ep:
                for check in doc[0]["check_runs"]:
                    check.update(conclusion="timed_out", head_sha=c)
            if f"/commits/{c}/check-suites?" in ep:
                a.comando(a.origen, "update-ref", ref, a.B, c)
            return doc

        with patch.object(a.ctx.observador, "api", consultar):
            a.ctx.tick(1380)
        self.assertEqual(a.estado().pausa.motivo, "rama-tren-ocupada")
        with a.ledger() as diario:
            hechos = pendientes(diario.db, b.REPO)
            self.assertIn(("rojo", segundo.id), hechos)
            self.assertEqual(hechos["rojo", segundo.id]["miembros"],
                             [[r, primero.id] for r in segundo.recibos])
        self.assertEqual([e.rearme_ci for e in a.estado().entradas
                          if e.entrega.recibo in segundo.recibos], [primero.id] * len(segundo.recibos))
        self.assertEqual(compactar()[0], 0)
        a.reiniciar()
        a.ctx.tick(1390)
        a.orden(1400, "juicio", "--decision", "abortar", "--tren", segundo.id)
        for t in (1500, 1620, 90900):
            a.reiniciar()
            a.ctx.tick(t)
            self.assertEqual(a.original(segundo.id).fase, Terminal("ABORTADO"))
            with a.ledger() as diario:
                historia = diario.estado(b.REPO, historia=True)
                entrada, = [e for e in historia.entradas if e.entrega.pr == 9]
                self.assertEqual(entrada.admision, Rechazado(Motivo.BASE))
            self.assertEqual(a.ctx.git.leer_ref(ref), a.B)
        with a.ledger() as diario:
            self.assertNotIn(("rojo", segundo.id), pendientes(diario.db, b.REPO))
            self.assertEqual(diario.decisiones(b.REPO)[-1]["estado"], "aplicada")
        self.assertEqual(a.avisos("avisar-caducidad"), [clave("caduca", segundo.recibos[0])])
        self.assertFalse(a.avisos("devolver"))
        a.sin_envio(a.B)

    def abortar_lote(self, a, marcados):
        a.preparar()
        prs = (9, 10, 11) if marcados else (9, 10)
        for pr in marcados or prs:
            a.agregar(pr)
        for t in (300, 420, 540):
            a.ctx.tick(t)
        marca = None
        if marcados:
            a.ctx.tick(660)
            primero = a.estado().trenes[-1]
            marca = primero.id
            ruta = rojo(a, primero)
            a.ctx.tick(780)
            ruta.rename(a.raiz / "primera")
            for pr in prs:
                if pr not in marcados:
                    a.agregar(pr)
            for t in (900, 1020):
                a.ctx.tick(t)
        inicio = 1140 if marcados else 660
        a.cortar(inicio, "efecto-ejecutado", "solicitar-ci")
        a.reiniciar()
        estado = a.estado()
        tren = estado.trenes[-1]
        antes = {e.entrega.pr: e for e in estado.entradas if e.entrega.recibo in tren.recibos}
        self.assertEqual(set(antes), set(prs))
        self.assertEqual(tren.fase.solicitud, int(bool(marcados)))
        c = tren.fase.candidato.C
        ref = "refs/heads/tren/" + rama_ci(tren)
        api = a.ctx.observador.api

        def consultar(ep, *args, **kwargs):
            doc = api(ep, *args, **kwargs)
            if ep.endswith("/pulls/9"):
                doc["base"]["ref"] = "release"
            if f"/commits/{c}/check-runs?" in ep:
                for check in doc[0]["check_runs"]:
                    check.update(conclusion="timed_out", head_sha=c)
            lectura = "check-suites" if marcados else "check-runs"
            if f"/commits/{c}/{lectura}?" in ep:
                a.comando(a.origen, "update-ref", ref, a.B, c)
            return doc

        with patch.object(a.ctx.observador, "api", consultar):
            a.ctx.tick(inicio + 120)
        self.assertEqual(a.estado().pausa.motivo, "rama-tren-ocupada")
        pausadas = a.estado().entradas
        a.orden(inicio + 140, "juicio", "--decision", "abortar", "--tren", tren.id)
        with a.ledger() as diario:
            hecho = pendientes(diario.db, b.REPO)["rojo", tren.id]
            orden = marcados + tuple(p for p in prs if p not in marcados)
            self.assertEqual(hecho["miembros"], [[antes[p].entrega.recibo, marca if p in marcados else None]
                                                 for p in orden])
        t = inicio + 240
        if marcados:
            cortar(a, t, "paso-guardado")
        else:
            a.cortar(t, "guardar_foto")
            self.assertEqual(a.estado().pausa.motivo, "rama-tren-ocupada")
            self.assertFalse(a.eventos("juicio-resuelto"))
            with a.ledger() as diario:
                self.assertIsNotNone(diario.siguiente_decision(b.REPO))
                self.assertEqual(pendientes(diario.db, b.REPO)["rojo", tren.id], hecho)
            self.assertEqual(a.estado().entradas, pausadas)
            a.reiniciar()
            a.ctx.tick(t)
        with a.ledger() as diario:
            self.assertNotIn(("rojo", tren.id), pendientes(diario.db, b.REPO))
            self.assertEqual(diario.decisiones(b.REPO)[-1]["estado"], "aplicada")
        self.assertEqual(a.original(tren.id).fase, Terminal("ABORTADO"))
        despues = {e.entrega.pr: e for e in a.estado().entradas if e.entrega.pr in prs}
        self.assertEqual(despues[9].admision, Rechazado(Motivo.BASE))
        self.assertFalse(a.avisos("devolver"))
        a.sin_envio(a.B)
        for pr in prs[1:]:
            e = despues[pr]
            self.assertEqual((e.entrega, e.admitida, e.recibida),
                             (antes[pr].entrega, antes[pr].admitida, antes[pr].recibida))
            self.assertIsNone(e.tren)
            self.assertTrue(e.ci_ref_nueva)
            if marcados:
                self.assertEqual((e.partida, e.solo, e.particion), (True, True, tren.id))
                self.assertEqual(e.rearme_ci, antes[pr].rearme_ci)
            else:
                self.assertEqual(e.rearme_ci, tren.id)
                self.assertTrue(e.rearmada)
        for paso in (120, 240, 360):
            a.reiniciar()
            a.ctx.tick(t + paso)
        self.assertEqual(a.ctx.git.leer_ref(ref), a.B)
        self.assertEqual(len(a.eventos("juicio-resuelto")), 1)
        self.assertEqual(a.avisos("avisar-caducidad"), [clave("caduca", antes[9].entrega.recibo)])
        siguiente = a.estado().trenes[-1]
        vivo = next(r for r in tren.recibos if r != antes[9].entrega.recibo)
        self.assertEqual(siguiente.recibos, (vivo,))
        self.assertEqual(siguiente.fase.solicitud, 1)
        return t, siguiente, antes

    def test_aborto_conserva_primer_rojo_del_superviviente(self):
        with escenario() as a:
            t, siguiente, _ = self.abortar_lote(a, ())
            ruta = rojo(a, siguiente)
            a.ctx.tick(t + 480)
            ruta.rename(a.raiz / "segunda")
            for paso in range(600, 1920, 120):
                a.reiniciar()
                a.ctx.tick(t + paso)
            self.assertEqual(a.original(siguiente.id).fase, Terminal("DEVUELTO"))
            self.assertEqual(a.avisos("devolver"), [clave("devolver", siguiente.id, siguiente.recibos[0])])
            a.sin_envio(a.B)

    def test_aborto_separa_supervivientes_del_lote_reincidente(self):
        for marcados in ((9, 10, 11), (9,), (11,)):
            with self.subTest(marcados=marcados), escenario() as a:
                t, siguiente, antes = self.abortar_lote(a, marcados)
                for paso in range(480, 1440, 120):
                    a.reiniciar()
                    a.ctx.tick(t + paso)
                self.assertEqual(a.original(siguiente.id).fase, Terminal("ATERRIZADO"))
                a.comprobar_envios(1)
                for e in antes.values():
                    head = e.entrega.head
                    self.assertEqual(a.comando(a.origen, "merge-base", head, "main") == head,
                                     e.entrega.recibo in siguiente.recibos)

    def test_cero_o_un_rojo_permiten_certificar(self):
        for fallo in (False, True):
            with self.subTest(fallo=fallo), escenario() as a:
                tren = suite(a, "verde")
                if fallo:
                    ruta = rojo(a, tren)
                a.ctx.tick(6900)
                if fallo:
                    ruta.rename(a.raiz / "pasado")
                for t in range(7020, 8460, 120):
                    a.reiniciar()
                    a.ctx.tick(t)
                self.assertEqual(len(a.avisos("avisar-aterrizaje")), 1)
                self.assertFalse(a.avisos("devolver"))
                a.comprobar_envios(1)

    def test_deuda_al_guardar_pausa(self):
        for custodia in (False, True):
            for reapertura in (479, 480, 540):
                with self.subTest(custodia=custodia, reapertura=reapertura), escenario() as a:
                    certificado(a, custodia)
                    a.ctx.config.update(apartar_diagnosticos=False,
                                        pre_aterrizaje=dict(comando=[sys.executable], plazo_s=10))
                    a.reiniciar()
                    with patch("preaterrizaje.invocar", return_value="esperar"):
                        a.ctx.tick(400)
                    with a.ledger() as diario:
                        fila, = diario.db.execute("SELECT payload FROM pre_aterrizajes WHERE pendiente")
                        apertura = json.loads(fila[0])["apertura"]
                    a.orden(410, "pausa", "--minutos", "1")
                    cortar(a, 420, "paso-guardado")
                    self.assertEqual(a.estado().pausa.hasta, 480)
                    with a.ledger() as diario:
                        self.assertIsNone(diario.siguiente_decision(b.REPO))
                        fila, = diario.db.execute("SELECT payload FROM pre_aterrizajes WHERE pendiente")
                        registro = json.loads(fila[0])
                        self.assertEqual(registro["apertura"], apertura)
                        self.assertTrue(registro.get("cancelacion_requerida"))
                    with patch("preaterrizaje.invocar", return_value="error") as gancho:
                        for t in (reapertura, 660):
                            a.reiniciar()
                            a.ctx.tick(t)
                        self.assertEqual([(x.args[1]["id"], x.args[-1]) for x in gancho.call_args_list],
                                         [(registro["solicitud"]["id"], "cancelar")] * 2)
                    a.sin_envio(a.B)
