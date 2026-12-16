"""Planner variant A (stage 3): plans keep rule 3 on their own, so the guard keeps them as
they are; sets of upgrades for fixes that need companions; deterministic.

    python3.12 -m unittest tests.test_planner_a -v
    python3.12 -m tests.sim_a 4 20      # quarter loss against the starting policy
"""
from __future__ import annotations

import random
import time
import unittest

from app import planner_a, planning
from tests import test_stage3 as s3
from tests.test_stage3 import random_world, rule3, rule4_ok


class TestPlannerA(unittest.TestCase):
    def test_spec_example(self):
        snap = s3.TestGuard.spec(None)
        out = planner_a.plan(snap, 0, 3)
        self.assertEqual(sorted((p[1], v.text) for _, p, v in out),
                         [("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")])
        self.assertTrue(rule3(snap, 3, out))
        self.assertFalse(planner_a.plan(snap, 0, 2))

    def test_random_worlds_keep_rule_3(self):
        rnd = random.Random(11)
        for n in range(1500):
            snap = random_world(rnd, "plain" if n % 2 else "crane")
            slots = rnd.randint(0, 5)
            out = planner_a.plan(snap, 0, slots)
            self.assertTrue(rule3(snap, slots, out), (n, out))
            self.assertEqual(out, planner_a.plan(snap, 0, slots), n)   # deterministic
            final = planning.enforce(snap, 0, slots, out)
            self.assertEqual(final[:len(out)], out, n)                  # the guard keeps it
            self.assertTrue(rule4_ok(snap, slots, final), n)

    def test_no_requirements_is_stage_2_speed(self):
        # a larger world without requirements plans quickly
        rnd = random.Random(5)
        snap = random_world(rnd)
        snap = snap.__class__(snap.day, snap.deployments, snap.releases, snap.advisories,
                              snap.exposures, snap.yanked, {})
        t = time.perf_counter()
        planner_a.plan(snap, 0, 3)
        self.assertLess(time.perf_counter() - t, 0.5)


if __name__ == "__main__":
    unittest.main()
