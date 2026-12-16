#!/usr/bin/env python3
"""Durability across a container restart, including SIGKILL mid-storm (spec §2, §12), stage 2:
releases in all four ecosystems (some with requires), advisories, scans, yanks and freezes in the storm;
stage 3: a history over days 0..4 is built first, and every as_of answer for those days must be identical after restart.
stage 4: the history also has an amendment, a late scan, an acceptance and a flag with since; the storm adds amendments,
withdrawals, acceptances and late scans (day 3); as_of answers for days 0..2 and known=4 answers for days 0..4 must survive.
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


def hist_answers(d):
    q = [f"/exposures?limit=500&as_of={d}&known=4", f"/summary?as_of={d}&known=4"]
    if d <= 2:
        q += [f"/exposures?limit=500&as_of={d}", f"/summary?as_of={d}"] + [f"/deployments/dd{i:03d}?as_of={d}" for i in (0, 1, 2, 100, 299)]
    return [req("GET", x, None, "ops", None)[1].decode() for x in q]


def write(seconds):
    c = http.client.HTTPConnection(U.hostname, U.port, timeout=10)
    c.request("POST", "/_test/reset", body=json.dumps(RESET), headers={"Content-Type": "application/json"})
    assert c.getresponse().status == 204
    for i, v in enumerate(["1.0.0", "2.0.0"]):
        st, b = req("POST", "/releases", {"package": "base", "version": v, "day": 0}, "feed", "base" + v)
        assert st == 201, (st, b)
    st, b = req("POST", "/releases", {"package": "app", "version": "1.0.0", "day": 0,
                                      "requires": [{"package": "base", "range": {"introduced": None, "fixed": "2.0.0"}}]}, "feed", "app1")
    assert st == 201, (st, b)
    for i in range(60):
        pk = [{"package": "base", "version": "1.0.0"}] + ([{"package": "app", "version": "1.0.0"}] if i % 2 else [])
        st, b = req("POST", f"/deployments/dd{i:03d}/scans", {"day": 1, "packages": pk}, "scanner", uuid.uuid4().hex)
        assert st == 200, (st, b)
    st, b = req("POST", "/advisories", {"advisory_id": "EARLY", "package": "base", "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                        "severity": 75, "likelihood": 9, "day": 2}, "feed", "early")
    assert st == 201, (st, b)
    st, b = req("POST", "/deployments/dd001/changes", {"day": 3, "criticality": 5, "windows": [3]}, "ops", "chg3")
    assert st == 200, (st, b)
    st, b = req("POST", "/advisories/EARLY/exploited", {"day": 4}, "feed", "expl4")
    assert st == 200, (st, b)
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda i: req("POST", "/releases", {"ecosystem": "heron", "package": "yk", "version": f"0.{i}", "day": 4}, "feed", uuid.uuid4().hex), range(400)))
    assert all(r[0] == 201 for r in rs), [r for r in rs if r[0] != 201][:2]
    st, b = req("POST", "/advisories", {"advisory_id": "BASEADV", "package": "base", "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                        "severity": 95, "likelihood": 9, "day": 4}, "feed", "baseadv")
    assert st == 201, (st, b)
    st, b = req("POST", "/advisories/EARLY/amendments", {"day": 4, "severity": 95}, "feed", "amend4")
    assert st == 200, (st, b)
    st, b = req("POST", "/deployments/dd100/scans", {"day": 2, "packages": [{"package": "base", "version": "1.0.0"}]}, "scanner", "late2")
    assert st == 200, (st, b)
    st, b = req("POST", "/acceptances", {"deployment_id": "dd001", "advisory_id": "EARLY", "until": 9, "day": 4}, "ops", "acc4")
    assert st == 201, (st, b)
    for i in range(100):
        st, b = req("POST", "/advisories", {"advisory_id": f"AM{i:03d}", "package": "base", "ranges": [{"introduced": None, "fixed": None}],
                                            "severity": 50, "likelihood": 1, "day": 4}, "feed", f"am{i}")
        assert st == 201, (st, b)
    st, b = req("POST", "/advisories/AM000/exploited", {"day": 4, "since": 4}, "feed", "since4")
    assert st == 200, (st, b)
    hist = {}
    for d in range(0, 5):
        hist[d] = hist_answers(d)
    json.dump(hist, open(STATE + ".asof.json", "w"))
    out = open(STATE, "w")
    lock = threading.Lock()
    stop = time.time() + seconds
    counter = iter(range(10 ** 9))
    stats = {"acked": 0, "errors": 0, "5xx": 0}

    def worker(wid):
        while time.time() < stop:
            with lock:
                n = next(counter)
            kind = n % 9
            if kind == 5:
                p, body, tok = f"/advisories/AM{(n // 9) % 50:03d}/amendments", {"day": 5, "severity": n % 101}, "feed"
            elif kind == 6:
                p, body, tok = f"/advisories/AM{50 + (n // 9) % 50:03d}/withdrawal", {"day": 5}, "feed"
            elif kind == 7:
                p, body, tok = "/acceptances", {"deployment_id": f"dd{(n // 9) % 60:03d}", "advisory_id": "EARLY", "until": 5 + n % 10, "day": 5}, ["ops", "t1"][n % 2]
            elif kind == 8:
                p, body, tok = f"/deployments/dd{100 + (n // 9) % 200:03d}/scans", {"day": 3, "packages": [{"package": "base", "version": ["1.0.0", "2.0.0"][n % 2]}]}, "scanner"
            elif kind == 2 and n // 9 < 300:
                p, body, tok = f"/deployments/dd{n // 9:03d}/scans", {"day": 5, "packages": [{"package": "base", "version": "1.0.0"}]}, "scanner"
            elif kind == 3:
                p, body, tok = "/freezes", {"deployment_id": f"dd{(n // 9) % 300:03d}", "from": 5 + (n // 9) % 3, "until": 6 + (n // 9) % 9, "day": 5}, "ops"
            elif kind == 4:
                p, body, tok = "/yanks", {"ecosystem": "heron", "package": "yk", "version": f"0.{(n // 9) % 400}", "day": 5}, "feed"
            elif kind == 1:
                p, body, tok = "/advisories", {"advisory_id": f"ADV{n}", "package": "base", "ranges": [{"introduced": "1.0.0", "fixed": None}],
                                               "severity": n % 101, "likelihood": n % 1001, "day": 5}, "feed"
            else:
                eco = ["plain", "wren", "heron", "crane"][(n // 9) % 4]
                p, body, tok = "/releases", {"ecosystem": eco, "package": "dur", "version": f"1.0.{n}", "day": 5}, "feed"
                if n % 2:
                    body["requires"] = [{"package": "dep", "range": {"introduced": None, "fixed": None}}]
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
        elif r["p"] == "/yanks":
            st, raw = req("POST", "/yanks", r["body"], "feed", uuid.uuid4().hex)
            if st != 409 or b"already_yanked" not in raw:
                lost.append((r["body"], st, raw[:80]))
        elif r["p"] in ("/freezes", "/acceptances") or (r["p"].endswith("/scans") and r["body"]["day"] == 3):
            pass  # no read endpoint / later scans supersede; replay above checks the answers
        elif r["p"].endswith("/amendments") or r["p"].endswith("/withdrawal"):
            st, raw = req("GET", r["p"].rsplit("/", 1)[0], None, "ops", None)
            fld = "amended_day" if r["p"].endswith("/amendments") else "withdrawn_day"
            if st != 200 or json.loads(raw)["advisory"].get(fld) != 5:
                lost.append((r["p"], st, raw[:80]))
        elif r["p"] == "/advisories":
            st, raw = req("GET", f"/advisories/{r['body']['advisory_id']}", None, "ops", None)
            if st != 200 or json.loads(raw) != json.loads(r["raw"]):
                lost.append((r["body"]["advisory_id"], st, raw[:80]))
        else:
            st, raw = req("GET", r["p"].rsplit("/", 1)[0], None, "ops", None)
            if st != 200 or json.loads(raw) != json.loads(r["raw"]):
                lost.append((r["p"], st, raw[:80]))
    frozen5 = {r["body"]["deployment_id"] for r in rows if r["p"] == "/freezes" and r["st"] == 201 and r["body"]["from"] <= 5}
    st, raw = req("POST", "/plans", {"day": 5, "slots": 1000}, "ops", uuid.uuid4().hex)
    ups = json.loads(raw)["plan"]["upgrades"] if st == 201 else []
    yanked = {r["body"]["version"] for r in rows if r["p"] == "/yanks" and r["st"] == 200}
    badp = [u for u in ups if u["deployment_id"] in frozen5 or (u["package"] == "yk" and u["version"] in yanked)]
    print(("PASS" if st == 201 and not badp else "FAIL") + f" plan after restart respects acknowledged freezes ({len(frozen5)} frozen on day 5) and yanks: {st} {len(ups)} upgrades, bad {badp[:3]}")
    fails += bool(badp) or st != 201
    hist = json.load(open(STATE + ".asof.json"))
    diff = []
    for d, answers in hist.items():
        now = hist_answers(int(d))
        diff += [(d, j, a[:120], b[:120]) for j, (a, b) in enumerate(zip(answers, now)) if json.loads(a) != json.loads(b)]
    nonempty = sum(1 for a in hist.values() if '"open_exposures":0' not in a[1].replace(" ", ""))
    print(("PASS" if not diff else "FAIL") + f" as_of answers for days 0..2 and known=4 answers for days 0..4 ({nonempty} with open exposures) identical after restart: {len(diff)} differ {diff[:2]}")
    fails += bool(diff)
    print(("PASS" if not lost else "FAIL") + f" acknowledged writes present after restart (fresh-key release -> already_released, records equal): {len(lost)} lost {lost[:3]}")
    fails += bool(lost)
    st, raw = req("POST", "/releases", {"ecosystem": "crane", "package": "dur", "version": "9.9.9", "day": 4}, "feed", uuid.uuid4().hex)
    ok = st == 409 and b"stale_time" in raw
    print(("PASS" if ok else "FAIL") + f" highest accepted day (5) survived restart: day 4 -> {st} {raw[:80]!r}")
    fails += not ok
    st, raw = req("GET", "/summary", None, "ops", None)
    print(f"INFO summary after restart: {st} {raw[:200]!r}")
    st, raw = req("POST", "/releases", {"ecosystem": "crane", "package": "dur", "version": "9.9.9", "day": 6}, "feed", uuid.uuid4().hex)
    ok = st == 201
    print(("PASS" if ok else "FAIL") + f" service accepts new writes after restart: {st}")
    fails += not ok
    sys.exit(1 if fails else 0)


if PHASE == "write":
    write(float(sys.argv[4]))
else:
    verify()
