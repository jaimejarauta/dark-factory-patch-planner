"""Timing at the spec's largest data volume (section 2): 20 teams, 300 deployments,
100 packages, 3,000 releases, 600 advisories, 30 packages per deployment, 180 days.
Stage 3: about a third of the later releases require one or two other packages of their
ecosystem, and reads with `as_of` (exposures, summary, deployments) cover all 180 days.

    python3.12 -m tests.load                      # starts the service itself
    python3.12 -m tests.load http://127.0.0.1:8080  # against a running service (e.g. Docker)

Each simulated day: the feed publishes releases and advisories, ops asks for a plan, the
teams carry it out and the scanner reports the changed deployments; every few days 50
concurrent reads (exposures pages, summary, deployments) run. Prints the slowest latency per
kind of request and fails if any is 1 s or more (10 s for reset/import).
"""
from __future__ import annotations

import json
import random
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from tests.client import Client, ServiceProcess

TEAMS, DEPS, PKGS, RELS_PER_PKG, ADVS, PKGS_PER_DEP, DAYS = 20, 300, 100, 30, 600, 30, 180
# HEAVY=1: every advisory covers every version below its fix and plans are not carried out,
# so open exposures pile up to the worst case (about 54,000).
import os
HEAVY = os.environ.get("HEAVY") == "1"


def main():
    rnd = random.Random(7)
    svc = None
    if len(sys.argv) > 1:
        host, port = sys.argv[1].split("//")[1].split(":")
        c = Client(host, int(port))
    else:
        svc = ServiceProcess().start()
        c = svc.client()
    lat = defaultdict(list)
    lock = threading.Lock()

    def call(kind, method, path, body=None, token=None, key=None, ok=(200, 201, 204)):
        t = time.perf_counter()
        st, b = c.request(method, path, body=body, token=token, key=key)
        dt = time.perf_counter() - t
        with lock:
            lat[kind].append(dt)
        if st not in ok:
            raise AssertionError(f"{kind} {path}: {st} {b}")
        return b

    teams = [{"team_id": f"team-{i:02d}", "token": f"tt{i}"} for i in range(TEAMS)]
    deps = [{"deployment_id": f"dep-{i:03d}", "team_id": f"team-{i % TEAMS:02d}",
             "criticality": rnd.randint(1, 5), "windows": sorted(rnd.sample(range(7), 2))}
            for i in range(DEPS)]
    call("reset", "POST", "/_test/reset", {"teams": teams, "deployments": deps,
                                           "feed_token": "F", "scanner_token": "S",
                                           "ops_token": "O"})
    pkgs = [f"pkg-{i:03d}" for i in range(PKGS)]
    # releases: version i of each package; the first 5 on day 0, the rest spread out
    rel_day = {}
    for p in pkgs:
        for i in range(RELS_PER_PKG):
            rel_day[(p, i)] = 0 if i < 5 else rnd.randint(1, DAYS - 1)
    adv_day = sorted(rnd.randint(0, DAYS - 1) for _ in range(ADVS))
    advs_by_day = defaultdict(list)
    for n, d in enumerate(adv_day):
        p = rnd.choice(pkgs)
        lo = rnd.randint(0, 20)
        hi = rnd.randint(lo + 1, RELS_PER_PKG)
        if HEAVY:
            lo, hi = 0, rnd.randint(25, RELS_PER_PKG)
        advs_by_day[d].append((f"ADV-{n:04d}", p, lo, hi))
    rels_by_day = defaultdict(list)
    for (p, i), d in rel_day.items():
        rels_by_day[d].append((p, i))
    # stage 3: requirements, named in the release body (same ecosystem, another package)
    reqs = {}
    for p in pkgs:
        same = [q for q in pkgs if q != p and int(q[-3:]) % 4 == int(p[-3:]) % 4]
        for i in range(5, RELS_PER_PKG):
            if rnd.random() < 0.33:
                reqs[(p, i)] = [(q, rnd.randint(0, 8)) for q in rnd.sample(same, rnd.randint(1, 2))]
    run = {d["deployment_id"]: {p: 0 for p in rnd.sample(pkgs, PKGS_PER_DEP)} for d in deps}
    released = defaultdict(set)
    kn = [0]

    def key():
        kn[0] += 1
        return f"k{kn[0]}"

    ECOS = ("plain", "wren", "heron", "crane")

    def eco(p):
        return ECOS[int(p[-3:]) % 4]

    def vt(p, i):  # version text in the package's ecosystem
        e = eco(p)
        return {"plain": f"1.{i}.0", "wren": f"1.{i}.0", "heron": f"1.{i}",
                "crane": f"1.{i}-1"}[e]

    def vi(p, text):  # back to the index
        return int(text.split(".")[1].split("-")[0])

    def v(i):
        return f"1.{i}.0"

    pool = ThreadPoolExecutor(50)
    t0 = time.time()
    for day in range(DAYS):
        for p, i in sorted(rels_by_day[day]):
            body = {"ecosystem": eco(p), "package": p, "version": vt(p, i), "day": day}
            if (p, i) in reqs:
                body["requires"] = [{"package": q, "range": {"introduced": vt(q, k),
                                                             "fixed": None}}
                                    for q, k in reqs[(p, i)]]
            call("release", "POST", "/releases", body, "F", key())
            released[p].add(i)
        if day == 0:
            for did, pk in run.items():
                call("scan", "POST", f"/deployments/{did}/scans",
                     {"day": 0, "packages": [{"ecosystem": eco(p), "package": p,
                                              "version": vt(p, i)}
                                             for p, i in pk.items()]}, "S", key())
        for aid, p, lo, hi in advs_by_day[day]:
            call("advisory", "POST", "/advisories",
                 {"advisory_id": aid, "ecosystem": eco(p), "package": p,
                  "ranges": [{"introduced": None if HEAVY else vt(p, lo),
                              "fixed": vt(p, hi) if hi < RELS_PER_PKG else None}],
                  "severity": rnd.randint(0, 100), "likelihood": rnd.randint(0, 1000),
                  "day": day}, "F", key())
            if rnd.random() < 0.2:
                call("exploit", "POST", f"/advisories/{aid}/exploited", {"day": day}, "F", key())
        if day % 10 == 5:
            did = rnd.choice(deps)["deployment_id"]
            call("freeze", "POST", "/freezes", {"deployment_id": did, "from": day,
                                                 "until": day + 3, "day": day}, "O", key())
            p = rnd.choice(pkgs)
            i = rnd.choice(sorted(released[p]))
            call("yank", "POST", "/yanks", {"ecosystem": eco(p), "package": p,
                                             "version": vt(p, i), "day": day}, "F", key(),
                 ok=(200, 409))
        if day % 30 == 15:
            did = rnd.choice(deps)["deployment_id"]
            call("change", "POST", f"/deployments/{did}/changes",
                 {"day": day, "criticality": rnd.randint(1, 5)}, "O", key())
        plan = call("plan", "POST", "/plans", {"day": day, "slots": 1000 if HEAVY else 40},
                    "O", key())["plan"]
        changed = set()
        for u in ([] if HEAVY else plan["upgrades"]):
            run[u["deployment_id"]][u["package"]] = vi(u["package"], u["version"])
            changed.add(u["deployment_id"])
        # teams also deploy on their own now and then
        for did in rnd.sample(sorted(run), 3):
            p = rnd.choice(sorted(run[did]))
            run[did][p] = rnd.choice(sorted(released[p]))
            changed.add(did)
        for did in sorted(changed):
            call("scan", "POST", f"/deployments/{did}/scans",
                 {"day": day, "packages": [{"ecosystem": eco(p), "package": p,
                                           "version": vt(p, i)}
                                           for p, i in run[did].items()]}, "S", key())
        if day % 20 == 0 or day == DAYS - 1:
            futs = []
            for j in range(80):
                kind = j % 8
                if kind == 0:
                    futs.append(pool.submit(call, "exposures500", "GET", "/exposures?limit=500",
                                            None, "O"))
                elif kind == 1:
                    futs.append(pool.submit(call, "summary", "GET", "/summary", None, "O"))
                elif kind == 2:
                    t = rnd.randrange(TEAMS)
                    futs.append(pool.submit(call, "exposures_team", "GET",
                                            "/exposures?limit=500", None, f"tt{t}"))
                elif kind == 3:
                    did = rnd.choice(deps)["deployment_id"]
                    futs.append(pool.submit(call, "deployment", "GET", f"/deployments/{did}",
                                            None, "O"))
                elif kind == 4:
                    futs.append(pool.submit(call, "exposures_after", "GET",
                                            "/exposures?limit=100&after=dep-150/ADV-0300",
                                            None, "O"))
                elif kind == 5:
                    futs.append(pool.submit(call, "asof_exposures", "GET",
                                            f"/exposures?limit=500&as_of={rnd.randint(0, day)}",
                                            None, "O"))
                elif kind == 6:
                    futs.append(pool.submit(call, "asof_summary", "GET",
                                            f"/summary?as_of={rnd.randint(0, day)}", None, "O"))
                else:
                    did = rnd.choice(deps)["deployment_id"]
                    futs.append(pool.submit(call, "asof_deployment", "GET",
                                            f"/deployments/{did}?as_of={rnd.randint(0, day)}",
                                            None, "O"))
            for f in futs:
                f.result()
    sim = time.time() - t0
    # the past, over all 180 days: every day's summary, pages of exposures, team pages,
    # deployments, and a walk through one day's exposures with `after`
    for d in range(DAYS):
        call("asof_summary", "GET", f"/summary?as_of={d}", None, "O")
    for d in range(0, DAYS, 3):
        call("asof_exposures", "GET", f"/exposures?limit=500&as_of={d}", None, "O")
        call("asof_exposures_team", "GET", f"/exposures?limit=500&as_of={d}", None,
             f"tt{d % TEAMS}")
        did = deps[d % DEPS]["deployment_id"]
        call("asof_deployment", "GET", f"/deployments/{did}?as_of={d}", None, "O")
    after = None
    while True:
        q = "/exposures?limit=500&as_of=90" + (f"&after={after}" if after else "")
        page = call("asof_exposures_after", "GET", q, None, "O")
        if not page["has_more"]:
            break
        last = page["exposures"][-1]
        after = f"{last['deployment_id']}/{last['advisory_id']}"
    summary = call("summary", "GET", "/summary", None, "O")
    past = [call("asof_summary", "GET", f"/summary?as_of={d}", None, "O")
            for d in (0, 45, 90, 179)]
    t = time.perf_counter()
    st, doc = c.request("GET", "/_test/export")
    lat["export"].append(time.perf_counter() - t)
    size = len(json.dumps(doc))
    call("import", "POST", "/_test/import", doc)
    restart = None
    if svc is not None:
        svc.kill()
        t = time.perf_counter()
        svc.start()
        restart = time.perf_counter() - t
        c = svc.client()
        assert c.get("/summary", "O")[1] == summary
        assert [c.get(f"/summary?as_of={d}", "O")[1] for d in (0, 45, 90, 179)] == past
    print(f"simulated {DAYS} days in {sim:.1f}s; final {summary}")
    print(f"export {size / 1e6:.1f} MB; restart to healthy: {restart}")
    worst = 0.0
    for kind in sorted(lat):
        xs = sorted(lat[kind])
        limit = 10 if kind in ("reset", "import") else 1
        mx = xs[-1]
        flag = "" if mx < limit else "  <-- OVER LIMIT"
        if kind not in ("reset", "import", "export"):
            worst = max(worst, mx)
        print(f"{kind:16s} n={len(xs):6d} p50={xs[len(xs) // 2] * 1000:7.1f}ms "
              f"p99={xs[int(len(xs) * .99)] * 1000:7.1f}ms max={mx * 1000:7.1f}ms{flag}")
    if svc is not None:
        svc.stop()
    if worst >= 1 or max(lat["import"]) >= 10:
        sys.exit(1)


if __name__ == "__main__":
    main()
