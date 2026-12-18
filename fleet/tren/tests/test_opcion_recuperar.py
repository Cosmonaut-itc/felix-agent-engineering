"""FA-04: con recuperar_main apagada, pausas, juicios y armado son los de main.

El cotejo contra el código de main vive en la evidencia de S6 (cruce_fa04.py).
Aquí se fija cada pieza en las dos posiciones de la opción.
"""
from dataclasses import replace
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dominio import (Certificado, Congelado, Efecto, Estado, Observacion, Pausa, Promoviendo,
                     Terminal, Tren, cerrar_barrera, cerrar_por_ci_rojo, EscritorExterno, rearmar)
from juicios import operacion_pausa
import vigencia

REPO = "example/opcion"
CERT = Certificado("c" * 40, "a" * 40, "suite", "verde", B="b" * 40)


def estado(recuperar, fase, pausa=None):
    return Estado(REPO, trenes=(Tren("t", ("r1",), fase),), pausa=pausa, recuperar_main=recuperar)


class OpcionRecuperar(unittest.TestCase):
    def test_vigente_arma_con_base_vieja_solo_sin_la_opcion(self):
        tren = Tren("t", ("r1",), Congelado("b" * 40))
        obs = Observacion(10, "n" * 40, ())
        armar = Efecto("k", "armar-candidato", ("t",))
        self.assertTrue(vigencia.vigente(armar, tren, obs, False))
        self.assertFalse(vigencia.vigente(armar, tren, obs, True))

    def test_escritor_externo_sustituye_la_pausa_sin_la_opcion(self):
        previa = Pausa("manual", detalle="x")
        externo = EscritorExterno(CERT.B, CERT.C, "e" * 40)
        for recuperar in (False, True):
            with self.subTest(recuperar=recuperar):
                inicial = estado(recuperar, Promoviendo(CERT), previa)
                nuevo, _ = cerrar_barrera(inicial, inicial.trenes[0], Observacion(10, CERT.B, ()),
                                          externo, ())
                if recuperar:
                    self.assertEqual(nuevo.pausa, previa)
                    self.assertEqual(nuevo.pausa_diferida.motivo, "escritor-externo")
                    self.assertEqual(nuevo.tren_pausa, "t")
                else:
                    self.assertEqual(nuevo.pausa.motivo, "escritor-externo")
                    self.assertIsNone(nuevo.pausa_diferida)
                    self.assertIsNone(nuevo.tren_pausa)

    def test_rearmar_y_ci_rojo_no_fijan_dueno_sin_la_opcion(self):
        for recuperar in (False, True):
            with self.subTest(recuperar=recuperar):
                inicial = estado(recuperar, Promoviendo(CERT), Pausa("rama-tren-ocupada"))
                self.assertEqual(rearmar(inicial, inicial.trenes[0]).tren_pausa,
                                 "t" if recuperar else None)
                inicial = replace(inicial, pausa=Pausa("infraestructura", detalle="corrida-interrumpida"))
                nuevo, _ = cerrar_por_ci_rojo(inicial, inicial.trenes[0], CERT.B, CERT.C, ("check",))
                self.assertEqual(nuevo.tren_pausa, "t" if recuperar else None)

    def test_juicio_de_promover_sobre_tren_cerrado_solo_con_la_opcion(self):
        for recuperar in (False, True):
            with self.subTest(recuperar=recuperar):
                inicial = estado(recuperar, Terminal("ATERRIZADO"), Pausa("promocion-rechazada"))
                self.assertEqual(operacion_pausa(inicial, inicial.trenes[0], "reanudar"),
                                 "continuar" if recuperar else "promover")

    def test_la_opcion_no_se_guarda_ni_compara(self):
        from dominio import datos, desde_datos
        encendida = estado(True, Congelado("b" * 40))
        self.assertNotIn("recuperar_main", datos(encendida))
        self.assertEqual(desde_datos(datos(encendida)), replace(encendida, recuperar_main=False))
        self.assertFalse(desde_datos(datos(encendida)).recuperar_main)


if __name__ == "__main__":
    unittest.main()
