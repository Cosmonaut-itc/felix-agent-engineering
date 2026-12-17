"""El tick recrea el checkout del operador cuando falta, sin tocar nada ajeno."""
import contextlib
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import test_activo as activo  # Pone fleet/tren en sys.path: va antes que los módulos del tren.
import operador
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
            'sha': self.nuevo, 'registro_huerfano': huerfano, 'incompleto': False})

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

    def test_main_inaccesible_difiere_recreacion_y_recupera_sin_pausa(self):
        from git_ops import FalloGit
        self.config['recuperar_main'] = True
        shutil.rmtree(self.operador)
        leer = self.contexto.git.leer_ref

        def fallar(ref):
            if ref == 'refs/heads/main':
                raise FalloGit('lectura-remota-fallida')
            return leer(ref)

        with patch.object(self.contexto.git, 'leer_ref', side_effect=fallar):
            for ahora in range(100, 1500, 120):
                _, salida = self.contexto.tick(ahora)
                if 'recuperacion_main' in salida:
                    break
            self.assertEqual(salida['recuperacion_main']['origen'], 'operador')
            self.assertEqual(salida['recuperacion_main']['proxima'], ahora + 120)
            self.contexto.tick(ahora + 119)
            self.assertFalse(self.operador.exists())
        for instante in range(ahora + 120, ahora + 1800, 120):
            self.contexto.tick(instante)
            if isinstance(self.estado().trenes[0].fase, Certificado):
                break
        self.assertIsInstance(self.estado().trenes[0].fase, Certificado)
        self.assertIsNone(self.estado().pausa)
        self.assert_recreado(True)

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

    @contextlib.contextmanager
    def snapshots(self, ahora=5000):
        with self.ledger() as ledger:
            yield Snapshots(ledger, activo.REPO, self.contexto.git, self.config, ahora)

    def valido(self):
        return (self.comando(self.operador, 'rev-parse', '--show-toplevel') ==
                str(self.operador.resolve()) and self.cabeza(self.operador) == self.nuevo and
                self.comando(self.operador, 'status', '--porcelain') == '')

    def test_disponer_repara_el_checkout_antes_de_transferir(self):
        shutil.rmtree(self.operador)
        with self.snapshots() as snapshots:
            snapshots.disponer(self.nuevo)
        self.assertTrue(self.valido())
        self.assertEqual(self.comando(self.operador, 'rev-parse', 'refs/pao-tren/operador/' + self.nuevo),
                         self.nuevo)
        self.assertEqual(len(self.juicios()), 1)

    def test_validar_guardado_repara_el_checkout_de_un_snapshot_guardado(self):
        self.hasta_fase(Certificado)
        guardado = self.argv()[1]
        shutil.rmtree(self.operador)
        with self.snapshots() as snapshots:
            snapshots.validar_guardado(guardado)
        self.assertTrue(self.valido())
        self.assertEqual(len(self.juicios()), 1)

    def test_tras_el_add_se_verifica_el_head(self):
        shutil.rmtree(self.operador)
        original = Snapshots.comando_git

        def comando_git(snapshots, ruta, *args, **opciones):
            if args[:2] == ('worktree', 'add'):
                # Un add que "tiene éxito" pero deja otro commit.
                args = (*args[:-1], self.viejo)
            return original(snapshots, ruta, *args, **opciones)

        with patch.object(Snapshots, 'comando_git', comando_git):
            self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:checkout-no-valido')
        self.assertEqual(self.juicios(), [])

    def test_tras_el_add_se_verifica_el_arbol_limpio(self):
        shutil.rmtree(self.operador)
        original = Snapshots.comando_git

        def comando_git(snapshots, ruta, *args, **opciones):
            resultado = original(snapshots, ruta, *args, **opciones)
            if args[:2] == ('worktree', 'add'):
                (self.operador / 'basura').write_text('x')
            return resultado

        with patch.object(Snapshots, 'comando_git', comando_git):
            self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:checkout-no-valido')
        self.assertEqual(self.juicios(), [])

    def interrumpir_add(self):
        """Mata `worktree add` por plazo en medio del checkout, como un SIGKILL real."""
        comun = Path(self.comando(self.principal, 'rev-parse', '--path-format=absolute',
                                  '--git-common-dir'))
        (comun / 'info').mkdir(exist_ok=True)
        (comun / 'info' / 'attributes').write_text('* filter=lento\n')
        self.comando(self.principal, 'config', 'filter.lento.smudge', 'sleep 3; cat')
        real = subprocess.run
        destino = str(self.operador.resolve())

        def con_plazo_corto(argv, *args, **opciones):
            if 'worktree' in argv and 'add' in argv and destino in argv:
                opciones['timeout'] = 1
            return real(argv, *args, **opciones)

        try:
            with patch.object(operador.subprocess, 'run', con_plazo_corto), \
                    self.assertRaises(subprocess.TimeoutExpired), self.snapshots() as snapshots:
                snapshots.asegurar_checkout()
        finally:
            (comun / 'info' / 'attributes').unlink()
            self.comando(self.principal, 'config', '--unset', 'filter.lento.smudge')
        self.assertIn('locked initializing',
                      self.comando(self.principal, 'worktree', 'list', '--porcelain'))
        self.assertEqual(self.juicios(), [])

    def test_add_interrumpido_se_descarta_y_se_recrea(self):
        self.comando(self.principal, 'worktree', 'remove', '--force', str(self.operador))
        self.interrumpir_add()
        estado = self.hasta_fase(Certificado)
        self.assertIsNone(estado.pausa)
        self.assertTrue(self.valido())
        juicio, = self.juicios()
        self.assertTrue(juicio['incompleto'])
        self.assertNotIn('locked', self.comando(self.principal, 'worktree', 'list', '--porcelain'))
        # Ya sin candado, la siguiente falta se repara sola y no pausa en registro-bloqueado.
        shutil.rmtree(self.operador)
        with self.snapshots(9000) as snapshots:
            snapshots.asegurar_checkout()
        self.assertTrue(self.valido())
        self.assertEqual(len(self.juicios()), 2)

    def test_checkout_con_registro_initializing_no_es_valido(self):
        self.comando(self.principal, 'worktree', 'lock', '--reason', 'initializing', str(self.operador))
        with self.snapshots() as snapshots:
            self.assertFalse(snapshots.checkout_valido(self.operador.resolve(), self.principal))
        self.comando(self.principal, 'worktree', 'unlock', str(self.operador))
        self.comando(self.principal, 'worktree', 'lock', '--reason', 'externo', str(self.operador))
        with self.snapshots() as snapshots:
            self.assertTrue(snapshots.checkout_valido(self.operador.resolve(), self.principal))

    def test_ocupante_ajeno_sobre_un_registro_initializing_pausa_sin_desbloquearlo(self):
        self.comando(self.principal, 'worktree', 'lock', '--reason', 'initializing', str(self.operador))
        shutil.rmtree(self.operador)
        self.operador.mkdir()
        (self.operador / 'notas.txt').write_text('de otra persona')
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:checkout-ocupado')
        self.assertEqual([p.name for p in self.operador.iterdir()], ['notas.txt'])
        self.assertIn('locked initializing',
                      self.comando(self.principal, 'worktree', 'list', '--porcelain'))
        self.assertEqual(self.juicios(), [])

    def test_otro_candado_sigue_pausando_aunque_sea_parecido(self):
        self.comando(self.principal, 'worktree', 'lock', '--reason', 'initializing ajeno',
                     str(self.operador))
        shutil.rmtree(self.operador)
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:registro-bloqueado')
        self.assertFalse(self.operador.exists())

    def test_symlink_colgante_es_un_ocupante(self):
        shutil.rmtree(self.operador)
        destino = self.raiz / 'fuera' / 'destino'
        self.operador.symlink_to(destino)
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:checkout-ocupado')
        self.assertTrue(self.operador.is_symlink())
        self.assertFalse(destino.exists())
        self.assertEqual(self.juicios(), [])

    def test_symlink_a_un_worktree_valido_tampoco_se_sigue(self):
        real = self.raiz / 'real'
        self.comando(self.principal, 'worktree', 'add', '--detach', str(real), self.viejo)
        self.comando(self.principal, 'worktree', 'remove', '--force', str(self.operador))
        self.operador.symlink_to(real)
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:checkout-ocupado')
        self.assertTrue(self.operador.is_symlink())
        self.assertEqual(self.juicios(), [])

    def test_repo_operador_de_otro_repositorio_pausa_sin_recrear(self):
        otro = self.raiz / 'otro'
        self.comando(self.raiz, 'clone', str(self.origen), str(otro))
        self.config['repo_operador'] = str(otro)
        self.recargar()
        antes = self.registrados()
        self.assertEqual(self.hasta_pausa().pausa.detalle, 'checkout-operador:repo-distinto')
        self.assertEqual(self.cabeza(self.operador), self.viejo)
        self.assertEqual(self.comando(otro, 'worktree', 'list', '--porcelain').count('worktree '), 1)
        self.assertEqual(self.registrados(), antes)
        self.assertEqual(self.juicios(), [])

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
