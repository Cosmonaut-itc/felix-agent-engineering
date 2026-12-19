"""Reapertura de intervenciones, acuses y checkouts con Git local."""
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_activo as activo
import test_vigencia
import marcas_envio
from test_activo import REPO
from dominio import (Armado, Aterrizado, Certificado, Congelado, EscritorExterno, Terminal,
                     clave, datos, efecto_promover)
from ledger import Ledger, directorio_estado
from test_recuperacion_main import corte_tick


@contextmanager
def escenario(recuperar):
    t = test_vigencia.LecturasTests()
    try:
        t.setUp()
        t.c.config["recuperar_main"] = recuperar
        t.ruta_contexto.write_text(json.dumps(t.c.config))
        yield t
    finally:
        t.doCleanups()


def preparar_corte(c, commit, rojo, antes):
    if rojo:
        api = c.observador.api

        def respuesta(ruta, *args, **kw):
            valor = api(ruta, *args, **kw)
            if commit + "/check-runs?" in ruta:
                valor[0]["check_runs"][0].update(conclusion="failure", head_sha=commit)
            return valor

        c.observador.api = respuesta
    if antes:
        evento = Ledger.evento

        def cortar(ledger, repo, tipo, ahora, payload):
            evento(ledger, repo, tipo, ahora, payload)
            if tipo == "operativo" and payload.get("consumido") == antes:
                assert ledger.db.in_transaction
                os._exit(83)

        Ledger.evento = cortar


class ContinuidadTests(unittest.TestCase):
    def test_juicio_de_rama_ocupada(self):
        for recuperar in (False, True):
            for caso, accion in (("avance-hueco", "reanudar"), ("rojo", "reanudar"),
                                 ("avance-antiguo-hueco", "reanudar"),
                                 ("avance", "reanudar"), ("estable-hueco", "abortar"),
                                 ("estable-hueco", "reanudar")):
                with self.subTest(recuperar=recuperar, caso=caso, accion=accion), escenario(recuperar) as t:
                    self.rama_ocupada(t, caso, accion)

    def rama_ocupada(self, t, caso, accion):
        tren = t.hasta_fase(Armado).trenes[0]
        ref = "refs/heads/tren/" + tren.id
        t.comando(t.origen, "update-ref", ref, t.B)
        t.c.tick(410)
        t.c.tick(530)

        def expediente():
            return t.cli("estado", "--juicio")[1]["juicio"]

        def decidir(orden, *args):
            return t.cli("juicio", "--decision", orden, "--motivo", "revisado", *args)[0]

        original = expediente()
        self.assertEqual(original["pausa"]["motivo"], "rama-tren-ocupada")
        base = t.avance() if caso.startswith("avance") else t.B
        if caso.endswith("hueco"):
            self.assertEqual(t.cli("hueco", "--motivo", "prueba", "--minutos", "1", ahora=540)[0], 0)
        if caso == "rojo":
            preparar_corte(t.c, tren.fase.candidato.C, True, None)
        t.c.tick(650)
        if caso == "avance-antiguo-hueco":
            # Foto de una versión que cerraba el tren sin guardar el destinatario.
            with t.ledger() as ledger:
                ledger.guardar_paso(replace(t.estado(), tren_pausa=None, aparicion=None), (), 651)
        for hora in (770, 990, 15000):
            activo.Contexto(t.ruta_contexto).tick(hora)
        actual = expediente()
        for campo in ("tren", "pausa_id", "miembros"):
            self.assertEqual(actual[campo], original[campo])
        # K5: la pausa congela reducir. Q rearmaba antes del juicio con avance o
        # rojo; en N sólo el avance leído en el hueco con recuperar_main
        # cierra el tren antes del juicio. El rojo no se aplica bajo la pausa.
        terminal = (t.c.config["recuperar_main"] and
                    caso in ("avance-hueco", "avance-antiguo-hueco"))
        if terminal:
            self.assertEqual(t.estado().trenes[0].fase, Terminal("REARMAR"))
            self.assertEqual(decidir("abortar", "--tren", tren.id), 2)
        self.assertCountEqual([d["decision"] for d in actual["admitidas"]],
                              ["reanudar"] if terminal else ["reanudar", "abortar"])
        self.assertEqual(decidir(accion), 2)
        self.assertEqual(decidir(accion, "--tren", "otro"), 2)
        self.assertEqual(decidir(accion, "--tren", tren.id), 0)
        with t.ledger() as ledger:
            orden = ledger.siguiente_decision(activo.REPO)
            self.assertEqual(orden.pausa_id, original["pausa_id"])
        nuevo = activo.Contexto(t.ruta_contexto)
        nuevo.tick(15120)
        self.assertIsNone(t.estado().pausa)
        self.assertEqual(t.remoto(ref), t.B)
        self.assertEqual(t.remoto(), base)
        if caso == "estable-hueco" and accion == "reanudar":
            nuevo.tick(15240)
            segunda = expediente()["pausa_id"]
            self.assertTrue(segunda)
            self.assertNotEqual(segunda, original["pausa_id"])
            with t.ledger() as ledger:
                ledger.registrar_decision(replace(orden, id="obsoleta"))
            activo.Contexto(t.ruta_contexto).tick(15360)
            self.assertEqual(expediente()["pausa_id"], segunda)
            self.assertEqual(expediente()["decisiones"][-1]["estado"], "rechazada")
            self.assertEqual(t.remoto(ref), t.B)
            return
        self.assertEqual(decidir("reanudar", "--tren", tren.id), 2)
        self.assertFalse(t.lineas("pushes.log"))
        nuevo.tick(15240)
        if not t.c.config["recuperar_main"] and caso.startswith("avance"):
            # Como main: armar corre con base vieja y el paso siguiente rearma.
            self.assertIsInstance(t.estado().trenes[-1].fase, Terminal)
            self.assertFalse(t.lineas("pushes.log"))
            nuevo.tick(15360)
        siguiente = t.estado().trenes[-1]
        if caso == "rojo":
            # K5: reanudar retoma el mismo tren; el rojo no envía nada a main.
            self.assertEqual(siguiente.id, tren.id)
            self.assertFalse(t.lineas("pushes.log"))
            self.assertEqual(t.remoto(), base)
            return
        self.assertNotEqual(siguiente.id, tren.id)
        self.assertEqual(siguiente.fase, Congelado(base))

    def test_acuse_y_conciliacion_a_ambos_lados_del_commit(self):
        for recuperar in (False, True):
            for rojo in (False, True):
                for llega in (False, True):
                    with self.subTest(recuperar=recuperar, rojo=rojo, llega=llega), escenario(recuperar) as t:
                        self.rechazo(t, rojo, llega)

    def rechazo(self, t, rojo, llega):
        t.comando(t.origen, "config", "core.logAllRefUpdates", "true")
        tren = t.hasta_fase(Certificado).trenes[0]
        C = tren.fase.C
        llave = efecto_promover(tren.id, 1).clave
        gancho = t.origen / "hooks/pre-receive"
        gancho.write_text("#!/bin/sh\ncat >> ../recepciones\nexit 1\n")
        gancho.chmod(0o700)
        t.c.tick(1300)
        gancho.rename(t.raiz / "guardado")
        self.assertEqual(t.remoto(), t.B)
        if llega:
            t.comando(t.origen, "update-ref", "refs/heads/main", C, t.B)
            lectura = Aterrizado(t.B, C, tren.fase.arbol)
        else:
            lectura = EscritorExterno(t.B, C, t.avance())

        def diario(consumido):
            with t.ledger() as ledger:
                estado, ack = ledger.db.execute(
                    "SELECT o.estado,r.payload FROM outbox o JOIN effect_results r USING(clave) "
                    "WHERE clave=?", (llave,)).fetchone()
                marca = dict(marcas_envio.marcas(ledger, REPO))[llave]
                eventos = [(k, json.loads(v)) for k, v in ledger.db.execute("SELECT tipo,payload FROM events")]
            self.assertEqual(marca, "rechazado")
            self.assertEqual(estado, "completo" if consumido else "resultado")
            self.assertEqual(json.loads(ack)["observacion"]["main"]["_tipo"], "EnBase")
            self.assertEqual(sum(k == "efecto-resultado" and v["clave"] == llave for k, v in eventos), 1)
            self.assertEqual(sum(k == "operativo" and v.get("consumido") == llave for k, v in eventos), consumido)
            self.assertEqual([v for k, v in eventos if k == "promocion-reconciliada"],
                             [{"tren": tren.id, "clave": llave, "main": datos(lectura)}] * consumido)
            return ack

        original = diario(0)
        if rojo:
            # D2 y K1: con el rojo leído tras el rechazo, N cierra la barrera
            # (cerrar_barrera) con la lectura de main; el ACK de EnBase no se
            # consume con `operativo` y no hay ese corte. Queda un solo envío.
            for hora in (1420, 1540):
                c = activo.Contexto(t.ruta_contexto)
                preparar_corte(c, C, True, None)
                c.tick(hora)
            activo.Contexto(t.ruta_contexto).tick(1660)
            with t.ledger() as ledger:
                self.assertEqual(dict(marcas_envio.marcas(ledger, REPO))[llave], "rechazado")
        else:
            corte_tick(t, 1420, None, preparar=(preparar_corte, C, rojo, llave))
            self.assertEqual(diario(0), original)
            corte_tick(t, 1540, "paso-guardado", preparar=(preparar_corte, C, rojo, None))
            self.assertEqual(diario(1), original)
            activo.Contexto(t.ruta_contexto).tick(1660)
            self.assertEqual(diario(1), original)
        self.assertEqual(t.estado().trenes[0].fase, Terminal("ATERRIZADO" if llega else "REARMAR"))
        self.assertEqual(getattr(t.estado().pausa, "motivo", None), None if llega else "escritor-externo")
        self.assertEqual(t.lineas("recepciones"), [f"{t.B} {C} refs/heads/main"])
        self.assertEqual([s for s in t.lineas("pushes.log") if s.endswith(":refs/heads/main")],
                         [C + ":refs/heads/main"])
        self.assertEqual(len(t.lineas("origen.git/logs/refs/heads/main")), 1)
        self.assertEqual(t.remoto(), C if llega else lectura.main)

    def test_vinculo_de_checkout_historico(self):
        for recuperar in (False, True):
            for caso in ("registro-ausente", "HEAD", "gitdir", "commondir", "original", "sin-checkout"):
                with self.subTest(recuperar=recuperar, caso=caso), escenario(recuperar) as t:
                    self.migracion(t, caso)

    def test_historico_con_snapshot_del_operador_en_otro_arbol(self):
        import test_snapshot_operador

        t = test_snapshot_operador.SnapshotTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        # La marca y la procedencia de la copia sólo rigen con recuperar_main.
        t.contexto.config["recuperar_main"] = True
        t.gancho()
        C = t.hasta_fase(Certificado).trenes[0].fase.C
        t.comprobar_snapshot(t.argv(), t.nuevo)
        git = t.contexto.git
        self.assertFalse((directorio_estado() / "worktrees" / clave(str(git.ruta.resolve())) / C).exists())
        (git.ruta / "pao-tren").rename(t.raiz / "marca")
        with patch("preaterrizaje.Previo.llamar", return_value="seguir"):
            t.contexto.tick(2000)
        self.assertEqual(t.remoto(), C)

    def migracion(self, t, caso):
        C = t.hasta_fase(Certificado).trenes[0].fase.C
        bare = t.c.git.ruta
        wt = directorio_estado() / "worktrees" / clave(str(bare.resolve())) / C
        vinculo = (wt / ".git").read_text()
        registro = Path(vinculo.strip().split("gitdir: ")[1])
        self.assertEqual(registro.parent, bare.resolve() / "worktrees")
        self.assertEqual((registro / "HEAD").read_text().strip(), C)
        self.assertEqual(Path((registro / "gitdir").read_text().strip()).resolve(), wt.resolve() / ".git")
        if caso in ("registro-ausente", "sin-checkout"):
            bare.rename(t.raiz / "anterior")
            t.comando(t.fuente, "init", "--bare", str(bare))
            # Sin mantenimiento en segundo plano, cuyo maintenance.lock pasajero rompería el inventario.
            t.comando(bare, "fetch", "--no-auto-maintenance", str(t.origen), C + ":refs/tren/candidatos/" + C)
            t.comando(bare, "fetch", "--no-auto-maintenance", str(t.origen), "refs/pull/3/head")
            self.assertFalse(registro.exists())
            if caso == "sin-checkout":
                wt.rename(t.raiz / "retirado")
        else:
            if t.c.config["recuperar_main"]:
                (bare / "pao-tren").rename(t.raiz / "marca")
            if caso != "original":
                (registro / caso).write_text(t.B + "\n")

        def inventario():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                    for root in (bare, wt) for p in root.rglob("*") if p.is_file()}

        antes = inventario()
        for hora in (1420, 1540, 1780):
            c = activo.Contexto(t.ruta_contexto)
            c.git.refs_origen = True
            c.tick(hora)
            # Apagada, como N: la copia se usa sin acreditar su procedencia.
            if caso in ("sin-checkout", "original") or not t.c.config["recuperar_main"]:
                self.assertEqual(t.remoto(), C)
                continue
            self.assertEqual(t.remoto(), t.B)
            self.assertEqual((wt / ".git").read_text(), vinculo)
            self.assertEqual(inventario(), antes)
            self.assertFalse(any(s.endswith(":refs/heads/main") for s in t.lineas("pushes.log")))
            self.assertEqual(t.estado().trenes[0].fase.C, C)
