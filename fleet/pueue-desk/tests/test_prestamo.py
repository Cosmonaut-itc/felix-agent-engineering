"""A quiet desk lends one empty `rapidas` place to the next `otros` task, and nothing else changes."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
import unittest
import test_desk_slots
from test_desk_slots import BOOT, CONTROL_SOURCE, DeskFixture, load_source

with tempfile.TemporaryDirectory(dir='/tmp') as folder:
    control = load_source(Path(folder)/'control.py', 'shipped_control_prestamo', CONTROL_SOURCE)  # active table, not pinned
SECOND = 1_000_000_000
GIB = 1024**3
OTHERS = [g for g in control.GROUP_LIMITS if g != 'otros']
SHA = '0af444a76ae905527a2e07e5898db96fa7732497'
OTHER_BOOT = '9'*8+BOOT[8:]
PART = 'run=suite-'+'3'*54+'-'+'a'*24+f'-candidato repo={SHA} sha={SHA[:7]}'


class PrestamoTests(DeskFixture):
    def setUp(self):
        shipped = patch.object(test_desk_slots, 'control', control)
        shipped.start(); self.addCleanup(shipped.stop)
        super().setUp()
        self.now -= 3600  # leave schedule boundaries out
        self.engine.reconcile()
        self.low = dict(self.low, memory=20*GIB)
        self.high = dict(self.low, cpu=90)
        self.tasks, self.lost, self.silent, self.reads, self.statuses, self.breaks = {}, None, False, 0, 0, False
        self.gate_sample = self.at_sample = self.at_photo = None
        real_status, real_call = self.p.status, self.p.call
        def status():
            self.statuses += 1
            if self.silent:raise subprocess.CalledProcessError(1, ['double'])
            if self.reads == 2 and self.at_photo:  # the snapshot that follows the gate's sample
                hook, self.at_photo = self.at_photo, None
                hook()
            return dict(real_status(), tasks=copy.deepcopy(self.tasks))
        def call(*args):
            if args[0] == 'start' and len(args) == 2:
                self.p.calls.append(args)
                if self.lost != 'sin efecto':self.run_task(args[1])
                self.silent = self.lost == 'sin respuesta'
                if self.lost:raise subprocess.CalledProcessError(1, ['double'], stderr='SECRET-SENTINEL')
            else:real_call(*args)
        def pressure(proc):
            self.reads += 1
            if self.reads == 1:return self.sample
            if self.at_sample:self.at_sample()
            return self.gate_sample or self.sample
        self.p.status, self.p.call = status, call
        sensor = patch.object(control, 'pressure', side_effect=pressure)
        sensor.start(); self.addCleanup(sensor.stop)
        self.quota(3)
        for ident in (1,2,3):self.queue(ident, 'otros', run=True)
        self.queue(4, 'otros'); self.queue(5, 'otros')
        self.switch('activo')

    def quota(self, places):
        target = dict(control.desk_profile(self.now), otros=places)
        self.set_desire(target)
        self.p.groups['otros']['parallel_tasks'] = places

    def switch(self, text):(self.engine.directory/'prestamo').write_text(text)

    def queue(self, ident, group, run=False, **fields):
        stamp = control.utc_at(self.now-1000+ident)
        self.tasks[str(ident)] = dict(dict(id=ident, group=group, priority=0, created_at=stamp, dependencies=[], label=None,
                                           envs={'PRIVATE':'SECRET-SENTINEL'}, command='SECRET-SENTINEL', path='SECRET-SENTINEL',
                                           status={'Queued':{'enqueued_at':stamp}}), **fields)
        if run:self.run_task(ident)

    def run_task(self, ident):
        task = self.tasks[str(ident)]
        task['status'] = {'Running':dict(enqueued_at=task['status']['Queued']['enqueued_at'],start=control.utc_at(self.now))}

    def pause(self, ident):
        self.tasks[str(ident)]['status'] = {'Paused':self.tasks[str(ident)]['status']['Running']}

    def done(self, ident, result='Success'):
        detail, = self.tasks[str(ident)]['status'].values()
        now = control.utc_at(self.now)
        self.tasks[str(ident)]['status'] = {'Done':{'start':now, **detail, 'end':now, 'result':result}}

    def tick(self, readings=None, after=60*SECOND):
        """One guard process, which must not fail. Returns the ids it started.

        A swallowed error lends nothing either, so only a test that `breaks` the loan may leave one.
        """
        self.uptime += after; self.now += after/SECOND
        self.sample, self.reads, self.silent = readings or self.low, 0, False
        self.engine = control.MiniControl(self.p, self.engine.directory, clock=lambda:self.now,
                                          generation=lambda:self.gen, host='desk')
        self.engine.boot_clock = lambda:(BOOT, self.uptime)
        before, failed = len(self.p.calls), len(self.rows('prestamo_fallo'))
        with control.locked(self.engine.directory):self.engine.guard(None)
        if not self.breaks:self.assertEqual(len(self.rows('prestamo_fallo')), failed)
        return [c[-1] for c in self.p.calls[before:] if c[0] == 'start']

    def rows(self, *events):
        path = self.engine.directory/'guardia.log'
        return [r for r in map(json.loads, path.read_text().splitlines() if path.exists() else ()) if r['evento'] in (events or ('prestamo_intento','prestamo'))]

    def durable(self):return {k:v for k,v in self.fingerprint().items() if not k.endswith('guardia.log')}

    def permit(self, outcome, completed=None, boot=BOOT):
        stamp = control.utc_at(self.now-500)
        row = dict(boot_id=boot, reserved_ns=self.uptime-SECOND, completed_ns=completed, at=stamp, generation=self.gen, grupo='hasito',
                   id=90, created_at=stamp, enqueued_at=stamp, outcome=outcome)
        confirmed = dict(at=stamp, grupo='hasito', id=90) if outcome == 'confirmed' else None
        self.engine._save_admission(dict(version=1, last_attempt=row, last_confirmed=confirmed))

    def test_quiet_desk_lends_one_place_and_records_it(self):
        self.queue(6, 'rapidas', run=True)
        before = self.durable()
        self.assertEqual(self.tick(), [4])
        self.assertEqual(self.durable(), before)
        intent, loan = self.rows()
        common = dict(tick_id=loan['tick_id'], grupo='otros', id=4, modo='activo', presion=self.low,
                      cupos=dict(otros=3,rapidas=3), ocupadas=dict(otros=3,rapidas=1))
        self.assertEqual(intent, dict(common, utc=intent['utc'], evento='prestamo_intento'))
        self.assertEqual(loan, dict(common, utc=loan['utc'], evento='prestamo', resultado='confirmed'))
        summary = self.rows('guard_fin')[-1]
        self.assertEqual(summary, dict(utc=summary['utc'], evento='guard_fin', tick_id=loan['tick_id'], bloqueos=[]))
        self.assertNotIn('SECRET-SENTINEL', (self.engine.directory/'guardia.log').read_text())

    def test_live_loan_is_the_only_one_until_the_group_is_back_to_its_quota(self):
        for places in (2,3):
            with self.subTest(places=places):
                self.tasks.clear(); self.quota(places)
                for ident in range(places):self.queue(ident, 'otros', run=True)
                for ident in (10,11,12):self.queue(ident, 'otros')
                self.assertEqual([self.tick() for _ in range(3)], [[10],[],[]])
                self.done(0)
                self.assertEqual([self.tick() for _ in range(2)], [[11],[]])

    def test_below_its_quota_pueue_starts_the_next_one_itself(self):
        self.done(1)
        self.assertEqual(self.tick(), [])

    def test_paused_tasks_keep_their_place(self):
        self.pause(1)
        self.assertEqual(self.tick(), [4])
        self.done(4)
        for ident in (6,7,8):self.queue(ident, 'rapidas', run=True)
        self.pause(6)
        self.assertEqual(self.tick(), [])

    def test_switch_accepts_one_final_newline(self):
        for text in ('activo','activo\n'):
            with self.subTest(text=text):
                self.switch(text)
                self.assertEqual(self.tick(), [4]); self.done(4); self.queue(4, 'otros')

    def test_switch_off_reads_nothing_else(self):
        state = self.state(); state['startup_version'] = 1
        with self.engine.connect(write=True) as db:self.engine.store(db, state)
        path = self.engine.directory/'prestamo'
        with patch.object(control.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')) as run:
            def cost():
                self.statuses = 0; run.reset_mock()
                started = self.tick()
                return started, self.statuses, self.reads, run.call_count
            with patch.object(control.MiniControl, '_lend'):plain = cost()
            path.unlink()
            self.assertEqual(cost(), plain)
            path.mkdir()
            self.assertEqual(cost(), plain)
            path.rmdir()
            for text in ('','\n','activo\n\n','activo ',' activo','Activo','activo\r\n','activosombra','si','\xff'):
                with self.subTest(text=text):
                    self.switch(text)
                    self.assertEqual(cost(), plain)
            self.switch('activo'); path.chmod(0)
            if not os.access(path, os.R_OK):self.assertEqual(cost(), plain)
            path.chmod(0o600)
            self.assertEqual(self.rows(), [])
            self.assertEqual(cost(), ([4], plain[1]+3, 2, plain[3]+1))
            self.assertEqual(cost(), plain)  # with a live loan the pass's own snapshot is enough

    def test_shadow_writes_one_line_and_starts_nothing(self):
        self.switch('sombra\n')
        before = self.durable()
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.durable(), before)
        row, = self.rows()
        self.assertEqual(row, dict(utc=row['utc'], evento='prestamo', tick_id=row['tick_id'], grupo='otros', id=4, modo='sombra', presion=self.low,
                                   cupos=dict(otros=3,rapidas=3), ocupadas=dict(otros=3,rapidas=0)))
        self.queue(6, 'hasito')
        self.assertEqual(self.tick(), [])
        self.assertEqual(len(self.rows()), 1)

    def test_pressure_must_allow_reopening_twice_with_room_to_spare(self):
        for first, second in ((dict(self.low,cpu=22),self.low), (self.high,self.low), (self.low,dict(self.low,cpu=22)), (self.low,self.high),
                              (self.low,dict(self.low,memory=20*GIB-1))):
            with self.subTest(first=first, second=second):
                self.gate_sample = second
                self.assertEqual(self.tick(first), [])
                self.gate_sample = None
                for row in self.p.groups.values():row['status'] = 'Running'
                self.tick(self.low); self.tasks['4']['status'] = {'Queued':{'enqueued_at':self.tasks['4']['created_at']}}
        self.gate_sample = self.low
        self.assertEqual(self.tick(dict(self.low,memory=8*GIB)), [4])  # only the gate's sample needs the 20 GiB

    def test_both_groups_must_be_open_and_free_of_holds(self):
        for group in ('otros','rapidas'):
            with self.subTest(group=group, hold='paused'):
                self.p.groups[group]['status'] = 'Paused'
                self.assertEqual(self.tick(), [])
                self.p.groups[group]['status'] = 'Running'
                self.hold(group, [])
            with self.subTest(group=group, hold='reason'):
                self.hold(group, ['manual'])
                self.assertEqual(self.tick(), [])
                self.hold(group, [])
            with self.subTest(group=group, hold='mark'):
                self.engine.fence_pause(group)
                self.assertEqual(self.tick(), [])
                self.engine.pause_fence(group).unlink(); self.hold(group, [])
            with self.subTest(group=group, hold='client'), \
                    patch.object(control.MiniControl, 'client_blocked', lambda engine, name, opening=False:name == group):
                self.assertEqual(self.tick(), [])
        self.assertEqual(self.tick(), [4])

    def hold(self, group, reasons):
        state = self.state(); state['reasons'][group] = reasons
        with self.engine.connect(write=True) as db:self.engine.store(db, state)

    def test_full_rapidas_lends_nothing(self):
        for places in (3,2):  # Lowering the quota does not stop the tasks above it.
            with self.subTest(places=places):
                self.set_desire(dict(self.state()['desired'], rapidas=places)); self.p.groups['rapidas']['parallel_tasks'] = places
                for ident in (6,7,8):self.queue(ident, 'rapidas', run=True)
                started = []
                for ident in (6,7,8):
                    started.append(self.tick()); self.done(ident)
                self.assertEqual(started, [[],[4],[]] if places == 3 else [[],[],[4]])
                self.done(4); self.queue(4, 'otros')

    def test_work_waiting_in_any_other_managed_group_keeps_the_place(self):
        for group in OTHERS:
            with self.subTest(group=group):
                self.queue(6, group, label=PART if group == 'mitote-tren' else None)
                self.assertEqual(self.tick(), [])
                self.tasks['6']['status'] = {'Locked':dict(previous_status=self.tasks['6']['status'])}
                self.assertEqual(self.tick(), [])
        self.queue(6, 'ajeno')
        self.queue(7, 'hasito'); self.tasks['7']['status'] = {'Stashed':{'enqueue_at':None}}
        self.assertEqual(self.tick(), [4])

    def test_heavy_task_that_just_started_keeps_the_place(self):
        for group in OTHERS:
            with self.subTest(group=group):
                self.queue(6, group, run=True)
                self.assertEqual(self.tick(after=119*SECOND), [4] if group == 'rapidas' else [])
                self.assertEqual(self.tick(after=SECOND), [] if group == 'rapidas' else [4])
                self.done(4); self.queue(4, 'otros')
        for end in (self.done, self.pause):
            with self.subTest(end=end.__name__):
                self.queue(6, 'hasito', run=True); end(6)
                self.assertEqual(self.tick(after=119*SECOND), [])
                self.assertEqual(self.tick(after=SECOND), [4] if end == self.done else [])  # on pause it goes first
                self.done(4); self.queue(4, 'otros')
        self.queue(6, 'hasito', run=True); self.tasks['6']['status']['Running']['start'] = control.utc_at(self.now+600)
        self.assertEqual(self.tick(), [])
        self.breaks = True
        for failures, status in enumerate(({'Running':dict(start='ayer')}, {'Nuevo':{}}), 1):
            with self.subTest(status=status):
                self.tasks['6']['status'] = status
                self.assertEqual(self.tick(), [])
                self.assertEqual(len(self.rows('prestamo_fallo')), failures)

    def test_train_on_pause_resumes_before_any_loan(self):
        self.queue(6, 'mitote-tren', run=True, label=PART); self.now += 600; self.uptime += 600*SECOND; self.pause(6)
        self.p.groups['mitote-tren']['status'] = 'Paused'; self.hold('mitote-tren', ['pressure'])
        self.p.groups['jale']['status'] = 'Paused'; self.hold('jale', ['pressure'])
        self.engine._mark_opening(self.state(), 'jale', finished=True)
        self.assertEqual(self.tick(), [])  # its group still waits for its turn
        self.assertEqual(self.tick(), ['mitote-tren'])
        self.tasks['6']['status'] = {'Running':self.tasks['6']['status']['Paused']}
        self.assertEqual(self.tick(), [4])

    def test_opening_an_empty_group_does_not_keep_the_place(self):
        self.p.groups['hasito']['status'] = 'Paused'; self.hold('hasito', ['pressure'])
        self.assertEqual(self.tick(), ['hasito',4])

    def test_admission_permit_is_read_and_respected(self):
        self.permit('confirmed', self.uptime)
        self.assertEqual(self.tick(after=60*SECOND-1), [])
        before = self.durable()
        self.assertEqual(self.tick(after=1), [4])
        self.assertEqual(self.durable(), before)
        self.done(4); self.queue(4, 'otros')
        self.permit('confirmed', self.uptime+3600*SECOND, boot=OTHER_BOOT)  # after a restart only the uptime counts
        self.uptime = 0
        self.assertEqual(self.tick(after=60*SECOND-1), [])
        self.assertEqual(self.tick(after=1), [4])
        self.done(4); self.queue(4, 'otros')
        for outcome, boot in ((o,b) for o in ('reserved','unknown') for b in (BOOT,OTHER_BOOT)):
            with self.subTest(outcome=outcome, boot=boot):
                self.permit(outcome, boot=boot)
                before = self.durable()
                self.assertEqual(self.tick(after=600*SECOND), [])
                self.assertEqual(self.durable(), before)

    def test_store_without_a_permit_lends_nothing(self):
        with self.engine.connect(write=True) as db:db.execute('DROP TABLE guard_admission')
        self.assertEqual(self.tick(), [])

    def test_pass_that_admitted_a_train_part_lends_nothing(self):
        self.p.groups['mitote-tren']['status'] = 'Paused'; self.hold('mitote-tren', ['pressure'])
        self.queue(6, 'mitote-tren', label=PART)
        self.assertEqual(self.tick(), [6])
        self.assertEqual(self.tick(after=60*SECOND-1), ['mitote-tren'])  # its empty group opens as usual
        self.assertEqual(self.tick(after=1), [])  # the permit is free, but the part is still recent
        self.assertEqual(self.tick(), [4])

    def test_next_task_follows_pueue_order(self):
        self.queue(6, 'otros', priority=5); self.queue(7, 'otros', priority=5); self.queue(8, 'otros', priority=9, dependencies=[1])
        self.queue(9, 'otros', priority=-1); self.queue(10, 'otros', priority=10, dependencies=[99])
        self.tasks['4']['status'] = {'Queued':{'enqueued_at':control.utc_at(self.now)}}  # the last one queued keeps its id order
        order = []
        for _ in range(5):
            order += self.tick()
            self.done(order[-1])
        self.assertEqual(order, [6,7,4,5,9])
        self.done(1, dict(Failed=1)); self.queue(11, 'otros', run=True)
        self.assertEqual(self.tick(), [])
        self.done(1)
        self.assertEqual(self.tick(), [8])

    def test_change_between_the_first_snapshot_and_the_start_cancels_the_loan(self):
        def fill():
            for ident in (6,7,8):self.queue(ident, 'rapidas', run=True)
        cases = {g:(lambda g=g:self.queue(6, g, label=PART if g == 'mitote-tren' else None)) for g in OTHERS}
        cases.update({f'{g} started':(lambda g=g:self.queue(6, g, run=True)) for g in OTHERS if g != 'rapidas'})
        cases.update({f'{g} closed':(lambda g=g:self.p.groups[g].update(status='Paused')) for g in ('otros','rapidas')})
        cases.update(full=fill, finished=lambda:self.done(1), started=lambda:self.run_task(4), empty=lambda:(self.tasks.pop('4'),self.tasks.pop('5')))
        original = copy.deepcopy(self.tasks)
        for moment in ('at_sample','at_photo'):
            for name, change in cases.items():
                with self.subTest(name=name, moment=moment):
                    self.tasks = copy.deepcopy(original)
                    for group in ('otros','rapidas'):self.p.groups[group]['status'] = 'Running'; self.hold(group, [])
                    setattr(self, moment, change)
                    self.assertEqual(self.tick(), [])
                    self.at_sample = self.at_photo = None
        self.assertEqual(self.rows(), [])

    def test_schedule_change_in_the_middle_cancels_the_loan(self):
        def cross():self.now += 3600
        for moment, lines in (('at_sample',[]), ('at_photo',['prestamo_intento'])):
            with self.subTest(moment=moment):
                now = self.now
                setattr(self, moment, cross)
                self.assertEqual(self.tick(), [])
                self.assertEqual([r['evento'] for r in self.rows()], lines)
                self.at_sample, self.now = None, now

    def test_slow_sequence_never_reaches_the_start(self):
        slow = patch.object(control, 'GATE_SECONDS', -1); self.addCleanup(patch.stopall)
        self.at_photo = slow.start
        self.assertEqual(self.tick(), [])
        self.assertEqual([r['evento'] for r in self.rows()], ['prestamo_intento'])

    def test_lost_reply_makes_no_second_loan_and_never_holds_the_train(self):
        self.lost = 'sin respuesta'  # the task runs, but neither the start nor the next status answers
        self.assertEqual(self.tick(), [4])
        self.assertEqual(self.rows('prestamo')[-1]['resultado'], 'unknown')
        self.lost = None
        self.assertEqual(self.tick(), [])
        self.p.groups['mitote-tren']['status'] = 'Paused'; self.hold('mitote-tren', ['pressure'])
        self.queue(6, 'mitote-tren', label=PART)
        self.assertEqual(self.tick(after=SECOND), [6])

    def test_pueue_that_never_answers_does_not_hold_the_pass(self):
        stub = self.engine.directory/'pueue'
        stub.write_text('#!/bin/sh\n[ "$1" != "$(cat "$0.hangs")" ] || exec sleep 60\n'); stub.chmod(0o755)
        hangs = self.engine.directory/'pueue.hangs'
        double, self.p = self.p, control.Pueue(stub)  # the real client: only its process limits end the call
        self.p.groups, self.p.calls = double.groups, double.calls
        def status():
            control.Pueue.call(self.p, 'status')
            return double.status()
        self.p.status = status
        for command, events in (('start',['prestamo_intento','prestamo']), ('status',['prestamo_fallo'])):
            with self.subTest(command=command), patch.object(control, 'GATE_SECONDS', 1):
                (self.engine.directory/'guardia.log').unlink(missing_ok=True)
                hangs.write_text('')
                self.at_sample, self.breaks = (lambda:hangs.write_text(command)), command == 'status'
                began = time.monotonic()
                self.tick()
                self.assertLess(time.monotonic()-began, 10)
                rows = self.rows('prestamo_intento','prestamo','prestamo_fallo')
                self.assertEqual([r['evento'] for r in rows], events)
                self.assertEqual(rows[-1].get('resultado', rows[-1].get('error')), 'unknown' if command == 'start' else 'TimeoutExpired')
                self.assertEqual(self.rows('guard_fin')[-1]['bloqueos'], [])
                self.assertIsNone(self.p.deadline)  # the rest of the guard keeps its own waits

    def test_reused_id_is_not_a_confirmed_loan(self):
        def another(ident):
            now = control.utc_at(self.now)
            self.tasks[str(ident)].update(created_at=now, status={'Running':dict(enqueued_at=now,start=now)})
        self.run_task = another
        self.assertEqual(self.tick(), [4])
        self.assertEqual(self.rows('prestamo')[-1]['resultado'], 'unknown')

    def test_start_without_effect_retries_the_same_task(self):
        self.lost = 'sin efecto'
        self.assertEqual([self.tick(), self.tick()], [[4],[4]])
        self.assertEqual([r['resultado'] for r in self.rows('prestamo')], ['unknown','unknown'])
        self.lost = None
        self.assertEqual([self.tick(), self.tick()], [[4],[]])

    def test_failure_of_the_loan_never_fails_the_pass(self):
        real = control.log
        def broken(directory, event, **fields):
            if event == 'prestamo_intento':raise OSError('disk')
            return real(directory, event, **fields)
        self.breaks = True
        with patch.object(control, 'log', broken):self.assertEqual(self.tick(), [])
        def unreadable():raise RuntimeError('no snapshot')
        self.at_photo = unreadable
        self.assertEqual(self.tick(), [])
        self.assertEqual([(r['modo'],r['error']) for r in self.rows('prestamo_fallo')], [('activo','OSError'),('activo','RuntimeError')])
        with patch.object(control, 'loan_candidate', side_effect=KeyError('SECRET-SENTINEL')), \
                patch.object(control, 'log', lambda directory, event, **fields:broken(directory, event.replace('fallo','intento'), **fields)):
            self.assertEqual(self.tick(), [])  # not even its own failure line
        self.assertNotIn('SECRET-SENTINEL', (self.engine.directory/'guardia.log').read_text())
        self.assertEqual({r['evento'] for r in self.rows('guard_fin','retenido')}, {'guard_fin'})

    def test_a_gate_that_breaks_is_not_a_quiet_queue(self):
        state = self.state(); state['startup_version'] = 1  # the installed guard also asks Docker
        with self.engine.connect(write=True) as db:self.engine.store(db, state)
        status, self.breaks, broken = self.p.status, True, None
        def expired(where):  # only the loan's calls carry a deadline, and its gate asks before the second sample
            if broken == where and getattr(self.p, 'deadline', None) and self.reads == 1:raise subprocess.TimeoutExpired(['SECRET-SENTINEL'], 5)
        def answer():
            expired('pueue'); return status()
        def docker(argv, **limits):
            self.assertEqual(argv, ['/usr/bin/docker','info']); expired('docker')
        self.p.status = answer
        with patch.object(control.subprocess, 'run', side_effect=docker):
            for mode in ('sombra','activo'):
                self.switch(mode)
                for broken in ('docker','pueue'):
                    with self.subTest(mode=mode, broken=broken):
                        (self.engine.directory/'guardia.log').unlink(missing_ok=True)
                        before = self.durable()
                        self.assertEqual(self.tick(), [])
                        self.assertEqual([(r['modo'],r['error']) for r in self.rows('prestamo_fallo')], [(mode,'TimeoutExpired')])
                        self.assertEqual([r['bloqueos'] for r in self.rows('guard_fin')], [[]])
                        self.assertNotIn('SECRET-SENTINEL', (self.engine.directory/'guardia.log').read_text())
                        self.assertEqual((self.rows(), self.durable()), ([], before))
            broken = None
            self.breaks = False
            self.assertEqual(self.tick(), [4])
            self.done(4); self.gate_sample = self.high  # a denial leaves no line
            self.assertEqual(self.tick(), [])

    def test_pressure_after_a_loan_pauses_as_always(self):
        self.assertEqual(self.tick(), [4])
        self.assertEqual(self.tick(self.high), [])
        self.assertEqual({g for g in control.GROUP_LIMITS if self.p.groups[g]['status'] == 'Paused'}, set(control.GROUP_LIMITS)-{'rapidas'})
        self.assertEqual(self.state()['reasons']['otros'], ['pressure'])


if __name__ == '__main__':
    unittest.main()
