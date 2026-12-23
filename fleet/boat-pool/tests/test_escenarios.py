"""Contrato v2: las tres relajaciones acotadas de la autoridad y la operación sin editar al operador.

Boat doble, reloj controlado y entrada instalada. Cada relajación trae su
prueba negativa: TTL por encima del máximo, reserva insuficiente, límites que
suben lo disponible, emisor suspendido que envía tarde y corte en mitad de la poda.
"""
from contextlib import ExitStack
from copy import deepcopy
from itertools import product
from datetime import datetime, timezone
import json
import os
import socket
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

import test_cobertura as base
import test_pool as fixture
import admission as rules
import authority
import cobertura

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)
DOS = 'bx_abcdefgh'
CI = dict(nombre='ci-job-[0-9]+', tope=2, repo='ejemplo/ci', factor=2, cola_s=100,
          prueba='garantia-ci', sin_pendientes=True)
AJENA = dict(nombre='ajena', tope=1, repo='otro/repo', factor=2, cola_s=100,
             prueba='garantia-ajena', sin_pendientes=True)


class Escenario(base.Generator):
    # Consumo por segundo: el de la VM del pool viva (multiplicador 2).
    rate = 2

    def at(self, t, raw=None, **limits):
        """Reloj en NOW+t con consumo holgado: nunca menos que lo que las sesiones vivas gastan."""
        self.clock(NOW + t, raw=raw, consumed=self.rate * t, **limits)

    def tick(self, t):
        self.h.api.now = NOW + t
        (self.home / 'clock').write_text(str(NOW + t))

    def sync(self):
        """Lo que un proceso instalado avanzó: reloj y límites."""
        self.h.api.now = int((self.home / 'clock').read_text())
        self.h.api.limits = pool.read_json(self.home / 'limits')

    def cli(self, *args):
        proc = self.ledger.start(*args)
        out, err = proc.communicate(timeout=20)
        return proc.returncode, out.strip(), err.strip()

    def pedir(self, run, repo=fixture.REPO):
        return self.cli('pedir', '--repo', repo, '--corrida', run, '--clase', 'contract')

    def inside(self, *args):
        code, out, err = self.h.run_cli(*args)
        return code, (json.loads(out) if out.strip().startswith('{') else out), err

    def passed(self, t=None):
        if t is not None:
            self.at(t)
        code, status, err = self.inside('cobertura')
        self.assertEqual(code, 0, err)
        self.assertEqual(status['resultado'], 'publicado')
        return status

    def calls(self):
        path = self.home / 'calls-'
        return path.read_text().splitlines() if path.exists() else []

    def vm(self, identifier=VM):
        return pool.read_json(self.h.api.path)[identifier]

    def with_policies(self, raw, **policies):
        self.operator['politicas'] = policies
        for owner, policy in policies.items():
            bound = self.operator['externos'][owner]
            bound['incluidos'] = max(bound['incluidos'], policy['tope'] * policy['factor'] * 9100)
        self.declare()
        return raw

    def authority_pool(self):
        p = pool.Pool(pool.read_json(self.h.config_file), self.h.state, boat_factory=self.h.api.factory,
                      now=lambda: self.h.api.now, sleep=self.h.api.sleep, notify=self.h.notices.append,
                      wake_launcher=lambda *_: None, probe_runner=self.h.fake_probe)
        vm = p.vms[NAME]
        vm.id, vm.prepared, vm.apt = vm.registration(self.h.api.now)
        return p, vm

    def renew(self, vm, p, seconds):
        return lambda: p.boat.renew_lifetime(vm, seconds)


    def roomy(self):
        """Con un cargo del mes de USD 36.80 en vez de 136.80: margen para un TTL máximo bajo el tope de USD 250."""
        for row in self.operator['movimientos']:
            if row['id'] == 'b':
                row['usd'] = '36.80'
        self.declare()


class Expansiones(Escenario):
    """Relajación 1: POST/PATCH con TTL acotado y el peor caso reservado antes de enviar."""

    def test_tope_mensual_de_sen(self):
        # El mes ya lleva USD 249.80 de cargos: no cabe el peor caso de un TTL máximo.
        self.inaugurate(raw=231400)
        self.passed(200)
        p, vm = self.authority_pool()
        with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente: tope mensual'):
            p.authority.expansion(vm, 'renew', pool.TTL_MAX)
        self.assertEqual(self.book()['expansions'], {})

    def test_ttl_por_encima_del_maximo(self):
        self.roomy()
        self.inaugurate(raw=231400)
        self.passed(200)
        p, vm = self.authority_pool()
        with self.assertRaisesRegex(rules.Denied, 'por encima del máximo de 10800 s'):
            p.authority.expansion(vm, 'renew', pool.TTL_MAX + 1)
        self.assertEqual(self.book()['expansions'], {})
        ticket = p.authority.expansion(vm, 'renew', pool.TTL_MAX)
        item, = self.book()['expansions'].values()
        self.assertEqual((item['seconds'], item['state']), (2 * (pool.TTL_MAX + 100), 'pendiente'))
        self.assertEqual(ticket.send(self.renew(vm, p, pool.TTL_MAX))['archiveAfter'],
                         pool.stamp(NOW + 200 + pool.TTL_MAX))

    def test_reserva_insuficiente_no_envia(self):
        self.inaugurate()
        self.passed(200)
        free = min(self.book()['projection']['cycles'].values())
        p, vm = self.authority_pool()
        ttl = free // 2 - 100 + 1
        before = len(self.h.api.calls)
        with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente: crédito incluido'):
            p.authority.expansion(vm, 'renew', ttl)
        self.assertFalse([c for c in self.h.api.calls[before:] if c[0] in ('POST', 'PATCH')])
        self.assertEqual(self.book()['expansions'], {})

    def test_emisor_suspendido_sigue_contado_y_no_envia_tarde(self):
        self.inaugurate()
        self.passed(200)
        free = min(self.book()['projection']['cycles'].values())
        p, vm = self.authority_pool()
        ttl = free // 2 - 100
        first = p.authority.expansion(vm, 'renew', ttl // 2)
        # Mientras el emisor está suspendido su reserva cuenta: no cabe otra igual.
        with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente'):
            p.authority.expansion(vm, 'renew', ttl)
        # Una pasada no la libera: el proceso vive y Boat no muestra el cambio.
        self.passed(230)
        self.assertEqual([e['state'] for e in self.book()['expansions'].values()], ['pendiente'])
        self.h.api.now = first.deadline
        sent = []
        with self.assertRaisesRegex(rules.Denied, 'plazo local de la expansión vencido'):
            first.send(lambda: sent.append(1))
        self.assertEqual((sent, self.book()['expansions']), ([], {}))

    def test_envio_que_llega_tarde_queda_reservado_hasta_la_parada(self):
        self.roomy()
        self.inaugurate(raw=231400)
        self.passed(200)
        p, vm = self.authority_pool()
        ticket = p.authority.expansion(vm, 'renew', pool.TTL_MAX)

        def suspended_after_check():
            # El emisor pasó el plazo local y quedó suspendido con la petición en vuelo.
            self.h.api.now += 600
            with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente'):
                p.authority.expansion(vm, 'renew', pool.TTL_MAX)
            return p.boat.renew_lifetime(vm, pool.TTL_MAX)
        ticket.send(suspended_after_check)
        item, = self.book()['expansions'].values()
        self.assertEqual((item['state'], item['hasta']), ('respondida', NOW + 800 + pool.TTL_MAX))
        # El corte siguiente proyecta el plazo nuevo: la reserva sigue abierta, sin restarse dos veces.
        self.passed(900)
        self.assertEqual(len(self.book()['expansions']), 1)
        self.assertEqual(self.published()['sesiones'][VM]['fin'], NOW + 800 + pool.TTL_MAX + 100)
        # Boat demuestra el fin del efecto: parada con stoppedAt posterior a la respuesta.
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 1000))
        self.passed(1100)
        self.assertEqual(self.book()['expansions'], {})

    def test_emisor_muerto_sin_cambio_en_boat_libera_tras_el_peor_caso(self):
        self.inaugurate(raw=231400)
        self.passed(200)
        p, vm = self.authority_pool()
        # Un plazo que Boat todavía no muestra: archiveAfter < creada + ttl.
        p.authority.expansion(vm, 'renew', 9000)
        self.assertEqual(len(self.book()['expansions']), 1)
        with patch.object(authority, 'pid_alive', return_value=False):
            # La muerte del emisor no basta: la petición pudo salir y Boat aplicarla tarde.
            self.passed(260)
            item, = self.book()['expansions'].values()
            self.assertEqual(item['muerto'], NOW + 260)
            self.passed(5000)
            self.assertEqual(len(self.book()['expansions']), 1)
            # Boat archiva la VM en su plazo viejo; la reserva sigue hasta el peor caso.
            self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 9000))
            end = 260 + authority.APPLY_MARGIN + 9000 + 100
            self.clock(NOW + end - 1, consumed=2 * 9000)
            self.passed()
            self.assertEqual(len(self.book()['expansions']), 1)
            self.clock(NOW + end, consumed=2 * 9000)
            self.passed()
        self.assertEqual(self.book()['expansions'], {})

    def test_alargue_sin_expansion_no_pasa(self):
        self.inaugurate()
        self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + 9100))
        self.at(200)
        self.rejected('plazo alargado sin expansión del libro')

    def corte_durante_el_arranque(self, raw=600000, respuesta=0, perdida=False, corte=True, ttl=9000):
        """La VM dos arranca en 80 y un corte anota su primer plazo antes de que quede lista.

        Boat aplica el arranque al recibirlo; su respuesta llega `respuesta` segundos después, o se pierde.
        """
        self.rate = 4
        self.roomy()
        self.inaugurate(raw=raw)
        self.clock(NOW + 80, consumed=2 * 80)  # Hasta el POST sólo factura la primera.
        p, vm = self.authority_pool()
        dos = p.vms['vm-dos']
        dos.id, dos.prepared, dos.apt = dos.registration(self.h.api.now)
        ticket = p.authority.expansion(dos, 'resume', ttl)

        def envio():
            result = p.boat.power(dos, 'resume', ttl=ttl)
            self.h.api.now += respuesta
            if perdida:
                raise OSError('respuesta perdida')
            return result
        if perdida:
            with self.assertRaises(OSError):
                ticket.send(envio)
        else:
            ticket.send(envio)
        if corte:
            with patch.object(authority, 'pid_alive', return_value=not perdida):
                self.passed(100 + respuesta)
        return p, vm

    def lista(self, plazo):
        """La VM dos queda lista con un plazo que Boat da con milisegundos."""
        self.h.api.sandbox(DOS, state='ready', archiveAfter=pool.stamp(NOW + plazo).replace('Z', '.100Z'))

    def test_plazo_que_crece_al_quedar_lista_la_vm(self):
        # Reservada en 80: el conteo nuevo empieza en 130.1 o en 500.1, a 420 s de una respuesta en 80.1.
        for lista in (130, 80 + pool.RESUME_TIMEOUT):
            with self.subTest(lista=lista):
                self.setUp()
                self.corte_durante_el_arranque()
                self.lista(lista + 9000)
                self.at(lista + 1)
                code, out, err = self.pedir('tras-arranque', repo='ejemplo/dos')
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)['id'], DOS)
                self.assertFalse(self.book()['blocked'])
                self.passed(lista + 60)
                session, = (row for row in self.book()['sessions'].values() if row['vm'] == DOS)
                self.assertEqual(session['end'], NOW + lista + 9001 + 100)

    def test_plazo_que_crece_mas_que_lo_reservado_no_pasa(self):
        # El gasto corre desde 80, llegue cuando llegue la respuesta: el máximo no puede moverse con ella.
        for caso in (dict(), dict(respuesta=30), dict(respuesta=30, perdida=True)):
            with self.subTest(**caso):
                self.setUp()
                self.corte_durante_el_arranque(**caso)
                item, = self.book()['expansions'].values()
                self.assertEqual(item['respondida'], NOW + (80 if not caso else 130 if caso.get('perdida') else 110))
                self.lista(80 + authority.RECOUNT - 1 + 9000)
                self.passed(150)
                session, = (row for row in self.book()['sessions'].values() if row['vm'] == DOS)
                self.assertLessEqual(2 * (session['end'] - NOW - 80), item['seconds'])
                self.lista(80 + authority.RECOUNT + 9000)
                self.at(210)
                self.rejected('plazo alargado sin expansión del libro')

    def test_primer_plazo_tardio_se_paga_una_vez(self):
        for emisor in ('vivo', 'remoto', 'muerto', 'respondida'):
            with self.subTest(emisor=emisor), patch.object(authority, 'pid_alive', return_value=emisor == 'vivo'):
                self.setUp()
                p, vm = self.corte_durante_el_arranque(raw=211960, perdida=emisor != 'respondida', corte=False)
                auth = p.authority
                if emisor == 'remoto':
                    book = self.book()
                    next(iter(book['expansions'].values()))['host'] = 'otro'
                    auth.commit(book)
                self.lista(9560)
                self.at(561)
                self.assertEqual(min(self.book()['projection']['cycles'].values()), 19960)
                with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente: crédito incluido'):
                    auth.expansion(vm, 'renew', 300)
                auth.expansion(vm, 'renew', 299)
                item, = (i for i in auth.load()['expansions'].values() if i['vm'] == DOS)
                self.assertEqual((item['hasta'] - NOW, item['seconds'], item['micro']), (9561, 19162, 191620))
                self.at(562)
                auth.reserve(vm, self.vm(), 'vigilar')
                self.assertIn(item, auth.load()['expansions'].values())
                self.lista(9561)
                with self.assertRaises(rules.Refresh):
                    auth.reserve(vm, self.vm(), 'vigilar')
                self.rejected('plazo alargado sin expansión del libro')
                self.lista(9560)
                self.passed(570)
                self.assertEqual(self.published()['sesiones'][DOS]['fin'], NOW + 9661)
                self.assertFalse(auth.load()['blocked'])

    def test_renovacion_sin_cambio_no_confirma_el_patch(self):
        self.inaugurate(raw=231400)
        self.at(200)
        p, vm = self.authority_pool()
        p.authority.expansion(vm, 'renew', 8800)
        with patch.object(authority, 'pid_alive', return_value=False):
            self.passed(260)
            item, = self.book()['expansions'].values()
            self.assertEqual((item['state'], item['seconds']), ('pendiente', 17800))
            self.assertEqual(self.saldo(p.authority), (17800, 178000, 0))
            self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + 9110))
            self.passed(320)
        item, = self.book()['expansions'].values()
        self.assertEqual((item['state'], item['seconds']), ('respondida', 18020))

    def test_plazo_que_crece_antes_de_quedar_lista_la_vm(self):
        # Boat puede mostrar el segundo conteo mientras la VM aún arranca: su reserva ya lo cubre.
        self.corte_durante_el_arranque(corte=False)
        self.h.api.sandbox(DOS, state='provisioning', archiveAfter=pool.stamp(NOW + 130 + 9000))
        self.passed(140)
        item, = self.book()['expansions'].values()
        self.assertEqual((item['hasta'], item['conteo_s']), (NOW + 130 + 9000, authority.RECOUNT))

    def heredar(self, auth, **cambios):
        """Deja la única expansión como la escribe la versión instalada: sin margen ni términos."""
        book = auth.load()
        (key, item), = book['expansions'].items()
        for field in ('conteo_s', 'factor', 'rate'):
            item.pop(field, None)
        paid = 2 * (item['ttl'] + item['cola_s'])
        item.update(dict(dict(seconds=paid, micro=10 * paid), **cambios))
        auth.commit(book)
        return key, item

    def ajena_sin_plazo(self):
        self.operator['garantias'][base.ALIEN] = dict(AJENA, tipo='large', sin_plazo=True)
        self.h.api.sandbox(base.ALIEN, name='ajena', type='large', billingMultiplier=2, archiveAfter=None)

    def test_libro_v2_sin_margen_y_ajena_sin_plazo(self):
        for perdida in (False, True):
            with self.subTest(perdida=perdida):
                self.setUp()
                self.operator['garantias']['vm-dos']['cola_s'] = 600
                self.ajena_sin_plazo()
                p, _ = self.corte_durante_el_arranque(perdida=perdida, corte=False)
                self.rate = 6
                auth = p.authority
                self.heredar(auth)
                self.assertEqual(self.saldo(auth), (19200, 192000, 1))
                with patch.object(authority, 'pid_alive', return_value=False):
                    self.passed(100)
                data = self.published()
                self.assertEqual(data['sesiones'][base.ALIEN]['fin'], data['vigente_hasta'] + authority.HORIZON + 100)
                self.assertEqual(self.saldo(auth), (0, 0, 0))
                self.lista(9130)
                self.at(150)
                self.rejected('plazo alargado sin expansión del libro')

    def test_v2_sin_fila_paga_el_primer_exceso_sin_abrir_margen(self):
        p, vm = self.corte_durante_el_arranque(corte=False)
        auth = p.authority
        self.heredar(auth, hasta=NOW + 9082)
        self.at(131)
        self.lista(9130)
        auth.reserve(vm, self.vm(), 'vigilar')
        self.assertEqual(self.saldo(auth), (18302, 183020, 1))
        # Vuelve a faltar la fecha dentro de la ventana: la reserva sigue entera y sólo espera la que arranca.
        self.at(150)
        self.h.api.sandbox(DOS, state='provisioning', archiveAfter=None)
        auth.reserve(vm, self.vm(), 'vigilar')
        self.assertEqual(self.saldo(auth), (18302, 183020, 1))
        with self.assertRaises(rules.Refresh):
            auth.reserve(p.vms['vm-dos'], self.vm(DOS), 'vigilar')
        self.rejected('sin archiveAfter')
        self.at(151)
        self.lista(9131)
        with self.assertRaises(rules.Refresh):
            auth.reserve(vm, self.vm(), 'vigilar')
        self.assertFalse(auth.load()['blocked'])

    def test_v2_con_fecha_por_debajo_del_ttl(self):
        # Boat respondió un segundo menos que el TTL pedido. El segundo importe no lo explican sus términos.
        for seconds, valido in ((18200, True), (18201, False)):
            with self.subTest(seconds=seconds):
                self.setUp()
                p, vm = self.corte_durante_el_arranque(corte=False)
                auth = p.authority
                key, item = self.heredar(auth, hasta=NOW + 9079, seconds=seconds)
                self.h.api.sandbox(DOS, archiveAfter=pool.stamp(NOW + 9079))
                self.at(90)
                if not valido:
                    with self.assertRaisesRegex(rules.Denied, 'importe de expansión sin acreditar'):
                        auth.reserve(vm, self.vm(), 'vigilar')
                    self.assertEqual(auth.load()['expansions'][key], item)
                    continue
                auth.reserve(vm, self.vm(), 'vigilar')
                self.assertEqual(self.saldo(auth), (18200, 182000, 1))
                self.passed(100)
                self.assertEqual(self.saldo(auth), (0, 0, 0))

    def test_actualizar_desde_un_corte_con_el_horizonte_anterior(self):
        # La versión instalada proyectaba la VM sin plazo 480 s menos, y su generación era otra.
        self.ajena_sin_plazo()
        anterior = authority.HORIZON - authority.RECOUNT
        with patch.object(authority, 'HORIZON', anterior), patch.object(cobertura, 'HORIZON', anterior), \
                patch.object(authority.Authority, 'installation', return_value=rules.digest('anterior')), \
                patch.object(self, 'generate', lambda *args: self.inside('cobertura', *args)[1:]):
            p, vm = self.corte_durante_el_arranque(corte=False)
            self.rate = 6
            self.passed(100)
        auth = p.authority
        self.heredar(auth)
        data = self.published()
        self.assertEqual(data['sesiones'][base.ALIEN]['fin'], data['vigente_hasta'] + anterior + 100)
        self.at(110)
        with self.assertRaises(rules.Denied):
            auth.reserve(vm, self.vm(), 'vigilar')
        self.assertFalse(auth.load()['blocked'])
        self.passed(160)
        data = self.published()
        self.assertEqual(data['sesiones'][base.ALIEN]['fin'], data['vigente_hasta'] + authority.HORIZON + 100)
        self.assertEqual(self.saldo(auth), (0, 0, 0))
        auth.reserve(vm, self.vm(), 'vigilar')
        auth.expansion(vm, 'renew', 300)

    def test_arranque_sin_credito_para_el_segundo_conteo_no_sale(self):
        # Alcanza para 2 × (9000 + 100) y no para los 480 s que puede crecer el plazo.
        with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente: crédito incluido'):
            self.corte_durante_el_arranque(raw=211159)
        self.assertEqual((self.h.writes(), self.book()['expansions']), ([], {}))

    def test_el_corte_del_arranque_guarda_credito_para_el_segundo_conteo(self):
        # 211160 es lo justo; 160 más por lo que el doble gasta de sobra antes de que arranque la VM dos.
        p, vm = self.corte_durante_el_arranque(raw=211160 + 160)
        with self.assertRaisesRegex(rules.Denied, 'reserva insuficiente: crédito incluido'):
            p.authority.expansion(vm, 'renew', 300)
        self.lista(80 + pool.RESUME_TIMEOUT + 9000)
        self.passed(80 + pool.RESUME_TIMEOUT + 60)
        self.assertFalse(self.book()['blocked'])

    def saldo(self, auth):
        a = auth.validate(auth.load(), auth.sample())
        return a.seconds, a.micro, a.starts

    def test_el_resto_se_suelta_con_la_vm_lista(self):
        p, vm = self.corte_durante_el_arranque()
        auth = p.authority
        self.lista(9130)
        self.at(131)
        self.assertEqual(self.book()['projection']['starts'], 1)
        self.assertEqual(self.saldo(auth), (960, 9600, 0))
        self.assertEqual(auth.reserve(p.vms['vm-dos'], self.vm(DOS), 'vigilar')[1], NOW + 9080)
        self.passed(560)
        self.assertEqual(self.saldo(auth), (858, 8580, 0))
        self.passed(561)
        self.assertEqual(self.saldo(auth), (0, 0, 0))

    def test_un_plazo_que_nadie_paga_no_suelta_el_margen(self):
        p, vm = self.corte_durante_el_arranque()
        auth = p.authority
        self.lista(9560)  # Con milisegundos: 9561, uno más de lo pagado.
        self.at(561)
        antes = auth.load()
        with self.assertRaises(rules.Refresh):
            auth.reserve(vm, self.vm(), 'vigilar')
        self.assertEqual(auth.load(), antes)
        # Parada sin corte: lo que gastó pasado el corte anterior sigue reservado para las demás.
        self.h.api.sandbox(DOS, state='archived', stoppedAt=pool.stamp(NOW + 570))
        self.at(571)
        self.assertEqual(self.saldo(auth), (960, 9600, 0))

    def test_el_plazo_que_crece_no_gasta_otro_arranque_diario(self):
        p, vm = self.corte_durante_el_arranque(corte=False)
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 90))
        limits = deepcopy(self.ledger.data['limites'])
        limits['starts']['day'].update(remaining=101, used=139)  # Uno más que la reserva diaria de 100.
        self.at(100, limits=deepcopy(limits))
        self.passed()
        self.assertEqual(self.book()['projection']['starts'], 1)
        self.lista(9130)
        self.at(140, limits=deepcopy(limits))
        p.authority.expansion(vm, 'resume', 300)
        self.assertEqual(self.saldo(p.authority), (960 + 2 * 880, 9600 + 17600, 1))

    def test_matriz_de_arranque(self):
        # Cada caso parte del mismo libro y comprueba las dos puertas, la publicación y la cabecera.
        for fila in (False, True):
            self.setUp()
            p, vm = self.corte_durante_el_arranque(corte=fila)
            auth, dos = p.authority, p.vms['vm-dos']
            original, corte = auth.load(), self.published()
            emisores = ('vivo', 'remoto', 'muerto', 'respondida')
            fechas = (9080, 9131, 9560, 9561, 'ayer', None, 'omitida')
            for emisor, estado, fecha in product(emisores, sorted(rules.LIVE | rules.TRANSIT), fechas):
                with self.subTest(fila=fila, emisor=emisor, estado=estado, fecha=fecha), \
                        patch.object(authority, 'pid_alive', return_value=emisor == 'vivo'):
                    book = deepcopy(original)
                    item, = book['expansions'].values()
                    if emisor != 'respondida':
                        item.update(state='pendiente', respondida=None, hasta=None)
                    if emisor == 'remoto':
                        item['host'] = 'otro'
                    auth.commit(book)
                    pool.atomic_json(auth.proof, corte)
                    self.at(561 if fecha == 9561 else 560)
                    vms = pool.read_json(self.h.api.path)
                    vms[DOS]['state'] = estado
                    legible = isinstance(fecha, int)
                    if fecha == 'omitida':
                        vms[DOS].pop('archiveAfter', None)
                    else:
                        vms[DOS]['archiveAfter'] = pool.stamp(NOW + fecha) if legible else fecha
                    pool.atomic_json(self.h.api.path, vms)
                    publicable = legible and not (fila and fecha > 9560)
                    if publicable or not fila:
                        auth.reserve(vm, self.vm(), 'vigilar')
                        auth.expansion(vm, 'renew', 300)
                    else:
                        with self.assertRaises(rules.Refresh):
                            auth.reserve(vm, self.vm(), 'vigilar')
                        with self.assertRaises(rules.Refresh):
                            auth.expansion(vm, 'renew', 300)
                    if fila and publicable and estado in rules.LIVE:
                        auth.reserve(dos, self.vm(DOS), 'vigilar')
                    else:
                        with self.assertRaises(rules.Refresh):
                            auth.reserve(dos, self.vm(DOS), 'vigilar')
                    antes = auth.load()
                    code, status, err = self.inside('cobertura')
                    if publicable:
                        self.assertEqual(code, 0, err)
                        self.assertEqual(self.published()['sesiones'][DOS]['fin'], NOW + fecha + 100)
                    else:
                        self.assertEqual((code, status['resultado']), (75, 'rechazado'))
                        self.assertEqual(auth.load(), antes)
                    self.assertFalse(auth.load()['blocked'])
                    arranque, = (i for i in auth.load()['expansions'].values() if i['vm'] == DOS)
                    self.assertEqual(arranque['seconds'], 19162 if publicable and fecha == 9561 else 19160)
                    if emisor in ('remoto', 'vivo'):
                        self.assertEqual(arranque['state'], 'pendiente')

    def test_sin_fecha_solo_espera_la_que_arranca(self):
        # Un arranque heredado reservó 18 200 sin margen: no gana los 480 s, pero tampoco frena a las demás.
        for heredado, reserva, excede in ((False, 19160, 301), (True, 18200, 781)):
            with self.subTest(heredado=heredado):
                self.setUp()
                p, vm = self.corte_durante_el_arranque(raw=211960, corte=False)
                auth = p.authority
                if heredado:
                    self.heredar(auth)
                self.h.api.sandbox(DOS, archiveAfter=None)
                self.at(150)
                auth.reserve(vm, self.vm(), 'vigilar')
                self.assertEqual(self.saldo(auth), (reserva, 10 * reserva, 1))
                with self.assertRaisesRegex(rules.Denied, 'crédito incluido'):
                    auth.expansion(vm, 'renew', excede)
                with self.assertRaises(rules.Refresh):
                    auth.reserve(p.vms['vm-dos'], self.vm(DOS), 'vigilar')
                self.rejected('sin archiveAfter')
                self.at(561)
                with self.assertRaises(rules.Refresh):
                    auth.expansion(vm, 'renew', 299)
                self.assertFalse(auth.load()['blocked'])
                self.lista(9130)
                self.passed(570)
                auth.reserve(p.vms['vm-dos'], self.vm(DOS), 'vigilar')

    def test_respuesta_directa_sin_fecha_se_completa_aun_con_emisor_vivo(self):
        p, _ = self.corte_durante_el_arranque(perdida=True, corte=False)
        auth = p.authority
        key, = auth.load()['expansions']
        self.at(90)
        auth.answered(key, {'sandbox': {}})
        item = auth.load()['expansions'][key]
        self.assertEqual((item['respondida'], item['hasta']), (NOW + 90, None))
        self.lista(9130)
        self.passed(150)
        item = auth.load()['expansions'][key]
        self.assertEqual((item['state'], item['hasta']), ('respondida', NOW + 9131))
        self.assertEqual(self.saldo(auth), (858, 8580, 0))

    def test_renovacion_recibida_sin_fecha_prima_sobre_el_crecimiento_del_arranque(self):
        p, _ = self.corte_durante_el_arranque()
        auth, dos = p.authority, p.vms['vm-dos']
        self.h.api.sandbox(DOS, state='ready')
        self.at(150)
        recibida, perdida = (auth.expansion(dos, 'renew', 9000).key for _ in range(2))
        auth.answered(recibida, {'sandbox': {}})
        self.h.api.sandbox(DOS, archiveAfter=pool.stamp(NOW + 9150))
        self.passed(160)
        items = auth.load()['expansions']
        self.assertEqual((items[recibida]['state'], items[recibida]['hasta']), ('respondida', NOW + 9150))
        # La que no tuvo respuesta conserva sus 18 200, y el arranque los 410 s que aún puede crecer.
        self.assertEqual((items[perdida]['state'], items[perdida]['hasta']), ('pendiente', None))
        self.assertEqual(self.saldo(auth), (820 + 18200, 8200 + 182000, 0))

    def test_renovaciones_respondidas_pagan_una_vez_el_tramo_comun(self):
        self.roomy()
        self.inaugurate(raw=600000)
        p, vm = self.authority_pool()
        auth = p.authority
        for t in (200, 300):
            self.at(t)
            auth.expansion(vm, 'renew', 9000).send(self.renew(vm, p, 9000))
        # El corte llega a 9100; las renovaciones, con su cola, a 9300 y a 9400.
        self.at(310)
        self.assertEqual(self.saldo(auth), (600, 6000, 0))
        self.assertEqual(len(auth.load()['expansions']), 2)
        self.passed(360)
        self.assertEqual([i['hasta'] for i in auth.load()['expansions'].values()], [NOW + 9300])
        self.assertEqual(self.saldo(auth), (0, 0, 0))

    def test_tramo_comun_con_un_corte_entre_la_reserva_y_el_arranque(self):
        self.rate = 4
        self.roomy()
        self.inaugurate(raw=600000)
        self.at(80)
        p, _ = self.authority_pool()
        auth, dos = p.authority, p.vms['vm-dos']
        dos.id, dos.prepared, dos.apt = dos.registration(self.h.api.now)

        def envio():
            self.passed(100)
            self.at(110)
            return p.boat.power(dos, 'resume', ttl=9000)
        auth.expansion(dos, 'resume', 9000).send(envio)
        self.h.api.sandbox(DOS, state='ready')
        self.passed(120)
        row = self.published()['sesiones'][DOS]
        self.assertEqual((row['inicio'], row['fin']), (NOW + 100, NOW + 9210))
        # Los 20 s anteriores a la fila y los 450 que aún puede crecer.
        self.assertEqual(self.saldo(auth), (940, 9400, 0))
        self.at(200)
        auth.expansion(dos, 'renew', 9000).send(self.renew(dos, p, 9000))
        self.at(210)
        self.assertEqual(self.saldo(auth), (940, 9400, 0))
        self.passed(620)
        # Vencido el margen queda el prefijo, que ningún corte proyecta.
        self.assertEqual(self.saldo(auth), (40, 400, 0))

    def test_plazo_que_no_prueba_ninguna_renovacion(self):
        # Aplicada antes de reservarse, o atribuible a cualquiera de las dos: nadie queda respondida.
        for renovaciones, plazo in ((((200, 9000),), 9100), (((200, 9000), (300, 8900)), 9200)):
            with self.subTest(plazo=plazo), patch.object(authority, 'pid_alive', return_value=False):
                self.setUp()
                self.roomy()
                self.inaugurate(raw=600000)
                p, vm = self.authority_pool()
                for t, ttl in renovaciones:
                    self.at(t)
                    p.authority.expansion(vm, 'renew', ttl)
                self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + plazo))
                self.at(310)
                with self.assertRaises(rules.Refresh):
                    p.authority.reserve(vm, self.vm(), 'vigilar')
                self.rejected('plazo alargado sin expansión del libro')
                self.assertEqual([i['state'] for i in p.authority.load()['expansions'].values()],
                                 ['pendiente'] * len(renovaciones))

    def test_info_ilegible_y_saldo_no_bloquean(self):
        p, vm = self.corte_durante_el_arranque()
        auth = p.authority
        self.at(140, raw=590000)
        with self.assertRaises(rules.Refresh):
            auth.reserve(p.vms['vm-dos'], dict(self.vm(DOS), state='ready', archiveAfter='ayer'), 'vigilar')
        self.h.api.sandbox(DOS, archiveAfter='ayer')
        with self.assertRaises(rules.Refresh):
            auth.reserve(vm, self.vm(), 'vigilar')
        self.assertFalse(auth.load()['blocked'])

    def test_renovar_conserva_el_arranque_hasta_que_el_corte_lo_absorbe(self):
        for crece, resto in ((False, 120), (True, 20)):
            with self.subTest(crece=crece):
                self.setUp()
                p, vm = self.corte_durante_el_arranque(corte=False)
                auth, dos = p.authority, p.vms['vm-dos']
                self.lista(9130)
                self.at(500)
                auth.expansion(dos, 'renew', 9000).send(self.renew(dos, p, 9000))
                self.at(510)
                # Los dos enteros: ni el tramo de 80 a 500 ni el arranque diario están en un corte.
                self.assertEqual(self.saldo(auth), (19160 + 18200, 191600 + 182000, 1))
                self.passed(550)
                # Hasta 560 el plazo aún puede crecer a 9560, 60 s más que el renovado.
                self.assertEqual(self.saldo(auth), (120, 1200, 0))
                if crece:
                    self.lista(9549)
                    self.at(551)
                    auth.reserve(vm, self.vm(), 'vigilar')
                self.passed(560)
                self.assertEqual(self.saldo(auth), (resto, 10 * resto, 0))
                self.passed(620)
                self.assertEqual(self.saldo(auth), (0, 0, 0))
                if not crece:
                    self.assertEqual([i['action'] for i in auth.load()['expansions'].values()], ['renew'])

    def test_reenvio_no_confirma_otra_pendiente(self):
        self.ledger.data['limites']['starts']['day'].update(remaining=102, used=138)
        p, vm = self.corte_durante_el_arranque(perdida=True, corte=False)
        auth, dos = p.authority, p.vms['vm-dos']
        self.h.api.sandbox(DOS, state='archived')
        self.at(200)
        auth.expansion(dos, 'resume', 9000).send(lambda: p.boat.power(dos, 'resume', ttl=9000))
        self.lista(9600)
        self.at(601)
        with patch.object(authority, 'pid_alive', return_value=False):
            auth.reserve(vm, self.vm(), 'vigilar')
            self.passed(681)
        self.assertEqual(self.saldo(auth), (19160, 191600, 1))
        antigua = min(auth.load()['expansions'].values(), key=lambda i: i['creada'])
        self.assertEqual(antigua['state'], 'pendiente')

    def test_parada_entre_cortes_y_desaparicion(self):
        for externa, desaparece in product((0, 1000), (False, True)):
            with self.subTest(externa=externa, desaparece=desaparece):
                self.setUp()
                self.operator['externos']['otros']['incluidos'] = externa
                p, vm = self.corte_durante_el_arranque(raw=210960 + externa, corte=False)
                auth = p.authority
                vms = pool.read_json(self.h.api.path)
                if desaparece:
                    del vms[DOS]
                else:
                    vms[DOS].update(state='archived', stoppedAt=pool.stamp(NOW + 300))
                pool.atomic_json(self.h.api.path, vms)
                self.clock(NOW + 310, consumed=620 + 440)
                auth.reserve(vm, self.vm(), 'vigilar')
                with self.assertRaisesRegex(rules.Denied, 'crédito incluido'):
                    auth.expansion(vm, 'renew', 301)
                self.assertEqual(self.saldo(auth), (19160, 191600, 1))
                self.passed(360)
                self.assertEqual(auth.load()['expansions'], {})

    def test_apagado_usa_plazo_fisico_y_solo_su_vm(self):
        p, vm = self.corte_durante_el_arranque(ttl=200)
        auth, dos = p.authority, p.vms['vm-dos']
        otra = auth.expansion(vm, 'renew', 1000)
        pendiente = auth.load()['expansions'][otra.key]
        self.lista(330)
        self.tick(331)  # Todavía quedan 229 s de margen económico.
        with self.assertRaisesRegex(rules.Denied, 'registro de apagado incompatible'):
            auth.before_stop(dos, dict(id='tarde'))
        self.tick(150)
        with patch.object(authority, 'pid_alive', return_value=False):
            auth.before_stop(dos, dict(id='ahora'))
        self.assertEqual(auth.load()['expansions'][otra.key], pendiente)
        self.assertIn('ahora', auth.load()['effects'])
        self.assertIn(NOW + 331, [i['hasta'] for i in auth.load()['expansions'].values()])

    def test_el_primer_exceso_se_fija_aunque_se_niegue_o_pida_corte(self):
        for salida in ('saldo', 'corte'):
            with self.subTest(salida=salida):
                self.setUp()
                p, vm = self.corte_durante_el_arranque(raw=211960, corte=False)
                auth = p.authority
                self.lista(9560)
                self.at(561)
                if salida == 'saldo':
                    with self.assertRaisesRegex(rules.Denied, 'crédito incluido'):
                        auth.expansion(vm, 'renew', 300)
                else:
                    with self.assertRaises(rules.Refresh):
                        auth.reserve(p.vms['vm-dos'], self.vm(DOS), 'vigilar')
                self.lista(9561)
                self.at(562)
                with self.assertRaises(rules.Refresh):
                    auth.expansion(vm, 'renew', 298)
                self.rejected('plazo alargado sin expansión del libro')
                book = auth.load()
                item, = book['expansions'].values()
                self.assertEqual((item['hasta'], item['seconds']), (NOW + 9561, 19162))
                self.assertEqual((book['blocked'], book['cutoff']), (False, NOW))

    def test_toda_salida_sin_publicar_fija_el_primer_exceso(self):
        for salida in ('vigilar', 'denegada', 'ilegible'):
            with self.subTest(salida=salida):
                self.setUp()
                self.ledger.data['limites']['starts']['day'].update(remaining=102, used=138)
                self.roomy()
                self.h.api.sandbox(VM, state='archived')
                self.inaugurate(raw=212124)
                self.clock(NOW + 80)
                p, vm = self.authority_pool()
                auth, dos = p.authority, p.vms['vm-dos']
                dos.id, dos.prepared, dos.apt = dos.registration(self.h.api.now)
                auth.expansion(dos, 'resume', 9000).send(lambda: p.boat.power(dos, 'resume', ttl=9000))

                def mira():
                    if salida == 'vigilar':
                        self.assertFalse(auth.reserve(vm, self.vm(), 'vigilar'))
                    elif salida == 'ilegible':
                        with patch.dict(self.h.api.limits, last24hUsageSeconds=0.5), \
                                self.assertRaisesRegex(rules.Denied, 'libro o comprobante no disponible'):
                            auth.expansion(vm, 'resume', 9000)
                    else:
                        with self.assertRaisesRegex(rules.Denied, 'estado sin expansión'):
                            auth.expansion(vm, 'renew', 300)
                self.lista(9560)
                self.clock(NOW + 561, consumed=2 * 481)
                mira()
                book = auth.load()
                item, = book['expansions'].values()
                self.assertEqual((item['hasta'], item['seconds']), (NOW + 9561, 19162))
                self.assertFalse(book['blocked'])
                # Sin nada nuevo que guardar, el libro se lee una vez y no cambia.
                with patch.object(auth, 'load', wraps=auth.load) as load:
                    mira()
                load.assert_called_once()
                self.assertEqual(auth.load(), book)
                # Con 9562 como primer exceso quedarían los 19160 justos de este arranque.
                self.lista(9561)
                self.clock(NOW + 562, consumed=2 * 482)
                with self.assertRaises(rules.Refresh):
                    auth.expansion(vm, 'resume', 9000)
                self.assertEqual(auth.load(), book)

    def test_un_arranque_pendiente_liquida_hasta_su_limite_reservado(self):
        # Reservado en 80: 9000 de TTL y 480 de margen pagan hasta 9560.
        for plazo in (9560, 9561):
            with self.subTest(plazo=plazo):
                self.setUp()
                self.corte_durante_el_arranque(perdida=True, corte=False)
                self.passed(100)
                self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 9000))
                self.h.api.sandbox(DOS, state='archived', stoppedAt=pool.stamp(NOW + 9600),
                                   archiveAfter=pool.stamp(NOW + plazo))
                if plazo == 9560:
                    self.passed(9660)
                    book = self.book()
                    row, = (r for k, r in book['settled'].items() if book['sessions'][k]['vm'] == DOS)
                    # La sesión nace en el corte asentado, no en la reserva.
                    self.assertEqual((row['through'], row['seconds'], row['closed']), (NOW + 9600, 19200, True))
                else:
                    self.at(9660)
                    self.rejected('no cuadra: archiveAfter')
                item, = self.book()['expansions'].values()
                self.assertEqual((item['state'], item['hasta'], item['seconds']), ('pendiente', NOW + 9080, 19160))

    def test_renovacion_no_se_atribuye_despues_del_margen_de_aplicacion(self):
        self.inaugurate(raw=231400)
        self.at(200)
        p, vm = self.authority_pool()
        p.authority.expansion(vm, 'renew', 8800)
        with patch.object(authority, 'pid_alive', return_value=False):
            self.passed(260)
            self.at(861)
            self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + 9661))
            with self.assertRaises(rules.Refresh):
                p.authority.reserve(vm, self.vm(), 'vigilar')
            self.rejected('plazo alargado sin expansión del libro')

    def test_seco_y_deficit_con_primer_plazo_tardio(self):
        p, _ = self.corte_durante_el_arranque(corte=False)
        self.lista(9560)
        self.at(561)
        antes = p.authority.load()
        self.assertEqual(self.inside('cobertura', '--seco')[1]['resultado'], 'publicaria')
        self.assertEqual(p.authority.load(), antes)
        self.at(562, raw=200000)
        status, _ = self.generate(expected=75)
        self.assertEqual(status['resultado'], 'deficit')
        book = p.authority.load()
        self.assertTrue(book['blocked'])
        self.assertEqual(next(iter(book['expansions'].values()))['seconds'], 19162)


class Limites(Escenario):
    """Relajación 2: límites monótonos en el sentido del consumo."""

    def ci_activity(self, t, extra=600):
        limits = json.loads(json.dumps(self.h.api.limits))
        limits['last24hUsageSeconds'] += extra
        self.at(t, limits=limits)

    def test_e06_actividad_ci_no_cierra_pedir(self):
        self.inaugurate()
        self.passed(200)
        self.ci_activity(260)
        code, _, err = self.pedir('tras-actividad-ci')
        self.assertEqual(code, 0, err)
        self.assertFalse(self.book()['blocked'])

    def test_e06b_vigilar_no_apaga_vm_cubierta(self):
        self.h.config['vms'][0]['inactividad_min'] = None
        self.h.save()
        self.inaugurate()
        self.passed(200)
        self.ci_activity(300)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertNotIn(('POST', '/sandboxes/' + VM + '/stop', None), self.h.api.calls)
        self.assertEqual(self.vm()['state'], 'ready')
        self.assertFalse(self.book()['blocked'])

    def test_limites_que_suben_lo_disponible(self):
        self.inaugurate()
        self.passed(200)
        cut = self.h.api.limits
        raised = json.loads(json.dumps(cut))
        raised['subscriptionRemainingSeconds'] += 1
        packs = dict(json.loads(json.dumps(cut)), packBalanceSeconds=cut['packBalanceSeconds'] + 1)
        wallet = dict(json.loads(json.dumps(cut)), wallet=dict(balanceDollars=cut['wallet']['balanceDollars'] + 1))
        plan = dict(json.loads(json.dumps(cut)), sandboxPlanDollars=200)
        cycle = dict(json.loads(json.dumps(cut)), subscriptionCurrentPeriodEnd='2026-12-02T00:00:00Z')
        rate = dict(json.loads(json.dumps(cut)), creditSecondsPerDollar=cut['creditSecondsPerDollar'] - 1)
        cap = dict(json.loads(json.dumps(cut)), maxActiveSandboxes=cut['maxActiveSandboxes'] + 1)
        tariff = json.loads(json.dumps(cut))
        tariff['overagePrices']['vmHourDollars'] += 0.01
        cases = [(raised, 'saldo incluido sin explicar por consumo'),
                 (packs, 'saldo prepagado sin explicar por consumo'),
                 (wallet, 'saldo del monedero sin explicar por consumo'),
                 (plan, 'límites cambiaron fuera del consumo'),
                 (cycle, 'límites cambiaron fuera del consumo'),
                 (rate, 'límites cambiaron fuera del consumo'),
                 (cap, 'límites cambiaron fuera del consumo'),
                 (tariff, 'límites cambiaron fuera del consumo')]
        for i, (changed, fragment) in enumerate(cases):
            with self.subTest(fragment=fragment, cambio=changed):
                # Cada caso parte de un corte nuevo: el rechazo deja el libro pendiente de conciliar.
                t = 260 + 100 * i
                self.passed(t)
                limits = json.loads(json.dumps(self.h.api.limits))
                limits.update({k: v for k, v in changed.items() if v != cut[k]})
                self.tick(t + 30)
                self.h.api.limits = limits
                pool.atomic_json(self.home / 'limits', limits)
                code, _, err = self.pedir('sube-' + str(len(fragment)))
                self.assertEqual(code, 75)
                self.assertIn(fragment, err)
        # El consumo que el corte ya cubre sí pasa.
        end = 260 + 100 * len(cases)
        self.passed(end)
        self.at(end + 60)
        code, _, err = self.pedir('consumo')
        self.assertEqual(code, 0, err)


class Medianoche(Escenario):
    """A-03: el corte de las 00:00 no deja a vigilar ni a pedir con el comprobante vencido."""

    def start_near(self, before):
        start = base.MIDNIGHT - 300
        self.shift(start)
        self.inaugurate(at=start)
        self.clock(base.MIDNIGHT - before, consumed=2 * (300 - before))

    def test_e03_pasada_anclada_a_medianoche(self):
        self.h.config['vms'][0]['inactividad_min'] = None
        self.h.save()
        self.start_near(120)
        # El doble consume lo que gasta la VM mientras la pasada espera.
        (self.home / 'consumo').write_text('2')
        status, _ = self.generate()
        self.assertEqual((status['corte'], status['vigente_hasta']), (base.MIDNIGHT + 1, base.MIDNIGHT + 901))
        self.sync()
        self.tick(30 + base.MIDNIGHT - NOW)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.vm()['state'], 'ready')
        self.assertNotIn(('POST', '/sandboxes/' + VM + '/stop', None), self.h.api.calls)
        self.assertFalse(self.book()['blocked'])
        self.assertTrue(self.grant()['arriendo'])

    def test_e03b_vigilar_y_pedir_con_corte_vencido(self):
        self.h.config['vms'][0]['inactividad_min'] = None
        self.h.save()
        self.start_near(300)
        # Ninguna pasada en los últimos 240 s: a las 00:00:30 el corte venció.
        self.clock(base.MIDNIGHT + 30, consumed=660)
        code, _, err = self.inside('vigilar')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.vm()['state'], 'ready')
        self.assertFalse(self.book()['blocked'])
        # pedir corta por su cuenta y concede.
        code, _, err = self.pedir('medianoche')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.published()['corte'], base.MIDNIGHT + 30)

    def test_concesion_que_cruza_la_medianoche_espera_el_corte_del_dia(self):
        self.start_near(20)
        grant, publish, moved = authority.Authority.grant, authority.Authority.publish, []

        def crossing(auth, *args):
            if moved:
                return grant(auth, *args)
            self.clock(base.MIDNIGHT + 2, consumed=604)

            def publishing(other, initial):
                try:
                    grant(auth, *args)
                except pool.Denied as rejected:
                    moved.append(rejected)
                return publish(other, initial)
            with patch.object(authority.Authority, 'publish', publishing):
                code, _, err = self.inside('cobertura')
            self.assertEqual(code, 0, err)
            raise moved[0]
        with patch.object(authority.Authority, 'grant', crossing):
            code, out, err = self.inside(*self.h.args())
        self.assertEqual((code, len(moved)), (0, 1), err)
        self.assertEqual(out['id'], VM)


class Operacion(Escenario):
    """A-01, A-05/B-02 y pedir: un día sin editar operador.json tras la declaración inicial."""
    # Holgado: hasta cinco sesiones vivas de multiplicador 2 a la vez.
    rate = 10

    def setUp(self):
        super().setUp()
        self.roomy()  # El margen de 0.19 del doble no cubre un arranque de 0.1916.

    def cross(self, hook, after):
        """Publica otro corte la primera vez que se cruza `hook` tras el arranque del escenario."""
        original, crossed = getattr(authority.Authority, hook), []

        def crossing(auth, *args):
            if crossed:
                # Cada lectura posterior cuesta un segundo: dos cortes no comparten hora.
                self.at(self.h.api.now - NOW + 1)
            result = original(auth, *args) if after else None
            if not crossed and self.h.api.now == NOW + 80:
                crossed.append(True)
                self.at(90)
                self.generate()
            return result if after else original(auth, *args)
        return patch.object(authority.Authority, hook, crossing), crossed

    def test_corte_al_conceder_no_enciende_otra_vm(self):
        self.h.config['vms'].pop()
        self.h.add_vm('vm-dos', DOS, remote_state='archived')
        self.h.save()
        self.inaugurate(raw=600000)
        self.at(80)
        crossing, crossed = self.cross('grant', False)
        with crossing:
            code, out, err = self.inside(*self.h.args(), '--esperar', '300')
        self.assertEqual((code, crossed), (0, [True]), err)
        self.assertEqual((out['id'], self.h.writes()), (VM, []))

    def test_corte_al_conceder_conserva_el_candado_de_la_vm(self):
        self.h.config['vms'].pop()
        self.h.add_vm('vm-dos', DOS, remote_state='archived')
        self.h.save()
        self.inaugurate(raw=600000)
        self.at(80)
        crossing, crossed = self.cross('grant', False)
        generate = self.generate

        def busy():
            # Como `estado`, espera el candado de la VM y lo retiene mientras consulta Boat.
            with pool.lock(self.h.state / 'vms' / NAME / 'lock'):
                time.sleep(1)
        rival = threading.Thread(target=busy)
        self.addCleanup(rival.join)

        def generate_with_rival():
            rival.start()
            time.sleep(0.2)
            return generate()
        with crossing, patch.object(self, 'generate', generate_with_rival):
            code, out, err = self.inside(*self.h.args(), '--esperar', '300')
        self.assertEqual((code, crossed), (0, [True]), err)
        self.assertEqual((out['id'], self.h.writes()), (VM, []))

    def cuts(self, hook, count):
        """Publica otro corte tras cada una de las primeras `count` lecturas hechas dentro de `hook`."""
        sample, step = authority.Authority.sample, getattr(authority.Authority, hook)
        inside, made = [], []

        def stepping(auth, *args):
            inside.append(True)
            try:
                return step(auth, *args)
            finally:
                inside.pop()

        def sampling(auth):
            if made and not inside:
                # Cada lectura posterior cuesta un segundo: dos cortes no comparten hora.
                self.at(self.h.api.now - NOW + 1)
            result = sample(auth)
            if inside and len(made) < count:
                made.append(True)
                inside.clear()
                self.at(self.h.api.now - NOW + 5)
                self.generate()
                inside.append(True)
            return result
        return patch.multiple(authority.Authority, sample=sampling, **{hook: stepping}), made

    def test_varios_cortes_al_financiar_no_descartan_la_vm(self):
        self.h.config['vms'].pop()
        self.h.add_vm('vm-dos', DOS, remote_state='archived')
        self.h.save()
        self.inaugurate(raw=600000)
        self.at(80)
        cutting, made = self.cuts('reserve', 2)
        with cutting:
            code, out, err = self.inside(*self.h.args())
        self.assertEqual((code, len(made)), (0, 2), err)
        self.assertEqual((out['id'], self.h.writes()), (VM, []))

    def test_cortes_sin_fin_al_financiar_no_encienden_otra_vm(self):
        self.h.config['vms'].pop()
        self.h.add_vm('vm-dos', DOS, remote_state='archived')
        self.h.save()
        self.inaugurate(raw=600000)
        self.at(80)
        cutting, made = self.cuts('reserve', 99)
        with cutting:
            code, _, err = self.inside(*self.h.args(), '--esperar', '300')
        self.assertEqual((code, len(made)), (75, pool.REFUND_MAX + 2), err)
        self.assertEqual(self.h.writes(), [])
        self.assertFalse(self.book()['blocked'])

    def test_varios_cortes_al_encender_dejan_un_solo_arranque(self):
        self.inaugurate(raw=600000)
        self.at(80)
        cutting, made = self.cuts('expansion', 2)
        args = list(self.h.args())
        args[2] = 'ejemplo/dos'
        with cutting:
            code, out, err = self.inside(*args)
        self.assertEqual((code, len(made)), (0, 2), err)
        self.assertEqual([call[1] for call in self.h.writes()], ['/sandboxes/' + DOS + '/resume'])

    def test_corte_al_encender_vuelve_a_confirmar(self):
        self.inaugurate(raw=600000)
        self.at(80)
        cutting, made = self.cuts('expansion', 1)
        asked = []

        def confirm(_):
            asked.append(True)
            if made:
                raise pool.WakeSkipped
        control = pool.Pool(pool.read_json(self.h.config_file), self.h.state, boat_factory=self.h.api.factory,
                            now=lambda: self.h.api.now)
        vm, = (item for item in control.candidates() if item.id == DOS)
        with cutting, pool.lock(vm.path / 'lock'), self.assertRaises(pool.WakeSkipped):
            control.send_power(vm, 'resume', before_resume=confirm)
        self.assertEqual((len(asked), self.h.writes(), self.book()['expansions']), (2, [], {}))

    def resume_dos(self, started=None, before_resume=None):
        control = pool.Pool(pool.read_json(self.h.config_file), self.h.state, boat_factory=self.h.api.factory,
                            now=lambda: self.h.api.now)
        vm, = (item for item in control.candidates() if item.id == DOS)
        marker = vm.path / 'operacion.json'
        if started is not None:
            when = pool.stamp(started)
            pool.atomic_json(marker, dict(id='previa', sandbox_id=DOS, accion='resume', desde=when, inicio=when))
        with pool.lock(vm.path / 'lock'):
            control.send_power(vm, 'resume', before_resume=before_resume)
        return pool.read_json(marker)

    def slow_confirm(self, seconds):
        """La segunda confirmación, ya con la expansión reservada, tarda `seconds` en obtener su candado."""
        asked = []

        def confirm(_):
            asked.append(True)
            if len(asked) == 2:
                self.at(self.h.api.now - NOW + seconds)
        return confirm

    def test_reanudacion_que_vence_al_confirmar_no_se_reenvia(self):
        self.inaugurate(raw=600000)
        self.at(80)
        started = self.h.api.now - pool.RESUME_TIMEOUT + 1
        with self.assertRaisesRegex(pool.BoatError, pool.POWER_UNCONFIRMED):
            self.resume_dos(started, self.slow_confirm(2))
        self.assertEqual((self.h.writes(), self.book()['expansions']), ([], {}))
        marker = pool.read_json(self.h.state / 'vms' / 'vm-dos' / 'operacion.json')
        self.assertEqual((marker['id'], marker['desde']), ('previa', pool.stamp(started)))

    def test_boleto_que_vence_al_confirmar_no_deja_marca_de_arranque(self):
        self.inaugurate(raw=600000)
        self.at(80)
        with self.assertRaisesRegex(rules.Denied, 'no se envió'):
            self.resume_dos(before_resume=self.slow_confirm(61))
        self.assertEqual((self.h.writes(), self.book()['expansions']), ([], {}))
        self.assertFalse((self.h.state / 'vms' / 'vm-dos' / 'operacion.json').exists())

    def test_corte_al_encender_cuenta_el_plazo_desde_el_envio(self):
        self.inaugurate(raw=600000)
        self.at(80)
        cutting, made = self.cuts('expansion', 2)
        with cutting:
            marker = self.resume_dos()
        self.assertEqual(len(made), 2)
        self.assertEqual(marker['desde'], pool.stamp(self.h.api.now))
        self.assertEqual(marker['inicio'], marker['desde'])

    def test_corte_al_reenviar_conserva_el_inicio(self):
        self.inaugurate(raw=600000)
        self.at(80)
        cutting, made = self.cuts('expansion', 1)
        with cutting:
            marker = self.resume_dos(NOW - 20)
        self.assertEqual(len(made), 1)
        self.assertEqual((marker['desde'], marker['inicio']), (pool.stamp(self.h.api.now), pool.stamp(NOW - 20)))

    def test_reanudacion_que_vence_durante_el_corte_no_se_reenvia(self):
        self.inaugurate(raw=600000)
        self.at(80)
        cutting, made = self.cuts('expansion', 1)
        with cutting, self.assertRaisesRegex(pool.BoatError, pool.POWER_UNCONFIRMED):
            self.resume_dos(NOW + 83 - pool.RESUME_TIMEOUT)
        self.assertEqual((len(made), self.h.writes(), self.book()['expansions']), (1, [], {}))

    def test_reanudacion_que_vence_al_reservar_libera_la_expansion(self):
        self.inaugurate(raw=600000)
        self.at(80)
        expansion = authority.Authority.expansion

        def slow(auth, *args):
            ticket = expansion(auth, *args)
            self.at(85)
            return ticket
        with patch.object(authority.Authority, 'expansion', slow), \
                self.assertRaisesRegex(pool.BoatError, pool.POWER_UNCONFIRMED):
            self.resume_dos(NOW + 83 - pool.RESUME_TIMEOUT)
        self.assertEqual((self.h.writes(), self.book()['expansions']), ([], {}))

    def prepare_waits(self):
        """Una preparación de la primera VM entra en la fila: va por delante de cualquier otro turno."""
        path = pool.private_dir(self.h.state / 'espera') / 'prep.json'
        now = self.h.api.now
        pool.atomic_json(path, dict(
            turno='prep', repo=fixture.REPO, corrida='prep', clase='preparar', vm=NAME, prioridad='preparar',
            orden=time.time_ns(), host=socket.gethostname(), pid=os.getpid(), descartadas=[],
            desde=pool.stamp(now), vence=pool.stamp(now + 600)))
        return path

    def cross_with_prepare(self, hook, after):
        """Como `cross`, con una preparación que entra en la fila mientras se publica el corte."""
        crossing, crossed = self.cross(hook, after)
        generate = self.generate

        def generate_with_prepare():
            self.prepare_waits()
            return generate()
        both = ExitStack()
        both.enter_context(crossing)
        both.enter_context(patch.object(self, 'generate', generate_with_prepare))
        return both, crossed

    def after_funding(self, change):
        """`change` ocurre una vez, justo después de financiar y sin corte nuevo."""
        fund, pending = pool.Pool.fund, [change]

        def funding(*args):
            funded = fund(*args)
            if pending:
                pending.pop()()
            return funded
        return patch.object(pool.Pool, 'fund', funding)

    def second_archived(self, **limits):
        """Dos candidatas del mismo repositorio, de un lugar: la primera lista y la segunda archivada."""
        self.h.config['vms'].pop()
        self.h.config['vms'][0]['lugares'] = 1
        self.h.add_vm('vm-dos', DOS, remote_state='archived', overrides=limits)
        self.h.save()
        self.inaugurate(raw=600000)
        self.at(80)
        sleep = self.h.api.sleep

        def passing(seconds):
            # El arranque tarda: el corte que incluye la VM encendida es posterior al que la encendió.
            self.at(self.h.api.now - NOW + 1)
            sleep(seconds)
        clock = patch.object(self.h.api, 'sleep', passing)
        clock.start()
        self.addCleanup(clock.stop)

    def check_yields_to_prepare(self, crossing):
        with crossing:
            code, _, err = self.inside(*self.h.args())
        self.assertEqual((code, self.book()['operations']), (75, {}), err)
        self.assertEqual(list((self.h.state / 'vms' / NAME / 'arriendos').glob('*.json')), [])
        self.assertTrue((self.h.state / 'espera' / 'prep.json').exists())

    def test_corte_al_conceder_cede_a_una_preparacion(self):
        self.inaugurate(raw=600000)
        self.at(80)
        crossing, crossed = self.cross_with_prepare('grant', False)
        self.check_yields_to_prepare(crossing)
        self.assertEqual(crossed, [True])

    def test_corte_dentro_del_primer_financiamiento_cede_a_una_preparacion(self):
        self.inaugurate(raw=600000)
        self.at(80)
        crossing, crossed = self.cross_with_prepare('sample', True)
        self.check_yields_to_prepare(crossing)
        self.assertEqual(crossed, [True])

    def test_preparacion_tras_financiar_sin_corte_nuevo_frena_la_concesion(self):
        self.inaugurate(raw=600000)
        self.at(80)
        self.check_yields_to_prepare(self.after_funding(self.prepare_waits))

    def test_turno_que_vence_al_financiar_conserva_su_lugar(self):
        self.inaugurate(raw=600000)
        self.at(80)
        with self.after_funding(lambda: self.at(80 + pool.RESUME_TIMEOUT + pool.LOCK_WAIT)):
            code, out, err = self.inside(*self.h.args())
        self.assertEqual(code, 0, err)
        self.assertEqual(out['id'], VM)

    def check_granted_on_second(self, code, out, err):
        """El arranque de la segunda VM sirvió: la corrida quedó concedida en ella."""
        self.assertEqual(code, 0, (err, self.h.writes()))
        self.assertEqual(out['id'], DOS)
        self.assertEqual([call[1] for call in self.h.writes()], ['/sandboxes/' + DOS + '/resume'])
        operation, = self.book()['operations'].values()
        self.assertEqual((operation['id'], self.book()['blocked']), (DOS, False))

    def test_ceder_a_una_preparacion_concede_en_la_otra_vm(self):
        self.second_archived()
        crossing, crossed = self.cross_with_prepare('grant', False)
        with crossing:
            code, out, err = self.inside(*self.h.args(), '--esperar', '30')
        self.assertEqual(crossed, [True])
        self.check_granted_on_second(code, out, err)

    def test_ceder_a_una_reserva_de_lote_concede_en_la_otra_vm(self):
        # Sólo la primera VM admite e2e: la reserva del lote la frena y deja libre la segunda.
        self.second_archived(limite_clase={'e2e': 0})

        def reserve():
            code, _, err = self.inside('reservar', '--repo', fixture.REPO, '--lote', 'tren',
                                       '--clases', 'e2e', '--ttl', '900')
            self.assertEqual(code, 0, err)
        with self.after_funding(reserve):
            code, out, err = self.inside(*self.h.args(), '--esperar', '30')
        self.check_granted_on_second(code, out, err)

    def test_ceder_a_una_preparacion_concede_despues_en_la_misma_vm(self):
        self.inaugurate(raw=600000)
        self.at(80)
        sleep, waited = self.h.api.sleep, []

        def prepared(seconds):
            # La preparación termina mientras el pedido espera.
            waited.append((self.h.state / 'espera' / 'prep.json').exists())
            pool.remove(self.h.state / 'espera' / 'prep.json')
            sleep(seconds)
        with self.after_funding(self.prepare_waits), patch.object(self.h.api, 'sleep', prepared):
            code, out, err = self.inside(*self.h.args(), '--esperar', '30')
        self.assertEqual((code, waited[:1]), (0, [True]), err)
        self.assertEqual((out['id'], self.h.writes()), (VM, []))

    def test_corte_dentro_de_la_primera_reserva_cede_y_recupera_la_misma_vm(self):
        self.inaugurate(raw=600000)
        self.at(80)
        generate = self.generate

        def generate_with_prepare():
            self.prepare_waits()
            return generate()
        cutting, made = self.cuts('reserve', 1)
        with cutting, patch.object(self, 'generate', generate_with_prepare):
            code, _, err = self.inside(*self.h.args())
        self.assertEqual((code, made, self.book()['operations']), (75, [True], {}), err)
        pool.remove(self.h.state / 'espera' / 'prep.json')
        self.assertEqual(self.h.get_grant()['id'], VM)

    def test_arriendo_que_vence_al_financiar_deja_pasar_al_turno_que_ya_cabe(self):
        self.rate = 2
        self.h.config['vms'][0]['peso_clase'] = {'e2e': 2}
        self.h.save()
        self.inaugurate(raw=600000)
        self.assertEqual(self.inside(*self.h.args('previa', 'contract', '--ttl', '300'))[0], 0)
        self.at(299)

        def train_waits():
            path = self.prepare_waits()
            pool.atomic_json(path, dict(pool.read_json(path), clase='e2e', prioridad='tren', vm=None))
            self.at(301)
        with self.after_funding(train_waits):
            code, _, err = self.inside(*self.h.args())
        self.assertEqual(code, 75, err)
        operation, = self.book()['operations'].values()
        self.assertEqual(operation['lease']['corrida'], 'previa')

    def interrupted_after_funding(self):
        """La corrida financió la primera VM y se cortó sin veredicto; después entra una preparación."""
        self.second_archived()
        with patch.object(pool.Pool, 'check_health', side_effect=OSError):
            self.assertEqual(self.inside(*self.h.args())[0], 75)
        self.assertEqual((len(self.book()['requests']), self.book()['operations']), (1, {}))
        self.prepare_waits()

    def test_otro_proceso_repite_la_corrida_interrumpida_en_la_otra_vm(self):
        self.interrupted_after_funding()
        self.assertEqual(self.cli(*self.h.args(kind='e2e'))[0], 75)
        self.assertEqual([call for call in self.calls() if call.startswith('POST')], [])
        code, out, err = self.cli(*self.h.args())
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['id'], DOS)
        self.assertEqual([call for call in self.calls() if call.startswith('POST')],
                         ['POST /sandboxes/' + DOS + '/resume'])
        self.assertEqual(json.loads(self.cli(*self.h.args())[1]), json.loads(out))
        self.assertEqual(len(self.book()['operations']), 1)

    def test_libro_con_un_pedido_descartado_de_la_version_anterior(self):
        self.interrupted_after_funding()
        authority_pool, _ = self.authority_pool()
        with authority_pool.authority.transaction() as book:
            next(iter(book['requests'].values()))['discarded'] = True
            authority_pool.authority.commit(book)
        self.check_granted_on_second(*self.inside(*self.h.args()))
        self.assertEqual(len(self.book()['effects']), 2)

    def test_ceder_y_reanudar_la_misma_vm_en_otra_sesion(self):
        self.inaugurate(raw=600000)
        self.at(80)
        with self.after_funding(self.prepare_waits):
            self.assertEqual(self.inside(*self.h.args())[0], 75)
        pool.remove(self.h.state / 'espera' / 'prep.json')
        binding, = self.book()['requests'].values()
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 90))
        self.passed(100)
        self.at(110)
        code, _, err = self.cli(*self.h.args())
        self.assertEqual(code, 0, err)
        operation, = self.book()['operations'].values()
        self.assertNotEqual(operation['session'], binding['session'])

    def while_settling(self, change):
        """Publica un corte y ejecuta `change` con el comprobante ya escrito y el libro aún sin asentar."""
        publish, seen = authority.Authority.publish, []

        def publishing(auth, initial):
            if not seen:
                seen.append(True)
                change()
            return publish(auth, initial)
        with patch.object(authority.Authority, 'publish', publishing):
            code, _, err = self.inside('cobertura')
        self.assertEqual((code, seen), (0, [True]), err)

    def waiting(self, *args):
        """Una orden de otro proceso que espera a que el corte se asiente."""
        proc = self.ledger.start(*args)
        time.sleep(2)
        self.assertIsNone(proc.poll(), 'no esperó al corte')
        return proc

    def test_latido_mientras_se_asienta_un_corte(self):
        self.inaugurate(raw=600000)
        token = self.ledger.cli(*self.ledger.args)['arriendo']
        self.at(200)
        beats = []
        self.while_settling(lambda: beats.append(self.waiting('latido', token)))
        beats[0].communicate(timeout=60)
        self.assertEqual(beats[0].returncode, 0)

    def test_latido_que_espera_un_corte_no_detiene_la_fila(self):
        self.inaugurate(raw=600000)
        token = self.ledger.cli(*self.ledger.args)['arriendo']
        self.at(200)
        beats, reserved = [], []

        def both():
            beats.append(self.waiting('latido', token))
            other = self.ledger.start('reservar', '--repo', fixture.REPO, '--lote', 'tren', '--clases', 'contract',
                                      '--ttl', '900')
            try:
                other.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                pass
            reserved.append(other.returncode)
        self.while_settling(both)
        beats[0].communicate(timeout=60)
        self.assertEqual((beats[0].returncode, reserved), (0, [0]))

    def test_repetir_una_corrida_concedida_mientras_se_asienta_un_corte(self):
        self.inaugurate(raw=600000)
        token = self.ledger.cli(*self.ledger.args)['arriendo']
        self.at(200)
        again = []
        self.while_settling(lambda: again.append(self.waiting(*self.ledger.args)))
        out, err = again[0].communicate(timeout=60)
        self.assertEqual(again[0].returncode, 0, err)
        self.assertEqual((json.loads(out)['arriendo'], len(self.book()['operations'])), (token, 1))

    def single_place(self):
        """La segunda VM, archivada, con un lugar y repositorio propio. Devuelve cómo pedirla y reservarla."""
        self.h.config['vms'][1]['lugares'] = 1
        self.h.save()
        self.inaugurate(raw=600000)
        self.at(80)

        def reserve():
            code, _, err = self.inside('reservar', '--repo', 'ejemplo/dos', '--lote', 'tren',
                                       '--clases', 'contract', '--ttl', '900')
            self.assertEqual(code, 0, err)
        args = list(self.h.args())
        args[2] = 'ejemplo/dos'
        return args, reserve

    def cut_with_reservation(self):
        """El primer corte que entra al encender la segunda VM trae una reserva de su único lugar."""
        args, reserve = self.single_place()
        generate = self.generate

        def generate_with_reservation():
            reserve()
            return generate()
        cutting, made = self.cuts('expansion', 1)
        both = ExitStack()
        both.enter_context(cutting)
        both.enter_context(patch.object(self, 'generate', generate_with_reservation))
        return both, made, args

    def after_expansion(self, change):
        """`change` ocurre una vez, con la expansión ya reservada y antes de enviar el arranque."""
        expansion, pending = authority.Authority.expansion, [change]

        def expanding(*args):
            ticket = expansion(*args)
            if pending:
                pending.pop()()
            return ticket
        return patch.object(authority.Authority, 'expansion', expanding)

    def test_reserva_que_entra_durante_la_expansion_evita_el_arranque(self):
        args, reserve = self.single_place()
        with self.after_expansion(reserve):
            code, _, err = self.inside(*args)
        self.assertEqual((code, self.h.writes(), self.book()['expansions']), (75, [], {}), err)
        self.assertFalse((self.h.state / 'vms' / 'vm-dos' / 'operacion.json').exists())

    def test_reserva_al_reenviar_conserva_el_plazo_de_la_reanudacion_anterior(self):
        args, reserve = self.single_place()
        when = pool.stamp(NOW + 80 - pool.POWER_TIMEOUT)
        marker = self.h.state / 'vms' / 'vm-dos' / 'operacion.json'
        pool.atomic_json(marker, dict(id='previa', sandbox_id=DOS, accion='resume', desde=when, inicio=when))
        sleep, freed = self.h.api.sleep, []

        def passing(seconds):
            if not freed:
                # La reserva termina y Boat confirma el primer envío.
                freed.append(self.h.writes())
                code, _, err = self.inside('liberar-reserva', '--repo', 'ejemplo/dos', '--lote', 'tren')
                self.assertEqual(code, 0, err)
                self.h.api.sandbox(DOS, state='ready', holdsCreatorLogins=False, stoppedAt=None,
                                   ttlSeconds=9000, archiveAfter=pool.stamp(self.h.api.now + 9000))
            self.at(self.h.api.now - NOW + 1)
            sleep(seconds)
        with self.after_expansion(reserve), patch.object(self.h.api, 'sleep', passing):
            code, out, err = self.inside(*args)
        self.assertEqual((code, freed, self.h.writes()), (0, [[]], []), err)
        self.assertEqual(out['id'], DOS)

    def test_reserva_que_entra_al_encender_evita_el_arranque(self):
        crossing, made, args = self.cut_with_reservation()
        with crossing:
            code, _, err = self.inside(*args)
        self.assertEqual((code, made, self.h.writes(), self.book()['expansions']), (75, [True], [], {}), err)

    def test_reserva_que_termina_deja_encender_dentro_de_la_espera(self):
        crossing, made, args = self.cut_with_reservation()
        sleep, freed = self.h.api.sleep, []

        def passing(seconds):
            if not freed:
                freed.append(self.h.writes())
                code, _, err = self.inside('liberar-reserva', '--repo', 'ejemplo/dos', '--lote', 'tren')
                self.assertEqual(code, 0, err)
            self.at(self.h.api.now - NOW + 1)
            sleep(seconds)
        with crossing, patch.object(self.h.api, 'sleep', passing):
            code, out, err = self.inside(*args, '--esperar', '60')
        self.assertEqual((code, made, freed), (0, [True], [[]]), err)
        self.assertEqual(out['id'], DOS)
        self.assertEqual([call[1] for call in self.h.writes()], ['/sandboxes/' + DOS + '/resume'])

    def test_corte_al_encender_reserva_de_nuevo(self):
        self.inaugurate(raw=600000)
        self.at(80)
        crossing, crossed = self.cross('sample', True)
        args = list(self.h.args())
        args[2] = 'ejemplo/dos'
        with crossing:
            code, out, err = self.inside(*args)
        self.assertEqual((code, crossed), (0, [True]), err)
        self.assertEqual(out['id'], DOS)
        self.assertEqual([call[1] for call in self.h.writes()], ['/sandboxes/' + DOS + '/resume'])

    def test_e05_dia_sin_editar_al_operador(self):
        raw = self.with_policies(600000, ci=CI, otros=AJENA)
        self.inaugurate(raw=raw)
        declared = self.operator_file.read_bytes()
        self.passed(180)
        # 1. pedir enciende una VM del pool apagada: POST con TTL acotado y reserva.
        self.at(200)
        code, _, err = self.pedir('encender', repo='ejemplo/dos')
        self.assertEqual(code, 0, err)
        self.assertIn('POST /sandboxes/' + DOS + '/resume', self.calls())
        self.assertEqual(self.vm(DOS)['ttlSeconds'], 9000)
        self.assertIn(DOS, self.published()['sesiones'])
        reservation, = self.book()['expansions'].values()
        self.assertEqual((reservation['vm'], reservation['action'], reservation['state']),
                         (DOS, 'resume', 'respondida'))
        self.passed(360)
        # 2. pedir renueva la VM viva cuando le quedan menos de dos horas.
        self.passed(1900)
        self.at(2000)
        code, out, err = self.pedir('renovar')
        self.assertEqual(code, 0, err)
        token = json.loads(out)['arriendo']
        self.assertIn('PATCH /sandboxes/' + VM, self.calls())
        self.assertEqual(self.vm()['archiveAfter'], pool.stamp(NOW + 2000 + 9000))
        self.passed(2180)
        self.assertEqual(self.published()['sesiones'][VM]['fin'], NOW + 2000 + 9100)
        # 3. La VM para y vuelve a encenderse fuera del pool: sesión nueva, sin editar nada.
        old = self.published()['sesiones'][VM]['generacion']
        self.tick(2400)
        self.assertEqual(self.cli('soltar', token)[0], 0)
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 2500))
        self.passed(2600)
        self.tick(2800)
        self.h.api.sandbox(VM, state='ready', stoppedAt=None, archiveAfter=pool.stamp(NOW + 2800 + 9000))
        self.passed(2900)
        row = self.published()['sesiones'][VM]
        self.assertNotEqual(row['generacion'], old)
        self.assertTrue(NOW + 2500 <= row['inicio'] <= NOW + 2800)
        # 4. Una VM ajena viva: la política de su productor la incluye sola.
        self.tick(3000)
        self.h.api.sandbox(base.ALIEN, name='ajena', type='large', billingMultiplier=2)
        self.passed(3100)
        key = rules.digest([base.ALIEN, self.published()['sesiones'][base.ALIEN]['generacion']])
        self.assertEqual([r['session'] for r in self.published()['externos']['otros']['incluye']], [key])
        self.assertEqual(self.published()['sesiones'][base.ALIEN]['repo'], 'otro/repo')
        self.assertEqual(self.operator_file.read_bytes(), declared)
        self.at(3200)
        code, _, err = self.pedir('al-final')
        self.assertEqual(code, 0, err)

    def test_e07_sandboxes_de_ci_por_politica(self):
        raw = self.with_policies(600000, ci=CI)
        self.inaugurate(raw=raw)
        for i in range(1, 7):
            t = 180 * i
            if i > 1:
                self.h.api.sandbox('bx_ci%05d' % (i - 1), state='archived', stoppedAt=pool.stamp(NOW + t - 30))
            self.tick(t - 60)
            self.h.api.sandbox('bx_ci%05d' % i, name='ci-job-%d' % i, type='large', billingMultiplier=2)
            status = self.passed(t)
            included = self.published()['externos']['ci']['incluye']
            self.assertEqual(len(included), 1, status)
        self.at(1100)
        code, _, err = self.pedir('con-ci')
        self.assertEqual(code, 0, err)
        # Por encima del tope de la política: no publica.
        self.tick(1150)
        for i in (7, 8):
            self.h.api.sandbox('bx_ci%05d' % i, name='ci-job-%d' % i, type='large', billingMultiplier=2)
        self.at(1200)
        self.rejected('por encima de su tope de 2')
        # Una VM viva que ninguna política reclama sigue bloqueando la publicación.
        self.h.api.sandbox('bx_ci00008', state='archived', stoppedAt=pool.stamp(NOW + 1160))
        self.h.api.sandbox('bx_intrusa1', name='intrusa', type='large', billingMultiplier=2)
        self.at(1260)
        self.rejected('VM viva sin garantía declarada: intrusa (bx_intrusa1), ni política que la reclame')


class Poda(Escenario):
    """Relajación 3: el libro resume lo asentado fuera de la retención."""

    def closed_session(self):
        self.inaugurate()
        self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(NOW + 100))
        self.clock(NOW + 200, consumed=200)
        self.passed()
        book = self.book()
        self.assertEqual(len(book['receipts']), 1)
        return book

    def check_pruned(self):
        book = self.book()
        self.assertEqual((book['sessions'], book['settled'], book['inventory'], book['receipts']), ({}, {}, {}, {}))
        self.assertEqual((book['pruned']['segundos'], book['pruned']['recibos']), (200, 1))
        self.assertEqual(book['pruned']['cerradas'], {VM: NOW + 100})
        return book

    def test_poda_tras_la_retencion(self):
        self.closed_session()
        self.clock(NOW + 100 + authority.RETENTION - 60, consumed=200)
        self.passed()
        self.assertEqual(len(self.book()['sessions']), 1)
        self.clock(NOW + 100 + authority.RETENTION + 60, consumed=200)
        self.passed()
        self.check_pruned()
        # Una sesión nueva de la misma VM no puede empezar antes de la cerrada.
        self.tick(authority.RETENTION + 200)
        self.h.api.sandbox(VM, state='ready', stoppedAt=None, archiveAfter=pool.stamp(NOW + 30000))
        self.clock(NOW + authority.RETENTION + 300, consumed=400)
        self.passed()
        self.assertGreaterEqual(self.published()['sesiones'][VM]['inicio'], NOW + 100)

    def cut_while_pruning(self, name):
        self.closed_session()
        before = self.book()
        original = authority.atomic_json

        def cut(path, value):
            if path.name == name:
                raise base.Cut
            original(path, value)
        self.clock(NOW + 100 + authority.RETENTION + 60, consumed=200)
        with patch.object(authority, 'atomic_json', cut), self.assertRaises(base.Cut):
            self.h.run_cli('cobertura')
        # El libro se recupera entero: antes o después de la poda, nunca a medias.
        self.clock(NOW + 100 + authority.RETENTION + 120, consumed=200)
        self.passed()
        self.assertGreater(self.check_pruned()['revision'], before['revision'])

    def test_corte_en_mitad_de_la_poda_antes_de_la_intencion(self):
        self.cut_while_pruning('intent.json')

    def test_corte_en_mitad_de_la_poda_antes_del_libro(self):
        self.cut_while_pruning('book.json')

    def test_corte_en_mitad_de_la_poda_antes_de_la_cabeza(self):
        self.cut_while_pruning('head.json')


class Sesenta(Escenario):
    """60 días con sesiones diarias de la VM del pool y del CI: el libro no crece sin cota."""

    def test_sesenta_dias_libro_acotado(self):
        start = int(datetime(2026, 11, 2, tzinfo=timezone.utc).timestamp())
        december = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
        january = int(datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp())
        state = dict(cycle=(int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()), december),
                     consumed=0, last=start, sizes=[], receipts=[])

        def billing(begin, end):
            # Facturación del ciclo: lo único que el operador renueva, sin tocar VM ni sesiones.
            plan = dict(id='plan-%d' % begin, tipo='plan', estado='pagado', usd=100, monedero=0,
                        fecha=pool.stamp(begin), desde=pool.stamp(begin), hasta=pool.stamp(end))
            self.operator.update(saldo_inicial='14.5', movimientos=[plan], futuros=[])
            self.declare()

        def cut(t, live=False, *args):
            # Consumo holgado mientras hay sesiones vivas: VM del pool y dos del CI.
            state['consumed'] += 10 * (t - state['last']) if live else 0
            state['last'] = t
            self.h.api.now = t
            (self.home / 'clock').write_text(str(t))
            limits = json.loads(json.dumps(self.ledger.data['limites']))
            remaining = 3000000 - state['consumed']
            begin, end = state['cycle']
            limits.update(subscriptionCurrentPeriodEnd=pool.stamp(end))
            limits['planIncluded']['periodEnd'] = pool.stamp(end)
            fixture.at_remaining(limits, remaining)
            self.h.api.limits = limits
            pool.atomic_json(self.home / 'limits', limits)
            code, status, err = self.inside('cobertura', *args)
            self.assertEqual(code, 0, (t - start, err))
            book = self.book()
            state['sizes'][-1] = max(state['sizes'][-1], len(json.dumps(book)))
            state['receipts'][-1] = max(state['receipts'][-1], len(book['receipts']))

        self.operator['vigente_hasta'] = start + 90 * 86400
        for bound in self.operator['externos'].values():
            bound.update(desde=start, hasta=start + 90 * 86400)
        self.with_policies(0, ci=CI)
        billing(*state['cycle'])
        self.h.api.now = start
        self.h.api.sandbox(VM, createdAt=pool.stamp(start - 86400), state='archived',
                           stoppedAt=pool.stamp(start - 60), archiveAfter=pool.stamp(start - 60))
        state['sizes'].append(0)
        state['receipts'].append(0)
        cut(start, False, '--inicio')
        ci = 0
        for day in range(60):
            day_start = start + day * 86400
            state['sizes'].append(0)
            state['receipts'].append(0)
            if day_start >= state['cycle'][1]:
                state.update(cycle=(december, january), consumed=0)
                billing(december, january)
                cut(day_start + 60)
            # La VM del pool: una sesión por día, encendida fuera del pool.
            on = day_start + 9 * 3600
            self.h.api.now = on
            self.h.api.sandbox(VM, state='ready', stoppedAt=None, archiveAfter=pool.stamp(on + 7200))
            state['last'] = on
            for k in range(1, 7):
                cut(on + 600 * k, True)
            # CI: dos sandboxes por día; paran y Boat deja de listarlos a los dos días.
            self.h.api.now = on + 3700
            for _ in range(2):
                ci += 1
                self.h.api.sandbox('bx_ci%05d' % ci, name='ci-job-%d' % ci, type='large', billingMultiplier=2,
                                   archiveAfter=pool.stamp(on + 3700 + 3600))
            cut(on + 3800, True)
            for k in (ci - 1, ci):
                self.h.api.sandbox('bx_ci%05d' % k, state='archived', stoppedAt=pool.stamp(on + 4400))
            self.h.api.sandbox(VM, state='archived', stoppedAt=pool.stamp(on + 4500))
            cut(on + 4600, True)
            vms = pool.read_json(self.h.api.path)
            for k in (ci - 5, ci - 4):
                vms.pop('bx_ci%05d' % k, None)
            pool.atomic_json(self.h.api.path, vms)
            cut(day_start + 20 * 3600)
        sizes, receipts = state['sizes'], state['receipts']
        # Estado estable: las semanas finales no superan la primera más un margen fijo.
        self.assertLess(max(sizes[40:]), max(sizes[3:10]) + 2048, sizes)
        self.assertLessEqual(max(receipts), 16, receipts)
        self.assertLess(max(sizes), 64 * 1024, sizes)
        book = self.book()
        self.assertEqual(book['sessions'], {})
        self.assertLessEqual(len(book['pruned']['cerradas']), 7)
        self.assertGreater(book['pruned']['recibos'], 60 * 6)
        self.assertEqual(book['cycle']['desde'], december)


def load_tests(loader, tests, pattern):
    """Sólo las pruebas propias de cada clase: las del generador ya corren en test_cobertura."""
    suite = unittest.TestSuite()
    for cls in (Expansiones, Limites, Medianoche, Operacion, Poda, Sesenta):
        suite.addTests(cls(name) for name in loader.getTestCaseNames(cls) if name in vars(cls))
    return suite


if __name__ == '__main__':
    unittest.main()
