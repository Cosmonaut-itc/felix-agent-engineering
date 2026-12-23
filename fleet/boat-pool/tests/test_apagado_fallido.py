"""El apagado que Boat acepta y después declara fallido, con la VM todavía encendida.

Boat doble, reloj controlado, entrada instalada y libro activo. El intento sólo
se cierra si se atribuye sin duda al apagado propio; ante cualquier duda la VM
sigue bloqueada, y con credenciales sin acreditar nunca vuelve al servicio.
"""
import unittest
from unittest.mock import patch

import test_escenarios as esc
import test_pool as fixture

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)
REASON = 'Refusing archive/stop: no successful snapshot in the last 30 minutes'
# La VM está ociosa a los 1800 s; Boat cierra el intento a los 3600 s.
SENT, ENDED, SEEN = 1800, 3600, 3700


def failed(ended=NOW + ENDED, **fields):
    return {'id': 'parada-1', 'status': 'failed', 'error': REASON, 'forced': False, 'requestedAt': None,
            'lastAttemptAt': pool.stamp(NOW + ENDED), 'endedAt': pool.stamp(ended), **fields}


class Base(esc.Escenario):
    def setUp(self):
        super().setUp()
        # Con `accepts`, Boat acepta el POST de apagado y la VM sigue encendida.
        self.accepts = True
        transport = self.h.api.transport

        def hold(method, path, headers, body, timeout):
            if not (self.accepts and method == 'POST' and path.endswith('/stop')):
                return transport(method, path, headers, body, timeout)
            self.h.api.calls.append((method, path, body))
            self.h.api.sandbox(VM, state='idle', stop={'id': 'parada-1', 'status': 'pending'})
            return {'sandbox': self.vm()}
        self.h.api.transport = hold
        # Las esperas avanzan el reloj simulado: con él parado, seguir un apagado no terminaría nunca.
        self.h.api.sleep = self.wait

    def wait(self, seconds):
        self.h.api.now += max(seconds, 1)

    def inside(self, *args):
        with patch.object(pool.time, 'monotonic', lambda: self.h.api.now):
            return super().inside(*args)

    @property
    def marker(self):
        return self.h.state / 'vms' / NAME / 'operacion.json'

    def stops(self):
        return sum(call[0] == 'POST' and call[1].endswith('/stop') for call in self.h.api.calls)

    def effects(self):
        return [e for e in self.book()['effects'].values() if e['action'] == 'stop']

    def failures(self):
        return [item for item in self.h.journal() if item['evento'] == 'apagado_fallido']

    def ask(self, run):
        return self.inside(*self.h.args(run))

    def request_stop(self, **boat):
        """Una VM ociosa cuyo apagado Boat aceptó sin cumplirlo."""
        self.h.api.sandbox(VM, **boat)
        self.inaugurate()
        self.passed(SENT)
        self.assertEqual(self.inside('vigilar')[0], 0)
        self.assertEqual(self.stops(), 1)
        self.assertEqual([e['state'] for e in self.effects()], ['incierto'])
        self.assertTrue(pool.read_json(self.marker)['enviado'])

    def fail_stop(self, seen=SEEN, **fields):
        self.h.api.sandbox(VM, state='idle', stop=failed(**fields))
        self.passed(seen)

    def assert_stuck(self):
        before = pool.read_json(self.marker)
        for command in (('estado',), ('vigilar',), ('apagar', NAME)):
            self.inside(*command)
        self.assertEqual(self.ask('bloqueada')[0], 75)
        self.assertEqual([e['state'] for e in self.effects()], ['incierto'])
        self.assertEqual(pool.read_json(self.marker), before)
        self.assertEqual((self.stops(), self.failures()), (1, []))


class Cierre(Base):
    def test_secuencia_completa(self):
        self.request_stop()
        self.at(SENT + 300)
        self.assertEqual(self.ask('pendiente')[0], 75)
        self.fail_stop()
        projection = self.book()['projection']
        code, grant, err = self.ask('tras-fallo')
        self.assertEqual(code, 0, err)
        self.assertEqual([(e['state'], e['proof']) for e in self.effects()], [('cerrado', 'parada-1')])
        self.assertFalse(self.marker.exists())
        event, = self.failures()
        self.assertEqual((event['motivo'], event['id']), (REASON, VM))
        # La VM sigue encendida: su gasto proyectado no baja por el apagado fallido.
        self.assertEqual(self.book()['projection'], projection)

        self.at(SEEN + 60)
        self.assertEqual(self.inside('soltar', grant['arriendo'])[0], 0)
        idle = SEEN + 60 + 1800
        self.h.api.sandbox(VM, lastSnapshotStatus='completed', snapshotCompletedAt=pool.stamp(NOW + idle - 600))
        self.passed(idle)
        self.accepts = False
        self.assertEqual(self.inside('vigilar')[0], 0)
        self.assertEqual(self.stops(), 2)
        self.assertEqual(self.vm()['state'], 'archived')
        self.passed(idle + 100)
        self.assertEqual({row['closed'] for row in self.book()['settled'].values()}, {True})
        self.assertEqual({e['state'] for e in self.effects()}, {'cerrado'})
        self.assertFalse(self.marker.exists())

    def test_la_primera_observacion_de_cualquier_comando_lo_cierra(self):
        for command, code, stops in ((('estado',), 0, 1), (('vigilar',), 0, 2), (('apagar', NAME), 0, 2)):
            with self.subTest(comando=command[0]):
                self.setUp()
                self.request_stop()
                self.fail_stop()
                self.accepts = command[0] == 'vigilar'
                self.assertEqual(self.inside(*command)[0], code)
                self.assertEqual(self.stops(), stops)
                self.assertEqual(len(self.failures()), 1)
                self.assertIn('cerrado', [e['state'] for e in self.effects()])

    def test_apagar_que_falla_durante_la_espera_sale_con_75_y_el_motivo(self):
        self.inaugurate()
        self.passed(200)

        def sleep(_):
            self.tick(400)
            self.h.api.sandbox(VM, state='idle', stop=failed(NOW + 390))
        self.h.api.sleep = sleep
        code, _, err = self.inside('apagar', NAME)
        self.assertEqual(code, 75)
        self.assertIn(REASON, err)
        self.assertEqual((self.stops(), self.marker.exists()), (1, False))
        self.assertEqual([e['state'] for e in self.effects()], ['cerrado'])

    def test_rechazo_inmediato_con_id_nuevo(self):
        # Dentro de la holgura de reloj, sólo un id que no estaba antes del envío lo acredita.
        self.request_stop(stop=failed(NOW + 100, id='parada-0'))
        self.fail_stop(SENT + 100, ended=NOW + SENT + 5)
        code, _, err = self.ask('rechazo-inmediato')
        self.assertEqual(code, 0, err)

    def test_repetir_la_observacion_no_cambia_nada(self):
        self.request_stop()
        self.fail_stop()
        self.assertEqual(self.inside('estado')[0], 0)
        before = self.book(), self.h.journal()
        self.assertEqual(self.inside('estado')[0], 0)
        self.assertEqual((self.book(), self.h.journal()), before)

    def test_corte_entre_el_libro_y_el_archivo(self):
        self.request_stop()
        self.fail_stop()
        remove = pool.remove
        for point in ('evento', 'archivo'):
            def cut(path):
                if path == self.marker:
                    raise KeyboardInterrupt
                remove(path)
            target = (patch.object(pool.Pool, 'record_power_event', side_effect=KeyboardInterrupt)
                      if point == 'evento' else patch.object(pool, 'remove', cut))
            with self.subTest(corte=point), target, self.assertRaises(KeyboardInterrupt):
                self.h.run_cli('estado')
            self.assertEqual([e['state'] for e in self.effects()], ['cerrado'])
            self.assertTrue(self.marker.exists())
        revision = self.book()['revision']
        self.assertEqual(self.inside('estado')[0], 0)
        self.assertEqual(self.book()['revision'], revision)
        self.assertFalse(self.marker.exists())
        self.assertEqual(len(self.failures()), 1)
        code, _, err = self.ask('tras-corte')
        self.assertEqual(code, 0, err)

    def test_marca_de_la_version_instalada(self):
        # Una marca ya escrita no dice qué apagado mostraba Boat antes del envío.
        self.request_stop()
        operation = pool.read_json(self.marker)
        operation.pop('parada_previa', None)
        pool.atomic_json(self.marker, operation)
        self.fail_stop()
        code, _, err = self.ask('version-anterior')
        self.assertEqual(code, 0, err)


class Dudas(Base):
    def test_fallo_que_no_se_puede_atribuir(self):
        cases = {
            'anterior al envío': dict(ended=NOW + SENT - 61),
            'sin id': dict(id=None),
            'id vacío': dict(id=''),
            'endedAt ilegible': dict(endedAt='ayer'),
            'endedAt numérico': dict(endedAt=NOW + ENDED),
            'sin endedAt': dict(endedAt=None),
            'endedAt futuro': dict(ended=NOW + SEEN + 3600),
            'superseded': dict(status='superseded'),
            'desconocido': dict(status='Failed'),
        }
        for name, fields in cases.items():
            with self.subTest(caso=name):
                self.setUp()
                self.request_stop()
                self.fail_stop(**fields)
                self.assert_stuck()

    def test_intento_anterior_con_el_reloj_de_boat_adelantado(self):
        # El mismo id que ya mostraba antes del envío, con un fin dentro de la holgura de reloj.
        before = failed(NOW + SENT + 30)
        self.request_stop(stop=before)
        self.h.api.sandbox(VM, state='idle', stop=before)
        self.passed(SEEN)
        self.assert_stuck()

    def test_otra_generacion_de_la_vm(self):
        self.request_stop()
        # Fuera del pool alguien la paró y la volvió a encender: el plazo ya no es el del corte.
        self.passed(SEEN)
        self.h.api.sandbox(VM, state='idle', stop=failed(), archiveAfter=pool.stamp(NOW + SEEN + 5000))
        self.inside('estado')
        self.assertEqual([e['state'] for e in self.effects()], ['incierto'])
        self.assertTrue(self.marker.exists())

    def test_credenciales_nunca_vuelve_al_servicio(self):
        self.request_stop()
        pool.atomic_json(self.marker, dict(pool.read_json(self.marker), credenciales=True))
        self.fail_stop()
        self.assertEqual(self.inside('estado')[0], 0)
        self.assertEqual([e['state'] for e in self.effects()], ['cerrado'])
        operation = pool.read_json(self.marker)
        self.assertTrue(operation['credenciales'])
        self.assertNotIn('enviado', operation)
        # El apagado se reintenta; la VM no concede ni antes ni después.
        self.assertEqual(self.ask('insegura')[0], 75)
        self.assertEqual(self.inside('vigilar')[0], 0)
        self.assertEqual(self.stops(), 2)
        self.assertTrue(pool.read_json(self.marker)['credenciales'])
        self.assertEqual(self.ask('insegura-otra')[0], 75)
        self.assertEqual(self.book()['operations'], {})
        self.assertEqual(len(self.failures()), 1)


class Copia(Base):
    def test_apagado_por_inactividad_con_copia_en_curso(self):
        now = NOW + SENT
        stale, fresh = pool.stamp(now - 1801), pool.stamp(now - 1800)
        cases = {
            'vieja': (dict(lastSnapshotStatus='in_progress', snapshotCompletedAt=stale), 0),
            'ninguna terminada': (dict(lastSnapshotStatus='in_progress', snapshotCompletedAt=None), 0),
            'reciente': (dict(lastSnapshotStatus='in_progress', snapshotCompletedAt=fresh), 1),
            'sin copia en curso': (dict(lastSnapshotStatus='completed', snapshotCompletedAt=stale), 1),
            'sin fecha': (dict(lastSnapshotStatus='in_progress'), 1),
            'fecha ilegible': (dict(lastSnapshotStatus='in_progress', snapshotCompletedAt='ayer'), 1),
            'sin campos': ({}, 1),
        }
        for name, (fields, stops) in cases.items():
            with self.subTest(caso=name):
                self.setUp()
                self.h.api.sandbox(VM, **fields)
                self.inaugurate()
                self.passed(SENT)
                deadline = self.vm()['archiveAfter']
                self.assertEqual(self.inside('vigilar')[0], 0)
                self.assertEqual(self.stops(), stops)
                self.assertEqual(self.vm()['archiveAfter'], deadline)

    def test_el_reintento_tambien_espera_la_copia(self):
        self.request_stop()
        self.h.api.sandbox(VM, lastSnapshotStatus='in_progress', snapshotCompletedAt=pool.stamp(NOW))
        self.fail_stop()
        self.assertEqual(self.inside('vigilar')[0], 0)
        self.assertEqual((self.stops(), len(self.failures()), self.marker.exists()), (1, 1, False))
        self.h.api.sandbox(VM, lastSnapshotStatus='completed', snapshotCompletedAt=pool.stamp(NOW + SEEN + 200))
        self.passed(SEEN + 300)
        self.assertEqual(self.inside('vigilar')[0], 0)
        self.assertEqual(self.stops(), 2)


class Registro(Base):
    def test_vigilar_anota_el_motivo_del_rechazo(self):
        self.request_stop()
        self.at(SENT + 300)
        self.h.api.sandbox(VM, stop={'id': 'parada-1', 'status': 'superseded'})
        self.assertEqual(self.inside('vigilar')[0], 0)
        reasons = [item['motivo'] for item in pool.events(self.h.state / 'eventos.jsonl')]
        self.assertTrue(reasons[-1].startswith('apagado pendiente de cierre'), reasons)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for cls in (Cierre, Dudas, Copia, Registro):
        for name in loader.getTestCaseNames(cls):
            if name in vars(cls):
                suite.addTest(cls(name))
    return suite


if __name__ == '__main__':
    unittest.main(verbosity=2)
