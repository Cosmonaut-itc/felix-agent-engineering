"""SEN-8296: un lote de un solo PR rearma una vez en su primer rojo de CI."""
from dataclasses import replace
import unittest

from test_tren import BASE, HEAD, entrega, estado, observacion, vista
from dominio import (Candidato, Certificado, Completo, Congelado, EsperandoCI, Promoviendo,
                     Terminal, clave, datos, desde_datos, paso, recibo_ci)


def armar(nuevo, obs):
    """Congelado → EsperandoCI con un C que sólo depende de los miembros."""
    tren = nuevo.trenes[-1]
    prs = {e.entrega.recibo: e.entrega.pr for e in nuevo.entradas}
    eslabones = tuple((prs[r], HEAD, str(prs[r]) * 40) for r in tren.recibos)
    candidato = Candidato(obs.base, eslabones, eslabones[-1][2], "d" * 40)
    armado, _ = paso(nuevo, replace(obs, candidato=candidato, tren_id=tren.id))
    return paso(armado, obs)


def ci(nuevo, obs, conclusion="rojo"):
    tren = nuevo.trenes[-1]
    return paso(nuevo, replace(obs, tren_id=tren.id, ci_recibo=recibo_ci(tren),
                               ci_candidato=conclusion, ci_rojos=("gate",)))


def certificar(espera, obs):
    certificado, _ = ci(espera, replace(obs, suite="suite",
                                        resultado_suite=Completo("verde")), "verde")
    return certificado


def vivos(estado_):
    return [t for t in estado_.trenes if not isinstance(t.fase, Terminal)]


class SoloRearmaTests(unittest.TestCase):
    def comprobar_rearme(self, antes, rearmado, efectos):
        original = antes.trenes[-1]
        entrada, = rearmado.entradas
        self.assertEqual(rearmado.trenes[-1].fase, Terminal("REARMAR"))
        self.assertEqual(efectos, ())
        self.assertIsNone(rearmado.pausa)
        self.assertEqual(vivos(rearmado), [])
        self.assertIsNone(entrada.terminal)
        self.assertIsNone(entrada.tren)
        self.assertEqual(entrada.rearme_ci, original.id)
        self.assertEqual(entrada.admitida, antes.entradas[0].admitida)
        self.assertFalse(entrada.partida)
        self.assertIsNone(entrada.particion)
        # El rearme por CI no es un atasco: no cuenta para relegar ni para reincidir.
        self.assertEqual((entrada.relegaciones, entrada.ultimo_atasco, entrada.solo_por_atasco),
                         (0, None, False))
        self.assertEqual(rearmado.relegaciones_sin_atribucion, ())
        self.assertEqual(desde_datos(datos(rearmado)), rearmado)

    def comprobar_devuelto(self, rearmado, devuelto, efectos):
        tren = devuelto.trenes[-1]
        entrada, = devuelto.entradas
        self.assertEqual(tren.fase, Terminal("DEVUELTO"))
        self.assertEqual([e.tipo for e in efectos], ["devolver"])
        self.assertEqual(efectos[0].clave, clave("devolver", tren.id, entrega(1).recibo))
        self.assertEqual(entrada.terminal, Terminal("DEVUELTO"))
        self.assertIsNone(entrada.rearme_ci)
        self.assertNotEqual(tren.id, rearmado.trenes[0].id)

    def relotear(self, rearmado, obs):
        nuevo, _ = paso(rearmado, obs)
        original, tren = nuevo.trenes
        self.assertEqual(tren.fase, Congelado(BASE))
        self.assertEqual(tren.recibos, original.recibos)
        self.assertNotEqual(tren.id, original.id)
        return nuevo

    def test_primer_rojo_en_espera_de_ci_rearma_y_el_segundo_devuelve(self):
        obs = observacion()
        lote, _ = paso(estado(), obs)
        espera, _ = armar(lote, obs)
        original = espera.trenes[-1]
        self.assertEqual(original.fase.solicitud, 0)
        rearmado, efectos = ci(espera, obs)
        self.comprobar_rearme(espera, rearmado, efectos)

        nuevo = self.relotear(rearmado, replace(obs, ahora=101))
        segunda, efectos = armar(nuevo, replace(obs, ahora=102))
        tren = segunda.trenes[-1]
        # Main quieto: el C del rearme es el mismo, pero su CI se pide en otra ref.
        self.assertEqual(tren.fase.candidato.C, original.fase.candidato.C)
        self.assertEqual(tren.fase.solicitud, 1)
        self.assertEqual([(e.clave, e.tipo) for e in efectos],
                         [(clave("ci", tren.id, 1), "solicitar-ci")])
        self.assertNotEqual(recibo_ci(tren), recibo_ci(original))

        devuelto, efectos = ci(segunda, replace(obs, ahora=103))
        self.comprobar_devuelto(rearmado, devuelto, efectos)

    def test_main_quieto_el_rojo_viejo_del_mismo_c_no_devuelve(self):
        obs = observacion()
        lote, _ = paso(estado(), obs)
        espera, _ = armar(lote, obs)
        original = espera.trenes[-1]
        rearmado, _ = ci(espera, obs)
        nuevo = self.relotear(rearmado, replace(obs, ahora=101))
        segunda, _ = armar(nuevo, replace(obs, ahora=102))
        tren = segunda.trenes[-1]
        viejo = replace(obs, ahora=102, tren_id=tren.id, ci_candidato="rojo", ci_rojos=("gate",),
                        ci_recibo=recibo_ci(original))
        self.assertEqual(paso(segunda, viejo), (segunda, ()))
        self.assertIsInstance(segunda.trenes[-1].fase, EsperandoCI)
        verde, efectos = ci(segunda, replace(obs, ahora=104), "verde")
        self.assertEqual([e.tipo for e in efectos], ["iniciar-suite"])
        self.assertEqual(verde.entradas[0].rearme_ci, original.id)

    def test_primer_rojo_en_certificado_rearma_y_el_segundo_devuelve(self):
        obs = observacion()
        lote, _ = paso(estado(), obs)
        espera, _ = armar(lote, obs)
        certificado = certificar(espera, obs)
        self.assertIsInstance(certificado.trenes[-1].fase, Certificado)
        rearmado, efectos = ci(certificado, replace(obs, ahora=101))
        self.comprobar_rearme(certificado, rearmado, efectos)

        nuevo = self.relotear(rearmado, replace(obs, ahora=102))
        segunda, _ = armar(nuevo, replace(obs, ahora=103))
        self.assertEqual(segunda.trenes[-1].fase.solicitud, 1)
        certificado = certificar(segunda, replace(obs, ahora=104))
        self.assertIsInstance(certificado.trenes[-1].fase, Certificado)
        devuelto, efectos = ci(certificado, replace(obs, ahora=105))
        self.comprobar_devuelto(rearmado, devuelto, efectos)

    def test_primer_rojo_en_promocion_rearma_sin_un_segundo_lote_vivo(self):
        obs = observacion()
        lote, _ = paso(estado(), obs)
        espera, _ = armar(lote, obs)
        certificado = certificar(espera, obs)
        tren = certificado.trenes[-1]
        promoviendo, efectos = paso(certificado, replace(
            obs, ahora=101, tren_id=tren.id, ci_candidato="verde", ci_recibo=recibo_ci(tren)))
        self.assertIsInstance(promoviendo.trenes[-1].fase, Promoviendo)
        self.assertIn("promover", [e.tipo for e in efectos])
        # main sigue en B: el push no aterrizó y el rojo puede cerrar el lote.
        rearmado, efectos = ci(promoviendo, replace(obs, ahora=102))
        self.comprobar_rearme(promoviendo, rearmado, efectos)
        nuevo = self.relotear(rearmado, replace(obs, ahora=103))
        self.assertEqual(len(vivos(nuevo)), 1)

    def test_un_solo_rearmado_viaja_solo_otra_vez_con_su_lugar_fifo(self):
        obs = replace(observacion(2), prs=(vista(1, sensible=True, autorizado=True), vista(2)))
        lote, _ = paso(estado(2), obs)
        self.assertEqual(lote.trenes[-1].recibos, (entrega(1).recibo,))
        self.assertTrue(lote.entradas[0].solo)
        espera, _ = armar(lote, obs)
        rearmado, efectos = ci(espera, obs)
        self.assertEqual(rearmado.trenes[-1].fase, Terminal("REARMAR"))
        self.assertEqual(efectos, ())
        primero, segundo = rearmado.entradas
        self.assertTrue(primero.solo)
        self.assertFalse(primero.partida)
        self.assertEqual(primero.admitida, lote.entradas[0].admitida)
        self.assertIsNone(segundo.tren)
        nuevo, _ = paso(rearmado, replace(obs, ahora=101))
        self.assertEqual(nuevo.trenes[-1].recibos, (entrega(1).recibo,))
        self.assertTrue(nuevo.entradas[0].solo)
        self.assertFalse(nuevo.entradas[0].partida)
        self.assertIsNone(nuevo.entradas[1].tren)


if __name__ == "__main__":
    unittest.main()
