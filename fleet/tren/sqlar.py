"""Funciones SQLar de SQLite, con la semántica de ext/misc/sqlar.c."""

import re
import sys
import zlib


def _sqlar_compress(valor):
    if not isinstance(valor, bytes):
        return valor
    comprimido = zlib.compress(valor)
    return comprimido if len(comprimido) < len(valor) else valor


def _tamano_entero(valor):
    if isinstance(valor, int):
        return valor
    if isinstance(valor, float):
        return int(max(-2**63, min(valor, 2**63 - 1)))
    # SQLite toma el prefijo entero decimal de TEXT y BLOB. Un negativo vale
    # igual que cero para decidir si hay que inflar.
    texto = valor if isinstance(valor, bytes) else (valor or "").encode("utf-8")
    prefijo = re.match(rb"[ \t\n\r\f\v]*([+-]?)([0-9]+)", texto)
    if prefijo is None or prefijo[1] == b"-":
        return 0
    digitos = prefijo[2].lstrip(b"0") or b"0"
    return min(int(digitos[:20]), 2**63 - 1)


def _sqlar_uncompress(valor, tamano):
    tamano = _tamano_entero(tamano)
    if tamano <= 0:
        return valor
    if isinstance(valor, bytes):
        entrada = valor
    else:
        entrada = ("" if valor is None else str(valor)).encode("utf-8")
    if tamano == len(entrada):
        return valor

    # Un byte extra permite detectar que el tamaño declarado es insuficiente.
    flujo = zlib.decompressobj()
    salida = flujo.decompress(entrada, min(tamano + 1, sys.maxsize))
    if not flujo.eof or len(salida) > tamano:
        raise zlib.error("error in uncompress()")
    return salida


def registrar_sqlar(db):
    # create_function recibe TEXT válido en UTF-8. El esquema pasa BLOB e INTEGER.
    db.create_function("sqlar_compress", 1, _sqlar_compress)
    db.create_function("sqlar_uncompress", 2, _sqlar_uncompress)
