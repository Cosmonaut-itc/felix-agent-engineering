"""Read-only fast lane advice and causal replay. All internal times are ms."""
import csv
import heapq
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from math import ceil, inf
from statistics import median


def known(value):
    return isinstance(value, str) and value.strip() not in ("", "-", "?")


@dataclass(frozen=True)
class Job:
    id: int
    repo: str
    label: str
    priority: int = 0
    resources: tuple = ()
    needs: tuple = ()
    ready: bool = True
    group: str = "rapidas"

    @property
    def identity(self):
        if known(self.repo) and known(self.label):
            return self.repo, self.label


class Queue:
    """One host, one immutable ordered stream. Replay from sequence zero."""
    version = 2

    def __init__(self, host, slots, policy="A"):
        if not known(host) or slots < 1 or policy not in ("observed", "base", "A", "B"):
            raise ValueError("invalid scenario")
        self.host, self.slots, self.policy = host, slots, policy
        self.limit = slots
        self.paused = False
        self.phase = 0
        self.events = []
        self.determinate = True
        self.pending, self.running, self.finished = {}, {}, {}
        self.ready, self.arrival, self.started = {}, {}, {}
        self.short, self.enough, self.drift = set(), set(), set()
        self.history = defaultdict(list)
        self.estimates = {}
        self.turns, self.passed = Counter(), Counter()
        self.contested, self.reserved = set(), set()

    def _add(self, time, job):
        i = job.id
        if i in self.arrival or job.group != "rapidas":
            raise ValueError("duplicate or foreign job")
        self.arrival[i], self.pending[i], self.ready[i] = time, job, job.ready
        if not job.identity:
            return
        prior = []
        for end, duration, reset in reversed(self.history[job.identity]):
            if end >= time:
                continue
            prior.append(duration)
            if reset:
                if len(prior) == 1:
                    self.drift.add(i)
                break
            if len(prior) == 5:
                break
        prior.reverse()
        if len(prior) >= 3:
            self.enough.add(i)
            if self.policy == "B":
                center = median(prior)
                self.estimates[i] = center + median(abs(x-center) for x in prior)
                if self.estimates[i] < 30000:
                    self.short.add(i)
            elif max(prior[-3:]) < 30000:
                self.short.add(i)
            elif len(prior) >= 4 and max(prior[-4:-1]) < 30000 <= prior[-1]:
                self.drift.add(i)

    def _eligible(self, busy):
        return [i for i, j in self.pending.items()
                if self.ready[i] and not busy.intersection(j.resources)
                and all(self.finished.get(d) for d in j.needs)]

    def _busy(self):
        return {r for job in self.running.values() for r in job.resources}

    def _order(self, i):
        return self.arrival[i], i

    def plan(self):
        """Reserve within this recommendation only. A gap invalidates advice."""
        if self.paused or not self.determinate:
            return []
        selected = []
        phase = self.phase
        extra = Counter()
        busy = self._busy()
        for _ in range(min(self.slots, self.limit) - len(self.running)):
            candidates = [i for i in self._eligible(busy) if i not in selected]
            if not candidates:
                break
            first = min(candidates, key=lambda i: (-self.pending[i].priority, i))
            if self.pending[first].priority == 0:
                ordinary = [i for i in candidates if self.pending[i].priority == 0]
                if self.policy == "A":
                    first = min(ordinary, key=lambda i: ((i in self.short) != (phase != 3),
                                                         self._order(i)))
                    phase = (phase + 1) % 4
                elif self.policy == "B":
                    # Include the oldest protected job but nobody behind it.
                    prefix = []
                    for i in sorted(ordinary, key=self._order):
                        prefix.append(i)
                        if self.passed[i] + extra[i] >= 3:
                            break
                    first = min(prefix, key=lambda i: self.estimates.get(i, inf))
                    extra.update(prefix[:prefix.index(first)])
            selected.append(first)
            busy.update(self.pending[first].resources)
        return selected

    def _start(self, time, i):
        if self.pending[i].priority == 0:
            eligible = {k for k in self._eligible(self._busy()) if self.pending[k].priority == 0}
            self.turns.update(eligible)
            self.passed.update(k for k in eligible if self._order(k) < self._order(i))
            if eligible & self.short and eligible - self.short:
                self.contested.add(i)
            if self.policy == "A" and self.phase == 3:
                self.reserved.add(i)
            self.phase = (self.phase + 1) % 4
        self.started[i] = time
        self.running[i] = self.pending.pop(i)

    def apply(self, seq, time, kind, value):
        event = (seq, time, kind, value)
        try:
            # Validate before duplicate detection because True == 1.
            if kind in ("finish", "ready"):
                i, flag = value
                if type(flag) is not bool:
                    raise ValueError("expected boolean")
            if kind == "add" and type(value.ready) is not bool:
                raise ValueError("expected boolean")
            if 0 <= seq < len(self.events) and self.events[seq] == event:
                return
            if (not self.determinate or seq != len(self.events)
                    or (self.events and time < self.events[-1][1])):
                raise ValueError("stream discontinuity")
            if kind == "add":
                self._add(time, value)
            elif kind == "start":
                self._start(time, value)
            elif kind == "finish":
                job = self.running.pop(i)
                self.finished[i] = flag
                if job.identity:
                    duration = time - self.started[i]
                    reset = duration >= 30000 and duration > 2*self.estimates.get(i, inf)
                    self.history[job.identity].append((time, duration, reset))
            elif kind == "ready" and i in self.pending:
                self.ready[i] = flag
            elif kind == "limit" and type(value) is int and value >= 0:
                self.limit = value
            elif kind == "pause" and type(value) is bool:
                self.paused = value
            else:
                raise ValueError("invalid event")
        except (KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
            self.determinate = False
            raise ValueError("invalid stream, rebuild from origin") from exc
        self.events.append(event)


@dataclass(frozen=True)
class Row:
    host: str
    job: Job
    arrival: int
    wait: int
    duration: int


def milliseconds(text):
    value = Decimal(text) * 1000
    if not value.is_finite() or value < 0 or value != int(value):
        raise ValueError("expected nonnegative milliseconds")
    return int(value)


def read_rows(stream):
    reader = csv.DictReader(stream, delimiter="\t", quoting=csv.QUOTE_NONE)
    fields = "host id entrada_local pueue_s ocupacion_s prioridad n_dependencias repositorio etiqueta"
    if not set(fields.split()) <= set(reader.fieldnames or ()):
        raise ValueError("missing columns")
    rows = []
    for r in reader:
        date = datetime.fromisoformat(r["entrada_local"])
        if date.tzinfo or date.microsecond % 1000 or int(r["n_dependencias"]):
            raise ValueError("expected local milliseconds and no dependencies")
        elapsed = date - datetime(1970, 1, 1)
        arrival = (elapsed.days * 86400 + elapsed.seconds) * 1000 + elapsed.microseconds // 1000
        if not known(r["host"]):
            raise ValueError("missing host")
        repo, label = (v if known(v) else "" for v in (r["repositorio"], r["etiqueta"]))
        job = Job(int(r["id"]), repo, label, int(r["prioridad"]))
        rows.append(Row(r["host"], job, arrival, milliseconds(r["pueue_s"]),
                        milliseconds(r["ocupacion_s"])))
    return rows


def replay(rows, slots, policy):
    q = Queue(rows[0].host, slots, policy)
    by_id = {r.job.id: r for r in rows}
    if len(by_id) != len(rows) or any(r.host != q.host for r in rows):
        raise ValueError("expected unique IDs on one host")
    events = [(r.arrival, "add", r.job.id) for r in rows]
    if policy == "observed":
        events.extend((r.arrival + r.wait, "start", r.job.id) for r in rows)
    heapq.heapify(events)
    while events or q.pending:
        time = events[0][0]
        while events and events[0][0] == time:
            _, kind, i = heapq.heappop(events)
            if kind == "add":
                q.apply(len(q.events), time, kind, by_id[i].job)
            elif kind == "finish":
                q.apply(len(q.events), time, kind, (i, True))
            else:
                q.apply(len(q.events), time, kind, i)
                heapq.heappush(events, (time + by_id[i].duration, "finish", i))
        if policy != "observed":
            for i in q.plan():
                q.apply(len(q.events), time, "start", i)
                heapq.heappush(events, (time + by_id[i].duration, "finish", i))
    return q


def stats(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return {name: ordered[ceil(len(ordered)*p/100)-1]/1000
            for name, p in (("p50", 50), ("p95", 95), ("max", 100))}


def band(duration):
    return "short" if duration < 30000 else "long" if duration >= 240000 else "middle"


def summarize(ids, durations, q, base, horizon):
    wait = {i: q.started[i] - q.arrival[i] for i in ids}
    baseline = {i: base.started[i] - base.arrival[i] for i in ids}
    delta = [wait[i] - baseline[i] for i in ids]
    harm = [x for x in delta if x > 0]
    saved = [-x for x in delta if x < 0]
    predicted = ids & q.short
    actual = {i for i in ids if durations[i] < 30000}
    hits = len(predicted & actual)
    p95 = stats(wait.values())["p95"]
    ref = stats(baseline.values())["p95"]
    used = sum(durations[i] for i in ids)
    return dict(
        n=len(ids), wait_s=stats(wait.values()),
        result_s=stats(wait[i]+durations[i] for i in ids),
        harmed=len(harm), added_s=sum(harm)/1000, harm_s=stats(harm),
        benefited=len(saved), saved_s=sum(saved)/1000, benefit_s=stats(saved),
        actual_short=len(actual), enough_history=len(ids & q.enough),
        predicted_short=len(predicted), hits=hits, false_short=len(predicted-actual),
        missed=len(actual-predicted), precision=hits/len(predicted) if predicted else None,
        recall=hits/len(actual) if actual else None,
        after_drift=len(ids & q.drift), short_after_drift=len(actual & q.drift),
        contested=len(ids & q.contested), contested_rest=len((ids & q.contested)-q.short),
        reserved=len(ids & q.reserved), max_turns=max(q.turns[i] for i in ids),
        max_passed=max(q.passed[i] for i in ids), unfinished=len(ids-q.finished.keys()),
        used_slot_s=used/1000, available_slot_s=horizon*q.slots/1000,
        occupancy=used/(horizon*q.slots) if horizon else None,
        factor=ref/p95 if p95 else None, target_s=ref/100, gap_s=p95-ref/100)


def compare(rows, slots=3):
    hosts = defaultdict(list)
    for row in rows:
        hosts[row.host].append(row)
    report = {}
    for host, sample in hosts.items():
        queues = {p: replay(sample, slots, p) for p in ("observed", "base", "A", "B")}
        durations = {r.job.id: r.duration for r in sample}
        horizon = max(q.started[i]+d for q in queues.values()
                      for i, d in durations.items()) - min(r.arrival for r in sample)
        groups = defaultdict(set)
        for row in sample:
            repo = "repo/" + row.job.repo if known(row.job.repo) else "missing_repo"
            bucket = band(row.duration)
            for key in ("all", bucket, repo, bucket+"/"+repo):
                groups[key].add(row.job.id)
        result = report[host] = {}
        for name, q in queues.items():
            for key, ids in groups.items():
                result.setdefault(key, {})[name] = summarize(
                    ids, durations, q, queues["base"], horizon)
            for key, ids in (("predicted", q.short), ("rest", durations.keys()-q.short)):
                if ids:
                    result.setdefault(key, {})[name] = summarize(
                        ids, durations, q, queues["base"], horizon)
    return report


if __name__ == "__main__":
    json.dump(compare(read_rows(sys.stdin)), sys.stdout, sort_keys=True, indent=2)
