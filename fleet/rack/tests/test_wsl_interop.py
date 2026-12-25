import datetime
import errno
import fcntl
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_rack import sample, serve, snapshot


class InteropSnapshotTests(unittest.TestCase):
    def setUp(self):
        temporal = TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.home = Path(temporal.name)
        self.wsl = self.home / 'run-wsl'
        self.wsl.mkdir()
        (self.wsl / '1_interop').touch()
        self.log = self.home / '.local/state/pao/wsl-interop/transiciones.jsonl'
        self.entorno = {'WSL_INTEROP': '/run/WSL/42_interop', 'PATH': '/usr/bin', 'EJEMPLO': 'conservar'}
        for nombre, reemplazo in (
                ('command', patch.object(snapshot, 'command', return_value='{}')),
                ('desk_guard', patch.object(snapshot, 'desk_guard', return_value=None)),
                ('desk_orphans', patch.object(snapshot, 'desk_orphans', return_value=([], 0))),
                ('run', patch.object(snapshot.subprocess, 'run')),
                ('environ', patch.dict(os.environ, self.entorno, clear=True))):
            setattr(self, nombre, reemplazo.start())
            self.addCleanup(reemplazo.stop)
        self.cmd = '/mnt/c/Windows/System32/cmd.exe'
        self.powershell = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
        self.sano = subprocess.CompletedProcess([], 0, '', '')
        self.caido = subprocess.CompletedProcess([], 1, '', 'otra línea\r\nInvalid argument\r\n')
        self.procesos = [dict(pid=42, inicio='2026-01-01T00:00:00Z', sesion=0)]
        self.forense = subprocess.CompletedProcess([], 0, json.dumps(self.procesos), '')
        self.run.return_value = self.sano

    def foto(self, modo='linux', wsl=None):
        return snapshot.collect(modo, 'desk', home=self.home, proc=self.home,
                                wsl_run=self.wsl if wsl is None else wsl)

    def sonda(self):
        return self.foto()['wsl_interop']

    def filas(self):
        return [json.loads(linea) for linea in self.log.read_text().splitlines()]

    def test_sano_usa_socket_base_con_el_resto_del_entorno_y_sin_forense(self):
        dato = self.sonda()
        self.assertTrue(dato['ok'])
        self.assertIsNone(dato['detalle'])
        self.assertIs(type(dato['ms']), int)
        self.assertGreaterEqual(dato['ms'], 0)
        utc = dato['desde']
        self.assertEqual(datetime.datetime.fromisoformat(utc).utcoffset(), datetime.timedelta(0))
        self.assertEqual(self.filas(), [dict(utc=utc, ok=True, detalle=None,
                                             wslhost=None, wslhost_error=None)])
        self.assertEqual(self.log.parent.stat().st_mode & 0o777, 0o700)
        self.run.assert_called_once()
        args, kwargs = self.run.call_args
        self.assertEqual(args[0], [self.cmd, '/d', '/c', 'exit', '0'])
        self.assertEqual(kwargs['timeout'], 5)
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertTrue(kwargs['capture_output'])
        self.assertEqual(kwargs['env'], dict(self.entorno, WSL_INTEROP=str(self.wsl / '1_interop')))
        self.assertEqual(dict(os.environ), self.entorno)

    def test_caida_persistente_y_recuperacion_registran_solo_transiciones(self):
        self.run.side_effect = [self.caido, self.forense, self.caido, self.sano]
        caida = self.sonda()
        self.assertEqual((caida['ok'], caida['detalle']), (False, 'Invalid argument'))
        self.assertEqual(self.filas(), [dict(utc=caida['desde'], ok=False, detalle='Invalid argument',
                                             wslhost=self.procesos, wslhost_error=None)])
        _, forense = self.run.call_args_list
        args, kwargs = forense
        self.assertEqual(args[0][:4], [self.powershell, '-NoProfile', '-NonInteractive', '-Command'])
        for termino in ('Win32_Process', 'wslhost.exe', '--vm-id', '--distro-id',
                        'CreationDate', 'SessionId', 'ConvertTo-Json'):
            self.assertIn(termino, args[0][4])
        self.assertEqual(kwargs['timeout'], 5)
        self.assertEqual(os.environ if kwargs.get('env') is None else kwargs['env'], self.entorno)
        self.assertEqual(self.sonda()['desde'], caida['desde'])
        self.assertEqual(len(self.filas()), 1)
        recuperado = self.sonda()
        self.assertTrue(recuperado['ok'])
        self.assertEqual(self.filas()[1], dict(utc=recuperado['desde'], ok=True, detalle=None,
                                              wslhost=None, wslhost_error=None))
        self.assertEqual([llamada.args[0][0] for llamada in self.run.call_args_list],
                         [self.cmd, self.powershell, self.cmd, self.cmd])

    def test_socket_ausente_es_caida_sin_lanzar_cmd(self):
        for socket in ('ausente', 'enlace-roto'):
            with self.subTest(socket=socket):
                ruta = self.wsl / socket
                if socket == 'enlace-roto':
                    ruta.symlink_to(self.wsl / 'no-existe')
                os.environ['PAO_RACK_INTEROP_SOCKET'] = str(ruta)
                self.run.reset_mock()
                self.run.side_effect = [self.forense]
                dato = self.sonda()
                self.assertEqual((dato['ok'], dato['detalle']), (False, 'socket ausente'))
                self.assertNotIn(self.cmd, [llamada.args[0][0] for llamada in self.run.call_args_list])

    def test_timeout_de_cmd(self):
        self.run.side_effect = [subprocess.TimeoutExpired(self.cmd, 5), self.forense]
        dato = self.sonda()
        self.assertEqual((dato['ok'], dato['detalle']), (False, 'timeout'))

    def test_error_de_exec_y_salida_larga(self):
        for cmd, esperado in (
                (OSError(errno.EINVAL, 'Invalid argument', self.cmd), 'Invalid argument'),
                (subprocess.CompletedProcess([], 42, '', ''), 'rc=42'),
                (subprocess.CompletedProcess([], 1, '', 'primera\n' + 'x' * 121), 'x' * 120)):
            with self.subTest(esperado=esperado):
                self.run.side_effect = [cmd]
                self.log.parent.mkdir(parents=True, exist_ok=True)
                self.log.write_text(json.dumps(dict(utc='2026-01-01T00:00:00+00:00', ok=False)) + '\n')
                self.assertEqual(self.sonda()['detalle'], esperado)

    def test_fallo_forense_conserva_la_caida(self):
        self.run.side_effect = [self.caido, subprocess.TimeoutExpired(self.powershell, 5)]
        dato = self.sonda()
        self.assertFalse(dato['ok'])
        self.assertEqual(self.filas()[0], dict(utc=dato['desde'], ok=False, detalle='Invalid argument',
                                             wslhost=None, wslhost_error='timeout'))

    def test_rota_el_log_solo_al_escribir_una_transicion(self):
        self.log.parent.mkdir(parents=True)
        anterior = json.dumps(dict(utc='2026-01-01T00:00:00+00:00', ok=False))
        texto = anterior + '\n' + 'x' * (256 * 1024 + 1)
        self.log.write_text(texto)
        self.run.side_effect = [self.caido, self.sano]
        self.assertEqual(self.sonda()['desde'], json.loads(anterior)['utc'])
        rotado = self.log.with_suffix('.jsonl.1')
        self.assertFalse(rotado.exists())
        dato = self.sonda()
        self.assertEqual(rotado.read_text(), texto)
        self.assertEqual([fila['utc'] for fila in self.filas()], [dato['desde']])

    def test_ignora_la_ultima_linea_incompleta_y_puede_volver_a_escribir(self):
        inicial = self.sonda()
        with self.log.open('ab') as archivo:
            archivo.write(b'{"utc":\xff')
        self.assertEqual(self.sonda()['desde'], inicial['desde'])
        self.run.side_effect = [self.caido, self.forense, self.caido]
        caida = self.sonda()
        self.assertEqual(json.loads(self.log.read_bytes().splitlines()[-1])['utc'], caida['desde'])
        self.assertEqual(self.sonda()['desde'], caida['desde'])

    def test_fallo_de_escritura_deja_la_sonda_disponible(self):
        self.log.parent.parent.mkdir(parents=True)
        self.log.parent.touch()
        dato = self.sonda()
        self.assertTrue(dato['ok'])
        self.assertIsNone(dato['desde'])

    def candado(self):
        self.log.parent.mkdir(parents=True)
        return (self.log.parent / 'transiciones.lock').open('a')

    def test_candado_ocupado_hasta_el_plazo_publica_sin_escribir(self):
        with self.candado() as candado, patch.object(snapshot, 'INTEROP_LOCK_WAIT', .3):
            fcntl.flock(candado, fcntl.LOCK_EX)
            self.run.side_effect = [self.caido]
            inicio = time.monotonic()
            dato = self.sonda()
        self.assertLess(time.monotonic() - inicio, 2)
        self.assertEqual((dato['ok'], dato['detalle'], dato['desde']), (False, 'Invalid argument', None))
        self.assertFalse(self.log.exists())
        self.assertEqual(self.run.call_count, 1)

    def test_candado_liberado_antes_del_plazo_registra_la_transicion(self):
        with self.candado() as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            threading.Timer(.2, fcntl.flock, (candado, fcntl.LOCK_UN)).start()
            dato = self.sonda()
        self.assertTrue(dato['ok'])
        self.assertEqual([fila['utc'] for fila in self.filas()], [dato['desde']])

    def test_la_sonda_corre_en_paralelo_desde_el_inicio_de_la_foto(self):
        def lento(*args, **kwargs):
            time.sleep(2)
            return self.sano
        controlador = self.home / '.local/lib/pao-pueue-desk/control.py'
        controlador.parent.mkdir(parents=True)
        controlador.touch()
        self.run.side_effect = lento
        self.command.side_effect = lambda *args, **kwargs: time.sleep(.4) or '{}'
        with patch.object(snapshot, 'read_control', side_effect=lambda *args: time.sleep(1.6)):
            inicio = time.monotonic()
            dato = self.sonda()
        self.assertLess(time.monotonic() - inicio, 3.5)
        self.assertTrue(dato['ok'])
        self.assertGreaterEqual(dato['ms'], 2000)

    def test_rotacion_interrumpida_conserva_la_ultima_transicion(self):
        self.log.parent.mkdir(parents=True)
        anterior = dict(utc='2026-01-01T00:00:00+00:00', ok=True)
        self.log.with_suffix('.jsonl.1').write_text(json.dumps(anterior) + '\n')
        self.assertEqual(self.sonda()['desde'], anterior['utc'])
        self.assertFalse(self.log.exists())

    def test_sin_directorio_wsl_o_con_macos_no_hay_campo_ni_sonda(self):
        self.assertNotIn('wsl_interop', self.foto(wsl=self.home / 'ausente'))
        self.assertNotIn('wsl_interop', self.foto(modo='macos'))
        self.run.assert_not_called()

    def test_variable_de_prueba_cambia_solo_el_socket_del_comando(self):
        socket = str(self.wsl / 'prueba')
        Path(socket).touch()
        os.environ['PAO_RACK_INTEROP_SOCKET'] = socket
        self.run.side_effect = [self.caido, self.forense]
        self.sonda()
        sonda, forense = self.run.call_args_list
        self.assertEqual(sonda.kwargs['env']['WSL_INTEROP'], socket)
        env = os.environ if forense.kwargs.get('env') is None else forense.kwargs['env']
        self.assertEqual(env['WSL_INTEROP'], self.entorno['WSL_INTEROP'])


class InteropPublicationTests(unittest.TestCase):
    def validar(self, **campos):
        return serve.validate_snapshot(dict(sample(), host='desk', os='linux', **campos), 'desk')

    def test_publica_solo_los_campos_validos(self):
        for dato in (
                dict(ok=False, ms=5, detalle='Invalid argument', desde='2026-01-01T00:00:00+00:00'),
                dict(ok=True, ms=None, detalle=None, desde=None)):
            with self.subTest(dato=dato):
                self.assertEqual(self.validar(wsl_interop=dict(dato, wslhost=[]))['wsl_interop'], dato)

    def test_opcional_invalido_o_ausente_no_invalida_el_snapshot(self):
        correcto = dict(ok=True, ms=0, detalle=None, desde=None)
        invalido = (None, [], {}, dict(correcto, ok=1), dict(correcto, ms=True),
                    dict(correcto, ms=-1), dict(correcto, ms=1.0),
                    dict(correcto, detalle='x' * 121), dict(correcto, detalle=5),
                    dict(correcto, desde=False))
        base = self.validar()
        self.assertNotIn('wsl_interop', base)
        for dato in invalido:
            with self.subTest(dato=dato):
                self.assertEqual(self.validar(wsl_interop=dato), base)
