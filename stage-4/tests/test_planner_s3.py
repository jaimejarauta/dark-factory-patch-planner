"""Stage 3 planner tests: rules 3 and 4 with requirements, checked by brute force on small
random worlds (every set of upgrades of each deployment is enumerated), the spec's example,
and timing with long requirement chains and adversarial requirement graphs.

Run from stage-3/: python3.12 -m unittest tests.test_planner_s3
"""
import itertools
import random
import time
import unittest

from app.domain import (
    Advisory, Deployment, Exposure, Snapshot, fix_by_for, in_ranges, is_frozen, parse_version,
    requirements_ok,
)
from app.planner import plan


def slot_cost(upgrades):
    groups, n = set(), 0
    for _, pkg, v in upgrades:
        if pkg[0] == "plain":
            n += 1
        else:
            groups.add((pkg, v))
    return n + len(groups)


def eligible(snap, day, dep):
    return day % 7 in dep.windows and not is_frozen(day, dep.freezes)


def check_rule3(test, snap, day, slots, upgrades):
    test.assertLessEqual(slot_cost(upgrades), slots)
    by_dep = {}
    for dep_id, pkg, v in upgrades:
        dep = snap.deployments[dep_id]
        test.assertTrue(eligible(snap, day, dep))
        test.assertIn(pkg, dep.packages)
        test.assertIn(v, snap.releases.get(pkg, []))
        test.assertNotIn((pkg, v), snap.yanked)
        test.assertGreater(v, dep.packages[pkg])
        test.assertNotIn(pkg, by_dep.setdefault(dep_id, {}))
        by_dep[dep_id][pkg] = v
    for dep_id, ups in by_dep.items():
        after = dict(snap.deployments[dep_id].packages)
        after.update(ups)
        test.assertTrue(requirements_ok(after, ups, snap.requires),
                        f"rule 3: requirements broken on {dep_id}: {ups}")


def rule4_witness(snap, day, slots, upgrades):
    """A set of upgrades of one deployment that rule 3 allows to be added to the plan and that
    closes an open exposure, when the plan leaves slots unused; else None."""
    used = slot_cost(upgrades)
    if used >= slots:
        return None
    shared = {(p, v) for _, p, v in upgrades if p[0] != "plain"}
    by_dep = {}
    for dep_id, pkg, v in upgrades:
        by_dep.setdefault(dep_id, {})[pkg] = v
    open_by = {}
    for e in snap.exposures:
        open_by.setdefault((e.deployment_id, e.package), []).append(e.advisory_id)
    for dep_id, dep in sorted(snap.deployments.items()):
        if not eligible(snap, day, dep):
            continue
        ups = by_dep.get(dep_id, {})
        free = [p for p in sorted(dep.packages) if p not in ups]
        choices = []
        for p in free:
            newer = [v for v in snap.releases.get(p, []) if v > dep.packages[p]
                     and (p, v) not in snap.yanked]
            choices.append([None] + newer)
        for combo in itertools.product(*choices):
            add = {p: v for p, v in zip(free, combo) if v is not None}
            if not add:
                continue
            cost = sum(1 for p, v in add.items() if p[0] == "plain" or (p, v) not in shared)
            if used + cost > slots:
                continue
            closes = any(not in_ranges(v, snap.advisories[aid].ranges)
                         for p, v in add.items() for aid in open_by.get((dep_id, p), ()))
            if not closes:
                continue
            after = dict(dep.packages)
            after.update(ups)
            after.update(add)
            if requirements_ok(after, set(ups) | set(add), snap.requires):
                return dep_id, add
    return None


ECOS = ("plain", "wren", "heron", "crane")


def _text(eco, i):
    return {"plain": f"1.{i}.0", "wren": f"1.{i}.0", "heron": f"1.{i}", "crane": f"1.{i}-1"}[eco]


def small_world(rng, day):
    """2-3 deployments, 3-4 packages (one or two ecosystems), up to 5 releases each, random
    requirements (cycles allowed), advisories and the exposures rule 2 gives."""
    ecos = rng.sample(ECOS, rng.choice([1, 2]))
    pkgs = [(rng.choice(ecos), f"p{i}") for i in range(rng.randint(3, 4))]
    releases, yanked, requires = {}, set(), {}
    for p in pkgs:
        vs = [parse_version(p[0], _text(p[0], i)) for i in range(rng.randint(2, 5))]
        releases[p] = vs
        for v in vs[1:]:
            if rng.random() < 0.1:
                yanked.add((p, v))
    for p in pkgs:
        same = [q for q in pkgs if q[0] == p[0] and q != p]
        for v in releases[p]:
            if same and rng.random() < 0.6:
                reqs = []
                for q in rng.sample(same, rng.randint(1, min(2, len(same)))):
                    qv = releases[q]
                    lo = rng.choice([None] + qv)
                    hi = rng.choice([None] + [x for x in qv if lo is None or x > lo])
                    reqs.append((q, ((lo, hi),)))
                if rng.random() < 0.15:  # a requirement on a package nobody may run
                    reqs.append(((p[0], "ghost"), ((None, None),)))
                requires[(p, v)] = tuple(reqs)
    advisories = {}
    for i in range(rng.randint(1, 4)):
        p = rng.choice(pkgs)
        vs = releases[p]
        hi = rng.choice(vs[1:] + [None])
        advisories[f"A{i}"] = Advisory(f"A{i}", p, ((None, hi),), rng.randint(0, 100),
                                       rng.randint(0, 1000), 0, rng.choice([None, day]))
    deployments, exposures = {}, []
    for d in range(rng.randint(2, 3)):
        dep_id = f"d{d}"
        run = {p: rng.choice(releases[p][:3]) for p in pkgs if rng.random() < 0.85}
        freezes = ((day, day),) if rng.random() < 0.1 else ()
        deployments[dep_id] = Deployment(dep_id, "t", rng.randint(1, 5),
                                         tuple(sorted(rng.sample(range(7), rng.randint(1, 7)))),
                                         run, freezes)
        for a in advisories.values():
            if a.package in run and in_ranges(run[a.package], a.ranges):
                exposures.append(Exposure(dep_id, a.advisory_id, a.package, 0,
                                          fix_by_for(a.severity, 0)))
    return Snapshot(day, deployments, releases, advisories, exposures, frozenset(yanked),
                    requires)


class BruteForceRuleTests(unittest.TestCase):
    def test_rules_3_and_4_on_small_random_worlds(self):
        rng = random.Random(20261216)
        witnessed = 0
        for n in range(700):
            day = rng.randint(0, 30)
            snap = small_world(rng, day)
            for slots in (0, 1, 2, 3, 6):
                ups = plan(snap, day, slots)
                check_rule3(self, snap, day, slots, ups)
                w = rule4_witness(snap, day, slots, ups)
                self.assertIsNone(w, f"world {n}, slots {slots}: rule 4 broken, {w}")
                witnessed += 1
        self.assertEqual(witnessed, 3500)

    def test_service_guard_keeps_the_plans(self):
        """app/planning.enforce (the service's guard) must not cut or add to a valid plan."""
        from app.planning import enforce
        rng = random.Random(4242)
        for n in range(300):
            day = rng.randint(0, 30)
            snap = small_world(rng, day)
            for slots in (1, 2, 6):
                ups = plan(snap, day, slots)
                got = enforce(snap, day, slots, list(ups))
                self.assertEqual(sorted((d, p, v.text) for d, p, v in got),
                                 sorted((d, p, v.text) for d, p, v in ups), f"world {n}")

    def test_joint_sets_are_found(self):
        """Worlds where only a joint set closes the exposure: the plan must contain one."""
        rng = random.Random(99)
        joint = 0
        for _ in range(400):
            day = rng.randint(0, 30)
            snap = small_world(rng, day)
            ups = plan(snap, day, 6)
            per_dep = {}
            for d, p, v in ups:
                per_dep.setdefault(d, []).append(p)
            joint += sum(1 for ps in per_dep.values() if len(ps) > 1)
        self.assertGreater(joint, 20)


def W(t):
    return parse_version("wren", t)


class SpecExampleTests(unittest.TestCase):
    def world(self):
        L, A, K = ("wren", "libz"), ("wren", "api"), ("wren", "worker")
        below = ((None, W("1.1.0")),)
        releases = {L: [W("1.0.0"), W("1.1.0"), W("2.0.0")], A: [W("1.0.0"), W("2.0.0")],
                    K: [W("1.0.0"), W("2.0.0")]}
        requires = {(A, W("1.0.0")): ((L, below),), (K, W("1.0.0")): ((L, below),),
                    (A, W("2.0.0")): ((L, ((W("1.1.0"), None),)),),
                    (K, W("2.0.0")): ((L, ((W("1.1.0"), W("2.0.0")),)),)}
        adv = {"A1": Advisory("A1", L, ((None, W("1.1.0")),), 80, 0, 0, None)}
        dep = Deployment("d1", "t", 3, (0,), {L: W("1.0.0"), A: W("1.0.0"), K: W("1.0.0")})
        return Snapshot(7, {"d1": dep}, releases, adv, [Exposure("d1", "A1", L, 0, 30)],
                        frozenset(), requires), L, A, K

    def test_three_slots_move_all_three(self):
        snap, L, A, K = self.world()
        ups = plan(snap, 7, 3)
        self.assertEqual({(p, v.text) for _, p, v in ups},
                         {(L, "1.1.0"), (A, "2.0.0"), (K, "2.0.0")})

    def test_two_slots_no_set_fits(self):
        snap, *_ = self.world()
        self.assertEqual(plan(snap, 7, 2), [])


def dense_world(mode, seed=7, n_deps=300, n_pkgs=30, n_rel=100, n_adv=600):
    """Full volume with every requirement on a package the deployment runs: 300 deployments
    each running all 30 packages (two ecosystems), 3,000 releases, 600 advisories, and 10
    requirements on every release, on random other packages of its ecosystem, so the graph is
    full of cycles. mode "wide": each requirement asks for one of the ten oldest versions or
    newer (most upgrades fit alone); "random": a random range (almost nothing fits, so the
    joint-set search works hardest)."""
    rng = random.Random(seed)
    ecos = ("wren", "crane")
    pk = [(ecos[i % 2], f"p{i:02d}") for i in range(n_pkgs)]
    releases = {p: [parse_version(p[0], _text(p[0], k)) for k in range(n_rel)] for p in pk}
    requires = {}
    for p in pk:
        others = [q for q in pk if q[0] == p[0] and q != p]
        for v in releases[p]:
            reqs = []
            for q in rng.sample(others, 10):
                qv = releases[q]
                if mode == "wide":
                    reqs.append((q, ((qv[rng.randrange(10)], None),)))
                else:
                    lo = rng.randrange(n_rel - 1)
                    reqs.append((q, ((qv[lo], qv[rng.randrange(lo + 1, n_rel)]),)))
            requires[(p, v)] = tuple(reqs)
    advisories = {}
    for i in range(n_adv):
        p = pk[i % n_pkgs]
        lo = rng.randrange(n_rel // 2)
        hi = rng.randrange(lo + 1, n_rel)
        advisories[f"A{i:03d}"] = Advisory(f"A{i:03d}", p,
                                           ((releases[p][lo], releases[p][hi]),),
                                           rng.randint(0, 100), rng.randint(0, 1000), 0,
                                           rng.choice([None, 5]))
    by_pkg = {}
    for a in advisories.values():
        by_pkg.setdefault(a.package, []).append(a)
    deployments, exposures = {}, []
    for d in range(n_deps):
        run = {p: releases[p][rng.randrange(10, 40)] for p in pk}
        dep_id = f"d{d:03d}"
        deployments[dep_id] = Deployment(dep_id, f"t{d % 20}", rng.randint(1, 5),
                                         tuple(range(7)), run)
        for p, v in run.items():
            for a in by_pkg.get(p, ()):
                if in_ranges(v, a.ranges):
                    exposures.append(Exposure(dep_id, a.advisory_id, p, 3,
                                              fix_by_for(a.severity, 3)))
    return Snapshot(10, deployments, releases, advisories, exposures, frozenset(), requires)


def chain_world(tight, n_deps=300, chain=30, n_rel=20, seed=1):
    """Requirement chains 30 packages long: release k of c_i requires c_{i+1} at k or newer
    (loose), or exactly at k (tight: closing the advisory on the last link needs all 30
    packages moved together, 30 slots)."""
    rng = random.Random(seed)
    pk = [("heron", f"c{i:02d}") for i in range(chain)]
    releases = {p: [parse_version("heron", f"1.{k}") for k in range(n_rel)] for p in pk}
    requires = {}
    for i, p in enumerate(pk[:-1]):
        nxt = releases[pk[i + 1]]
        for k, v in enumerate(releases[p]):
            hi = nxt[k + 1] if tight and k + 1 < n_rel else None
            requires[(p, v)] = ((pk[i + 1], ((nxt[k], hi),)),)
    advisories = {f"A{i}": Advisory(f"A{i}", pk[-1], ((None, releases[pk[-1]][8 + i % 5]),),
                                    rng.randint(40, 100), rng.randint(0, 1000), 0, None)
                  for i in range(10)}
    deployments, exposures = {}, []
    for d in range(n_deps):
        k = rng.randrange(5)
        run = {p: releases[p][k] for p in pk}
        dep_id = f"d{d:03d}"
        deployments[dep_id] = Deployment(dep_id, "t", rng.randint(1, 5), tuple(range(7)), run)
        for a in advisories.values():
            if in_ranges(run[pk[-1]], a.ranges):
                exposures.append(Exposure(dep_id, a.advisory_id, pk[-1], 0,
                                          fix_by_for(a.severity, 0)))
    return Snapshot(10, deployments, releases, advisories, exposures, frozenset(), requires)


class RuntimeTests(unittest.TestCase):
    def timed(self, name, snap, slots):
        t0 = time.perf_counter()
        ups = plan(snap, snap.day, slots)
        elapsed = time.perf_counter() - t0
        check_rule3(self, snap, snap.day, slots, ups)
        print(f"\n[planner s3] {name}, slots={slots}: {len(snap.exposures)} open exposures, "
              f"{len(ups)} upgrades, {slot_cost(ups)} slots, {elapsed * 1000:.0f} ms")
        self.assertLess(elapsed, 0.6)   # the plan path's budget (S3-08): about 600 ms
        return ups

    def test_loose_chains(self):
        snap = chain_world(tight=False)
        for slots in (5, 1000):
            self.assertTrue(self.timed("loose chains of 30", snap, slots))

    def test_tight_chains_need_thirty_together(self):
        snap = chain_world(tight=True)
        self.assertEqual(self.timed("tight chains of 30", snap, 29), [])
        ups = self.timed("tight chains of 30", snap, 30)
        self.assertEqual(slot_cost(ups), 30)
        self.assertEqual(len({d for d, _, _ in ups}), 300)  # the other deployments share them
        self.timed("tight chains of 30", snap, 1000)

    def test_full_volume_wide_requirements(self):
        snap = dense_world("wide")
        for slots in (10, 1000):
            self.assertTrue(self.timed("full volume, 10 wide requirements per release", snap,
                                       slots))

    def test_full_volume_random_requirements(self):
        snap = dense_world("random")
        for slots in (10, 1000):
            self.timed("full volume, 10 random requirements per release", snap, slots)


if __name__ == "__main__":
    unittest.main()
