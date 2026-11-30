"""El tick recrea el checkout del operador cuando falta, sin tocar nada ajeno."""
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

import test_activo as activo
import test_juicio as juicio_fixtures
from adaptadores import seleccionar
from dominio import Certificado
from operador import (CAUSA_CHECKOUT, FalloSnapshot, LIMITE_RECREACIONES, Snapshots,
                      VENTANA_RECREACIONES_S, checkout_configurado)
from test_snapshot_operador import SnapshotTests


class RecreacionCheckoutTests(unittest.TestCase):
    comando = activo.ActivoTests.comando
    commit = activo.ActivoTests.commit
    push = activo.ActivoTests.push
    remoto = activo.ActivoTests.remoto
    ledger = activo.ActivoTests.ledger
    estado = activo.ActivoTests.estado
    hasta_fase = activo.ActivoTests.hasta_fase
    hasta_pausa = juicio_fixtures.JuicioTests.hasta_pausa
    lineas = activo.ActivoTests.lineas
    plan = SnapshotTests.plan
    version = SnapshotTests.version
    solicitudes = SnapshotTests.solicitudes
    argv = SnapshotTests.argv
    cabeza = SnapshotTests.cabeza
    esperar = SnapshotTests.esperar

    def setUp(self):
        SnapshotTests.setUp(self)
        # El clon de la base queda como repositorio principal, sin `nuevo`: el
        # tick debe traerlo. El checkout del operador pasa a ser su worktree.
        self.principal = self.operador
        self.operador = self.raiz / 'checkout'
        self.comando(self.principal, 'worktree', 'add', '--detach', str(self.operador), self.viejo)
        self.config.update(checkout_operador=str(self.operador), repo_operador=str(self.principal),
                           lanzador=str(self.operador / 'jale.sh'))
        self.recargar()

    def recargar(self):
        self.contexto.hasito = seleccionar(self.config, self.contexto.git)

    def juicios(self):
        with self.ledger() as ledger:
            return [json.loads(r[0]) for r in ledger.db.execute(
                "SELECT payload FROM events WHERE tipo='juicio-automatico' ORDER BY seq")]

    def registrados(self):
        salida = self.comando(self.principal, 'worktree', 'list', '--porcelain')
        return {Path(linea.split(' ', 1)[1]).resolve() for linea in salida.splitlines()
                if linea.startswith('worktree ')}

    def huerfano_ajeno(self):
        ruta = self.raiz / 'ajeno'
        self.comando(self.principal, 'worktree', 'add', '--detach', str(ruta), self.viejo)
        shutil.rmtree(ruta)
        return ruta.resolve()

    def assert_recreado(self, huerfano):
        self.assertEqual(self.cabeza(self.operador), self.nuevo)
        self.assertEqual(self.comando(self.operador, 'status', '--porcelain'), '')
        self.assertEqual(self.comando(self.operador, 'rev-parse', '--show-toplevel'),
                         str(self.operador.resolve()))
        self.comando(self.principal, 'cat-file', '-e', self.nuevo + '^{commit}')
        juicio, = self.juicios()
        self.assertEqual(juicio, {
            'causa': CAUSA_CHECKOUT, 'decision': 'recrear', 'ruta': str(self.operador.resolve()),
            'sha': self.nuevo, 'registro_huerfano': huerfano})

    def test_borrado_con_registro_huerfano_se_recrea_y_el_tren_sigue(self):
        ajeno = self.huerfano_ajeno()
        shutil.rmtree(self.operador)
        estado = self.hasta_fase(Certificado)
        self.assertIsNone(estado.pausa)
        self.assert_recreado(True)
        self.assertEqual(self.lineas('versiones.log'), ['nuevo nuevo'])
        self.assertNotEqual(Path(self.argv()[1]).parent, self.operador)
        # El repositorio es compartido: ningún registro ajeno desaparece.
        self.assertIn(ajeno, self.registrados())
        self.assertIn(self.operador.resolve(), self.registrados())

    def test_directorio_vacio_con_registro_se_recrea(self):
        shutil.rmtree(self.operador)
        self.operador.mkdir()
        self.assertIsNone(self.hasta_fase(Certificado).pausa)
        self.assert_recreado(True)

    def test_directorio_vacio_sin_registro_se_recrea(self):
        self.comando(self.principal, 'worktree', 'remove', '--force', str(self.operador))
        self.operador.mkdir()
        self.assertIsNone(self.hasta_fase(Certificado).pausa)
        self.assert_recreado(False)

    def test_ausente_sin_registro_se_recrea(self):
        self.comando(self.principal, 'worktree', 'remove', '--force', str(self.operador))
        self.assertIsNone(self.hasta_fase(Certificado).pausa)
        self.assert_recreado(False)

    def test_ruta_con_contenido_ajeno_pausa_y_lo_conserva(self):
        shutil.rmtree(self.operador)
        self.operador.mkdir()
        (self.operador / 'notas.txt').write_text('de otra persona')
        antes = self.registrados()
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:checkout-ocupado')
        self.assertEqual((self.operador / 'notas.txt').read_text(), 'de otra persona')
        self.assertEqual([p.name for p in self.operador.iterdir()], ['notas.txt'])
        self.assertEqual(self.registrados(), antes)
        self.assertEqual(self.juicios(), [])
        self.assertFalse(self.solicitudes())

    def test_registro_bloqueado_pausa_sin_forzarlo(self):
        self.comando(self.principal, 'worktree', 'lock', '--reason', 'externo', str(self.operador))
        shutil.rmtree(self.operador)
        antes = self.registrados()
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:registro-bloqueado')
        self.assertFalse(self.operador.exists())
        self.assertEqual(self.registrados(), antes)
        self.assertIn('locked externo', self.comando(self.principal, 'worktree', 'list', '--porcelain'))
        self.assertEqual(self.juicios(), [])

    def test_fallo_de_worktree_add_pausa_como_antes(self):
        shutil.rmtree(self.operador)
        original = Snapshots.comando_git

        def comando_git(snapshots, ruta, *args, **opciones):
            if args[:2] == ('worktree', 'add'):
                raise FalloSnapshot('git-del-operador')
            return original(snapshots, ruta, *args, **opciones)

        with patch.object(Snapshots, 'comando_git', comando_git):
            self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:git-del-operador')
        self.assertFalse(self.operador.exists())
        self.assertEqual(self.juicios(), [])
        self.assertFalse(self.solicitudes())

    def test_sin_repo_operador_pausa_como_antes(self):
        self.config.pop('repo_operador')
        self.recargar()
        shutil.rmtree(self.operador)
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:git-del-operador')
        self.assertFalse(self.operador.exists())
        self.assertEqual(self.juicios(), [])

    def sembrar(self, instante, veces=LIMITE_RECREACIONES):
        with self.ledger() as ledger:
            for _ in range(veces):
                ledger.registrar_juicio_automatico(
                    activo.REPO, CAUSA_CHECKOUT, instante, {'decision': 'recrear'})

    def test_reincidencia_en_la_ventana_pausa(self):
        self.sembrar(5000)
        shutil.rmtree(self.operador)
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:recreacion-reincidente')
        self.assertFalse(self.operador.exists())
        self.assertEqual(len(self.juicios()), LIMITE_RECREACIONES)

    def test_menos_recreaciones_que_el_tope_no_pausan(self):
        self.sembrar(5000, LIMITE_RECREACIONES - 1)
        shutil.rmtree(self.operador)
        self.assertIsNone(self.hasta_fase(Certificado).pausa)
        self.assertEqual(len(self.juicios()), LIMITE_RECREACIONES)

    def test_recreaciones_fuera_de_la_ventana_no_cuentan(self):
        hora = 10000
        self.sembrar(hora - VENTANA_RECREACIONES_S - 1)
        shutil.rmtree(self.operador)
        for n in range(15):
            self.contexto.tick(hora + n * 120)
            if self.operador.exists():
                break
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.cabeza(self.operador), self.nuevo)
        self.assertEqual(len(self.juicios()), LIMITE_RECREACIONES + 1)

    def test_checkout_valido_no_se_toca(self):
        (self.operador / 'sin-versionar').write_text('local')
        self.assertIsNone(self.hasta_fase(Certificado).pausa)
        self.assertEqual(self.cabeza(self.operador), self.viejo)
        self.assertEqual(self.juicios(), [])

    def test_repo_operador_exige_ruta_absoluta_y_checkout(self):
        for config in ({'checkout_operador': '/a', 'repo_operador': 'relativa'},
                       {'repo_operador': '/principal'}):
            with self.assertRaises(ValueError):
                checkout_configurado(config)
        self.assertEqual(checkout_configurado(
            {'checkout_operador': '/a', 'repo_operador': '/principal'}), Path('/a'))


if __name__ == '__main__':
    unittest.main()
