"""Expedientes públicos, sólo con ledger y guardia sintéticos."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from unittest.mock import patch

from test_tren import Aislado, BASE, REPO, cli, entrega
from dominio import (Admitido, Candidato, Corriendo, Decision, Entrada, Estado, Motivo,
                     Pausa, Retenido, Terminal, Tren, relegar)
import guardia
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


class NocheTests(Aislado):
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
