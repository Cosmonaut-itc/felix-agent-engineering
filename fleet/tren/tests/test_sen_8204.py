"""SEN-8204: la infraestructura caída no se atribuye al PR y el rojo de CI rearma."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import test_juicio as juicio
import test_sen_8296 as solo
from test_tren import estado, observacion
from dominio import (COSTO_SUITE_SIN_MEDICION_S, PLAZO_CI, Congelado, EsperandoCI, Terminal,
                     paso, plazo_progreso_vencido)
from git_ops import ErrorGit


class ArmadoCaidoTests(unittest.TestCase):
    """armar-candidato falla durante toda la fase Congelado."""
    setUp = juicio.JuicioTests.setUp
    comando = juicio.JuicioTests.comando
    commit = juicio.JuicioTests.commit
    push = juicio.JuicioTests.push
    remoto = juicio.JuicioTests.remoto
    ledger = juicio.JuicioTests.ledger
    estado = juicio.JuicioTests.estado

    def vencer_con_armado_caido(self, **falla):
        observador = self.contexto.observador
        observar = observador.observar
        vistas = []

        def capturar(estado_, ahora):
            vistas.append(observar(estado_, ahora))
            return vistas[-1]

        with patch.object(self.contexto.git, "armar", **falla) as armar, \
                patch.object(observador, "observar", side_effect=capturar):
            for ahora in (100, 220, 340, 460):
                self.contexto.tick(ahora)
            antes = self.estado()
            tren = antes.trenes[0]
            self.assertIsInstance(tren.fase, Congelado)
            self.assertIsNotNone(tren.fase_desde)
            # El mismo costo que usa el reductor para el plazo de progreso.
            costo = (vistas[-1].costo_suite_sana_s or antes.costo_suite_sana_s
                     or COSTO_SUITE_SIN_MEDICION_S)
            vence = tren.fase_desde + 2 * costo + PLAZO_CI
            self.contexto.tick(vence + 1)
            self.contexto.tick(vence + 121)
        self.assertTrue(armar.called)
        final = self.estado()
        relegado = next(t for t in final.trenes if t.id == tren.id)
        self.assertEqual(relegado.fase, Terminal("RELEGADO"))
        miembros = [e for e in final.entradas if e.entrega.recibo in relegado.recibos]
        self.assertTrue(miembros)
        self.assertEqual([(e.ultimo_atasco, e.relegaciones) for e in miembros],
                         [(None, 0)] * len(miembros))
        self.assertEqual(dict(final.relegaciones_sin_atribucion),
                         {e.entrega.pr: 1 for e in miembros})

    def test_armar_con_error_git_toda_la_fase_relega_sin_atribuir(self):
        self.vencer_con_armado_caido(return_value=ErrorGit("operacion-git-fallida"))

    def test_armar_con_oserror_toda_la_fase_relega_sin_atribuir(self):
        self.vencer_con_armado_caido(side_effect=OSError("sin disco"))


class RojoTrasElPlazoTests(unittest.TestCase):
    def test_rojo_de_ci_tras_vencer_el_plazo_rearma_sin_atribuir(self):
        obs = observacion()
        lote, _ = paso(estado(), obs)
        espera, _ = solo.armar(lote, obs)
        tren = espera.trenes[-1]
        self.assertIsInstance(tren.fase, EsperandoCI)
        costo = (obs.costo_suite_sana_s or espera.costo_suite_sana_s
                 or COSTO_SUITE_SIN_MEDICION_S)
        tarde = replace(obs, ahora=tren.fase_desde + 2 * costo + PLAZO_CI + 121)
        self.assertTrue(plazo_progreso_vencido(espera, tren, tarde))
        rearmado, efectos = solo.ci(espera, tarde)
        solo.SoloRearmaTests.comprobar_rearme(self, espera, rearmado, efectos)


if __name__ == "__main__":
    unittest.main()
