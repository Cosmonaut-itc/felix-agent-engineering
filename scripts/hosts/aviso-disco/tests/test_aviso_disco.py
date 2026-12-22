"""Corre el programa entero en un HOME temporal, con un CLI de T3 y un launchctl falsos."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest

AQUI = Path(__file__).resolve().parents[1]
MODULO_T3 = AQUI.parents[2] / 'fleet/tren/aviso_t3.py'
GIB = 1 << 30
T3 = '''#!%s
import json, os, sys
ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hilo.json")
d = json.load(open(ruta)); orden, hilo = sys.argv[2], sys.argv[3]
if orden == "show":
    n = int(sys.argv[5])
    print(json.dumps({"thread": dict(d["thread"], threadId=hilo),
                      "messages": [{"runId": str(i), "text": t} for i, t in enumerate(d["mensajes"])][-n:]}))
else:
    d["mensajes"].append(sys.stdin.read()); json.dump(d, open(ruta, "w"))
    if d.get("sin_recibo"): sys.exit(1)
    print(json.dumps({"threadId": hilo, "delivery": "started"}))
'''
LAUNCHCTL = '''#!/bin/sh
echo "$*" >> "$HOME/launchctl.log"
case "$1" in
  print) [ -f "$HOME/cargado" ] ;;
  bootout) rm "$HOME/cargado" ;;
  bootstrap) touch "$HOME/cargado" ;;
esac
'''


class Base(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.home = Path(temporal.name)
        self.programa = self.home / 'lib/aviso_disco.py'
        self.programa.parent.mkdir()
        shutil.copy(AQUI / 'aviso_disco.py', self.programa)
        shutil.copy(MODULO_T3, self.programa.parent)
        self.t3 = self.home / '.t3/bin/t3'
        self.t3.parent.mkdir(parents=True)
        self.t3.write_text(T3 % sys.executable)
        self.t3.chmod(0o755)
        self.hilo()
        self.config = self.home / '.config/pao/aviso-disco.json'
        self.config.parent.mkdir(parents=True)
        self.config.write_text('{"hilos_t3": ["hilo-1"]}')
        self.muestra = self.home / '.local/state/pao/mini-vigilante/ultimo.json'
        self.muestra.parent.mkdir(parents=True)
        self.estado = self.home / '.local/state/pao/aviso-disco/estado.json'
        self.paso = 0

    def hilo(self, turno=None, **cambios):
        ruta = self.home / '.t3/bin/hilo.json'
        datos = json.loads(ruta.read_text()) if ruta.exists() else dict(mensajes=[])
        datos.update(thread=dict(activeRunId=turno, pendingRequestCount=0, archived=False), **cambios)
        ruta.write_text(json.dumps(datos))

    def mensajes(self):
        return json.loads((self.home / '.t3/bin/hilo.json').read_text())['mensajes']

    def medir(self, gib, hace=0):
        self.paso += 1
        ts = datetime.now(timezone.utc) - timedelta(seconds=hace) + timedelta(milliseconds=self.paso)
        self.muestra.write_text(json.dumps(dict(
            ts=ts.isoformat(timespec='microseconds').replace('+00:00', 'Z'),
            volumes={'/System/Volumes/Data': dict(freeBytes=int(gib * GIB))})))

    def sin_espacio(self):
        datos = json.loads(self.muestra.read_text())
        datos['volumes']['/System/Volumes/Data']['freeBytes'] = None
        self.muestra.write_text(json.dumps(datos))

    def correr(self, *argumentos):
        return subprocess.run([sys.executable, '-IB', str(self.programa), *argumentos],
                              env=dict(HOME=str(self.home), PATH=os.environ['PATH']),
                              capture_output=True, text=True, timeout=30)

    def pasar(self, *mediciones):
        for gib in mediciones:
            self.medir(gib)
            corrida = self.correr()
            self.assertEqual(corrida.returncode, 0, corrida.stderr)


class Avisos(Base):
    def test_dos_lecturas_bajas_avisan_una_vez(self):
        self.pasar(19.9)
        self.assertEqual(self.mensajes(), [])
        self.pasar(19.5, 18, 22, 12)
        aviso, = self.mensajes()
        self.assertTrue(aviso.startswith('Aviso automático del disco de la Mini. No es respuesta'), aviso)
        self.assertIn('quedan 19.5 GiB', aviso)

    def test_una_lectura_repetida_no_cuenta_dos_veces(self):
        self.pasar(19)
        self.assertEqual(self.correr().returncode, 0)
        self.assertEqual(self.mensajes(), [])

    def test_las_lecturas_bajas_deben_ser_seguidas(self):
        self.pasar(19, 21, 19)
        self.assertEqual(self.mensajes(), [])

    def test_una_medicion_invalida_corta_la_racha(self):
        for hace, libre in ((0, None), (600, 19)):
            with self.subTest(hace=hace, libre=libre):
                self.pasar(26, 19)
                self.medir(19, hace=hace)
                if libre is None:
                    self.sin_espacio()
                self.assertEqual(self.correr().returncode, 2)
                self.pasar(19)
                self.assertEqual(self.mensajes(), [])

    def test_una_medicion_invalida_no_rearma_el_episodio(self):
        self.pasar(19, 19)
        self.medir(19)
        self.sin_espacio()
        self.assertEqual(self.correr().returncode, 2)
        self.pasar(19, 19)
        self.assertEqual(len(self.mensajes()), 1)

    def test_veinte_exactos_no_avisa(self):
        self.pasar(20, 20, 20)
        self.assertEqual(self.mensajes(), [])

    def test_se_rearma_a_los_veinticinco(self):
        self.pasar(19, 19, 24.9, 19, 19)
        self.assertEqual(len(self.mensajes()), 1)
        self.pasar(25, 19, 19)
        self.assertEqual(len(self.mensajes()), 2)

    def test_hilo_con_turno_espera_y_despues_recibe_uno(self):
        self.hilo(turno='run-1')
        self.pasar(19, 19, 18)
        self.assertEqual(self.mensajes(), [])
        self.hilo()
        self.pasar(17, 16)
        aviso, = self.mensajes()
        self.assertIn('quedan 17.0 GiB', aviso)

    def test_envio_sin_recibo_no_se_repite(self):
        self.hilo(sin_recibo=True)
        self.pasar(19, 19, 18, 17)
        self.assertEqual(len(self.mensajes()), 1)

    def test_si_se_recupera_antes_de_entregar_no_avisa(self):
        self.hilo(turno='run-1')
        self.pasar(19, 19, 26)
        self.hilo()
        self.pasar(26, 24)
        self.assertEqual(self.mensajes(), [])


class Errores(Base):
    def fallar(self, motivo):
        corrida = self.correr()
        self.assertEqual(corrida.returncode, 2)
        self.assertIn(motivo, corrida.stderr)
        self.assertEqual(self.mensajes(), [])

    def test_medicion_vieja(self):
        self.pasar(19)
        self.medir(19, hace=600)
        self.fallar('revisa mini-vigilante')

    def test_medicion_sin_espacio(self):
        self.medir(19)
        self.sin_espacio()
        self.fallar('no trae el espacio libre')

    def test_medicion_ausente(self):
        self.fallar('ausente o ilegible')

    def test_configuracion(self):
        self.medir(19)
        for texto in ('{}', '{"hilos_t3": []}', '{"hilos_t3": ["--x"]}', '{"hilos_t3": "hilo-1"}', 'no'):
            with self.subTest(texto):
                self.config.write_text(texto)
                self.fallar('hilos_t3')

    def test_seco_no_envia_ni_guarda(self):
        self.pasar(19)
        antes = self.estado.read_text()
        self.medir(18)
        corrida = self.correr('--seco')
        self.assertEqual(json.loads(corrida.stdout)['libre_gib'], 18.0)
        self.assertIn('entrega', json.loads(corrida.stdout)['estado'])
        self.sin_espacio()
        self.assertEqual(self.correr('--seco').returncode, 2)
        self.assertEqual((self.mensajes(), self.estado.read_text()), ([], antes))


class Instalador(Base):
    def instalar(self, *argumentos):
        bin_ = self.home / 'bin'
        bin_.mkdir(exist_ok=True)
        (bin_ / 'launchctl').write_text(LAUNCHCTL)
        (bin_ / 'launchctl').chmod(0o755)
        return subprocess.run([str(AQUI / 'instalar.sh'), *argumentos], capture_output=True, text=True, timeout=60,
                              env=dict(HOME=str(self.home), PATH=f'{bin_}:/usr/bin:/bin'))

    def test_instala_corre_reinstala_y_retira(self):
        plist = self.home / 'Library/LaunchAgents/com.cosmonaut.pao-aviso-disco.plist'
        for _ in range(2):
            corrida = self.instalar()
            self.assertEqual(corrida.returncode, 0, corrida.stderr)
        with plist.open('rb') as entrada:
            agente = plistlib.load(entrada)
        self.assertEqual(agente['StartInterval'], 60)
        self.medir(30)
        corrida = subprocess.run(agente['ProgramArguments'], env=dict(HOME=str(self.home)),
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual((corrida.returncode, corrida.stderr), (0, ''))
        ordenes = [l.split()[0] for l in (self.home / 'launchctl.log').read_text().splitlines()]
        self.assertEqual(ordenes, ['print', 'bootstrap', 'print', 'bootout', 'print', 'bootstrap'])
        self.assertEqual(self.instalar('--retirar').returncode, 0)
        self.assertFalse(plist.exists() or (self.home / 'cargado').exists())
        self.assertTrue(self.estado.exists() and self.config.exists())

    def test_sin_configuracion_no_instala(self):
        self.config.unlink()
        self.assertEqual(self.instalar().returncode, 2)
        self.assertFalse((self.home / 'launchctl.log').exists())


if __name__ == '__main__':
    unittest.main()
