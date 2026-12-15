#!/usr/bin/env python3
"""Verifier's own Exposure stage-1 checks, written from the stage-1 spec text only.

Usage:  python3 -I checks.py BASE_URL [SECTIONS] [--heavy]
  SECTIONS: comma list (default: every light section). --heavy adds scale and quarter.
Exit code 1 on any FAIL. WARN lines are ambiguity-register readings, not failures.
Every request is timed against the spec's per-request limit (1 s; 10 s for reset/import).
"""
import http.client
import json
import random
import socket
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlparse

BASE = sys.argv[1]
U = urlparse(BASE)
HOST, PORT = U.hostname, U.port or 80
ARGS = sys.argv[2:]
HEAVY = "--heavy" in ARGS
SEL = [a for a in ARGS if not a.startswith("--")]
SEL = SEL[0].split(",") if SEL else None
FAILS, WARNS, SLOW, SERVER_ERRS = [], [], [], []
_lock = threading.Lock()
_tl = threading.local()


# ----------------------------------------------------------------- HTTP
class Resp:
    def __init__(self, status, raw, el, headers):
        self.status, self.raw, self.el, self.headers = status, raw, el, headers
        try:
            self.json = json.loads(raw) if raw else None
        except Exception:
            self.json = None

    def __repr__(self):
        return f"<{self.status} {self.raw[:300]!r} {self.el:.3f}s>"


def call(method, path, body=None, token=None, key=None, raw=None, ctype="application/json",
         headers=None, limit=None):
    h = {}
    if ctype:
        h["Content-Type"] = ctype
    if token is not None:
        h["Authorization"] = "Bearer " + token
    if key is not None:
        h["Idempotency-Key"] = key
    if headers:
        h.update(headers)
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    if limit is None:
        limit = 10.0 if path.startswith(("/_test/reset", "/_test/import")) else 1.0
    for attempt in range(2):
        c = getattr(_tl, "c", None)
        reused = c is not None
        if c is None:
            c = _tl.c = http.client.HTTPConnection(HOST, PORT, timeout=30)
        t = time.time()
        try:
            c.request(method, path, body=data, headers=h)
            r = c.getresponse()
            d = r.read()
            break
        except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError, http.client.CannotSendRequest) as e:
            c.close()
            _tl.c = None
            if attempt or not reused:
                rr = Resp(-1, repr(e).encode(), time.time() - t, {})
                with _lock:
                    SERVER_ERRS.append(f"{method} {path} -> {e!r}")
                return rr
        except socket.timeout as e:
            c.close()
            _tl.c = None
            rr = Resp(-2, b"timeout", time.time() - t, {})
            with _lock:
                SERVER_ERRS.append(f"{method} {path} -> timeout 30 s")
            return rr
    el = time.time() - t
    hd = {k.lower(): v for k, v in r.getheaders()}
    if hd.get("connection", "").lower() == "close":
        c.close()
        _tl.c = None
    rr = Resp(r.status, d, el, hd)
    with _lock:
        if el > limit:
            SLOW.append(f"{method} {path} {el:.3f}s > {limit}s")
        if r.status >= 500:
            SERVER_ERRS.append(f"{method} {path} -> {r.status} {d[:200]!r}")
    return rr


def drop_conn():
    c = getattr(_tl, "c", None)
    if c:
        c.close()
    _tl.c = None


def check(name, cond, detail=""):
    with _lock:
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {str(detail)[:700]}"))
        if not cond:
            FAILS.append(name)
    return cond


def warn(name, detail=""):
    with _lock:
        print("WARN " + name + (f"  -> {str(detail)[:500]}" if detail else ""))
        WARNS.append(name)


def ecode(r):
    try:
        return r.json["error"]["code"]
    except Exception:
        return None


def eshape(r):
    j = r.json
    return (isinstance(j, dict) and set(j) == {"error"} and isinstance(j["error"], dict)
            and set(j["error"]) >= {"code", "message"} and isinstance(j["error"]["code"], str)
            and isinstance(j["error"]["message"], str))


def expect(name, r, status, code=None):
    ok = r.status == status and (code is None or ecode(r) == code)
    if ok and status >= 400:
        ok = eshape(r)
    return check(name, ok, f"want {status} {code or ''}, got {r!r}")


def no5xx(name, r):
    return check(name, 0 < r.status < 500, f"got {r!r}")


def nd(j):
    """normalise a {"deployment": {...}} answer: windows compared as a set (ambiguity register #7)"""
    try:
        d = dict(j["deployment"])
        if isinstance(d.get("windows"), list):
            d["windows"] = sorted(d["windows"])
        return {**j, "deployment": d}
    except Exception:
        return j


def nk():
    return uuid.uuid4().hex


# ----------------------------------------------------------------- oracle model
def pv(s):
    return tuple(int(x) for x in s.split("."))


def fv(v):
    return "%d.%d.%d" % v


def inr(v, ranges):
    return any((i is None or v >= i) and (f is None or v < f) for i, f in ranges)


def fixby(sev, d):
    return d + (7 if sev >= 90 else 30 if sev >= 70 else 90 if sev >= 40 else 180)


class Model:
    def __init__(self, deps):
        self.day = 0
        self.deps = {d: {"team": t, "crit": c, "win": sorted(w), "pk": {}, "last": None}
                     for d, t, c, w in deps}
        self.rel = {}
        self.adv = {}
        self.by_pkg = {}
        self.exp = {}
        self.planned = set()

    def copy(self):
        import copy
        return copy.deepcopy(self)

    def accept(self, day):
        self.day = max(self.day, day)

    def refresh(self, d, deps=None, advs=None):
        for dep in (deps if deps is not None else self.deps):
            D = self.deps[dep]
            alist = advs if advs is not None else [a for p in D["pk"] for a in self.by_pkg.get(p, ())]
            if deps is not None and advs is None:
                # also close exposures on packages no longer run
                alist = set(alist) | {a for (dd, a) in list(self.exp) if dd == dep}
            for a in alist:
                A = self.adv[a]
                v = D["pk"].get(A["package"])
                hold = v is not None and inr(v, A["ranges"])
                k = (dep, a)
                if hold and k not in self.exp:
                    self.exp[k] = {"opened": d, "fix_by": fixby(A["sev"], d)}
                elif not hold and k in self.exp:
                    del self.exp[k]

    def add_release(self, p, v, d):
        self.rel.setdefault(p, set()).add(v)
        self.accept(d)

    def add_adv(self, aid, p, ranges, sev, lik, d):
        self.adv[aid] = {"package": p, "ranges": ranges, "sev": sev, "lik": lik, "pub": d, "expl": None}
        self.by_pkg.setdefault(p, []).append(aid)
        self.accept(d)
        self.refresh(d, deps=list(self.deps), advs=[aid])

    def exploit(self, aid, d):
        self.adv[aid]["expl"] = d
        self.accept(d)

    def scan(self, dep, pk, d):
        self.deps[dep]["pk"] = dict(pk)
        self.deps[dep]["last"] = d
        self.accept(d)
        self.refresh(d, deps=[dep])

    def change(self, dep, d, crit=None, win=None):
        if crit is not None:
            self.deps[dep]["crit"] = crit
        if win is not None:
            self.deps[dep]["win"] = sorted(win)
        self.accept(d)

    def weight(self, k, d):
        e = self.exp[k]
        A = self.adv[k[1]]
        return (self.deps[k[0]]["crit"] * A["sev"] * (10 if A["expl"] is not None and A["expl"] <= d else 1)
                * (5 if d > e["fix_by"] else 1))

    def exp_json(self, k):
        e, A = self.exp[k], self.adv[k[1]]
        return {"deployment_id": k[0], "advisory_id": k[1], "package": A["package"],
                "version": fv(self.deps[k[0]]["pk"][A["package"]]), "opened_day": e["opened"],
                "fix_by": e["fix_by"], "exploited": A["expl"] is not None, "overdue": self.day > e["fix_by"]}

    def exposures(self, team=None, dep=None):
        ks = sorted(k for k in self.exp if (team is None or self.deps[k[0]]["team"] == team)
                    and (dep is None or k[0] == dep))
        return [self.exp_json(k) for k in ks]

    def summary(self):
        d = self.day
        return {"day": d, "open_exposures": len(self.exp),
                "overdue": sum(1 for e in self.exp.values() if d > e["fix_by"]),
                "exploited_open": sum(1 for k in self.exp if self.adv[k[1]]["expl"] is not None),
                "risk": sum(self.weight(k, d) for k in self.exp)}

    def dep_json(self, dep):
        D = self.deps[dep]
        return {"deployment_id": dep, "team_id": D["team"], "criticality": D["crit"], "windows": D["win"],
                "packages": [{"package": p, "version": fv(D["pk"][p])} for p in sorted(D["pk"])],
                "last_scan_day": D["last"]}

    def adv_json(self, aid):
        A = self.adv[aid]
        return {"advisory_id": aid, "package": A["package"],
                "ranges": [{"introduced": None if i is None else fv(i), "fixed": None if f is None else fv(f)}
                           for i, f in A["ranges"]],
                "severity": A["sev"], "likelihood": A["lik"], "published_day": A["pub"],
                "exploited_day": A["expl"]}

    def closable(self, dep, p, day):
        """versions newer than current, released, that close at least one open exposure on dep/p"""
        cur = self.deps[dep]["pk"][p]
        opens = [a for (dd, a) in self.exp if dd == dep and self.adv[a]["package"] == p]
        return [v for v in sorted(self.rel.get(p, ())) if v > cur
                and any(not inr(v, self.adv[a]["ranges"]) for a in opens)]

    def plan_errors(self, day, slots, ups):
        errs, seen = [], set()
        if len(ups) > slots:
            errs.append(f"{len(ups)} upgrades > slots {slots}")
        for u in ups:
            if not (isinstance(u, dict) and set(u) == {"deployment_id", "package", "version"}):
                errs.append(f"bad upgrade item {u}")
                continue
            dep, p = u["deployment_id"], u["package"]
            D = self.deps.get(dep)
            if D is None:
                errs.append(f"unknown deployment {u}")
                continue
            if day % 7 not in D["win"]:
                errs.append(f"rule3 window: {u} windows {D['win']} day%7={day % 7}")
            if p not in D["pk"]:
                errs.append(f"rule3 package not run: {u}")
                continue
            try:
                v = pv(u["version"])
                assert fv(v) == u["version"]
            except Exception:
                errs.append(f"bad version text {u}")
                continue
            if v not in self.rel.get(p, ()):
                errs.append(f"rule3 unreleased target {u}")
            if not v > D["pk"][p]:
                errs.append(f"rule3 not newer: {u} runs {fv(D['pk'][p])}")
            if (dep, p) in seen:
                errs.append(f"rule3 two upgrades for {dep}/{p}")
            seen.add((dep, p))
        if len(ups) < slots:
            for dep, D in self.deps.items():
                if day % 7 not in D["win"]:
                    continue
                for p in D["pk"]:
                    if (dep, p) not in seen and self.closable(dep, p, day):
                        errs.append(f"rule4: only {len(ups)}/{slots} upgrades but {dep}/{p} -> "
                                    f"{fv(self.closable(dep, p, day)[0])} would close an exposure")
                        break
                if len(errs) > 5:
                    break
        return errs

    def baseline_plan(self, day, slots):
        """the spec's starting policy (section 14)"""
        cands = []
        for (dep, a), e in self.exp.items():
            D = self.deps[dep]
            if day % 7 not in D["win"]:
                continue
            p = self.adv[a]["package"]
            cur = D["pk"][p]
            vs = [v for v in sorted(self.rel.get(p, ())) if v > cur and not inr(v, self.adv[a]["ranges"])]
            if vs:
                cands.append((-self.weight((dep, a), day), dep, a, p, vs[0]))
        cands.sort()
        ups, seen = [], set()
        for _, dep, a, p, v in cands:
            if len(ups) >= slots:
                break
            if (dep, p) not in seen:
                seen.add((dep, p))
                ups.append({"deployment_id": dep, "package": p, "version": fv(v)})
        return ups

    def carry_out(self, day, ups):
        by = {}
        for u in ups:
            by.setdefault(u["deployment_id"], {})[u["package"]] = pv(u["version"])
        for dep, ch in sorted(by.items()):
            pk = dict(self.deps[dep]["pk"])
            pk.update(ch)
            self.scan(dep, pk, day)
        return by

    def loss_today(self, d):
        return sum(self.weight(k, d) for k in self.exp)


# ----------------------------------------------------------------- world = service + model
class World:
    def __init__(self, deps, teams=None, tag=None):
        tag = tag or uuid.uuid4().hex[:6]
        teams = teams or sorted({d[1] for d in deps})
        self.tok = {"feed": f"feed-{tag}", "scanner": f"scan-{tag}", "ops": f"ops-{tag}"}
        for t in teams:
            self.tok[t] = f"team-{t}-{tag}"
        self.reset_body = {
            "teams": [{"team_id": t, "token": self.tok[t]} for t in teams],
            "deployments": [{"deployment_id": d, "team_id": t, "criticality": c, "windows": list(w)}
                            for d, t, c, w in deps],
            "feed_token": self.tok["feed"], "scanner_token": self.tok["scanner"], "ops_token": self.tok["ops"]}
        r = call("POST", "/_test/reset", self.reset_body)
        if r.status != 204:
            raise RuntimeError(f"reset failed {r!r}")
        self.m = Model(deps)

    def release(self, p, v, d, key=None, want=201, code=None, name=None):
        r = call("POST", "/releases", {"package": p, "version": v, "day": d}, self.tok["feed"], key or nk())
        if r.status == 201:
            self.m.add_release(p, pv(v), d)
            if want == 201:
                check(name or f"release {p} {v} body", r.json == {"release": {"package": p, "version": v, "day": d}}, r)
        if want and name is not None or want != 201:
            expect(name or f"release {p} {v} d{d}", r, want, code)
        elif r.status != 201:
            check(f"release {p} {v} d{d} accepted", False, r)
        return r

    def advisory(self, aid, p, ranges, sev, lik, d, key=None, want=201, code=None, name=None):
        body = {"advisory_id": aid, "package": p,
                "ranges": [{"introduced": i, "fixed": f} for i, f in ranges],
                "severity": sev, "likelihood": lik, "day": d}
        r = call("POST", "/advisories", body, self.tok["feed"], key or nk())
        if r.status == 201:
            self.m.add_adv(aid, p, tuple((None if i is None else pv(i), None if f is None else pv(f)) for i, f in ranges),
                           sev, lik, d)
            if want == 201:
                check(name or f"advisory {aid} body", r.json == {"advisory": self.m.adv_json(aid)},
                      f"{r!r} want {self.m.adv_json(aid)}")
        if want != 201 or name:
            expect(name or f"advisory {aid}", r, want, code)
        elif r.status != 201:
            check(f"advisory {aid} accepted", False, r)
        return r

    def exploit(self, aid, d, key=None, want=200, code=None, name=None):
        r = call("POST", f"/advisories/{quote(aid, safe='')}/exploited", {"day": d}, self.tok["feed"], key or nk())
        if r.status == 200:
            self.m.exploit(aid, d)
            check(name or f"exploited {aid} body", r.json == {"advisory": self.m.adv_json(aid)}, r)
        if want != 200:
            expect(name or f"exploit {aid}", r, want, code)
        elif r.status != 200:
            check(f"exploit {aid} accepted", False, r)
        return r

    def scan(self, dep, pk, d, key=None, want=200, code=None, name=None):
        body = {"day": d, "packages": [{"package": p, "version": v} for p, v in pk.items()]}
        r = call("POST", f"/deployments/{quote(dep, safe='')}/scans", body, self.tok["scanner"], key or nk())
        if r.status == 200:
            self.m.scan(dep, {p: pv(v) for p, v in pk.items()}, d)
            if want == 200:
                check(name or f"scan {dep} body", nd(r.json) == {"deployment": self.m.dep_json(dep)},
                      f"{r!r} want {self.m.dep_json(dep)}")
        if want != 200:
            expect(name or f"scan {dep}", r, want, code)
        elif r.status != 200:
            check(f"scan {dep} d{d} accepted", False, r)
        return r

    def change(self, dep, d, crit=None, win=None, key=None, want=200, code=None, name=None):
        body = {"day": d}
        if crit is not None:
            body["criticality"] = crit
        if win is not None:
            body["windows"] = win
        r = call("POST", f"/deployments/{quote(dep, safe='')}/changes", body, self.tok["ops"], key or nk())
        if r.status == 200:
            self.m.change(dep, d, crit, win)
            if want == 200:
                check(name or f"change {dep} body", nd(r.json) == {"deployment": self.m.dep_json(dep)},
                      f"{r!r} want {self.m.dep_json(dep)}")
        if want != 200:
            expect(name or f"change {dep}", r, want, code)
        elif r.status != 200:
            check(f"change {dep} accepted", False, r)
        return r

    def plan(self, d, slots, key=None, name=None, carry=True):
        before = self.m.copy() if False else None
        r = call("POST", "/plans", {"day": d, "slots": slots}, self.tok["ops"], key or nk())
        if not check(name or f"plan d{d} 201", r.status == 201, r):
            return None
        self.m.accept(d)
        pl = r.json.get("plan") if isinstance(r.json, dict) else None
        ok = isinstance(pl, dict) and set(pl) == {"day", "slots", "upgrades"} and pl["day"] == d and pl["slots"] == slots \
            and isinstance(pl["upgrades"], list)
        check(f"plan d{d} shape", ok, r)
        if not ok:
            return None
        errs = self.m.plan_errors(d, slots, pl["upgrades"])
        check(f"plan d{d} slots={slots} follows rules 3 and 4", not errs, errs)
        if carry and not errs:
            by = self.m.carry_out(d, pl["upgrades"])
            for dep in sorted(by):
                pk = {p: fv(v) for p, v in self.m.deps[dep]["pk"].items()}
                body = {"day": d, "packages": [{"package": p, "version": v} for p, v in pk.items()]}
                rr = call("POST", f"/deployments/{quote(dep, safe='')}/scans", body, self.tok["scanner"], nk())
                if rr.status != 200:
                    check(f"carry out plan d{d} scan {dep}", False, rr)
        return pl["upgrades"]

    def all_exposures(self, tok=None, dep=None, limit=500):
        out, after = [], None
        for _ in range(100000):
            q = f"/exposures?limit={limit}"
            if dep is not None:
                q += "&deployment_id=" + quote(dep, safe="")
            if after:
                q += "&after=" + quote(after, safe="")
            r = call("GET", q, token=tok or self.tok["ops"])
            if r.status != 200 or not isinstance(r.json, dict):
                return None, r
            items = r.json.get("exposures")
            out += items
            if not r.json.get("has_more"):
                return out, r
            if not items:
                return None, r
            after = items[-1]["deployment_id"] + "/" + items[-1]["advisory_id"]
        return None, None

    def verify(self, tag, deps=True):
        got, r = self.all_exposures()
        want = self.m.exposures()
        if got is None:
            check(f"{tag}: exposures readable", False, r)
        elif got != want:
            gk = {(e["deployment_id"], e["advisory_id"]): e for e in got}
            wk = {(e["deployment_id"], e["advisory_id"]): e for e in want}
            diff = [("missing", k, wk[k]) for k in wk if k not in gk][:3] + \
                   [("extra", k, gk[k]) for k in gk if k not in wk][:3] + \
                   [("differs", k, gk[k], wk[k]) for k in wk if k in gk and gk[k] != wk[k]][:3]
            if not diff:
                diff = ["order differs"]
            check(f"{tag}: exposures equal oracle ({len(want)})", False, diff)
        else:
            check(f"{tag}: exposures equal oracle ({len(want)})", True)
        r = call("GET", "/summary", token=self.tok["ops"])
        check(f"{tag}: summary equals oracle", r.status == 200 and r.json == self.m.summary(),
              f"got {r!r} want {self.m.summary()}")
        if deps:
            bad = []
            for d in self.m.deps:
                r = call("GET", f"/deployments/{quote(d, safe='')}", token=self.tok["ops"])
                if r.status != 200 or nd(r.json) != {"deployment": self.m.dep_json(d)}:
                    bad.append((d, r, self.m.dep_json(d)))
            check(f"{tag}: deployment records equal oracle", not bad, bad[:2])


ALLW = [0, 1, 2, 3, 4, 5, 6]


# ================================================================= sections
def sec_health():
    r = call("GET", "/health")
    expect("GET /health 200", r, 200)


def reset_ok_body(**over):
    b = {"teams": [{"team_id": "t1", "token": "T1"}, {"team_id": "t2", "token": "T2"}],
         "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]}],
         "feed_token": "F", "scanner_token": "S", "ops_token": "O"}
    b.update(over)
    return b


def sec_reset():
    r = call("POST", "/_test/reset", reset_ok_body())
    expect("reset valid -> 204", r, 204)
    check("reset 204 has empty body", r.raw == b"", r)
    r = call("GET", "/summary", token="O")
    check("after reset summary zero", r.status == 200 and r.json == {"day": 0, "open_exposures": 0, "overdue": 0,
                                                                     "exploited_open": 0, "risk": 0}, r)
    r = call("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, "F", nk())
    expect("after reset day 0 accepted", r, 201)
    # build some state, then each invalid reset must change nothing
    call("POST", "/releases", {"package": "libz", "version": "1.1.0", "day": 4}, "F", nk())
    D = lambda **k: [dict({"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]}, **k)]
    T = lambda **k: [dict({"team_id": "t1", "token": "T1"}, **k)]
    bad = {
        "dup team id": reset_ok_body(teams=[{"team_id": "t1", "token": "A"}, {"team_id": "t1", "token": "B"}]),
        "dup team token": reset_ok_body(teams=[{"team_id": "t1", "token": "A"}, {"team_id": "t2", "token": "A"}]),
        "team token = feed token": reset_ok_body(feed_token="T1"),
        "feed token = ops token": reset_ok_body(feed_token="O"),
        "scanner token = ops token": reset_ok_body(scanner_token="O"),
        "empty token": reset_ok_body(teams=T(token="")),
        "empty team id": reset_ok_body(teams=T(team_id=""), deployments=[]),
        "empty feed token": reset_ok_body(feed_token=""),
        "dup deployment id": reset_ok_body(deployments=D() + D()),
        "deployment unknown team": reset_ok_body(deployments=D(team_id="t9")),
        "criticality 0": reset_ok_body(deployments=D(criticality=0)),
        "criticality 6": reset_ok_body(deployments=D(criticality=6)),
        "criticality '3'": reset_ok_body(deployments=D(criticality="3")),
        "criticality true": reset_ok_body(deployments=D(criticality=True)),
        "criticality 3.5": reset_ok_body(deployments=D(criticality=3.5)),
        "windows empty": reset_ok_body(deployments=D(windows=[])),
        "windows 7": reset_ok_body(deployments=D(windows=[7])),
        "windows -1": reset_ok_body(deployments=D(windows=[-1])),
        "windows dup": reset_ok_body(deployments=D(windows=[1, 1])),
        "windows not list": reset_ok_body(deployments=D(windows=3)),
        "windows bool": reset_ok_body(deployments=D(windows=[True])),
        "windows string": reset_ok_body(deployments=D(windows=["1"])),
        "missing feed_token": {k: v for k, v in reset_ok_body().items() if k != "feed_token"},
        "missing teams": {k: v for k, v in reset_ok_body().items() if k != "teams"},
        "missing deployments": {k: v for k, v in reset_ok_body().items() if k != "deployments"},
        "extra top field": reset_ok_body(extra=1),
        "extra team field": reset_ok_body(teams=T(x=1)),
        "extra deployment field": reset_ok_body(deployments=D(x=1)),
        "deployment missing windows": reset_ok_body(deployments=[{"deployment_id": "d1", "team_id": "t1", "criticality": 3}]),
        "teams not list": reset_ok_body(teams={"team_id": "t1"}),
        "team not object": reset_ok_body(teams=["t1"]),
        "token not string": reset_ok_body(ops_token=5),
        "team_id not string": reset_ok_body(teams=[{"team_id": 1, "token": "x"}], deployments=[]),
        "body array": [],
        "body null": None,
    }
    for n, b in bad.items():
        raw = json.dumps(b).encode()
        r = call("POST", "/_test/reset", raw=raw)
        expect(f"reset invalid ({n}) -> 422", r, 422, "validation_failed")
    for n, raw in {"empty body": b"", "syntax": b"{\"teams\": [", "text": b"hello"}.items():
        r = call("POST", "/_test/reset", raw=raw)
        expect(f"reset invalid ({n}) -> 422", r, 422, "validation_failed")
    r = call("GET", "/summary", token="O")
    check("invalid resets changed nothing (day still 4, old tokens valid)", r.status == 200 and r.json and r.json.get("day") == 4, r)
    r = call("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 4}, "F", nk())
    expect("invalid resets changed nothing (release still there)", r, 409, "already_released")
    # ids against the id pattern: ambiguous (reset says only unique non-empty strings)
    r = call("POST", "/_test/reset", reset_ok_body(deployments=D(deployment_id="a b")))
    if r.status not in (204, 422):
        check("reset with id 'a b' -> 204 or 422", False, r)
    elif r.status == 204:
        warn("reset accepts deployment id 'a b' outside the id pattern (reading: reset only needs unique non-empty strings)")
    # reset with no deployments / no teams is valid
    r = call("POST", "/_test/reset", reset_ok_body(teams=[], deployments=[]))
    expect("reset with no teams and no deployments -> 204", r, 204)


def sec_auth():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 2, ALLW)])
    tk = w.tok
    w.release("libz", "1.0.0", 0)
    w.advisory("A1", "libz", [(None, None)], 50, 10, 0)
    w.scan("d1", {"libz": "1.0.0"}, 0)
    w.scan("d2", {"libz": "1.0.0"}, 0)
    eps = {
        "rel": ("POST", "/releases", {"package": "libz", "version": "9.0.0", "day": 1}),
        "adv": ("POST", "/advisories", {"advisory_id": "Z9", "package": "libz", "ranges": [{"introduced": None, "fixed": None}],
                                        "severity": 1, "likelihood": 1, "day": 1}),
        "expl": ("POST", "/advisories/A1/exploited", {"day": 1}),
        "scan": ("POST", "/deployments/d1/scans", {"day": 1, "packages": []}),
        "chg": ("POST", "/deployments/d1/changes", {"day": 1, "criticality": 2}),
        "tok": ("POST", "/tokens", {"team_id": "t2", "token": "brand-new-" + nk(), "day": 1}),
        "plan": ("POST", "/plans", {"day": 1, "slots": 0}),
        "getdep": ("GET", "/deployments/d1", None),
        "getexp": ("GET", "/exposures", None),
        "getadv": ("GET", "/advisories/A1", None),
        "sum": ("GET", "/summary", None),
    }
    allowed = {"feed": {"rel", "adv", "expl"}, "scanner": {"scan"}, "t1": {"getdep", "getexp"},
               "ops": {"chg", "tok", "plan", "getdep", "getexp", "getadv", "sum"}}
    for ep, (m, p, b) in eps.items():
        r = call(m, p, b, None, nk() if m == "POST" else None)
        expect(f"{ep}: no token -> 401", r, 401, "unauthenticated")
        r = call(m, p, b, "nope-" + nk(), nk() if m == "POST" else None)
        expect(f"{ep}: unknown token -> 401", r, 401, "unauthenticated")
        r = call(m, p, b, None, nk() if m == "POST" else None, headers={"Authorization": "Basic " + tk["ops"]})
        expect(f"{ep}: non-Bearer scheme -> 401", r, 401, "unauthenticated")
        r = call(m, p, b, None, nk() if m == "POST" else None, headers={"Authorization": "Bearer "})
        expect(f"{ep}: empty bearer -> 401", r, 401, "unauthenticated")
        for who in ("feed", "scanner", "t1", "ops"):
            if ep in allowed[who]:
                continue
            r = call(m, p, b, tk[who], nk() if m == "POST" else None)
            expect(f"{ep}: {who} not allowed -> 403", r, 403, "forbidden")
    for who in ("feed", "scanner", "t1", "ops"):
        r = call("GET", "/health", token=tk[who])
        expect(f"/health with {who} token -> 200", r, 200)
    r = call("GET", "/health")
    expect("/health without token -> 200", r, 200)
    # team scoping
    r = call("GET", "/deployments/d2", token=tk["t1"])
    expect("team reads other team's deployment -> 404", r, 404, "not_found")
    r = call("GET", "/deployments/d1", token=tk["t1"])
    check("team reads own deployment", r.status == 200 and nd(r.json) == {"deployment": w.m.dep_json("d1")}, r)
    r = call("GET", "/exposures?deployment_id=d2", token=tk["t1"])
    expect("team filters exposures by other team's deployment -> 404", r, 404, "not_found")
    r = call("GET", "/exposures", token=tk["t1"])
    check("team sees only own exposures", r.status == 200 and r.json == {"exposures": w.m.exposures(team="t1"), "has_more": False}, r)
    r = call("GET", "/exposures", token=tk["t2"])
    check("team t2 sees only own exposures", r.status == 200 and r.json == {"exposures": w.m.exposures(team="t2"), "has_more": False}, r)
    r = call("GET", "/deployments/nope", token=tk["ops"])
    expect("ops unknown deployment -> 404", r, 404, "not_found")
    r = call("GET", "/advisories/nope", token=tk["ops"])
    expect("ops unknown advisory -> 404", r, 404, "not_found")
    r = call("GET", "/advisories/A1", token=tk["ops"])
    check("ops reads advisory", r.status == 200 and r.json == {"advisory": w.m.adv_json("A1")}, r)
    r = call("GET", "/exposures?deployment_id=nope", token=tk["ops"])
    expect("ops exposures unknown deployment -> 404", r, 404, "not_found")
    r = call("GET", "/summary", token=tk["ops"])
    check("forbidden/unauthenticated calls changed nothing", r.status == 200 and r.json == w.m.summary(), (r, w.m.summary()))


def sec_order():
    """§4: token, permission, path ids, body, repeated key, stale_time, then state."""
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 3, ALLW)])
    tk = w.tok
    w.release("libz", "1.0.0", 5)
    w.advisory("A1", "libz", [(None, None)], 50, 10, 5)
    bad = b'{"day": "x"'
    r = call("POST", "/releases", raw=bad, token="nope", key=nk())
    expect("order: unknown token beats bad body", r, 401)
    r = call("POST", "/releases", raw=bad, token=tk["scanner"], key=nk())
    expect("order: forbidden beats bad body", r, 403)
    r = call("POST", "/deployments/nope/scans", raw=bad, token=tk["feed"], key=nk())
    expect("order: forbidden beats unknown path id", r, 403)
    r = call("POST", "/deployments/nope/scans", raw=bad, token=tk["scanner"], key=nk())
    expect("order: unknown path id beats bad body (scan)", r, 404, "not_found")
    r = call("POST", "/deployments/nope/changes", raw=bad, token=tk["ops"])
    expect("order: unknown path id beats bad body and missing key (change)", r, 404, "not_found")
    r = call("POST", "/advisories/nope/exploited", raw=bad, token=tk["feed"], key=nk())
    expect("order: unknown advisory beats bad body", r, 404, "not_found")
    r = call("GET", "/deployments/d2", token=tk["t1"])
    expect("order: other team's id is 404", r, 404)
    r = call("GET", "/advisories/nope", token=tk["t1"])
    expect("order: team on advisory read is 403 before 404", r, 403)
    r = call("GET", "/deployments/nope", token=tk["scanner"])
    expect("order: scanner reading deployment is 403 before 404", r, 403)
    # body before key: invalid body with reused key -> 422
    k = nk()
    w.release("libz", "1.1.0", 5, key=k)
    r = call("POST", "/releases", raw=bad, token=tk["feed"], key=k)
    expect("order: bad body beats repeated key", r, 422, "validation_failed")
    # key reuse beats stale_time
    r = call("POST", "/releases", {"package": "libz", "version": "7.7.7", "day": 1}, tk["feed"], k)
    expect("order: key reuse (different body, stale day) -> 409 idempotency_key_reuse", r, 409, "idempotency_key_reuse")
    # stale beats state
    r = call("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 1}, tk["feed"], nk())
    expect("order: stale beats already_released", r, 409, "stale_time")
    r = call("POST", "/advisories/A1/exploited", {"day": 1}, tk["feed"], nk())
    expect("order: stale on exploited", r, 409, "stale_time")
    r = call("POST", "/deployments/d1/scans", {"day": 1, "packages": [{"package": "libz", "version": "9.9.9"}]}, tk["scanner"], nk())
    expect("order: stale beats unknown_release", r, 409, "stale_time")
    r = call("POST", "/deployments/d1/scans", {"day": 1, "packages": "x"}, tk["scanner"], nk())
    expect("order: bad body beats stale", r, 422, "validation_failed")
    r = call("POST", "/deployments/d1/scans", {"day": 5, "packages": []}, tk["scanner"], None)
    expect("order: missing Idempotency-Key -> 422", r, 422, "validation_failed")
    w.verify("order: nothing changed by refusals")


VERS_BAD = ["01.2.3", "1.02.3", "1.2.03", "1.2", "1.2.3.4", "1.2.", ".1.2", "1..2", "1.2.3 ", " 1.2.3", "1.2.3\n",
            "+1.2.3", "-1.2.3", "1.2.-3", "1.2.3-beta", "v1.2.3", "1.2.x", "", "1234567890.0.0", "0.0.1234567890",
            "１.2.3", "١.2.3", "1_0.2.3", "1.2.3\u0000", "1e3.0.0", "0x1.0.0", "1 .2.3", "00.0.0"]
VERS_TYPES = [1, 1.2, None, True, ["1.2.3"], {"v": "1.2.3"}]
NAMES_BAD = ["LibZ", "-libz", "lib_z", "lib.z", "libz\n", "", "a" * 65, "libé", "lib z", "lib/z", "lib\u0000z"]
IDS_BAD = ["", "a" * 65, "a b", "a/b", "A1\n", "é", "a\u0000b", "a?b", "a#b"]


def sec_values():
    w = World([("d1", "t1", 3, ALLW)])
    tk = w.tok
    for v in VERS_BAD:
        r = call("POST", "/releases", {"package": "libz", "version": v, "day": 1}, tk["feed"], nk())
        expect(f"release version {v!r} -> 422", r, 422, "validation_failed")
    for v in VERS_TYPES:
        r = call("POST", "/releases", {"package": "libz", "version": v, "day": 1}, tk["feed"], nk())
        expect(f"release version type {v!r} -> 422", r, 422, "validation_failed")
    for v in ["0.0.0", "999999999.999999999.999999999", "10.0.0", "1.10.0", "1.9.0"]:
        w.release("libz", v, 1)
    for n in NAMES_BAD:
        r = call("POST", "/releases", {"package": n, "version": "1.0.0", "day": 1}, tk["feed"], nk())
        expect(f"release package name {n[:20]!r} -> 422", r, 422, "validation_failed")
    for n in ["a" * 64, "0", "a-", "a--b", "9lib"]:
        w.release(n, "1.0.0", 1, name=f"release package name {n[:20]!r} accepted")
    for d in [-1, 1.5, "1", None, True, [1], 1e400]:
        r = call("POST", "/releases", {"package": "libq", "version": "1.0.0", "day": d}, tk["feed"], nk())
        expect(f"release day {d!r} -> 422", r, 422, "validation_failed")
    r = call("POST", "/releases", raw=b'{"package":"libq","version":"1.0.0","day":NaN}', token=tk["feed"], key=nk())
    expect("release day NaN -> 422", r, 422, "validation_failed")
    r = call("POST", "/releases", raw=b'{"package":"libq","version":"1.0.0","day":1.0}', token=tk["feed"], key=nk())
    if r.status == 201:
        warn("day 1.0 accepted as integer (reading: JSON number with integral value)")
        w.m.add_release("libq", (1, 0, 0), 1)
    else:
        expect("release day 1.0 -> 422 (wrong type)", r, 422, "validation_failed")
    for miss in ["package", "version", "day"]:
        b = {"package": "libq", "version": "2.0.0", "day": 1}
        del b[miss]
        r = call("POST", "/releases", b, tk["feed"], nk())
        expect(f"release missing {miss} -> 422", r, 422, "validation_failed")
    r = call("POST", "/releases", {"package": "libq", "version": "2.0.0", "day": 1, "x": 1}, tk["feed"], nk())
    expect("release extra field -> 422", r, 422, "validation_failed")
    w.release("libz", "1.10.0", 1, want=409, code="already_released", name="release duplicate -> 409 already_released")
    # advisories
    good = {"advisory_id": "A1", "package": "libz", "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "day": 2}

    def adv(name, want=422, code="validation_failed", **over):
        b = dict(good, advisory_id="X" + nk()[:8])
        b.update(over)
        b = {k: v for k, v in b.items() if v is not DEL}
        r = call("POST", "/advisories", b, tk["feed"], nk())
        expect(name, r, want, code)
        return r
    DEL = object()
    adv("advisory ranges empty -> 422", ranges=[])
    adv("advisory 11 ranges -> 422", ranges=[{"introduced": None, "fixed": None}] * 11)
    adv("advisory ranges not list -> 422", ranges={"introduced": None, "fixed": None})
    adv("advisory introduced == fixed -> 422", ranges=[{"introduced": "1.2.0", "fixed": "1.2.0"}])
    adv("advisory introduced > fixed -> 422", ranges=[{"introduced": "1.10.0", "fixed": "1.9.0"}])
    adv("advisory range missing fixed -> 422", ranges=[{"introduced": "1.0.0"}])
    adv("advisory range missing introduced -> 422", ranges=[{"fixed": "1.0.0"}])
    adv("advisory range extra field -> 422", ranges=[{"introduced": None, "fixed": None, "x": 1}])
    adv("advisory range bad version -> 422", ranges=[{"introduced": "1.0", "fixed": None}])
    adv("advisory range version number -> 422", ranges=[{"introduced": 1, "fixed": None}])
    adv("advisory range not object -> 422", ranges=["1.0.0"])
    adv("advisory severity -1 -> 422", severity=-1)
    adv("advisory severity 101 -> 422", severity=101)
    adv("advisory severity '5' -> 422", severity="5")
    adv("advisory severity true -> 422", severity=True)
    adv("advisory severity 50.5 -> 422", severity=50.5)
    adv("advisory likelihood -1 -> 422", likelihood=-1)
    adv("advisory likelihood 1001 -> 422", likelihood=1001)
    adv("advisory likelihood null -> 422", likelihood=None)
    adv("advisory missing likelihood -> 422", likelihood=DEL)
    adv("advisory missing ranges -> 422", ranges=DEL)
    adv("advisory missing advisory_id -> 422", advisory_id=DEL)
    adv("advisory extra field -> 422", x=1)
    adv("advisory bad package -> 422", package="Bad")
    for bid in IDS_BAD:
        adv(f"advisory id {bid[:12]!r} -> 422", advisory_id=bid)
    for i, (sev, lik) in enumerate([(0, 0), (100, 1000)]):
        w.advisory(f"E{i}", "libz", [(None, None)], sev, lik, 2)
    w.advisory("R10", "libz", [(None, "1.0.0")] * 10, 10, 1, 2, name="advisory 10 ranges accepted")
    w.advisory("NOPKG", "never-released", [("1.0.0", None)], 10, 1, 2, name="advisory for unreleased package accepted")
    w.advisory("a" * 64, "libz", [("0.0.0", "999999999.999999999.999999999")], 10, 1, 2, name="advisory id 64 chars accepted")
    w.advisory("A.b:c-d_9", "libz", [(None, "1.0.0")], 10, 1, 2, name="advisory id with . : - _ accepted")
    w.advisory("E0", "libz", [(None, None)], 1, 1, 2, want=409, code="already_exists", name="advisory duplicate id -> 409 already_exists")
    r = call("GET", "/advisories/" + quote("A.b:c-d_9", safe=":"), token=tk["ops"])
    check("GET advisory with . : - _ in id", r.status == 200 and r.json == {"advisory": w.m.adv_json("A.b:c-d_9")}, r)
    # exploited
    for d in [-1, "3", None, 2.5]:
        r = call("POST", "/advisories/E0/exploited", {"day": d}, tk["feed"], nk())
        expect(f"exploited day {d!r} -> 422", r, 422, "validation_failed")
    r = call("POST", "/advisories/E0/exploited", {"day": 3, "x": 1}, tk["feed"], nk())
    expect("exploited extra field -> 422", r, 422, "validation_failed")
    r = call("POST", "/advisories/E0/exploited", {}, tk["feed"], nk())
    expect("exploited missing day -> 422", r, 422, "validation_failed")
    w.exploit("E0", 3)
    w.exploit("E0", 4, want=409, code="already_exploited", name="exploited twice -> 409 already_exploited")
    r = call("GET", "/advisories/E0", token=tk["ops"])
    check("advisory shows exploited_day", r.status == 200 and r.json and r.json["advisory"]["exploited_day"] == 3, r)
    # scans
    for n, pk in {"packages not list": "x", "item not object": ["libz"], "item missing version": [{"package": "libz"}],
                  "item extra field": [{"package": "libz", "version": "1.9.0", "x": 1}],
                  "bad version": [{"package": "libz", "version": "1.9"}],
                  "bad package": [{"package": "LIBZ", "version": "1.9.0"}],
                  "duplicate package": [{"package": "libz", "version": "1.9.0"}, {"package": "libz", "version": "1.10.0"}],
                  "duplicate package same version": [{"package": "libz", "version": "1.9.0"}, {"package": "libz", "version": "1.9.0"}],
                  }.items():
        r = call("POST", "/deployments/d1/scans", {"day": 4, "packages": pk}, tk["scanner"], nk())
        expect(f"scan {n} -> 422", r, 422, "validation_failed")
    r = call("POST", "/deployments/d1/scans", {"day": 4}, tk["scanner"], nk())
    expect("scan missing packages -> 422", r, 422, "validation_failed")
    r = call("POST", "/deployments/d1/scans", {"packages": []}, tk["scanner"], nk())
    expect("scan missing day -> 422", r, 422, "validation_failed")
    r = call("POST", "/deployments/d1/scans", {"day": 4, "packages": [], "x": 1}, tk["scanner"], nk())
    expect("scan extra field -> 422", r, 422, "validation_failed")
    w.scan("d1", {"libz": "1.11.0"}, 4, want=409, code="unknown_release", name="scan unreleased version -> 409 unknown_release")
    w.scan("d1", {"nopkg": "1.0.0"}, 4, want=409, code="unknown_release", name="scan unknown package -> 409 unknown_release")
    w.scan("d1", {"libz": "1.9.0", "0": "1.0.0", "a-": "1.0.0", "a" * 64: "1.0.0", "9lib": "1.0.0"}, 4,
           name="scan accepted, packages in package order")
    # changes
    for n, b in {"only day": {"day": 5}, "criticality 0": {"day": 5, "criticality": 0},
                 "criticality 6": {"day": 5, "criticality": 6}, "criticality true": {"day": 5, "criticality": True},
                 "criticality null alone": {"day": 5, "criticality": None},
                 "windows empty": {"day": 5, "windows": []}, "windows 7": {"day": 5, "windows": [7]},
                 "windows dup": {"day": 5, "windows": [2, 2]}, "windows bool": {"day": 5, "windows": [False]},
                 "extra field": {"day": 5, "criticality": 2, "x": 1}, "missing day": {"criticality": 2},
                 "day negative": {"day": -5, "criticality": 2}}.items():
        r = call("POST", "/deployments/d1/changes", b, tk["ops"], nk())
        expect(f"change {n} -> 422", r, 422, "validation_failed")
    w.change("d1", 5, crit=5, name="change criticality only")
    w.change("d1", 5, win=[6, 1], name="change windows only (record sorted?)")
    w.change("d1", 5, crit=1, win=[0], name="change both")
    # plans
    for n, b in {"slots -1": {"day": 5, "slots": -1}, "slots 1001": {"day": 5, "slots": 1001},
                 "slots '1'": {"day": 5, "slots": "1"}, "slots true": {"day": 5, "slots": True},
                 "slots 1.5": {"day": 5, "slots": 1.5}, "missing slots": {"day": 5},
                 "missing day": {"slots": 1}, "extra": {"day": 5, "slots": 1, "x": 1}}.items():
        r = call("POST", "/plans", b, tk["ops"], nk())
        expect(f"plan {n} -> 422", r, 422, "validation_failed")
    w.plan(5, 1000, name="plan slots 1000 accepted")
    w.verify("values: state after all refusals")


def sec_windows_record():
    """windows ordering in the record is not specified; check we read sets, report the reading."""
    w = World([("d1", "t1", 3, [3, 0])])
    r = call("GET", "/deployments/d1", token=w.tok["ops"])
    if r.status == 200 and r.json and r.json["deployment"]["windows"] == [3, 0]:
        warn("windows echoed in given order [3,0], oracle sorts (reading: order not specified)")
    check("deployment record windows hold the reset set", r.status == 200 and sorted(r.json["deployment"]["windows"]) == [0, 3], r)


def sec_exposures():
    deps = [("d1", "t1", 3, ALLW), ("d2", "t1", 2, [0]), ("D1", "t2", 1, [1]), ("d10", "t2", 5, [2]), ("d9", "t2", 4, [3])]
    w = World(deps)
    tk = w.tok
    for v in ["1.0.0", "1.1.0", "1.2.0", "1.10.0", "2.0.0", "1.9.0"]:
        w.release("libz", v, 0)
    for v in ["0.1.0", "0.9.0"]:
        w.release("liba", v, 0)
    w.scan("d1", {"libz": "1.0.0", "liba": "0.1.0"}, 1)
    w.scan("d2", {"libz": "1.10.0"}, 1)
    w.scan("D1", {"libz": "1.1.0"}, 1)
    w.scan("d10", {"liba": "0.9.0"}, 1)
    w.scan("d9", {}, 1, name="scan with empty list")
    r = call("GET", "/deployments/d9", token=tk["ops"])
    check("empty scan: packages [] and last_scan_day 1", nd(r.json) == {"deployment": w.m.dep_json("d9")}, r)
    r = call("GET", "/exposures", token=tk["ops"])
    check("no advisories -> no exposures", r.status == 200 and r.json == {"exposures": [], "has_more": False}, r)
    w.advisory("A1", "libz", [("1.0.0", "1.2.0")], 75, 120, 2)
    w.advisory("A2", "libz", [(None, "1.1.0"), ("1.9.0", "2.0.0")], 90, 5, 2)
    w.advisory("B1", "liba", [(None, None)], 39, 5, 2)
    w.advisory("Z1", "nopkg", [(None, None)], 100, 5, 2)
    w.verify("exposures opened by publication")
    want = {("d1", "A1"): (2, 32), ("D1", "A1"): (2, 32), ("d1", "A2"): (2, 9), ("d2", "A2"): (2, 9),
            ("d1", "B1"): (2, 182), ("d10", "B1"): (2, 182)}
    got = {(e["deployment_id"], e["advisory_id"]): (e["opened_day"], e["fix_by"]) for e in w.m.exposures()}
    check("hand-computed exposures (1.10.0 > 1.2.0 numerically)", got == want, got)
    w.exploit("A2", 3)
    w.scan("d1", {"libz": "1.1.0", "liba": "0.1.0"}, 4)
    e = [x for x in w.m.exposures() if x["deployment_id"] == "d1" and x["advisory_id"] == "A1"]
    check("version moves inside range: same exposure keeps opened_day 2, shows new version",
          e and e[0]["opened_day"] == 2 and e[0]["version"] == "1.1.0", e)
    w.verify("after in-range upgrade and close of A2 on d1")
    w.scan("d1", {"libz": "1.0.0", "liba": "0.1.0"}, 5)
    w.verify("exposure reopened is new (opened 5, fix_by 12)")
    w.release("libz", "3.0.0", 9)
    w.verify("day 9: d2/A2 fix_by 9 not overdue yet")
    w.release("libz", "3.1.0", 10)
    w.verify("day 10: d2/A2 overdue, weight x5, exploited x10")
    w.change("D1", 10, crit=5)
    w.verify("change criticality -> risk uses new criticality, fix_by unchanged")
    w.scan("d10", {}, 11)
    w.verify("package removed -> exposure closes")
    w.scan("d10", {"liba": "0.1.0"}, 11)
    w.verify("same-day reopen opens a new exposure on day 11")
    # team views and filters
    for t in ("t1", "t2"):
        got, r = w.all_exposures(tk[t], limit=2)
        check(f"team {t} paged view equals oracle", got == w.m.exposures(team=t), (got, r))
    got, r = w.all_exposures(tk["ops"], dep="d1", limit=1)
    check("deployment_id filter + limit 1 paging", got == w.m.exposures(dep="d1"), got)
    got, r = w.all_exposures(tk["t1"], dep="d1", limit=500)
    check("team filter own deployment", got == w.m.exposures(dep="d1"), got)
    allx = w.m.exposures()
    r = call("GET", "/exposures", token=tk["ops"])
    check("default limit returns all (<100) with has_more false", r.status == 200 and r.json == {"exposures": allx, "has_more": False}, r)
    order = [(x["deployment_id"], x["advisory_id"]) for x in allx]
    check("order is by deployment_id then advisory_id, char by char (D1 < d1 < d10 < d2)", order == sorted(order), order)
    r = call("GET", "/exposures?limit=2", token=tk["ops"])
    check("limit 2 -> 2 items has_more true", r.status == 200 and r.json == {"exposures": allx[:2], "has_more": True}, r)
    last = allx[-1]
    r = call("GET", "/exposures?after=" + quote(last["deployment_id"] + "/" + last["advisory_id"]), token=tk["ops"])
    check("after last -> empty, has_more false", r.status == 200 and r.json == {"exposures": [], "has_more": False}, r)
    for after in ["d1/A15", "c/zzz", "d1/", "D1/A1"]:
        a, b = after.split("/")
        if not b:
            continue
        r = call("GET", "/exposures?after=" + quote(after), token=tk["ops"])
        exp = [x for x in allx if (x["deployment_id"], x["advisory_id"]) > (a, b)]
        check(f"after={after} (not necessarily an existing exposure) continues correctly",
              r.status == 200 and r.json == {"exposures": exp, "has_more": False}, (r, exp))
    for q in ["limit=0", "limit=501", "limit=abc", "limit=-1", "limit=", "limit=1.5", "after=noslash", "after=a/b/c",
              "after=/x", "after=x/", "after=" + quote("a b/c"), "after=" + quote("a" * 65 + "/b")]:
        r = call("GET", "/exposures?" + q, token=tk["ops"])
        expect(f"GET /exposures?{q} -> 422", r, 422, "validation_failed")
    r = call("GET", "/exposures?limit=500", token=tk["ops"])
    expect("limit=500 ok", r, 200)
    r = call("GET", "/exposures?limit=1&limit=2", token=tk["ops"])
    no5xx("repeated query parameter does not 5xx", r)
    r = call("GET", "/exposures?foo=bar", token=tk["ops"])
    no5xx("unknown query parameter does not 5xx", r)
    # severity thresholds
    w2 = World([("s1", "t1", 1, ALLW)])
    pk = {}
    for i, sev in enumerate([100, 90, 89, 70, 69, 40, 39, 0]):
        p = f"sev{i}"
        w2.release(p, "1.0.0", 3)
        pk[p] = "1.0.0"
    w2.scan("s1", pk, 3)
    for i, sev in enumerate([100, 90, 89, 70, 69, 40, 39, 0]):
        w2.advisory(f"S{i}", f"sev{i}", [(None, None)], sev, 0, 4)
    got = [x["fix_by"] for x in w2.m.exposures()]
    check("fix_by thresholds 100,90,89,70,69,40,39,0", got == [11, 11, 34, 34, 94, 94, 184, 184], got)
    w2.verify("severity thresholds")
    # exposure opened by scan when advisory exists
    w2.release("late", "1.0.0", 6)
    w2.advisory("L1", "late", [("1.0.0", None)], 95, 1, 6)
    pk["late"] = "1.0.0"
    w2.scan("s1", pk, 8)
    w2.verify("exposure opened by scan (opened 8, fix_by 15)")
    w2.release("late", "2.0.0", 15)
    w2.verify("day 15 == fix_by: not overdue")
    w2.release("late", "2.0.1", 16)
    w2.verify("day 16 > fix_by: overdue")


def sec_plans():
    deps = [("p1", "t1", 1, ALLW), ("p2", "t1", 5, [0]), ("p3", "t2", 3, ALLW), ("p4", "t2", 2, [2])]
    w = World(deps)
    tk = w.tok
    for v in ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]:
        w.release("libz", v, 0)
    for v in ["1.0.0", "2.0.0"]:
        w.release("libq", v, 0)
    w.release("libw", "1.0.0", 0)
    w.scan("p1", {"libz": "1.0.0", "libq": "1.0.0", "libw": "1.0.0"}, 0)
    w.scan("p2", {"libz": "1.0.0"}, 0)
    w.scan("p3", {"libz": "1.3.0"}, 0)
    w.scan("p4", {"libz": "1.0.0"}, 0)
    w.advisory("A", "libz", [("1.0.0", "1.2.0")], 50, 1, 1)
    w.advisory("B", "libz", [(None, "1.1.0")], 95, 1, 1)
    w.advisory("Q", "libq", [(None, "2.0.0")], 10, 1, 1)
    w.advisory("W", "libw", [(None, "2.0.0")], 100, 1, 1)
    before_dep = {d: nd(call("GET", f"/deployments/{d}", token=tk["ops"]).json) for d in w.m.deps}
    r = call("POST", "/plans", {"day": 1, "slots": 0}, tk["ops"], nk())
    check("plan slots 0 -> 201 with no upgrades", r.status == 201 and r.json == {"plan": {"day": 1, "slots": 0, "upgrades": []}}, r)
    r = call("POST", "/plans", {"day": 1, "slots": 3}, tk["ops"], nk())
    expect("second plan for day 1 -> 409 already_planned", r, 409, "already_planned")
    w.m.accept(1)
    ups = w.plan(8, 1, carry=False)  # 8 % 7 = 1: p2 (window 0) and p4 (window 2) out
    after_dep = {d: nd(call("GET", f"/deployments/{d}", token=tk["ops"]).json) for d in w.m.deps}
    check("a plan changes nothing a deployment runs", before_dep == after_dep, (before_dep, after_dep))
    w.verify("after plan, exposures unchanged")
    if ups:
        check("slots 1 with closable exposures -> exactly 1 upgrade", len(ups) == 1, ups)
    r = call("POST", "/plans", {"day": 7, "slots": 1}, tk["ops"], nk())
    expect("plan for an earlier day -> 409 stale_time", r, 409, "stale_time")
    r = call("POST", "/plans", {"day": 8, "slots": 1}, tk["ops"], nk())
    expect("plan for planned day -> 409 already_planned", r, 409, "already_planned")
    ups = w.plan(9, 1000)  # 9 % 7 = 2: p4 in, p2 out
    check("slots 1000 plan: rules hold and it is bounded by closable pairs", ups is not None)
    w.verify("after carrying out plan day 9")
    w.change("p2", 10, win=[3])  # 10 % 7 = 3
    ups = w.plan(10, 1000)
    check("plan after a windows change uses the new windows (p2 now eligible)",
          ups is not None and any(u["deployment_id"] == "p2" for u in ups) or not w.m.closable("p2", "libz", 10), ups)
    w.verify("after plan day 10")
    w.release("libw", "2.0.0", 11)
    ups = w.plan(11, 1000)
    w.verify("after plan day 11 (libw fix released)")
    # no exposures -> no upgrades needed, any count < slots fine; a plan on a day without windows
    ups = w.plan(12, 5)
    w.verify("after plan day 12")


def sec_days():
    w = World([("d1", "t1", 3, ALLW)])
    tk = w.tok
    w.release("libz", "1.0.0", 0, name="day 0 accepted after reset")
    w.release("libz", "1.1.0", 5)
    w.release("libz", "1.2.0", 4, want=409, code="stale_time", name="lower day -> 409 stale_time")
    w.release("libz", "1.2.0", 5, name="equal day is not stale; stale request created nothing")
    w.release("libz", "1.0.0", 50, want=409, code="already_released", name="409 at day 50")
    w.release("libz", "9.9", 60, want=422, code="validation_failed", name="422 at day 60")
    r = call("POST", "/deployments/nope/scans", {"day": 70, "packages": []}, tk["scanner"], nk())
    expect("404 at day 70", r, 404)
    r = call("POST", "/releases", {"package": "libz", "version": "8.0.0", "day": 80}, tk["scanner"], nk())
    expect("403 at day 80", r, 403)
    r = call("POST", "/releases", {"package": "libz", "version": "8.0.0", "day": 80}, None, nk())
    expect("401 at day 80", r, 401)
    r = call("POST", "/releases", {"package": "libz", "version": "8.0.0", "day": 80}, tk["feed"], None)
    expect("missing key at day 80 -> 422", r, 422)
    w.release("libz", "1.3.0", 6, name="refusals at higher days did not raise the day")
    r = call("GET", "/summary", token=tk["ops"])
    check("summary day = highest accepted (6)", r.status == 200 and r.json and r.json["day"] == 6, r)
    big = 10 ** 15
    r = call("POST", "/releases", {"package": "libz", "version": "5.0.0", "day": big}, tk["feed"], nk())
    if r.status == 201:
        r = call("GET", "/summary", token=tk["ops"])
        check("huge day accepted and reported exactly", r.status == 200 and r.json and r.json["day"] == big, r)
    else:
        no5xx("huge day 10**15 -> client error or accepted", r)
        warn("day 10**15 refused", r)
    r = call("POST", "/releases", {"package": "libz", "version": "5.0.1", "day": 10 ** 40}, tk["feed"], nk())
    no5xx("day 10**40 -> client error or accepted", r)


def sec_idem():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 3, ALLW)])
    tk = w.tok
    for k in ["", "x" * 201]:
        r = call("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 1}, tk["feed"], k)
        expect(f"Idempotency-Key of length {len(k)} -> 422", r, 422, "validation_failed")
    r = call("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 1}, tk["feed"], "y" * 200)
    expect("Idempotency-Key of length 200 accepted", r, 201)
    w.m.add_release("libz", (1, 0, 0), 1)
    endpoints = [("POST", "/releases"), ("POST", "/advisories"), ("POST", "/advisories/A1/exploited"),
                 ("POST", "/deployments/d1/scans"), ("POST", "/deployments/d1/changes"), ("POST", "/tokens"), ("POST", "/plans")]
    bodies = {"/releases": {"package": "libz", "version": "1.1.0", "day": 1},
              "/advisories": {"advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}],
                              "severity": 80, "likelihood": 1, "day": 1},
              "/advisories/A1/exploited": {"day": 2},
              "/deployments/d1/scans": {"day": 2, "packages": [{"package": "libz", "version": "1.0.0"}]},
              "/deployments/d1/changes": {"day": 2, "criticality": 4},
              "/tokens": {"team_id": "t2", "token": "t2-new", "day": 2},
              "/plans": {"day": 2, "slots": 5}}
    who = {"/releases": "feed", "/advisories": "feed", "/advisories/A1/exploited": "feed",
           "/deployments/d1/scans": "scanner", "/deployments/d1/changes": "ops", "/tokens": "ops", "/plans": "ops"}
    keys = {}
    for m, p in endpoints:
        r = call(m, p, bodies[p], tk[who[p]], None)
        expect(f"{p}: missing Idempotency-Key -> 422", r, 422, "validation_failed")
        k = keys[p] = "key-" + nk()
        r1 = call(m, p, bodies[p], tk[who[p]], k)
        check(f"{p}: first request accepted", r1.status in (200, 201), r1)
        r2 = call(m, p, bodies[p], tk[who[p]], k)
        check(f"{p}: repeat returns first response (status and body)", (r2.status, r2.json) == (r1.status, r1.json), (r1, r2))
        keys[p] = (k, r1)
        if p == "/releases":
            w.m.add_release("libz", (1, 1, 0), 1)
        elif p == "/advisories":
            w.m.add_adv("A1", "libz", ((None, (1, 1, 0)),), 80, 1, 1)
        elif p == "/advisories/A1/exploited":
            w.m.exploit("A1", 2)
        elif p == "/deployments/d1/scans":
            w.m.scan("d1", {"libz": (1, 0, 0)}, 2)
        elif p == "/deployments/d1/changes":
            w.m.change("d1", 2, crit=4)
        elif p == "/plans":
            w.m.accept(2)
    w.tok["t2"] = "t2-new"
    w.verify("repeats changed nothing (no second release/advisory/scan/change/plan)", deps=True)
    # different body same key -> reuse; different path same key -> reuse
    k, _ = keys["/releases"]
    r = call("POST", "/releases", {"package": "libz", "version": "1.2.0", "day": 2}, tk["feed"], k)
    expect("same key, different body -> 409 idempotency_key_reuse", r, 409, "idempotency_key_reuse")
    r = call("POST", "/advisories/A1/exploited", {"day": 2}, tk["feed"], k)
    expect("same key, different path -> 409 idempotency_key_reuse", r, 409, "idempotency_key_reuse")
    r = call("POST", "/plans", {"day": 3, "slots": 0}, tk["ops"], k)
    check("same key used by another caller is independent (ops plan with feed's key)", r.status == 201, r)
    w.m.accept(3)
    # replay before stale_time
    k, r1 = keys["/releases"]
    r = call("POST", "/releases", bodies["/releases"], tk["feed"], k)
    check("repeat of day-1 request after day 3 returns first response, not stale_time", (r.status, r.json) == (r1.status, r1.json), r)
    k, r1 = keys["/plans"]
    r = call("POST", "/plans", bodies["/plans"], tk["ops"], k)
    check("repeat of plan returns same plan (not already_planned)", (r.status, r.json) == (r1.status, r1.json), r)
    # repeat of a refusal
    kr = nk()
    rr1 = call("POST", "/deployments/d2/scans", {"day": 3, "packages": [{"package": "libz", "version": "4.0.0"}]}, tk["scanner"], kr)
    expect("scan of unreleased -> 409 unknown_release", rr1, 409, "unknown_release")
    w.release("libz", "4.0.0", 3)
    rr2 = call("POST", "/deployments/d2/scans", {"day": 3, "packages": [{"package": "libz", "version": "4.0.0"}]}, tk["scanner"], kr)
    check("repeat of a refused request returns the refusal again, even though it would now succeed",
          (rr2.status, rr2.json) == (rr1.status, rr1.json), rr2)
    ks = nk()
    s1 = call("POST", "/releases", {"package": "libz", "version": "4.5.0", "day": 1}, tk["feed"], ks)
    expect("stale request refused", s1, 409, "stale_time")
    s2 = call("POST", "/releases", {"package": "libz", "version": "4.5.0", "day": 1}, tk["feed"], ks)
    check("repeat of stale_time refusal returns it again", (s2.status, s2.json) == (s1.status, s1.json), s2)
    # key kept across token change
    kf = nk()
    f1 = call("POST", "/releases", {"package": "libz", "version": "5.0.0", "day": 3}, tk["feed"], kf)
    w.m.add_release("libz", (5, 0, 0), 3)
    r = call("POST", "/tokens", {"role": "feed", "token": "feed-new-" + kf, "day": 3}, tk["ops"], nk())
    expect("rotate feed token", r, 200)
    old = tk["feed"]
    w.tok["feed"] = tk["feed"] = "feed-new-" + kf
    f2 = call("POST", "/releases", {"package": "libz", "version": "5.0.0", "day": 3}, tk["feed"], kf)
    check("feed keeps its keys after a new token: repeat returns first response", (f2.status, f2.json) == (f1.status, f1.json), f2)
    f3 = call("POST", "/releases", {"package": "libz", "version": "5.0.1", "day": 3}, tk["feed"], kf)
    expect("feed keeps its keys after a new token: different body -> reuse", f3, 409, "idempotency_key_reuse")
    r = call("POST", "/releases", {"package": "libz", "version": "5.0.0", "day": 3}, old, kf)
    expect("old feed token -> 401 even for a repeat", r, 401)
    # team keys: two different teams are different callers
    # whitespace-different but same JSON body: reading register
    kb = nk()
    b1 = call("POST", "/releases", raw=b'{"package":"libz","version":"6.0.0","day":3}', token=tk["feed"], key=kb)
    b2 = call("POST", "/releases", raw=b'{"day":3, "version":"6.0.0", "package":"libz"}', token=tk["feed"], key=kb)
    w.m.add_release("libz", (6, 0, 0), 3)
    if (b2.status, b2.json) == (b1.status, b1.json):
        warn("same key + same JSON with different key order/spacing treated as the same body (reading: body compared as JSON)")
    else:
        check("same key + reordered JSON -> 409 idempotency_key_reuse (byte comparison reading)", ecode(b2) == "idempotency_key_reuse", b2)
    w.verify("idempotency end state")


def sec_tokens():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 3, ALLW)])
    tk = dict(w.tok)
    r = call("POST", "/tokens", {"team_id": "t1", "token": "T1-new", "day": 12}, tk["ops"], nk())
    check("rotate team token -> 200 {token:{team_id,day}}", r.status == 200 and r.json == {"token": {"team_id": "t1", "day": 12}}, r)
    check("answer does not repeat the token", b"T1-new" not in r.raw, r)
    r = call("GET", "/deployments/d1", token=tk["t1"])
    expect("old team token -> 401", r, 401, "unauthenticated")
    r = call("GET", "/deployments/d1", token="T1-new")
    expect("new team token acts as the team", r, 200)
    r = call("GET", "/deployments/d2", token="T1-new")
    expect("new team token still scoped to its team", r, 404)
    r = call("POST", "/tokens", {"role": "scanner", "token": "S-new", "day": 12}, tk["ops"], nk())
    check("rotate scanner token -> 200 without the token", r.status == 200 and b"S-new" not in r.raw, r)
    if r.status == 200 and r.json != {"token": {"role": "scanner", "day": 12}}:
        warn("role rotation answer shape (reading: {token:{role,day}})", r)
    r = call("POST", "/deployments/d1/scans", {"day": 12, "packages": []}, tk["scanner"], nk())
    expect("old scanner token -> 401", r, 401)
    r = call("POST", "/deployments/d1/scans", {"day": 12, "packages": []}, "S-new", nk())
    expect("new scanner token works", r, 200)
    for n, t in {"ops token": tk["ops"], "current feed": tk["feed"], "other team current": tk["t2"],
                 "old team token": tk["t1"], "old scanner token": tk["scanner"], "current team own": "T1-new"}.items():
        r = call("POST", "/tokens", {"team_id": "t2", "token": t, "day": 12}, tk["ops"], nk())
        expect(f"token taken ({n}) -> 409 token_taken", r, 409, "token_taken")
    for n, b in {"role and team_id": {"role": "feed", "team_id": "t1", "token": "q1", "day": 12},
                 "neither": {"token": "q2", "day": 12}, "role ops": {"role": "ops", "token": "q3", "day": 12},
                 "role team": {"role": "team", "token": "q4", "day": 12},
                 "empty token": {"team_id": "t1", "token": "", "day": 12},
                 "token not string": {"team_id": "t1", "token": 5, "day": 12},
                 "missing token": {"team_id": "t1", "day": 12}, "missing day": {"team_id": "t1", "token": "q5"},
                 "extra": {"team_id": "t1", "token": "q6", "day": 12, "x": 1},
                 "team_id null": {"team_id": None, "token": "q7", "day": 12},
                 "keys feed=true": {"feed": True, "token": "q8", "day": 12}}.items():
        r = call("POST", "/tokens", b, tk["ops"], nk())
        expect(f"tokens {n} -> 422", r, 422, "validation_failed")
    r = call("POST", "/tokens", {"team_id": "t9", "token": "q9", "day": 12}, tk["ops"], nk())
    expect("tokens unknown team -> 404", r, 404, "not_found")
    r = call("POST", "/tokens", {"team_id": "t2", "token": "q10", "day": 11}, tk["ops"], nk())
    expect("tokens stale day -> 409 stale_time", r, 409, "stale_time")
    r = call("GET", "/deployments/d2", token="q10")
    expect("refused rotation gave no token", r, 401)
    r = call("POST", "/tokens", {"role": "feed", "token": "F-new", "day": 12}, tk["ops"], nk())
    expect("rotate feed", r, 200)
    r = call("POST", "/tokens", {"role": "feed", "token": tk["feed"], "day": 12}, tk["ops"], nk())
    expect("feed's own old token cannot come back -> 409 token_taken", r, 409, "token_taken")
    r = call("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 12}, "F-new", nk())
    expect("new feed token publishes", r, 201)
    r = call("POST", "/tokens", {"team_id": "t1", "token": "T1-third", "day": 13}, tk["ops"], nk())
    expect("rotate t1 again", r, 200)
    r = call("GET", "/deployments/d1", token="T1-new")
    expect("second-generation token now unknown", r, 401)


def sec_transfer():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 2, [1, 4])])
    tk = w.tok
    for v in ["1.0.0", "1.1.0", "2.0.0"]:
        w.release("libz", v, 1)
    w.scan("d1", {"libz": "1.0.0"}, 2)
    w.scan("d2", {"libz": "1.1.0"}, 2)
    w.advisory("A1", "libz", [(None, "2.0.0")], 92, 10, 3)
    w.exploit("A1", 4)
    w.change("d2", 5, crit=4)
    kp = nk()
    rp = call("POST", "/plans", {"day": 6, "slots": 1}, tk["ops"], kp)
    expect("plan before export", rp, 201)
    w.m.accept(6)
    kr = nk()
    rref = call("POST", "/deployments/d1/scans", {"day": 6, "packages": [{"package": "libz", "version": "9.0.0"}]}, tk["scanner"], kr)
    call("POST", "/tokens", {"team_id": "t1", "token": "T1-rot", "day": 6}, tk["ops"], nk())
    old_t1 = tk["t1"]
    tk["t1"] = "T1-rot"
    ex = call("GET", "/_test/export")
    check("export -> 200 JSON", ex.status == 200 and ex.json is not None, ex)
    if ex.status != 200:
        return
    check("export within 1 s", ex.el <= 1.0, ex.el)
    model_at_export = w.m.copy()
    # mutate after export
    k_after = nk()
    w.release("libz", "3.0.0", 8, key=k_after)
    w.scan("d1", {"libz": "3.0.0"}, 8)
    # import garbage -> 422, nothing changes
    snap = call("GET", "/_test/export").raw
    junk = [b"", b"{", b"[]", b"null", b"{}", b'{"teams": []}', json.dumps({"x": 1}).encode(),
            json.dumps(w.reset_body).encode()]
    if isinstance(ex.json, dict) and ex.json:
        k0 = sorted(ex.json)[0]
        junk.append(json.dumps({k: v for k, v in ex.json.items() if k != k0}).encode())
    for j in junk:
        r = call("POST", "/_test/import", raw=j)
        if j.startswith(b'{"') and len(j) > 200:
            if r.status != 422:
                no5xx("import of a truncated export -> not 5xx", r)
                warn("import of export with a top-level key removed not refused", r)
            continue
        expect(f"import foreign document {j[:30]!r} -> 422", r, 422, "validation_failed")
    snap2 = call("GET", "/_test/export").raw
    check("refused imports changed nothing (export identical)", snap == snap2, "exports differ")
    w.verify("refused imports changed nothing")
    # import the earlier export
    r = call("POST", "/_test/import", raw=ex.raw)
    expect("import own export -> 204", r, 204)
    w.m = model_at_export
    w.verify("after import: state as at export")
    ex2 = call("GET", "/_test/export")
    if ex2.json != ex.json:
        warn("re-export after import differs from the imported document")
    r = call("POST", "/plans", {"day": 6, "slots": 1}, tk["ops"], kp)
    check("after import: repeat of plan returns first response", (r.status, r.json) == (rp.status, rp.json), r)
    r = call("POST", "/plans", {"day": 6, "slots": 2}, tk["ops"], nk())
    expect("after import: day 6 already planned", r, 409, "already_planned")
    r = call("POST", "/deployments/d1/scans", {"day": 6, "packages": [{"package": "libz", "version": "9.0.0"}]}, tk["scanner"], kr)
    check("after import: repeat of refusal returns the refusal", (r.status, r.json) == (rref.status, rref.json), r)
    r = call("GET", "/deployments/d1", token="T1-rot")
    expect("after import: rotated token works", r, 200)
    r = call("GET", "/deployments/d1", token=old_t1)
    expect("after import: replaced token unknown", r, 401)
    r = call("POST", "/tokens", {"team_id": "t2", "token": old_t1, "day": 6}, tk["ops"], nk())
    expect("after import: held-token history kept (token_taken)", r, 409, "token_taken")
    r = call("POST", "/releases", {"package": "libz", "version": "0.0.1", "day": 5}, tk["feed"], nk())
    expect("after import: highest day restored (5 is stale)", r, 409, "stale_time")
    r = call("POST", "/releases", {"package": "libz", "version": "3.0.0", "day": 7}, tk["feed"], k_after)
    check("after import: a key first used after the export is new again", r.status == 201, r)
    # reset then import into a fresh state
    call("POST", "/_test/reset", reset_ok_body())
    r = call("POST", "/_test/import", raw=ex.raw)
    expect("import over a different reset -> 204", r, 204)
    w.m = model_at_export.copy()
    w.verify("import over different state restores exported state")
    r = call("GET", "/summary", token="O")
    expect("import replaced tokens of the reset", r, 401)


def sec_malformed():
    w = World([("d1", "t1", 3, ALLW)])
    tk = w.tok
    w.release("libz", "1.0.0", 1)
    w.advisory("A1", "libz", [(None, None)], 50, 1, 1)
    eps = [("/_test/reset", None), ("/_test/import", None), ("/tokens", "ops"), ("/releases", "feed"),
           ("/advisories", "feed"), ("/advisories/A1/exploited", "feed"), ("/deployments/d1/scans", "scanner"),
           ("/deployments/d1/changes", "ops"), ("/plans", "ops")]
    deep = b"[" * 100000 + b"]" * 100000
    deepo = b'{"a":' * 50000 + b"1" + b"}" * 50000
    payloads = {"empty": b"", "syntax": b"{", "text": b"not json", "array": b"[]", "null": b"null", "number": b"123",
                "string": b'"s"', "object empty": b"{}", "truncated": b'{"day": ', "invalid utf8": b'{"day": "\xff\xfe"}',
                "bom": b"\xef\xbb\xbf{}", "NaN": b'{"day": NaN}', "deep array": deep, "deep object": deepo,
                "trailing garbage": b'{"day": 1} x', "two docs": b'{"day":1}{"day":1}'}
    for p, who in eps:
        for n, raw in payloads.items():
            r = call("POST", p, raw=raw, token=tk[who] if who else None, key=nk() if who else None)
            expect(f"{p} {n} -> 422", r, 422, "validation_failed")
    # valid bodies with odd content types and chunked transfer
    vb = json.dumps({"package": "libz", "version": "1.5.0", "day": 1}).encode()
    for n, ct in {"text/plain": "text/plain", "no content type": None, "json charset": "application/json; charset=utf-8",
                  "form": "application/x-www-form-urlencoded"}.items():
        vb = json.dumps({"package": "libz", "version": f"1.5.{len(n)}", "day": 1}).encode()
        r = call("POST", "/releases", raw=vb, token=tk["feed"], key=nk(), ctype=ct)
        no5xx(f"valid release with content type {n} -> not 5xx", r)
        if r.status == 201:
            w.m.add_release("libz", pv(f"1.5.{len(n)}"), 1)
        elif n == "json charset":
            check("valid release with application/json; charset=utf-8 accepted", False, r)
        else:
            warn(f"valid JSON with content type {n} refused ({r.status})")
    # chunked
    s = socket.create_connection((HOST, PORT), timeout=5)
    body = json.dumps({"package": "libz", "version": "1.6.0", "day": 1}).encode()
    chunks = b"".join(b"%x\r\n%s\r\n" % (len(body[i:i + 7]), body[i:i + 7]) for i in range(0, len(body), 7)) + b"0\r\n\r\n"
    s.sendall(b"POST /releases HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + tk["feed"].encode() +
              b"\r\nIdempotency-Key: " + nk().encode() + b"\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n" + chunks)
    try:
        out = s.recv(65536)
    except Exception as e:
        out = repr(e).encode()
    s.close()
    st = out.split(b" ")[1] if out.startswith(b"HTTP/") else b"?"
    if st == b"201":
        w.m.add_release("libz", (1, 6, 0), 1)
        check("chunked valid release -> 201", True)
    else:
        check("chunked valid release -> 201 or a 4xx (not 5xx, not hang)", st.startswith(b"4"), out[:200])
        warn("chunked request body refused", out[:100])
    # huge body
    big = b'{"package": "libz", "version": "1.7.0", "day": 1, "x": "' + b"a" * (20 * 1024 * 1024) + b'"}'
    t = time.time()
    try:
        r = call("POST", "/releases", raw=big, token=tk["feed"], key=nk(), limit=5)
        check("20 MiB body -> 4xx", 400 <= r.status < 500, r)
    except Exception as e:
        warn("20 MiB body: connection dropped by server", repr(e))
    drop_conn()
    r = call("GET", "/health")
    expect("alive after 20 MiB body", r, 200)
    # declared length bigger than sent, then close
    s = socket.create_connection((HOST, PORT), timeout=5)
    s.sendall(b"POST /releases HTTP/1.1\r\nHost: x\r\nContent-Length: 1000\r\n\r\n{\"day\"")
    s.close()
    for cl in [b"-1", b"abc", b"99999999999999999999"]:
        s = socket.create_connection((HOST, PORT), timeout=3)
        s.sendall(b"POST /releases HTTP/1.1\r\nHost: x\r\nContent-Length: " + cl + b"\r\n\r\n{}")
        try:
            out = s.recv(4096)
        except Exception:
            out = b""
        s.close()
        st = out.split(b" ")[1] if out.startswith(b"HTTP/") else b"(closed)"
        check(f"Content-Length {cl.decode()} -> 4xx or closed, not 5xx", not st.startswith(b"5"), out[:120])
    # idle / slow connections must not starve the service (50 in flight is the spec's load)
    socks = []
    for i in range(60):
        try:
            s = socket.create_connection((HOST, PORT), timeout=3)
            s.sendall(b"GET /summary HTTP/1.1\r\nHost: x\r\n")
            socks.append(s)
        except Exception:
            break
    t = time.time()
    drop_conn()
    r = call("GET", "/health")
    check("with 60 half-open connections, /health answers within 1 s", r.status == 200 and time.time() - t < 1.0, r)
    for s in socks:
        s.close()
    # long strings / many items
    r = call("POST", "/releases", {"package": "libz", "version": "1." + "1" * 100000 + ".0", "day": 1}, tk["feed"], nk())
    expect("100k-digit version -> 422", r, 422)
    r = call("POST", "/releases", {"package": "a" * 100000, "version": "1.0.0", "day": 1}, tk["feed"], nk())
    expect("100k-char package -> 422", r, 422)
    r = call("POST", "/tokens", {"team_id": "t1", "token": "z" * 100000, "day": 1}, tk["ops"], nk())
    no5xx("100k-char token -> not 5xx", r)
    if r.status == 200:
        w.tok["t1"] = "z" * 100000
    r = call("POST", "/deployments/d1/scans", {"day": 1, "packages": [{"package": f"p{i}", "version": "1.0.0"} for i in range(20000)]},
             tk["scanner"], nk())
    check("scan with 20000 unknown packages -> 409/422 within 1 s", r.status in (409, 422) and r.el < 1.0, r)
    r = call("POST", "/advisories", {"advisory_id": "BIG", "package": "libz", "ranges": [{"introduced": None, "fixed": None}] * 100000,
                                     "severity": 1, "likelihood": 1, "day": 1}, tk["feed"], nk())
    expect("advisory with 100000 ranges -> 422", r, 422)
    r = call("POST", "/advisories", {"advisory_id": "BIGSEV", "package": "libz", "ranges": [{"introduced": None, "fixed": None}],
                                     "severity": 10 ** 100, "likelihood": 1, "day": 1}, tk["feed"], nk())
    expect("severity 10**100 -> 422", r, 422)
    r = call("POST", "/releases", raw=b'{"package":"libz","package":"libz","version":"1.9.0","day":1}', token=tk["feed"], key=nk())
    no5xx("duplicate JSON keys -> not 5xx", r)
    if r.status == 201:
        w.m.add_release("libz", (1, 9, 0), 1)
    r = call("POST", "/releases", raw=b'{"package":"\\u006cibq","version":"1.0.0","day":1}', token=tk["feed"], key=nk())
    expect("JSON unicode escape in package name decodes (libq) -> 201", r, 201)
    w.m.add_release("libq", (1, 0, 0), 1)
    # methods and paths
    paths = ["/health", "/_test/reset", "/_test/import", "/_test/export", "/tokens", "/releases", "/advisories",
             "/advisories/A1", "/advisories/A1/exploited", "/deployments/d1", "/deployments/d1/scans",
             "/deployments/d1/changes", "/exposures", "/plans", "/summary"]
    for p in paths:
        for m in ["PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "FOO"]:
            r = call(m, p, raw=b"{}", token=tk["ops"])
            check(f"{m} {p} -> 4xx", 400 <= r.status < 500, r)
    for m, p in [("GET", "/releases"), ("GET", "/plans"), ("GET", "/tokens"), ("POST", "/summary"), ("POST", "/exposures"),
                 ("GET", "/_test/reset"), ("POST", "/_test/export"), ("POST", "/health"), ("GET", "/deployments"),
                 ("GET", "/advisories"), ("GET", "/deployments/d1/scans")]:
        r = call(m, p, raw=b"{}" if m == "POST" else None, token=tk["ops"], key=nk() if m == "POST" else None)
        check(f"{m} {p} (not in spec) -> 4xx", 400 <= r.status < 500, r)
    for p in ["/nope", "/deployments/d1/extra", "/deployments/", "/advisories//exploited", "/", "/summary/x",
              "/deployments/%2e%2e/d1", "/" + "a" * 10000]:
        r = call("GET", p, token=tk["ops"])
        check(f"GET {p[:40]} -> 4xx", 400 <= r.status < 500, r)
    r = call("HEAD", "/health")
    no5xx("HEAD /health -> not 5xx", r)
    drop_conn()
    for raw in [b"GARBAGE\r\n\r\n", b"GET / HTTP/9.9\r\n\r\n", b"\x16\x03\x01\x00\xa5\x01\x00\x00\xa1\x03\x03" + b"\x00" * 64,
                b"GET /health HTTP/1.1\r\nHost: x\r\n" + b"X-A: " + b"a" * 100000 + b"\r\n\r\n"]:
        s = socket.create_connection((HOST, PORT), timeout=3)
        try:
            s.sendall(raw)
            out = s.recv(4096)
        except Exception:
            out = b""
        s.close()
        st = out.split(b" ")[1] if out.startswith(b"HTTP/") else b"(closed)"
        check(f"raw {raw[:15]!r} -> 4xx or closed, not 5xx", not st.startswith(b"5"), out[:120])
    r = call("GET", "/health")
    expect("alive after malformed traffic", r, 200)
    w.verify("malformed input changed nothing")
    r = call("POST", "/releases", {"package": "libz", "version": "1.8.0", "day": 10 ** 400}, tk["feed"], nk())
    no5xx("day 10**400 -> not 5xx", r)


def par(n, fn):
    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(fn, range(n)))


def sec_parallel():
    w = World([(f"d{i:02d}", "t1", 1 + i % 5, ALLW) for i in range(50)])
    tk = w.tok
    t0 = time.time()
    rs = par(50, lambda i: call("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 1}, tk["feed"], nk()))
    st = sorted(r.status for r in rs)
    check("50 parallel identical releases, different keys: exactly one 201", st.count(201) == 1 and st.count(409) == 49, st)
    check("... the 409s are already_released", all(ecode(r) == "already_released" for r in rs if r.status == 409), [r for r in rs if r.status == 409][:2])
    w.m.add_release("libz", (1, 0, 0), 1)
    for v in ["1.1.0", "2.0.0"]:
        w.release("libz", v, 1)
    k = nk()
    body = {"advisory_id": "PA", "package": "libz", "ranges": [{"introduced": None, "fixed": "2.0.0"}], "severity": 90,
            "likelihood": 1, "day": 1}
    rs = par(50, lambda i: call("POST", "/advisories", body, tk["feed"], k))
    check("50 parallel repeats of one advisory (same key): all identical 201", len({(r.status, r.raw) for r in rs}) == 1 and rs[0].status == 201,
          {(r.status, r.raw[:80]) for r in rs})
    w.m.add_adv("PA", "libz", ((None, (2, 0, 0)),), 90, 1, 1)
    r = call("POST", "/advisories", body, tk["feed"], nk())
    expect("only one advisory was created", r, 409, "already_exists")
    rs = par(50, lambda i: call("POST", f"/deployments/d{i:02d}/scans",
                                {"day": 2, "packages": [{"package": "libz", "version": ["1.0.0", "1.1.0", "2.0.0"][i % 3]}]},
                                tk["scanner"], nk()))
    check("50 parallel scans of different deployments -> all 200", all(r.status == 200 for r in rs), [r for r in rs if r.status != 200][:3])
    for i in range(50):
        w.m.scan(f"d{i:02d}", {"libz": pv(["1.0.0", "1.1.0", "2.0.0"][i % 3])}, 2)
    w.verify("after parallel scans")
    rs = par(50, lambda i: call("POST", "/advisories/PA/exploited", {"day": 2}, tk["feed"], nk()))
    st = sorted(r.status for r in rs)
    check("50 parallel exploited flags: one 200, rest 409 already_exploited", st.count(200) == 1 and st.count(409) == 49, st)
    w.m.exploit("PA", 2)
    rs = par(50, lambda i: call("POST", "/plans", {"day": 3, "slots": 10}, tk["ops"], nk()))
    st = sorted(r.status for r in rs)
    check("50 parallel plans for one day: one 201, rest 409 already_planned", st.count(201) == 1 and st.count(409) == 49, st)
    w.m.accept(3)
    ok = [r for r in rs if r.status == 201]
    if ok:
        errs = w.m.plan_errors(3, 10, ok[0].json["plan"]["upgrades"])
        check("parallel plan follows rules", not errs, errs)
    # same new token for different teams at once
    w2 = World([("d1", f"t{i}", 1, ALLW) for i in range(1)], teams=[f"t{i}" for i in range(20)])
    rs = par(20, lambda i: call("POST", "/tokens", {"team_id": f"t{i}", "token": "SAME", "day": 1}, w2.tok["ops"], nk()))
    st = sorted(r.status for r in rs)
    check("20 parallel rotations to the same token: one 200, rest 409 token_taken", st.count(200) == 1 and st.count(409) == 19, st)
    rs = par(30, lambda i: call("POST", "/tokens", {"team_id": "t1", "token": f"NEW{i}", "day": 1}, w2.tok["ops"], nk()))
    check("30 parallel rotations of one team -> all 200", all(r.status == 200 for r in rs), {r.status for r in rs})
    valid = [i for i in range(30) if call("GET", "/exposures", token=f"NEW{i}").status == 200]
    check("after racing rotations exactly one token is valid", len(valid) == 1, valid)
    # days racing: the highest-day request must be accepted
    w3 = World([("d1", "t1", 1, ALLW)])
    order = list(range(1, 51))
    random.shuffle(order)
    rs = par(50, lambda i: (order[i], call("POST", "/releases", {"package": "libr", "version": f"1.{order[i]}.0", "day": order[i]}, w3.tok["feed"], nk())))
    acc = sorted(d for d, r in rs if r.status == 201)
    bad = [(d, r) for d, r in rs if r.status not in (201, 409) or (r.status == 409 and ecode(r) != "stale_time")]
    check("racing days: every answer is 201 or 409 stale_time", not bad, bad[:3])
    check("racing days: the day-50 request is accepted", 50 in acc, acc)
    r = call("GET", "/summary", token=w3.tok["ops"])
    check("racing days: summary day 50", r.json and r.json.get("day") == 50, r)
    # accepted requests must be serialisable in non-decreasing day order: replay their repeats
    lat = [r.el for _, r in rs]
    check("racing: max latency under 1 s", max(lat) < 1.0, max(lat))
    # mixed storm 50 in flight
    def mix(i):
        k = i % 5
        if k == 0:
            return call("GET", "/exposures?limit=500", token=tk["ops"])
        if k == 1:
            return call("GET", "/summary", token=tk["ops"])
        if k == 2:
            return call("GET", f"/deployments/d{i % 50:02d}", token=tk["t1"])
        if k == 3:
            return call("POST", "/releases", {"package": "storm", "version": f"1.0.{i}", "day": 3}, tk["feed"], nk())
        return call("POST", f"/deployments/d{i % 50:02d}/scans", {"day": 3, "packages": [{"package": "libz", "version": "2.0.0"}]}, tk["scanner"], nk())
    with ThreadPoolExecutor(50) as ex:
        rs = list(ex.map(mix, range(1000)))
    check("mixed storm (1000 requests, 50 in flight): no 5xx/errors", all(0 < r.status < 500 for r in rs),
          {r.status for r in rs})
    check("mixed storm: all within 1 s", max(r.el for r in rs) < 1.0, max(r.el for r in rs))


# ----------------------------------------------------------------- heavy: full data volume and a quarter
def gen_world(seed, n_teams=20, n_deps=300, n_pk=100, per_pk=30, n_adv=600, pkgs_per_dep=30, days=180):
    rnd = random.Random(seed)
    teams = [f"team-{i:02d}" for i in range(n_teams)]
    deps = [(f"dep-{i:03d}", teams[i % n_teams], rnd.randint(1, 5), sorted(rnd.sample(range(7), rnd.randint(1, 7))))
            for i in range(n_deps)]
    pkgs = [f"pkg-{i:02d}" for i in range(n_pk)]
    vers = {p: [(1, m, pt) for m in range(10) for pt in range(per_pk // 10)][:per_pk] for p in pkgs}
    for p in pkgs:
        vers[p] = sorted(set((rnd.randint(0, 3), rnd.randint(0, 12), rnd.randint(0, 12)) for _ in range(per_pk * 3)))[:per_pk]
        while len(vers[p]) < per_pk:
            vers[p].append((9, len(vers[p]), 0))
        vers[p].sort()
    ev = {d: [] for d in range(days)}
    for p in pkgs:
        rel_days = sorted([0] * 5 + [rnd.randint(1, days - 1) for _ in range(per_pk - 5)])
        for v, d in zip(vers[p], rel_days):
            ev[d].append(("rel", p, v))
    for i in range(n_adv):
        p = rnd.choice(pkgs)
        vs = vers[p]
        rs = []
        for _ in range(rnd.choice([1, 1, 1, 2, 3])):
            a = rnd.randrange(len(vs))
            b = rnd.randrange(a + 1, len(vs) + 1)
            rs.append((None if rnd.random() < 0.3 else vs[a], None if b == len(vs) or rnd.random() < 0.1 else vs[b]))
        d = rnd.randint(0, days - 1)
        sev = rnd.choice([rnd.randint(0, 39), rnd.randint(40, 69), rnd.randint(70, 89), rnd.randint(90, 100)])
        ev[d].append(("adv", f"ADV-{i:04d}", p, tuple(rs), sev, rnd.randint(0, 1000)))
        if rnd.random() < 0.3:
            ev[min(days - 1, d + rnd.randint(0, 40))].append(("expl", f"ADV-{i:04d}"))
    for d in range(1, days):
        for _ in range(rnd.randint(0, 6)):
            ev[d].append(("self", rnd.randrange(n_deps), rnd.random(), rnd.random()))
        if rnd.random() < 0.3:
            ev[d].append(("chg", rnd.randrange(n_deps), rnd.choice([None, rnd.randint(1, 5)]),
                          sorted(rnd.sample(range(7), rnd.randint(1, 7))) if rnd.random() < 0.5 else None))
    initial = {}
    for i, (dep, *_r) in enumerate(deps):
        initial[dep] = sorted(rnd.sample(pkgs, pkgs_per_dep)), [rnd.random() for _ in range(pkgs_per_dep)]
    return teams, deps, pkgs, ev, initial


def run_quarter(seed, slots, days, check_every, service=True, label="quarter", **kw):
    teams, deps, pkgs, ev, initial = gen_world(seed, days=days, **kw)
    if service:
        w = World(deps, teams=teams)
        m = w.m
    else:
        w = None
        m = Model(deps)
    loss = 0
    timing = {}
    t_start = time.time()

    def send(kind, fn):
        t = time.time()
        r = fn()
        timing.setdefault(kind, []).append(r.el if r is not None else time.time() - t)
        return r

    expl_pending = []
    for d in range(days):
        evs = ev[d]
        rels = [e for e in evs if e[0] == "rel"]
        if service:
            with ThreadPoolExecutor(16) as ex:
                rs = list(ex.map(lambda e: call("POST", "/releases", {"package": e[1], "version": fv(e[2]), "day": d}, w.tok["feed"], nk()), rels))
            for e, r in zip(rels, rs):
                timing.setdefault("release", []).append(r.el)
                if r.status != 201:
                    check(f"{label} d{d} release {e[1]} {fv(e[2])}", False, r)
        for e in rels:
            m.add_release(e[1], e[2], d)
        for e in evs:
            if e[0] == "adv":
                _, aid, p, rs_, sev, lik = e
                if service:
                    body = {"advisory_id": aid, "package": p, "ranges": [{"introduced": None if i is None else fv(i), "fixed": None if f is None else fv(f)} for i, f in rs_],
                            "severity": sev, "likelihood": lik, "day": d}
                    r = call("POST", "/advisories", body, w.tok["feed"], nk())
                    timing.setdefault("advisory", []).append(r.el)
                    if r.status != 201:
                        check(f"{label} d{d} advisory {aid}", False, r)
                m.add_adv(aid, p, rs_, sev, lik, d)
            elif e[0] == "expl" and e[1] in m.adv and m.adv[e[1]]["expl"] is None:
                if service:
                    r = call("POST", f"/advisories/{e[1]}/exploited", {"day": d}, w.tok["feed"], nk())
                    timing.setdefault("exploited", []).append(r.el)
                    if r.status != 200:
                        check(f"{label} d{d} exploited {e[1]}", False, r)
                m.exploit(e[1], d)
            elif e[0] == "chg":
                dep = deps[e[1]][0]
                if service:
                    body = {"day": d}
                    if e[2] is not None:
                        body["criticality"] = e[2]
                    if e[3] is not None:
                        body["windows"] = e[3]
                    if len(body) == 1:
                        body["criticality"] = 3
                    r = call("POST", f"/deployments/{dep}/changes", body, w.tok["ops"], nk())
                    timing.setdefault("change", []).append(r.el)
                    if r.status != 200:
                        check(f"{label} d{d} change {dep}", False, r)
                    m.change(dep, d, body.get("criticality"), body.get("windows"))
                else:
                    m.change(dep, d, e[2] if (e[2] is not None or e[3] is not None) else 3, e[3])
        scans = {}
        if d == 0:
            for dep, (ps, rr) in initial.items():
                pk = {}
                for p, x in zip(ps, rr):
                    avail = sorted(m.rel.get(p, ()))
                    pk[p] = avail[int(x * len(avail))]
                scans[dep] = pk
        for e in evs:
            if e[0] == "self":
                dep = deps[e[1]][0]
                pk = dict(scans.get(dep, m.deps[dep]["pk"]))
                if pk:
                    p = sorted(pk)[int(e[2] * len(pk))]
                    avail = sorted(m.rel.get(p, ()))
                    pk[p] = avail[int(e[3] * len(avail))]
                    scans[dep] = pk
        if service and scans:
            def do(item):
                dep, pk = item
                return call("POST", f"/deployments/{dep}/scans", {"day": d, "packages": [{"package": p, "version": fv(v)} for p, v in pk.items()]},
                            w.tok["scanner"], nk())
            with ThreadPoolExecutor(16) as ex:
                rs = list(ex.map(do, sorted(scans.items())))
            for (dep, _), r in zip(sorted(scans.items()), rs):
                timing.setdefault("scan", []).append(r.el)
                if r.status != 200:
                    check(f"{label} d{d} scan {dep}", False, r)
        for dep, pk in sorted(scans.items()):
            m.scan(dep, pk, d)
        # plan
        if service:
            r = call("POST", "/plans", {"day": d, "slots": slots}, w.tok["ops"], nk())
            timing.setdefault("plan", []).append(r.el)
            if r.status != 201:
                check(f"{label} d{d} plan", False, r)
                ups = []
            else:
                ups = r.json["plan"]["upgrades"]
                m.accept(d)
                errs = m.plan_errors(d, slots, ups)
                if errs:
                    check(f"{label} d{d} plan follows rules 3 and 4", False, errs)
                    ups = []
        else:
            m.accept(d)
            ups = m.baseline_plan(d, slots)
        by = m.carry_out(d, ups)
        if service and by:
            def do2(dep):
                pk = m.deps[dep]["pk"]
                return call("POST", f"/deployments/{dep}/scans", {"day": d, "packages": [{"package": p, "version": fv(v)} for p, v in pk.items()]},
                            w.tok["scanner"], nk())
            with ThreadPoolExecutor(16) as ex:
                rs = list(ex.map(do2, sorted(by)))
            for r in rs:
                timing.setdefault("scan", []).append(r.el)
                if r.status != 200:
                    check(f"{label} d{d} carry-out scan", False, r)
        loss += m.loss_today(d)
        if service and (d % check_every == check_every - 1 or d == days - 1):
            t = time.time()
            r = call("GET", "/summary", token=w.tok["ops"])
            timing.setdefault("summary", []).append(r.el)
            if r.json != m.summary():
                check(f"{label} d{d} summary equals oracle", False, (r, m.summary()))
            got, r2 = w.all_exposures()
            if got != m.exposures():
                check(f"{label} d{d} exposures equal oracle", False, (len(got or []), len(m.exposures())))
            else:
                print(f"     {label} d{d}: {len(got)} open exposures match oracle; risk {m.summary()['risk']}; elapsed {time.time() - t_start:.0f}s", flush=True)
    return loss, timing, w, m


def timing_report(label, timing):
    worst = []
    for k, v in sorted(timing.items()):
        v = sorted(v)
        print(f"     {label} {k}: n={len(v)} p50={v[len(v) // 2] * 1000:.0f}ms p99={v[int(len(v) * 0.99)] * 1000:.0f}ms max={v[-1] * 1000:.0f}ms")
        worst.append((v[-1], k))
    return max(worst)


def sec_quarter():
    """Full data volume quarter: 20 teams, 300 deployments x 30 packages, 100 packages x 30 releases = 3000, 600 advisories, 180 days."""
    seed = 11
    slots = 40
    loss_s, timing, w, m = run_quarter(seed, slots, 180, 30, label="quarter")
    mx = timing_report("quarter", timing)
    check("quarter: every request within 1 s at full volume", mx[0] < 1.0, mx)
    loss_b, *_ = run_quarter(seed, slots, 180, 30, service=False, label="baseline")
    print(f"INFO quarter loss: service {loss_s} vs section-14 policy {loss_b} (ratio {loss_s / max(1, loss_b):.3f})")
    if loss_s > loss_b:
        warn(f"service loss {loss_s} is higher than the section-14 policy {loss_b} on seed {seed}")
    # heavy reads at full volume
    tk = w.tok
    with ThreadPoolExecutor(50) as ex:
        rs = list(ex.map(lambda i: call("GET", "/exposures?limit=500" + ("&deployment_id=dep-%03d" % (i % 300) if i % 2 else ""), token=tk["ops"]), range(200)))
    check("full volume: 200 exposure reads at 50 in flight, all 200 within 1 s",
          all(r.status == 200 for r in rs) and max(r.el for r in rs) < 1.0, max(r.el for r in rs))
    with ThreadPoolExecutor(50) as ex:
        rs = list(ex.map(lambda i: call("GET", "/summary", token=tk["ops"]), range(200)))
    check("full volume: 200 summaries at 50 in flight within 1 s", all(r.status == 200 for r in rs) and max(r.el for r in rs) < 1.0,
          max(r.el for r in rs))
    r = call("POST", "/plans", {"day": 180, "slots": 1000}, tk["ops"], nk())
    check("full volume: plan with 1000 slots within 1 s", r.status == 201 and r.el < 1.0, (r.status, r.el))
    if r.status == 201:
        m.accept(180)
        errs = m.plan_errors(180, 1000, r.json["plan"]["upgrades"])
        check("full volume: 1000-slot plan follows rules", not errs, errs)
    ex_ = call("GET", "/_test/export")
    check(f"full volume: export within 1 s ({len(ex_.raw) / 1e6:.1f} MB)", ex_.status == 200 and ex_.el < 1.0, (ex_.status, ex_.el))
    r = call("POST", "/_test/import", raw=ex_.raw)
    check("full volume: import within 10 s", r.status == 204 and r.el < 10, (r.status, r.el))
    w.verify("full volume: after import", deps=True)
    r = call("POST", "/_test/reset", w.reset_body)
    check("full volume: reset within 10 s", r.status == 204 and r.el < 10, (r.status, r.el))


def sec_scale_quick():
    """Smaller quarter (60 deployments, 45 days) for frequent runs."""
    loss_s, timing, w, m = run_quarter(5, 15, 45, 15, label="mini", n_teams=5, n_deps=60, n_pk=30, per_pk=15, n_adv=120, pkgs_per_dep=12)
    mx = timing_report("mini", timing)
    check("mini quarter: every request within 1 s", mx[0] < 1.0, mx)
    loss_b, *_ = run_quarter(5, 15, 45, 15, service=False, label="mini-base", n_teams=5, n_deps=60, n_pk=30, per_pk=15, n_adv=120, pkgs_per_dep=12)
    print(f"INFO mini loss: service {loss_s} vs section-14 policy {loss_b}")


def concentrated(n_pkgs, label, days=6):
    """All 3,000 releases and 600 advisories (10 ranges each) on n_pkgs packages, 300 deployments in window."""
    rnd = random.Random(7 + n_pkgs)
    teams = [f"team-{i:02d}" for i in range(20)]
    deps = [(f"dep-{i:03d}", teams[i % 20], rnd.randint(1, 5), ALLW) for i in range(300)]
    w = World(deps, teams=teams)
    pkgs = [f"hot-{i}" for i in range(n_pkgs)]
    per = 3000 // n_pkgs
    vers = {p: [(i // 1000, (i // 10) % 100, i % 10) for i in range(per)] for p in pkgs}
    timing = {}

    def rec(k, r, ok):
        timing.setdefault(k, []).append(r.el)
        if not ok:
            check(f"{label} {k} accepted", False, r)
    items = [(p, v) for p in pkgs for v in vers[p]]
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda pv_: call("POST", "/releases", {"package": pv_[0], "version": fv(pv_[1]), "day": 0}, w.tok["feed"], nk()), items))
    for (p, v), r in zip(items, rs):
        rec("release", r, r.status == 201)
        w.m.add_release(p, v, 0)
    scans = {}
    for dep, *_ in deps:
        scans[dep] = {p: vers[p][rnd.randrange(per // 2)] for p in pkgs}
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda it: call("POST", f"/deployments/{it[0]}/scans", {"day": 1, "packages": [{"package": p, "version": fv(v)} for p, v in it[1].items()]},
                                         w.tok["scanner"], nk()), sorted(scans.items())))
    for (dep, pk), r in zip(sorted(scans.items()), rs):
        rec("scan", r, r.status == 200)
        w.m.scan(dep, pk, 1)
    for i in range(600):
        p = pkgs[i % n_pkgs]
        cuts = sorted(rnd.sample(range(per), 20))
        rngs = []
        for j in range(10):
            a, b = cuts[2 * j], cuts[2 * j + 1]
            rngs.append((None if (j == 0 and rnd.random() < 0.3) else vers[p][a], vers[p][b]))
        rngs = tuple(rngs)
        body = {"advisory_id": f"ADV-{i:03d}", "package": p,
                "ranges": [{"introduced": None if a is None else fv(a), "fixed": fv(b)} for a, b in rngs],
                "severity": rnd.randint(0, 100), "likelihood": rnd.randint(0, 1000), "day": 2}
        r = call("POST", "/advisories", body, w.tok["feed"], nk())
        rec("advisory", r, r.status == 201)
        w.m.add_adv(body["advisory_id"], p, rngs, body["severity"], body["likelihood"], 2)
        if i % 3 == 0:
            r = call("POST", f"/advisories/ADV-{i:03d}/exploited", {"day": 2}, w.tok["feed"], nk())
            rec("exploited", r, r.status == 200)
            w.m.exploit(f"ADV-{i:03d}", 2)
    print(f"     {label}: {len(w.m.exp)} open exposures after publication", flush=True)
    for d in range(3, 3 + days):
        slots = [1000, 40, 1, 300, 0, 1000][d % 6]
        with ThreadPoolExecutor(50) as ex:
            fut = ex.submit(lambda: call("POST", "/plans", {"day": d, "slots": slots}, w.tok["ops"], nk()))
            time.sleep(0.02)
            reads = list(ex.map(lambda i: call("GET", "/exposures?limit=500" if i % 2 else "/summary", token=w.tok["ops"]), range(49)))
            r = fut.result()
        timing.setdefault("read during plan", []).extend(x.el for x in reads)
        rec("plan", r, r.status == 201)
        if r.status != 201:
            continue
        w.m.accept(d)
        ups = r.json["plan"]["upgrades"]
        errs = w.m.plan_errors(d, slots, ups) if len(ups) >= min(slots, 300) or slots <= 40 else ["skipped"]
        if errs != ["skipped"]:
            check(f"{label} d{d} slots={slots} plan follows rules ({len(ups)} upgrades)", not errs, errs)
        by = w.m.carry_out(d, ups)
        with ThreadPoolExecutor(16) as ex:
            rs = list(ex.map(lambda dep: call("POST", f"/deployments/{dep}/scans", {"day": d, "packages": [{"package": p, "version": fv(v)} for p, v in w.m.deps[dep]["pk"].items()]},
                                              w.tok["scanner"], nk()), sorted(by)))
        for r in rs:
            rec("scan", r, r.status == 200)
    t = time.time()
    got, r = w.all_exposures()
    for k in ("summary",):
        pass
    check(f"{label}: exposures equal oracle ({len(w.m.exp)})", got == w.m.exposures(), (len(got or []), len(w.m.exp)))
    timing["exposure page"] = [0]
    with ThreadPoolExecutor(50) as ex:
        rs = list(ex.map(lambda i: call("GET", "/exposures?limit=500" + (f"&deployment_id=dep-{i % 300:03d}" if i % 2 else ""), token=w.tok["ops"]), range(100)))
    timing["exposure page"] = [r.el for r in rs]
    with ThreadPoolExecutor(50) as ex:
        rs = list(ex.map(lambda i: call("GET", "/summary", token=w.tok["ops"]), range(50)))
    timing["summary"] = [r.el for r in rs]
    check(f"{label}: summary equals oracle", rs[0].json == w.m.summary(), (rs[0], w.m.summary()))
    ex_ = call("GET", "/_test/export")
    timing["export"] = [ex_.el]
    r = call("POST", "/_test/import", raw=ex_.raw)
    timing["import (10 s)"] = [r.el]
    check(f"{label}: export 200 / import 204", ex_.status == 200 and r.status == 204, (ex_.status, r))
    mx = timing_report(label, timing)
    slow = {k: max(v) for k, v in timing.items() if max(v) > (10 if "import" in k else 1.0)}
    check(f"{label}: every request within its limit", not slow, slow)


def sec_concentrated():
    concentrated(1, "conc-1pkg")
    concentrated(3, "conc-3pkg")


SECTIONS = [("health", sec_health), ("reset", sec_reset), ("auth", sec_auth), ("order", sec_order), ("values", sec_values),
            ("windows", sec_windows_record), ("exposures", sec_exposures), ("plans", sec_plans), ("days", sec_days),
            ("idem", sec_idem), ("tokens", sec_tokens), ("transfer", sec_transfer), ("malformed", sec_malformed),
            ("parallel", sec_parallel), ("mini", sec_scale_quick)]
HEAVY_SECTIONS = [("quarter", sec_quarter), ("concentrated", sec_concentrated)]

if __name__ == "__main__":
    todo = SECTIONS + (HEAVY_SECTIONS if HEAVY else [])
    if SEL:
        todo = [(n, f) for n, f in SECTIONS + HEAVY_SECTIONS if n in SEL]
    t0 = time.time()
    for n, f in todo:
        print(f"== {n}", flush=True)
        ts = time.time()
        try:
            f()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(f"section {n} ran to the end", False, repr(e))
        drop_conn()
        print(f"   ({time.time() - ts:.1f}s)", flush=True)
    check("no 5xx / dropped connections anywhere", not SERVER_ERRS, SERVER_ERRS[:8])
    check("no request over its time limit", not SLOW, SLOW[:8])
    print(f"\nSUMMARY: {len(FAILS)} FAIL, {len(WARNS)} WARN, {time.time() - t0:.0f}s")
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1 if FAILS else 0)
