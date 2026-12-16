"""Simulación de las guías, sin conectar a ningún runtime.

La referencia reproduce un uso redundante posible: relanzar al retomar
un encargo nativo, reactivar en cada plazo y reenviar cada aviso. Ambas
variantes respetan la idempotencia de T3. No son métricas de producción.
"""

import unittest
from pathlib import Path
from typing import NamedTuple


class Encargo(NamedTuple):
    unidad: str = "A"
    rol: str = "review"
    puesto: int = 1
    ronda: int = 1
    alcance: str = "docs"
    sha: str = "abc"
    intento: str = "original"


def simular(seguimiento):
    historial = {}
    activos = set()
    evidencia = {}
    avisos = []
    reactivaciones = 0
    plazos = []
    original = Encargo()

    def lanzar(clave, t3=False):
        if (t3 or seguimiento) and clave in historial:
            return historial[clave]
        identificador = len(activos) + len(evidencia) + 1
        activos.add(identificador)
        historial[clave] = identificador
        return identificador

    def recoger(identificador, resultado):
        if identificador in activos:
            activos.remove(identificador)
            evidencia[identificador] = resultado

    lanzar(original, t3=True)  # T3 acepta, se pierde el recibo.
    tarea = lanzar(original, t3=True)
    assert tarea in activos and not evidencia
    for _ in range(2):  # El mismo pendingApproval requiere intervención.
        if not seguimiento or "permiso" not in avisos:
            avisos.append("permiso")
    avisos.append("actualización obligatoria")
    # Tras la aprobación, next entrega el resultado por evento, dos veces.
    recoger(tarea, "dictamen")
    recoger(tarea, "dictamen")
    assert lanzar(original, t3=True) == tarea

    segundo = original._replace(puesto=2)
    lanzar(segundo)  # Recibo nativo perdido, el ID figura entre los activos.
    agente = lanzar(segundo)
    for vencimiento in range(3):
        plazos.append(60 if seguimiento and vencimiento >= 2 else 30)
        if not seguimiento:
            reactivaciones += 1
            avisos.append("sin cambios")
    recoger(agente, "fallo")
    for pendiente in list(activos):
        recoger(pendiente, "cancelado")  # Duplicado de la referencia.
    for clave in (segundo._replace(intento="respaldo"),
                  original._replace(ronda=2),
                  original._replace(rol="corrección"),
                  original._replace(sha="def"),
                  original._replace(unidad="B"),
                  original._replace(alcance="tests")):
        recoger(lanzar(clave), "corrección" if clave.rol == "corrección" else "dictamen")
    assert not activos
    return (len(evidencia), reactivaciones, len(avisos)), plazos, avisos, evidencia


class Secuencia(unittest.TestCase):
    def test_misma_secuencia(self):
        antes, *_ = simular(False)
        despues, plazos, avisos, evidencia = simular(True)
        print("Despachos, reactivaciones, avisos | antes", antes, "| después", despues)
        self.assertEqual(antes, (9, 3, 6))
        self.assertEqual(despues, (8, 0, 2))
        self.assertEqual(plazos, [30, 30, 60])
        self.assertEqual(avisos, ["permiso", "actualización obligatoria"])
        self.assertCountEqual(evidencia.values(), ["dictamen"] * 6 + ["fallo", "corrección"])

    def test_guias(self):
        docs = Path(__file__).resolve().parents[1] / "docs"
        nativa = " ".join((docs / "native-subagents.md").read_text().split())
        t3 = " ".join((docs / "t3-delegation.md").read_text().split())
        for regla in ("unidad, rol, puesto, ronda, alcance e instantánea",
                      "cada dictamen una sola vez", "dos vencimientos consecutivos",
                      "duplica el plazo", "sin novedades no genera aviso",
                      "estado terminal del hijo y sus descendientes"):
            self.assertIn(regla, nativa)
        for regla in ("native-subagents.md#seguimiento-común", "mismo `clientRequestId`",
                      "acción `next`", "por `taskId`", "sin sondeos",
                      "`pendingApproval`", 'action: "archive"'):
            self.assertIn(regla, t3)


if __name__ == "__main__":
    unittest.main()
