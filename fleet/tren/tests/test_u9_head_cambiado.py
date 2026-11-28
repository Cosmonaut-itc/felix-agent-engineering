"""U9: un head cambiado en vuelo sale del lote sin pausa global ni juicio."""
from dataclasses import replace
import json
from unittest.mock import patch

import test_relegar
from test_jale import FALLO
from test_tren import Aislado, BASE, HEAD, REPO, entrega, vista

from dominio import (Admitido, Certificado, Completo, Congelado, Corriendo, Decision,
                     Diagnosticando, EnBase, Entrada, Entrega, EsperandoCI,
                     LIMITE_RELEGACIONES_SIN_ATRIBUCION, Motivo, Observacion, Pausa,
                     Promoviendo, Rechazado, Retenido, Terminal, datos, desde_datos, paso,
                     recibo_ci)
from feedback import EscritorGitHub

NUEVO = "c" * 40
LIGADAS = (EsperandoCI, Corriendo, Diagnosticando, Certificado)


class Lote(Aislado):
    preparar = test_relegar.RelegarTests.preparar
    tick = test_relegar.RelegarTests.tick
    lote = test_relegar.RelegarTests.lote
    prs_lote = test_relegar.RelegarTests.prs_lote
    candidato = test_relegar.RelegarTests.candidato
    suite = test_relegar.RelegarTests.suite

    def en_fase(self, fase, cantidad=3, **vista_dos):
        self.preparar(cantidad)
        self.vistas = tuple(replace(v, **vista_dos) if v.pr == 2 else v for v in self.vistas)
        self.tick()
        self.assertEqual(self.prs_lote(), tuple(range(1, cantidad + 1)))
        self.candidato()
        if fase is Corriendo:
            self.suite(None)
        elif fase is Diagnosticando:
            self.suite(Completo("rojo", (FALLO,)))
        elif fase is Certificado:
            self.suite(Completo("verde"))
        self.assertIsInstance(self.lote().fase, fase)
        return self.lote()

    def cambiar_head(self, pr=2, entregar=True, observacion=None, **vista_nueva):
        tren = self.lote()
        self.vistas = tuple(replace(v, head=NUEVO, **vista_nueva) if v.pr == pr else v
                            for v in self.vistas)
        if entregar:
            nueva = Entrada(entrega(pr, NUEVO), float(self.ahora))
            self.estado = replace(self.estado, entradas=self.estado.entradas + (nueva,))
        return tren, self.tick(**(observacion or {"tren_id": tren.id}))

    def salida(self, pr=2):
        return next(e for e in self.estado.entradas if e.entrega == entrega(pr))

    def nueva(self, pr=2):
        return next(e for e in self.estado.entradas if e.entrega == entrega(pr, NUEVO))

    def assert_salida(self, tren, efectos, pr=2, sobrevivientes=(1, 3)):
        self.assertIsNone(self.estado.pausa)
        viejo = next(t for t in self.estado.trenes if t.id == tren.id)
        self.assertEqual(viejo.fase, Terminal("DEVUELTO"))
        salida = self.salida(pr)
        self.assertEqual(salida.admision, Rechazado(Motivo.HEAD))
        self.assertEqual((salida.relegaciones, salida.ultimo_atasco, salida.solo_por_atasco),
                         (0, None, False))
        tipos = [e.tipo for e in efectos]
        for prohibido in ("devolver", "avisar-caducidad", "lote-relegado", "avisar-relegacion",
                          "promover"):
            self.assertNotIn(prohibido, tipos)
        aviso, = (e for e in efectos if e.tipo == "avisar-head-cambiado")
        self.assertEqual(aviso.datos[:2], (tren.id, entrega(pr).recibo))
        payload = json.loads(aviso.datos[2])
        self.assertEqual((payload["lote"], payload["pr"], payload["head"], payload["B"]),
                         (tren.id, pr, HEAD, BASE))
        if sobrevivientes:
            rearmado = self.lote()
            self.assertNotEqual(rearmado.id, tren.id)
            self.assertEqual(self.prs_lote(), sobrevivientes)
            self.assertEqual(rearmado.fase, Congelado(BASE))
            self.assertIn("armar-candidato", tipos)
        else:
            self.assertEqual(self.lote().id, tren.id)
        escritor = EscritorGitHub()
        with patch.object(escritor, "comentario", return_value="url") as comentario, \
                patch.object(escritor, "api") as api:
            resultado = escritor.ejecutar_feedback(aviso, self.estado, lambda *_: None)
        api.assert_not_called()
        self.assertEqual(resultado, {"comentario_url": "url", "status_sha": None})
        _, numero, _, texto = comentario.call_args[0]
        self.assertEqual(numero, pr)
        self.assertIn("head nuevo", texto)
        self.assertIn(tren.id, texto)

    def aterrizar_rearmado(self):
        tren = self.lote()
        self.estado = replace(self.estado, trenes=tuple(
            replace(t, fase=Terminal("ATERRIZADO")) if t.id == tren.id else t
            for t in self.estado.trenes))
        return self.tick()


class SalidaEnVueloTests(Lote):
    def test_lote_de_tres_sale_el_eslabon_viejo_y_la_entrega_nueva_entra_por_admision(self):
        for fase in LIGADAS:
            with self.subTest(fase=fase.__name__):
                self.en_fase(fase)
                tren, efectos = self.cambiar_head()
                self.assert_salida(tren, efectos)
                self.assertEqual(self.nueva().admision, Admitido())
                self.assertIsNone(self.nueva().tren)
                self.aterrizar_rearmado()
                self.assertEqual(self.prs_lote(), (2,))
                self.assertEqual(self.lote().recibos, (entrega(2, NUEVO).recibo,))

    def test_lote_de_un_miembro_termina_sin_pausa_y_el_pr_queda_fuera(self):
        for fase in LIGADAS:
            with self.subTest(fase=fase.__name__):
                tren = self.en_fase(fase, cantidad=1)
                _, efectos = self.cambiar_head(pr=1, entregar=False)
                self.assert_salida(tren, efectos, pr=1, sobrevivientes=())
                self.assertEqual(len(self.estado.trenes), 1)
                self.assertEqual(self.tick(), ())
                self.assertEqual(len(self.estado.trenes), 1)

    def test_sin_entrega_nueva_el_pr_no_vuelve_a_la_fila(self):
        self.en_fase(EsperandoCI)
        tren, efectos = self.cambiar_head(entregar=False)
        self.assert_salida(tren, efectos)
        trenes = len(self.estado.trenes)
        self.aterrizar_rearmado()
        self.assertEqual(len(self.estado.trenes), trenes)
        self.assertEqual([e.entrega.pr for e in self.estado.entradas if e.tren is None], [])

    def test_head_nuevo_sin_autorizacion_queda_retenido_por_la_admision(self):
        for riesgo, motivo in (
                ({"sensible": True, "sensible_en_lote": True}, Motivo.MERGE_READY),
                ({"alto_riesgo": True, "alto_riesgo_en_lote": True, "verificado": True},
                 Motivo.PILOTO)):
            with self.subTest(motivo=motivo):
                self.en_fase(Corriendo, autorizado=True, **riesgo)
                tren, efectos = self.cambiar_head(autorizado=False)
                self.assert_salida(tren, efectos)
                self.assertEqual(self.nueva().admision, Retenido(motivo))
                self.aterrizar_rearmado()
                self.assertEqual(self.nueva().admision, Retenido(motivo))
                self.assertIsNone(self.nueva().tren)

    def test_la_salida_no_cuenta_como_relegacion_ni_reincidencia(self):
        self.en_fase(Diagnosticando)
        cuentas = ((2, LIMITE_RELEGACIONES_SIN_ATRIBUCION - 1),)
        self.estado = replace(self.estado, relegaciones_sin_atribucion=cuentas)
        antes = {e.entrega.pr: e for e in self.estado.entradas}
        tren, efectos = self.cambiar_head()
        self.assert_salida(tren, efectos)
        self.assertEqual(self.estado.relegaciones_sin_atribucion, cuentas)
        self.assertEqual(self.nueva().admision, Admitido())
        for pr in (1, 3):
            despues = self.salida(pr)
            self.assertEqual((despues.relegaciones, despues.ultimo_atasco, despues.solo_por_atasco),
                             (antes[pr].relegaciones, antes[pr].ultimo_atasco,
                              antes[pr].solo_por_atasco))
            self.assertFalse(despues.solo)

    def test_en_promoviendo_sigue_la_pausa_y_el_juicio_la_resuelve(self):
        tren = self.en_fase(Certificado)
        cert = tren.fase
        self.tick(tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren))
        self.assertIsInstance(self.lote().fase, Promoviendo)
        _, efectos = self.cambiar_head(observacion=dict(
            tren_id=tren.id, intento_promocion=1, main=EnBase(cert.B, cert.C)))
        self.assertEqual(self.estado.pausa, Pausa("head-cambiado-en-tren"))
        self.assertEqual([e.tipo for e in efectos], ["avisar-caducidad"])
        self.assertIsInstance(self.lote().fase, Promoviendo)
        pausa = self.estado.pausa
        decision = Decision("juicio", REPO, tren.id, "expulsar", 2, "motivo", self.ahora,
                            "pausa", pausa)
        efectos = self.tick(decision=decision, pausa_id="pausa")
        self.assertIsNone(self.estado.pausa)
        self.assertEqual(self.estado.trenes[0].fase, Terminal("DEVUELTO"))
        self.assertEqual([e.tipo for e in efectos][:2], ["resolver-juicio", "devolver"])
        self.assertEqual(self.prs_lote(), (1, 3))


# Snapshot instalado del 2026-11-28 (lote 8123b1d8, PR 1012), con repo y rutas
# neutralizadas. Las entregas y el tren llevan los SHAs y relojes reales.
B_REAL = "db6b1cb0be53c888a82b4a1023f98686297b8bdf"
TREN_REAL = "8123b1d8947c11f0103b39452aa4ac279d2474553c17a881728ff4adfc708b3d"
VIEJO = Entrega(REPO, 1012, "ffeb0cfe112676f94bd55b7a96c30d52a70ca93a",
                "/evidencia/apto-1012-ffeb0cf.json", "/evidencia/dirigida-1012-ffeb0cf.json")
SIGUE = Entrega(REPO, 1027, "5325185e7ec7d74411aabe9998a0210eb9c54dc3",
                "/evidencia/apto-1027-5325185.json", "/evidencia/dirigida-1027-5325185.json")
REENTREGA = Entrega(REPO, 1012, "19174c6cdff1745a1c84c58f7be0df30b388036c",
                    "/evidencia/apto-1012-19174c6.json", "/evidencia/dirigida-1012-19174c6.json")


def snapshot_instalado():
    def entrada(entrega, admision, admitida, recibida, tren, **extra):
        return {"_tipo": "Entrada", "admision": admision, "admitida": admitida,
                "caducada": None, "entrega": datos(entrega), "recibida": recibida,
                "solo": False, "terminal": None, "tren": tren, **extra}
    return {"_tipo": "Estado", "repo": REPO, "costo_suite_sana_s": 4713.084408,
            "pausa": {"_tipo": "Pausa", "archivos": [], "detalle": "", "main": "",
                      "motivo": "head-cambiado-en-tren", "pr": None},
            "entradas": [
                entrada(VIEJO, {"_tipo": "Rechazado", "motivo": "head-cambiado"},
                        1795855979.5386329, 1795855974.404027, TREN_REAL),
                entrada(SIGUE, {"_tipo": "Admitido"}, 1795856385.606337, 1795856216.3244119,
                        TREN_REAL, rearme_ci="5c8495734cec31cb312915e6e4d2a6644cf9bdbb0ca1a997337939c4f2508a90"),
                entrada(REENTREGA, {"_tipo": "Admitido"}, 1795863975.571233,
                        1795863519.375087, None)],
            "trenes": [{"_tipo": "Tren", "id": TREN_REAL,
                        "recibos": [VIEJO.recibo, SIGUE.recibo],
                        "fase": {"_tipo": "EsperandoCI", "desde": 1795863034.404403, "solicitud": 1,
                                 "candidato": {"_tipo": "Candidato", "B": B_REAL,
                                               "C": "a3a6f8c7f43f0776c644e6407265e7792350b9a9",
                                               "arbol": "2b92720867237fcc2397204cfd56ed07ddf75bde",
                                               "eslabones": [
                                                   [1012, VIEJO.head,
                                                    "e485f7bafa6a6237e0268b681ee96bc97726e16f"],
                                                   [1027, SIGUE.head,
                                                    "a3a6f8c7f43f0776c644e6407265e7792350b9a9"]]}}}]}


class PausaInstaladaTests(Aislado):
    def test_snapshot_con_la_pausa_puesta_se_lee_y_el_juicio_pendiente_se_aplica(self):
        crudo = snapshot_instalado()
        estado = desde_datos(json.loads(json.dumps(crudo)))
        self.assertEqual(datos(estado), crudo)
        vistas = (vista(1012, head=REENTREGA.head), vista(1027, head=SIGUE.head))
        ahora = 1795877704.33265
        obs = Observacion(ahora, B_REAL, vistas)
        quieto, efectos = paso(estado, obs)
        self.assertEqual((quieto.pausa, quieto.trenes, efectos), (estado.pausa, estado.trenes, ()))
        decision = Decision("9c930ddc8683478b8e2f865a3941d454", REPO, TREN_REAL, "expulsar", 1012,
                            "sale el eslabón viejo y el 1027 sigue", ahora, "pausa", estado.pausa)
        resuelto, efectos = paso(quieto, replace(obs, decision=decision, pausa_id="pausa"))
        self.assertIsNone(resuelto.pausa)
        self.assertEqual([e.tipo for e in efectos][:2], ["resolver-juicio", "devolver"])
        self.assertEqual(efectos[0].datos[1:], ("aplicada", ""))
        self.assertEqual(resuelto.trenes[0].fase, Terminal("DEVUELTO"))
        rearmado = resuelto.trenes[-1]
        self.assertEqual((rearmado.recibos, rearmado.fase), ((SIGUE.recibo,), Congelado(B_REAL)))
        reentrega = next(e for e in resuelto.entradas if e.entrega == REENTREGA)
        self.assertEqual((reentrega.admision, reentrega.tren), (Admitido(), None))
