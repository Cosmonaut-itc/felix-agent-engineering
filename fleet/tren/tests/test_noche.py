"""Expedientes públicos, sólo con ledger y guardia sintéticos."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from unittest.mock import patch

from test_tren import Aislado, BASE, HEAD, REPO, cli, entrega, vista
from dominio import (Admitido, BloqueoPrevia, Candidato, Certificado, Corriendo,
                     Decision, Entrada, EsperandoCI, Estado, Motivo, Observacion,
                     Pausa, Promoviendo, Retenido, Terminal, Tren, paso, recibo_ci, relegar)
import guardia
import ventanas
from ledger import EventosHistoria, directorio_estado

H = 3600
T = datetime(2025, 12, 16, 5, tzinfo=timezone.utc).timestamp()
NOCHE = ("--noche", "2025-12-15")
OTRO = "example/otro"
MANUAL = Pausa("manual")
PRIVADO = "/tmp/PRIVADO\n--token"
JUICIO = Pausa("necesita-juicio", detalle="confirmacion-candidato:" + PRIVADO)


def lote(pausa=JUICIO):
    entradas = tuple(Entrada(entrega(pr), T, Admitido(), tren=PRIVADO) for pr in (1, 2))
    tren = Tren(PRIVADO, tuple(e.entrega.recibo for e in entradas),
                Corriendo(Candidato(BASE, (), "c" * 40, "d" * 40), ""))
    return Estado(REPO, entradas, (tren,), pausa)


class Lectura(Aislado):
    def setUp(self):
        super().setUp()
        os.environ["XDG_CONFIG_HOME"] = str(self.home / "config")
        self.registro = self.home / "config/pao-tren/inscritos"
        self.registro.parent.mkdir(parents=True)
        self.registro.write_text(REPO + " activo\n")
        self.db = self.ledger()

    def paso(self, horas, pausa=None, repo=REPO, entradas=()):
        self.db.guardar_paso(Estado(repo, entradas, pausa=pausa), (), T + horas * H)

    def leer(self, *args):
        salida = self.cli("noche", *(args or NOCHE))
        self.assertEqual(salida.returncode, 0, salida.stderr + salida.stdout)
        self.assertNotIn("PRIVADO", salida.stdout + salida.stderr)
        return json.loads(salida.stdout)

    def error(self, *args):
        salida = self.cli("noche", *args)
        self.assertEqual(salida.returncode, 2)
        self.assertNotIn("PRIVADO", salida.stdout + salida.stderr)
        self.assertIn("error", json.loads(salida.stdout))


class NocheTests(Lectura):
    def test_noche_vigente_y_sin_escrituras(self):
        for i in range(48):
            self.paso(i / 6)
        ruta = directorio_estado()
        def huella():
            return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in ruta.rglob("*") if p.is_file()}
        estado = self.cli("estado", "--repo", REPO).stdout
        antes = huella()
        informe = self.leer()
        self.assertEqual(antes, huella())
        self.assertEqual(estado, self.cli("estado", "--repo", REPO).stdout)
        self.assertEqual(informe["desde"], T)
        self.assertEqual(informe["hasta"], T + 8 * H)
        self.assertEqual(informe["casos"], [])
        self.assertEqual(informe["carril_s"], 0)
        self.assertEqual(informe["repos"][REPO]["operador"], "vigente")

    def test_uniones_dos_repos_y_corte(self):
        self.registro.write_text(REPO + "\n" + OTRO + "\n")
        self.paso(-1, MANUAL)
        self.paso(2, MANUAL, OTRO)
        self.paso(4)
        self.paso(6, repo=OTRO)
        self.paso(8, MANUAL)
        informe = self.leer()
        self.assertEqual((informe["carril_s"], informe["reloj_s"]), (8 * H, 6 * H))
        self.assertEqual([c["estado"] for c in informe["casos"]], ["resuelto"] * 2)
        self.assertEqual(informe["repos"][REPO]["carril_s"], 4 * H)

    def test_antiguedad_extension_y_foto_atrasada(self):
        self.paso(-72, MANUAL)
        self.paso(4, replace(MANUAL, hasta=T + 6 * H))
        self.paso(3)
        self.paso(8)
        informe = self.leer()
        caso, = informe["casos"]
        self.assertEqual(caso["edad_s"], 80 * H)
        self.assertIsNone(caso["resuelto"])
        self.assertEqual(informe["carril_s"], 8 * H)
        self.assertTrue(informe["repos"][REPO]["parcial"])

    def test_retenciones_sin_carril_y_datos_incompletos(self):
        entradas = tuple(Entrada(entrega(i), T, Retenido(m)) for i, m in enumerate(
            (Motivo.CI, Motivo.CUSTODIA, Motivo.INCIERTO, Motivo.PILOTO), 1))
        self.paso(0, entradas=entradas)
        self.paso(1, entradas=(replace(entradas[0], admision=Retenido(Motivo.INCIERTO)),))
        informe = self.leer()
        self.assertEqual(informe["carril_s"], 0)
        self.assertEqual([c["estado"] for c in informe["casos"]], ["retenido", "autorizacion"])
        caso, = self.leer(*NOCHE, "--repo", REPO, "--pr", "1")["casos"]
        self.assertEqual(caso["retencion_s"], 8 * H)
        self.assertIsNone(caso["intentos"]["agente"])

    def test_guardia_no_suple_operador_ni_resuelve(self):
        self.db.guardar_paso(lote(), (), T + 7 * H)
        identidad = self.db.pausa_id(REPO)
        ruta = guardia.ruta_estado(REPO)
        ruta.parent.mkdir()
        g = guardia.cargar(ruta)
        lectura = guardia.leer(REPO, T + 7 * H, {})
        guardia.observar(g, lectura["casos"][0], lectura, T + 7 * H + 10)
        ep = g["episodios"][identidad]
        ep.update(intentos=1, aviso="reservado", reservado_en=T + 7 * H + 60,
                  detalle=PRIVADO, cerrado=True)
        g["ultima_pasada"] = T + 8 * H - 1
        ruta.write_text(json.dumps(g))
        informe = self.leer()
        salud = informe["repos"][REPO]
        self.assertEqual(salud["operador"], "vencido")
        self.assertEqual(salud["ultimo_tick"], T + 7 * H)
        self.assertEqual(salud["ultima_pasada"], g["ultima_pasada"])
        caso, = informe["casos"]
        self.assertEqual(caso["aviso"], "incierto")
        self.assertEqual(caso["intentos"]["agente"], 1)
        self.assertIsNone(caso["resuelto"])
        for bruto in ("{", '{"version":2}', json.dumps(dict(g, ultima_pasada=T + 9 * H)),
                      json.dumps(dict(g, episodios={identidad: dict(ep, detectado=T - H)}))):
            ruta.write_text(bruto)
            actual, = self.leer()["casos"]
            self.assertIsNone(actual["intentos"]["agente"])

    def test_decision_y_evidencia_filtrada(self):
        self.db.guardar_paso(lote(), (), T)
        self.db.registrar_decision(Decision("a", REPO, PRIVADO, "absolver", None,
                                           PRIVADO, T + 10, self.db.pausa_id(REPO), JUICIO))
        self.db.guardar_paso(lote(), (), T + 30)
        informe = self.leer(*NOCHE, "--repo", REPO, "--pr", "2")
        caso, = informe["casos"]
        self.assertEqual(caso["decision"], "registrada")
        self.assertEqual(caso["responsable"], "operador")
        self.assertEqual(caso["avance"], T + 10)
        self.paso(2, entradas=(Entrada(entrega(3), T, Retenido(Motivo.CI)),))
        ajeno = next(c for c in self.leer()["casos"] if c["prs"] == [3])
        self.error("--lectura", informe["cursor"], "--evidencia", ajeno["id"])
        self.error("--lectura", informe["cursor"], "--evidencia", PRIVADO)
        exp = self.leer("--lectura", informe["cursor"], "--evidencia", caso["id"])
        self.assertEqual(exp["id"], caso["id"])
        self.assertEqual(exp["cronologia"][-1]["hecho"], "registrada")

    def test_relegacion_y_seguimiento_de_todos_los_recibos(self):
        estado = lote(Pausa("infraestructura", detalle="lanzador-rechazo"))
        self.db.guardar_paso(estado, (), T)
        aparte, efectos = relegar(estado, estado.trenes[0], estado.pausa.detalle)
        self.db.guardar_paso(aparte, efectos, T + H)
        uno, dos = aparte.entradas
        nuevo = replace(estado.trenes[0], id="nuevo", recibos=(uno.entrega.recibo,))
        uno = replace(uno, tren=nuevo.id, relegada_en_base="")
        vuelta = replace(aparte, entradas=(uno, dos), trenes=aparte.trenes + (nuevo,))
        self.db.guardar_paso(vuelta, (), T + 2 * H)
        informado = self.leer()
        caso, = informado["casos"]
        self.assertEqual((informado["carril_s"], caso["seguimiento_s"]), (H, 7 * H))
        self.assertEqual(caso["pendientes"], [2])
        self.assertIsNone(caso["resuelto"])
        dos = replace(dos, terminal=Terminal("DEVUELTO"))
        self.db.guardar_paso(replace(vuelta, entradas=(uno, dos)), (), T + 3 * H)
        actual, = self.leer("--cambios-desde", informado["cursor"])["casos"]
        self.assertEqual(actual["resuelto"], T + 3 * H)
        self.assertEqual((actual["regresos"], actual["terminales"]), ([1], [2]))

    def test_relegacion_sin_efecto_no_acredita_liberacion(self):
        estado = lote()
        self.db.guardar_paso(estado, (), T)
        aparte, _ = relegar(estado, estado.trenes[0], estado.pausa.detalle)
        self.db.guardar_paso(aparte, (), T + H)
        caso, = self.leer()["casos"]
        self.assertIsNone(caso["liberado"])
        self.assertIsNone(caso["resuelto"])

    def test_avisar_no_cierra_ni_cuenta_como_juicio(self):
        self.db.guardar_paso(lote(), (), T)
        identidad = self.db.pausa_id(REPO)
        with self.db.transaccion():
            self.db.evento(REPO, "guardia-escalo", T + 5, {
                "clave": identidad, "causa": guardia.llave_pausa(JUICIO),
                "aviso": "entregado", "detalle": PRIVADO})
        caso, = self.leer()["casos"]
        self.assertEqual(caso["aviso"], "entregado")
        self.assertIsNone(caso["resuelto"])
        self.assertIsNone(caso["intentos"]["juicio"])
        self.assertNotIn("PRIVADO", caso["causa"])

    def test_actuacion_entre_lecturas_no_equivale_a_decision_ni_resolucion(self):
        self.db.guardar_paso(lote(), (), T)
        inicial = self.leer()
        with self.db.transaccion():
            self.db.evento(REPO, "guardia-actuo", T + H, {
                "clave": self.db.pausa_id(REPO), "causa": guardia.llave_pausa(JUICIO),
                "resultado": "juicio-ejecutado", "argv": [PRIVADO]})
        actual, = self.leer("--cambios-desde", inicial["cursor"])["casos"]
        self.assertEqual(actual["actuacion"], "juicio-ejecutado")
        self.assertIsNone(actual["decision"])
        self.assertIsNone(actual["resuelto"])
        self.assertEqual(actual["id"], inicial["casos"][0]["id"])

    def test_cambia_el_lote_y_se_conserva_la_causa_normalizada(self):
        inicial = lote()
        self.db.guardar_paso(inicial, (), T)
        nuevo = replace(inicial.trenes[0], id="otro")
        actualizado = replace(inicial, entradas=tuple(replace(e, tren=nuevo.id)
                              for e in inicial.entradas),
                              trenes=(replace(inicial.trenes[0], fase=Terminal("REARMAR")), nuevo))
        self.db.guardar_paso(actualizado, (), T + H)
        a, b = self.leer()["casos"]
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(a["causa"], b["causa"])
        self.assertEqual(a["resuelto"], T + H)
        self.assertIsNone(b["resuelto"])

    def test_reinicio_altas_y_cierres_mismo_segundo_y_sustitucion(self):
        self.paso(-1)
        cursor = self.leer()["cursor"]
        for pausa in (MANUAL, None, MANUAL, None):
            self.paso(1, pausa)
        informe = self.leer("--cambios-desde", cursor)
        self.assertEqual(len({c["id"] for c in informe["casos"]}), 2)
        self.assertEqual(self.leer("--cambios-desde", informe["cursor"])["casos"], [])
        self.error("--cambios-desde", cursor + "x")
        self.error("--cambios-desde", cursor, "--repo", REPO)
        self.db.db.execute("UPDATE event_rows SET instante=instante+1 WHERE seq=1")
        self.error("--cambios-desde", cursor)

    def test_corte_movil_y_escritor_entre_tramos(self):
        self.paso(0, MANUAL)
        def consultar(ahora, *args):
            codigo, resultado = cli.ejecutar(cli.parser().parse_args(["noche", *args]), ahora=ahora)
            self.assertEqual(codigo, 0)
            return resultado
        inicial = consultar(T + H, "--desde", "2025-12-16T05:00:00Z")
        self.assertEqual(inicial["carril_s"], H)
        original = EventosHistoria.tramos
        def escribir(historia):
            for tramo in original(historia):
                self.paso(1.5)
                yield tramo
        with patch.object(EventosHistoria, "tramos", escribir):
            segundo = consultar(T + 2 * H, "--cambios-desde", inicial["cursor"])
        self.assertEqual(segundo["casos"], [])
        self.assertEqual(segundo["carril_s"], 2 * H)
        cierre, = consultar(T + 3 * H, "--cambios-desde", segundo["cursor"])["casos"]
        self.assertEqual(cierre["resuelto"], T + 1.5 * H)

    def test_sombra_ambiguo_sin_datos_y_filtros_invalidos(self):
        self.registro.write_text(REPO + " sombra\n" + REPO + "\n" + OTRO + " sombra\nexample/vacio\n")
        repos = self.leer()["repos"]
        self.assertEqual(repos[REPO]["modo"], "ambiguo")
        self.assertEqual(repos[OTRO]["modo"], "sombra")
        self.assertEqual(repos["example/vacio"]["operador"], "desconocido")
        for args in (("--desde", "2025-12-16T05:00:00"), (*NOCHE, "--pr", "1"),
                     (*NOCHE, "--repo", "example/no"), (*NOCHE, "--repo", OTRO, "--pr", "0"),
                     (*NOCHE, "--desde", "2025-12-16T05:00:00Z"), ("--privado", PRIVADO)):
            self.error(*args)
        os.environ["XDG_STATE_HOME"] = str(self.home / "ausente")
        self.error(*NOCHE)
        self.assertFalse(directorio_estado().exists())

    def test_retencion_nueva_mismo_segundo_y_lectura_revocada(self):
        retenida = Entrada(entrega(1), T, Retenido(Motivo.CONFLICTO))
        for e in (retenida, replace(retenida, admision=Admitido()), retenida):
            self.paso(0, entradas=(e,))
        informe = self.leer("--desde", "2025-12-16T05:00:00Z", "--hasta", "2025-12-16T13:00:00Z")
        a, b = informe["casos"]
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(a["resuelto"], T)
        self.assertEqual(b["retencion_s"], 8 * H)
        self.registro.write_text(REPO + " sombra\n")
        self.error("--lectura", informe["cursor"], "--evidencia", a["id"])

    @patch("ledger.TRAMO_EVENTOS", 1)
    def test_foto_compacta_y_cierre_al_borde(self):
        from test_foto_compacta import cerrados
        estado = cerrados(2)
        self.db.guardar_paso(estado, (), T - 48 * H)
        self.db.guardar_paso(replace(estado, pausa=MANUAL), (), T)
        self.db.guardar_paso(estado, (), T + 8 * H)
        self.assertTrue(self.db.db.execute("SELECT 1 FROM archivo_fotos").fetchone())
        self.assertEqual(self.leer()["carril_s"], 8 * H)


class SeguimientoTests(Lectura):
    def guardar(self, estado, segundos, efectos=()):
        self.db.guardar_paso(estado, efectos, T + segundos)

    def corte(self, segundos, *args):
        return self.leer("--desde", ventanas.utc(T), "--hasta", ventanas.utc(T + segundos), *args)

    def cambios(self, informe):
        return self.leer("--cambios-desde", informe["cursor"])["casos"]

    def hechos(self, informe):
        caso, = informe["casos"]
        return self.leer("--lectura", informe["cursor"], "--evidencia", caso["id"])["cronologia"]

    def test_relegacion_en_el_mismo_paso(self):
        inicial = lote(None)
        candidato = Candidato(BASE, tuple((i, HEAD, "c"*40) for i in (1, 2)), "c"*40, "d"*40)
        tren = replace(inicial.trenes[0], fase=EsperandoCI(candidato, T), fase_desde=T)
        s = replace(inicial, trenes=(tren,))
        for t in range(0, H, 600):
            self.guardar(s, t)
        antes = self.corte(4200)
        s, fx = paso(s, Observacion(T + H, BASE, (vista(), vista(2)), tren_id=tren.id,
                                    ci_recibo=recibo_ci(tren), ci_candidato="pendiente"))
        self.assertIsNone(s.pausa)
        self.assertEqual(s.trenes[0].fase, Terminal("RELEGADO"))
        self.guardar(s, H, fx)
        informe = self.corte(4200)
        self.assertEqual(len(informe["casos"]), 1)
        caso, = informe["casos"]
        self.assertEqual((caso["pendientes"], caso["seguimiento_s"]), ([1, 2], 600))
        self.assertEqual((informe["carril_s"], informe["reloj_s"]), (0, 0))
        self.assertEqual(self.cambios(antes), [dict(caso, cambio="alta")])
        self.assertEqual(self.corte(4200, "--repo", REPO, "--pr", "2")["casos"], [caso])
        self.assertEqual(self.hechos(informe)[-1]["hecho"], "liberado")
        self.db.close()
        self.db = self.ledger()
        self.guardar(s, 4200)
        self.assertEqual(self.cambios(informe), [])
        tarde = self.leer("--desde", ventanas.utc(T+3900), "--hasta", ventanas.utc(T+4500))
        self.assertEqual(tarde["casos"][0]["seguimiento_s"], 600)
        uno, dos = s.entradas
        nuevo = replace(tren, id="nuevo", recibos=(uno.entrega.recibo,))
        vuelve = replace(uno, tren=nuevo.id, relegada_en_base="")
        s = replace(s, entradas=(vuelve, dos), trenes=s.trenes + (nuevo,))
        self.guardar(s, 4500)
        self.assertEqual(self.corte(4800)["casos"][0]["pendientes"], [2])
        s = replace(s, entradas=(vuelve, replace(dos, terminal=Terminal("DEVUELTO"))))
        self.guardar(s, 4800)
        self.db.db.execute("UPDATE outbox SET estado='completo'")
        self.guardar(s, 30*H)
        self.assertTrue(self.db.db.execute("SELECT 1 FROM archivo_fotos").fetchone())
        cerrado, = self.corte(31*H)["casos"]
        self.assertEqual((cerrado["regresos"], cerrado["terminales"], cerrado["resuelto"]),
                         ([1], [2], T+4800))

    def test_relegacion_duplicada_no_acredita(self):
        s = lote(Pausa("infraestructura", detalle="lanzador-rechazo"))
        self.guardar(s, 0)
        nuevo, fx = relegar(s, s.trenes[0], s.pausa.detalle)
        with self.db.transaccion():
            self.db.evento(REPO, "lote-relegado", T+60, json.loads(fx[-1].datos[1]))
        self.guardar(nuevo, 60, fx)
        caso, = self.corte(600)["casos"]
        self.assertTrue(caso["incompleto"])
        self.assertIsNone(caso["liberado"])

    def test_admision_bajo_pausa(self):
        s = Estado(REPO, (Entrada(entrega(), T),), pausa=replace(MANUAL, hasta=T+1800))
        for t, v in [(0, vista(ci="pendiente")), (120, vista(sensible=True)),
                     (240, vista(sensible=True, autorizado=True))]:
            s, fx = paso(s, Observacion(T+t, BASE, (v,)))
            self.guardar(s, t, fx)
        self.assertCountEqual([(c["causa"], c["resuelto"]) for c in self.corte(600)["casos"]],
                              [("manual", None), ("ci-no-verde", T+120), ("merge-ready", T+240)])

    def test_etapa_no_cierra_una_pausa_oculta(self):
        s = lote()
        self.guardar(s, 0)
        entrada = Entrada(entrega(3), T, Retenido(Motivo.CI))
        etapa = replace(s, pausa=Pausa("etapa-1"), entradas=s.entradas + (entrada,))
        self.guardar(etapa, 60)
        self.guardar(replace(etapa, entradas=s.entradas + (replace(entrada, admision=Admitido()),)), 90)
        self.assertCountEqual([(c["causa"], c["resuelto"]) for c in self.corte(600)["casos"]],
                              [("necesita-juicio:confirmacion-candidato", None), ("etapa-1", None),
                               ("ci-no-verde", T+90)])

    def test_expulsion_del_head_nuevo(self):
        vieja = Entrada(entrega(), T-120, Retenido(Motivo.INFRAESTRUCTURA))
        tren = Tren("anterior", (vieja.entrega.recibo,), Terminal("RELEGADO"))
        self.guardar(Estado(REPO, (vieja,), (tren,), relegaciones_sin_atribucion=((1, 2),)), -60)
        nueva = entrega(head="d"*40)
        self.db.entregar(nueva, T)
        obs = Observacion(T, BASE, (vista(head=nueva.head),))
        s, fx = paso(self.db.estado(REPO, operativo=True), obs)
        self.guardar(s, 0, fx)
        antes = self.corte(600)
        d = Decision("id", REPO, None, "expulsar", 1, PRIVADO, T+60, "", None)
        self.db.registrar_decision(d)
        s, fx = paso(s, replace(obs, ahora=T+60, decision=d, pausa_id=""))
        self.guardar(s, 60, fx)
        caso, = self.cambios(antes)
        self.assertEqual((caso["cambio"], caso["resuelto"]), ("resolucion", T+60))
        self.assertEqual(caso["decision"], "aplicada")

    def test_incierto_inicial_y_recuperacion(self):
        s = Estado(REPO, (Entrada(entrega(), T),))
        for t in (0, 60, 120, 240):
            s, fx = paso(s, Observacion(T+t, BASE, (vista(sensible=True, completa=t in (60, 240)),)))
            self.guardar(s, t, fx)
        with self.subTest("inicial"):
            inicial = self.corte(60)
            self.assertEqual(inicial["casos"], [])
            self.assertTrue(inicial["repos"][REPO]["parcial"])
        self.assertEqual(self.corte(240)["casos"][0]["accion"], "verificar-evidencia")
        informe = self.corte(600)
        caso, = informe["casos"]
        self.assertTrue(informe["repos"][REPO]["parcial"])
        self.assertEqual(caso["inicio"], T+60)
        self.assertEqual((caso["accion"], caso["responsable"]), ("autorizar-head", "responsable-del-repo"))
        posterior = self.leer("--desde", ventanas.utc(T+240), "--hasta", ventanas.utc(T+600))
        self.assertFalse(posterior["repos"][REPO]["parcial"])

    def test_ventana_vencida_y_renovada(self):
        tren = Tren("lote", (entrega().recibo,), Promoviendo(Certificado("c"*40, "d"*40, "suite", "verde", BASE)))
        s = Estado(REPO, (Entrada(entrega(), T, Admitido(), T, tren=tren.id),), (tren,))
        self.guardar(s, 0)
        s, fx = paso(s, Observacion(T+120, BASE, (vista(),), tren_id=tren.id, intento_promocion=1,
                                    main=BloqueoPrevia(BASE, "c"*40, "ventana-vencida")))
        self.guardar(s, 120, fx)
        caso, = self.corte(600)["casos"]
        self.assertTrue(caso["causa"].endswith("ventana-vencida"))
        self.assertEqual(caso["accion"], "renovar-autorizacion-head-y-reanudar")
        self.ventana(180, 480)
        self.assertEqual(self.corte(300)["casos"][0]["accion"], "reanudar")
        self.assertEqual(self.corte(600)["casos"][0]["accion"], caso["accion"])

    def ventana(self, inicio, fin, doble=False):
        datos = dict(pr=1, head=HEAD, inicio=ventanas.utc(T+inicio), fin=ventanas.utc(T+fin),
                     main=BASE, apto_doble=doble)
        ventanas.registrar(REPO, [("ventana-dada", datos)], T+inicio)

    def test_autorizacion_entre_ticks(self):
        e = Entrada(entrega(), T, Retenido(Motivo.MERGE_READY))
        permiso = dict(pr=1, head=HEAD, apto=PRIVADO, con_ventana=False)
        tipo = "autorizado-apto-doble"
        ventanas.registrar(REPO, [(tipo, permiso)], T)
        self.guardar(Estado(REPO, (e,)), 0)
        antes = self.corte(600)
        for repo, d in [(OTRO, permiso), (REPO, dict(permiso, pr=2)), (REPO, dict(permiso, head=BASE)),
                        (REPO, dict(pr=1, head=HEAD))]:
            ventanas.registrar(repo, [(tipo, d)], T+60)
        self.assertEqual(self.cambios(antes), [])
        ventanas.registrar(REPO, [(tipo, permiso)], T+180)
        self.assertEqual(self.corte(180)["casos"][0]["accion"], "autorizar-head")
        delta = self.cambios(antes)
        self.assertEqual(len(delta), 1)
        self.assertEqual((delta[0]["cambio"], delta[0]["accion"]), ("actualizacion", "confirmar-admision"))
        self.assertEqual(delta[0]["avance"], T+180)
        self.assertIsNone(delta[0]["resuelto"])
        self.assertEqual(self.hechos(self.corte(600))[-1]["hecho"], "autorizacion-registrada")
        self.guardar(Estado(REPO, (replace(e, admision=Admitido()),)), 240)
        self.guardar(Estado(REPO, (e,)), 300)
        self.assertEqual(self.corte(600)["casos"][-1]["accion"], "autorizar-head")
        ventanas.registrar(REPO, [(tipo, dict(permiso, con_ventana=True))], T+360)
        self.ventana(360, 480, True)
        self.assertEqual(self.corte(420)["casos"][-1]["accion"], "confirmar-admision")
        self.assertEqual(self.corte(600)["casos"][-1]["accion"], "renovar-autorizacion-head")
        self.ventana(490, 720)
        self.assertEqual(self.corte(600)["casos"][-1]["accion"], "confirmar-admision")

    def guardia_agotada(self, s):
        for t in (0, 600, 1200, 1440):
            self.guardar(s, t)
        ruta = guardia.ruta_estado(REPO)
        ruta.parent.mkdir(exist_ok=True)
        g = guardia.cargar(ruta)
        config = {"guardia": {"agente": ["simulado"]}}
        cfg = guardia.ajustes(config)
        for t in (T+1500, T+1620):
            efectos = guardia.Efectos(notificar=lambda msg: None, lanzar=lambda *a: (1, ""),
                                       juicio=self.fail, reloj=lambda: t)
            lectura = guardia.leer(REPO, t, g["rachas"])
            caso, = lectura["casos"]
            guardia.observar(g, caso, lectura, t)
            rep = guardia.atender(REPO, config, cfg, caso, g, ruta, t, efectos, False)
            self.assertEqual(rep["accion"], "lanzar")
            g["ultima_pasada"] = t
            guardia.guardar(ruta, g, t)
        ep = g["episodios"][caso["clave"]]
        self.assertEqual(guardia.decidir(caso, ep, {}, cfg, T+1799, False), "atendido")
        antes = self.corte(1800)
        g["ultima_pasada"] = T+1900
        guardia.guardar(ruta, g, T+1900)
        despues = self.corte(1800)
        for estado, informe in [("vivo", antes), ("posterior", despues)]:
            with self.subTest(estado):
                c, = informe["casos"]
                self.assertEqual(c["intentos"], dict(agente=2, juicio=None))
                self.assertEqual(c["aviso"], "entregado")
                self.assertIsNone(c["resuelto"])
                self.assertEqual(c["responsable"], "sesion")
        self.assertEqual(sum(h["hecho"] == "intento-agente" for h in self.hechos(antes)), 2)
        self.assertEqual(self.cambios(antes), [])

    def test_guardia_retencion(self):
        e = Entrada(entrega(), T, Retenido(Motivo.INFRAESTRUCTURA))
        self.guardia_agotada(Estado(REPO, (e,), relegaciones_sin_atribucion=((1, 2),)))

    def propuesta(self, codigos, *, fallo=True, retencion=False, escalar=False):
        if retencion:
            e = Entrada(entrega(), T, Retenido(Motivo.INFRAESTRUCTURA))
            estado = Estado(REPO, (e,), relegaciones_sin_atribucion=((1, 2),))
        else:
            e = Entrada(entrega(), T, Admitido(), T, tren="lote")
            candidato = Candidato(BASE, ((1, HEAD, "c"*40),), "c"*40, "d"*40)
            tren = Tren("lote", (e.entrega.recibo,), Corriendo(candidato, "suite"))
            estado = Estado(REPO, (e,), (tren,), JUICIO)
        for t in (0, 600, 1200, 1440):
            self.guardar(estado, t)
        ruta = guardia.ruta_estado(REPO)
        ruta.parent.mkdir(exist_ok=True)
        config = {"guardia": {"agente": ["simulado"]}}
        llamadas, juicios, avisos = [], [], []

        def lanzar(*args):
            llamadas.append(t)
            if fallo and len(llamadas) == 1:
                return 1, ""
            decision, pr = next(p for p in sorted(caso["admitidas"]) if p[0] in caso["permitidas"])
            cmd = ["juicio", "--repo", REPO, "--decision", decision, "--motivo", PRIVADO]
            if pr:
                cmd.extend(["--pr", str(pr)])
            accion = "escalar" if escalar else "juicio"
            propuesta = dict(accion=accion, comando=cmd, motivo=PRIVADO)
            return 0, json.dumps(dict(type="result", is_error=False, result=json.dumps(propuesta)))

        def juzgar(argv):
            juicios.append(t)
            return codigos[len(juicios)-1], {"error": "tren-terminal"}

        tiempos = ([1519] if fallo else []) + [1642 + i*35 for i in range(max(1, len(codigos)))]
        anterior = self.corte(1800)
        for segundo in tiempos:
            t = T + segundo
            g = guardia.cargar(ruta)
            lectura = guardia.leer(REPO, t, g["rachas"])
            caso, = lectura["casos"]
            guardia.observar(g, caso, lectura, t)
            efectos = guardia.Efectos(avisos.append, lanzar, juzgar, lambda: t)
            guardia.atender(REPO, config, guardia.ajustes(config), caso, g, ruta, t, efectos, False)
            g["ultima_pasada"] = t
            guardia.guardar(ruta, g, t)
            cambio, = self.cambios(anterior)
            self.assertEqual(cambio["cambio"], "actualizacion")
            anterior = self.corte(1800)
            self.assertEqual(self.cambios(anterior), [])
        n = 2 if fallo else 1
        self.assertEqual((len(llamadas), len(juicios)), (n, len(codigos)))
        self.assertEqual(len(avisos), int(escalar or codigos[-1] != 0))
        vivo, = anterior["casos"]
        self.assertEqual(vivo["intentos"], dict(agente=n, juicio=len(codigos) or None))
        g["ultima_pasada"] = T + 1900
        guardia.guardar(ruta, g, T + 1900)
        for copia in ("posterior", "ausente"):
            if copia == "ausente":
                ruta.rename(ruta.with_suffix(".apartado"))
            with self.subTest(copia=copia, campo="delta"):
                self.assertEqual(self.cambios(anterior), [])
            with self.subTest(copia=copia, campo="historia"):
                filtrado = self.corte(1800, "--repo", REPO, "--pr", "1")
                c, = filtrado["casos"]
                self.assertEqual(c["id"], vivo["id"])
                self.assertEqual(c["intentos"], dict(agente=n, juicio=None))
                self.assertEqual(c["aviso"], "entregado" if avisos else None)
                self.assertEqual(c["responsable"], "sesion" if avisos else "guardia")
                self.assertEqual(self.hechos(anterior), self.hechos(filtrado))
                self.assertEqual(sum(h["hecho"] == "intento-agente" for h in self.hechos(filtrado)), n)

    def test_propuesta_rechazada_tras_fallo(self):
        self.propuesta([1])

    def test_propuesta_aceptada_tras_candado(self):
        self.propuesta([75, 75, 0])

    def test_propuesta_unica_en_retencion(self):
        self.propuesta([75, 1], fallo=False, retencion=True)

    def test_propuesta_escalar(self):
        self.propuesta([], escalar=True)

    def test_propuesta_sin_evento_y_aviso_tardio(self):
        self.guardar(lote(), 0)
        ruta = guardia.ruta_estado(REPO)
        ruta.parent.mkdir(exist_ok=True)
        g = guardia.cargar(ruta)
        lectura = guardia.leer(REPO, T+60, {})
        caso, = lectura["casos"]
        guardia.observar(g, caso, lectura, T+60)
        ep = g["episodios"][caso["clave"]]
        ep.update(intentos=1, aviso="reservado", reservado_en=T+90)
        g["ultima_pasada"] = T+90
        guardia.guardar(ruta, g, T+90)
        args = cli.parser().parse_args(["noche", "--desde", ventanas.utc(T)])
        rc, vivo = cli.ejecutar(args, ahora=T+100)
        self.assertEqual(rc, 0)
        self.assertEqual(vivo["casos"][0]["aviso"], "incierto")
        ruta.rename(ruta.with_suffix(".apartado"))
        sin_copia = self.leer("--cambios-desde", vivo["cursor"])
        self.assertEqual(sin_copia["casos"], [])
        d = dict(clave=caso["clave"], causa=caso["causa"], resultado="escalo",
                 fase="respuesta", codigo=0, aviso="fallido")
        ventanas.registrar(REPO, [("guardia-escalo", dict(d, causa="otra"))], T+110)
        self.assertEqual(self.cambios(sin_copia), [])
        for i, aviso in enumerate(("fallido", "entregado")):
            ventanas.registrar(REPO, [("guardia-escalo", dict(d, aviso=aviso))], T+120+i)
            sin_copia = self.leer("--cambios-desde", sin_copia["cursor"])
            c, = sin_copia["casos"]
            self.assertEqual((c["aviso"], c["intentos"]["agente"]), (aviso, 1))
            self.assertEqual(self.cambios(sin_copia), [])

    def test_guardia_pausa(self):
        self.guardia_agotada(lote())

    def test_colision_de_retenciones_sin_origen(self):
        e = Entrada(entrega(), T, Retenido(Motivo.INFRAESTRUCTURA))
        s = Estado(REPO, (e,), relegaciones_sin_atribucion=((1, 2),))
        self.guardar(s, 0)
        self.guardar(Estado(REPO, (replace(e, admision=Admitido()),)), .1)
        self.guardar(s, .2)
        d = dict(clave=f"retencion:{e.entrega.recibo}:{int(T)}", causa="retencion:infraestructura-reincidente",
                 aviso="entregado", resultado="salida-agente", fase="proceso", codigo=1)
        ventanas.registrar(REPO, [("guardia-escalo", d)], T+50)
        informe = self.corte(600)
        self.assertTrue(informe["repos"][REPO]["parcial"])
        a, b = informe["casos"]
        for c in (a, b):
            self.assertIsNone(c["aviso"])
            self.assertIsNone(c["intentos"]["agente"])

    def test_repetir_aviso_no_repite_agente(self):
        self.guardar(lote(), 0)
        d = dict(clave=self.db.pausa_id(REPO), causa=guardia.llave_pausa(JUICIO),
                 fase="proceso", codigo=1, resultado="salida-agente")
        for i, extra in enumerate([dict(resultado="tope-diario", aviso="entregado"),
                                   dict(reintento=True), dict(aviso="fallido"), dict(aviso="agotado")]):
            ventanas.registrar(REPO, [("guardia-escalo", dict(d, **extra))], T+60*i)
        self.assertIsNone(self.corte(60)["casos"][0]["aviso"])
        self.assertEqual(self.corte(180)["casos"][0]["responsable"], "guardia")
        caso, = self.corte(300)["casos"]
        self.assertEqual((caso["aviso"], caso["intentos"]["agente"]), ("agotado", 2))
        self.assertEqual(caso["responsable"], "sesion")

    def test_cursor_separado_en_otro_proceso(self):
        self.paso(0, MANUAL)
        args = cli.parser().parse_args(["noche", *NOCHE])
        for i in range(256):
            rc, informe = cli.ejecutar(args, ahora=T+30000+i)
            self.assertEqual(rc, 0)
            cursor = informe["cursor"]
            self.assertFalse(cursor.startswith("-"))
        identidad = informe["casos"][0]["id"]
        self.assertEqual(self.leer("--cambios-desde", cursor)["casos"], [])
        self.assertEqual(self.leer("--cambios-desde="+cursor)["casos"], [])
        self.assertEqual(self.leer("--lectura", cursor, "--evidencia", identidad),
                         self.leer("--lectura="+cursor, "--evidencia", identidad))

    def recurrente(self):
        entrada = Entrada(entrega(), T, Retenido(Motivo.INFRAESTRUCTURA))
        return Estado(REPO, (entrada,), relegaciones_sin_atribucion=((1, 2),))

    def preparar_guardia(self, estado):
        for t in (0, 600, 1200, 1440):
            self.guardar(estado, t)
        caso, = guardia.leer(REPO, T+1500, {})["casos"]
        return dict(clave=caso["clave"], causa=caso["causa"])

    def ronda(self, t, lanzar=None, notificar=None, juicio=None):
        reloj = lambda: T+t
        efectos = guardia.Efectos(notificar or self.fail, lanzar or self.fail, juicio or self.fail, reloj)
        guardia.pasada_repo(REPO, {"guardia": {"agente": ["simulado"]}}, efectos, False, reloj, reloj())

    def aviso(self, t, d, **datos):
        ventanas.registrar(REPO, [("guardia-escalo", dict(d, **datos))], T+t)

    def actualizar(self, anterior):
        actual = self.leer("--cambios-desde", anterior["cursor"])
        self.assertEqual([c["cambio"] for c in actual["casos"]], ["actualizacion"])
        self.assertEqual(self.cambios(actual), [])
        return actual

    def plazo(self, segundo):
        self.preparar_guardia(self.recurrente())
        if segundo:
            self.ronda(1500, lambda *a: (1, ""))
        avisos = []
        self.ronda(1620 if segundo else 1500, lambda *a: guardia.ResultadoAgente("plazo", None),
                   avisos.append)
        self.assertEqual(len(avisos), 1)
        antes = self.corte(1800)
        self.ronda(1900)
        for copia in ("posterior", "ausente"):
            if copia == "ausente":
                ruta = guardia.ruta_estado(REPO)
                ruta.rename(ruta.with_suffix(".apartado"))
            with self.subTest(copia=copia):
                actual = self.corte(1800, "--repo", REPO, "--pr", "1")
                c, = actual["casos"]
                self.assertEqual(c["id"], antes["casos"][0]["id"])
                self.assertEqual(c["intentos"], dict(agente=1+segundo, juicio=None))
                self.assertEqual((c["aviso"], c["responsable"]), ("entregado", "sesion"))
                self.assertEqual([h["hecho"] for h in self.hechos(actual)],
                                 ["inicio"] + ["intento-agente"] * (1+segundo) + ["aviso-entregado"])
                self.assertEqual(self.hechos(actual), self.hechos(antes))
                self.assertEqual(self.cambios(antes), [])

    def test_aviso_plazo(self):
        self.plazo(False)

    def test_aviso_plazo_tras_fallo(self):
        self.plazo(True)

    def test_aviso_plazo_incompleto_y_reenvio(self):
        d = dict(self.preparar_guardia(lote()), resultado="plazo-agente", fase="plazo", aviso="fallido")
        for extra in ({}, dict(codigo=1), dict(codigo=None, causa="otra"),
                      dict(codigo=None, fase="lanzamiento", resultado="lanzamiento-agente")):
            self.aviso(1500, d, **extra)
        self.assertIsNone(self.corte(1800)["casos"][0]["intentos"]["agente"])
        self.aviso(1600, d, codigo=None)
        self.aviso(1650, d, codigo=None, aviso="entregado")
        self.assertEqual(self.corte(1800)["casos"][0]["intentos"]["agente"], 1)

    def test_aviso_entregado_solo_en_copia(self):
        d = self.preparar_guardia(self.recurrente())
        def fallar(msg):
            raise OSError()
        self.ronda(1500, lambda *a: (None, ""), fallar)
        antes = self.corte(1800)
        self.assertEqual(antes["casos"][0]["aviso"], "fallido")
        with self.db.transaccion():
            self.ronda(1650, notificar=lambda msg: None)
        actual = self.actualizar(antes)
        c, = self.corte(1800, "--repo", REPO, "--pr", "1")["casos"]
        self.assertEqual(actual["casos"], [dict(c, cambio="actualizacion")])
        self.assertEqual((c["aviso"], c["responsable"], c["resuelto"]), ("entregado", "sesion", None))
        self.assertEqual(c["intentos"], dict(agente=1, juicio=None))
        self.assertEqual(self.hechos(actual), self.hechos(antes))
        ruta = guardia.ruta_estado(REPO)
        g = guardia.cargar(ruta)
        ep = g["episodios"][d["clave"]]
        ep["origen"] += 1
        guardia.guardar(ruta, g, T+1650)
        self.assertEqual(self.corte(1800)["casos"][0]["aviso"], "fallido")
        ep["origen"] -= 1
        ep.update(aviso="reservado", avisado_en=None)
        guardia.guardar(ruta, g, T+1650)
        self.assertEqual(self.corte(1800)["casos"][0]["aviso"], "incierto")
        self.aviso(1700, d, aviso="entregado")
        self.assertEqual(self.corte(1800)["casos"][0]["aviso"], "entregado")

    def tardio(self, cierre, aplicado):
        s = self.recurrente()
        d = self.preparar_guardia(s)
        if aplicado:
            with self.db.transaccion():
                self.db.evento(REPO, "guardia-actuo", T+1500, dict(
                    d, resultado="juicio-ejecutado", fase="respuesta", codigo=0))
        else:
            d.update(resultado="juicio-rechazado", fase="respuesta", codigo=0)
            self.aviso(1500, d, aviso="fallido")
        decision = Decision("id", REPO, None, "reanudar", 1, PRIVADO, T+1540, "", None)
        self.db.registrar_decision(decision)
        s, fx = paso(s, Observacion(T+1560, BASE, (vista(),), decision=decision, pausa_id=""))
        self.guardar(s, 1560, fx)
        if cierre:
            s, fx = paso(s, Observacion(T+1620, BASE, (vista(),)))
            self.guardar(s, 1620, fx)
        antes = self.corte(1800, "--repo", REPO, "--pr", "1")
        if aplicado:
            with self.db.transaccion():
                self.db.evento(REPO, "guardia-actuo", T+1650, dict(
                    d, resultado="juicio-aplicado", fase="respuesta", codigo=0))
        else:
            self.aviso(1650, d, aviso="entregado")
        self.assertEqual(self.hechos(self.corte(1650)), self.hechos(antes))
        actual = self.actualizar(antes)
        c, = actual["casos"]
        self.assertEqual(c["id"], antes["casos"][0]["id"])
        self.assertEqual(c["resuelto"], T+1620 if cierre else None)
        self.assertEqual(c["intentos"]["agente"], 1)
        self.assertFalse(actual["repos"][REPO]["parcial"])
        hechos = self.hechos(actual)
        self.assertEqual(hechos[:-1], self.hechos(antes))
        self.assertEqual(hechos[-1]["hecho"], "juicio-aplicado" if aplicado else "aviso-entregado")
        self.assertEqual(sum(h["hecho"] == "resuelto" for h in hechos), int(cierre))

    def test_aviso_en_transicion(self):
        self.tardio(False, False)

    def test_aviso_tras_admision(self):
        self.tardio(True, False)

    def test_aviso_juicio_aplicado_tras_admision(self):
        self.tardio(True, True)

    def test_aviso_reaparicion_con_origen(self):
        s = self.recurrente()
        self.guardar(s, 0)
        caso, = guardia.leer(REPO, T+1, {})["casos"]
        self.guardar(Estado(REPO, (replace(s.entradas[0], admision=Admitido()),)), .1)
        self.guardar(s, .2)
        otro, = guardia.leer(REPO, T+1, {})["casos"]
        self.assertEqual(caso["clave"], otro["clave"])
        self.assertNotEqual(caso["origen"], otro["origen"])
        antes = self.corte(600)
        for i, origen in enumerate((caso, otro)):
            self.aviso(100+i, dict(clave=origen["clave"], causa=origen["causa"],
                                    origen=origen["origen"], aviso="entregado", resultado="juicio-rechazado"))
            actual = self.actualizar(antes)
            self.assertEqual(actual["casos"][0]["id"], antes["casos"][i]["id"])
            antes = self.corte(600)

    def test_aviso_cursor_anterior_enriquecido(self):
        import noche
        self.guardar(self.recurrente(), 0)
        self.ronda(60)
        for cerrado in (False, True):
            if cerrado:
                self.guardar(Estado(REPO, (Entrada(entrega(), T, Admitido()),)), 120)
            actual = self.corte(600)
            datos = noche.recuperar(actual["cursor"])
            c, = actual["casos"]
            datos[-1][c["id"]] = noche.firma(c)
            anterior = dict(cursor=noche.token(["n1", *datos]))
            with self.subTest(cerrado=cerrado):
                self.assertEqual(self.cambios(anterior), [])
            if not cerrado:
                abierto = anterior
        self.assertEqual(self.cambios(abierto)[0]["cambio"], "resolucion")

    def reenvios(self, s, final):
        d = dict(self.preparar_guardia(s), fase="proceso", codigo=1, resultado="salida-agente")
        self.aviso(1510, d, reintento=True)
        fijo = self.corte(1800, "--repo", REPO, "--pr", "1")
        movil = self.leer("--desde", ventanas.utc(T))
        for i in range(5):
            self.aviso(1550+40*i, d, aviso=final if i == 4 else "fallido")
            actual = self.leer("--cambios-desde", fijo["cursor"])
            with self.subTest(intento=i+1):
                self.assertEqual([c["cambio"] for c in actual["casos"]], ["actualizacion"])
                c, = actual["casos"]
                self.assertEqual(c["intentos"], dict(agente=2, juicio=None))
                self.assertIsNone(c["resuelto"])
                self.assertEqual(c["responsable"], "sesion" if i == 4 else "guardia")
                self.assertEqual(len(self.hechos(actual)), 4+i)
                self.assertEqual(self.cambios(actual), [])
            fijo = actual
            if i == 0:
                movil = self.actualizar(movil)
            if i == 3:
                with self.subTest(agrupados=True):
                    self.assertEqual(len(self.hechos(self.actualizar(movil))), 7)
        self.aviso(1800, d, aviso="fallido")
        self.assertEqual(self.cambios(fijo), [])

    def test_aviso_reenvios_pausa(self):
        self.reenvios(lote(), "agotado")

    def test_aviso_reenvios_retencion(self):
        self.reenvios(self.recurrente(), "entregado")

    def test_aviso_mismo_instante_y_otro_pr(self):
        s = self.recurrente()
        e = Entrada(entrega(2), T, Retenido(Motivo.INFRAESTRUCTURA))
        s = replace(s, entradas=s.entradas+(e,), relegaciones_sin_atribucion=((1, 2), (2, 2)))
        self.guardar(s, 0)
        a, b = sorted(guardia.leer(REPO, T+60, {})["casos"], key=lambda x: x["pr"])
        def fallo(caso):
            self.aviso(60, dict(clave=caso["clave"], causa=caso["causa"], aviso="fallido"))
        fallo(a)
        anterior = self.corte(600, "--repo", REPO, "--pr", "1")
        fallo(b)
        self.guardar(s, 60)
        self.assertEqual(self.cambios(anterior), [])
        fallo(a)
        hechos = self.hechos(self.actualizar(anterior))
        self.assertNotEqual(hechos[-1]["seq"], hechos[-2]["seq"])

    def test_aviso_sin_arrancar_no_acredita_proceso(self):
        self.preparar_guardia(self.recurrente())
        self.ronda(1500, lambda *a: guardia.ResultadoAgente("lanzamiento", None))
        with self.subTest("sin proceso"):
            self.assertIsNone(self.corte(1800)["casos"][0]["intentos"]["agente"])
        self.ronda(1620, lambda *a: (None, ""), lambda msg: None)
        actual = self.corte(1800)
        self.assertEqual(actual["casos"][0]["intentos"]["agente"], 1)
        self.assertEqual(sum(h["hecho"] == "intento-agente" for h in self.hechos(actual)), 1)

    def test_aviso_reenvios_solo_en_copia(self):
        self.preparar_guardia(self.recurrente())

        def fallar(msg):
            raise OSError()

        self.ronda(1500, lambda *a: (None, ""), fallar)
        anterior = self.corte(1800)
        with patch.object(guardia, "anotar", return_value=False):
            for t in (1560, 1560, 1620):
                self.ronda(t, notificar=fallar)
                actual = self.actualizar(anterior)
                self.assertEqual(self.hechos(actual), self.hechos(anterior))
                anterior = actual
        self.ronda(1650, notificar=lambda msg: None)
        self.assertEqual(self.actualizar(anterior)["casos"][0]["aviso"], "entregado")
