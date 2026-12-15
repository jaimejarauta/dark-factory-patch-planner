"""Tests for app/planner.py (stage 2): rules 3 and 4 counted in slots, freezes, yanks,
ecosystems, determinism and runtime at the spec's largest data volume (spread over packages
and piled into one package). Run from stage-2/: python -m unittest discover -s tests
"""
import random
import time
import unittest

from app import planner
from app.domain import (
    ECOSYSTEMS, Advisory, Deployment, Exposure, Snapshot, fix_by_for, in_ranges, is_frozen,
    parse_version,
)
from app.planner import plan


def slots_used(upgrades):
    groups = set()
    n = 0
    for dep_id, pkg, v in upgrades:
        if pkg[0] == "plain":
            n += 1
        else:
            groups.add((pkg, v))
    return n + len(groups)


def check_rules(test, snap, day, slots, upgrades):
    """Assert rules 3 and 4 (stage 2 wording) for one plan."""
    test.assertLessEqual(slots_used(upgrades), slots)
    pairs = set()
    for dep_id, pkg, v in upgrades:
        dep = snap.deployments[dep_id]
        test.assertIn(day % 7, dep.windows, "deployment outside its windows")
        test.assertFalse(is_frozen(day, dep.freezes), "deployment frozen")
        test.assertIn(pkg, dep.packages, "package the deployment does not run")
        released = snap.releases.get(pkg, [])
        test.assertIn(v, released, "version not released")
        test.assertIn(v.text, [r.text for r in released if r == v], "not written as released")
        test.assertNotIn((pkg, v), snap.yanked, "yanked release")
        test.assertGreater(v, dep.packages[pkg], "not newer than the running version")
        test.assertNotIn((dep_id, pkg), pairs, "two upgrades for one deployment and package")
        pairs.add((dep_id, pkg))
    if slots_used(upgrades) < slots:
        for e in snap.exposures:
            dep = snap.deployments[e.deployment_id]
            if (day % 7 not in dep.windows or is_frozen(day, dep.freezes)
                    or (e.deployment_id, e.package) in pairs):
                continue
            cur = dep.packages[e.package]
            a = snap.advisories[e.advisory_id]
            closers = [v for v in snap.releases.get(e.package, ())
                       if v > cur and (e.package, v) not in snap.yanked
                       and not in_ranges(v, a.ranges)]
            test.assertEqual(closers, [], f"rule 4: {e} could still be closed")


def _texts(eco, rng, n):
    """n distinct-ish version texts of an ecosystem, with some 'same version' spellings."""
    out = []
    for _ in range(n):
        a, b, c = rng.randint(0, 2), rng.randint(0, 5), rng.randint(0, 3)
        if eco == "plain":
            out.append(f"{a}.{b}.{c}")
        elif eco == "wren":
            out.append(f"{a}.{b}.{c}" + rng.choice(["", "", "-rc.1", "-alpha", "+b7"]))
        elif eco == "heron":
            out.append(rng.choice([f"{a}.{b}", f"{a}.{b}.{c}", f"{a}.{b}.0", f"{a}.{b}rc1"]))
        else:
            out.append(rng.choice([f"{a}.{b}", f"{a}.{b}-{c}", f"{a}.{b}~rc1", f"{a}.{b}+dfsg"]))
    return out


def random_snapshot(rng, day, n_deps=40, n_pkgs=12, n_adv=40):
    """A consistent snapshot: exposures are exactly what rule 2 says hold."""
    pkgs = [(rng.choice(ECOSYSTEMS), f"p{i}") for i in range(n_pkgs)]
    releases, yanked = {}, set()
    for p in pkgs:
        seen = {}
        for t in _texts(p[0], rng, rng.randint(0, 8)):
            v = parse_version(p[0], t)
            seen.setdefault(v, v)  # first spelling wins, as a repeat release is refused
        if seen:
            releases[p] = sorted(seen.values())
            for v in releases[p]:
                if rng.random() < 0.15:
                    yanked.add((p, v))
    advisories = {}
    for i in range(n_adv):
        p = rng.choice(pkgs)
        ranges = []
        for _ in range(rng.randint(1, 3)):
            lo, hi = sorted(parse_version(p[0], t) for t in _texts(p[0], rng, 2))
            if not lo < hi:
                hi = None
            ranges.append((None if rng.random() < 0.2 else lo, hi))
        aid = f"A{i:03d}"
        advisories[aid] = Advisory(aid, p, tuple(ranges), rng.randint(0, 100),
                                   rng.randint(0, 1000), 0, rng.choice([None, None, day]))
    deployments, exposures = {}, []
    for i in range(n_deps):
        dep_id = f"d{i:03d}"
        running = {}
        for p in rng.sample(sorted(releases), rng.randint(0, len(releases))):
            running[p] = rng.choice(releases[p])
        windows = tuple(sorted(rng.sample(range(7), rng.randint(1, 7))))
        freezes = tuple((s, s + rng.randint(0, 3)) for s in
                        [rng.randint(max(0, day - 3), day + 3) for _ in range(rng.randint(0, 2))])
        deployments[dep_id] = Deployment(dep_id, "t1", rng.randint(1, 5), windows, running, freezes)
        for a in advisories.values():
            v = running.get(a.package)
            if v is not None and in_ranges(v, a.ranges):
                opened = rng.randint(0, day)
                exposures.append(Exposure(dep_id, a.advisory_id, a.package, opened,
                                          fix_by_for(a.severity, opened)))
    rng.shuffle(exposures)
    return Snapshot(day, deployments, releases, advisories, exposures, frozenset(yanked))


class RuleTests(unittest.TestCase):
    def test_random_snapshots(self):
        rng = random.Random(20261216)
        for _ in range(400):
            day = rng.randint(0, 180)
            snap = random_snapshot(rng, day, n_deps=rng.choice([5, 40]),
                                   n_pkgs=rng.choice([2, 12]), n_adv=rng.choice([5, 40]))
            for slots in (0, 1, 2, 3, 10, 50, 1000):
                check_rules(self, snap, day, slots, plan(snap, day, slots))

    def test_every_upgrade_closes_an_exposure(self):
        rng = random.Random(7)
        for _ in range(150):
            day = rng.randint(0, 60)
            snap = random_snapshot(rng, day)
            open_ids = {}
            for e in snap.exposures:
                open_ids.setdefault((e.deployment_id, e.package), []).append(e.advisory_id)
            for slots in (1, 5, 1000):
                for dep_id, pkg, v in plan(snap, day, slots):
                    self.assertTrue(any(not in_ranges(v, snap.advisories[aid].ranges)
                                        for aid in open_ids[(dep_id, pkg)]))

    def test_empty(self):
        self.assertEqual(plan(Snapshot(0, {}, {}, {}, []), 0, 10), [])


def V(eco, t):
    return parse_version(eco, t)


class ExampleTests(unittest.TestCase):
    def fleet(self, eco, n=3, freezes=None, yanked=()):
        pkg = (eco, "libz")
        rel = [V(eco, t) for t in (["1.0", "2.0", "2.1"] if eco != "plain" and eco != "wren"
                                   else ["1.0.0", "2.0.0", "2.1.0"])]
        adv = {"A1": Advisory("A1", pkg, ((None, rel[1]),), 80, 0, 0, None)}
        deps, exps = {}, []
        for i in range(n):
            did = f"d{i}"
            deps[did] = Deployment(did, "t", 3, (0,), {pkg: rel[0]},
                                   (freezes or {}).get(did, ()))
            exps.append(Exposure(did, "A1", pkg, 0, 30))
        return pkg, rel, Snapshot(7, deps, {pkg: rel}, adv, exps,
                                  frozenset((pkg, rel[k]) for k in yanked))

    def test_shared_slot(self):
        pkg, rel, snap = self.fleet("heron")
        ups = plan(snap, 7, 1)
        self.assertEqual(len(ups), 3)  # three deployments in one slot
        self.assertEqual({v for _, _, v in ups}, {rel[2]})  # newest closing version
        self.assertEqual(slots_used(ups), 1)

    def test_plain_takes_a_slot_each(self):
        pkg, rel, snap = self.fleet("plain")
        ups = plan(snap, 7, 2)
        self.assertEqual(len(ups), 2)
        self.assertEqual([d for d, _, _ in ups], ["d0", "d1"])

    def test_freeze_and_yank(self):
        pkg, rel, snap = self.fleet("crane", freezes={"d1": ((5, 7),)}, yanked=(2,))
        ups = plan(snap, 7, 5)
        self.assertEqual(sorted(d for d, _, _ in ups), ["d0", "d2"])
        self.assertEqual({v.text for _, _, v in ups}, {"2.0"})

    def test_text_as_released(self):
        pkg = ("heron", "libz")
        rel = [V("heron", "1.0"), V("heron", "2.0.0")]
        adv = {"A1": Advisory("A1", pkg, ((None, V("heron", "2")),), 80, 0, 0, None)}
        deps = {"d0": Deployment("d0", "t", 3, (0,), {pkg: V("heron", "1")})}
        snap = Snapshot(7, deps, {pkg: rel}, adv, [Exposure("d0", "A1", pkg, 0, 30)])
        [(_, _, v)] = plan(snap, 7, 1)
        self.assertEqual(v.text, "2.0.0")


def brute_best(snap, day, dep_id, pkg):
    """(gain, version) of the best allowed closing version for one pair, scored version by
    version with the planner's own cost terms (ties: newest)."""
    dep = snap.deployments[dep_id]
    cur, crit = dep.packages[pkg], dep.criticality
    opened = [e for e in snap.exposures if e.deployment_id == dep_id and e.package == pkg]
    best = None
    for v in snap.releases.get(pkg, ()):
        if not v > cur or (pkg, v) in snap.yanked:
            continue
        gain, closes = 0, False
        open_ids = {e.advisory_id for e in opened}
        for e in opened:
            a = snap.advisories[e.advisory_id]
            if not in_ranges(v, a.ranges):
                gain += planner._cost(crit * a.severity, a, day, e.fix_by)
                closes = True
        for a in snap.advisories.values():
            if a.package == pkg and a.advisory_id not in open_ids and in_ranges(v, a.ranges):
                gain -= planner._cost(crit * a.severity, a, day, fix_by_for(a.severity, day))
        if closes and (best is None or (gain, v) >= best):
            best = (gain, v)
    return best


class ScoringTests(unittest.TestCase):
    def test_best_option_matches_brute_force(self):
        rng = random.Random(4242)
        checked = 0
        for _ in range(150):
            day = rng.randint(0, 60)
            snap = random_snapshot(rng, day, n_deps=15, n_pkgs=4, n_adv=25)
            # Slots for every pair: each plain pair takes its own best option.
            pairs = {(e.deployment_id, e.package) for e in snap.exposures
                     if day % 7 in snap.deployments[e.deployment_id].windows
                     and not is_frozen(day, snap.deployments[e.deployment_id].freezes)}
            got = {(d, p): v for d, p, v in plan(snap, day, 10000)}
            for dep_id, pkg in sorted(pairs):
                want = brute_best(snap, day, dep_id, pkg)
                if want is None:
                    self.assertNotIn((dep_id, pkg), got)
                    continue
                if pkg[0] == "plain":  # shared groups may move a pair off its own best
                    self.assertEqual(got[(dep_id, pkg)], want[1], (dep_id, pkg))
                    checked += 1
        self.assertGreater(checked, 100)

    def test_options_are_the_top_segments(self):
        """_Package.options equals the brute-force top OPTIONS_PER_PAIR over every segment's
        newest unyanked release that closes something (ties: newest)."""
        from bisect import bisect_right
        rng = random.Random(9090)
        checked = 0
        for _ in range(200):
            day = rng.randint(0, 60)
            snap = random_snapshot(rng, day, n_deps=10, n_pkgs=3, n_adv=30)
            for pkg, versions in snap.releases.items():
                advs = [a for a in snap.advisories.values() if a.package == pkg]
                yanked = {v for p, v in snap.yanked if p == pkg}
                pk = planner._Package(versions, advs, yanked)
                base = {a.advisory_id: planner._cost(a.severity, a, day, fix_by_for(a.severity, day))
                        for a in advs}
                pk.price(base)
                for dep in snap.deployments.values():
                    if pkg not in dep.packages:
                        continue
                    crit = dep.criticality
                    open_cost = {e.advisory_id: planner._cost(
                        crit * snap.advisories[e.advisory_id].severity,
                        snap.advisories[e.advisory_id], day, e.fix_by)
                        for e in snap.exposures
                        if e.deployment_id == dep.deployment_id and e.package == pkg}
                    i = bisect_right(versions, dep.packages[pkg])
                    if not open_cost or i >= len(versions):
                        continue
                    want = []
                    for j in range(len(pk.starts)):
                        k = pk.pick[j]
                        if k < i:
                            continue
                        inside = {a.advisory_id for a in advs if in_ranges(versions[k], a.ranges)}
                        if all(aid in inside for aid in open_cost):
                            continue
                        gain = sum(c for aid, c in open_cost.items() if aid not in inside)
                        gain -= sum(crit * base[aid] for aid in inside if aid not in open_cost)
                        want.append((gain, k))
                    want.sort(reverse=True)
                    self.assertEqual(pk.options(i, crit, open_cost, base),
                                     want[:planner.OPTIONS_PER_PAIR])
                    checked += 1
        self.assertGreater(checked, 300)

    def test_service_guard_adds_nothing(self):
        from app import planning
        rng = random.Random(77)
        for _ in range(200):
            day = rng.randint(0, 60)
            snap = random_snapshot(rng, day)
            for slots in (1, 2, 5, 1000):
                out = plan(snap, day, slots)
                self.assertEqual(sorted(planning.enforce(snap, day, slots, out)), sorted(out))


class ExpectedExploitTests(unittest.TestCase):
    def test_multiplier_sum_matches_day_by_day(self):
        T = planner.EXPLOIT_T
        for lik in (0, 1, 7, 120, 999, 1000):
            for exploited in (None, 3, 50):
                a = Advisory("A", ("plain", "p"), ((None, None),), 50, lik, 0, exploited)
                for first, last in ((0, 7), (2, 7), (5, 5), (0, 40), (31, 60)):
                    want = 0
                    for k in range(first, last):
                        if exploited is not None and exploited <= 10:
                            want += 10000 * T
                        else:
                            want += 1000 * T + min(9000 * T, 9 * lik * k)
                    self.assertEqual(planner._multiplier_sum(a, 10, first, last), want)


class SegmentTests(unittest.TestCase):
    def test_segments_match_brute_force(self):
        rng = random.Random(17)
        for _ in range(200):
            eco = rng.choice(ECOSYSTEMS)
            versions = sorted({V(eco, t) for t in _texts(eco, rng, rng.randint(1, 30))})
            advs = []
            for i in range(rng.randint(0, 8)):
                ranges = []
                for _ in range(rng.randint(1, 4)):
                    lo, hi = sorted(V(eco, t) for t in _texts(eco, rng, 2))
                    ranges.append((None if rng.random() < 0.2 else lo,
                                   hi if lo < hi and rng.random() > 0.2 else None))
                advs.append(Advisory(f"A{i}", (eco, "p"), tuple(ranges), 50, 0, 0, None))
            yanked = {v for v in versions if rng.random() < 0.3}
            seg = planner._Package(versions, advs, yanked)
            inside = set()
            for j, start in enumerate(seg.starts):
                inside = (set(seg.containing_at(0)) if j == 0
                          else (inside - set(seg.leaves[j])) | set(seg.enters[j]))
                end = seg.starts[j + 1] if j + 1 < len(seg.starts) else len(versions)
                for k in range(start, end):
                    want = {a.advisory_id for a in advs if in_ranges(versions[k], a.ranges)}
                    self.assertEqual(inside, want)
                free = [k for k in range(start, end) if versions[k] not in yanked]
                self.assertEqual(seg.pick[j], free[-1] if free else -1)


class DeterminismTests(unittest.TestCase):
    def test_order_of_inputs_does_not_matter(self):
        rng = random.Random(99)
        for _ in range(60):
            day = rng.randint(0, 90)
            snap = random_snapshot(rng, day)
            for slots in (2, 8):
                first = plan(snap, day, slots)
                exps = list(snap.exposures)
                rng.shuffle(exps)
                deps = dict(reversed(list(snap.deployments.items())))
                advs = dict(reversed(list(snap.advisories.items())))
                again = plan(Snapshot(day, deps, snap.releases, advs, exps, snap.yanked),
                             day, slots)
                self.assertEqual(first, again)


def largest_snapshot(seed=1):
    """Largest volume spread over packages: 300 deployments x 30 packages, 100 packages in
    four ecosystems, 3,000 releases, 600 advisories, every deployment in today's window."""
    rng = random.Random(seed)
    pkgs = [(ECOSYSTEMS[i % 4], f"pkg-{i:03d}") for i in range(100)]
    releases = {}
    for p in pkgs:
        texts = {"plain": "1.{m}.{n}", "wren": "1.{m}.{n}", "heron": "1.{m}.{n}",
                 "crane": "1.{m}-{n}"}[p[0]]
        releases[p] = sorted({V(p[0], texts.format(m=m, n=n)) for m in range(10) for n in range(3)})
    advisories = {}
    for i in range(600):
        p = pkgs[i % 100]
        vs = releases[p]
        ranges = []
        for _ in range(rng.randint(1, 10)):
            lo = rng.randrange(len(vs) - 1)
            hi = rng.randrange(lo + 1, len(vs))
            ranges.append((vs[lo], vs[hi]))
        aid = f"ADV-{i:04d}"
        advisories[aid] = Advisory(aid, p, tuple(ranges), rng.randint(0, 100),
                                   rng.randint(0, 1000), 0, rng.choice([None, 5]))
    by_pkg = {}
    for a in advisories.values():
        by_pkg.setdefault(a.package, []).append(a)
    deployments, exposures = {}, []
    for i in range(300):
        dep_id = f"dep-{i:03d}"
        running = {p: releases[p][rng.randrange(12)] for p in rng.sample(pkgs, 30)}
        deployments[dep_id] = Deployment(dep_id, f"t{i % 20}", rng.randint(1, 5),
                                         tuple(range(7)), running)
        for p, v in running.items():
            for a in by_pkg.get(p, ()):
                if in_ranges(v, a.ranges):
                    exposures.append(Exposure(dep_id, a.advisory_id, p, 3,
                                              fix_by_for(a.severity, 3)))
    return Snapshot(179, deployments, releases, advisories, exposures)


def one_package_snapshot(seed=1, eco="heron", n_releases=3000, n_advisories=600, n_ranges=10):
    """The volume limits piled into one package: 3,000 releases, 600 advisories with 10
    ranges each, 300 deployments in today's window running it."""
    rng = random.Random(seed)
    versions = sorted({V(eco, f"{rng.randint(0, 9)}.{rng.randint(0, 99)}.{rng.randint(0, 99)}")
                       for _ in range(n_releases * 2)})[:n_releases]
    pkg = (eco, "pkg")
    advisories = {}
    for i in range(n_advisories):
        ranges = []
        for _ in range(n_ranges):
            lo = rng.randrange(len(versions))
            hi = rng.randrange(lo + 1, len(versions) + 1)
            ranges.append((versions[lo] if rng.random() < 0.9 else None,
                           versions[hi] if hi < len(versions) else None))
        aid = f"A{i:04d}"
        advisories[aid] = Advisory(aid, pkg, tuple(ranges), rng.randint(0, 100),
                                   rng.randint(0, 1000), 0, rng.choice([None, 3]))
    deployments, exposures = {}, []
    for i in range(300):
        v = versions[i % 5] if i % 2 else rng.choice(versions[:len(versions) // 2])
        dep_id = f"d{i:03d}"
        deployments[dep_id] = Deployment(dep_id, "t", rng.randint(1, 5), tuple(range(7)), {pkg: v})
        for a in advisories.values():
            if in_ranges(v, a.ranges):
                exposures.append(Exposure(dep_id, a.advisory_id, pkg, 2, fix_by_for(a.severity, 2)))
    yanked = frozenset((pkg, v) for v in versions[::7])
    return Snapshot(10, deployments, {pkg: versions}, advisories, exposures, yanked)


def short_range_snapshot(eco, spread, seed=5):
    """Builder A's crowded shape: one package, 3,000 releases, 600 advisories of 10 short
    ranges each (about 12,000 segments), 300 deployments on `spread` versions."""
    rng = random.Random(seed)
    pkg = (eco, "big")
    fmt = {"plain": "1.{}.0", "wren": "1.{}.0", "heron": "1.{}", "crane": "1.{}-1"}[eco]
    vs = [V(eco, fmt.format(i)) for i in range(3000)]
    advs = {}
    for k in range(600):
        xs = sorted(rng.sample(range(2990), 10))
        advs[f"A{k:03d}"] = Advisory(f"A{k:03d}", pkg,
                                     tuple((vs[x], vs[x + rng.randrange(1, 10)]) for x in xs),
                                     rng.randint(0, 100), rng.randint(0, 1000), 0, None)
    deps = {f"d{i:03d}": Deployment(f"d{i:03d}", "t", rng.randint(1, 5), tuple(range(7)),
                                    {pkg: vs[rng.randrange(spread)]})
            for i in range(300)}
    exps = [Exposure(d.deployment_id, a.advisory_id, pkg, rng.randrange(5), 30 + rng.randrange(5))
            for d in deps.values() for a in advs.values() if in_ranges(d.packages[pkg], a.ranges)]
    return Snapshot(5, deps, {pkg: vs}, advs, exps, frozenset({(pkg, vs[100]), (pkg, vs[-1])}))


class RuntimeTests(unittest.TestCase):
    def test_short_ranges_in_one_package(self):
        for eco, spread in (("plain", 5), ("plain", 300), ("crane", 300), ("crane", 3000)):
            snap = short_range_snapshot(eco, spread)
            t0 = time.perf_counter()
            upgrades = plan(snap, 5, 40)
            elapsed = time.perf_counter() - t0
            check_rules(self, snap, 5, 40, upgrades)
            print(f"\n[planner] one package, short ranges, {eco}, {spread} running versions: "
                  f"{len(upgrades)} upgrades, {elapsed * 1000:.0f} ms")
            self.assertLess(elapsed, 0.4)

    def test_largest_volume(self):
        snap = largest_snapshot()
        for slots in (10, 1000):
            t0 = time.perf_counter()
            upgrades = plan(snap, 179, slots)
            elapsed = time.perf_counter() - t0
            check_rules(self, snap, 179, slots, upgrades)
            print(f"\n[planner] largest volume, slots={slots}: {len(snap.exposures)} open "
                  f"exposures, {len(upgrades)} upgrades, {elapsed * 1000:.0f} ms")
            self.assertLess(elapsed, 0.4)

    def test_one_package_volume(self):
        snap = one_package_snapshot()
        for slots in (1, 1000):
            t0 = time.perf_counter()
            upgrades = plan(snap, 10, slots)
            elapsed = time.perf_counter() - t0
            check_rules(self, snap, 10, slots, upgrades)
            print(f"\n[planner] one package, 3,000 releases x 600 advisories x 10 ranges, "
                  f"slots={slots}: {len(snap.exposures)} open exposures, {len(upgrades)} "
                  f"upgrades, {elapsed * 1000:.0f} ms")
            self.assertLess(elapsed, 0.4)


if __name__ == "__main__":
    unittest.main()
