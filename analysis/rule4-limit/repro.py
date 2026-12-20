"""Owner analysis after the run (not agent code). Reproduces the known limit: on the lockstep chain fixture
(copied from stage-3/tests/test_sets.py) the final stage-4 planner stops on its time budget with 120 of 300
slots used, so planning rule 4 is not met. Run: python3 -I repro.py <path to result repo>/stage-4"""
import sys, time
sys.path.insert(0, sys.argv[1])
import random
from app.domain import (Advisory, Deployment, Exposure, Snapshot, fix_by_for, in_ranges,
                        in_windows, is_frozen, parse_version, requirements_ok)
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
from app import planning
for eco in ("plain", "wren", "heron", "crane"):
    snap, pk = chain_world(eco, 30, 100)
    t = time.perf_counter()
    ups = planning.make_plan(snap, 1, 300)
    used = len({(p, v) if p[0] != "plain" else (d, p) for d, p, v in ups})
    print(eco, "slots used", used, "of 300", round(time.perf_counter() - t, 2), "s", flush=True)
