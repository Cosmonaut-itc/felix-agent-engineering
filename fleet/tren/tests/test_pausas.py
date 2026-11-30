"""Episodios de pausa y quién los resolvió, sobre filas sintéticas del ledger."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pausas import HOLGURA_S, medir_pausas

REPO = "example/project"
HASTA = 10_000
JUICIO = {"motivo": "necesita-juicio", "detalle": "presupuesto-agotado"}


def filas(*ticks):
    """Cada tick es (instante, pausa o None)."""
    return [(t, json.dumps(p) if p else None) for t, p in ticks]


def medir(ticks, juicios=(), automaticos=(), desde=0, hasta=HASTA):
    return medir_pausas(filas(*ticks), list(juicios), list(automaticos), REPO, desde, hasta)


class PausasTests(unittest.TestCase):
    def causa(self, informe, nombre="juicio: presupuesto-agotado"):
        return informe["por_causa"][nombre]

    def test_juicio_manual_dentro_de_la_pausa_la_resuelve_la_sesion(self):
        informe = medir([(0, None), (60, JUICIO), (120, JUICIO), (660, None)],
                        juicios=[(300, "reanudar")])
        fila = self.causa(informe)
        self.assertEqual((fila["n"], fila["minutos"], fila["sesion"], fila["regla"], fila["tick"]),
                         (1, 10.0, 1, 0, 0))
        self.assertEqual(informe["episodios"][0]["como"], "reanudar")
        self.assertEqual(informe["juicios_sesion"], {"reanudar": 1})

    def test_relanzamiento_automatico_dentro_de_la_holgura_la_resuelve_una_regla(self):
        informe = medir([(60, JUICIO), (360, None)],
                        automaticos=[(360 + HOLGURA_S, "relanzamiento-automatico")])
        fila = self.causa(informe)
        self.assertEqual((fila["regla"], fila["sesion"], fila["tick"]), (1, 0, 0))
        self.assertEqual(informe["episodios"][0]["como"], "relanzamiento-automatico")
        self.assertEqual(informe["automaticos"], 1)

    def test_automatico_fuera_de_la_holgura_no_cuenta_y_la_pausa_se_fue_sola(self):
        informe = medir([(60, JUICIO), (360, None)],
                        automaticos=[(360 + HOLGURA_S + 1, "relanzamiento-automatico")])
        fila = self.causa(informe)
        self.assertEqual((fila["tick"], fila["regla"], fila["sesion"]), (1, 0, 0))

    def test_pausa_que_se_va_sola_la_resuelve_el_tick(self):
        fila = self.causa(medir([(0, JUICIO), (600, None)]))
        self.assertEqual((fila["tick"], fila["minutos"]), (1, 10.0))

    def test_pausa_vigente_queda_abierta_y_sus_minutos_llegan_hasta_hasta(self):
        informe = medir([(1000, None), (4000, JUICIO), (4060, JUICIO)], hasta=HASTA)
        fila = self.causa(informe)
        self.assertEqual((fila["abierta"], fila["sesion"], fila["tick"]), (1, 0, 0))
        self.assertEqual(fila["minutos"], round((HASTA - 4000) / 60, 1))
        self.assertIsNone(informe["episodios"][0]["fin"])

    def test_pausar_manual_no_cuenta_como_resolucion(self):
        informe = medir([(0, JUICIO), (600, None)], juicios=[(300, "pausar")])
        fila = self.causa(informe)
        self.assertEqual((fila["sesion"], fila["tick"]), (0, 1))
        # Si es una decisión manual del día.
        self.assertEqual(informe["juicios_sesion"], {"pausar": 1})

    def test_un_cambio_de_causa_cierra_un_episodio_y_abre_otro(self):
        infra = {"motivo": "infraestructura", "detalle": "salida-sin-recibo"}
        informe = medir([(0, JUICIO), (300, infra), (900, None)])
        self.assertEqual(sorted(informe["por_causa"]),
                         ["infra: salida sin recibo del lanzador", "juicio: presupuesto-agotado"])
        self.assertEqual(self.causa(informe)["minutos"], 5.0)

    def test_episodio_anterior_a_la_ventana_cuenta_solo_sus_minutos_dentro(self):
        informe = medir([(0, JUICIO), (4000, None)], desde=1000, hasta=HASTA)
        self.assertEqual(self.causa(informe)["minutos"], 50.0)


if __name__ == "__main__":
    unittest.main()
