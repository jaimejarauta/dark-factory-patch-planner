"""planner_a: rules 3 and 4 of section 1, its version choice, and its speed."""
from __future__ import annotations

import random
import time
import unittest

from app import domain, planner_a, planning
from app.domain import Advisory, Deployment, Exposure, Snapshot


def V(i):
    return (1, i, 0)


def snap_of(day, deps, releases, advs):
    exps = []
    for d in deps.values():
        for a in advs.values():
            v = d.packages.get(a.package)
            if v is not None and domain.in_ranges(v, a.ranges):
                exps.append(Exposure(d.deployment_id, a.advisory_id, a.package, 0,
                                     domain.fix_by_for(a.severity, 0)))
    return Snapshot(day, deps, releases, advs, exps)


class TestPlannerA(unittest.TestCase):
    def test_segments_match_brute_force(self):
        rnd = random.Random(3)
        for _ in range(200):
            vs = sorted({(rnd.randrange(3), rnd.randrange(5), rnd.randrange(3))
                         for _ in range(rnd.randrange(1, 25))})
            alist = []
            for k in range(rnd.randrange(0, 6)):
                ranges = []
                for _ in range(rnd.randrange(1, 3)):
                    a = rnd.choice(vs + [None])
                    b = rnd.choice(vs + [None, (9, 9, 9)])
                    if a is not None and b is not None and not a < b:
                        a = None
                    ranges.append((a, b))
                alist.append(Advisory(f"A{k}", "p", tuple(ranges), 50, 10, 0, None))
            segs = planner_a._segments(vs, alist)
            got = {}
            for first, last, ids in segs:
                for v in vs:
                    if first <= v <= last:
                        got[v] = ids
            want = {v: frozenset(a.advisory_id for a in alist if domain.in_ranges(v, a.ranges))
                    for v in vs}
            self.assertEqual(got, want)

    def test_picks_version_closing_everything(self):
        deps = {"d1": Deployment("d1", "t", 3, (0,), {"libz": V(0)})}
        releases = {"libz": [V(0), V(1), V(2), V(3)]}
        advs = {"A": Advisory("A", "libz", ((None, V(1)),), 90, 0, 0, None),
                "B": Advisory("B", "libz", ((None, V(2)),), 50, 0, 0, None),
                "C": Advisory("C", "libz", ((V(3), None),), 99, 0, 0, None)}
        snap = snap_of(7, deps, releases, advs)
        # the section 14 policy takes 1.1.0 (closes A only); planner_a takes 1.2.0
        self.assertEqual(planning.enforce(snap, 7, 1, []), [("d1", "libz", V(1))])
        self.assertEqual(planner_a.plan(snap, 7, 1), [("d1", "libz", V(2))])

    def test_prefers_rare_windows(self):
        deps = {"daily": Deployment("daily", "t", 3, tuple(range(7)), {"libz": V(0)}),
                "weekly": Deployment("weekly", "t", 2, (0,), {"libz": V(0)})}
        releases = {"libz": [V(0), V(1)]}
        advs = {"A": Advisory("A", "libz", ((None, V(1)),), 50, 0, 0, None)}
        snap = snap_of(7, deps, releases, advs)
        self.assertEqual(planner_a.plan(snap, 7, 1), [("weekly", "libz", V(1))])

    def test_rules_on_random_worlds(self):
        rnd = random.Random(11)
        for trial in range(60):
            pkgs = [f"p{i}" for i in range(4)]
            releases = {p: [V(i) for i in range(rnd.randrange(1, 8))] for p in pkgs}
            deps = {}
            for i in range(8):
                run = {p: rnd.choice(releases[p]) for p in rnd.sample(pkgs, 3)}
                deps[f"d{i}"] = Deployment(f"d{i}", "t", rnd.randint(1, 5),
                                           tuple(rnd.sample(range(7), rnd.randint(1, 3))), run)
            advs = {}
            for k in range(10):
                p = rnd.choice(pkgs)
                hi = rnd.randrange(0, 9)
                advs[f"A{k}"] = Advisory(f"A{k}", p, ((None, V(hi) if hi else None),),
                                         rnd.randint(0, 100), rnd.randint(0, 1000), 0,
                                         rnd.choice((None, 0)))
            day = rnd.randrange(14)
            snap = snap_of(day, deps, releases, advs)
            slots = rnd.randrange(0, 6)
            out = planner_a.plan(snap, day, slots)
            self.assertLessEqual(len(out), slots)
            seen = set()
            for did, pkg, v in out:
                d = deps[did]
                self.assertIn(day % 7, d.windows)
                self.assertIn(pkg, d.packages)
                self.assertIn(v, releases[pkg])
                self.assertGreater(v, d.packages[pkg])
                self.assertNotIn((did, pkg), seen)
                seen.add((did, pkg))
            # rule 4: the guard has nothing to add
            self.assertEqual(planning.enforce(snap, day, slots, out), out)

    def test_speed_at_extremes(self):
        rnd = random.Random(5)
        # one package with 3,000 releases and 600 advisories, 300 deployments running it
        vs = [(1, i, 0) for i in range(3000)]
        advs = {}
        for k in range(600):
            a = rnd.randrange(2990)
            ranges = tuple((V(x), V(x + rnd.randrange(1, 10))) for x in
                           sorted(rnd.sample(range(0, 2990), 10)))
            advs[f"A{k:03d}"] = Advisory(f"A{k:03d}", "big", ranges, rnd.randint(0, 100),
                                         rnd.randint(0, 1000), 0, None)
        deps = {f"d{i:03d}": Deployment(f"d{i:03d}", "t", 3, tuple(range(7)),
                                        {"big": rnd.choice(vs[:1500])}) for i in range(300)}
        exps = []
        for d in deps.values():
            v = d.packages["big"]
            for a in advs.values():
                if domain.in_ranges(v, a.ranges):
                    exps.append(Exposure(d.deployment_id, a.advisory_id, "big", 0, 30))
        snap = Snapshot(5, deps, {"big": vs}, advs, exps)
        t = time.perf_counter()
        planner_a.plan(snap, 5, 1000)
        self.assertLess(time.perf_counter() - t, 0.5)


if __name__ == "__main__":
    unittest.main()
