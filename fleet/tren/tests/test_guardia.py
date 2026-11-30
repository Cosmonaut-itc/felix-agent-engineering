"""Guardia del tren: ledger temporal, agente, juicio y aviso falsos; sin red ni launchd."""
from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_activo import REPO, cli
import guardia
from dominio import (Candidato, Corriendo, Decision, Entrada, Entrega, Estado, Motivo, Pausa,
                     Retenido, Tren)
from ledger import Ledger

T0 = 1_800_000_000.0
MIN = 60
CANDIDATO = Candidato("a" * 40, (), "b" * 40, "c" * 40)
UNIDAD = "apps/api/src/routes/x.contract.test.ts"
CONFIRMACION = Pausa("necesita-juicio", detalle="confirmacion-candidato:" + UNIDAD)
MODELO = "claude-sonnet-5-5"


def entrega(pr=5, head="d" * 40):
    return Entrega(REPO, pr, head, "apto", "dirigida")


class GuardiaBase(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name)
        entorno = patch.dict(os.environ, HOME=str(self.raiz), XDG_STATE_HOME=str(self.raiz / "state"),
                             XDG_CONFIG_HOME=str(self.raiz / "config"))
        entorno.start()
        self.addCleanup(entorno.stop)
        self.directorio = cli.directorio_estado()
        self.directorio.mkdir(parents=True)
        self.inscritos = self.raiz / "config/pao-tren/inscritos"
        self.inscritos.parent.mkdir(parents=True)
        self.inscritos.write_text(REPO + " activo\n")
        self.configurar()
        self.avisos, self.juicios, self.lanzamientos = [], [], []
        self.respuesta = None
        self.mientras = None
        self.aviso_falla = False

    def configurar(self, **ajustes):
        config = {"git": str(self.raiz), "sensibles": {"ci": ["a"], "gobierno": ["b"], "lockfiles": ["c"]}}
        if ajustes:
            config["guardia"] = ajustes
        (self.directorio / "config.json").write_text(json.dumps({"repos": {REPO: config}}))

    def sembrar(self, instante, pausa, *, con_tren=True, entradas=(), relegaciones=(), recibos=()):
        tren = Tren("lote-1", tuple(recibos), Corriendo(CANDIDATO, ""))
        estado = Estado(REPO, entradas=tuple(entradas), trenes=(tren,) if con_tren else (),
                        pausa=pausa, relegaciones_sin_atribucion=tuple(relegaciones))
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(estado, (), instante)

    def pausar(self, minutos, pausa=CONFIRMACION, **opciones):
        """Pausa nacida en T0 con ticks hasta un minuto antes de `minutos`."""
        self.sembrar(T0, pausa, **opciones)
        self.sembrar(T0 + (minutos - 1) * MIN, pausa, **opciones)
        return T0 + minutos * MIN

    def notificar(self, mensaje):
        if self.aviso_falla:
            raise OSError("sin notificaciones")
        self.avisos.append(mensaje)

    def lanzar(self, argv, plazo, cwd):
        self.lanzamientos.append((argv, plazo, cwd))
        if self.mientras:
            self.mientras()
        return self.respuesta() if callable(self.respuesta) else self.respuesta

    def juicio(self, argv):
        self.juicios.append(argv)
        return 0, {"estado": "pendiente"}

    def pasar(self, ahora, **opciones):
        return guardia.pasada(ahora=ahora, notificar=self.notificar, lanzar=self.lanzar,
                              juicio=self.juicio, **opciones)

    def casos(self, reporte):
        return [caso for repo in reporte["guardia"] for caso in repo.get("casos", [])]

    def eventos(self):
        with closing(sqlite3.connect(str(self.directorio / "ledger.sqlite3"))) as db:
            return [(tipo, json.loads(payload)) for tipo, payload in db.execute(
                "SELECT tipo, payload FROM events WHERE tipo LIKE 'guardia-%' ORDER BY seq")]

    def estado_guardia(self):
        return json.loads((self.directorio / "guardia" / (REPO.replace("/", "__") + ".json")).read_text())

    @staticmethod
    def propuesta(decision="absolver", pr=None, motivo="2/2 en C y 2/2 en B", tren="lote-1", repo=REPO):
        comando = ["pao-tren", "juicio", "--repo", repo, "--tren", tren, "--decision", decision]
        if pr is not None:
            comando += ["--pr", str(pr)]
        comando += ["--motivo", motivo]
        return (0, json.dumps({"type": "result", "is_error": False, "result":
                               "Revisé el expediente.\n" + json.dumps(
                                   {"accion": "juicio", "motivo": motivo, "comando": comando})}))

    @staticmethod
    def escalada(motivo="no hay evidencia"):
        return 0, json.dumps({"accion": "escalar", "motivo": motivo})


class CuandoActuaTests(GuardiaBase):
    def test_pausa_con_regla_automatica_no_despierta_al_agente(self):
        regla = Pausa("infraestructura", detalle="salida-sin-recibo")
        self.respuesta = self.propuesta()
        self.assertEqual([c["accion"] for c in self.casos(self.pasar(self.pausar(25, regla)))], ["esperar"])
        self.assertEqual(self.casos(self.pasar(self.pausar(65, regla)))[0]["accion"], "avisar")
        self.assertEqual((self.lanzamientos, self.juicios), ([], []))
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("La regla automática no resolvió la pausa", self.avisos[0])
        self.pasar(T0 + 70 * MIN)
        self.assertEqual(len(self.avisos), 1)

    def test_pausa_sin_regla_de_diez_minutos_no_actua(self):
        self.respuesta = self.propuesta()
        reporte = self.pasar(self.pausar(10))
        self.assertEqual([c["accion"] for c in self.casos(reporte)], ["esperar"])
        self.assertEqual((self.lanzamientos, self.juicios, self.avisos), ([], [], []))
        # La pasada deja su candado y su estado, pero ni expediente ni registro de acciones.
        self.assertFalse((self.directorio / "guardia" / "expedientes").exists())
        self.assertEqual(list((self.directorio / "guardia").glob("*.jsonl")), [])

    def test_pausa_manual_y_etapa_1_son_de_felix_y_no_cuentan(self):
        for pausa in (Pausa("manual", hasta=T0 + 5 * 3600), Pausa("etapa-1")):
            self.respuesta = self.propuesta()
            self.assertEqual(self.casos(self.pasar(self.pausar(90, pausa))), [])
        self.assertEqual((self.lanzamientos, self.juicios, self.avisos), ([], [], []))

    def test_veinticinco_minutos_lanza_una_vez_y_ejecuta_el_juicio_propuesto(self):
        self.respuesta = self.propuesta(motivo="pasa 2/2 en C y 2/2 en B")
        ahora = self.pausar(25)
        reporte = self.pasar(ahora)
        caso, = self.casos(reporte)
        self.assertEqual((caso["accion"], caso["resultado"], caso["minutos"]), ("lanzar", "juicio-ejecutado", 25))
        self.assertEqual(self.juicios, [[
            "juicio", "--repo", REPO, "--tren", "lote-1", "--decision", "absolver", "--motivo",
            f"Guardia ({MODELO}, necesita-juicio:confirmacion-candidato:{UNIDAD}, 25 min): "
            "pasa 2/2 en C y 2/2 en B"]])
        self.assertEqual(self.avisos, [])
        argv, plazo, _ = self.lanzamientos[0]
        self.assertEqual((argv[0], plazo), ("claude", 900))
        archivo, = (self.directorio / "guardia" / "expedientes").glob("*.json")
        self.assertIn(str(archivo), argv[2])
        expediente = json.loads(archivo.read_text())
        self.assertEqual(expediente["permitidas"], ["absolver", "expulsar"])
        self.assertEqual(expediente["tren"], "lote-1")
        self.assertEqual([tipo for tipo, _ in self.eventos()], ["guardia-actuo"])
        self.assertEqual(self.eventos()[0][1]["resultado"], "juicio-ejecutado")

    def test_segunda_pasada_sobre_el_mismo_episodio_no_hace_nada(self):
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        self.sembrar(T0 + 26 * MIN, CONFIRMACION)
        self.assertEqual([c["accion"] for c in self.casos(self.pasar(T0 + 27 * MIN))], ["atendido"])
        self.assertEqual((len(self.lanzamientos), len(self.juicios), self.avisos), (1, 1, []))

    def test_otra_pausa_es_otro_episodio(self):
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        otra = Pausa("necesita-juicio", detalle="confirmacion-candidato:" + UNIDAD + "-2")
        self.sembrar(T0 + 30 * MIN, None)
        self.sembrar(T0 + 31 * MIN, otra)
        self.sembrar(T0 + 55 * MIN, otra)
        self.pasar(T0 + 56 * MIN)
        self.assertEqual(len(self.lanzamientos), 2)

    def test_repo_en_sombra_o_sin_inscripcion_se_ignora(self):
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        self.inscritos.write_text(REPO + " sombra\n")
        self.assertEqual(self.pasar(ahora)["guardia"], [{"repo": REPO, "omitido": "no-activo"}])
        self.inscritos.write_text("")
        self.assertEqual(self.pasar(ahora)["guardia"], [{"repo": REPO, "omitido": "no-activo"}])
        self.assertEqual((self.lanzamientos, self.juicios, self.avisos), ([], [], []))

    def test_decision_pendiente_deja_pasar_al_tick(self):
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        with closing(Ledger()) as ledger:
            ledger.registrar_decision(Decision("d1", REPO, None, "pausar", None, "x", ahora, "", None))
        reporte = self.pasar(ahora)
        self.assertEqual(reporte["guardia"][0]["omitido"], "decision-pendiente")
        self.assertEqual(self.lanzamientos, [])


class PropuestasTests(GuardiaBase):
    def lanzar_con(self, respuesta, pausa=CONFIRMACION, **opciones):
        self.respuesta = respuesta
        return self.casos(self.pasar(self.pausar(25, pausa, **opciones)))[0]

    def test_decision_fuera_de_la_lista_de_la_causa_avisa_y_no_ejecuta(self):
        caso = self.lanzar_con(self.propuesta("abortar"))
        self.assertEqual(caso["resultado"], "fuera-de-lista")
        self.assertEqual(self.juicios, [])
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("propuso abortar", self.avisos[0])
        self.assertIn(REPO, self.avisos[0])
        self.assertIn(UNIDAD, self.avisos[0])
        self.assertEqual([tipo for tipo, _ in self.eventos()], ["guardia-escalo"])

    def test_comando_de_otro_repo_o_tren_o_malformado_no_se_ejecuta(self):
        casos = [
            self.propuesta(repo="otro/repo"), self.propuesta(tren="otro-tren"),
            (0, json.dumps({"accion": "juicio", "motivo": "m", "comando": ["rm", "-rf", "x"]})),
            (0, json.dumps({"accion": "juicio", "motivo": "m",
                            "comando": ["pao-tren", "juicio", "--repo", REPO, "--decision"]})),
            (0, json.dumps({"accion": "juicio", "motivo": "m", "comando": [
                "pao-tren", "juicio", "--repo", REPO, "--tren", "lote-1", "--decision", "absolver",
                "--motivo", "m", "--pausa-id", "x"]})),
            (0, json.dumps({"accion": "juicio", "motivo": "m", "comando": [
                "pao-tren", "juicio", "--repo", REPO, "--tren", "lote-1", "--decision", "absolver",
                "--pr", "5x", "--motivo", "m"]})),
        ]
        for respuesta in casos:
            with self.subTest(respuesta=respuesta):
                self.setUp()
                self.assertEqual(self.lanzar_con(respuesta)["resultado"], "fuera-de-lista")
                self.assertEqual(self.juicios, [])

    def test_pr_que_el_expediente_no_admite_no_se_ejecuta(self):
        # `absolver` no admite PR: sólo el expulsar nombra a un miembro.
        self.assertEqual(self.lanzar_con(self.propuesta("absolver", pr=5))["resultado"], "fuera-de-lista")
        self.assertEqual(self.juicios, [])

    def test_expulsar_un_miembro_del_tren_reconstruye_el_comando(self):
        miembro = entrega()
        pausa = Pausa("head-cambiado-en-tren")
        caso = self.lanzar_con(self.propuesta("expulsar", pr=5, motivo="el 5 tiene head nuevo"), pausa,
                               entradas=(Entrada(miembro, 1.0),), recibos=(miembro.recibo,))
        self.assertEqual(caso["resultado"], "juicio-ejecutado")
        self.assertEqual(self.juicios[0][:9], ["juicio", "--repo", REPO, "--tren", "lote-1",
                                              "--decision", "expulsar", "--pr", "5"])
        # Un PR que no es del lote se rechaza.
        self.setUp()
        caso = self.lanzar_con(self.propuesta("expulsar", pr=99), pausa,
                               entradas=(Entrada(miembro, 1.0),), recibos=(miembro.recibo,))
        self.assertEqual(caso["resultado"], "fuera-de-lista")

    def test_el_agente_que_escala_avisa_con_su_motivo(self):
        caso = self.lanzar_con(self.escalada("falta el log de la corrida"))
        self.assertEqual(caso["resultado"], "escalo")
        self.assertEqual(self.juicios, [])
        self.assertIn("falta el log de la corrida", self.avisos[0])
        self.assertEqual(len(self.estado_guardia()["episodios"]), 1)

    def test_agente_que_falla_se_reintenta_una_vez_y_luego_avisa(self):
        self.respuesta = (3, "")
        ahora = self.pausar(25)
        self.assertEqual(self.casos(self.pasar(ahora))[0]["resultado"], "error-agente")
        self.assertEqual(self.avisos, [])
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.assertEqual(self.casos(self.pasar(ahora + 2 * MIN))[0]["resultado"], "error-agente")
        self.assertEqual(len(self.lanzamientos), 2)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("salió con 3", self.avisos[0])
        self.sembrar(ahora + 3 * MIN, CONFIRMACION)
        self.pasar(ahora + 4 * MIN)
        self.assertEqual((len(self.lanzamientos), len(self.avisos), self.juicios), (2, 1, []))

    def test_reintento_que_acierta_ejecuta_el_juicio(self):
        respuestas = [(1, ""), self.propuesta()]
        self.respuesta = lambda: respuestas.pop(0)
        ahora = self.pausar(25)
        self.pasar(ahora)
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual((len(self.lanzamientos), len(self.juicios), self.avisos), (2, 1, []))

    def test_agente_que_se_pasa_de_plazo_cuenta_como_error_del_agente(self):
        self.respuesta = (None, "")
        ahora = self.pausar(25)
        self.assertEqual(self.casos(self.pasar(ahora))[0]["detalle"], "pasó del plazo de 900 s")
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.pasar(ahora + 2 * MIN)
        self.assertIn("pasó del plazo", self.avisos[0])
        self.assertEqual(self.juicios, [])

    def test_salida_sin_json_o_con_error_es_error_del_agente(self):
        for salida in ("texto sin json", json.dumps({"is_error": True, "result": "x"}),
                       json.dumps({"accion": "otra", "motivo": "m"}), json.dumps({"accion": "escalar"})):
            with self.subTest(salida=salida):
                self.setUp()
                self.assertEqual(self.lanzar_con((0, salida))["resultado"], "error-agente")
                self.assertEqual(self.juicios, [])

    def test_si_el_episodio_cambia_mientras_el_agente_trabaja_no_se_ejecuta(self):
        otra = Pausa("necesita-juicio", detalle="confirmacion-candidato:" + UNIDAD + "-otra")
        self.mientras = lambda: self.sembrar(T0 + 25 * MIN + 30, otra)
        caso = self.lanzar_con(self.propuesta())
        self.assertEqual(caso["resultado"], "episodio-cambio")
        self.assertEqual((self.juicios, self.avisos), ([], []))

    def test_el_juicio_rechazado_por_el_tren_avisa(self):
        self.juicio = lambda argv: (2, {"error": "pausa-no-vigente"})
        caso = self.lanzar_con(self.propuesta())
        self.assertEqual(caso["resultado"], "juicio-rechazado")
        self.assertIn("pausa-no-vigente", self.avisos[0])

    def test_juicio_sin_respuesta_avisa_y_no_se_repite(self):
        def sin_respuesta(argv):
            raise subprocess.TimeoutExpired(argv, 1)
        self.juicio = sin_respuesta
        ahora = self.pausar(25)
        self.respuesta = self.propuesta()
        self.assertEqual(self.casos(self.pasar(ahora))[0]["resultado"], "juicio-rechazado")
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual((len(self.lanzamientos), len(self.avisos)), (1, 1))

    def test_juicio_lanzado_antes_de_morir_no_se_repite(self):
        # El estado conserva «juicio-lanzado» si el proceso murió con el juicio en vuelo.
        def muere(argv):
            raise KeyboardInterrupt
        self.juicio = muere
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        with self.assertRaises(KeyboardInterrupt):
            self.pasar(ahora)
        self.assertEqual(list(self.estado_guardia()["episodios"].values())[0]["resultado"], "juicio-lanzado")
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.assertEqual(self.casos(self.pasar(ahora + 2 * MIN))[0]["accion"], "atendido")
        self.assertEqual(len(self.lanzamientos), 1)

    def test_causa_sin_decision_delegable_avisa_sin_despertar_al_agente(self):
        for pausa in (Pausa("necesita-juicio", detalle="verde-incoherente"),
                      Pausa("infraestructura", detalle="pre-aterrizaje:gancho-pausar"),
                      Pausa("infraestructura", detalle="recibo-malformado"),
                      Pausa("conflicto-en-cadena", pr=5)):
            with self.subTest(pausa=pausa):
                self.setUp()
                self.respuesta = self.propuesta()
                self.assertEqual(self.casos(self.pasar(self.pausar(25, pausa)))[0]["accion"], "avisar")
                self.assertEqual((self.lanzamientos, self.juicios, len(self.avisos)), ([], [], 1))
                self.assertIn("Sin decisión delegable en el playbook", self.avisos[0])

    def test_aviso_que_falla_se_reintenta_y_se_da_por_perdido_tras_cinco(self):
        self.aviso_falla = True
        ahora = self.pausar(25, Pausa("necesita-juicio", detalle="verde-incoherente"))
        for vuelta in range(7):
            self.sembrar(ahora + vuelta * MIN, Pausa("necesita-juicio", detalle="verde-incoherente"))
            self.pasar(ahora + vuelta * MIN + 30)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual((episodio["aviso_intentos"], episodio["cerrado"]), (5, True))
        self.aviso_falla = False
        self.pasar(ahora + 10 * MIN)
        self.assertEqual(self.avisos, [])


class TopesYTickTests(GuardiaBase):
    def test_tope_diario_avisa_una_vez_y_deja_de_lanzar(self):
        self.configurar(max_diario=1)
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        otra = Pausa("necesita-juicio", detalle="confirmacion-candidato:" + UNIDAD + "-2")
        self.sembrar(T0 + 30 * MIN, otra)
        self.sembrar(T0 + 54 * MIN, otra)
        self.assertEqual(self.casos(self.pasar(T0 + 55 * MIN))[0]["accion"], "tope")
        self.assertEqual(len(self.lanzamientos), 1)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("1 lanzamientos hoy", self.avisos[0])
        self.sembrar(T0 + 59 * MIN, otra)
        self.pasar(T0 + 60 * MIN)
        self.assertEqual((len(self.lanzamientos), len(self.avisos)), (1, 1))

    def test_tick_parado_avisa_directo_una_sola_vez(self):
        self.respuesta = self.propuesta()
        self.sembrar(T0, CONFIRMACION)
        reporte = self.pasar(T0 + 20 * MIN)
        caso, = self.casos(reporte)
        self.assertEqual((caso["tipo"], caso["accion"], caso["resultado"]), ("tick", "avisar", "aviso-directo"))
        self.assertEqual(self.avisos, [f"{REPO}: el tick lleva 20 min sin correr."])
        self.pasar(T0 + 25 * MIN)
        self.assertEqual((len(self.avisos), self.lanzamientos, self.juicios), (1, [], []))

    def test_tras_un_reposo_de_la_maquina_no_avisa_que_el_tick_esta_parado(self):
        self.sembrar(T0, CONFIRMACION)
        self.sembrar(T0 + 14 * MIN, CONFIRMACION)
        self.pasar(T0 + 15 * MIN)
        self.assertEqual(self.avisos, [])
        reporte = self.pasar(T0 + 40 * MIN)
        self.assertEqual(reporte["guardia"][0]["omitido"], "tras-reposo")
        self.assertEqual(self.avisos, [])
        self.pasar(T0 + 45 * MIN)
        self.assertEqual(len(self.avisos), 1)

    def test_repo_sin_ticks_o_sin_ledger_se_omite(self):
        self.assertEqual(self.pasar(T0)["guardia"][0]["omitido"], "sin-ticks")
        with closing(Ledger()):
            pass
        self.assertEqual(self.pasar(T0)["guardia"][0]["omitido"], "sin-ticks")

    def test_configuracion_invalida_no_frena_la_pasada_ni_despierta_al_agente(self):
        for ajustes in ({"minutos": 0}, {"max_diario": "8"}, {"agente": []}, {"otro": 1},
                        {"modelo": ""}, {"plazo_agente_s": 5}):
            with self.subTest(ajustes=ajustes):
                self.configurar(**ajustes)
                self.respuesta = self.propuesta()
                reporte = self.pasar(self.pausar(25))
                self.assertEqual(reporte["guardia"][0]["error"], "ValueError")
                self.assertEqual(self.lanzamientos, [])

    def test_config_ilegible_se_informa(self):
        (self.directorio / "config.json").write_text("{")
        self.assertEqual(self.pasar(T0)["error"], "config-ilegible")

    def test_una_pasada_en_curso_deja_pasar_a_la_otra(self):
        import fcntl
        (self.directorio / "guardia").mkdir()
        with (self.directorio / "guardia" / "pasada.lock").open("a") as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            self.assertEqual(self.pasar(T0)["omitido"], "pasada-en-curso")


class RetencionTests(GuardiaBase):
    def preparar(self):
        miembro = entrega(7, "e" * 40)
        retenido = Entrada(miembro, 1.0, Retenido(Motivo.INFRAESTRUCTURA))
        opciones = dict(con_tren=False, entradas=(retenido,), relegaciones=((7, 2),))
        self.sembrar(T0, None, **opciones)
        self.sembrar(T0 + 24 * MIN, None, **opciones)
        return T0 + 25 * MIN

    def test_pr_retenido_por_dos_relegaciones_pasa_al_agente_y_se_reanuda(self):
        self.respuesta = (0, json.dumps({"accion": "juicio", "motivo": "head nuevo con CI verde", "comando": [
            "pao-tren", "juicio", "--repo", REPO, "--decision", "reanudar", "--pr", "7",
            "--motivo", "head nuevo con CI verde"]}))
        caso, = self.casos(self.pasar(self.preparar()))
        self.assertEqual((caso["causa"], caso["resultado"]), ("retencion:infraestructura-reincidente",
                                                              "juicio-ejecutado"))
        self.assertEqual(self.juicios[0][:7], ["juicio", "--repo", REPO, "--decision", "reanudar", "--pr", "7"])
        self.assertNotIn("--tren", self.juicios[0])

    def test_en_la_retencion_el_agente_no_puede_abortar_ni_tocar_otro_pr(self):
        for decision, pr in (("abortar", "7"), ("reanudar", "8"), ("absolver", "7")):
            with self.subTest(decision=decision, pr=pr):
                self.setUp()
                ahora = self.preparar()
                self.respuesta = (0, json.dumps({"accion": "juicio", "motivo": "m", "comando": [
                    "pao-tren", "juicio", "--repo", REPO, "--decision", decision, "--pr", pr,
                    "--motivo", "m"]}))
                self.assertEqual(self.casos(self.pasar(ahora))[0]["resultado"], "fuera-de-lista")
                self.assertEqual(self.juicios, [])

    def test_una_relegacion_no_alcanza_la_retencion(self):
        miembro = entrega(7, "e" * 40)
        opciones = dict(con_tren=False, entradas=(Entrada(miembro, 1.0, Retenido(Motivo.INFRAESTRUCTURA)),),
                        relegaciones=((7, 1),))
        self.sembrar(T0, None, **opciones)
        self.sembrar(T0 + 24 * MIN, None, **opciones)
        self.assertEqual(self.casos(self.pasar(T0 + 25 * MIN)), [])


class AgenteTests(GuardiaBase):
    def test_argv_por_defecto_es_de_solo_lectura_y_nombra_modelo_y_playbook(self):
        self.respuesta = self.propuesta()
        reporte = self.pasar(self.pausar(25), seco=True)
        caso, = self.casos(reporte)
        argv = caso["argv"]
        self.assertEqual((caso["accion"], argv[:2]), ("lanzar", ["claude", "-p"]))
        self.assertEqual(argv[argv.index("--model") + 1], MODELO)
        permisos = argv[argv.index("--allowedTools") + 1]
        self.assertNotIn("juicio", permisos)
        self.assertNotIn("Write", permisos)
        self.assertIn("Bash(sqlite3 -readonly -safe *)", permisos)
        self.assertIn(f"Bash(git -C {self.raiz} log *)", permisos)
        self.assertIn(str(guardia.PLAYBOOK), permisos)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(caso["permitidas"], ["absolver", "expulsar"])

    def test_seco_no_lanza_no_avisa_ni_escribe_estado(self):
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25), seco=True)
        self.pasar(T0 + 25 * MIN, seco=True, repos=[REPO])
        self.assertEqual((self.lanzamientos, self.juicios, self.avisos), ([], [], []))
        self.assertFalse((self.directorio / "guardia").exists())
        self.assertEqual(self.eventos(), [])

    def test_agente_configurable_con_marcas_y_proceso_real(self):
        guion = self.raiz / "agente.py"
        guion.write_text("import json, sys\n"
                         "texto = open(sys.argv[1]).read()\n"
                         "print(json.dumps({'accion': 'escalar', 'motivo': 'vi ' + sys.argv[2]"
                         " + ' ' + str(json.loads(texto)['minutos'])}))\n")
        self.configurar(agente=[sys.executable, str(guion), "{expediente}", "{causa}"])
        ahora = self.pausar(25)
        reporte = guardia.pasada(ahora=ahora, notificar=self.notificar, juicio=self.juicio)
        caso, = self.casos(reporte)
        self.assertEqual(caso["resultado"], "escalo")
        self.assertIn("vi necesita-juicio:confirmacion-candidato:" + UNIDAD + " 25", self.avisos[0])

    def test_lanzar_agente_mata_el_grupo_al_vencer_el_plazo(self):
        inicio = time.monotonic()
        resultado = guardia.lanzar_agente(
            [sys.executable, "-c", "import time; time.sleep(30)"], 1, self.raiz)
        self.assertEqual(resultado, (None, ""))
        self.assertLess(time.monotonic() - inicio, 10)

    def test_lanzar_agente_devuelve_codigo_y_salida(self):
        self.assertEqual(guardia.lanzar_agente(
            [sys.executable, "-c", "print('hola'); raise SystemExit(4)"], 10, self.raiz), (4, "hola\n"))

    def test_leer_respuesta_desenvuelve_la_salida_de_claude(self):
        linea = {"accion": "escalar", "motivo": "m"}
        envuelta = json.dumps({"type": "result", "is_error": False,
                               "result": "texto\n```\n" + json.dumps(linea) + "\n```"})
        self.assertEqual(guardia.leer_respuesta(envuelta), linea)
        self.assertEqual(guardia.leer_respuesta(json.dumps(linea) + "\n"), linea)
        self.assertIsNone(guardia.leer_respuesta(json.dumps({"is_error": True, "result": json.dumps(linea)})))
        self.assertIsNone(guardia.leer_respuesta("{ roto"))
        self.assertIsNone(guardia.leer_respuesta(""))

    def test_aviso_de_macos_pasa_el_mensaje_como_argumento(self):
        mensaje = 'repo: tren "detenido"; do shell script "x"'
        with patch("subprocess.run") as ejecutar:
            guardia.notificar_macos(mensaje)
        argv = ejecutar.call_args.args[0]
        self.assertEqual(argv[:2], ["/usr/bin/osascript", "-e"])
        self.assertEqual(argv[-1], mensaje)
        self.assertNotIn(mensaje, argv[2])


class CliTests(GuardiaBase):
    def ejecutar(self, *opciones):
        salida = io.StringIO()
        with redirect_stdout(salida), patch("sys.argv", ["pao-tren", "guardia", *opciones]), \
                patch.object(guardia, "lanzar_agente", side_effect=AssertionError("lanzó")), \
                patch.object(guardia, "notificar_macos", side_effect=AssertionError("avisó")):
            codigo = cli.main()
        return codigo, json.loads(salida.getvalue())

    def test_seco_imprime_el_plan_con_el_argv_del_agente(self):
        ahora = time.time()
        self.sembrar(ahora - 25 * MIN, CONFIRMACION)
        self.sembrar(ahora - MIN, CONFIRMACION)
        codigo, plan = self.ejecutar("--seco")
        self.assertEqual(codigo, 0)
        self.assertTrue(plan["seco"])
        repo, = plan["guardia"]
        caso, = repo["casos"]
        self.assertEqual((repo["repo"], caso["accion"], caso["argv"][0]), (REPO, "lanzar", "claude"))
        self.assertTrue(caso["expediente"].endswith("-1.json"))
        self.assertFalse((self.directorio / "guardia").exists())

    def test_repo_inexistente_en_la_config_se_informa_sin_fallar(self):
        codigo, plan = self.ejecutar("--seco", "--repo", "otro/repo")
        self.assertEqual((codigo, plan["guardia"]), (0, [{"repo": "otro/repo", "omitido": "sin-config"}]))

    def test_config_ilegible_sale_con_2(self):
        (self.directorio / "config.json").write_text("{")
        codigo, plan = self.ejecutar("--seco")
        self.assertEqual((codigo, plan["error"]), (2, "config-ilegible"))


class PlaybookTests(unittest.TestCase):
    """Cada causa con decisión delegable tiene su sección, y la lista del código es la del playbook."""

    def secciones(self):
        texto = guardia.PLAYBOOK.read_text(encoding="utf-8")
        resultado = {}
        for bloque in re.split(r"^## ", texto, flags=re.M)[1:]:
            llave = re.search(r"^Llave: `([^`]+)`", bloque, flags=re.M)
            permitidas = re.search(r"^Permitidas: (.+)$", bloque, flags=re.M)
            if llave:
                resultado[llave.group(1)] = tuple(p.strip() for p in permitidas.group(1).split(","))
        return resultado

    def test_playbook_y_permitidas_dicen_lo_mismo(self):
        self.assertEqual(self.secciones(), {k: v for k, v in guardia.PERMITIDAS.items()})

    def test_cada_seccion_cita_al_menos_un_precedente_con_fecha(self):
        texto = guardia.PLAYBOOK.read_text(encoding="utf-8")
        for bloque in re.split(r"^## ", texto, flags=re.M)[1:]:
            if "Llave:" in bloque:
                self.assertRegex(bloque, r"\b2026-11-\d\d\b", bloque.splitlines()[0])

    def test_causas_con_regla_o_sin_precedente_no_delegan(self):
        for llave in ("necesita-juicio:verde-incoherente", "necesita-juicio:suite-incompleta",
                      "necesita-juicio:intermitente-reincidente:" + UNIDAD,
                      "infraestructura:tres-reanudaciones-agotadas",
                      "infraestructura:pre-aterrizaje:gancho-pausar",
                      "infraestructura:pre-aterrizaje:gancho-error", "conflicto-en-cadena",
                      "manual", "etapa-1", "rama-tren-ocupada", "promocion-rechazada"):
            self.assertEqual(guardia.permitidas(llave), (), llave)

    def test_el_prefijo_mas_largo_gana(self):
        self.assertEqual(guardia.permitidas("necesita-juicio:confirmacion-candidato:" + UNIDAD),
                         ("absolver", "expulsar"))
        self.assertEqual(guardia.permitidas("necesita-juicio:confirmacion-base:" + UNIDAD), ("absolver",))
        self.assertEqual(guardia.permitidas("infraestructura:checkout-operador:git-del-operador"), ("reanudar",))


if __name__ == "__main__":
    unittest.main()
