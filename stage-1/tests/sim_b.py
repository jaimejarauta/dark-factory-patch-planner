"""A small quarter simulator written from the stage 1 spec text, used by the planner tests.

It is not the official world: fleet shapes and feed behaviour here are our own guesses, and
it underestimated the planner's real gain badly (2-4% here, about 50% on the Evaluator's
real-generator quarters), so planner choices were decided by the Evaluator's scores.
Each simulated day: the feed publishes releases and advisories and flags exploits, some
teams deploy on their own, ops asks for a plan, teams carry out its upgrades, and the day's
loss is the sum of the weights of the exposures that hold afterwards (spec section 11).

Run from stage-1/:  python -m tests.sim_b [seeds]
"""
from __future__ import annotations

import random
import sys
import time

from app.domain import (
    Advisory, Deployment, Exposure, Snapshot, fix_by_for, in_ranges, weight,
)


# ---------------------------------------------------------------- section 14 policy

def baseline_plan(snapshot: Snapshot, day: int, slots: int):
    """The starting policy of spec section 14, written as literally as possible."""
    items = []
    for e in snapshot.exposures:
        dep = snapshot.deployments[e.deployment_id]
        if day % 7 not in dep.windows:
            continue
        cur = dep.packages.get(e.package)
        if cur is None:
            continue
        a = snapshot.advisories[e.advisory_id]
        target = None
        for v in snapshot.releases.get(e.package, ()):
            if v > cur and not in_ranges(v, a.ranges):
                target = v
                break
        if target is None:
            continue
        w = weight(e, a, dep.criticality, day)
        items.append((-w, e.deployment_id, e.advisory_id, e.package, target))
    items.sort()
    out, used = [], set()
    for _, dep_id, _, pkg, target in items:
        if len(out) >= slots:
            break
        if (dep_id, pkg) in used:
            continue
        used.add((dep_id, pkg))
        out.append((dep_id, pkg, target))
    return out


# ---------------------------------------------------------------- world

def _version_chain(rng: random.Random, n: int):
    major, minor, patch = rng.randint(0, 3), rng.randint(0, 9), 0
    out = []
    for _ in range(n):
        r = rng.random()
        if r < 0.6:
            patch += 1
        elif r < 0.92:
            minor, patch = minor + 1, 0
        else:
            major, minor, patch = major + 1, 0, 0
        out.append((major, minor, patch))
    return out


def make_world(seed: int, n_deps=300, n_pkgs=100, n_adv=300, days=91, pkgs_per_dep=(10, 30),
               self_deploy_rate=0.004, open_top=0.5, exploit_scale=0.3, exploit_delay=None):
    """exploit_scale: an advisory is exploited with probability exploit_scale * likelihood /
    1000. exploit_delay: None for a uniform day up to the end, else the mean of an
    exponential delay after publication."""
    rng = random.Random(seed)
    pkgs = [f"p{i:03d}" for i in range(n_pkgs)]
    chains, release_day = {}, {}
    for p in pkgs:
        chain = _version_chain(rng, rng.randint(8, 30))
        chains[p] = chain
        n0 = rng.randint(3, max(3, len(chain) * 2 // 3))
        for i, v in enumerate(chain):
            release_day[(p, v)] = 0 if i < n0 else rng.randint(1, days - 1)
        # keep release days increasing along the chain
        ds = sorted(release_day[(p, v)] for v in chain)
        for v, d in zip(chain, ds):
            release_day[(p, v)] = d

    advisories = []
    for i in range(n_adv):
        p = rng.choice(pkgs)
        chain = chains[p]
        pub = rng.randint(0, days - 1)
        ranges = []
        for _ in range(1 if rng.random() < 0.8 else 2):
            lo = rng.randrange(len(chain))
            hi = rng.randrange(lo + 1, len(chain) + 1)
            if hi == len(chain) and rng.random() > open_top and lo + 1 < len(chain):
                hi = rng.randrange(lo + 1, len(chain))
            intro = None if rng.random() < 0.2 else chain[lo]
            fixed = None if (hi == len(chain) or rng.random() < 0.05) else chain[hi]
            ranges.append((intro, fixed))
        sev = min(100, int(rng.betavariate(2, 2) * 101))
        lik = rng.randint(0, 1000)
        exploited = None
        if rng.random() < lik / 1000 * exploit_scale:
            if exploit_delay is None:
                exploited = rng.randint(pub, days)
            else:
                exploited = pub + int(rng.expovariate(1 / exploit_delay))
        advisories.append(Advisory(f"A{i:04d}", p, tuple(ranges), sev, lik, pub, exploited))

    deps = []
    for i in range(n_deps):
        k = rng.randint(1, 3)
        windows = tuple(sorted(rng.sample(range(7), k)))
        chosen = rng.sample(pkgs, rng.randint(*pkgs_per_dep))
        running = {}
        for p in chosen:
            avail = [v for v in chains[p] if release_day[(p, v)] == 0]
            running[p] = avail[min(len(avail) - 1, int(rng.random() ** 1.5 * len(avail)))]
        deps.append((f"d{i:03d}", f"t{i % 20:02d}", rng.randint(1, 5), windows, running))
    return dict(seed=seed, pkgs=pkgs, chains=chains, release_day=release_day,
                advisories=advisories, deps=deps, days=days, self_deploy_rate=self_deploy_rate)


# ---------------------------------------------------------------- simulation

def simulate(world, planner, slots, check=None):
    rng = random.Random(world["seed"] * 7919 + 1)
    days = world["days"]
    running = {d[0]: dict(d[4]) for d in world["deps"]}
    meta = {d[0]: d for d in world["deps"]}
    releases: dict[str, list] = {}
    pub_by_day: dict[int, list] = {}
    for a in world["advisories"]:
        pub_by_day.setdefault(a.published_day, []).append(a)
    rel_by_day: dict[int, list] = {}
    for (p, v), d in world["release_day"].items():
        rel_by_day.setdefault(d, []).append((p, v))
    adv_now: dict[str, Advisory] = {}
    adv_by_pkg: dict[str, list] = {}
    exposures: dict[tuple[str, str], Exposure] = {}

    def refresh(dep_id, pkg, day):
        v = running[dep_id].get(pkg)
        for a in adv_by_pkg.get(pkg, ()):
            key = (dep_id, a.advisory_id)
            holds = v is not None and in_ranges(v, a.ranges)
            if holds and key not in exposures:
                exposures[key] = Exposure(dep_id, a.advisory_id, pkg, day, fix_by_for(a.severity, day))
            elif not holds and key in exposures:
                del exposures[key]

    deps_by_pkg: dict[str, list] = {}
    for dep_id, r in running.items():
        for p in r:
            deps_by_pkg.setdefault(p, []).append(dep_id)

    loss, plan_time = 0, 0.0
    for day in range(days):
        for p, v in rel_by_day.get(day, ()):
            releases.setdefault(p, []).append(v)
            releases[p].sort()
        for a in pub_by_day.get(day, ()):
            visible = Advisory(a.advisory_id, a.package, a.ranges, a.severity, a.likelihood,
                               a.published_day, None)
            adv_now[a.advisory_id] = visible
            adv_by_pkg.setdefault(a.package, []).append(visible)
            for dep_id in deps_by_pkg.get(a.package, ()):
                refresh(dep_id, a.package, day)
        for a in world["advisories"]:
            if a.exploited_day == day and a.advisory_id in adv_now:
                old = adv_now[a.advisory_id]
                new = Advisory(old.advisory_id, old.package, old.ranges, old.severity,
                               old.likelihood, old.published_day, day)
                adv_now[a.advisory_id] = new
                lst = adv_by_pkg[a.package]
                lst[lst.index(old)] = new
        # teams that deploy on their own
        for dep_id, r in running.items():
            if r and rng.random() < world["self_deploy_rate"] * len(r):
                p = rng.choice(sorted(r))
                if releases.get(p):
                    r[p] = releases[p][-1]
                    refresh(dep_id, p, day)
        deployments = {
            dep_id: Deployment(dep_id, meta[dep_id][1], meta[dep_id][2], meta[dep_id][3],
                               dict(running[dep_id]))
            for dep_id in running
        }
        snap = Snapshot(day, deployments, {p: list(vs) for p, vs in releases.items()},
                        dict(adv_now), sorted(exposures.values(),
                                              key=lambda e: (e.deployment_id, e.advisory_id)))
        t0 = time.perf_counter()
        upgrades = planner(snap, day, slots)
        plan_time = max(plan_time, time.perf_counter() - t0)
        if check is not None:
            check(snap, day, slots, upgrades)
        for dep_id, p, v in upgrades:
            running[dep_id][p] = v
            refresh(dep_id, p, day)
        for e in exposures.values():
            dep = deployments[e.deployment_id]
            loss += weight(e, adv_now[e.advisory_id], dep.criticality, day)
    return loss, plan_time


def main(argv):
    from app.planner import plan as plan_b
    seeds = [int(s) for s in argv] or [1, 2, 3]
    for slots in (5, 20, 60, 200):
        tb = tp = 0
        worst = 0.0
        for seed in seeds:
            w = make_world(seed)
            lb, _ = simulate(w, baseline_plan, slots)
            lp, t = simulate(w, plan_b, slots)
            tb += lb
            tp += lp
            worst = max(worst, t)
        print(f"slots={slots:4d} baseline={tb:>12d} planner={tp:>12d} "
              f"ratio={tp / tb:.4f} max_plan_ms={worst * 1000:.0f}")


if __name__ == "__main__":
    main(sys.argv[1:])
