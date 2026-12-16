"""The stage-2 concentrated shape, after Builder B's description of the Verifier's check:
300 deployments on one package with 3000 releases, 600 advisories of 10 ranges each, about
100k open exposures."""
import random

from app import domain
from app.domain import Advisory, Deployment, Exposure, Snapshot, fix_by_for


def concentrated(eco="plain", n_deps=300, n_rel=3000, n_adv=600, seed=1):
    rnd = random.Random(seed)
    tx = {"heron": lambda j: f"1.{j}", "crane": lambda j: f"1.{j}-1"}.get(eco, lambda j: f"1.{j}.0")
    vs = [domain.parse_version(eco, tx(j)) for j in range(n_rel)]
    p = (eco, "solo")
    advs = {}
    for n in range(n_adv):
        cuts = sorted(rnd.sample(range(1, n_rel), 19))
        r = [(None, vs[cuts[0]])]
        for a in range(1, 19, 2):
            r.append((vs[cuts[a]], vs[cuts[a + 1]]))
        advs[f"A{n}"] = Advisory(f"A{n}", p, tuple(r), rnd.choice([30, 50, 75, 95]),
                                 rnd.randint(0, 1000), 0, None)
    deps = {f"d{n:03d}": Deployment(f"d{n:03d}", "t", rnd.randint(1, 5), tuple(range(7)),
                                    {p: vs[rnd.randrange(400)]}) for n in range(n_deps)}
    exps = [Exposure(d, aid, p, 0, fix_by_for(a.severity, 0))
            for d in sorted(deps) for aid, a in sorted(advs.items())
            if domain.in_ranges(deps[d].packages[p], a.ranges)]
    return Snapshot(0, deps, {p: vs}, advs, exps, frozenset(), {})
