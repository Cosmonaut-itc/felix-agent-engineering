"""SEN-9602: una unidad que el lote añade no existe en B; decide sólo la evidencia de C."""
import unittest

from test_jale import FALLO, FIRMA, UNIDAD
from test_hasito import B, C
from atribucion import id_reproduccion, planificar
from dominio import (Causa, Evidencia, Intento, Repeticion, Reproduccion, UnidadRepetida,
                     datos, desde_datos)


def repetida(*veredictos, existe=True, caso_ejecutado=False):
    return UnidadRepetida('contract', UNIDAD, 'jale', 'contract:' + UNIDAD, tuple(
        Intento(n, v, FIRMA if v == 'falla' else '', 4, caso_ejecutado=caso_ejecutado)
        for n, v in enumerate(veredictos, 1)), existe=existe)


def evidencia(objetivo, unidad, prs=()):
    solicitud = Reproduccion(id_reproduccion(FALLO, objetivo, prs), FALLO, objetivo, prs, 8)
    return Evidencia(solicitud, Repeticion('e' * 40, C, B, 'origen', (unidad,)))


NUEVA_EN_C = repetida(existe=False)


class UnidadNuevaEnC(unittest.TestCase):
    def test_lote_de_un_pr_atribuye_sin_repetir_en_b(self):
        evidencias = (evidencia('C', repetida('falla', 'falla')), evidencia('B', NUEVA_EN_C))
        plan = planificar((FALLO,), (7,), evidencias, 1000)
        self.assertEqual(plan.incierto, '')
        self.assertTrue(plan.terminado)
        self.assertEqual(plan.causas, (Causa(FALLO, ((7,),)),))

    def test_subconjunto_sin_la_unidad_no_la_reproduce(self):
        evidencias = [evidencia('C', repetida('falla', 'falla')), evidencia('B', NUEVA_EN_C)]
        plan = planificar((FALLO,), (1, 2), evidencias, 1000)
        self.assertEqual([(s.objetivo, s.prs) for s in plan.tanda],
                         [('subconjunto', (1,)), ('subconjunto', (2,))])
        evidencias += [evidencia('subconjunto', NUEVA_EN_C, (1,)),
                       evidencia('subconjunto', repetida('falla', 'falla'), (2,))]
        plan = planificar((FALLO,), (1, 2), evidencias, 1000)
        self.assertTrue(plan.terminado)
        self.assertEqual(plan.causas, (Causa(FALLO, ((2,),)),))

    def test_c_que_pasa_sin_base_va_a_juicio_sin_absolver(self):
        evidencias = (evidencia('C', repetida('pasa', 'pasa', caso_ejecutado=True)),
                      evidencia('B', NUEVA_EN_C))
        for absolver in (False, True):
            with self.subTest(absolver=absolver):
                plan = planificar((FALLO,), (7,), evidencias, 1000, absolver=absolver)
                self.assertEqual(plan.incierto, 'confirmacion-candidato:' + UNIDAD)
                self.assertEqual(plan.absoluciones, ())

    def test_payload_historico_no_cambia_y_la_ausencia_viaja(self):
        presente = repetida('pasa', 'pasa')
        self.assertNotIn('existe', datos(presente))
        self.assertEqual(desde_datos(datos(presente)), presente)
        self.assertIs(desde_datos(datos(NUEVA_EN_C)).existe, False)


if __name__ == '__main__':
    unittest.main()
