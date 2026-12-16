"""app/sets.py: the joint-set search, checked by brute force on small random worlds (every set
of upgrades of the deployment enumerated) and timed on in-process copies of the Verifier's
trap and chain worlds (verification/stage-3/checks.py trap_world, chain_world).

Run from stage-3/: python3.12 -m unittest tests.test_sets
"""
import itertools
import random
import time
import unittest

from app.domain import (Advisory, Deployment, Exposure, Snapshot, fix_by_for, in_ranges,
                        in_windows, is_frozen, parse_version, requirements_ok)
from app.sets import SetSearch, find_set
from tests.test_planner_s3 import _text, small_world


def brute(snap, day, dep_id, pkg, fixed, shared, slots_left):
    """(fewest slots, fewest upgrades) over every set that find() may return, or None."""
    got = brute_all(snap, day, dep_id, pkg, fixed, shared)
    fits = [(sl, up) for sl, up in got if sl <= slots_left]
    if not fits:
        return None
    return min(sl for sl, _ in fits), min(up for _, up in fits)


def brute_all(snap, day, dep_id, pkg, fixed, shared):
    """(slots, upgrades) of every set of new upgrades of the deployment that moves pkg to a
    version closing one of its open exposures and that rule 3 allows with the plan."""
    dep = snap.deployments[dep_id]
    if not in_windows(day, dep.windows) or is_frozen(day, dep.freezes):
        return []
    if pkg not in dep.packages or pkg in fixed:
        return []
    open_aids = [e.advisory_id for e in snap.exposures
                 if e.deployment_id == dep_id and e.package == pkg]
    if not open_aids:
        return []
    free = [p for p in sorted(dep.packages) if p not in fixed]
    choices = []
    for p in free:
        newer = [v for v in snap.releases.get(p, []) if v > dep.packages[p]
                 and (p, v) not in snap.yanked]
        choices.append(newer if p == pkg else [None] + newer)
    out = []
    for combo in itertools.product(*choices):
        add = {p: v for p, v in zip(free, combo) if v is not None}
        if not any(not in_ranges(add[pkg], snap.advisories[a].ranges) for a in open_aids):
            continue
        slots = sum(1 for p, v in add.items() if p[0] == "plain" or (p, v) not in shared)
        after = dict(dep.packages)
        after.update(fixed)
        after.update(add)
        if requirements_ok(after, set(fixed) | set(add), snap.requires):
            out.append((slots, len(add)))
    return out


def wider_world(rng, day):
    """One or two deployments over 5-6 packages of one ecosystem with up to 6 releases each
    and dense requirements (chains and cycles), for longer sets than small_world makes."""
    eco = rng.choice(["plain", "wren", "heron", "crane"])
    pkgs = [(eco, f"p{i}") for i in range(rng.randint(5, 6))]
    releases, yanked, requires = {}, set(), {}
    for p in pkgs:
        releases[p] = [parse_version(eco, _text(eco, i)) for i in range(rng.randint(3, 6))]
        for v in releases[p][1:]:
            if rng.random() < 0.08:
                yanked.add((p, v))
    for i, p in enumerate(pkgs):
        for v in releases[p]:
            if rng.random() < 0.8:
                reqs = []
                nxt = [pkgs[(i + 1) % len(pkgs)]] + rng.sample(pkgs, 1)
                for q in dict.fromkeys(x for x in nxt if x != p):
                    qv = releases[q]
                    lo = rng.choice([None] + qv)
                    hi = rng.choice([None] + [x for x in qv if lo is None or x > lo])
                    reqs.append((q, ((lo, hi),)))
                requires[(p, v)] = tuple(reqs)
    advisories = {}
    for i in range(rng.randint(1, 3)):
        p = rng.choice(pkgs)
        hi = rng.choice(releases[p][1:])
        advisories[f"A{i}"] = Advisory(f"A{i}", p, ((None, hi),), 50, 10, 0, None)
    deployments, exposures = {}, []
    for d in range(rng.randint(1, 2)):
        dep_id = f"d{d}"
        run = {p: releases[p][0] for p in pkgs}
        deployments[dep_id] = Deployment(dep_id, "t", 3, tuple(range(7)), run)
        for a in advisories.values():
            if in_ranges(run[a.package], a.ranges):
                exposures.append(Exposure(dep_id, a.advisory_id, a.package, 0,
                                          fix_by_for(a.severity, 0)))
    return Snapshot(day, deployments, releases, advisories, exposures, frozenset(yanked),
                    requires)


class BruteForceTests(unittest.TestCase):
    def test_exact_on_small_worlds(self):
        rng = random.Random(77)
        checked = found = 0
        for n in range(500):
            day = rng.randint(0, 30)
            snap = small_world(rng, day)
            # a random part of a plan already taken (rule 3 not needed for it here: find must
            # respect whatever the plan holds)
            proposed = []
            for d in snap.deployments.values():
                for p, v in d.packages.items():
                    newer = [w for w in snap.releases[p] if w > v and (p, w) not in snap.yanked]
                    if newer and rng.random() < 0.2:
                        proposed.append((d.deployment_id, p, rng.choice(newer)))
            pairs = sorted({(e.deployment_id, e.package) for e in snap.exposures})
            for dep_id, pkg in pairs:
                for slots_left in (0, 1, 2, 5):
                    s = SetSearch(snap, day)
                    for x in proposed:
                        s.add(*x)
                    fixed = s.plan.get(dep_id, {})
                    want = brute(snap, day, dep_id, pkg, fixed, s.shared, slots_left)
                    for fewest in ("slots", "upgrades"):
                        got = s.find(dep_id, pkg, slots_left=slots_left, fewest=fewest)
                        checked += 1
                        if want is None:
                            self.assertIsNone(got, (n, dep_id, pkg, slots_left, fewest))
                            self.assertEqual(s.status, "none")
                            continue
                        found += 1
                        self.assertIsNotNone(got, (n, dep_id, pkg, slots_left, fewest, want))
                        self.assertEqual(s.status, "found")
                        dep = snap.deployments[dep_id]
                        self.assertTrue(all(v > dep.packages[p] and (p, v) not in snap.yanked
                                            and p not in fixed for p, v in got.items()))
                        after = dict(dep.packages)
                        after.update(fixed)
                        after.update(got)
                        self.assertTrue(requirements_ok(after, set(fixed) | set(got),
                                                        snap.requires))
                        slots = sum(1 for p, v in got.items()
                                    if p[0] == "plain" or (p, v) not in s.shared)
                        self.assertLessEqual(slots, slots_left)
                        if fewest == "slots":
                            self.assertEqual(slots, want[0], (n, dep_id, pkg, got))
                        else:
                            self.assertEqual(len(got), want[1], (n, dep_id, pkg, got))
        self.assertGreater(checked, 5000)
        self.assertGreater(found, 500)

    def test_exact_on_wider_worlds(self):
        """Longer chains and cycles: existence, fewest slots and fewest upgrades against
        enumeration, with part of a plan in place (so some versions are slot-free)."""
        rng = random.Random(4242)
        checked = long_sets = 0
        for n in range(150):
            snap = wider_world(rng, 3)
            s = SetSearch(snap, 3)
            for d in snap.deployments.values():
                if rng.random() < 0.5:
                    p = rng.choice(sorted(d.packages))
                    newer = [w for w in snap.releases[p] if w > d.packages[p]
                             and (p, w) not in snap.yanked]
                    if newer:
                        s.add(d.deployment_id, p, rng.choice(newer))
            for dep_id, pkg in sorted({(e.deployment_id, e.package) for e in snap.exposures}):
                fixed = s.plan.get(dep_id, {})
                every = brute_all(snap, 3, dep_id, pkg, fixed, s.shared)
                for slots_left in (1, 3, 6):
                    fits = [x for x in every if x[0] <= slots_left]
                    for fewest, idx in (("slots", 0), ("upgrades", 1)):
                        got = s.find(dep_id, pkg, slots_left=slots_left, fewest=fewest)
                        checked += 1
                        self.assertTrue(s.complete)
                        if not fits:
                            self.assertIsNone(got, (n, dep_id, pkg, slots_left, fewest))
                            continue
                        self.assertIsNotNone(got, (n, dep_id, pkg, slots_left, fewest))
                        cost = (sum(1 for p, v in got.items()
                                    if p[0] == "plain" or (p, v) not in s.shared), len(got))
                        self.assertLessEqual(cost[0], slots_left)
                        self.assertIn(cost, every)  # a set rule 3 allows, closing pkg
                        self.assertEqual(cost[idx], min(x[idx] for x in fits),
                                         (n, dep_id, pkg, slots_left, fewest, got))
                        long_sets += len(got) >= 4
        print(f"\n[sets] wider worlds: {checked} finds checked, {long_sets} sets of 4+", end="")
        self.assertGreater(long_sets, 50)

    def test_spec_example(self):
        W = lambda t: parse_version("wren", t)  # noqa: E731
        L, A, K = ("wren", "libz"), ("wren", "api"), ("wren", "worker")
        below = ((None, W("1.1.0")),)
        releases = {L: [W("1.0.0"), W("1.1.0"), W("2.0.0")], A: [W("1.0.0"), W("2.0.0")],
                    K: [W("1.0.0"), W("2.0.0")]}
        requires = {(A, W("1.0.0")): ((L, below),), (K, W("1.0.0")): ((L, below),),
                    (A, W("2.0.0")): ((L, ((W("1.1.0"), None),)),),
                    (K, W("2.0.0")): ((L, ((W("1.1.0"), W("2.0.0")),)),)}
        adv = {"A1": Advisory("A1", L, below, 80, 0, 0, None)}
        dep = Deployment("d1", "t", 3, (0,), {L: W("1.0.0"), A: W("1.0.0"), K: W("1.0.0")})
        snap = Snapshot(7, {"d1": dep}, releases, adv, [Exposure("d1", "A1", L, 0, 30)],
                        frozenset(), requires)
        got = find_set(snap, 7, "d1", L, slots_left=3)
        self.assertEqual({p: v.text for p, v in got.items()},
                         {L: "1.1.0", A: "2.0.0", K: "2.0.0"})
        self.assertIsNone(find_set(snap, 7, "d1", L, slots_left=2))
        s = SetSearch(snap, 8)  # day 8 is outside the windows
        self.assertIsNone(s.find("d1", L, slots_left=3))
        self.assertEqual(s.status, "none")
        s = SetSearch(snap, 7)
        s.add("d1", L, W("1.1.0"))  # already in the plan
        self.assertIsNone(s.find("d1", L, slots_left=3))
        self.assertEqual(s.status, "none")
        # fewest upgrades: the same three
        got = find_set(snap, 7, "d1", L, slots_left=3, fewest="upgrades")
        self.assertEqual(len(got), 3)


def P(t):
    return parse_version("plain", t)


def trap_world(k, B, secret=None, n_deps=300):
    """In-process copy of the Verifier's trap_world: t00..t{k-1} run 1.0.0; t_j 2.0.i requires
    t_{j+1} in [2.0.(2i mod B), +2); at the leaf only 2.0.<secret> is usable (odd leaves
    yanked, other even leaves require ghost >= 9.0.0, never released); r00 1.0.0 requires
    t00 < 2.0.0 and r00 2.0.i requires t00 in [2.0.i, 2.0.(i+1)). The advisory on t00 closes
    only with all k + 1 packages moved together."""
    rnd = random.Random(k * 1000 + B)
    s = secret if secret is not None else 2 * rnd.randrange(B // 2)
    t = [("plain", f"t{j:02d}") for j in range(k)]
    R, G = ("plain", "r00"), ("plain", "ghost")
    v = lambda i: P(f"2.0.{i}")  # noqa: E731
    releases = {G: [P("1.0.0")], R: [P("1.0.0")] + [v(i) for i in range(B)]}
    requires = {(R, P("1.0.0")): ((t[0], ((None, P("2.0.0")),)),)}
    for i in range(B):
        requires[(R, v(i))] = ((t[0], ((v(i), v(i + 1) if i + 1 < B else None),)),)
    yanked = set()
    for j, p in enumerate(t):
        releases[p] = [P("1.0.0")] + [v(i) for i in range(B)]
        for i in range(B):
            if j + 1 < k:
                a = (2 * i) % B
                requires[(p, v(i))] = ((t[j + 1], ((v(a), v(a + 2) if a + 2 < B else None),)),)
            elif i % 2:
                if i != s:
                    yanked.add((p, v(i)))
            elif i != s:
                requires[(p, v(i))] = ((G, ((P("9.0.0"), None),)),)
    run = {p: P("1.0.0") for p in t + [R, G]}
    adv = {"TRAP": Advisory("TRAP", t[0], ((None, P("2.0.0")),), 90, 9, 2, None)}
    deps, exps = {}, []
    for d in range(n_deps):
        dep_id = f"dep-{d:03d}"
        deps[dep_id] = Deployment(dep_id, f"team-{d % 20:02d}", rnd.randint(1, 5),
                                  tuple(range(7)), dict(run))
        exps.append(Exposure(dep_id, "TRAP", t[0], 2, fix_by_for(90, 2)))
    return Snapshot(3, deps, releases, adv, exps, frozenset(yanked), requires), t


def chain_world(eco, n_pk, per, cycle=False, n_deps=300):
    """In-process copy of the Verifier's chain_world: c00..cNN in lockstep, c_i at j requires
    c_{i+1} (and up to 10 later ones; with cycle, c_{last} requires c00) in [v_j, v_{j+1});
    600 advisories, two thirds on the last package; closing needs the chain moved together."""
    rnd = random.Random(7)
    pk = [(eco, f"c{i:02d}") for i in range(n_pk)]

    def vt(j):
        return parse_version(eco, {"plain": f"1.{j}.0", "wren": f"1.{j}.0", "heron": f"1.{j}",
                                   "crane": f"1.{j}-1"}[eco])
    vs = [vt(j) for j in range(per)]
    releases = {p: list(vs) for p in pk}
    requires = {}
    for i, p in enumerate(pk):
        nxt = [(i + 1) % n_pk] if (cycle or i + 1 < n_pk) else []
        nxt += [x for x in range(i + 2, min(n_pk, i + 11)) if len(nxt) < 10]
        for j in range(per):
            rng_ = ((vs[j], vs[j + 1] if j + 1 < per else None),)
            requires[(p, vs[j])] = tuple((pk[x], rng_) for x in nxt[:10])
    deps = {}
    for d in range(n_deps):
        dep_id = f"dep-{d:03d}"
        start = rnd.randrange(per // 3)
        deps[dep_id] = Deployment(dep_id, f"team-{d % 20:02d}", rnd.randint(1, 5),
                                  tuple(range(7)), {p: vs[start] for p in pk})
    advisories = {}
    for a in range(600):
        p = pk[-1] if a % 3 else pk[rnd.randrange(n_pk)]
        cuts = sorted(rnd.sample(range(per), 20))
        rng_ = tuple((vs[cuts[2 * j]] if j else None, vs[cuts[2 * j + 1]]) for j in range(10))
        sev = rnd.randint(0, 100)
        advisories[f"ADV-{a:03d}"] = Advisory(f"ADV-{a:03d}", p, rng_, sev, 5, 2, None)
    exps = []
    for dep_id, d in deps.items():
        for a in advisories.values():
            if in_ranges(d.packages[a.package], a.ranges):
                exps.append(Exposure(dep_id, a.advisory_id, a.package, 2,
                                     fix_by_for(a.severity, 2)))
    return Snapshot(3, deps, releases, advisories, exps, frozenset(), requires), pk


def fill_all(snap, day, slots, budget_s):
    """Guard-like use: for every open pair, add the cheapest set that fits the slots left,
    until a pass adds nothing. Returns (slots used, sets added, finds, seconds, timeouts)."""
    s = SetSearch(snap, day)
    used = sets = finds = timeouts = 0
    deadline = time.perf_counter() + budget_s
    t0 = time.perf_counter()
    pairs = sorted({(e.deployment_id, e.package) for e in snap.exposures})
    added = True
    while added:
        added = False
        for dep_id, pkg in pairs:
            if pkg in s.plan.get(dep_id, {}):
                continue
            ups = s.find(dep_id, pkg, slots_left=slots - used, deadline=deadline)
            finds += 1
            if s.status == "timeout":
                timeouts += 1
            if ups:
                used += sum(1 for p, v in ups.items() if p[0] == "plain" or (p, v) not in s.shared)
                for p, v in ups.items():
                    s.add(dep_id, p, v)
                sets += 1
                added = True
    return used, sets, finds, time.perf_counter() - t0, timeouts


class TimingTests(unittest.TestCase):
    def report(self, name, snap, k, slots_seq):
        for slots in slots_seq:
            t0 = time.perf_counter()
            got = find_set(snap, snap.day, "dep-000", k, slots_left=slots,
                           deadline=time.perf_counter() + 0.5)
            one = time.perf_counter() - t0
            print(f"\n[sets] {name}, slots {slots}: one find {one * 1000:.0f} ms -> "
                  f"{'%d upgrades' % len(got) if got else 'none'}", end="")
            self.assertLess(one, 0.3)
            yield slots, got

    def test_traps(self):
        for k, B, secret in ((6, 16, None), (12, 64, None), (20, 64, 62), (28, 64, None),
                             (28, 100, 0)):
            snap, t = trap_world(k, B, secret)
            res = dict(self.report(f"trap {k}x{B}", snap, t[0], (k, k + 1)))
            self.assertIsNone(res[k])                       # k slots: the set needs k + 1
            self.assertEqual(len(res[k + 1]), k + 1)       # all of t00..t{k-1} and r00

    def test_chains(self):
        for eco, n_pk, per, cycle in (("heron", 30, 100, False), ("plain", 30, 100, False),
                                      ("wren", 30, 100, True), ("crane", 10, 300, False)):
            snap, pk = chain_world(eco, n_pk, per, cycle)
            res = dict(self.report(f"chain {eco} {n_pk}x{per}{' cycle' if cycle else ''}",
                                   snap, pk[-1], (n_pk - 1, n_pk)))
            self.assertIsNone(res[n_pk - 1])
            self.assertEqual(len(res[n_pk]), n_pk)

    def test_deadline(self):
        snap, pk = chain_world("crane", 10, 300)
        s = SetSearch(snap, snap.day)
        self.assertIsNone(s.find("dep-000", pk[-1], slots_left=10,
                                 deadline=time.perf_counter() - 1))
        self.assertEqual((s.status, s.complete), ("timeout", False))
        t0 = time.perf_counter()
        s.find("dep-001", pk[-1], slots_left=10, deadline=t0 + 0.02)
        el = time.perf_counter() - t0
        print(f"\n[sets] crane find with a 20 ms deadline: {el * 1000:.0f} ms, {s.status}", end="")
        self.assertLess(el, 0.08)

    def test_fill_whole_fleet(self):
        """Every deployment, sets added one after another (shared versions cost nothing)."""
        for name, (snap, _x), slots in (("trap 28x64", trap_world(28, 64), 1000),
                                        ("chain heron 30x100", chain_world("heron", 30, 100), 1000),
                                        ("cycle wren 30x100", chain_world("wren", 30, 100, True), 40)):
            used, sets, finds, el, timeouts = fill_all(snap, snap.day, slots, 0.6)
            print(f"\n[sets] fill {name}, slots {slots}: {sets} sets, {used} slots, {finds} finds,"
                  f" {timeouts} timeouts, {el * 1000:.0f} ms", end="")
            self.assertTrue(sets > 0)


if __name__ == "__main__":
    unittest.main()
