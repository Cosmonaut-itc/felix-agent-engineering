"""Transiciones de recuperación por el CLI activo y repositorios desechables."""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

import test_activo as activo
import marcas_envio
import test_juicio
import test_recuperacion_main as recuperacion
from dominio import (PLAZO_CI, Certificado, Motivo, Pausa, Rechazado, Retenido, Tren,
                     Terminal, clave)
from git_ops import FalloGit
from observador import GitHubGit, LimiteGitHub
from test_u18_r1 import ContextoR1


def fallo_de_armado(c, base):
    traer = c.git.traer

    def fallar(ref, **kw):
        if ref == base and not kw:
            raise FalloGit("lectura-remota-fallida")
        return traer(ref, **kw)

    c.git.traer = fallar


def sin_api(c):
    patch.object(c.observador, "api", side_effect=AssertionError("consulta antes de pausar")).start()


def sin_reenvio(c):
    ejecutar = c.git.ejecutar

    def observar(argv, **kw):
        if "push" in argv and argv[-1].endswith(":refs/heads/main"):
            raise AssertionError("segundo envío durante el aviso")
        return ejecutar(argv, **kw)

    c.git.ejecutar = observar


class SalidaTests(unittest.TestCase):
    def test_bare_sin_procedencia_pide_apartarlo_y_no_solo_releer(self):
        import vigencia
        registro = vigencia.agregar(None, 100, "almacen", "almacen-ocupado", activo.REPO)
        self.assertTrue(registro["retenida"])
        self.assertEqual(registro["salida"], "apartar el bare sin procedencia y solicitar releer-main")
        registro = vigencia.agregar(None, 100, "operador", "main-ausente", activo.REPO)
        self.assertEqual(registro["salida"], "verificar main y solicitar releer-main")


class VigenciaTests(unittest.TestCase):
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

    def caducar(self, cambio, motivo, activa):
        c = self.contexto
        c.config['recuperar_main'] = activa
        tren = self.hasta_fase(Certificado).trenes[0]
        if activa:
            with patch.object(c.git, 'leer_ref', side_effect=FalloGit('lectura-remota-fallida')):
                c.tick(2000)
        else:
            # Sin recuperar_main, N ejecuta el CAS con lease aunque falle la
            # lectura (U2). La promoción queda preparada si el tick muere antes.
            recuperacion.corte_tick(self, 2000, 'antes-ejecutar', 'promover')
        api = c.observador.api

        def leer(endpoint, *args, **kw):
            valor = api(endpoint, *args, **kw)
            if endpoint.endswith('/pulls/1'):
                valor.update(cambio)
            return valor

        (self.raiz / 'apto-2.json').write_text('{}')
        with patch.object(c.observador, 'api', leer):
            c.tick(2120)
            (self.raiz / 'pr-cerrado-3').touch()
            for hora in (2240, 9900, 50000):
                c.tick(hora)
        estado = self.estado()
        # D4: con main en B y sin envío, la caducidad cierra la promoción por
        # cerrar_barrera de N (REARMAR y aviso por recibo), sin pausa ni juicio.
        self.assertIsNone(estado.pausa)
        self.assertEqual(estado.trenes[0].fase, Terminal('REARMAR'))
        self.assertEqual(estado.entradas[0].admision, Rechazado(motivo))
        self.assertEqual(estado.entradas[2].admision, Rechazado(Motivo.CERRADO))
        self.assertEqual(self.remoto(), self.B)
        with self.ledger() as ledger:
            llave, = marcas_envio.promovidas(ledger, activo.REPO)
            self.assertIn(marcas_envio.ultimo(ledger, activo.REPO), marcas_envio.SIN_ENVIO)
            avisos = [json.loads(f[0])['datos'][0] for f in ledger.db.execute('SELECT payload FROM effects')
                      if json.loads(f[0])['tipo'] == 'avisar-caducidad']
            self.assertCountEqual(avisos, [tren.recibos[0], tren.recibos[2]])
        if activa:
            recuperacion.comprobar_ack(self, llave, 0)
        else:
            # N recupera el promover cortado antes de ejecutar: lo ejecuta sin
            # CAS y guarda su lectura EnBase antes de cerrar la barrera
            # (test_obligaciones.test_segunda_muerte). Q: ningún ACK.
            with self.ledger() as ledger:
                lecturas = [json.loads(f[0])['resultado']['observacion']['main']['_tipo']
                            for f in ledger.db.execute("SELECT payload FROM events WHERE tipo='efecto-resultado'")
                            if json.loads(f[0]).get('clave') == llave]
            self.assertEqual(lecturas, ['EnBase'])
        c.tick(50120)
        self.assertFalse(any(s.endswith(':refs/heads/main') for s in self.lineas('pushes.log')))

    def test_cierre_preparado(self):
        self.caducar({'state': 'closed'}, Motivo.CERRADO, True)

    def test_head_preparado(self):
        self.caducar({'head': {'sha': self.B}}, Motivo.HEAD, False)

    def test_rama_preparada(self):
        # D6: el validador de identidad de N exige el repositorio de destino.
        self.caducar({'base': {'ref': 'otra', 'sha': self.B, 'repo': {'full_name': activo.REPO}}},
                     Motivo.BASE, True)

    def cierres(self, paralelas, parcial):
        c = self.contexto
        c.config['recuperar_main'] = True
        c.observador = GitHubGit(c.config, ejecutar=c.gh, activo=True,
                                 almacen=c.git, paralelas=paralelas)
        api = c.observador.api

        def leer(endpoint, *args, **kw):
            valor = api(endpoint, *args, **kw)
            if parcial and endpoint.endswith('/pulls/3'):
                valor['state'] = None
            return valor

        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')) as fetch:
            c.tick(100)
            for pr, _ in self.miembros:
                (self.raiz / f'pr-cerrado-{pr}').touch()
            with patch.object(c.observador, 'api', leer):
                salida = c.tick(220)[1]
            self.assertFalse(self.estado().trenes)
            self.assertEqual(sum(isinstance(e.admision, Rechazado) for e in self.estado().entradas),
                             2 if parcial else 3)
            if parcial:
                self.assertEqual(salida['recuperacion_main']['relecturas'], 1)
                salida = c.tick(460)[1]
            self.assertNotIn('recuperacion_main', salida)
            self.assertEqual(fetch.call_count, 1)

    def test_cierres_serie(self):
        self.cierres(1, False)

    def test_cierres_paralelo(self):
        self.cierres(8, False)

    def test_cierre_parcial(self):
        self.cierres(8, True)

    def test_base_acreditada_antes_de_fallar_head(self):
        c = self.contexto
        c.config['recuperar_main'] = True
        traer = c.git.traer
        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')):
            c.tick(100)

        def fallo(ref, **kw):
            if ref != self.B:
                raise FalloGit('head')
            return traer(ref, **kw)

        with patch.object(c.git, 'traer', fallo):
            self.assertNotIn('recuperacion_main', c.tick(220)[1])
        self.assertFalse(self.estado().trenes)

    def fallo_armado(self, activa=True, horas=(100,)):
        c = self.contexto
        c.config['recuperar_main'] = activa
        self.descargas = []
        original = c.git.traer

        def fallo(ref, **kw):
            if ref == self.B and not kw:
                self.descargas.append(ref)
                # Un SHA ya presente permite a fetch omitir el transporte.
                # Fallar al negociar la ref del remoto local en su lugar.
                with patch.object(c.git, 'remoto', str(self.raiz / 'inaccesible')):
                    return c.git.leer_ref('refs/heads/main')
            return original(ref, **kw)

        self.fallo = fallo
        with patch.object(c.git, 'traer', fallo):
            for h in horas:
                salida = c.tick(h)[1]
                if activa:
                    self.assertEqual(salida['recuperacion_main']['origen'], 'armado')
        self.assertEqual(self.descargas, [self.B] * len(horas))
        return self.estado().trenes[0]

    def certificar(self, hora, base):
        for h in range(hora, hora + 1440, 120):
            self.assertNotIn('recuperacion_main', self.contexto.tick(h)[1])
            fase = self.estado().trenes[-1].fase
            if isinstance(fase, Certificado):
                self.assertEqual(fase.B, base)
                return
        self.fail('no alcanzó certificado')

    def test_rearme_antes_de_repetir(self):
        tren = self.fallo_armado()
        nueva = self.commit({'comun': 'base\n', 'otra': 'nueva'}, (self.B,))
        self.push(nueva, 'refs/heads/main')
        with patch.object(self.contexto.git, 'traer', self.fallo):
            salida = self.contexto.tick(220)[1]
            self.assertEqual(self.descargas, [self.B])
            self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR'))
            self.assertNotIn('recuperacion_main', salida)
            self.certificar(340, nueva)
        self.assertEqual(self.estado().trenes[-1].recibos, tren.recibos)

    def vencer(self, cuota=False, avanzar=False):
        tren = self.fallo_armado(horas=(100,) if cuota else (100, 220, 460))
        hora = 4600
        if cuota:
            for h, hora in ((220, 3560), (3560, 7100)):
                with patch.object(self.contexto.observador, 'api', side_effect=LimiteGitHub('core', hora)):
                    with self.assertRaises(LimiteGitHub):
                        self.contexto.tick(h)
                    self.assertEqual(self.contexto.tick(h + 1)[0], 75)
        base = self.B
        if avanzar:
            base = self.commit({'comun': 'base\n', 'otra': 'avance'}, (self.B,))
            self.push(base, 'refs/heads/main')
        recuperacion.corte_tick(self, hora, 'paso-guardado')
        self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR' if avanzar else 'RELEGADO'))
        with self.ledger() as ledger:
            self.assertEqual(ledger.db.execute('SELECT estado FROM outbox WHERE clave=?',
                             (clave('armar', tren.id),)).fetchone()[0], 'cancelado')
            self.assertIsNone(ledger.recuperacion_main(activo.REPO))
        self.certificar(hora + 120, base)

    def test_vencimiento_con_cuota(self):
        self.vencer(cuota=True)

    def test_vencimiento_ultima_reserva(self):
        self.vencer()

    def test_avance_ultima_reserva(self):
        self.vencer(avanzar=True)

    def infraestructura(self, activa):
        tren = self.fallo_armado(activa)
        self.assertTrue(tren.infraestructura_en_fase)
        self.contexto.tick(4600)
        estado = self.estado()
        self.assertEqual(estado.trenes[0].fase, Terminal('RELEGADO'))
        self.assertEqual([e.relegaciones for e in estado.entradas], [0, 0, 0])
        self.assertEqual(estado.relegaciones_sin_atribucion, ((1, 1), (2, 1), (3, 1)))

    def test_infraestructura_activa(self):
        self.infraestructura(True)

    def test_infraestructura_apagada(self):
        self.infraestructura(False)

    def test_dos_relegaciones_de_infraestructura_conservan_el_juicio(self):
        self.fallo_armado()
        c = self.contexto
        c.tick(4600)
        with patch.object(c.git, "traer", self.fallo):
            c.tick(4720)
            c.tick(9400)
        estado = self.estado()
        self.assertEqual([e.relegaciones for e in estado.entradas], [0] * 3)
        self.assertEqual(dict(estado.relegaciones_sin_atribucion), {1: 2, 2: 2, 3: 2})
        ultimo = estado.trenes[-1]
        self.assertEqual(ultimo.fase, Terminal("RELEGADO"))
        with self.ledger() as ledger:
            ledger.renovar_tick(estado, 190000)
            self.assertIn(ultimo.id, [t.id for t in ledger.estado(activo.REPO).trenes])
        self.assertEqual(self.cli("juicio", "--decision", "expulsar", "--pr", "2",
                                  "--motivo", "revisión", ahora=190001)[0], 0)
        c.tick(190002)
        self.assertNotIn(2, dict(self.estado().relegaciones_sin_atribucion))

    def test_inspeccion_de_historico_sin_materializar_marca(self):
        # Q leía la marca histórica con identidad_promocion y ledger.promocion.
        # En N la migración siembra `importar` y leer el estado no escribe marca:
        # el efecto que quedó ejecutando pasa a envío heredado, sin reenvío ciego.
        self.hasta_fase(Certificado)
        recuperacion.corte_tick(self, 2000, "antes-ejecutar", "promover")
        with self.ledger() as ledger:
            tren = ledger.estado(activo.REPO).trenes[0]
            marcas_envio.como_historico(ledger, activo.REPO)
            antes = marcas_envio.estados(ledger, activo.REPO)
            ledger.estado(activo.REPO)
            self.assertEqual(marcas_envio.vigentes(ledger, activo.REPO), {})
            self.assertEqual(marcas_envio.estados(ledger, activo.REPO), antes)
        # Bajo O el emisor previo ya terminó y C no está en main: no-llegado, sin reenvío.
        recuperacion.no_llegado(self, tren.fase.certificado.C, lambda: self.contexto.tick(2120))
        self.assertEqual(self.remoto(), self.B)
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.estados(ledger, activo.REPO, tren.id)[-1], "no-llegado")

    def test_muerte_tras_fallo_de_armado(self):
        c = self.contexto
        c.config["recuperar_main"] = True
        recuperacion.corte_tick(self, 100, "lectura-guardada", preparar=(fallo_de_armado, self.B))
        tren = self.estado().trenes[0]
        self.assertTrue(tren.infraestructura_en_fase)
        with self.ledger() as ledger:
            self.assertEqual(ledger.recuperacion_main(activo.REPO)["identidad"], clave("armar", tren.id))
        with patch.object(c.git, "armar", side_effect=AssertionError("repetición prematura")):
            c.tick(219)
            c.tick(4600)
        self.assertEqual(self.estado().relegaciones_sin_atribucion, ((1, 1), (2, 1), (3, 1)))

    def test_aborto_local_retira_armado_en_espera(self):
        tren = self.fallo_armado()
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(self.estado(), pausa=Pausa("candidato-no-corresponde")), (), 101)
        self.assertEqual(self.cli("juicio", "--tren", tren.id, "--decision", "abortar",
                                  "--motivo", "candidato obsoleto", ahora=102)[0], 0)
        with patch.object(self.contexto.observador, "api", side_effect=AssertionError("lectura prematura")):
            self.assertNotIn("recuperacion_main", self.contexto.tick(103)[1])
        self.assertEqual(self.estado().trenes[0].fase, Terminal("ABORTADO"))
        self.certificar(104, self.B)

    def test_nueva_entrega_no_hereda_la_espera_del_recibo_anterior(self):
        c = self.contexto
        c.config["recuperar_main"] = True
        with patch.object(c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")):
            c.tick(100)
        nuevos = self.estado().entradas
        nuevo = self.commit({"comun": "base", "otro": "nuevo"}, (self.miembros[0][1],))
        self.push(nuevo, "refs/pull/1/head")
        c.config["miembros"][0][1] = nuevo
        with self.ledger() as ledger:
            entrega = replace(nuevos[0].entrega, head=nuevo)
            ledger.entregar(entrega, 180)
        for pr in (2, 3):
            (self.raiz / f"pr-cerrado-{pr}").touch()
        api = c.observador.api

        def parcial(endpoint, *args, **kw):
            if "/pulls/1/files" in endpoint:
                raise OSError()
            return api(endpoint, *args, **kw)

        with patch.object(c.observador, "api", parcial):
            self.assertNotIn("recuperacion_main", c.tick(220)[1])
        self.assertTrue(all(isinstance(e.admision, Rechazado) for e in self.estado().entradas[:3]))
        self.assertFalse(isinstance(self.estado().entradas[3].admision, Rechazado))
        with patch.object(c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")):
            nueva = c.tick(221)[1]["recuperacion_main"]
        self.assertEqual((nueva["desde"], nueva["relecturas"], nueva["identidad"]), (221, 0, self.B))

    def test_fallo_ajeno_no_atribuye_infraestructura(self):
        from git_ops import LecturaMain
        self.contexto.config["recuperar_main"] = True
        with patch.object(self.contexto.git, "armar", side_effect=LecturaMain("armado", "indisponible", "ajeno")):
            self.contexto.tick(100)
        self.assertFalse(self.estado().trenes[0].infraestructura_en_fase)

    def test_lectura_de_armado_por_juicio(self):
        c = self.contexto
        c.config["recuperar_main"] = True
        armar = c.git.armar

        def ajeno(*args, **kw):
            return replace(armar(*args, **kw), B="d" * 40)

        with patch.object(c.git, "armar", ajeno):
            c.tick(100)
        c.tick(220)
        tren = self.estado().trenes[0]
        self.assertEqual(self.estado().pausa.motivo, "candidato-no-corresponde")
        codigo, salida = self.cli("juicio", "--tren", tren.id, "--decision", "reanudar", "--motivo", "rearmar")
        self.assertEqual(codigo, 0)
        llave = clave("armar-candidato", tren.id, salida["decision"]["id"])
        with patch.object(c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")):
            espera = c.tick(340)[1]["recuperacion_main"]
        self.assertEqual(espera["identidad"], llave)
        self.assertTrue(self.estado().trenes[0].infraestructura_en_fase)
        self.assertNotIn("recuperacion_main", c.tick(5000)[1])
        self.assertEqual(self.estado().trenes[0].fase, Terminal("RELEGADO"))
        self.certificar(5120, self.B)

    def test_b_acreditada_y_error_de_actualizacion_local(self):
        self.fallo_armado()
        git = self.contexto.git
        texto = git.texto

        def fallar(*args, **kw):
            if args[0] == "update-ref":
                raise FalloGit("local")
            return texto(*args, **kw)

        with patch.object(git, "texto", fallar):
            salida = self.contexto.tick(220)[1]
        self.assertNotIn("recuperacion_main", salida)
        self.assertTrue(any(f["estado"] == "fallido" for f in salida["outbox"]))

    def test_antecedente_ambiguo_y_preparado(self):
        self.antecedente(False)

    def test_antecedente_y_descendiente(self):
        self.antecedente(True)

    def antecedente(self, descendiente):
        c = self.contexto
        cert = self.hasta_fase(Certificado).trenes[0].fase
        (self.raiz / 'rechazar-push').touch()
        c.tick(2000)
        recuperacion.corte_tick(self, 2120, 'antes-ejecutar', 'promover')
        with self.ledger() as ledger:
            anterior, actual = marcas_envio.promovidas(ledger, activo.REPO)
            marcas_envio.olvidar(ledger, activo.REPO, anterior)
        recuperacion.retenida(self, lambda: c.tick(2240))
        self.comando(self.fuente, 'fetch', str(self.origen), cert.C)
        punta = self.commit({"otra": "descendiente"}, (cert.C,)) if descendiente else cert.C
        self.push(punta, 'refs/heads/main')
        c.tick(2360)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
        # K3 (U2): EnBase resolvió el antecedente olvidado como no llegado y el CAS
        # con lease volvió a correr; el gancho rechazó cada intento. Ningún envío
        # tuvo efecto: main sólo avanzó por el escritor externo, y ninguna clave
        # se confirma dos veces.
        self.assertEqual(self.remoto(), punta)
        self.assertFalse(recuperacion.envios_a_main(self))
        with self.ledger() as ledger:
            self.assertEqual(set(marcas_envio.estados(ledger, activo.REPO)), {'rechazado'})
            llaves = marcas_envio.promovidas(ledger, activo.REPO)
        self.assertEqual(llaves[:2], [anterior, actual])
        for llave in llaves:
            recuperacion.comprobar_ack(self, llave)

    def test_perdida_del_acuse_de_status(self):
        self.comando(self.origen, 'config', 'core.logAllRefUpdates', 'true')
        tren = self.hasta_fase(Certificado).trenes[0]
        c = self.contexto
        original = c.git.ejecutar
        envios = []

        def observar(argv, **kw):
            if 'push' in argv and argv[-1].endswith(':refs/heads/main'):
                with self.ledger() as ledger:
                    estado = ledger.estado(activo.REPO)
                    intento = estado.trenes[0]
                    self.assertEqual(intento.fase.certificado, tren.fase)
                    marca = marcas_envio.vigentes(ledger, activo.REPO)[intento.id]
                    self.assertEqual((marca['clave'], marca['estado']), (activo_efecto.clave, 'posible'))
                envios.append(argv[-1])
            return original(argv, **kw)

        from dominio import efecto_promover
        activo_efecto = efecto_promover(tren.id, 1)
        with patch.object(c.git, 'ejecutar', observar):
            c.tick(2000)
            recuperacion.corte_tick(self, 2120, 'efecto-ejecutado', 'avisar-aterrizaje',
                                    preparar=(sin_reenvio,))
            c.tick(2240)
        self.assertEqual(envios, [tren.fase.C + ':refs/heads/main'])
        self.assertEqual(self.comando(self.origen, 'reflog', 'show', '--format=%H', 'main'), tren.fase.C)
        recuperacion.comprobar_ack(self, activo_efecto.clave)
        posts = [p['endpoint'] for p in map(json.loads, self.lineas('posts.log'))
                 if p['payload'].get('state') == 'success']
        self.assertEqual((len(posts), len(set(posts))), (4, 3))
        with self.ledger() as ledger:
            avisos = [json.loads(f[0]) for f in ledger.db.execute(
                "SELECT payload FROM effects JOIN outbox USING(clave) WHERE estado='completo'")]
        self.assertCountEqual([a['datos'][1] for a in avisos if a['tipo'] == 'avisar-aterrizaje'],
                              tren.recibos)


class PausasTests(ContextoR1):
    retener_otro = recuperacion.GanchoTests.retener_otro

    def llegada(self):
        tren = self.estado().trenes[0]
        pausa = self.estado().pausa
        with self.ledger() as ledger:
            llave, = marcas_envio.promovidas(ledger, activo.REPO)
            marcas_envio.como_historico(ledger, activo.REPO)
        self.comando(self.fuente, 'fetch', str(self.origen), tren.fase.certificado.C)
        self.push(tren.fase.certificado.C, 'refs/heads/main')
        self.assertEqual(self.cli('juicio', '--decision', 'reanudar', '--pr', '2',
                                  '--motivo', 'prueba', ahora=self.hora_tick + 1)[0], 0)
        for _ in range(2):
            self.hora_tick += 120
            self.tick()
        self.assertFalse(self.estado().relegaciones_sin_atribucion)
        # C1 (opción A): la pausa congela el tren; la llegada espera al juicio.
        self.assertEqual(self.estado().trenes[0].fase, tren.fase)
        self.assertEqual(self.estado().pausa, pausa)
        self.assertEqual(self.pushes_main(), 0)
        self.llave, self.recibos = llave, tren.recibos
        return tren.id

    def salida(self, decision='reanudar', ack=1):
        """El juicio sobre el tren aterriza sin envío, con `ack` ACK y un aviso por recibo."""
        self.juicio(decision)
        for _ in range(2):
            self.hora_tick += 120
            self.tick()
            self.assertIsNone(self.estado().pausa)
        with self.ledger() as ledger:
            historia = ledger.estado(activo.REPO, operativo=True, historia=True)
            self.assertEqual(historia.trenes[0].fase, Terminal('ATERRIZADO'))
        self.assertEqual(self.pushes_main(), 0)
        recuperacion.comprobar_ack(self, self.llave, ack)
        avisos = [json.loads(p)['endpoint'] for p in self.lineas('posts.log') if '"state": "success"' in p]
        self.assertEqual(len(avisos), len(self.recibos))
        self.assertEqual(len(set(avisos)), len(avisos))

    def ci(self, activa):
        self.config['recuperar_main'] = activa
        self.retener_otro()
        self.preparar()
        self.tick()
        (self.raiz / 'ci-pendiente').touch()
        self.hora_tick += 120
        self.tick()
        self.hora_tick += PLAZO_CI
        self.tick()
        self.assertEqual(self.estado().pausa.detalle, 'pre-aterrizaje:ci-sin-resultado')
        if not activa:
            # FA-04: sin C1, la llegada durante la pausa caduca como en main.
            tren = self.estado().trenes[0]
            with self.ledger() as ledger:
                marcas_envio.como_historico(ledger, activo.REPO)
            self.comando(self.fuente, 'fetch', str(self.origen), tren.fase.certificado.C)
            self.push(tren.fase.certificado.C, 'refs/heads/main')
            recuperacion.caduca_como_main(self, self.hora_tick + 120, 0)
            return
        self.llegada()
        # F1 (opción B): con recuperar_main, el promover que lee main en B sin
        # envío abierto no cuenta como intento ni consume su clave. N la consume.
        self.salida(ack=0 if activa else 1)

    def test_ci_agotado(self):
        self.ci(True)

    def test_ci_agotado_apagada(self):
        self.ci(False)

    def archivo(self, activa, anticipada):
        self.config['recuperar_main'] = activa
        self.retener_otro()
        self.pausar_con_cancelacion_fallida()
        lote = self.llegada()
        antes = self.cli('estado', '--juicio')[1]['juicio']
        # C1 (opción A): el tren sigue en Promoviendo y la pausa admite abortar.
        self.assertEqual([a['decision'] for a in antes['admitidas']], ['reanudar', 'abortar'])
        if anticipada:
            self.juicio('reanudar')
            antes = self.cli('estado', '--juicio')[1]['juicio']
        for hora in (92000, 184000):
            with self.ledger() as ledger:
                ledger.renovar_tick(ledger.estado(activo.REPO, historia=True), hora)
            juicio = self.cli('estado', '--juicio')[1]['juicio']
            for campo in ('pausa_id', 'tren', 'miembros', 'admitidas'):
                self.assertEqual(juicio[campo], antes[campo])
        self.hora_tick = 184000
        if anticipada:
            for _ in range(2):
                self.hora_tick += 120
                self.tick()
        else:
            # Un abortar tardío lee main antes de decidir y aterriza (diseno.md, C1).
            self.salida('abortar')
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.pushes_main(), 0)
        recuperacion.comprobar_ack(self, self.llave)
        with self.ledger() as ledger:
            historia = ledger.estado(activo.REPO, historia=True)
            self.assertEqual(historia.trenes[0].id, lote)
            self.assertEqual(historia.trenes[0].fase, Terminal('ATERRIZADO'))
            # C1 (opción A): el lote aterriza al salir de la pausa, no durante
            # ella; la compactación siguiente lo retira del estado operativo.
            ledger.renovar_tick(historia, 276000)
            self.assertNotIn(lote, [t.id for t in ledger.estado(activo.REPO).trenes])

    def test_compactacion(self):
        self.archivo(True, False)

    def test_orden_antes_de_compactar(self):
        self.archivo(False, True)

    def tres_bloqueos(self, activa):
        self.config["recuperar_main"] = activa
        self.preparar()
        self.modo("pausar")
        for _ in range(3):
            self.hasta(lambda: self.estado().pausa is not None)
            self.assertEqual(self.estado().pausa.detalle, "pre-aterrizaje:gancho-pausar")
            self.juicio("reanudar")
            if _ == 2:
                self.modo("seguir")
                (self.raiz / "rechazar-push").touch()
            self.tick()
        self.hasta(lambda: self.estado().pausa is not None)
        self.assertEqual(self.estado().pausa, Pausa("promocion-rechazada"))
        with self.ledger() as ledger:
            marcas = marcas_envio.estados(ledger, activo.REPO)
        # Un gancho-pausar no abre el envío: no hay marca omitido. Sin la
        # opción cuenta como intento, como en N: el primer rechazo agota el tope.
        self.assertEqual(marcas, ["rechazado"] * (3 if activa else 1))
        self.juicio("reanudar")
        for _ in range(4):
            self.tick()
        self.assertEqual(self.estado().pausa, Pausa("promocion-rechazada"))
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.estados(ledger, activo.REPO).count("rechazado"), 4 if activa else 2)
        self.assertEqual(self.pushes_main(), 0)

    def test_tres_bloqueos_tres_rechazos_y_un_permiso(self):
        self.tres_bloqueos(True)

    def test_tres_bloqueos_sin_recuperar_cuentan_como_intentos(self):
        self.tres_bloqueos(False)

    def test_apertura_anterior_no_liquida_la_nueva(self):
        from preaterrizaje import Previo
        self.preparar()
        self.modo("seguir")
        (self.raiz / "rechazar-push").touch()
        (self.raiz / "cancelacion-falla").touch()
        self.tick()
        anterior, pendiente = self.diario()[0]
        self.assertEqual(pendiente, 1)
        self.arreglar_cancelacion()
        self.tick()
        nueva, pendiente = self.diario()[0]
        self.assertEqual(pendiente, 1)
        self.assertEqual(anterior["solicitud"]["id"], nueva["solicitud"]["id"])
        with self.ledger() as ledger:
            previo = Previo(ledger, self.contexto.git, self.config, None)
            with patch.object(previo, "llamar", return_value="cancelado") as cancelar:
                self.assertFalse(previo.cancelar(anterior))
                cancelar.assert_not_called()
        self.assertEqual(self.diario(), [(nueva, 1)])

    def test_avance_externo_durante_pausa_independiente(self):
        self.retener_otro()
        self.preparar()
        self.modo("seguir")
        recuperacion.corte_tick(self, 5000, "envio-guardado", "promover",
                                preparar=(recuperacion.reloj_del_gancho, self.ahora))
        self.assertEqual(self.cli("pausa", "--motivo", "prueba", ahora=5001)[0], 0)
        self.hora_tick = 5002
        self.tick()
        pausa = self.estado().pausa
        punta = self.commit({"otra": "externo"}, (self.B,))
        self.push(punta, "refs/heads/main")
        self.assertEqual(self.cli("juicio", "--decision", "reanudar", "--pr", "2",
                                  "--motivo", "ajeno", ahora=5003)[0], 0)
        fase = self.estado().trenes[0].fase
        recuperacion.corte_tick(self, 5004, "paso-guardado")
        estado = self.estado()
        # C1 (opción A): la pausa congela el tren; el avance se ve al levantarla.
        self.assertEqual(estado.pausa, pausa)
        self.assertEqual(estado.trenes[0].fase, fase)
        self.assertFalse(estado.relegaciones_sin_atribucion)
        self.hora_tick = pausa.hasta + 1
        self.tick()
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.assertEqual(self.estado().pausa.motivo, "escritor-externo")
        self.assertEqual(self.estado().pausa.main, punta)
        self.assertEqual(self.pushes_main(), 0)
        self.juicio("reanudar")
        self.tick()
        self.assertIsNone(self.estado().pausa)

    def test_historico_compactado_y_terminal_ajeno(self):
        from dominio import datos, desde_datos
        self.retener_otro()
        self.pausar_con_cancelacion_fallida()
        lote = self.llegada()
        original = self.cli("estado", "--juicio")[1]["juicio"]
        with self.ledger() as ledger:
            estado = ledger.estado(activo.REPO, historia=True)
            ajeno = Tren("posterior", (), Terminal("ATERRIZADO"))
            foto = datos(replace(estado, trenes=estado.trenes + (ajeno,)))
            for campo in ("tren_pausa", "aparicion"):
                foto.pop(campo, None)
            ledger.evento(activo.REPO, "operativo", 5500, {"estado": foto})
            # Una foto antigua pudo retirar todas las filas antes de la migración.
            ledger.renovar_tick(desde_datos(foto), 97000)
            # C1 (opción A): el lote sigue operativo y no pasa al archivo.
            self.assertIn(lote, [t.id for t in ledger.estado(activo.REPO).trenes])
        ahora = self.cli("estado", "--juicio")[1]["juicio"]
        for campo in ("pausa_id", "tren", "miembros", "admitidas"):
            self.assertEqual(ahora[campo], original[campo])
        self.assertEqual(ahora["tren"], lote)
        self.juicio("reanudar")
        self.hora_tick = 97001
        self.tick()
        self.assertIsNone(self.estado().pausa)

    def liquidacion_parcial(self, primero):
        from operativo import espera_lectura
        self.config["recuperar_main"] = True
        self.pausar_con_cancelacion_fallida()
        registro = self.diario()[0][0]
        ident = registro["solicitud"]["id"]
        base = dict(origen="base", identidad=self.B, causa="lectura-remota-fallida")
        limpieza = dict(origen="limpieza", identidad=ident, apertura=registro.get("apertura", 0),
                        causa="lectura-remota-fallida")
        necesidades = (base, limpieza) if primero == "base" else (limpieza, base)
        espera = espera_lectura(5000, None, "base", base["causa"], self.B)
        with self.ledger() as ledger:
            ledger.guardar_recuperacion(activo.REPO, dict(espera, **necesidades[0], otras=[necesidades[1]]))
        recuperacion.corte_tick(self, 5120, "limpieza-acreditada")
        with self.ledger() as ledger:
            actual = ledger.recuperacion_main(activo.REPO)
        self.assertEqual((actual["origen"], actual["identidad"], actual["relecturas"], actual["proxima"]),
                         ("base", self.B, 1, 5360))
        self.assertFalse(actual.get("otras"))
        self.assertEqual(self.diario()[0][1], 1)
        self.hora_tick = 5359
        with patch.object(self.contexto.git, "reconciliar", side_effect=AssertionError("prematuro")):
            self.tick()
        self.hora_tick = 5360
        self.assertNotIn("recuperacion_main", self.tick())
        self.assertEqual(self.diario()[0][1], 1)  # El ejecutable de cancelación sigue fallando.

    def test_muerte_tras_liquidar_l_antes_de_b(self):
        self.liquidacion_parcial("limpieza")

    def test_muerte_tras_liquidar_l_con_b_primera(self):
        self.liquidacion_parcial("base")

    def test_cuota_tras_uso_y_version_obsoleta(self):
        import operativo
        from git_ops import LecturaMain
        self.assertTrue(hasattr(operativo, "Lecturas"))
        with self.ledger() as ledger:
            ledger.fijar_recuperacion(activo.REPO, True)
            fallo = LecturaMain("base", "lectura-remota-fallida", self.B)
            operativo.Lecturas(ledger, activo.REPO, 100).fallar(fallo)
            actual = operativo.Lecturas(ledger, activo.REPO, 220)
            actual.reservar()
            antigua = operativo.Lecturas(ledger, activo.REPO, 220)
            actual.fallar(fallo)
            actual.fallar(LecturaMain("limpieza", "indisponible", "L", 1))
            actual.cuota(LimiteGitHub("core", 600))
            self.assertEqual((actual.actual["relecturas"], actual.actual["proxima"]), (1, 600))
            with self.assertRaises(ValueError):
                antigua.acreditar("base", self.B)
            self.assertEqual(ledger.recuperacion_main(activo.REPO), actual.actual)
            actual.acreditar("limpieza", "L", apertura=0)
            self.assertEqual(actual.actual["identidad"], "L")
            actual.acreditar("base", self.B)
            self.assertEqual((actual.actual["identidad"], actual.actual["relecturas"]), ("L", 1))
            actual.acreditar("limpieza", "L", apertura=1)
            self.assertEqual(actual.actual["cuota_hasta"], 600)
            self.assertEqual(actual.actual["causa"], "cuota")

    def test_divergencia_exige_objeto_exacto_e_historia_suficiente(self):
        from dominio import Incierto, EscritorExterno
        from preaterrizaje import Previo
        self.preparar()
        tren = self.estado().trenes[0]
        cert = tren.fase
        git = self.contexto.git
        punta = self.commit({"otra": "externo"}, (self.B,))
        self.push(punta, "refs/heads/main")
        with self.ledger() as ledger:
            previo = Previo(ledger, git, self.config, None)
            args = (cert.B, cert.C, cert.arbol, tuple(h for _, h in self.miembros))
            with patch.object(git, "traer", return_value=self.B):
                self.assertIsInstance(previo.reconciliar(*args), Incierto)
            texto = git.texto

            def incompleta(*argv, **kw):
                if "--is-shallow-repository" in argv:
                    return "true"
                return texto(*argv, **kw)

            with patch.object(git, "texto", incompleta):
                self.assertIsInstance(previo.reconciliar(*args), Incierto)
            self.assertEqual(previo.reconciliar(*args), EscritorExterno(cert.B, cert.C, punta))

    def test_dos_apariciones_de_igual_texto(self):
        self.pausar_con_cancelacion_fallida()
        primera = self.cli("estado", "--juicio")[1]["juicio"]["pausa_id"]
        self.arreglar_cancelacion()
        self.juicio("reanudar")
        self.tick()
        self.hasta(lambda: self.estado().pausa is not None)
        segunda = self.cli("estado", "--juicio")[1]["juicio"]["pausa_id"]
        self.assertNotEqual(primera, segunda)
        self.assertEqual(self.estado().pausa.detalle, "pre-aterrizaje:gancho-pausar")
        self.hora_tick = 97000
        self.tick()
        self.assertEqual(self.cli("estado", "--juicio")[1]["juicio"]["pausa_id"], segunda)

    def test_costo_de_reconstruccion_con_la_misma_pausa(self):
        from test_foto_compacta import cerrados
        from time import monotonic
        self.retener_otro()
        self.pausar_con_cancelacion_fallida()
        lote = self.llegada()
        with self.ledger() as ledger:
            estado = ledger.estado(activo.REPO, historia=True)
            medidas = []
            for n in (10, 300):
                historia = cerrados(n)
                foto = replace(estado, trenes=historia.trenes + estado.trenes,
                               entradas=historia.entradas + estado.entradas)
                ledger.guardar_paso(foto, (), n * 100000)
                ledger.renovar_tick(foto, n * 100000 + 90000)
                consultas = []
                ledger.db.set_trace_callback(consultas.append)
                inicio = monotonic()
                try:
                    actual = ledger.estado(activo.REPO, operativo=True)
                    pausa = ledger.origen_pausa(activo.REPO, actual)
                finally:
                    ledger.db.set_trace_callback(None)
                self.assertEqual([t.id for t in actual.trenes], [lote])
                medidas.append((len(consultas), pausa, len(actual.entradas)))
                print("archivo", n, "consultas", len(consultas), "miembros", len(actual.entradas),
                      "milisegundos", round((monotonic() - inicio) * 1000, 3))
            self.assertEqual(medidas[0], medidas[1])

    def test_dos_limpiezas_inciertas_y_cierre_parcial(self):
        from dominio import Incierto
        self.pausar_con_cancelacion_fallida()
        self.config["recuperar_main"] = True
        otra = self.diario()[0][0]
        s = otra["solicitud"]
        s["tren"] = "otra-generacion"
        s["id"] = clave("pre-aterrizaje", s["repo"], s["tren"], s["B"], s["C"])
        with self.ledger() as ledger:
            ledger.db.execute("INSERT INTO pre_aterrizajes VALUES (?, ?, ?, 1)",
                              (s["id"], activo.REPO, json.dumps(otra)))
        incierto = Incierto(s["B"], s["C"], "lectura-remota-fallida")
        git = self.contexto.git
        with patch.object(git, "reconciliar", return_value=incierto) as leer:
            espera = self.tick()["recuperacion_main"]
        self.assertEqual(leer.call_count, 2)
        self.assertEqual(len(espera.get("otras", [])), 1)
        self.hora_tick = 5120
        lectura = git.reconciliar(s["B"], s["C"], otra["arbol"], otra["heads"])
        with patch.object(git, "reconciliar", side_effect=[lectura, incierto]) as leer:
            espera = self.tick()["recuperacion_main"]
        self.assertEqual(leer.call_count, 2)
        self.assertFalse(espera.get("otras"))
        self.assertEqual(espera["relecturas"], 1)
        self.assertEqual([p for _, p in self.diario()], [1, 1])


class LecturasTests(unittest.TestCase):
    comando = VigenciaTests.comando
    commit = VigenciaTests.commit
    push = VigenciaTests.push
    remoto = VigenciaTests.remoto
    ledger = VigenciaTests.ledger
    estado = VigenciaTests.estado
    hasta_fase = VigenciaTests.hasta_fase
    lineas = VigenciaTests.lineas
    fallo_armado = VigenciaTests.fallo_armado
    certificar = VigenciaTests.certificar
    cli = VigenciaTests.cli

    def setUp(self):
        activo.ActivoTests.setUp(self)
        self.c = self.contexto
        self.c.config["recuperar_main"] = True
        self.o = self.c.observador
        self.o.paralelas = 8

    def espera(self):
        with self.ledger() as ledger:
            return ledger.recuperacion_main(activo.REPO)

    def avance(self):
        y = self.commit({"comun": "base\n", "otro": "nuevo"}, (self.B,))
        self.push(y, "refs/heads/main")
        return y

    def vistas(self, lectores, distintas=False):
        self.o.paralelas = lectores
        api = self.o.api
        y = self.avance()

        def leer(ruta, *args, **kw):
            valor = api(ruta, *args, **kw)
            if ruta.endswith("/git/ref/heads/main"):
                valor["object"]["sha"] = self.B
            if distintas and ruta.endswith("/pulls/3"):
                valor["base"]["sha"] = self.B
            return valor

        with patch.object(self.c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")) as traer:
            with patch.object(self.o, "api", leer):
                self.c.tick(100)
            r = self.espera()
            self.assertIsNotNone(r)
            # K6: la fusión se evalúa sobre main (principal), que la API da en B;
            # la lectura retenida es la de B, no la punta y.
            self.assertEqual((r["identidad"], r["relecturas"], r["proxima"]), (self.B, 0, 220))
            with patch.object(self.o, "api", side_effect=AssertionError("antes de plazo")):
                self.c.tick(101)
            self.assertEqual(traer.call_count, 1)
            self.assertFalse(self.estado().trenes)
            if not distintas:
                for h in (220, 460, 940, 2000):
                    self.c.tick(h)
                # Las relecturas de N toman main del almacén (y), no de la API.
                self.assertEqual([a.args[0] for a in traer.call_args_list], [self.B] + [y] * 3)
                self.assertTrue(self.espera()["retenida"])
                self.assertEqual(self.espera()["identidad"], y)
                return
        self.comando(self.origen, "update-ref", "refs/heads/main", self.B, y)
        self.certificar(220, self.B)

    def test_avance_serie(self):
        self.vistas(1)

    def test_avance_paralelo(self):
        self.vistas(8)

    def test_vistas_distintas_y_confirmacion_de_otra_base(self):
        self.vistas(8, distintas=True)

    def test_vista_aislada_no_acredita_otra_base(self):
        self.vista_aislada()

    def test_vista_aislada_serie_no_acredita_otra_base(self):
        self.vista_aislada(1)

    def vista_aislada(self, lectores=8):
        # La base del PR es posterior a la punta leída: no es la base
        # anterior que GitHub conserva (SEN-7115), sino otra punta.
        self.o.paralelas = lectores
        api = self.o.api
        self.avance()

        def leer(ruta, *args, **kw):
            valor = api(ruta, *args, **kw)
            if ruta.endswith("/git/ref/heads/main"):
                valor["object"]["sha"] = self.B
            return valor

        with patch.object(self.o, "api", leer):
            self.c.tick(100)
        self.assertFalse(self.estado().trenes)
        self.certificar(220, self.remoto())

    def test_base_anterior_del_pr_se_evalua_contra_la_punta(self):
        # SEN-7115: GitHub conserva la base anterior del PR tras avanzar main.
        # La punta leída es la base del lote y merge-tree se hace contra ella.
        anterior = self.B
        punta = self.commit({"comun": "base\n", "pr-1": "choca\n"}, (self.B,))
        self.push(punta, "refs/heads/main")
        api = self.o.api

        def leer(ruta, *args, **kw):
            valor = api(ruta, *args, **kw)
            if ruta.rsplit("/", 2)[-2] == "pulls":
                valor["base"]["sha"] = anterior
            return valor

        with patch.object(self.o, "api", leer):
            self.c.tick(100)
            admisiones = {e.entrega.pr: e.admision for e in self.estado().entradas}
            self.assertEqual(admisiones[1], Retenido(Motivo.CONFLICTO))
            self.certificar(220, punta)
        tren = self.estado().trenes[-1]
        self.assertEqual(sorted(e.entrega.pr for e in self.estado().entradas
                                if e.entrega.recibo in tren.recibos), [2, 3])

    def test_armado_obsoleto_con_descarga_nueva_fallida(self):
        tren = self.fallo_armado()
        fifo = [(e.recibida, e.admitida) for e in self.estado().entradas]
        y = self.avance()
        with patch.object(self.c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")):
            self.c.tick(220)
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.assertEqual([(e.recibida, e.admitida) for e in self.estado().entradas], fifo)
        r = self.espera()
        self.assertEqual((r["identidad"], r["desde"], r["proxima"]), (y, 100, 460))
        self.assertFalse(r.get("otras"))
        with self.ledger() as ledger:
            self.assertEqual(ledger.db.execute("SELECT estado FROM outbox WHERE clave=?",
                             (clave("armar", tren.id),)).fetchone()[0], "cancelado")
        self.comando(self.origen, "update-ref", "refs/heads/main", self.B, y)
        self.certificar(460, self.B)
        self.assertNotEqual(self.estado().trenes[-1].id, tren.id)

    def rechazo(self, consumido=False, externa=False, incierta=False, parcial=False):
        tren = self.hasta_fase(Certificado).trenes[0]
        hook = self.origen / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        self.c.tick(2000)
        hook.rename(self.raiz / "apartado")
        if consumido:
            (self.raiz / "apto-1.json").write_text("{}")
            self.c.tick(2001)
        with self.ledger() as ledger:
            llave, = marcas_envio.promovidas(ledger, activo.REPO)
            self.assertEqual(marcas_envio.ultimo(ledger, activo.REPO), "rechazado")
        if externa:
            self.avance()
        else:
            self.c.git.ruta.rename(self.raiz / "sin-bare")
        with patch.object(self.c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")):
            self.c.tick(2120)
            # K2: con main en y, la reconciliación del intento lee main antes que
            # la admisión y no puede bajar y: Incierto('ascendencia-incierta').
            self.assertEqual(self.espera()["origen"], "referencia" if externa else "base")
            for pr, _ in self.miembros[:1 if parcial else 3]:
                (self.raiz / f"pr-cerrado-{pr}").touch()
            if incierta:
                with patch.object(self.c.git, "leer_ref", side_effect=FalloGit("lectura-remota-fallida")):
                    for h in (2240, 2480, 2960):
                        self.c.tick(h)
                # K3 (U2): el rechazo porcelain ya resolvió el envío; con él probado,
                # los PR cerrados caducan sin esperar otra lectura de main.
                self.assertIsNone(self.espera())
                self.assertTrue(all(isinstance(e.admision, Rechazado) for e in self.estado().entradas))
            if parcial:
                self.c.tick(2240)
        if not parcial:
            self.c.tick(3001 if incierta else 2240)
        estado = self.estado()
        if externa:
            self.assertEqual(estado.trenes[0].fase, Terminal("REARMAR"))
            self.assertEqual(estado.pausa.motivo, "escritor-externo")
        else:
            n = 1 if parcial else 3
            self.assertEqual(estado.pausa, Pausa("head-cambiado-en-tren"))
            caducas = [e.entrega.recibo for e in estado.entradas if isinstance(e.admision, Rechazado)]
            self.assertEqual(caducas, list(tren.recibos[:n]))
            with self.ledger() as ledger:
                avisos = [json.loads(p)["datos"][0] for p, in ledger.db.execute(
                    "SELECT payload FROM effects WHERE json_extract(payload,'$.tipo')='avisar-caducidad'")]
            self.assertCountEqual(avisos, caducas)
            self.assertTrue(self.cli("estado", "--juicio")[1]["juicio"]["admitidas"])
        self.assertEqual(bool(self.espera()), parcial)
        self.c.tick(5000)
        recuperacion.comprobar_ack(self, llave)
        self.assertEqual(sum(x.endswith(":refs/heads/main") for x in self.lineas("pushes.log")), 1)

    def test_rechazo_y_cierre(self):
        self.rechazo()

    def test_rechazo_consumido_y_cierre(self):
        self.rechazo(consumido=True)

    def test_rechazo_y_avance(self):
        self.rechazo(externa=True)

    def test_rechazo_y_cierre_parcial(self):
        self.rechazo(parcial=True)

    def test_rechazo_y_reapertura(self):
        self.rechazo(incierta=True)

    def cuotas(self, recursos, segunda=False):
        from threading import Barrier
        barrera = Barrier(2, timeout=10)
        api = self.o.api
        veces = [0, 0]

        def leer(ruta, *args, **kw):
            if ruta.endswith(("/pulls/1", "/pulls/2")):
                i = int(ruta[-1]) - 1
                veces[i] += 1
                if veces[i] == 1 + segunda:
                    barrera.wait()
                    raise LimiteGitHub(*recursos[i])
            if ruta.endswith("/pulls/3"):
                raise OSError("red")
            return api(ruta, *args, **kw)

        with patch.object(self.o, "api", leer), self.assertRaises(LimiteGitHub):
            self.c.tick(100)
        r = self.espera()
        self.assertEqual(r["cuota_hasta"], 1000)
        self.assertEqual(r["cuotas"], {k: max(h for j, h in recursos if j == k) for k, _ in recursos})
        with patch.object(self.o, "api", side_effect=AssertionError("antes de cuota")):
            self.assertEqual(self.c.tick(401)[0], 75)
        with patch("time.time", return_value=401):
            self.assertIsNone(activo.cli.estado_para_espera(activo.REPO))
        self.assertFalse(self.estado().trenes)

    def test_cuotas_simultaneas(self):
        self.cuotas([("core", 400), ("secondary", 1000)])

    def test_cuotas_al_releer(self):
        self.cuotas([("secondary", 1000), ("core", 400)], segunda=True)

    def test_cuotas_del_mismo_recurso(self):
        self.cuotas([("core", 400), ("core", 1000)])

    def reserva(self, ultima=False, antes=False):
        api = self.o.api
        hora = 940 if ultima else 460

        def leer(ruta, *args, **kw):
            if antes or ruta.endswith("/pulls/1"):
                raise LimiteGitHub("core", hora + 140)
            return api(ruta, *args, **kw)

        with patch.object(self.c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")) as traer:
            self.c.tick(100)
            with patch.object(self.o, "api", side_effect=OSError("red")):
                self.c.tick(220)
                if ultima:
                    self.c.tick(460)
            with patch.object(self.o, "api", leer), self.assertRaises(LimiteGitHub):
                self.c.tick(hora)
            r = self.espera()
            if antes:
                self.assertEqual((r["origen"], r["relecturas"], r["proxima"]), ("api", 1, 600))
                return
            self.assertEqual((r["origen"], r["identidad"]), ("base", self.B))
            self.assertFalse(r.get("otras"))
            self.assertEqual((r["relecturas"], r["retenida"]), (3, True) if ultima else (2, False))
            if not ultima:
                self.assertEqual(r["proxima"], 940)
                for h, opciones in ((500, ()), (550, ("--levantar",))):
                    self.assertEqual(self.cli("pausa", "--motivo", "prueba", *opciones, ahora=h)[0], 0)
                    self.c.tick(h + 1)
                self.assertIsNone(self.estado().pausa)
                self.assertEqual(self.espera()["proxima"], 940)
            with patch.object(self.o, "api", side_effect=AssertionError("reserva ya usada")):
                self.c.tick(hora + 140)
            self.assertEqual(traer.call_count, 1)

    def test_cuota_tras_leer_main(self):
        self.reserva()

    def test_cuota_ultima_reserva(self):
        self.reserva(ultima=True)

    def test_cuota_antes_de_leer_main(self):
        self.reserva(antes=True)

    def final(self, hora, resultado):
        ci = self.o.ci
        cert = self.estado().trenes[-1].fase
        candidato = getattr(cert, "certificado", cert).C
        lecturas = []

        def leer(repo, commit, ref=None):
            if commit != candidato:
                return ci(repo, commit, ref)
            lecturas.append(ref)
            return resultado if len(lecturas) == 2 else activo.ResultadoCI("verde")

        with patch.object(self.o, "ci", leer):
            self.c.tick(hora)
        self.assertEqual(len(lecturas), 2)
        self.assertEqual(lecturas[0], lecturas[1])

    def test_rojo_final_sin_reloj(self):
        primero = self.hasta_fase(Certificado).trenes[0]
        rojo = activo.ResultadoCI("rojo", ("check",))
        self.final(2000, rojo)
        self.c.tick(2120)
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.assertTrue(all(e.rearme_ci == primero.id for e in self.estado().entradas))
        self.certificar(2240, self.B)
        segundo = self.estado().trenes[-1]
        self.assertNotEqual(primero.id, segundo.id)
        self.assertIn(":tren/" + segundo.id + "-ci-1", segundo.fase.ci)
        self.assertNotEqual(primero.fase.suite, segundo.fase.suite)
        self.final(4000, activo.ResultadoCI("pendiente"))
        self.final(4240, rojo)
        self.c.tick(4480)
        self.assertEqual(self.estado().trenes[1].fase, Terminal("PARTIDO"))
        self.assertFalse(any(x.endswith(":refs/heads/main") for x in self.lineas("pushes.log")))

    def test_suspension_en_lectura_final(self):
        self.hasta_fase(Certificado)
        self.final(2000, activo.ResultadoCI("pendiente"))
        self.final(2200, activo.ResultadoCI("ilegible", ilegible=True))
        self.final(6000, activo.ResultadoCI("pendiente"))
        self.assertEqual(self.estado().trenes[0].fase.certificado.ci_pendiente_desde, 5800)
        self.final(9400, activo.ResultadoCI("pendiente"))
        self.assertEqual(self.estado().pausa.detalle, "pre-aterrizaje:ci-sin-resultado")

    def test_rojo_reincidente_individual(self):
        for pr in (2, 3):
            (self.raiz / f"pr-cerrado-{pr}").touch()
        self.c.tick(100)
        self.certificar(3700, self.B)
        rojo = activo.ResultadoCI("rojo", ("check",))
        self.final(5200, rojo)
        self.c.tick(5320)
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.certificar(5440, self.B)
        self.final(7000, rojo)
        self.c.tick(7120)
        self.c.tick(7240)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("DEVUELTO"))
        with self.ledger() as ledger:
            self.assertEqual(ledger.db.execute(
                "SELECT count(*) FROM effects WHERE json_extract(payload,'$.tipo')='devolver'"
            ).fetchone()[0], 1)
        self.assertEqual(self.remoto(), self.B)

    def test_rojo_con_otra_solicitud_no_retira(self):
        self.hasta_fase(Certificado)
        self.final(2000, activo.ResultadoCI("rojo", ("check",)))
        with self.ledger() as ledger:
            fila, = ledger.outbox(activo.REPO)
            fallo = json.loads(fila["resultado"])
            fallo["observacion"]["ci_recibo"] = "github:otro"
            ledger.db.execute("UPDATE effect_results SET payload=? WHERE clave=?",
                              (json.dumps(fallo), fila["clave"]))
        self.c.tick(2120)
        # K1 y D2: el recibo del ACK no decide; el rojo vigente es la obligación
        # `rojo` y con main en B cierra la barrera sin enviar.
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.assertEqual(self.remoto(), self.B)
        self.assertFalse(recuperacion.envios_a_main(self))

    def test_rojo_no_descarta_envio_posible(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.final(2000, activo.ResultadoCI("rojo", ("check",)))
        # K3: el rojo se leyó antes del CAS y N no abrió ningún envío que forzar.
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.marcas(ledger, activo.REPO), [])
        self.c.tick(2120)
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.comando(self.fuente, "fetch", str(self.origen), tren.fase.C)
        self.push(tren.fase.C, "refs/heads/main")
        self.c.tick(2240)
        self.assertEqual(self.estado().trenes[0].fase, Terminal("REARMAR"))
        self.assertEqual(self.remoto(), tren.fase.C)
        self.assertFalse(recuperacion.envios_a_main(self))

    def acuse_sustituido(self, ambiguo=False):
        from dominio import Incierto, datos, efecto_promover
        tren = self.hasta_fase(activo.Promoviendo).trenes[0]
        cert = tren.fase.certificado
        efecto = efecto_promover(tren.id, 1)
        with self.ledger() as ledger:
            # Proyección histórica tras perder la relectura del ACK y volver
            # a ejecutar. El diario aún contiene el resultado original.
            fila, = ledger.outbox(activo.REPO)
            original = json.loads(fila["resultado"])
            if ambiguo:
                ledger.evento(activo.REPO, "efecto-resultado", 2100,
                              {"clave": efecto.clave, "resultado": original})
            marcas_envio.olvidar(ledger, activo.REPO, efecto.clave)
            ledger.iniciar_efecto(activo.REPO, efecto, 2200)
            original["observacion"]["main"] = datos(Incierto(cert.B, cert.C, "lectura-remota-fallida"))
            ledger.registrar_efecto(activo.REPO, efecto, 2200,
                                    dict(original, error="ejecucion-incompleta"))
        self.c.tick(2320)
        self.c.tick(2440)
        # K1: ni el acuse sustituido ni el histórico ambiguo deciden; main con C y
        # su árbol acredita la llegada, sin otro envío ni doble consumo.
        recuperacion.aterrizado_por_main(self, cert.C, inyectados=int(ambiguo))

    def test_acuse_sustituido_tras_dos_timeouts(self):
        self.acuse_sustituido()

    def test_acuse_historico_ambiguo_retiene(self):
        self.acuse_sustituido(ambiguo=True)

    def avisos(self, tipo):
        with self.ledger() as ledger:
            return [json.loads(p)["datos"] for p, in ledger.db.execute(
                "SELECT payload FROM effects WHERE json_extract(payload,'$.tipo')=?", (tipo,))]

    def rojo_guardado(self, hora=1300):
        self.hasta_fase(Certificado)
        self.final(hora, activo.ResultadoCI("rojo", ("check",)))
        tren = self.estado().trenes[-1]
        self.assertIsInstance(tren.fase, activo.Promoviendo)
        return tren

    def test_rojo_y_escritor_con_pausa_previa(self):
        tren = self.rojo_guardado()
        self.assertEqual(self.cli("pausa", "--motivo", "local", "--minutos", "1", ahora=1370)[0], 0)
        self.c.tick(1420)
        y = self.avance()
        self.c.tick(1430)
        estado = self.estado()
        self.assertEqual(estado.pausa.hasta, 1480)
        # K5: la pausa congela reducir; no hay pausa diferida ni rearme durante ella.
        self.assertIsNone(estado.pausa_diferida)
        self.assertIsInstance(estado.trenes[0].fase, activo.Promoviendo)
        self.comando(self.origen, "update-ref", "refs/heads/main", self.B, y)
        self.c.tick(1540)
        estado = self.estado()
        # Vencida la pausa, el rojo guardado cierra la barrera con main en B.
        self.assertEqual(estado.trenes[0].fase, Terminal("REARMAR"))
        self.assertTrue(all(e.rearme_ci == tren.id for e in estado.entradas))
        self.assertEqual(self.remoto(), self.B)
        self.assertFalse(recuperacion.envios_a_main(self))

    def test_reincidencia_y_escritor_de_lote(self):
        self.rojo_guardado()
        self.c.tick(1420)
        self.certificar(1540, self.B)
        self.final(3100, activo.ResultadoCI("rojo", ("check",)))
        y = self.avance()
        self.c.tick(3220)
        estado = self.estado()
        # En N el cierre de barrera con rojo nombra el tren (tren_externo).
        self.assertEqual(estado.pausa, Pausa("escritor-externo", main=y,
                                             tren_externo=estado.trenes[-1].id))
        self.assertEqual(estado.trenes[-1].fase, Terminal("PARTIDO"))
        self.assertTrue(all(e.partida for e in estado.entradas))

    def test_reincidencia_y_escritor_individual(self):
        for pr in (2, 3):
            (self.raiz / f"pr-cerrado-{pr}").touch()
        self.c.tick(100)
        self.certificar(3700, self.B)
        rojo = activo.ResultadoCI("rojo", ("check",))
        self.final(5200, rojo)
        self.c.tick(5320)
        self.certificar(5440, self.B)
        tren = self.estado().trenes[-1]
        self.assertTrue(tren.fase.ci.endswith(":tren/" + tren.id + "-ci-1"))
        self.final(7000, rojo)
        y = self.avance()
        # N cierra la barrera en el mismo tick: el rojo reincidente devuelve el
        # tren y el escritor externo queda como pausa, sin juicio intermedio
        # ni corte tras guardar el paso (Q).
        self.c.tick(7120)
        pausa = self.estado().pausa
        self.assertEqual((pausa.motivo, pausa.main, pausa.tren_externo), ("escritor-externo", y, tren.id))
        with self.ledger() as ledger:
            historia = ledger.estado(activo.REPO, historia=True)
        self.assertEqual(next(t.fase for t in historia.trenes if t.id == tren.id), Terminal("DEVUELTO"))
        self.assertEqual([a[:2] for a in self.avisos("devolver")], [[tren.id, tren.recibos[0]]])
        self.assertEqual(self.remoto(), y)
        self.assertFalse(any(x.endswith(":refs/heads/main") for x in self.lineas("pushes.log")))

    def desviar(self, hora, *, segunda=False, invalido=None):
        api = self.o.api
        vistas = []
        self.push(self.B, "refs/heads/release")

        def leer(ruta, *args, **kw):
            d = api(ruta, *args, **kw)
            if ruta.endswith("/pulls/1"):
                d["number"] = 1
                if vistas or not segunda:
                    d["base"]["ref"] = "release"
                    if invalido:
                        d.update(invalido)
                vistas.append((d["base"]["ref"], d["head"]["sha"]))
            return d

        with patch.object(self.o, "api", leer):
            self.c.tick(hora)
        destino = (invalido or {}).get("base", {}).get("ref", "release")
        self.assertEqual(vistas, [(rama, self.miembros[0][1])
                                  for rama in (["main", destino] if segunda else [destino])])

    def comprobar_desvio(self, recibo):
        for hora in range(1660, 3340, 120):
            self.c.tick(hora)
        self.assertEqual(self.estado().entradas[0].admision, Rechazado(Motivo.BASE))
        self.assertEqual(self.avisos("avisar-caducidad"), [[recibo]])
        head = self.miembros[0][1]
        self.assertNotEqual(self.comando(self.origen, "merge-base", head, "main"), head)

    def test_destino_al_recuperar_rojo(self):
        tren = self.rojo_guardado()
        self.desviar(1420)
        self.comprobar_desvio(tren.recibos[0])

    def test_destino_sobrevive_referencia_incierta(self):
        tren = self.rojo_guardado()
        with patch.object(self.c.git, "leer_ref", side_effect=FalloGit("lectura-remota-fallida")):
            self.desviar(1420, segunda=True)
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.c.tick(1540)
        self.comprobar_desvio(tren.recibos[0])

    def test_segunda_vista_con_intento_preparado_y_referencia_incierta(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        recuperacion.corte_tick(self, 1300, "antes-ejecutar", "promover")
        with patch.object(self.c.git, "leer_ref", side_effect=FalloGit("lectura-remota-fallida")):
            self.desviar(1420, segunda=True)
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.c.tick(1540)
        self.comprobar_desvio(tren.recibos[0])

    def test_llegada_prevalece_sobre_destino_y_rojo(self):
        tren = self.rojo_guardado()
        with patch.object(self.c.git, "leer_ref", side_effect=FalloGit("lectura-remota-fallida")):
            self.desviar(1420)
        candidato = tren.fase.certificado.C
        self.comando(self.fuente, "fetch", str(self.origen), candidato)
        self.push(candidato, "refs/heads/main")
        self.c.tick(1540)
        self.assertEqual(self.estado().trenes[0].fase, Terminal("ATERRIZADO"))
        self.assertFalse(self.avisos("avisar-caducidad"))
        self.assertFalse(self.avisos("devolver"))

    def segunda_vista(self, lectores, recuperar):
        self.o.paralelas = lectores
        self.c.config["recuperar_main"] = recuperar
        tren = self.hasta_fase(Certificado).trenes[0]
        self.desviar(1300, segunda=True)
        self.comprobar_desvio(tren.recibos[0])

    def test_segunda_vista_serie(self):
        self.segunda_vista(1, False)

    def test_segunda_vista_paralela(self):
        self.segunda_vista(8, True)

    def test_relectura_sin_identidad_o_solo_cambia_punta(self):
        self.hasta_fase(Certificado)
        for n, cambio in enumerate(({"number": 2}, {"number": True}, {"state": "unknown"},
                                    {"base": {"ref": "main", "sha": "f" * 40}})):
            self.desviar(1300 + n * 120, segunda=True, invalido=cambio)
            self.assertEqual(self.estado().entradas[0].admision, activo.Retenido(Motivo.INCIERTO))
            self.assertFalse(self.avisos("avisar-caducidad"))
            self.assertEqual(self.remoto(), self.B)

    def descargas_compartidas(self, rechazo=False, exito=False):
        if rechazo:
            self.hasta_fase(Certificado)
            hook = self.origen / "hooks/pre-receive"
            hook.write_text("#!/bin/sh\nexit 1\n")
            hook.chmod(0o700)
            self.c.tick(2000)
            hook.rename(self.raiz / "apartado")
            (self.raiz / "pr-cerrado-1").touch()
        else:
            tren = self.rojo_guardado(2000)
        y = self.avance()
        traer = self.c.git.traer
        descargas = []

        def descargar(ref, **kw):
            descargas.append(ref)
            if not exito or len(descargas) == 1:
                with patch.object(self.c.git, "remoto", str(self.raiz / "interrumpido")):
                    return traer(ref, **kw)
            return traer(ref, **kw)

        with patch.object(self.c.git, "traer", descargar):
            for hora, total in ((2120, 1), (2240, 2), (2480, 3), (2960, 4), (4000, 4)):
                self.c.tick(hora)
                self.assertEqual(descargas, [y] * total)
                if exito and hora == 2240:
                    self.assertIsNone(self.espera())
                    # En N el cierre de barrera con rojo nombra el tren (tren_externo).
                    self.assertEqual(self.estado().pausa, Pausa("escritor-externo", main=y,
                                                                tren_externo=tren.id))
                    return
                self.assertEqual(self.espera()["relecturas"], total - 1)
        self.assertTrue(self.espera()["retenida"])

    def test_descargas_rechazo_parcial(self):
        self.descargas_compartidas(rechazo=True)

    def test_descargas_rojo(self):
        self.descargas_compartidas()

    def test_descarga_acreditada_en_la_siguiente_reserva(self):
        self.descargas_compartidas(exito=True)

    def test_fallo_de_una_punta_no_oculta_otra(self):
        tren = self.rojo_guardado(2000)
        y = self.avance()
        z = self.commit({"comun": "base\n", "externo": "otra punta"}, (y,))
        traer = self.c.git.traer
        descargas = []

        def descargar(ref, **kw):
            descargas.append(ref)
            if ref == y:
                self.push(z, "refs/heads/main")
                raise FalloGit("lectura-remota-fallida")
            return traer(ref, **kw)

        with patch.object(self.c.git, "traer", descargar):
            self.c.tick(2120)
        self.assertEqual(descargas, [y, z])
        # En N el cierre de barrera con rojo nombra el tren (tren_externo).
        self.assertEqual(self.estado().pausa, Pausa("escritor-externo", main=z, tren_externo=tren.id))
        self.assertEqual(self.espera()["identidad"], y)

    def test_pausa_y_cuota_con_descarga_pendiente(self):
        tren = self.rojo_guardado()
        self.avance()
        with patch.object(self.c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")):
            self.c.tick(1420)
        with patch.object(self.o, "api", side_effect=LimiteGitHub("core", 2400)):
            with self.assertRaises(LimiteGitHub):
                self.c.tick(1540)
        espera = self.espera()
        self.assertEqual(espera["cuota_hasta"], 2400)
        self.assertEqual(self.cli("pausa", "--motivo", "local", ahora=1550)[0], 0)
        with patch.object(self.o, "api", side_effect=AssertionError("cuota")):
            self.c.tick(1560)
            self.assertEqual(self.estado().pausa.hasta, 1560 + 120 * 60)
            self.assertEqual(self.cli("pausa", "--motivo", "local", "--levantar", ahora=1570)[0], 0)
            self.c.tick(1580)
            self.assertIsNone(self.estado().pausa)
            self.assertEqual(self.espera(), espera)
            self.assertEqual(self.estado().trenes[-1], tren)
            self.c.config["recuperar_main"] = False
            self.c.tick(2400)
            self.assertEqual(self.espera(), espera)
        self.c.config["recuperar_main"] = True
        self.c.tick(2520)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        self.assertIsNone(self.espera())

    def test_pausa_local_antes_de_la_primera_lectura(self):
        tren = self.rojo_guardado()
        self.assertEqual(self.cli("pausa", "--motivo", "local", "--minutos", "1", ahora=1370)[0], 0)
        recuperacion.corte_tick(self, 1420, "paso-guardado", preparar=(sin_api,))
        with self.ledger() as ledger:
            self.assertIsNone(ledger.siguiente_decision(activo.REPO))
        self.assertEqual(self.estado().pausa.hasta, 1480)
        self.assertEqual(self.estado().trenes[-1], tren)
        self.c.tick(1540)
        self.assertEqual(self.estado().trenes[-1].fase, Terminal("REARMAR"))
        self.assertEqual(self.remoto(), self.B)

    def test_avance_al_guardar_el_rojo_con_reloj(self):
        tren = self.hasta_fase(Certificado).trenes[0]
        self.final(2000, activo.ResultadoCI("pendiente"))
        ci = self.o.ci
        consultas = []
        avances = []

        def leer(repo, commit, ref=None):
            if commit != tren.fase.C:
                return ci(repo, commit, ref)
            consultas.append(ref)
            return activo.ResultadoCI("rojo", ("check",)) if len(consultas) == 2 else activo.ResultadoCI("verde")

        def frontera(punto, efecto):
            if punto == "resultado-guardado" and efecto.tipo == "promover":
                avances.append(self.avance())

        with patch.object(self.o, "ci", leer):
            self.c.tick(2240, frontera)
        self.assertEqual(len(consultas), 2)
        self.assertEqual(avances, [self.remoto()])
        # En N el cierre de barrera con rojo nombra el tren (tren_externo).
        self.assertEqual(self.estado().pausa, Pausa("escritor-externo", main=avances[0],
                                                    tren_externo=tren.id))
        self.assertTrue(all(e.rearme_ci == tren.id for e in self.estado().entradas))

    def test_primera_descarga_parcial_con_orden_sin_rojo(self):
        self.hasta_fase(Certificado)
        y = self.avance()
        self.assertEqual(self.cli("pausa", "--motivo", "local", "--minutos", "1", ahora=1370)[0], 0)
        with patch.object(self.c.git, "traer", side_effect=FalloGit("lectura-remota-fallida")) as traer:
            self.c.tick(1420)
            traer.assert_called_once()
        self.assertEqual(self.espera()["identidad"], y)
        self.assertEqual(self.espera()["proxima"], 1540)
        with self.ledger() as ledger:
            self.assertIsNone(ledger.siguiente_decision(activo.REPO))
        self.assertEqual(self.estado().pausa.hasta, 1480)
        self.assertEqual(self.remoto(), y)
