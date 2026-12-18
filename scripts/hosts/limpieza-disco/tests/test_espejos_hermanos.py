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
        """Lo que remote-run deja por espejo: (lo que se retira con él, su .lock, que se conserva)."""
        clave = self.clave(espejo)
        retirables = [self.estado(espejo), self.estado(espejo, '.deps.tmp'),
                      self.candado(clave, '.owner'),  # vacío: una anotación sin reserva
                      self.candado(clave, '.' + OTRA_CORRIDA)]  # temporal de un reclamo a medias
        return retirables, self.candado(clave)

    def comprobar_abandonado(self, espejo, auxiliares):
        retirables, candado = auxiliares
        vivo = self.espejo(OTRO)
        self.reserva(vivo, OTRA_CORRIDA, dias=0)
        self.corrida(OTRA_CORRIDA, vivo, 'viva')
        retirables_del_vivo, candado_del_vivo = self.con_sus_auxiliares(vivo)
        self.assertEqual(self.ejecutar(), [HERMANO])
        self.ejecutar(dry=False)
        self.assertFalse(espejo.exists(), self.log)
        for ruta in retirables:
            self.assertFalse(ruta.exists(), f'{ruta} debía retirarse con su espejo\n{self.log}')
        self.assertTrue(candado.exists(), f'el candado del espejo se conserva siempre\n{self.log}')
        self.assertTrue(vivo.exists(), self.log)
        for ruta in retirables_del_vivo + [candado_del_vivo]:
            self.assertTrue(ruta.exists(), f'{ruta} es del espejo vivo\n{self.log}')
        self.assertIn(f'retirado {self.estados / (HERMANO + ".deps")}', self.log)
        self.assertNotIn(str(candado), self.log)

    def test_hermano_con_corrida_viva_se_conserva_con_su_estado_y_candado(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.corrida(CORRIDA, hermano, 'viva')
        retirables, candado = self.con_sus_auxiliares(hermano)
        self.espejo('libre')
        self.assertEqual(self.ejecutar(), ['libre'])
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)
        self.assertFalse((self.rr / 'work/libre').exists(), self.log)
        for ruta in retirables + [candado]:
            self.assertTrue(ruta.exists(), f'{ruta}\n{self.log}')

    def test_hermano_con_reserva_vigente_sin_corrida_publicada_se_conserva(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA, dias=0)
        retirables, candado = self.con_sus_auxiliares(hermano)
        self.assertEqual(self.ejecutar(), [])
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)
        for ruta in retirables + [candado]:
            self.assertTrue(ruta.exists(), f'{ruta}\n{self.log}')

    def test_hermano_con_reserva_en_un_owner_vivo_se_conserva(self):
        # Una anotación locks/<clave>.owner con una reserva viva (la escribe el remote-run del equipo
        # de escritorio; el de la Mini no) también frena el retiro. Aquí el inventario no ve ni marcador ni
        # corrida asociada: sólo lo ve el candado del espejo.
        hermano = self.espejo()
        self.corrida(CORRIDA, self.rr / 'work/otro', 'viva')
        owner = self.candado(self.clave(hermano), '.owner', dias=0)
        owner.write_text(CORRIDA + '\n')
        self.assertEqual(self.ejecutar(), [])
        self.assertIn('reserva viva o marcador no verificable', self.log)
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)
        self.assertTrue(owner.exists(), self.log)

    def test_hermano_abandonado_con_reserva_sin_corrida_se_retira_con_su_estado(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.comprobar_abandonado(hermano, self.con_sus_auxiliares(hermano))

    def test_hermano_abandonado_con_corrida_terminal_se_retira_con_su_estado(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.corrida(CORRIDA, hermano, 'terminal')
        self.comprobar_abandonado(hermano, self.con_sus_auxiliares(hermano))

    def test_hermano_abandonado_con_runner_muerto_se_retira_con_su_estado(self):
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

    def test_hermano_abandonado_se_registra_como_lock_huerfano(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.ejecutar(dry=False)
        self.assertIn('inventario: lock-huerfano (reserva abandonada) y borrable', self.log)
        self.assertNotIn('inventario: inactiva y borrable', self.log)

    def test_marcador_desconocido_no_se_retira(self):
        hermano = self.espejo()
        self.reserva(hermano, 'no-es-una-corrida')
        self.assertEqual(self.ejecutar(), [])
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)

    def test_estados_y_anotaciones_huerfanos_viejos_se_retiran_y_los_candados_no(self):
        vigente = self.espejo(HERMANO, dias=1)
        retirables_vigente, candado_vigente = self.con_sus_auxiliares(vigente)
        huerfanos = [self.estados / 'fantasma-deadbeef.deps', self.estados / 'fantasma-deadbeef.deps.tmp',
                     self.locks / ('a' * 64 + '.owner'), self.locks / ('b' * 64 + '.20261201-120000-aaaaaa')]
        candado_huerfano = self.locks / ('a' * 64 + '.lock')
        for ruta in huerfanos + [candado_huerfano]:
            ruta.write_text('x')
            self.edad(ruta, 8 * HORAS_DIA)
        recientes = [self.estados / 'fantasma-cafebabe.deps', self.locks / ('c' * 64 + '.owner')]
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
        for ruta in retirables_vigente + [candado_vigente, candado_huerfano] + recientes + ajenos:
            self.assertTrue(ruta.exists(), f'{ruta}\n{self.log}')

    def test_los_retiros_de_la_regla_1b_quedan_en_el_log_aunque_el_hijo_falle(self):
        # acotado descarta el stdout de un hijo que falla; el rastro va a un archivo propio.
        retirado = self.estados / 'fantasma-deadbeef.deps'
        retirado.write_text('x')
        self.edad(retirado, 8 * HORAS_DIA)
        self.espejo(HERMANO, dias=1)
        # Una entrada sin la forma de remote-run hace fallar al hijo tras el primer retiro. Sólo en
        # la copia temporal del inventario; el modo normal lo ejecuta antes de este añadido.
        with (self.root / 'pao-inventario.py').open('a') as inventario:
            inventario.write('\n\n_auxiliares = auxiliares\n\n\ndef auxiliares(*args):\n'
                             '    resultado = _auxiliares(*args)\n'
                             '    resultado[0].append({"ruta": str(args[0] / "espejos-estado" / "zz-sin-forma"),\n'
                             '                         "borrable": True, "clase": "huerfano", "motivo": "x"})\n'
                             '    return resultado\n')
        self.ejecutar(dry=False, stderr_esperado=True)  # el hijo muere con su traza
        self.assertIn(f'retirado {retirado}', self.log)
        self.assertIn('estados y candados huérfanos sin limpiar', self.log)

    def test_anotacion_huerfana_con_candado_tomado_se_conserva(self):
        candado = self.locks / ('a' * 64 + '.lock')
        candado.write_text('')
        anotacion = self.locks / ('a' * 64 + '.owner')
        anotacion.write_text('')
        for ruta in (candado, anotacion):
            self.edad(ruta, 8 * HORAS_DIA)
        self.espejo('testigo', dias=1)  # sin copias clasificadas el inventario cierra todo
        with candado.open('a') as tomado:
            fcntl.flock(tomado, fcntl.LOCK_EX)
            self.ejecutar(dry=False)
            self.assertTrue(anotacion.exists(), self.log)
            self.assertIn('candado tomado', self.log)
        self.ejecutar(dry=False)
        self.assertFalse(anotacion.exists(), self.log)
        self.assertTrue(candado.exists(), 'el candado nunca se quita')

    def test_candado_tomado_conserva_el_espejo_abandonado_y_sus_auxiliares(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        retirables, candado = self.con_sus_auxiliares(hermano)
        with candado.open('a') as tomado:
            fcntl.flock(tomado, fcntl.LOCK_EX)
            self.assertEqual(self.ejecutar(), [])
            self.assertIn('candado del espejo tomado', self.log)
            self.ejecutar(dry=False)
            self.assertTrue(hermano.exists(), self.log)
            for ruta in retirables + [candado]:
                self.assertTrue(ruta.exists(), f'{ruta}\n{self.log}')
        self.assertEqual(self.ejecutar(), [HERMANO])
        self.ejecutar(dry=False)
        self.assertFalse(hermano.exists(), self.log)
        for ruta in retirables:
            self.assertFalse(ruta.exists(), f'{ruta}\n{self.log}')
        self.assertTrue(candado.exists(), self.log)

    def test_el_retiro_no_cambia_el_inodo_del_candado_y_no_hay_dos_duenos(self):
        # Regresión: quitar locks/<clave>.lock mientras un reclamante lo tiene abierto dejaba que
        # otro, al abrir la misma ruta, creara un inodo nuevo y tomara su propio flock.
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        candado = self.con_sus_auxiliares(hermano)[1]
        inodo = os.stat(candado).st_ino
        primero = os.open(candado, os.O_RDWR)  # el reclamante que espera el candado
        self.addCleanup(os.close, primero)
        self.ejecutar(dry=False)
        self.assertFalse(hermano.exists(), self.log)
        fcntl.flock(primero, fcntl.LOCK_EX | fcntl.LOCK_NB)  # el primero obtiene el candado
        segundo = os.open(candado, os.O_RDWR | os.O_CREAT, 0o600)  # y otro llega después, por la ruta
        self.addCleanup(os.close, segundo)
        with self.assertRaises(BlockingIOError, msg='dos reclamantes con el candado del mismo espejo'):
            fcntl.flock(segundo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(os.fstat(segundo).st_ino, inodo, 'el candado cambió de inodo\n' + self.log)
        self.assertEqual(os.stat(candado).st_ino, inodo, self.log)

    def test_locks_que_no_es_directorio_se_distingue_del_fallo_del_rename(self):
        hermano = self.espejo()
        self.reserva(hermano, CORRIDA)
        self.locks.rmdir()
        self.locks.write_text('no soy un directorio')
        self.ejecutar(dry=False)
        self.assertTrue(hermano.exists(), self.log)
        self.assertIn('locks no es un directorio regular', self.log)
        self.assertNotIn('rename exclusivo', self.log)


if __name__ == '__main__':
    unittest.main()
