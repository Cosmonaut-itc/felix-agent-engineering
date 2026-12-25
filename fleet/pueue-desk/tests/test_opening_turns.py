"""Heavy groups reopen one at a time, two minutes apart, least recently opened first."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch
import unittest
import test_desk_slots
from test_desk_slots import BOOT, CONTROL_SOURCE, DeskFixture, load_source

with tempfile.TemporaryDirectory(dir='/tmp') as folder:
    control = load_source(Path(folder)/'control.py', 'shipped_control', CONTROL_SOURCE)  # active table, not pinned
SECOND = 1_000_000_000
HEAVY = [g for g in control.GROUP_LIMITS if g != 'rapidas']


class OpeningTurnsTests(DeskFixture):
    def setUp(self):
        shipped = patch.object(test_desk_slots, 'control', control)
        shipped.start(); self.addCleanup(shipped.stop)
        super().setUp()
        self.now -= 3600  # leave schedule boundaries out
        self.engine.reconcile()
        self.sample = self.low
        self.mid = dict(self.low, cpu=22)
        self.high = dict(self.low, cpu=90)
        self.tasks = {}
        real_status = self.p.status
        self.p.status = lambda:dict(real_status(), tasks=copy.deepcopy(self.tasks))
        sensor = patch.object(control, 'pressure', side_effect=lambda p:self.sample)
        sensor.start(); self.addCleanup(sensor.stop)
        for ident, group in enumerate(HEAVY):
            self.queue(ident, group)
        self.tick(self.high)
        self.assertEqual(self.paused(), HEAVY)
        self.p.calls.clear()

    def queue(self, ident, group):
        stamp = control.utc_at(self.now-100+ident)
        self.tasks[str(ident)] = dict(id=ident, group=group, priority=0, created_at=stamp, dependencies=[],
                                      status={'Queued':{'enqueued_at':stamp}})

    def tick(self, readings=None, after=0):
        """One guard process: a new engine that only shares the durable files."""
        self.uptime += after
        self.sample = readings or self.low
        self.engine = control.MiniControl(self.p, self.engine.directory, clock=lambda:self.now,
                                          generation=lambda:self.gen, host='desk')
        self.engine.boot_clock = lambda:(self.boot, self.uptime)
        before = len(self.p.calls)
        with control.locked(self.engine.directory):
            try:self.engine.guard(None)
            except control.ADMISSION_ERRORS:pass
        return [c[2] for c in self.p.calls[before:] if c[:2] == ('start','-g')]

    boot = BOOT

    def paused(self):return [g for g in HEAVY if self.p.groups[g]['status'] == 'Paused']
    def last(self):return json.loads((self.engine.directory/'guardia.log').read_text().splitlines()[-1])

    def write_mark(self, value):
        state = self.state(); state['heavy_opening'] = value
        with self.engine.connect(write=True) as db:self.engine.store(db, state)

    def test_seven_paused_groups_and_one_good_reading_open_one(self):
        self.assertEqual(len(HEAVY), 7)
        self.assertEqual(self.tick(), HEAVY[:1])
        self.assertEqual(self.last()['bloqueos'], [dict(grupo=None,operacion='resume',causa='cooldown')])

    def test_next_group_waits_two_full_minutes(self):
        self.tick()
        self.assertEqual(self.tick(after=60*SECOND), [])
        self.assertEqual(self.tick(after=60*SECOND-1), [])
        self.assertEqual(self.tick(after=1), HEAVY[1:2])

    def test_reading_older_than_the_wait_does_not_open(self):
        self.tick()
        self.uptime += 120*SECOND-1
        def slow(proc):
            self.uptime += SECOND
            return self.low
        with patch.object(control, 'pressure', side_effect=slow):
            self.assertEqual(self.tick(), [])

    def test_wait_starts_when_the_opening_ends(self):
        real = self.p.call
        def slow(*args):
            real(*args)
            if args[0] == 'start':self.uptime += 5*SECOND
        with patch.object(self.p, 'call', side_effect=slow):self.tick()
        self.assertEqual(self.tick(after=120*SECOND-1), [])
        self.assertEqual(self.tick(after=1), HEAVY[1:2])

    def test_bad_reading_midway_stops_the_rest_and_closes_all(self):
        self.tick(); self.tick(after=120*SECOND)
        self.assertEqual(self.paused(), HEAVY[2:])
        self.assertEqual(self.tick(self.mid, after=120*SECOND), [])
        self.assertEqual(self.paused(), HEAVY[2:])
        self.tick(self.high, after=1)  # closing never waits
        self.assertEqual(self.paused(), HEAVY)

    def test_closing_is_immediate_inside_the_wait(self):
        self.tick()
        self.tick(self.high, after=1)
        self.assertEqual(self.paused(), HEAVY)

    def test_order_rotates_across_interrupted_cycles(self):
        opened = []
        while len(opened) < 2*len(HEAVY):
            opened += self.tick(after=120*SECOND)
            opened += self.tick(after=120*SECOND)
            self.tick(self.high, after=60*SECOND)
        self.assertEqual(opened, HEAVY+HEAVY)

    def test_group_without_queued_work_goes_last_until_it_has_some(self):
        del self.tasks['0']
        self.assertEqual(self.tick(), HEAVY[1:2])
        self.queue(0, HEAVY[0])
        self.assertEqual(self.tick(after=120*SECOND), HEAVY[:1])

    def test_all_groups_reopen_even_without_work(self):
        self.tasks.clear()
        opened = [g for _ in HEAVY for g in self.tick(after=120*SECOND)]
        self.assertEqual(opened, HEAVY)

    def test_blocked_group_does_not_use_the_turn(self):
        self.engine.manual(HEAVY[0])
        self.p.calls.clear()
        self.assertEqual(self.tick(), HEAVY[1:2])

    def test_rapidas_ignores_the_wait(self):
        self.tick()
        self.p.groups['rapidas']['status'] = 'Paused'
        state = self.state(); state['reasons']['rapidas'] = ['pressure']
        with self.engine.connect(write=True) as db:self.engine.store(db, state)
        self.assertEqual(self.tick(after=1), ['rapidas'])
        self.assertEqual(self.tick(after=120*SECOND-1), HEAVY[1:2])

    def test_machine_reboot_asks_for_two_minutes_of_uptime(self):
        self.tick()
        self.boot, self.uptime = BOOT.replace('1','2'), 120*SECOND-1
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.tick(after=1), HEAVY[1:2])

    def test_unreadable_mark_retains_and_waits_for_another_reading(self):
        good = dict(boot_id=BOOT, ns=0, turns=[])
        for mark in (None, 'x', {}, dict(good, ns=True), dict(good, ns=-1), dict(good, ns=1.5), dict(good, turns='jale'),
                     dict(good, turns=[[]]), dict(good, boot_id=1), dict(good, boot_id=''),
                     dict(good, boot_id=BOOT+'0'), dict(good, boot_id='', ns=None), dict(good, extra=1), dict(good, ns=self.uptime*2)):
            with self.subTest(mark=mark):
                self.write_mark(mark)
                self.assertEqual(self.tick(), [])
                self.assertEqual(self.tick(after=120*SECOND-1), [])
                self.assertEqual(self.tick(after=1), HEAVY[:1])
                self.tick(self.high, after=1)

    def test_unreadable_clock_retains_heavy_groups_only(self):
        self.p.groups['rapidas']['status'] = 'Paused'
        state = self.state(); state['reasons']['rapidas'] = ['pressure']
        with self.engine.connect(write=True) as db:self.engine.store(db, state)
        self.write_mark('unreadable too')
        with patch.object(control.MiniControl, '_boot_sample', side_effect=OSError('clock')):
            self.assertEqual(self.tick(), ['rapidas'])
        self.assertEqual(self.last()['bloqueos'], [dict(grupo=None,operacion='resume',causa='clock')])

    def test_opening_without_a_confirmed_end_waits_from_the_next_pass(self):
        real = self.p.call
        def slow_and_lost(*args):
            self.uptime += 5*SECOND
            real(*args)
            raise subprocess.CalledProcessError(1, ['double'])
        def never_sent(*args):raise subprocess.CalledProcessError(1, ['double'])
        def killed(*args):
            real(*args)
            raise KeyboardInterrupt
        for call, paused in ((slow_and_lost, HEAVY[1:]), (never_sent, HEAVY), (killed, HEAVY[1:])):
            with self.subTest(call=call.__name__):
                with patch.object(self.p, 'call', side_effect=call):
                    try:self.tick()
                    except KeyboardInterrupt:pass
                self.assertEqual(self.paused(), paused)
                self.assertEqual(self.tick(after=55*SECOND), [])
                self.assertEqual(self.tick(after=120*SECOND-1), [])
                self.assertEqual(self.tick(after=1), HEAVY[1:2])
                self.tick(self.high, after=1)
                self.write_mark(dict(boot_id=BOOT, ns=0, turns=[]))

    def test_closing_leaves_an_unfinished_opening_for_the_first_pass_that_does_not_pause(self):
        def lost(*args):raise subprocess.CalledProcessError(1, ['double'])
        with patch.object(self.p, 'call', side_effect=lost):self.tick()
        pending = self.state()['heavy_opening']
        self.assertIsNone(pending['ns'])
        with patch.object(control.MiniControl, '_opening_wait', side_effect=AssertionError):
            self.tick(self.high, after=60*SECOND)
        self.assertEqual(self.paused(), HEAVY)
        self.assertEqual(self.state()['heavy_opening'], pending)
        self.assertEqual(self.tick(after=60*SECOND), [])
        self.assertEqual(self.tick(after=120*SECOND-1), [])
        self.assertEqual(self.tick(after=1), HEAVY[1:2])

    def test_single_admission_waits_after_a_lost_reply(self):
        def lost(*args):raise subprocess.CalledProcessError(1, ['double'])
        with patch.object(self.p, 'call', side_effect=lost):self.tick()
        with patch.object(control.MiniControl, '_one') as one:
            self.tick(self.mid, after=60*SECOND)
            self.tick(self.mid, after=120*SECOND-1)
            one.assert_not_called()
            self.tick(self.mid, after=1)
            one.assert_called_once()

    def test_mark_that_cannot_be_saved_opens_nothing(self):
        with patch.object(control.MiniControl, '_mark_opening', side_effect=OSError('disk')):
            self.assertEqual(self.tick(), [])
        self.assertEqual(self.paused(), HEAVY)

    def test_single_admission_waits_for_the_last_opening(self):
        self.tick()
        with patch.object(control.MiniControl, '_one') as one:
            self.tick(self.mid, after=60*SECOND)
            one.assert_not_called()
            self.assertEqual(self.last()['bloqueos'], [dict(grupo=None,operacion='one',causa='cooldown')])
            self.tick(self.mid, after=60*SECOND)
            one.assert_called_once()


if __name__ == '__main__':
    unittest.main()
