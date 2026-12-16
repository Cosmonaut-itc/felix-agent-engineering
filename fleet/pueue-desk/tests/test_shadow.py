"""Synthetic event streams only."""
import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shadow import Job, Queue, compare, read_rows, replay


class Policy(unittest.TestCase):
    def setUp(self):
        self.q = Queue("h", 3)
        self.events = []

    def send(self, time, kind, value):
        event = (len(self.events), time, kind, value)
        self.events.append(event)
        self.q.apply(*event)

    def train(self, label="x"):
        for i in range(3):
            self.send(i*10, "add", Job(i, "r", label))
            self.send(i*10, "start", i)
            self.send(i*10+5, "finish", (i, True))

    def test_strict_cutoff_freeze_and_drift(self):
        self.train()
        self.send(25, "add", Job(3, "r", "x"))
        self.send(26, "add", Job(4, "r", "x"))
        self.send(26, "add", Job(5, "other", "x"))
        self.send(26, "add", Job(6, "r", "X"))
        self.assertEqual(self.q.short, {4})
        self.assertEqual(self.q.plan(), [3, 4, 5])
        self.assertEqual(self.q.plan(), [3, 4, 5])
        self.send(26, "start", 3)
        self.send(30026, "finish", (3, True))
        self.send(30027, "add", Job(7, "r", "x"))
        self.assertEqual(self.q.short, {4})

    def test_missing_identity(self):
        for label in ("-", " ? ", "", " ", None):
            self.setUp()
            self.train(label)
            self.send(26, "add", Job(3, "r", label))
            self.assertFalse(self.q.short)
            self.assertFalse(self.q.history)

    def test_flags_require_booleans(self):
        for flag in ("false", 1, None):
            for kind, value in (("add", Job(2, "r", "x", ready=flag)),
                                ("ready", (1, flag)), ("finish", (0, flag))):
                self.setUp()
                self.send(0, "add", Job(0, "r", "x"))
                self.send(0, "start", 0)
                self.send(1, "add", Job(1, "r", "y", needs=(0,)))
                with self.assertRaises(ValueError):
                    self.send(2, kind, value)
                self.assertFalse(self.q.plan())
                self.assertNotIn(0, self.q.finished)

    def test_b_batch_restart_and_progress(self):
        self.q = Queue("h", 3, "B")
        self.train()
        self.send(30, "add", Job(3, "r", "new", resources=("db",)))
        self.send(30, "add", Job(4, "r", "new"))
        for i in range(5, 11):
            self.send(31, "add", Job(i, "r", "x"))
        self.send(31, "add", Job(11, "r", "x", priority=1, resources=("db",)))
        self.assertEqual(self.q.plan(), [11, 5, 6])
        for i in self.q.plan():
            self.send(32, "start", i)
        self.assertEqual(self.q.passed[3], 0)
        self.assertEqual(self.q.passed[4], 2)
        for i in (11, 5, 6):
            self.send(33, "finish", (i, True))
        restored = Queue("h", 3, "B")
        for event in self.events * 2:
            restored.apply(*event)
        self.assertEqual(restored.plan(), [7, 3, 4])
        self.assertEqual(self.q.plan(), restored.plan())
        for i in self.q.plan():
            self.send(34, "start", i)
        self.assertEqual(self.q.passed[4], 3)
        self.assertEqual(self.q.turns[4], 5)

    def test_b_drift_and_freeze(self):
        self.q = Queue("h", 3, "B")
        self.train()
        self.send(26, "add", Job(3, "r", "x"))
        self.send(26, "start", 3)
        self.send(30026, "finish", (3, True))
        self.send(30026, "add", Job(4, "r", "x"))
        self.send(30027, "add", Job(5, "r", "x"))
        self.assertEqual(self.q.short, {3, 4})
        self.assertEqual(self.q.drift, {5})
        self.assertNotIn(5, self.q.enough)

    def test_b_continuous_shorts_and_long(self):
        self.q = Queue("h", 1, "B")
        self.train()
        for i, duration in enumerate((240000, 250000, 270000), 3):
            t = i*300000
            self.send(t, "add", Job(i, "r", "slow"))
            self.send(t, "start", i)
            self.send(t+duration, "finish", (i, True))
        self.send(1800000, "add", Job(6, "r", "slow"))
        self.send(1800000, "add", Job(7, "r", "unknown"))
        self.assertEqual(self.q.estimates[6], 260000)
        for i in range(8, 18):
            t = 1800000 + i*10
            self.send(t, "add", Job(i, "r", "x"))
            chosen, = self.q.plan()
            self.send(t, "start", chosen)
            self.send(t+5, "finish", (chosen, True))
        self.assertEqual([self.q.turns[i] for i in (6, 7)], [4, 5])
        self.assertLessEqual(max(self.q.passed.values()), 3)

    def test_continuous_arrivals(self):
        self.train()
        for i in range(3, 8):
            self.send(30, "add", Job(i, "r", "new"))
        served = []
        for i in range(20):
            t = 31 + 2*i
            self.send(t, "add", Job(10+i, "r", "x"))
            chosen = self.q.plan()[0]
            self.send(t, "start", chosen)
            if chosen < 8:
                served.append((chosen, i+1))
            self.send(t+1, "finish", (chosen, True))
        self.assertEqual(served, [(3+i, 1+4*i) for i in range(5)])

    def test_replay_and_concurrent_admission(self):
        for i in range(2):
            self.send(0, "add", Job(i, "r", "a", resources=("db",)))
        self.send(0, "add", Job(2, "r", "a", needs=(0,)))
        self.send(0, "add", Job(3, "r", "a", ready=False))
        self.assertEqual(self.q.plan(), [0])
        self.send(1, "start", 0)
        self.send(2, "pause", True)
        restored = Queue("h", 3)
        for event in self.events * 2:
            restored.apply(*event)
        self.assertEqual(vars(restored), vars(self.q))
        self.send(3, "pause", False)
        self.assertEqual(self.q.plan(), [])
        self.send(4, "finish", (0, False))
        self.send(4, "ready", (3, True))
        self.send(4, "limit", 0)
        self.assertEqual(self.q.plan(), [])
        self.send(5, "limit", 1)
        self.assertEqual(self.q.plan(), [1])
        self.send(6, "start", 1)
        self.assertEqual(self.q.plan(), [])
        self.send(7, "finish", (1, True))
        self.assertEqual(self.q.plan(), [3])

    def test_priority_and_gap(self):
        self.train()
        self.send(26, "add", Job(9, "r", "y"))
        self.send(26, "start", 9)
        self.send(27, "finish", (9, True))
        for i, p in enumerate((0, 0, 1, 2, -1), 3):
            self.send(30, "add", Job(i, "r", "x" if i == 4 else "y", priority=p))
        self.assertEqual(self.q.plan(), [6, 5, 4])
        self.send(31, "start", 6)
        self.send(31, "start", 5)
        self.send(32, "finish", (6, True))
        self.send(32, "finish", (5, True))
        self.assertEqual(self.q.plan(), [4, 3, 7])
        self.send(33, "start", 3)
        self.assertEqual(self.q.plan(), [4, 7])
        with self.assertRaises(ValueError):
            self.q.apply(100, 33, "start", 3)
        self.assertFalse(self.q.determinate)
        self.assertEqual(self.q.plan(), [])

    def test_success_and_recovery(self):
        self.train()
        self.send(26, "add", Job(3, "r", "x"))
        self.send(26, "start", 3)
        self.send(30026, "finish", (3, True))
        for i in range(4, 7):
            t = 30030 + i*10
            self.send(t, "add", Job(i, "r", "x", needs=(i-1,)))
            self.assertEqual(self.q.plan(), [i])
            self.send(t, "start", i)
            self.send(t+1, "finish", (i, True))
        self.send(30100, "add", Job(7, "r", "x"))
        self.assertEqual(self.q.short, {3, 7})


class History(unittest.TestCase):
    def test_missing_repo_in_reader(self):
        data = "host\tid\tentrada_local\tpueue_s\tocupacion_s\tprioridad\tn_dependencias\trepositorio\tetiqueta\n"
        for marker in ("-", "?", " ", ""):
            rows = read_rows(io.StringIO(data + "".join(
                f"h\t{i}\t2025-01-01T00:00:0{i}\t0\t0.1\t0\t0\t{marker}\tx\n"
                for i in range(5))))
            self.assertFalse(rows[0].job.repo)
            for policy in ("observed", "A", "B"):
                self.assertFalse(replay(rows, 3, policy).enough)

    def test_independent_clocks_and_paired_waits(self):
        data = "host\tid\tentrada_local\tpueue_s\tocupacion_s\tprioridad\tn_dependencias\trepositorio\tetiqueta\n"
        for i, (t, duration, label) in enumerate([
                (0,1,"x"), (2,1,"x"), (4,1,"x"), (6,10,"y"), (7,240,"y"), (8,1,"x")]):
            data += f"h\t{i}\t2025-01-01T00:00:0{t}\t100\t{duration}\t0\t0\tr\t{label}\n"
        rows = read_rows(io.StringIO(data))
        self.assertFalse(replay(rows, 1, "observed").short)
        self.assertEqual(replay(rows, 1, "A").short, {5})
        report = compare(rows, 1)
        total = report["h"]["all"]
        self.assertEqual(total["A"]["saved_s"], 240)
        self.assertEqual(total["A"]["added_s"], 1)
        self.assertEqual(total["A"]["benefited"], 1)
        self.assertEqual(total["A"]["harmed"], 1)
        self.assertEqual(total["base"]["wait_s"]["max"], 248)
        self.assertEqual(total["A"]["result_s"]["max"], 250)
        self.assertEqual(report, compare(rows[::-1], 1))

    def test_invalid_input(self):
        with self.assertRaises(ValueError):
            read_rows(io.StringIO("host\tid\nh\t1\n"))

    def test_foreign_group_rejected(self):
        with self.assertRaises(ValueError):
            Queue("h", 1).apply(0, 0, "add", Job(1, "r", "x", group="other"))
