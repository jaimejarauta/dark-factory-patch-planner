"""A requirement trap (after the Verifier's description of S3-08's defect): packages
t00..t{k-1} and r00 all run 1.0.0; t_j 2.0.i requires t_{j+1} in [2.0.(2i mod B), +2), so each
level offers two choices; at the bottom only one release is usable (odd ones are yanked, the
other even ones require `ghost`, which nobody runs). r00 1.0.0 requires t00 below 2.0.0 and
r00 2.0.i requires t00 in [2.0.i, 2.0.(i+1)). An advisory covers t00 below 2.0.0, so it closes
only when all k+1 packages move together.
"""
from __future__ import annotations

from app import domain
from app.domain import Advisory, Deployment, Exposure, Snapshot, fix_by_for


def trap(k=6, B=16, n_deps=300, usable=6, eco="plain"):
    P = lambda t: domain.parse_version(eco, t)
    one = P("1.0.0")
    v2 = [P(f"2.0.{i}") for i in range(B)]
    ts = [(eco, f"t{j:02d}") for j in range(k)]
    r, ghost = (eco, "r00"), (eco, "ghost")
    releases = {p: [one] + v2 for p in ts + [r]}
    requires, yanked = {}, set()
    for j, p in enumerate(ts):
        for i in range(B):
            if j + 1 < k:
                lo = (2 * i) % B
                hi = lo + 2
                requires[(p, v2[i])] = ((ts[j + 1], ((v2[lo], v2[hi] if hi < B else None),)),)
            elif i % 2:
                yanked.add((p, v2[i]))
            elif i != usable:
                requires[(p, v2[i])] = ((ghost, ((P("9.0.0"), None),)),)
    requires[(r, one)] = ((ts[0], ((None, v2[0]),)),)
    for i in range(B):
        requires[(r, v2[i])] = ((ts[0], ((v2[i], v2[i + 1] if i + 1 < B else None),)),)
    adv = Advisory("A1", ts[0], ((None, v2[0]),), 90, 500, 0, None)
    deps = {f"d{n:03d}": Deployment(f"d{n:03d}", "t", 3, tuple(range(7)),
                                    {p: one for p in ts + [r]}) for n in range(n_deps)}
    exps = [Exposure(d, "A1", ts[0], 0, 7) for d in sorted(deps)]
    return Snapshot(0, deps, releases, {"A1": adv}, exps, frozenset(yanked), requires)


def graph_world(eco="plain", n_pkgs=30, n_rel=100, fan=10, wrap=True, n_deps=300, n_adv=600,
                seed=3):
    """A requirement graph (after the Verifier's description of S3-08's second defect):
    release j of package c_i requires the next `fan` packages (wrapping round when `wrap`)
    at exactly release j, so a deployment closes anything only by moving every package to
    one common release together. Every deployment runs every package at release 0; 600
    advisories with 10 ranges each cover release 0 and scattered later ones."""
    import random
    rnd = random.Random(seed)
    if eco in ("heron", "crane"):
        texts = [f"1.{j}" for j in range(n_rel)]
    else:
        texts = [f"1.{j}.0" for j in range(n_rel)]
    P = lambda t: domain.parse_version(eco, t)
    vs = [P(t) for t in texts]
    pk = [(eco, f"c{i:02d}") for i in range(n_pkgs)]
    releases = {p: list(vs) for p in pk}
    requires = {}
    for i, p in enumerate(pk):
        for j in range(n_rel):
            reqs = []
            for k in range(1, fan + 1):
                t = i + k
                if t >= n_pkgs:
                    if not wrap:
                        break
                    t %= n_pkgs
                if t == i:
                    continue
                hi = vs[j + 1] if j + 1 < n_rel else None
                reqs.append((pk[t], ((vs[j], hi),)))
            if reqs:
                requires[(p, vs[j])] = tuple(reqs)
    advs = {}
    for n in range(n_adv):
        p = pk[n % n_pkgs]
        cuts = sorted(rnd.sample(range(1, n_rel), 19))
        ranges = [(None, vs[cuts[0]])]
        for a in range(1, 19, 2):
            ranges.append((vs[cuts[a]], vs[cuts[a + 1]]))
        advs[f"A{n:03d}"] = Advisory(f"A{n:03d}", p, tuple(ranges), rnd.choice([30, 50, 75, 95]),
                                     rnd.randint(0, 1000), 0, None)
    deps = {f"d{n:03d}": Deployment(f"d{n:03d}", "t", rnd.randint(1, 5), tuple(range(7)),
                                    {p: vs[0] for p in pk}) for n in range(n_deps)}
    exps = [Exposure(d, aid, a.package, 0, fix_by_for(a.severity, 0))
            for d in sorted(deps) for aid, a in sorted(advs.items())]
    return Snapshot(0, deps, releases, advs, exps, frozenset(), requires)


def concentrated_world(eco="plain", n_deps=3000, n_adv=30, n_rel=60, seed=5):
    """The stage-2 concentrated shape (after the Verifier's description): about 90k open
    exposures on one package, no requirements; advisories fixed at scattered releases."""
    import random
    rnd = random.Random(seed)
    texts = [f"1.{j}" for j in range(n_rel)] if eco in ("heron", "crane") \
        else [f"1.{j}.0" for j in range(n_rel)]
    vs = [domain.parse_version(eco, t) for t in texts]
    p = (eco, "solo")
    advs = {}
    for n in range(n_adv):
        fix = rnd.randrange(5, n_rel)
        advs[f"A{n:03d}"] = Advisory(f"A{n:03d}", p, ((None, vs[fix]),),
                                     rnd.choice([30, 50, 75, 95]), rnd.randint(0, 1000), 0, None)
    deps = {f"d{n:04d}": Deployment(f"d{n:04d}", f"t{n % 7}", rnd.randint(1, 5), tuple(range(7)),
                                    {p: vs[rnd.randrange(3)]}) for n in range(n_deps)}
    exps = [Exposure(d, aid, p, 0, fix_by_for(a.severity, 0))
            for d in sorted(deps) for aid, a in sorted(advs.items())]
    return Snapshot(0, deps, releases={p: vs}, advisories=advs, exposures=exps,
                    yanked=frozenset(), requires={})
