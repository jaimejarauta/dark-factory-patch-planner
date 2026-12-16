"""Quarter-loss simulator for the stage 3 planner bake-off (Builder A's own world model).

    python3.12 -m tests.sim_a [seeds] [first seed]   # starting policy vs planner vs planner_a

The world is a guess at the spec's: packages in all four ecosystems, releases arriving over
time, advisories naming ranges (often fixed in a version released later), exploitation with a
chance that grows with likelihood, yanks of recent releases, freezes, and teams that carry out
the day's plan and sometimes deploy on their own. Stage 3: releases require other packages of
their ecosystem, newer releases usually recent versions of what they require, and some
releases pin what they require below a version (as in the spec's libz/api/worker example), so
some fixes need several upgrades of a deployment together. Loss is section 11's: the sum over days of
the weights of exposures still open after that day's plan. Every plan goes through the
service's guard (app.planning.enforce), as in the service.
"""
from __future__ import annotations

import os
import random
import sys
import time

from app import domain, planning
from app.domain import Advisory, Deployment, Exposure, Snapshot, parse_version

ECOS = ("plain", "wren", "heron", "crane")


def vtext(eco, i):
    return {"plain": f"1.{i}.0", "wren": f"1.{i}.0", "heron": f"1.{i}",
            "crane": f"1.{i}-1"}[eco]


def world(seed, deps=60, pkgs=20, per_dep=10, days=90, adv_per_day=2.0, slots=5,
          self_deploy=0.05, exploit_rate=0.03, yank_rate=0.02, freeze_rate=0.03,
          req_rate=float(os.environ.get("REQ_RATE", "0.4")),
          pin_rate=float(os.environ.get("PIN_RATE", "0.25"))):
    return dict(seed=seed, deps=deps, pkgs=pkgs, per_dep=per_dep, days=days,
                adv_per_day=adv_per_day, slots=slots, self_deploy=self_deploy,
                exploit_rate=exploit_rate, yank_rate=yank_rate, freeze_rate=freeze_rate,
                req_rate=req_rate, pin_rate=pin_rate)


def run(cfg, planner):
    rnd = random.Random(cfg["seed"])
    days = cfg["days"]
    pkgs = [(ECOS[i % 4], f"p{i:02d}") for i in range(cfg["pkgs"])]
    vers = {p: [parse_version(p[0], vtext(p[0], i)) for i in range(400)] for p in pkgs}
    nrel = {p: 5 for p in pkgs}
    yanked = set()
    requires = {}
    same = {p: [q for q in pkgs if q != p and q[0] == p[0]] for p in pkgs}

    def add_requires(p, i):
        """Requirements of release i of p: recent versions of one or two packages, or
        (pin_rate) a pin below the next minor of what is out now."""
        if rnd.random() >= cfg["req_rate"]:
            return
        reqs = []
        for q in rnd.sample(same[p], rnd.randint(1, 2)):
            n = nrel[q]
            if rnd.random() < cfg["pin_rate"]:
                rng_ = (None, vers[q][n + rnd.randrange(2)])
            else:
                rng_ = (vers[q][max(0, n - 1 - rnd.randrange(4))], None)
            reqs.append((q, (rng_,)))
        requires[(p, vers[p][i])] = tuple(reqs)

    for p in pkgs:
        for i in range(5):
            add_requires(p, i)
    deps = {}
    for i in range(cfg["deps"]):
        did = f"d{i:03d}"
        run_ = {p: vers[p][rnd.randrange(5)] for p in rnd.sample(pkgs, cfg["per_dep"])}
        deps[did] = Deployment(did, "t", rnd.randint(1, 5),
                               tuple(sorted(rnd.sample(range(7), rnd.choice((1, 1, 2, 3))))),
                               run_, ())
    advs = {}
    adv_by_pkg = {p: [] for p in pkgs}
    open_ = {}
    loss = 0
    plan_time = 0.0
    rng_plan = random.Random(cfg["seed"] + 1)

    def refresh(did, pkg, day):
        v = deps[did].packages.get(pkg)
        for aid in adv_by_pkg[pkg]:
            a = advs[aid]
            holds = v is not None and domain.in_ranges(v, a.ranges)
            key = (did, aid)
            if holds and key not in open_:
                open_[key] = Exposure(did, aid, pkg, day, domain.fix_by_for(a.severity, day))
            elif not holds and key in open_:
                del open_[key]

    n_adv = 0
    for day in range(days):
        for p in pkgs:
            if rnd.random() < 0.15:
                nrel[p] += 1
                add_requires(p, nrel[p] - 1)
            if rnd.random() < cfg["yank_rate"]:
                yanked.add((p, vers[p][nrel[p] - 1 - rnd.randrange(min(3, nrel[p]))]))
        k = int(cfg["adv_per_day"]) + (1 if rnd.random() < cfg["adv_per_day"] % 1 else 0)
        for _ in range(k):
            p = rnd.choice(pkgs)
            n = nrel[p]
            V = vers[p]
            intro_i = None if rnd.random() < 0.3 else rnd.randrange(n)
            lo = -1 if intro_i is None else intro_i
            r = rnd.random()
            if r < 0.6:
                fixed_i = n + rnd.randrange(3)
            elif r < 0.9 and lo + 1 < n:
                fixed_i = rnd.randrange(lo + 1, n)
            else:
                fixed_i = None
            if intro_i is not None and fixed_i is not None and fixed_i <= intro_i:
                fixed_i = None
            ranges = [(None if intro_i is None else V[intro_i],
                       None if fixed_i is None else V[fixed_i])]
            if rnd.random() < 0.2:  # a second range further up
                a2 = n + rnd.randrange(2, 6)
                ranges.append((V[a2], V[a2 + 1 + rnd.randrange(3)]))
                if ranges[0][1] is None or not ranges[0][1] <= ranges[1][0]:
                    ranges.pop()
            aid = f"A{n_adv:04d}"
            n_adv += 1
            advs[aid] = Advisory(aid, p, tuple(ranges), rnd.randint(0, 100),
                                 rnd.randint(0, 1000), day, None)
            adv_by_pkg[p].append(aid)
            for did, d in deps.items():
                if p in d.packages:
                    refresh(did, p, day)
        for aid, a in list(advs.items()):
            if a.exploited_day is None and rnd.random() < a.likelihood / 1000 * cfg["exploit_rate"]:
                advs[aid] = Advisory(a.advisory_id, a.package, a.ranges, a.severity,
                                     a.likelihood, a.published_day, day)
        for did in sorted(deps):
            if rnd.random() < cfg["freeze_rate"]:
                d = deps[did]
                f = day + rnd.randrange(3)
                deps[did] = Deployment(did, d.team_id, d.criticality, d.windows, d.packages,
                                       d.freezes + ((f, f + rnd.randrange(5)),))
        releases = {p: vers[p][:nrel[p]] for p in pkgs}
        snap = Snapshot(day, dict(deps), releases, dict(advs),
                        [open_[k] for k in sorted(open_)], frozenset(yanked), dict(requires))
        t = time.perf_counter()
        ups = planning.enforce(snap, day, cfg["slots"], planner(snap, day, cfg["slots"]))
        plan_time = max(plan_time, time.perf_counter() - t)
        used, groups = 0, set()
        for did, pkg, v in ups:
            d = deps[did]
            assert domain.in_windows(day, d.windows) and not domain.is_frozen(day, d.freezes)
            assert pkg in d.packages and v > d.packages[pkg] and (pkg, v) not in yanked
            if pkg[0] == "plain":
                used += 1
            elif (pkg, v) not in groups:
                groups.add((pkg, v))
                used += 1
            deps[did] = Deployment(did, d.team_id, d.criticality, d.windows,
                                   {**d.packages, pkg: v}, d.freezes)
            refresh(did, pkg, day)
        assert used <= cfg["slots"]
        per = {}
        for did, pkg, v in ups:
            per.setdefault(did, set()).add(pkg)
        for did, pk in per.items():
            assert domain.requirements_ok(deps[did].packages, pk, requires), (did, pk)
        for did in sorted(deps):
            if rng_plan.random() < cfg["self_deploy"]:
                d = deps[did]
                pkg = rng_plan.choice(sorted(d.packages))
                cands = [v for v in releases[pkg] if (pkg, v) not in yanked]
                v = cands[-1]
                if v != d.packages[pkg]:
                    deps[did] = Deployment(did, d.team_id, d.criticality, d.windows,
                                           {**d.packages, pkg: v}, d.freezes)
                    refresh(did, pkg, day)
        for (did, aid), e in open_.items():
            loss += domain.weight(e, advs[aid], deps[did].criticality, day)
    return loss, plan_time


def policy(snap, day, slots):
    return []


def configs(seeds, base=0):
    out = []
    for seed in range(base, base + seeds):
        for slots in (2, 5, 15, 60):
            out.append(world(seed, slots=slots))
        out.append(world(seed, deps=200, pkgs=12, per_dep=6, slots=8))
    return out


def main():
    from app import planner_a
    planners = {"policy": policy, "planner_a": planner_a.plan}
    seeds = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    base = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    tot = {n: 0 for n in planners}
    worst = 0.0
    for cfg in configs(seeds, base):
        row = {}
        for name, fn in planners.items():
            loss, pt = run(cfg, fn)
            worst = max(worst, pt)
            row[name] = loss
            tot[name] += loss
        print(cfg["seed"], cfg["deps"], cfg["slots"],
              " ".join(f"{n}={v / row['policy']:.3f}" for n, v in row.items()), flush=True)
    b = tot["policy"]
    print("total  " + " ".join(f"{n}={v / b:.4f}" for n, v in tot.items())
          + f"  worst plan {worst * 1000:.0f} ms")


if __name__ == "__main__":
    main()
