"""S4-06 variant A: plan outcomes in the snapshot (durable), away teams, the PLANNER switch.

    python3.12 -m unittest tests.test_planner_a_s4 -v
"""
from __future__ import annotations

import unittest

from app import domain, planner_a, planning
from app.domain import Snapshot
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


class Away(unittest.TestCase):
    def snap(self, outcomes):
        return Snapshot(10, {}, {}, {}, [], outcomes=outcomes)

    def test_rules(self):
        away = planner_a.away_teams
        self.assertEqual(away(self.snap({"t": ((7, 2, 0),)}), 10), {"t"})
        self.assertEqual(away(self.snap({"t": ((7, 1, 0),)}), 10), set())   # one miss of one
        self.assertEqual(away(self.snap({"t": ((5, 1, 0), (7, 1, 0))}), 10), {"t"})
        self.assertEqual(away(self.snap({"t": ((7, 2, 0), (9, 1, 1))}), 10), set())  # back
        self.assertEqual(away(self.snap({"t": ((7, 2, 0), (9, 1, 0))}), 10), {"t"})
        self.assertEqual(away(self.snap({"t": ((5, 2, 0),)}), 10), set())   # too long ago
        self.assertEqual(away(self.snap({"t": ((9, 2, 0),)}), 10), set())   # not settled

    def test_away_team_only_loses_slots_to_others(self):
        s = state()
        s.apply_advisory({"advisory_id": "A1", "package": L, "ranges": ((None, V("1.1.0")),),
                          "severity": 90, "likelihood": 1, "day": 1})
        s.apply_plan({"day": 2, "slots": 2, "upgrades": [["d1", "plain", "libz", "1.1.0"],
                                                          ["d2", "plain", "libz", "1.1.0"]]})
        s.apply_plan({"day": 3, "slots": 2, "upgrades": [["d1", "plain", "libz", "1.1.0"],
                                                          ["d2", "plain", "libz", "1.1.0"]]})
        snap = s.snapshot(5)                         # neither team carried them out
        self.assertEqual(planner_a.away_teams(snap, 5), {"t1", "t2"})
        # both away: the planner proposes nothing, the guard still fills rule 4
        ups = planning.enforce(snap, 5, 2, planner_a.plan(snap, 5, 2))
        self.assertEqual(sorted(d for d, _, _ in ups), ["d1", "d2"])


class Switch(unittest.TestCase):
    def test_env(self):
        import os
        old = os.environ.get("PLANNER")
        try:
            os.environ["PLANNER"] = "a"
            self.assertIs(planning._load(), planner_a.plan)
            os.environ["PLANNER"] = ""
            from app import planner
            self.assertIs(planning._load(), planner.plan)
        finally:
            if old is None:
                os.environ.pop("PLANNER", None)
            else:
                os.environ["PLANNER"] = old
            planning._load()


if __name__ == "__main__":
    unittest.main()
