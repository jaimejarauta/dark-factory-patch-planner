"""Stage 4: a brute-force replay check of the history by moment.

Random histories (scans, late scans up to 14 days back, advisories, amendments, withdrawals,
flags with `since`, acceptances, criticality changes) are applied to State. Every view the
service gives (as_of, as_of with known, now) is then compared with an oracle that knows
nothing of State's spans: it filters the requests known at the end of `known`, orders them
by day and then acceptance, replays them one moment at a time, and checks every pair of
deployment and advisory after each one.
"""
from __future__ import annotations

import random
import unittest

from app import domain
from app.errors import ApiError
from app.state import State

ECO = "plain"


def V(i):
    return domain.parse_version(ECO, f"1.{i}.0")


PKGS = [(ECO, f"p{i}") for i in range(3)]
DEPS = ["d0", "d1", "d2", "d3"]


def new_state():
    r = {"teams": [("t1", "tok1")], "roles": {"feed": "F", "scanner": "S", "ops": "O"},
         "deployments": [(d, "t1", 1 + i % 5, (0, 1, 2, 3, 4, 5, 6))
                         for i, d in enumerate(DEPS)]}
    s = State.from_reset(r)
    for p in PKGS:
        for i in range(8):
            s.apply_release({"package": p, "version": V(i), "day": 0})
    return s


def rand_ranges(rnd):
    lo = rnd.randrange(0, 6)
    hi = rnd.randrange(lo + 1, 9)
    return ((None if lo == 0 else V(lo), None if hi == 8 else V(hi)),)


def run_history(seed, n_ops=60, probe=False):
    """Apply random requests; returns (state, accepted log in acceptance order)."""
    rnd = random.Random(seed)
    s = new_state()
    log = [(0, "noop", None)] * (len(PKGS) * 8)   # the day-0 releases, accepted first
    day = 0
    n_adv = 0
    for _ in range(n_ops):
        if rnd.random() < 0.3:
            day += rnd.randint(1, 4)
        kind = rnd.choice(["scan", "scan", "scan", "late", "adv", "amend", "withdraw",
                           "flag", "accept", "change"])
        try:
            if kind in ("scan", "late"):
                did = rnd.choice(DEPS)
                d = day if kind == "scan" else max(0, day - rnd.randint(1, 16))
                pk = {p: V(rnd.randrange(8)) for p in PKGS if rnd.random() < 0.8}
                s.check_day(d, scan=True)
                a = {"day": d, "packages": pk}
                s.check_scan(did, a)
                s.apply_scan(did, a)
                log.append((d, "scan", (did, pk)))
            elif kind == "adv":
                aid = f"A{n_adv}"
                n_adv += 1
                a = {"advisory_id": aid, "package": rnd.choice(PKGS), "ranges": rand_ranges(rnd),
                     "severity": rnd.choice([20, 50, 75, 95]), "likelihood": 10, "day": day}
                s.check_day(day)
                s.check_advisory(a)
                s.apply_advisory(a)
                log.append((day, "adv", (aid, a["package"], a["ranges"], a["severity"])))
            elif kind in ("amend", "withdraw", "flag") and n_adv:
                aid = f"A{rnd.randrange(n_adv)}"
                s.check_day(day)
                if kind == "amend":
                    a = {"day": day, "ranges": rand_ranges(rnd) if rnd.random() < 0.7 else None,
                         "severity": rnd.choice([20, 50, 75, 95, None])}
                    if a["ranges"] is None and a["severity"] is None:
                        a["severity"] = 60
                    s.check_amend(aid, a)
                    s.apply_amend(aid, a)
                    log.append((day, "amend", (aid, a["ranges"], a["severity"])))
                elif kind == "withdraw":
                    s.check_withdraw(aid, {"day": day})
                    s.apply_withdraw(aid, {"day": day})
                    log.append((day, "withdraw", (aid,)))
                else:
                    since = rnd.choice([None, rnd.randint(0, day)])
                    a = {"day": day, "since": since}
                    s.check_exploit(aid, a)
                    s.apply_exploit(aid, a)
                    log.append((day, "flag", (aid, day if since is None else since)))
            elif kind == "accept" and s.open:
                did, aid = rnd.choice(sorted(s.open))
                a = {"deployment_id": did, "advisory_id": aid, "day": day,
                     "until": day + rnd.randint(0, 10)}
                s.check_day(day)
                s.check_accept(a, None)
                s.apply_accept(a)
                log.append((day, "accept", (did, aid, day, a["until"])))
            elif kind == "change":
                did = rnd.choice(DEPS)
                a = {"day": day, "criticality": rnd.randint(1, 5), "windows": None}
                s.check_day(day)
                s.apply_change(did, a)
                log.append((day, "change", (did, a["criticality"])))
        except ApiError:
            pass
        if probe and s.max_day:
            # read past views between changes, so cached views must be dropped correctly
            d = rnd.randint(0, s.max_day)
            k = rnd.choice([None, rnd.randint(d, s.max_day)])
            s.summary(d, k)
            s.list_exposures(None, None, 3, None, None, d, k)
    return s, log


def oracle(log, as_of, known):
    """The open exposures at the end of day `as_of` as known at the end of `known`:
    {(did, aid): (opened, fix_by, exploited, overdue, accepted_until, version, weight)}."""
    if known is not None:
        n = len(log)
        for i, ev in enumerate(log):
            if ev[0] > known:
                n = i
                break
        log = log[:n]
    # a flag known by then counts from its `since`, even when it came later
    flags = {ev[2][0]: ev[2][1] for ev in log if ev[1] == "flag"}
    order = sorted(range(len(log)), key=lambda i: (log[i][0], i))
    runs = {}
    pk = {d: {} for d in DEPS}
    adv = {}          # aid -> [package, ranges or None, severity]
    crit = {d: 1 + i % 5 for i, d in enumerate(DEPS)}
    accepts = {}
    for i in order:
        day, kind, x = log[i]
        if day > as_of:
            break
        if kind == "scan":
            pk[x[0]] = dict(x[1])
        elif kind == "adv":
            adv[x[0]] = [x[1], x[2], x[3]]
        elif kind == "amend":
            if x[1] is not None:
                adv[x[0]][1] = x[1]
            if x[2] is not None:
                adv[x[0]][2] = x[2]
        elif kind == "withdraw":
            adv[x[0]][1] = None
        elif kind == "accept":
            accepts.setdefault((x[0], x[1]), []).append((x[2], x[3]))
        elif kind == "change":
            crit[x[0]] = x[1]
        for did in DEPS:
            for aid, (p, rng, _sev) in adv.items():
                v = pk[did].get(p)
                h = rng is not None and v is not None and domain.in_ranges(v, rng)
                if h and (did, aid) not in runs:
                    runs[(did, aid)] = day
                elif not h:
                    runs.pop((did, aid), None)
    out = {}
    for (did, aid), opened in runs.items():
        p, _rng, sev = adv[aid]
        fix_by = domain.fix_by_for(sev, opened)
        ex = aid in flags and flags[aid] <= as_of
        acc = max((u for f, u in accepts.get((did, aid), ()) if f <= as_of <= u), default=None)
        overdue = as_of > fix_by and acc is None
        w = 0 if acc is not None else crit[did] * sev * (10 if ex else 1) * (5 if overdue else 1)
        out[(did, aid)] = (opened, fix_by, ex, overdue, acc, domain.format_version(pk[did][p]), w)
    return out


def service_view(s, as_of, known):
    out = {}
    after = None
    while True:
        r = s.list_exposures(None, None, 7, after, None, as_of, known)
        for e in r["exposures"]:
            out[(e["deployment_id"], e["advisory_id"])] = (
                e["opened_day"], e["fix_by"], e["exploited"], e["overdue"], e["accepted_until"],
                e["version"])
        if not r["has_more"]:
            return out
        last = r["exposures"][-1]
        after = (last["deployment_id"], last["advisory_id"])


class ReplayTests(unittest.TestCase):
    def check(self, s, log, label):
        top = s.max_day
        for as_of in range(0, top + 1):
            for known in [None] + list(range(as_of, top + 1)):
                want = oracle(log, as_of, known)
                got = service_view(s, as_of, known)
                self.assertEqual(got, {k: v[:6] for k, v in want.items()},
                                 f"{label} as_of={as_of} known={known}")
                summ = s.summary(as_of, known)
                self.assertEqual(
                    (summ["open_exposures"], summ["overdue"], summ["exploited_open"],
                     summ["risk"]),
                    (len(want), sum(v[3] for v in want.values()),
                     sum(v[2] for v in want.values()), sum(v[6] for v in want.values())),
                    f"{label} summary as_of={as_of} known={known}")
        now = oracle(log, top, None)
        got = service_view(s, None, None)
        self.assertEqual(got, {k: v[:6] for k, v in now.items()},
                         f"{label} now")

    def test_random_histories(self):
        for seed in range(150):
            s, log = run_history(seed)
            self.check(s, log, f"seed {seed}")

    def test_views_cached_between_changes(self):
        for seed in range(150, 230):
            s, log = run_history(seed, probe=True)
            self.check(s, log, f"probed seed {seed}")

    def test_export_round_trip(self):
        for seed in range(40):
            s, log = run_history(seed)
            t = State.from_doc(s.to_doc())
            self.assertEqual(t.to_doc(), s.to_doc())
            self.check(t, log, f"round trip seed {seed}")


if __name__ == "__main__":
    unittest.main()
