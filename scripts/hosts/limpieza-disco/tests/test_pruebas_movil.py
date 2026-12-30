"""Regla 10 aislada: HOME temporal, lsof y ps falsos, reloj adelantado 4 días."""
from contextlib import closing
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest

GUION = Path(__file__).resolve().parents[1] / 'limpieza-disco.sh'
VIEJA, OTRA = '2026-01-02_030405', '2026-01-03_040506'


class PruebasMovilTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name).resolve()
        self.casa = self.raiz / 'home'
        self.pruebas = self.casa / '.maestro/tests'
        self.encargo = self.casa / '.claude/encargos/uno'
        for carpeta in (self.pruebas, self.encargo, self.casa / '.claude/orchestrate',
                        self.casa / '.t3/userdata', self.raiz / 'bin'):
            carpeta.mkdir(parents=True)
        for nombre in (VIEJA, OTRA):
            self.prueba(nombre)
        self.base = self.casa / '.t3/userdata/statev2.sqlite'
        with closing(sqlite3.connect(self.base)) as base, base:
            for tabla in ('threads', 'messages', 'turn_items'):
                base.execute(f'create table orchestration_v2_projection_{tabla} (thread_id text, payload_json text)')
            base.executemany('insert into orchestration_v2_projection_threads values (?,?)', [
                ('abierto', '{"archivedAt":null}'), ('archivado', '{"archivedAt":"2026-01-05"}')])
        # El lsof falso ve lo mismo que el real: la carpeta que la regla abre para comprobarlo.
        self.programa('lsof', f'echo p1; echo n{self.pruebas}')
        self.programa('ps', 'echo /sbin/launchd')
        texto = GUION.read_text()
        cabeza = texto.split('renombrar_exclusivo()', 1)[0]
        regla = '# 10. ' + texto.split('\n# 10. ', 1)[1].rsplit('\nlog "fin', 1)[0]
        camino = 'export PATH="$HOME/.bun/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"'
        self.assertIn(camino, cabeza)
        self.cabeza = cabeza.replace(camino, f'export PATH={shlex.quote(str(self.raiz / "bin"))}:/usr/bin:/bin')
        self.regla = regla
        # Lo recién creado ya cuenta como viejo; «reciente» se simula con una fecha futura.
        self.adelanto = 4 * 86400 * 10**9

    def programa(self, nombre, cuerpo):
        ruta = self.raiz / 'bin' / nombre
        ruta.write_text('#!/bin/sh\n' + cuerpo + '\n')
        ruta.chmod(0o755)

    def prueba(self, nombre):
        (self.pruebas / nombre / 'capturas').mkdir(parents=True)
        (self.pruebas / nombre / 'capturas/uno.png').write_bytes(b'x' * 5000)
        return self.pruebas / nombre

    def tocar(self, ruta):
        futuro = os.stat(self.casa).st_mtime_ns + self.adelanto
        os.utime(ruta, ns=(futuro, futuro))

    def pasar(self, *argumentos):
        reloj = 'LIMITE_NS = INICIO_NS'
        self.assertIn(reloj, self.regla)
        guion = self.raiz / 'regla10.sh'
        guion.write_text(self.cabeza + self.regla.replace(reloj, f'{reloj} + {self.adelanto}'))
        r = subprocess.run(['/bin/bash', str(guion), *argumentos], capture_output=True, text=True,
                           env=dict(os.environ, HOME=str(self.casa)), timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, ''), r.stdout)
        return r.stdout

    def quedan(self):
        return sorted(os.listdir(self.pruebas))

    def test_borra_las_terminadas_y_dice_cuantas(self):
        salida = self.pasar()
        self.assertEqual(self.quedan(), [])
        self.assertIn('regla 10: 2 pruebas, de 2026-01-02 a 2026-01-03', salida)

    def test_en_ensayo_no_borra_ni_gasta_la_pasada_del_dia(self):
        self.assertIn('[dry-run] borraría', self.pasar('--dry-run'))
        self.assertEqual(self.quedan(), [VIEJA, OTRA])
        self.pasar()
        self.assertEqual(self.quedan(), [])

    def test_corre_una_vez_al_dia(self):
        self.pasar()
        self.prueba(VIEJA)
        self.assertEqual(self.pasar(), '')
        self.assertEqual(self.quedan(), [VIEJA])

    def test_espera_24_horas_completas(self):
        self.pasar()
        sello = self.casa / 'Library/Application Support/limpieza-disco/maestro-stamp'
        for minutos, corre in ((23 * 60 + 1, False), (24 * 60 + 2, True)):
            with self.subTest(minutos=minutos):
                self.prueba(VIEJA)
                hora = time.time() - minutos * 60
                os.utime(sello, (hora, hora))
                self.pasar()
                self.assertEqual(self.quedan(), [] if corre else [VIEJA])
                shutil.rmtree(self.pruebas / VIEJA, ignore_errors=True)

    def test_sin_carpeta_de_pruebas_no_hace_nada(self):
        self.pruebas.rename(self.raiz / 'fuera')
        self.assertEqual(self.pasar(), '')

    def test_conserva_la_abierta(self):
        self.programa('lsof', f'echo p1; echo n{self.pruebas}; echo n{self.pruebas}/{VIEJA}/capturas/uno.png')
        self.pasar()
        self.assertEqual(self.quedan(), [VIEJA])

    def test_conserva_la_que_nombra_un_comando(self):
        self.programa('ps', f'echo maestro --salida {self.pruebas}/{VIEJA}')
        self.pasar()
        self.assertEqual(self.quedan(), [VIEJA])

    def test_conserva_la_citada_por_un_hilo_abierto(self):
        for tabla in ('messages', 'turn_items'):
            with self.subTest(tabla=tabla):
                with closing(sqlite3.connect(self.base)) as base, base:
                    base.execute(f'delete from orchestration_v2_projection_{tabla}')
                    base.executemany(f'insert into orchestration_v2_projection_{tabla} values (?,?)', [
                        ('abierto', f'{{"text":"ver tests/{VIEJA}/capturas"}}'),
                        ('archivado', f'{{"text":"ver tests/{OTRA}"}}')])
                self.pasar()
                self.assertEqual(self.quedan(), [VIEJA])
                with closing(sqlite3.connect(self.base)) as base, base:
                    base.execute(f'delete from orchestration_v2_projection_{tabla}')
                self.prueba(OTRA)
                (self.casa / 'Library/Application Support/limpieza-disco/maestro-stamp').unlink()

    def test_conserva_la_citada_por_un_encargo_con_actividad(self):
        nota = self.encargo / 'nota.md'
        # El nombre queda partido entre dos bloques de lectura.
        nota.write_text('x' * (2**20 - 8) + VIEJA)
        self.tocar(nota)
        parado = self.casa / '.claude/orchestrate/parado'
        parado.mkdir()
        (parado / 'nota.md').write_text(OTRA)
        self.pasar()
        self.assertEqual(self.quedan(), [VIEJA])

    def test_conserva_la_citada_por_un_enlace_o_un_nombre(self):
        (self.encargo / 'evidencia').symlink_to(self.pruebas / VIEJA)
        (self.encargo / f'copia-{OTRA}.txt').write_text('')
        self.tocar(self.encargo)
        self.pasar()
        self.assertEqual(self.quedan(), [VIEJA, OTRA])

    def test_lee_la_nota_y_el_encargo_que_son_enlaces(self):
        fuera = self.raiz / 'fuera'
        fuera.mkdir()
        (fuera / 'nota.md').write_text(f'ver {VIEJA}')
        (self.raiz / 'suelta.md').write_text(f'ver {OTRA}')
        (self.casa / '.claude/orchestrate/enlazado').symlink_to(fuera)
        (self.encargo / 'nota.md').symlink_to(self.raiz / 'suelta.md')
        self.tocar(fuera)
        self.tocar(self.encargo)
        self.pasar()
        self.assertEqual(self.quedan(), [VIEJA, OTRA])

    def test_lo_que_pasa_mientras_lee_citas_tambien_cuenta(self):
        # ps corre cuando ya se leyeron las citas y antes de volver a mirar.
        parado = self.casa / '.claude/orchestrate/parado'
        parado.mkdir()
        (parado / 'vieja.md').write_text(OTRA)
        nota = self.encargo / 'nota.md'
        futuro = time.strftime('%Y%m%d%H%M', time.localtime(time.time() + 5 * 86400))
        self.programa('ps', f'echo /sbin/launchd; echo {VIEJA} > {nota}; touch -t {futuro} {nota} {parado}')
        self.pasar()
        self.assertEqual(self.quedan(), [VIEJA, OTRA])

    def test_la_que_se_abre_mientras_lee_citas_se_conserva(self):
        marca = self.raiz / 'abierta'
        self.programa('ps', f'echo /sbin/launchd; touch {marca}')
        self.programa('lsof', f'echo p1; echo n{self.pruebas}; [ ! -e {marca} ] || echo n{self.pruebas}/{VIEJA}/capturas')
        self.pasar()
        self.assertEqual(self.quedan(), [VIEJA])

    def test_un_fallo_tardio_no_borra_ninguna(self):
        cerrada = self.pruebas / OTRA / 'capturas'
        self.programa('ps', f'echo /sbin/launchd; chmod 0 {cerrada}')
        try:
            self.assertIn('no sigo borrando', self.pasar())
        finally:
            cerrada.chmod(0o755)
        self.assertEqual(self.quedan(), [VIEJA, OTRA])

    def test_cambiar_la_raiz_por_un_enlace_no_borra_lo_ajeno(self):
        ajena = self.raiz / 'ajena'
        (ajena / VIEJA).mkdir(parents=True)
        self.programa('ps', f'echo /sbin/launchd; mv {self.pruebas} {self.raiz}/apartada; ln -s {ajena} {self.pruebas}')
        self.pasar()
        self.assertTrue((ajena / VIEJA).is_dir())

    def test_conserva_la_que_tiene_algo_reciente_dentro(self):
        self.tocar(self.pruebas / VIEJA / 'capturas/uno.png')
        self.pasar()
        self.assertEqual(self.quedan(), [VIEJA])

    def test_no_toca_enlaces_ni_otros_nombres(self):
        fuera = self.raiz / 'fuera'
        fuera.mkdir()
        (fuera / 'dato').write_text('x')
        (self.pruebas / '2026-01-01_050607').symlink_to(fuera)
        self.prueba('2026-01-05_060708-copia')
        self.prueba('mis-pruebas')
        self.prueba('2026-02-31_256199')
        (self.pruebas / '2026-01-01_070809').write_text('archivo')
        self.pasar()
        self.assertEqual(self.quedan(), ['2026-01-01_050607', '2026-01-01_070809',
                                         '2026-01-05_060708-copia', '2026-02-31_256199', 'mis-pruebas'])
        self.assertTrue((fuera / 'dato').exists())

    def test_una_raiz_enlazada_no_se_toca(self):
        fuera = self.raiz / 'fuera'
        self.pruebas.rename(fuera)
        self.pruebas.symlink_to(fuera)
        self.assertIn('no sigo borrando', self.pasar())
        self.assertEqual(sorted(os.listdir(fuera)), [VIEJA, OTRA])

    def test_un_dato_ilegible_para_toda_la_pasada(self):
        cerrada = self.pruebas / VIEJA / 'capturas'
        nota = self.encargo / 'nota.md'
        nota.write_text('no se puede leer, pero cabe un nombre')
        casos = {
            'prueba sin permiso': (lambda: cerrada.chmod(0), lambda: cerrada.chmod(0o755)),
            'encargo sin permiso': (lambda: (self.tocar(nota), nota.chmod(0)), lambda: nota.chmod(0o644)),
            'sin carpeta de encargos': (lambda: self.encargo.parent.rename(self.raiz / 'e'),
                                        lambda: (self.raiz / 'e').rename(self.encargo.parent)),
            'sin base de hilos': (lambda: self.base.rename(self.raiz / 'b'), lambda: (self.raiz / 'b').rename(self.base)),
            'lsof parcial': (lambda: self.programa('lsof', 'echo p1; echo n/otro'),
                             lambda: self.programa('lsof', f'echo p1; echo n{self.pruebas}')),
            'lsof con error': (lambda: self.programa('lsof', f'echo n{self.pruebas}; exit 1'),
                               lambda: self.programa('lsof', f'echo p1; echo n{self.pruebas}')),
            'ps vacío': (lambda: self.programa('ps', ':'), lambda: self.programa('ps', 'echo /sbin/launchd')),
        }
        for nombre, (romper, arreglar) in casos.items():
            with self.subTest(nombre):
                romper()
                try:
                    salida = self.pasar()
                finally:
                    arreglar()
                self.assertIn('no sigo borrando', salida)
                self.assertEqual(self.quedan(), [VIEJA, OTRA])
                (self.casa / 'Library/Application Support/limpieza-disco/maestro-stamp').unlink()

    def test_un_archivo_ilegible_donde_no_cabe_un_nombre_no_estorba(self):
        corto = self.encargo / 'corto'
        corto.write_text('x' * 16)
        self.tocar(corto)
        corto.chmod(0)
        self.pasar()
        self.assertEqual(self.quedan(), [])


if __name__ == '__main__':
    unittest.main()
