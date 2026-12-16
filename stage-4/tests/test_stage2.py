"""Stage 2 behaviour over HTTP: ecosystems, same-version rules, the ecosystem filter, shared
slots, yanks, freezes, the dashboard route and taking over a stage-1 service's export.

    python3.12 -m unittest tests.test_stage2 -v
"""
from __future__ import annotations

import json
import os
import unittest

from tests.client import ROOT, ServiceProcess
from tests.test_api import FEED, OPS, RESET, SCAN, T1, T2, Base

STAGE1 = os.path.join(os.path.dirname(ROOT), "stage-1")


class S2(Base):
    def rel2(self, eco, pkg, ver, day=0):
        body = {"package": pkg, "version": ver, "day": day}
        if eco is not None:
            body["ecosystem"] = eco
        return self.c.post("/releases", body, FEED, self.key())

    def adv2(self, aid, eco, pkg, ranges, sev=50, day=0):
        return self.c.post("/advisories", {"advisory_id": aid, "ecosystem": eco, "package": pkg,
                                           "ranges": ranges, "severity": sev, "likelihood": 10,
                                           "day": day}, FEED, self.key())

    def scan2(self, dep, entries, day):
        return self.c.post(f"/deployments/{dep}/scans", {"day": day, "packages": [
            {"ecosystem": e, "package": p, "version": v} for e, p, v in entries]},
            SCAN, self.key())

    def plan(self, day, slots):
        st, b = self.c.post("/plans", {"day": day, "slots": slots}, OPS, self.key())
        self.assertEqual(st, 201, b)
        return b["plan"]["upgrades"]


class TestEcosystems(S2):
    def test_release_records_and_same_version(self):
        st, b = self.rel2("heron", "libz", "2.0")
        self.assertEqual((st, b), (201, {"release": {"ecosystem": "heron", "package": "libz",
                                                     "version": "2.0", "day": 0, "requires": []}}))
        self.err(self.rel2("heron", "libz", "2.0.0"), 409, "already_released")
        self.err(self.rel2("heron", "libz", "0!2.0.0.0"), 409, "already_released")
        self.assertEqual(self.rel2("crane", "libz", "2.0")[0], 201)   # another package
        self.err(self.rel2("crane", "libz", "0:2.0-0"), 409, "already_released")
        self.assertEqual(self.rel2(None, "libz", "2.0.0")[1]["release"]["ecosystem"], "plain")
        self.err(self.rel2("plain", "libz", "2.0.0"), 409, "already_released")
        self.assertEqual(self.rel2("wren", "libz", "2.0.0+b1")[0], 201)
        self.err(self.rel2("wren", "libz", "2.0.0+b2"), 409, "already_released")

    def test_bad_ecosystem_and_versions(self):
        for eco in ("pypi", "", "Plain", None, 1, ["plain"]):
            st, b = self.c.post("/releases", {"ecosystem": eco, "package": "libz",
                                              "version": "1.0.0", "day": 0}, FEED, self.key())
            self.assertEqual(st, 422, (eco, b))
        for eco, ver in (("plain", "2.0"), ("wren", "1.0.0-01"), ("wren", "1.0.0-"),
                         ("heron", "1.0.0.0.0.0"), ("heron", "2.0rc"), ("heron", "v2.0"),
                         ("crane", "a1.0"), ("crane", "1.0-"), ("crane", "1.0" + "1" * 10),
                         ("heron", "1." + "1" * 63)):
            self.err(self.rel2(eco, "libz", ver), 422, "validation_failed")
        self.err(self.rel2("crane", "libz", "1" + ".1" * 32), 422, "validation_failed")  # 65
        self.assertEqual(self.rel2("crane", "libz", "1" + ".1" * 31 + "1")[0], 201)    # 64

    def test_ranges_in_their_ecosystem(self):
        self.err(self.adv2("A1", "heron", "libz", [{"introduced": "2.0", "fixed": "2.0.0"}]),
                 422, "validation_failed")
        self.err(self.adv2("A1", "heron", "libz", [{"introduced": "2.0", "fixed": "2.0rc1"}]),
                 422, "validation_failed")
        self.err(self.adv2("A1", "plain", "libz", [{"introduced": "2.0", "fixed": None}]),
                 422, "validation_failed")
        st, b = self.adv2("A1", "heron", "libz", [{"introduced": "2.0rc1", "fixed": "2.0.post1"}])
        self.assertEqual(st, 201, b)
        self.assertEqual(b["advisory"]["ecosystem"], "heron")
        self.assertEqual(b["advisory"]["ranges"], [{"introduced": "2.0rc1", "fixed": "2.0.post1"}])
        self.assertEqual(self.c.get("/advisories/A1", OPS)[1], b)

    def test_scans_exposures_and_filter(self):
        self.rel2("heron", "libz", "1.9")
        self.rel2("heron", "libz", "2.0")
        self.rel2("crane", "libz", "1.0-1")
        self.rel2("crane", "libz", "1.0-2")
        self.rel2(None, "aaa", "1.0.0")
        self.rel2("wren", "zz", "1.0.0-rc.1")
        self.err(self.scan2("d1", [("heron", "libz", "1.9"), ("heron", "libz", "2.0")], 1), 422,
                 "validation_failed")
        self.err(self.scan2("d1", [("heron", "libz", "1.8")], 1), 409, "unknown_release")
        self.err(self.scan2("d1", [("wren", "libz", "1.9.0")], 1), 409, "unknown_release")
        st, b = self.scan2("d1", [("wren", "zz", "1.0.0-rc.1+x"), ("plain", "aaa", "1.0.0"),
                                  ("heron", "libz", "1.9.0"), ("crane", "libz", "1.0-1")], 1)
        self.assertEqual(st, 200, b)
        self.assertEqual(b["deployment"]["packages"], [
            {"ecosystem": "crane", "package": "libz", "version": "1.0-1"},
            {"ecosystem": "heron", "package": "libz", "version": "1.9.0"},
            {"ecosystem": "plain", "package": "aaa", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "zz", "version": "1.0.0-rc.1+x"}])
        self.adv2("H1", "heron", "libz", [{"introduced": None, "fixed": "2.0"}], day=2)
        self.adv2("C1", "crane", "libz", [{"introduced": "1.0-1", "fixed": "1.0-2"}], day=2)
        self.adv2("W1", "wren", "zz", [{"introduced": None, "fixed": "1.0.0"}], day=2)
        self.adv2("P1", "plain", "libz", [{"introduced": None, "fixed": None}], day=2)
        ex = self.exposures()["exposures"]
        self.assertEqual([(e["advisory_id"], e["ecosystem"], e["package"], e["version"])
                          for e in ex],
                         [("C1", "crane", "libz", "1.0-1"), ("H1", "heron", "libz", "1.9.0"),
                          ("W1", "wren", "zz", "1.0.0-rc.1+x")])
        self.assertEqual(list(ex[0])[:5], ["deployment_id", "advisory_id", "ecosystem",
                                           "package", "version"])
        got = self.exposures(q="?ecosystem=heron")["exposures"]
        self.assertEqual([e["advisory_id"] for e in got], ["H1"])
        self.assertEqual(self.exposures(q="?ecosystem=plain")["exposures"], [])
        page = self.exposures(q="?ecosystem=crane&limit=1")
        self.assertEqual(([e["advisory_id"] for e in page["exposures"]], page["has_more"]),
                         (["C1"], False))
        page = self.exposures(q="?limit=1&after=d1/C1&ecosystem=wren")
        self.assertEqual([e["advisory_id"] for e in page["exposures"]], ["W1"])
        for v in ("pypi", "", "HERON"):
            self.err(self.c.get("/exposures?ecosystem=" + v, OPS), 422, "validation_failed")
        self.assertEqual(len(self.exposures(T1, "?ecosystem=heron")["exposures"]), 1)
        self.assertEqual(self.exposures(T2, "?ecosystem=heron")["exposures"], [])
        # the same version written differently does not change exposures, but the record
        st, b = self.scan2("d1", [("wren", "zz", "1.0.0-rc.1"), ("plain", "aaa", "1.0.0"),
                                  ("heron", "libz", "1.9"), ("crane", "libz", "1.0-1")], 3)
        ex2 = self.exposures()["exposures"]
        self.assertEqual([(e["advisory_id"], e["opened_day"], e["version"]) for e in ex2],
                         [("C1", 2, "1.0-1"), ("H1", 2, "1.9"), ("W1", 2, "1.0.0-rc.1")])


class TestPlansYanksFreezes(S2):
    def setUp(self):
        super().setUp()
        for d in ("d1", "d3"):  # d1 windows 0,3; d3 every day; d2 window 1
            pass
        for v in ("1.0", "1.5", "2.0"):
            self.rel2("heron", "libz", v)
        for v in ("1.0.0", "2.0.0"):
            self.rel2("plain", "libz", v)

    def test_shared_slots(self):
        for d in ("d1", "d2", "d3"):
            self.scan2(d, [("heron", "libz", "1.0"), ("plain", "libz", "1.0.0")], 1)
        self.adv2("H", "heron", "libz", [{"introduced": None, "fixed": "1.5"}], sev=90, day=1)
        self.adv2("P", "plain", "libz", [{"introduced": None, "fixed": "2.0.0"}], sev=10, day=1)
        ups = self.plan(7, 1)   # day 7: d1 and d3 in window
        heron = [u for u in ups if u["ecosystem"] == "heron"]
        plain = [u for u in ups if u["ecosystem"] == "plain"]
        self.assertEqual(sorted(u["deployment_id"] for u in heron), ["d1", "d3"])
        self.assertEqual(len({u["version"] for u in heron}), 1)
        self.assertEqual(plain, [])  # the one slot is the heron one
        self.assertEqual(list(ups[0]), ["deployment_id", "ecosystem", "package", "version"])
        ups = self.plan(8, 3)   # day 8: d2 and d3; d3 still runs 1.0 (plans change nothing)
        self.assertEqual(len([u for u in ups if u["ecosystem"] == "plain"]), 2)

    def test_yanks(self):
        st, b = self.c.post("/yanks", {"ecosystem": "heron", "package": "libz",
                                       "version": "1.5.0", "day": 2}, FEED, "y1")
        self.assertEqual((st, b), (200, {"yank": {"ecosystem": "heron", "package": "libz",
                                                  "version": "1.5", "day": 2}}))
        self.err(self.c.post("/yanks", {"ecosystem": "heron", "package": "libz",
                                        "version": "1.5", "day": 2}, FEED, "y2"),
                 409, "already_yanked")
        self.err(self.c.post("/yanks", {"ecosystem": "heron", "package": "libz",
                                        "version": "1.6", "day": 2}, FEED, "y3"),
                 409, "unknown_release")
        self.err(self.c.post("/yanks", {"package": "libz", "version": "1.5.0", "day": 2},
                             FEED, "y4"), 409, "unknown_release")   # plain libz has no 1.5.0
        self.assertEqual(self.c.post("/yanks", {"package": "libz", "version": "1.0.0",
                                                "day": 2}, FEED, "y5")[0], 200)
        self.err(self.c.post("/yanks", {"ecosystem": "heron", "package": "libz",
                                        "version": "2.0", "day": 2}, OPS, "y6"), 403, "forbidden")
        self.err(self.c.post("/yanks", {"ecosystem": "heron", "package": "libz",
                                        "version": "2.0", "day": 2}, FEED, None), 422,
                 "validation_failed")
        self.err(self.c.post("/yanks", {"ecosystem": "heron", "package": "libz",
                                        "version": "2.0", "day": 1}, FEED, "y7"), 409,
                 "stale_time")
        self.assertEqual(self.c.post("/yanks", {"ecosystem": "heron", "package": "libz",
                                                "version": "1.5.0", "day": 2}, FEED, "y1"),
                         (st, b))
        # a scan may still report a yanked release; no plan moves to it
        self.assertEqual(self.scan2("d3", [("heron", "libz", "1.0")], 3)[0], 200)
        self.assertEqual(self.scan2("d1", [("heron", "libz", "1.5")], 3)[0], 200)
        self.adv2("H", "heron", "libz", [{"introduced": None, "fixed": "1.5"}], day=3)
        ups = self.plan(3, 5)  # day 3: d1 (window 3) and d3
        self.assertEqual(ups, [{"deployment_id": "d3", "ecosystem": "heron", "package": "libz",
                                "version": "2.0"}])

    def test_freezes(self):
        self.scan2("d3", [("heron", "libz", "1.0")], 1)
        self.scan2("d1", [("heron", "libz", "1.0")], 1)
        self.adv2("H", "heron", "libz", [{"introduced": None, "fixed": "1.5"}], day=1)
        st, b = self.c.post("/freezes", {"deployment_id": "d3", "from": 7, "until": 8,
                                         "day": 2}, T2, "f1")
        self.assertEqual((st, b), (201, {"freeze": {"deployment_id": "d3", "from": 7,
                                                    "until": 8, "day": 2}}))
        self.assertEqual(self.c.post("/freezes", {"deployment_id": "d3", "from": 7, "until": 8,
                                                  "day": 2}, T2, "f1"), (st, b))
        self.err(self.c.post("/freezes", {"deployment_id": "d3", "from": 7, "until": 8,
                                          "day": 2}, T1, "f2"), 404, "not_found")
        self.err(self.c.post("/freezes", {"deployment_id": "dx", "from": 7, "until": 8,
                                          "day": 2}, OPS, "f3"), 404, "not_found")
        self.err(self.c.post("/freezes", {"deployment_id": "d1", "from": 1, "until": 8,
                                          "day": 2}, OPS, "f4"), 422, "validation_failed")
        self.err(self.c.post("/freezes", {"deployment_id": "d1", "from": 5, "until": 4,
                                          "day": 2}, OPS, "f5"), 422, "validation_failed")
        self.err(self.c.post("/freezes", {"deployment_id": "d1", "from": 5, "until": 5,
                                          "day": 2, "x": 1}, OPS, "f6"), 422,
                 "validation_failed")
        self.err(self.c.post("/freezes", {"deployment_id": "d1", "from": 5, "until": 5,
                                          "day": 2}, SCAN, "f7"), 403, "forbidden")
        self.assertEqual(self.c.post("/freezes", {"deployment_id": "d1", "from": 2, "until": 2,
                                                  "day": 2}, OPS, "f8")[0], 201)
        self.assertEqual([u["deployment_id"] for u in self.plan(7, 5)], ["d1"])  # d3 frozen
        self.assertEqual(self.plan(8, 5), [])           # d3 frozen; d1 not in window
        self.assertEqual([u["deployment_id"] for u in self.plan(9, 5)], ["d3"])

    def test_dashboard_and_static(self):
        st, body = self.c.request("GET", "/dashboard")
        if os.path.exists(os.path.join(ROOT, "app", "dashboard.html")):
            self.assertEqual(st, 200)
            with open(os.path.join(ROOT, "app", "dashboard.html"), "rb") as f:
                self.assertEqual(body, f.read())
            self.assertIn(b'data-testid="dashboard-token"', body)
        else:
            self.assertEqual(st, 404)
        for p in ("/static/../service.py", "/static/.hidden", "/static/nope.js"):
            self.assertEqual(self.c.request("GET", p)[0], 404, p)
        self.assertEqual(self.c.request("POST", "/dashboard", body={})[0], 405)


class TestStage1Takeover(unittest.TestCase):
    def test_import_stage1_export(self):
        old = ServiceProcess(root=STAGE1).start()
        new = ServiceProcess().start()
        try:
            c1 = old.client()
            c1.post("/_test/reset", RESET)
            r_rel = c1.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0},
                            FEED, "r1")
            c1.post("/releases", {"package": "libz", "version": "2.0.0", "day": 0}, FEED, "r2")
            c1.post("/deployments/d3/scans", {"day": 1, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCAN, "s1")
            r_adv = c1.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                            "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                            "severity": 75, "likelihood": 5, "day": 2},
                            FEED, "a1")
            c1.post("/tokens", {"team_id": "t2", "token": "t2-new", "day": 2}, OPS, "t1")
            r_plan = c1.post("/plans", {"day": 3, "slots": 5}, OPS, "p1")
            r_stale = c1.post("/releases", {"package": "libz", "version": "3.0.0", "day": 1},
                              FEED, "r3")
            self.assertEqual(r_stale[0], 409)
            summary = c1.get("/summary", OPS)
            doc = c1.get("/_test/export")[1]

            c2 = new.client()
            self.assertEqual(c2.post("/_test/import", doc)[0], 204)
            # responses completed before the export repeat exactly
            for path, body, tok, key, first in (
                    ("/releases", {"package": "libz", "version": "1.0.0", "day": 0}, FEED, "r1",
                     r_rel),
                    ("/advisories", {"advisory_id": "A1", "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                     "severity": 75, "likelihood": 5, "day": 2}, FEED, "a1",
                     r_adv),
                    ("/plans", {"day": 3, "slots": 5}, OPS, "p1", r_plan),
                    ("/releases", {"package": "libz", "version": "3.0.0", "day": 1}, FEED, "r3",
                     r_stale)):
                self.assertEqual(c2.post(path, body, tok, key), first, path)
            self.assertNotIn("ecosystem", r_plan[1]["plan"]["upgrades"][0])
            # the quarter continues, every package in plain
            self.assertEqual(c2.get("/summary", OPS), summary)
            ex = c2.get("/exposures", OPS)[1]["exposures"]
            self.assertEqual([(e["ecosystem"], e["package"], e["version"], e["fix_by"])
                              for e in ex], [("plain", "libz", "1.0.0", 32)])
            self.assertEqual(c2.get("/deployments/d3", OPS)[1]["deployment"]["packages"],
                             [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}])
            self.assertEqual(c2.get("/exposures", "t2-new")[0], 200)
            self.assertEqual(c2.get("/exposures", T2)[0], 401)
            self.assertEqual(c2.post("/plans", {"day": 3, "slots": 1}, OPS, "p2")[0], 409)
            self.assertEqual(c2.post("/releases", {"package": "libz", "version": "2.0.0",
                                                   "day": 4}, FEED, "r4")[1]["error"]["code"],
                             "already_released")
            self.assertEqual(c2.post("/releases", {"ecosystem": "heron", "package": "libz",
                                                   "version": "2.0", "day": 4}, FEED, "r5")[0],
                             201)
            self.assertEqual(c2.post("/releases", {"package": "libz", "version": "9.0.0",
                                                   "day": 2}, FEED, "r6")[0], 409)  # stale
            ups = c2.post("/plans", {"day": 4, "slots": 5}, OPS, "p3")[1]["plan"]["upgrades"]
            self.assertEqual(ups, [{"deployment_id": "d3", "ecosystem": "plain",
                                    "package": "libz", "version": "2.0.0"}])
            # survives a kill, and a re-export is a stage-2 document
            new.kill()
            new.start()
            c2 = new.client()
            self.assertEqual(c2.post("/plans", {"day": 3, "slots": 5}, OPS, "p1"), r_plan)
            doc2 = c2.get("/_test/export")[1]
            self.assertEqual(doc2["version"], 4)
            # a tampered stage-1 document is refused and changes nothing
            bad = json.loads(json.dumps(doc))
            bad["state"]["max_day"] = 99
            self.assertEqual(c2.post("/_test/import", bad)[0], 422)
            self.assertEqual(c2.get("/_test/export")[1], doc2)
        finally:
            old.stop()
            new.stop()

    def test_stage2_state_survives_kill(self):
        svc = ServiceProcess().start()
        try:
            c = svc.client()
            c.post("/_test/reset", RESET)
            c.post("/releases", {"ecosystem": "crane", "package": "libz", "version": "1.0-1",
                                 "day": 0}, FEED, "r1")
            c.post("/releases", {"ecosystem": "crane", "package": "libz", "version": "1.0-2",
                                 "day": 0}, FEED, "r2")
            c.post("/releases", {"ecosystem": "crane", "package": "libz", "version": "1.0-3",
                                 "day": 0}, FEED, "r3")
            c.post("/yanks", {"ecosystem": "crane", "package": "libz", "version": "1.0-2",
                              "day": 1}, FEED, "y1")
            c.post("/deployments/d3/scans", {"day": 1, "packages": [
                {"ecosystem": "crane", "package": "libz", "version": "1.0-01"}]}, SCAN, "s1")
            c.post("/advisories", {"advisory_id": "A", "ecosystem": "crane", "package": "libz",
                                   "ranges": [{"introduced": None, "fixed": "1.0-2"}],
                                   "severity": 50, "likelihood": 5, "day": 1}, FEED, "a1")
            c.post("/freezes", {"deployment_id": "d3", "from": 2, "until": 2, "day": 1}, OPS,
                   "f1")
            exp = c.get("/_test/export")[1]
            svc.kill()
            svc.start()
            c = svc.client()
            self.assertEqual(c.get("/_test/export")[1], exp)
            self.assertEqual(c.post("/plans", {"day": 2, "slots": 5}, OPS, "p1")[1]["plan"]
                             ["upgrades"], [])                       # frozen
            self.assertEqual(c.post("/plans", {"day": 3, "slots": 5}, OPS, "p2")[1]["plan"]
                             ["upgrades"], [{"deployment_id": "d3", "ecosystem": "crane",
                                             "package": "libz", "version": "1.0-3"}])  # not yanked 1.0-2
            other = ServiceProcess().start()
            try:
                c2 = other.client()
                self.assertEqual(c2.post("/_test/import", exp)[0], 204)
                self.assertEqual(c2.get("/_test/export")[1], exp)
            finally:
                other.stop()
        finally:
            svc.stop()


if __name__ == "__main__":
    unittest.main()
