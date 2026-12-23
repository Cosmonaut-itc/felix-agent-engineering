#!/usr/bin/python3 -I
"""Cierra los procesos git del usuario que pasan de un tope de memoria (macOS)."""
from __future__ import annotations

import argparse
import ctypes
import math
import os
import signal
import struct
import sys
import time
from typing import NamedTuple, Optional

GB = 1024 ** 3
GRACIA = 2.0  # Segundos entre SIGTERM y SIGKILL.
PROC_UID_ONLY = 4  # sys/proc_info.h
CTL_KERN, KERN_PROCARGS2 = 1, 49  # sys/sysctl.h


class UsoV0(ctypes.Structure):
    """struct rusage_info_v0 de sys/resource.h."""
    _fields_ = [('uuid', ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        'user_time', 'system_time', 'pkg_idle_wkups', 'interrupt_wkups', 'pageins', 'wired_size',
        'resident_size', 'phys_footprint', 'proc_start_abstime', 'proc_exit_abstime')]


class Sistema:
    def __init__(self) -> None:
        self.libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        self.uid = os.getuid()
        self.ruta = ctypes.create_string_buffer(4096)

    def pids(self) -> list[int]:
        lista = self.libc.proc_listpids
        capacidad = lista(PROC_UID_ONLY, self.uid, None, 0) // 4 + 256
        buffer = (ctypes.c_int32 * capacidad)()
        leidos = lista(PROC_UID_ONLY, self.uid, buffer, ctypes.sizeof(buffer))
        if leidos <= 0:
            raise OSError(ctypes.get_errno(), 'proc_listpids')
        return buffer[:leidos // 4]

    def ejecutable(self, pid: int) -> str:
        largo = self.libc.proc_pidpath(pid, self.ruta, len(self.ruta))
        return os.fsdecode(self.ruta.raw[:largo]) if largo > 0 else ''

    def uso(self, pid: int) -> Optional[tuple[int, int]]:
        """Hora de inicio y huella física, que incluye la memoria comprimida; RSS no la cuenta."""
        datos = UsoV0()
        if self.libc.proc_pid_rusage(pid, 0, ctypes.byref(datos)) != 0:
            return None
        return datos.proc_start_abstime, datos.phys_footprint

    def argumentos(self, pid: int) -> str:
        mib = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid)
        largo = ctypes.c_size_t(os.sysconf('SC_ARG_MAX'))
        buffer = ctypes.create_string_buffer(largo.value)
        if self.libc.sysctl(mib, 3, buffer, ctypes.byref(largo), None, ctypes.c_size_t(0)) != 0:
            return '?'
        # argc, ruta del ejecutable, relleno de ceros, argumentos y entorno.
        crudo = buffer.raw[:largo.value]
        argc = struct.unpack_from('i', crudo)[0]
        argv = crudo[4:].partition(b'\0')[2].lstrip(b'\0').split(b'\0')[:argc]
        return b' '.join(argv).decode('utf-8', 'replace')

    def enviar(self, pid: int, senal: int) -> None:
        os.kill(pid, senal)


class Exceso(NamedTuple):
    pid: int
    inicio: int
    ejecutable: str
    memoria: int


def excesos(sistema: Sistema, umbral: int) -> list[Exceso]:
    encontrados = []
    for pid in sistema.pids():
        ejecutable = sistema.ejecutable(pid)
        if ejecutable.rpartition('/')[2] != 'git':
            continue
        uso = sistema.uso(pid)
        if uso and uso[1] > umbral:
            encontrados.append(Exceso(pid, uso[0], ejecutable, uso[1]))
    return encontrados


def es_el_mismo(sistema: Sistema, e: Exceso) -> bool:
    uso = sistema.uso(e.pid)
    return uso is not None and uso[0] == e.inicio and sistema.ejecutable(e.pid) == e.ejecutable


def enviar(sistema: Sistema, e: Exceso, senal: int) -> bool:
    if not es_el_mismo(sistema, e):
        return False
    try:
        sistema.enviar(e.pid, senal)
    except OSError:  # Terminó entre la comprobación y la señal, o no hay permiso.
        return False
    return True


def esperar_fin(sistema: Sistema, procesos: list[Exceso], segundos: float) -> list[Exceso]:
    limite = time.monotonic() + segundos
    while True:
        procesos = [e for e in procesos if es_el_mismo(sistema, e)]
        if not procesos or time.monotonic() >= limite:
            return procesos
        time.sleep(0.05)


def anotar(resultado: str, e: Exceso, argumentos: str) -> None:
    # Un salto de línea en los argumentos no debe partir la línea.
    limpios = ''.join(c if c.isprintable() else ' ' for c in argumentos)[:160]
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {resultado} pid={e.pid} "
          f"memoria={e.memoria / GB:.1f}GB args={limpios}", flush=True)


def pasada(sistema: Sistema, umbral: int, seco: bool, avisados: set[tuple[int, int]],
           gracia: float = GRACIA) -> None:
    """Un ciclo. `avisados` evita repetir la línea de un proceso que sigue vivo."""
    actuales = excesos(sistema, umbral)
    avisados.intersection_update({(e.pid, e.inicio) for e in actuales})
    if not actuales:
        return
    argumentos = {e: sistema.argumentos(e.pid) for e in actuales}
    if seco:
        resultados = {e: 'seco' for e in actuales}
    else:
        enviados = [e for e in actuales if enviar(sistema, e, signal.SIGTERM)]
        resultados = {e: 'cerrado SIGTERM' for e in enviados}
        tercos = [e for e in esperar_fin(sistema, enviados, gracia) if enviar(sistema, e, signal.SIGKILL)]
        resultados.update({e: 'cerrado SIGKILL' for e in tercos})
        resultados.update({e: 'sigue vivo' for e in esperar_fin(sistema, tercos, gracia)})
    for e, resultado in resultados.items():
        if (e.pid, e.inicio) in avisados:
            continue
        anotar(resultado, e, argumentos[e])
        if not resultado.startswith('cerrado'):
            avisados.add((e.pid, e.inicio))


def positivo(texto: str) -> float:
    valor = float(texto)
    if not (math.isfinite(valor) and valor > 0):
        raise argparse.ArgumentTypeError('debe ser mayor que 0')
    return valor


def opciones(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--umbral-gb', type=positivo, default=6, help='memoria por proceso (6)')
    parser.add_argument('--intervalo', type=positivo, default=3, help='segundos entre ciclos (3)')
    parser.add_argument('--seco', action='store_true', help='anota sin cerrar')
    parser.add_argument('--una-vez', action='store_true', help='un solo ciclo')
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    o = opciones(argv)
    if sys.platform != 'darwin':
        print('git-memoria sólo funciona en macOS', file=sys.stderr)
        return 1
    sistema, avisados = Sistema(), set()
    while True:
        inicio = time.monotonic()
        pasada(sistema, int(o.umbral_gb * GB), o.seco, avisados)
        if o.una_vez:
            return 0
        time.sleep(max(0.1, o.intervalo - (time.monotonic() - inicio)))


if __name__ == '__main__':
    raise SystemExit(main())
