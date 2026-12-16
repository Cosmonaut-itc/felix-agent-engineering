"""Fronteras del protocolo que deben sobrevivir a otro escritor y a una cuota."""
from contextlib import closing
from dataclasses import replace
import json
import os
import sqlite3
from subprocess import CompletedProcess
import sys
import unittest
from unittest.mock import patch

import test_barrera_ci as b
import test_tren as base
from test_obligaciones import escenario, respuestas
from test_ledger_compactar import crear_eventos_v2, INSERTAR
from almacenamiento_eventos import conectar_ledger
from compactacion_ledger import compactar
from dominio import (Efecto, Motivo, Pausa, Promoviendo, Rechazado, ResultadoCI,
                     Terminal, clave, recibo_ci)
from git_ops import FalloGit
from ledger import Ledger
from observador import GitHubGit, LimiteGitHub
import obligaciones
from preaterrizaje import Previo


class Escritura(base.Aislado):
    def historico(self, version):
        with closing(Ledger()) as l:
            ruta = l.directorio / "ledger.sqlite3"
            db = l.db
            l.entregar(base.entrega(), 1)
            if version < 3:
                db.execute("DROP VIEW events")
                db.execute("DROP TABLE event_rows")
                db.execute("DROP TABLE event_payloads")
                if version == 2:
                    crear_eventos_v2(db)
                else:
                    db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                               "repo TEXT, tipo TEXT, instante REAL, payload TEXT)")
            # El formato histórico carecía de protocolo incluso si ya había vistas.
            for nombre, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' "
                                      "AND name!='events_insertar'").fetchall():
                db.execute("DROP TRIGGER " + nombre)
            db.execute("DROP TABLE obligaciones")
            db.execute(f"PRAGMA user_version={version}")
        return ruta

    def barrera(self, db):
        db.execute(INSERTAR, (base.REPO, "juicio-registrado", 2, "{}"))
        antes = list(db.execute("SELECT * FROM events"))
        payloads = db.execute("SELECT count(*) FROM event_payloads").fetchone() if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='event_payloads'").fetchone() else None
        with self.assertRaises(sqlite3.DatabaseError):
            db.execute(INSERTAR, (base.REPO, "operativo", 3, '{"parcial":true}'))
        self.assertEqual(list(db.execute("SELECT * FROM events")), antes)
        if payloads:
            self.assertEqual(db.execute("SELECT count(*) FROM event_payloads").fetchone(), payloads)

    def test_conexion_previa_y_posterior(self):
        for version in range(1, 5):
            with self.subTest(version=version), patch.dict(os.environ, XDG_STATE_HOME=str(self.raiz / str(version))):
                ruta = self.historico(version)
                with closing(conectar_ledger(ruta, isolation_level=None)) as vieja:
                    vieja.execute("SELECT * FROM events").fetchall()
                    vieja.create_function("escritor_tren", 0, lambda: 10)
                    with closing(Ledger()) as l:
                        l.guardar_paso(l.estado(base.REPO), (), 2)
                    self.barrera(vieja)
                with closing(conectar_ledger(ruta, isolation_level=None)) as otra:
                    self.barrera(otra)

    def test_compactar_directamente(self):
        for version in range(1, 5):
            with self.subTest(version=version), patch.dict(os.environ, XDG_STATE_HOME=str(self.raiz / str(version))):
                ruta = self.historico(version)
                self.assertEqual(compactar()[0], 0)
                with closing(conectar_ledger(ruta, isolation_level=None)) as db:
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], Ledger.VERSION)
                    self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE name='obligaciones'").fetchone())
                    self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE name='eventos_tipo'").fetchone())
                    self.barrera(db)

    def test_consumo_exige_motivo_y_aviso(self):
        l = self.ledger()
        r = l.entregar(base.entrega(), 1)
        s = l.estado(base.REPO)
        with l.transaccion():
            obligaciones.guardar(l, base.REPO, "rechazo", r, dict(motivo=Motivo.BASE.value, promocion=None), 2)
        for motivo in (Motivo.CERRADO, Motivo.BASE):
            foto = replace(s, entradas=(replace(s.entradas[0], admision=Rechazado(motivo)),))
            l.guardar_paso(foto, (), 3)
            self.assertIn(("rechazo", r), obligaciones.pendientes(l.db, base.REPO))
        aviso = Efecto(clave("caduca", r), "avisar-caducidad", (r,))
        l.guardar_paso(foto, (aviso,), 4)
        self.assertFalse(obligaciones.pendientes(l.db, base.REPO))

    def test_llegada_de_otra_promocion_no_consume(self):
        l = self.ledger()
        r = l.entregar(base.entrega(), 1)
        s = l.estado(base.REPO)
        t = base.Tren("generacion", (r,), Terminal("ATERRIZADO"))
        s = replace(s, trenes=(t,))
        efecto = obligaciones.efecto_promover(t.id, 1)
        for enlace in ("ajena", efecto.clave):
            with l.transaccion():
                obligaciones.guardar(l, base.REPO, "rechazo", r, dict(
                    motivo=Motivo.BASE.value, promocion=t.id, efecto=enlace), 2)
            l.guardar_paso(s, (efecto,), 3)
            self.assertEqual(("rechazo", r) in obligaciones.pendientes(l.db, base.REPO), enlace == "ajena")


class Continuidad(unittest.TestCase):
    def test_cuota_en_job(self):
        for numerada in (False, True):
            for conclusion in ("timed_out", "failure"):
                for inverso in (False, True):
                    with self.subTest(numerada=numerada, conclusion=conclusion, inverso=inverso), escenario() as a:
                        c = a.certificar_numerada() if numerada else a.certificar()
                        tr = a.estado().trenes[-1]
                        ref = "tren/" + tr.id + "-ci-1"
                        checks = [dict(b.check(conclusion, 1, 1), name="propio", head_sha=c.C),
                                  dict(b.check("failure", 1, 2, True), name="job", head_sha=c.C)]
                        if inverso:
                            checks.reverse()
                        api, llamadas = a.ctx.observador.api, []

                        def consultar(ep, *args, **kw):
                            if "/actions/jobs/" in ep:
                                llamadas.append("cuota")
                                raise LimiteGitHub("core", 2200)
                            if "/commits/" + c.C + "/" in ep:
                                if "/check-runs?" in ep:
                                    llamadas.extend(x["name"] for x in checks)
                                    return [dict(check_runs=checks)]
                                if "/check-suites?" in ep:
                                    return [dict(check_suites=[dict(id=1, head_sha=c.C, head_branch=ref)])]
                                if "/statuses?" in ep:
                                    llamadas.append("status")
                                    return [[dict(context="estado", state="failure", sha=c.C)]]
                            return api(ep, *args, **kw)

                        with patch.object(a.ctx.observador, "api", consultar), self.assertRaises(LimiteGitHub):
                            a.ctx.tick(2000)
                        print("consulta", recibo_ci(tr), conclusion, llamadas)
                        self.assertEqual(llamadas, [x["name"] for x in checks] + ["status", "cuota"])
                        with a.ledger() as l:
                            rojo = obligaciones.pendientes(l.db, b.REPO).get(("rojo", tr.id))
                            self.assertTrue(rojo)
                            self.assertEqual(rojo["nombres"], ["propio"] if numerada else ["estado", "propio"])
                        a.reiniciar()
                        for t in (2300, 2420):
                            a.ctx.tick(t)
                        self.assertEqual(a.original(tr.id).fase, Terminal("REARMAR"))
                        a.comprobar_envios(0)

    def test_suite_ajena_y_job_pendiente(self):
        g = GitHubGit({}, activo=True)
        h = "a" * 40
        own = dict(id=1, head_branch="tren/x", head_sha=h)
        other = dict(own, id=2, head_branch="otra")
        fallo = b.check("failure", 1, 2, True)
        checks = [dict(b.check("timed_out", 2), name="ajeno"), fallo]
        with patch.object(g, "api", side_effect=[[dict(check_runs=checks)],
                [dict(check_suites=[own, other])], [[]], LimiteGitHub("core", 1)]) as api:
            with self.assertRaises(LimiteGitHub) as error:
                g.ci(b.REPO, h, "tren/x")
            self.assertEqual(error.exception.rojos, ())
            self.assertEqual(api.call_count, 4)
        for runs, suites in ((checks, [own, dict(other, id=1)]),
                             ([fallo, dict(fallo, name="otro")], [own]),
                             ([fallo, dict(fallo, conclusion="success")], [own])):
            with patch.object(g, "api", side_effect=[[dict(check_runs=runs)],
                                                     [dict(check_suites=suites)], [[]], {}, {}]):
                with self.assertRaises(ValueError):
                    g.ci(b.REPO, h, "tren/x")

    def test_revalidar_operacion_antes_de_git(self):
        with escenario() as a:
            a.certificar()
            tr = a.estado().trenes[-1]
            mutaciones = []

            def sustituir(nombre, efecto):
                if nombre == "envio-guardado":
                    with a.ledger() as l, l.transaccion():
                        marca = obligaciones.pendientes(l.db, b.REPO)["envio", tr.id]
                        mutaciones.append(marca)
                        obligaciones.guardar(l, b.REPO, "envio", tr.id,
                                             dict(marca, operacion="otra", estado="incierto"), 401)

            a.ctx.tick(400, frontera=sustituir)
            self.assertEqual(len(mutaciones), 1)
            a.reiniciar()
            a.ctx.tick(520)
            a.comprobar_envios(0)
            with a.ledger() as l:
                self.assertEqual(obligaciones.pendientes(l.db, b.REPO)["envio", tr.id]["operacion"], "otra")

    def test_identificadores_opcionales(self):
        for campo, valores in (("id", (10, 11)), ("node_id", ("a", "b"))):
            for posicion in (2, 3, 4, None):
                with self.subTest(campo=campo, posicion=posicion), escenario() as a:
                    a.certificar()

                    def mutar(i, doc):
                        if i == 1 or i == posicion:
                            doc["base"]["repo"][campo] = valores[int(i != 1)]
                        doc["head"]["repo"] = dict(id=33, full_name="fork/project")

                    with respuestas(a, mutar) as vistas:
                        a.ctx.tick(400)
                    self.assertGreaterEqual(len(vistas), posicion or 4)
                    a.comprobar_envios(int(posicion is None))
                    self.assertFalse(a.avisos("avisar-caducidad"))

    def test_rama_y_renombre_incompletos(self):
        for caso in ("rama", "renombre"):
            with self.subTest(caso=caso), escenario() as a:
                a.certificar()
                api = a.ctx.observador.api
                vistos = []

                def consultar(ep, *args, **kw):
                    doc = api(ep, *args, **kw)
                    if caso == "rama" and ep.endswith("/pulls/9"):
                        doc["base"]["ref"] = "-invalida"
                        vistos.append(ep)
                    if caso == "renombre" and "/pulls/9/files?" in ep:
                        doc[0][0].update(status="renamed", previous_filename="")
                        vistos.append(ep)
                    return doc

                with patch.object(a.ctx.observador, "api", consultar):
                    a.ctx.tick(400)
                self.assertTrue(vistos)
                self.assertFalse(a.avisos("avisar-caducidad"))
                a.comprobar_envios(0)

    def test_reloj_del_primer_registro(self):
        with escenario() as a:
            a.certificar()
            tr = a.estado().trenes[-1]
            a.cortar(400, "evidencia-guardada", lectura="pendiente")
            with a.ledger() as l:
                self.assertEqual(obligaciones.pendientes(l.db, b.REPO)["reloj", tr.id]["plazos"][0], 400)
            self.assertFalse(a.eventos("efecto-fallido"))
            a.reiniciar()
            with patch.object(a.ctx.observador, "ci_candidato",
                              side_effect=lambda s: (s.trenes[-1], ResultadoCI("pendiente"))):
                a.ctx.tick(3999)
                self.assertIsNone(a.estado().pausa)
                a.ctx.tick(4000)
            self.assertEqual(a.estado().pausa.detalle, "pre-aterrizaje:ci-sin-resultado")
            a.comprobar_envios(0)

    def test_orden_con_git_ilegible(self):
        for motivo, pendiente, accion, aplicada in (
                ("infraestructura", False, "reanudar", True),
                ("infraestructura", False, "abortar", False),
                ("promocion-rechazada", True, "abortar", True),
                ("promocion-rechazada", False, "reanudar", False)):
            with self.subTest(motivo=motivo, accion=accion, pendiente=pendiente), escenario() as a:
                a.certificar()
                a.cortar(400, "antes-ejecutar")
                with a.ledger() as l:
                    s = l.estado(b.REPO, historia=True)
                    tr = s.trenes[-1]
                    tr = replace(tr, fase=replace(tr.fase, reintento_pendiente=pendiente))
                    detalle = "pre-aterrizaje:ci-sin-resultado" if motivo == "infraestructura" else ""
                    l.guardar_paso(replace(s, trenes=s.trenes[:-1] + (tr,),
                                          pausa=Pausa(motivo, detalle=detalle)), (), 410)
                a.orden(420, "juicio", "--decision", accion, "--tren", tr.id)
                with patch.object(a.ctx.git, "leer_ref", side_effect=FalloGit("incierto")):
                    a.ctx.tick(500)
                with a.ledger() as l:
                    self.assertEqual(l.siguiente_decision(b.REPO) is None, aplicada)
                a.comprobar_envios(0)

    def test_deuda_al_perder_permiso_o_cuota(self):
        for caso in ("inicial", "refresco", "cuota"):
            with self.subTest(caso=caso), escenario() as a:
                c = a.certificar()
                a.ctx.config["pre_aterrizaje"] = dict(comando=[sys.executable], plazo_s=10)
                if caso == "inicial":
                    with patch("preaterrizaje.invocar", return_value="esperar"):
                        a.ctx.tick(370)
                a.agregar(10)
                ultima = 2 if caso == "inicial" else 4
                api, vistas = a.ctx.observador.api, []

                def consultar(ep, *args, **kw):
                    if caso == "cuota" and len(vistas) == ultima and "/commits/" + c.C + "/" in ep:
                        raise LimiteGitHub("core", 500)
                    doc = api(ep, *args, **kw)
                    if ep.endswith("/pulls/9"):
                        vistas.append(doc)
                        if caso != "cuota" and len(vistas) == ultima:
                            doc["mergeable"] = False
                    if ep.endswith("/pulls/10") and len(vistas) >= ultima - 1:
                        doc["base"]["ref"] = "release"
                    return doc

                class Corte(Exception):
                    pass

                def cortar(nombre, efecto):
                    if nombre == "evidencia-guardada":
                        raise Corte

                a.ctx.observador.paralelas = 1
                with patch.object(a.ctx.observador, "api", consultar), patch(
                        "preaterrizaje.invocar", return_value="seguir") as gancho, self.assertRaises(Corte):
                    a.ctx.tick(400, frontera=cortar)
                self.assertEqual(len(vistas), ultima)
                self.assertEqual([x.args[-1] for x in gancho.call_args_list],
                                 [] if caso == "inicial" else ["verificar"])
                with a.ledger() as l:
                    self.assertTrue(any(k[0] == "rechazo" for k in obligaciones.pendientes(l.db, b.REPO)))
                    fila, = l.db.execute("SELECT payload FROM pre_aterrizajes WHERE pendiente")
                    self.assertTrue(json.loads(fila[0]).get("cancelacion_requerida"))
                a.comprobar_envios(0)

    def test_preparacion_con_mismo_id_y_datos_distintos(self):
        for campo in ("prs", "almacen_git", "arbol"):
            with self.subTest(campo=campo), escenario() as a:
                a.certificar()
                a.ctx.config["pre_aterrizaje"] = dict(comando=[sys.executable], plazo_s=10)
                with patch("preaterrizaje.invocar", return_value="esperar"):
                    a.ctx.tick(400)
                with a.ledger() as l:
                    fila, = l.db.execute("SELECT payload FROM pre_aterrizajes WHERE pendiente")
                    registro = json.loads(fila[0])
                    if campo == "arbol":
                        registro[campo] = "0" * 40
                    else:
                        registro["solicitud"][campo] = [] if campo == "prs" else "otro"
                    l.db.execute("UPDATE pre_aterrizajes SET payload=?", (json.dumps(registro),))
                a.reiniciar()
                with patch("preaterrizaje.invocar", return_value="seguir") as gancho:
                    a.ctx.tick(520)
                self.assertNotIn("verificar", [x.args[-1] for x in gancho.call_args_list])
                a.comprobar_envios(0)

    def test_entrada_obsoleta_no_cancela_la_siguiente(self):
        with escenario() as a:
            a.certificar()
            a.ctx.config["pre_aterrizaje"] = dict(comando=[sys.executable], plazo_s=10)
            with patch("preaterrizaje.invocar", return_value="esperar"):
                a.ctx.tick(400)
            with a.ledger() as l:
                previo = Previo(l, a.ctx.git, a.ctx.config, None)
                previa, = previo.pendientes(b.REPO)
                actual = dict(previa, vence_espera=previa["vence_espera"] + 10, apertura="otra")
                l.db.execute("UPDATE pre_aterrizajes SET payload=?", (json.dumps(actual),))
                with patch("preaterrizaje.invocar", return_value="cancelado") as gancho:
                    previo.cancelar(previa)
                gancho.assert_not_called()
                self.assertEqual(previo.pendientes(b.REPO), [actual])

    def test_operacion_y_efecto(self):
        with escenario() as a:
            a.certificar()
            a.cortar(400, "envio-guardado")
            a.reiniciar()
            a.ctx.tick(520)
            marcas = [e for e in a.eventos("obligacion") if e["tipo"] == "envio"]
            self.assertEqual([m["estado"] for m in marcas], ["posible", "posible", "aceptado"])
            self.assertEqual(len({m["clave"] for m in marcas}), 1)
            self.assertTrue(all(m.get("operacion") for m in marcas))
            self.assertNotEqual(marcas[0]["operacion"], marcas[1]["operacion"])
            self.assertEqual(marcas[1]["operacion"], marcas[2]["operacion"])
            a.comprobar_envios(1)

    def test_copia_ausente_antes_y_despues(self):
        for llegada in (False, True):
            with self.subTest(llegada=llegada), escenario() as a:
                c = a.certificar()
                if llegada:
                    a.ctx.tick(400)
                    self.assertEqual(a.remoto(), c.C)
                ruta = a.ctx.git.ruta
                ruta.rename(a.raiz / "apartada")
                a.reiniciar()
                a.ctx.tick(520)
                a.comprobar_envios(int(llegada))
                self.assertFalse(a.avisos("avisar-aterrizaje"))
                self.assertFalse(a.avisos("avisar-caducidad"))
                if llegada:
                    self.assertIsInstance(a.estado().trenes[-1].fase, Promoviendo)
                else:
                    self.assertEqual(a.estado().trenes[-1].fase, Terminal("REARMAR"))

    def test_desconexion_con_preparacion(self):
        from test_u18_r2 import ContextoR2
        from test_u18_r3 import ContextoR3

        for contexto in (ContextoR2, ContextoR3):
            for fallo_previo in (False, True):
                with self.subTest(contexto=contexto, fallo_previo=fallo_previo):
                    a = contexto()
                    self.addCleanup(a.doCleanups)
                    a.setUp()
                    a.preparar()
                    a.modo("seguir")
                    llamadas = []
                    git = a.contexto.git.git

                    def desconectar(*args, **kw):
                        if args[0] == "push" and args[-1].endswith(":refs/heads/main"):
                            llamadas.append(args[-1])
                            if fallo_previo and len(llamadas) == 1:
                                return CompletedProcess(args, 1, f'!\t{args[-1]}\t[remote rejected]\n', '')
                            raise FalloGit("transporte-push")
                        return git(*args, **kw)

                    if fallo_previo:
                        (a.raiz / "cancelacion-falla").touch()
                    with patch.object(a.contexto.git, "git", desconectar):
                        if fallo_previo:
                            a.hasta(lambda: len(a.llamadas("cancelar")) == 1)
                            self.assertTrue(a.diario()[0][0]["cancelacion_requerida"])
                            (a.raiz / "cancelacion-falla").rename(a.raiz / "cancelacion-recuperada")
                        for _ in range(3):
                            a.tick()
                    self.assertEqual(len(llamadas), 1 + fallo_previo)
                    self.assertEqual(a.remoto(), a.B)
                    self.assertEqual(len(a.llamadas("cancelar")), 2 * fallo_previo)
                    self.assertEqual(len(a.llamadas("verificar")), len(llamadas))
                    self.assertEqual(a.diario()[0][1], 1)
                    c = llamadas[0].split(":")[0]
                    a.comando(a.origen, "update-ref", "refs/heads/main", c, a.B)
                    a.hasta(lambda: a.estado().trenes[0].fase == Terminal("ATERRIZADO"), limite=6)
                    self.assertEqual(len(a.llamadas("cancelar")), 2 * fallo_previo)
                    self.assertEqual(a.diario()[0][1], 0)
                    a.doCleanups()

    def test_autorizacion_retirada_al_tomar_el_escritor(self):
        with escenario() as a:
            a.certificar()
            ruta = a.raiz / "apto-9.json"
            doc = json.loads(ruta.read_text())
            ruta.write_text(json.dumps(dict(doc, verificado="Verificado")))
            a.ctx.config["heads_autorizados"] = [doc["head"]]
            marcas = []

            def retirar(nombre, efecto):
                if nombre == "envio-guardado":
                    marcas.append(efecto.clave)
                    a.ctx.config["heads_autorizados"].clear()

            with respuestas(a, lambda i, pr: pr.update(labels=[dict(name="alto-riesgo")])):
                a.ctx.tick(400, frontera=retirar)
            self.assertEqual(len(marcas), 1)
            a.comprobar_envios(0)
