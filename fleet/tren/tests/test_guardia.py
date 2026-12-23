"""Guardia del tren: ledger temporal, agente, juicio y aviso falsos; sin red ni launchd."""
from contextlib import closing, contextmanager, redirect_stdout
from dataclasses import replace
import fcntl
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
import types
import unittest
from unittest.mock import Mock, patch

from test_activo import REPO, cli
from test_tren import estado as estado_tren, observacion
import guardia
from dominio import (Admitido, Candidato, Certificado, Corriendo, Decision, Diagnosticando, Entrada, Entrega,
                     Efecto, Estado, Fallo, Motivo, Pausa, Promoviendo, Rechazado, Retenido, Terminal, Tren, clave, paso)
from feedback import EscritorGitHub
from ledger import Ledger, conectar_ledger, lectura_medicion

PODAR = guardia.podar
T0 = 1_800_000_000.0
MIN = 60
CANDIDATO = Candidato("a" * 40, (), "b" * 40, "c" * 40)
OTRO_CANDIDATO = Candidato("a" * 40, (), "e" * 40, "f" * 40)
UNIDAD = "apps/api/src/routes/x.contract.test.ts"
CAUSA = "necesita-juicio:confirmacion-candidato:" + UNIDAD
REGLA = "necesita-juicio:confirmacion-candidato:"
CONFIRMACION = Pausa("necesita-juicio", detalle="confirmacion-candidato:" + UNIDAD)
OTRA = Pausa("necesita-juicio", detalle="confirmacion-candidato:" + UNIDAD + "-2")
MODELO = "claude-sonnet-5-5"
REPO2 = REPO + "-b"
LIBRE = "SECRETO leído de un archivo local del usuario"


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
        # El reloj de las pruebas va por delante del de los archivos: sin esto la poda borraría
        # los expedientes recién escritos. Su prueba restaura la real.
        sin_poda = patch.object(guardia, "podar")
        sin_poda.start()
        self.addCleanup(sin_poda.stop)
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
        # El tick aplica el juicio en cuanto se registra; los casos de verificación lo dejan pendiente.
        self.estado_juicio = "aplicada"
        self.codigos_juicio = []
        self.sin_id, self.instante_juicio = False, T0
        # Lo que tarda el agente según el reloj monotónico de la guardia.
        self.mono = 0.0
        self.tarda = 0.0

    def config_base(self, **ajustes):
        config = {"git": str(self.raiz), "sensibles": {"ci": ["a"], "gobierno": ["b"], "lockfiles": ["c"]}}
        if ajustes:
            config["guardia"] = ajustes
        return config

    def configurar(self, **ajustes):
        (self.directorio / "config.json").write_text(json.dumps({"repos": {REPO: self.config_base(**ajustes)}}))

    def sembrar(self, instante, pausa, *, repo=REPO, candidato=CANDIDATO, con_tren=True, entradas=(),
                relegaciones=(), recibos=()):
        tren = Tren("lote-1", tuple(recibos), Corriendo(candidato, ""))
        estado = Estado(repo, entradas=tuple(entradas), trenes=(tren,) if con_tren else (),
                        pausa=pausa, relegaciones_sin_atribucion=tuple(relegaciones))
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(estado, (), instante)

    def sembrar_promoviendo(self, instante, entradas, recibos, pausa):
        """Un tren en Promoviendo: el push de C pudo empezar o cerrar el PR."""
        certificado = Certificado("c" * 40, "f" * 40, "suite", "ci", B="b" * 40)
        estado = Estado(REPO, entradas=entradas, trenes=(Tren("lote-1", recibos, Promoviendo(certificado)),),
                        pausa=pausa)
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(estado, (), instante)

    def pausar(self, minutos, pausa=CONFIRMACION, **opciones):
        """Pausa nacida en T0 con ticks hasta un minuto antes de `minutos`."""
        self.sembrar(T0, pausa, **opciones)
        self.sembrar(T0 + (minutos - 1) * MIN, pausa, **opciones)
        return T0 + minutos * MIN

    def seguir(self, desde, hasta, pausa=CONFIRMACION, cada=5, **opciones):
        """Una pasada cada `cada` min con su tick, sin saltos que parezcan un reposo."""
        minuto = desde
        while minuto <= hasta:
            self.sembrar(T0 + minuto * MIN, pausa, **opciones)
            self.pasar(T0 + minuto * MIN + 30)
            minuto += cada

    def notificar(self, mensaje):
        if self.aviso_falla:
            raise OSError("sin notificaciones")
        self.avisos.append(mensaje)

    def lanzar(self, argv, plazo, cwd):
        self.lanzamientos.append((argv, plazo, cwd))
        self.mono += self.tarda
        if self.mientras:
            self.mientras()
        return self.respuesta() if callable(self.respuesta) else self.respuesta

    def juicio(self, argv):
        self.juicios.append(argv)
        if self.codigos_juicio:
            codigo = self.codigos_juicio.pop(0)
            if codigo:
                return codigo, ({"candado": "ocupado", "registrado": False} if codigo == 75
                                else {"error": "pausa-no-vigente"})
        with closing(sqlite3.connect(str(self.directorio / "ledger.sqlite3"))) as db:
            # Como el CLI: con otra decisión esperando al tick no registra nada.
            if db.execute("SELECT 1 FROM decisions WHERE estado='pendiente'").fetchone():
                return 2, {"error": "decision-pendiente"}
        valores = dict(zip(argv[1::2], argv[2::2]))
        identificador = f"j{len(self.juicios)}"
        decision = Decision(identificador, REPO, valores.get("--tren"), valores["--decision"],
                            int(valores["--pr"]) if "--pr" in valores else None, valores["--motivo"],
                            self.instante_juicio, "pausa", None)
        with closing(Ledger()) as ledger:
            ledger.registrar_decision(decision)
        if self.estado_juicio != "pendiente":
            self.resolver(identificador, self.estado_juicio)
        # Sin id en la respuesta, la verificación busca la decisión por su motivo.
        return 0, {"estado": "pendiente"} if self.sin_id else {"decision": {"id": identificador},
                                                               "estado": "pendiente"}

    def decision_ajena(self, identificador, motivo, estado, instante):
        """Otra decisión del repo, de otra mano o de otro episodio, ya resuelta."""
        decision = Decision(identificador, REPO, "lote-1", "absolver", None, motivo, instante, "pausa", None)
        with closing(Ledger()) as ledger:
            ledger.registrar_decision(decision)
        self.resolver(identificador, estado)

    def resolver(self, identificador, estado, motivo=""):
        with closing(sqlite3.connect(str(self.directorio / "ledger.sqlite3"))) as db:
            db.execute("UPDATE decisions SET estado=?, resultado=? WHERE id=?",
                       (estado, json.dumps({"motivo": motivo, "instante": T0}), identificador))
            db.commit()

    def pasar(self, ahora, **opciones):
        reloj = types.SimpleNamespace(monotonic=lambda: self.mono, time=time.time,
                                      strftime=time.strftime, localtime=time.localtime)
        with patch.object(guardia, "time", reloj):
            return guardia.pasada(ahora=ahora, notificar=self.notificar, lanzar=self.lanzar,
                                  juicio=self.juicio, **opciones)

    def casos(self, reporte):
        return [caso for repo in reporte["guardia"] for caso in repo.get("casos", [])]

    def eventos(self):
        with closing(conectar_ledger(self.directorio / "ledger.sqlite3")) as db:
            return [(tipo, json.loads(payload)) for tipo, payload in db.execute(
                "SELECT tipo, payload FROM events WHERE tipo LIKE 'guardia-%' ORDER BY seq")]

    def estado_guardia(self):
        return json.loads((self.directorio / "guardia" / (REPO.replace("/", "__") + ".json")).read_text())

    def registro_local(self):
        ruta = self.directorio / "guardia" / (REPO.replace("/", "__") + ".jsonl")
        return [json.loads(linea) for linea in ruta.read_text().splitlines()]

    @contextmanager
    def candado_del_tick(self):
        with (self.directorio / (clave("repo", REPO) + ".lock")).open("a") as archivo:
            fcntl.flock(archivo, fcntl.LOCK_EX)
            yield

    @staticmethod
    def plantilla(decision, minutos, causa=CAUSA, regla=REGLA, pr=None):
        return (f"Guardia ({MODELO}); causa {causa}; {minutos} min; decisión {decision}; "
                f"playbook {regla}" + ("" if pr is None else f"; PR {pr}"))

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
            self.plantilla("absolver", 25)]])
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
        self.sembrar(T0 + 30 * MIN, None, candidato=OTRO_CANDIDATO)
        self.sembrar(T0 + 31 * MIN, OTRA, candidato=OTRO_CANDIDATO)
        self.sembrar(T0 + 55 * MIN, OTRA, candidato=OTRO_CANDIDATO)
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
        self.assertIn("decisión no admitida", self.avisos[0])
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
        caso = self.lanzar_con(self.propuesta("expulsar", pr=5, motivo="el 5 tiene head nuevo"),
                               entradas=(Entrada(miembro, 1.0),), recibos=(miembro.recibo,))
        self.assertEqual(caso["resultado"], "juicio-ejecutado")
        self.assertEqual(self.juicios[0][:9], ["juicio", "--repo", REPO, "--tren", "lote-1",
                                              "--decision", "expulsar", "--pr", "5"])
        self.assertEqual(self.juicios[0][-1], self.plantilla("expulsar", 25))
        # Un PR que no es del lote se rechaza.
        self.setUp()
        caso = self.lanzar_con(self.propuesta("expulsar", pr=99),
                               entradas=(Entrada(miembro, 1.0),), recibos=(miembro.recibo,))
        self.assertEqual(caso["resultado"], "fuera-de-lista")

    def test_head_cambiado_en_promoviendo_avisa_sin_lanzar_al_agente(self):
        # Desde U9 esa pausa sólo llega en Promoviendo (el push pudo empezar o cerrar el PR), sin
        # base o con otro rechazo, y el dominio la deja a una persona. Ningún juicio previo cubre eso.
        uno, otro = entrega(5), entrega(6)
        entradas = (Entrada(uno, 1.0, Rechazado(Motivo.HEAD), tren="lote-1"),
                    Entrada(otro, 1.0, Admitido(), tren="lote-1"))
        recibos = (uno.recibo, otro.recibo)
        pausa = Pausa("head-cambiado-en-tren")
        self.sembrar_promoviendo(T0, entradas, recibos, pausa)
        self.sembrar_promoviendo(T0 + 24 * MIN, entradas, recibos, pausa)
        self.respuesta = self.propuesta("expulsar", pr=5)
        caso, = self.casos(self.pasar(T0 + 25 * MIN))
        self.assertEqual((caso["causa"], caso["accion"]), ("head-cambiado-en-tren", "avisar"))
        self.assertEqual((self.lanzamientos, self.juicios, len(self.avisos)), ([], [], 1))
        self.assertIn("Sin decisión delegable", self.avisos[0])
        self.assertEqual(guardia.permitidas("head-cambiado-en-tren"), ())

    def test_el_agente_que_escala_avisa_sin_su_motivo(self):
        caso = self.lanzar_con(self.escalada("falta el log de la corrida"))
        self.assertEqual(caso["resultado"], "escalo")
        self.assertEqual(self.juicios, [])
        self.assertNotIn("falta el log", self.avisos[0])
        self.assertEqual(len(self.estado_guardia()["episodios"]), 1)

    def test_agente_que_falla_se_reintenta_una_vez_y_luego_avisa(self):
        self.respuesta = (3, "")
        ahora = self.pausar(25)
        self.assertEqual(self.casos(self.pasar(ahora))[0]["resultado"], "salida-agente")
        self.assertEqual(self.avisos, [])
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.assertEqual(self.casos(self.pasar(ahora + 2 * MIN))[0]["resultado"], "salida-agente")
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

    def test_pr_inconvertible_no_repite_el_lanzamiento(self):
        self.respuesta = self.propuesta(pr="9" * 5000)
        ahora = self.pausar(25)
        caso, = self.casos(self.pasar(ahora))
        self.assertEqual(caso["resultado"], "fuera-de-lista")
        self.pasar(ahora + MIN)
        self.assertEqual((len(self.lanzamientos), len(self.avisos), self.juicios), (1, 1, []))

    def test_plazo_avisa_de_inmediato_sin_reservar_reintento(self):
        caso = self.lanzar_con((None, self.propuesta()[1]))
        self.assertEqual(caso["resultado"], "plazo-agente")
        self.assertEqual((len(self.avisos), self.juicios), (1, []))
        self.assertNotIn("reintento", self.eventos()[0][1])

    def test_estado_anterior_con_error_generico_conserva_el_segundo_intento(self):
        ahora = self.pausar(25)
        self.respuesta = (3, "")
        self.pasar(ahora)
        estado = self.estado_guardia()
        episodio, = estado["episodios"].values()
        episodio.pop("agente")
        episodio.update(resultado="error-agente", detalle="salió con 3")
        guardia.guardar(guardia.ruta_estado(REPO), estado, ahora)
        self.respuesta = self.propuesta()
        self.pasar(ahora + MIN)
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (2, 1))

    def test_plazo_es_terminal_incluso_si_se_interrumpe_el_aviso(self):
        self.respuesta = guardia.ResultadoAgente("plazo", None, stderr="timed out",
                                               stdout_truncado=True, stderr_truncado=True)
        ahora = self.pausar(25)
        self.tarda = 123
        with patch.object(self, "notificar", side_effect=KeyboardInterrupt) as envio:
            with self.assertRaises(KeyboardInterrupt):
                self.pasar(ahora)
        envio.assert_called_once()
        self.assertIn("pasó del plazo", envio.call_args.args[0])
        self.assertNotIn("timed out", envio.call_args.args[0])
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual(episodio["resultado"], "plazo-agente")
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(len(self.lanzamientos), 1)
        self.assertEqual(self.eventos()[-1][1]["resultado"], "plazo-agente")
        linea, = self.registro_local()
        self.assertEqual(linea["stderr"], "timed out")
        self.assertTrue(linea["stderr_truncado"] and linea["stdout_truncado"])
        self.assertNotIn("timed out", str((self.eventos(), self.avisos)))
        self.assertIn("pasó del plazo", linea["detalle"])
        self.assertEqual(linea["aviso"], "incierto")
        self.assertEqual((linea["instante"], linea["modelo"], linea["minutos"], linea["duracion_s"]),
                         (ahora, MODELO, 25, 123))
        self.assertEqual(self.avisos, [])
        self.assertEqual(self.juicios, [])

    def test_salida_sin_json_o_con_error_es_error_del_agente(self):
        for salida in ("texto sin json", json.dumps({"is_error": True, "result": "x"}),
                       json.dumps({"accion": "otra", "motivo": "m"}), json.dumps({"accion": "escalar"})):
            with self.subTest(salida=salida):
                self.setUp()
                self.assertEqual(self.lanzar_con((0, salida))["resultado"], "respuesta-invalida")
                self.assertEqual(self.juicios, [])

    def test_si_el_episodio_cambia_mientras_el_agente_trabaja_no_se_ejecuta(self):
        self.mientras = lambda: self.sembrar(T0 + 25 * MIN + 30, OTRA)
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

    def test_juicio_lanzado_antes_de_morir_no_se_repite_y_avisa_si_no_hay_registro(self):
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
        self.assertEqual(self.casos(self.pasar(ahora + 2 * MIN))[0]["accion"], "verificando")
        self.assertEqual((len(self.lanzamientos), self.avisos), (1, []))
        # Sin rastro del juicio en el ledger tras 15 min, avisa: no queda atendido en silencio.
        self.seguir(32, 47, cada=5)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("no hay registro del juicio", self.avisos[0])
        self.assertEqual(len(self.lanzamientos), 1)

    def test_causa_sin_decision_delegable_avisa_sin_despertar_al_agente(self):
        for pausa in (Pausa("necesita-juicio", detalle="verde-incoherente"),
                      Pausa("infraestructura", detalle="pre-aterrizaje:gancho-pausar"),
                      Pausa("infraestructura", detalle="recibo-malformado"),
                      Pausa("conflicto-en-cadena", pr=5),
                      Pausa("candidato-no-corresponde"), Pausa("escritor-externo"),
                      Pausa("certificado-sin-base")):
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
        self.assertEqual((episodio["aviso_intentos"], episodio["aviso"]), (5, "agotado"))
        self.assertTrue(episodio["cerrado"])
        self.assertEqual(episodio["seguimiento"], "abierto")
        self.aviso_falla = False
        self.pasar(ahora + 10 * MIN)
        self.assertEqual(self.avisos, [])


class AvisoFallidoTests(GuardiaBase):
    """A1/W1: si el agente ya respondió y el aviso falla, la pasada siguiente sólo repite el aviso."""

    def reintentar_aviso(self, ahora):
        self.aviso_falla = False
        self.sembrar(ahora + MIN, CONFIRMACION)
        return self.casos(self.pasar(ahora + 2 * MIN))

    def comprobar_aviso(self, caso, resultado, detalle):
        episodio, = self.estado_guardia()["episodios"].values()
        for dato in (caso, episodio, self.registro_local()[-1]):
            self.assertEqual((dato["resultado"], dato["detalle"]), (resultado, detalle))
        self.assertEqual(caso["accion"], "avisar")
        self.assertEqual((len(self.lanzamientos), self.juicios, len(self.avisos)), (1, [], 1))
        self.assertTrue(self.avisos[0].endswith(detalle), self.avisos)

    def test_agente_que_escala_con_el_aviso_caido_no_se_relanza(self):
        self.aviso_falla = True
        self.respuesta = self.escalada("falta el log")
        ahora = self.pausar(25)
        self.pasar(ahora)
        caso, = self.reintentar_aviso(ahora)
        self.comprobar_aviso(caso, "escalo", "el agente solicita revisión manual")
        self.assertNotIn("falta el log", self.avisos[0])

    def test_propuesta_fuera_de_la_lista_con_el_aviso_caido_no_ejecuta_un_juicio_despues(self):
        self.aviso_falla = True
        respuestas = [self.propuesta("abortar"), self.propuesta()]
        self.respuesta = lambda: respuestas.pop(0)
        ahora = self.pausar(25)
        inicial, = self.casos(self.pasar(ahora))
        self.assertEqual(inicial["detalle"], "decisión no admitida")
        caso, = self.reintentar_aviso(ahora)
        self.comprobar_aviso(caso, "fuera-de-lista", inicial["detalle"])

    def test_aviso_historico_no_reutiliza_texto_libre_ni_confunde_resultados(self):
        for resultado, anterior, esperado in (
            ("fuera-de-lista", "decisión no admitida: PRIVADO", "propuesta rechazada por la guardia"),
            ("fuera-de-lista", "el agente solicita revisión manual", "propuesta rechazada por la guardia"),
            ("escalo", "PRIVADO", "el agente solicita revisión manual"),
        ):
            with self.subTest(resultado=resultado, anterior=anterior):
                self.setUp()
                self.aviso_falla = True
                self.respuesta = self.escalada() if resultado == "escalo" else self.propuesta("abortar")
                ahora = self.pausar(25)
                self.pasar(ahora)
                estado = self.estado_guardia()
                episodio, = estado["episodios"].values()
                episodio.pop("agente")
                episodio["detalle"] = anterior
                guardia.guardar(guardia.ruta_estado(REPO), estado, ahora)
                caso, = self.reintentar_aviso(ahora)
                self.comprobar_aviso(caso, resultado, esperado)
                self.assertNotIn("PRIVADO", str((caso, self.estado_guardia(), self.avisos,
                                                 self.registro_local(), self.eventos())))

    def test_juicio_rechazado_con_el_aviso_caido_no_repite_el_juicio(self):
        self.aviso_falla = True
        self.codigos_juicio = [2]
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        self.pasar(ahora)
        caso, = self.reintentar_aviso(ahora)
        self.assertEqual(caso["resultado"], "juicio-rechazado")
        self.assertEqual((len(self.lanzamientos), len(self.juicios), len(self.avisos)), (1, 1, 1))

    def test_error_del_agente_sigue_teniendo_su_segundo_intento(self):
        self.aviso_falla = True
        self.respuesta = (3, "")
        ahora = self.pausar(25)
        self.pasar(ahora)
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(len(self.lanzamientos), 2)
        # Agotados los dos intentos del agente, la tercera pasada sólo avisa.
        self.sembrar(ahora + 3 * MIN, CONFIRMACION)
        self.pasar(ahora + 4 * MIN)
        self.assertEqual(len(self.lanzamientos), 2)


class TickParadoTests(GuardiaBase):
    """W2 y N2: un tick largo con el candado tomado no es un tick parado."""

    def test_tick_parado_avisa_directo_una_sola_vez(self):
        self.respuesta = self.propuesta()
        self.sembrar(T0, CONFIRMACION)
        reporte = self.pasar(T0 + 20 * MIN)
        caso, = self.casos(reporte)
        self.assertEqual((caso["tipo"], caso["accion"], caso["resultado"]), ("tick", "avisar", "aviso-directo"))
        self.assertEqual(self.avisos, [f"{REPO}: el tick lleva 20 min sin correr."])
        self.pasar(T0 + 25 * MIN)
        self.assertEqual((len(self.avisos), self.lanzamientos, self.juicios), (1, [], []))

    def test_tick_largo_con_el_candado_tomado_no_avisa(self):
        self.sembrar(T0, CONFIRMACION)
        with self.candado_del_tick():
            reporte = self.pasar(T0 + 40 * MIN)
        self.assertEqual(reporte["guardia"][0]["omitido"], "tick-en-curso")
        self.assertEqual(self.avisos, [])

    def test_tick_con_el_candado_tomado_mas_de_tres_horas_esta_atorado(self):
        self.sembrar(T0, CONFIRMACION)
        with self.candado_del_tick():
            caso, = self.casos(self.pasar(T0 + 4 * 3600))
        self.assertEqual((caso["tipo"], caso["causa"]), ("tick", "tick-atorado"))
        self.assertEqual(self.avisos, [f"{REPO}: el tick conserva el candado hace 240 min sin terminar."])

    def test_con_umbral_propio_cuatro_horas_con_el_candado_siguen_en_curso(self):
        # Hasito espera la fila y la suite dentro del tick.
        self.configurar(tick_atorado_min=480)
        self.sembrar(T0, CONFIRMACION)
        with self.candado_del_tick():
            reporte = self.pasar(T0 + 4 * 3600)
        self.assertEqual(reporte["guardia"][0]["omitido"], "tick-en-curso")
        self.assertEqual(self.avisos, [])

    def test_con_umbral_propio_avisa_al_pasarlo(self):
        self.configurar(tick_atorado_min=480)
        self.sembrar(T0, CONFIRMACION)
        with self.candado_del_tick():
            caso, = self.casos(self.pasar(T0 + 9 * 3600))
        self.assertEqual((caso["tipo"], caso["causa"]), ("tick", "tick-atorado"))
        self.assertEqual(self.avisos, [f"{REPO}: el tick conserva el candado hace 540 min sin terminar."])

    def test_estado_del_tick_segun_hueco_candado_y_reposo(self):
        ultimo = T0
        casos = [(5, False, False, "vivo"), (20, True, False, "en-curso"), (20, False, False, "parado"),
                 (20, False, True, "reposo"), (200, True, False, "atorado"), (200, False, False, "parado")]
        for minutos, con_candado, reposo, esperado in casos:
            with self.subTest(minutos=minutos, candado=con_candado, reposo=reposo):
                if con_candado:
                    with self.candado_del_tick():
                        resultado = guardia.estado_tick(REPO, ultimo, ultimo + minutos * MIN, reposo)
                else:
                    resultado = guardia.estado_tick(REPO, ultimo, ultimo + minutos * MIN, reposo)
                self.assertEqual(resultado, esperado)

    def test_probar_el_candado_no_lo_crea_ni_lo_deja_tomado(self):
        ruta = self.directorio / (clave("repo", REPO) + ".lock")
        self.assertFalse(guardia.candado_tomado(REPO))
        self.assertFalse(ruta.exists())
        with self.candado_del_tick():
            self.assertTrue(guardia.candado_tomado(REPO))
        self.assertFalse(guardia.candado_tomado(REPO))

    def test_tick_que_se_para_mientras_trabaja_el_agente_avisa_y_no_ejecuta_el_juicio(self):
        self.respuesta = self.propuesta()
        self.tarda = 20 * MIN
        ahora = self.pausar(25)
        caso, = self.casos(self.pasar(ahora))
        self.assertEqual(caso["resultado"], "tick-detenido")
        self.assertEqual(self.juicios, [])
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("el tick dejó de correr", self.avisos[0])
        # Vuelve el tick con la misma pausa: no queda «atendido» sin que nadie haya avisado.
        self.sembrar(ahora + 30 * MIN, CONFIRMACION)
        self.pasar(ahora + 31 * MIN)
        self.assertEqual(len(self.lanzamientos), 1)

    def test_tick_en_curso_mientras_trabaja_el_agente_no_impide_el_juicio(self):
        self.respuesta = self.propuesta()
        self.tarda = 20 * MIN
        ahora = self.pausar(25)
        with self.candado_del_tick():
            caso, = self.casos(self.pasar(ahora))
        self.assertEqual(caso["resultado"], "juicio-ejecutado")
        self.assertEqual((len(self.juicios), self.avisos), (1, []))

    def test_episodio_que_cambia_con_el_tick_vivo_se_evalua_por_su_cuenta(self):
        self.respuesta = self.propuesta()
        self.mientras = lambda: self.sembrar(T0 + 25 * MIN + 30, OTRA)
        ahora = self.pausar(25)
        self.assertEqual(self.casos(self.pasar(ahora))[0]["resultado"], "episodio-cambio")
        self.mientras = None
        self.sembrar(T0 + 46 * MIN, OTRA)
        caso, = self.casos(self.pasar(T0 + 47 * MIN))
        self.assertEqual((caso["accion"], caso["resultado"]), ("lanzar", "juicio-ejecutado"))
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (2, 1))


class JuicioPendienteDeCandadoTests(GuardiaBase):
    """W5: el código 75 no es un rechazo; se reintenta sólo el juicio."""

    def test_candado_ocupado_reintenta_el_mismo_juicio_sin_relanzar_al_agente(self):
        self.codigos_juicio = [75]
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        caso, = self.casos(self.pasar(ahora))
        self.assertEqual(caso["resultado"], "juicio-pendiente")
        self.assertEqual(self.avisos, [])
        self.sembrar(ahora + MIN, CONFIRMACION)
        caso, = self.casos(self.pasar(ahora + 2 * MIN))
        self.assertEqual((caso["accion"], caso["resultado"]), ("reintentar", "juicio-ejecutado"))
        self.assertEqual(len(self.lanzamientos), 1)
        self.assertEqual(len(self.juicios), 2)
        self.assertEqual(self.juicios[0], self.juicios[1])
        self.assertEqual(self.avisos, [])

    def test_reintento_historico_descarta_el_motivo_del_resumen(self):
        self.codigos_juicio = [75]
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        self.pasar(ahora)
        estado = self.estado_guardia()
        episodio, = estado["episodios"].values()
        episodio.pop("agente")
        episodio["juicio"]["resumen"] += ": PRIVADO"
        guardia.guardar(guardia.ruta_estado(REPO), estado, ahora)
        reporte = self.pasar(ahora + MIN)
        caso, = self.casos(reporte)
        self.assertEqual(caso["resultado"], "juicio-ejecutado")
        self.assertEqual(self.juicios, [self.juicios[0]] * 2)
        self.assertEqual(caso["detalle"], " ".join(self.juicios[0][:-2]))
        self.assertNotIn("PRIVADO", str((reporte, self.eventos(), self.avisos, self.registro_local())))

    def test_tres_intentos_con_el_candado_ocupado_avisan(self):
        self.codigos_juicio = [75, 75, 75]
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        self.pasar(ahora)
        for vuelta in (1, 2):
            self.sembrar(ahora + vuelta * MIN, CONFIRMACION)
            self.pasar(ahora + (vuelta + 1) * MIN)
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (1, 3))
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("siguió ocupado en 3 intentos", self.avisos[0])
        self.sembrar(ahora + 3 * MIN, CONFIRMACION)
        self.pasar(ahora + 4 * MIN)
        self.assertEqual((len(self.juicios), len(self.avisos)), (3, 1))

    def test_si_el_episodio_ya_no_es_vigente_no_se_reintenta_el_juicio(self):
        self.codigos_juicio = [75]
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        self.pasar(ahora)
        self.sembrar(ahora + MIN, None, candidato=OTRO_CANDIDATO)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(len(self.juicios), 1)

    def test_un_juicio_pendiente_cuyo_caso_desaparece_se_cierra_con_su_linea_en_el_registro(self):
        self.codigos_juicio = [75]
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        self.pasar(ahora)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual((episodio["resultado"], episodio.get("cerrado")), ("juicio-pendiente", None))
        # La pausa se levantó antes de la pasada siguiente: ya no hay caso que reintentar.
        self.sembrar(ahora + MIN, None)
        self.pasar(ahora + 2 * MIN)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual((episodio["resultado"], episodio["cerrado"]), ("episodio-cambio", True))
        cierre = self.registro_local()[-1]
        self.assertEqual((cierre["tipo"], cierre["resultado"], cierre["avisado"]),
                         ("guardia-escalo", "episodio-cambio", False))
        self.assertEqual(self.eventos()[-1][1]["resultado"], "episodio-cambio")
        self.assertEqual((self.avisos, len(self.juicios), len(self.lanzamientos)), ([], 1, 1))
        # Y no se vuelve a escribir en las pasadas siguientes.
        self.pasar(ahora + 3 * MIN)
        self.assertEqual(len(self.registro_local()), 1)


class VerificacionDelJuicioTests(GuardiaBase):
    """N4: tras ejecutar el juicio, una pasada posterior comprueba que el tick lo aplicó."""

    def lanzar_pendiente(self):
        self.estado_juicio = "pendiente"
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        self.pasar(ahora)
        return ahora

    def test_juicio_aplicado_deja_abierta_la_pausa(self):
        ahora = self.lanzar_pendiente()
        self.resolver("j1", "aplicada")
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual([e[1]["resultado"] for e in self.eventos()], ["juicio-ejecutado", "juicio-aplicado"])
        self.assertEqual(self.avisos, [])
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertTrue(episodio["cerrado"])
        self.assertEqual(episodio["seguimiento"], "abierto")

    def test_juicio_rechazado_por_el_tick_avisa(self):
        ahora = self.lanzar_pendiente()
        self.resolver("j1", "rechazada", "pausa-no-vigente")
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("el tick rechazó el juicio: pausa-no-vigente", self.avisos[0])
        self.pasar(ahora + 3 * MIN)
        self.assertEqual((len(self.avisos), len(self.lanzamientos), len(self.juicios)), (1, 1, 1))

    def test_juicio_que_el_tick_no_aplica_en_quince_minutos_avisa(self):
        ahora = self.lanzar_pendiente()
        self.seguir(26, 41)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("no aplicó el juicio en 15 min", self.avisos[0])
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (1, 1))

    def test_tras_un_reposo_el_plazo_de_verificacion_empieza_de_nuevo(self):
        ahora = self.lanzar_pendiente()
        self.sembrar(T0 + 64 * MIN, CONFIRMACION)
        self.pasar(T0 + 65 * MIN)
        self.sembrar(T0 + 69 * MIN, CONFIRMACION)
        self.pasar(T0 + 70 * MIN)
        self.assertEqual(self.avisos, [])

    def test_tras_un_reposo_el_juicio_ya_registrado_se_sigue_encontrando(self):
        # Sin id en la respuesta se busca por motivo; el reposo no mueve el instante del lanzamiento.
        self.sin_id, self.instante_juicio = True, T0 + 25 * MIN
        self.lanzar_pendiente()
        self.sembrar(T0 + 64 * MIN, CONFIRMACION)
        self.pasar(T0 + 65 * MIN)
        self.resolver("j1", "aplicada")
        self.sembrar(T0 + 69 * MIN, CONFIRMACION)
        self.pasar(T0 + 70 * MIN)
        self.assertEqual([e[1]["resultado"] for e in self.eventos()], ["juicio-ejecutado", "juicio-aplicado"])
        self.assertEqual(self.avisos, [])

    def test_sin_id_la_verificacion_no_toma_la_decision_de_otro_episodio_por_la_suya(self):
        self.sin_id, self.instante_juicio = True, T0 + 25 * MIN
        self.lanzar_pendiente()
        # Otra decisión del repo, posterior y ya aplicada, con otro motivo.
        self.decision_ajena("x1", "Guardia (otro); causa otra; 5 min; decisión absolver; playbook otra",
                            "aplicada", T0 + 26 * MIN)
        self.seguir(26, 41)
        self.assertEqual([e[1]["resultado"] for e in self.eventos()], ["juicio-ejecutado", "juicio-sin-aplicar"])
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("no aplicó el juicio en 15 min", self.avisos[0])

    def test_sin_id_y_sin_su_registro_avisa_aunque_haya_otras_decisiones(self):
        self.sin_id, self.instante_juicio = True, T0 + 25 * MIN
        self.estado_juicio = "pendiente"
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        # El juicio no llegó a registrarse: sólo queda una ajena, que no cuenta.
        with closing(sqlite3.connect(str(self.directorio / "ledger.sqlite3"))) as db:
            db.execute("DELETE FROM decisions WHERE id='j1'")
            db.commit()
        self.decision_ajena("x1", "otro motivo", "aplicada", T0 + 26 * MIN)
        self.seguir(26, 41)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("no hay registro del juicio", self.avisos[0])


class FrenoDeBucleTests(GuardiaBase):
    """A3/W4: la guardia cuenta sus propios absolver por candidato; el agente no cuenta nada."""

    def segunda_pausa(self, instante=0, **opciones):
        self.sembrar(T0 + instante + 30 * MIN, None, **opciones)
        self.sembrar(T0 + instante + 31 * MIN, OTRA, **opciones)
        self.sembrar(T0 + instante + 55 * MIN, OTRA, **opciones)
        return self.casos(self.pasar(T0 + instante + 56 * MIN))

    def test_segundo_absolver_sobre_el_mismo_candidato_escala_sin_lanzar_al_agente(self):
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        caso, = self.segunda_pausa()
        self.assertEqual(caso["accion"], "avisar")
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (1, 1))
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("ya se absolvió", self.avisos[0])

    def test_si_cambia_c_cuenta_por_el_conjunto_de_prs(self):
        miembro = entrega()
        union = dict(entradas=(Entrada(miembro, 1.0),), recibos=(miembro.recibo,))
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25, **union))
        caso, = self.segunda_pausa(candidato=OTRO_CANDIDATO, **union)
        self.assertEqual(caso["accion"], "avisar")
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (1, 1))

    def test_otro_candidato_y_otros_prs_no_activan_el_freno(self):
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        caso, = self.segunda_pausa(candidato=OTRO_CANDIDATO)
        self.assertEqual(caso["accion"], "lanzar")
        self.assertEqual(len(self.lanzamientos), 2)

    def test_pasadas_24_horas_el_freno_se_suelta(self):
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        caso, = self.segunda_pausa(instante=25 * 3600)
        self.assertEqual(caso["accion"], "lanzar")
        self.assertEqual(len(self.lanzamientos), 2)

    def test_otras_decisiones_no_cuentan_como_absolucion(self):
        miembro = entrega()
        union = dict(entradas=(Entrada(miembro, 1.0),), recibos=(miembro.recibo,))
        self.respuesta = self.propuesta("expulsar", pr=5)
        self.pasar(self.pausar(25, **union))
        self.assertEqual(self.estado_guardia()["absoluciones"], [])
        self.respuesta = self.propuesta()
        caso, = self.segunda_pausa(**union)
        self.assertEqual(caso["accion"], "lanzar")


class SinLanzarEnBaldeTests(GuardiaBase):
    """N6: sin decisión permitida y admitida, no se lanza al agente."""

    def test_ci_sin_resultado_sin_tren_avisa_sin_lanzar(self):
        self.respuesta = self.propuesta("abortar")
        pausa = Pausa("infraestructura", detalle="ci-sin-resultado")
        caso, = self.casos(self.pasar(self.pausar(25, pausa, con_tren=False)))
        self.assertEqual(caso["accion"], "avisar")
        self.assertEqual((self.lanzamientos, self.juicios), ([], []))
        self.assertIn("Ninguna decisión permitida está admitida ahora", self.avisos[0])


class MotivoPublicoTests(GuardiaBase):
    """A4: nada del texto libre del agente llega al ledger ni a GitHub."""

    def test_el_motivo_del_juicio_es_una_plantilla_fija(self):
        self.respuesta = self.propuesta(motivo=LIBRE)
        self.pasar(self.pausar(25))
        self.assertEqual(self.juicios[0][-1], self.plantilla("absolver", 25))
        self.assertNotIn(LIBRE, json.dumps(self.juicios))
        with closing(conectar_ledger(self.directorio / "ledger.sqlite3")) as db:
            registrado = "\n".join(p for p, in db.execute("SELECT payload FROM events"))
        self.assertNotIn(LIBRE, registrado)

    def test_el_texto_libre_se_descarta_tambien_en_jsonl_y_estado(self):
        self.respuesta = self.propuesta(motivo=LIBRE + " " + "x" * 900)
        self.pasar(self.pausar(25))
        linea, = self.registro_local()
        self.assertNotIn(LIBRE, str(linea))
        self.assertLessEqual(len(linea["detalle"]), 500)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertNotIn(LIBRE, str(episodio))
        self.assertLessEqual(len(episodio["detalle"]), 500)
        self.assertNotIn("detalle", self.eventos()[0][1])

    def test_el_comentario_del_pr_publica_la_plantilla_y_no_el_texto_del_agente(self):
        self.respuesta = self.propuesta(motivo=LIBRE)
        self.pasar(self.pausar(25))
        motivo = self.juicios[0][-1]
        inicial = estado_tren()
        candidato = Candidato("b" * 40, (), "c" * 40, "e" * 40)
        fallo = Fallo("apps/api/src/a.contract.test.ts", "abc", "solo-candidato", "contract", "contract", "jale")
        tren = Tren("lote", (inicial.entradas[0].entrega.recibo,), Diagnosticando(candidato, (fallo,)))
        pausa = Pausa("necesita-juicio", detalle="sin-costo-de-suite-sana")
        decision = Decision("decision", inicial.repo, tren.id, "expulsar", 1, motivo, 100, "pausa", pausa)
        nuevo, efectos = paso(replace(inicial, trenes=(tren,), pausa=pausa),
                              observacion(decision=decision, pausa_id="pausa"))
        escritor = EscritorGitHub()
        escritor.api = Mock(side_effect=[[], {"html_url": "https://github.com/example/comment"}, {}])
        escritor.ejecutar_feedback(next(e for e in efectos if e.tipo == "devolver"), nuevo, lambda *_: None)
        cuerpo = escritor.api.call_args_list[1].args[1]["body"]
        self.assertNotIn(LIBRE, cuerpo)
        self.assertEqual(json.loads(cuerpo.split("\n", 3)[3])["juicio"]["motivo"], motivo)
        self.assertEqual(motivo, self.plantilla("absolver", 25))


class TopesYTickTests(GuardiaBase):
    def test_tope_diario_avisa_una_vez_y_deja_de_lanzar(self):
        self.configurar(max_diario=1)
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        self.sembrar(T0 + 30 * MIN, OTRA, candidato=OTRO_CANDIDATO)
        self.sembrar(T0 + 54 * MIN, OTRA, candidato=OTRO_CANDIDATO)
        self.assertEqual(self.casos(self.pasar(T0 + 55 * MIN))[0]["accion"], "tope")
        self.assertEqual(len(self.lanzamientos), 1)
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("1 lanzamientos hoy", self.avisos[0])
        self.sembrar(T0 + 59 * MIN, OTRA, candidato=OTRO_CANDIDATO)
        self.pasar(T0 + 60 * MIN)
        self.assertEqual((len(self.lanzamientos), len(self.avisos)), (1, 1))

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
                        {"modelo": ""}, {"plazo_agente_s": 5}, {"presupuesto_usd": 0},
                        {"presupuesto_usd": "1"}, {"presupuesto_usd": True}, {"presupuesto_usd": 99},
                        {"tick_atorado_min": 30}, {"tick_atorado_min": 2000}, {"tick_atorado_min": "480"}):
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
        (self.directorio / "guardia").mkdir()
        with (self.directorio / "guardia" / "pasada.lock").open("a") as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            self.assertEqual(self.pasar(T0)["omitido"], "pasada-en-curso")

    def test_cada_repo_toma_la_hora_de_nuevo(self):
        config = {"repos": {REPO: self.config_base(), REPO2: self.config_base()}}
        (self.directorio / "config.json").write_text(json.dumps(config))
        self.inscritos.write_text(f"{REPO} activo\n{REPO2} activo\n")
        self.respuesta = self.escalada()
        self.sembrar(T0, CONFIRMACION)
        self.sembrar(T0 + 24 * MIN, CONFIRMACION)
        self.sembrar(T0, CONFIRMACION, repo=REPO2)
        self.sembrar(T0 + 39 * MIN, CONFIRMACION, repo=REPO2)
        self.hora = T0 + 25 * MIN
        # El agente del primer repo tarda 15 min en el reloj de pared.
        self.mientras = lambda: setattr(self, "hora", self.hora + 15 * MIN)
        reporte = self.pasar(lambda: self.hora)
        minutos = {r["repo"]: r["casos"][0]["minutos"] for r in reporte["guardia"]}
        self.assertEqual(minutos, {REPO: 25, REPO2: 40})

    def test_el_agente_lento_de_un_repo_no_hace_pasar_por_reposo_al_siguiente(self):
        config = {"repos": {REPO: self.config_base(), REPO2: self.config_base()}}
        (self.directorio / "config.json").write_text(json.dumps(config))
        self.inscritos.write_text(f"{REPO} activo\n{REPO2} activo\n")
        self.respuesta = self.escalada()
        for repo in (REPO, REPO2):
            self.sembrar(T0 + 5 * MIN, CONFIRMACION, repo=repo)
            self.sembrar(T0 + 21 * MIN, CONFIRMACION, repo=repo)
        self.pasar(T0 + 22 * MIN)
        for repo in (REPO, REPO2):
            self.sembrar(T0 + 29 * MIN, CONFIRMACION, repo=repo)
        self.hora = T0 + 30 * MIN
        # El agente del primer repo tarda 15 min: cuando llega al segundo, su tick lleva 16 min sin
        # correr. Ese hueco no es un reposo de la máquina, porque la pasada empezó hace 8 min de la
        # anterior: el tick parado se avisa y no se omite como «tras-reposo».
        self.mientras = lambda: setattr(self, "hora", self.hora + 15 * MIN)
        primero, segundo = self.pasar(lambda: self.hora)["guardia"]
        self.assertNotIn("omitido", primero)
        self.assertNotIn("omitido", segundo)
        self.assertEqual(segundo["casos"][0]["causa"], "tick-parado")
        self.assertEqual(len(self.avisos), 2)


class LecturasAcotadasTests(GuardiaBase):
    def test_la_identidad_del_episodio_es_la_del_ledger(self):
        self.sembrar(T0 - 5 * MIN, None)
        ahora = self.pausar(25)
        with closing(Ledger()) as ledger:
            esperado = ledger.pausa_id(REPO)
        rachas = {}
        caso, = guardia.leer(REPO, ahora, rachas)["casos"]
        self.assertEqual(caso["clave"], esperado)
        # Con el caché de la pasada anterior la identidad no cambia.
        self.sembrar(T0 + 25 * MIN, CONFIRMACION)
        caso, = guardia.leer(REPO, ahora + MIN, rachas)["casos"]
        self.assertEqual(caso["clave"], esperado)

    def test_la_racha_incremental_solo_lee_los_snapshots_nuevos(self):
        self.pausar(25)
        lecturas = []

        def cumple(payload):
            lecturas.append(payload)
            return '"necesita-juicio"' in payload

        primera = guardia.racha(REPO, cumple)
        self.assertEqual(len(lecturas), 2)
        self.sembrar(T0 + 26 * MIN, CONFIRMACION)
        self.sembrar(T0 + 27 * MIN, CONFIRMACION)
        lecturas.clear()
        segunda = guardia.racha(REPO, cumple, primera)
        self.assertEqual(len(lecturas), 2)
        self.assertEqual((segunda["origen"], segunda["instante"]), (primera["origen"], primera["instante"]))
        self.assertGreater(segunda["seq"], primera["seq"])
        # Sin nada nuevo no lee nada.
        lecturas.clear()
        tercera = guardia.racha(REPO, cumple, segunda)
        self.assertEqual((lecturas, tercera), ([], segunda))

    def test_si_la_racha_se_rompe_se_recorre_de_nuevo(self):
        self.pausar(25)
        cumple = lambda payload: '"necesita-juicio"' in payload
        previa = guardia.racha(REPO, cumple)
        self.sembrar(T0 + 26 * MIN, None)
        self.sembrar(T0 + 27 * MIN, CONFIRMACION)
        con_caché = guardia.racha(REPO, cumple, previa)
        desde_cero = guardia.racha(REPO, cumple)
        self.assertEqual(con_caché, desde_cero)
        self.assertEqual(con_caché["instante"], T0 + 27 * MIN)
        vacia = guardia.racha(REPO, lambda payload: False)
        self.assertIsNone(vacia["origen"])
        self.assertEqual(guardia.racha(REPO, cumple, vacia), desde_cero)

    def sembrar_pausa_larga(self, snapshots):
        for i in range(snapshots):
            self.sembrar(T0 + i * MIN, CONFIRMACION)
        return T0 + snapshots * MIN

    def test_una_pausa_mas_larga_que_un_tramo_conserva_la_identidad_del_ledger(self):
        # Con tramos de 5 filas la pausa de 23 snapshots obliga a leer en cinco tramos; antes de
        # partirla, el tope de filas dejaba un origen distinto del de Ledger.origen_pausa.
        self.sembrar(T0 - 5 * MIN, None)
        ahora = self.sembrar_pausa_larga(23)
        with closing(Ledger()) as ledger:
            esperado = ledger.origen_pausa(REPO)
        with patch.object(guardia, "RACHA_TRAMO", 5):
            caso, = guardia.leer(REPO, ahora, {})["casos"]
        self.assertEqual((caso["clave"], caso["desde"]), (esperado[0], T0))
        self.assertEqual(esperado[1], T0)

    def test_la_pausa_larga_guarda_su_origen_real_en_el_estado(self):
        ahora = self.sembrar_pausa_larga(23)
        rachas = {}
        with patch.object(guardia, "RACHA_TRAMO", 5):
            guardia.leer(REPO, ahora, rachas)
            self.assertEqual(rachas["pausa"]["instante"], T0)
            # Con la racha guardada la pasada siguiente no vuelve a recorrer los tramos.
            tramos = []
            real = guardia.lectura_medicion

            @contextmanager
            def contada(*args, **kwargs):
                tramos.append(1)
                with real(*args, **kwargs) as db:
                    yield db

            self.sembrar(T0 + 23 * MIN, CONFIRMACION)
            with patch.object(guardia, "lectura_medicion", contada):
                guardia.leer(REPO, ahora + MIN, rachas)
        self.assertLessEqual(len(tramos), 4)

    def test_cada_tramo_de_la_racha_va_en_su_propia_transaccion(self):
        ahora = self.sembrar_pausa_larga(23)
        abiertas, simultaneas, maximo = [], [0], [0]
        real = guardia.lectura_medicion

        @contextmanager
        def contada(*args, **kwargs):
            simultaneas[0] += 1
            maximo[0] = max(maximo[0], simultaneas[0])
            abiertas.append(1)
            try:
                with real(*args, **kwargs) as db:
                    yield db
            finally:
                simultaneas[0] -= 1

        with patch.object(guardia, "RACHA_TRAMO", 5), patch.object(guardia, "lectura_medicion", contada):
            guardia.leer(REPO, ahora, {})
        # Cinco tramos de la pausa, más la lectura del estado y la del expediente, y ninguna anidada.
        self.assertGreaterEqual(len(abiertas), 7)
        self.assertEqual(maximo[0], 1)

    def test_ninguna_consulta_de_la_pasada_recorre_todos_los_snapshots(self):
        sentencias = []

        @contextmanager
        def trazada(*args, **kwargs):
            with lectura_medicion(*args, **kwargs) as db:
                db.set_trace_callback(sentencias.append)
                yield db

        ahora = self.pausar(25)
        with patch.object(guardia, "lectura_medicion", trazada):
            self.pasar(ahora)
            self.sembrar(T0 + 25 * MIN, CONFIRMACION)
            self.pasar(ahora + MIN)
        operativas = [s for s in sentencias if "tipo='operativo'" in s]
        self.assertGreaterEqual(len(operativas), 2)
        for sentencia in operativas:
            self.assertIn("LIMIT", sentencia)

    def test_la_racha_de_la_retencion_tambien_se_guarda_en_el_estado(self):
        miembro = entrega(7, "e" * 40)
        opciones = dict(con_tren=False, relegaciones=((7, 2),),
                        entradas=(Entrada(miembro, 1.0, Retenido(Motivo.INFRAESTRUCTURA)),))
        self.respuesta = self.escalada()
        self.sembrar(T0, None, **opciones)
        self.sembrar(T0 + 24 * MIN, None, **opciones)
        self.pasar(T0 + 25 * MIN)
        self.assertEqual(sorted(self.estado_guardia()["rachas"]), ["retencion:7"])

    def test_poda_expedientes_y_jsonl_de_mas_de_catorce_dias(self):
        expedientes = self.directorio / "guardia" / "expedientes"
        expedientes.mkdir(parents=True)
        prefijo = REPO.replace("/", "__")
        viejo, reciente, ajeno = (expedientes / f"{prefijo}-viejo-1.json", expedientes / f"{prefijo}-nuevo-1.json",
                                  expedientes / "otro__repo-viejo-1.json")
        for ruta, dias in ((viejo, 15), (reciente, 1), (ajeno, 15)):
            ruta.write_text("{}")
            os.utime(ruta, (T0 - dias * 86400, T0 - dias * 86400))
        jsonl = self.directorio / "guardia" / (prefijo + ".jsonl")
        jsonl.write_text(json.dumps({"instante": T0 - 15 * 86400, "n": 1}) + "\n"
                         + json.dumps({"instante": T0 - 86400, "n": 2}) + "\n")
        with patch.object(guardia, "podar", PODAR):
            self.pasar(T0)
        self.assertEqual((viejo.exists(), reciente.exists(), ajeno.exists()), (False, True, True))
        self.assertEqual([json.loads(l)["n"] for l in jsonl.read_text().splitlines()], [2])


class RetencionTests(GuardiaBase):
    def preparar(self):
        miembro = entrega(7, "e" * 40)
        retenido = Entrada(miembro, 1.0, Retenido(Motivo.INFRAESTRUCTURA))
        opciones = self.opciones = dict(con_tren=False, entradas=(retenido,), relegaciones=((7, 2),))
        self.sembrar(T0, None, **opciones)
        self.sembrar(T0 + 24 * MIN, None, **opciones)
        return T0 + 25 * MIN

    def reanudar_7(self):
        return 0, json.dumps({"accion": "juicio", "motivo": "m", "comando": [
            "pao-tren", "juicio", "--repo", REPO, "--decision", "reanudar", "--pr", "7", "--motivo", "m"]})

    def test_retencion_sin_recibo_o_tren_verificable_no_se_libera(self):
        ahora = self.preparar()
        self.respuesta = self.escalada()
        self.pasar(ahora)
        entrada, = self.opciones["entradas"]
        for i, entradas in enumerate(((), (replace(entrada, tren="ausente", admision=Admitido()),)), 1):
            self.sembrar(ahora + i * MIN, None, entradas=entradas)
            self.pasar(ahora + i * MIN)
            episodio, = self.estado_guardia()["episodios"].values()
            self.assertEqual(episodio["carril"], "bloqueado")
            self.assertIn("sin_evidencia", episodio)

    def test_v1_retencion_desaparecida_con_propuesta_pendiente(self):
        self.codigos_juicio = [75]
        self.respuesta = self.reanudar_7()
        ahora = self.preparar()
        self.pasar(ahora)
        estado = self.estado_guardia()
        episodio, = estado["episodios"].values()
        for campo in list(episodio):
            if campo not in ("tipo", "causa", "visto", "intentos", "juicio", "resultado", "detalle"):
                del episodio[campo]
        guardia.ruta_estado(REPO).write_text(json.dumps(estado))
        entrada, = self.opciones["entradas"]
        self.sembrar(ahora + MIN, None, entradas=(replace(entrada, admision=Admitido()),))
        self.pasar(ahora + MIN)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual((episodio["resultado"], episodio["seguimiento"]), ("episodio-cambio", "resuelto"))
        self.assertEqual((len(self.juicios), len(self.lanzamientos), self.avisos), (1, 1, []))

    def test_pr_retenido_por_dos_relegaciones_pasa_al_agente_y_se_reanuda(self):
        self.respuesta = (0, json.dumps({"accion": "juicio", "motivo": "head nuevo con CI verde", "comando": [
            "pao-tren", "juicio", "--repo", REPO, "--decision", "reanudar", "--pr", "7",
            "--motivo", "head nuevo con CI verde"]}))
        caso, = self.casos(self.pasar(self.preparar()))
        self.assertEqual((caso["causa"], caso["resultado"]), ("retencion:infraestructura-reincidente",
                                                              "juicio-ejecutado"))
        self.assertEqual(self.juicios[0][:7], ["juicio", "--repo", REPO, "--decision", "reanudar", "--pr", "7"])
        self.assertNotIn("--tren", self.juicios[0])
        self.assertEqual(self.juicios[0][-1], self.plantilla(
            "reanudar", 25, "retencion:infraestructura-reincidente", "retencion:infraestructura-reincidente",
            pr=7))

    def test_dos_retenciones_a_la_vez_no_comparten_motivo(self):
        causa = "retencion:infraestructura-reincidente"
        motivos = [guardia.motivo_publico(MODELO, {"causa": causa, "regla": causa, "pr": pr}, 25, "reanudar")
                   for pr in (7, 8)]
        self.assertNotEqual(motivos[0], motivos[1])
        self.assertTrue(motivos[0].endswith("; PR 7") and motivos[1].endswith("; PR 8"))
        # Un caso sin PR (una pausa) conserva la plantilla de siempre.
        pausa = guardia.motivo_publico(MODELO, {"causa": CAUSA, "regla": REGLA, "pr": None}, 25, "absolver")
        self.assertEqual(pausa, self.plantilla("absolver", 25))

    def test_con_una_pausa_de_felix_la_guardia_no_juzga_ni_las_retenciones(self):
        # Un juicio pendiente de la guardia le bloquearía a Felix `pausa --levantar`.
        miembro = entrega(7, "e" * 40)
        opciones = dict(con_tren=False, entradas=(Entrada(miembro, 1.0, Retenido(Motivo.INFRAESTRUCTURA)),),
                        relegaciones=((7, 2),))
        self.respuesta = self.propuesta()
        for pausa in (Pausa("manual"), Pausa("etapa-1")):
            with self.subTest(pausa=pausa.motivo):
                self.setUp()
                self.sembrar(T0, pausa, **opciones)
                self.sembrar(T0 + 24 * MIN, pausa, **opciones)
                reporte = self.pasar(T0 + 25 * MIN)
                self.assertEqual(self.casos(reporte), [])
                self.assertEqual((self.lanzamientos, self.juicios, self.avisos), ([], [], []))
        # Levantada la pausa, la retención vuelve a atenderse.
        self.sembrar(T0 + 26 * MIN, None, **opciones)
        self.respuesta = (0, json.dumps({"accion": "juicio", "motivo": "m", "comando": [
            "pao-tren", "juicio", "--repo", REPO, "--decision", "reanudar", "--pr", "7", "--motivo", "m"]}))
        caso, = self.casos(self.pasar(T0 + 27 * MIN))
        self.assertEqual(caso["causa"], "retencion:infraestructura-reincidente")

    def test_un_juicio_pendiente_sobrevive_a_la_pausa_de_felix_y_escala_con_aviso_al_levantarla(self):
        self.codigos_juicio = [75]
        self.respuesta = self.reanudar_7()
        ahora = self.preparar()
        caso, = self.casos(self.pasar(ahora))
        self.assertEqual(caso["resultado"], "juicio-pendiente")
        clave, = self.estado_guardia()["episodios"]
        # Felix pausa a mano: la lectura no trae casos, pero el episodio sigue abierto.
        self.decision_ajena("p1", "pausa de Felix", "aplicada", ahora + 30)
        self.sembrar(ahora + MIN, Pausa("manual"), **self.opciones)
        self.assertEqual(self.casos(self.pasar(ahora + 2 * MIN)), [])
        episodio = self.estado_guardia()["episodios"][clave]
        self.assertEqual((episodio["resultado"], episodio.get("cerrado")), ("juicio-pendiente", None))
        self.assertEqual(self.eventos(), [])
        # La levanta: el caso vuelve con la misma clave y la propuesta guardada ya no se ejecuta.
        self.decision_ajena("l1", "levanta Felix", "aplicada", ahora + 2 * MIN + 30)
        self.sembrar(ahora + 3 * MIN, None, **self.opciones)
        caso, = self.casos(self.pasar(ahora + 4 * MIN))
        self.assertEqual((caso["clave"], caso["accion"], caso["resultado"]), (clave, "reintentar", "decision-ajena"))
        self.assertEqual((len(self.juicios), len(self.lanzamientos), len(self.avisos)), (1, 1, 1))
        self.assertTrue(self.estado_guardia()["episodios"][clave]["avisado"])

    def test_una_pausa_de_felix_entre_la_lectura_y_la_revalidacion_suspende_el_juicio(self):
        self.codigos_juicio = [75]
        self.respuesta = self.reanudar_7()
        ahora = self.preparar()
        self.pasar(ahora)
        self.sembrar(ahora + MIN, None, **self.opciones)
        real = guardia.leer
        lecturas = []

        def leer(*args, **kwargs):
            lecturas.append(1)
            lectura = real(*args, **kwargs)
            # La primera es la de la pasada; la segunda, la de revalidar, ya ve la pausa de Felix.
            return lectura if len(lecturas) == 1 else dict(lectura, casos=[], de_felix=True)

        with patch.object(guardia, "leer", leer):
            caso, = self.casos(self.pasar(ahora + 2 * MIN))
        self.assertEqual((caso["accion"], caso["resultado"]), ("reintentar", "juicio-pendiente"))
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual((episodio["resultado"], episodio.get("cerrado")), ("juicio-pendiente", None))
        self.assertEqual((self.avisos, self.eventos()), ([], []))
        # Sin la pausa, la pasada siguiente ejecuta el mismo juicio.
        self.sembrar(ahora + 3 * MIN, None, **self.opciones)
        caso, = self.casos(self.pasar(ahora + 4 * MIN))
        self.assertEqual(caso["resultado"], "juicio-ejecutado")
        self.assertEqual(len(self.lanzamientos), 1)

    def test_el_nombre_del_expediente_distingue_dos_retenciones_de_recibo_parecido(self):
        # Los primeros 16 caracteres de la clave («retencion:abcdef») son los mismos.
        rutas = {guardia.ruta_del_expediente(REPO, f"retencion:abcdef{resto}:1800000000", 1)
                 for resto in ("0123456789abcdef", "9999999999999999")}
        self.assertEqual(len(rutas), 2)
        self.assertEqual({r.parent.name for r in rutas}, {"expedientes"})

    def test_en_la_retencion_el_agente_no_puede_abortar_expulsar_ni_tocar_otro_pr(self):
        for decision, pr in (("abortar", "7"), ("reanudar", "8"), ("absolver", "7"), ("expulsar", "7")):
            with self.subTest(decision=decision, pr=pr):
                self.setUp()
                ahora = self.preparar()
                self.respuesta = (0, json.dumps({"accion": "juicio", "motivo": "m", "comando": [
                    "pao-tren", "juicio", "--repo", REPO, "--decision", decision, "--pr", pr,
                    "--motivo", "m"]}))
                self.assertEqual(self.casos(self.pasar(ahora))[0]["resultado"], "fuera-de-lista")
                self.assertEqual(self.juicios, [])

    def test_el_expediente_de_la_retencion_trae_las_admitidas_como_el_de_una_pausa(self):
        ahora = self.preparar()
        caso, = guardia.leer(REPO, ahora, {})["casos"]
        admitidas = caso["contexto"]["juicio"]["admitidas"]
        self.assertEqual([(a["decision"], a["pr"]) for a in admitidas],
                         [("absolver", 7), ("expulsar", 7), ("reanudar", 7)])
        self.assertEqual(admitidas[2]["comando"],
                         f"pao-tren juicio --repo {REPO} --decision reanudar --pr 7 --motivo '<motivo>'")
        # Y llega al archivo que lee el agente.
        self.respuesta = self.escalada()
        self.pasar(ahora)
        archivo, = (self.directorio / "guardia" / "expedientes").glob("*.json")
        self.assertEqual(len(json.loads(archivo.read_text())["juicio"]["admitidas"]), 3)

    def test_una_relegacion_no_alcanza_la_retencion(self):
        miembro = entrega(7, "e" * 40)
        opciones = dict(con_tren=False, entradas=(Entrada(miembro, 1.0, Retenido(Motivo.INFRAESTRUCTURA)),),
                        relegaciones=((7, 1),))
        self.sembrar(T0, None, **opciones)
        self.sembrar(T0 + 24 * MIN, None, **opciones)
        self.assertEqual(self.casos(self.pasar(T0 + 25 * MIN)), [])


class UnaDecisionPorPasadaTests(GuardiaBase):
    """Una decisión pendiente detiene los demás casos del repo: el tick la aplica antes de otra."""

    RETENCION = ["pao-tren", "juicio", "--repo", REPO, "--decision", "reanudar", "--pr", "7", "--motivo", "m"]

    def pausa_y_retencion(self):
        miembro = entrega(7, "e" * 40)
        retenido = Entrada(miembro, 1.0, Retenido(Motivo.INFRAESTRUCTURA))
        self.opciones = dict(entradas=(retenido,), relegaciones=((7, 2),))
        self.sembrar(T0, CONFIRMACION, **self.opciones)
        self.sembrar(T0 + 24 * MIN, CONFIRMACION, **self.opciones)
        self.respuesta = self.responder
        return T0 + 25 * MIN

    def responder(self):
        # Cada caso lleva su causa en el prompt del agente.
        if "retencion:" in " ".join(self.lanzamientos[-1][0]):
            return 0, json.dumps({"accion": "juicio", "motivo": "m", "comando": self.RETENCION})
        return self.propuesta()

    def test_tras_un_juicio_el_otro_caso_del_repo_espera_sin_agente_ni_aviso(self):
        self.estado_juicio = "pendiente"
        ahora = self.pausa_y_retencion()
        primero, segundo = self.casos(self.pasar(ahora))
        self.assertEqual((primero["resultado"], segundo["accion"]), ("juicio-ejecutado", "diferido"))
        self.assertEqual((len(self.lanzamientos), len(self.juicios), self.avisos), (1, 1, []))
        # Con la decisión aún pendiente el segundo caso sigue sin lanzarse ni contar intento.
        self.sembrar(ahora + MIN, CONFIRMACION, **self.opciones)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual((len(self.lanzamientos), len(self.juicios), self.avisos), (1, 1, []))
        self.assertEqual(sum(e.get("intentos", 0) for e in self.estado_guardia()["episodios"].values()), 1)
        # Aplicada la primera, el caso diferido se atiende en la pasada siguiente.
        self.resolver("j1", "aplicada")
        self.sembrar(ahora + 3 * MIN, CONFIRMACION, **self.opciones)
        self.pasar(ahora + 4 * MIN)
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (2, 2))
        self.assertEqual(self.avisos, [])

    def test_si_el_ledger_ya_tiene_una_decision_pendiente_no_se_lanza_al_agente(self):
        self.decision_ajena("x1", "otra mano", "aplicada", T0)
        with closing(sqlite3.connect(str(self.directorio / "ledger.sqlite3"))) as db:
            db.execute("UPDATE decisions SET estado='pendiente' WHERE id='x1'")
            db.commit()
        self.respuesta = self.propuesta()
        reporte = self.pasar(self.pausar(25))
        self.assertEqual(reporte["guardia"][0]["omitido"], "decision-pendiente")
        self.assertEqual((self.lanzamientos, self.juicios, self.avisos), ([], [], []))

    def test_si_el_cli_responde_decision_pendiente_el_episodio_sigue_abierto_sin_aviso(self):
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        # La decisión pendiente aparece entre la lectura de la guardia y el registro del juicio.
        self.decision_ajena("x1", "otra mano", "aplicada", T0)
        with closing(sqlite3.connect(str(self.directorio / "ledger.sqlite3"))) as db:
            db.execute("UPDATE decisions SET estado='pendiente' WHERE id='x1'")
            db.commit()
        real = guardia.leer
        with patch.object(guardia, "leer", lambda *a, **k: dict(real(*a, **k), decision_pendiente=False)):
            caso, = self.casos(self.pasar(ahora))
        self.assertEqual(caso["resultado"], "juicio-pendiente")
        self.assertEqual(self.avisos, [])
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual((episodio["juicio"]["intentos"], episodio.get("cerrado")), (0, None))
        self.assertEqual(self.eventos(), [])
        # Resuelta la ajena, la pasada siguiente reintenta el mismo juicio sin relanzar al agente.
        self.resolver("x1", "aplicada")
        self.sembrar(ahora + MIN, CONFIRMACION)
        caso, = self.casos(self.pasar(ahora + 2 * MIN))
        self.assertEqual((caso["accion"], caso["resultado"]), ("reintentar", "juicio-ejecutado"))
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (1, 2))
        self.assertEqual(self.juicios[0], self.juicios[1])

    def test_una_decision_ajena_descarta_la_propuesta_sin_cerrar_el_bloqueo(self):
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        # Felix registra su decisión sobre el repo entre la lectura de la guardia y su juicio.
        self.decision_ajena("x1", "otra mano", "aplicada", T0)
        with closing(sqlite3.connect(str(self.directorio / "ledger.sqlite3"))) as db:
            db.execute("UPDATE decisions SET estado='pendiente' WHERE id='x1'")
            db.commit()
        real = guardia.leer
        with patch.object(guardia, "leer", lambda *a, **k: dict(real(*a, **k), decision_pendiente=False)):
            caso, = self.casos(self.pasar(ahora))
        self.assertEqual(caso["resultado"], "juicio-pendiente")
        # El tick rechaza la de Felix y la pausa sigue igual: la propuesta guardada ya no se ejecuta.
        self.resolver("x1", "rechazada", "pausa-no-vigente")
        self.decision_ajena("y1", "otra mano más", "rechazada", ahora + 30)
        self.sembrar(ahora + MIN, CONFIRMACION)
        caso, = self.casos(self.pasar(ahora + 2 * MIN))
        self.assertEqual((caso["accion"], caso["resultado"]), ("reintentar", "decision-ajena"))
        self.assertEqual((len(self.juicios), len(self.lanzamientos), len(self.avisos)), (1, 1, 1))
        self.assertIn("después de la propuesta", self.avisos[0])
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertTrue(episodio["cerrado"])
        self.assertEqual(episodio["seguimiento"], "abierto")
        self.sembrar(ahora + 3 * MIN, CONFIRMACION)
        self.pasar(ahora + 4 * MIN)
        self.assertEqual((len(self.juicios), len(self.lanzamientos), len(self.avisos)), (1, 1, 1))


    def test_el_juicio_de_la_propia_guardia_sobre_otro_caso_no_invalida_el_pendiente(self):
        miembro = entrega(7, "e" * 40)
        opciones = dict(entradas=(Entrada(miembro, 1.0, Retenido(Motivo.INFRAESTRUCTURA)),),
                        relegaciones=((7, 2),))
        # La retención lleva 25 min; la pausa nace a los 10 y cruza su umbral en la pasada siguiente.
        self.sembrar(T0, None, **opciones)
        self.sembrar(T0 + 10 * MIN, CONFIRMACION, **opciones)
        self.sembrar(T0 + 24 * MIN, CONFIRMACION, **opciones)
        self.respuesta = self.responder
        self.codigos_juicio = [75]
        reporte = self.pasar(T0 + 25 * MIN)
        self.assertEqual([(c["tipo"], c["accion"]) for c in self.casos(reporte)],
                         [("pausa", "esperar"), ("retencion", "lanzar")])
        # El juicio de la guardia sobre la pausa queda registrado después de la propuesta pendiente.
        self.instante_juicio = T0 + 31 * MIN
        self.sembrar(T0 + 30 * MIN, CONFIRMACION, **opciones)
        pausa, retencion = self.casos(self.pasar(T0 + 31 * MIN))
        self.assertEqual((pausa["resultado"], retencion["accion"]), ("juicio-ejecutado", "diferido"))
        self.sembrar(T0 + 32 * MIN, CONFIRMACION, **opciones)
        retencion = [c for c in self.casos(self.pasar(T0 + 33 * MIN)) if c["tipo"] == "retencion"][0]
        self.assertEqual((retencion["accion"], retencion["resultado"]), ("reintentar", "juicio-ejecutado"))
        self.assertEqual((len(self.juicios), self.avisos), (3, []))


class AgenteTests(GuardiaBase):
    def argv_seco(self, **ajustes):
        if ajustes:
            self.configurar(**ajustes)
        self.respuesta = self.propuesta()
        caso, = self.casos(self.pasar(self.pausar(25), seco=True))
        return caso, caso["argv"]

    def test_argv_por_defecto_es_de_solo_lectura_y_nombra_modelo_y_playbook(self):
        caso, argv = self.argv_seco()
        self.assertEqual((caso["accion"], argv[:2]), ("lanzar", ["claude", "-p"]))
        self.assertEqual(argv[argv.index("--model") + 1], MODELO)
        permisos = argv[argv.index("--allowedTools") + 1]
        self.assertNotIn("juicio", permisos)
        self.assertNotIn("Write", permisos)
        self.assertIn(f"Bash(git -C {self.raiz} log *)", permisos)
        self.assertIn(str(guardia.PLAYBOOK), permisos)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(caso["permitidas"], ["absolver", "expulsar"])

    def test_agente_sin_configuracion_del_usuario_con_tope_de_gasto_y_sin_escrituras(self):
        _, argv = self.argv_seco()
        self.assertIn("--safe-mode", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project")
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "1.5")
        permisos = argv[argv.index("--allowedTools") + 1]
        self.assertNotIn("pao-tren panel", permisos)
        self.assertIn("Bash(pao-tren pausas *)", permisos)
        self.assertIn(f"Bash(pao-tren estado --repo {REPO})", permisos)

    def ajustes_usuario(self, contenido, carpeta=None):
        carpeta = carpeta or self.raiz / ".claude"
        carpeta.mkdir(parents=True, exist_ok=True)
        (carpeta / "settings.json").write_text(contenido if isinstance(contenido, str) else json.dumps(contenido))

    def test_agente_lleva_solo_la_ruta_de_autenticacion_del_usuario(self):
        # Con `--setting-sources project` el CLI no ve apiKeyHelper ni ANTHROPIC_BASE_URL y sale con 1
        # («Not logged in») sin llegar a la API (SEN-9722). Viaja esa ruta y nada más.
        self.ajustes_usuario({
            "apiKeyHelper": "ayudante key", "model": "opus", "hooks": {"Stop": []},
            "permissions": {"allow": ["Bash(*)"], "additionalDirectories": ["/"]},
            "env": {"ANTHROPIC_BASE_URL": "http://proxy.invalid:1", "ANTHROPIC_API_KEY": "SECRETO",
                    "OTRA": "PRIVADO"}})
        with patch.dict(os.environ):
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
            _, argv = self.argv_seco()
        self.assertEqual(argv.count("--settings"), 1)
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]),
                         {"apiKeyHelper": "ayudante key", "env": {"ANTHROPIC_BASE_URL": "http://proxy.invalid:1"}})
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project")
        self.assertIn("--safe-mode", argv)
        self.assertNotRegex(" ".join(argv), "SECRETO|PRIVADO|Bash\\(\\*\\)|opus|Stop")

    def test_sin_ruta_de_autenticacion_legible_no_agrega_ajustes(self):
        # Cada subcaso tumba una guarda: el anidamiento sin RecursionError, el blanco sin strip y el
        # número sin isinstance lanzarían o pasarían `--settings`.
        for contenido in (None, "{", "[]", {"apiKeyHelper": 7, "env": "x"}, {"apiKeyHelper": " ", "env": {}},
                          {"env": {"ANTHROPIC_BASE_URL": ""}}, {"permissions": {"allow": ["Bash(*)"]}},
                          "[" * 200000 + "]" * 200000, {"env": {"ANTHROPIC_BASE_URL": " "}},
                          {"env": {"ANTHROPIC_BASE_URL": 7}}):
            with self.subTest(contenido=contenido[:20] if isinstance(contenido, str) else contenido), \
                    patch.dict(os.environ):
                os.environ.pop("CLAUDE_CONFIG_DIR", None)
                if contenido is not None:
                    self.ajustes_usuario(contenido)
                _, argv = self.argv_seco()
                self.assertNotIn("--settings", argv)
                self.assertNotIn("Bash(*)", " ".join(argv))

    def test_ruta_de_autenticacion_respeta_claude_config_dir(self):
        otra = self.raiz / "otra-config"
        self.ajustes_usuario({"apiKeyHelper": "de-home"})
        self.ajustes_usuario({"env": {"ANTHROPIC_BASE_URL": "http://otra.invalid"}}, otra)
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(otra)):
            self.assertEqual(guardia.autenticacion(), {"env": {"ANTHROPIC_BASE_URL": "http://otra.invalid"}})

    def test_fallos_de_autenticacion_son_distinguibles(self):
        for mensaje, esperado in (("Not logged in · Please run /login", "not logged in"),
                                  ("Authentication required · Sign in again to continue", "authentication required"),
                                  ("OAuth token has expired", "oauth token has expired"),
                                  ("OAuth token revoked · Please run /login", "oauth token revoked"),
                                  ("apiKeyHelper failed: PRIVADO", "apikeyhelper"),
                                  ("Unable to connect to API (PRIVADO)", "unable to connect to api")):
            with self.subTest(mensaje=mensaje):
                salida = json.dumps({"type": "result", "is_error": True, "result": mensaje})
                datos = guardia.indicadores(guardia.ResultadoAgente("proceso", 1, salida))
                self.assertEqual((datos["error_cli"], datos["diagnostico_cli"]), (esperado, esperado))

    def test_el_agente_no_puede_correr_lecturas_largas(self):
        # `estado --juicio` calcula la pausa vigente recorriendo todos sus snapshots en una sola
        # transacción (el expediente ya trae el juicio) y `latencia` mantiene abierta una sobre todo
        # el historial del repo, sin cota inferior, mientras calcula.
        _, argv = self.argv_seco()
        reglas = argv[argv.index("--allowedTools") + 1].split(",")
        self.assertNotIn("--juicio", " ".join(reglas))
        self.assertNotIn("latencia", " ".join(reglas))
        self.assertEqual([r for r in reglas if r.startswith("Bash(pao-tren estado")],
                         [f"Bash(pao-tren estado --repo {REPO})"])
        bloqueadas = argv[argv.index("--disallowedTools") + 1]
        self.assertIn("--no-index", bloqueadas)
        self.assertIn("--output", bloqueadas)

    def test_ninguna_regla_permitida_nombra_sqlite3(self):
        # `sqlite3 -nonce k <base> ".nonce k" ".shell …"` levanta `-safe` y corre cualquier comando.
        _, argv = self.argv_seco()
        permisos = argv[argv.index("--allowedTools") + 1]
        self.assertNotIn("sqlite3", permisos)
        configuracion = {"git": str(self.raiz), "checkout_operador": str(self.raiz / "operador")}
        directo = guardia.agente_defecto(configuracion, guardia.ajustes(configuracion))
        self.assertNotIn("sqlite3", directo[directo.index("--allowedTools") + 1])

    def test_tail_lleva_un_numero_fijo_de_lineas_sin_asterisco_antes_del_resto(self):
        _, argv = self.argv_seco()
        reglas = argv[argv.index("--allowedTools") + 1].split(",")
        colas = [r for r in reglas if r.startswith("Bash(tail")]
        self.assertEqual(len(colas), 2)
        for regla in colas:
            self.assertRegex(regla, r"^Bash\(tail -n 200 /[^*]*/\*\)$")

    def test_presupuesto_por_lanzamiento_es_configurable(self):
        _, argv = self.argv_seco(presupuesto_usd=3)
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "3")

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
                         f"assert sys.argv[2] == {CAUSA!r} and json.loads(texto)['minutos'] == 25\n"
                         "print(json.dumps({'accion': 'escalar', 'motivo': 'vi ' + sys.argv[2]"
                         " + ' ' + str(json.loads(texto)['minutos'])}))\n")
        self.configurar(agente=[sys.executable, str(guion), "{expediente}", "{causa}"])
        ahora = self.pausar(25)
        reporte = guardia.pasada(ahora=ahora, notificar=self.notificar, juicio=self.juicio)
        caso, = self.casos(reporte)
        self.assertEqual(caso["resultado"], "escalo")
        self.assertNotIn("vi necesita-juicio", self.avisos[0])

    def test_salida_uno_con_diagnostico_privado_y_canales_grandes(self):
        self.configurar(agente=[sys.executable, "-c",
            "import sys; sys.stderr.buffer.write(b'permission denied PRIVADO\\xff' + b'a'*2000000); "
            "sys.stdout.buffer.write(b'PRIVADO'*300000); sys.exit(1)"])
        ahora = self.pausar(25)
        for instante in (ahora, ahora + MIN):
            self.sembrar(instante, CONFIRMACION)
            reporte = guardia.pasada(ahora=instante, notificar=self.notificar, juicio=self.juicio)
            self.assertEqual(self.casos(reporte)[0]["resultado"], "salida-agente")
        for _, evento in self.eventos():
            self.assertEqual((evento["codigo"], evento["fase"]), (1, "proceso"))
            self.assertNotIn("stderr", evento)
        linea = self.registro_local()[0]
        self.assertEqual(linea["stderr"], "permission denied")
        self.assertTrue(linea["stderr_truncado"] and linea["stdout_truncado"])
        self.assertIn("salió con 1", self.avisos[0])
        self.assertIn("revisa", self.avisos[0])
        self.assertEqual(self.juicios, [])
        self.assertNotIn("PRIVADO", str((reporte, self.avisos, self.eventos(), self.registro_local(),
                                         self.estado_guardia())))
        for ruta in (self.directorio / "guardia/expedientes").glob("*.json"):
            self.assertNotIn("PRIVADO", ruta.read_text())

    def test_error_del_cli_solo_en_evidencia_privada(self):
        for error, esperado in ((True, "authentication failed"), (False, None)):
            with self.subTest(error=error):
                self.setUp()
                salida = json.dumps({"type": "result", "is_error": error,
                                     "result": "Authentication failed PRIVADO"})
                self.configurar(agente=[sys.executable, "-c", f"print({salida!r}); raise SystemExit(1)"])
                reporte = guardia.pasada(ahora=self.pausar(25), notificar=self.notificar, juicio=self.juicio)
                linea, = self.registro_local()
                self.assertEqual(linea["stderr"], "")
                self.assertEqual(linea.get("error_cli"), esperado)
                evento = self.eventos()[0][1]
                self.assertEqual((evento["resultado"], evento["fase"], evento["codigo"], evento["reintento"]),
                                 ("salida-agente", "proceso", 1, True))
                self.assertNotIn("error_cli", str((reporte, evento, self.avisos)))
                self.assertNotIn("PRIVADO", str((reporte, evento, linea, self.estado_guardia())))
                self.assertEqual(self.juicios, [])

    def test_recorte_result_privado(self):
        salida = json.dumps({"is_error": True, "result": "quota exceeded " + "x"*8192 + " PRIVADO rate limit"})
        self.respuesta = guardia.ResultadoAgente("proceso", 1, salida)
        reporte = self.pasar(self.pausar(25))
        linea, = self.registro_local()
        self.assertEqual(linea["diagnostico_cli"], "indeterminado")
        self.assertTrue(linea["result_truncado"])
        self.assertNotIn("result_truncado", str((self.eventos(), reporte, self.avisos)))
        self.assertNotIn("PRIVADO", str((linea, self.estado_guardia(), self.eventos(), reporte)))

    def test_aviso_no_oculta_error_cli(self):
        salida = json.dumps({"is_error": True, "result": "unknown option PRIVADO"})
        self.respuesta = guardia.ResultadoAgente("proceso", 1, salida, "no clasificado")
        reporte = self.pasar(self.pausar(25))
        linea, = self.registro_local()
        self.assertEqual(linea.get("error_cli"), "unknown option")
        self.assertEqual(linea["stderr"], "no clasificado")
        self.assertNotIn("unknown option", str((reporte, self.eventos(), self.avisos)))
        self.assertNotIn("PRIVADO", str((linea, self.estado_guardia())))

    def test_salida_inmediata_uno_no_presupone_fase_interna(self):
        resultado = guardia.lanzar_agente(
            [sys.executable, "-c", "import sys; sys.stderr.write('PRIVADO'); sys.exit(1)"], 5, self.raiz)
        self.assertEqual((resultado.codigo, resultado.fase, resultado.stderr), (1, "proceso", "no clasificado"))

    def test_ejecutable_ausente(self):
        self.configurar(agente=[str(self.raiz / "ausente")])
        guardia.pasada(ahora=self.pausar(25), notificar=self.notificar, juicio=self.juicio)
        evento = self.eventos()[0][1]
        self.assertEqual((evento["resultado"], evento["fase"]), ("lanzamiento-agente", "lanzamiento"))
        self.assertTrue(evento["reintento"])
        self.assertIsNone(evento["codigo"])

    def test_stdout_invalido_o_truncado_no_autoriza_ni_con_propuesta(self):
        for ruido in ("b'\\xff'", "b'x'*2000000"):
            self.setUp()
            self.configurar(agente=[sys.executable, "-c",
                f"import sys; sys.stdout.buffer.write({ruido} + b'\\n' + {self.propuesta()[1].encode()!r})"])
            reporte = guardia.pasada(ahora=self.pausar(25), notificar=self.notificar, juicio=self.juicio)
            self.assertEqual(self.casos(reporte)[0]["resultado"], "respuesta-invalida")
            self.assertEqual(self.juicios, [])

    def test_compatibilidad_con_error_historico(self):
        self.assertTrue(guardia.reintentable({"resultado": "error-agente", "intentos": 1}))
        self.assertFalse(guardia.reintentable({"resultado": "error-agente", "intentos": 1,
                                              "detalle": "pasó del plazo de 900 s"}))

    def test_lanzar_agente_mata_el_grupo_al_vencer_el_plazo(self):
        inicio = time.monotonic()
        guion = ("import os, time, fcntl; f = open('grupo', 'w'); "
                 "fcntl.flock(f, fcntl.LOCK_EX); os.fork(); time.sleep(30)")
        resultado = guardia.lanzar_agente([sys.executable, "-c", guion], 1, self.raiz)
        with (self.raiz / "grupo").open() as archivo:
            for _ in range(100):
                try:
                    fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.01)
            else:
                self.fail("el hijo conserva el candado")
        self.assertIsNone(resultado.codigo)
        self.assertEqual(resultado.fase, "plazo")
        self.assertLess(time.monotonic() - inicio, 10)

    def test_lanzar_agente_devuelve_codigo_y_salida(self):
        resultado = guardia.lanzar_agente(
            [sys.executable, "-c", "print('hola'); raise SystemExit(4)"], 10, self.raiz)
        self.assertEqual((resultado.codigo, resultado.salida), (4, "hola\n"))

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
                resultado[llave.group(1)] = (bloque, tuple(p.strip() for p in permitidas.group(1).split(",")))
        return resultado

    def test_playbook_y_permitidas_dicen_lo_mismo(self):
        self.assertEqual({k: v[1] for k, v in self.secciones().items()}, dict(guardia.PERMITIDAS))

    def test_cada_decision_permitida_cita_un_juicio_real_con_fecha_y_decision(self):
        for llave, (bloque, decisiones) in self.secciones().items():
            self.assertNotIn("Sin precedente", bloque, llave)
            for decision in decisiones:
                self.assertRegex(bloque, r"2026-11-\d\d: «[^»]{20,}»\. " + decision + r"\.",
                                 f"{llave}: falta un precedente de {decision}")

    def test_la_prueba_de_precedentes_rechaza_una_cita_que_no_es_un_juicio(self):
        falso = "Sin precedente en el ledger al 2026-11-30.\n"
        self.assertNotRegex(falso, r"2026-11-\d\d: «[^»]{20,}»\. absolver\.")

    def test_sin_precedente_real_no_se_delega(self):
        for llave in ("candidato-no-corresponde", "escritor-externo", "certificado-sin-base"):
            self.assertEqual(guardia.permitidas(llave), (), llave)
            self.assertNotIn(llave, self.secciones())
        self.assertNotIn("expulsar", guardia.permitidas("necesita-juicio:presupuesto-agotado:u"))
        self.assertEqual(guardia.permitidas("retencion:infraestructura-reincidente"), ("reanudar",))

    def test_causas_con_regla_o_sin_precedente_no_delegan(self):
        for llave in ("necesita-juicio:verde-incoherente", "necesita-juicio:suite-incompleta",
                      "necesita-juicio:intermitente-reincidente:" + UNIDAD,
                      "infraestructura:tres-reanudaciones-agotadas",
                      "infraestructura:pre-aterrizaje:gancho-pausar",
                      "infraestructura:pre-aterrizaje:gancho-error",
                      "infraestructura:checkout-operador:checkout-ocupado",
                      "infraestructura:checkout-operador:registro-bloqueado",
                      "infraestructura:checkout-operador:recreacion-reincidente", "conflicto-en-cadena",
                      "manual", "etapa-1", "rama-tren-ocupada", "promocion-rechazada"):
            self.assertEqual(guardia.permitidas(llave), (), llave)

    def test_el_prefijo_mas_largo_gana(self):
        self.assertEqual(guardia.permitidas("necesita-juicio:confirmacion-candidato:" + UNIDAD),
                         ("absolver", "expulsar"))
        self.assertEqual(guardia.permitidas("necesita-juicio:confirmacion-base:" + UNIDAD), ("absolver",))
        self.assertEqual(guardia.permitidas("necesita-juicio:caso-no-ejecutado:" + UNIDAD), ())
        self.assertEqual(guardia.permitidas("infraestructura:checkout-operador:git-del-operador"), ("reanudar",))

    def test_playbook_y_readme_documentan_el_freno_el_tope_y_el_limite_del_permiso(self):
        playbook = guardia.PLAYBOOK.read_text(encoding="utf-8")
        readme = (guardia.PLAYBOOK.parent / "README.md").read_text(encoding="utf-8")
        self.assertIn("Freno de bucle", playbook)
        self.assertIn("No uses `pao-tren panel`", playbook)
        self.assertIn("`pao-tren estado --repo R` y `pao-tren pausas`", playbook)
        self.assertNotIn("latencia", playbook)
        self.assertNotIn("sqlite3 -readonly", playbook + readme)
        for texto in ("**Freno de bucle.**", "dontAsk", "no acotan nada", "--safe-mode", "presupuesto_usd"):
            self.assertIn(texto, readme)


class SeguimientoTests(GuardiaBase):
    def iniciar(self, **opciones):
        self.respuesta = self.escalada()
        ahora = self.pausar(25, **opciones)
        caso, = self.casos(self.pasar(ahora))
        self.identidad = caso["clave"]
        return ahora

    def episodio(self):
        return self.estado_guardia()["episodios"][self.identidad]

    def test_reserva_y_confirmacion_cruzan_medianoche(self):
        self.respuesta = self.escalada()
        ahora = self.pausar(25)
        self.tarda = 420

        def entregar(texto):
            self.avisos.append(texto)
            self.mono += 9

        self.notificar = entregar
        with patch.object(guardia, "dia_de", side_effect=lambda t: "hoy" if t < ahora + 425 else "mañana"):
            self.pasar(lambda: ahora + self.mono)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual(episodio["detectado"], ahora)
        for dato in (episodio, self.registro_local()[0], self.eventos()[0][1]):
            self.assertEqual(dato["reservado_en"], ahora + 420)
            self.assertEqual(dato["avisado_en"], ahora + 429)
        self.assertEqual(self.registro_local()[0]["instante"], ahora + 429)

    def test_tick_recuperado_cancela_aviso_fallido(self):
        self.sembrar(T0, None)
        self.aviso_falla = True
        self.pasar(T0 + 960)
        self.aviso_falla = False
        self.sembrar(T0 + 1020, None)
        self.pasar(T0 + 1020)
        self.pasar(T0 + 1080)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual(episodio["seguimiento"], "resuelto")
        self.assertEqual(self.avisos, [])
        self.assertNotIn("registro_aviso", episodio)

    def test_expulsion_con_lote_de_otro_head_del_mismo_pr(self):
        vieja = replace(estado_tren().entradas[0], admision=Retenido(Motivo.INFRAESTRUCTURA))
        lote = Tren("anterior", (vieja.entrega.recibo,), Terminal("RELEGADO"))
        estado = Estado(REPO, (vieja,), trenes=(lote,), relegaciones_sin_atribucion=((1, 2),))
        nueva = replace(vieja.entrega, head="d" * 40)
        obs = observacion(1, T0)
        obs = replace(obs, prs=(replace(obs.prs[0], head=nueva.head),))
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(estado, (), T0 - MIN)
            ledger.entregar(nueva, T0)
            estado, efectos = paso(ledger.estado(REPO, operativo=True), obs)
            ledger.guardar_paso(estado, efectos, T0)
            self.pasar(T0)
            decision = Decision("id", REPO, None, "expulsar", 1, "revisado", T0 + MIN, "", None)
            ledger.registrar_decision(decision)
            final, efectos = paso(estado, replace(obs, ahora=T0 + MIN, decision=decision, pausa_id=""))
            ledger.guardar_paso(final, efectos, T0 + MIN)
        self.pasar(T0 + MIN)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual(episodio["recibos"], {nueva.recibo: 1})
        self.assertEqual(episodio["seguimiento"], "resuelto")
        self.assertFalse(guardia.vinculos_completos(episodio, replace(final, entradas=final.entradas[-1:])))
        activa = replace(final.entradas[-1], terminal=None, admision=Admitido())
        self.assertFalse(guardia.vinculos_completos(episodio, replace(final, entradas=(vieja, activa))))

    def test_relegacion_registra_rechazados_incluso_sin_pendientes(self):
        for n in (1, 2):
            with self.subTest(n=n):
                self.setUp()
                entradas = tuple(replace(e, tren="lote-1", admision=Admitido()) for e in estado_tren(n).entradas)
                recibos = tuple(e.entrega.recibo for e in entradas)
                pausa = Pausa("infraestructura", detalle="lanzador-rechazo")
                ahora = self.pausar(65, pausa, entradas=entradas, recibos=recibos)
                self.pasar(ahora)
                obs = observacion(n, ahora + MIN)
                prs = (replace(obs.prs[0], head="e" * 40),) + obs.prs[1:]
                with closing(Ledger()) as ledger:
                    final, efectos = paso(ledger.estado(REPO, operativo=True), replace(obs, base=CANDIDATO.B, prs=prs))
                    ledger.guardar_paso(final, efectos, ahora + MIN)
                self.pasar(ahora + MIN)
                episodio, = self.estado_guardia()["episodios"].values()
                self.assertEqual(episodio["seguimiento"], "resuelto" if n == 1 else "relegado")
                retorno = episodio["retorno"]
                self.assertIn(recibos[0], retorno["terminales"])
                self.assertEqual(retorno["terminales"][recibos[0]]["resultado"], Motivo.HEAD.value)
                self.assertEqual(retorno["pendientes"], list(recibos[1:]))

    def test_tick_v1_sin_racha_exige_foto_posterior(self):
        for atrasada in (False, True):
            with self.subTest(atrasada=atrasada):
                self.setUp()
                self.migrar_tick(atrasada)

    def migrar_tick(self, atrasada):
        self.sembrar(T0, None)
        self.pasar(T0 + 960)
        estado = self.estado_guardia()
        self.identidad, = estado["episodios"]
        estado["episodios"][self.identidad] = dict(tipo="tick", causa="tick-parado", visto=T0 + 960,
                                                   avisado=True, cerrado=True, resultado="aviso-directo")
        guardia.ruta_estado(REPO).write_text(json.dumps(estado))
        # Una foto atrasada puede parecer viva al sondear y seguir siendo anterior al aviso.
        if atrasada:
            self.sembrar(T0 + 300, None)
            self.pasar(T0 + 1020)
            self.assertEqual(self.episodio()["seguimiento"], "abierto")
        self.sembrar(T0 + 1080, None)
        self.pasar(T0 + 1080)
        self.assertEqual(self.episodio()["seguimiento"], "resuelto")
        self.assertEqual(len(self.avisos), 1)

    def test_tick_v1_largo_conserva_la_ultima_parada_tras_reiniciar(self):
        for intermedia in (False, True):
            with self.subTest(intermedia=intermedia):
                self.setUp()
                self.sembrar(T0, None)
                inicio = T0 + 10860
                with self.candado_del_tick():
                    self.pasar(inicio)
                    estado = self.estado_guardia()
                    self.identidad, = estado["episodios"]
                    estado["episodios"][self.identidad] = dict(
                        tipo="tick", causa="tick-atorado", visto=inicio, avisado=True,
                        cerrado=True, resultado="aviso-directo")
                    guardia.ruta_estado(REPO).write_text(json.dumps(estado))
                    limite = inicio
                    if intermedia:
                        limite += 300
                        self.pasar(limite)
                for foto in sorted({inicio - 60, inicio, limite}):
                    self.sembrar(foto, None)
                    self.pasar(limite + 300)
                    e = self.episodio()
                    self.assertEqual((e["seguimiento"], e["detectado"]), ("abierto", inicio))
                    self.assertNotIn("liberado_en", e)
                self.sembrar(limite + 1, None)
                self.pasar(limite + 360)
                self.assertEqual(self.episodio()["liberado_en"], limite + 1)
                self.assertEqual(len(self.avisos), 1)

    def test_v1_verificacion_posterior_a_visto(self):
        for resultado, demora in (("juicio-rechazado-por-tick", 300), ("juicio-sin-aplicar", 1200),
                                  ("juicio-sin-registro", 1200)):
            for modo in ("normal", "solo-entrega", "ambiguo", "truncado", "ajenos",
                         "ambos", "ledger", "local", "discordantes", "ausente"):
                with self.subTest(resultado=resultado, modo=modo):
                    self.setUp()
                    inicio = self.iniciar()
                    entrega = inicio + demora
                    estado = self.estado_guardia()
                    incompleta = modo in ("ambos", "ledger", "local", "discordantes", "ausente")
                    estado["ultima_pasada"] = inicio if incompleta else entrega
                    juicio = {"lanzado": inicio}
                    if resultado != "juicio-sin-registro" or modo not in ("local", "ledger"):
                        juicio["en"] = inicio
                    estado["episodios"][self.identidad] = dict(
                        tipo="pausa", causa=CAUSA, visto=inicio, resultado=resultado,
                        juicio=juicio, avisado=True, cerrado=True)
                    ruta = guardia.ruta_estado(REPO)
                    ruta.write_text(json.dumps(estado))
                    with closing(Ledger()) as ledger, ledger.transaccion():
                        ledger.db.execute("UPDATE event_rows SET repo=? WHERE tipo='guardia-escalo'", (REPO2,))
                    accion = dict(clave=self.identidad, causa=CAUSA, tipo="guardia-actuo",
                                  resultado="juicio-ejecutado", instante=inicio)
                    minutos = demora // 60 if "en" in juicio else 0
                    aviso = dict(accion, tipo="guardia-escalo", resultado=resultado, avisado=True,
                                 instante=entrega, minutos=minutos, modelo=None, duracion_s=0.0,
                                 en_ledger=modo != "local")
                    filas = [] if modo == "solo-entrega" or "en" not in juicio else [accion]
                    if modo in ("ambos", "ledger", "discordantes"):
                        payload = {k: v for k, v in aviso.items() if k not in ("tipo", "instante", "en_ledger")}
                        self.assertTrue(guardia.anotar(REPO, "guardia-escalo", payload, entrega))
                    if modo not in ("ajenos", "ledger", "ausente"):
                        filas.append(aviso)
                    if modo == "ambiguo":
                        filas.append(dict(aviso, instante=entrega - 1, minutos=max(0, minutos - 1)))
                    if modo == "discordantes":
                        filas.append(dict(aviso, instante=entrega + 1))
                    if incompleta and demora == 1200:
                        filas.append(dict(aviso, instante=inicio + 900, minutos=15 if minutos else 0))
                    filas.append(dict(accion, tipo="guardia-escalo", resultado=resultado,
                                      avisado=True, instante=entrega + 1))
                    filas.extend([dict(aviso, repo=REPO2), dict(aviso, clave="otra"),
                                  dict(aviso, causa="otra"), dict(aviso, resultado="otro"),
                                  dict(aviso, instante=T0 - 1), dict(aviso, instante=inicio - 1, minutos=0),
                                  dict(aviso, instante=entrega + 1, minutos=minutos + 1),
                                  dict(aviso, instante=entrega + 361, minutos=minutos + 6 if minutos else 0),
                                  dict(aviso, instante=entrega + 2, avisado=False)])
                    ruta.with_suffix(".jsonl").write_text(
                        '{"truncado":' if modo in ("truncado", "ledger") else
                        "".join(json.dumps(f) + "\n" for f in filas))
                    self.sembrar(entrega, CONFIRMACION)
                    historial = []
                    for ahora in (entrega + 300, entrega + 360):
                        self.pasar(ahora)
                        e = self.episodio()
                        confirmada = modo in ("normal", "solo-entrega", "ambos", "ledger", "local")
                        detectada = "en" in juicio and modo in ("normal", "ajenos", "ambos", "local", "ausente")
                        self.assertEqual(e.get("avisado_en"), entrega if confirmada else None)
                        self.assertEqual(e["detectado"], inicio if detectada else None)
                        self.assertEqual((e["aviso"], len(self.avisos)), ("entregado", 1))
                        historial.append((e["detectado"], e["avance"], e["proxima"], e.get("avisado_en")))
                    self.assertEqual(historial[0], historial[1])

    def test_v1_recupera_fechas_sin_usar_la_ultima_consulta(self):
        for modo in ("ambos", "ledger", "local", "ausente", "ambiguo"):
            with self.subTest(modo=modo):
                self.setUp()
                ahora = self.iniciar()
                tarde = ahora + 14 * 3600
                estado = self.estado_guardia()
                estado["episodios"][self.identidad] = dict(tipo="pausa", causa=CAUSA, resultado="escalo",
                                                           visto=tarde, cerrado=True, avisado=True)
                ruta = guardia.ruta_estado(REPO)
                ruta.write_text(json.dumps(estado))
                registro, = self.registro_local()
                if modo in ("local", "ausente"):
                    with closing(Ledger()) as ledger, ledger.transaccion():
                        ledger.db.execute("UPDATE event_rows SET repo=? WHERE tipo='guardia-escalo'", (REPO2,))
                if modo in ("ledger", "ausente"):
                    ruta.with_suffix(".jsonl").write_text('{"truncado":')
                if modo == "ambiguo":
                    with ruta.with_suffix(".jsonl").open("a") as archivo:
                        archivo.write(json.dumps(dict(registro, instante=ahora + MIN)) + "\n")
                self.sembrar(tarde, CONFIRMACION)
                for instante in (tarde, tarde + MIN):
                    self.pasar(instante)
                    e = self.episodio()
                    fecha = None if modo in ("ausente", "ambiguo") else ahora
                    self.assertEqual((e["detectado"], e["avance"], e["proxima"]),
                                     (fecha, fecha, fecha and fecha + 300))
                    self.assertEqual(e.get("avisado_en"), fecha)
                    self.assertEqual(len(self.avisos), 1)

    def test_catorce_horas_con_aviso_y_recuperacion(self):
        ahora = self.iniciar()
        antes = self.episodio()
        self.assertEqual(antes["avisado_en"], ahora)
        self.assertEqual(antes["desde"], T0)
        self.assertTrue(antes["cerrado"])
        self.assertEqual(antes["seguimiento"], "abierto")
        self.assertEqual(antes["proxima"], ahora + 300)
        tarde = ahora + 14 * 3600
        self.sembrar(tarde, CONFIRMACION)
        self.pasar(tarde)
        self.pasar(tarde + MIN)
        despues = self.episodio()
        for campo in ("detectado", "avance", "proxima", "avisado_en"):
            self.assertEqual(antes[campo], despues[campo])
        self.assertGreater(despues["observacion"]["seq"], antes["observacion"]["seq"])
        self.assertEqual((len(self.avisos), len(self.eventos()), len(self.lanzamientos)), (1, 1, 1))
        self.sembrar(tarde + 2 * MIN, None)
        self.pasar(tarde + 2 * MIN)
        self.assertEqual(self.episodio()["seguimiento"], "resuelto")
        self.assertEqual(self.episodio()["avance"], tarde + 2 * MIN)
        self.assertEqual(self.episodio()["avisado_en"], ahora)

    def test_v1_atendido_recupera_seguimiento_sin_repetir(self):
        ahora = self.iniciar()
        estado = self.estado_guardia()
        estado["episodios"][self.identidad] = dict(tipo="pausa", causa=CAUSA, resultado="escalo",
                                                   visto=ahora, cerrado=True, avisado=True, intentos=1)
        guardia.ruta_estado(REPO).write_text(json.dumps(estado))
        self.pasar(ahora + MIN)
        self.assertEqual(self.episodio()["seguimiento"], "abierto")
        self.assertEqual(self.episodio()["aviso"], "entregado")
        self.assertEqual(self.episodio()["desde"], T0)
        self.assertEqual((len(self.avisos), len(self.lanzamientos)), (1, 1))

    def test_interrupcion_despues_del_envio(self):
        def corte(texto):
            self.avisos.append(texto)
            raise SystemExit
        self.notificar = corte
        self.respuesta = self.escalada()
        ahora = self.pausar(25)
        with self.assertRaises(SystemExit):
            self.pasar(ahora)
        self.pasar(ahora + MIN)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual(episodio["aviso"], "incierto")
        self.assertNotIn("avisado_en", episodio)
        self.assertNotIn("avisado_en", self.registro_local()[-1])
        self.assertTrue(episodio["cerrado"])
        self.assertEqual(episodio["seguimiento"], "abierto")
        self.assertEqual(len(self.avisos), 1)

    def test_no_cierra_por_filtro_pausa_manual_reposo_o_tick_antiguo(self):
        ahora = self.iniciar()
        real = guardia.leer
        self.sembrar(ahora + MIN, CONFIRMACION)
        with patch.object(guardia, "leer", lambda *a, **k: dict(real(*a, **k), casos=[])):
            self.pasar(ahora + MIN)
        self.assertEqual(self.episodio()["seguimiento"], "abierto")
        tarde = ahora + 16 * 86400
        self.sembrar(tarde, Pausa("manual"))
        self.pasar(tarde)
        self.pasar(tarde + MIN)
        self.pasar(tarde + 20 * MIN)
        self.pasar(tarde + 21 * MIN)
        self.assertEqual(self.episodio()["seguimiento"], "abierto")

    def test_relegacion_y_reingreso_en_la_misma_base_por_recibo(self):
        entrada = Entrada(entrega(), T0, Admitido(), tren="lote-1")
        recibos = (entrada.entrega.recibo,)
        ahora = self.iniciar(entradas=(entrada,), recibos=recibos)
        base = CANDIDATO.B
        detalle = dict(tren="lote-1", B=base, C=CANDIDATO.C, motivo=CONFIRMACION.detalle, prs=[5])
        efecto = Efecto("apartar", "lote-relegado", ("lote-1", json.dumps(detalle)))
        aparte = replace(entrada, tren=None, relegada_en_base=base)
        viejo = Tren("lote-1", recibos, Terminal("RELEGADO"))
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(Estado(REPO, entradas=(aparte,), trenes=(viejo,)), (efecto,), ahora + MIN)
        self.pasar(ahora + MIN)
        episodio = self.episodio()
        self.assertEqual(episodio["carril"], "libre")
        self.assertTrue(episodio["cerrado"])
        self.assertEqual(episodio["seguimiento"], "relegado")
        self.assertEqual(episodio["retorno"]["pendientes"], list(recibos))
        self.assertIn("solo", episodio["retorno"]["condicion"])
        otra = replace(entrada, entrega=entrega(head="e" * 40), tren="otro")
        ajeno = Tren("otro", (otra.entrega.recibo,), Corriendo(CANDIDATO, ""))
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(Estado(REPO, entradas=(aparte, otra), trenes=(viejo, ajeno)), (), ahora + 90)
        self.pasar(ahora + 90)
        self.assertEqual(self.episodio()["retorno"]["pendientes"], list(recibos))
        self.assertEqual(self.episodio()["avance"], ahora + MIN)
        nuevo = Tren("lote-2", recibos, Corriendo(CANDIDATO, ""))
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(Estado(REPO, entradas=(replace(entrada, tren=nuevo.id),),
                                       trenes=(viejo, nuevo)), (), ahora + 2 * MIN)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(self.episodio()["seguimiento"], "resuelto")
        regreso = self.episodio()["retorno"]["regresos"][recibos[0]]
        self.assertEqual((regreso["tren"], regreso["B"]), (nuevo.id, base))

    def test_pausa_identica_nueva_ignora_evento_tardio_y_seco_no_escribe(self):
        ahora = self.iniciar()
        self.sembrar(ahora + MIN, None)
        self.sembrar(ahora + 2 * MIN, CONFIRMACION)
        ruta = guardia.ruta_estado(REPO)
        antes = ruta.read_bytes()
        self.pasar(ahora + 2 * MIN, seco=True)
        self.assertEqual(ruta.read_bytes(), antes)
        nuevo, = self.casos(self.pasar(ahora + 2 * MIN))
        self.assertNotEqual(nuevo["clave"], self.identidad)
        self.assertEqual(self.episodio()["seguimiento"], "resuelto")
        with closing(Ledger()) as ledger, ledger.transaccion():
            ledger.evento(REPO, "lote-relegado", ahora, dict(tren="lote-1", prs=[5], B=CANDIDATO.B))
        self.sembrar(ahora + 3 * MIN, CONFIRMACION)
        self.pasar(ahora + 3 * MIN)
        vigente = self.estado_guardia()["episodios"][nuevo["clave"]]
        self.assertEqual(vigente["carril"], "bloqueado")
        self.assertNotIn("retorno", vigente)
        self.assertGreater(vigente["origen"], self.episodio()["origen"])

    def test_pausa_manual_verifica_juicio_sin_dar_por_resuelto_el_bloqueo(self):
        self.respuesta = self.propuesta()
        self.estado_juicio = "pendiente"
        ahora = self.pausar(25)
        self.pasar(ahora)
        self.resolver("j1", "aplicada")
        self.sembrar(ahora + MIN, Pausa("manual"))
        self.pasar(ahora + MIN)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual(episodio["resultado"], "juicio-aplicado")
        self.assertTrue(episodio["cerrado"])
        self.assertEqual(episodio["seguimiento"], "abierto")
        self.assertEqual((len(self.juicios), len(self.lanzamientos)), (1, 1))

    def test_lectura_partida_por_tick_concurrente_no_acredita_desaparicion(self):
        ahora = self.iniciar()
        real = guardia.origen_pausa

        def intercalar(*args):
            origen = real(*args)
            self.sembrar(ahora + MIN, None)
            return origen

        with patch.object(guardia, "origen_pausa", intercalar):
            reporte = self.pasar(ahora + MIN)
        self.assertEqual(reporte["guardia"][0]["omitido"], "lectura-incompleta")
        self.assertEqual(self.episodio()["seguimiento"], "abierto")
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(self.episodio()["seguimiento"], "resuelto")

    def timeout(self, mensaje):
        self.avisos.append(mensaje)
        raise subprocess.TimeoutExpired("notificar", 10)

    def test_corte_del_tope_recupera_la_reserva_sin_reenvio(self):
        self.configurar(max_diario=1)
        ahora = self.iniciar()
        self.sembrar(ahora + MIN, OTRA)
        tarde = ahora + 22 * MIN
        self.sembrar(tarde, OTRA)
        with patch.object(self, "notificar", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.pasar(tarde)
        self.pasar(tarde + MIN)
        self.assertEqual(len(self.avisos), 1)
        evento = self.registro_local()[-1]
        self.assertEqual((evento["instante"], evento["resultado"], evento["aviso"]),
                         (tarde, "tope-diario", "incierto"))

    def test_corte_con_resultado_del_agente_desconocido_no_lo_repite(self):
        ahora = self.pausar(25)
        self.respuesta = self.propuesta()
        with patch.object(guardia, "proponer", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.pasar(ahora)
        self.pasar(ahora + MIN)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual(episodio["resultado"], "agente-incierto")
        self.assertEqual((len(self.lanzamientos), len(self.avisos), self.juicios), (1, 1, []))

    def test_timeout_despues_de_entrega_no_reenvia(self):
        self.notificar = self.timeout
        ahora = self.iniciar()
        self.pasar(ahora + MIN)
        self.assertEqual(len(self.avisos), 1)
        self.assertEqual(self.episodio()["aviso"], "incierto")

    def test_tope_con_timeout_no_reenvia(self):
        self.configurar(max_diario=1)
        ahora = self.iniciar()
        self.notificar = self.timeout
        self.sembrar(ahora + MIN, OTRA)
        self.sembrar(ahora + 22 * MIN, OTRA)
        self.pasar(ahora + 22 * MIN)
        self.pasar(ahora + 23 * MIN)
        self.assertEqual(len(self.avisos), 2)
        dia, = self.estado_guardia()["dias"].values()
        self.assertEqual(dia["aviso"], "incierto")

    def test_rechazo_reintenta_una_vez_por_pasada_aunque_desaparezca(self):
        self.respuesta = self.propuesta()
        self.estado_juicio = "pendiente"
        ahora = self.pausar(25)
        self.pasar(ahora)
        self.resolver("j1", "rechazada", LIBRE)
        with patch.object(self, "notificar", side_effect=OSError) as envio:
            self.pasar(ahora + MIN)
            envio.assert_called_once()
        self.sembrar(ahora + 2 * MIN, None)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(len(self.avisos), 1)
        self.assertNotIn("tren detenido", self.avisos[0])
        self.assertIn("rechazó el juicio", self.avisos[0])
        self.assertNotIn(LIBRE, str((self.avisos, self.eventos(), envio.call_args)))

    def test_corte_antes_de_revalidar_conserva_propuesta(self):
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        with patch.object(guardia, "revalidar", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.pasar(ahora)
        self.pasar(ahora + MIN)
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (1, 1))

    def test_filtro_y_tick_durante_revalidacion(self):
        for filtro in (True, False):
            with self.subTest(filtro=filtro):
                self.setUp()
                self.respuesta = self.propuesta()
                ahora = self.pausar(25)
                leer = guardia.leer
                origen = guardia.origen_pausa

                def intercalar(*args):
                    dato = origen(*args)
                    self.sembrar(ahora, CONFIRMACION)
                    return dato

                def lectura(*args, **kwargs):
                    if kwargs.get("vigencia_tick", True):
                        return leer(*args, **kwargs)
                    if filtro:
                        return dict(leer(*args, **kwargs), casos=[])
                    with patch.object(guardia, "origen_pausa", intercalar):
                        return leer(*args, **kwargs)

                with patch.object(guardia, "leer", lectura):
                    caso, = self.casos(self.pasar(ahora))
                self.assertEqual(caso["resultado"], "juicio-pendiente")
                self.assertEqual(self.juicios, [])
                self.pasar(ahora + MIN)
                self.assertEqual((len(self.lanzamientos), len(self.juicios)), (1, 1))

    def test_foto_atrasada_o_sin_tren_no_libera(self):
        ahora = self.iniciar()
        antes = self.episodio()["observacion"]
        self.sembrar(ahora - 2 * MIN, None)
        self.pasar(ahora)
        self.assertEqual(self.episodio()["observacion"], antes)
        self.sembrar(ahora + MIN, None, con_tren=False)
        self.pasar(ahora + MIN)
        self.assertEqual(self.episodio()["carril"], "bloqueado")
        self.assertIn("sin_evidencia", self.episodio())
        self.sembrar(ahora + 2 * MIN, None)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(self.episodio()["liberado_en"], ahora + 2 * MIN)

    def test_v1_sin_racha_deja_constancia(self):
        ahora = self.iniciar()
        estado = self.estado_guardia()
        estado["rachas"] = {}
        estado["episodios"][self.identidad] = dict(causa=CAUSA, tipo="pausa", cerrado=True, avisado=True)
        guardia.ruta_estado(REPO).write_text(json.dumps(estado))
        self.sembrar(ahora + MIN, None)
        self.pasar(ahora + MIN)
        self.assertIn("sin_evidencia", self.episodio())
        self.assertEqual(self.episodio()["seguimiento"], "abierto")

    def apartar(self, n=1, tardios=()):
        entradas = tuple(replace(e, tren="lote-1", admision=Admitido()) for e in estado_tren(n).entradas)
        recibos = tuple(e.entrega.recibo for e in entradas)
        pausa = Pausa("infraestructura", detalle="lanzador-rechazo")
        ahora = self.pausar(65, pausa, entradas=entradas, recibos=recibos)
        caso, = self.casos(self.pasar(ahora))
        self.identidad = caso["clave"]
        with closing(Ledger()) as ledger:
            estado = ledger.estado(REPO, operativo=True)
            obs = replace(observacion(n, ahora + MIN), base=CANDIDATO.B)
            aparte, efectos = paso(estado, obs)
            self.assertEqual(aparte.trenes[0].fase, Terminal("RELEGADO"))
            ledger.guardar_paso(aparte, efectos + tardios, ahora + MIN)
        return ahora, aparte, obs

    def test_paso_misma_base_solo_y_con_otro_disponible(self):
        for otro in (True, False):
            with self.subTest(otro=otro):
                self.setUp()
                ahora, aparte, obs = self.apartar()
                if otro:
                    aparte = replace(aparte, entradas=aparte.entradas + estado_tren(2).entradas[1:])
                nuevo, efectos = paso(aparte, replace(observacion(2, ahora + 2 * MIN), base=obs.base))
                with closing(Ledger()) as ledger:
                    ledger.guardar_paso(nuevo, efectos, ahora + 2 * MIN)
                self.pasar(ahora + 2 * MIN)
                retorno = self.episodio()["retorno"]
                recibo = aparte.entradas[0].entrega.recibo
                self.assertEqual(recibo in retorno["pendientes"], otro)
                self.assertEqual(recibo in nuevo.trenes[-1].recibos, not otro)
                if not otro:
                    self.assertEqual(retorno["regresos"][recibo]["B"], obs.base)

    def test_regreso_entre_dos_relegaciones_antes_del_sondeo(self):
        from dominio import relegar
        ahora, aparte, obs = self.apartar()
        nuevo, efectos = paso(aparte, replace(obs, ahora=ahora + 2 * MIN))
        tren = nuevo.trenes[-1]
        otra, segundos = relegar(nuevo, tren, "otra-causa")
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(nuevo, efectos, ahora + 2 * MIN)
            ledger.guardar_paso(otra, segundos, ahora + 3 * MIN)
        self.pasar(ahora + 3 * MIN)
        retorno = self.episodio()["retorno"]
        regreso = retorno["regresos"][aparte.entradas[0].entrega.recibo]
        self.assertEqual((retorno["causa"], regreso["tren"], regreso["instante"]),
                         ("lanzador-rechazo", tren.id, ahora + 2 * MIN))

    def test_no_atribuye_evento_fuera_del_paso(self):
        ahora, aparte, _ = self.apartar()
        with closing(Ledger()) as ledger:
            with ledger.transaccion():
                ledger.db.execute("UPDATE event_rows SET instante=instante-1 WHERE tipo='lote-relegado'")
            ledger.guardar_paso(aparte, (), ahora + 2 * MIN)
        self.pasar(ahora + 2 * MIN)
        self.assertEqual(self.episodio()["carril"], "bloqueado")
        self.assertIn("sin_evidencia", self.episodio())

    def test_terminal_por_recibo_no_es_regreso(self):
        ahora, aparte, _ = self.apartar(2)
        uno, dos = aparte.entradas
        final = replace(aparte, entradas=(replace(uno, tren="lote-1", terminal=Terminal("DEVUELTO")),
                                          replace(dos, admision=Rechazado(Motivo.HEAD))))
        with closing(Ledger()) as ledger:
            ledger.guardar_paso(final, (), ahora + 2 * MIN)
        self.pasar(ahora + 2 * MIN)
        retorno = self.episodio()["retorno"]
        self.assertEqual((retorno["pendientes"], retorno["regresos"]), ([], {}))
        self.assertEqual({v["resultado"] for v in retorno["terminales"].values()}, {"DEVUELTO", "head-cambiado"})

    def test_evento_tardio_parcial_o_de_otra_causa(self):
        tardios = tuple(Efecto(motivo, "lote-relegado", ("lote-1", json.dumps(dict(
            tren="lote-1", B=CANDIDATO.B, C=CANDIDATO.C, prs=prs, motivo=motivo))))
            for prs, motivo in (([1], "lanzador-rechazo"), ([1, 2], "anterior")))
        ahora, _, _ = self.apartar(2, tardios)
        self.pasar(ahora + MIN)
        self.assertEqual(self.episodio()["retorno"]["causa"], "lanzador-rechazo")

    def test_terminal_archivado_en_foto_compacta(self):
        ahora, aparte, _ = self.apartar()
        self.pasar(ahora + MIN)
        final = replace(aparte, entradas=(replace(aparte.entradas[0], terminal=Terminal("DEVUELTO")),))
        tarde = ahora + 2 * 86400
        with closing(Ledger()) as ledger:
            with ledger.transaccion():
                ledger.db.execute("UPDATE outbox SET estado='completo'")
            ledger.guardar_paso(final, (), ahora + 120)
            ledger.guardar_paso(final, (), tarde)
            fila = ledger.db.execute("SELECT seq, payload FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            self.assertTrue(json.loads(fila[1])["foto_compacta"])
        estado = self.estado_guardia()
        estado["episodios"][self.identidad]["cursor"] = fila[0] - 1
        guardia.ruta_estado(REPO).write_text(json.dumps(estado))
        self.pasar(tarde)
        self.pasar(tarde + MIN)
        self.assertEqual(self.episodio()["seguimiento"], "resuelto")

    def test_juicio_sin_registro_y_poda_no_acreditan_resolucion(self):
        self.respuesta = self.propuesta()
        self.sembrar(T0, CONFIRMACION)
        self.pasar(T0)
        ahora = T0 + 25 * MIN
        self.sembrar(ahora, CONFIRMACION)
        with patch.object(self, "juicio", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.pasar(ahora)
        tarde = ahora + 20 * 86400
        self.sembrar(tarde, None)
        self.pasar(tarde)
        self.pasar(tarde + MIN)
        episodio, = self.estado_guardia()["episodios"].values()
        self.assertEqual((episodio["resultado"], episodio["carril"]), ("juicio-lanzado", "bloqueado"))

    def test_presupuesto_compartido_y_cursor_tras_cien_fotos(self):
        ahora, aparte, _ = self.apartar()
        self.pasar(ahora + MIN)
        estado = self.estado_guardia()
        for i in range(9):
            estado["episodios"][str(i)] = self.episodio()
        guardia.ruta_estado(REPO).write_text(json.dumps(estado))
        with closing(Ledger()) as ledger:
            for i in range(105):
                ledger.guardar_paso(aparte, (), ahora + 61 + i)
            final = replace(aparte, entradas=(replace(aparte.entradas[0], terminal=Terminal("DEVUELTO")),))
            ledger.guardar_paso(final, (), ahora + 170)
        with patch.object(guardia, "eventos_completos", wraps=guardia.eventos_completos) as tramos:
            self.pasar(ahora + 170)
            tramos.assert_called_once()
            (filas, _), = tramos.call_args.args[0]
            self.assertEqual(len(filas), 100)
        self.assertEqual(self.episodio()["observacion"]["instante"], ahora + 160)
        self.pasar(ahora + 171)
        self.assertTrue(all(e["seguimiento"] == "resuelto" for e in self.estado_guardia()["episodios"].values()))


if __name__ == "__main__":
    unittest.main()
