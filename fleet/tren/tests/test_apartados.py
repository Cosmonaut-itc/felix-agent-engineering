"""Diagnóstico detenido y carril independiente. Sólo Git temporal y dobles locales."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_activo as activo
from test_activo import REPO
import test_aterrizaje as git_fixture
from dominio import (Certificado, Diagnosticando, Entrega, Retenido, Terminal,
                     datos, desde_datos)


class Apartados(unittest.TestCase):
    comando, commit = git_fixture.AterrizajeTests.comando, git_fixture.AterrizajeTests.commit
    push, remoto = git_fixture.AterrizajeTests.push, git_fixture.AterrizajeTests.remoto
    ledger, estado = activo.ActivoTests.ledger, activo.ActivoTests.estado

    def setUp(self):
        def numerar():
            self.miembros = [(1382 + n, head) for n, head in self.miembros]
            for pr, head in self.miembros:
                self.push(head, f"refs/pull/{pr}/head")

        activo.ActivoTests.setUp(self, numerar)
        self.ctx = self.contexto
        self.ctx.config.update(apartar_diagnosticos=True, costo_suite_sana_s=1200)
        self.ctx.config["miembros"].append(["2", self.miembros[1][1]])
        (self.raiz / "producto-rojo").touch()
        self.fallos = (activo.F,) + tuple(replace(activo.F, unidad=f"unidad-{n}") for n in range(9))
        suite, repetir = activo.suite_fixture, activo.repeticion_fixture
        for nombre, fn in (
            ("suite_fixture", lambda c, codigo, fs: suite(c, codigo, self.fallos if fs else ())),
            ("repeticion_fixture", lambda ruta, sha, c, f, vs: repetir(ruta, sha, c, f, ("pasa", "pasa"))),
        ):
            parche = patch.object(activo, nombre, fn)
            parche.start()
            self.addCleanup(parche.stop)

    def agregar(self, pr, deps=(), archivo=None, padre=None):
        head = self.commit({"comun": "base\n", archivo or f"nuevo-{pr}": "otro\n"},
                           padres=(padre or self.B,), mensaje=str(pr))
        self.push(head, f"refs/pull/{pr}/head")
        self.ctx.config["miembros"].append([str(pr), head])
        apto = self.raiz / f"apto-{pr}.json"
        contenido = dict(head=head, veredicto="APTO", hallazgos_abiertos=0)
        if deps is not None:
            contenido["dependencias"] = dict(base=self.B, completa=True, directas=deps)
        apto.write_text(json.dumps(contenido))
        with self.ledger() as ledger:
            ledger.entregar(Entrega(REPO, pr, head, str(apto),
                json.dumps(dict(head=head, resultado="limpio"))), pr)
        return head

    def preparar(self):
        for ahora in range(100, 220, 10):
            self.ctx.tick(ahora)
            estado = self.estado()
            fase = estado.trenes[0].fase
            if isinstance(fase, Diagnosticando) and len(fase.evidencias) == 1:
                self.antes = estado
                self.deteccion = ahora - 20
                return
            self.assertIsNone(estado.pausa)
        self.fail("no llegó la primera repetición")

    def test_incidente_y_carril(self):
        self.preparar()
        depende = self.agregar(4, (self.miembros[0],))
        self.agregar(5, ((4, depende),))
        self.agregar(6, None)
        self.agregar(7, archivo="pr-1")
        self.agregar(8, padre=self.miembros[1][1])
        head = self.agregar(9)
        with patch.object(self.ctx.hasito, "cancelar_corridas", side_effect=AssertionError):
            self.ctx.tick(self.deteccion + 300)
        estado = self.estado()
        self.assertIsNone(estado.pausa)
        cierre = estado.trenes[0].fase
        self.assertEqual(cierre.resultado, "APARTADO")
        exp = cierre.expediente
        self.assertEqual(exp.entradas, self.antes.entradas)
        fase = exp.tren.fase
        self.assertEqual(fase.fallos, self.fallos)
        self.assertEqual(len(fase.evidencias), 2)
        self.assertEqual({e.solicitud.objetivo for e in fase.evidencias}, {"C", "B"})
        self.assertEqual({e.solicitud.fallo for e in fase.evidencias}, {activo.F})
        for e in fase.evidencias:
            self.assertEqual([i.veredicto for i in e.resultado.unidades[0].intentos], ["pasa"] * 2)
        self.assertEqual(exp.sha256, hashlib.sha256(Path(fase.suite).read_bytes()).hexdigest())
        self.assertEqual(exp.liberado - exp.detectado, 300)
        self.ctx.config["apartar_diagnosticos"] = False
        self.agregar(1383, padre=self.miembros[0][1])
        for n in range(12):
            self.ctx.tick(self.deteccion + 360 + n * 60)
            estado = self.estado()
            self.assertIsNone(estado.pausa)
            self.assertEqual(estado.trenes[0].fase, cierre)
            self.assertEqual(estado.entradas[:3], exp.entradas)
            self.assertTrue(all(isinstance(e.admision, Retenido) for e in estado.entradas[3:]
                                if e.entrega.pr != 9))
            self.assertEqual(len(estado.trenes), 2)
            if estado.trenes[1].fase == Terminal("ATERRIZADO"):
                break
        self.assertEqual(estado.trenes[1].fase, Terminal("ATERRIZADO"))
        self.assertEqual(self.comando(self.origen, "merge-base", self.remoto(), head), head)
        self.ctx.config["apartar_diagnosticos"] = True
        with self.ledger() as ledger:
            ledger.guardar_paso(estado, (), 100000)
            self.assertEqual(ledger.estado(REPO).trenes[0].fase, cierre)
            self.assertEqual(ledger.estado(REPO).entradas[:3], exp.entradas)
            self.assertFalse(ledger.absoluciones_recientes(REPO, 500))
            efectos = [json.loads(r[0]) for r in ledger.db.execute("SELECT payload FROM effects")]
            self.assertFalse(any(e["tipo"] in ("devolver", "promover") and
                                 e["datos"][0] == exp.tren.id for e in efectos))
            self.assertEqual([e["tipo"] for e in efectos if e["datos"][0] == estado.trenes[1].id
                              and not e["tipo"].startswith("avisar")][:4],
                             ["armar-candidato", "solicitar-ci", "iniciar-suite", "promover"])

    def test_apagado(self):
        self.ctx.config.pop("apartar_diagnosticos")
        self.preparar()
        self.ctx.tick(200)
        self.assertEqual(self.estado().pausa.motivo, "necesita-juicio")
        self.ctx.config["apartar_diagnosticos"] = True
        self.ctx.tick(300)
        self.assertIsInstance(self.estado().trenes[0].fase, Diagnosticando)

    def test_historico(self):
        original = {"_tipo": "Terminal", "resultado": "ATERRIZADO"}
        self.assertEqual(datos(desde_datos(original)), original)
        self.ctx.config.pop("apartar_diagnosticos")
        self.preparar()
        foto = self.eventos("operativo")[-1]["estado"]
        self.assertNotIn("origen_sha256", foto["trenes"][0]["fase"])
        self.assertEqual(datos(desde_datos(foto)), foto)

    def eventos(self, tipo):
        with self.ledger() as ledger:
            return [json.loads(r[0]) for r in ledger.db.execute(
                "SELECT payload FROM events WHERE repo=? AND tipo=?", (REPO, tipo))]

    def medir(self, segundos):
        self.preparar()
        self.agregar(9)
        _, salida = self.ctx.tick(self.deteccion + segundos)
        self.assertEqual(salida["liberacion_confirmada_s"], segundos)
        evento, = self.eventos("diagnostico-apartado")
        self.assertEqual(evento["segundos"], segundos)
        self.assertEqual(evento["en_plazo"], segundos <= 300)
        self.assertFalse(self.eventos("avance-independiente"))
        for n in (1, 2):
            self.ctx.tick(self.deteccion + segundos + n * 60)
        avance, = self.eventos("avance-independiente")
        self.assertEqual(avance["segundos"], segundos + 120)
        self.assertEqual(avance["apartado"], evento["tren"])
        print("detección a liberación y a armado (s)", segundos, avance["segundos"])

    def test_299(self):
        self.medir(299)

    def test_300(self):
        self.medir(300)

    def test_301(self):
        self.medir(301)

    def test_caida_antes_y_despues_commit_y_dos_ejecutores(self):
        self.preparar()
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        inicio = """
import os
from test_activo import Contexto
ctx = Contexto(sys.argv[3])
"""
        antes = """
import ledger
original = ledger.guardar_foto
def cortar(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(71)
ledger.guardar_foto = cortar
ctx.tick(180)
"""
        despues = """
def cortar(nombre, efecto):
    if nombre == 'paso-guardado':
        os._exit(72)
ctx.tick(190, frontera=cortar)
"""
        def hijo(codigo):
            proceso = activo.ActivoTests.hijo(self, inicio + codigo)
            self.addCleanup(lambda: proceso.poll() is None and proceso.kill())
            return proceso

        uno = hijo(antes)
        self.assertEqual(uno.wait(timeout=30), 71, uno.communicate())
        self.assertEqual(self.estado(), self.antes)
        self.assertFalse(self.eventos("diagnostico-apartado"))
        with self.ledger() as ledger:
            self.assertEqual([f["estado"] for f in ledger.outbox(REPO)], ["resultado"])
        dos, tres = hijo(despues), hijo(despues)
        for proceso in dos, tres:
            self.assertEqual(proceso.wait(timeout=30), 72, proceso.communicate())
        self.ctx.tick(210)
        self.assertEqual(len(self.eventos("diagnostico-apartado")), 1)
        self.assertFalse(self.eventos("avance-independiente"))
        self.assertFalse(self.eventos("efectos-cancelados"))
        with self.ledger() as ledger:
            self.assertFalse(ledger.outbox(REPO))
            self.assertEqual(ledger.estado(REPO).trenes[0].fase.resultado, "APARTADO")

    def comprobar_pausa(self):
        self.ctx.tick(190)
        estado = self.estado()
        self.assertIsNotNone(estado.pausa)
        self.assertIsInstance(estado.trenes[0].fase, Diagnosticando)
        self.assertFalse(self.eventos("diagnostico-apartado"))
        self.assertFalse(self.eventos("intermitente-absuelto"))
        self.assertFalse(self.eventos("efectos-cancelados"))
        self.assertEqual(self.remoto(), self.B)

    def test_sin_evidencia_roja(self):
        self.preparar()
        Path(self.antes.trenes[0].fase.suite).rename(self.raiz / "perdida")
        self.comprobar_pausa()

    def test_evidencia_roja_alterada(self):
        self.preparar()
        Path(self.antes.trenes[0].fase.suite).write_text("{}")
        self.comprobar_pausa()

    def test_ventana(self):
        self.preparar()
        self.ctx.config["heads_autorizados"] = [
            dict(head=self.miembros[0][1], ventana=dict(inicio="2020-01-01T00:00:00Z",
                                                        fin="2040-01-01T00:00:00Z"))]
        self.comprobar_pausa()

    def test_decision_manual(self):
        from dominio import Decision
        self.preparar()
        with self.ledger() as ledger, ledger.candado(REPO):
            ledger.registrar_decision(Decision("pausar", REPO, None, "pausar", None,
                                                "operador", 170, "", None))
        self.comprobar_pausa()
        self.assertEqual(self.estado().pausa.motivo, "manual")
        with self.ledger() as ledger:
            self.assertEqual([f["estado"] for f in ledger.outbox(REPO)], ["resultado"])

    def test_preparacion_abierta(self):
        self.preparar()
        with patch("preaterrizaje.Previo.pendientes", return_value=[{"snapshot": "abierto"}]), \
                patch("preaterrizaje.Previo.limpiar"):
            self.comprobar_pausa()

    def test_diario_incluye_efectos_ocultos(self):
        from apartados import diario
        from dominio import Efecto
        from ledger import codificar
        self.preparar()
        with self.ledger() as ledger, ledger.candado(REPO):
            tren = self.antes.trenes[0]
            consumido = ledger.outbox(REPO)[0]["clave"]
            self.assertTrue(diario(ledger.db, REPO, tren, consumido))
            for tipo, estados in (("promover", ("completo", "cancelado", "fallido", "ejecutando")),
                                  ("repetir", ("cancelado", "fallido", "ejecutando", "pendiente"))):
                for estado in estados:
                    with self.subTest(tipo=tipo, estado=estado):
                        ledger.db.execute("SAVEPOINT prueba")
                        efecto = Efecto("otro", tipo, (tren.id,))
                        ledger.db.execute("INSERT INTO effects VALUES (?, ?, ?)",
                                          (efecto.clave, REPO, codificar(efecto)))
                        ledger.db.execute("INSERT INTO outbox VALUES (?, ?)", (efecto.clave, estado))
                        ledger.db.execute("INSERT INTO effect_results VALUES (?, ?)",
                                          (efecto.clave, json.dumps(dict(observacion=dict(tren_id=tren.id)))))
                        self.assertIsNone(diario(ledger.db, REPO, tren, consumido))
                        ledger.db.execute("ROLLBACK TO prueba")
                        ledger.db.execute("RELEASE prueba")

    def test_adelanto_ilegible_o_sin_confirmar(self):
        from adaptadores.jale import Jale
        self.preparar()
        tren = self.antes.trenes[0]
        adaptador = Jale(self.raiz / "local", estado=self.raiz / "adelantos")
        self.assertTrue(adaptador.sin_adelantos_pendientes(tren))
        indice = adaptador.indice_adelantos(tren.id)
        indice.mkdir(parents=True)
        archivo = indice / ("a" * 64 + ".contract.json")
        archivo.write_text("false")
        self.assertFalse(adaptador.sin_adelantos_pendientes(tren))
        archivo.write_text("true")
        registro = adaptador.estado / ("a" * 64) / "1/0"
        registro.mkdir(parents=True)
        (registro / "prelanzada.json").write_text("true")
        self.assertFalse(adaptador.sin_adelantos_pendientes(tren))
        with patch.object(self.ctx.hasito, "sin_adelantos_pendientes",
                          side_effect=OSError("ilegible")):
            self.comprobar_pausa()

    def test_sin_cobertura_ciclo_y_ascendencia(self):
        self.preparar()
        a, b = self.agregar(4), self.agregar(5)
        self.agregar(6, ((7, "c" * 40),))
        self.agregar(8, padre=self.miembros[0][1])
        for pr, cambio in [(4, dict(directas=[[5, b]])), (5, dict(directas=[[4, a]])),
                           (9, dict(completa=False)), (10, dict(base="e" * 40)),
                           (11, dict(truncado=True)), (12, dict(directas=[[4, "d" * 40]]))]:
            if pr > 8:
                self.agregar(pr)
            ruta = self.raiz / f"apto-{pr}.json"
            apto = json.loads(ruta.read_text())
            apto["dependencias"].update(cambio)
            ruta.write_text(json.dumps(apto))
        self.ctx.tick(180)
        self.ctx.tick(240)
        self.assertEqual(len(self.estado().trenes), 1)
        self.assertTrue(all(isinstance(e.admision, Retenido) for e in self.estado().entradas[3:]))
        self.assertFalse(self.eventos("avance-independiente"))

    def certificar(self):
        self.preparar()
        self.agregar(9)
        for n in range(12):
            self.ctx.tick(180 + 10 * n)
            fase = self.estado().trenes[-1].fase
            if isinstance(fase, Certificado):
                return fase
        self.fail("faltó el certificado independiente")

    def test_perdida_justo_antes_del_push(self):
        self.certificar()
        ruta = Path(self.estado().trenes[0].fase.expediente.tren.fase.suite)
        def frontera(nombre, efecto):
            if nombre == "antes-ejecutar" and efecto.tipo == "promover":
                ruta.rename(self.raiz / "perdida")
        self.ctx.tick(350, frontera=frontera)
        self.assertFalse(ruta.exists())
        self.assertEqual(self.remoto(), self.B)
        self.assertNotEqual(self.estado().trenes[-1].fase, Terminal("ATERRIZADO"))

    def test_base_nueva_exige_otro_certificado(self):
        viejo = self.certificar()
        base = self.commit({"comun": "base\n", "main": "avance\n"}, padres=(self.B,))
        self.push(base, "refs/heads/main")
        ruta = self.raiz / "apto-9.json"
        apto = json.loads(ruta.read_text())
        apto["dependencias"]["base"] = base
        ruta.write_text(json.dumps(apto))
        for n in range(12):
            self.ctx.tick(300 + 10 * n)
            self.assertEqual(self.remoto(), base)
            fase = self.estado().trenes[-1].fase
            if isinstance(fase, Certificado):
                self.assertEqual(fase.B, base)
                self.assertNotEqual(fase.C, viejo.C)
                self.assertNotEqual(fase.suite, viejo.suite)
                break
        else:
            self.fail("no recertificó")

    def test_jale_diez_rojos_nueve_sin_repetir(self):
        self.incidente_jale(1)

    def test_jale_tanda_sin_confirmar_retiene(self):
        self.incidente_jale(2)

    def incidente_jale(self, paralelas):
        import shlex
        import subprocess
        import sys
        import test_jale
        from adaptadores.jale import Jale
        productor = self.raiz / "productor.py"
        productor.write_text(test_jale.PRODUCTOR)
        lanzador = self.raiz / "local.sh"
        lanzador.write_text("exec " + shlex.join([sys.executable, str(productor), str(self.raiz)])
                            + ' "$@"\n')
        unidades = [dict(unidad=f"src/u{n}.contract.test.ts", resultado="falla", duracion_s=4,
                         firma=test_jale.FIRMA, fallidas=1) for n in range(10)]
        (self.raiz / "plan.json").write_text(json.dumps([
            dict(estados=["falla"], cambiar=dict(unidades=unidades)), {}]))
        self.ctx.hasito = Jale(lanzador, modos=("contract",), host="desktop",
                               repeticiones_paralelas=paralelas)
        iniciar = subprocess.Popen
        def conservar(*args, **kwargs):
            proceso = iniciar(*args, **kwargs)
            self.addCleanup(proceso.wait, timeout=30)
            return proceso

        procesos = patch("subprocess.Popen", side_effect=conservar)
        procesos.start()
        self.addCleanup(procesos.stop)
        for n in range(25):
            self.ctx.tick(100 + 10 * n)
            estado = self.estado()
            if estado.pausa and paralelas > 1:
                tren = estado.trenes[0]
                self.assertEqual(estado.pausa.motivo, "necesita-juicio")
                self.assertTrue(list(self.ctx.hasito.prelanzadas_sin_leer(tren.id, tren.fase)))
                self.assertFalse(self.eventos("diagnostico-apartado"))
                self.assertFalse(self.eventos("efectos-cancelados"))
                self.assertEqual(self.remoto(), self.B)
                return
            self.assertIsNone(estado.pausa)
            if isinstance(estado.trenes[0].fase, Terminal):
                break
        self.assertEqual(paralelas, 1)
        cierre = estado.trenes[0].fase
        self.assertEqual(cierre.resultado, "APARTADO")
        fase = cierre.expediente.tren.fase
        self.assertEqual([f.unidad for f in fase.fallos], [u["unidad"] for u in unidades])
        self.assertEqual({e.solicitud.objetivo for e in fase.evidencias}, {"C", "B"})
        repetidas = {e.solicitud.fallo for e in fase.evidencias}
        self.assertEqual(len(set(fase.fallos) - repetidas), 9)
        for e in fase.evidencias:
            self.assertEqual([i.veredicto for i in e.resultado.unidades[0].intentos], ["pasa"] * 2)
        self.assertFalse(self.eventos("intermitente-absuelto"))
        self.assertEqual(self.remoto(), self.B)

    def test_presupuesto_sin_repeticiones(self):
        self.ctx.config["costo_suite_sana_s"] = 2
        for n in range(5):
            self.ctx.tick(100 + n * 10)
        exp = self.estado().trenes[0].fase.expediente
        self.assertTrue(exp.pausa.detalle.startswith("presupuesto-agotado:"))
        self.assertFalse(exp.tren.fase.evidencias)
        self.assertEqual(exp.tren.fase.presupuesto_s, 1)
        self.assertEqual(exp.tren.fase.fallos, self.fallos)

    def test_referencias_vivas_y_politica_desactivada(self):
        from archivables import dueños, referencias_vivas
        from operador import Snapshots
        self.preparar()
        self.ctx.tick(180)
        estado = self.estado()
        tren = estado.trenes[0]
        exp = tren.fase.expediente
        self.ctx.config["apartar_diagnosticos"] = False
        self.ctx.tick(90000)
        self.ctx.config["apartar_diagnosticos"] = True
        self.ctx.tick(180000)
        with self.ledger() as ledger:
            self.assertEqual(ledger.estado(REPO), estado)
            raiz = ledger.directorio
            referencias, shas = referencias_vivas(
                raiz, ledger.db, *dueños(raiz / "hasito", ledger.db, REPO), REPO)
            self.assertIn(Path(exp.tren.fase.suite), referencias)
            self.assertIn(exp.tren.fase.candidato.C, shas)
            self.assertIn(self.B, shas)
            for nombre in ("usado", "nuevo"):
                ruta = str(self.raiz / nombre)
                ledger.db.execute("INSERT INTO snapshots_operador VALUES (?, ?, ?)", (ruta, REPO, ruta))
            usado = str(self.raiz / "usado")
            ledger.db.execute("INSERT INTO snapshots_usados VALUES (?, ?)", (usado, tren.id))
            Snapshots(ledger, REPO, self.ctx.git, self.ctx.config, 180000).limpiar(estado, (), 180000)
            self.assertEqual(ledger.db.execute("SELECT ruta FROM snapshots_usados").fetchone()[0], usado)

    def test_fifo_antes_de_readmision_y_segundo_apartado(self):
        self.preparar()
        self.agregar(9)
        (self.raiz / "ci-pendiente").touch()
        self.ctx.tick(180)
        estado = self.estado()
        self.assertEqual(estado.entradas[:3], self.antes.entradas)
        self.assertEqual(estado.trenes[0].fase.expediente.entradas, self.antes.entradas)
        (self.raiz / "ci-pendiente").rename(self.raiz / "fin-pendiente")
        self.ctx.config["miembros"].append(["2", dict(self.ctx.config["miembros"])["9"]])
        for n in range(12):
            self.ctx.tick(190 + 10 * n)
            estado = self.estado()
            if len(estado.trenes) == 2 and isinstance(estado.trenes[-1].fase, Terminal):
                break
        self.assertEqual([t.fase.resultado for t in estado.trenes], ["APARTADO"] * 2)
        self.agregar(10, archivo="nuevo-9")
        self.agregar(11, archivo="pr-2")
        self.ctx.tick(400)
        self.assertEqual(len(self.estado().trenes), 2)
        self.assertEqual(len(self.eventos("diagnostico-apartado")), 2)

    def test_cambio_de_politica_no_reinterpreta(self):
        self.preparar()
        self.ctx.config["costo_suite_sana_s"] = 600
        self.comprobar_pausa()

    def test_opcion_falsa(self):
        self.ctx.config["apartar_diagnosticos"] = False
        self.preparar()
        self.comprobar_pausa()
        self.assertFalse(self.estado().trenes[0].fase.origen_sha256)

    def test_configuracion_invalida(self):
        from observador import configuracion
        ruta = self.raiz / "config-prueba.json"
        for valor in ("true", 1, None):
            with self.subTest(valor=valor):
                ruta.write_text(json.dumps({"repos": {REPO: dict(self.ctx.config,
                                                   apartar_diagnosticos=valor)}}))
                with self.assertRaisesRegex(ValueError, "apartar_diagnosticos"):
                    configuracion(ruta, REPO)

    def test_pausa_global_y_motivos_ajenos(self):
        from dominio import Pausa
        self.preparar()
        with self.ledger() as ledger:
            for motivo in ("etapa-1", "manual", "infraestructura", "necesita-juicio"):
                with self.subTest(motivo=motivo):
                    pausa = Pausa(motivo, detalle="resultado-desconocido")
                    ledger.guardar_paso(replace(self.antes, pausa=pausa), (), 170)
                    self.comprobar_pausa()
                    self.assertEqual(self.estado().pausa.motivo, motivo)
                    self.assertEqual([f["estado"] for f in ledger.outbox(REPO)], ["resultado"])

    def test_cambio_de_declaracion_antes_del_push(self):
        self.certificar()
        ruta = self.raiz / "apto-9.json"
        def frontera(nombre, efecto):
            if nombre == "antes-ejecutar" and efecto.tipo == "promover":
                apto = json.loads(ruta.read_text())
                apto["dependencias"]["directas"] = [self.miembros[0]]
                ruta.write_text(json.dumps(apto))
        self.ctx.tick(350, frontera=frontera)
        self.assertTrue(json.loads(ruta.read_text())["dependencias"]["directas"])
        self.assertEqual(self.remoto(), self.B)
        self.assertNotEqual(self.estado().trenes[-1].fase, Terminal("ATERRIZADO"))

    def test_preparacion_anterior_aunque_ya_cerro(self):
        self.preparar()
        with self.ledger() as ledger:
            anterior = {"solicitud": {"tren": self.antes.trenes[0].id}}
            ledger.db.execute("INSERT INTO pre_aterrizajes VALUES (?, ?, ?, 0)",
                              ("previo", REPO, json.dumps(anterior)))
        self.comprobar_pausa()

    def test_origen_perdido_antes_de_consumir_rojo(self):
        for n in range(4):
            self.ctx.tick(100 + 10 * n)
        with self.ledger() as ledger:
            fila, = ledger.outbox(REPO)
            origen = Path(json.loads(fila["resultado"])["observacion"]["suite"])
            origen.rename(self.raiz / "perdida")
        self.ctx.tick(140)
        self.assertEqual(self.estado().pausa.detalle, "origen-distinto")
        self.assertFalse(self.eventos("diagnostico-apartado"))
        with self.ledger() as ledger:
            self.assertEqual(ledger.outbox(REPO), [fila])
