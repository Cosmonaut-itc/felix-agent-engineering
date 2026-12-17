"""Relegación, reincidencia y certificación a través del reductor."""
from dataclasses import replace
import json
from unittest.mock import patch

from test_tren import Aislado, BASE, HEAD, REPO, estado, vista
from test_jale import FALLO
from test_sen_7120 import evidencia

from dominio import (Armado, Aterrizado, Candidato, Certificado, Completo, Congelado, Corriendo,
                     Decision, Diagnosticando, EnBase, EsperandoCI, Incompleto, Observacion, Pausa, PLAZO_CI, Promoviendo,
                     Motivo, Retenido, RechazoLanzador, Reproduccion, Terminal, datos, desde_datos, paso, recibo_ci)
from feedback import EscritorGitHub
from adaptadores.jale import leer_recibo


def log_interrumpido(commit, tarea="999"):
    """Interrupción acreditada: publicación, estado, diagnóstico y marca final."""
    return [f"ref={commit} sha={commit} script=demo", f"PUEUE_ID={tarea}", "PUEUE_REF=job-abcdefgh",
            f"Pueue: tarea {tarea} estado=Interrupted",
            f"Pueue: tarea {tarea}: interrupción no recuperada tras 10 min; relanzar es una corrida nueva",
            "PUEUE_INTERRUPTED=1"]


class RelegarTests(Aislado):
    def test_reincidencia_con_plazo_de_progreso_limpio(self):
        self.preparar(2, solos=(1,))
        for intento in (1, 2):
            self.tick()
            self.assertEqual(self.prs_lote(), (1,))
            self.candidato()
            self.suite(None)
            tren = self.lote()
            self.assertIsInstance(tren.fase, Corriendo)
            efectos = self.tick(tren_id=tren.id, ahora=tren.fase_desde + 2 * 1000 + PLAZO_CI + 1)
            if intento == 1:
                self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
                self.assertEqual(self.estado.entradas[0].ultimo_atasco.motivo, "plazo-progreso:Corriendo")
                self.tick()
                self.aterrizar()
            else:
                self.assertEqual(self.lote().fase, Terminal("DEVUELTO"))
                self.assertEqual([e.tipo for e in efectos], ["devolver"])
                escritor = EscritorGitHub()
                with patch.object(escritor, "comentario"), patch.object(escritor, "api") as api:
                    escritor.ejecutar_feedback(efectos[0], self.estado, lambda *_: None)
                publicados = [args[1]["state"] for args, _ in api.call_args_list if len(args) == 2]
                self.assertEqual(publicados, ["failure"])

    def test_ci_legible_pendiente_hasta_su_plazo(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        ci = dict(tren_id=tren.id, ci_recibo=recibo_ci(tren), ci_candidato="pendiente")
        self.tick(**ci)
        self.tick(ahora=tren.fase.desde + PLAZO_CI, **ci)
        self.assertEqual(self.estado.entradas[0].ultimo_atasco.motivo, "ci-sin-resultado")

    def test_lectura_incierta_sin_tren_id_al_vencer_corriendo_no_atribuye(self):
        # El observador sólo pone tren_id en EsperandoCI, Certificado y Promoviendo.
        self.preparar(2, solos=(1,))
        self.tick()
        self.candidato()
        self.suite(None)
        tren = self.lote()
        self.assertIsInstance(tren.fase, Corriendo)
        self.ahora = tren.fase_desde + 2 * 1000 + PLAZO_CI
        self.tick(lectura_incierta=True)
        self.tick()
        vencido = next(t for t in self.estado.trenes if t.id == tren.id)
        self.assertEqual(vencido.fase, Terminal("RELEGADO"))
        self.assertEqual((self.estado.entradas[0].ultimo_atasco,
                          self.estado.entradas[0].relegaciones), (None, 0))

    def preparar(self, cantidad, solos=(), admitidos=None):
        self.estado = estado(cantidad)
        self.vistas = tuple(vista(i, sensible=i in solos, autorizado=i in solos)
                            for i in range(1, (admitidos or cantidad) + 1))
        self.base = BASE
        self.ahora = 100

    def tick(self, **cambios):
        self.ahora += 1
        obs = replace(Observacion(self.ahora, self.base, self.vistas), **cambios)
        self.estado, efectos = paso(self.estado, obs)
        return efectos

    def lote(self):
        return self.estado.trenes[-1]

    def prs_lote(self):
        return tuple(e.entrega.pr for r in self.lote().recibos for e in self.estado.entradas
                     if e.entrega.recibo == r)

    def candidato(self):
        tren = self.lote()
        commit = f"{self.ahora:040x}"
        eslabones = tuple((pr, HEAD, commit) for pr in self.prs_lote())
        candidato = Candidato(self.base, eslabones, commit, "d" * 40)
        self.tick(tren_id=tren.id, candidato=candidato)
        self.assertIsInstance(self.lote().fase, Armado)
        self.tick(tren_id=tren.id)
        self.assertIsInstance(self.lote().fase, EsperandoCI)
        return candidato

    def suite(self, resultado):
        tren = self.lote()
        return self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren),
                         suite="suite.json", resultado_suite=resultado, costo_suite_sana_s=1000)

    def atascar(self):
        self.candidato()
        tren = self.lote()
        return self.tick(ahora=tren.fase.desde + PLAZO_CI, tren_id=tren.id,
                         ci_recibo=recibo_ci(tren), ci_candidato="pendiente")

    def aterrizar(self):
        candidato = self.candidato()
        self.suite(Completo("verde"))
        tren = self.lote()
        self.assertIsInstance(tren.fase, Certificado)
        self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren))
        self.assertIsInstance(self.lote().fase, Promoviendo)
        self.tick(tren_id=tren.id, intento_promocion=1,
                  main=Aterrizado(candidato.B, candidato.C, candidato.arbol))
        self.assertEqual(self.lote().fase, Terminal("ATERRIZADO"))
        self.base = candidato.C

    def test_solo_relegado_deja_pasar_otro_lote_y_recupera_fifo(self):
        self.preparar(7, solos=(1,))
        self.tick()
        self.assertEqual(self.prs_lote(), (1,))
        admitida = self.estado.entradas[0].admitida
        self.atascar()
        primera = self.estado.entradas[0]
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertEqual((primera.tren, primera.relegada_en_base, primera.admitida),
                         (None, BASE, admitida))
        self.tick()
        self.assertEqual(self.prs_lote(), (2, 3, 4, 5, 6))
        self.aterrizar()
        self.tick()
        self.assertEqual(self.prs_lote(), (1,))

    def test_interrupciones_del_host_con_aterrizaje_intermedio_solo_avisan(self):
        self.preparar(3, solos=(1,), admitidos=2)
        for intento in range(2):
            self.tick()
            self.assertEqual(self.prs_lote(), (1,))
            c = self.candidato()
            recibo = leer_recibo("corrida.log", 125, c.C, "contract", (),
                                 host="desktop", lineas=log_interrumpido(c.C))
            self.assertEqual(recibo.detalle, "corrida-interrumpida")
            efectos = self.suite(recibo)
            self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
            self.assertEqual([e.tipo for e in efectos], ["avisar-relegacion", "lote-relegado"])
            if intento == 0:
                self.tick()
                self.aterrizar()
        self.assertEqual(self.estado.entradas[0].relegaciones, 0)
        self.assertIsNone(self.estado.entradas[0].ultimo_atasco)
        self.assertEqual(self.estado.entradas[0].admision, Retenido(Motivo.INFRAESTRUCTURA))
        self.assertTrue(json.loads(efectos[0].datos[2])["requiere_juicio"])
        self.estado = desde_datos(datos(self.estado))
        self.vistas += (vista(3),)
        self.tick()
        self.assertEqual(self.prs_lote(), (3,))
        self.aterrizar()
        retenido = self.estado
        for accion in ("reanudar", "absolver", "expulsar"):
            with self.subTest(accion=accion):
                self.estado = retenido
                decision = Decision("juicio", REPO, None, accion, 1, "revisado", self.ahora, "", None)
                efectos = self.tick(decision=decision, pausa_id="")
                self.assertEqual(efectos[0].datos[1], "aplicada")
                self.tick()
                if accion == "expulsar":
                    self.assertEqual(self.estado.entradas[0].terminal, Terminal("DEVUELTO"))
                    self.assertEqual(efectos[1].tipo, "devolver")
                else:
                    self.assertEqual(self.prs_lote(), (1,))

    def test_interrupcion_sin_publicacion_reengancha_dos_veces_y_relega(self):
        # Sin PUEUE_ID ni PUEUE_REF el 125 no acredita la interrupción: es salida sin recibo.
        self.preparar(2, solos=(1,))
        self.tick()
        c = self.candidato()
        recibo = leer_recibo("corrida.log", 125, c.C, "contract", (),
                             host="desktop", lineas=["PUEUE_INTERRUPTED=1"])
        self.assertEqual(recibo, RechazoLanzador("coordinador.log", "salida-sin-recibo"))
        # recibo_ci sólo vale en EsperandoCI; en Corriendo llega la suite sola.
        de_nuevo = lambda: self.tick(tren_id=self.lote().id, suite="suite.json", resultado_suite=recibo)
        for numero, llegar in ((1, lambda: self.suite(recibo)), (2, de_nuevo)):
            efectos = llegar()
            self.assertIsInstance(self.lote().fase, Corriendo)
            self.assertEqual(self.lote().relanzamientos_automaticos, numero)
            self.assertEqual([e.tipo for e in efectos],
                             ["registrar-relanzamiento-automatico", "reanudar-suite"])
        efectos = de_nuevo()
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertEqual([e.tipo for e in efectos], ["avisar-relegacion", "lote-relegado"])
        self.assertEqual(json.loads(efectos[1].datos[1])["motivo"], "salida-sin-recibo")

    def test_atasco_de_host_guardado_antes_de_la_correccion_no_es_reincidencia(self):
        self.preparar(2, solos=(1,))
        self.tick()
        self.atascar()
        entrada, otra = self.estado.entradas
        viejo = replace(entrada.ultimo_atasco, motivo="corrida-interrumpida")
        self.estado = replace(self.estado, entradas=(replace(entrada, ultimo_atasco=viejo), otra))
        self.tick()
        self.aterrizar()
        self.tick()
        self.atascar()
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertEqual(self.estado.entradas[0].relegaciones, 1)
        self.assertEqual(self.estado.entradas[0].ultimo_atasco.motivo, "ci-sin-resultado")

    def test_plazo_de_promocion_solo_acumula_pendiente_legible(self):
        for promover in (False, True):
            for hueco in (0, 3 * PLAZO_CI):
                with self.subTest(promover=promover, hueco=hueco):
                    self.preparar(1)
                    self.tick()
                    self.candidato()
                    self.suite(Completo("verde"))
                    tren = self.lote()
                    ci = dict(tren_id=tren.id, ci_recibo=recibo_ci(tren))
                    if promover:
                        self.tick(ci_candidato="verde", **ci)
                    inicio = self.ahora + 1
                    self.tick(ci_candidato="pendiente", **ci)
                    if hueco:
                        mitad = inicio + PLAZO_CI // 2
                        self.tick(ahora=mitad, ci_candidato="ilegible", **ci)
                        self.tick(ahora=mitad + hueco, ci_candidato="pendiente", **ci)
                    fin = inicio + PLAZO_CI + hueco
                    self.tick(ahora=fin - 1, ci_candidato="pendiente", **ci)
                    self.assertIsNone(self.estado.pausa)
                    self.assertIsInstance(self.lote().fase, Promoviendo if promover else Certificado)
                    self.tick(ahora=fin, ci_candidato="pendiente", **ci)
                    motivo = "pre-aterrizaje:ci-sin-resultado"
                    if promover:
                        self.assertIsNotNone(self.estado.pausa)
                        self.assertEqual(self.estado.pausa.detalle, motivo)
                    else:
                        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
                        self.assertEqual(self.estado.entradas[0].ultimo_atasco.motivo, motivo)

    def test_cadena_usa_fifo_de_emergencia_y_recupera_fifo_al_aterrizar_otro(self):
        self.preparar(3, solos=(1, 2, 3), admitidos=2)
        for pr in (1, 2):
            self.tick()
            self.assertEqual(self.prs_lote(), (pr,))
            self.atascar()
        self.assertEqual(tuple(e.relegada_en_base for e in self.estado.entradas), (BASE, BASE, ""))
        self.tick()
        self.assertEqual(self.prs_lote(), (1,))
        self.atascar()
        self.vistas += (vista(3, sensible=True, autorizado=True),)
        self.tick()
        self.assertEqual(self.prs_lote(), (3,))
        self.aterrizar()
        self.tick()
        self.assertEqual(self.prs_lote(), (1,))
        self.aterrizar()
        self.tick()
        self.assertEqual(self.prs_lote(), (2,))

    def test_sin_aterrizaje_relega_sin_limite_incluso_si_main_cambia_por_fuera(self):
        self.preparar(1)
        for i in range(4):
            self.tick()
            efectos = self.atascar()
            with self.subTest(attempt=i):
                self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
                self.assertEqual(self.estado.entradas[0].relegada_en_base, self.base)
                self.assertEqual(self.estado.entradas[0].relegaciones, 1)
                self.assertEqual(sum(e.tipo == "atasco-sin-aterrizaje" for e in efectos), bool(i))
                self.assertNotIn("devolver", [e.tipo for e in efectos])
            self.base = f"{i + 1:040x}"

    def test_segundo_atasco_individual_despues_de_aterrizar_devuelve(self):
        self.preparar(2, solos=(1,))
        self.tick()
        self.atascar()
        previo = self.lote().id
        self.tick()
        self.aterrizar()
        self.tick()
        nuevo = self.lote().id
        efectos = self.atascar()
        self.assertEqual(self.lote().fase, Terminal("DEVUELTO"))
        self.assertEqual(self.estado.entradas[0].terminal, Terminal("DEVUELTO"))
        efecto, = efectos
        self.assertEqual(efecto.tipo, "devolver")
        payload = json.loads(efecto.datos[2])
        self.assertEqual(payload["motivo"], "atasco-reincidente")
        self.assertEqual(payload["pr"], 1)
        anterior, actual = payload["atascos"]
        self.assertEqual((anterior["lote"], anterior["B"], anterior["motivo"], anterior["archivos"]),
                         (previo, BASE, "ci-sin-resultado", []))
        self.assertEqual((actual["lote"], actual["B"], actual["motivo"], actual["archivos"]),
                         (nuevo, self.base, "ci-sin-resultado", []))
        self.assertTrue(anterior["C"] and actual["C"] and anterior["C"] != actual["C"])

    def test_grupo_reincidente_se_aisla_y_solo_devuelve_al_pr_que_vuelve_a_atorarse(self):
        self.preparar(4, solos=(3, 4))
        self.tick()
        self.assertEqual(self.prs_lote(), (1, 2))
        self.atascar()
        self.tick()
        self.assertEqual(self.prs_lote(), (3,))
        self.aterrizar()
        self.tick()
        self.assertEqual(self.prs_lote(), (1, 2))
        efectos = self.atascar()
        self.assertFalse(any(e.tipo == "devolver" for e in efectos))
        self.assertTrue(all(e.solo_por_atasco for e in self.estado.entradas[:2]))
        self.tick()
        self.assertEqual(self.prs_lote(), (4,))
        self.aterrizar()
        self.tick()
        self.assertEqual(self.prs_lote(), (1,))
        primero_solo = self.lote().id
        efectos = self.atascar()
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertNotIn("devolver", [efecto.tipo for efecto in efectos])
        self.tick()
        self.assertEqual(self.prs_lote(), (2,))
        self.aterrizar()
        self.assertIsNone(self.estado.entradas[1].terminal)
        sano = self.lote().id
        self.tick()
        self.assertEqual(self.prs_lote(), (1,))
        efecto, = self.atascar()
        devolucion = json.loads(efecto.datos[2])
        self.assertEqual(devolucion["pr"], 1)
        self.assertEqual(devolucion["atascos"][0]["lote"], primero_solo)
        self.assertEqual(self.estado.entradas[1].tren, sano)

    def test_levantar_pausa_larga_reinicia_el_reloj_en_la_misma_fase(self):
        candidato = Candidato(BASE, ((1, HEAD, HEAD),), HEAD, HEAD)
        fases = (Congelado(BASE), Armado(candidato), EsperandoCI(candidato, 100),
                 Corriendo(candidato, "suite.json"),
                 Diagnosticando(candidato, (FALLO,), pendiente=Reproduccion("repro", FALLO, "C")))
        for fase in fases:
            with self.subTest(fase=type(fase).__name__):
                self.preparar(1)
                self.tick()
                tren = replace(self.lote(), fase=fase)
                self.estado = replace(self.estado, trenes=(tren,))
                # Sin APTO no se publica la rama de Armado ni se despacha una repetición.
                self.vistas = (replace(self.vistas[0], apto=False),)
                self.tick(decision=Decision("pausar", REPO, None, "pausar", None,
                                            "mantenimiento", self.ahora, "", None), pausa_id="")
                self.assertEqual(self.estado.pausa.motivo, "manual")
                self.ahora += 12 * 3600
                self.tick(decision=Decision("levantar", REPO, None, "levantar", None,
                                            "listo", self.estado.pausa.hasta - 1, "pausa", self.estado.pausa),
                          pausa_id="pausa")
                levantada = self.ahora
                self.assertIsNone(self.estado.pausa)
                self.assertEqual(type(self.lote().fase), type(fase))
                self.assertEqual(self.tick(tren_id=tren.id), ())
                self.assertIsNone(self.estado.entradas[0].ultimo_atasco)
                self.assertEqual(self.lote().fase_desde, levantada)
                if isinstance(fase, EsperandoCI):
                    self.assertEqual(self.lote().fase.desde, levantada)

    def test_ci_sin_resultado_relega_al_vencer_y_deja_pasar(self):
        self.preparar(2, solos=(1,))
        self.tick()
        self.candidato()
        anterior = self.lote()
        self.ahora = anterior.fase.desde + PLAZO_CI - 2
        self.assertEqual(self.tick(tren_id=anterior.id), ())
        self.assertEqual(self.lote(), anterior)
        efectos = self.tick(tren_id=anterior.id)
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertIsNone(self.estado.pausa)
        self.assertEqual([e.tipo for e in efectos], ["avisar-relegacion", "lote-relegado"])
        self.assertEqual(self.estado.entradas[0].ultimo_atasco.motivo, "ci-sin-resultado")
        self.tick()
        self.assertEqual(self.prs_lote(), (2,))

    def test_esperando_ci_fecha_el_primer_pendiente_tras_timeout(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        ci = dict(tren_id=tren.id, ci_recibo=recibo_ci(tren), costo_suite_sana_s=4000)
        self.tick(ci_candidato="ilegible", **ci)
        self.ahora = tren.fase.desde + PLAZO_CI
        self.tick(ci_candidato="pendiente", **ci)
        self.assertEqual(self.lote().fase, replace(tren.fase, desde=self.ahora))
        self.assertIsNone(self.estado.entradas[0].ultimo_atasco)
        self.ahora += PLAZO_CI
        self.tick(ci_candidato="pendiente", **ci)
        self.assertEqual(self.estado.entradas[0].ultimo_atasco.motivo, "ci-sin-resultado")
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertIsNone(self.lote().ancla_margen_ci)

    def test_alternancia_en_esperando_ci_agota_progreso_sin_atasco(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        ci = dict(tren_id=tren.id, ci_recibo=recibo_ci(tren), costo_suite_sana_s=300)
        for demora, lectura in ((20, "ilegible"), (300, "pendiente"), (1000, "ilegible"),
                                (2100, "pendiente"), (4000, "ilegible")):
            self.tick(ahora=tren.fase_desde + demora, ci_candidato=lectura, **ci)
            self.assertIsInstance(self.lote().fase, EsperandoCI)
        efectos = self.tick(ahora=tren.fase_desde + PLAZO_CI + 601, ci_candidato="pendiente", **ci)
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertEqual(json.loads(efectos[-1].datos[1])["motivo"], "plazo-progreso:lectura-incierta")
        self.assertIsNone(self.estado.entradas[0].ultimo_atasco)

    def test_solicitud_nueva_descarta_el_ancla_de_la_anterior(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        ci = dict(tren_id=tren.id, ci_recibo=recibo_ci(tren))
        self.tick(ci_candidato="ilegible", **ci)
        pausa = Pausa("infraestructura", detalle="ci-sin-resultado", relegable=False)
        self.estado = replace(self.estado, pausa=pausa)
        decision = Decision("reanudar", REPO, tren.id, "reanudar", None, "nueva solicitud",
                            10000, "pausa", pausa)
        self.tick(ahora=10000, decision=decision, pausa_id="pausa", **ci)
        self.assertEqual(self.lote().fase.solicitud, tren.fase.solicitud + 1)
        self.assertEqual(self.lote().fase.desde, 10000)
        self.assertIsNone(self.lote().ancla_margen_ci)

    def test_snapshot_esperando_ci_sin_relojes(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        snapshot = datos(self.estado)
        del snapshot["trenes"][0]["fase_desde"], snapshot["trenes"][0]["fase"]["desde"]
        self.estado = desde_datos(snapshot)
        tren = self.lote()
        self.tick(ahora=10000, tren_id=tren.id, ci_recibo=recibo_ci(tren), ci_candidato="pendiente")
        self.assertEqual((self.lote().fase_desde, self.lote().fase.desde), (10000, 10000))

    def test_ci_ilegible_agota_el_margen_sin_atribuir_ninguno_de_los_dos_atascos(self):
        self.preparar(2, solos=(1,))
        for intento in (1, 2):
            self.tick()
            self.assertEqual(self.prs_lote(), (1,))
            self.candidato()
            tren = self.lote()
            ci = dict(tren_id=tren.id, ci_recibo=recibo_ci(tren), ci_candidato="ilegible")
            self.assertEqual(self.tick(**ci), ())
            inicio = tren.fase.desde
            self.ahora = inicio + 2 * PLAZO_CI
            efectos = self.tick(**ci)
            self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
            self.assertEqual([e.tipo for e in efectos], ["avisar-relegacion", "lote-relegado"])
            self.assertEqual(json.loads(efectos[-1].datos[1])["motivo"],
                             "plazo-progreso:lectura-incierta")
            entrada = self.estado.entradas[0]
            self.assertEqual((entrada.relegaciones, entrada.ultimo_atasco), (0, None))
            if intento == 1:
                self.tick()
                self.assertEqual(self.prs_lote(), (2,))
                self.aterrizar()

    def test_ci_ilegible_en_promocion_reconcilia_el_push(self):
        self.preparar(1)
        self.tick()
        candidato = self.candidato()
        self.suite(Completo("verde"))
        tren = self.lote()
        ci = dict(tren_id=tren.id, ci_recibo=recibo_ci(tren))
        self.tick(ci_candidato="verde", **ci)
        self.tick(ci_candidato="ilegible", **ci)
        self.ahora += 3 * PLAZO_CI
        self.assertEqual(self.tick(ci_candidato="ilegible", **ci), ())
        self.assertIsInstance(self.lote().fase, Promoviendo)
        pendiente = self.estado
        for main, esperado in ((EnBase(candidato.B, candidato.C),
                                replace(pendiente.trenes[-1].fase, reintento_pendiente=True)),
                               (Aterrizado(candidato.B, candidato.C, candidato.arbol), Terminal("ATERRIZADO"))):
            with self.subTest(esperado=esperado):
                self.estado = pendiente
                efectos = self.tick(ci_candidato="ilegible", main=main, intento_promocion=1, **ci)
                self.assertEqual(self.lote().fase, esperado)
                self.assertFalse(any(e.tipo in ("promover", "devolver") for e in efectos))
                self.assertIsNone(self.estado.entradas[0].ultimo_atasco)

    def test_suite_vigente_en_curso_usa_solo_su_plazo_de_progreso(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        ci = dict(tren_id=tren.id, ci_recibo=recibo_ci(tren), costo_suite_sana_s=4000)
        self.tick(ci_candidato="verde", **ci)
        corriendo = self.lote()
        self.ahora = tren.fase.desde + 2 * PLAZO_CI
        self.assertEqual(self.tick(ci_candidato="ilegible", suite_de_ci_vigente=True, **ci), ())
        self.assertEqual(self.lote(), replace(corriendo, fase=replace(corriendo.fase, desde=None),
                                             ancla_margen_ci=tren.fase.desde))
        self.ahora = corriendo.fase_desde + 8000 + 2 * PLAZO_CI
        self.tick(ci_candidato="ilegible", suite_de_ci_vigente=True, **ci)
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertIsNone(self.estado.entradas[0].ultimo_atasco)

    def test_suite_roja_a_6225_con_repeticion_en_curso_a_8099(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        self.tick(ahora=tren.fase_desde + 6225, tren_id=tren.id, ci_candidato="verde",
                  ci_recibo=recibo_ci(tren), suite="suite.json",
                  resultado_suite=Completo("rojo", (FALLO,)), costo_suite_sana_s=2249)
        efectos = self.tick(ahora=tren.fase_desde + 8099, tren_id=tren.id, costo_suite_sana_s=2249)
        self.assertIsInstance(self.lote().fase, Diagnosticando)
        self.assertNotIn("lote-relegado", [e.tipo for e in efectos])

    def test_el_diagnostico_que_progresa_certifica_el_mismo_c(self):
        self.preparar(2)
        self.tick()
        candidato = self.candidato()
        tren = self.lote()
        reloj = dict(tren_id=tren.id, costo_suite_sana_s=3600, repeticiones_en_paralelo=True)
        verde = dict(ci_candidato="verde", ci_recibo=recibo_ci(tren))
        inicio = tren.fase_desde
        self.tick(ahora=inicio + 3500, **verde, **reloj)
        self.assertEqual(self.lote().fase_desde, inicio + 3500)
        fallo = replace(FALLO, duracion_s=700)
        self.tick(ahora=inicio + 9372, suite="origen.json", resultado_suite=Completo("rojo", (fallo,)),
                  **verde, **reloj)
        for objetivo, sha, instante in (("C", candidato.C, 10572), ("B", candidato.B, 10900)):
            pedido = self.lote().fase.pendiente
            self.assertEqual(pedido.objetivo, objetivo)
            resultado = replace(evidencia(pedido, falla=True, duracion=700).resultado,
                                sha=sha, origen_sha=candidato.C, base=candidato.B)
            self.tick(ahora=inicio + instante, reproduccion_id=pedido.id, repeticion=resultado, **reloj)
            if objetivo == "C":
                self.assertEqual(self.lote().fase_desde, inicio + instante)
                self.tick(ahora=inicio + 10801, **reloj)
                self.assertIsInstance(self.lote().fase, Diagnosticando)
        self.assertIsInstance(self.lote().fase, Certificado)
        self.assertEqual(self.lote().fase.C, candidato.C)

    def test_el_75_a_tiempo_no_mueve_el_vencimiento(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        self.tick(ahora=tren.fase_desde + 4000, tren_id=tren.id, ci_candidato="verde",
                  ci_recibo=recibo_ci(tren), suite="suite.json",
                  resultado_suite=Incompleto(75, "registro"), costo_suite_sana_s=300)
        self.assertIsInstance(self.lote().fase, Corriendo)
        self.assertEqual(self.lote().fase_desde, tren.fase_desde)
        self.tick(ahora=tren.fase_desde + 4201, tren_id=tren.id, costo_suite_sana_s=300)
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertIsNone(self.estado.entradas[0].ultimo_atasco)

    def test_levantar_pausa_despues_del_vencimiento_da_el_plazo_completo(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        self.estado = replace(self.estado, pausa=Pausa("manual"))
        self.ahora += 12 * 3600
        self.tick(decision=Decision("levantar", REPO, None, "levantar", None,
                                    "listo", self.ahora, "pausa", self.estado.pausa),
                  pausa_id="pausa")
        levantada = self.ahora
        self.assertEqual(self.lote().fase_desde, levantada)
        self.ahora += PLAZO_CI + 599
        verde = dict(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren),
                     costo_suite_sana_s=300)
        self.assertEqual([e.tipo for e in self.tick(**verde)], ["iniciar-suite"])
        self.assertEqual(self.lote().fase_desde, self.ahora)
        self.ahora += PLAZO_CI + 600
        self.tick(**verde)
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))

    def test_progreso_esperando_ci_verde_y_promocion_fuera_de_plazo(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        tren = self.lote()
        plazo = 2 * 800 + PLAZO_CI
        verde = dict(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren),
                     costo_suite_sana_s=800)
        self.ahora += plazo - 1
        self.assertEqual([e.tipo for e in self.tick(**verde)], ["iniciar-suite"])
        ancla = self.ahora
        self.assertEqual(self.lote().fase_desde, ancla)
        self.assertEqual([e.tipo for e in self.tick(**verde)], ["iniciar-suite"])
        self.assertEqual(self.lote().fase_desde, ancla)
        self.ahora = ancla + plazo
        efectos = self.tick(**verde)
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        evento = next(e for e in efectos if e.tipo == "lote-relegado")
        self.assertEqual(json.loads(evento.datos[1])["motivo"], "plazo-progreso:EsperandoCI")
        self.assertNotIn("iniciar-suite", [e.tipo for e in efectos])

        self.tick()
        self.candidato()
        self.suite(Completo("verde"))
        tren = self.lote()
        self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren))
        promoviendo = self.lote()
        self.ahora += 2 * plazo
        self.assertEqual(self.tick(tren_id=tren.id, ci_candidato="verde",
                                   ci_recibo=recibo_ci(promoviendo)), ())
        self.assertEqual(self.lote(), promoviendo)
        self.estado = replace(self.estado, pausa=Pausa("infraestructura",
                                                      detalle="pre-aterrizaje:ci-sin-resultado"))
        self.assertEqual(self.tick(tren_id=tren.id), ())
        self.assertIsNotNone(self.estado.pausa)
        self.assertEqual(self.lote(), promoviendo)

    def test_espera_en_fase_inicial_de_snapshot_viejo_empieza_al_primer_tick(self):
        self.preparar(1)
        self.tick()
        snapshot = datos(self.estado)
        snapshot["trenes"][0].pop("fase_desde", None)
        self.estado = desde_datos(snapshot)
        self.ahora += PLAZO_CI * 10
        self.assertEqual(self.tick(), ())
        self.assertIsInstance(self.lote().fase, Congelado)
        self.assertEqual(datos(self.lote()).get("fase_desde"), self.ahora)
        self.ahora += PLAZO_CI + 600 - 1
        self.assertEqual(self.tick(), ())
        self.assertIsInstance(self.lote().fase, Congelado)
        self.tick()
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))

    def test_rechazo_no_relanzable_conserva_la_pausa_tras_reabrir_el_snapshot(self):
        self.preparar(1)
        self.tick()
        self.candidato()
        self.assertEqual(self.suite(RechazoLanzador("coordinador.log", relanzable=False)), ())
        self.assertIsInstance(self.lote().fase, Corriendo)
        self.assertIs(datos(self.estado.pausa).get("relegable"), False)
        self.estado = desde_datos(datos(self.estado))
        self.assertEqual(self.tick(), ())
        self.assertEqual(self.estado.pausa.detalle, "lanzador-rechazo")

    def test_emergencia_excluye_al_aplazado_por_conflicto(self):
        self.preparar(2, solos=(1,))
        self.tick()
        self.atascar()
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.estado = replace(self.estado, entradas=(self.estado.entradas[0],
            replace(self.estado.entradas[1], aplazada_en_base=BASE)))
        self.tick()
        self.assertEqual(self.prs_lote(), (1,))

    def test_retencion_en_el_tick_del_atasco_conserva_fifo(self):
        self.preparar(2, solos=(1,))
        self.tick()
        self.candidato()
        admitida = self.estado.entradas[0].admitida
        tren = self.lote()
        self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren), suite="suite.json")
        self.assertIsInstance(self.lote().fase, Corriendo)
        self.vistas = (replace(self.vistas[0], apto=False), self.vistas[1])
        self.tick(tren_id=tren.id, suite="suite.json",
                  resultado_suite=RechazoLanzador("coordinador.log", "corrida-interrumpida"))
        self.assertEqual(self.lote().fase, Terminal("RELEGADO"))
        self.assertEqual(self.estado.entradas[0].admitida, admitida)

    def test_reingreso_limpia_la_marca_fifo_de_relegacion(self):
        self.preparar(2, solos=(1,))
        self.tick()
        admitida = self.estado.entradas[0].admitida
        self.atascar()
        self.tick()
        self.aterrizar()
        self.tick()
        self.assertEqual(self.prs_lote(), (1,))
        entrada = self.estado.entradas[0]
        self.assertEqual(entrada.admitida, admitida)
        self.assertEqual(entrada.relegada_en_base, "")
        self.candidato()
        tren = self.lote()
        self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren), suite="suite.json")
        self.assertIsInstance(self.lote().fase, Corriendo)
        self.vistas = (replace(self.vistas[0], apto=False), self.vistas[1])
        self.tick()
        self.assertIsNone(self.estado.entradas[0].admitida)

    def test_snapshot_compatible_y_un_evento_por_lote_ante_ticks_repetidos(self):
        self.preparar(2, solos=(1,))
        ledger = self.ledger()
        for e in self.estado.entradas:
            ledger.entregar(e.entrega, e.recibida)
        self.tick()
        self.candidato()
        anterior = datos(self.estado)
        entrada = anterior["entradas"][0]
        for campo in ("relegada_en_base", "relegaciones", "ultimo_atasco", "solo_por_atasco"):
            self.assertNotIn(campo, entrada)
        self.assertEqual(desde_datos(anterior), self.estado)
        ledger.guardar_paso(self.estado, (), self.ahora)
        tren = self.lote()
        obs = Observacion(self.ahora + 1, self.base, self.vistas, tren_id=tren.id,
                          ci_candidato="verde", ci_recibo=recibo_ci(tren), suite="suite.json",
                          resultado_suite=RechazoLanzador("coordinador.log", "cobertura-parcial-boat"))
        for _ in range(3):
            self.estado, efectos = paso(self.estado, obs)
            ledger.guardar_paso(self.estado, efectos, obs.ahora)
        eventos = [r for r in ledger.ultimos_eventos(REPO) if r["tipo"] == "lote-relegado"]
        self.assertEqual(len(eventos), 1)
        evento, = eventos
        self.assertEqual(json.loads(evento["payload"])["prs"], [1])
        self.assertEqual(ledger.estado(REPO), self.estado)
        self.assertEqual(datos(self.estado)["entradas"][0]["relegada_en_base"], self.base)
        avisos = [json.loads(r["payload"]) for r in ledger.outbox(REPO)
                  if json.loads(r["payload"])["tipo"] == "avisar-relegacion"]
        aviso, = avisos
        self.assertEqual(aviso["datos"][:2], [tren.id, self.estado.entradas[0].entrega.recibo])

    def test_aviso_es_idempotente_y_no_escribe_status(self):
        self.preparar(2)
        self.tick()
        efectos = self.atascar()
        avisos = [e for e in efectos if e.tipo == "avisar-relegacion"]
        self.assertEqual(len(avisos), 2)
        self.assertNotEqual(avisos[0].clave, avisos[1].clave)

        class GitHubFalso(EscritorGitHub):
            def __init__(self):
                self.comentarios = {}

            def api(self, endpoint, payload=None, paginado=False):
                self.assert_comentario(endpoint)
                if payload is None:
                    return [list(self.comentarios.get(endpoint.split("?", 1)[0], []))]
                dato = {**payload, "html_url": endpoint}
                self.comentarios.setdefault(endpoint, []).append(dato)
                return dato

            @staticmethod
            def assert_comentario(endpoint):
                if "/issues/" not in endpoint:
                    raise AssertionError(endpoint)

        escritor = GitHubFalso()
        for aviso in avisos * 2:
            resultado = escritor.ejecutar_feedback(aviso, self.estado, lambda *_: None)
            self.assertIsNone(resultado["status_sha"])
        self.assertEqual({endpoint: len(comentarios) for endpoint, comentarios
                          in escritor.comentarios.items()},
                         {f"repos/{REPO}/issues/{pr}/comments": 1 for pr in (1, 2)})
        for comentario, in escritor.comentarios.values():
            texto = comentario["body"]
            self.assertIn("No hace falta hacer nada", texto)
            self.assertIn("ci-sin-resultado", texto)
            self.assertIn(BASE, texto)
            self.assertIn('"referencia"', texto)
            self.assertNotIn("coordinador.log", texto)

    def test_reingreso_exige_ci_y_suite_verdes_del_nuevo_candidato(self):
        self.preparar(2, solos=(1,))
        self.tick()
        viejo = self.candidato()
        ci_viejo = recibo_ci(self.lote())
        self.suite(RechazoLanzador("coordinador.log", "corrida-interrumpida"))
        self.tick()
        self.aterrizar()
        self.tick()
        nuevo = self.candidato()
        tren = self.lote()
        self.assertNotEqual(nuevo.C, viejo.C)
        self.assertEqual(nuevo.B, self.base)
        self.assertNotEqual(recibo_ci(tren), ci_viejo)
        self.assertEqual(self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=ci_viejo,
                                   suite="vieja.json", resultado_suite=Completo("verde")), ())
        self.assertIsInstance(self.lote().fase, EsperandoCI)
        estado_nuevo = self.estado
        efectos = self.suite(Completo("rojo", (FALLO,)))
        self.assertIsInstance(self.lote().fase, Diagnosticando)
        self.assertNotIn("promover", [e.tipo for e in efectos])
        efectos = self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren))
        self.assertNotIn("promover", [e.tipo for e in efectos])
        # Sobre el mismo candidato nuevo, un resultado completo verde sí certifica.
        self.estado = estado_nuevo
        self.suite(Completo("verde"))
        certificado = self.lote()
        self.assertIsInstance(certificado.fase, Certificado)
        self.assertEqual(certificado.fase.C, nuevo.C)
        efectos = self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(certificado))
        self.assertEqual([e.tipo for e in efectos], ["promover"])
        self.assertEqual(self.lote().fase.certificado.C, nuevo.C)
