"""Review a stage-3 planner file: timing on in-limit adversarial worlds, rules 3 and 4 by brute
force on small worlds (planner alone and planner + guard), and the tight-chain rule-4 witness.

Run from stage-3/:  python3.12 tests/review_planner.py <planner file, e.g. app/planner.py>
Needs tests/test_planner_s3.py and tests/test_planner.py (the world builders).
"""
import importlib.util
import random
import sys
import time

sys.path.insert(0, ".")
from app.domain import in_ranges, requirements_ok
from app.planning import enforce
from tests.test_planner_s3 import (chain_world, check_rule3, dense_world, rule4_witness,
                                   slot_cost, small_world)
from tests.test_planner import largest_snapshot

spec = importlib.util.spec_from_file_location("cand", sys.argv[1])
cand = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cand)


class T:
    def assertLessEqual(s, a, b): assert a <= b, (a, b)
    def assertTrue(s, a, m=None): assert a, m
    def assertIn(s, a, b): assert a in b
    def assertNotIn(s, a, b): assert a not in b
    def assertGreater(s, a, b): assert a > b


def key(ups):
    return sorted((d, p, v.text) for d, p, v in ups)


# 1. Rules 3 and 4 on small random worlds (every set of upgrades per deployment enumerated).
rng = random.Random(20261216)
r3 = r4 = r4g = n = 0
first = []
for w in range(700):
    day = rng.randint(0, 30)
    snap = small_world(rng, day)
    for slots in (0, 1, 2, 3, 6):
        n += 1
        ups = cand.plan(snap, day, slots)
        try:
            check_rule3(T(), snap, day, slots, ups)
        except AssertionError:
            r3 += 1
        if rule4_witness(snap, day, slots, ups) is not None:
            r4 += 1
            if len(first) < 2:
                first.append((w, slots, rule4_witness(snap, day, slots, ups)))
        g = enforce(snap, day, slots, list(ups))
        if rule4_witness(snap, day, slots, g) is not None:
            r4g += 1
print(f"small worlds ({n} plans): rule 3 broken {r3}, rule 4 broken by the planner alone {r4}, "
      f"after the guard {r4g}")
for w, slots, wit in first:
    print(f"  e.g. world {w} (seed 20261216), slots {slots}: missed set {wit}")

# 2. Tight chain: all 30 packages must move together; 30 slots suffice.
snap = chain_world(True)
dep = snap.deployments["d000"]
pk = sorted(dep.packages)
target = {p: snap.releases[p][8] for p in pk}  # every link to 1.8 closes the advisory
after = dict(dep.packages)
after.update(target)
assert requirements_ok(after, set(target), snap.requires)
for slots in (30, 1000):
    t = time.perf_counter()
    ups = cand.plan(snap, snap.day, slots)
    el = time.perf_counter() - t
    g = enforce(snap, snap.day, slots, list(ups))
    print(f"tight chain, slots {slots}: planner {len(ups)} upgrades / {slot_cost(ups)} slots in "
          f"{el * 1000:.0f} ms; after guard {slot_cost(g)} slots. A 30-upgrade set exists for "
          f"d000 (all links to 1.8), so a plan with 0 slots breaks rule 4.")

# 3. Timing on in-limit worlds (300 deployments, <= 100 packages, 30 per deployment,
#    3,000 releases, 600 advisories, 10 requirements per release).
for name, s in (("largest (stage 2, no requirements)", largest_snapshot()),
                ("dense, wide ranges, 300 deps", dense_world("wide")),
                ("dense, random ranges, 300 deps", dense_world("random")),
                ("dense, wide ranges, 60 deps", dense_world("wide", n_deps=60)),
                ("dense, random ranges, 60 deps", dense_world("random", n_deps=60)),
                ("tight chains of 30", chain_world(True)),
                ("loose chains of 30", chain_world(False))):
    for slots in (10, 1000):
        t = time.perf_counter()
        ups = cand.plan(s, s.day, slots)
        el = time.perf_counter() - t
        t = time.perf_counter()
        g = enforce(s, s.day, slots, list(ups))
        eg = time.perf_counter() - t
        print(f"{name}, slots {slots}: plan {el * 1000:.0f} ms + guard {eg * 1000:.0f} ms, "
              f"{slot_cost(ups)} slots, guard {'keeps' if key(g) == key(ups) else 'changes it'}")
