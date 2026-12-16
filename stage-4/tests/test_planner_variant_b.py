"""Stage 4 bake-off, variant B (app/planner_b.py, PLANNER=b): teams that did not carry out
their last plan are planned last for AWAY_DAYS days; rule 4 still holds through the guard.
Run from stage-4/: python3.12 -m unittest tests.test_planner_variant_b"""
import unittest
from dataclasses import replace

from app import planner, planner_b
from app.domain import Advisory, Deployment, Exposure, Snapshot, fix_by_for, parse_version
from app.planning import enforce

P = lambda t: parse_version("plain", t)  # noqa: E731
L = ("plain", "libz")


def world(outcomes):
    adv = {"A1": Advisory("A1", L, ((None, P("1.1.0")),), 95, 500, 0, None),
           "A2": Advisory("A2", L, ((None, P("1.1.0")),), 40, 10, 0, None)}
    deps = {"d1": Deployment("d1", "t1", 5, tuple(range(7)), {L: P("1.0.0")}),
            "d2": Deployment("d2", "t2", 1, tuple(range(7)), {L: P("1.0.0")})}
    exps = [Exposure("d1", "A1", L, 0, fix_by_for(95, 0)),
            Exposure("d2", "A2", L, 0, fix_by_for(40, 0))]
    return Snapshot(12, deps, {L: [P("1.0.0"), P("1.1.0")]}, adv, exps, outcomes=outcomes)


def run(module, snap, slots):
    proposal = module.plan(snap, snap.day, slots)
    return sorted(u[0] for u in enforce(snap, snap.day, slots, proposal))


MISSED = {"t1": ((10, 1, 1), (11, 1, 0))}     # t1 carried out none of its day-11 plan


class VariantBTests(unittest.TestCase):
    def test_away_team_loses_its_slot_to_another_team(self):
        snap = world(MISSED)
        self.assertEqual(run(planner, snap, 1), ["d1"])      # default: the heavier exposure
        self.assertEqual(run(planner_b, snap, 1), ["d2"])    # B: t2 first

    def test_rule_4_spare_slots_still_go_to_the_away_team(self):
        snap = world(MISSED)
        self.assertEqual(run(planner_b, snap, 2), ["d1", "d2"])
        only_t1 = replace(snap, exposures=[snap.exposures[0]])
        self.assertEqual(run(planner_b, only_t1, 3), ["d1"])

    def test_which_teams_are_away(self):
        away = planner_b.away_teams
        self.assertEqual(away(world(MISSED), 12), {"t1"})
        self.assertEqual(away(world({"t1": ((11, 2, 1),)}), 12), set())      # one carried out
        self.assertEqual(away(world({"t1": ((11, 1, 0), (12, 1, 1))}), 12), {"t1"})  # today's plan not judged
        self.assertEqual(away(world({"t1": ((12 - planner_b.AWAY_DAYS, 1, 0),)}), 12), {"t1"})
        self.assertEqual(away(world({"t1": ((11 - planner_b.AWAY_DAYS, 1, 0),)}), 12), set())
        self.assertEqual(away(world({}), 12), set())
        self.assertEqual(run(planner_b, world({}), 1), ["d1"])

    def test_deterministic(self):
        snap = world(MISSED)
        self.assertEqual([planner_b.plan(snap, 12, 1) for _ in range(3)],
                         [planner_b.plan(snap, 12, 1)] * 3)


if __name__ == "__main__":
    unittest.main()
