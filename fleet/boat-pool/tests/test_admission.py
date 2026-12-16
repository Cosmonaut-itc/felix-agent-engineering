"""Contrato económico a través de la CLI, sin proveedor ni llavero."""
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_pool as fixture
import admission as rules
import authority

pool = fixture.pool
NAME, VM, NOW = fixture.NAME, fixture.FAKE_ID, int(fixture.NOW)


class Admission(unittest.TestCase):
    def setUp(self):
        self.h = fixture.PoolFixture()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)

    def test_ready_sin_evidencia(self):
        self.h.enable_probe()
        self.h.assert_unavailable('puerta', *self.h.args())
        self.h.assert_unavailable('puerta', *self.h.args('setup', 'preparar', '--vm', NAME))
        self.assertEqual(self.h.probe_calls, [])
        self.assertEqual(self.h.writes(), [])

    def test_no_post_tardio(self):
        self.h.api.sandbox(VM, state='archived')
        self.h.assert_unavailable('puerta', 'encender', '--todas')
        self.assertEqual(self.h.writes(), [])

    def test_no_patch_relativo_ni_con_null(self):
        self.h.config['vms'][0]['inactividad_min'] = None
        self.h.api.sandbox(VM, archiveAfter=pool.stamp(NOW + 100))
        self.assertEqual(self.h.run_cli('vigilar')[0], 0)
        self.assertFalse([x for x in self.h.writes() if x[0] == 'PATCH'])

    def test_reducir_sin_evidencia(self):
        self.assertEqual(self.h.run_cli('soltar', '0' * 32)[0], 0)
        self.assertEqual(self.h.run_cli('apagar', NAME)[0], 0)
        self.assertEqual([x[1].split('/')[-1] for x in self.h.writes()], ['stop'])

    def test_union_con_hueco_y_generacion(self):
        from admission import Session
        a = Session(VM, 'one', 0, 9000, 2)
        b = a.extend(10200, 2)
        self.assertEqual((b.seconds(), b.seconds() - a.seconds()), (20400, 2400))
        self.assertEqual(Session(VM, 'one', 0, 1300, 2).seconds()
                         + Session(VM, 'two', 1500, 10200, 2).seconds(), 20000)


def movement(key, kind, dollars, status='pagado', when=NOW):
    return dict(id=key, tipo=kind, estado=status, usd=dollars, monedero=0, fecha=pool.stamp(when))


def proof(config, generation):
    begin, end = '2026-11-01T00:00:00Z', '2026-12-01T00:00:00Z'
    plan = dict(movement('plan', 'plan', 100), desde=begin, hasta=end)
    limits = dict(subscriptionQuotaSeconds=10500000, subscriptionRemainingSeconds=193200,
                  subscriptionCurrentPeriodStart=begin, subscriptionCurrentPeriodEnd=end,
                  creditSecondsPerDollar=100000, sandboxPlanDollars=100, last24hUsageSeconds=1000,
                  packBalanceDollars=0, wallet=dict(balanceDollars=14.5),
                  planIncluded=dict(vmHoursRemaining=53), starts=dict(day=dict(remaining=101)))
    data = dict(version=1, instalacion=generation, config=rules.digest(config), revision=0,
                corte=NOW, vigente_hasta=NOW + 900, org=config['org'], moneda='USD', completa=True,
                fuentes=dict(facturacion='a', garantia='b', derechos='c', drenaje='d'),
                drenado=True, politica=rules.POLICY.copy(), limites=limits, saldo_inicial='14.5',
                movimientos=[plan, movement('a', 'paquete', 10), movement('b', 'otro', '136.80'),
                             movement('c', 'otro', 3, 'pendiente')], futuros=[],
                externos={k: dict(desde=NOW, hasta=int(pool.epoch(end)), prueba='hard-' + k,
                                  factura=0, incluidos=0, debito=0, arranques=0)
                          for k in rules.PRODUCERS}, autorizado=0, sesiones={}, liquidaciones=[])
    data['externos']['otros'].update(factura=10000, incluidos=1000)
    for vm, key in zip(config['vms'], [VM, 'bx_abcdefgh']):
        data['sesiones'][key] = dict(generacion='g1', nombre=vm['nombre'], repo=vm['repo'],
                                    creada=pool.stamp(NOW), tipo='large', inicio=NOW, fin=NOW + 9100,
                                    servicio_hasta=NOW + 9000, cola_s=100, factor=2,
                                    sin_pendientes=True, prueba='fin-externo')
    return data


# El proceso sustituye transporte y reloj. Ejecuta la entrada instalada.
INSTALLED = """
import json, os, runpy, sys, time
from pathlib import Path
command, tests, barrier, *args = sys.argv[1:]
home = Path.home()
time.time = lambda: int((home / 'clock').read_text())
sys.path[:0] = [str(Path(command).resolve().parent), tests]
import pool, boat_api, authority, budget, test_pool
assert all(Path(m.__file__).parent == Path(command).resolve().parent
           for m in (pool, boat_api, authority, budget))
double = test_pool.Double(home / '.local/state/boat-pool')
double.limits = json.loads((home / 'limits').read_text())
def request(self, method, path, body=None):
    if path == '/limits' and barrier:
        (home / ('ready-' + barrier)).touch()
        test_pool.wait_for_marker(home / 'go')
    with (home / ('calls-' + barrier)).open('a') as f:
        print(method, path, file=f)
    return double.transport(method, path, {'Authorization':'Bearer ' + test_pool.MOCK_KEY,
                                          'X-Boat-Org':'org-prueba'}, body, 10)
boat_api.Boat._request = request
sys.argv = [command, *args]
runpy.run_path(command, run_name='__main__')
"""


class Ledger(unittest.TestCase):
    def setUp(self):
        h = self.h = fixture.PoolFixture()
        h.setUp()
        self.addCleanup(h.doCleanups)
        self.home = h.home
        h.state = h.home / '.local/state/boat-pool'
        h.state.mkdir(parents=True)
        h.config_file = h.home / '.config/boat-pool/pool.json'
        h.config_file.parent.mkdir(parents=True)
        h.api = fixture.Double(h.state)
        h.config['vms'] = []
        h.add_vm(places=2)
        h.add_vm('vm-dos', 'bx_abcdefgh', overrides={'repo': 'ejemplo/dos'})
        h.save()
        self.args = h.args()
        self.root = h.state.parent / 'boat-authority'
        self.command = self.home / '.local/bin/boat-pool'
        self.file = h.config_file.with_name('cobertura.json')
        self.stubs = h.base / 'stubs'
        self.stubs.mkdir()
        for name in ('launchctl', 'plutil'):
            stub = self.stubs / name
            stub.write_text('#!/bin/sh\n[ "$1" != print ]\n')
            stub.chmod(0o700)
        os.environ.update(XDG_CONFIG_HOME=str(h.home / '.config'), XDG_STATE_HOME=str(h.state.parent),
                          PATH=str(self.stubs) + ':' + os.environ['PATH'])
        self.install()
        self.data = proof(h.config, pool.read_json(self.root / 'active.json'))
        self.save()
        location = patch.object(authority, '__file__', str(self.command.resolve().parent / 'authority.py'))
        location.start()
        self.addCleanup(location.stop)

    def install(self):
        subprocess.run([str(fixture.ROOT / 'install.sh')], check=True, timeout=10)

    def save(self):
        self.h.api.now = self.data['corte']
        self.h.api.limits = self.data['limites']
        (self.home / 'clock').write_text(str(self.h.api.now))
        pool.atomic_json(self.home / 'limits', self.h.api.limits)
        pool.atomic_json(self.file, self.data)

    def book(self):
        return pool.read_json(self.root / 'book.json')

    def start(self, *args, barrier=''):
        proc = subprocess.Popen([sys.executable, '-IB', '-c', INSTALLED, str(self.command),
                                 str(Path(__file__).parent), barrier, *args],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def finish():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)
        self.addCleanup(finish)
        return proc

    def cli(self, *args, expected=0):
        proc = self.start(*args)
        output, errors = proc.communicate(timeout=12)
        self.assertEqual(proc.returncode, expected, errors)
        if expected == 75:
            self.assertTrue(errors.startswith('boat-pool: puerta:'), errors)
        return json.loads(output) if output else None

    def activate(self):
        self.cli('conciliar', '--inicio')

    def test_entrada_instalada_y_reintento(self):
        self.activate()
        grant = self.cli(*self.args)
        self.assertEqual(grant, self.cli(*self.args, '--esperar', '1'))
        self.cli(*self.h.args(kind='e2e'), expected=75)
        self.assertEqual(self.book()['projection']['months'], {'2026-11': 190000})
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')
        token = grant['arriendo']
        (self.home / 'clock').write_text(str(NOW + 600))
        self.cli('latido', token, '--ttl', '3600')
        self.cli('soltar', token)
        self.cli('soltar', token)
        self.cli(*self.args, expected=75)
        self.cli('latido', token, expected=69)
        self.assertEqual(len(self.book()['sessions']), 1)

    def test_ultimo_margen_y_dos_repos(self):
        self.activate()
        procs = [self.start('pedir', '--repo', repo, '--corrida', 'id', '--clase', 'contract', barrier=str(i))
                 for i, repo in enumerate((fixture.REPO, 'ejemplo/dos'))]
        for i in range(2):
            fixture.wait_for_marker(self.home / ('ready-' + str(i)))
        (self.home / 'go').touch()
        outputs = [p.communicate(timeout=15) for p in procs]
        self.assertEqual(sorted(p.returncode for p in procs), [0, 75], outputs)
        self.assertEqual(len(self.book()['operations']), 1)
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])

    def test_corte_y_prefijo(self):
        self.activate()
        self.cli(*self.args)
        self.data.update(corte=NOW + 2000, vigente_hasta=NOW + 2600, revision=1)
        self.data['limites'].update(subscriptionRemainingSeconds=189200, planIncluded=dict(vmHoursRemaining=52))
        key, = self.book()['sessions']
        self.data['liquidaciones'] = [dict(id='parcial', session=key, through=NOW + 2000, seconds=4000,
                                           closed=False, proof='uso')]
        self.save()
        self.cli('conciliar', expected=75)
        self.data.update(revision=self.book()['revision'])
        self.save()
        self.cli('conciliar')
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        self.data.update(corte=NOW + 2001, revision=self.book()['revision'])
        self.data['liquidaciones'][0].update(id='cierre', closed=True)
        self.save()
        self.cli('conciliar')
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [15400])
        self.data.update(corte=NOW + 2002, revision=self.book()['revision'])
        self.save()
        self.cli('conciliar')
        self.assertEqual(len(self.book()['receipts']), 2)
        self.cli(*self.args, expected=75)

    def test_cortes_antes_y_despues_de_publicar(self):
        self.activate()
        with patch.object(pool.VM, 'change_lease', side_effect=OSError):
            self.assertEqual(self.h.run_cli(*self.args)[0], 75)
        op, = self.book()['operations'].values()
        self.assertEqual(self.h.run_cli('estado', '--json')[0], 0)
        self.h.assert_unavailable('sin_lugar', *self.h.args('otra', 'preparar', '--vm', NAME))
        self.assertEqual(self.cli(*self.args)['arriendo'], op['lease']['arriendo'])
        self.assertEqual(len(self.book()['operations']), 1)
        self.assertEqual(len([e for e in self.h.journal() if e['evento'] == 'concedido']), 1)

    def test_corte_entre_sombra_y_libro(self):
        self.activate()
        real = pool.VM.shadow
        def interrupted(vm, lease):
            real(vm, lease)
            raise OSError
        with patch.object(pool.VM, 'shadow', interrupted):
            self.assertEqual(self.h.run_cli(*self.args)[0], 75)
        self.assertFalse(self.book()['operations'])
        grant = self.cli(*self.args)
        status = self.cli('estado', '--json')
        leases = next(row['arriendos'] for row in status['vms'] if row['vm'] == NAME)
        self.assertEqual([lease['arriendo'] for lease in leases], [grant['arriendo']])

    def test_reinicio_por_escritura(self):
        self.activate()
        real = authority.atomic_json
        for name, after in itertools.product(('intent.json', 'book.json', 'head.json'), (False, True)):
            def interrupt(path, value):
                if path.name != name or after:
                    real(path, value)
                if path.name == name:
                    raise OSError
            with self.subTest(name=name, after=after):
                with patch.object(authority, 'atomic_json', interrupt):
                    self.assertEqual(self.h.run_cli(*self.args)[0], 75)
                self.assertEqual(self.h.run_cli('encender', NAME)[0], 0)
                self.assertLessEqual(len(self.book()['sessions']), 1)
        self.cli(*self.args)
        self.assertEqual(len(self.book()['operations']), 1)

    def test_otra_raiz_mezcla_rollback_perdida(self):
        self.activate()
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.h.base / 'config')):
            pool.atomic_json(self.h.base / 'config/boat-pool/pool.json', self.h.config)
            self.cli(*self.args, expected=75)
        old = self.command.resolve()
        self.install()
        self.cli(*self.args, expected=75)
        self.command.unlink()
        self.command.symlink_to(old)
        self.cli(*self.args, expected=75)
        (self.root / 'book.json').unlink()
        self.cli('conciliar', '--inicio', expected=75)
        self.cli(*self.args, expected=75)

    def test_faltan_cotas_o_limites(self):
        self.activate()
        for field in ('externos', 'fuentes', 'sesiones', 'politica'):
            with self.subTest(field=field):
                value = self.data.pop(field)
                self.save()
                self.cli(*self.args, expected=75)
                self.data[field] = value
        self.assertEqual(self.book()['operations'], {})

    def test_dos_arriendos_un_presupuesto_y_tope_absoluto(self):
        self.activate()
        first = self.cli(*self.args)
        second = self.cli(*self.h.args('otra'))
        self.assertNotEqual(first['arriendo'], second['arriendo'])
        self.assertEqual(len(self.book()['operations']), 2)
        self.assertEqual(list(self.book()['projection']['cycles'].values()), [1200])
        for offset in (800, 4100):
            (self.home / 'clock').write_text(str(NOW + offset))
            self.cli('latido', first['arriendo'], '--ttl', '3600')
        (self.home / 'clock').write_text(str(NOW + 7300))
        self.cli('latido', first['arriendo'], '--ttl', '3600', expected=69)
        self.assertNotRegex((self.home / 'calls-').read_text(), 'POST|PATCH')

    def test_lotes_y_clases_no_protegen_sin_presupuesto(self):
        self.activate()
        for repo, code in ((fixture.REPO, 0), ('ejemplo/dos', 75)):
            for kind in ('contract', 'e2e'):
                self.assertEqual(self.h.run_cli('reservar', '--lote', 'b', '--repo', repo,
                                               '--clases', kind, '--ttl', '1800')[0], 0)
                self.assertEqual(self.h.run_cli('despertar', '--repo', repo)[0], code)
        self.assertEqual(len(self.book()['sessions']), 1)
        self.assertEqual(self.book()['operations'], {})
        self.assertFalse(self.h.writes())
        self.assertEqual(self.h.run_cli('vigilar')[0], 0)
        self.assertEqual(len(self.book()['sessions']), 1)

    def test_id_sustituido_no_liquida_la_sesion(self):
        self.activate()
        self.cli('encender', NAME)
        path = self.h.state / 'vms' / NAME / 'registro.json'
        pool.atomic_json(path, dict(pool.read_json(path), id='bx_12345678'))
        self.h.api.sandbox(VM, name='anterior')
        self.h.api.sandbox('bx_12345678', name=NAME)
        self.cli(*self.args, expected=75)
        only, = self.book()['sessions'].values()
        self.assertEqual(only['vm'], VM)
        self.assertEqual(self.book()['settled'], {})

    def test_lectura_contradictoria_cierra_hasta_conciliar(self):
        self.activate()
        pool.atomic_json(self.home / 'limits', dict(self.data['limites'], subscriptionRemainingSeconds=0))
        self.cli(*self.args, expected=75)
        self.save()
        self.cli(*self.args, expected=75)
        self.assertTrue(self.book()['blocked'])

    def test_corte_viejo_y_debito_sin_permiso(self):
        (self.home / 'clock').write_text(str(NOW + 901))
        self.cli('conciliar', '--inicio', expected=75)
        self.data['externos']['ci']['debito'] = 1
        self.save()
        self.cli('conciliar', '--inicio', expected=75)
        self.data['autorizado'] = 5000000
        self.data['externos']['ci']['debito'] = 4500001
        self.save()
        self.cli('conciliar', '--inicio', expected=75)

    def test_demora_y_respuesta_perdida(self):
        self.activate()
        self.h.api.sandbox(VM, state='archived')
        self.h.assert_unavailable('puerta', 'encender', NAME)
        self.h.api.now += 3000
        self.h.assert_unavailable('puerta', 'encender', NAME)
        self.assertFalse(self.h.writes())
        self.assertEqual(self.book()['effects'], {})


class Pricing(unittest.TestCase):
    def test_ciclo_y_mes_independientes(self):
        start = int(pool.epoch('2026-12-31T23:50:00Z'))
        s = rules.Session(VM, 'a', start, start + 1800, 2)
        cycles = [dict(desde=t, hasta=t + 900) for t in (start, start + 900)]
        parts = list(s.split(cycles))
        self.assertEqual([x[2] for x in parts], [1200, 600, 1800])
        self.assertEqual([sum(x[2] for x in parts if x[1] == c['desde']) for c in cycles], [1800, 1800])

    def test_oraculo_por_segundo(self):
        for duration, quantum, minimum in itertools.product(range(1, 132), (1, 5, 60), (1, 45)):
            session = rules.Session(VM, 'a', 0, duration, 2, quantum=quantum, minimum=minimum)
            slots = {t // quantum for t in range(max(duration, minimum))}
            self.assertEqual(session.seconds(), sum(2 * quantum for _ in slots))

    def test_movimiento_y_pago(self):
        pending = movement('x', 'otro', 3, 'pendiente')
        before = rules.obligations({}, [pending], NOW)
        self.assertEqual(before, rules.obligations(before, [], NOW))
        after = rules.obligations(before, [pending, movement('x', 'otro', 3)], NOW)
        self.assertEqual([x['micro'] for x in after.values()], [3000000])
        with self.assertRaises(rules.Denied):
            rules.obligations(after, [movement('x', 'otro', 2)], NOW)

    def test_ultimo_margen_independiente_por_fuente(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            for scenario in ('factura', 'incluidos', 'monedero', 'arranques'):
                with self.subTest(scenario=scenario):
                    folder = Path(tmp) / scenario
                    folder.mkdir()
                    procs = [subprocess.Popen([sys.executable, '-IB', '-c',
                               'import sys;sys.path.insert(0,sys.argv[1]);import test_admission as t;'
                               't.compete(*sys.argv[2:])', str(Path(__file__).parent), str(folder), key])
                             for key in ('uno', 'dos')]
                    try:
                        for key in ('uno', 'dos'):
                            fixture.wait_for_marker(folder / key)
                        (folder / 'go').touch()
                        self.assertEqual(sorted(p.wait(timeout=15) for p in procs), [0, 75])
                    finally:
                        for p in procs:
                            if p.poll() is None:
                                p.kill()
                            p.wait()

    def test_cambio_de_mes_futuro_y_redondeo(self):
        start = int(pool.epoch('2026-12-31T23:50:00Z'))
        cycles = [dict(desde=start, hasta=start + 1800, saldo=999999, piso=0, externo=0)]
        args = dict(cycles=cycles, bills={'2026-12': 0, '2027-01': 249900000},
                    wallet=10000000, floor=0, authorized=0, starts=0, rate=100000, settled={})
        first = rules.Session(VM, '1', start, start + 1600, 10, 'factura')
        self.assertEqual(rules.project(**args, sessions={first.key: first})['months']['2027-01'], 0)
        with self.assertRaises(rules.Denied):
            rules.project(**args, sessions={first.key: first.extend(start + 1700, 10)})
        with self.assertRaises(rules.Denied):
            rules.project(**args, sessions={first.key: rules.Session(VM, '1', start, start + 1, 1, 'monedero')})


def compete(folder, key):
    # El proveedor de este modelo impone un vencimiento absoluto incluso al emisor suspendido.
    folder = Path(folder)
    os.environ['HOME'] = str(folder)
    auth = authority.Authority(None, {'org': 'demo'})
    pool.private_dir(auth.root)
    scenario = folder.name
    source = 'incluidos' if scenario == 'arranques' else scenario
    factor = 201 if source == 'monedero' else 2
    duration = 1000 if source == 'monedero' else 9100
    vm = rules.Session(key, 'g', NOW, NOW + duration, factor, source, int(scenario == 'arranques'))
    (folder / key).touch()
    fixture.wait_for_marker(folder / 'go')
    try:
        with pool.lock(auth.root / 'org.lock'):
            book = auth.load() if auth.file.exists() else dict(version=1, revision=0, org='demo',
                                                               operations={}, effects={}, sessions={})
            book['sessions'][vm.key] = authority.asdict(vm)
            sessions = {k: rules.Session(**v) for k, v in book['sessions'].items()}
            book['projection'] = rules.project(
                cycles=[dict(desde=NOW, hasta=NOW + 86400, saldo=193200, piso=172800,
                             externo=1000) if scenario == 'incluidos' else
                        dict(desde=NOW, hasta=NOW + 86400, saldo=500000, piso=0, externo=0)],
                bills={'2026-11': 249810000}, wallet=14000000, floor=10000000, authorized=4000000,
                starts=1, rate=100000, sessions=sessions, settled={})
            book['effects'][key] = authority.asdict(authority.Effect(vm.key, 'resume', vm.end,
                                                                     'incierto', 'proveedor-acotado'))
            auth.commit(book)
        # Sin respuesta, el rival todavía encuentra este máximo en el libro.
    except rules.Denied:
        sys.exit(75)
