"""Stage 4 over HTTP: amendments and withdrawals, flags with `since`, late scans, `known`,
acceptances (records, the plan and validation), durability, export and the stage-3 takeover.

    python3.12 -m unittest tests.test_stage4 -v
"""
from __future__ import annotations

import os
import unittest

from tests.client import ROOT, ServiceProcess
from tests.test_api import FEED, OPS, RESET, SCAN, T1, T2
from tests.test_stage3 import S3, rng

STAGE3 = os.path.join(os.path.dirname(ROOT), "stage-3")


class S4(S3):
    def amend(self, aid, body, key=None, token=FEED):
        return self.c.post(f"/advisories/{aid}/amendments", body, token, key or self.key())

    def withdraw(self, aid, day, key=None, token=FEED):
        return self.c.post(f"/advisories/{aid}/withdrawal", {"day": day}, token,
                           key or self.key())

    def flag(self, aid, body, key=None):
        return self.c.post(f"/advisories/{aid}/exploited", body, FEED, key or self.key())

    def accept(self, body, token=OPS, key=None):
        return self.c.post("/acceptances", body, token, key or self.key())

    def pairs(self, q=""):
        return {(e["deployment_id"], e["advisory_id"]): e
                for e in self.get("/exposures" + q)["exposures"]}

    def world(self):
        """libz 1.0.0 to 1.4.0 released; d1 runs 1.0.0 from day 1; A1 covers below 1.3.0."""
        for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"):
            self.assertEqual(self.rel("libz", v)[0], 201)
        self.assertEqual(self.scan("d1", [("libz", "1.0.0")], 1)[0], 200)
        st, b = self.adv("A1", "libz", [rng("1.0.0", "1.3.0")], sev=50, day=2)
        self.assertEqual(st, 201, b)


class TestAmendWithdraw(S4):
    def test_spec_example_and_records(self):
        self.world()
        st, b = self.amend("A1", {"day": 12, "ranges": [rng("1.0.0", "1.3.0")], "severity": 85})
        self.assertEqual(st, 200, b)
        a = b["advisory"]
        self.assertEqual((a["severity"], a["amended_day"], a["withdrawn_day"]), (85, 12, None))
        self.assertEqual(self.get("/advisories/A1")["advisory"], a)
        # fix_by moves with the severity on the day read
        e = self.pairs()[("d1", "A1")]
        self.assertEqual(e["opened_day"], 2)
        e11 = self.pairs("?as_of=11")[("d1", "A1")]
        self.assertNotEqual(e["fix_by"], e11["fix_by"])
        st, b = self.withdraw("A1", 14)
        self.assertEqual(st, 200, b)
        self.assertEqual(b["advisory"]["withdrawn_day"], 14)
        self.assertEqual(self.pairs(), {})
        self.assertIn(("d1", "A1"), self.pairs("?as_of=13"))
        self.assertEqual(self.get("/summary")["open_exposures"], 0)
        for r in (self.amend("A1", {"day": 15, "severity": 10}), self.withdraw("A1", 15),
                  self.flag("A1", {"day": 15})):
            self.err(r, 409, "withdrawn")

    def test_amended_ranges_open_and_close(self):
        self.world()
        self.assertEqual(self.amend("A1", {"day": 3, "ranges": [rng("1.1.0", None)]})[0], 200)
        self.assertEqual(self.pairs(), {})
        self.assertEqual(self.scan("d1", [("libz", "1.2.0")], 4)[0], 200)
        self.assertEqual(self.pairs()[("d1", "A1")]["opened_day"], 4)
        self.assertEqual(self.amend("A1", {"day": 5, "severity": 90})[0], 200)
        self.assertEqual(self.pairs()[("d1", "A1")]["opened_day"], 4)
        self.assertIn(("d1", "A1"), self.pairs("?as_of=2"))
        self.assertNotIn(("d1", "A1"), self.pairs("?as_of=3"))

    def test_validation(self):
        self.world()
        for body in ({"day": 3}, {"day": 3, "ranges": []}, {"day": 3, "severity": 101},
                     {"day": 3, "ranges": [rng("x!", None)]}, {"day": -1, "severity": 1},
                     {"day": 3, "severity": 1, "extra": 1}, [], {"severity": 1}):
            self.err(self.amend("A1", body), 422, "validation_failed")
        self.err(self.amend("A9", {"day": 3, "severity": 1}), 404, "not_found")
        self.err(self.withdraw("A9", 3), 404, "not_found")
        self.err(self.amend("A1", {"day": 3, "severity": 1}, token=OPS), 403, "forbidden")
        self.err(self.amend("A1", {"day": 1, "severity": 1}), 409, "stale_time")
        self.err(self.c.post("/advisories/A1/withdrawal", {"day": 3, "x": 1}, FEED, "w1"),
                 422, "validation_failed")

    def test_idempotent(self):
        self.world()
        r1 = self.amend("A1", {"day": 3, "severity": 70}, key="am")
        self.assertEqual(self.amend("A1", {"day": 3, "severity": 70}, key="am"), r1)
        self.err(self.amend("A1", {"day": 3, "severity": 71}, key="am"), 409,
                 "idempotency_key_reuse")
        w1 = self.withdraw("A1", 4, key="wd")
        self.assertEqual(self.withdraw("A1", 4, key="wd"), w1)


class TestFlags(S4):
    def test_spec_example(self):
        self.world()
        self.assertEqual(self.scan("d1", [("libz", "1.0.0")], 30)[0], 200)
        st, b = self.flag("A1", {"day": 30, "since": 24})
        self.assertEqual((st, b["advisory"]["exploited_day"]), (200, 24))
        self.assertTrue(self.pairs("?as_of=24")[("d1", "A1")]["exploited"])
        self.assertFalse(self.pairs("?as_of=23")[("d1", "A1")]["exploited"])
        # known before the flag: not exploited then
        self.assertFalse(self.pairs("?as_of=24&known=29")[("d1", "A1")]["exploited"])
        self.assertTrue(self.pairs("?as_of=24&known=30")[("d1", "A1")]["exploited"])

    def test_since_rules(self):
        self.world()
        for since in (-1, 6, "3", 1.5, None, True):
            self.err(self.flag("A1", {"day": 5, "since": since}), 422, "validation_failed")
        self.err(self.flag("A1", {"day": 5, "since": 1}), 409, "before_publication")
        st, b = self.flag("A1", {"day": 5})
        self.assertEqual(b["advisory"]["exploited_day"], 5)


class TestLateScans(S4):
    def test_late_scan_changes_the_past(self):
        self.world()
        self.assertEqual(self.scan("d1", [("libz", "1.4.0")], 10)[0], 200)
        self.assertEqual(self.pairs(), {})
        self.assertEqual(self.plan(20, 0), [])           # the highest day is now 20
        before = self.get("/exposures?as_of=15")
        self.assertEqual(before["exposures"], [])
        # a scan of day 6 says d1 ran 1.3.0 from 6 to 10: A1 closed on day 6, not 10
        self.assertIn(("d1", "A1"), self.pairs("?as_of=5"))
        self.assertIn(("d1", "A1"), self.pairs("?as_of=7"))
        self.assertEqual(self.scan("d1", [("libz", "1.3.0")], 6)[0], 200)
        self.assertNotIn(("d1", "A1"), self.pairs("?as_of=7"))
        self.assertIn(("d1", "A1"), self.pairs("?as_of=5"))
        # as known at the end of day 19, before the plan of day 20 and the late scan
        self.assertIn(("d1", "A1"), self.pairs("?as_of=7&known=19"))
        self.assertNotIn(("d1", "A1"), self.pairs("?as_of=7&known=20"))
        dep = self.get("/deployments/d1")["deployment"]
        self.assertEqual((dep["last_scan_day"], dep["packages"][0]["version"]), (10, "1.4.0"))
        self.assertEqual(self.get("/deployments/d1?as_of=8")["deployment"]["last_scan_day"], 6)
        # a late scan that is the latest of the deployment changes what it runs now
        self.assertEqual(self.scan("d1", [("libz", "1.1.0")], 15)[0], 200)
        e = self.pairs()[("d1", "A1")]
        self.assertEqual((e["opened_day"], e["version"]), (15, "1.1.0"))
        self.assertEqual(self.get("/deployments/d1")["deployment"]["last_scan_day"], 15)

    def test_stale_bounds(self):
        self.world()
        self.assertEqual(self.plan(20, 0), [])
        self.err(self.scan("d1", [("libz", "1.0.0")], 5), 409, "stale_time")
        self.assertEqual(self.scan("d1", [("libz", "1.0.0")], 6)[0], 200)
        self.err(self.adv("A2", "libz", [rng(None, None)], day=19), 409, "stale_time")


class TestKnown(S4):
    def test_validation(self):
        self.world()
        self.assertEqual(self.plan(9, 0), [])
        for q in ("?known=5", "?as_of=3&known=2", "?as_of=3&known=10", "?as_of=3&known=x",
                  "?as_of=3&known="):
            for p in ("/exposures", "/summary"):
                self.err(self.c.get(p + q, OPS), 422, "validation_failed")
        self.err(self.c.get("/summary?as_of=10&known=x", OPS), 422, "validation_failed")
        for p in ("/exposures", "/summary"):
            self.assertEqual(self.c.get(p + "?as_of=3&known=9", OPS)[0], 200)
            self.assertEqual(self.c.get(p + "?as_of=3&known=3", OPS)[0], 200)

    def test_summary_known(self):
        self.world()
        self.assertEqual(self.plan(9, 0), [])
        self.assertEqual(self.scan("d1", [("libz", "1.4.0")], 4)[0], 200)
        self.assertEqual(self.get("/summary?as_of=5")["open_exposures"], 0)
        self.assertEqual(self.get("/summary?as_of=5&known=8")["open_exposures"], 1)
        self.assertEqual(self.get("/summary?as_of=5&known=9")["open_exposures"], 0)


class TestAcceptances(S4):
    def test_spec_example_records_and_weight(self):
        self.world()
        st, b = self.accept({"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 12},
                            token=T1)
        self.assertEqual((st, b), (201, {"acceptance": {"deployment_id": "d1",
                                                        "advisory_id": "A1", "from": 12,
                                                        "until": 40}}))
        self.assertEqual(self.pairs()[("d1", "A1")]["accepted_until"], 40)
        self.assertIsNone(self.pairs("?as_of=11")[("d1", "A1")]["accepted_until"])
        self.assertEqual(self.get("/summary")["risk"], 0)
        self.assertGreater(self.get("/summary?as_of=11")["risk"], 0)
        # past fix_by while accepted: not overdue, weight 0; after `until` it counts again
        self.assertEqual(self.plan(41, 0), [])
        e = self.pairs()[("d1", "A1")]
        self.assertEqual((e["accepted_until"], e["overdue"]), (None, 41 > e["fix_by"]))
        self.assertEqual(self.pairs("?as_of=40")[("d1", "A1")]["accepted_until"], 40)

    def test_errors(self):
        self.world()
        ok = {"deployment_id": "d1", "advisory_id": "A1", "until": 5, "day": 5}
        self.err(self.accept(dict(ok, until=4)), 422, "validation_failed")
        self.err(self.accept(dict(ok, extra=1)), 422, "validation_failed")
        self.err(self.accept(dict(ok, deployment_id="d9")), 404, "not_found")
        self.err(self.accept(ok, token=T2), 404, "not_found")
        self.err(self.accept(ok, token=FEED), 403, "forbidden")
        self.err(self.accept(dict(ok, advisory_id="A9")), 409, "not_exposed")
        self.err(self.accept(dict(ok, deployment_id="d2")), 409, "not_exposed")
        self.err(self.accept(dict(ok, day=1)), 409, "stale_time")
        r = self.accept(ok, key="acc")
        self.assertEqual(r[0], 201)
        self.assertEqual(self.accept(ok, key="acc"), r)
        self.err(self.accept(dict(ok, until=6), key="acc"), 409, "idempotency_key_reuse")

    def test_plan_leaves_accepted_off(self):
        self.world()
        self.assertEqual(self.accept({"deployment_id": "d1", "advisory_id": "A1", "until": 5,
                                      "day": 3})[0], 201)
        self.assertEqual(self.plan(3, 5), [])            # d1 has a window on day 3
        ups = self.plan(7, 5)                              # day 7 = weekday 0, not accepted
        self.assertEqual([u["deployment_id"] for u in ups], ["d1"])


class TestDurabilityAndExport(S4):
    def history(self):
        self.world()
        self.amend("A1", {"day": 4, "severity": 80})
        self.flag("A1", {"day": 5, "since": 3})
        self.accept({"deployment_id": "d1", "advisory_id": "A1", "until": 9, "day": 6})
        self.adv("A2", "libz", [rng("1.0.0", None)], day=8)
        self.scan("d1", [("libz", "1.3.0")], 12)
        self.scan("d1", [("libz", "1.2.0")], 7)            # late
        self.withdraw("A2", 13)

    def paths(self):
        return [f"/exposures?as_of={d}" for d in range(14)] + \
            [f"/summary?as_of={d}&known={k}" for d in range(14) for k in range(d, 14)] + \
            [f"/exposures?as_of={d}&known=12" for d in range(13)] + \
            ["/advisories/A1", "/advisories/A2", "/deployments/d1", "/summary"]

    def test_kill_export_import(self):
        self.history()
        before = {p: self.get(p) for p in self.paths()}
        self.svc.kill()
        self.svc.start()
        self.assertEqual({p: self.get(p) for p in self.paths()}, before)
        doc = self.c.get("/_test/export")[1]
        self.assertEqual(doc["version"], 4)
        other = ServiceProcess().start()
        try:
            c2 = other.client()
            self.assertEqual(c2.post("/_test/import", doc)[0], 204)
            self.assertEqual({p: c2.get(p, OPS)[1] for p in self.paths()}, before)
            other.kill()
            other.start()
            c2 = other.client()
            self.assertEqual({p: c2.get(p, OPS)[1] for p in self.paths()}, before)
            self.assertEqual(c2.get("/_test/export")[1], doc)
        finally:
            other.stop()


class TestStage3Takeover(S4):
    @unittest.skipUnless(os.path.isdir(STAGE3), "stage-3 service not present")
    def test_import_stage3_export(self):
        old = ServiceProcess(root=STAGE3).start()
        new = ServiceProcess().start()
        try:
            c1 = old.client()
            c1.post("/_test/reset", RESET)
            for v in ("1.0.0", "1.3.0"):
                c1.post("/releases", {"package": "libz", "version": v, "day": 0}, FEED, "r" + v)
            r_scan = c1.post("/deployments/d1/scans", {"day": 1, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCAN, "s1")
            c1.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                    "ranges": [rng(None, "1.3.0")], "severity": 50,
                                    "likelihood": 1, "day": 2}, FEED, "a1")
            c1.post("/deployments/d2/scans", {"day": 4, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCAN, "s2")
            c1.post("/deployments/d2/scans", {"day": 6, "packages": [
                {"package": "libz", "version": "1.3.0"}]}, SCAN, "s3")
            c1.post("/plans", {"day": 9, "slots": 0}, OPS, "p1")
            doc = c1.get("/_test/export")[1]
            self.assertEqual(doc["version"], 3)
            paths = [f"/exposures?as_of={d}" for d in range(10)] + \
                [f"/summary?as_of={d}" for d in range(10)] + ["/exposures", "/summary",
                                                              "/deployments/d1"]
            want = {p: c1.get(p, OPS)[1] for p in paths}
            c2 = new.client()
            self.assertEqual(c2.post("/_test/import", doc)[0], 204)
            got = {p: c2.get(p, OPS)[1] for p in paths}
            for p in paths:
                for e in got[p].get("exposures", []):
                    self.assertIsNone(e.pop("accepted_until"))
            got["/deployments/d1"] = want["/deployments/d1"] | {}
            self.assertEqual(got, want)
            # a response completed before the export is repeated exactly
            self.assertEqual(c2.post("/deployments/d1/scans", {"day": 1, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCAN, "s1"), r_scan)
            # scans before the document's last day are stale; known starts there
            st, b = c2.post("/deployments/d1/scans", {"day": 8, "packages": []}, SCAN, "s9")
            self.assertEqual((st, b["error"]["code"]), (409, "stale_time"))
            self.assertEqual(c2.get("/summary?as_of=3&known=8", OPS)[0], 422)
            self.assertEqual(c2.get("/summary?as_of=3&known=9", OPS)[0], 200)
            self.assertEqual(c2.post("/deployments/d1/scans", {"day": 9, "packages": []}, SCAN,
                                     "s10")[0], 200)
            # amendments and acceptances work on imported state
            st, b = c2.post("/advisories/A1/amendments", {"day": 10, "severity": 90}, FEED, "m1")
            self.assertEqual((st, b["advisory"]["amended_day"]), (200, 10))
        finally:
            old.stop()
            new.stop()


if __name__ == "__main__":
    unittest.main()
