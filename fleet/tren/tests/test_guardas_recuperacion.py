"""Guardas de recuperar_main que fija lo que observa quien opera el tren.

Cada clase nombra la guarda que protege: retención por identidad, negativa
de releer-main, pausa del tren al aterrizar, guarda de promover en drenar,
relectura del juicio y paso sin guardar con main ilegible.
"""
from dataclasses import replace
import json
import subprocess
import unittest
from unittest.mock import patch

import test_activo as activo
import test_juicio
import test_recuperacion_main as recuperacion
import test_u18
import vigencia
from dominio import (Aterrizado, Certificado, Incierto, Observacion, Pausa, Promoviendo, Terminal,
                     aterrizaje)
from git_ops import FalloGit
from test_opcion_recuperar import CERT, estado


class Contexto(unittest.TestCase):
    setUp = activo.ActivoTests.setUp
    comando = activo.ActivoTests.comando
    commit = activo.ActivoTests.commit
    push = activo.ActivoTests.push
    remoto = activo.ActivoTests.remoto
    ledger = activo.ActivoTests.ledger
    estado = activo.ActivoTests.estado
    hasta_fase = activo.ActivoTests.hasta_fase
    lineas = activo.ActivoTests.lineas
    cli = test_juicio.JuicioTests.cli

    def envios(self):
        return [p for p in self.lineas('pushes.log') if p.endswith(':refs/heads/main')]

    def registro(self):
        with self.ledger() as ledger:
            return ledger.recuperacion_main(activo.REPO)

    def operativos(self):
        with self.ledger() as ledger:
            return ledger.db.execute("SELECT count(*) FROM events WHERE tipo='operativo'").fetchone()[0]


class IdentidadDiscordante(test_u18.ContextoU18):
    """`coherente`: un diario pendiente que no casa con el certificado retiene de inmediato."""

    def test_diario_discordante_tras_el_push_retiene_sin_relecturas(self):
        self.config['recuperar_main'] = True
        self.preparar()
        cert = self.estado().trenes[0].fase
        self.modo('seguir')
        self.ruta_contexto.write_text(json.dumps(self.config))
        proceso = self.hijo("from test_activo import Contexto\n"
                            "Contexto(sys.argv[3], 'durante-promover').tick(5000)\n")
        out, err = proceso.communicate(timeout=30)
        self.assertEqual(proceso.returncode, 77, out + err)
        self.assertEqual(self.remoto(), cert.C)
        with self.ledger() as ledger:
            filas = ledger.db.execute('SELECT id, payload FROM pre_aterrizajes WHERE pendiente=1').fetchall()
            self.assertEqual(len(filas), 1)
            diario = dict(json.loads(filas[0][1]), arbol='f' * 40)
            ledger.db.execute('UPDATE pre_aterrizajes SET payload=? WHERE id=?',
                              (json.dumps(diario, sort_keys=True), filas[0][0]))
        for n in range(4):
            self.hora_tick = 5120 + 120 * n
            registro = self.tick().get('recuperacion_main')
            self.assertEqual((registro['causa'], registro['retenida'], registro['salida'],
                              registro['relecturas'], registro['proxima']),
                             ('identidad-discordante', True, 'reparar la identidad', 0, None))
        self.assertIsInstance(self.estado().trenes[0].fase, Promoviendo)
        self.assertEqual(len([p for p in self.lineas('pushes.log') if p.endswith(':refs/heads/main')]), 1)


class ReleerMainPermanente(Contexto):
    """`reabrir_lectura`: releer-main no reabre una identidad discordante."""

    def test_releer_main_no_reabre_una_identidad_discordante(self):
        with self.ledger() as ledger:
            ledger.fijar_recuperacion(activo.REPO, True)
            ledger.sustituir_lectura(activo.REPO, None, vigencia.agregar(
                None, 1000, "resultado", "identidad-discordante", "k"))
            antes = ledger.recuperacion_main(activo.REPO)
            self.assertTrue(antes["retenida"])
            self.assertFalse(ledger.reabrir_lectura(activo.REPO, 2000))
        self.assertEqual(self.registro(), antes)


class PausaDelTrenAlAterrizar(unittest.TestCase):
    """`aterrizaje`: la llegada de C levanta la pausa que el propio tren tenía."""

    def test_aterrizar_levanta_la_pausa_del_tren(self):
        inicial = replace(estado(True, Promoviendo(CERT), Pausa("promocion-rechazada")), tren_pausa="t")
        tren = inicial.trenes[0]
        observacion = Observacion(10, CERT.B, (), main=Aterrizado(CERT.B, CERT.C, CERT.arbol),
                                  tren_id="t", intento_promocion=tren.fase.intentos)
        nuevo, _ = aterrizaje(inicial, tren, observacion)
        self.assertEqual(nuevo.trenes[0].fase, Terminal("ATERRIZADO"))
        self.assertIsNone(nuevo.pausa)
        self.assertIsNone(nuevo.tren_pausa)


class PromoverFueraDePromoviendo(Contexto):
    """Drenar: una fila de promover viva con el tren fuera de Promoviendo no rompe el tick."""

    def test_fila_de_promover_con_el_tren_en_certificado(self):
        c = self.contexto
        cert = self.hasta_fase(Certificado).trenes[0].fase
        c.config['recuperar_main'] = True
        recuperacion.corte_tick(self, 2000, 'envio-guardado', 'promover')
        with self.ledger() as ledger:
            self.assertTrue(any(f['estado'] != 'resultado' for f in ledger.outbox(activo.REPO)))
            actual = ledger.estado(activo.REPO, operativo=True)
            self.assertIsInstance(actual.trenes[0].fase, Promoviendo)
            ledger.guardar_paso(replace(actual, trenes=(replace(actual.trenes[0], fase=cert),)), (), 2050)
        for hora in range(2120, 2120 + 120 * 12, 120):
            self.assertEqual(c.tick(hora)[0], 0)
        self.assertLessEqual(len(self.envios()), 1)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))


class JuicioConMainIlegible(Contexto):
    """Juicio C1: con la lectura incierta abre la espera con origen «referencia»."""

    def test_juicio_sobre_promocion_pausada_respeta_la_espera(self):
        self.hasta_fase(Certificado)
        self.contexto.config['recuperar_main'] = True
        inicial = self.estado()
        tren = inicial.trenes[0]
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(inicial, trenes=(replace(tren, fase=Promoviendo(tren.fase)),),
                                        pausa=Pausa("promocion-rechazada"), tren_pausa=tren.id), (), 1900)
        self.assertEqual(self.cli('juicio', '--tren', tren.id, '--decision', 'abortar',
                                  '--motivo', 'main ilegible', ahora=1910)[0], 0)
        lecturas = []

        def reconciliar(B, C, arbol, heads, **kw):
            lecturas.append(B)
            return Incierto(B, C, 'lectura-remota-fallida')

        with patch.object(self.contexto.git, 'reconciliar', side_effect=reconciliar):
            self.contexto.tick(2000)
            registro = self.registro()
            leidas = len(lecturas)
            self.contexto.tick(2010)
        self.assertGreater(leidas, 0)
        self.assertIsNotNone(registro, 'el juicio no registró la espera de main')
        self.assertEqual((registro['origen'], registro['causa'], registro['retenida'], registro['proxima']),
                         ('referencia', 'lectura-remota-fallida', False, 2120))
        self.assertEqual(len(lecturas), leidas)
        self.assertIsInstance(self.estado().trenes[0].fase, Promoviendo)
        self.assertEqual(self.remoto(), self.B)


class LlegadaConMainIlegible(Contexto):
    """Promoviendo con la respuesta perdida: mientras main no se lee, el tick no guarda paso."""

    def test_relecturas_fallidas_no_guardan_paso(self):
        c = self.contexto
        cert = self.hasta_fase(Certificado).trenes[0].fase
        c.config['recuperar_main'] = True
        transporte, leer = c.git.ejecutar, c.git.leer_ref
        fallos = [3]

        def perder(argv, **kw):
            if 'push' in argv and argv[-1].endswith(':refs/heads/main'):
                transporte(argv, **kw)
                raise subprocess.TimeoutExpired(argv, 120)
            return transporte(argv, **kw)

        def leer_main(ref, **kw):
            if ref == 'refs/heads/main' and self.envios() and fallos[0] > 0:
                fallos[0] -= 1
                raise FalloGit('lectura-remota-fallida')
            return leer(ref, **kw)

        relecturas = []
        with patch.object(c.git, 'ejecutar', side_effect=perder), \
                patch.object(c.git, 'leer_ref', side_effect=leer_main):
            c.tick(2000)
            self.assertEqual(self.remoto(), cert.C)
            for hora in range(2120, 2120 + 120 * 12, 120):
                antes, pendientes = self.operativos(), fallos[0]
                registro = c.tick(hora)[1].get('recuperacion_main')
                if fallos[0] < pendientes:
                    relecturas.append((hora, self.operativos() - antes, registro and registro['relecturas']))
        # El primer fallo lo consume el tick del envío (2000); los otros dos, las relecturas con espera creciente.
        self.assertEqual([r[0] for r in relecturas], [2120, 2360], relecturas)
        # Cada relectura deja sólo la foto de vitalidad del tick; un paso guardado sería una segunda foto.
        self.assertEqual([r[1] for r in relecturas], [1, 1], relecturas)
        recuperacion.aterrizado_por_main(self, cert.C)
        self.assertEqual(len(self.envios()), 1)


if __name__ == '__main__':
    unittest.main()
