"""Quarter-loss simulator for the planner bake-off (Builder A's own world model).

    python3.12 -m tests.sim_a            # compares the section 14 policy with planner_a

The world is a guess at the spec's: releases arrive over time, advisories name ranges
(often fixed in a version released later), advisories get exploited with a chance that
grows with their likelihood, teams carry out the day's plan and sometimes deploy on their
own. Loss is section 11's: the sum over days of the weights of exposures still open after
that day's plan.
"""
from __future__ import annotations

import random
import sys
import time

from app import domain, planning
from app.domain import Advisory, Deployment, Exposure, Snapshot


def world(seed, deps=60, pkgs=20, per_dep=10, days=90, adv_per_day=2.0, slots=5,
          self_deploy=0.05, exploit_rate=0.03):
    return dict(seed=seed, deps=deps, pkgs=pkgs, per_dep=per_dep, days=days,
                adv_per_day=adv_per_day, slots=slots, self_deploy=self_deploy,
                exploit_rate=exploit_rate)


def run(cfg, planner):
    rnd = random.Random(cfg["seed"])
    days = cfg["days"]
    pkgs = [f"p{i:02d}" for i in range(cfg["pkgs"])]
    nrel = {p: 5 for p in pkgs}                     # versions 1.0.0 .. 1.(n-1).0 released
    ver = lambda i: (1, i, 0)
    deps = {}
    for i in range(cfg["deps"]):
        did = f"d{i:03d}"
        run_ = {p: ver(rnd.randrange(5)) for p in rnd.sample(pkgs, cfg["per_dep"])}
        deps[did] = Deployment(did, "t", rnd.randint(1, 5),
                               tuple(sorted(rnd.sample(range(7), rnd.choice((1, 1, 2, 3))))),
                               run_)
    advs = {}
    adv_by_pkg = {p: [] for p in pkgs}
    open_ = {}  # (did, aid) -> Exposure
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
        # releases
        for p in pkgs:
            if rnd.random() < 0.15:
                nrel[p] += 1
        # advisories
        k = int(cfg["adv_per_day"]) + (1 if rnd.random() < cfg["adv_per_day"] % 1 else 0)
        for _ in range(k):
            p = rnd.choice(pkgs)
            n = nrel[p]
            intro = None if rnd.random() < 0.3 else ver(rnd.randrange(n))
            lo = intro[1] if intro else -1
            r = rnd.random()
            if r < 0.6:
                fixed = ver(n + rnd.randrange(3))          # fixed in a future release
            elif r < 0.9 and lo + 1 < n:
                fixed = ver(rnd.randrange(lo + 1, n))      # fixed in a released version
            else:
                fixed = None
            if intro is not None and fixed is not None and not intro < fixed:
                fixed = None
            aid = f"A{n_adv:04d}"
            n_adv += 1
            advs[aid] = Advisory(aid, p, ((intro, fixed),), rnd.randint(0, 100),
                                 rnd.randint(0, 1000), day, None)
            adv_by_pkg[p].append(aid)
            for did, d in deps.items():
                if p in d.packages:
                    refresh(did, p, day)
        # exploitation
        for aid, a in list(advs.items()):
            if a.exploited_day is None and rnd.random() < a.likelihood / 1000 * cfg["exploit_rate"]:
                advs[aid] = Advisory(a.advisory_id, a.package, a.ranges, a.severity,
                                     a.likelihood, a.published_day, day)
        # plan
        releases = {p: [ver(i) for i in range(nrel[p])] for p in pkgs}
        snap = Snapshot(day, dict(deps), releases, dict(advs),
                        [open_[k] for k in sorted(open_)])
        t = time.perf_counter()
        ups = planner(snap, day, cfg["slots"])
        plan_time = max(plan_time, time.perf_counter() - t)
        for did, pkg, v in ups:
            d = deps[did]
            assert day % 7 in d.windows and pkg in d.packages and v > d.packages[pkg]
            deps[did] = Deployment(did, d.team_id, d.criticality, d.windows,
                                   dict(d.packages, **{pkg: v}))
            refresh(did, pkg, day)
        # teams deploying on their own
        for did in sorted(deps):
            if rng_plan.random() < cfg["self_deploy"]:
                d = deps[did]
                pkg = rng_plan.choice(sorted(d.packages))
                v = ver(nrel[pkg] - 1)
                if v != d.packages[pkg]:
                    deps[did] = Deployment(did, d.team_id, d.criticality, d.windows,
                                           dict(d.packages, **{pkg: v}))
                    refresh(did, pkg, day)
        # loss of the day
        for (did, aid), e in open_.items():
            loss += domain.weight(e, advs[aid], deps[did].criticality, day)
    return loss, plan_time


def policy(snap, day, slots):
    return planning.enforce(snap, day, slots, [])


def main():
    from app import planner_a
    planners = {"policy14": policy, "planner_a": planner_a.plan}
    cfgs = []
    for seed in range(int(sys.argv[1]) if len(sys.argv) > 1 else 4):
        for slots in (2, 5, 15, 60):
            cfgs.append(world(seed, slots=slots))
    tot = {n: 0 for n in planners}
    by_slots = {}
    for cfg in cfgs:
        row = {}
        for name, fn in planners.items():
            loss, pt = run(cfg, fn)
            row[name] = loss
            tot[name] += loss
            by_slots.setdefault(cfg["slots"], {}).setdefault(name, 0)
            by_slots[cfg["slots"]][name] += loss
        print(cfg["seed"], cfg["slots"], row, flush=True)
    for s, r in sorted(by_slots.items()):
        base = r["policy14"]
        print(f"slots={s:3d} " + " ".join(f"{n}={v / base:.3f}" for n, v in r.items()))
    base = tot["policy14"]
    print("total  " + " ".join(f"{n}={v / base:.3f}" for n, v in tot.items()))


if __name__ == "__main__":
    main()
