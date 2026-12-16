"""Stage 3 behaviour: requirements on releases, `via`, reading the past with `as_of`, history
that survives kills and transfers, taking over a stage-2 service's export, and plans under
the new rules 3 and 4 (the guard and the starting policy).

    python3.12 -m unittest tests.test_stage3 -v
"""
from __future__ import annotations

import itertools
import os
import random
import unittest

from app import domain, planning
from app.domain import Advisory, Deployment, Exposure, Snapshot
from tests.client import ROOT, ServiceProcess
from tests.test_api import FEED, OPS, RESET, SCAN, T1, T2
from tests.test_stage2 import S2

STAGE2 = os.path.join(os.path.dirname(ROOT), "stage-2")


def rng(i, f):
    return {"introduced": i, "fixed": f}


class S3(S2):
    def rel3(self, eco, pkg, ver, requires=None, day=0):
        body = {"ecosystem": eco, "package": pkg, "version": ver, "day": day}
        if requires is not None:
            body["requires"] = requires
        return self.c.post("/releases", body, FEED, self.key())

    def get(self, path, token=OPS):
        st, b = self.c.get(path, token)
        self.assertEqual(st, 200, (path, b))
        return b

    def spec_example(self, day=0):
        """The stage-3 spec's example on d3 (every day a window): libz, api and worker."""
        below = [{"package": "libz", "range": rng(None, "1.1.0")}]
        for v in ("1.0.0", "1.1.0", "2.0.0"):
            self.assertEqual(self.rel3("wren", "libz", v, day=day)[0], 201)
        self.assertEqual(self.rel3("wren", "api", "1.0.0", below, day=day)[0], 201)
        self.assertEqual(self.rel3("wren", "worker", "1.0.0", below, day=day)[0], 201)
        self.assertEqual(self.rel3("wren", "api", "2.0.0", [
            {"package": "libz", "range": rng("1.1.0", None)}], day=day)[0], 201)
        self.assertEqual(self.rel3("wren", "worker", "2.0.0", [
            {"package": "libz", "range": rng("1.1.0", "2.0.0")}], day=day)[0], 201)
        st, b = self.scan2("d3", [("wren", "libz", "1.0.0"), ("wren", "api", "1.0.0"),
                                  ("wren", "worker", "1.0.0")], day=day + 1)
        self.assertEqual(st, 200, b)
        st, b = self.adv2("A1", "wren", "libz", [rng(None, "1.1.0")], day=day + 1)
        self.assertEqual(st, 201, b)


class TestRequires(S3):
    def test_record_always_shows_requires(self):
        st, b = self.rel3("wren", "app", "2.1.0", [
            {"package": "libz", "range": rng("1.2.0", "2.0.0")}], day=3)
        self.assertEqual((st, b), (201, {"release": {
            "ecosystem": "wren", "package": "app", "version": "2.1.0", "day": 3,
            "requires": [{"package": "libz", "range": rng("1.2.0", "2.0.0")}]}}))
        st, b = self.rel3("wren", "app", "2.2.0", [], day=3)
        self.assertEqual(b["release"]["requires"], [])
        st, b = self.rel3("heron", "app", "1.0", [
            {"package": "zz", "range": rng(None, "2.0")}, {"package": "aa",
                                                            "range": rng("1", None)}], day=3)
        # versions as given, requirements in the order given
        self.assertEqual(b["release"]["requires"], [
            {"package": "zz", "range": rng(None, "2.0")},
            {"package": "aa", "range": rng("1", None)}])

    def test_bad_requires(self):
        ok = {"package": "libz", "range": rng("1.0.0", None)}
        bad = [
            "x", {}, [ok] * 2,                                         # not a list / twice
            [{"package": "app", "range": rng(None, None)}],            # its own package
            [dict(ok, extra=1)], [{"package": "libz"}], [{"range": ok["range"]}],
            [{"package": "Libz!", "range": ok["range"]}],
            [{"package": "libz", "range": rng("2.0.0", "1.0.0")}],     # empty range
            [{"package": "libz", "range": rng("1.0.0", "1.0.0")}],
            [{"package": "libz", "range": rng("1.0", None)}],          # not a wren version
            [{"package": "libz", "range": {"introduced": "1.0.0"}}],
            [{"package": f"p{i}", "range": rng(None, None)} for i in range(11)],
        ]
        for req in bad:
            self.err(self.rel3("wren", "app", "1.0.0", req), 422, "validation_failed")
        self.err(self.c.post("/releases", {"ecosystem": "wren", "package": "app",
                                           "version": "1.0.0", "day": 0, "requires": None},
                             FEED, self.key()), 422, "validation_failed")
        # ten is the most, and a required package need not be released
        self.assertEqual(self.rel3("wren", "app", "1.0.0", [
            {"package": f"p{i}", "range": rng(None, None)} for i in range(10)])[0], 201)
        # requirements are part of the request: a repeated key with other ones is a reuse
        st, b = self.c.post("/releases", {"ecosystem": "wren", "package": "app",
                                          "version": "1.1.0", "day": 0}, FEED, "same")
        self.assertEqual(st, 201)
        self.err(self.c.post("/releases", {"ecosystem": "wren", "package": "app",
                                           "version": "1.1.0", "day": 0, "requires": []},
                             FEED, "same"), 409, "idempotency_key_reuse")

    def test_yank_takes_no_requires(self):
        self.rel3("wren", "app", "1.0.0")
        self.err(self.c.post("/yanks", {"ecosystem": "wren", "package": "app",
                                        "version": "1.0.0", "day": 0, "requires": []},
                             FEED, self.key()), 422, "validation_failed")


class TestVia(S3):
    def test_spec_example(self):
        self.spec_example()
        ex = self.get("/exposures")["exposures"]
        self.assertEqual(ex, [{"deployment_id": "d3", "advisory_id": "A1", "ecosystem": "wren",
                               "package": "libz", "version": "1.0.0", "via": ["api", "worker"],
                               "opened_day": 1, "fix_by": ex[0]["fix_by"], "exploited": False,
                               "overdue": False, "accepted_until": None}])
        self.assertEqual(list(ex[0])[:6], ["deployment_id", "advisory_id", "ecosystem",
                                           "package", "version", "via"])

    def test_top_level_cycles_and_unrun(self):
        # a requires b, b requires c, c requires b (cycle), d alone; e requires a package
        # the deployment does not run
        def r(*names):
            return [{"package": n, "range": rng(None, None)} for n in names]
        for p, req in (("a", r("b")), ("b", r("c")), ("c", r("b")), ("d", None),
                       ("e", r("zz"))):
            self.rel3("crane", p, "1.0-1", req)
        self.scan2("d1", [("crane", p, "1.0-1") for p in "abcde"], day=1)
        for p in "abcde":
            self.adv2(f"A-{p}", "crane", p, [rng(None, "2.0")], day=1)
        via = {e["package"]: e["via"] for e in self.get("/exposures")["exposures"]}
        self.assertEqual(via, {"a": ["a"], "b": ["a"], "c": ["a"], "d": ["d"], "e": ["e"]})
        # without `a` the b-c cycle has no top-level package above it
        self.scan2("d1", [("crane", p, "1.0-1") for p in "bcde"], day=2)
        via = {e["package"]: e["via"] for e in self.get("/exposures")["exposures"]}
        self.assertEqual(via, {"b": [], "c": [], "d": ["d"], "e": ["e"]})


class TestAsOf(S3):
    def history(self):
        self.rel3("plain", "libz", "1.0.0")
        self.rel3("plain", "libz", "2.0.0", day=1)
        self.rel3("plain", "app", "1.0.0", [{"package": "libz", "range": rng(None, None)}],
                  day=1)
        self.scan2("d1", [("plain", "libz", "1.0.0")], day=1)            # d1: crit 3
        self.adv2("A1", "plain", "libz", [rng(None, "2.0.0")], sev=10, day=2)
        self.scan2("d2", [("plain", "libz", "1.0.0"), ("plain", "app", "1.0.0")], day=2)
        self.c.post("/deployments/d1/changes", {"day": 3, "criticality": 5, "windows": [6]},
                    OPS, self.key())
        self.c.post("/advisories/A1/exploited", {"day": 4}, FEED, self.key())
        self.scan2("d1", [("plain", "libz", "2.0.0")], day=6)            # closes on day 6
        self.c.post("/deployments/d2/changes", {"day": 9, "criticality": 4}, OPS, self.key())

    def test_exposures_summary_deployment(self):
        self.history()
        ex = lambda d, q="": self.get(f"/exposures?as_of={d}{q}")["exposures"]
        self.assertEqual(ex(0), [])
        self.assertEqual(ex(1), [])
        e2 = ex(2)
        self.assertEqual([(e["deployment_id"], e["version"], e["via"], e["exploited"])
                          for e in e2], [("d1", "1.0.0", ["libz"], False),
                                         ("d2", "1.0.0", ["app"], False)])
        self.assertEqual([e["exploited"] for e in ex(4)], [True, True])
        self.assertEqual([e["deployment_id"] for e in ex(5)], ["d1", "d2"])
        self.assertEqual([e["deployment_id"] for e in ex(6)], ["d2"])
        self.assertEqual(ex(9), self.get("/exposures")["exposures"])
        fix_by = e2[0]["fix_by"]
        self.assertEqual(ex(fix_by)[0]["overdue"], False) if fix_by <= 9 else None
        # summary: weights on that day, with the criticality then
        s = lambda d: self.get(f"/summary?as_of={d}")
        self.assertEqual(s(1), {"day": 1, "open_exposures": 0, "overdue": 0,
                                "exploited_open": 0, "risk": 0})
        self.assertEqual(s(2), {"day": 2, "open_exposures": 2, "overdue": 0,
                                "exploited_open": 0, "risk": 3 * 10 + 1 * 10})
        self.assertEqual(s(3)["risk"], 5 * 10 + 1 * 10)
        self.assertEqual(s(4), {"day": 4, "open_exposures": 2, "overdue": 0,
                                "exploited_open": 2, "risk": 5 * 100 + 1 * 100})
        self.assertEqual(s(6)["risk"], 100)
        self.assertEqual(s(9), self.get("/summary"))
        # deployments as they stood
        d = lambda day, dep="d1": self.get(f"/deployments/{dep}?as_of={day}")["deployment"]
        self.assertEqual(d(0), {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                                "windows": [0, 3], "packages": [], "last_scan_day": None})
        self.assertEqual(d(1)["packages"], [{"ecosystem": "plain", "package": "libz",
                                             "version": "1.0.0"}])
        self.assertEqual(d(1)["last_scan_day"], 1)
        self.assertEqual((d(3)["criticality"], d(3)["windows"]), (5, [6]))
        self.assertEqual((d(6)["packages"][0]["version"], d(6)["last_scan_day"]), ("2.0.0", 6))
        self.assertEqual(d(8, "d2")["criticality"], 1)
        self.assertEqual(d(9, "d2"), self.get("/deployments/d2")["deployment"])

    def test_other_parameters_apply(self):
        self.history()
        self.assertEqual(self.get("/exposures?as_of=5&deployment_id=d2")["exposures"][0]
                         ["deployment_id"], "d2")
        self.assertEqual(self.get("/exposures?as_of=5", T2)["exposures"], [])
        self.assertEqual(len(self.get("/exposures?as_of=5", T1)["exposures"]), 2)
        page = self.get("/exposures?as_of=5&limit=1")
        self.assertEqual((len(page["exposures"]), page["has_more"]), (1, True))
        page = self.get("/exposures?as_of=5&limit=1&after=d1/A1")
        self.assertEqual(([e["deployment_id"] for e in page["exposures"]], page["has_more"]),
                         (["d2"], False))
        self.assertEqual(self.get("/exposures?as_of=5&ecosystem=wren")["exposures"], [])
        self.err(self.c.get("/exposures?as_of=5&deployment_id=d3", T1), 404, "not_found")
        self.err(self.c.get("/deployments/d3?as_of=1", T1), 404, "not_found")

    def test_validation(self):
        self.history()   # highest day 9
        for q in ("-1", "10", "", "1.0", "x", "1e1", "%201", "0x1", "99999999999", "%2B1"):
            for path in ("/exposures", "/summary", "/deployments/d1"):
                self.err(self.c.get(f"{path}?as_of={q}", OPS), 422, "validation_failed")
        for q in ("0", "9", "009"):
            self.assertEqual(self.c.get(f"/summary?as_of={q}", OPS)[0], 200)
        # checked after limit and after: their messages come first
        st, b = self.c.get("/exposures?as_of=x&limit=0", OPS)
        self.assertIn("limit", b["error"]["message"])
        st, b = self.c.get("/exposures?as_of=x&after=nope", OPS)
        self.assertIn("after", b["error"]["message"])
        st, b = self.c.get("/exposures?as_of=x", OPS)
        self.assertIn("as_of", b["error"]["message"])
        self.err(self.c.get("/summary?as_of=1", T1), 403, "forbidden")

    def test_history_survives_kill_and_transfer(self):
        self.history()
        paths = [f"/exposures?as_of={d}" for d in range(10)] + \
                [f"/summary?as_of={d}" for d in range(10)] + \
                [f"/deployments/{x}?as_of={d}" for d in range(10) for x in ("d1", "d2")]
        before = {p: self.get(p) for p in paths}
        self.svc.kill()
        self.svc.start()
        self.assertEqual({p: self.get(p) for p in paths}, before)
        doc = self.c.get("/_test/export")[1]
        self.assertEqual(doc["version"], 4)
        other = ServiceProcess().start()
        try:
            c2 = other.client()
            self.assertEqual(c2.post("/_test/import", doc)[0], 204)
            self.assertEqual({p: c2.get(p, OPS)[1] for p in paths}, before)
            other.kill()
            other.start()
            c2 = other.client()
            self.assertEqual({p: c2.get(p, OPS)[1] for p in paths}, before)
            # the import is exported as it came in
            self.assertEqual(c2.get("/_test/export")[1], doc)
        finally:
            other.stop()


class TestStage2Takeover(S3):
    def test_import_stage2_export(self):
        old = ServiceProcess(root=STAGE2).start()
        new = ServiceProcess().start()
        try:
            c1 = old.client()
            c1.post("/_test/reset", RESET)
            r_rel = c1.post("/releases", {"ecosystem": "heron", "package": "libz",
                                          "version": "1.0", "day": 0}, FEED, "r1")
            c1.post("/releases", {"ecosystem": "heron", "package": "libz", "version": "2.0",
                                  "day": 0}, FEED, "r2")
            c1.post("/releases", {"package": "app", "version": "1.0.0", "day": 0}, FEED, "r3")
            c1.post("/deployments/d3/scans", {"day": 1, "packages": [
                {"ecosystem": "heron", "package": "libz", "version": "1.0"},
                {"package": "app", "version": "1.0.0"}]}, SCAN, "s1")
            r_adv = c1.post("/advisories", {"advisory_id": "A1", "ecosystem": "heron",
                                            "package": "libz",
                                            "ranges": [rng(None, "2.0")], "severity": 75,
                                            "likelihood": 5, "day": 2}, FEED, "a1")
            c1.post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.0",
                               "day": 3}, FEED, "y1")
            c1.post("/freezes", {"deployment_id": "d1", "from": 4, "until": 5, "day": 4},
                    OPS, "f1")
            r_plan = c1.post("/plans", {"day": 4, "slots": 5}, OPS, "p1")
            summary = c1.get("/summary", OPS)
            dep = c1.get("/deployments/d3", OPS)
            doc = c1.get("/_test/export")[1]
            self.assertEqual(doc["version"], 2)

            c2 = new.client()
            self.assertEqual(c2.post("/_test/import", doc)[0], 204)
            # responses completed before the export repeat exactly (no `requires` added)
            self.assertEqual(c2.post("/releases", {"ecosystem": "heron", "package": "libz",
                                                   "version": "1.0", "day": 0}, FEED, "r1"),
                             r_rel)
            self.assertNotIn("requires", r_rel[1]["release"])
            self.assertEqual(c2.post("/advisories", {"advisory_id": "A1",
                                                     "ecosystem": "heron", "package": "libz",
                                                     "ranges": [rng(None, "2.0")],
                                                     "severity": 75, "likelihood": 5,
                                                     "day": 2}, FEED, "a1"), r_adv)
            self.assertEqual(c2.post("/plans", {"day": 4, "slots": 5}, OPS, "p1"), r_plan)
            # the quarter continues; ecosystems kept; releases require nothing
            self.assertEqual(c2.get("/summary", OPS), summary)
            self.assertEqual(c2.get("/deployments/d3", OPS), dep)
            ex = c2.get("/exposures", OPS)[1]["exposures"]
            self.assertEqual([(e["ecosystem"], e["package"], e["via"]) for e in ex],
                             [("heron", "libz", ["libz"])])
            self.assertEqual(c2.post("/releases", {"ecosystem": "heron", "package": "libz",
                                                   "version": "2.0.0", "day": 4}, FEED,
                                     "r9")[0], 409)   # same version as the yanked 2.0
            # as_of starts at the highest day the document records
            self.err(c2.get("/summary?as_of=3", OPS), 422, "validation_failed")
            self.err(c2.get("/exposures?as_of=0", OPS), 422, "validation_failed")
            self.err(c2.get("/deployments/d3?as_of=3", OPS), 422, "validation_failed")
            self.assertEqual(c2.get("/summary?as_of=4", OPS), summary)
            self.assertEqual(c2.get("/deployments/d3?as_of=4", OPS), dep)
            # ... also after more days, a kill and another transfer
            st, b = c2.post("/releases", {"ecosystem": "heron", "package": "libz",
                                          "version": "3.0", "day": 6, "requires": [
                                              {"package": "zlib", "range": rng(None, None)}]},
                            FEED, "r10")
            self.assertEqual(st, 201, b)
            new.kill()
            new.start()
            c2 = new.client()
            self.err(c2.get("/summary?as_of=3", OPS), 422, "validation_failed")
            self.assertEqual(c2.get("/summary?as_of=5", OPS)[1]["day"], 5)
            doc3 = c2.get("/_test/export")[1]
            self.assertEqual(c2.post("/_test/import", doc3)[0], 204)
            self.err(c2.get("/summary?as_of=3", OPS), 422, "validation_failed")
            self.assertEqual(c2.get("/summary?as_of=4", OPS), summary)
        finally:
            old.stop()
            new.stop()


class TestPlansHttp(S3):
    def test_spec_example_three_slots(self):
        self.spec_example()
        ups = self.plan(2, 3)
        mine = sorted((u["package"], u["version"]) for u in ups if u["deployment_id"] == "d3")
        self.assertIn(("libz", "1.1.0"), mine)
        self.assertEqual(mine, [("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")])

    def test_spec_example_two_slots(self):
        self.spec_example()
        ups = self.plan(2, 2)
        self.assertNotIn("libz", [u["package"] for u in ups])


# ---- the guard in-process ------------------------------------------------------------------

V = lambda t: domain.parse_version("plain", t)
CRANE = lambda t: domain.parse_version("crane", t)


def make_snapshot(deps, releases, advisories, requires, yanked=(), day=0):
    """deps: {did: {pkg: version}}; releases: {pkg: [versions]}; advisories: [(aid, pkg,
    ranges, severity)]; requires: {(pkg, v): ((pkg2, ((i, f),)), ...)}."""
    deployments = {did: Deployment(did, "t", 2, tuple(range(7)), dict(pk))
                   for did, pk in deps.items()}
    advs = {aid: Advisory(aid, pkg, rs, sev, 1, 0, None) for aid, pkg, rs, sev in advisories}
    exposures = []
    for did in sorted(deployments):
        for aid in sorted(advs):
            a = advs[aid]
            v = deployments[did].packages.get(a.package)
            if v is not None and domain.in_ranges(v, a.ranges):
                exposures.append(Exposure(did, aid, a.package, 0, 30))
    return Snapshot(day=day, deployments=deployments,
                    releases={p: sorted(vs) for p, vs in releases.items()},
                    advisories=advs, exposures=exposures, yanked=frozenset(yanked),
                    requires=requires)


def holds(after, req):
    v = after.get(req[0])
    return v is not None and domain.in_ranges(v, req[1])


def rule3(snap, slots, ups):
    """Rule 3 as the spec states it, written out on its own."""
    seen, groups, used = set(), set(), 0
    per_dep = {}
    for did, pkg, v in ups:
        d = snap.deployments[did]
        if (did, pkg) in seen or pkg not in d.packages or not v > d.packages[pkg]:
            return False
        if v not in snap.releases.get(pkg, ()) or (pkg, v) in snap.yanked:
            return False
        seen.add((did, pkg))
        if pkg[0] == "plain" or (pkg, v) not in groups:
            used += 1
        groups.add((pkg, v))
        per_dep.setdefault(did, {})[pkg] = v
    if used > slots:
        return False
    for did, mine in per_dep.items():
        after = dict(snap.deployments[did].packages)
        after.update(mine)
        for p, v in after.items():
            for req in snap.requires.get((p, v), ()):
                if (p in mine or req[0] in mine) and not holds(after, req):
                    return False
    return True


def slots_used(ups):
    return len({(p, v) if p[0] != "plain" else (d, p) for d, p, v in ups})


def rule4_ok(snap, slots, ups):
    """No set of upgrades of one deployment, allowed together, closes an open exposure (when
    the plan takes fewer than `slots` slots); brute force over every set."""
    if slots_used(ups) >= slots:
        return True
    after_plan = {}
    for did, pkg, v in ups:
        after_plan[(did, pkg)] = v
    for e in snap.exposures:
        if (e.deployment_id, e.package) in after_plan:
            continue
        d = snap.deployments[e.deployment_id]
        a = snap.advisories[e.advisory_id]
        free = [p for p in sorted(d.packages) if (d.deployment_id, p) not in after_plan]
        choices = []
        for p in free:
            vs = [v for v in snap.releases.get(p, ()) if v > d.packages[p]]
            choices.append([None] + vs)
        for combo in itertools.product(*choices):
            extra = [(d.deployment_id, p, v) for p, v in zip(free, combo) if v is not None]
            mine = dict((p, v) for _, p, v in extra)
            if e.package not in mine or domain.in_ranges(mine[e.package], a.ranges):
                continue
            if rule3(snap, slots, list(ups) + extra):
                return False
    return True


def random_world(rnd, eco="plain"):
    P = (lambda t: domain.parse_version(eco, t))
    pkgs = [(eco, n) for n in ("a", "b", "c", "d")[:rnd.randint(2, 4)]]
    vtext = (lambda i: f"1.{i}.0") if eco == "plain" else (lambda i: f"1.{i}-1")
    releases = {p: [P(vtext(i)) for i in range(rnd.randint(1, 3))] for p in pkgs}
    requires = {}
    for p in pkgs:
        for v in releases[p]:
            if rnd.random() < 0.5:
                others = [q for q in pkgs if q != p]
                reqs = []
                for q in rnd.sample(others, rnd.randint(1, min(2, len(others)))):
                    lo = rnd.choice([None] + releases[q])
                    hi = rnd.choice([None] + [x for x in releases[q] if lo is None or x > lo])
                    if hi is not None and lo is not None and not lo < hi:
                        hi = None
                    reqs.append((q, ((lo, hi),)))
                requires[(p, v)] = tuple(reqs)
    deps = {}
    for k in range(rnd.randint(1, 3)):
        deps[f"d{k}"] = {p: releases[p][0] for p in pkgs if rnd.random() < 0.85}
    advs = []
    for n in range(rnd.randint(1, 4)):
        p = rnd.choice(pkgs)
        fixed = rnd.choice(releases[p][1:] + [None]) if len(releases[p]) > 1 else None
        advs.append((f"A{n}", p, ((None, fixed),), rnd.randint(1, 100)))
    yanked = {(p, v) for p in pkgs for v in releases[p][1:] if rnd.random() < 0.1}
    return make_snapshot(deps, releases, advs, requires, yanked)


class TestGuard(unittest.TestCase):
    def spec(self):
        libz, api, worker = ("plain", "libz"), ("plain", "api"), ("plain", "worker")
        rel = {libz: [V("1.0.0"), V("1.1.0"), V("2.0.0")], api: [V("1.0.0"), V("2.0.0")],
               worker: [V("1.0.0"), V("2.0.0")]}
        below = ((libz, ((None, V("1.1.0")),)),)
        requires = {(api, V("1.0.0")): below, (worker, V("1.0.0")): below,
                    (api, V("2.0.0")): ((libz, ((V("1.1.0"), None),)),),
                    (worker, V("2.0.0")): ((libz, ((V("1.1.0"), V("2.0.0")),)),)}
        deps = {"d1": {libz: V("1.0.0"), api: V("1.0.0"), worker: V("1.0.0")}}
        return make_snapshot(deps, rel, [("A1", libz, ((None, V("1.1.0")),), 50)], requires)

    def test_spec_example_starting_policy(self):
        snap = self.spec()
        out = planning.enforce(snap, 0, 3, [])
        self.assertEqual(sorted((p[1], str(v.text)) for _, p, v in out),
                         [("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")])
        self.assertEqual(planning.enforce(snap, 0, 2, []), [])
        # a planner that moves libz alone breaks both clients: the deployment is dropped,
        # and the policy then adds the set
        libz = ("plain", "libz")
        out = planning.enforce(snap, 0, 3, [("d1", libz, V("1.1.0"))])
        self.assertEqual(len(out), 3)
        self.assertTrue(rule3(snap, 3, out))
        out = planning.enforce(snap, 0, 3, [("d1", libz, V("2.0.0"))])
        self.assertTrue(rule3(snap, 3, out) and rule4_ok(snap, 3, out))

    def test_random_worlds(self):
        rnd = random.Random(3)
        for n in range(1200):
            eco = "plain" if n % 2 else "crane"
            snap = random_world(rnd, eco)
            slots = rnd.randint(0, 5)
            # a proposal of random upgrades, many of them invalid
            prop = []
            for did, d in snap.deployments.items():
                for p in d.packages:
                    if rnd.random() < 0.5 and snap.releases[p]:
                        prop.append((did, p, rnd.choice(snap.releases[p])))
            rnd.shuffle(prop)
            out = planning.enforce(snap, 0, slots, prop)
            self.assertTrue(rule3(snap, slots, out), (n, out))
            self.assertTrue(rule4_ok(snap, slots, out), (n, out))
            # a valid plan is kept as it is (the policy may only add to it)
            if rule3(snap, slots, prop):
                self.assertEqual(out[:len(prop)], prop, n)
            # so is the guard's own output
            again = planning.enforce(snap, 0, slots, out)
            self.assertEqual(again, out, n)
            base = planning.enforce(snap, 0, slots, [])
            self.assertTrue(rule3(snap, slots, base) and rule4_ok(snap, slots, base), n)


if __name__ == "__main__":
    unittest.main()
