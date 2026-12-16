"""Juicios tras negativa firme y cobertura transitiva, con Git local."""
import json
import unittest
from unittest.mock import patch

from test_activo import REPO
from test_obligaciones import escenario, respuestas
from test_recuperacion_obligaciones import cortar, rojo
from compactacion_ledger import compactar
from dominio import (Certificado, EsperandoCI, Motivo, Promoviendo, Rechazado, Retenido,
                     Terminal, clave, efecto_promover, rama_ci, recibo_ci)
from obligaciones import pendientes


def avanzar(a, inicio, fase):
    for t in range(inicio, inicio + 180, 10):
        a.ctx.tick(t)
        tren = a.estado().trenes[-1]
        if isinstance(tren.fase, fase):
            return tren
    a.fail((fase, tren, a.estado().pausa))


def miembros(a, tren):
    with a.ledger() as diario:
        return {e.entrega.pr: e for e in diario.estado(REPO, historia=True).entradas
                if e.entrega.recibo in tren.recibos}


def negativa(a, custodia, corte=False, opcion=False, marcados=()):
    if custodia:
        a.preparar()
    else:
        for pr, _ in a.miembros:
            (a.raiz / f"apto-{pr}.json").rename(a.raiz / f"sin-{pr}")
        (a.raiz / "producto-rojo").rename(a.raiz / "ok")
    if marcados:
        for pr in marcados:
            a.agregar(pr)
        previo = avanzar(a, 200, EsperandoCI)
        ruta = rojo(a, previo)
        a.ctx.tick(390)
        ruta.rename(a.raiz / "previa")
        a.assertEqual(a.original(previo.id).fase, Terminal("REARMAR"))
    for pr in (9, 10, 11):
        if pr not in marcados:
            a.agregar(pr)
    tren = avanzar(a, 400 if marcados else 200, Certificado)
    a.assertEqual(len(tren.recibos), 3)
    a.assertEqual({p for p, e in miembros(a, tren).items() if e.rearme_ci}, set(marcados))
    a.ctx.config["apartar_diagnosticos"] = opcion
    hook = a.origen / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\ncat >> ../negativa\nexit 1\n")
    hook.chmod(0o755)
    if corte:
        a.cortar(600, "efecto-ejecutado")
    else:
        a.ctx.tick(600)
    hook.rename(hook.with_name("anterior"))
    cert = tren.fase
    a.assertEqual((a.raiz / "negativa").read_text(), f"{cert.B} {cert.C} refs/heads/main\n")
    with a.ledger() as diario:
        envio = pendientes(diario.db, REPO)["envio", tren.id]
        a.assertEqual((envio["estado"], envio["clave"], envio["intento"]),
                      ("rechazado", efecto_promover(tren.id, 1).clave, 1))
    anterior = miembros(a, tren)[9].entrega.head
    nuevo = a.commit({"comun": "base\n", "nuevo-9": "otro head\n"}, (anterior,))
    a.push(nuevo, "refs/pull/9/head")
    for par in a.ctx.config["miembros"]:
        if par[0] == "9":
            par[1] = nuevo
    a.reiniciar()
    return tren


def fallo(a, tren, t):
    c = tren.fase.C
    api = a.ctx.observador.api

    def consultar(ep, *args, **kwargs):
        doc = api(ep, *args, **kwargs)
        if f"/commits/{c}/check-runs?" in ep:
            for check in doc[0]["check_runs"]:
                check.update(head_sha=c, conclusion="timed_out")
        return doc

    with patch.object(a.ctx.observador, "api", consultar):
        a.ctx.tick(t)
    with a.ledger() as diario:
        hechos = pendientes(diario.db, REPO)
        a.assertIn(("rojo", tren.id), hechos)
        deuda = hechos["rojo", tren.id]
        a.assertEqual(deuda["solicitud"], recibo_ci(tren))
        a.assertEqual([r for r, _ in deuda["miembros"]], list(tren.recibos))
        return deuda


class JuicioPromocion(unittest.TestCase):
    def pausa(self, a, tren):
        fase = a.original(tren.id).fase
        self.assertIsInstance(fase, Promoviendo)
        self.assertEqual((fase.certificado, fase.intentos, fase.reintento_pendiente),
                         (tren.fase, 1, True))
        self.assertEqual(a.estado().pausa.motivo, "head-cambiado-en-tren")
        self.assertEqual(a.remoto(), tren.fase.B)
        envio = efecto_promover(tren.id, 1).clave
        self.assertEqual([p["consumido"] for p in a.eventos("operativo")
                          if p["consumido"] == envio], [envio])
        self.assertEqual(a.avisos("promover"), [envio])
        with a.ledger() as diario:
            self.assertNotIn(("envio", tren.id), pendientes(diario.db, REPO))
            self.assertNotIn(envio, [f["clave"] for f in diario.outbox(REPO)])

    def test_pausa_hasta_juicio(self):
        for custodia in (False, True):
            for corte, lectores in ((False, 1), (True, 8)):
                for opcion in (False, True):
                    with self.subTest(custodia=custodia, corte=corte, opcion=opcion), escenario() as a:
                        tren = negativa(a, custodia, corte, opcion)
                        a.ctx.observador.paralelas = lectores
                        with respuestas(a, lambda i, pr: None) as vistas:
                            a.ctx.tick(720)
                        self.assertEqual([v["id"] for v in vistas], [9009])
                        self.pausa(a, tren)
                        (a.raiz / "pr-cerrado-10").touch()
                        for t in (840, 960, 1080):
                            a.reiniciar()
                            a.ctx.tick(t)
                            self.pausa(a, tren)
                        grupo = miembros(a, tren)
                        for pr, motivo in ((9, Motivo.HEAD), (10, Motivo.CERRADO)):
                            self.assertEqual(grupo[pr].admision, Rechazado(motivo))
                        self.assertCountEqual(a.avisos("avisar-caducidad"),
                                              [clave("caduca", grupo[p].entrega.recibo) for p in (9, 10)])
                        decision = "abortar" if corte else "expulsar"
                        args = () if corte else ("--pr", "9")
                        a.orden(1100, "juicio", "--decision", decision, "--tren", tren.id, *args)
                        a.ctx.tick(1200)
                        self.assertEqual(a.original(tren.id).fase,
                                         Terminal("ABORTADO" if corte else "DEVUELTO"))
                        self.assertEqual(len(a.avisos("devolver")), int(not corte))
                        self.assertEqual(len(a.eventos("juicio-resuelto")), 1)

    def test_llegada_prevalece(self):
        with escenario() as a:
            tren = negativa(a, True, corte=True)
            a.comando(a.origen, "update-ref", "refs/heads/main", tren.fase.C, tren.fase.B)
            a.ctx.tick(720)
            self.assertEqual(a.original(tren.id).fase, Terminal("ATERRIZADO"))
            self.assertFalse(a.avisos("avisar-caducidad"))
            self.assertFalse(a.estado().pausa)

    def test_rojo_al_conciliar(self):
        for corte in (True, False):
            with self.subTest(corte=corte), escenario() as a:
                tren = negativa(a, True, corte)
                fallo(a, tren, 720)
                a.reiniciar()
                a.ctx.tick(840)
                self.pausa(a, tren)
                a.orden(900, "juicio", "--decision", "expulsar", "--tren", tren.id, "--pr", "9")
                a.ctx.tick(960)
                for pr in (10, 11):
                    self.assertEqual(miembros(a, tren)[pr].rearme_ci, tren.id)

    def expulsar(self, a, tren, cerrar=True, cortes=False):
        a.ctx.tick(720)
        self.pausa(a, tren)
        if cerrar:
            (a.raiz / "pr-cerrado-10").touch()
        deuda = fallo(a, tren, 840)
        a.reiniciar()
        a.orden(900, "juicio", "--decision", "expulsar", "--tren", tren.id, "--pr", "9")
        if cortes:
            a.cortar(960, "guardar_foto")
            self.pausa(a, tren)
            self.assertFalse(a.eventos("juicio-resuelto"))
            with a.ledger() as diario:
                self.assertEqual(pendientes(diario.db, REPO)["rojo", tren.id], deuda)
                self.assertIsNotNone(diario.siguiente_decision(REPO))
            cortar(a, 960, "paso-guardado")
        else:
            a.ctx.tick(960)
        self.assertEqual(a.original(tren.id).fase, Terminal("DEVUELTO"))
        with a.ledger() as diario:
            self.assertNotIn(("rojo", tren.id), pendientes(diario.db, REPO))
            self.assertEqual(diario.decisiones(REPO)[-1]["estado"], "aplicada")
        grupo = miembros(a, tren)
        self.assertEqual(grupo[9].admision, Rechazado(Motivo.HEAD))
        self.assertEqual(grupo[9].terminal, Terminal("DEVUELTO"))
        if cerrar:
            self.assertEqual(grupo[10].admision, Rechazado(Motivo.CERRADO))
        self.assertEqual(a.avisos("devolver"), [clave("devolver", tren.id, grupo[9].entrega.recibo)])
        self.assertEqual(len(a.eventos("juicio-resuelto")), 1)
        self.assertEqual(a.remoto(), tren.fase.B)
        a.reiniciar()
        return grupo

    def test_expulsar_conserva_rojo_y_devolucion_por_recibo(self):
        for custodia in (False, True):
            with self.subTest(custodia=custodia), escenario() as a:
                tren = negativa(a, custodia)
                e = self.expulsar(a, tren, cortes=True)[11]
                self.assertEqual(e.rearme_ci, tren.id)
                siguiente = avanzar(a, 1080, EsperandoCI)
                self.assertEqual((siguiente.recibos, siguiente.fase.solicitud), ((e.entrega.recibo,), 1))
                ruta = rojo(a, siguiente)
                a.ctx.tick(1260)
                ruta.rename(a.raiz / "segunda")
                for t in (1380, 1500, 1620):
                    a.reiniciar()
                    a.ctx.tick(t)
                self.assertEqual(a.original(siguiente.id).fase, Terminal("DEVUELTO"))
                self.assertEqual(a.remoto(), a.B)
                self.assertEqual(a.avisos("promover"), [efecto_promover(tren.id, 1).clave])
                avisos = [json.loads(x["datos"][2]) for p in a.eventos("operativo")
                          for x in p["efectos"] if x["tipo"] == "devolver"]
                self.assertEqual([(x["pr"], "juicio" in x, "ci_rojos" in x) for x in avisos],
                                 [(9, True, False), (11, False, True)])
                self.assertEqual(compactar()[0], 0)
                nuevo = a.agregar(11, archivo="distinto", padre=e.entrega.head)
                for t in range(1740, 3300, 120):
                    a.reiniciar()
                    a.ctx.tick(t)
                self.assertEqual(a.comando(a.origen, "merge-base", nuevo, "main"), nuevo)
                self.assertEqual(len(a.avisos("devolver")), 2)
                self.assertEqual(len(a.eventos("juicio-resuelto")), 1)

    def test_expulsion_separa_lote_reincidente(self):
        for marcados in ((10,), (11,), (11, 10, 9)):
            with self.subTest(marcados=marcados), escenario() as a:
                tren = negativa(a, True, marcados=marcados)
                antes = miembros(a, tren)
                grupo = self.expulsar(a, tren, cerrar=False)
                for pr in (10, 11):
                    e = grupo[pr]
                    self.assertEqual((e.tren, e.solo, e.partida, e.particion), (None, True, True, tren.id))
                    self.assertEqual((e.admitida, e.recibida, e.rearme_ci),
                                     (antes[pr].admitida, antes[pr].recibida, antes[pr].rearme_ci))
                base = a.avanzar_main(tren)
                primero = avanzar(a, 1080, EsperandoCI)
                vivo = next(r for r in tren.recibos if r != grupo[9].entrega.recibo)
                self.assertEqual(primero.recibos, (vivo,))
                self.assertEqual(primero.fase.candidato.B, base)
                self.assertEqual(primero.fase.solicitud, 1)
                self.assertEqual(a.ctx.git.leer_ref("refs/heads/tren/" + rama_ci(primero)),
                                 primero.fase.candidato.C)
                for t in range(1260, 2460, 120):
                    a.reiniciar()
                    a.ctx.tick(t)
                self.assertEqual(a.original(primero.id).fase, Terminal("ATERRIZADO"))
                for e in grupo.values():
                    h = e.entrega.head
                    self.assertEqual(a.comando(a.origen, "merge-base", h, "main") == h,
                                     e.entrega.recibo == vivo)

    def test_unica_marca_del_miembro_que_cierra(self):
        with escenario() as a:
            tren = negativa(a, False, marcados=(10,))
            grupo = self.expulsar(a, tren)
            self.assertIsNone(grupo[10].rearme_ci)
            e = grupo[11]
            self.assertEqual((e.particion, e.partida, e.solo, e.rearme_ci), (tren.id, True, True, None))
            siguiente = avanzar(a, 1080, EsperandoCI)
            self.assertEqual((siguiente.recibos, siguiente.fase.solicitud), ((e.entrega.recibo,), 1))


class CoberturaTransitiva(unittest.TestCase):
    def test_bases_y_renovacion(self):
        for campo in ("externa", "interna", "vigente", "omitida"):
            with self.subTest(campo=campo), escenario() as a:
                anterior = a.B
                a.B = a.commit({"comun": "base\n", "otra": "avance\n"}, (anterior,))
                a.push(a.B, "refs/heads/main")
                a.ctx.config["base"] = a.B
                a.preparar()
                h8 = a.agregar(8)
                h9 = a.agregar(9, ((8, h8),))
                h10 = a.agregar(10, ((9, h9),))
                ruta = a.raiz / "apto-8.json"
                doc = json.loads(ruta.read_text())
                if campo != "omitida":
                    doc["base"] = anterior if campo == "externa" else a.B
                if campo == "interna":
                    doc["dependencias"]["base"] = anterior
                ruta.write_text(json.dumps(doc))
                a.ctx.observador.paralelas = 8
                with respuestas(a, lambda i, pr: pr["base"].update(sha=anterior), 8) as vistas:
                    if campo in ("externa", "interna"):
                        for t in range(200, 380, 10):
                            a.ctx.tick(t)
                        self.assertTrue(vistas)
                        self.assertEqual(a.remoto(), a.B)
                        self.assertFalse(a.avisos("promover"))
                        self.assertEqual([e.entrega.pr for e in a.estado().entradas
                                          if e.entrega.pr in (8, 9, 10) and isinstance(e.admision, Retenido)],
                                         [8, 9, 10])
                        doc["base"] = doc["dependencias"]["base"] = a.B
                        otra = ruta.with_suffix(".nuevo")
                        otra.write_text(json.dumps(doc))
                        otra.replace(ruta)
                    for t in range(400, 580, 10):
                        a.ctx.tick(t)
                self.assertTrue(vistas)
                for h in (h8, h9, h10):
                    self.assertEqual(a.comando(a.origen, "merge-base", h, "main"), h)
                self.assertEqual(len(a.avisos("promover")), 1)

    def test_base_cambia_solo_en_refresco(self):
        with escenario() as a:
            a.preparar()
            h8 = a.agregar(8)
            h9 = a.agregar(9, ((8, h8),))
            ruta = a.raiz / "apto-8.json"
            doc = json.loads(ruta.read_text())
            refrescar = a.ctx.observador.refrescar

            def cambiar(*args):
                ruta.write_text(json.dumps(dict(doc, base="f" * 40)))
                return refrescar(*args)

            # El 8 no tiene autorización individual. La declaración sobre B
            # sí puede acreditar al 9 mientras siga siendo coherente.
            with respuestas(a, lambda i, pr: pr.update(labels=[{"name": "alto-riesgo"}]), 8):
                tren = avanzar(a, 200, Certificado)
                self.assertEqual(tren.recibos, (clave("entrega", REPO, 9, h9),))
                with patch.object(a.ctx.observador, "refrescar", side_effect=cambiar) as final:
                    a.ctx.tick(400)
                final.assert_called_once()
                self.assertEqual(a.remoto(), a.B)
                for t in (520, 640):
                    a.ctx.tick(t)
                self.assertEqual(a.remoto(), a.B)
                ruta.write_text(json.dumps(dict(doc, base=a.B)))
                for t in range(760, 960, 10):
                    a.ctx.tick(t)
            self.assertEqual(a.comando(a.origen, "merge-base", h9, "main"), h9)
            self.assertNotEqual(a.comando(a.origen, "merge-base", h8, "main"), h8)
