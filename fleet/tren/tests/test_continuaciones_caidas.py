"""SEN-9726 U3: caída real (os._exit) en cada punto de escritura del gancho (§4.5 escenario 1).

Un hijo corre los ticks de la cadena y muere en la k-ésima escritura de una
fila (antes, dentro de la transacción o tras el COMMIT) o en la k-ésima
frontera de una repetición. El padre comprueba el ledger tal como quedó y
sigue hasta el final: la cadena tiene que ser la misma que sin caída y ningún
lote ni trabajo remoto puede lanzarse dos veces.
"""
import json
import unittest

import test_activo as activo
from test_continuaciones_tick import Base, apartada, retenida

HIJO = """
import os
from test_activo import Contexto
from ledger import Ledger
ctx = Contexto(sys.argv[3])
punto, n, ahora = sys.argv[4], int(sys.argv[5]), int(sys.argv[6])
cuenta = [0]
escrita = []

def toca():
    cuenta[0] += 1
    return cuenta[0] == n

guardar_continuacion, guardar_paso = Ledger.guardar_continuacion, Ledger.guardar_paso

def continuacion(self, *args, **kwargs):
    if punto == 'fila-antes' and toca():
        os._exit(77)
    resultado = guardar_continuacion(self, *args, **kwargs)
    if punto == 'fila-dentro' and toca():
        os._exit(77)
    if punto == 'fila-commit' and toca():
        escrita.append(True)
    return resultado

def paso(self, *args, **kwargs):
    resultado = guardar_paso(self, *args, **kwargs)
    if escrita:
        os._exit(77)
    return resultado

Ledger.guardar_continuacion, Ledger.guardar_paso = continuacion, paso

def frontera(nombre, efecto):
    if nombre == punto and efecto is not None and efecto.tipo == 'repetir' and toca():
        os._exit(77)

for i in range(1, 200):
    ctx.tick(ahora + i * 10, frontera)
sys.exit(9)
"""

CADENA = [(0, None, "apartado", 20, 30.0), (1, "reanudar", "apartado", 20, 30.0),
          (2, "reanudar", "apartado", 20, 30.0)]
# Escrituras de la fila en la cadena sin caída: apertura, dos lanzamientos con
# sus cierres y la retención final.
ESCRITURAS = 6
REPETICIONES = 3
FRONTERAS = ("antes-ejecutar", "efecto-ejecutado", "antes-registrar", "resultado-guardado")


class Caidas(Base):
    def setUp(self):
        super().setUp()
        self.ruta_contexto.write_text(json.dumps(self.ctx.config))

    def morir(self, punto, n):
        hijo = activo.ActivoTests.hijo(self, HIJO, punto, str(n), str(self.ahora))
        self.addCleanup(lambda: hijo.poll() is None and hijo.kill())
        salida, error = hijo.communicate(timeout=120)
        self.assertEqual(hijo.returncode, 77, (punto, n, salida[-2000:], error[-4000:]))
        self.ahora += 2000
        # Lo que dejó la caída ya cumple §1.8: ni fila sin paso ni paso sin fila.
        self.invariantes()

    def terminar(self, esperada):
        self.hasta(retenida, maximo=120)
        fila, = self.filas()
        self.assertEqual((fila.estado, fila.motivo, self.resumen(fila)),
                         ("retenida", "continuaciones-agotadas", esperada))
        estado = self.estado()
        self.assertEqual([t.id for t in estado.trenes], [i.tren for i in fila.intentos])
        self.assertEqual(len(self.eventos("diagnostico-apartado")), len(esperada))
        self.assertFalse(self.eventos("continuacion-reconciliada"))
        self.assertFalse(self.eventos("continuacion-sin-fila"))
        self.contabilidad()

    def test_sin_caida(self):
        self.terminar(CADENA)


def prueba(punto, n, rearmar=False):
    def probar(self):
        if rearmar:
            self.hasta(apartada)
            self.avanzar_main()
            self.ruta_contexto.write_text(json.dumps(self.ctx.config))
        self.morir(punto, n)
        if rearmar:
            self.hasta(retenida, maximo=160)
            fila, = self.filas()
            self.assertEqual(fila.intentos[1].modo, "rearmar")
            self.assertEqual(len(self.eventos("diagnostico-apartado")), len(fila.intentos))
            self.assertFalse(self.eventos("continuacion-reconciliada"))
            self.contabilidad()
        else:
            self.terminar(CADENA)
    return probar


for punto in ("fila-antes", "fila-dentro", "fila-commit"):
    for n in range(1, ESCRITURAS + 1):
        setattr(Caidas, f"test_{punto.replace('-', '_')}_{n}", prueba(punto, n))
    for n in range(1, 4):
        setattr(Caidas, f"test_rearmar_{punto.replace('-', '_')}_{n}", prueba(punto, n, rearmar=True))
for punto in FRONTERAS:
    for n in range(1, REPETICIONES + 1):
        setattr(Caidas, f"test_{punto.replace('-', '_')}_{n}", prueba(punto, n))


if __name__ == "__main__":
    unittest.main()
