"""Funciones SQLar de SQLite, con la semántica de ext/misc/sqlar.c."""

import _sqlite3
import ctypes as C
from ctypes.util import find_library
import sqlite3
import sys
import zlib


def _funcion(biblioteca, nombre, resultado, *argumentos):
    funcion = getattr(biblioteca, nombre)
    funcion.restype = resultado
    funcion.argtypes = argumentos
    return funcion


_sqlite = C.CDLL(getattr(_sqlite3, "__file__", None))
# Un módulo incluido en el ejecutable de Python carece de __file__.
_zlib = C.CDLL(getattr(zlib, "__file__", None))
if not hasattr(_zlib, "compress"):
    _zlib = C.CDLL(find_library("z"))
_ptr = C.c_void_p
_callback = C.CFUNCTYPE(None, _ptr, C.c_int, C.POINTER(_ptr))
_registrar = _funcion(_sqlite, "sqlite3_create_function_v2", C.c_int,
                      _ptr, C.c_char_p, C.c_int, C.c_int, _ptr, _callback, _ptr, _ptr, _ptr)
_tipo = _funcion(_sqlite, "sqlite3_value_type", C.c_int, _ptr)
_bytes = _funcion(_sqlite, "sqlite3_value_bytes", C.c_int, _ptr)
_blob = _funcion(_sqlite, "sqlite3_value_blob", _ptr, _ptr)
_int64 = _funcion(_sqlite, "sqlite3_value_int64", C.c_int64, _ptr)
_reservar = _funcion(_sqlite, "sqlite3_malloc64", _ptr, C.c_uint64)
_liberar = _funcion(_sqlite, "sqlite3_free", None, _ptr)
_valor = _funcion(_sqlite, "sqlite3_result_value", None, _ptr, _ptr)
_resultado = _funcion(_sqlite, "sqlite3_result_blob", None, _ptr, _ptr, C.c_int, _ptr)
_sin_memoria = _funcion(_sqlite, "sqlite3_result_error_nomem", None, _ptr)
_error = _funcion(_sqlite, "sqlite3_result_error", None, _ptr, C.c_char_p, C.c_int)
_cota = _funcion(_zlib, "compressBound", C.c_ulong, C.c_ulong)
_comprimir = _funcion(_zlib, "compress", C.c_int, _ptr, C.POINTER(C.c_ulong), _ptr, C.c_ulong)
_descomprimir = _funcion(_zlib, "uncompress", C.c_int,
                        _ptr, C.POINTER(C.c_ulong), _ptr, C.c_ulong)

SQLITE_BLOB = 4
SQLITE_UTF8 = 1
SQLITE_INNOCUOUS = 0x200000
SQLITE_TRANSIENT = _ptr(-1)
Z_OK = 0


@_callback
def _sqlar_compress(contexto, cantidad, args):
    valor = args[0]
    if _tipo(valor) != SQLITE_BLOB:
        _valor(contexto, valor)
        return
    entrada = _blob(valor)
    tamano = _bytes(valor)
    salida = C.c_ulong(_cota(tamano))
    memoria = _reservar(salida.value)
    if not memoria:
        _sin_memoria(contexto)
        return
    try:
        if _comprimir(memoria, C.byref(salida), entrada, tamano) != Z_OK:
            _error(contexto, b"error in compress()", -1)
        elif salida.value < tamano:
            _resultado(contexto, memoria, salida.value, SQLITE_TRANSIENT)
        else:
            _valor(contexto, valor)
    finally:
        _liberar(memoria)


@_callback
def _sqlar_uncompress(contexto, cantidad, args):
    valor = args[0]
    original = _int64(args[1])
    if original <= 0:
        _valor(contexto, valor)
        return
    tamano = _bytes(valor)
    if original == tamano:
        _valor(contexto, valor)
        return
    entrada = _blob(valor)
    salida = C.c_ulong(original)
    memoria = _reservar(original)
    if not memoria:
        _sin_memoria(contexto)
        return
    try:
        if _descomprimir(memoria, C.byref(salida), entrada, tamano) != Z_OK:
            _error(contexto, b"error in uncompress()", -1)
        else:
            _resultado(contexto, memoria, salida.value, SQLITE_TRANSIENT)
    finally:
        _liberar(memoria)


def registrar_sqlar(db):
    # create_function convierte TEXT a str antes del callback. SQLar opera
    # sobre sqlite3_value para admitir TEXT con los bytes de un flujo zlib.
    # En CPython, el primer campo de Connection tras PyObject_HEAD es sqlite3*.
    if sys.implementation.name != "cpython" or not isinstance(db, sqlite3.Connection):
        raise sqlite3.NotSupportedError("el registro de SQLar requiere sqlite3 de CPython")
    conexion = _ptr.from_address(id(db) + object.__basicsize__).value
    for nombre, cantidad, callback in (
        (b"sqlar_compress", 1, _sqlar_compress),
        (b"sqlar_uncompress", 2, _sqlar_uncompress),
    ):
        codigo = _registrar(conexion, nombre, cantidad, SQLITE_UTF8 | SQLITE_INNOCUOUS,
                            None, callback, None, None, None)
        if codigo:
            raise sqlite3.OperationalError(f"no se pudo registrar {nombre.decode()} ({codigo})")
