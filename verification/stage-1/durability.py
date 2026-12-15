#!/usr/bin/env python3
"""Durability across a container restart, including SIGKILL mid-storm (spec §2, §12).
  python3 -I durability.py BASE write STATEFILE SECONDS   # reset, then 50 writers until SECONDS pass; log every acknowledged answer
  python3 -I durability.py BASE verify STATEFILE          # after restart: every acknowledged answer is still true
"""
import http.client
import json
import sys
import threading
import time
import uuid
from urllib.parse import urlparse

BASE, PHASE, STATE = sys.argv[1], sys.argv[2], sys.argv[3]
U = urlparse(BASE)
TOK = {"feed": "dur-feed", "scanner": "dur-scan", "ops": "dur-ops", "t1": "dur-t1"}
RESET = {"teams": [{"team_id": "t1", "token": TOK["t1"]}],
         "deployments": [{"deployment_id": f"dd{i:03d}", "team_id": "t1", "criticality": 1 + i % 5, "windows": [0, 1, 2, 3, 4, 5, 6]}
                         for i in range(300)],
         "feed_token": TOK["feed"], "scanner_token": TOK["scanner"], "ops_token": TOK["ops"]}


_tl = threading.local()


def req(m, p, body, tok, key, timeout=5):
    """keep-alive per thread (a new connection per request exhausts host ports at 50 writers)"""
    h = {"Content-Type": "application/json", "Authorization": "Bearer " + TOK[tok]}
    if key:
        h["Idempotency-Key"] = key
    c = getattr(_tl, "c", None)
    if c is None:
        c = _tl.c = http.client.HTTPConnection(U.hostname, U.port, timeout=timeout)
    try:
        c.request(m, p, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        data = r.read()
        if (r.getheader("Connection") or "").lower() == "close":
            c.close()
            _tl.c = None
        return r.status, data
    except Exception:
        c.close()
        _tl.c = None
        raise


def write(seconds):
    c = http.client.HTTPConnection(U.hostname, U.port, timeout=10)
    c.request("POST", "/_test/reset", body=json.dumps(RESET), headers={"Content-Type": "application/json"})
    assert c.getresponse().status == 204
    for i, v in enumerate(["1.0.0", "2.0.0"]):
        st, b = req("POST", "/releases", {"package": "base", "version": v, "day": 5}, "feed", "base" + v)
        assert st == 201, (st, b)
    st, b = req("POST", "/advisories", {"advisory_id": "BASEADV", "package": "base", "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                        "severity": 95, "likelihood": 9, "day": 5}, "feed", "baseadv")
    assert st == 201, (st, b)
    out = open(STATE, "w")
    lock = threading.Lock()
    stop = time.time() + seconds
    counter = iter(range(10 ** 9))
    stats = {"acked": 0, "errors": 0, "5xx": 0}

    def worker(wid):
        while time.time() < stop:
            with lock:
                n = next(counter)
            kind = n % 3
            if kind == 2 and n // 3 < 300:
                p, body, tok = f"/deployments/dd{n // 3:03d}/scans", {"day": 5, "packages": [{"package": "base", "version": "1.0.0"}]}, "scanner"
            elif kind == 1:
                p, body, tok = "/advisories", {"advisory_id": f"ADV{n}", "package": "base", "ranges": [{"introduced": "1.0.0", "fixed": None}],
                                               "severity": n % 101, "likelihood": n % 1001, "day": 5}, "feed"
            else:
                p, body, tok = "/releases", {"package": "dur", "version": f"1.0.{n}", "day": 5}, "feed"
            key = uuid.uuid4().hex
            try:
                st, raw = req("POST", p, body, tok, key)
            except Exception:
                with lock:
                    stats["errors"] += 1
                time.sleep(0.05)
                continue
            if st >= 500:
                with lock:
                    stats["5xx"] += 1
                continue
            with lock:
                stats["acked"] += 1
                out.write(json.dumps({"p": p, "body": body, "tok": tok, "key": key, "st": st, "raw": raw.decode()}) + "\n")
                out.flush()

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(50)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    out.close()
    print(f"write: acknowledged {stats['acked']}, connection errors {stats['errors']}, 5xx answers {stats['5xx']}")
    print(("PASS" if not stats["5xx"] else "FAIL") + f" no 5xx answers during the write storm ({stats['5xx']})")


def verify():
    fails = 0
    rows = [json.loads(l) for l in open(STATE)]
    bad = []
    for r in rows:
        st, raw = req("POST", r["p"], r["body"], r["tok"], r["key"])
        if st != r["st"] or json.loads(raw or b"null") != json.loads(r["raw"] or "null"):
            bad.append((r["p"], r["body"], r["st"], r["raw"][:100], st, raw[:100]))
    print(("PASS" if not bad else "FAIL") + f" {len(rows)} acknowledged answers repeated after restart: {len(bad)} differ {bad[:3]}")
    fails += bool(bad)
    lost = []
    for r in rows:
        if r["st"] not in (200, 201):
            continue
        if r["p"] == "/releases":
            st, raw = req("POST", "/releases", r["body"], "feed", uuid.uuid4().hex)
            if st != 409 or b"already_released" not in raw:
                lost.append((r["body"], st, raw[:80]))
        elif r["p"] == "/advisories":
            st, raw = req("GET", f"/advisories/{r['body']['advisory_id']}", None, "ops", None)
            if st != 200 or json.loads(raw) != json.loads(r["raw"]):
                lost.append((r["body"]["advisory_id"], st, raw[:80]))
        else:
            st, raw = req("GET", r["p"].rsplit("/", 1)[0], None, "ops", None)
            if st != 200 or json.loads(raw) != json.loads(r["raw"]):
                lost.append((r["p"], st, raw[:80]))
    print(("PASS" if not lost else "FAIL") + f" acknowledged writes present after restart (fresh-key release -> already_released, records equal): {len(lost)} lost {lost[:3]}")
    fails += bool(lost)
    st, raw = req("POST", "/releases", {"package": "dur", "version": "9.9.9", "day": 4}, "feed", uuid.uuid4().hex)
    ok = st == 409 and b"stale_time" in raw
    print(("PASS" if ok else "FAIL") + f" highest accepted day (5) survived restart: day 4 -> {st} {raw[:80]!r}")
    fails += not ok
    st, raw = req("GET", "/summary", None, "ops", None)
    print(f"INFO summary after restart: {st} {raw[:200]!r}")
    st, raw = req("POST", "/releases", {"package": "dur", "version": "9.9.9", "day": 5}, "feed", uuid.uuid4().hex)
    ok = st == 201
    print(("PASS" if ok else "FAIL") + f" service accepts new writes after restart: {st}")
    fails += not ok
    sys.exit(1 if fails else 0)


if PHASE == "write":
    write(float(sys.argv[4]))
else:
    verify()
