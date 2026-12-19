"""Reinicio del carril en las fronteras entre lectura, ACK y consumo."""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

import test_vigencia as casos
import guardia
from dominio import (Certificado, EnBase, Pausa, Promoviendo, Rechazado, Terminal,
                     datos, efecto_promover)
from git_ops import FalloGit
from observador import LimiteGitHub
from test_activo import REPO
import marcas_envio
from test_recuperacion_main import (aterrizado_por_main, comprobar_ack, corte_tick, envios_a_main,
                                    reloj_del_gancho, retenida)


def morir_al_cancelar(c):
    import os
    from preaterrizaje import Previo
    patch.object(Previo, 'cancelar', side_effect=lambda *a: os._exit(83)).start()


class ReanudacionTests(unittest.TestCase):
    setUp = casos.VigenciaTests.setUp
    comando = casos.VigenciaTests.comando
    commit = casos.VigenciaTests.commit
    push = casos.VigenciaTests.push
    remoto = casos.VigenciaTests.remoto
    ledger = casos.VigenciaTests.ledger
    estado = casos.VigenciaTests.estado
    hasta_fase = casos.VigenciaTests.hasta_fase
    lineas = casos.VigenciaTests.lineas
    cli = casos.VigenciaTests.cli
    fallo_armado = casos.VigenciaTests.fallo_armado
    certificar = casos.VigenciaTests.certificar

    def adulterar(self, campo, cantidad):
        c = self.contexto
        # La prevalidación del ACK y su espera rigen sólo con la opción (FA-04).
        c.config['recuperar_main'] = True
        self.hasta_fase(Certificado)
        hook = self.origen / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o700)
        for n in range(cantidad):
            c.tick(2000 + 120 * n)
        vistas = c.observador.observar(self.estado(), 2400).prs
        if campo == 'prs':
            (self.raiz / 'apto-1.json').write_text('{}')
        hook.rename(self.raiz / 'rechazo')
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.estados(ledger, REPO), ['rechazado'] * cantidad)
            fila, = [f for f in ledger.outbox(REPO) if f['estado'] == 'resultado']
            ack = json.loads(fila['resultado'])
            ack['observacion'][campo] = datos(vistas) if campo == 'prs' else 0
            ledger.db.execute('UPDATE effect_results SET payload=? WHERE clave=?',
                              (json.dumps(ack), fila['clave']))
        for h in (2600, 2720):
            salida = c.tick(h)[1]
            self.assertEqual(salida.get('recuperacion_main', {}).get('causa'), 'identidad-discordante')
            self.assertEqual(self.remoto(), self.B)
        with self.ledger() as ledger:
            self.assertEqual(ledger.outbox(REPO)[0]['estado'], 'resultado')
            self.assertEqual(marcas_envio.estados(ledger, REPO), ['rechazado'] * cantidad)

    def test_ack_rechazos(self):
        self.adulterar('rechazos_push', 3)

    def test_ack_prs(self):
        self.adulterar('prs', 1)

    def historico(self, numerado=False):
        if numerado:
            estado = self.hasta_fase(casos.activo.Armado)
            with self.ledger() as ledger:
                ledger.guardar_paso(replace(estado, entradas=tuple(
                    replace(e, ci_ref_nueva=True) for e in estado.entradas)), (), 400)
        self.hasta_fase(Certificado)
        corte_tick(self, 2000, 'paso-guardado')
        with self.ledger() as ledger:
            marcas_envio.como_historico(ledger, REPO)
        estado = self.estado()
        tren = estado.trenes[0]
        self.assertIsInstance(tren.fase, Promoviendo)
        self.assertEqual(':tren/' in tren.fase.certificado.ci, numerado)
        return estado, tren

    def test_suite_con_reanudacion_historica(self):
        (self.raiz / 'suite-75').touch()
        self.hasta_fase(casos.activo.Corriendo)
        self.contexto.tick(self.estado().trenes[0].fase.esperar_hasta)
        _, tren = self.historico()
        self.contexto.tick(2120)
        self.assertEqual(self.remoto(), tren.fase.certificado.C)

    def test_sobrevivientes_historicos(self):
        (self.raiz / 'producto-rojo').write_text('causal: segundo PR')
        self.contexto.config['costo_suite_sana_s'] = 10000
        for h in range(1000, 4600, 120):
            self.contexto.tick(h)
            estado = self.estado()
            if len(estado.trenes) == 2 and isinstance(estado.trenes[-1].fase, Certificado):
                break
        self.assertIsInstance(estado.trenes[-1].fase, Certificado)
        corte_tick(self, h + 120, 'paso-guardado')
        with self.ledger() as ledger:
            marcas_envio.como_historico(ledger, REPO)
        self.contexto.tick(h + 240)
        self.assertEqual(self.remoto(), estado.trenes[-1].fase.C)

    def test_ack_ajeno_al_armado(self):
        c = self.contexto
        c.config['recuperar_main'] = True  # La prevalidación rige sólo con la opción.
        c.tick(100)
        with self.ledger() as ledger:
            fila, = [f for f in ledger.outbox(REPO) if f['estado'] == 'resultado']
            ack = json.loads(fila['resultado'])
            ack['observacion']['ci_candidato'] = 'verde'
            ledger.db.execute('UPDATE effect_results SET payload=? WHERE clave=?',
                              (json.dumps(ack), fila['clave']))
        with patch.object(c.observador, 'api', side_effect=AssertionError('consulta con ACK inválido')):
            salida = c.tick(220)[1]
        self.assertEqual(salida['recuperacion_main']['causa'], 'identidad-discordante')

    def test_prueba_anterior_al_intento(self):
        # Q validaba la prueba histórica con ledger.promocion. En N el ledger
        # importado no tiene marca y el intento nunca abierto puede enviarse.
        estado, tren = self.historico(True)
        cert = tren.fase.certificado
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.vigentes(ledger, REPO), {})
        self.contexto.tick(2120)
        self.assertEqual(self.remoto(), cert.C)

    def test_orden_invertido_no_autoriza(self):
        estado, tren = self.historico()
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(estado, trenes=(replace(tren, recibos=tren.recibos[::-1]),)), (), 2010)
        self.contexto.tick(2120)
        # K4: el histórico sin fila ejecutando se retira y vale el certificado
        # vigente (B, C, árbol); el orden de los recibos no lo cambia. Un envío.
        C = tren.fase.certificado.C
        self.assertEqual(self.remoto(), C)
        self.assertEqual(envios_a_main(self), [C + ':refs/heads/main'])

    def test_historico_sin_suite(self):
        estado, tren = self.historico()
        with self.ledger() as ledger:
            ledger.db.execute("DELETE FROM effect_results WHERE clave IN "
                              "(SELECT clave FROM effects WHERE json_extract(payload,'$.tipo')='iniciar-suite')")
        self.contexto.tick(2120)
        # K4: vale el certificado vigente aunque falte el resultado histórico de la suite.
        C = tren.fase.certificado.C
        self.assertEqual(self.remoto(), C)
        self.assertEqual(envios_a_main(self), [C + ':refs/heads/main'])

    def test_resultado_historico_ambiguo(self):
        from dominio import Incierto
        estado = self.hasta_fase(Promoviendo)
        cert = estado.trenes[0].fase.certificado
        with self.ledger() as ledger:
            fila, = ledger.outbox(REPO)
            llave = fila['clave']
            previo = json.loads(fila['resultado'])
            ledger.evento(REPO, 'efecto-resultado', 2001, {'clave': llave, 'resultado': previo})
            previo['observacion']['main'] = datos(Incierto(cert.B, cert.C, 'git-no-disponible'))
            previo['error'] = 'reconciliacion-incierta'
            marcas_envio.como_historico(ledger, REPO)
            ledger.db.execute("UPDATE outbox SET estado='fallido' WHERE clave=?", (llave,))
            ledger.db.execute('UPDATE effect_results SET payload=? WHERE clave=?', (json.dumps(previo), llave))
        self.contexto.tick(2120)
        # K4: el resultado histórico ambiguo no decide; main con C y su árbol
        # acredita la llegada sin otro envío ni doble consumo. La prueba
        # inyecta un `efecto-resultado` histórico (2001): el único nuevo es
        # el de la reconciliación.
        aterrizado_por_main(self, cert.C, inyectados=1)

    def test_dos_antecedentes(self):
        c = self.contexto
        cert = self.hasta_fase(Certificado).trenes[0].fase
        (self.raiz / 'rechazar-push').touch()
        c.tick(2000)
        c.tick(2120)
        corte_tick(self, 2240, 'paso-guardado')
        with self.ledger() as ledger:
            uno, dos, tres = marcas_envio.promovidas(ledger, REPO)
            marcas_envio.olvidar(ledger, REPO, dos)
        retenida(self, lambda: c.tick(2360))
        self.comando(self.fuente, 'fetch', str(self.origen), cert.C)
        punta = self.commit({'otro': 'cambio'}, (cert.C,))
        self.push(punta, 'refs/heads/main')
        c.tick(2480)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ATERRIZADO'))
        # K3 (U2): el antecedente olvidado se resolvió con EnBase y el CAS con lease
        # volvió a correr; el gancho rechazó los tres. Ninguno tuvo efecto en main.
        self.assertEqual(self.remoto(), punta)
        self.assertFalse(envios_a_main(self))
        with self.ledger() as ledger:
            self.assertEqual(marcas_envio.estados(ledger, REPO), ['rechazado'] * 3)
        for llave in (uno, dos, tres):
            comprobar_ack(self, llave)

    def cierre(self, paralelas, parcial):
        c = self.contexto
        c.config['recuperar_main'] = True
        c.observador.paralelas = paralelas
        tren = self.hasta_fase(Certificado).trenes[0]
        with patch.object(c.git, 'leer_ref', side_effect=FalloGit('lectura-remota-fallida')):
            c.tick(2000)
        c.git.ruta.rename(self.raiz / 'apartado')
        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')):
            self.assertEqual(c.tick(2120)[1]['recuperacion_main']['origen'], 'base')
        for pr, head in self.miembros:
            if parcial and pr == 3:
                continue
            if paralelas == 1:
                (self.raiz / f'pr-cerrado-{pr}').touch()
            else:
                nuevo = self.commit({'cambio': str(pr)}, (head,))
                self.push(nuevo, f'refs/pull/{pr}/head')
                c.config['miembros'][pr - 1][1] = nuevo
        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')) as traer:
            salida = c.tick(2360)[1]
            if parcial:
                self.assertEqual(salida['recuperacion_main']['relecturas'], 2)
                self.assertEqual(traer.call_count, 1)
            else:
                traer.assert_not_called()
                self.assertNotIn('recuperacion_main', salida)
        estado = self.estado()
        self.assertEqual(sum(isinstance(e.admision, Rechazado) for e in estado.entradas), 2 if parcial else 3)
        # D4: con main en B y sin envío, cerrar_barrera de N rearma con los
        # avisos de caducidad y sin pausa; no hay juicio que pedir.
        self.assertIsNone(estado.pausa)
        self.assertEqual(estado.trenes[0].fase, Terminal('REARMAR'))
        self.assertEqual(self.remoto(), self.B)
        with self.ledger() as ledger:
            avisos = [json.loads(f[0])['datos'][0] for f in ledger.db.execute('SELECT payload FROM effects')
                      if json.loads(f[0])['tipo'] == 'avisar-caducidad']
            self.assertCountEqual(avisos, tren.recibos[:2] if parcial else tren.recibos)
        if not parcial:
            c.tick(2480)
            self.assertIsNone(self.estado().pausa)
            self.assertEqual(self.remoto(), self.B)

    def test_cierre_serie(self):
        self.cierre(1, False)

    def test_head_paralelo(self):
        self.cierre(8, False)

    def test_cierre_parcial(self):
        self.cierre(8, True)

    def relevo(self, persiste):
        c = self.contexto
        c.config['recuperar_main'] = True
        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')):
            c.tick(100)
            nuevo = self.commit({'otro': 'nuevo'}, (self.miembros[0][1],))
            self.push(nuevo, 'refs/pull/1/head')
            c.config['miembros'][0][1] = nuevo
            with self.ledger() as ledger:
                ledger.entregar(replace(self.estado().entradas[0].entrega, head=nuevo), 180)
            for pr in ((2,) if persiste else (2, 3)):
                (self.raiz / f'pr-cerrado-{pr}').touch()
            espera = c.tick(220)[1].get('recuperacion_main')
            self.assertIsNotNone(espera)
            self.assertEqual((espera['desde'], espera['relecturas'], espera['proxima']),
                             (100, 1, 460) if persiste else (220, 0, 340))
            self.assertIn(self.estado().entradas[-1].entrega.recibo, espera['recibos'])
            with patch.object(c.observador, 'api', side_effect=AssertionError('prematura')):
                c.tick(221)

    def test_relevo_total(self):
        self.relevo(False)

    def test_relevo_parcial(self):
        self.relevo(True)

    def test_cuota_y_avance_antes_de_vencer(self):
        self.fallo_armado(horas=(100, 220, 460))
        c = self.contexto
        with patch.object(c.observador, 'api', side_effect=LimiteGitHub('core', 7100)):
            with self.assertRaises(LimiteGitHub):
                c.tick(3560)
        punta = self.commit({'comun': 'base', 'nuevo': 'avance'}, (self.B,))
        self.push(punta, 'refs/heads/main')
        with patch.object(c.observador, 'api', side_effect=AssertionError('antes de cuota')):
            for h in (4600, 4720, 7099):
                self.assertEqual(c.tick(h)[0], 75)
        c.tick(7100)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR'))
        self.certificar(7220, punta)

    def test_aborto_agotado(self):
        tren = self.fallo_armado(horas=(100, 220, 460, 940))
        with self.ledger() as ledger:
            ledger.guardar_paso(replace(self.estado(), pausa=Pausa('candidato-no-corresponde')), (), 1000)
        self.assertEqual(self.cli('juicio', '--tren', tren.id, '--decision', 'abortar',
                                  '--motivo', 'candidato obsoleto', ahora=1001)[0], 0)
        self.assertNotIn('recuperacion_main', self.contexto.tick(1002)[1])
        self.assertEqual(self.estado().trenes[0].fase, Terminal('ABORTADO'))
        self.certificar(1122, self.B)

    def test_agotada_y_reapertura(self):
        tren = self.fallo_armado(horas=(100, 220, 460, 940))
        with patch.object(self.contexto.observador, 'api', side_effect=AssertionError('cuarta lectura')):
            espera = self.contexto.tick(4600)[1]['recuperacion_main']
            self.assertEqual((espera['relecturas'], espera['retenida']), (3, True))
            self.assertIn('releer-main', espera['salida'])
            self.assertEqual(self.estado().trenes[0], tren)
        self.assertEqual(self.cli('releer-main', ahora=4700)[0], 0)
        self.contexto.tick(4700)
        self.assertEqual(self.estado().trenes[0].fase, Terminal('RELEGADO'))
        self.assertEqual(dict(self.estado().relegaciones_sin_atribucion), {1: 1, 2: 1, 3: 1})
        self.certificar(4820, self.B)

    def test_corte_entre_reconciliacion_y_terminal(self):
        c = self.contexto
        c.config['recuperar_main'] = True
        cert = self.hasta_fase(Certificado).trenes[0].fase
        corte_tick(self, 2000, 'envio-guardado', 'promover')
        # K3 (U2): el corte deja el envío guardado. N lee main y resuelve el
        # envío sin la espera de Q: C aterriza con un solo envío.
        c.tick(2120)
        c.tick(2240)
        aterrizado_por_main(self, cert.C)


class IntervencionesTests(casos.ContextoR1):
    retener_otro = casos.PausasTests.retener_otro
    llegada = casos.PausasTests.llegada

    def rechazo_real(self, activa):
        self.config['recuperar_main'] = activa
        self.preparar()
        self.modo('seguir')
        hook = self.origen / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\ncat >> rechazos.log\nexit 1\n')
        hook.chmod(0o700)
        self.hasta(lambda: self.estado().pausa is not None)
        self.assertEqual(self.estado().pausa, Pausa('promocion-rechazada'))
        self.assertEqual(self.pushes_main(), 3)
        (self.raiz / 'ci-pendiente').touch()
        self.juicio('reanudar')
        for _ in range(3):
            self.tick()
            self.assertTrue(self.estado().trenes[0].fase.reintento_autorizado)
            self.assertEqual(self.pushes_main(), 3)
        (self.raiz / 'ci-pendiente').rename(self.raiz / 'ci-recuperado')
        for _ in range(5):
            self.tick()
        self.assertEqual(self.pushes_main(), 4)
        cert = self.estado().trenes[0].fase.certificado
        self.assertEqual((self.origen / 'rechazos.log').read_text().splitlines(),
                         [f'{self.B} {cert.C} refs/heads/main'] * 4)
        self.assertEqual(self.estado().pausa, Pausa('promocion-rechazada'))
        self.assertFalse(self.estado().trenes[0].fase.reintento_autorizado)

    def test_rechazo_real(self):
        self.rechazo_real(True)

    def test_rechazo_real_apagada(self):
        self.rechazo_real(False)

    def externa(self, activa):
        self.config['recuperar_main'] = activa
        self.preparar()
        self.modo('seguir')
        corte_tick(self, 5000, 'envio-guardado', 'promover', preparar=(reloj_del_gancho, self.ahora))
        self.assertEqual(self.cli('pausa', '--motivo', 'manual', ahora=5001)[0], 0)
        self.hora_tick = 5002
        self.tick()
        with self.ledger() as ledger:
            origen = ledger.origen_pausa(REPO)
        manual = self.estado().pausa
        fase = self.estado().trenes[0].fase
        punta = self.commit({'otra': 'externo'}, (self.B,))
        self.push(punta, 'refs/heads/main')
        self.hora_tick = 5004
        self.tick()
        self.comando(self.origen, 'update-ref', 'refs/heads/main', self.B, punta)
        self.hora_tick = 5125
        self.tick()
        estado = self.estado()
        self.assertEqual(estado.pausa, manual)
        with self.ledger() as ledger:
            self.assertEqual(ledger.origen_pausa(REPO), origen)
        # C1 (opción A): la pausa congela el tren; el avance y retorno se
        # concilian al levantarla, como en test_conciliacion de N.
        self.assertEqual(estado.trenes[0].fase, fase)
        self.assertEqual(self.cli('pausa', '--levantar', '--motivo', 'seguir', ahora=5126)[0], 0)
        # El primer tick ejecuta la promoción pendiente, que lee main y ve el
        # escritor externo; el resultado se reduce en el tick siguiente.
        for self.hora_tick in (5130, 5250):
            self.tick()
            self.assertEqual(self.pushes_main(), 0)
        pausa = self.estado().pausa
        # El escritor se detecta en el resultado de promover; en N esa pausa
        # no lleva tren_externo (dominio.py, camino de EscritorExterno en reducir).
        self.assertEqual((pausa.motivo, pausa.main, pausa.tren_externo),
                         ('escritor-externo', punta, None))
        self.assertEqual(self.estado().trenes[0].fase, Terminal('REARMAR'))
        self.assertEqual(self.pushes_main(), 0)

    def test_externa_sin_juicio(self):
        self.externa(True)

    def test_externa_sin_opcion(self):
        self.externa(False)

    def guardia_historica(self, anticipada):
        self.retener_otro()
        self.pausar_con_cancelacion_fallida()
        lote = self.llegada()
        cache = {}
        original = guardia.leer(REPO, 5240, cache)['casos'][0]
        if anticipada:
            self.juicio('reanudar')
        with self.ledger() as ledger:
            foto = replace(ledger.estado(REPO, historia=True), tren_pausa=None, aparicion=None)
            ledger.evento(REPO, 'operativo', 5500, {'estado': datos(foto)})
            ledger.renovar_tick(foto, 184000)
        for previa in ({}, cache):
            caso = guardia.leer(REPO, 184000, previa)['casos'][0]
            cli = self.cli('estado', '--juicio')[1]['juicio']
            with self.ledger() as ledger:
                origen = ledger.origen_pausa(REPO)
            self.assertEqual(origen, (original['clave'], 5000))
            self.assertEqual((caso['clave'], caso['desde']), origen)
            racha = previa['pausa']
            self.assertEqual(casos.activo.clave('pausa', REPO, racha['origen']), origen[0])
            self.assertTrue(racha['huella'])
            self.assertEqual((cli['pausa_id'], cli['tren'], caso['tren']), (origen[0], lote, lote))
            # C1 (opción A): el tren sigue en Promoviendo y la pausa admite abortar.
            self.assertEqual(caso['admitidas'], {('reanudar', None), ('abortar', None)})
            self.assertFalse(caso['con_regla'] or caso['utiles'])
        if not anticipada:
            self.juicio('reanudar')
        self.hora_tick = 184001
        self.tick()
        self.assertIsNone(self.estado().pausa)
        self.assertEqual(self.pushes_main(), 0)
        with self.ledger() as ledger:
            historia = ledger.estado(REPO, operativo=True, historia=True)
            self.assertEqual([t.fase for t in historia.trenes if t.id == lote], [Terminal('ATERRIZADO')])
        comprobar_ack(self, self.llave)

    def test_guardia_historica(self):
        self.guardia_historica(False)

    def test_guardia_orden_previa(self):
        self.guardia_historica(True)

    def preparar_lecturas(self):
        from operativo import espera_lectura
        self.config['recuperar_main'] = True
        self.preparar()
        self.modo('esperar')
        self.tick()
        registro, pendiente = self.diario()[0]
        self.assertTrue(pendiente)
        self.assertFalse(registro.get('cancelacion_requerida'))
        ident = registro['solicitud']['id']
        espera = espera_lectura(5000, None, 'base', 'lectura-remota-fallida', self.B)
        espera['otras'] = [dict(origen='limpieza', causa='indisponible',
                                identidad=ident, apertura=registro['apertura'])]
        with self.ledger() as ledger:
            ledger.guardar_recuperacion(REPO, espera)
        return registro

    def test_cuota_tras_fallar_base(self):
        self.preparar_lecturas()
        c = self.contexto
        c.git.ruta.rename(self.raiz / 'apartado')
        with patch.object(c.git, 'traer', side_effect=FalloGit('lectura-remota-fallida')), \
                patch.object(c.observador, 'ci_candidato', side_effect=LimiteGitHub('core', 6000)):
            with self.assertRaises(LimiteGitHub):
                c.tick(5120)
        with self.ledger() as ledger:
            espera = ledger.recuperacion_main(REPO)
        self.assertEqual((espera['origen'], espera['relecturas'], espera['proxima']), ('base', 1, 6000))
        self.assertEqual(espera['otras'][0]['origen'], 'limpieza')

    def test_cuota_despues_de_base(self):
        self.preparar_lecturas()
        c = self.contexto
        with patch.object(c.observador, 'ci_candidato', side_effect=LimiteGitHub('core', 6000)):
            with self.assertRaises(LimiteGitHub):
                c.tick(5120)
        self.assertIn(self.B, c.observador.bases_leidas)
        with self.ledger() as ledger:
            espera = ledger.recuperacion_main(REPO)
        self.assertEqual((espera['origen'], espera['relecturas'], espera['proxima']), ('limpieza', 1, 6000))
        self.assertFalse(espera.get('otras'))

    def test_base_antes_de_cancelar(self):
        registro = self.preparar_lecturas()
        (self.raiz / 'pr-cerrado-1').touch()
        corte_tick(self, 5120, None, preparar=(morir_al_cancelar,))
        with self.ledger() as ledger:
            espera = ledger.recuperacion_main(REPO)
        self.assertEqual((espera['origen'], espera['apertura'], espera['relecturas'], espera['proxima']),
                         ('limpieza', registro['apertura'], 1, 5360))
        self.assertFalse(espera.get('otras'))
        self.contexto.tick(5360)
        with self.ledger() as ledger:
            self.assertIsNone(ledger.recuperacion_main(REPO))

    def test_reapertura_despues_de_observar(self):
        from preaterrizaje import Previo
        registro = self.preparar_lecturas()
        estado = self.estado()
        tren = estado.trenes[0]
        with self.ledger() as ledger:
            previo = Previo(ledger, self.contexto.git, self.config, lambda *a: None)
            self.assertTrue(previo.coherente(estado, tren))
            lectura = EnBase(self.B, tren.fase.certificado.C)
            nueva = dict(registro, apertura='otra')
            ledger.db.execute('UPDATE pre_aterrizajes SET payload=?', (json.dumps(nueva),))
            with patch.object(previo, 'llamar', side_effect=AssertionError('apertura nueva')):
                previo.resolver(estado, tren, lectura)
            self.assertEqual(previo.pendientes(REPO), [nueva])

    def test_cancelar_lectura_ajena(self):
        from preaterrizaje import Previo
        registro = self.preparar_lecturas()
        with self.ledger() as ledger:
            previo = Previo(ledger, self.contexto.git, self.config, lambda *a: None)
            with patch.object(previo, 'llamar', side_effect=AssertionError('lectura ajena')):
                self.assertFalse(previo.cancelar(registro, EnBase(self.B, 'f' * 40)))
        self.assertTrue(self.diario()[0][1])
