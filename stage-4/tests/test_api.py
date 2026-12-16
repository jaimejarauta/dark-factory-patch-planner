"""HTTP behaviour of the service, against the stage 1 spec (records as stage 2 shows them). Run from stage-1/:

    python3.12 -m unittest tests.test_api -v
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
import unittest

from tests.client import ServiceProcess

RESET = {
    "teams": [{"team_id": "t1", "token": "tok-t1"}, {"team_id": "t2", "token": "tok-t2"}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 1, "windows": [1]},
        {"deployment_id": "d3", "team_id": "t2", "criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6]},
    ],
    "feed_token": "tok-feed", "scanner_token": "tok-scan", "ops_token": "tok-ops",
}
FEED, SCAN, OPS, T1, T2 = "tok-feed", "tok-scan", "tok-ops", "tok-t1", "tok-t2"


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.svc = ServiceProcess().start()
        cls.c = cls.svc.client()

    @classmethod
    def tearDownClass(cls):
        cls.svc.stop()

    def setUp(self):
        self.n = 0
        st, _ = self.c.post("/_test/reset", RESET)
        self.assertEqual(st, 204)

    def key(self):
        self.n += 1
        return f"k{self.n}-{self.id()}"

    def rel(self, pkg, ver, day=0, key=None):
        return self.c.post("/releases", {"package": pkg, "version": ver, "day": day},
                           FEED, key or self.key())

    def adv(self, aid, pkg, ranges, sev=50, lik=100, day=0, key=None):
        return self.c.post("/advisories", {"advisory_id": aid, "package": pkg, "ranges": ranges,
                                           "severity": sev, "likelihood": lik, "day": day},
                           FEED, key or self.key())

    def scan(self, dep, pkgs, day, key=None):
        return self.c.post(f"/deployments/{dep}/scans",
                           {"day": day, "packages": [{"package": p, "version": v}
                                                     for p, v in pkgs]},
                           SCAN, key or self.key())

    def exposures(self, token=OPS, q=""):
        st, b = self.c.get("/exposures" + q, token)
        self.assertEqual(st, 200, b)
        return b

    def err(self, resp, status, code):
        st, b = resp
        self.assertEqual(st, status, b)
        self.assertEqual(b["error"]["code"], code, b)
        self.assertIsInstance(b["error"]["message"], str)


class TestBasics(Base):
    def test_health(self):
        self.assertEqual(self.c.get("/health")[0], 200)

    def test_reset_invalid_changes_nothing(self):
        self.rel("libz", "1.0.0")
        bad = dict(RESET, extra=1)
        self.err(self.c.post("/_test/reset", bad), 422, "validation_failed")
        self.err(self.rel("libz", "1.0.0"), 409, "already_released")  # state kept
        for mutate in (
            lambda r: r["teams"].append({"team_id": "t1", "token": "x"}),
            lambda r: r["deployments"][0].update(criticality=6),
            lambda r: r["deployments"][0].update(windows=[]),
            lambda r: r["deployments"][0].update(windows=[1, 1]),
            lambda r: r["deployments"][0].update(windows=[7]),
            lambda r: r["deployments"][0].update(team_id="nope"),
            lambda r: r.update(ops_token="tok-feed"),
            lambda r: r.update(ops_token=""),
            lambda r: r.pop("scanner_token"),
            lambda r: r["deployments"][0].update(criticality=True),
        ):
            r = json.loads(json.dumps(RESET))
            mutate(r)
            self.err(self.c.post("/_test/reset", r), 422, "validation_failed")

    def test_auth_and_permissions(self):
        body = {"package": "libz", "version": "1.0.0", "day": 0}
        self.err(self.c.post("/releases", body, None, "k"), 401, "unauthenticated")
        self.err(self.c.post("/releases", body, "nope", "k"), 401, "unauthenticated")
        self.err(self.c.post("/releases", body, OPS, "k"), 403, "forbidden")
        self.err(self.c.post("/releases", body, T1, "k"), 403, "forbidden")
        self.err(self.c.get("/summary", FEED), 403, "forbidden")
        self.err(self.c.get("/summary", T1), 403, "forbidden")
        self.err(self.c.get("/exposures", SCAN), 403, "forbidden")
        self.err(self.c.get("/deployments/d1", FEED), 403, "forbidden")
        # check order: permission before path ids before body
        self.err(self.c.post("/deployments/nope/scans", {"bad": 1}, OPS, "k"), 403, "forbidden")
        self.err(self.c.post("/deployments/nope/scans", {"bad": 1}, SCAN, "k"), 404, "not_found")
        self.err(self.c.post("/deployments/d1/scans", {"bad": 1}, SCAN, None), 422,
                 "validation_failed")

    def test_unknown_route_and_method(self):
        self.err(self.c.get("/nope", OPS), 404, "not_found")
        st, b = self.c.request("DELETE", "/releases", token=FEED)
        self.assertEqual(st, 405)
        st, _ = self.c.request("PATCH", "/summary", token=OPS)
        self.assertEqual(st, 405)
        st, _ = self.c.request("FOO", "/summary", token=OPS)
        self.assertEqual(st, 405)
        st, _ = self.c.request("PUT", "/_test/reset", body=RESET)
        self.assertEqual(st, 405)


class TestReleasesAdvisories(Base):
    def test_release(self):
        st, b = self.rel("libz", "1.2.0", day=0)
        self.assertEqual(st, 201)
        self.assertEqual(b, {"release": {"ecosystem": "plain", "package": "libz", "version": "1.2.0",
                                          "day": 0, "requires": []}})
        self.err(self.rel("libz", "1.2.0", day=1), 409, "already_released")

    def test_versions(self):
        for bad in ("1.2", "01.2.3", "1.2.3.4", "1.2.x", "1234567890.0.0", " 1.2.3", "1.2.3\n",
                    "-1.0.0", "1..2", "", "١.2.3", 1, None):
            self.err(self.rel("libz", bad), 422, "validation_failed")
        self.assertEqual(self.rel("libz", "0.0.0")[0], 201)
        self.assertEqual(self.rel("libz", "999999999.0.10")[0], 201)

    def test_bad_names_and_types(self):
        self.err(self.rel("LibZ", "1.0.0"), 422, "validation_failed")
        self.err(self.rel("-libz", "1.0.0"), 422, "validation_failed")
        self.err(self.rel("libz", "1.0.0", day=-1), 422, "validation_failed")
        self.err(self.rel("libz", "1.0.0", day=1.0), 422, "validation_failed")
        self.err(self.rel("libz", "1.0.0", day="1"), 422, "validation_failed")
        self.err(self.c.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0,
                                           "x": 1}, FEED, "kx"), 422, "validation_failed")
        self.err(self.c.post("/releases", [1], FEED, "ky"), 422, "validation_failed")

    def test_stale(self):
        self.rel("libz", "1.0.0", day=5)
        self.err(self.rel("libz", "1.1.0", day=4), 409, "stale_time")
        self.assertEqual(self.rel("libz", "1.1.0", day=5)[0], 201)
        # a refused request does not raise the day
        self.err(self.rel("libz", "1.1.0", day=9), 409, "already_released")
        self.assertEqual(self.c.get("/summary", OPS)[1]["day"], 5)

    def test_advisory(self):
        st, b = self.adv("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}], 75, 120, 3)
        self.assertEqual(st, 201)
        self.assertEqual(b, {"advisory": {
            "advisory_id": "A1", "ecosystem": "plain", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "published_day": 3, "exploited_day": None,
            "amended_day": None, "withdrawn_day": None}})
        self.err(self.adv("A1", "libz", [{"introduced": None, "fixed": None}], day=3), 409,
                 "already_exists")
        self.assertEqual(self.c.get("/advisories/A1", OPS), (200, b))
        self.err(self.c.get("/advisories/A2", OPS), 404, "not_found")
        self.err(self.c.get("/advisories/A1", FEED), 403, "forbidden")
        st, b2 = self.c.post("/advisories/A1/exploited", {"day": 9}, FEED, "e1")
        self.assertEqual(st, 200)
        self.assertEqual(b2["advisory"]["exploited_day"], 9)
        self.err(self.c.post("/advisories/A1/exploited", {"day": 9}, FEED, "e2"), 409,
                 "already_exploited")
        self.err(self.c.post("/advisories/AX/exploited", {"day": 9}, FEED, "e3"), 404,
                 "not_found")

    def test_advisory_validation(self):
        r = {"introduced": "1.0.0", "fixed": "1.2.0"}
        for args in ((r,) * 0, (r,) * 11):
            self.err(self.adv("A1", "libz", list(args)), 422, "validation_failed")
        for rr in ({"introduced": "1.2.0", "fixed": "1.2.0"},
                   {"introduced": "1.3.0", "fixed": "1.2.0"},
                   {"introduced": "1.0.0"},
                   {"introduced": "1.0.0", "fixed": None, "x": 1},
                   {"introduced": "1.0", "fixed": None}):
            self.err(self.adv("A1", "libz", [rr]), 422, "validation_failed")
        self.err(self.adv("A1", "libz", [r], sev=101), 422, "validation_failed")
        self.err(self.adv("A1", "libz", [r], lik=1001), 422, "validation_failed")
        self.err(self.adv("A 1", "libz", [r]), 422, "validation_failed")
        self.assertEqual(self.adv("A1", "libz", [r], sev=0, lik=0)[0], 201)


class TestScansExposures(Base):
    def setUp(self):
        super().setUp()
        for v in ("1.0.0", "1.1.0", "1.2.0", "1.10.0", "2.0.0"):
            self.rel("libz", v)
        self.rel("ssl", "3.0.0")

    def test_scan_record(self):
        st, b = self.c.get("/deployments/d1", T1)
        self.assertEqual(b["deployment"], {"deployment_id": "d1", "team_id": "t1",
                                           "criticality": 3, "windows": [0, 3],
                                           "packages": [], "last_scan_day": None})
        st, b = self.scan("d1", [("ssl", "3.0.0"), ("libz", "1.0.0")], 4)
        self.assertEqual(st, 200)
        self.assertEqual(b["deployment"]["packages"],
                         [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
                          {"ecosystem": "plain", "package": "ssl", "version": "3.0.0"}])
        self.assertEqual(b["deployment"]["last_scan_day"], 4)
        self.err(self.c.get("/deployments/d1", T2), 404, "not_found")
        self.err(self.c.get("/deployments/zz", OPS), 404, "not_found")
        self.assertEqual(self.c.get("/deployments/d1", OPS)[0], 200)
        self.err(self.scan("d1", [("libz", "1.0.0"), ("libz", "1.1.0")], 4), 422,
                 "validation_failed")
        self.err(self.scan("d1", [("libz", "9.0.0")], 4), 409, "unknown_release")
        self.err(self.scan("d1", [("nopkg", "1.0.0")], 4), 409, "unknown_release")
        st, b = self.scan("d1", [], 5)
        self.assertEqual(b["deployment"]["packages"], [])

    def test_exposure_lifecycle(self):
        self.scan("d1", [("libz", "1.0.0")], 4)
        self.adv("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}], 75, day=4)
        self.adv("A0", "libz", [{"introduced": None, "fixed": "1.1.0"}], 95, day=5)
        self.adv("A9", "libz", [{"introduced": "2.0.0", "fixed": None}], 10, day=5)
        ex = self.exposures()["exposures"]
        self.assertEqual([(e["advisory_id"], e["opened_day"], e["fix_by"]) for e in ex],
                         [("A0", 5, 12), ("A1", 4, 34)])
        self.assertEqual(ex[1], {"deployment_id": "d1", "advisory_id": "A1",
                                 "ecosystem": "plain", "package": "libz",
                                 "version": "1.0.0", "via": ["libz"], "opened_day": 4, "fix_by": 34,
                                 "exploited": False, "overdue": False,
                                  "accepted_until": None})
        # move inside A1's range: A0 closes, A1 stays open with the same fix_by
        self.scan("d1", [("libz", "1.1.0")], 6)
        ex = self.exposures()["exposures"]
        self.assertEqual([(e["advisory_id"], e["version"], e["opened_day"]) for e in ex],
                         [("A1", "1.1.0", 4)])
        # 1.10.0 is newer than 1.2.0: closed
        self.scan("d1", [("libz", "1.10.0")], 7)
        self.assertEqual(self.exposures()["exposures"], [])
        # back into the range: a new exposure
        self.scan("d1", [("libz", "1.0.0")], 8)
        ex = self.exposures()["exposures"]
        self.assertEqual([(e["advisory_id"], e["opened_day"], e["fix_by"]) for e in ex],
                         [("A0", 8, 15), ("A1", 8, 38)])
        # overdue once the accepted day passes fix_by
        self.rel("libz", "3.0.0", day=16)
        ex = self.exposures()["exposures"]
        self.assertEqual([e["overdue"] for e in ex], [True, False])
        # package dropped: closed
        self.scan("d1", [("ssl", "3.0.0")], 16)
        self.assertEqual(self.exposures()["exposures"], [])

    def test_fix_by_bands(self):
        self.scan("d3", [("libz", "1.0.0")], 2)
        for aid, sev in (("a90", 90), ("a89", 89), ("a70", 70), ("a69", 69), ("a40", 40),
                         ("a39", 39), ("a0", 0), ("a100", 100)):
            self.adv(aid, "libz", [{"introduced": None, "fixed": None}], sev, day=2)
        got = {e["advisory_id"]: e["fix_by"] for e in self.exposures()["exposures"]}
        self.assertEqual(got, {"a90": 9, "a100": 9, "a89": 32, "a70": 32, "a69": 92, "a40": 92,
                               "a39": 182, "a0": 182})

    def test_listing_paging_and_scope(self):
        self.scan("d1", [("libz", "1.0.0")], 1)
        self.scan("d2", [("libz", "1.0.0")], 1)
        self.scan("d3", [("libz", "1.0.0")], 1)
        for i in range(5):
            self.adv(f"A{i}", "libz", [{"introduced": None, "fixed": "2.0.0"}], day=1)
        allx = self.exposures(q="?limit=500")
        self.assertFalse(allx["has_more"])
        keys = [(e["deployment_id"], e["advisory_id"]) for e in allx["exposures"]]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(keys), 15)
        got = []
        after = None
        while True:
            q = "?limit=4" + (f"&after={after}" if after else "")
            page = self.exposures(q=q)
            got += [(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]]
            if not page["has_more"]:
                break
            last = page["exposures"][-1]
            after = f"{last['deployment_id']}/{last['advisory_id']}"
        self.assertEqual(got, keys)
        t1 = self.exposures(T1)["exposures"]
        self.assertEqual({e["deployment_id"] for e in t1}, {"d1", "d2"})
        self.assertEqual(len(self.exposures(T2, "?deployment_id=d3")["exposures"]), 5)
        self.err(self.c.get("/exposures?deployment_id=d3", T1), 404, "not_found")
        self.err(self.c.get("/exposures?deployment_id=dx", OPS), 404, "not_found")
        for q in ("limit=0", "limit=501", "limit=x", "limit=", "after=d1", "after=d1/a/b",
                  "after=/A1"):
            self.err(self.c.get("/exposures?" + q, OPS), 422, "validation_failed")
        page = self.exposures(q="?after=d1%2FA4&limit=1")
        self.assertEqual(page["exposures"][0]["deployment_id"], "d2")
        self.assertTrue(page["has_more"])
        # exactly `limit` left: has_more false
        page = self.exposures(q="?after=d3/A0&limit=4")
        self.assertEqual(len(page["exposures"]), 4)
        self.assertFalse(page["has_more"])

    def test_summary_and_changes(self):
        self.scan("d1", [("libz", "1.0.0")], 1)   # criticality 3
        self.scan("d3", [("libz", "1.0.0")], 1)   # criticality 5
        self.adv("A1", "libz", [{"introduced": None, "fixed": "2.0.0"}], 95, day=1)  # fix_by 8
        self.adv("A2", "libz", [{"introduced": None, "fixed": "2.0.0"}], 10, day=1)
        self.assertEqual(self.c.get("/summary", OPS)[1],
                         {"day": 1, "open_exposures": 4, "overdue": 0, "exploited_open": 0,
                          "risk": 3 * 95 + 3 * 10 + 5 * 95 + 5 * 10})
        self.c.post("/advisories/A1/exploited", {"day": 9}, FEED, "x1")
        # day 9 > fix_by 8 for A1: x10 x5
        self.assertEqual(self.c.get("/summary", OPS)[1],
                         {"day": 9, "open_exposures": 4, "overdue": 2, "exploited_open": 2,
                          "risk": 3 * 95 * 50 + 3 * 10 + 5 * 95 * 50 + 5 * 10})
        st, b = self.c.post("/deployments/d1/changes", {"day": 9, "criticality": 1}, OPS, "c1")
        self.assertEqual(st, 200)
        self.assertEqual(b["deployment"]["criticality"], 1)
        self.assertEqual(b["deployment"]["windows"], [0, 3])
        self.assertEqual(self.c.get("/summary", OPS)[1]["risk"],
                         95 * 50 + 10 + 5 * 95 * 50 + 5 * 10)
        st, b = self.c.post("/deployments/d1/changes", {"day": 10, "windows": [6]}, OPS, "c2")
        self.assertEqual(b["deployment"]["windows"], [6])
        ex = [e for e in self.exposures()["exposures"] if e["deployment_id"] == "d1"]
        self.assertEqual([e["fix_by"] for e in ex], [8, 181])
        self.err(self.c.post("/deployments/d1/changes", {"day": 10}, OPS, "c3"), 422,
                 "validation_failed")
        self.err(self.c.post("/deployments/d1/changes", {"day": 10, "criticality": None}, OPS,
                             "c4"), 422, "validation_failed")
        self.err(self.c.post("/deployments/d1/changes", {"day": 10, "windows": [1, 1]}, OPS,
                             "c5"), 422, "validation_failed")
        self.err(self.c.post("/deployments/d9/changes", {"day": 10, "windows": [1]}, OPS,
                             "c6"), 404, "not_found")


class TestTokensPlansRetries(Base):
    def test_tokens(self):
        st, b = self.c.post("/tokens", {"team_id": "t1", "token": "new-t1", "day": 2}, OPS, "a")
        self.assertEqual((st, b), (200, {"token": {"team_id": "t1", "day": 2}}))
        self.err(self.c.get("/exposures", T1), 401, "unauthenticated")
        self.assertEqual(self.c.get("/exposures", "new-t1")[0], 200)
        st, b = self.c.post("/tokens", {"role": "feed", "token": "new-feed", "day": 2}, OPS, "b")
        self.assertEqual((st, b), (200, {"token": {"role": "feed", "day": 2}}))
        self.err(self.rel("libz", "1.0.0"), 401, "unauthenticated")
        for tok in ("tok-t1", "tok-ops", "new-t1", "tok-t2"):
            self.err(self.c.post("/tokens", {"team_id": "t2", "token": tok, "day": 2}, OPS,
                                 "c" + tok), 409, "token_taken")
        self.err(self.c.post("/tokens", {"team_id": "tx", "token": "q", "day": 2}, OPS, "d"),
                 404, "not_found")
        for body in ({"role": "ops", "token": "q", "day": 2},
                     {"role": "feed", "team_id": "t1", "token": "q", "day": 2},
                     {"token": "q", "day": 2},
                     {"team_id": "t1", "token": "", "day": 2},
                     {"team_id": "t1", "token": "q", "day": 2, "x": 1}):
            self.err(self.c.post("/tokens", body, OPS, "e"), 422, "validation_failed")

    def test_keys_survive_token_change(self):
        body = {"package": "libz", "version": "1.0.0", "day": 0}
        st, first = self.c.post("/releases", body, FEED, "same")
        self.c.post("/tokens", {"role": "feed", "token": "feed2", "day": 0}, OPS, "t")
        self.assertEqual(self.c.post("/releases", body, "feed2", "same"), (st, first))

    def test_idempotency(self):
        body = {"package": "libz", "version": "1.0.0", "day": 3}
        r1 = self.c.post("/releases", body, FEED, "k1")
        self.assertEqual(r1[0], 201)
        self.assertEqual(self.c.post("/releases", body, FEED, "k1"), r1)
        # same body, new key: already released
        self.err(self.c.post("/releases", body, FEED, "k2"), 409, "already_released")
        # the refusal is replayed too, even after the release would now be fine
        self.assertEqual(self.c.post("/releases", body, FEED, "k2")[1]["error"]["code"],
                         "already_released")
        self.err(self.c.post("/releases", dict(body, version="1.0.1"), FEED, "k1"), 409,
                 "idempotency_key_reuse")
        self.err(self.c.post("/advisories", {"advisory_id": "A", "package": "libz",
                                             "ranges": [{"introduced": None, "fixed": None}],
                                             "severity": 1, "likelihood": 1, "day": 3},
                             FEED, "k1"), 409, "idempotency_key_reuse")
        # stale refusal stored; repeat recognised before stale_time
        self.rel("libz", "2.0.0", day=10)
        self.assertEqual(self.c.post("/releases", body, FEED, "k1"), r1)
        r3 = self.c.post("/releases", dict(body, version="1.5.0"), FEED, "k3")
        self.err(r3, 409, "stale_time")
        # keys are per caller: ops using k1 elsewhere is fine
        st, _ = self.c.post("/plans", {"day": 10, "slots": 0}, OPS, "k1")
        self.assertEqual(st, 201)
        # missing / bad key
        self.err(self.c.post("/releases", dict(body, day=10), FEED, None), 422,
                 "validation_failed")
        self.err(self.c.post("/releases", dict(body, day=10), FEED, "x" * 201), 422,
                 "validation_failed")
        self.assertEqual(self.c.post("/releases", dict(body, version="3.0.0", day=10), FEED,
                                     "x" * 200)[0], 201)

    def test_concurrent_retries_one_key(self):
        body = {"package": "libz", "version": "1.0.0", "day": 0}
        results = []

        def go():
            results.append(self.c.post("/releases", body, FEED, "racer"))
        threads = [threading.Thread(target=go) for _ in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 50)
        self.assertTrue(all(r == results[0] for r in results), results)
        self.assertEqual(results[0][0], 201)
        exported = self.c.get("/_test/export")[1]
        self.assertEqual(len(exported["state"]["releases"]), 1)

    def test_plans(self):
        for v in ("1.0.0", "1.1.0", "2.0.0"):
            self.rel("libz", v)
        self.scan("d1", [("libz", "1.0.0")], 1)  # windows 0,3
        self.scan("d2", [("libz", "1.0.0")], 1)  # windows 1
        self.scan("d3", [("libz", "1.0.0")], 1)  # every day
        self.adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}], 80, day=1)
        self.adv("A2", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, day=1)
        # day 7: 7 mod 7 = 0 -> d1 and d3
        st, b = self.c.post("/plans", {"day": 7, "slots": 12}, OPS, "p1")
        self.assertEqual(st, 201, b)
        plan = b["plan"]
        self.assertEqual((plan["day"], plan["slots"]), (7, 12))
        ups = plan["upgrades"]
        self.assertEqual({u["deployment_id"] for u in ups}, {"d1", "d3"})
        for u in ups:
            self.assertEqual(u["package"], "libz")
            self.assertIn(u["version"], ("1.1.0", "2.0.0"))
        self.err(self.c.post("/plans", {"day": 7, "slots": 1}, OPS, "p2"), 409,
                 "already_planned")
        self.err(self.c.post("/plans", {"day": 6, "slots": 1}, OPS, "p3"), 409, "stale_time")
        st, b = self.c.post("/plans", {"day": 8, "slots": 1}, OPS, "p4")
        self.assertEqual(len(b["plan"]["upgrades"]), 1)
        st, b = self.c.post("/plans", {"day": 9, "slots": 0}, OPS, "p5")
        self.assertEqual(b["plan"]["upgrades"], [])
        # a plan changes nothing a deployment runs
        self.assertEqual(self.c.get("/deployments/d1", OPS)[1]["deployment"]["packages"],
                         [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}])
        self.err(self.c.post("/plans", {"day": 10, "slots": 1001}, OPS, "p6"), 422,
                 "validation_failed")
        self.assertEqual(self.c.post("/plans", {"day": 7, "slots": 12}, OPS, "p1"), (201, {
            "plan": plan}))


class TestHostileInput(Base):
    def raw(self, data: bytes) -> bytes:
        s = socket.create_connection(("127.0.0.1", self.svc.port), timeout=10)
        s.sendall(data)
        out = b""
        try:
            while True:
                b = s.recv(65536)
                if not b:
                    break
                out += b
                if b"\r\n\r\n" in out:
                    head, _, rest = out.partition(b"\r\n\r\n")
                    n = 0
                    for line in head.split(b"\r\n"):
                        if line.lower().startswith(b"content-length:"):
                            n = int(line.split(b":")[1])
                    if len(rest) >= n:
                        break
        finally:
            s.close()
        return out

    def test_chunked_body(self):
        body = json.dumps({"package": "libz", "version": "1.0.0", "day": 0}).encode()
        chunks = b"".join(b"%x\r\n%s\r\n" % (len(body[i:i + 7]), body[i:i + 7])
                          for i in range(0, len(body), 7)) + b"0\r\n\r\n"
        req = (b"POST /releases HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer tok-feed\r\n"
               b"Idempotency-Key: ch\r\nContent-Type: application/json\r\n"
               b"Transfer-Encoding: chunked\r\n\r\n" + chunks)
        out = self.raw(req)
        self.assertTrue(out.startswith(b"HTTP/1.1 201"), out)
        reset = json.dumps(RESET).encode()
        req = (b"POST /_test/reset HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n"
               b"Content-Type: application/json\r\n\r\n%x\r\n%s\r\n0\r\n\r\n" % (len(reset), reset))
        self.assertTrue(self.raw(req).startswith(b"HTTP/1.1 204"))
        self.assertEqual(self.rel("libz", "1.0.0")[0], 201)  # reset really replaced state

    def test_deep_nesting(self):
        deep = b"[" * 100000 + b"]" * 100000
        for path, tok in (("/releases", FEED), ("/_test/reset", None), ("/_test/import", None)):
            st, b = self.c.request("POST", path, raw=deep, token=tok, key="deep",
                                   headers={"Content-Type": "application/json"})
            self.assertEqual(st, 422, (path, b))
        deep_obj = b'{"a":' * 50000 + b"1" + b"}" * 50000
        st, _ = self.c.request("POST", "/plans", raw=deep_obj, token=OPS, key="d2",
                               headers={"Content-Type": "application/json"})
        self.assertEqual(st, 422)
        self.assertEqual(self.c.get("/health")[0], 200)

    def test_huge_and_malformed(self):
        big = b'{"package": "' + b"a" * (40 * 1024 * 1024) + b'"}'
        st, _ = self.c.request("POST", "/releases", raw=big, token=FEED, key="big",
                               headers={"Content-Type": "application/json"})
        self.assertIn(st, (413, 422))
        big2 = json.dumps({"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}] * 200000})
        st, _ = self.c.request("POST", "/deployments/d1/scans", raw=big2.encode(), token=SCAN,
                               key="big2", headers={"Content-Type": "application/json"})
        self.assertEqual(st, 422)
        for raw in (b"", b"{", b"null", b"[]", b'"x"', b"\xff\xfe", b'{"day": NaN}',
                    b'{"package":"libz","version":"1.0.0","day":0,"day":1}'):
            st, b = self.c.request("POST", "/releases", raw=raw, token=FEED, key="m",
                                   headers={"Content-Type": "application/json"})
            self.assertEqual(st, 422, raw)
        good = json.dumps({"package": "libz", "version": "1.0.0", "day": 0}).encode()
        st, _ = self.c.request("POST", "/releases", raw=good, token=FEED, key="ct",
                               headers={"Content-Type": "text/plain"})
        self.assertEqual(st, 422)
        st, _ = self.c.request("POST", "/releases", raw=good, token=FEED, key="ct2",
                               headers={"Content-Type": "application/json; charset=utf-8"})
        self.assertEqual(st, 201)
        st, _ = self.c.request("POST", "/releases", raw=b"9" * 5000, token=FEED, key="num",
                               headers={"Content-Type": "application/json"})
        self.assertEqual(st, 422)
        self.assertEqual(self.c.get("/health")[0], 200)

    def test_garbage_request_line(self):
        out = self.raw(b"\x00\x01 garbage\r\n\r\n")
        self.assertTrue(out.startswith(b"HTTP/1.1 4") or out.startswith(b"HTTP/1.0 4")
                        or out == b"", out[:80])
        self.assertEqual(self.c.get("/health")[0], 200)

    def test_http_versions_never_5xx(self):
        for line in (b"GET /health HTTP/2.0", b"GET /health HTTP/9.9", b"GET /health HTTP/3",
                     b"GET /health HTTP/1.2", b"GET /health HTTP/0.9", b"GET /health",
                     b"GET /health HTTP/1.1 extra", b"GET /health FOO/1.1",
                     b"GET /health HTTP/1.x"):
            out = self.raw(line + b"\r\nHost: x\r\n\r\n")
            status = out.split(b" ", 2)[1] if out.startswith(b"HTTP/") else b""
            self.assertTrue(status == b"" or not status.startswith(b"5"), (line, out[:60]))
        self.assertEqual(self.c.get("/health")[0], 200)

    def test_keepalive_after_refusal(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.svc.port, timeout=10)
        body = json.dumps({"package": "libz", "version": "1.0.0", "day": 0})
        conn.request("POST", "/releases", body=body, headers={"Authorization": "Bearer bad"})
        r = conn.getresponse()
        r.read()
        self.assertEqual(r.status, 401)
        conn.request("POST", "/releases", body=body,
                     headers={"Authorization": "Bearer tok-feed", "Idempotency-Key": "ka",
                              "Content-Type": "application/json"})
        r = conn.getresponse()
        r.read()
        self.assertEqual(r.status, 201)
        conn.close()


class TestDurability(unittest.TestCase):
    def test_kill_restart_and_transfer(self):
        svc = ServiceProcess().start()
        try:
            c = svc.client()
            self.assertEqual(c.post("/_test/reset", RESET)[0], 204)
            c.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}, FEED, "r1")
            c.post("/releases", {"package": "libz", "version": "2.0.0", "day": 0}, FEED, "r2")
            c.post("/deployments/d3/scans", {"day": 1, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCAN, "s1")
            adv = c.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                         "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                         "severity": 90, "likelihood": 5, "day": 2}, FEED, "a1")
            c.post("/advisories/A1/exploited", {"day": 3}, FEED, "x1")
            c.post("/tokens", {"team_id": "t2", "token": "t2-new", "day": 3}, OPS, "t1")
            plan = c.post("/plans", {"day": 3, "slots": 5}, OPS, "p1")
            stale = c.post("/releases", {"package": "libz", "version": "3.0.0", "day": 1},
                           FEED, "r3")
            self.assertEqual(stale[0], 409)
            before = {p: c.get(p, OPS) for p in ("/summary", "/exposures", "/deployments/d3",
                                                 "/advisories/A1")}
            export1 = c.get("/_test/export")[1]
            svc.kill()
            svc.start()
            c = svc.client()
            for p, r in before.items():
                self.assertEqual(c.get(p, OPS), r, p)
            self.assertEqual(c.get("/exposures", "t2-new")[0], 200)
            self.assertEqual(c.get("/exposures", T2)[0], 401)
            self.assertEqual(c.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                                    "ranges": [{"introduced": None,
                                                                "fixed": "2.0.0"}],
                                                    "severity": 90, "likelihood": 5, "day": 2},
                                    FEED, "a1"), adv)
            self.assertEqual(c.post("/plans", {"day": 3, "slots": 5}, OPS, "p1"), plan)
            self.assertEqual(c.post("/releases", {"package": "libz", "version": "3.0.0",
                                                  "day": 1}, FEED, "r3"), stale)
            self.assertEqual(c.get("/_test/export")[1], export1)
            # state transfer: import into a fresh service
            other = ServiceProcess().start()
            try:
                c2 = other.client()
                self.assertEqual(c2.post("/_test/import", export1)[0], 204)
                for p, r in before.items():
                    self.assertEqual(c2.get(p, OPS), r, p)
                self.assertEqual(c2.post("/plans", {"day": 3, "slots": 5}, OPS, "p1"), plan)
                self.assertEqual(c2.post("/plans", {"day": 3, "slots": 5}, OPS, "p9")[0], 409)
                # survives a kill after import
                other.kill()
                other.start()
                c2 = other.client()
                for p, r in before.items():
                    self.assertEqual(c2.get(p, OPS), r, p)
                # foreign or tampered documents are refused and change nothing
                tampered = json.loads(json.dumps(export1))
                tampered["state"]["max_day"] = 99
                for doc in ({}, {"teams": []}, tampered, dict(export1, version=5), [1]):
                    st, b = c2.post("/_test/import", doc)
                    self.assertEqual(st, 422, b)
                self.assertEqual(c2.get("/summary", OPS), before["/summary"])
            finally:
                other.stop()
        finally:
            svc.stop()


if __name__ == "__main__":
    unittest.main()
