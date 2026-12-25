"""Avisos de la guardia a hilos de T3: CLI falso con el comportamiento observado del real."""
import json
import sys
import time
import unittest
from contextlib import ExitStack, closing
from unittest.mock import patch

from test_guardia import CAUSA, CONFIRMACION, MIN, OTRA, OTRO_CANDIDATO, REPO, T0, GuardiaBase, cli, entrega
import aviso_t3
from dominio import Entrada, Motivo, Pausa, Retenido
import guardia
from ledger import EVENTO_ABSOLUCION, Ledger

PRIMERO, SEGUNDO, TERCERO = "hilo-1", "hilo-2", "hilo-3"
RETENIDO = dict(entradas=(Entrada(entrega(7, "e" * 40), 1.0, Retenido(Motivo.INFRAESTRUCTURA)),),
                relegaciones=((7, 2),))
CLI = '''#!%s
import json, os, sys, time
ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hilos.json")
def leer():
    with open(ruta) as f: return json.load(f)
def escribir(d):
    with open(ruta + ".n", "w") as f: json.dump(d, f)
    os.replace(ruta + ".n", ruta)
d = leer(); orden, hilo = sys.argv[2], sys.argv[3]; h = d[hilo]
d["llamadas"].append([orden, hilo]); escribir(d)
if h.get("falla") == orden: sys.exit(1)
if orden == "show":
    if "crudo" in h: print(h["crudo"]); sys.exit()
    n = int(sys.argv[5])
    print(json.dumps({"thread": dict(h["thread"], threadId=hilo), "error": None,
                      "messages": [{"role": "user", "runId": "run-%%d" %% i, "text": t}
                                   for i, t in enumerate(h["mensajes"])][-n:]}))
else:
    texto = sys.stdin.read()
    if h.get("tarda_antes"): time.sleep(h["tarda_antes"])
    d = leer()
    # Como el CLI real: con una pregunta pendiente el texto se entrega como su respuesta.
    contesta = d[hilo]["thread"]["pendingRequestCount"] > 0 or h.get("pregunta_al_enviar")
    d[hilo]["respuestas" if contesta else "mensajes"].append(texto); escribir(d)
    if h.get("tarda_despues"): time.sleep(h["tarda_despues"])
    print(json.dumps({"threadId": hilo, "delivery": "answered" if contesta else "started"}))
'''


class HilosBase(GuardiaBase):
    def setUp(self):
        super().setUp()
        self.cli = self.raiz / ".t3/bin/t3"
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text(CLI % sys.executable)
        self.cli.chmod(0o755)
        libre = {"activeRunId": None, "pendingRequestCount": 0, "archived": False}
        self.escribir({"llamadas": [], **{h: {"thread": dict(libre), "mensajes": [], "respuestas": []}
                                          for h in (PRIMERO, SEGUNDO, TERCERO)}})
        self.configurar(solo_aviso=True, hilos_t3=[PRIMERO, SEGUNDO])

    def hilos(self):
        return json.loads((self.cli.parent / "hilos.json").read_text())

    def escribir(self, datos):
        (self.cli.parent / "hilos.json").write_text(json.dumps(datos))

    def cambiar(self, hilo, thread=(), **cambios):
        datos = self.hilos()
        datos[hilo]["thread"].update(thread)
        datos[hilo].update(cambios)
        self.escribir(datos)

    def recibidos(self, hilo=PRIMERO):
        return self.hilos()[hilo]["mensajes"]

    def envios(self):
        return [hilo for orden, hilo in self.hilos()["llamadas"] if orden == "send"]

    def entrega(self):
        entrega, = self.estado_guardia()["t3"].values()
        return entrega


class AvisoT3Tests(HilosBase):
    def test_hilo_libre_recibe_un_solo_aviso_con_los_datos_del_episodio(self):
        self.seguir(0, 60)
        texto, = self.recibidos()
        self.assertTrue(texto.startswith(
            "Aviso automático de la guardia del tren. No es respuesta ni autorización de Felix.\n"))
        for dato in ("Repositorio: " + REPO, "Causa: necesita-juicio:confirmacion-candidato:",
                     "Detenido: 20 min", "Lote: lote-1", "Detalle: La guardia sólo avisa."):
            self.assertIn(dato, texto)
        self.assertEqual((self.recibidos(SEGUNDO), self.envios(), len(self.avisos)), ([], [PRIMERO], 1))
        linea = [r for r in self.registro_local() if r["tipo"] == "guardia-t3"]
        self.assertEqual([(r["estado"], r["hilo"], r["contesto"]) for r in linea],
                         [("entregado", PRIMERO, False)])

    def test_no_envia_a_un_hilo_ocupado_y_lo_intenta_cuando_se_libera(self):
        for nombre, ocupado, despejado in (
                ("turno en curso", {"activeRunId": "run-1"}, {"activeRunId": None}),
                ("pregunta pendiente", {"pendingRequestCount": 1}, {"pendingRequestCount": 0}),
                ("archivado", {"archived": True}, {"archived": False})):
            with self.subTest(nombre):
                self.setUp()
                self.cambiar(PRIMERO, ocupado)
                self.seguir(0, 40)
                self.assertEqual((self.envios(), len(self.avisos)), ([], 1))
                self.cambiar(PRIMERO, despejado)
                self.seguir(45, 60)
                self.assertEqual((self.envios(), len(self.avisos)), ([PRIMERO], 1))
                self.assertIn("Detenido: 45 min", self.recibidos()[0])
                self.assertEqual(self.hilos()[PRIMERO]["respuestas"], [])

    def test_sin_una_lectura_completa_no_envia_y_queda_el_aviso_de_macos(self):
        completo = {"threadId": PRIMERO, "activeRunId": None, "pendingRequestCount": 0, "archived": False}
        crudos = {"no es JSON": "hola", "otra forma": "[]", "sin mensajes": json.dumps({"thread": completo}),
                  "otro hilo": json.dumps({"thread": dict(completo, threadId="x"), "messages": []}),
                  "mensaje sin texto": json.dumps({"thread": completo, "messages": [{"role": "user"}]}),
                  "preguntas no numéricas": json.dumps(
                      {"thread": dict(completo, pendingRequestCount=False), "messages": []})}
        for campo in ("activeRunId", "pendingRequestCount", "archived"):
            crudos["sin " + campo] = json.dumps(
                {"thread": {k: v for k, v in completo.items() if k != campo}, "messages": []})
        casos = [(nombre, {"crudo": crudo}) for nombre, crudo in crudos.items()] + [("falla", {"falla": "show"})]
        for nombre, cambio in casos:
            with self.subTest(nombre):
                self.setUp()
                self.cambiar(PRIMERO, **cambio)
                self.pasar(self.pausar(25))
                self.assertEqual((self.envios(), len(self.avisos)), ([], 1))
                self.assertEqual(self.entrega()["estado"], "ocupado")

    def test_sin_el_cli_queda_el_aviso_de_macos(self):
        self.cli.unlink()
        self.pasar(self.pausar(25))
        self.assertEqual((len(self.avisos), self.entrega()["estado"]), (1, "ocupado"))

    def test_plazo_vencido_con_el_mensaje_ya_entregado_no_lo_repite(self):
        self.cambiar(PRIMERO, tarda_despues=30)
        with patch.object(aviso_t3, "PLAZO_ENVIO_S", 1):
            ahora = self.pausar(25)
            self.pasar(ahora)
            self.assertEqual(self.entrega()["estado"], "incierto")
            self.seguir(30, 90)
        self.assertEqual((len(self.recibidos()), self.recibidos(SEGUNDO), self.envios()), (1, [], [PRIMERO]))
        self.assertEqual(self.entrega()["estado"], "entregado")

    def test_plazo_vencido_sin_entregar_se_reintenta(self):
        self.cambiar(PRIMERO, tarda_antes=30)
        with patch.object(aviso_t3, "PLAZO_ENVIO_S", 1):
            self.pasar(self.pausar(25))
        self.assertEqual((self.recibidos(), self.entrega()["estado"]), ([], "incierto"))
        self.cambiar(PRIMERO, tarda_antes=0)
        self.seguir(30, 40)
        self.assertEqual((len(self.recibidos()), self.envios()), (1, [PRIMERO, PRIMERO]))

    def test_un_envio_incierto_no_pasa_al_respaldo_mientras_no_se_pueda_comprobar(self):
        self.cambiar(PRIMERO, falla="send")
        self.pasar(self.pausar(25))
        self.cambiar(PRIMERO, falla="show")
        self.seguir(30, 90)
        self.assertEqual((self.envios(), self.recibidos(SEGUNDO)), ([PRIMERO], []))

    def test_los_hilos_libres_donde_el_envio_falla_no_tapan_al_siguiente(self):
        self.configurar(solo_aviso=True, hilos_t3=[PRIMERO, SEGUNDO, TERCERO])
        self.cambiar(PRIMERO, falla="send")
        self.cambiar(SEGUNDO, falla="send")
        self.seguir(0, 45)
        self.assertEqual(set(self.envios()), {PRIMERO})
        self.seguir(50, 75)
        self.assertEqual(set(self.envios()), {PRIMERO, SEGUNDO})
        self.seguir(80, 120)
        self.assertEqual((len(self.recibidos(TERCERO)), self.envios().count(TERCERO)), (1, 1))

    def test_un_historial_recortado_no_acredita_que_el_aviso_no_llego(self):
        self.cambiar(PRIMERO, mensajes=["previo"] * 10, tarda_despues=30)
        with patch.object(aviso_t3, "PLAZO_ENVIO_S", 1), patch.object(aviso_t3, "MENSAJES", 5):
            self.pasar(self.pausar(25))
            aviso, = self.recibidos()[10:]
            self.cambiar(PRIMERO, mensajes=self.recibidos() + ["posterior"] * 5)
            self.seguir(30, 90)
            self.assertEqual((self.envios(), self.entrega()["estado"]), ([PRIMERO], "incierto"))
            # Sin el aviso y con la corrida anterior al envío a la vista, consta que no llegó.
            self.cambiar(PRIMERO, mensajes=[m for m in self.recibidos() if m != aviso][:12], tarda_despues=0)
            self.seguir(95, 95)
        self.assertEqual(self.entrega()["estado"], "entregado")

    def test_el_tope_diario_y_su_episodio_son_un_solo_aviso(self):
        self.configurar(max_diario=1, hilos_t3=[PRIMERO, SEGUNDO])
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        self.seguir(30, 55, pausa=OTRA, candidato=OTRO_CANDIDATO)
        self.assertEqual(len(self.recibidos()), 1)
        self.configurar(solo_aviso=True, hilos_t3=[PRIMERO, SEGUNDO])
        self.seguir(60, 100, pausa=OTRA, candidato=OTRO_CANDIDATO)
        self.assertEqual(self.envios(), [PRIMERO])

    def test_un_aviso_de_macos_repetido_no_repite_el_de_t3(self):
        opciones = dict(RETENIDO, candidato=OTRO_CANDIDATO)
        ajustes = dict(minutos=5, hilos_t3=[PRIMERO])
        self.configurar(max_diario=1, **ajustes)
        self.respuesta = self.propuesta()
        self.pasar(self.pausar(25))
        self.aviso_falla = True
        self.seguir(30, 40, pausa=OTRA, **opciones)
        self.aviso_falla = False
        self.seguir(45, 50, pausa=OTRA, **opciones)
        self.configurar(solo_aviso=True, **ajustes)
        self.seguir(55, 70, pausa=OTRA, **opciones)
        causas = [linea for texto in self.recibidos() for linea in texto.splitlines() if linea.startswith("Causa")]
        self.assertEqual(sorted(causas), ["Causa: necesita-juicio:" + OTRA.detalle,
                                          "Causa: retencion:infraestructura-reincidente"])

    def test_un_rechazo_solo_sale_si_el_tren_sigue_detenido(self):
        for nombre, pausa, esperados in (("resuelto", None, 0), ("vigente", CONFIRMACION, 1)):
            for corte in (False, True):
                with self.subTest(nombre, corte=corte):
                    self.setUp()
                    self.configurar()
                    self.respuesta, self.codigos_juicio = self.propuesta(), [2]
                    ahora = self.pausar(25)
                    if corte:
                        with patch.object(self, "notificar", side_effect=SystemExit), self.assertRaises(SystemExit):
                            self.pasar(ahora)
                    else:
                        self.pasar(ahora)
                    self.assertEqual(self.entrega()["estado"], "pendiente")
                    self.configurar(solo_aviso=True, hilos_t3=[PRIMERO, SEGUNDO])
                    self.seguir(30, 50, pausa=pausa)
                    self.assertEqual(len(self.recibidos()), esperados)

    def test_una_pausa_de_felix_no_pierde_el_aviso_retenido(self):
        self.cambiar(PRIMERO, {"activeRunId": "run-1"})
        self.seguir(0, 30, pausa=None, **RETENIDO)
        self.assertEqual((self.envios(), len(self.avisos)), ([], 1))
        self.cambiar(PRIMERO, {"activeRunId": None})
        self.seguir(35, 45, pausa=Pausa("manual"), **RETENIDO)
        self.assertEqual(self.envios(), [])
        self.seguir(50, 55, pausa=None, **RETENIDO)
        self.assertEqual((self.envios(), len(self.avisos)), ([PRIMERO], 1))

    def test_respaldo_tras_30_min_con_las_mismas_comprobaciones(self):
        self.cambiar(PRIMERO, {"pendingRequestCount": 1})
        self.cambiar(SEGUNDO, {"activeRunId": "run-2"})
        self.seguir(0, 45)
        self.assertNotIn(["show", SEGUNDO], self.hilos()["llamadas"])
        self.seguir(50, 55)
        self.assertIn(["show", SEGUNDO], self.hilos()["llamadas"])
        self.assertEqual(self.envios(), [])
        self.cambiar(SEGUNDO, {"activeRunId": None})
        self.seguir(60, 60)
        self.cambiar(PRIMERO, {"pendingRequestCount": 0})
        self.seguir(65, 80)
        self.assertEqual((len(self.recibidos(SEGUNDO)), self.recibidos(), self.envios()), (1, [], [SEGUNDO]))
        self.assertEqual(self.hilos()[PRIMERO]["respuestas"], [])

    def test_si_la_pregunta_se_abre_durante_el_envio_queda_registrado(self):
        self.cambiar(PRIMERO, pregunta_al_enviar=True)
        self.pasar(self.pausar(25))
        self.assertTrue(self.hilos()[PRIMERO]["respuestas"][0].startswith(aviso_t3.ENCABEZADO))
        self.assertTrue(self.registro_local()[-1]["contesto"])

    def test_un_aviso_retenido_no_sale_si_el_tren_ya_camina(self):
        self.cambiar(PRIMERO, {"activeRunId": "run-1"})
        self.seguir(0, 30)
        self.cambiar(PRIMERO, {"activeRunId": None})
        self.seguir(35, 45, pausa=None)
        self.assertEqual(self.envios(), [])

    def test_un_hilo_ocupado_mas_de_14_dias_recibe_el_aviso_si_sigue_retenido(self):
        self.configurar(hilos_t3=[PRIMERO])
        self.cambiar(PRIMERO, {"pendingRequestCount": 1})
        self.seguir(0, 25, pausa=None, **RETENIDO)
        minuto = 15 * 1440
        self.seguir(minuto, minuto + 5, pausa=None, **RETENIDO)
        self.cambiar(PRIMERO, {"pendingRequestCount": 0})
        self.seguir(minuto + 10, minuto + 15, pausa=None, **RETENIDO)
        self.assertEqual((self.entrega()["estado"], self.envios()), ("entregado", [PRIMERO]))

    def test_una_detencion_resuelta_durante_la_pasada_no_sale_a_t3(self):
        self.configurar(hilos_t3=[PRIMERO])
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)

        def juicio(argv):
            self.sembrar(ahora, None)
            return cli.ejecutar(cli.parser().parse_args(argv), ahora=ahora)
        self.juicio = juicio
        caso, = self.casos(self.pasar(ahora))
        self.assertEqual((caso["detalle"], len(self.avisos), self.envios()), ("tren-no-corresponde", 1, []))

    def test_un_tick_que_vuelve_durante_la_pasada_no_sale_a_t3(self):
        ahora = self.pausar(0)
        notificar = self.notificar

        def vuelve(*args):
            self.sembrar(ahora + 60 * MIN, None)
            return notificar(*args)
        self.notificar = vuelve
        self.pasar(ahora + 60 * MIN)
        self.assertEqual((len(self.avisos), self.envios()), (1, []))

    def test_un_tick_que_empieza_durante_la_pasada_no_sale_a_t3(self):
        ahora = self.pausar(0)
        with ExitStack() as pila:
            notificar = self.notificar

            def empieza(*args):
                pila.enter_context(self.candado_del_tick())
                return notificar(*args)
            self.notificar = empieza
            self.pasar(ahora + 60 * MIN)
        self.assertEqual((len(self.avisos), self.envios()), (1, []))

    def test_el_detalle_del_tick_es_el_de_su_causa_al_entregar(self):
        self.sembrar(T0, None)
        with ExitStack() as pila:
            pila.enter_context(self.candado_del_tick())
            self.notificar = lambda texto: pila.close()
            causas = [self.casos(self.pasar(T0 + m * MIN))[0]["causa"] for m in (185, 190, 195)]
        texto, = self.recibidos()
        self.assertEqual(causas, ["tick-atorado", "tick-parado", "tick-parado"])
        self.assertIn("Causa: tick-parado\n", texto)
        self.assertIn("Detalle: El tick no corre.", texto)

    def test_un_tick_que_escribe_durante_la_relectura_no_sale_a_t3(self):
        ahora, origen = self.pausar(25), guardia.origen_pausa
        notificar = self.notificar

        def escribe(*args):
            resultado = origen(*args)
            self.sembrar(ahora, None)
            return resultado

        def aviso(*args):
            pila.enter_context(patch.object(guardia, "origen_pausa", escribe))
            return notificar(*args)
        self.notificar = aviso
        with ExitStack() as pila:
            self.pasar(ahora)
        self.assertEqual((len(self.avisos), self.envios()), (1, []))

    def test_una_decision_registrada_durante_la_pasada_no_sale_a_t3(self):
        ahora, notificar = self.pausar(25), self.notificar

        def decide(*args):
            argv = ["juicio", "--repo", REPO, "--tren", "lote-1", "--decision", "absolver", "--motivo", "Repetir"]
            codigo, _ = cli.ejecutar(cli.parser().parse_args(argv), ahora=ahora)
            self.assertEqual(codigo, 0)
            return notificar(*args)
        self.notificar = decide
        self.pasar(ahora)
        self.assertEqual((len(self.avisos), self.envios()), (1, []))

    def test_otra_pausa_es_otro_aviso(self):
        self.seguir(0, 25)
        self.seguir(30, 60, pausa=OTRA)
        self.assertEqual(len(self.recibidos()), 2)

    def test_el_tick_parado_nombra_el_lote_en_curso(self):
        self.seguir(0, 5, pausa=None)
        for minuto in (10, 15, 20, 25):
            self.pasar(T0 + minuto * MIN)
        texto, = self.recibidos()
        self.assertIn("Causa: tick-parado", texto)
        self.assertIn("Lote: lote-1", texto)

    def test_sin_hilos_configurados_no_llama_al_cli(self):
        self.configurar(solo_aviso=True)
        self.pasar(self.pausar(25))
        self.assertEqual((self.hilos()["llamadas"], len(self.avisos)), ([], 1))

    def test_ajustes_invalidos(self):
        for ajuste in ({"hilos_t3": "hilo"}, {"hilos_t3": [""]}, {"hilos_t3": ["--help"]}, {"hilos_t3": [3]},
                       {"solo_aviso": 1}):
            with self.subTest(ajuste), self.assertRaises(ValueError):
                guardia.ajustes({"guardia": ajuste})


class AbsolucionesTests(HilosBase):
    """El tren absuelve una prueba sin detenerse: no hay episodio, pero sí aviso."""

    def absolver(self, instante, unidad="tests/a.py::test_uno", lote="lote-abcdef"):
        with closing(Ledger()) as ledger, ledger.transaccion():
            ledger.evento(REPO, EVENTO_ABSOLUCION, instante, {
                "repo": REPO, "tren": lote, "B": "b" * 40, "C": "c" * 40, "unidad": unidad, "firma": "f",
                "caso": 1, "intentos_C": ["pasa", "pasa"], "intentos_B": ["pasa", "pasa"]})

    def listado(self, ahora):
        codigo, salida = cli.ejecutar(cli.parser().parse_args(["estado", "--repo", REPO]), ahora=ahora)
        self.assertEqual(codigo, 0)
        return salida["absoluciones_automaticas"]

    def test_estado_lista_prueba_lote_y_fecha_de_los_ultimos_siete_dias(self):
        self.absolver(T0 - 8 * 86400, unidad="tests/a.py::test_vieja")
        self.absolver(T0)
        esperada = {"fecha": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(T0)),
                    "unidad": "tests/a.py::test_uno", "lote": "lote-abcdef", "C": "c" * 40}
        self.assertEqual(self.listado(T0 + MIN), [esperada])

    def test_avisa_una_vez_por_absolucion_sin_que_el_tren_se_detenga(self):
        self.absolver(T0 - MIN, unidad="tests/a.py::test_anterior")
        self.seguir(0, 5, pausa=None)
        self.assertEqual((self.avisos, self.envios()), ([], []))
        self.absolver(T0 + 6 * MIN)
        self.absolver(T0 + 7 * MIN, unidad="tests/a.py::test_dos")
        self.seguir(10, 30, pausa=None)
        self.assertEqual([a.split("intermitente, ")[1] for a in self.avisos],
                         ["tests/a.py::test_uno (lote lote-abc).", "tests/a.py::test_dos (lote lote-abc)."])
        self.assertEqual((len(self.recibidos()), self.recibidos(SEGUNDO)), (2, []))
        texto = self.recibidos()[0]
        self.assertTrue(texto.startswith(aviso_t3.ENCABEZADO))
        for dato in ("Repositorio: " + REPO, "Prueba: tests/a.py::test_uno", "Lote: lote-abc",
                     "Fecha: " + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(T0 + 6 * MIN)),
                     "candidato pasa, pasa; base pasa, pasa"):
            self.assertIn(dato, texto)

    def test_hilo_ocupado_recibe_la_absolucion_al_liberarse(self):
        self.seguir(0, 0, pausa=None)
        self.cambiar(PRIMERO, {"activeRunId": "run-1"})
        self.absolver(T0 + MIN)
        self.seguir(5, 10, pausa=None)
        self.assertEqual((len(self.avisos), self.envios()), (1, []))
        self.cambiar(PRIMERO, {"activeRunId": None})
        self.seguir(15, 25, pausa=None)
        self.assertEqual((len(self.avisos), self.envios()), (1, [PRIMERO]))

    def test_aviso_de_macos_fallido_se_repite_hasta_cinco_veces_sin_repetir_el_de_t3(self):
        for fallos, intentos in ((2, 3), (9, 5)):
            with self.subTest(fallos=fallos):
                intentados, notificar = [], self.notificar
                def falla(mensaje):
                    intentados.append(mensaje)
                    if len(intentados) <= fallos:
                        raise OSError("osascript")
                    notificar(mensaje)
                inicio = 0 if fallos == 2 else 100
                self.seguir(inicio, inicio, pausa=None)
                enviados = len(self.recibidos())
                self.absolver(T0 + (inicio + 1) * MIN, unidad=f"tests/a.py::test_{fallos}")
                with patch.object(self, "notificar", falla):
                    self.seguir(inicio + 5, inicio + 50, pausa=None)
                self.assertEqual((len(intentados), len(self.recibidos()) - enviados), (intentos, 1))

    def test_pasada_cortada_al_avisar_no_repite_el_aviso_de_macos(self):
        self.seguir(0, 0, pausa=None)
        self.absolver(T0 + MIN)
        with patch.object(self, "notificar", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.seguir(5, 5, pausa=None)
        self.seguir(10, 20, pausa=None)
        self.assertEqual((self.avisos, len(self.recibidos())), ([], 1))

    def test_cada_cambio_de_la_entrega_a_t3_queda_registrado(self):
        self.seguir(0, 0, pausa=None)
        self.cambiar(PRIMERO, {"activeRunId": "run-1"})
        self.absolver(T0 + MIN)
        self.seguir(5, 10, pausa=None)
        self.cambiar(PRIMERO, {"activeRunId": None})
        self.seguir(15, 20, pausa=None)
        lineas = [r for r in self.registro_local() if r["tipo"] == "guardia-t3"]
        self.assertEqual([(r["estado"], r["hilo"]) for r in lineas], [("ocupado", None), ("entregado", PRIMERO)])

    def test_en_seco_la_muestra_sin_avisar_ni_darla_por_vista(self):
        self.seguir(0, 0, pausa=None)
        self.absolver(T0 + MIN)
        reporte, = self.pasar(T0 + 2 * MIN, seco=True)["guardia"]
        self.assertEqual([a["unidad"] for a in reporte["absoluciones"]], ["tests/a.py::test_uno"])
        self.assertEqual(self.avisos, [])
        self.seguir(5, 5, pausa=None)
        self.assertEqual(len(self.avisos), 1)


class SoloAvisoTests(GuardiaBase):
    """Ninguna causa delegable llega al agente ni a `pao-tren juicio`."""

    def comprobar(self, ahora, causa):
        self.configurar(solo_aviso=True)
        caso, = self.casos(self.pasar(ahora))
        self.assertEqual((caso["causa"], caso["accion"]), (causa, "avisar"))
        self.assertEqual((self.lanzamientos, self.juicios, len(self.avisos)), ([], [], 1))
        return self.registro_local()[-1]

    def test_cada_pausa_delegable_solo_avisa_y_deja_el_dato(self):
        self.respuesta = self.propuesta()
        registro = self.comprobar(self.pausar(25), CAUSA)
        self.assertEqual((registro["habria_lanzado"], registro["utiles"]), (True, ["absolver"]))

    def test_infraestructura_reincidente_solo_avisa(self):
        ahora = self.pausar(25, None, con_tren=False, **RETENIDO)
        self.configurar()
        plan, = self.casos(self.pasar(ahora, seco=True))
        self.assertEqual(plan["accion"], "lanzar")
        registro = self.comprobar(ahora, "retencion:infraestructura-reincidente")
        self.assertTrue(registro["habria_lanzado"])

    def test_un_juicio_que_esperaba_el_candado_no_se_reintenta(self):
        self.codigos_juicio = [75]
        self.respuesta = self.propuesta()
        ahora = self.pausar(25)
        self.pasar(ahora)
        self.assertEqual((len(self.lanzamientos), len(self.juicios)), (1, 1))
        self.lanzamientos, self.juicios = [], []
        self.sembrar(ahora + MIN, CONFIRMACION)
        self.comprobar(ahora + 2 * MIN, CAUSA)


if __name__ == "__main__":
    unittest.main()
