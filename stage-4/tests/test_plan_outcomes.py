"""Stage 4: plan outcomes (Snapshot.outcomes) from the service's plans and scans, durable
across export/import.

    python3.12 -m unittest tests.test_plan_outcomes -v
"""
from __future__ import annotations

import unittest

from app import domain
from app.state import State


def V(t):
    return domain.parse_version("plain", t)


L = ("plain", "libz")


def state():
    s = State.from_reset({"teams": [("t1", "a"), ("t2", "b")],
                          "roles": {"feed": "F", "scanner": "S", "ops": "O"},
                          "deployments": [("d1", "t1", 3, tuple(range(7))),
                                          ("d2", "t2", 3, tuple(range(7)))]})
    for v in ("1.0.0", "1.1.0"):
        s.apply_release({"package": L, "version": V(v), "day": 0})
    for d in ("d1", "d2"):
        s.apply_scan(d, {"day": 0, "packages": {L: V("1.0.0")}})
    return s


class Outcomes(unittest.TestCase):
    def test_outcomes_and_round_trip(self):
        s = state()
        s.apply_plan({"day": 1, "slots": 2, "upgrades": [["d1", "plain", "libz", "1.1.0"],
                                                          ["d2", "plain", "libz", "1.1.0"]]})
        s.apply_scan("d2", {"day": 2, "packages": {L: V("1.1.0")}})   # t2 carried it out
        self.assertEqual(s.outcomes(1), {})
        want = {"t1": ((1, 1, 0),), "t2": ((1, 1, 1),)}
        self.assertEqual(s.outcomes(3), want)
        self.assertEqual(s.snapshot(3).outcomes, want)
        t = State.from_doc(s.to_doc())
        self.assertEqual(t.outcomes(3), want)
        self.assertEqual(t.to_doc(), s.to_doc())
        t.apply_scan("d1", {"day": 3, "packages": {L: V("1.1.0")}})   # carried out late
        self.assertEqual(t.outcomes(4)["t1"], ((1, 1, 1),))

    def test_a_scan_before_the_plan_day_does_not_count(self):
        s = state()
        s.apply_plan({"day": 5, "slots": 1, "upgrades": [["d1", "plain", "libz", "1.1.0"]]})
        s.apply_scan("d1", {"day": 3, "packages": {L: V("1.1.0")}})   # late, before the plan
        self.assertEqual(s.outcomes(6)["t1"], ((5, 1, 0),))


if __name__ == "__main__":
    unittest.main()
