"""Tests for app/planner_b.py: spec section 1 rules 3 and 4 on random fleets, determinism,
and runtime at the spec's largest data volume. Run from stage-1/:
    python -m unittest discover -s tests
"""
import random
import time
import unittest

from app.domain import Advisory, Deployment, Exposure, Snapshot, fix_by_for, in_ranges
from app.planner import plan as service_plan
from app.planner_b import plan

try:
    from tests.sim_b import baseline_plan, make_world, simulate
except ImportError:  # run with -s tests: the tests folder itself is on the path
    from sim_b import baseline_plan, make_world, simulate


def check_rules(test, snap, day, slots, upgrades):
    """Assert spec section 1 rules 3 and 4 for one plan."""
    test.assertLessEqual(len(upgrades), slots)
    pairs = set()
    for dep_id, pkg, v in upgrades:
        dep = snap.deployments[dep_id]
        test.assertIn(day % 7, dep.windows, "deployment outside its windows")
        test.assertIn(pkg, dep.packages, "package the deployment does not run")
        test.assertIn(v, snap.releases.get(pkg, ()), "version not released")
        test.assertGreater(v, dep.packages[pkg], "not newer than the running version")
        test.assertNotIn((dep_id, pkg), pairs, "two upgrades for one deployment and package")
        pairs.add((dep_id, pkg))
    if len(upgrades) < slots:
        for e in snap.exposures:
            dep = snap.deployments[e.deployment_id]
            if day % 7 not in dep.windows or (e.deployment_id, e.package) in pairs:
                continue
            cur = dep.packages[e.package]
            a = snap.advisories[e.advisory_id]
            closers = [v for v in snap.releases.get(e.package, ())
                       if v > cur and not in_ranges(v, a.ranges)]
            test.assertEqual(closers, [], f"rule 4: {e} could still be closed")


def random_snapshot(rng, day, n_deps=40, n_pkgs=12, n_adv=40):
    """A consistent snapshot: exposures are exactly what rule 2 says hold."""
    pkgs = [f"p{i}" for i in range(n_pkgs)]
    releases = {}
    for p in pkgs:
        vs = {(rng.randint(0, 2), rng.randint(0, 5), rng.randint(0, 5))
              for _ in range(rng.randint(0, 8))}
        if vs:
            releases[p] = sorted(vs)
    advisories = {}
    for i in range(n_adv):
        p = rng.choice(pkgs)
        ranges = []
        for _ in range(rng.randint(1, 3)):
            lo = (rng.randint(0, 2), rng.randint(0, 5), 0)
            hi = (lo[0], lo[1] + rng.randint(1, 4), 0)
            ranges.append((None if rng.random() < 0.2 else lo, None if rng.random() < 0.2 else hi))
        exploited = rng.choice([None, None, rng.randint(0, day + 3)])
        aid = f"A{i:03d}"
        advisories[aid] = Advisory(aid, p, tuple(ranges), rng.randint(0, 100),
                                   rng.randint(0, 1000), 0, exploited)
    deployments, exposures = {}, []
    for i in range(n_deps):
        dep_id = f"d{i:03d}"
        running = {}
        for p in rng.sample(sorted(releases), rng.randint(0, len(releases))):
            running[p] = rng.choice(releases[p])
        windows = tuple(sorted(rng.sample(range(7), rng.randint(1, 7))))
        deployments[dep_id] = Deployment(dep_id, "t1", rng.randint(1, 5), windows, running)
        for a in advisories.values():
            v = running.get(a.package)
            if v is not None and in_ranges(v, a.ranges):
                opened = rng.randint(0, day)
                exposures.append(Exposure(dep_id, a.advisory_id, a.package, opened,
                                          fix_by_for(a.severity, opened)))
    rng.shuffle(exposures)
    return Snapshot(day, deployments, releases, advisories, exposures)


class RuleTests(unittest.TestCase):
    def test_random_snapshots(self):
        rng = random.Random(20261215)
        for _ in range(300):
            day = rng.randint(0, 180)
            snap = random_snapshot(rng, day)
            for slots in (0, 1, 3, 10, 50, 1000):
                check_rules(self, snap, day, slots, plan(snap, day, slots))

    def test_random_quarters(self):
        for seed in (11, 12):
            world = make_world(seed, n_deps=60, n_pkgs=25, n_adv=80, days=40, pkgs_per_dep=(0, 20))
            for slots in (0, 2, 15, 1000):
                simulate(world, plan, slots,
                         check=lambda s, d, k, u: check_rules(self, s, d, k, u))

    def test_every_upgrade_closes_an_exposure(self):
        rng = random.Random(7)
        for _ in range(100):
            day = rng.randint(0, 60)
            snap = random_snapshot(rng, day)
            open_ids = {}
            for e in snap.exposures:
                open_ids.setdefault((e.deployment_id, e.package), []).append(e.advisory_id)
            for dep_id, pkg, v in plan(snap, day, 1000):
                self.assertTrue(any(not in_ranges(v, snap.advisories[aid].ranges)
                                    for aid in open_ids[(dep_id, pkg)]))

    def test_empty(self):
        snap = Snapshot(0, {}, {}, {}, [])
        self.assertEqual(plan(snap, 0, 10), [])

    def test_service_uses_variant_b(self):
        rng = random.Random(3)
        snap = random_snapshot(rng, 9)
        self.assertEqual(service_plan(snap, 9, 7), plan(snap, 9, 7))


class ExpectedExploitTests(unittest.TestCase):
    def test_multiplier_sum_matches_day_by_day(self):
        from app import planner_b
        T = planner_b.EXPLOIT_T
        for lik in (0, 1, 7, 120, 333, 999, 1000):
            for exploited in (None, 3, 50):
                a = Advisory("A", "p", ((None, None),), 50, lik, 0, exploited)
                for first, last in ((0, 7), (2, 7), (0, 1), (5, 5), (0, 40), (31, 60)):
                    want = 0
                    for k in range(first, last):
                        if exploited is not None and exploited <= 10:
                            want += 10000 * T
                        else:
                            want += 1000 * T + min(9000 * T, 9 * lik * k)
                    self.assertEqual(planner_b._multiplier_sum(a, 10, first, last), want)


class DeterminismTests(unittest.TestCase):
    def test_order_of_inputs_does_not_matter(self):
        rng = random.Random(99)
        for _ in range(50):
            day = rng.randint(0, 90)
            snap = random_snapshot(rng, day)
            first = plan(snap, day, 8)
            exps = list(snap.exposures)
            rng.shuffle(exps)
            deps = dict(reversed(list(snap.deployments.items())))
            advs = dict(reversed(list(snap.advisories.items())))
            again = plan(Snapshot(day, deps, snap.releases, advs, exps), day, 8)
            self.assertEqual(first, again)


class SpecExampleTests(unittest.TestCase):
    def test_picks_closing_version_and_heavier_exposure(self):
        adv = {
            "A1": Advisory("A1", "libz", (((1, 0, 0), (1, 2, 0)),), 75, 120, 3, None),
            "A2": Advisory("A2", "libq", ((None, (2, 0, 0)),), 95, 0, 3, None),
        }
        deps = {
            "d1": Deployment("d1", "t1", 3, (0,), {"libz": (1, 0, 0), "libq": (1, 5, 0)}),
            "d2": Deployment("d2", "t1", 1, (1,), {"libz": (1, 0, 0)}),  # not in day 7's window
        }
        rel = {"libz": [(1, 0, 0), (1, 1, 0), (1, 2, 0), (1, 3, 0)],
               "libq": [(1, 5, 0), (2, 0, 0)]}
        exps = [Exposure("d1", "A1", "libz", 4, 34), Exposure("d1", "A2", "libq", 4, 11),
                Exposure("d2", "A1", "libz", 4, 34)]
        snap = Snapshot(7, deps, rel, adv, exps)
        self.assertEqual(plan(snap, 7, 1), [("d1", "libq", (2, 0, 0))])
        self.assertEqual(plan(snap, 7, 5),
                         [("d1", "libq", (2, 0, 0)), ("d1", "libz", (1, 3, 0))])  # newest closing


def largest_snapshot(seed=1):
    """The spec's largest data volume: 300 deployments x 30 packages, 100 packages,
    3,000 releases, 600 advisories, every deployment in today's window."""
    rng = random.Random(seed)
    pkgs = [f"pkg-{i:03d}" for i in range(100)]
    releases = {p: sorted({(1, m, n) for m in range(10) for n in range(3)}) for p in pkgs}
    advisories = {}
    for i in range(600):
        p = pkgs[i % 100]
        ranges = tuple(((1, m, 0), (1, m + rng.randint(1, 6), 0))
                       for m in rng.sample(range(10), 10))
        aid = f"ADV-{i:04d}"
        advisories[aid] = Advisory(aid, p, ranges[:rng.randint(1, 10)], rng.randint(0, 100),
                                   rng.randint(0, 1000), 0, rng.choice([None, 5]))
    deployments, exposures = {}, []
    adv_by_pkg = {}
    for a in advisories.values():
        adv_by_pkg.setdefault(a.package, []).append(a)
    for i in range(300):
        dep_id = f"dep-{i:03d}"
        running = {p: (1, rng.randint(0, 3), rng.randint(0, 2)) for p in rng.sample(pkgs, 30)}
        deployments[dep_id] = Deployment(dep_id, f"t{i % 20}", rng.randint(1, 5),
                                         tuple(range(7)), running)
        for p, v in running.items():
            for a in adv_by_pkg.get(p, ()):
                if in_ranges(v, a.ranges):
                    exposures.append(Exposure(dep_id, a.advisory_id, p, 3,
                                              fix_by_for(a.severity, 3)))
    return Snapshot(179, deployments, releases, advisories, exposures)


class RuntimeTests(unittest.TestCase):
    def test_largest_volume_slots_1000(self):
        snap = largest_snapshot()
        t0 = time.perf_counter()
        upgrades = plan(snap, 179, 1000)
        elapsed = time.perf_counter() - t0
        check_rules(self, snap, 179, 1000, upgrades)
        print(f"\n[planner_b] largest volume: {len(snap.exposures)} open exposures, "
              f"{len(upgrades)} upgrades, {elapsed * 1000:.0f} ms")
        self.assertLess(elapsed, 0.4)


class QualityTests(unittest.TestCase):
    def test_not_worse_than_starting_policy(self):
        world = make_world(5, n_deps=120, n_pkgs=50, n_adv=150, days=60)
        for slots in (3, 20):
            base, _ = simulate(world, baseline_plan, slots)
            ours, _ = simulate(world, plan, slots)
            self.assertLessEqual(ours, base, f"slots={slots}")


if __name__ == "__main__":
    unittest.main()
