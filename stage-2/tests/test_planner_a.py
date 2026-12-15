"""Planner variant A (stage 2 bake-off): rules, determinism, speed.

    python3.12 -m unittest tests.test_planner_a -v
"""
from __future__ import annotations

import random
import time
import unittest

from app import domain, planner_a, planning
from app.domain import Advisory, Deployment, Exposure, Snapshot, parse_version
from tests import sim_a

TXT = {"plain": "1.{}.0", "wren": "1.{}.0", "heron": "1.{}", "crane": "1.{}-1"}


def crowded(eco, spread, seed=5, nrel=3000, nadv=600, ndep=300):
    """Everything in one package: 3,000 releases, 600 advisories of 10 ranges each."""
    rnd = random.Random(seed)
    P = (eco, "big")
    vs = [parse_version(eco, TXT[eco].format(i)) for i in range(nrel)]
    advs = {}
    for k in range(nadv):
        xs = sorted(rnd.sample(range(nrel - 10), 10))
        advs[f"A{k:03d}"] = Advisory(f"A{k:03d}", P,
                                     tuple((vs[x], vs[x + rnd.randrange(1, 10)]) for x in xs),
                                     rnd.randint(0, 100), rnd.randint(0, 1000), 0, None)
    deps = {f"d{i:03d}": Deployment(f"d{i:03d}", "t", rnd.randint(1, 5), tuple(range(7)),
                                    {P: vs[rnd.randrange(min(spread, nrel))]}, ())
            for i in range(ndep)}
    exps = [Exposure(d.deployment_id, a.advisory_id, P, rnd.randrange(5), 30 + rnd.randrange(5))
            for d in deps.values() for a in advs.values()
            if domain.in_ranges(d.packages[P], a.ranges)]
    return Snapshot(5, deps, {P: vs}, advs, exps, frozenset({(P, vs[100]), (P, vs[-1])}))


class TestPlannerA(unittest.TestCase):
    def test_quarter_keeps_rules_and_beats_policy(self):
        # sim_a.run asserts windows, freezes, yanks, newer versions and slot counts each day
        cfg = sim_a.world(7, slots=3, days=40)
        base, _ = sim_a.run(cfg, sim_a.policy)
        loss, worst = sim_a.run(cfg, planner_a.plan)
        self.assertLess(loss, base)
        self.assertLess(worst, 0.5)

    def test_guard_keeps_everything_and_deterministic(self):
        for eco in ("plain", "heron"):
            snap = crowded(eco, 300, nrel=400, nadv=80, ndep=60)
            for slots in (1, 4, 100):
                out = planner_a.plan(snap, 5, slots)
                self.assertEqual(out, planner_a.plan(snap, 5, slots))
                kept = planning.enforce(snap, 5, slots, out)
                self.assertEqual(sorted(kept), sorted(out))
                for did, pkg, v in out:
                    self.assertNotIn((pkg, v), snap.yanked)
                    self.assertGreater(v, snap.deployments[did].packages[pkg])

    def test_crowded_package_under_budget(self):
        for eco in ("plain", "crane"):
            for spread in (5, 3000):
                snap = crowded(eco, spread)
                t = time.perf_counter()
                out = planner_a.plan(snap, 5, 40)
                planning.enforce(snap, 5, 40, out)
                self.assertLess(time.perf_counter() - t, 0.5, (eco, spread))


if __name__ == "__main__":
    unittest.main()
