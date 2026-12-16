"""Stage 4 planner: exposures accepted on the plan's day are left out; the rest as stage 3.
Run from stage-4/: python3.12 -m unittest tests.test_planner_s4"""
import unittest

from app.domain import (Advisory, Deployment, Exposure, Snapshot, fix_by_for, parse_version)
from app.planner import plan

P = lambda t: parse_version("plain", t)  # noqa: E731
L = ("plain", "libz")


def world(accepted_until):
    adv = {"A1": Advisory("A1", L, ((None, P("1.1.0")),), 95, 500, 0, None),
           "A2": Advisory("A2", L, ((None, P("1.1.0")),), 40, 10, 0, None)}
    deps = {"d1": Deployment("d1", "t1", 5, tuple(range(7)), {L: P("1.0.0")}),
            "d2": Deployment("d2", "t1", 1, tuple(range(7)), {L: P("1.0.0")})}
    exps = [Exposure("d1", "A1", L, 0, fix_by_for(95, 0), accepted_until=accepted_until),
            Exposure("d2", "A2", L, 0, fix_by_for(40, 0))]
    return Snapshot(12, deps, {L: [P("1.0.0"), P("1.1.0")]}, adv, exps)


class AcceptedTests(unittest.TestCase):
    def test_accepted_on_the_plan_day_is_left_out(self):
        # d1's exposure weighs far more, but it is accepted until day 40: with one slot the
        # plan moves d2, and d1 stays as it is
        ups = plan(world(40), 12, 1)
        self.assertEqual([(d, p, v.text) for d, p, v in ups], [("d2", L, "1.1.0")])
        # accepted until the plan day itself: still accepted that day
        ups = plan(world(12), 12, 1)
        self.assertEqual([d for d, _, _ in ups], ["d2"])

    def test_acceptance_ended_counts_again(self):
        ups = plan(world(11), 12, 1)     # accepted until day 11 only: d1 comes first
        self.assertEqual([d for d, _, _ in ups], ["d1"])
        ups = plan(world(None), 12, 2)
        self.assertEqual(sorted(d for d, _, _ in ups), ["d1", "d2"])

    def test_only_accepted_leaves_slots_unused(self):
        snap = world(40)
        snap = Snapshot(12, snap.deployments, snap.releases, snap.advisories,
                        [snap.exposures[0]])
        self.assertEqual(plan(snap, 12, 3), [])


if __name__ == "__main__":
    unittest.main()
