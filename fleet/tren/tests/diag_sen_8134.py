"""Diagnóstico temporal de SEN-8134: por qué el tick auxiliar aparece terminado con 0.

No es una prueba: `discover` no lo recoge. Corre los tests de `fleet/tren/tests` con
`subprocess.Popen` espiado y el auxiliar `tick.py` instrumentado, y anota cada caso
en que el auxiliar se ve terminado antes de que el test lo mate.
Uso: python3 -I diag_sen_8134.py completa | uno SEGUNDOS | clase SEGUNDOS
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import time
import traceback
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
REGISTRO = Path(os.environ.get('DIAG_REGISTRO', 'diag-sen-8134.jsonl')).resolve()
CASO = 'test_jale.JaleTests.test_crash_real_tick_durante_lanzamiento_se_reengancha'
PopenReal = subprocess.Popen
waitpid_real = os.waitpid
auxiliares = set()


def anotar(**datos):
    """:param datos: Campos del evento. :returns: None. Agrega una línea JSON al registro."""
    datos.update(t=round(time.time(), 3), pid=os.getpid(), modo=sys.argv[1])
    with REGISTRO.open('a') as archivo:
        archivo.write(json.dumps(datos, default=str) + '\n')


def waitpid_espiado(pid, opciones):
    """:param pid: Proceso pedido. :param opciones: Banderas. :returns: Lo que da `os.waitpid`."""
    try:
        resultado = waitpid_real(pid, opciones)
    except OSError as error:
        if pid in auxiliares or pid <= 0:
            anotar(evento='waitpid-error', pedido=pid, error=repr(error),
                   pila=traceback.format_stack(limit=6))
        raise
    if resultado[0] in auxiliares:
        anotar(evento='waitpid-auxiliar', pedido=pid, resultado=resultado,
               pila=traceback.format_stack(limit=6))
    return resultado


def instrumentar(ruta):
    """:param ruta: `tick.py` del test. :returns: None. Reescribe el auxiliar con marcas en su carpeta."""
    texto = ruta.read_text()
    final = 'while True:\n    signal.pause()\n'
    if not texto.endswith(final):
        return
    cuerpo = texto[:-len(final)]
    ruta.write_text(
        'import atexit, os, signal, time\n'
        '_d = ' + repr(str(ruta.parent)) + '\n'
        'def _m(nombre, valor=""):\n'
        '    with open(os.path.join(_d, "aux-" + nombre), "w") as a:\n'
        '        a.write(str(time.time()) + " " + str(valor))\n'
        '_m("inicio", [(int(s), str(signal.getsignal(s))) for s in sorted(signal.valid_signals())\n'
        '              if signal.getsignal(s) != signal.SIG_DFL])\n'
        '_m("mascara", sorted(int(s) for s in signal.pthread_sigmask(signal.SIG_BLOCK, [])))\n'
        'atexit.register(_m, "atexit")\n'
        'try:\n' + textwrap.indent(cuerpo, '    ') +
        'except BaseException as error:\n'
        '    _m("excepcion", repr(error))\n'
        '    raise\n'
        '_m("suite-volvio", [(int(s), str(signal.getsignal(s))) for s in sorted(signal.valid_signals())\n'
        '                    if signal.getsignal(s) != signal.SIG_DFL])\n'
        'while True:\n'
        '    signal.pause()\n'
        '    _m("pause-volvio")\n')


class Espia(PopenReal):
    """Popen que instrumenta el auxiliar y anota cuándo se ve terminado por `poll`."""

    def __init__(self, *args, **kwargs):
        """:param args: Los de Popen. :param kwargs: Los de Popen. :returns: None."""
        argv = args[0] if args else kwargs.get('args')
        self.carpeta = None
        if isinstance(argv, list) and len(argv) == 2 and str(argv[1]).endswith('tick.py'):
            instrumentar(Path(argv[1]))
            self.carpeta = Path(argv[1]).parent
        super().__init__(*args, **kwargs)
        if self.carpeta is not None:
            self.inicio = time.time()
            self.visto = False
            auxiliares.add(self.pid)

    def kill(self):
        """:returns: None. Antes de matar al auxiliar anota si su `pause` ya había regresado."""
        if self.carpeta is not None and (self.carpeta / 'aux-pause-volvio').exists():
            anotar(evento='pause-volvio-y-siguio', auxiliar=self.pid,
                   segundos=round(time.time() - self.inicio, 3))
        super().kill()

    def poll(self):
        """:returns: El código de salida o None. Anota la primera vez que el auxiliar se ve terminado."""
        codigo = super().poll()
        if self.carpeta is not None and codigo is not None and not self.visto:
            self.visto = True
            try:
                os.kill(self.pid, 0)
                vivo = True
            except OSError as error:
                vivo = repr(error)
            marcas = {}
            for marca in sorted(self.carpeta.glob('aux-*')):
                marcas[marca.name] = marca.read_text()[:600]
            ps = PopenReal(['ps', '-o', 'pid,ppid,pgid,stat,etime,command', '-p', str(self.pid)],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT).communicate()[0]
            anotar(evento='auxiliar-terminado', auxiliar=self.pid, codigo=codigo, vivo=vivo,
                   segundos=round(time.time() - self.inicio, 3), marcas=marcas,
                   ps=ps.decode(errors='replace')[-400:], carga=os.getloadavg(),
                   archivos=sorted(p.name for p in self.carpeta.iterdir()))
        return codigo


def instalar():
    """:returns: None. Sustituye Popen y waitpid en este proceso."""
    subprocess.Popen = Espia
    os.waitpid = waitpid_espiado
    seguro = getattr(subprocess, '_del_safe', None)
    if seguro is not None and hasattr(seguro, 'waitpid'):
        seguro.waitpid = waitpid_espiado


def correr(nombres, limite):
    """:param nombres: Ids de tests. :param limite: Instante monotónico de corte. :returns: (corridos, fallos)."""
    corridos = fallos = 0
    cargador = unittest.defaultTestLoader
    with open(os.devnull, 'w') as nulo:
        while time.monotonic() < limite:
            for nombre in nombres:
                if time.monotonic() >= limite:
                    break
                resultado = unittest.TextTestRunner(stream=nulo, verbosity=0).run(
                    cargador.loadTestsFromName(nombre))
                corridos += resultado.testsRun
                for test, traza in resultado.failures + resultado.errors:
                    fallos += 1
                    anotar(evento='fallo', test=test.id(), traza=traza[-1200:])
    return corridos, fallos


def main():
    """:returns: Código de salida. Siempre 0 salvo error del propio diagnóstico."""
    modo = sys.argv[1]
    instalar()
    anotar(evento='inicio', python=sys.version, carga=os.getloadavg())
    if modo == 'completa':
        programa = unittest.main(module=None, argv=['diag', 'discover', '-s', str(TESTS)], exit=False)
        resultado = programa.result
        for test, traza in resultado.failures + resultado.errors:
            anotar(evento='fallo', test=test.id(), traza=traza[-1200:])
        anotar(evento='fin', corridos=resultado.testsRun,
               fallos=len(resultado.failures) + len(resultado.errors))
        return 0
    limite = time.monotonic() + float(sys.argv[2])
    import test_jale
    nombres = [CASO]
    if modo == 'clase':
        nombres = ['test_jale.JaleTests.' + n for n in
                   unittest.defaultTestLoader.getTestCaseNames(test_jale.JaleTests)]
    corridos, fallos = correr(nombres, limite)
    anotar(evento='fin', corridos=corridos, fallos=fallos, carga=os.getloadavg())
    return 0


if __name__ == '__main__':
    sys.exit(main())
