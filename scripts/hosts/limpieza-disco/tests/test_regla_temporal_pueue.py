"""Regla temporal hasta SEN-7602: ventana de 1 h y exclusión de tareas Pueue.

Para comparar con main: LIMPIEZA_TEST_SOURCE=/ruta/a/git-archive-origin-main.
"""
import json

from arnes_limpieza import ArnesLimpieza


class ReglaTemporalPueueTest(ArnesLimpieza):
    def tarea(self, copia, estado, terminada=True):
        """Registra una corrida de la copia y la fila de Pueue que la apunta.

        La corrida lleva exit para que el inventario la dé por terminal y no
        proteja la copia: la regla temporal es la única que puede conservarla.
        """
        run = self.rr / 'runs' / copia.name
        run.mkdir()
        (run / 'meta').write_text('mirror=remote-run/work/' + copia.name + '\ncmd=true\n')
        if terminada:
            (run / 'exit').write_text('0')
        self.edad(run, 8)
        tareas = json.loads(self.config.get('pueue', '{"tasks": {}}'))
        tareas['tasks'][str(len(tareas['tasks']))] = {'status': estado, 'path': str(run)}
        self.config['pueue'] = json.dumps(tareas)

    def test_emergencia_conserva_copia_de_tarea_no_terminal(self):
        copias = {nombre: self.copia(nombre, horas=7)
                  for nombre in ('corre', 'en-fila', 'pausada', 'terminada', 'sin-tarea')}
        self.tarea(copias['corre'], {'Running': {}})
        self.tarea(copias['en-fila'], 'Queued')
        self.tarea(copias['pausada'], {'Paused': {}})
        self.tarea(copias['terminada'], {'Done': {'result': 'Success'}})
        self.ejecutar(dry=False)
        for nombre in ('corre', 'en-fila', 'pausada'):
            self.assertTrue(copias[nombre].exists(), nombre + '\n' + self.log)
            self.assertIn(f'no borro {self.rr}/work/{nombre}: copia de una tarea no terminal', self.log)
        for nombre in ('terminada', 'sin-tarea'):
            self.assertFalse(copias[nombre].exists(), nombre + '\n' + self.log)
        self.assertIn('3 copias de tareas no terminales excluidas', self.log)

    def test_emergencia_ventana_de_1_hora(self):
        vieja = self.copia('vieja', horas=2)
        reciente = self.copia('reciente', horas=0.5)
        self.ejecutar(dry=False)
        self.assertFalse(vieja.exists(), self.log)
        self.assertTrue(reciente.exists(), self.log)
        self.assertIn('sin cambios 1 h (regla temporal hasta SEN-7602)', self.log)

    def test_fila_ilegible_vuelve_a_siete_dias(self):
        seis_horas = self.copia('seis-horas', horas=7)
        ocho_dias = self.copia('ocho-dias', horas=8 * 24)
        for config in ({'pueue_rc': 1}, {'pueue': 'no es json'}):
            with self.subTest(config=config):
                self.config.update(config)
                self.ejecutar(dry=True, stderr_esperado=True)
                self.assertEqual(self.seleccion, ['ocho-dias'], self.log)
                self.assertIn('no pude leer las copias de la fila de Pueue', self.log)
                self.assertTrue(seis_horas.exists() and ocho_dias.exists())

    def test_meta_ilegible_de_tarea_no_terminal_vuelve_a_siete_dias(self):
        copia = self.copia('copia', horas=7)
        self.tarea(copia, {'Running': {}})
        (self.rr / 'runs' / 'copia' / 'meta').unlink()
        self.assertEqual(self.ejecutar(dry=True, stderr_esperado=True), [])
        self.assertIn('no pude leer las copias de la fila de Pueue', self.log)

    def test_fuera_de_emergencia_no_consulta_la_fila(self):
        self.config['free'] = [40]
        self.config['pueue'] = 'no es json'
        copia = self.copia('copia', horas=8 * 24)
        self.assertEqual(self.ejecutar(dry=True), ['copia'], self.log)
        self.assertNotIn('Pueue', self.log)
        self.assertTrue(copia.exists())
