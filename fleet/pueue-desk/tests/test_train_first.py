"""A waiting merge-train part takes the next heavy turn; every other group keeps getting turns."""
import copy
import io
import json
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch
import unittest
import test_desk_slots
from test_desk_slots import BOOT, CONTROL_SOURCE, DeskFixture, load_source
from test_startup import task as stored_task

with tempfile.TemporaryDirectory(dir='/tmp') as folder:
    control = load_source(Path(folder)/'control.py', 'shipped_control_train', CONTROL_SOURCE)  # active table, not pinned
SECOND = 1_000_000_000
HEAVY = [g for g in control.GROUP_LIMITS if g != 'rapidas']
SHA = '0af444a76ae905527a2e07e5898db96fa7732497'
SUFFIX = f' repo={SHA} sha={SHA[:7]}'
LOT = 'run=suite-'+'9'*64+'-desk'+SUFFIX
PART = 'run=suite-'+'3'*54+'-'+'a'*24+'-candidato'+SUFFIX
SESSION = 'run=suite-'+'9'*64+'-desk repo=Hasito sha='+SHA[:7]


class TrainFirstTests(DeskFixture):
    def setUp(self):
        shipped = patch.object(test_desk_slots, 'control', control)
        shipped.start(); self.addCleanup(shipped.stop)
        super().setUp()
        self.now -= 3600  # leave schedule boundaries out
        self.engine.reconcile()
        self.boot = BOOT
        self.sample, self.lost = self.low, False
        self.mid, self.high = dict(self.low, cpu=22), dict(self.low, cpu=90)
        self.tasks = {}
        real_status, real_call = self.p.status, self.p.call
        self.p.status = lambda:dict(real_status(), tasks=copy.deepcopy(self.tasks))
        def call(*args):
            if args[0] == 'start' and len(args) == 2:
                self.p.calls.append(args)
                task = self.tasks[str(args[1])]
                if not self.lost:
                    task['status'] = {'Running':dict(enqueued_at=task['status']['Queued']['enqueued_at'],start=control.utc_at(self.now))}
                else:raise subprocess.CalledProcessError(1, ['double'])
            else:real_call(*args)
        self.p.call = call
        sensor = patch.object(control, 'pressure', side_effect=lambda p:self.sample)
        sensor.start(); self.addCleanup(sensor.stop)
        self.tick(self.high)

    def queue(self, ident, group, label=None, priority=0):
        stamp = control.utc_at(self.now-1000+ident)
        self.tasks[str(ident)] = dict(id=ident, group=group, priority=priority, created_at=stamp, dependencies=[], label=label,
                                      status={'Queued':{'enqueued_at':stamp}})

    def done(self, ident):
        self.tasks[str(ident)]['status'] = {'Done':dict(result='Success')}

    def tick(self, readings=None, after=0):
        """One guard process. Returns the ids and groups it started."""
        self.uptime += after; self.now += after/SECOND
        self.sample = readings or self.low
        self.engine = control.MiniControl(self.p, self.engine.directory, clock=lambda:self.now,
                                          generation=lambda:self.gen, host='desk')
        self.engine.boot_clock = lambda:(self.boot, self.uptime)
        before = len(self.p.calls)
        with control.locked(self.engine.directory):
            try:self.engine.guard(None)
            except control.ADMISSION_ERRORS:pass
        return [c[-1] for c in self.p.calls[before:] if c[0] == 'start']

    def last(self):return json.loads((self.engine.directory/'guardia.log').read_text().splitlines()[-1])

    def test_middle_pressure_admits_the_train_before_older_work(self):
        self.queue(1,'jale'); self.queue(2,'otros'); self.queue(3,'mitote-tren',PART)
        self.assertEqual([self.tick(self.mid, after=60*SECOND) for _ in range(3)], [[3],[1],[2]])

    def test_priority_never_passes_the_train(self):
        self.queue(1,'hasito',SESSION,priority=9); self.queue(2,'otros',priority=9); self.queue(3,'hasito',LOT)
        self.assertEqual([self.tick(self.mid, after=60*SECOND) for _ in range(3)], [[3],[1],[2]])

    def test_priority_decides_between_train_parts_of_one_group(self):
        for pressure in (self.mid, self.low):
            with self.subTest(cpu=pressure['cpu']):
                self.tasks.clear()
                self.queue(1,'hasito',LOT); self.queue(2,'mitote-tren',PART); self.queue(3,'hasito',LOT,priority=5)
                self.assertEqual([self.tick(pressure, after=60*SECOND) for _ in range(3)], [[3],[1],[2]])

    def test_low_pressure_starts_the_train_by_id_and_opens_no_group(self):
        self.queue(1,'jale'); self.queue(2,'hasito',SESSION); self.queue(3,'hasito',LOT)
        self.assertEqual(self.tick(after=120*SECOND), [3])
        self.assertEqual({self.p.groups[g]['status'] for g in HEAVY}, {'Paused'})
        self.assertEqual(self.last()['evento'], 'admision_una')
        self.assertEqual(self.tick(after=60*SECOND), [min(('hasito','jale'),key=HEAVY.index)])

    def test_every_train_name_the_engine_writes_is_recognised(self):
        tail = '-'+'a'*24
        for name in ('suite-'+'9'*64+'-desk','suite-'+'9'*64+'-desk-2','suite-'+'9'*64+'-boat-2','diag-'+'9'*64+'-desk','repro-'+'9'*64+'-desk',
                     'suite-'+'3'*54+tail+'-candidato-r2','suite-'+'3'*54+tail+'-base-1','diag-'+'3'*55+tail+'-intento-1','repro-'+'3'*54+tail+'-intento-3'):
            for group in ('hasito','mitote-tren'):
                with self.subTest(name=name,group=group):
                    self.assertTrue(control.is_train(dict(group=group,label='run='+name+SUFFIX)))

    def test_anything_else_keeps_todays_order(self):
        other = 'run=suite-'+'9'*64+'-desk'
        labels = [None, '', 7, SESSION, other, other+f' repo={SHA} sha=1111111', other+f' repo={SHA} sha={SHA[:7]}+', other+f' repo={SHA[:39]} sha={SHA[:7]}',
                  LOT+' x', 'x '+LOT, LOT.replace('suite-','dirigida-'), 'run=suite-'+'9'*53+'-desk'+SUFFIX, LOT.replace('9'*64,'9'*65)]
        for label in labels:
            with self.subTest(label=label):
                self.assertFalse(control.is_train(dict(group='hasito',label=label)))
        self.assertFalse(control.is_train(dict(group='hasito')))
        self.assertFalse(control.is_train(dict(group='otros',label=LOT)))
        self.queue(1,'jale'); self.queue(2,'hasito',SESSION); self.queue(3,'otros',LOT)
        self.assertEqual([self.tick(self.mid, after=60*SECOND) for _ in range(3)], [[1],[2],[3]])

    def test_full_train_group_leaves_the_turn_to_the_others(self):
        self.queue(1,'jale'); self.queue(2,'mitote-tren',PART); self.queue(3,'mitote-tren',PART)
        self.assertEqual(self.tick(self.mid, after=60*SECOND), [2])
        self.assertEqual(self.tick(self.mid, after=60*SECOND), [1])
        self.assertEqual(self.tick(after=120*SECOND), [self.first_queued_group()])

    def first_queued_group(self):
        queued = {t['group'] for t in self.tasks.values() if 'Queued' in t['status']}
        return next(g for g in HEAVY if g in queued)

    def test_endless_train_queue_never_starves_another_group(self):
        for readings, gap in ((self.mid, 60*SECOND), (self.low, 120*SECOND)):
            with self.subTest(cpu=readings['cpu']):
                self.tasks.clear(); self.tick(self.high, after=SECOND)
                others = [g for g in HEAVY if g not in control.TRAIN_GROUPS]
                for ident, group in enumerate(others):self.queue(ident, group)
                for ident in range(100,140):self.queue(ident, 'mitote-tren' if ident%2 else 'hasito', PART if ident%2 else LOT)
                places = sum(self.p.groups[g]['parallel_tasks'] for g in control.TRAIN_GROUPS)
                served, train = set(), 0
                for _ in range(len(HEAVY)+places):
                    for item in self.tick(readings, after=gap):
                        served.add(item if type(item) is str else self.tasks[str(item)]['group'])
                        train += type(item) is int and item >= 100
                self.assertLessEqual(set(others), served)
                self.assertTrue(0 < train <= places)

    def test_train_waits_for_the_last_opening(self):
        self.queue(1,'jale')
        self.assertEqual(self.tick(after=120*SECOND), ['jale'])
        self.queue(2,'mitote-tren',PART)
        self.assertEqual(self.tick(after=120*SECOND-1), [])
        self.assertEqual(self.tick(after=1), [2])

    def test_train_that_cannot_start_yet_does_not_hold_the_groups(self):
        self.queue(1,'jale'); self.queue(2,'hasito',LOT); self.queue(3,'hasito',LOT)
        self.assertEqual(self.tick(self.mid, after=60*SECOND), [2])
        self.assertEqual(self.tick(after=30*SECOND), [self.first_queued_group()])  # inside the 60 s between admissions
        self.assertIn(dict(grupo=None,operacion='one',causa='cooldown'), self.last()['bloqueos'])
        self.assertNotEqual(self.last()['evento'], 'tope_alcanzado')

    def test_lost_reply_opens_nothing_in_that_pass_and_groups_follow_later(self):
        self.queue(1,'jale'); self.queue(2,'mitote-tren',PART)
        self.lost = True
        self.assertEqual(self.tick(after=120*SECOND), [2])
        self.assertEqual(self.tick(after=60*SECOND), [self.first_queued_group()])  # the uncertain permit only holds admissions by id
        self.assertIn('admission_unknown', [b['causa'] for b in self.last()['bloqueos']])

    def test_errors_while_choosing_the_train_leave_todays_opening(self):
        self.queue(1,'jale'); self.queue(2,'mitote-tren',PART)
        for name in ('_candidate','_one'):
            with self.subTest(name=name), patch.object(control.MiniControl, name, side_effect=ValueError('unreadable')):
                self.assertIn(self.tick(after=120*SECOND), (['jale'],['mitote-tren']))
                self.tick(self.high, after=SECOND)

    def test_session_work_alone_never_starts_by_id_with_low_pressure(self):
        self.queue(1,'jale'); self.queue(2,'hasito',SESSION)
        with patch.object(control.MiniControl, '_one') as one:
            self.assertEqual(self.tick(after=120*SECOND), [self.first_queued_group()])
            one.assert_not_called()

    def test_train_replaced_by_session_work_before_the_start_is_not_admitted(self):
        self.queue(1,'jale'); self.queue(2,'mitote-tren',PART)
        real = control.MiniControl._one
        def withdrawn(engine, *args):
            del self.tasks['2']
            return real(engine, *args)
        with patch.object(control.MiniControl, '_one', withdrawn):
            self.assertEqual(self.tick(after=120*SECOND), ['jale'])

    def test_manual_pause_and_high_pressure_hold_the_train(self):
        self.queue(1,'mitote-tren',PART)
        self.assertEqual(self.tick(self.high, after=120*SECOND), [])
        self.engine.manual('mitote-tren')
        self.assertNotIn(1, self.tick(self.mid, after=60*SECOND)+self.tick(after=120*SECOND))


    def jale(self, ident, ref='job-Abcd1234', key='pao-jale-'+'7'*64+'.inicial', group='pesadas', claim=None, **fields):
        """Queue a task as Jale's launcher does: no label, and a claim under its key."""
        if not hasattr(self, 'claims'):
            queue = self.root/'jale-pueue'
            self.claims = queue/'claves'; self.claims.mkdir(parents=True)
            place = patch.object(control, 'JALE_QUEUE', queue); place.start(); self.addCleanup(place.stop)
        self.queue(ident, group)
        self.tasks[str(ident)]['command'] = f'exec bash {control.JALE_QUEUE}/{ref}/task.sh'
        if key:
            (self.claims/(key+'.json')).write_text(claim if claim is not None else json.dumps(dict(dict(id=str(ident),ref=ref,sha=SHA), **fields)))

    def test_jale_train_part_takes_the_next_turn_in_any_heavy_group(self):
        for phase in ('inicial','relevo'):
            for group in ('pesadas','jale'):
                with self.subTest(phase=phase, group=group):
                    self.tasks.clear()
                    self.queue(1,'otros'); self.queue(2,group); self.jale(3, key='pao-jale-'+'7'*64+'.'+phase, group=group)
                    self.assertEqual([self.tick(self.mid, after=60*SECOND) for _ in range(3)], [[3],[1],[2]])
                    (self.claims/('pao-jale-'+'7'*64+'.'+phase+'.json')).unlink()

    def test_jale_train_part_starts_by_id_with_low_pressure(self):
        self.queue(1,'otros'); self.queue(2,'pesadas'); self.jale(3)
        self.assertEqual(self.tick(after=120*SECOND), [3])

    def test_jale_work_without_an_exact_train_claim_keeps_todays_order(self):
        key = 'pao-jale-'+'7'*64+'.inicial'
        cases = dict(no_claim=dict(key=None), session=dict(key='jale-'+'7'*40+'.inicial'), short=dict(key='pao-jale-'+'7'*63+'.inicial'),
                     suffix=dict(key=key+'.tmp'), other_task=dict(id='9'), other_job=dict(ref_claim='job-Zzzz9999'), number=dict(id=2),
                     broken=dict(claim='{'), listed=dict(claim='[]'), unhashable=dict(id=[]), empty=dict(claim='{}'))
        for name, case in cases.items():
            with self.subTest(name=name):
                self.tasks.clear()
                for path in self.claims.iterdir() if hasattr(self,'claims') else ():path.unlink()
                other = case.pop('ref_claim', None)
                self.queue(1,'otros'); self.jale(2, **case)
                if other:(self.claims/(key+'.json')).write_text(json.dumps(dict(id='2',ref=other)))
                self.assertEqual([self.tick(self.mid, after=60*SECOND) for _ in range(2)], [[1],[2]])

    def test_jale_claim_never_covers_another_command(self):
        self.jale(2)
        order = self.tasks['2']['command']
        for command in (None, 'true; '+order, order+' x', order.replace('task.sh','body.sh'), order.replace('jale-pueue','ajeno'), order.replace('exec bash','exec  bash')):
            with self.subTest(command=command):
                self.assertEqual(control.jale_train_ids({'2':dict(self.tasks['2'], command=command)}), set())
        self.assertEqual(control.jale_train_ids(self.tasks), {2})

    def test_one_unreadable_claim_hides_no_other_and_a_missing_folder_is_no_train(self):
        self.jale(2)
        (self.claims/('pao-jale-'+'1'*64+'.inicial.json')).mkdir()
        (self.claims/('pao-jale-'+'2'*64+'.inicial.json')).write_bytes(b'\xff')
        self.assertEqual(control.jale_train_ids(self.tasks), {2})
        self.claims.rename(self.root/'fuera')
        self.assertEqual(control.jale_train_ids(self.tasks), set())

    def release(self, group):
        with control.locked(self.engine.directory):self.engine.release(group)

    def reasons(self, group):
        with self.engine.connect() as db:return self.engine.state(db)['reasons'].get(group)

    def test_released_pause_opens_nothing_and_the_next_pass_decides(self):
        self.queue(1,'hasito')
        self.engine.manual('hasito')
        self.assertEqual(self.tick(self.mid, after=60*SECOND), [])
        before = len(self.p.calls)
        self.sample = self.high
        self.release('hasito')
        self.assertEqual([c for c in self.p.calls[before:] if c[0] != 'status'], [])
        self.assertEqual(self.reasons('hasito'), ['pressure'])
        self.assertEqual(self.last(), dict(self.last(), evento='pausa_suelta', grupo='hasito'))
        self.assertEqual(self.tick(self.high, after=60*SECOND), [])
        self.assertEqual(self.tick(self.mid, after=60*SECOND), [1])

    def test_release_removes_the_pause_mark_only_after_saving_the_new_owner(self):
        self.engine.fence_pause('hasito', 'pressure')
        self.engine.manual('hasito')
        self.assertEqual(self.engine.fence_reason('hasito'), 'manual')
        with patch.object(self.engine, 'store', side_effect=OSError('disk')), self.assertRaises(OSError):
            self.release('hasito')
        self.assertEqual((self.engine.fence_reason('hasito'), 'manual' in self.reasons('hasito')), ('manual', True))
        self.release('hasito')
        self.assertEqual((self.engine.fence_reason('hasito'), self.reasons('hasito')), (None, ['pressure']))

    def test_release_accepts_a_manual_pause_known_only_by_its_mark(self):
        # A protective close with an unreadable state leaves the mark and nothing in SQLite.
        self.engine.fence_pause('hasito')
        self.assertNotIn('manual', self.reasons('hasito'))
        try:
            self.release('hasito')
        except ValueError as error:
            self.fail(error)
        self.assertEqual((self.engine.fence_reason('hasito'), self.reasons('hasito')), (None, ['pressure']))

    def test_release_refuses_anything_but_a_plain_manual_pause(self):
        def refused(group):
            before = self.fingerprint()
            with self.assertRaises(ValueError):self.release(group)
            self.assertEqual(self.fingerprint(), before)
        refused('hasito')  # paused by pressure
        self.engine.manual('hasito')
        with self.engine.connect() as db:state = self.engine.state(db)
        state['reasons']['hasito'] = ['ambiguous', 'manual']
        with self.engine.connect(write=True) as db:self.engine.store(db, state)
        refused('hasito')
        state['reasons']['hasito'] = ['manual']
        with self.engine.connect(write=True) as db:self.engine.store(db, state)
        self.p.groups['hasito']['status'] = 'Running'
        refused('hasito')

    def reboot(self, *paused):
        """Pause by hand, stop Pueue and come back through the real preparer. The guard has not run yet."""
        for group in paused:self.engine.manual(group)
        self.processes, self.docker = [], None
        def run(argv, **kwargs):
            self.processes.append(argv)
            if argv == ['/usr/bin/docker','info'] and self.docker:raise self.docker
            return subprocess.CompletedProcess(argv, 1 if argv[0] == '/bin/ps' else 0, '', '')
        processes = patch.object(control.subprocess, 'run', side_effect=run)
        processes.start(); self.addCleanup(processes.stop)
        state = self.state(); state['startup_version'] = 1
        with self.engine.connect(write=True) as db:self.engine.store(db, state)
        data = self.root/'data'; data.mkdir()
        tasks = {i:dict(stored_task(t['id'], t['status'], t['group']), **t) for i, t in self.tasks.items()}
        (data/'state.json').write_text(json.dumps(dict(groups=self.p.groups, tasks=tasks)))
        with control.locked(self.engine.directory), patch.object(self.p, 'status', side_effect=subprocess.CalledProcessError(1, ['off'])):
            image = control.prepare_start(self.engine, data/'state.json', dict(data=data, pid_file=self.root/'pid'))
        self.p.groups, self.gen = image['groups'], self.gen[:-1]+'2'

    def refused_release(self, group, message):
        before = self.fingerprint(), len(self.p.calls)
        with self.assertRaisesRegex(ValueError, message):self.release(group)
        self.assertEqual((self.fingerprint(), len(self.p.calls)), before)

    def test_after_a_reboot_released_groups_take_turns_and_the_rest_stay_closed(self):
        for ident, group in enumerate(('hasito','jale','otros','caja'), 1):self.queue(ident, group)
        self.queue(5, 'hasito')
        groups = ('hasito','jale','otros','caja')
        self.reboot(*control.GROUP_LIMITS)
        busy = dict(self.low, cpu=40)
        self.assertEqual(self.tick(busy, after=60*SECOND), [])
        self.assertEqual(self.reasons('hasito'), ['manual','pressure','startup'])
        for group in groups[:3]:self.release(group)
        self.assertEqual([self.reasons(g) for g in groups], [['pressure']]*3+[['manual','pressure','startup']])
        self.assertEqual({g['status'] for g in self.p.groups.values()}, {'Paused'})
        self.assertNotIn('hasito', self.state()['startup']['holds'])
        self.assertEqual(self.tick(busy, after=60*SECOND), [])
        self.assertEqual([self.tick(self.mid, after=60*SECOND) for _ in range(5)], [[1],[2],[3],[5],[]])
        opened = [self.tick(self.low, after=60*SECOND) for _ in range(6)]
        self.assertEqual([len(turn) for turn in opened], [1,0,1,0,1,0])
        self.assertEqual({g for turn in opened for g in turn}, set(groups[:3]))
        self.assertEqual(self.p.groups['caja']['status'], 'Paused')

    def test_after_a_reboot_release_waits_for_the_guard_and_for_docker(self):
        self.reboot('hasito')
        self.refused_release('hasito', 'Arranque sin verificar')
        self.tick(self.high, after=60*SECOND)
        for error in (subprocess.TimeoutExpired(['docker'], 5), subprocess.CalledProcessError(1, ['docker']), OSError('absent')):
            self.docker = error
            self.refused_release('hasito', 'Docker no responde')
        self.docker = None
        with patch.object(self.p, 'status', side_effect=subprocess.CalledProcessError(1, ['pueue'])), self.assertRaises(subprocess.CalledProcessError):
            self.release('hasito')
        self.assertEqual(self.reasons('hasito'), ['manual','pressure','startup'])
        self.release('hasito')
        self.assertEqual(self.reasons('hasito'), ['pressure'])

    def test_after_a_reboot_release_refuses_a_pause_of_unknown_origin(self):
        self.tick(self.low, after=60*SECOND)
        state = self.state()
        state['reasons']['hasito'] = []
        with self.engine.connect(write=True) as db:self.engine.store(db, state)
        self.p.groups['hasito']['status'] = 'Paused'  # paused straight in Pueue, by nobody we know
        self.reboot('jale')
        self.tick(self.high, after=60*SECOND)
        self.assertEqual(self.state()['startup']['holds']['hasito'], 'pausa de origen desconocido')
        self.refused_release('hasito', 'pausa de origen desconocido')

    def test_release_command_needs_an_adopted_desk_and_a_group(self):
        errors = io.StringIO()
        def run(*args, directory=self.engine.directory):
            with patch.object(control, 'STATE_DIR', directory), patch.object(control, 'Pueue', return_value=self.p), patch('sys.argv', ['control.py','soltar',*args]), \
                 patch('sys.stderr', errors):
                control.main()
        self.engine.manual('hasito')
        for args, message in (((), 'soltar necesita un grupo del desk'), (('hasito','--host','mini'), 'soltar necesita un grupo del desk'), (('ajeno',), 'grupo desconocido')):
            with self.subTest(args=args), self.assertRaises(SystemExit):run(*args)
            self.assertIn(message, errors.getvalue().splitlines()[-1])
        with self.assertRaises(ValueError):run('hasito', directory=self.root/'sin-adoptar')
        self.assertIn('manual', self.reasons('hasito'))
        run('hasito')
        self.assertEqual(self.reasons('hasito'), ['pressure'])


if __name__ == '__main__':
    unittest.main()
