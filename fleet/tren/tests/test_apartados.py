"""Diagnóstico detenido y carril independiente. Sólo Git temporal y dobles locales."""
from dataclasses import replace
import hashlib
import json
import subprocess
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import test_activo as activo
from test_activo import REPO
import test_aterrizaje as git_fixture
from dominio import (Certificado, Diagnosticando, Retenido, Terminal,
                     clave, datos, desde_datos)


class Apartados(unittest.TestCase):
    comando, commit = git_fixture.AterrizajeTests.comando, git_fixture.AterrizajeTests.commit
    push, remoto = git_fixture.AterrizajeTests.push, git_fixture.AterrizajeTests.remoto
    ledger, estado = activo.ActivoTests.ledger, activo.ActivoTests.estado

    def setUp(self):
        if self._testMethodName.startswith("test_jale_"):
            archivos = {f"src/u{n}.contract.test.ts": "fixture" for n in range(10)}
            commit = self.commit
            self.commit = lambda otros, **kw: commit({**archivos, **otros}, **kw)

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
        args = activo.cli.parser().parse_args([
            "entregar", "--repo", REPO, "--pr", str(pr), "--head", head, "--apto", str(apto),
            "--dirigida", json.dumps(dict(head=head, resultado="limpio"))])
        codigo, respuesta = activo.cli.ejecutar(args, ahora=pr)
        self.assertEqual(codigo, 0, respuesta)
        self.assertEqual(respuesta["recibo"], clave("entrega", REPO, pr, head))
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

    def cerrar_como(self, resultado):
        """El paso que aparta cierra el lote con `resultado`; devuelve el doble de cancelar_corridas."""
        import operativo
        real = operativo.apartar

        def apartar(*args, **kwargs):
            nuevo, exp = real(*args, **kwargs)
            return replace(nuevo, trenes=tuple(
                replace(t, fase=Terminal(resultado, exp)) if t.fase == Terminal("APARTADO", exp) else t
                for t in nuevo.trenes)), exp

        self.preparar()
        cancelar = Mock(return_value=())
        with patch.object(operativo, "apartar", apartar), \
                patch.object(self.ctx.hasito, "cancelar_corridas", cancelar):
            self.ctx.tick(self.deteccion + 300)
        self.assertEqual(self.estado().trenes[0].fase.resultado, resultado)
        return cancelar

    def test_un_continuado_conserva_las_corridas_del_lote(self):
        # SEN-9726: CONTINUADO sigue en custodia, como APARTADO.
        self.cerrar_como("CONTINUADO").assert_not_called()

    def test_un_continuado_no_entra_en_la_custodia(self):
        """Un CONTINUADO no retiene miembros: la custodia no lo nombra ni borra la independencia."""
        from dominio import apartados, exigir_custodia
        self.cerrar_como("CONTINUADO")
        estado = self.estado()
        obs = self.ctx.observador.observar(estado, self.deteccion + 400)
        self.assertEqual(apartados(estado), ())
        self.assertEqual(exigir_custodia(estado, obs), obs)
        # El mismo lote como APARTADO sí entra.
        lote = estado.trenes[0]
        apartado = replace(estado, trenes=(replace(lote, fase=replace(lote.fase, resultado="APARTADO")),)
                           + estado.trenes[1:])
        self.assertEqual(tuple(t.id for t in apartados(apartado)), (lote.id,))
        self.assertEqual(exigir_custodia(apartado, obs).custodia, (lote.id,))

    def test_un_lote_cerrado_fuera_de_custodia_captura_sus_corridas(self):
        self.assertEqual(self.cerrar_como("ABORTADO").call_count, 1)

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
        self.assertEqual(exp.inconcluso - exp.detectado, 300)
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
        cierre, = self.eventos("diagnostico-apartado")
        self.assertNotIn("en_plazo", cierre)
        evento, = self.eventos("liberacion-confirmada")
        self.assertEqual(evento["oferta"], "elegible")
        self.assertEqual(evento["tren"], cierre["tren"])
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
        def hijo(codigo, **opciones):
            proceso = activo.ActivoTests.hijo(self, inicio + codigo, **opciones)
            self.addCleanup(lambda: proceso.poll() is None and proceso.kill())
            return proceso

        uno = hijo(antes)
        self.assertEqual(uno.wait(timeout=30), 71, uno.communicate())
        self.assertEqual(self.estado(), self.antes)
        self.assertFalse(self.eventos("diagnostico-apartado"))
        with self.ledger() as ledger:
            self.assertEqual([f["estado"] for f in ledger.outbox(REPO)], ["resultado"])
        bloqueo = """
from ledger import Ledger
evento = Ledger.evento
def interceptar(self, repo, tipo, instante, payload):
    evento(self, repo, tipo, instante, payload)
    if tipo == 'diagnostico-apartado':
        print('candado', flush=True)
        sys.stdin.readline()
Ledger.evento = interceptar
"""
        dos = hijo(bloqueo + despues, stdin=subprocess.PIPE)
        self.assertEqual(dos.stdout.readline().strip(), "candado")
        tres = hijo("ctx.tick(200)")
        with self.assertRaises(subprocess.TimeoutExpired):
            tres.communicate(timeout=.3)
        self.assertEqual(dos.communicate("seguir\n", timeout=30)[1], "")
        self.assertEqual(dos.returncode, 72)
        self.assertEqual(tres.communicate(timeout=30)[1], "")
        self.assertEqual(tres.returncode, 0)
        self.assertFalse(self.eventos("liberacion-confirmada"))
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
        self.ctx.config.update(adaptador="jale", repeticiones_paralelas=paralelas,
                               pre_aterrizaje={"comando": [sys.executable], "plazo_s": 10})
        gancho = patch("preaterrizaje.invocar", return_value="seguir")
        invocar = gancho.start()
        self.addCleanup(gancho.stop)
        self.ctx.hasito = Jale(lanzador, git=self.ctx.git, modos=("contract",), host="desktop",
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
        for commit in (fase.candidato.C, fase.candidato.B):
            for fallo in fase.fallos:
                self.assertTrue(self.ctx.git.existe_archivo(commit, fallo.unidad))
        self.assertEqual(len(self.eventos("diagnostico-apartado")), 1)
        self.assertEqual(len(self.eventos("liberacion-confirmada")), 1)
        ack = self.eventos("operativo")[-1]["consumido"]
        with self.ledger() as ledger:
            self.assertEqual(ledger.db.execute(
                "SELECT estado FROM outbox WHERE clave=?", (ack,)).fetchone()[0], "completo")
        self.assertEqual({e.solicitud.objetivo for e in fase.evidencias}, {"C", "B"})
        repetidas = {e.solicitud.fallo for e in fase.evidencias}
        self.assertEqual(len(set(fase.fallos) - repetidas), 9)
        for e in fase.evidencias:
            self.assertEqual([i.veredicto for i in e.resultado.unidades[0].intentos], ["pasa"] * 2)
        self.assertFalse(self.eventos("intermitente-absuelto"))
        self.assertEqual(self.remoto(), self.B)
        self.agregar(4)
        self.agregar(5, (self.miembros[0],))
        for n in range(12):
            self.ctx.tick(420 + n*120)
            estado = self.estado()
            self.assertEqual(estado.trenes[0].fase, cierre)
            self.assertIsInstance(estado.entradas[4].admision, Retenido)
            if estado.trenes[-1].fase == Terminal("ATERRIZADO"):
                break
        self.assertEqual(estado.trenes[-1].fase, Terminal("ATERRIZADO"))
        fotos = self.eventos("operativo")
        self.assertNotIn("Certificado", [f["estado"]["trenes"][0]["fase"]["_tipo"] for f in fotos])
        self.assertIn("Certificado", [f["estado"]["trenes"][1]["fase"]["_tipo"]
                                      for f in fotos if len(f["estado"]["trenes"]) == 2])
        with self.ledger() as ledger:
            efectos = [json.loads(f[0]) for f in ledger.db.execute("SELECT payload FROM effects ORDER BY rowid")]
        self.assertFalse(any(e["tipo"] in ("devolver", "promover")
                             and e["datos"][0] == cierre.expediente.tren.id for e in efectos))
        self.assertEqual([e["tipo"] for e in efectos if e["datos"][0] == estado.trenes[-1].id
                          and not e["tipo"].startswith("avisar")],
                         ["armar-candidato", "solicitar-ci", "iniciar-suite", "promover"])
        self.assertEqual([c.args[-1] for c in invocar.call_args_list], ["verificar"])
        self.comprobar_cache_jale(cierre.expediente.tren)

    def comprobar_cache_jale(self, tren):
        import fcntl
        jale = self.ctx.hasito
        base = tren.fase.evidencias[1].solicitud
        llave = clave("repetir", tren.id, base.id)
        indice = jale.indice_adelantos(tren.id)
        indice.mkdir(exist_ok=True)
        (indice / (llave + ".contract.json")).write_text("true")
        cache = jale.cache_de_base(tren.fase.candidato, self.B, base.fallo)
        destino = jale.estado / ("f"*64)
        (jale.estado / llave).rename(destino)
        for n in ("1", "2"):
            registro = destino / n / "0"
            archivo = registro / "solicitud.json"
            argv = json.loads(archivo.read_text())
            argv[3] = str(registro / "corrida.log")
            archivo.write_text(json.dumps(argv))
            (cache / n / "registro.json").write_text(json.dumps(str(registro.relative_to(jale.estado))))
        self.assertTrue(jale.sin_adelantos_pendientes(tren))
        sin_base = replace(tren, fase=replace(tren.fase, evidencias=tren.fase.evidencias[:1]))
        self.assertTrue(jale.sin_adelantos_pendientes(sin_base))
        with (registro / "candado").open("a") as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            self.assertFalse(jale.sin_adelantos_pendientes(tren))
        import base64
        log = registro / "corrida.log"
        original = log.read_text()
        lineas = original.splitlines(keepends=True)
        n = next(i for i, linea in enumerate(lineas) if linea.startswith("RECIBO "))
        recibo = json.loads(base64.b64decode(lineas[n].split()[2]))
        recibo["codigo"] = 75
        lineas[n] = "RECIBO jale-recibo@1 " + base64.b64encode(
            json.dumps(recibo).encode()).decode() + "\n"
        log.write_text("".join(lineas))
        (registro / "codigo.json").write_text("75")
        self.assertFalse(jale.sin_adelantos_pendientes(tren))
        log.write_text(original)
        (registro / "codigo.json").write_text("0")
        candidato = tren.fase.evidencias[0].solicitud
        raiz = jale.estado / clave("repetir", tren.id, candidato.id) / "1"
        seleccion = raiz / "efecto-1-1.json"
        seleccion.write_text('[0, "1-1"]')
        intentos = {candidato.id: (1, 1)}
        self.assertTrue(jale.sin_adelantos_pendientes(tren, intentos))
        seleccion.write_text("[7, null]")
        self.assertFalse(jale.sin_adelantos_pendientes(tren, intentos))
        (cache / "1/registro.json").rename(self.raiz / "puntero")
        self.assertFalse(jale.sin_adelantos_pendientes(tren))

    def test_presupuesto_sin_repeticiones(self):
        self.ctx.config["costo_suite_sana_s"] = 2
        for n in range(5):
            self.ctx.tick(100 + n * 10)
        exp = self.estado().trenes[0].fase.expediente
        self.assertTrue(exp.pausa.detalle.startswith("presupuesto-agotado:"))
        self.assertFalse(exp.tren.fase.evidencias)
        self.assertEqual(exp.tren.fase.presupuesto_s, 1)
        self.assertEqual(exp.tren.fase.fallos, self.fallos)
        self.assertEqual(exp.oferta, "sin-elegibles")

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
        directo = self.agregar(12, (self.miembros[0],))
        otro = self.agregar(13, ((9, dict(self.ctx.config["miembros"])["9"]),))
        self.agregar(14, ((12, directo),))
        self.agregar(15, ((13, otro),))
        self.agregar(16)
        self.ctx.tick(520)
        estado = self.estado()
        self.assertEqual(estado.trenes[-1].recibos, (estado.entradas[-1].entrega.recibo,))
        self.assertTrue(all(isinstance(e.admision, Retenido) for e in estado.entradas[4:-1]))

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

    def perder(self, caso, pasos=1, vencido=False):
        import guardia
        self.preparar()
        head = self.agregar(4)
        self.ctx.tick(300)
        for i in range(pasos):
            self.ctx.tick(420 + 120*i)
        antes = self.estado()
        self.assertEqual(len(antes.trenes), 2)
        afectado = antes.trenes[1]
        self.agregar(5)
        if caso == "head":
            nuevo = self.commit({"otro": "nuevo"}, (head,), "cambio")
            self.push(nuevo, "refs/pull/4/head")
            self.ctx.config["miembros"].append(["4", nuevo])
        elif caso == "cerrado":
            (self.raiz / "pr-cerrado-4").touch()
        else:
            (self.raiz / "apto-4.json").rename(self.raiz / "retirado")
        inicio = 90000 if vencido else 420 + 120*pasos
        for instante in range(inicio, inicio + 1440, 120):
            self.ctx.tick(instante)
            estado = self.estado()
            self.assertEqual(estado.trenes[0], antes.trenes[0])
            self.assertEqual(estado.entradas[:3], antes.entradas[:3])
            self.assertIsNone(estado.pausa)
            with self.ledger() as ledger:
                ultima = ledger.db.execute("SELECT instante FROM events WHERE tipo='operativo' "
                                           "ORDER BY seq DESC LIMIT 1").fetchone()[0]
            self.assertEqual(ultima, instante)
            self.assertEqual(guardia.estado_tick(REPO, ultima, instante), "vivo")
            self.assertIsInstance(estado.trenes[1].fase, Terminal)
            if estado.trenes[-1].fase == Terminal("ATERRIZADO"):
                break
        self.assertEqual(estado.trenes[-1].fase, Terminal("ATERRIZADO"))
        self.assertEqual(estado.trenes[-1].recibos, (estado.entradas[4].entrega.recibo,))
        if pasos == 1:
            self.assertNotEqual(self.eventos("avance-independiente")[0]["tren"], afectado.id)

    def test_head_obsoleto(self):
        self.perder("head")

    def test_cerrado(self):
        self.perder("cerrado")

    def test_armado_sin_declaracion(self):
        self.perder("ausente")

    def test_ci_sin_declaracion(self):
        self.perder("ausente", 3)

    def test_suite_sin_declaracion(self):
        self.perder("ausente", 4)

    def test_suite_vencida_sin_declaracion(self):
        self.perder("ausente", 4, True)

    def test_certificado_obsoleto_antes_de_renovar(self):
        viejo = self.certificar()
        base = self.commit({"comun": "base\n", "main": "avance\n"}, padres=(self.B,))
        self.push(base, "refs/heads/main")
        self.ctx.tick(310)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        self.ctx.tick(320)
        entrada = self.estado().entradas[-1].entrega
        with self.ledger() as ledger:
            self.assertEqual(ledger.entregar(entrada, 320), entrada.recibo)
            with self.assertRaisesRegex(ValueError, "referencias distintas"):
                ledger.entregar(replace(entrada, apto="otro"), 320)
        self.assertIsNone(self.estado().entradas[-1].tren)
        ruta = self.raiz / "apto-9.json"
        doc = json.loads(ruta.read_text())
        doc["dependencias"]["base"] = base
        temporal = ruta.with_suffix(".nuevo")
        temporal.write_text(json.dumps(doc))
        temporal.replace(ruta)
        for i in range(10):
            self.ctx.tick(330 + i*120)
            fase = self.estado().trenes[-1].fase
            if isinstance(fase, Certificado):
                self.assertEqual(fase.B, base)
                self.assertNotEqual(viejo.C, fase.C)
                self.assertNotEqual(viejo.suite, fase.suite)
                nuevo = fase
        self.assertEqual(fase, Terminal("ATERRIZADO"))
        self.assertEqual(self.remoto(), nuevo.C)
        self.assertEqual(len(self.eventos("avance-independiente")), 1)

    def test_aviso_ajeno(self):
        self.preparar()
        head = self.agregar(4)
        nuevo = self.commit({"otro": "nuevo"}, (head,), "cambio")
        self.push(nuevo, "refs/pull/4/head")
        self.ctx.config["miembros"].append(["4", nuevo])
        self.ctx.tick(300)
        self.assertEqual(len(self.eventos("diagnostico-apartado")), 1)
        self.assertIn("avisar-caducidad", [e["tipo"] for e in self.eventos("operativo")[-1]["efectos"]])

    def test_repeticion_de_otro_intento(self):
        self.preparar()
        with self.ledger() as ledger:
            ledger.db.execute("UPDATE effect_results SET payload=json_set(payload,"
                              "'$.observacion.suite_intento',5) WHERE clave IN "
                              "(SELECT clave FROM outbox WHERE estado='completo') "
                              "AND json_extract(payload,'$.observacion.repeticion') IS NOT NULL")
        self.comprobar_pausa()

    def test_contencion_no_adelanta_confirmacion(self):
        import threading
        import time
        import operativo
        from ledger import Ledger
        from almacenamiento_eventos import conectar_ledger
        self.preparar()
        self.agregar(4)
        guardar, tick = Ledger.guardar_paso, operativo.tick
        muestras = []

        def reloj():
            return self.deteccion + 298 + time.monotonic() - inicio

        def guardar_con_espera(ledger, *args, **kwargs):
            if not kwargs.get("expediente"):
                return guardar(ledger, *args, **kwargs)
            ruta = ledger.db.execute("PRAGMA database_list").fetchone()[2]
            escritor = conectar_ledger(ruta, check_same_thread=False, isolation_level=None)
            lector = conectar_ledger(ruta, check_same_thread=False, isolation_level=None)
            escritor.execute("BEGIN IMMEDIATE")

            def soltar():
                muestras.append((reloj() - self.deteccion, lector.execute(
                    "SELECT count(*) FROM events WHERE tipo='diagnostico-apartado'").fetchone()[0]))
                escritor.execute("COMMIT")

            espera = threading.Timer(3, soltar)
            espera.start()
            try:
                return guardar(ledger, *args, **kwargs)
            finally:
                espera.join()
                escritor.close()
                lector.close()

        inicio = time.monotonic()
        with patch.object(Ledger, "guardar_paso", guardar_con_espera), patch.object(
                operativo, "tick", lambda *a, **kw: tick(*a, **dict(kw, reloj=reloj))):
            self.ctx.tick(self.deteccion + 298)
        self.assertGreater(muestras[0][0], 300)
        self.assertEqual(muestras[0][1], 0)
        self.assertNotIn("en_plazo", self.eventos("diagnostico-apartado")[0])
        confirmado, = self.eventos("liberacion-confirmada")
        self.assertGreaterEqual(confirmado["segundos"], muestras[0][0])
        self.assertFalse(confirmado["en_plazo"])
        print("invisible y confirmado", muestras, confirmado["segundos"])

    def test_indice_sin_registro(self):
        from adaptadores.jale import Jale
        self.preparar()
        tren = self.antes.trenes[0]
        adaptador = Jale(self.raiz / "local", estado=self.raiz / "adelantos")
        indice = adaptador.indice_adelantos(tren.id)
        indice.mkdir(parents=True)
        (indice / ("a"*64 + ".contract.json")).write_text("true")
        self.assertFalse(adaptador.sin_adelantos_pendientes(tren))

    def test_ventana_de_120_s_sin_encadenar(self):
        for n in range(6):
            self.ctx.tick(100 + n*120)
        self.agregar(4)
        for n in range(6, 9):
            self.ctx.tick(100 + n*120)
        confirmado, = self.eventos("liberacion-confirmada")
        self.assertEqual(confirmado["segundos"], 360)
        self.assertFalse(confirmado["en_plazo"])
        self.assertEqual(self.eventos("avance-independiente")[0]["segundos"], 600)

    def test_sin_cobertura_y_sin_avance(self):
        self.preparar()
        self.agregar(4, None)
        self.ctx.tick(300)
        self.ctx.tick(420)
        self.assertEqual(self.eventos("liberacion-confirmada")[0]["oferta"], "cobertura-insuficiente")
        self.assertFalse(self.eventos("avance-independiente"))

    def test_hasito_recibo_adelantado(self):
        import fcntl
        self.preparar()
        tren = self.antes.trenes[0]
        hasito = self.ctx.hasito
        c = tren.fase.candidato
        carpeta = hasito.adelantos(tren.id) / clave(c.B, c.C)
        carpeta.mkdir(parents=True)
        registro = hasito.estado / clave("suite", tren.id) / "intento-0"
        ruta = registro / "recibo.json"
        recibo = json.loads(ruta.read_text())
        recibo["argv"].append("--adelantar")
        (carpeta / "solicitud.json").write_text(json.dumps(
            dict(tren=tren.id, B=c.B, C=c.C, argv=recibo["argv"])))
        self.assertFalse(hasito.sin_adelantos_pendientes(tren))
        (registro / "solicitud.json").write_text(json.dumps(recibo["argv"]))
        ruta.write_text(json.dumps(recibo))
        self.assertTrue(hasito.sin_adelantos_pendientes(tren))
        with (carpeta / "prelanzando").open("a") as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            self.assertFalse(hasito.sin_adelantos_pendientes(tren))
        ruta.write_text(json.dumps(dict(recibo, codigo=75)))
        self.assertFalse(hasito.sin_adelantos_pendientes(tren))
        otro = registro.with_name("intento-1")
        otro.mkdir()
        orden = recibo["argv"] + ["--reanudar"]
        (otro / "solicitud.json").write_text(json.dumps(orden))
        (otro / "recibo.json").write_text(json.dumps(dict(recibo, argv=orden)))
        self.assertTrue(hasito.sin_adelantos_pendientes(tren, {"suite": (1, 0)}))
        (otro / "recibo.json").write_text(json.dumps(dict(recibo, argv=orden, ruta="otra")))
        self.assertFalse(hasito.sin_adelantos_pendientes(tren, {"suite": (1, 0)}))

    def test_arbol_distinto(self):
        self.preparar()
        tren = self.antes.trenes[0]
        alterado = replace(tren.fase.candidato, arbol="a"*40)
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(self.antes, trenes=(replace(
                tren, fase=replace(tren.fase, candidato=alterado)),)), (), 160)
            ledger.db.execute("UPDATE effect_results SET payload=json_set(payload,"
                              "'$.observacion.candidato.arbol',?) "
                              "WHERE json_extract(payload,'$.observacion.candidato') IS NOT NULL",
                              (alterado.arbol,))
        self.comprobar_pausa()

    def test_falta_repeticion(self):
        self.preparar()
        with self.ledger() as ledger:
            ledger.db.execute("DELETE FROM effect_results WHERE clave IN "
                              "(SELECT clave FROM outbox WHERE estado='completo') "
                              "AND json_extract(payload,'$.observacion.repeticion') IS NOT NULL")
        self.comprobar_pausa()

    def test_repeticion_intercambiada(self):
        self.preparar()
        with self.ledger() as ledger:
            ledger.db.execute("UPDATE effect_results SET payload=json_set(payload,"
                              "'$.observacion.reproduccion_id','otra') WHERE clave IN "
                              "(SELECT clave FROM outbox WHERE estado='completo') "
                              "AND json_extract(payload,'$.observacion.repeticion') IS NOT NULL")
        self.comprobar_pausa()

    def test_compactacion_y_archivo_efectivos(self):
        from archivables import pasada
        from dominio import Tren
        self.preparar()
        self.ctx.tick(300)
        estado = self.estado()
        apartado, = estado.trenes
        viejo = Tren("antiguo", (), Terminal("ABORTADO"))
        con_historia = replace(estado, trenes=(apartado, viejo))
        with self.ledger() as ledger:
            raiz = ledger.directorio
            ledger.guardar_paso(con_historia, (), 350)
            ledger.guardar_paso(con_historia, (), 90000)
            self.assertEqual(ledger.estado(REPO), estado)
            self.assertEqual(ledger.estado(REPO, historia=True), con_historia)
        retirada = raiz / "hasito" / clave("suite", viejo.id)
        retirada.mkdir()
        (retirada / "archivo").touch()
        evidencia = Path(apartado.fase.expediente.tren.fase.suite)
        adelanto = raiz / "hasito/adelantos" / clave("repo", REPO) / clave("suite", apartado.id) / "r"
        adelanto.mkdir(parents=True)
        (adelanto / "solicitud.json").write_text(json.dumps(
            {"argv": ["--worktree", str(self.fuente), "--evidencia", str(evidencia)]}))
        destino = raiz / "jale" / ("a"*64) / "1/0"
        destino.mkdir(parents=True)
        (destino / "codigo.json").write_text("0")
        puntero = raiz / "jale" / ("b"*64) / "1/registro.json"
        puntero.parent.mkdir(parents=True)
        puntero.write_text(json.dumps(str(destino.relative_to(raiz / "jale"))))
        pasada(ahora=180000, inspeccionar=lambda ruta: False)
        import panel
        from test_panel import contrato
        doc = panel.publicar(REPO, 180000)
        contrato.valid_tren(doc, (REPO,), 180000)
        self.assertEqual([(e["pr"], e["motivo"]) for e in doc["repos"][0]["espera"]],
                         [(pr, "custodia") for pr, _ in self.miembros])
        self.assertFalse(retirada.exists())
        self.assertTrue((adelanto / "solicitud.json").exists())
        self.assertTrue(evidencia.exists())
        self.assertTrue((raiz / "jale" / json.loads(puntero.read_text()) / "codigo.json").exists())

    def barrera_preparada(self, mutacion):
        cert = self.certificar()
        self.ctx.config["pre_aterrizaje"] = {"comando": [sys.executable], "plazo_s": 10}
        acciones = []
        observador = self.ctx.observador
        original = observador.refrescar

        def invocar(config, solicitud, accion):
            acciones.append(accion)
            return "cancelado" if accion == "cancelar" else "seguir"

        def refrescar(estado, ahora):
            if mutacion == "admision":
                (self.raiz / "apto-9.json").rename(self.raiz / "retirado")
            fresca = original(estado, ahora)
            self.assertEqual(fresca.ci_candidato, "verde")
            return replace(fresca, ci_candidato="pendiente") if mutacion == "ci" else fresca

        with patch("preaterrizaje.invocar", side_effect=invocar), patch.object(
                observador, "refrescar", side_effect=refrescar):
            self.ctx.tick(400)
        self.assertEqual(acciones, ["verificar", "cancelar"])
        self.assertEqual(self.remoto(), cert.B)
        with self.ledger() as ledger:
            self.assertFalse(ledger.db.execute("SELECT 1 FROM pre_aterrizajes WHERE pendiente").fetchone())

    def test_ci_final_con_preparacion(self):
        self.barrera_preparada("ci")

    def test_admision_final_con_preparacion(self):
        self.barrera_preparada("admision")

    def test_coste_git_y_primer_avance_con_historia_creciente(self):
        from apartados import acreditar
        self.preparar()
        head = self.agregar(4)
        self.ctx.tick(300)
        estado = self.estado()
        vista, = self.ctx.observador.observar(estado, 420).prs
        git = self.ctx.git
        obs = self.ctx.observador.observar(estado, 420)
        for cantidad in (1, 64, 256, 257):
            vistas = tuple(replace(vista, pr=n, recibo=clave("entrega", REPO, n, head))
                           for n in range(4, 4 + cantidad))
            with patch.object(git, "git", wraps=git.git) as comandos:
                evaluada = acreditar(estado, replace(obs, prs=vistas), git)
            print("vistas y comandos Git", cantidad, comandos.call_count)
            if cantidad == 1:
                referencia = comandos.call_count
                self.assertGreater(referencia, 0)
            if cantidad <= 256:
                self.assertEqual(comandos.call_count, referencia)
                self.assertTrue(all(evaluada.independiente(v.recibo) for v in vistas))
            else:
                self.assertEqual(comandos.call_count, 0)
                self.assertFalse(evaluada.independiente(vista.recibo))

        self.ctx.tick(420)
        self.ctx.tick(540)
        armado = self.estado()
        with self.ledger() as ledger, ledger.transaccion():
            for adicionales in (0, 1000):
                for n in range(adicionales):
                    ledger.evento(REPO, "historia", 550, {"n": n})
                pasos = []
                ledger.db.set_progress_handler(lambda: pasos.append(1), 1)
                try:
                    ledger.primer_avance(armado, 600)
                finally:
                    ledger.db.set_progress_handler(None, 0)
                print("eventos adicionales e instrucciones SQLite", adicionales, len(pasos))
                if not adicionales:
                    inicial = len(pasos)
                    self.assertGreater(inicial, 0)
                else:
                    self.assertEqual(len(pasos), inicial)
        self.assertEqual(len(self.eventos("avance-independiente")), 1)

    def test_sello_por_base_recibo_y_conjunto(self):
        from dominio import exigir_custodia
        self.preparar()
        self.agregar(4)
        self.ctx.tick(300)
        estado = self.estado()
        obs = self.ctx.observador.observar(estado, 420)
        recibo = estado.entradas[-1].entrega.recibo
        self.assertTrue(obs.independiente(recibo))
        self.assertFalse(replace(obs, base="a"*40).independiente(recibo))
        self.assertFalse(obs.independiente(clave("entrega", REPO, 4, "b"*40)))
        otro = replace(estado.trenes[0], id="otro")
        ampliado = replace(estado, trenes=estado.trenes + (otro,))
        self.assertFalse(exigir_custodia(ampliado, obs).independiente(recibo))

    def test_origen_perdido_con_suite_verde_pendiente(self):
        self.preparar()
        self.agregar(4)
        for n in range(5):
            self.ctx.tick(300 + n*120)
        exp = self.estado().trenes[0].fase.expediente
        Path(exp.tren.fase.suite).rename(self.raiz / "perdida")
        self.ctx.tick(900)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        self.assertEqual(self.remoto(), self.B)

    def test_repeticion_pendiente_sin_cobertura(self):
        self.preparar()
        head = self.agregar(4)
        self.ctx.config["miembros"].append(["2", head])
        for n in range(6):
            self.ctx.tick(300 + n*120)
        tren = self.estado().trenes[-1]
        self.assertIsInstance(tren.fase, Diagnosticando)
        (self.raiz / "apto-4.json").rename(self.raiz / "retirado")
        self.agregar(5)
        self.ctx.tick(90000)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        self.ctx.tick(90120)
        self.assertEqual(self.estado().entradas[-1].tren, self.estado().trenes[-1].id)
        self.assertEqual(len(self.eventos("diagnostico-apartado")), 1)
        self.assertFalse(self.eventos("intermitente-absuelto"))

    def test_recupera_push_sin_declaracion(self):
        cert = self.certificar()

        class Muerte(Exception):
            pass

        def cortar(nombre, efecto):
            if nombre == "efecto-ejecutado" and efecto.tipo == "promover":
                raise Muerte()

        with self.assertRaises(Muerte):
            self.ctx.tick(350, frontera=cortar)
        self.assertEqual(self.remoto(), cert.C)
        (self.raiz / "apto-9.json").rename(self.raiz / "retirado")
        with patch.object(self.ctx.git, "promover", side_effect=AssertionError):
            self.ctx.tick(470)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("ATERRIZADO"))

    def test_ack_ausente_o_alterado_revierte_el_cierre(self):
        from ledger import Ledger
        self.preparar()
        guardar = Ledger.guardar_paso

        def interceptar(ledger, estado, efectos, ahora, consumido, **kwargs):
            if kwargs.get("expediente"):
                for falso in (None, "otra"):
                    with self.assertRaisesRegex(ValueError, "sin diario definitivo"):
                        guardar(ledger, estado, efectos, ahora, falso, **kwargs)
                self.assertEqual(ledger.estado(REPO), self.antes)
            return guardar(ledger, estado, efectos, ahora, consumido, **kwargs)

        with patch.object(Ledger, "guardar_paso", interceptar):
            self.ctx.tick(180)
        self.assertEqual(len(self.eventos("diagnostico-apartado")), 1)

    def test_ci_publicada_sin_ack_reconcilia_antes_de_rearmar(self):
        from git_ops import FalloGit
        self.preparar()
        self.agregar(4)
        for instante in (300, 420, 540):
            self.ctx.tick(instante)

        class Muerte(Exception):
            pass

        def cortar(nombre, efecto):
            if nombre == "efecto-ejecutado" and efecto.tipo == "solicitar-ci":
                raise Muerte()

        with self.assertRaises(Muerte):
            self.ctx.tick(660, frontera=cortar)
        (self.raiz / "apto-4.json").rename(self.raiz / "retirado")
        tren = self.estado().trenes[-1]
        with patch.object(self.ctx.git, "publicar", side_effect=AssertionError):
            with patch.object(self.ctx.git, "leer_ref", side_effect=FalloGit("incierto")):
                self.ctx.tick(780)
            self.assertEqual(self.estado().trenes[-1].fase, tren.fase)
            self.ctx.tick(900)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))

    def juicio_r1(self, decision, ahora):
        from test_juicio import JuicioTests
        codigo, salida = JuicioTests.cli(self, "juicio", "--decision", decision,
                                         "--motivo", "prueba", "--tren",
                                         self.estado().trenes[-1].id, ahora=ahora)
        self.assertEqual(codigo, 0, salida)

    def test_r1_ref_propia(self):
        from test_u16_r1 import ContextoR1, check
        from dominio import rama_ci, recibo_ci
        self.preparar()
        self.agregar(4)
        for t in (300, 420, 540, 660):
            self.ctx.tick(t)
        viejo = self.estado().trenes[-1]
        c = viejo.fase.candidato.C
        apto = self.raiz / "apto-4.json"
        copia = apto.rename(self.raiz / "retirado")
        self.ctx.tick(780)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        entrada = self.estado().entradas[-1]
        self.assertIsNone(entrada.rearme_ci)
        copia.rename(apto)
        for t in (900, 1020, 1140):
            self.ctx.tick(t)
        nuevo = self.estado().trenes[-1]
        self.assertNotEqual(nuevo.id, viejo.id)
        self.assertEqual(nuevo.fase.candidato.C, c)
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        ctx = ContextoR1(self.ruta_contexto)

        def observar(tren, resultado):
            ref = "tren/" + rama_ci(tren)
            self.assertEqual(ctx.git.leer_ref("refs/heads/" + ref), c)
            propia = dict(check(resultado, 2, 2), head_sha=c)
            if not resultado:
                propia["status"] = "in_progress"
            doc = dict(head=c, checks=[dict(check("success", 1, 90), head_sha=c), propia],
                       suites=[dict(id=1, head_sha=c, head_branch="tren/" + viejo.id),
                               dict(id=2, head_sha=c, head_branch=ref)])
            (self.raiz / "ci-r1.json").write_text(json.dumps(doc))
            esperado = ctx.observador.ci(REPO, c, ref)
            self.assertEqual(ctx.observador.ci_candidato(self.estado())[1], esperado)
            self.assertTrue(entrada.ci_ref_nueva)
            self.assertEqual(tren.fase.solicitud, 1)
            self.assertEqual(recibo_ci(tren), "github:" + c + ":" + ref)
            return esperado.estado

        trabajos = self.raiz / "trabajos.log"
        antes = trabajos.read_bytes()
        with self.subTest(estado="rojo"):
            self.assertEqual(observar(nuevo, "failure"), "rojo")
        self.assertEqual(observar(nuevo, None), "pendiente")
        ctx.tick(1260)
        self.assertEqual(self.remoto(), self.B)
        self.assertEqual(observar(nuevo, "failure"), "rojo")
        ctx.tick(1380)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        self.assertEqual(self.estado().entradas[-1].rearme_ci, nuevo.id)
        self.assertEqual(trabajos.read_bytes(), antes)
        self.assertEqual(self.remoto(), self.B)
        for t in (1500, 1620, 1740):
            ctx.tick(t)
        ultimo = self.estado().trenes[-1]
        self.assertEqual(observar(ultimo, "success"), "verde")
        for t in (1860, 1980, 2100, 2220):
            ctx.tick(t)
        self.assertEqual(self.remoto(), c)
        self.assertEqual(sum(t.fase == Terminal("ATERRIZADO") for t in self.estado().trenes), 1)
        self.assertEqual(len(trabajos.read_bytes().splitlines()), len(antes.splitlines()) + 1)

    def renovar_base(self, caso):
        self.preparar()
        head = self.agregar(4)
        if caso in ("rojo", "diagnostico"):
            self.ctx.config["miembros"].append(["2", head])
        for t in (300, 420, 540, 660):
            self.ctx.tick(t)

        def cortar(nombre, efecto):
            if nombre == "efecto-ejecutado" and efecto.tipo == "iniciar-suite":
                raise RuntimeError("corte")

        if caso in ("sin-ack", "coordinador"):
            with self.assertRaisesRegex(RuntimeError, "corte"):
                self.ctx.tick(780, frontera=cortar)
        else:
            self.ctx.tick(780)
        if caso == "diagnostico":
            self.ctx.tick(900)
            self.ctx.tick(1020)
            fase = self.estado().trenes[-1].fase
            self.assertEqual((len(fase.fallos), len(fase.evidencias)), (10, 1))
        viejo = self.estado().trenes[-1]
        base = self.commit({"comun": "base\n", "main": "nuevo\n"}, padres=(self.B,))
        self.push(base, "refs/heads/main")
        self.agregar(5)
        for pr in (4, 5):
            ruta = self.raiz / f"apto-{pr}.json"
            doc = json.loads(ruta.read_text())
            doc["dependencias"]["base"] = base
            ruta.write_text(json.dumps(doc))
        if caso == "coordinador":
            self.coordinador_obsoleto(viejo)
        else:
            self.ctx.tick(1140)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        self.assertEqual(self.remoto(), base)
        (self.raiz / "producto-rojo").rename(self.raiz / "verde")
        self.ctx.config["base"] = base
        for t in range(1260, 2460, 120):
            self.ctx.tick(t)
            tren = self.estado().trenes[-1]
            if isinstance(tren.fase, Certificado):
                self.assertEqual(tren.fase.B, base)
                self.assertNotEqual(tren.fase.C, viejo.fase.candidato.C)
                certificado = tren.fase
            if tren.fase == Terminal("ATERRIZADO"):
                break
        self.assertEqual(tren.fase, Terminal("ATERRIZADO"))
        self.assertIn(self.estado().entradas[-1].entrega.recibo, tren.recibos)
        self.assertEqual(self.remoto(), certificado.C)

    def test_r1_base_verde(self):
        self.renovar_base("verde")

    def test_r1_base_rojo(self):
        self.renovar_base("rojo")

    def test_r1_base_diagnostico(self):
        self.renovar_base("diagnostico")

    def test_r1_base_sin_ack(self):
        self.renovar_base("sin-ack")

    def pendiente_final(self, persistente):
        from dominio import ResultadoCI
        cert = self.certificar()
        original = self.ctx.observador.ci
        lecturas = []

        def consultar(repo, head, ref=None):
            if head != cert.C:
                return original(repo, head, ref)
            lecturas.append("verde" if len(lecturas) < 2 else "pendiente")
            return ResultadoCI(lecturas[-1])

        with patch.object(self.ctx.observador, "ci", side_effect=consultar):
            for t in (2000, 2120, 5599, 5600):
                if not persistente:
                    lecturas.clear()
                self.ctx.tick(t)
                estado = self.estado()
                self.assertEqual(self.remoto(), cert.B)
                self.assertEqual(estado.trenes[-1].fase.certificado.ci_pendiente_desde, 2000)
                if t < 5600:
                    self.assertIsNone(estado.pausa)
            self.assertEqual(estado.pausa.detalle, "pre-aterrizaje:ci-sin-resultado")
        self.juicio_r1("reanudar", 5610)
        for t in (5620, 5740, 5860):
            self.ctx.tick(t)
        self.assertEqual(self.remoto(), cert.C)

    def test_r1_pendiente_final(self):
        self.pendiente_final(False)

    def test_r1_pendiente_persistente(self):
        self.pendiente_final(True)

    def ocupacion(self, corte):
        self.preparar()
        self.agregar(4)
        for t in (300, 420, 540):
            self.ctx.tick(t)
        ref = "refs/heads/tren/" + self.estado().trenes[-1].id
        self.push(self.B, ref)

        def cortar(nombre, efecto):
            if nombre == "efecto-ejecutado" and efecto.tipo == "solicitar-ci":
                raise RuntimeError("corte")

        if corte:
            with self.assertRaisesRegex(RuntimeError, "corte"):
                self.ctx.tick(660, frontera=cortar)
        else:
            self.ctx.tick(660)
        (self.raiz / "apto-4.json").rename(self.raiz / "retirado")
        self.agregar(5)
        with patch.object(self.ctx.git, "publicar", side_effect=AssertionError):
            self.ctx.tick(780)
            self.assertEqual(getattr(self.estado().pausa, "motivo", None), "rama-tren-ocupada")
            self.juicio_r1("abortar", 790)
            self.ctx.tick(800)
        for t in range(900, 2100, 120):
            self.ctx.tick(t)
            if self.estado().trenes[-1].fase == Terminal("ATERRIZADO"):
                break
        self.assertEqual(self.ctx.git.leer_ref(ref), self.B)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("ATERRIZADO"))
        self.assertEqual(self.estado().entradas[-1].tren, self.estado().trenes[-1].id)

    def test_r1_ocupada_sin_ack(self):
        self.ocupacion(True)

    def test_r1_ocupada_durable(self):
        self.ocupacion(False)

    def costo_intermedio(self, costo):
        for t in (100, 110, 120, 130):
            self.ctx.tick(t)
        self.ctx.config["costo_suite_sana_s"] = costo
        self.ctx.tick(140)
        self.ctx.config["costo_suite_sana_s"] = 1200
        for t in (150, 160):
            self.ctx.tick(t)
        exp = self.estado().trenes[0].fase.expediente
        self.assertEqual(exp.tren.fase.presupuesto_s, 600)

    def test_r1_costo_50(self):
        self.costo_intermedio(50)

    def test_r1_costo_600(self):
        self.costo_intermedio(600)

    def test_r1_inconclusion_recuperada(self):
        import operativo
        self.ctx.config["costo_suite_sana_s"] = 2

        def cortar(nombre, efecto):
            if nombre == "efecto-ejecutado" and efecto.tipo == "iniciar-suite":
                raise RuntimeError("corte")

        for t in (100, 110, 120):
            self.ctx.tick(t)
        with self.assertRaisesRegex(RuntimeError, "corte"):
            self.ctx.tick(130, frontera=cortar)
        tick = operativo.tick
        reloj = iter(range(153, 200)).__next__
        with patch.object(operativo, "tick", lambda *a, **kw: tick(*a, **dict(kw, reloj=reloj))):
            self.ctx.tick(140)
        cierre, = self.eventos("diagnostico-apartado")
        confirmacion, = self.eventos("liberacion-confirmada")
        self.assertLessEqual(cierre["detectado"], cierre["inconcluso"])
        self.assertLessEqual(cierre["inconcluso"], cierre["detectado"] + confirmacion["segundos"])

    def test_r1_armado_recuperado(self):
        import operativo
        self.preparar()
        self.agregar(4)
        self.ctx.tick(300)

        def cortar(nombre, efecto):
            if nombre == "antes-ejecutar" and efecto.tipo == "armar-candidato":
                raise RuntimeError("corte")

        with self.assertRaisesRegex(RuntimeError, "corte"):
            self.ctx.tick(420, frontera=cortar)
        tick = operativo.tick
        hora = [540]

        def registrar(nombre, efecto):
            if nombre == "efecto-ejecutado" and efecto.tipo == "armar-candidato":
                hora[0] = 553

        with patch.object(operativo, "tick", lambda *a, **kw: tick(*a, **dict(kw, reloj=lambda: hora[0]))):
            self.ctx.tick(540, frontera=registrar)
        evento, = self.eventos("avance-independiente")
        self.assertEqual(evento["segundos"], 553 - self.deteccion)

    def test_r1_armado_juicio(self):
        from dominio import Armado, Congelado
        self.preparar()
        self.agregar(9)
        self.ctx.tick(430)
        original = self.ctx.git.armar
        with patch.object(self.ctx.git, "armar", lambda b, m: replace(original(b, m), B="a"*40)):
            self.ctx.tick(490)
        self.ctx.tick(550)
        tren = self.estado().trenes[-1]
        self.assertIsInstance(tren.fase, Congelado)
        self.assertEqual(self.estado().pausa.motivo, "candidato-no-corresponde")
        self.assertFalse(self.eventos("avance-independiente"))
        self.juicio_r1("reanudar", 560)
        self.ctx.tick(610)
        self.ctx.tick(670)
        self.assertIsInstance(self.estado().trenes[-1].fase, Armado)
        consumido = self.eventos("operativo")[-1]["consumido"]
        with self.ledger() as ledger:
            fila = ledger.db.execute("SELECT payload FROM effects WHERE clave=?", (consumido,)).fetchone()
        efecto = desde_datos(json.loads(fila[0]))
        self.assertEqual((efecto.tipo, efecto.datos), ("armar-candidato", (tren.id,)))
        self.assertNotEqual(consumido, clave("armar", tren.id))
        self.assertEqual([(e["tren"], e["segundos"]) for e in self.eventos("avance-independiente")],
                         [(tren.id, 540)])

    def test_r1_panel(self):
        import panel
        from test_panel import contrato
        self.preparar()
        self.agregar(4, (self.miembros[0],))
        self.agregar(5)
        for t in (300, 420):
            self.ctx.tick(t)
            doc = panel.publicar(REPO, t)
            self.assertEqual(contrato.valid_tren(doc, (REPO,), t), doc)
            filas = {e["pr"]: (e["etapa"], e["motivo"]) for e in doc["repos"][0]["espera"]}
            with self.subTest(dependiente=t):
                self.assertEqual(filas[4], ("retenido", "observacion-incompleta"))
            for pr, _ in self.miembros:
                self.assertEqual(filas.get(pr), ("retenido", "custodia"))
            self.assertIsInstance(self.estado().entradas[3].admision, Retenido)
            if t == 300:
                self.assertEqual(filas[5], ("admitido", None))
            self.assertNotIn("expediente", json.dumps(doc))

    def cadencia(self, cadena, elegible):
        numero = 0

        def siguiente():
            nonlocal numero
            if numero == 4 and elegible:
                self.agregar(4)
            numero += 1
            return self.ctx.tick(100 + 120 * ciclo)

        for ciclo in range(10):
            list(activo.cli.encadenar(siguiente, lambda: activo.cli.huella(REPO), lambda: cadena))
            if self.eventos("avance-independiente"):
                break
        cierre, = self.eventos("liberacion-confirmada")
        avances = [e["segundos"] for e in self.eventos("avance-independiente")]
        print("cadencia 120", cadena, elegible, cierre, avances)
        self.assertEqual(cierre["oferta"], "elegible" if elegible else "sin-elegibles")
        self.assertEqual(cierre["segundos"], 0 if cadena else 360)
        self.assertEqual(avances, [120 if cadena else 600] if elegible else [])

    def test_cadencia_cadena(self):
        self.cadencia(True, True)

    def test_cadencia_cadena_sin_oferta(self):
        self.cadencia(True, False)

    def test_cadencia_simple(self):
        self.cadencia(False, True)

    def test_cadencia_simple_sin_oferta(self):
        self.cadencia(False, False)

    def test_oferta_posterior_a_la_observacion(self):
        self.preparar()
        observar = self.ctx.observador.observar

        def entregar(*a, **kw):
            obs = observar(*a, **kw)
            self.agregar(4)
            return obs

        with patch.object(self.ctx.observador, "observar", side_effect=entregar):
            self.ctx.tick(300)
        self.assertEqual(self.eventos("liberacion-confirmada")[0]["oferta"], "sin-elegibles")
        self.ctx.tick(420)
        self.assertEqual(self.estado().entradas[-1].tren, self.estado().trenes[-1].id)

    def test_costo_inferido_y_opcion_intermedia(self):
        self.ctx.config.pop("costo_suite_sana_s")
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(ledger.estado(REPO), costo_suite_sana_s=1200), (), 99)
        for t in (100, 110, 120, 130):
            self.ctx.tick(t)
        self.ctx.config.update(apartar_diagnosticos=False, costo_suite_sana_s=50)
        self.ctx.tick(140)
        self.ctx.config.pop("costo_suite_sana_s")
        self.ctx.config["apartar_diagnosticos"] = True
        for t in (150, 160):
            self.ctx.tick(t)
        exp = self.estado().trenes[0].fase.expediente
        self.assertEqual(exp.tren.fase.presupuesto_s, 600)

    def test_ci_final_ilegible_suspende(self):
        self.certificar()
        original = self.ctx.observador.refrescar

        def refrescar(estado, ahora):
            return replace(original(estado, ahora),
                           ci_candidato="ilegible" if ahora == 2100 else "pendiente")

        with patch.object(self.ctx.observador, "refrescar", side_effect=refrescar):
            for t in (2000, 2100, 5800, 9299):
                self.ctx.tick(t)
                self.assertIsNone(self.estado().pausa)
            self.ctx.tick(9300)
        self.assertEqual(self.estado().pausa.detalle, "pre-aterrizaje:ci-sin-resultado")
        self.assertEqual(self.remoto(), self.B)

    def test_ci_final_rojo(self):
        self.certificar()
        original = self.ctx.observador.refrescar

        def refrescar(*a, **kw):
            return replace(original(*a, **kw), ci_candidato="rojo", ci_rojos=("gate",))

        with patch.object(self.ctx.observador, "refrescar", side_effect=refrescar):
            self.ctx.tick(400)
        self.assertEqual(self.remoto(), self.B)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))

    def test_cuota_final_cancela(self):
        from observador import LimiteGitHub
        cert = self.certificar()
        self.ctx.config["pre_aterrizaje"] = {"comando": [sys.executable], "plazo_s": 10}
        with patch("preaterrizaje.invocar", side_effect=["seguir", "cancelado"]) as gancho, patch.object(
                self.ctx.observador, "refrescar", side_effect=LimiteGitHub("core", 7200)):
            with self.assertRaises(LimiteGitHub):
                self.ctx.tick(400)
        self.assertEqual([c.args[-1] for c in gancho.call_args_list], ["verificar", "cancelar"])
        self.assertEqual(self.remoto(), cert.B)
        with self.ledger() as ledger:
            self.assertFalse(ledger.db.execute("SELECT 1 FROM pre_aterrizajes WHERE pendiente").fetchone())

    def test_panel_limite(self):
        import panel
        from test_panel import contrato
        self.preparar()
        self.ctx.tick(300)
        doc = panel.publicar(REPO, 300)
        miembros = list(datos(self.estado().entradas))
        libres = [dict(miembros[0], tren=None, entrega=dict(miembros[0]["entrega"], pr=n))
                  for n in range(1, 60)]
        filas = panel.espera(libres + miembros, 300, {self.estado().trenes[0].id})
        self.assertEqual(len(filas), 50)
        self.assertEqual([f["pr"] for f in filas[:3]], [pr for pr, _ in self.miembros])
        doc["repos"][0]["espera"] = filas
        contrato.valid_tren(doc, (REPO,), 300)

    def coordinador_obsoleto(self, tren):
        import fcntl
        from adaptadores.jale import Jale, CANCELAR
        from coordinadores import coordinadores_pendientes
        adaptador = Jale(self.raiz / "local", git=self.ctx.git, host="desktop")
        registro = adaptador.estado / clave("suite", tren.id) / "contract/0"
        registro.mkdir(parents=True)
        with patch.object(self.ctx, "hasito", adaptador), (registro / "candado").open("w") as archivo:
            fcntl.flock(archivo, fcntl.LOCK_EX)
            with patch.object(adaptador, "corridas_sin_leer", side_effect=OSError("incierto")):
                with self.assertRaises(OSError):
                    self.ctx.tick(1130)
            self.assertEqual(self.estado().trenes[-1], tren)
            with coordinadores_pendientes(), patch("adaptadores.jale.PLAZO_CANCELACION_S", 0):
                self.ctx.tick(1140)
            self.assertTrue((registro / CANCELAR).exists())
            pendientes = adaptador.estado / (clave("cancelaciones", REPO) + ".json")
            self.assertIn(str(registro.relative_to(adaptador.estado)), json.loads(pendientes.read_text()))
            aviso, = self.eventos("suite-sin-leer")
            self.assertTrue(aviso["cancelacion_pedida"])
            self.assertFalse(aviso["cancelacion_confirmada"])

    def test_base_coordinador(self):
        self.renovar_base("coordinador")

    def publicacion_interrumpida(self, vencer):
        from git_ops import FalloGit
        self.preparar()
        self.agregar(4)
        for t in (300, 420, 540):
            self.ctx.tick(t)

        def cortar(nombre, efecto):
            if nombre == "antes-ejecutar" and efecto.tipo == "solicitar-ci":
                raise RuntimeError("corte")

        with self.assertRaisesRegex(RuntimeError, "corte"):
            self.ctx.tick(660, frontera=cortar)
        (self.raiz / "apto-4.json").rename(self.raiz / "retirado")
        with patch.object(self.ctx.git, "publicar", side_effect=AssertionError), patch.object(
                self.ctx.git, "leer_ref", side_effect=FalloGit("incierto")):
            self.ctx.tick(780)
            self.assertIsInstance(self.estado().trenes[-1].fase, activo.EsperandoCI)
            if vencer:
                self.ctx.tick(90000)
                self.assertEqual(self.estado().trenes[-1].fase, Terminal("RELEGADO"))
        if not vencer:
            tren = self.estado().trenes[-1]
            self.assertEqual(self.ctx.git.leer_ref("refs/heads/tren/" + tren.id), "")
            with patch.object(self.ctx.git, "publicar", side_effect=AssertionError):
                self.ctx.tick(900)
            self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        self.assertEqual(self.remoto(), self.B)

    def test_publicacion_incierta_vence(self):
        self.publicacion_interrumpida(True)

    def test_publicacion_ausente(self):
        self.publicacion_interrumpida(False)

    def test_historico_sin_presupuesto(self):
        self.preparar()
        with self.ledger() as ledger:
            llave = clave("suite", self.antes.trenes[0].id)
            ledger.db.execute("UPDATE effect_results SET payload=json_remove(payload, "
                              "'$.deteccion.presupuesto_s') WHERE clave=?", (llave,))
        self.comprobar_pausa()

    def test_paralelismo_intermedio(self):
        for t in (100, 110, 120, 130):
            self.ctx.tick(t)
        with patch.object(self.ctx.hasito, "repeticiones_paralelas", 2, create=True):
            self.ctx.tick(140)
        self.ctx.tick(150)
        self.comprobar_pausa()
