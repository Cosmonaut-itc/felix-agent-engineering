"""Sólo repositorios sintéticos. El transporte registra también intentos fallidos."""
from dataclasses import replace
import json
from importlib import import_module
import os
import subprocess
import unittest
from unittest.mock import patch

import test_activo as activo
import marcas_envio
import test_juicio
from dominio import Certificado, Pausa, Terminal
from test_u18_r1 import ContextoR1


def _tick_interrumpido(ruta, config, paralelas, hora, punto, tipo, preparar):
    c = activo.Contexto(ruta)
    c.config.clear()
    c.config.update(config)
    c.observador.paralelas = paralelas
    if preparar:
        modulo, nombre, *args = preparar
        getattr(import_module(modulo), nombre)(c, *args)

    def morir(nombre, efecto):
        if punto is not None and nombre == punto and (tipo is None or efecto.tipo == tipo):
            os._exit(83)

    c.tick(hora, morir if punto is not None else None)
    os._exit(1)


def corte_tick(caso, hora, punto, tipo=None, *, preparar=()):
    # No ejecutar Python tras fork en macOS. El hijo reabre el mismo diario
    # y recibe también los ajustes de la prueba que no están en contexto.json.
    c = caso.contexto
    if preparar:
        funcion, *args = preparar
        preparar = (funcion.__module__, funcion.__name__, *args)
    datos = json.dumps([c.config, c.observador.paralelas, hora, punto, tipo, preparar])
    codigo = """import json
from test_recuperacion_main import _tick_interrumpido
_tick_interrumpido(sys.argv[3], *json.loads(sys.argv[4]))
"""
    with activo.ActivoTests.hijo(caso, codigo, datos) as hijo:
        _, error = hijo.communicate()
        caso.assertEqual(hijo.returncode, 83, (hora, punto, tipo, error))


def reloj_del_gancho(c, ahora):
    c.ahora = ahora
    patch("time.time", side_effect=lambda: ContextoR1.reloj(c)).start()


def comprobar_ack(caso, llave, cantidad=1):
    with caso.ledger() as ledger:
        for tipo, campo in (('efecto-resultado', 'clave'), ('operativo', 'consumido')):
            filas = ledger.db.execute('SELECT payload FROM events WHERE tipo=?', (tipo,))
            caso.assertEqual(sum(json.loads(f[0]).get(campo) == llave for f in filas), cantidad)


def retenida(caso, tick):
    """`promocion_retenida` de Q -> efecto de N: sin push nuevo a main y sigue en Promoviendo."""
    def a_main():
        return [p for p in caso.lineas('pushes.log') if p.endswith(':refs/heads/main')]
    antes = a_main()
    resultado = tick()
    caso.assertEqual(a_main(), antes)
    caso.assertIsInstance(caso.estado().trenes[0].fase, activo.Promoviendo)
    return resultado


def envios_a_main(caso, C=None):
    return [p for p in caso.lineas('pushes.log')
            if p.endswith(':refs/heads/main') and (C is None or p == C + ':refs/heads/main')]


def aterrizado_por_main(caso, C, inyectados=0):
    """K1, K3 y K4 bajo N: la llegada se acredita leyendo main con (B, C, árbol).

    Es la garantía observable de Q sin la identidad de su ACK: C se envió a
    main una sola vez y ningún efecto promover se confirma ni se consume dos veces.
    `inyectados` cuenta los `efecto-resultado` históricos que escribe la prueba.
    """
    caso.assertEqual(caso.estado().trenes[0].fase, Terminal('ATERRIZADO'))
    caso.assertEqual(caso.remoto(), C)
    caso.assertEqual(len(envios_a_main(caso, C)), 1)
    with caso.ledger() as ledger:
        for llave in marcas_envio.promovidas(ledger, activo.REPO):
            for tipo, campo, tope in (('efecto-resultado', 'clave', 1 + inyectados),
                                      ('operativo', 'consumido', 1)):
                filas = ledger.db.execute('SELECT payload FROM events WHERE tipo=?', (tipo,))
                caso.assertLessEqual(sum(json.loads(f[0]).get(campo) == llave for f in filas), tope)
    avisos = [json.loads(p)['endpoint'] for p in caso.lineas('posts.log') if '"state": "success"' in p]
    caso.assertEqual(len(set(avisos)), len(avisos))


def no_llegado(caso, C, tick=None):
    """Bajo O (SEN-9725) el envío heredado sin emisor vivo y sin C en main es
    `no-llegado`: el tren se rearma, el aviso sale una vez y C no se reenvía."""
    enviados = [p for p in caso.lineas('pushes.log') if p == C + ':refs/heads/main']
    # Sin emisor vivo por construcción: el ps real del host puede no leerse
    # entero o nombrar C y el remoto en otro proceso (FA-02).
    with patch('preaterrizaje.procesos', return_value=[]):
        resultado = tick() if tick else None
    caso.assertEqual([p for p in caso.lineas('pushes.log') if p == C + ':refs/heads/main'], enviados)
    caso.assertNotIn(C, caso.comando(caso.origen, 'reflog', 'show', '--format=%H', 'main').split())
    caso.assertEqual(caso.estado().trenes[0].fase, Terminal('REARMAR'))
    with caso.ledger() as ledger:
        caso.assertEqual(ledger.db.execute(
            "SELECT count(*) FROM events WHERE tipo='envio-previo-no-llegado'").fetchone()[0], 1)
    return resultado


class RecuperacionTests(unittest.TestCase):
    def test_vigencia_preparado_cerrado(self):
        from dominio import Rechazado
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = True
        self.hasta_fase(Certificado)
        with patch.object(c.git, 'leer_ref', side_effect=FalloGit('lectura-remota-fallida')):
            c.tick(2000)
        (self.raiz / 'pr-cerrado-1').touch()
        c.tick(2120)
        self.assertIsInstance(self.estado().entradas[0].admision, Rechazado)
        # D4: sin envío y con main en B, cerrar_barrera de N cierra la promoción.
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR'))
        self.assertEqual(self.remoto(), self.B)
        with self.ledger() as ledger:
            self.assertIn(marcas_envio.ultimo(ledger, activo.REPO), marcas_envio.SIN_ENVIO)

    def cierre_sin_git(self, paralelas):
        from dominio import Rechazado
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = True
        c.observador.paralelas = paralelas
        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')) as traer:
            self.assertEqual(c.tick(100)[1]['recuperacion_main']['origen'], 'base')
            for entrada in self.estado().entradas:
                (self.raiz / ('pr-cerrado-' + str(entrada.entrega.pr))).touch()
            traer.reset_mock()
            self.assertNotIn('recuperacion_main', c.tick(220)[1])
            traer.assert_not_called()
        self.assertTrue(all(isinstance(e.admision, Rechazado) for e in self.estado().entradas))

    def test_vigencia_cierre_parcial(self):
        from dominio import Rechazado, Retenido
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = True
        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')):
            c.tick(100)
        api = c.observador.api

        def parcial(ruta, *args, **kwargs):
            if '/pulls/2' in ruta:
                raise OSError()
            return api(ruta, *args, **kwargs)

        for pr in (1, 3):
            (self.raiz / ('pr-cerrado-' + str(pr))).touch()
        with patch.object(c.observador, 'api', parcial):
            espera = c.tick(220)[1]['recuperacion_main']
        self.assertEqual((espera['identidad'], espera['relecturas'], espera['proxima']), (self.B, 1, 460))
        self.assertEqual([type(e.admision) for e in self.estado().entradas], [Rechazado, Retenido, Rechazado])
        self.assertNotIn('recuperacion_main', c.tick(460)[1])

    def test_vigencia_reservas_simultaneas(self):
        from operativo import espera_lectura
        for primero, segundo in (('limpieza', 'base'), ('base', 'limpieza')):
            inicial = espera_lectura(100, None, primero, 'lectura-remota-fallida', self.B)
            reserva = espera_lectura(220, inicial, segundo, 'lectura-remota-fallida', self.B)
            with self.ledger() as ledger:
                ledger.fijar_recuperacion(activo.REPO, True)
                ledger.guardar_recuperacion(activo.REPO, reserva)
                from operativo import Lecturas
                anterior = Lecturas(ledger, activo.REPO, 220)
                Lecturas(ledger, activo.REPO, 220).acreditar(primero, self.B)
                with self.assertRaises(ValueError):
                    anterior.acreditar(segundo, self.B)
            with self.ledger() as ledger:
                actual = ledger.recuperacion_main(activo.REPO)
                self.assertEqual((actual['origen'], actual['relecturas'], actual['proxima']), (segundo, 1, 460))
                self.assertNotIn('pendiente', actual)
                Lecturas(ledger, activo.REPO, 220).acreditar(segundo, self.B)
                self.assertIsNone(ledger.recuperacion_main(activo.REPO))

    def test_vigencia_cierre_serie(self):
        self.cierre_sin_git(1)

    def test_vigencia_cierre_paralelo(self):
        self.cierre_sin_git(4)

    def fallo_armado(self):
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = True
        traer = c.git.traer

        def fallo(ref, **kw):
            if ref == self.B and not kw:
                raise FalloGit('lectura-remota-fallida')
            return traer(ref, **kw)

        with patch.object(c.git, 'traer', fallo):
            self.assertEqual(c.tick(100)[1]['recuperacion_main']['origen'], 'armado')
        return c

    def test_vigencia_armado_infraestructura(self):
        self.fallo_armado()
        self.assertTrue(self.estado().trenes[0].infraestructura_en_fase)

    def test_vigencia_armado_rearme(self):
        c = self.fallo_armado()
        otra = self.commit({'comun': 'base\n', 'otra': 'y'}, padres=(self.B,))
        self.push(otra, 'refs/heads/main')
        with patch.object(c.git, 'armar', side_effect=AssertionError('armado obsoleto')):
            self.assertNotIn('recuperacion_main', c.tick(220)[1])
        self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR'))
        for hora in range(340, 2000, 120):
            c.tick(hora)
            if isinstance(self.estado().trenes[-1].fase, Certificado):
                break
        self.assertIsInstance(self.estado().trenes[-1].fase, Certificado)
        self.assertEqual(self.estado().trenes[-1].fase.B, otra)

    def test_vigencia_armado_vencido(self):
        c = self.fallo_armado()
        self.assertNotIn('recuperacion_main', c.tick(100000)[1])
        self.assertEqual(self.estado().trenes[0].fase, Terminal('RELEGADO'))
        self.assertEqual(dict(self.estado().relegaciones_sin_atribucion), {1: 1, 2: 1, 3: 1})

    setUp = activo.ActivoTests.setUp
    comando = activo.ActivoTests.comando
    commit = activo.ActivoTests.commit
    push = activo.ActivoTests.push
    remoto = activo.ActivoTests.remoto
    ledger = activo.ActivoTests.ledger
    estado = activo.ActivoTests.estado
    hasta_fase = activo.ActivoTests.hasta_fase
    lineas = activo.ActivoTests.lineas
    hijo = activo.ActivoTests.hijo
    cli = test_juicio.JuicioTests.cli

    def armado_interrumpido(self, ultima):
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = True
        traer = c.git.traer

        def fallo(ref, **kw):
            if ref == self.B and not kw:
                raise FalloGit('lectura-remota-fallida')
            return traer(ref, **kw)

        with patch.object(c.git, 'traer', fallo):
            for h in ((100, 220, 460) if ultima else (100,)):
                registro = c.tick(h)[1]['recuperacion_main']
                self.assertEqual(registro['origen'], 'armado')
        hora = registro['proxima']
        corte_tick(self, hora, 'resultado-guardado', 'armar-candidato')
        with self.ledger() as ledger:
            self.assertIsNone(ledger.recuperacion_main(activo.REPO))
        with patch.object(c.git, 'armar', side_effect=AssertionError('armado repetido')):
            for h in range(hora + 1, hora + 1200, 120):
                self.assertNotIn('recuperacion_main', c.tick(h)[1])
                if isinstance(self.estado().trenes[0].fase, Certificado):
                    break
        self.assertIsInstance(self.estado().trenes[0].fase, Certificado)
        comprobar_ack(self, registro['identidad'])

    def test_r3_armado_interrumpido(self):
        self.armado_interrumpido(False)

    def test_r3_armado_ultima_reserva(self):
        self.armado_interrumpido(True)

    def test_r3_armado_error_y_clave_ajena(self):
        from git_ops import ErrorGit, FalloGit
        from operativo import espera_lectura
        c = self.contexto
        c.config['recuperar_main'] = True
        with patch.object(c.git, 'armar', side_effect=FalloGit('local')):
            c.tick(100)
        with self.ledger() as ledger:
            llave = next(f['clave'] for f in ledger.outbox(activo.REPO)
                         if 'armar-candidato' in f['payload'])
            registro = espera_lectura(100, None, 'armado', 'lectura-remota-fallida', llave)
            ledger.guardar_recuperacion(activo.REPO, registro)
        with patch.object(c.git, 'armar', return_value=ErrorGit('base-no-coincide')):
            espera = c.tick(220)[1]['recuperacion_main']
            self.assertEqual(espera['identidad'], llave)
        with self.ledger() as ledger:
            ledger.guardar_recuperacion(activo.REPO, dict(espera, identidad='otra'))
        self.assertEqual(c.tick(460)[1]['recuperacion_main']['identidad'], 'otra')
        with self.ledger() as ledger:
            self.assertTrue(any(f['clave'] == llave and f['estado'] == 'resultado'
                                for f in ledger.outbox(activo.REPO)))

    def alternar_base(self, paralelas):
        from git_ops import FalloGit
        from observador import GitHubGit
        c = self.contexto
        c.config['recuperar_main'] = True
        api = c.observador.api

        def consulta(endpoint, *args, **kw):
            if h in (220, 940) and '/pulls/' in endpoint:
                raise OSError()
            return api(endpoint, *args, **kw)

        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')) as tr:
            for h, n, proxima in ((100, 0, 220), (220, 1, 460), (340, 1, 460),
                                  (460, 2, 940), (940, 3, None), (1900, 3, None)):
                c.observador = GitHubGit(c.config, ejecutar=c.gh, activo=True,
                                        almacen=c.git, paralelas=paralelas)
                with patch.object(c.observador, 'api', consulta):
                    salida = c.tick(h)[1]
                self.assertIn('recuperacion_main', salida)
                registro = salida['recuperacion_main']
                self.assertEqual((registro['identidad'], registro['relecturas'],
                                  registro['proxima'], registro['retenida']),
                                 (self.B, n, proxima, n == 3))
                with self.ledger() as ledger:
                    self.assertEqual(ledger.recuperacion_main(activo.REPO), registro)
            self.assertEqual([a.args[0] for a in tr.call_args_list], [self.B, self.B])
        with self.ledger() as ledger:
            self.assertTrue(ledger.reabrir_lectura(activo.REPO, 2000))
        self.assertNotIn('recuperacion_main', c.tick(2120)[1])
        self.assertTrue(self.estado().trenes)

    def test_r3_base_paralela(self):
        self.alternar_base(8)

    def test_r3_base_serial(self):
        self.alternar_base(1)

    def test_r3_base_avanza(self):
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = True
        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')):
            self.assertEqual(c.tick(100)[1]['recuperacion_main']['identidad'], self.B)
        otra = self.commit({'comun': 'base\n', 'otra': 'y'}, padres=(self.B,))
        self.push(otra, 'refs/heads/main')
        self.assertNotIn('recuperacion_main', c.tick(220)[1])
        self.assertEqual(self.estado().trenes[0].fase.B, otra)

    def preparado(self, rechazos):
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = True
        cert = self.hasta_fase(Certificado).trenes[0].fase
        apto = self.raiz / 'apto-1.json'
        bueno = apto.read_bytes()
        leer = c.git.leer_ref

        def lectura(ref):
            if ref == 'refs/heads/main' and h == 2000:
                raise FalloGit('lectura-remota-fallida')
            return leer(ref)

        self.comando(self.origen, 'config', 'core.logAllRefUpdates', 'true')
        hook = self.origen / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        with patch.object(c.git, 'leer_ref', lectura):
            for h in range(2000, 3441, 120):
                apto.write_bytes(b'{}' if h > 2000 and (h <= 2240 or not rechazos) else bueno)
                if sum(p.endswith(':refs/heads/main') for p in self.lineas('pushes.log')) == rechazos:
                    hook.write_text('#!/bin/sh\nexit 0\n')
                c.tick(h)
        with self.ledger() as ledger:
            vistas = dict(marcas_envio.marcas(ledger, activo.REPO))
            filas = [(llave, vistas.get(llave)) for llave in marcas_envio.promovidas(ledger, activo.REPO)]
        # Q: preparado sin envío y posible tras el envío aceptado.
        finales = {0: [None], 2: ['aceptado'], 3: []}
        self.assertEqual([f[1] for f in filas], ['rechazado'] * rechazos + finales[rechazos])
        self.assertEqual(sum(p.endswith(':refs/heads/main') for p in self.lineas('pushes.log')),
                         3 if rechazos else 0)
        for llave, marca in filas:
            comprobar_ack(self, llave, int(marca is not None))
        self.assertEqual(self.remoto(), cert.C if rechazos == 2 else self.B)
        cambios = self.comando(self.origen, 'reflog', 'show', '--format=%H', 'main')
        self.assertEqual(cambios.splitlines(), [cert.C] if rechazos == 2 else [])
        if rechazos == 3:
            self.assertEqual(self.estado().pausa, Pausa('promocion-rechazada'))
        else:
            self.assertIsNone(self.estado().pausa)

    def conteo_sin_envio(self, recuperar):
        """F1 (opción B): un promover sin envío que termina en EnBase."""
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = recuperar
        self.hasta_fase(Certificado)
        with patch.object(c.git, 'promover', side_effect=FalloGit('operacion-git-fallida')):
            c.tick(2000)
        (self.raiz / 'apto-1.json').write_bytes(b'{}')
        # 2120 relee main en B; 2240 consume el resultado si el intento contó.
        c.tick(2120)
        c.tick(2240)
        self.assertFalse(any(p.endswith(':refs/heads/main') for p in self.lineas('pushes.log')))
        with self.ledger() as ledger:
            return marcas_envio.promovidas(ledger, activo.REPO)

    def test_f1_sin_envio_no_cuenta_con_recuperar(self):
        llaves = self.conteo_sin_envio(True)
        self.assertEqual(len(llaves), 1)
        comprobar_ack(self, llaves[0], 0)
        fase = self.estado().trenes[0].fase
        self.assertEqual((fase.intentos, fase.reintento_pendiente), (1, False))

    def test_f1_sin_envio_cuenta_como_en_n_sin_recuperar(self):
        llaves = self.conteo_sin_envio(False)
        comprobar_ack(self, llaves[0], 1)
        fase = self.estado().trenes[0].fase
        self.assertTrue(fase.intentos == 2 or fase.reintento_pendiente, fase)

    def test_r3_preparado_sin_envio(self):
        self.preparado(0)

    def test_r3_preparado_dos_rechazos(self):
        self.preparado(2)

    def test_r3_preparado_tres_rechazos(self):
        self.preparado(3)

    def test_respuesta_perdida_con_base_no_reenvia(self):
        self.hasta_fase(Certificado)
        transporte = self.contexto.git.ejecutar
        invocaciones = []

        def perder(argv, **kwargs):
            if 'push' in argv and argv[-1].endswith(':refs/heads/main'):
                invocaciones.append(argv)
                raise subprocess.TimeoutExpired(argv, 120)
            return transporte(argv, **kwargs)

        with patch.object(self.contexto.git, 'ejecutar', side_effect=perder):
            for i in range(6):
                self.contexto.tick(2000 + 120 * i)
        self.assertEqual(self.remoto(), self.B)
        self.assertEqual(len(invocaciones), 1)

    def test_lectura_api_limitada(self):
        obs = self.contexto.observador
        obs.config['recuperar_main'] = True
        with patch.object(obs, 'api', side_effect=OSError()) as api:
            for instante in (100, 101, 219, 220, 459, 460, 939, 940, 2000):
                _, salida = self.contexto.tick(instante)
            self.assertEqual(api.call_count, 4)
            self.assertTrue(salida['recuperacion_main']['retenida'])
        self.assertEqual(self.remoto(), self.B)
        print('api: 4 lecturas a 100, 220, 460, 940. Retención comprobada a 2000')
        for ahora, opciones in ((2100, []), (2200, ['--levantar'])):
            args = activo.cli.parser().parse_args(['pausa', '--repo', activo.REPO,
                                                    '--motivo', 'verificado', *opciones])
            self.assertEqual(activo.cli.ejecutar(args, ahora=ahora)[0], 0)
            self.contexto.tick(ahora + 1)
        with self.ledger() as ledger:
            self.assertEqual(ledger.recuperacion_main(activo.REPO)['proxima'], 2201)
        with patch.object(obs, 'api', wraps=obs.api) as api:
            self.contexto.tick(2202)
            self.assertTrue(api.called)
        with self.ledger() as ledger:
            self.assertIsNone(ledger.recuperacion_main(activo.REPO))

    def test_muerte_tras_marca_no_reintenta_ni_al_quitar_opcion(self):
        C = self.hasta_fase(Certificado).trenes[0].fase.C
        with self.hijo("from test_activo import Contexto\n"
                       "c = Contexto(sys.argv[3], 'antes-push')\n"
                       "c.config['recuperar_main'] = True\n"
                       "c.tick(2000)") as hijo:
            _, error = hijo.communicate(timeout=45)
            self.assertEqual(hijo.returncode, 77, error)
        # K3 (U2): la muerte fue antes del push. EnBase acredita que no llegó y el
        # CAS con lease vuelve a correr una sola vez.
        self.assertFalse(envios_a_main(self))
        for instante in (2100, 2220, 2460, 3940):
            self.contexto.tick(instante)
        with self.ledger() as ledger:
            import guardia
            self.assertEqual(guardia.leer(activo.REPO, 3940, {})['ultimo_tick'], 3940)
            self.assertEqual(marcas_envio.ultimo(ledger, activo.REPO), 'aceptado')
        aterrizado_por_main(self, C)

    def test_descendiente_entre_ack_y_commit(self):
        self.comando(self.origen, 'config', 'core.logAllRefUpdates', 'true')
        cert = self.hasta_fase(Certificado).trenes[0].fase
        self.contexto.tick(2000)
        self.comando(self.fuente, 'fetch', str(self.origen), cert.C)
        posterior = self.commit({'comun': 'base\n', 'otro': 'cambio\n'}, (cert.C,))
        self.push(posterior, 'refs/heads/main')
        for instante in (2120, 2240, 2360):
            self.contexto.tick(instante)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
        cambios = self.comando(self.origen, 'reflog', 'show', '--format=%H', 'main').splitlines()
        self.assertEqual(cambios, [posterior, cert.C])
        self.assertEqual(len([p for p in self.lineas('pushes.log') if p.endswith(':refs/heads/main')]), 1)
        avisos = [p for p in self.lineas('posts.log') if '"state": "success"' in p]
        self.assertEqual(len(avisos), len(self.miembros))
        self.assertEqual(len({json.loads(p)['endpoint'] for p in avisos}), len(self.miembros))
        with self.ledger() as ledger:
            clave, = marcas_envio.promovidas(ledger, activo.REPO)
            for tipo, campo in (('efecto-resultado', 'clave'), ('operativo', 'consumido')):
                filas = ledger.db.execute("SELECT payload FROM events WHERE tipo=?", (tipo,))
                self.assertEqual(sum(json.loads(f[0]).get(campo) == clave for f in filas), 1)
        print('main: 1 push del tren, 1 actualización certificada, 1 externa, 3 avisos')

    def test_identidad_discordante_impide_consumir_ack(self):
        self.hasta_fase(activo.Promoviendo)
        estado = self.estado()
        tren = estado.trenes[0]
        cert = replace(tren.fase.certificado, suite='otra')
        alterado = replace(tren, fase=replace(tren.fase, certificado=cert))
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(estado, trenes=(alterado,)), (), 2000)
        self.contexto.tick(2120)
        # K1: N lee main; C con el árbol certificado aterriza sin repetir el envío.
        aterrizado_por_main(self, tren.fase.certificado.C)

    def test_ultimo_ci_rojo_no_marca_ni_empuja(self):
        from dominio import ResultadoCI
        self.hasta_fase(Certificado)
        self.contexto.config['recuperar_main'] = True
        ci = self.contexto.observador.ci_candidato

        def ultimo(estado):
            tren, resultado = ci(estado)
            if isinstance(tren.fase, activo.Promoviendo):
                return tren, ResultadoCI('rojo')
            return tren, resultado

        with patch.object(self.contexto.observador, 'ci_candidato', side_effect=ultimo):
            self.contexto.tick(2000)
        with self.ledger() as ledger:
            self.assertIn(marcas_envio.ultimo(ledger, activo.REPO), marcas_envio.SIN_ENVIO)
        self.assertEqual(self.remoto(), self.B)
        self.assertFalse(any(p.endswith(':refs/heads/main') for p in self.lineas('pushes.log')))

    def test_incompletos_y_relojes_mutables(self):
        # N: la identidad de las obligaciones del intento. Los relojes de CI no
        # la cambian; cualquier pieza del certificado o de los miembros sí.
        from obligaciones import identidad
        estado = self.hasta_fase(activo.Promoviendo)
        tren = estado.trenes[0]
        cert = tren.fase.certificado

        def firma(**campos):
            fase = replace(tren.fase, certificado=replace(cert, **campos))
            return identidad(estado, replace(tren, fase=fase))

        base = identidad(estado, tren)
        for campo, valor in (('B', cert.C), ('C', cert.B), ('arbol', cert.B)):
            self.assertNotEqual(firma(**{campo: valor}), base)
        self.assertNotEqual(identidad(estado, replace(tren, recibos=tren.recibos[::-1])), base)
        self.assertEqual(firma(ci_pendiente_desde=1, ci_ilegible_desde=2), base)

    def test_historico_en_base_consumido_no_permite_otro_intento(self):
        self.hasta_fase(Certificado)
        (self.raiz / 'rechazar-push').write_text('rechazo')
        self.contexto.tick(2000)
        estado = self.estado()
        tren = estado.trenes[0]
        pendiente = replace(tren, fase=replace(tren.fase, reintento_pendiente=True))
        with self.ledger() as ledger:
            llave = ledger.outbox(activo.REPO)[0]['clave']
            ledger.guardar_paso(replace(estado, trenes=(pendiente,)), (), 2001, llave)
            marcas_envio.como_historico(ledger, activo.REPO)
        (self.raiz / 'rechazar-push').rename(self.raiz / 'aceptar')
        for instante in (2120, 2240, 2360):
            self.contexto.tick(instante)
        # K4: el rechazo probado del primer intento permite el siguiente; C llega una vez.
        aterrizado_por_main(self, tren.fase.certificado.C)
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.estados(ledger, activo.REPO), ['rechazado', 'aceptado'])

    def test_referencia_remota_se_recupera_antes_del_push(self):
        from git_ops import FalloGit
        cert = self.hasta_fase(Certificado).trenes[0].fase
        self.contexto.config['recuperar_main'] = True
        git = self.contexto.git
        leer = git.leer_ref
        lecturas = []

        def leer_main(ref):
            if ref == 'refs/heads/main':
                lecturas.append(instante)
                if instante < 2360:
                    raise FalloGit('lectura-remota-fallida')
            return leer(ref)

        with patch.object(git, 'leer_ref', side_effect=leer_main):
            for instante in (2000, 2010, 2120, 2240, 2359):
                self.contexto.tick(instante)
            self.assertEqual(lecturas, [2000, 2120])
            self.assertEqual(self.remoto(), self.B)
            instante = 2360
            self.contexto.tick(instante)
        self.contexto.tick(2480)
        self.assertEqual(self.remoto(), cert.C)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))

    def test_segundo_repo_no_espera_y_cuota_no_consume_reintentos(self):
        from dominio import Observacion
        from observador import LimiteGitHub
        from operativo import tick
        from unittest.mock import Mock
        obs = self.contexto.observador
        obs.config['recuperar_main'] = True
        with patch.object(obs, 'api', side_effect=OSError()):
            self.contexto.tick(100)
        otro = Mock(config={}, observar=Mock(return_value=Observacion(101, self.B, ())))
        with self.ledger() as ledger, ledger.candado('example/otro'):
            tick(ledger, 'example/otro', otro, 101, self.contexto.git)
            otro.observar.assert_called_once()
            self.assertIsNone(ledger.recuperacion_main('example/otro'))
        with patch.object(obs, 'api', side_effect=LimiteGitHub('core', 600)):
            with self.assertRaises(LimiteGitHub):
                self.contexto.tick(220)
        with patch.object(obs, 'api', side_effect=OSError()) as api:
            for instante in (221, 599):
                self.contexto.tick(instante)
            api.assert_not_called()
        with self.ledger() as ledger:
            self.assertEqual(ledger.recuperacion_main(activo.REPO)['relecturas'], 0)
        with patch.object(obs, 'api', side_effect=OSError()) as api:
            _, salida = self.contexto.tick(600)
            self.assertEqual(api.call_count, 1)
            self.assertEqual(salida['recuperacion_main']['proxima'], 840)

    def test_caida_en_cada_reserva_y_vitalidad_sin_io(self):
        obs = self.contexto.observador
        obs.config['recuperar_main'] = True
        with patch.object(obs, 'api', side_effect=OSError()):
            self.contexto.tick(100)
        with patch.object(obs, 'api', side_effect=SystemExit()) as api:
            for instante in (220, 460, 940):
                with self.assertRaises(SystemExit):
                    self.contexto.tick(instante)
                self.contexto.tick(instante + 1)
            obs.config['recuperar_main'] = False
            self.contexto.tick(4000)
            obs.config['recuperar_main'] = True
            _, salida = self.contexto.tick(5000)
            self.assertEqual(api.call_count, 3)
        self.assertTrue(salida['recuperacion_main']['retenida'])
        with self.ledger() as ledger:
            self.assertEqual(ledger.db.execute(
                "SELECT max(instante) FROM events WHERE tipo='operativo'").fetchone()[0], 5000)

    def test_certificado_incompleto_desde_emision(self):
        self.hasta_fase(Certificado)
        estado = self.estado()
        tren = estado.trenes[0]
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(estado, trenes=(replace(tren,
                fase=replace(tren.fase, suite='')),)), (), 2000)
        self.contexto.tick(2001)
        # K4: vale el certificado vigente; el envío sale una sola vez.
        self.assertEqual(self.remoto(), tren.fase.C)
        self.assertEqual(envios_a_main(self), [tren.fase.C + ':refs/heads/main'])
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.estados(ledger, activo.REPO), ['aceptado'])

    def test_ack_consumido_discordante(self):
        C = self.hasta_fase(activo.Promoviendo).trenes[0].fase.certificado.C
        with self.ledger() as ledger:
            fila = ledger.outbox(activo.REPO)[0]
            ack = json.loads(fila['resultado'])
            ack['observacion']['main']['C'] = self.B
            ledger.db.execute('UPDATE effect_results SET payload=? WHERE clave=?',
                              (json.dumps(ack), fila['clave']))
            ledger.db.execute("UPDATE outbox SET estado='completo' WHERE clave=?", (fila['clave'],))
            marcas_envio.como_historico(ledger, activo.REPO)
        self.contexto.tick(3000)
        # K1: un ACK con otra C no se usa; main con C y su árbol acredita la llegada.
        aterrizado_por_main(self, C)

    def test_rechazo_antes_del_ack_consume_intento(self):
        self.hasta_fase(Certificado)
        hook = self.origen / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)

        def caer(punto, efecto):
            if punto == 'antes-registrar' and efecto.tipo == 'promover':
                raise SystemExit()

        with self.assertRaises(SystemExit):
            self.contexto.tick(2000, caer)
        for ahora in range(2001, 2010):
            self.contexto.tick(ahora)
        self.assertEqual(len([p for p in self.lineas('pushes.log') if p.endswith(':refs/heads/main')]), 3)
        self.assertEqual(self.estado().pausa, Pausa('promocion-rechazada'))

    def test_alternar_api_y_git_no_repone_esperas(self):
        from git_ops import FalloGit
        obs = self.contexto.observador
        self.hasta_fase(Certificado)
        obs.config['recuperar_main'] = True
        with patch.object(self.contexto.git, 'leer_ref', side_effect=FalloGit('lectura-remota-fallida')) as git:
            self.contexto.tick(2000)
            with patch.object(obs, 'api', side_effect=OSError()) as api:
                self.contexto.tick(2120)
                self.contexto.tick(2359)
                self.assertEqual(api.call_count, 1)
            self.contexto.tick(2360)
            self.contexto.tick(2839)
            _, salida = self.contexto.tick(2840)
            self.assertEqual(git.call_count, 3)
            self.assertTrue(salida['recuperacion_main']['retenida'])
        self.assertEqual(self.remoto(), self.B)

    def test_fetch_de_base_se_difiere_y_no_consume_vistas(self):
        from git_ops import FalloGit
        self.contexto.config['recuperar_main'] = True
        with patch.object(self.contexto.git, 'traer', side_effect=FalloGit('operacion-git-fallida')) as traer:
            _, salida = self.contexto.tick(100)
            self.contexto.tick(219)
            self.assertEqual(salida['recuperacion_main']['origen'], 'base')
            self.assertEqual(traer.call_count, 1)
            self.assertEqual(self.estado().trenes, ())
        self.contexto.tick(220)
        with self.ledger() as ledger:
            self.assertIsNone(ledger.recuperacion_main(activo.REPO))

    def test_armado_no_confunde_fetch_de_base_con_el_del_head(self):
        from git_ops import FalloGit, GitTren
        self.contexto.config['recuperar_main'] = True
        self.contexto.observador.almacen = GitTren(str(self.origen), config=self.contexto.config)
        git = self.contexto.git
        original = git.traer

        def traer(ref):
            if ref == self.B:
                return original(ref)
            raise FalloGit('head-no-disponible')

        with patch.object(git, 'traer', side_effect=FalloGit('lectura-remota-fallida')) as fetch:
            _, salida = self.contexto.tick(100)
            self.contexto.tick(219)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(salida['recuperacion_main']['origen'], 'armado')
        with patch.object(git, 'traer', side_effect=traer):
            _, salida = self.contexto.tick(220)
            self.assertNotIn('recuperacion_main', salida)
            self.assertTrue(any(f['estado'] == 'fallido' for f in salida['outbox']))

    def test_remoto_relativo_ignora_configuracion_del_directorio(self):
        import os
        from git_ops import GitTren
        self.comando(self.fuente, 'config', 'url./no-existe.insteadOf', str(self.origen))
        anterior = os.getcwd()
        try:
            os.chdir(self.fuente)
            for ruta in (str(self.origen), '../origen.git', self.origen.as_uri()):
                self.assertEqual(GitTren(ruta).leer_ref('refs/heads/main'), self.B)
        finally:
            os.chdir(anterior)

    def test_anterior_ambiguo_bloquea_incluso_otra_clave_preparada(self):
        self.hasta_fase(Certificado)
        (self.raiz / 'rechazar-push').write_text('rechazo')
        self.contexto.tick(2000)

        def caer(punto, efecto):
            if punto == 'antes-ejecutar' and efecto.tipo == 'promover':
                raise SystemExit()

        with self.assertRaises(SystemExit):
            self.contexto.tick(2120, caer)
        with self.ledger() as ledger:
            marcas_envio.como_historico(ledger, activo.REPO)
        (self.raiz / 'rechazar-push').rename(self.raiz / 'aceptar')
        C = self.estado().trenes[0].fase.certificado.C
        no_llegado(self, C, lambda: self.contexto.tick(2240))
        self.assertEqual(self.remoto(), self.B)
        return C

    def test_vigencia_antecedente_aterrizado(self):
        C = self.test_anterior_ambiguo_bloquea_incluso_otra_clave_preparada()
        self.comando(self.fuente, 'fetch', str(self.origen), C)
        self.push(C, 'refs/heads/main')
        with self.ledger() as ledger:
            llave = marcas_envio.promovidas(ledger, activo.REPO)[-1]
        # Q: el antecedente aterrizaba y cancelaba la clave preparada. Bajo O el
        # emisor previo ya se acreditó terminado y el tren quedó en REARMAR; que
        # C llegue después por otro escritor no reabre el tren ni provoca otro
        # envío, y la clave preparada no se confirma.
        for hora in (2360, 2480, 2600):
            self.contexto.tick(hora)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR'))
        self.assertEqual(self.remoto(), C)
        self.assertFalse(any(p.endswith(':refs/heads/main') for p in self.lineas('pushes.log')))
        comprobar_ack(self, llave, 0)
        with self.ledger() as ledger:
            self.assertNotEqual(ledger.db.execute("SELECT estado FROM outbox WHERE clave=?",
                                                  (llave,)).fetchone()[0], "completo")

    def bare_de_la_admision(self, recuperar):
        """FB-01: bare creado y usado sólo por la admisión de N (preparar y traer
        base y head); el primer tick del head lo abre y las entradas se arman."""
        from git_ops import GitTren
        c = self.contexto
        n = GitTren(c.config['remoto'])  # sin config: el preparar y el traer de N
        n.preparar()
        self.assertEqual(n.traer(self.B), self.B)
        pr, head = self.miembros[0]
        self.assertEqual(n.traer('refs/pull/{}/head'.format(pr)), head)
        self.assertEqual(n.ruta, c.git.ruta)
        self.assertFalse((n.ruta / 'pao-tren').exists())
        c.config['recuperar_main'] = recuperar
        _, salida = c.tick(100)
        self.assertNotIn('recuperacion_main', salida)
        self.hasta_fase(activo.Armado)
        with self.ledger() as ledger:
            self.assertIsNone(ledger.recuperacion_main(activo.REPO))
        self.assertEqual((n.ruta / 'pao-tren').exists(), recuperar)

    def test_bare_de_la_admision_de_n_sin_recuperar(self):
        self.bare_de_la_admision(False)

    def test_bare_de_la_admision_de_n_con_recuperar(self):
        self.bare_de_la_admision(True)

    def test_historico_iniciado_sin_marca_ni_ack(self):
        self.hasta_fase(Certificado)

        def caer(punto, efecto):
            if punto == 'antes-ejecutar' and efecto.tipo == 'promover':
                raise SystemExit()

        with self.assertRaises(SystemExit):
            self.contexto.tick(2000, caer)
        with self.ledger() as ledger:
            marcas_envio.como_historico(ledger, activo.REPO)
        C = self.estado().trenes[0].fase.certificado.C
        for hora in (2001, 2121, 2361):
            no_llegado(self, C, lambda: self.contexto.tick(hora))
        self.assertEqual(self.remoto(), self.B)
        self.assertFalse(any(p.endswith(':refs/heads/main') for p in self.lineas('pushes.log')))

    def test_sin_efecto_no_acredita_aterrizaje(self):
        C = self.hasta_fase(activo.Promoviendo).trenes[0].fase.certificado.C
        with self.ledger() as ledger:
            ledger.db.execute("DELETE FROM outbox WHERE clave IN (SELECT clave FROM effects "
                              "WHERE json_extract(payload,'$.tipo')='promover')")
        self.contexto.tick(2200)
        # K1: sin fila del efecto, la lectura de main acredita la llegada sin reenviar.
        aterrizado_por_main(self, C)

    def test_caida_despues_de_ack_recuperado_no_duplica_resultado(self):
        self.hasta_fase(Certificado)

        def caer(antes):
            def frontera(punto, efecto):
                if punto == antes and efecto.tipo == 'promover':
                    raise SystemExit()
            return frontera

        for hora, punto in ((2000, 'antes-registrar'), (2120, 'resultado-guardado')):
            with self.assertRaises(SystemExit):
                self.contexto.tick(hora, caer(punto))
        for hora in (2240, 2360):
            self.contexto.tick(hora)
        with self.ledger() as ledger:
            llave, = marcas_envio.promovidas(ledger, activo.REPO)
            for tipo, campo in (('efecto-resultado', 'clave'), ('operativo', 'consumido')):
                filas = ledger.db.execute("SELECT payload FROM events WHERE tipo=?", (tipo,))
                self.assertEqual(sum(json.loads(f[0]).get(campo) == llave for f in filas), 1)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))

    def test_rechazo_y_lectura_perdida_no_reutilizan_la_clave(self):
        from git_ops import FalloGit
        self.hasta_fase(Certificado)
        self.contexto.config['recuperar_main'] = True
        git = self.contexto.git
        original = git.leer_ref
        hook = self.origen / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\ncat >> rechazos.log\nexit 1\n')
        hook.chmod(0o755)
        marcas = []

        def frontera(punto, efecto):
            if punto == 'envio-guardado':
                marcas.append(efecto.clave)

        def leer(ref):
            if marcas and ref == 'refs/heads/main':
                raise FalloGit('lectura-remota-fallida')
            return original(ref)

        with patch.object(git, 'leer_ref', side_effect=leer):
            self.contexto.tick(2000, frontera)
            self.contexto.tick(2119, frontera)
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.ultimo(ledger, activo.REPO), 'rechazado')
        for hora in range(2120, 3320, 120):
            self.contexto.tick(hora, frontera)
        self.assertEqual(len(marcas), 3)
        self.assertEqual(len(set(marcas)), 3)
        self.assertEqual(len((self.origen / 'rechazos.log').read_text().splitlines()), 3)
        self.assertEqual(self.estado().pausa, Pausa('promocion-rechazada'))

    def test_referencia_ajena_inexistente_no_acredita_divergencia(self):
        from dominio import EscritorExterno
        cert = self.hasta_fase(Certificado).trenes[0].fase
        self.contexto.config['recuperar_main'] = True
        with patch.object(self.contexto.git, 'reconciliar',
                          return_value=EscritorExterno(cert.B, cert.C, 'a' * 40)):
            _, salida = self.contexto.tick(2000)
            self.contexto.tick(2119)
        self.assertEqual(salida['recuperacion_main']['causa'], 'ascendencia-incierta')
        self.assertIsInstance(self.estado().trenes[0].fase, activo.Promoviendo)
        self.assertEqual(self.remoto(), cert.B)

    def test_api_ausente_e_invalida_requieren_intervencion(self):
        obs = self.contexto.observador
        obs.config['recuperar_main'] = True
        for rama, causa in (({}, 'api-main-ausente'), ({'object': {'sha': 'x'}}, 'api-main-invalido')):
            with patch.object(obs, 'api', return_value=rama) as api:
                _, salida = self.contexto.tick(1000)
                self.contexto.tick(1100)
                self.assertEqual(api.call_count, 1)
                self.assertEqual(salida['recuperacion_main']['causa'], causa)
                self.assertTrue(salida['recuperacion_main']['retenida'])
            args = activo.cli.parser().parse_args(['releer-main', '--repo', activo.REPO])
            self.assertEqual(activo.cli.ejecutar(args, ahora=1000)[0], 0)

    def test_fallo_generico_de_receive_pack_no_acredita_rechazo(self):
        self.hasta_fase(Certificado)
        transporte = self.contexto.git.ejecutar
        errores = []

        def cortar(argv, **kwargs):
            if 'push' not in argv or not argv[-1].endswith(':refs/heads/main'):
                return transporte(argv, **kwargs)
            posicion = argv.index('push') + 1
            resultado = transporte(argv[:posicion] + ['--receive-pack=false'] + argv[posicion:],
                                   **kwargs)
            errores.append(resultado.returncode)
            return resultado

        with patch.object(self.contexto.git, 'ejecutar', side_effect=cortar):
            for ahora in range(3000, 3005):
                self.contexto.tick(ahora)
        self.assertEqual(errores, [128])
        self.assertEqual(self.remoto(), self.B)
        self.assertEqual(self.estado().trenes[0].fase.intentos, 1)

    def test_bare_ocupado_no_interfiere_con_lectura_ni_se_reinicializa(self):
        from git_ops import FalloGit, GitTren
        ruta = self.raiz / 'ocupado'
        ruta.mkdir()
        (ruta / 'config').write_text('ajeno')
        git = GitTren(str(self.origen), ruta, config={'recuperar_main': True})
        self.assertEqual(git.leer_ref('refs/heads/main'), self.B)
        with self.assertRaisesRegex(FalloGit, 'almacen-ocupado'):
            git.preparar()
        self.assertEqual(list(ruta.iterdir()), [ruta / 'config'])
        self.assertEqual((ruta / 'config').read_text(), 'ajeno')

    def test_dos_ejecutores_y_muerte_tras_commit_del_aterrizaje(self):
        self.comando(self.origen, 'config', 'core.logAllRefUpdates', 'true')
        cert = self.hasta_fase(Certificado).trenes[0].fase
        codigo = """
import os
from test_activo import Contexto, Ledger, REPO, Terminal
c = Contexto(sys.argv[3])
def frontera(punto, efecto):
    if punto == 'paso-guardado':
        ledger = Ledger()
        fase = ledger.estado(REPO).trenes[0].fase
        ledger.close()
        if fase == Terminal('ATERRIZADO'):
            os._exit(77)
c.tick(2000, frontera)
"""
        with self.hijo(codigo) as uno, self.hijo(codigo) as dos:
            errores = [hijo.communicate(timeout=45)[1] for hijo in (uno, dos)]
            self.assertEqual(sorted([uno.returncode, dos.returncode]), [0, 77], errores)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
        for instante in (2120, 2240):
            self.contexto.tick(instante)
        self.assertEqual(self.comando(self.origen, 'reflog', 'show', '--format=%H', 'main'), cert.C)
        self.assertEqual(len([p for p in self.lineas('pushes.log') if p.endswith(':refs/heads/main')]), 1)
        self.assertEqual(len([p for p in self.lineas('posts.log') if '"state": "success"' in p]), 3)
        print('2 ejecutores, muerte tras commit, 1 push, 1 actualización, 3 avisos')

    def test_ack_de_otro_intento_no_acredita(self):
        C = self.hasta_fase(activo.Promoviendo).trenes[0].fase.certificado.C
        with self.ledger() as ledger:
            fila = ledger.outbox(activo.REPO)[0]
            resultado = json.loads(fila['resultado'])
            resultado['observacion']['intento_promocion'] += 1
            ledger.db.execute('UPDATE effect_results SET payload=? WHERE clave=?',
                              (json.dumps(resultado), fila['clave']))
        self.contexto.tick(3000)
        # K1: el intento del ACK no acredita nada; lo acredita la lectura de main.
        aterrizado_por_main(self, C)

    def test_r1_caida_en_commit_resuelve_recuperacion(self):
        from git_ops import FalloGit
        c = self.contexto
        c.config['recuperar_main'] = True
        cert = self.hasta_fase(Certificado).trenes[0].fase
        leer = c.git.leer_ref

        def perdido(ref):
            if ref == 'refs/heads/main' and self.remoto() == cert.C:
                raise FalloGit('lectura-remota-fallida')
            return leer(ref)

        def morir(punto, efecto):
            if punto == 'paso-guardado':
                raise SystemExit

        with patch.object(c.git, 'leer_ref', perdido):
            self.assertEqual(c.tick(2000)[1]['recuperacion_main']['proxima'], 2120)
        with self.assertRaises(SystemExit):
            c.tick(2120, morir)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
        for hora in (2121, 2360, 2840, 4000):
            self.assertIsNone(c.tick(hora)[1].get('recuperacion_main'))
        with self.ledger() as ledger:
            self.assertFalse(ledger.outbox(activo.REPO))
            llave, = marcas_envio.promovidas(ledger, activo.REPO)
        # K1: la llegada la acreditó main; el ACK de esa clave no se consume dos veces.
        aterrizado_por_main(self, cert.C)
        avisos = [json.loads(p)['endpoint'] for p in self.lineas('posts.log') if '"state": "success"' in p]
        self.assertEqual(len(avisos), len(self.miembros))

    def test_r1_historico_consumido_aterriza_una_vez(self):
        self.contexto.config['recuperar_main'] = True
        cert = self.hasta_fase(Certificado).trenes[0].fase
        (self.raiz / 'rechazar-push').touch()
        self.contexto.tick(2000)
        (self.raiz / 'apto-1.json').write_text('{}')
        self.contexto.tick(2001)
        self.assertTrue(self.estado().trenes[0].fase.reintento_pendiente)
        with self.ledger() as ledger:
            llave = marcas_envio.promovidas(ledger, activo.REPO)[0]
            marcas_envio.como_historico(ledger, activo.REPO)
        self.comando(self.fuente, 'fetch', str(self.origen), cert.C)
        self.push(cert.C, 'refs/heads/main')
        envios = sum(p.endswith(':refs/heads/main') for p in self.lineas('pushes.log'))
        self.contexto.tick(2121)
        self.contexto.tick(2241)
        # C1 (opción A): con la pausa del rechazo el tick no concilia main.
        tren = self.estado().trenes[0]
        self.assertIsNotNone(self.estado().pausa)
        self.assertTrue(tren.fase.reintento_pendiente)
        # Un abortar tardío lee main antes de decidir y aterriza (diseno.md, C1).
        self.assertEqual(self.cli('juicio', '--decision', 'abortar', '--tren', tren.id,
                                  '--motivo', 'confirmado')[0], 0)
        self.contexto.tick(2361)
        self.contexto.tick(2481)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(sum(p.endswith(':refs/heads/main') for p in self.lineas('pushes.log')), envios)
        with self.ledger() as ledger:
            eventos = ledger.db.execute("SELECT instante, payload FROM events WHERE tipo='operativo'")
            self.assertEqual([h for h, p in eventos if json.loads(p).get('consumido') == llave], [2001])

    def test_r1_vigia_respeta_cuota(self):
        from dominio import EsperandoCI
        from ledger import directorio_estado
        from observador import LimiteGitHub
        from unittest.mock import Mock
        from vigia import vigilar
        c = self.contexto
        c.config['recuperar_main'] = True
        self.hasta_fase(EsperandoCI)
        (directorio_estado() / 'config.json').write_text(json.dumps({'repos': {activo.REPO: c.config}}))
        with patch.object(c.observador, 'api', side_effect=LimiteGitHub('core', 6000)):
            with self.assertRaises(LimiteGitHub):
                c.tick(2000)
        gh = Mock(wraps=c.gh)
        with patch('time.time', return_value=2020):
            vigilar(activo.REPO, activo.cli.estado_para_espera, ejecutar_gh=gh,
                    launchctl=Mock(return_value=Mock(returncode=0, stdout='state = running')))
            gh.assert_not_called()
            self.assertIsNotNone(activo.cli.estado_para_espera('example/otro'))
        with patch('time.time', return_value=6000):
            self.assertIsNotNone(activo.cli.estado_para_espera(activo.REPO))


def caduca_como_main(prueba, hora, envios):
    """FA-04: apagada la opción, como main, el PR fusionado de la promoción
    pausada caduca con aviso y nada se envía a main."""
    with patch.object(prueba, 'sin_rojo'):
        for prueba.hora_tick in (hora, hora + 120):
            prueba.tick()
    avisos = [p['payload']['body'] for p in prueba.posts('/comments')]
    prueba.assertTrue(avisos)
    prueba.assertTrue(all('caducó: pr-no-abierto' in a for a in avisos), avisos)
    prueba.assertEqual(prueba.pushes_main(), envios)


class GanchoTests(ContextoR1):
    def retener_otro(self):
        self.ventana_real()
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(self.estado(), relegaciones_sin_atribucion=((2, 2),)), (), 4000)

    def juicio_local(self, aplazado=False):
        self.hora_tick = 5002
        self.tick()
        pausa = self.estado().pausa
        self.assertEqual(self.cli('juicio', '--decision', 'reanudar', '--pr', '2',
                                  '--motivo', 'prueba', ahora=5003)[0], 0)
        for self.hora_tick in ((5004,) if aplazado else (5004, 5120)):
            self.tick()
            self.assertFalse(self.estado().relegaciones_sin_atribucion)
            self.assertEqual(self.estado().pausa, pausa)

    def test_r3_manual_con_espera(self):
        from observador import GitHubGit
        self.config['recuperar_main'] = True
        self.retener_otro()
        self.preparar()
        with patch.object(GitHubGit, 'api', side_effect=OSError()):
            espera = self.tick()['recuperacion_main']
        self.assertEqual(self.cli('pausa', '--motivo', 'prueba', ahora=5001)[0], 0)
        with patch.object(GitHubGit, 'api', side_effect=AssertionError('red')):
            self.juicio_local()
            self.assertEqual(self.cli('pausa', '--levantar', '--motivo', 'listo', ahora=5121)[0], 0)
            self.hora_tick = 5122
            self.assertEqual(self.tick()['recuperacion_main'], espera)
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.pushes_main(), 0)

    def test_r3_manual_con_cuota_y_cancelacion(self):
        from observador import GitHubGit, LimiteGitHub
        self.config['recuperar_main'] = True
        self.retener_otro()
        self.preparar()
        self.tick()
        with patch.object(GitHubGit, 'api', side_effect=LimiteGitHub('core', 6000)):
            with self.assertRaises(LimiteGitHub):
                self.tick()
        self.assertEqual(self.cli('pausa', '--motivo', 'prueba', ahora=5001)[0], 0)
        with patch.object(GitHubGit, 'api', side_effect=AssertionError('red')):
            self.juicio_local(aplazado=True)
            self.assertEqual(self.cli('pausa', '--levantar', '--motivo', 'listo', ahora=5005)[0], 0)
            self.hora_tick = 5006
            espera = self.tick()['recuperacion_main']
            self.assertEqual((espera['relecturas'], espera['proxima']), (0, 6000))
        self.assertIsNone(self.estado().pausa)
        self.assertTrue(self.diario()[0][0]['cancelacion_requerida'])
        self.assertFalse(self.llamadas('cancelar'))
        self.assertEqual(self.pushes_main(), 0)

    def gancho_historico(self, activar, compactar=False, decision='reanudar'):
        self.config['recuperar_main'] = activar
        self.retener_otro()
        self.pausar_con_cancelacion_fallida()
        tren = self.estado().trenes[0]
        self.assertEqual(self.estado().pausa.detalle, 'pre-aterrizaje:gancho-pausar')
        with self.ledger() as ledger:
            llave = marcas_envio.promovidas(ledger, activo.REPO)[0]
            marcas_envio.como_historico(ledger, activo.REPO)
        self.comando(self.fuente, 'fetch', str(self.origen), tren.fase.certificado.C)
        self.push(tren.fase.certificado.C, 'refs/heads/main')
        self.juicio_local()
        # C1 (opción A): la pausa congela el tren. La llegada de C se reconoce
        # en el juicio sobre el tren, no en el tick pausado.
        self.assertEqual(self.estado().trenes[0].fase, tren.fase)
        if compactar:
            with self.ledger() as ledger:
                origen = ledger.origen_pausa(activo.REPO)
            for hora in (5240, 92000, 180000):
                self.hora_tick = hora
                self.tick()
                with self.ledger() as ledger:
                    foto = ledger.estado(activo.REPO, operativo=True)
                    self.assertEqual(foto.trenes[0].id, tren.id)
                    self.assertEqual(ledger.origen_pausa(activo.REPO, foto), origen)
                    self.assertEqual(foto.trenes[0].fase, tren.fase)
        # Un abortar tardío lee main antes de decidir y aterriza (diseno.md, C1).
        self.assertEqual(self.cli('juicio', '--decision', decision, '--tren', tren.id,
                                  '--motivo', 'confirmado')[0], 0)
        for self.hora_tick in ((180120, 180240) if compactar else (5240, 5360)):
            self.tick()
            self.assertIsNone(self.estado().pausa)
            with self.ledger() as ledger:
                historia = ledger.estado(activo.REPO, operativo=True, historia=True)
                self.assertEqual(historia.trenes[0].fase, Terminal('ATERRIZADO'))
        if compactar:
            # El tren aterriza tras el juicio; la compactación siguiente lo retira.
            # Se compacta sin tick: un tick 92000 s después vencería el plazo
            # de progreso del lote siguiente, ajeno a esta prueba.
            with self.ledger() as ledger:
                ledger.renovar_tick(ledger.estado(activo.REPO, historia=True), 272000)
            self.assertNotIn(tren.id, {t.id for t in self.estado().trenes})
        self.assertEqual(self.pushes_main(), 0)
        comprobar_ack(self, llave)
        avisos = [json.loads(p)['endpoint'] for p in self.lineas('posts.log') if '"state": "success"' in p]
        self.assertEqual(len(avisos), len(tren.recibos))
        self.assertEqual(len(set(avisos)), len(avisos))

    def test_vigencia_apertura_antigua(self):
        from preaterrizaje import Previo
        self.pausar_con_cancelacion_fallida()
        registro = self.diario()[0][0]
        with self.ledger() as ledger:
            previo = Previo(ledger, self.contexto.git, self.config, lambda *args: None)
            nueva = dict(registro, apertura='otra-apertura', cancelacion_requerida=False)
            ledger.db.execute('UPDATE pre_aterrizajes SET payload=?', (json.dumps(nueva),))
            self.assertFalse(previo.cancelar(registro))
            self.assertEqual(previo.pendientes(activo.REPO), [nueva])

    def test_vigencia_compactacion(self):
        self.gancho_historico(True, compactar=True, decision='abortar')

    def test_vigencia_ci_historico(self):
        self.config['recuperar_main'] = True  # C1 rige sólo con la opción (FA-04).
        self.retener_otro()
        self.pausar_con_cancelacion_fallida()
        tren = self.estado().trenes[0]
        pausa = Pausa('infraestructura', detalle='pre-aterrizaje:ci-sin-resultado')
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(self.estado(), pausa=pausa), (), 5001)
            llave = marcas_envio.promovidas(ledger, activo.REPO)[0]
            marcas_envio.como_historico(ledger, activo.REPO)
        self.comando(self.fuente, 'fetch', str(self.origen), tren.fase.certificado.C)
        self.push(tren.fase.certificado.C, 'refs/heads/main')
        self.assertEqual(self.cli('juicio', '--decision', 'reanudar', '--pr', '2',
                                  '--motivo', 'prueba', ahora=5003)[0], 0)
        self.hora_tick = 5120
        self.tick()
        # C1 (opción A): el juicio de otro PR no levanta la pausa ni concilia.
        self.assertEqual(self.estado().trenes[0].fase, tren.fase)
        self.assertEqual(self.estado().pausa, pausa)
        self.assertFalse(self.estado().relegaciones_sin_atribucion)
        self.assertEqual(self.cli('juicio', '--decision', 'reanudar', '--tren', tren.id,
                                  '--motivo', 'confirmado', ahora=5121)[0], 0)
        for self.hora_tick in (5240, 5360):
            self.tick()
            self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
            self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.pushes_main(), 0)
        comprobar_ack(self, llave)
        avisos = [json.loads(p)['endpoint'] for p in self.lineas('posts.log') if '"state": "success"' in p]
        self.assertEqual(len(avisos), len(tren.recibos))

    def test_r3_gancho_historico(self):
        self.gancho_historico(False)

    def test_r3_gancho_historico_activo(self):
        self.gancho_historico(True, decision='abortar')

    def intento_incierto(self, orden):
        self.preparar()
        self.modo('seguir')
        ejecutar = self.contexto.git.ejecutar
        intentos = []

        def perder(argv, **kwargs):
            if 'push' in argv and argv[-1].endswith(':refs/heads/main'):
                intentos.append(argv)
                raise subprocess.TimeoutExpired(argv, 120)
            return ejecutar(argv, **kwargs)

        with patch.object(self.contexto.git, 'ejecutar', side_effect=perder):
            self.tick()
            self.config.pop('pre_aterrizaje')
            with self.ledger() as ledger:
                pausa = Pausa('promocion-rechazada')
                ledger.guardar_paso(replace(self.estado(), pausa=pausa), (), self.hora_tick)
            self.juicio(orden)
            for _ in range(3):
                self.tick()
            self.assertEqual(len(intentos), 1)
            self.assertEqual(self.remoto(), self.B)
            self.assertFalse(self.llamadas('cancelar'))
            self.assertEqual(self.diario()[0][1], 1)
            self.assertEqual(self.cli('estado', '--juicio')[1]['juicio']['decisiones'][0]
                             ['estado'], 'pendiente')

    def agotar(self, orden, externo):
        self.config['recuperar_main'] = True
        self.intento_incierto(orden)
        for hora in (5120, 5360, 5840, 7000):
            self.hora_tick = hora
            salida = self.tick()
        self.assertTrue(salida['recuperacion_main']['retenida'])
        cert = self.estado().trenes[0].fase.certificado
        self.comando(self.fuente, 'fetch', str(self.origen), cert.C)
        punta = self.commit({'otro': 'externo'}, (self.B,)) if externo else cert.C
        self.push(punta, 'refs/heads/main')
        self.assertEqual(self.cli('releer-main', ahora=7100)[0], 0)
        self.hora_tick = 7200
        salida = self.tick()
        if externo:
            # K2: main avanzó sin C y el transporte del intento es incierto. N lo
            # clasifica Incierto('ascendencia-incierta'): ni envía ni rearma.
            self.assertIsInstance(self.estado().trenes[0].fase, activo.Promoviendo)
            self.assertEqual(salida['recuperacion_main']['causa'], 'ascendencia-incierta')
            self.assertEqual(self.remoto(), punta)
            self.assertEqual(self.pushes_main(), 0)
            return
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
        self.assertEqual(len(self.llamadas('cancelar')), int(externo))
        self.assertEqual(self.diario()[0][1], 0)
        self.assertNotEqual(self.cli('estado', '--juicio')[1]['juicio']['decisiones'][0]
                            ['estado'], 'pendiente')

    def test_agotar_con_aborto_y_aterrizaje(self):
        self.agotar('abortar', False)

    def test_agotar_con_reanudacion_y_avance(self):
        self.agotar('reanudar', True)

    def test_limpieza_incierta_espera_incluso_con_aborto(self):
        from dominio import Incierto
        self.pausar_con_cancelacion_fallida()
        self.config['recuperar_main'] = True
        self.juicio('abortar')
        cert = self.estado().trenes[0].fase.certificado
        with patch.object(self.contexto.git, 'reconciliar',
                          return_value=Incierto(cert.B, cert.C, 'lectura-remota-fallida')) as leer:
            for hora in (5000, 5001, 5119, 5120, 5359, 5360, 5839, 5840, 7000):
                self.hora_tick = hora
                salida = self.tick()
            self.assertEqual(leer.call_count, 4)
            self.assertEqual(salida['recuperacion_main']['origen'], 'limpieza')
            self.assertTrue(salida['recuperacion_main']['retenida'])
        self.assertEqual(self.diario()[0][1], 1)
        self.assertEqual(self.pushes_main(), 0)

    def test_abortar_no_cancela_preparacion_con_main_en_base(self):
        self.intento_incierto('abortar')

    def test_reanudar_no_emite_otro_intento_con_main_en_base(self):
        self.intento_incierto('reanudar')

    def juicio_ajeno(self, activar):
        self.config['recuperar_main'] = activar
        self.ventana_real()
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(self.estado(), relegaciones_sin_atribucion=((2, 2),)), (), 4000)
        self.preparar()
        self.modo('seguir')
        self.tick()
        self.assertEqual(self.cli('pausa', '--motivo', 'mantenimiento', ahora=5001)[0], 0)
        self.hora_tick = 5002
        self.tick()
        pausa = self.estado().pausa
        self.assertEqual(pausa.hasta, 12202)
        self.assertEqual(self.cli('juicio', '--decision', 'reanudar', '--pr', '2',
                                  '--motivo', 'prueba', ahora=5003)[0], 0)
        fase = self.estado().trenes[0].fase
        for hora in (5004, *range(8700, 10500, 120)):
            self.hora_tick = hora
            self.tick()
            # C1 (opción A): la pausa sigue idéntica, sin otro envío ni lote siguiente.
            self.assertEqual(self.pushes_main(), 1)
            self.assertEqual(self.estado().pausa, pausa)
            self.assertEqual([t.fase for t in self.estado().trenes], [fase])
        self.assertFalse(self.estado().relegaciones_sin_atribucion)
        # Al vencer la pausa manual, la salida reconoce la llegada sin reenviar.
        for self.hora_tick in (pausa.hasta + 1, pausa.hasta + 121):
            self.tick()
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.pushes_main(), 1)

    def test_d3_omitido_tras_dos_rechazos_aterriza_al_reanudar(self):
        """D3: un envío omitido antes del CAS pausa; la reanudación autoriza el intento siguiente."""
        self.config['recuperar_main'] = True
        self.preparar()
        self.modo('seguir')
        (self.raiz / 'rechazar-push').touch()
        self.hasta(lambda: self.rechazos() == 2)
        (self.raiz / 'rechazar-push').unlink()
        vencido = []

        def frontera(punto, efecto):
            # La espera del gancho vence antes de abrir el envío (p. ej. esperando el escritor).
            if punto == 'antes-envio' and not vencido:
                vencido.append(efecto)
                self.ahora += 100000

        for _ in range(10):
            self.tick(frontera)
            if self.estado().pausa is not None:
                break
        self.assertEqual(self.estado().pausa.detalle, 'pre-aterrizaje:gancho-espera-vencida')
        self.assertEqual(self.pushes_main(), 0)
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.estados(ledger, activo.REPO), ['rechazado', 'rechazado', 'omitido'])
        self.juicio('reanudar')
        cert = self.estado().trenes[0].fase.certificado
        self.hasta(lambda: self.estado().pausa is not None or
                   self.estado().trenes[0].fase == Terminal('ATERRIZADO'))
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.pushes_main(), 1)
        self.assertEqual(self.remoto(), cert.C)
        # El intento 3 queda omitido y el 4, autorizado por la reanudación, aterriza.
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.estados(ledger, activo.REPO),
                             ['rechazado', 'rechazado', 'omitido', 'aceptado'])

    def rechazos(self):
        with self.ledger() as ledger:
            return marcas_envio.estados(ledger, activo.REPO).count('rechazado')

    def omitir_y_reanudar(self):
        """El gancho vence justo antes de abrir el envío: el intento queda omitido."""
        vencido = []

        def frontera(punto, efecto):
            if punto == 'antes-envio' and not vencido:
                vencido.append(efecto)
                self.ahora += 100000

        for _ in range(10):
            self.tick(frontera)
            if self.estado().pausa is not None:
                break
        self.assertEqual(self.estado().pausa.detalle, 'pre-aterrizaje:gancho-espera-vencida')
        self.juicio('reanudar')

    def conteo(self, recuperar, omitidos):
        self.config['recuperar_main'] = recuperar
        self.preparar()
        self.modo('seguir')
        (self.raiz / 'rechazar-push').touch()
        self.hasta(lambda: self.rechazos() == 1)
        for _ in range(omitidos):
            self.omitir_y_reanudar()
        self.hasta(lambda: self.rechazos() == 2 or self.estado().pausa is not None)

    def estados_envio(self):
        with self.ledger() as ledger:
            return marcas_envio.estados(ledger, activo.REPO)

    def test_d3_rechazo_omitido_rechazo_aterriza_con_recuperar(self):
        """D3: con recuperar_main el omitido no agota el límite; el tercer envío aterriza."""
        self.conteo(True, 1)
        self.assertIsNone(self.estado().pausa)
        (self.raiz / 'rechazar-push').unlink()
        cert = self.estado().trenes[0].fase.certificado
        self.hasta(lambda: self.estado().pausa is not None or
                   self.estado().trenes[0].fase == Terminal('ATERRIZADO'))
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.remoto(), cert.C)
        self.assertEqual(self.estados_envio(), ['rechazado', 'omitido', 'rechazado', 'aceptado'])

    def test_d3_rechazo_omitido_rechazo_cuenta_intentos_sin_recuperar(self):
        """Apagada, como N: el intento omitido cuenta y el tercero agota el límite."""
        self.conteo(False, 1)
        for _ in range(3):
            if self.estado().pausa is not None:
                break
            self.tick()
        self.assertEqual(self.estado().pausa, Pausa('promocion-rechazada'))
        self.assertEqual(self.estado().trenes[0].fase.intentos, 3)
        self.assertEqual(self.estados_envio(), ['rechazado', 'omitido', 'rechazado'])
        self.assertEqual(self.remoto(), self.B)

    def test_conteo_de_n_con_dos_omitidos_sin_recuperar(self):
        """Apagada, como N: rechazo, dos omitidos y rechazo pausan sin un quinto envío."""
        self.conteo(False, 2)
        for _ in range(3):
            if self.estado().pausa is not None:
                break
            self.tick()
        self.assertEqual(self.estado().pausa, Pausa('promocion-rechazada'))
        self.assertEqual(self.estado().trenes[0].fase.intentos, 4)
        self.assertEqual(self.estados_envio(), ['rechazado', 'omitido', 'omitido', 'rechazado'])
        self.assertEqual(self.remoto(), self.B)

    def test_r1_juicio_ajeno(self):
        self.juicio_ajeno(False)

    def test_r1_juicio_ajeno_activa(self):
        self.juicio_ajeno(True)

    def llegada_tras_rechazos(self, activar):
        self.ventana_real()
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(self.estado(), relegaciones_sin_atribucion=((2, 2),)), (), 4000)
        self.preparar()
        self.modo('seguir')
        (self.raiz / 'rechazar-push').touch()
        self.hasta(lambda: self.estado().pausa is not None)
        self.assertEqual(self.estado().pausa.motivo, 'promocion-rechazada')
        fase = self.estado().trenes[0].fase
        self.assertEqual(fase.intentos, 3)
        with self.ledger() as ledger:
            marcas_envio.como_historico(ledger, activo.REPO)  # ACK consumido anterior a las marcas.
        self.config['recuperar_main'] = activar
        self.comando(self.fuente, 'fetch', str(self.origen), fase.certificado.C)
        self.push(fase.certificado.C, 'refs/heads/main')
        self.assertEqual(self.cli('juicio', '--decision', 'reanudar', '--pr', '2',
                                  '--motivo', 'prueba', ahora=5001)[0], 0)
        envios = self.pushes_main()
        pausa = self.estado().pausa
        if not activar:
            caduca_como_main(self, 5002, envios)
            return
        for hora in (5002, 5122):
            self.hora_tick = hora
            self.tick()
            # C1 (opción A): la pausa congela; la llegada no se concilia aún.
            estado = self.estado()
            self.assertEqual(estado.trenes[0].fase, fase)
            self.assertEqual(estado.pausa, pausa)
            self.assertEqual(self.pushes_main(), envios)
        tren = self.estado().trenes[0]
        self.assertEqual(self.cli('juicio', '--decision', 'reanudar', '--tren', tren.id,
                                  '--motivo', 'confirmado', ahora=5123)[0], 0)
        for hora in (5242, 5362):
            self.hora_tick = hora
            self.tick()
            estado = self.estado()
            self.assertEqual(estado.trenes[0].fase, Terminal('ATERRIZADO'))
            self.assertFalse(estado.relegaciones_sin_atribucion)
            self.assertIsNone(estado.pausa)
            self.assertEqual(self.pushes_main(), envios)

    def test_r2_llegada_tras_rechazos(self):
        self.llegada_tras_rechazos(False)

    def test_r2_llegada_tras_rechazos_activa(self):
        self.llegada_tras_rechazos(True)

    def contencion(self, activar):
        import sqlite3
        import threading
        from ledger import directorio_estado
        from test_u18 import AHORA
        self.config['recuperar_main'] = activar
        self.ventana_real()
        self.preparar()
        self.modo('seguir')
        fin = AHORA + 10000
        self.ahora = fin - 0.2
        db = sqlite3.connect(directorio_estado() / 'ledger.sqlite3', check_same_thread=False)
        self.addCleanup(db.close)

        def liberar():
            self.ahora = fin + 0.2
            db.commit()

        def frontera(punto, efecto):
            if punto == 'antes-envio':
                db.execute('BEGIN IMMEDIATE')
                hilo = threading.Timer(0.4, liberar)
                hilo.start()
                self.addCleanup(hilo.join)

        self.tick(frontera)
        self.assertGreater(self.ahora, fin)
        self.assertEqual(self.pushes_main(), 0)
        self.assertEqual(self.remoto(), self.B)
        with self.ledger() as ledger:
            self.assertIn(marcas_envio.ultimo(ledger, activo.REPO), marcas_envio.SIN_ENVIO)
        self.tick()
        self.assertEqual(self.estado().pausa.detalle, 'pre-aterrizaje:ventana-vencida')

    def test_r1_contencion(self):
        self.contencion(False)

    def test_r1_contencion_activa(self):
        self.contencion(True)

    def test_r1_vence_tras_commit_de_marca(self):
        from test_u18 import AHORA
        self.ventana_real()
        self.preparar()
        self.modo('seguir')

        def vencer(punto, efecto):
            if punto == 'envio-guardado':
                self.ahora = AHORA + 10000

        self.tick(vencer)
        self.assertEqual(self.pushes_main(), 0)
        self.assertEqual(self.remoto(), self.B)
        with self.ledger() as ledger:
            self.assertIn(marcas_envio.ultimo(ledger, activo.REPO), marcas_envio.SIN_ENVIO)

    def cuota_al_cancelar(self, muerte=False):
        from git_ops import FalloGit
        from observador import GitHubGit, LimiteGitHub
        self.config['recuperar_main'] = True
        self.preparar()
        self.modo('seguir')
        ci = GitHubGit.ci_candidato
        leer = self.contexto.git.leer_ref

        agotada = False

        def cuota(obs, estado):
            nonlocal agotada
            if self.llamadas('verificar'):
                agotada = True
                raise LimiteGitHub('core', 6000)
            return ci(obs, estado)

        def roto(ref):
            if agotada:
                if muerte:
                    raise SystemExit
                raise FalloGit('lectura-remota-fallida')
            return leer(ref)

        with patch.object(GitHubGit, 'ci_candidato', cuota), patch.object(self.contexto.git, 'leer_ref', roto):
            with self.assertRaises(SystemExit if muerte else LimiteGitHub) as limite:
                self.tick()
        self.assertTrue(agotada)
        if not muerte:
            self.assertEqual(activo.cli.error_limite(limite.exception)[0], 75)
        self.assertTrue(self.diario()[0][0]['cancelacion_requerida'])
        with self.ledger() as ledger:
            registro = ledger.recuperacion_main(activo.REPO)
            self.assertIsNotNone(registro)
            if not muerte:
                self.assertEqual(registro['origen'], 'limpieza')
            self.assertEqual(registro['proxima'], 6000)
        consultas = self.lineas('github.log')
        for hora in (5120, 5999):
            codigo, salida = self.contexto.tick(hora)
            self.assertEqual(codigo, 75)
            self.assertEqual(salida['error'], 'limite-github')
            self.assertEqual(salida['recuperacion_main']['proxima'], 6000)
        self.assertEqual(self.lineas('github.log'), consultas)
        self.assertEqual(self.pushes_main(), 0)
        self.hora_tick = 6000
        self.tick()
        self.assertEqual([v['accion'] for v in self.llamadas()][:2], ['verificar', 'cancelar'])

    def test_r1_cuota_con_limpieza_incierta(self):
        self.cuota_al_cancelar()

    def test_r1_muerte_en_limpieza_con_cuota(self):
        self.cuota_al_cancelar(muerte=True)

    def test_r2_cancelacion_fallida_tras_lectura_concluyente(self):
        (self.raiz / 'cancelacion-falla').touch()
        self.cuota_al_cancelar()
        for n, hora in enumerate((6000, 6120, 6240, 6720), 1):
            if n > 1:
                self.contexto.tick(hora)
            self.assertEqual(len(self.llamadas('cancelar')), n)
            self.assertEqual(self.diario()[0][1], 1)
            self.assertTrue(self.diario()[0][0]['cancelacion_requerida'])
            self.assertEqual(self.pushes_main(), 0)
            with self.ledger() as ledger:
                self.assertIsNone(ledger.recuperacion_main(activo.REPO))
        self.arreglar_cancelacion()
        self.contexto.tick(6840)
        self.assertEqual(len(self.llamadas('cancelar')), 5)
        self.assertEqual(self.diario()[0][1], 0)

    def test_r1_pausa_levantada_conserva_cancelacion(self):
        from observador import GitHubGit
        self.config['recuperar_main'] = True
        self.preparar()
        self.tick()
        with patch.object(GitHubGit, 'api', side_effect=OSError()):
            self.assertEqual(self.tick()['recuperacion_main']['proxima'], 5120)
        for h, argv in ((5001, []), (5010, ['--levantar'])):
            self.assertEqual(self.cli('pausa', '--motivo', 'prueba', *argv, ahora=h)[0], 0)
            self.hora_tick = h + 1
            self.tick()
            self.assertFalse(self.llamadas('cancelar'))
            self.assertTrue(self.diario()[0][0].get('cancelacion_requerida'))
        self.hora_tick = 5120
        self.modo('seguir')
        self.tick()
        self.assertEqual([v['accion'] for v in self.llamadas()], ['verificar', 'cancelar', 'verificar'])

    def retirar_gancho(self, activar):
        from observador import GitHubGit
        self.config['recuperar_main'] = activar
        self.preparar()
        self.tick()
        self.config.pop('pre_aterrizaje')
        with patch.object(GitHubGit, 'api', side_effect=OSError()):
            if activar:
                self.tick()
            else:
                with self.assertRaises(ValueError):
                    self.tick()
        self.assertEqual(len(self.llamadas('cancelar')), 1)
        self.assertEqual(self.diario()[0][1], 0)

    def test_r1_retirar_gancho_sin_api(self):
        self.retirar_gancho(False)

    def test_r1_retirar_gancho_sin_api_activa(self):
        self.retirar_gancho(True)
