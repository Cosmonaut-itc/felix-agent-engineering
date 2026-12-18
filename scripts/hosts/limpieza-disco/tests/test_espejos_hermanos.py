"""Regla 1 sobre espejos hermanos, su estado de dependencias y sus candados.

remote-run reparte varias sesiones del mismo árbol entre espejos hermanos
(`<base>-<8 hex>`), anota el recibo de dependencias de cada uno en
espejos-estado/ y toma un candado por espejo en locks/. Cada prueba usa el
arnés aislado: HOME temporal, nunca ~/remote-run real.
"""
import fcntl
import hashlib
import os
from pathlib import Path
import subprocess
import unittest

from arnes_limpieza import ArnesLimpieza, inv

HORAS_DIA = 24
HERMANO = 'arbol-1a2b3c4d'
OTRO = 'arbol-5e6f7a8b'
CORRIDA = '20261201-120000-aaaaaa'
OTRA_CORRIDA = '20261201-120100-bbbbbb'


class EspejosHermanosTest(ArnesLimpieza):
    def setUp(self):
        super().setUp()
        self.config['free'] = [41]  # modo normal: siete días sin uso
        self.locks = self.rr / 'locks'
        self.estados = self.rr / 'espejos-estado'
        self.locks.mkdir()
        self.estados.mkdir()

    def espejo(self, nombre=HERMANO, dias=8):
        return self.copia(nombre, dias * HORAS_DIA)

    def reserva(self, espejo, dueno, dias=8):
        marcador = espejo / '.remote-run.lock'
        marcador.write_text(dueno + '\n')
        self.edad(marcador, dias * HORAS_DIA)
        self.edad(espejo, dias * HORAS_DIA)

    def corrida(self, dueno, espejo, estado):
        ruta = self.rr / 'runs' / dueno
        ruta.mkdir()
        (ruta / 'meta').write_text('src=/src\nhost=mini\nmirror=remote-run/work/' + espejo.name
                                   + '\nsub=.\ncmd=true\n')
        if estado == 'viva':
            proceso = subprocess.Popen(['/bin/sleep', '120'])
            self.addCleanup(proceso.wait)
            self.addCleanup(proceso.terminate)
            (ruta / 'pid').write_text(str(proceso.pid))
            (ruta / 'started').write_text(str(int(inv.consultar_inicio(proceso.pid))))
        elif estado == 'runner-muerto':
            muerto = subprocess.Popen(['/usr/bin/true'])
            muerto.wait()
            (ruta / 'pid').write_text(str(muerto.pid))
            (ruta / 'started').write_text(str(int(self.now - 9 * 86400)))
        else:
            (ruta / 'started').write_text(str(int(self.now - 9 * 86400)))
            (ruta / 'exit').write_text('0')
        self.edad(ruta, 9 * HORAS_DIA)
        return ruta

    def clave(self, espejo):
        return hashlib.sha256(os.path.realpath(espejo).encode()).hexdigest()

    def estado(self, espejo, sufijo='.deps', dias=8):
        ruta = self.estados / (espejo.name + sufijo)
        ruta.write_text('recibo\n')
        self.edad(ruta, dias * HORAS_DIA)
        return ruta

    def candado(self, clave, sufijo='.lock', dias=8):
        ruta = self.locks / (clave + sufijo)
        ruta.write_text('')
        self.edad(ruta, dias * HORAS_DIA)
        return ruta

    def con_sus_auxiliares(self, espejo):
        """Estado y candado como los deja remote-run; devuelve las rutas."""
        return [self.estado(espejo), self.estado(espejo, '.deps.tmp'), self.candado(self.clave(espejo))]

    def comprobar_abandonado(self, espejo, auxiliares):
        vivo = self.espejo(OTRO)
        self.reserva(vivo, OTRA_CORRIDA, dias=0)
        self.corrida(OTRA_CORRIDA, vivo, 'viva')
        propios_del_vivo = self.con_sus_auxiliares(vivo)
        self.assertEqual(self.ejecutar(), [HERMANO])
        self.ejecutar(dry=False)
        self.assertFalse(espejo.exists(), self.log)
        for ruta in auxiliares:
            self.assertFalse(ruta.exists(), f'{ruta} debía retirarse con su espejo\n{self.log}')
        self.assertTrue(vivo.exists(), self.log)
        for ruta in propios_del_vivo:
            self.assertTrue(ruta.exists(), f'{ruta} es del espejo vivo\n{self.log}')
        self.assertIn(f'retirado {self.estados / (HERMANO + ".deps")}', self.log)

    def test_hermano_con_corrida_viva_se_conserva_con_su_estado_y_candado(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.corrida(CORRIDA, hermano, 'viva')
        propios = self.con_sus_auxiliares(hermano)
        self.espejo('libre')
        self.assertEqual(self.ejecutar(), ['libre'])
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)
        self.assertFalse((self.rr / 'work/libre').exists(), self.log)
        for ruta in propios:
            self.assertTrue(ruta.exists(), f'{ruta}\n{self.log}')

    def test_hermano_con_reserva_vigente_sin_corrida_publicada_se_conserva(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA, dias=0)
        propios = self.con_sus_auxiliares(hermano)
        self.assertEqual(self.ejecutar(), [])
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)
        for ruta in propios:
            self.assertTrue(ruta.exists(), f'{ruta}\n{self.log}')

    def test_hermano_con_reserva_en_un_owner_vivo_se_conserva(self):
        # reserva.py anota la reserva en locks/<clave>.owner además del marcador. Aquí el
        # inventario no ve ni marcador ni corrida asociada: sólo lo ve el candado del espejo.
        hermano = self.espejo()
        self.corrida(CORRIDA, self.rr / 'work/otro', 'viva')
        owner = self.candado(self.clave(hermano), '.owner', dias=0)
        owner.write_text(CORRIDA + '\n')
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('reserva viva o marcador no verificable', self.log)
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)
        self.assertTrue(owner.exists(), self.log)

    def test_hermano_abandonado_con_reserva_sin_corrida_se_retira_con_su_estado_y_candado(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.comprobar_abandonado(hermano, self.con_sus_auxiliares(hermano))

    def test_hermano_abandonado_con_corrida_terminal_se_retira_con_su_estado_y_candado(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.corrida(CORRIDA, hermano, 'terminal')
        self.comprobar_abandonado(hermano, self.con_sus_auxiliares(hermano))

    def test_hermano_abandonado_con_runner_muerto_se_retira_con_su_estado_y_candado(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.corrida(CORRIDA, hermano, 'runner-muerto')
        self.comprobar_abandonado(hermano, self.con_sus_auxiliares(hermano))

    def test_hermano_abandonado_sigue_la_antiguedad_de_las_demas_copias(self):
        nuevo = self.espejo(HERMANO, dias=6)
        self.reserva(nuevo, CORRIDA, dias=6)
        viejo = self.espejo(OTRO, dias=8)
        self.reserva(viejo, OTRA_CORRIDA, dias=8)
        self.assertEqual(self.ejecutar(), [OTRO])
        self.assertTrue(nuevo.exists() and viejo.exists())

    def test_marcador_desconocido_no_se_retira(self):
        hermano = self.espejo()
        self.reserva(hermano, 'no-es-una-corrida')
        self.assertEqual(self.ejecutar(), [])
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)

    def test_estados_y_candados_huerfanos_viejos_se_retiran(self):
        vigente = self.espejo(HERMANO, dias=1)
        propios = self.con_sus_auxiliares(vigente)
        huerfanos = [self.estados / 'fantasma-deadbeef.deps', self.estados / 'fantasma-deadbeef.deps.tmp',
                     self.locks / ('a' * 64 + '.lock'), self.locks / ('a' * 64 + '.owner'),
                     self.locks / ('b' * 64 + '.20261201-120000-aaaaaa')]
        for ruta in huerfanos:
            ruta.write_text('x')
            self.edad(ruta, 8 * HORAS_DIA)
        recientes = [self.estados / 'fantasma-cafebabe.deps', self.locks / ('c' * 64 + '.lock')]
        for ruta in recientes:
            ruta.write_text('x')
            self.edad(ruta, 5 * HORAS_DIA)
        ajenos = [self.estados / 'otro.txt', self.locks / 'basura']
        for ruta in ajenos:
            ruta.write_text('x')
            self.edad(ruta, 30 * HORAS_DIA)
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('[dry-run] retiraría ' + str(self.estados / 'fantasma-deadbeef.deps'), self.log)
        self.assertTrue(all(ruta.exists() for ruta in huerfanos), 'el modo seco no retira nada')
        self.ejecutar(dry=False)
        for ruta in huerfanos:
            self.assertFalse(ruta.exists(), f'{ruta}\n{self.log}')
        for ruta in propios + recientes + ajenos:
            self.assertTrue(ruta.exists(), f'{ruta}\n{self.log}')

    def test_candado_huerfano_tomado_se_conserva(self):
        self.espejo('testigo', dias=1)  # sin copias clasificadas el inventario cierra todo
        huerfano = self.locks / ('a' * 64 + '.lock')
        huerfano.write_text('')
        self.edad(huerfano, 8 * HORAS_DIA)
        with huerfano.open('a') as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            self.ejecutar(dry=False)
            self.assertTrue(huerfano.exists(), self.log)
            self.assertIn('candado tomado', self.log)
        self.ejecutar(dry=False)
        self.assertFalse(huerfano.exists(), self.log)

    def test_candado_tomado_conserva_el_espejo_abandonado_y_sus_auxiliares(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        propios = self.con_sus_auxiliares(hermano)
        with propios[-1].open('a') as candado:
            fcntl.flock(candado, fcntl.LOCK_EX)
            self.assertEqual(self.ejecutar(), [])
            self.assertIn('candado del espejo tomado', self.log)
            self.ejecutar(dry=False)
            self.assertTrue(hermano.exists(), self.log)
            for ruta in propios:
                self.assertTrue(ruta.exists(), f'{ruta}\n{self.log}')
        self.assertEqual(self.ejecutar(), [HERMANO])
        self.ejecutar(dry=False)
        self.assertFalse(hermano.exists(), self.log)
        for ruta in propios:
            self.assertFalse(ruta.exists(), f'{ruta}\n{self.log}')


if __name__ == '__main__':
    unittest.main()
