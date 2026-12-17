"""Pruebas de Q que S no cumple todavía, sin borrar ni relajar sus aserciones.

`conflicto_n` marca una garantía de Q que exige cambiar un contrato de N. La
clave remite a la sección del mismo nombre en diseno.md (evidencia/9724-s).
`pendiente_s` marca un fallo de S sin causa demostrada. Las dos son
`expectedFailure`: si S llega a cumplir la prueba, la corrida falla por
éxito inesperado y obliga a quitar la marca.
"""
import unittest

CLAVES = {
    "K1": "N acredita el aterrizaje leyendo main; no exige la identidad del ACK de Q",
    "K2": "transporte incierto con main sin C es Incierto('ascendencia-incierta')",
    "K3": "U2: una lectura EnBase resuelve el envío posible u olvidado como no llegado",
    "K4": "importar: el histórico sin fila ejecutando se retira y vale el certificado vigente",
    "K5": "la pausa congela reducir: ni rearme temprano ni pausa diferida",
    "K6": "la fusión se evalúa sobre main (principal), no sobre la punta del PR",
}


def conflicto_n(clave):
    if clave not in CLAVES:
        raise ValueError(clave)

    def marcar(prueba):
        prueba.conflicto_n = clave
        return unittest.expectedFailure(prueba)
    return marcar


def pendiente_s(nota):
    def marcar(prueba):
        prueba.pendiente_s = nota
        return unittest.expectedFailure(prueba)
    return marcar
