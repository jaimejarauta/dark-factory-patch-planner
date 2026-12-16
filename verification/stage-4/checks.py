#!/usr/bin/env python3
"""Verifier's own Exposure stage-3 checks (stage-1 and stage-2 requirements carried over), written from the spec text only.

Usage:  python3 -I checks.py BASE_URL [SECTIONS] [--heavy]
  SECTIONS: comma list (default: every light section). --heavy adds scale and quarter.
Exit code 1 on any FAIL. WARN lines are ambiguity-register readings, not failures.
Every request is timed against the spec's per-request limit (1 s; 10 s for reset/import).
"""
import http.client
import os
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
COMPAT3 = os.environ.get("COMPAT3") == "1"   # self-test of the oracle against an accepted stage-3 service: drop stage-4 fields
SEL = [a for a in ARGS if not a.startswith("--")]
SEL = [x for a in SEL for x in a.split(",")] or None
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


import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vers  # noqa: E402

ALLW = [0, 1, 2, 3, 4, 5, 6]
PLAIN = "plain"


def K(eco, t):
    return vers.key(eco, t)


def NP(p):
    return (PLAIN, p) if isinstance(p, str) else p


def NV(v):
    return "%d.%d.%d" % v if isinstance(v, tuple) else v


def pv(s):  # stage-1 sections pass versions through pv(); keep text
    return s


def inr(k, ranges):
    return any((i is None or k >= i) and (f is None or k < f) for i, f in ranges)


def fixby(sev, d):
    return d + (7 if sev >= 90 else 30 if sev >= 70 else 90 if sev >= 40 else 180)


class Model:
    """oracle; a package is (ecosystem, name); a version is held as (key, text)"""

    def __init__(self, deps):
        self.init = list(deps)
        self.log = []      # (day, seq, method, args): every accepted state change, in acceptance order
        self.seq = 0
        self._replaying = False
        self.acc = []      # (dep, aid, from, until)
        self.day = 0
        self.deps = {d: {"team": t, "crit": c, "win": sorted(w), "pk": {}, "last": None, "frz": []}
                     for d, t, c, w in deps}
        self.rel = {}      # pkg -> {key: text}
        self.yank = {}     # pkg -> set(key)
        self.adv = {}
        self.by_pkg = {}
        self.exp = {}
        self.reqs = {}     # pkg -> {key: [(qpkg, ikey, fkey)]}
        self.reqtext = {}  # pkg -> {key: [{"package": name, "range": {...}}]}

    def copy(self):
        import copy
        return copy.deepcopy(self)

    def accept(self, d):
        self.day = max(self.day, d)

    def _log(self, d, name, *args):
        if not self._replaying:
            self.log.append((d, self.seq, name, args))
            self.seq += 1

    def note_day(self, d):
        """a plan or token request accepted on day d (raises the highest accepted day)"""
        self._log(d, "note_day", d)
        self.accept(d)

    def replay(self, upto=None, known=None):
        """a fresh model from the log: only requests accepted before the first one with day > known (if known is given),
        applied in (day, acceptance) order up to day `upto`; exploit flags are attributes (exploited_day = since) and
        apply whatever their request day."""
        ev = self.log
        if known is not None:
            cut = next((e[1] for e in ev if e[0] > known), None)
            if cut is not None:
                ev = [e for e in ev if e[1] < cut]
        m = Model(self.init)
        m._replaying = True
        late_flags = []
        for d, sq, name, args in sorted(ev, key=lambda e: (e[0], e[1])):
            if upto is not None and d > upto:
                if name == "exploit":
                    late_flags.append(args)
                continue
            getattr(m, name)(*args)
        for args in late_flags:
            aid, d, since = args
            if aid in m.adv:
                m.adv[aid]["expl"] = d if since is None else since
        m.day = max([e[0] for e in ev] + [0])
        m._replaying = False
        m.log = [e for e in ev]
        m.seq = self.seq
        return m

    def _rebuild(self):
        r = self.replay()
        log, seq = self.log, self.seq
        self.__dict__.clear()
        self.__dict__.update(r.__dict__)
        self.log, self.seq = log, seq

    def refresh(self, d, deps=None, advs=None):
        for dep in (deps if deps is not None else self.deps):
            D = self.deps[dep]
            if advs is not None:
                alist = advs
            else:
                alist = {a for p in D["pk"] for a in self.by_pkg.get(p, ())} | {a for (dd, a) in self.exp if dd == dep}
            for a in alist:
                A = self.adv[a]
                v = D["pk"].get(A["pkg"])
                hold = v is not None and A.get("wd") is None and inr(v[0], A["ranges"])
                k = (dep, a)
                if hold and k not in self.exp:
                    self.exp[k] = {"opened": d}
                    self._exp_n = getattr(self, "_exp_n", 0) + 1
                elif not hold and k in self.exp:
                    del self.exp[k]
                    self._exp_n = getattr(self, "_exp_n", 0) + 1

    def released(self, pkg, text):
        return K(pkg[0], text) in self.rel.get(pkg, {})

    def add_release(self, pkg, text, d, requires=None):
        """requires: list of (name, introduced_text, fixed_text)"""
        self._log(d, "add_release", pkg, text, d, requires)
        pkg, text = NP(pkg), NV(text)
        k = K(pkg[0], text)
        if not hasattr(self, "relday"):
            self.relday = {}
        self.relday.setdefault((pkg, k), d)
        self.rel.setdefault(pkg, {})[k] = text
        rq = []
        for q, i, f in (requires or []):
            rq.append(((pkg[0], q), None if i is None else K(pkg[0], i), None if f is None else K(pkg[0], f)))
        self.reqs.setdefault(pkg, {})[k] = rq
        self._req_n += 1
        self.reqtext.setdefault(pkg, {})[k] = [{"package": q, "range": {"introduced": i, "fixed": f}} for q, i, f in (requires or [])]
        self.accept(d)

    def rel_json(self, pkg, k, d):
        return {"ecosystem": pkg[0], "package": pkg[1], "version": self.rel[pkg][k], "day": d,
                "requires": self.reqtext.get(pkg, {}).get(k, [])}

    _req_n = 0

    def req_of(self, p, k):
        return self.reqs.get(p, {}).get(k, ())

    def via(self, dep, p, pk=None):
        if pk is None:
            cur = self.deps[dep]["pk"]
            state = tuple(sorted((q, kt[0]) for q, kt in cur.items()))
            c = getattr(self, "_viac", None)
            if c is None or c[0] is not self.reqs or c[1] != self._req_n:
                c = self._viac = [self.reqs, self._req_n, {}]
            hit = c[2].get(dep)
            if hit is None or hit[0] != state:
                hit = (state, self._via_all(dict(state)))
                c[2][dep] = hit
            return hit[1].get(p, [])
        return self._via_all(pk).get(p, []) if p in pk else self._via_one(dep, p, pk)

    def _via_all(self, pk):
        edges = {q: {r for r, _, _ in self.req_of(q, k) if r in pk and r != q} for q, k in pk.items()}
        required = set().union(*edges.values()) if edges else set()
        out = {}
        for t in pk:
            if t in required:
                continue
            seen, st = {t}, [t]
            while st:
                x = st.pop()
                for y in edges[x]:
                    if y not in seen:
                        seen.add(y)
                        st.append(y)
            for x in seen:
                if x[0] == t[0]:
                    out.setdefault(x, []).append(t[1])
        return {x: sorted(v) for x, v in out.items()}

    def _via_one(self, dep, p, pk):
        edges = {q: {r for r, _, _ in self.req_of(q, k) if r in pk and r != q} for q, k in pk.items()}
        required = set().union(*edges.values()) if edges else set()
        out = []
        for t in pk:
            if t in required or t[0] != p[0]:
                continue
            seen, st = {t}, [t]
            while st:
                x = st.pop()
                for y in edges[x]:
                    if y not in seen:
                        seen.add(y)
                        st.append(y)
            if p in seen:
                out.append(t[1])
        return sorted(out)

    def req_violations(self, dep, ups):
        """ups: {pkg: key} upgrades of dep carried out together; rule 3 third sentence"""
        post = {q: kt[0] for q, kt in self.deps[dep]["pk"].items()}
        post.update(ups)
        bad = []
        for P in ups:
            for Q, i, f in self.req_of(P, post[P]):
                if Q not in post or not inr(post[Q], ((i, f),)):
                    bad.append(("of", P, Q))
        for Q, kq in post.items():
            for P, i, f in self.req_of(Q, kq):
                if P in ups and not inr(post[P], ((i, f),)):
                    bad.append(("on", Q, P))
        return bad

    def add_adv(self, aid, pkg, ranges_text, sev, lik, d):
        self._log(d, "add_adv", aid, pkg, ranges_text, sev, lik, d)
        pkg = NP(pkg)
        ranges_text = tuple((None if i is None else NV(i), None if f is None else NV(f)) for i, f in ranges_text)
        rk = tuple((None if i is None else K(pkg[0], i), None if f is None else K(pkg[0], f)) for i, f in ranges_text)
        self.adv[aid] = {"pkg": pkg, "ranges": rk, "rtext": [{"introduced": i, "fixed": f} for i, f in ranges_text],
                         "sev": sev, "lik": lik, "pub": d, "expl": None, "amended": None, "wd": None}
        self.by_pkg.setdefault(pkg, []).append(aid)
        self.accept(d)
        self.refresh(d, deps=list(self.deps), advs=[aid])

    def exploit(self, aid, d, since=None):
        self._log(d, "exploit", aid, d, since)
        self.adv[aid]["expl"] = d if since is None else since
        self.accept(d)

    def amend(self, aid, ranges_text, sev, d):
        self._log(d, "amend", aid, ranges_text, sev, d)
        A = self.adv[aid]
        if ranges_text is not None:
            pkg = A["pkg"]
            ranges_text = tuple((None if i is None else NV(i), None if f is None else NV(f)) for i, f in ranges_text)
            A["ranges"] = tuple((None if i is None else K(pkg[0], i), None if f is None else K(pkg[0], f)) for i, f in ranges_text)
            A["rtext"] = [{"introduced": i, "fixed": f} for i, f in ranges_text]
        if sev is not None:
            A["sev"] = sev
        A["amended"] = d
        self.accept(d)
        self.refresh(d, deps=list(self.deps), advs=[aid])

    def withdraw(self, aid, d):
        self._log(d, "withdraw", aid, d)
        self.adv[aid]["wd"] = d
        self.accept(d)
        self.refresh(d, deps=list(self.deps), advs=[aid])

    def add_accept(self, dep, aid, until, d):
        self._log(d, "add_accept", dep, aid, until, d)
        self.acc.append((dep, aid, d, until))
        self.accept(d)

    def accepted_until(self, k, d):
        us = [u for (dd, a, f, u) in self.acc if (dd, a) == k and f <= d <= u]
        return max(us) if us else None

    def fix_by(self, k):
        return fixby(self.adv[k[1]]["sev"], self.exp[k]["opened"])

    def is_late(self, d):
        return d < self.day

    def scan(self, dep, pk, d):
        """pk: {pkg: text}; a scan dated before the highest accepted day is a late scan: rebuild by replay"""
        late = (not self._replaying) and d < self.day
        self._log(d, "scan", dep, dict(pk), d)
        if late:
            self._rebuild()
            return
        pk = {NP(p): NV(t) for p, t in pk.items()}
        self.deps[dep]["pk"] = {p: (K(p[0], t), t) for p, t in pk.items()}
        self.deps[dep]["last"] = d
        self.accept(d)
        self.refresh(d, deps=[dep])

    def scans_late(self, items):
        """several late scans [(dep, pk, day)] accepted in this order: one rebuild"""
        for dep, pk, d in items:
            self._log(d, "scan", dep, dict(pk), d)
        self._rebuild()

    def change(self, dep, d, crit=None, win=None):
        self._log(d, "change", dep, d, crit, win)
        if crit is not None:
            self.deps[dep]["crit"] = crit
        if win is not None:
            self.deps[dep]["win"] = sorted(win)
        self.accept(d)

    def do_yank(self, pkg, text, d):
        self._log(d, "do_yank", pkg, text, d)
        self.yank.setdefault(pkg, set()).add(K(pkg[0], text))
        self.accept(d)

    def freeze(self, dep, f, u, d):
        self._log(d, "freeze", dep, f, u, d)
        self.deps[dep]["frz"].append((f, u))
        self.accept(d)

    def frozen(self, dep, d):
        return any(f <= d <= u for f, u in self.deps[dep]["frz"])

    def eligible(self, dep, d):
        return d % 7 in self.deps[dep]["win"] and not self.frozen(dep, d)

    def weight(self, k, d):
        if self.accepted_until(k, d) is not None:
            return 0
        A = self.adv[k[1]]
        return (self.deps[k[0]]["crit"] * A["sev"] * (10 if A["expl"] is not None and A["expl"] <= d else 1)
                * (5 if d > self.fix_by(k) else 1))

    def exp_json(self, k, day=None):
        e, A = self.exp[k], self.adv[k[1]]
        p = A["pkg"]
        d = self.day if day is None else day
        return {"deployment_id": k[0], "advisory_id": k[1], "ecosystem": p[0], "package": p[1],
                "version": self.deps[k[0]]["pk"][p][1], "via": self.via(k[0], p), "opened_day": e["opened"],
                "fix_by": self.fix_by(k), "exploited": A["expl"] is not None and A["expl"] <= d,
                "overdue": d > self.fix_by(k) and self.accepted_until(k, d) is None,
                **({} if COMPAT3 else {"accepted_until": self.accepted_until(k, d)})}

    def exposures(self, team=None, dep=None, eco=None, day=None):
        ks = sorted(k for k in self.exp if (team is None or self.deps[k[0]]["team"] == team)
                    and (dep is None or k[0] == dep) and (eco is None or self.adv[k[1]]["pkg"][0] == eco))
        return [self.exp_json(k, day) for k in ks]

    def summary(self, day=None):
        d = self.day if day is None else day
        return {"day": d, "open_exposures": len(self.exp),
                "overdue": sum(1 for k in self.exp if d > self.fix_by(k) and self.accepted_until(k, d) is None),
                "exploited_open": sum(1 for k in self.exp if self.adv[k[1]]["expl"] is not None and self.adv[k[1]]["expl"] <= d),
                "risk": sum(self.weight(k, d) for k in self.exp)}

    def dep_json(self, dep):
        D = self.deps[dep]
        return {"deployment_id": dep, "team_id": D["team"], "criticality": D["crit"], "windows": D["win"],
                "packages": [{"ecosystem": p[0], "package": p[1], "version": D["pk"][p][1]} for p in sorted(D["pk"])],
                "last_scan_day": D["last"]}

    def adv_json(self, aid):
        A = self.adv[aid]
        return {"advisory_id": aid, "ecosystem": A["pkg"][0], "package": A["pkg"][1], "ranges": A["rtext"],
                "severity": A["sev"], "likelihood": A["lik"], "published_day": A["pub"], "exploited_day": A["expl"],
                **({} if COMPAT3 else {"amended_day": A["amended"], "withdrawn_day": A["wd"]})}

    def closable(self, dep, p, day=None):
        return self.closing_versions(dep, NP(p))

    def closing_versions(self, dep, p, opens=None):
        cur = self.deps[dep]["pk"][p][0]
        if opens is None:
            opens = [a for (dd, a) in self.exp if dd == dep and self.adv[a]["pkg"] == p]
        if not opens:
            return []
        ys = self.yank.get(p, set())
        return [k for k in sorted(self.rel.get(p, {})) if k > cur and k not in ys
                and any(not inr(k, self.adv[a]["ranges"]) for a in opens)]

    @staticmethod
    def slots_used(ups_keys):
        """ups_keys: list of (pkg, key); plain: one slot each; others: one per (pkg, key)"""
        n = 0
        groups = set()
        for p, k in ups_keys:
            if p[0] == PLAIN:
                n += 1
            else:
                groups.add((p, k))
        return n + len(groups)

    def plan_errors(self, day, slots, ups):
        errs, seen, keys = [], set(), []
        for u in ups:
            if not (isinstance(u, dict) and set(u) == {"deployment_id", "ecosystem", "package", "version"}):
                errs.append(f"bad upgrade item {u}")
                continue
            dep, p = u["deployment_id"], (u["ecosystem"], u["package"])
            D = self.deps.get(dep)
            if D is None:
                errs.append(f"unknown deployment {u}")
                continue
            if day % 7 not in D["win"]:
                errs.append(f"rule3 window: {u} windows {D['win']} day%7={day % 7}")
            if self.frozen(dep, day):
                errs.append(f"freeze: {u} frozen on day {day} ({D['frz']})")
            if p not in D["pk"]:
                errs.append(f"rule3 package not run: {u}")
                continue
            try:
                k = K(p[0], u["version"])
            except Exception:
                errs.append(f"bad version text {u}")
                continue
            if k not in self.rel.get(p, {}):
                errs.append(f"rule3 unreleased target {u}")
            elif self.rel[p][k] != u["version"]:
                errs.append(f"upgrade does not name the release as released: {u} released as {self.rel[p][k]!r}")
            if k in self.yank.get(p, set()):
                errs.append(f"yank: upgrade to yanked release {u}")
            if not k > D["pk"][p][0]:
                errs.append(f"rule3 not newer: {u} runs {D['pk'][p][1]}")
            if (dep, p) in seen:
                errs.append(f"rule3 two upgrades for {dep}/{p}")
            seen.add((dep, p))
            keys.append((p, k))
        used = self.slots_used(keys)
        if used > slots:
            errs.append(f"rule3: upgrades take {used} slots > {slots}")
        byd = {}
        for u in ups:
            try:
                byd.setdefault(u["deployment_id"], {})[(u["ecosystem"], u["package"])] = K(u["ecosystem"], u["version"])
            except Exception:
                pass
        for dep, ch in byd.items():
            if dep in self.deps and all(p in self.deps[dep]["pk"] for p in ch):
                v = self.req_violations(dep, ch)
                if v:
                    errs.append(f"rule3 requirements: {dep} upgrades {[(p[1], self.rel.get(p, {}).get(k)) for p, k in ch.items()]} break {v[:3]}")
        if used < slots and not errs:
            for dep in sorted(self.deps):
                s_ = self.further_set(dep, day, slots, byd.get(dep, {}), keys)
                if s_:
                    errs.append(f"rule4: {used}/{slots} slots used but {dep} could add {[(p[1], self.rel[p][k]) for p, k in s_.items()]} and close an exposure")
                    if len(errs) > 3:
                        break
        return errs

    SET_LIMIT = 20000

    def _cands(self, dep, p):
        cur = self.deps[dep]["pk"][p][0]
        ys = self.yank.get(p, set())
        return [k for k in sorted(self.rel.get(p, {})) if k > cur and k not in ys]

    def _open_list(self, dep, existing, target=None, day=None):
        """open exposures of dep not already closed by the plan's upgrades of dep: [(pkg, ranges)]"""
        out = []
        for a in self._expidx().get(dep, ()):
            if target is not None and a != target:
                continue
            if day is not None and self.accepted_until((dep, a), day) is not None:
                continue
            p, rg = self.adv[a]["pkg"], self.adv[a]["ranges"]
            if p in existing and not inr(existing[p], rg):
                continue
            out.append((p, rg))
        return out

    def _expidx(self):
        c = getattr(self, "_expidx_c", None)
        if c is not None and c[0] == getattr(self, "_exp_n", 0) and c[1] is self.exp:
            return c[2]
        idx = {}
        for (dd, a) in self.exp:
            idx.setdefault(dd, []).append(a)
        self._expidx_c = (getattr(self, "_exp_n", 0), self.exp, idx)
        return idx

    @staticmethod
    def _closes_l(opens, add):
        return any(p in add and not inr(add[p], rg) for p, rg in opens)

    def _set_ok(self, dep, existing, add, slots, keys):
        if self.slots_used(keys + list(add.items())) > slots:
            return False
        comb = dict(existing)
        comb.update(add)
        return not self.req_violations(dep, comb)

    def _repair(self, dep, existing, start, limit=80):
        """greedy: fix requirement violations by moving the package the violation names to the oldest version that fixes it"""
        add = dict(start)
        cur = {q: kt[0] for q, kt in self.deps[dep]["pk"].items()}
        for _ in range(limit):
            comb = dict(existing)
            comb.update(add)
            v = self.req_violations(dep, comb)
            if not v:
                return add
            kind, A, B = v[0]
            post = dict(cur)
            post.update(comb)
            if kind == "of":      # A's requirement on B fails: move B into the range
                fix = B
                rng = [(i, f) for Q, i, f in self.req_of(A, post[A]) if Q == B]
                pick = lambda k: inr(k, rng)  # noqa: E731
            else:                 # A requires upgraded B outside its range: move A to a version accepting B
                fix = A
                pick = lambda k: all(inr(post[B], ((i, f),)) for Q, i, f in self.req_of(A, k) if Q == B)  # noqa: E731
            if fix in existing or fix not in cur:
                return None
            ok = next((k for k in self._cands(dep, fix) if pick(k)), None)
            if ok is None or add.get(fix) == ok:
                return None
            add[fix] = ok
        return None

    def further_set(self, dep, day, slots, existing, keys, target=None):
        """rule 4: a set of upgrades of dep, allowed by rule 3 together with the plan, closing an open exposure.
        Exhaustive (fewest upgrades first) when the space is small (SET_LIMIT); otherwise singles, related pairs and greedy
        requirement repair, so a found set is always a true counterexample."""
        if not self.eligible(dep, day):
            return None
        opens = self._open_list(dep, existing, target, day)
        if not opens:
            return None
        free = [p for p in sorted(self.deps[dep]["pk"]) if p not in existing]
        opts = {p: self._cands(dep, p) for p in free}
        free = [p for p in free if opts[p]]
        size = 1
        for p in free:
            size *= len(opts[p]) + 1
            if size > self.SET_LIMIT:
                break
        import itertools
        if size <= self.SET_LIMIT:
            for n in range(1, len(free) + 1):
                for ps in itertools.combinations(free, n):
                    if not any(p == q for q in ps for p, _ in opens):
                        continue
                    for ks in itertools.product(*[opts[p] for p in ps]):
                        add = dict(zip(ps, ks))
                        if self._closes_l(opens, add) and self._set_ok(dep, existing, add, slots, keys):
                            return add
            return None
        Model.nonexhaustive = getattr(Model, "nonexhaustive", 0) + 1
        cur = {q: kt[0] for q, kt in self.deps[dep]["pk"].items()}
        for p in sorted({p for p, _ in opens}):
            if p not in opts:
                continue
            closing = [k for k in opts[p] if self._closes_l(opens, {p: k})][:3]
            for k in closing:
                add = {p: k}
                if self._set_ok(dep, existing, add, slots, keys):
                    return add
                related = {Q for Q, _, _ in self.req_of(p, k)} | {Q for Q in cur if any(P == p for P, _, _ in self.req_of(Q, cur[Q]))}
                for q in sorted(related & set(opts)):
                    if q == p:
                        continue
                    for kq in opts[q][:8]:
                        add2 = {p: k, q: kq}
                        if self._set_ok(dep, existing, add2, slots, keys):
                            return add2
                rep_ = self._repair(dep, existing, add)
                if rep_ and self._closes_l(opens, rep_) and self._set_ok(dep, existing, rep_, slots, keys):
                    return rep_
        return None

    def baseline_plan(self, day, slots):
        cands = []
        for (dep, a) in self.exp:
            if not self.eligible(dep, day) or self.accepted_until((dep, a), day) is not None:
                continue
            p = self.adv[a]["pkg"]
            cv = [k for k in self.closing_versions(dep, p, [a]) if not inr(k, self.adv[a]["ranges"])]
            if cv:
                cands.append((-self.weight((dep, a), day), dep, a, p, cv))
        cands.sort()
        plan, keys = {}, []

        def add(dep, s_):
            plan.setdefault(dep, {}).update(s_)
            keys.extend(s_.items())
        while True:
            added = False
            for _, dep, a, p, cv in cands:
                if p in plan.get(dep, {}):
                    continue
                for k in cv:
                    if self._set_ok(dep, plan.get(dep, {}), {p: k}, slots, keys):
                        add(dep, {p: k})
                        added = True
                        break
            if added:
                continue
            found = False
            for _, dep, a, p, cv in cands:
                ex = plan.get(dep, {})
                if p in ex:
                    continue
                s_ = self.further_set(dep, day, slots, ex, keys, target=a)
                if s_:
                    add(dep, s_)
                    found = True
                    break
            if not found:
                break
        return [{"deployment_id": dep, "ecosystem": p[0], "package": p[1], "version": self.rel[p][k]}
                for dep in sorted(plan) for p, k in sorted(plan[dep].items())]

    def carry_out(self, day, ups):
        by = {}
        for u in ups:
            by.setdefault(u["deployment_id"], {})[(u["ecosystem"], u["package"])] = u["version"]
        for dep, ch in sorted(by.items()):
            pk = {p: t for p, (k, t) in self.deps[dep]["pk"].items()}
            pk.update(ch)
            self.scan(dep, pk, day)
        return by

    def loss_today(self, d):
        return sum(self.weight(k, d) for k in self.exp)


def pkbody(p, extra=None, omit_plain=False):
    b = {} if (omit_plain and p[0] == PLAIN) else {"ecosystem": p[0]}
    b["package"] = p[1]
    if extra:
        b.update(extra)
    return b


class World:
    def __init__(self, deps, teams=None, tag=None):
        tag = tag or uuid.uuid4().hex[:6]
        teams = teams or sorted({d[1] for d in deps})
        self.tok = {"feed": f"feed-{tag}", "scanner": f"scan-{tag}", "ops": f"ops-{tag}"}
        for t in teams:
            self.tok[t] = f"team-{t}-{tag}"
        self.reset_body = {
            "teams": [{"team_id": t, "token": self.tok[t]} for t in teams],
            "deployments": [{"deployment_id": d, "team_id": t, "criticality": c, "windows": list(w)} for d, t, c, w in deps],
            "feed_token": self.tok["feed"], "scanner_token": self.tok["scanner"], "ops_token": self.tok["ops"]}
        r = call("POST", "/_test/reset", self.reset_body)
        if r.status != 204:
            raise RuntimeError(f"reset failed {r!r}")
        self.m = Model(deps)

    def _fin(self, name, r, want, code, ok_status, apply, body_ok):
        if r.status == ok_status:
            apply()
            if want == ok_status:
                bo = body_ok()
                check(name, bo[0], bo[1])
                return r
        if want != ok_status:
            expect(name, r, want, code)
        elif r.status != ok_status:
            check(name, False, r)
        return r

    def release(self, p, v, d, key=None, want=201, code=None, name=None, omit_plain=True, requires=None, send_empty=False):
        """requires: list of (name, introduced, fixed)"""
        p = NP(p)
        b = pkbody(p, {"version": v, "day": d}, omit_plain)
        if requires or send_empty:
            b["requires"] = [{"package": q, "range": {"introduced": i, "fixed": f}} for q, i, f in (requires or [])]
        r = call("POST", "/releases", b, self.tok["feed"], key or nk())
        rq = [{"package": q, "range": {"introduced": i, "fixed": f}} for q, i, f in (requires or [])]
        return self._fin(name or f"release {p} {v}", r, want, code, 201, lambda: self.m.add_release(p, v, d, requires),
                         lambda: (r.json == {"release": {"ecosystem": p[0], "package": p[1], "version": v, "day": d, "requires": rq}}, r))

    def advisory(self, aid, p, ranges, sev, lik, d, key=None, want=201, code=None, name=None, omit_plain=True):
        p = NP(p)
        b = {"advisory_id": aid, **pkbody(p, None, omit_plain),
             "ranges": [{"introduced": i, "fixed": f} for i, f in ranges], "severity": sev, "likelihood": lik, "day": d}
        r = call("POST", "/advisories", b, self.tok["feed"], key or nk())
        return self._fin(name or f"advisory {aid}", r, want, code, 201, lambda: self.m.add_adv(aid, p, ranges, sev, lik, d),
                         lambda: (r.json == {"advisory": self.m.adv_json(aid)}, (r, self.m.adv_json(aid))))

    def exploit(self, aid, d, key=None, want=200, code=None, name=None, since=None):
        b = {"day": d} if since is None else {"day": d, "since": since}
        r = call("POST", f"/advisories/{quote(aid, safe='')}/exploited", b, self.tok["feed"], key or nk())
        return self._fin(name or f"exploited {aid}", r, want, code, 200, lambda: self.m.exploit(aid, d, since),
                         lambda: (r.json == {"advisory": self.m.adv_json(aid)}, (r, self.m.adv_json(aid))))

    def amend(self, aid, d, ranges=None, sev=None, key=None, want=200, code=None, name=None, body=None):
        b = body if body is not None else {"day": d, **({} if ranges is None else {"ranges": [{"introduced": i, "fixed": f} for i, f in ranges]}),
                                            **({} if sev is None else {"severity": sev})}
        r = call("POST", f"/advisories/{quote(aid, safe='')}/amendments", b, self.tok["feed"], key or nk())
        return self._fin(name or f"amend {aid}", r, want, code, 200, lambda: self.m.amend(aid, ranges, sev, d),
                         lambda: (r.json == {"advisory": self.m.adv_json(aid)}, (r, self.m.adv_json(aid))))

    def withdraw(self, aid, d, key=None, want=200, code=None, name=None):
        r = call("POST", f"/advisories/{quote(aid, safe='')}/withdrawal", {"day": d}, self.tok["feed"], key or nk())
        return self._fin(name or f"withdraw {aid}", r, want, code, 200, lambda: self.m.withdraw(aid, d),
                         lambda: (r.json == {"advisory": self.m.adv_json(aid)}, (r, self.m.adv_json(aid))))

    def accept_risk(self, dep, aid, until, d, tok=None, key=None, want=201, code=None, name=None):
        b = {"deployment_id": dep, "advisory_id": aid, "until": until, "day": d}
        r = call("POST", "/acceptances", b, tok or self.tok["ops"], key or nk())
        return self._fin(name or f"accept {dep}/{aid} until {until}", r, want, code, 201, lambda: self.m.add_accept(dep, aid, until, d),
                         lambda: (r.json == {"acceptance": {"deployment_id": dep, "advisory_id": aid, "from": d, "until": until}}, r))

    def scan(self, dep, pk, d, key=None, want=200, code=None, name=None, omit_plain=True):
        pk = {NP(p): NV(v) for p, v in pk.items()}
        b = {"day": d, "packages": [pkbody(p, {"version": v}, omit_plain) for p, v in pk.items()]}
        r = call("POST", f"/deployments/{quote(dep, safe='')}/scans", b, self.tok["scanner"], key or nk())
        return self._fin(name or f"scan {dep}", r, want, code, 200, lambda: self.m.scan(dep, pk, d),
                         lambda: (nd(r.json) == {"deployment": self.m.dep_json(dep)}, (r, self.m.dep_json(dep))))

    def change(self, dep, d, crit=None, win=None, key=None, want=200, code=None, name=None):
        b = {"day": d}
        if crit is not None:
            b["criticality"] = crit
        if win is not None:
            b["windows"] = win
        r = call("POST", f"/deployments/{quote(dep, safe='')}/changes", b, self.tok["ops"], key or nk())
        return self._fin(name or f"change {dep}", r, want, code, 200, lambda: self.m.change(dep, d, crit, win),
                         lambda: (nd(r.json) == {"deployment": self.m.dep_json(dep)}, r))

    def yank(self, p, v, d, key=None, want=200, code=None, name=None, omit_plain=True):
        p = NP(p)
        b = pkbody(p, {"version": v, "day": d}, omit_plain)
        r = call("POST", "/yanks", b, self.tok["feed"], key or nk())
        rel_text = self.m.rel.get(p, {}).get(K(p[0], v)) if self.m.released(p, v) else None
        return self._fin(name or f"yank {p} {v}", r, want, code, 200, lambda: self.m.do_yank(p, v, d),
                         lambda: (r.json == {"yank": {"ecosystem": p[0], "package": p[1], "version": rel_text, "day": d}}, (r, rel_text)))

    def freeze(self, dep, f, u, d, tok=None, key=None, want=201, code=None, name=None):
        b = {"deployment_id": dep, "from": f, "until": u, "day": d}
        r = call("POST", "/freezes", b, tok or self.tok["ops"], key or nk())
        return self._fin(name or f"freeze {dep} {f}-{u}", r, want, code, 201, lambda: self.m.freeze(dep, f, u, d),
                         lambda: (r.json == {"freeze": b}, r))

    def plan(self, d, slots, key=None, name=None, carry=True, fail=0.0, rnd=None):
        r = call("POST", "/plans", {"day": d, "slots": slots}, self.tok["ops"], key or nk())
        if not check(name or f"plan d{d} 201", r.status == 201, r):
            return None
        self.m.note_day(d)
        pl = r.json.get("plan") if isinstance(r.json, dict) else None
        ok = isinstance(pl, dict) and set(pl) == {"day", "slots", "upgrades"} and pl["day"] == d and pl["slots"] == slots \
            and isinstance(pl["upgrades"], list)
        check(f"plan d{d} shape", ok, r)
        if not ok:
            return None
        errs = self.m.plan_errors(d, slots, pl["upgrades"])
        check(f"plan d{d} slots={slots} follows rules 3 and 4 (slots counted), yanks, freezes", not errs, errs)
        if carry and not errs:
            ups_done = pl["upgrades"]
            if fail:
                rnd = rnd or random.Random(d)
                ups_done = [u for u in ups_done if rnd.random() >= fail]
            by = self.m.carry_out(d, ups_done)
            for dep in sorted(by):
                pk = {p: t for p, (k, t) in self.m.deps[dep]["pk"].items()}
                b = {"day": d, "packages": [pkbody(p, {"version": v}) for p, v in pk.items()]}
                rr = call("POST", f"/deployments/{quote(dep, safe='')}/scans", b, self.tok["scanner"], nk())
                if rr.status != 200:
                    check(f"carry out plan d{d} scan {dep}", False, rr)
        return pl["upgrades"]

    def all_exposures(self, tok=None, dep=None, eco=None, limit=500, as_of=None):
        out, after = [], None
        for _ in range(100000):
            q = f"/exposures?limit={limit}" + ("" if as_of is None else f"&as_of={as_of}")
            if dep is not None:
                q += "&deployment_id=" + quote(dep, safe="")
            if eco is not None:
                q += "&ecosystem=" + eco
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
            diff = [("missing", k, wk[k]) for k in wk if k not in gk][:3] + [("extra", k, gk[k]) for k in gk if k not in wk][:3] + \
                   [("differs", k, gk[k], wk[k]) for k in wk if k in gk and gk[k] != wk[k]][:3]
            check(f"{tag}: exposures equal oracle ({len(want)})", False, diff or ["order differs"])
        else:
            check(f"{tag}: exposures equal oracle ({len(want)})", True)
        r = call("GET", "/summary", token=self.tok["ops"])
        check(f"{tag}: summary equals oracle", r.status == 200 and r.json == self.m.summary(), f"got {r!r} want {self.m.summary()}")
        if deps:
            bad = []
            for d in self.m.deps:
                r = call("GET", f"/deployments/{quote(d, safe='')}", token=self.tok["ops"])
                if r.status != 200 or nd(r.json) != {"deployment": self.m.dep_json(d)}:
                    bad.append((d, r, self.m.dep_json(d)))
            check(f"{tag}: deployment records equal oracle", not bad, bad[:2])


P = lambda n, e=PLAIN: (e, n)  # noqa: E731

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
    expect("order (stage 4): a scan 4 days back is a late scan, not stale: unknown_release", r, 409, "unknown_release")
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
    w.m.note_day(1)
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
            w.m.note_day(2)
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
    w.m.note_day(3)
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
    w.m.note_day(6)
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
    w.m.note_day(3)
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


# ================================================================= stage-2 sections
VALID = {
    "plain": ["0.0.0", "1.9.0", "1.10.0", "999999999.0.1"],
    "wren": ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7", "1.0.0-0", "1.0.0-alpha-1", "1.0.0+001",
             "1.0.0-x-y.7.z-92", "1.0.0--", "1.0.0-A.b.C"],
    "heron": ["2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0", "1", "1.2.3.4.5", "0!7", "4.0a0", "4.0b12"],
    "crane": ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "1.002", "0:5", "1.0-a", "1.0~", "9.0.", "3a", "1~~-~"],
}
INVALID = {
    "plain": ["1.2", "01.2.3", "1.2.3-rc.1", "1.2.3+b", "1.2.3.4"],
    "wren": ["1.0.0-01", "1.0.0-", "1.0.0+", "1.0.0-a..b", "1.0.0-a_b", "01.0.0", "1.0", "v1.0.0", "1.0.0-1234567890",
             "1.0.0-rc.1+", "1.0.0+a+b", " 1.0.0", "1.0.0-é", "1.0.0-rc.1\n"],
    "heron": ["1.2.3.4.5.6", "2.0rc", "2.0-rc1", "2.0RC1", "2.0c1", "2.0rc1.post1", "01.0", "1.01", "1!", "!1", "v1.0",
              "2.0.rc1", "2.0post1", "2.0.post", "1.0a01", "1.0 a1", "1.0.dev", "01!1.0", "1.0.0.0.0.0", "1.0\n", "1.0-1"],
    "crane": ["1.2-3-4", "1.1234567890", "a1", "~1", "01:1.0", ":1.0", "1:", "1.0-", "1.0_1", "", "1.0 ", "1:a", "1.0-1/2",
              "1.0\n", "1,0"],
}
SAME = {"heron": [("2.0", "2.0.0"), ("1.0rc1", "1.0.0rc1"), ("0!3.1", "3.1"), ("1", "1.0.0.0.0")],
        "crane": [("1.2", "1.02"), ("1.2", "1.2-0"), ("1.2", "0:1.2"), ("4.5-1", "4.05-01")],
        "wren": [("1.0.0", "1.0.0+b"), ("1.0.0-rc.1+a", "1.0.0-rc.1+b")]}
ORDERED = {
    "plain": ["0.0.1", "0.1.0", "1.2.0", "1.9.0", "1.10.0", "2.0.0", "10.0.0"],
    "wren": ["1.0.0-A", "1.0.0-Z", "1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-alpha.2", "1.0.0-alpha.10",
             "1.0.0-beta", "1.0.0-rc", "1.0.0-rc.1", "1.0.0-0", "1.0.0-7", "1.0.0", "1.0.1-a", "1.0.1", "1.10.0"],
    "heron": ["1.0.dev0", "1.0.dev3", "1.0a1", "1.0a2", "1.0a10", "1.0b1", "1.0rc1", "1.0", "1.0.post0", "1.0.post2",
              "1.0.1", "1.1", "1.10", "2.0", "1!0.1"],
    "crane": ["1.0~", "1.0~rc1", "1.0", "1.0-1", "1.0-1a", "1.0-2", "1.0-10", "1.0Z", "1.0a", "1.0b", "1.0.0", "1.0.1",
              "1.0+", "1.1", "1.9", "1.10", "1:0.1"],
}


def sec_ecosystems():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 2, ALLW)])
    tk = w.tok
    for e in [None, "", "PLAIN", "npm", 1, ["plain"], " plain", "plain ", True, {"x": 1}]:
        r = call("POST", "/releases", {"ecosystem": e, "package": "libz", "version": "1.0.0", "day": 1}, tk["feed"], nk())
        expect(f"release ecosystem {e!r} -> 422", r, 422, "validation_failed")
        r = call("POST", "/advisories", {"advisory_id": "EV", "ecosystem": e, "package": "libz", "ranges": [{"introduced": None, "fixed": None}],
                                         "severity": 1, "likelihood": 1, "day": 1}, tk["feed"], nk())
        expect(f"advisory ecosystem {e!r} -> 422", r, 422, "validation_failed")
        r = call("POST", "/deployments/d1/scans", {"day": 1, "packages": [{"ecosystem": e, "package": "libz", "version": "1.0.0"}]}, tk["scanner"], nk())
        expect(f"scan entry ecosystem {e!r} -> 422", r, 422, "validation_failed")
        r = call("POST", "/yanks", {"ecosystem": e, "package": "libz", "version": "1.0.0", "day": 1}, tk["feed"], nk())
        expect(f"yank ecosystem {e!r} -> 422", r, 422, "validation_failed")
    w.release(("plain", "libz"), "1.0.0", 1, omit_plain=False, name="release with explicit ecosystem plain")
    w.release("libz", "1.0.0", 1, want=409, code="already_released", name="release without ecosystem is plain (already_released)")
    for e in ("wren", "heron", "crane"):
        w.release((e, "libz"), "1.0.0", 1, name=f"libz 1.0.0 in {e} is a different package")
    # every ecosystem's valid and invalid texts
    i = 0
    for e, vs in VALID.items():
        for v in vs:
            i += 1
            w.release((e, f"v{i}"), v, 1, name=f"{e} version {v!r} accepted, kept as written")
    for e, vs in INVALID.items():
        for v in vs:
            r = call("POST", "/releases", {"ecosystem": e, "package": "bad", "version": v, "day": 1}, tk["feed"], nk())
            expect(f"{e} version {v!r} -> 422", r, 422, "validation_failed")
    long_ok = {"crane": "1" + "a" * 63, "wren": "1.0.0+" + "a" * 58}
    long_bad = {"crane": "1" + "a" * 64, "wren": "1.0.0+" + "a" * 59,
                "heron": "123456789!123456789.123456789.123456789.123456789.123456789.post123456789"}
    for e, v in long_ok.items():
        w.release((e, "long"), v, 1, name=f"{e} version of exactly 64 chars accepted")
    for e, v in long_bad.items():
        r = call("POST", "/releases", {"ecosystem": e, "package": "long2", "version": v, "day": 1}, tk["feed"], nk())
        expect(f"{e} version of {len(v)} chars -> 422", r, 422, "validation_failed")
    # same version, different text
    for e, pairs in SAME.items():
        for j, (a, b) in enumerate(pairs):
            p = (e, f"same{j}")
            w.release(p, a, 1)
            w.release(p, b, 1, want=409, code="already_released", name=f"{e} {b!r} is the same version as {a!r} -> already_released")
    # scan with another text of a released version; records keep the scan's text
    w.release(("heron", "hz"), "2.0", 1)
    w.release(("crane", "cz"), "1.2-0", 1)
    w.release(("wren", "wz"), "1.0.0+build1", 1)
    w.scan("d1", {("heron", "hz"): "2.0.0", ("crane", "cz"): "01.2", ("wren", "wz"): "1.0.0", ("plain", "libz"): "1.0.0",
                  ("crane", "libz"): "1.0.0"}, 2, name="scan with other texts of released versions: record keeps scan text, ecosystem then name order")
    r = call("GET", "/deployments/d1", token=tk["ops"])
    order = [(x.get("ecosystem"), x.get("package")) for x in (r.json or {}).get("deployment", {}).get("packages", [])]
    check("deployment packages in ecosystem then name order", order == sorted(order) and len(order) == 5, order)
    w.scan("d2", {("heron", "hz"): "2.0.1"}, 2, want=409, code="unknown_release", name="scan of unreleased heron version -> 409")
    w.scan("d2", {("crane", "hz"): "2.0"}, 2, want=409, code="unknown_release", name="scan names hz in crane (not released there) -> 409")
    w.scan("d2", {("heron", "hz"): "2.0", ("crane", "hz2"): "x"}, 2, want=422, code="validation_failed", name="scan with invalid crane text -> 422")
    w.scan("d2", {("heron", "hz"): "2.0rc"}, 2, want=422, code="validation_failed", name="scan with invalid heron text -> 422")
    r = call("POST", "/deployments/d2/scans", {"day": 2, "packages": [{"ecosystem": "heron", "package": "hz", "version": "2.0"},
                                                                    {"ecosystem": "heron", "package": "hz", "version": "2.0.0"}]}, tk["scanner"], nk())
    expect("scan listing one package twice (different texts) -> 422", r, 422, "validation_failed")
    r = call("POST", "/deployments/d2/scans", {"day": 2, "packages": [{"ecosystem": "heron", "package": "libz", "version": "1.0.0"},
                                                                    {"ecosystem": "crane", "package": "libz", "version": "1.0.0"},
                                                                    {"package": "libz", "version": "1.0.0"}]}, tk["scanner"], nk())
    check("scan of libz in three ecosystems is three packages -> 200", r.status == 200, r)
    if r.status == 200:
        w.m.scan("d2", {("heron", "libz"): "1.0.0", ("crane", "libz"): "1.0.0", ("plain", "libz"): "1.0.0"}, 2)
    # advisories: bounds in the advisory's ecosystem, as published
    w.advisory("H1", ("heron", "hz"), [("1.0", "2.0.1")], 80, 10, 3, name="heron advisory accepted, ranges kept as published")
    w.advisory("C1", ("crane", "cz"), [(None, "1.2-1")], 95, 10, 3)
    w.advisory("W1", ("wren", "wz"), [("1.0.0-rc.1", "1.0.1-0")], 50, 10, 3)
    w.advisory("W2", ("wren", "wz"), [(None, "1.0.0")], 50, 10, 3, name="wren 1.0.0 is not older than fixed 1.0.0 (no exposure)")
    w.advisory("L1", ("crane", "libz"), [("1.0.0", None)], 30, 10, 3)
    for n, (e, rng) in {"heron same version bounds": ("heron", ("1.0", "1.0.0")), "crane fixed older": ("crane", ("1.0", "1.0~")),
                        "wren invalid bound": ("wren", ("1.0", None)), "crane invalid bound": ("crane", (None, "a1")),
                        "heron bound >64": ("heron", (None, long_bad["heron"])), "plain bound in heron grammar": ("plain", ("1.0", None))}.items():
        r = call("POST", "/advisories", {"advisory_id": "BAD" + nk()[:6], "ecosystem": e, "package": "x",
                                         "ranges": [{"introduced": rng[0], "fixed": rng[1]}], "severity": 1, "likelihood": 1, "day": 3}, tk["feed"], nk())
        expect(f"advisory range: {n} -> 422", r, 422, "validation_failed")
    w.verify("ecosystems: exposures with per-ecosystem order and scan texts")
    for e in vers.ECOS:
        got, r = w.all_exposures(eco=e, limit=1)
        check(f"GET /exposures?ecosystem={e} pages = oracle", got == w.m.exposures(eco=e), (got, w.m.exposures(eco=e)))
    got, r = w.all_exposures(tok=tk["t1"], eco="heron")
    check("team view filtered by ecosystem", got == w.m.exposures(team="t1", eco="heron"), got)
    for q in ["ecosystem=", "ecosystem=PLAIN", "ecosystem=npm", "ecosystem=plain%20", "ecosystem=heron&ecosystem=x"]:
        r = call("GET", "/exposures?" + q, token=tk["ops"])
        if q.startswith("ecosystem=heron&"):
            no5xx(f"GET /exposures?{q} -> not 5xx", r)
        else:
            expect(f"GET /exposures?{q} -> 422", r, 422, "validation_failed")
    r = call("GET", "/advisories/H1", token=tk["ops"])
    check("GET advisory carries ecosystem and ranges as published", r.status == 200 and r.json == {"advisory": w.m.adv_json("H1")}, r)


def sec_order2():
    """for each ecosystem: deployments on every version of an ordered list; advisories cut it at several points"""
    for e, L in ORDERED.items():
        deps = [(f"{e}-{i:02d}", "t1", 1, ALLW) for i in range(len(L))]
        w = World(deps)
        p = (e, "ord")
        for v in L:
            w.release(p, v, 0)
        for i, v in enumerate(L):
            w.scan(f"{e}-{i:02d}", {p: v}, 0)
        n = len(L)
        cuts = [(0, n - 1), (1, n // 2), (n // 3, n - 2), (2, 3), (n // 2, n // 2 + 1)]
        for j, (a, b) in enumerate(cuts):
            w.advisory(f"O{j}", p, [(L[a], L[b])], 50, 1, 1)
        w.advisory("ON", p, [(None, L[n // 2]), (L[n - 2], None)], 70, 1, 1)
        got = {x["deployment_id"] for x in w.m.exposures() if x["advisory_id"] == "O1"}
        want = {f"{e}-{i:02d}" for i in range(1, n // 2)}
        check(f"{e}: oracle self-check of order list", got == want, (got, want))
        w.verify(f"{e}: exposures follow the {e} order")
        ups = w.plan(1, 1000)
        w.verify(f"{e}: after a plan carried out")


def setup_slots(slots):
    deps = [(f"d{i}", "t1", 1 + i % 5, ALLW) for i in range(1, 7)]
    w = World(deps)
    H, C, Pl = ("heron", "libz"), ("crane", "libz"), ("plain", "libp")
    for v in ["1.0", "2.0", "2.1"]:
        w.release(H, v, 0)
    for v in ["1.0", "2.0"]:
        w.release(C, v, 0)
    for v in ["1.0.0", "2.0.0"]:
        w.release(Pl, v, 0)
    for i in range(1, 5):
        w.scan(f"d{i}", {H: "1.0", Pl: "1.0.0"}, 0)
    w.scan("d5", {H: "2.0", C: "1.0"}, 0)
    w.scan("d6", {C: "1.0", Pl: "1.0.0"}, 0)
    w.advisory("H", H, [(None, "2.0")], 60, 1, 1)
    w.advisory("H2", H, [("2.0", "2.1")], 95, 1, 1)
    w.advisory("C", C, [(None, "2.0")], 80, 1, 1)
    w.advisory("P", Pl, [(None, "2.0.0")], 40, 1, 1)
    return w


def sec_slots():
    for slots in [0, 1, 2, 3, 4, 5, 8, 1000]:
        w = setup_slots(slots)
        ups = w.plan(2, slots)
        if ups is not None:
            keys = [((u["ecosystem"], u["package"]), vers.key(u["ecosystem"], u["version"])) for u in ups]
            print(f"     slots={slots}: {len(ups)} upgrades take {Model.slots_used(keys)} slots")
        w.verify(f"slots={slots}: after carrying out")
    w = setup_slots(1)
    ups = w.plan(2, 1, carry=False)
    if ups:
        n_heron = sum(1 for u in ups if u["ecosystem"] == "heron")
        print(f"     slots=1 plan: {ups}")


def sec_yanks():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 3, ALLW)])
    tk = w.tok
    H = ("heron", "libz")
    for v in ["1.0", "2.0", "2.1", "3.0"]:
        w.release(H, v, 1)
    w.release("libp", "1.0.0", 1)
    w.release("libp", "2.0.0", 1)
    for n, b in {"missing version": {"ecosystem": "heron", "package": "libz", "day": 2},
                 "missing package": {"ecosystem": "heron", "version": "2.0", "day": 2},
                 "missing day": {"ecosystem": "heron", "package": "libz", "version": "2.0"},
                 "extra field": {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 2, "x": 1},
                 "bad version": {"ecosystem": "heron", "package": "libz", "version": "2.0rc", "day": 2},
                 "bad name": {"ecosystem": "heron", "package": "LIBZ", "version": "2.0", "day": 2},
                 "day string": {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": "2"},
                 "version number": {"ecosystem": "heron", "package": "libz", "version": 2.0, "day": 2}}.items():
        r = call("POST", "/yanks", b, tk["feed"], nk())
        expect(f"yank {n} -> 422", r, 422, "validation_failed")
    b = {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 2}
    r = call("POST", "/yanks", b, tk["feed"], None)
    expect("yank without Idempotency-Key -> 422", r, 422, "validation_failed")
    for who in ("ops", "scanner", "t1"):
        r = call("POST", "/yanks", b, tk[who], nk())
        expect(f"yank by {who} -> 403", r, 403, "forbidden")
    r = call("POST", "/yanks", b, None, nk())
    expect("yank without token -> 401", r, 401)
    w.yank(H, "2.5", 2, want=409, code="unknown_release", name="yank of unreleased version -> 409 unknown_release")
    w.yank(("crane", "libz"), "2.0", 2, want=409, code="unknown_release", name="yank names libz in crane (not released) -> 409 unknown_release")
    k = nk()
    r1 = w.yank(H, "2.0.0", 2, key=k, name="yank by another text of 2.0 -> 200, answer names '2.0' as released")
    r2 = call("POST", "/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 2}, tk["feed"], k)
    check("yank repeat returns first response", (r2.status, r2.json) == (r1.status, r1.json), r2)
    r3 = call("POST", "/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.1", "day": 2}, tk["feed"], k)
    expect("yank key reuse with another body -> 409 idempotency_key_reuse", r3, 409, "idempotency_key_reuse")
    w.yank(H, "2.0", 2, want=409, code="already_yanked", name="yank again -> 409 already_yanked")
    w.yank(H, "2.0.0.0", 2, want=409, code="already_yanked", name="yank again by a third text -> 409 already_yanked")
    w.yank(H, "3.0", 1, want=409, code="stale_time", name="yank at a stale day -> 409 stale_time")
    w.yank(H, "9.9", 1, want=409, code="stale_time", name="stale beats unknown_release on yank")
    w.yank("libp", "2.0.0", 2, name="yank plain release without ecosystem field")
    w.scan("d1", {H: "2.0", "libp": "2.0.0"}, 3, name="scan may report a yanked release")
    w.scan("d2", {H: "1.0", "libp": "1.0.0"}, 3)
    w.advisory("A", H, [(None, "2.0")], 90, 1, 3)
    w.advisory("B", H, [("2.0", "3.0")], 90, 1, 3)
    w.advisory("P", "libp", [(None, "2.0.0")], 90, 1, 3)
    ups = w.plan(4, 1000)
    check("plan never upgrades to a yanked release (2.0 skipped, 2.1 or 3.0 used; libp has nothing unyanked)",
          ups is not None and all(not (u["ecosystem"] == "heron" and u["version"] == "2.0") and u["package"] != "libp" for u in ups), ups)
    w.verify("yanks: state after plan")


def sec_freezes():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t1", 3, ALLW), ("d3", "t2", 3, ALLW)])
    tk = w.tok
    w.release("libz", "1.0.0", 1)
    w.release("libz", "2.0.0", 1)
    for d in ("d1", "d2", "d3"):
        w.scan(d, {"libz": "1.0.0"}, 1)
    w.advisory("A", "libz", [(None, "2.0.0")], 50, 1, 1)
    for n, b in {"from < day": {"deployment_id": "d1", "from": 4, "until": 6, "day": 5},
                 "until < from": {"deployment_id": "d1", "from": 7, "until": 6, "day": 5},
                 "missing until": {"deployment_id": "d1", "from": 7, "day": 5},
                 "missing from": {"deployment_id": "d1", "until": 7, "day": 5},
                 "missing deployment": {"from": 7, "until": 8, "day": 5},
                 "missing day": {"deployment_id": "d1", "from": 7, "until": 8},
                 "extra": {"deployment_id": "d1", "from": 7, "until": 8, "day": 5, "x": 1},
                 "from string": {"deployment_id": "d1", "from": "7", "until": 8, "day": 5},
                 "until bool": {"deployment_id": "d1", "from": 7, "until": True, "day": 5},
                 "negative": {"deployment_id": "d1", "from": -1, "until": 8, "day": 5},
                 "bad id": {"deployment_id": "d 1", "from": 7, "until": 8, "day": 5},
                 "id not string": {"deployment_id": 1, "from": 7, "until": 8, "day": 5}}.items():
        r = call("POST", "/freezes", b, tk["ops"], nk())
        expect(f"freeze {n} -> 422", r, 422, "validation_failed")
    b = {"deployment_id": "d1", "from": 7, "until": 8, "day": 5}
    r = call("POST", "/freezes", b, tk["ops"], None)
    expect("freeze without Idempotency-Key -> 422", r, 422, "validation_failed")
    for who in ("feed", "scanner"):
        r = call("POST", "/freezes", b, tk[who], nk())
        expect(f"freeze by {who} -> 403", r, 403, "forbidden")
    r = call("POST", "/freezes", b, None, nk())
    expect("freeze without token -> 401", r, 401)
    w.freeze("d3", 7, 8, 5, tok=tk["t1"], want=404, code="not_found", name="team freezes another team's deployment -> 404")
    w.freeze("nope", 7, 8, 5, want=404, code="not_found", name="freeze unknown deployment -> 404")
    k = nk()
    r1 = w.freeze("d1", 7, 8, 5, tok=tk["t1"], key=k, name="team freezes its own deployment -> 201 echo")
    r2 = call("POST", "/freezes", b, tk["t1"], k)
    check("freeze repeat returns first response", (r2.status, r2.json) == (r1.status, r1.json), r2)
    r3 = call("POST", "/freezes", dict(b, until=9), tk["t1"], k)
    expect("freeze key reuse with another body -> 409", r3, 409, "idempotency_key_reuse")
    w.freeze("d2", 6, 6, 6, name="ops freeze of one day (from = until = day)")
    w.freeze("d1", 9, 9, 5, want=409, code="stale_time", name="freeze at stale day -> 409 stale_time")
    w.freeze("d3", 10, 10, 6)
    w.freeze("d3", 12, 13, 6)
    for d in [6, 7, 8, 9, 10, 11, 12, 13, 14]:
        ups = w.plan(d, 1)
        w.verify(f"freezes: day {d}", deps=False)
    w.verify("freezes: end state")


def sec_stage2_auth_and_input():
    w = World([("d1", "t1", 3, ALLW)])
    tk = w.tok
    r = call("GET", "/dashboard")
    check("GET /dashboard without token -> 200 HTML", r.status == 200 and "html" in r.headers.get("content-type", ""), r)
    r = call("GET", "/dashboard", token="nope")
    check("GET /dashboard with an unknown token is still 200 (needs no token)", r.status == 200, r)
    txt = r.raw.decode("utf-8", "replace").lower()
    import re as _re
    ext = _re.findall(r'(?:src|href)\s*=\s*["\'](?:https?:)?//[^"\']+', txt) + _re.findall(r'url\(\s*["\']?(?:https?:)?//', txt) + \
        _re.findall(r'@import\s+["\']?(?:https?:)?//', txt)
    check("dashboard page references no other host", not ext, ext[:5])
    for m in ["POST", "PUT", "DELETE"]:
        r = call(m, "/dashboard", raw=b"{}")
        check(f"{m} /dashboard -> 4xx", 400 <= r.status < 500, r)
    for m, p in [("GET", "/yanks"), ("GET", "/freezes"), ("PUT", "/yanks"), ("DELETE", "/freezes"), ("PATCH", "/yanks")]:
        r = call(m, p, token=tk["ops"])
        check(f"{m} {p} -> 4xx", 400 <= r.status < 500, r)
    deep = b"[" * 100000 + b"]" * 100000
    for p, who in [("/yanks", "feed"), ("/freezes", "ops")]:
        for n, raw in {"empty": b"", "syntax": b"{", "array": b"[]", "null": b"null", "deep": deep, "NaN": b'{"day": NaN}',
                       "object": b"{}"}.items():
            r = call("POST", p, raw=raw, token=tk[who], key=nk())
            expect(f"{p} {n} -> 422", r, 422, "validation_failed")
    w.verify("stage-2 hostile input changed nothing")


# ----------------------------------------------------------------- quarter with ecosystems
def gen_versions(rnd, eco, n):
    out = {}
    tries = 0
    while len(out) < n and tries < n * 50:
        tries += 1
        a, b, c = rnd.randint(0, 3), rnd.randint(0, 20), rnd.randint(0, 9)
        if eco == "plain":
            t = f"{a}.{b}.{c}"
        elif eco == "wren":
            t = f"{a}.{b}.{c}" + rnd.choice(["", "", "", "-alpha", "-alpha.1", "-beta.2", "-rc.1", "-1", "-rc.1.x"]) + rnd.choice(["", "", "+b7"])
        elif eco == "heron":
            t = rnd.choice(["", "", "", "", "1!"]) + rnd.choice([f"{a}.{b}", f"{a}.{b}.{c}", f"{a}"]) + rnd.choice(["", "", "", f"rc{c}", f"a{c}", f".post{c}", f".dev{c}"])
        else:
            t = rnd.choice(["", "", "", "", "1:"]) + f"{a}.{b}" + rnd.choice(["", "", "~rc1", "a", "+dfsg", ".0"]) + rnd.choice(["", f"-{c}", f"-{c}ubuntu1"])
        try:
            k = vers.key(eco, t)
        except ValueError:
            continue
        out.setdefault(k, t)
    ks = sorted(out)
    return [out[k] for k in ks]


def alt_text(eco, t):
    """another text of the same version, or None"""
    if eco == "heron" and "!" not in t and not any(s in t for s in ("rc", "a", "b", "post", "dev")) and t.count(".") < 4:
        return t + ".0"
    if eco == "heron" and "!" not in t:
        return "0!" + t
    if eco == "crane" and ":" not in t:
        return "0:" + t
    if eco == "wren":
        return t.split("+")[0] + "+alt"
    return None


REQ_RATE = float(os.environ.get("REQ_RATE", "0.4"))


def ASOF_SAMPLE(days):
    return {1, days // 5, days // 3, days // 2, days - 2} if days > 10 else set(range(days))


def check_asof_samples(w, label):
    """as_of against model copies kept at sampled days, then 50 in-flight as_of reads timed"""
    for d in sorted(w.snaps):
        snap = w.m.replay(upto=d)
        got, r = w.all_exposures(as_of=d)
        want = snap.exposures(day=d)
        check(f"{label}: as_of={d} exposures equal replay oracle ({len(want)})", got == want,
              (len(got or []), [x for x in (got or []) if x not in want][:1], [x for x in want if x not in (got or [])][:1]))
        r = call("GET", f"/summary?as_of={d}", token=w.tok["ops"])
        check(f"{label}: as_of={d} summary equals replay oracle", r.status == 200 and r.json == snap.summary(day=d), (r, snap.summary(day=d)))
        bad = []
        for dep in sorted(snap.deps)[::15]:
            r = call("GET", f"/deployments/{dep}?as_of={d}", token=w.tok["ops"])
            if r.status != 200 or nd(r.json) != {"deployment": snap.dep_json(dep)}:
                bad.append((dep, r))
        check(f"{label}: as_of={d} deployment records equal replay oracle", not bad, bad[:2])
    days = sorted(w.snaps)
    hi = w.m.day
    for d in days[1::2]:
        for k_ in sorted({d, min(hi, d + 3), min(hi, d + 15)}):
            verify_known(w, d, k_, tag=label)
    rnd = random.Random(3)
    qs = []
    dl = sorted(w.m.deps)
    for i in range(150):
        d = rnd.randint(0, max(days))
        k_ = rnd.randint(d, hi)
        qs.append([f"/exposures?limit=500&as_of={d}", f"/summary?as_of={d}", f"/deployments/{rnd.choice(dl)}?as_of={d}",
                   f"/exposures?limit=500&as_of={d}&ecosystem=heron", f"/exposures?as_of={d}&deployment_id={rnd.choice(dl)}",
                   f"/exposures?limit=500&as_of={d}&known={k_}", f"/summary?as_of={d}&known={k_}"][i % 7])
    with ThreadPoolExecutor(50) as ex:
        rs = list(ex.map(lambda q: call("GET", q, token=w.tok["ops"]), qs))
    v = sorted(r.el for r in rs)
    print(f"     {label} as_of/known reads (50 in flight): n={len(v)} p50={v[len(v) // 2] * 1000:.0f}ms max={v[-1] * 1000:.0f}ms")
    check(f"{label}: 150 as_of and known reads, 50 in flight, all 200 within 1 s", all(r.status == 200 for r in rs) and v[-1] < 1.0, (v[-1], [r for r in rs if r.status != 200][:2]))


def gen_world2(seed, n_teams=20, n_deps=300, n_pk=100, per_pk=30, n_adv=600, pkgs_per_dep=30, days=180):
    rnd = random.Random(seed)
    teams = [f"team-{i:02d}" for i in range(n_teams)]
    deps = [(f"dep-{i:03d}", teams[i % n_teams], rnd.randint(1, 5), sorted(rnd.sample(range(7), rnd.randint(1, 7)))) for i in range(n_deps)]
    pkgs = [(vers.ECOS[i % 4], f"pkg-{i // 4:02d}") for i in range(n_pk)]
    vs = {p: gen_versions(rnd, p[0], per_pk) for p in pkgs}
    ev = {d: [] for d in range(days)}
    same = {e: [p for p in pkgs if p[0] == e] for e in vers.ECOS}
    for p in pkgs:
        rd = sorted([0] * 5 + [rnd.randint(1, days - 1) for _ in range(len(vs[p]) - 5)])
        for v, d in zip(vs[p], rd):
            req = []
            if REQ_RATE and rnd.random() < REQ_RATE:
                for q in rnd.sample([x for x in same[p[0]] if x != p], rnd.randint(1, 3)):
                    L = vs[q]
                    a = rnd.randrange(len(L))
                    b = rnd.randrange(a + 1, len(L) + 1)
                    req.append((q[1], None if a == 0 else L[a], None if b == len(L) else L[b]))
            ev[d].append(("rel", p, v, req))
            if d > 0 and rnd.random() < 0.03:
                ev[min(days - 1, d + rnd.randint(0, 20))].append(("yank", p, v))
    for i in range(n_adv):
        p = rnd.choice(pkgs)
        L = vs[p]
        rs = []
        for _ in range(rnd.choice([1, 1, 2, 3])):
            a = rnd.randrange(len(L))
            b = rnd.randrange(a + 1, len(L) + 1)
            rs.append((None if rnd.random() < 0.3 else L[a], None if b == len(L) or rnd.random() < 0.1 else L[b]))
        d = rnd.randint(0, days - 1)
        sev = rnd.choice([rnd.randint(0, 39), rnd.randint(40, 69), rnd.randint(70, 89), rnd.randint(90, 100)])
        ev[d].append(("adv", f"ADV-{i:04d}", p, tuple(rs), sev, rnd.randint(0, 1000)))
        if rnd.random() < 0.3:
            ev[min(days - 1, d + rnd.randint(0, 40))].append(("expl", f"ADV-{i:04d}"))
    for d in range(1, days):
        for _ in range(rnd.randint(0, 6)):
            ev[d].append(("self", rnd.randrange(n_deps), rnd.random(), rnd.random(), rnd.random()))
        if rnd.random() < 0.3:
            ev[d].append(("chg", rnd.randrange(n_deps), rnd.randint(1, 5), sorted(rnd.sample(range(7), rnd.randint(1, 7))) if rnd.random() < 0.5 else None))
        if rnd.random() < 0.4:
            f = d + rnd.randint(0, 5)
            ev[d].append(("frz", rnd.randrange(n_deps), f, f + rnd.randint(0, 4)))
    initial = {dep: (sorted(rnd.sample(pkgs, pkgs_per_dep)), [rnd.random() for _ in range(pkgs_per_dep)], [rnd.random() for _ in range(pkgs_per_dep)])
               for dep, *_ in deps}
    return teams, deps, pkgs, ev, initial


S4_RATE = float(os.environ.get("S4_RATE", "1"))
LATE_EVERY = int(os.environ.get("LATE_EVERY", "3"))   # late scans come in batches every few days (each batch costs the oracle a replay)


def stage4_events(m, rnd, d, rate=1.0):
    """amendments, withdrawals, acceptances and late scans for day d, drawn from the model's current state"""
    out = []
    live = [a for a in sorted(m.adv) if m.adv[a]["wd"] is None]
    for _ in range(int(rnd.random() < 0.5) + int(3 * rate * rnd.random())):
        if not live:
            break
        a = rnd.choice(live)
        p = m.adv[a]["pkg"]
        ks = sorted(m.rel.get(p, {}))
        rg = None
        if ks and rnd.random() < 0.6:
            t = m.rel[p][rnd.choice(ks)]
            rg = [(None, t)] if rnd.random() < 0.6 else [(t, None)]
        sv = rnd.choice([None, 15, 45, 75, 92]) if rg else rnd.choice([15, 45, 75, 92])
        out.append(("amend", a, rg, sv))
    if live and rnd.random() < 0.25 * rate:
        out.append(("withdraw", rnd.choice(live)))
    exps = sorted(m.exp)
    for _ in range(int(4 * rate * rnd.random())):
        if exps:
            k = rnd.choice(exps)
            out.append(("accept", k[0], k[1], d + rnd.randint(0, 20)))
    if d > 0 and d % LATE_EVERY == 0:
        for _ in range(int(5 * LATE_EVERY * rate * rnd.random())):
            dep = rnd.choice(sorted(m.deps))
            pk = {p: t for p, (k, t) in m.deps[dep]["pk"].items()}
            if not pk:
                continue
            ld = max(0, d - rnd.randint(1, 14))
            p = rnd.choice(sorted(pk))
            cands = [m.rel[p][k] for k in sorted(m.rel.get(p, {})) if m.relday.get((p, k), 0) <= ld]
            if cands:
                pk[p] = rnd.choice(cands)
                out.append(("late", dep, pk, ld))
    return out


def run_quarter2(seed, slots, days, check_every, service=True, label="quarter", s4=True, fail=0.15, **kw):
    teams, deps, pkgs, ev, initial = gen_world2(seed, days=days, **kw)
    rnd4 = random.Random(seed * 7919 + 4)
    if service:
        w = World(deps, teams=teams)
        w.snaps = {}
        m = w.m
    else:
        w, m = None, Model(deps)
    timing = {}
    loss = 0
    t0 = time.time()

    def post(kind, path, body, tok):
        r = call("POST", path, body, w.tok[tok], nk())
        timing.setdefault(kind, []).append(r.el)
        return r

    def pick(p, x):
        avail = [m.rel[p][k] for k in sorted(m.rel.get(p, {}))]
        return avail[int(x * len(avail))]
    for d in range(days):
        rels = [e for e in ev[d] if e[0] == "rel"]
        if service:
            with ThreadPoolExecutor(16) as ex:
                rs = list(ex.map(lambda e: post("release", "/releases", {"ecosystem": e[1][0], "package": e[1][1], "version": e[2], "day": d,
                                                                         **({"requires": rq(*e[3])} if e[3] else {})}, "feed"), rels))
            for e, r in zip(rels, rs):
                if r.status != 201:
                    check(f"{label} d{d} release {e[1]} {e[2]}", False, r)
        for e in rels:
            m.add_release(e[1], e[2], d, e[3])
        for e in ev[d]:
            if e[0] == "yank":
                if K(e[1][0], e[2]) in m.yank.get(e[1], set()):
                    continue
                if service:
                    r = post("yank", "/yanks", {"ecosystem": e[1][0], "package": e[1][1], "version": e[2], "day": d}, "feed")
                    if r.status != 200:
                        check(f"{label} d{d} yank", False, r)
                m.do_yank(e[1], e[2], d)
            elif e[0] == "adv":
                _, aid, p, rs_, sev, lik = e
                if service:
                    r = post("advisory", "/advisories", {"advisory_id": aid, "ecosystem": p[0], "package": p[1],
                                                         "ranges": [{"introduced": i, "fixed": f} for i, f in rs_], "severity": sev, "likelihood": lik, "day": d}, "feed")
                    if r.status != 201:
                        check(f"{label} d{d} advisory {aid}", False, r)
                m.add_adv(aid, p, rs_, sev, lik, d)
            elif e[0] == "expl" and e[1] in m.adv and m.adv[e[1]]["expl"] is None and m.adv[e[1]]["wd"] is None:
                since = rnd4.randint(m.adv[e[1]]["pub"], d) if (s4 and rnd4.random() < 0.5) else None
                if service:
                    r = post("exploited", f"/advisories/{e[1]}/exploited", {"day": d, **({} if since is None else {"since": since})}, "feed")
                    if r.status != 200:
                        check(f"{label} d{d} exploited", False, r)
                m.exploit(e[1], d, since)
            elif e[0] == "chg":
                dep = deps[e[1]][0]
                b = {"day": d, "criticality": e[2]}
                if e[3] is not None:
                    b["windows"] = e[3]
                if service:
                    r = post("change", f"/deployments/{dep}/changes", b, "ops")
                    if r.status != 200:
                        check(f"{label} d{d} change", False, r)
                m.change(dep, d, e[2], e[3])
            elif e[0] == "frz":
                dep = deps[e[1]][0]
                if service:
                    r = post("freeze", "/freezes", {"deployment_id": dep, "from": e[2], "until": e[3], "day": d}, "ops")
                    if r.status != 201:
                        check(f"{label} d{d} freeze", False, r)
                m.freeze(dep, e[2], e[3], d)
        scans = {}
        if d == 0:
            for dep, (ps, xs, alts) in initial.items():
                pk = {}
                for p, x, a in zip(ps, xs, alts):
                    t = pick(p, x)
                    at = alt_text(p[0], t)
                    pk[p] = at if (at and a < 0.3) else t
                scans[dep] = pk
        for e in ev[d]:
            if e[0] == "self":
                dep = deps[e[1]][0]
                pk = dict(scans.get(dep) or {p: t for p, (k, t) in m.deps[dep]["pk"].items()})
                if pk:
                    p = sorted(pk)[int(e[2] * len(pk))]
                    t = pick(p, e[3])
                    at = alt_text(p[0], t)
                    pk[p] = at if (at and e[4] < 0.3) else t
                    scans[dep] = pk
        if service and scans:
            items = sorted(scans.items())
            with ThreadPoolExecutor(16) as ex:
                rs = list(ex.map(lambda it: post("scan", f"/deployments/{it[0]}/scans", {"day": d, "packages": [{"ecosystem": p[0], "package": p[1], "version": v} for p, v in it[1].items()]}, "scanner"), items))
            for (dep, _), r in zip(items, rs):
                if r.status != 200:
                    check(f"{label} d{d} scan {dep}", False, r)
        for dep, pk in sorted(scans.items()):
            m.scan(dep, pk, d)
        lates = []
        for e in (stage4_events(m, rnd4, d, S4_RATE) if s4 else []):
            if e[0] == "amend":
                _, a, rg, sv = e
                if service:
                    r = post("amendment", f"/advisories/{a}/amendments", {"day": d, **({} if rg is None else {"ranges": [{"introduced": i, "fixed": f} for i, f in rg]}),
                                                                          **({} if sv is None else {"severity": sv})}, "feed")
                    if r.status != 200:
                        check(f"{label} d{d} amendment {a}", False, r)
                m.amend(a, rg, sv, d)
            elif e[0] == "withdraw":
                if m.adv[e[1]]["wd"] is not None:
                    continue
                if service:
                    r = post("withdrawal", f"/advisories/{e[1]}/withdrawal", {"day": d}, "feed")
                    if r.status != 200:
                        check(f"{label} d{d} withdrawal {e[1]}", False, r)
                m.withdraw(e[1], d)
            elif e[0] == "accept":
                _, dep, a, until = e
                if (dep, a) not in m.exp:
                    continue
                if service:
                    tok = m.deps[dep]["team"] if random.Random(f"{dep}/{a}/{d}").random() < 0.5 else "ops"
                    r = post("acceptance", "/acceptances", {"deployment_id": dep, "advisory_id": a, "until": until, "day": d}, tok)
                    if r.status != 201:
                        check(f"{label} d{d} acceptance {dep}/{a}", False, r)
                m.add_accept(dep, a, until, d)
            elif e[0] == "late":
                lates.append(e)
        if lates:
            if service:
                for _, dep, pk, ld in lates:
                    r = post("late scan", f"/deployments/{dep}/scans", {"day": ld, "packages": [{"ecosystem": p[0], "package": p[1], "version": v} for p, v in pk.items()]}, "scanner")
                    if r.status != 200:
                        check(f"{label} d{d} late scan {dep} day {ld}", False, r)
            m.scans_late([(dep, pk, ld) for _, dep, pk, ld in lates])
        if service:
            r = post("plan", "/plans", {"day": d, "slots": slots}, "ops")
            ups = []
            if r.status != 201:
                check(f"{label} d{d} plan", False, r)
            else:
                m.note_day(d)
                ups = r.json["plan"]["upgrades"]
                errs = m.plan_errors(d, slots, ups)
                if errs:
                    check(f"{label} d{d} plan follows rules (slots, yanks, freezes)", False, errs)
                    ups = []
        else:
            m.note_day(d)
            ups = m.baseline_plan(d, slots)
        if fail and s4:   # the same upgrade fails in every run of the seed (fair loss comparison with the starting policy)
            ups = [u for u in ups if random.Random(f"{seed}/{d}/{u['deployment_id']}/{u['package']}/{u['version']}").random() >= fail]
        by = m.carry_out(d, ups)
        if service and by:
            with ThreadPoolExecutor(16) as ex:
                rs = list(ex.map(lambda dep: post("scan", f"/deployments/{dep}/scans", {"day": d, "packages": [{"ecosystem": p[0], "package": p[1], "version": t} for p, (k, t) in m.deps[dep]["pk"].items()]}, "scanner"), sorted(by)))
            for r in rs:
                if r.status != 200:
                    check(f"{label} d{d} carry-out scan", False, r)
        loss += m.loss_today(d)
        if service and d in ASOF_SAMPLE(days):
            w.snaps[d] = m.copy()
        if service and (d % check_every == check_every - 1 or d == days - 1):
            r = call("GET", "/summary", token=w.tok["ops"])
            if r.json != m.summary():
                check(f"{label} d{d} summary equals oracle", False, (r, m.summary()))
            got, r2 = w.all_exposures()
            if got != m.exposures():
                check(f"{label} d{d} exposures equal oracle", False, (len(got or []), len(m.exposures())))
            else:
                print(f"     {label} d{d}: {len(got)} open exposures match oracle; elapsed {time.time() - t0:.0f}s", flush=True)
    return loss, timing, w, m


def timing_report(label, timing):
    worst = []
    for k, v in sorted(timing.items()):
        v = sorted(v)
        print(f"     {label} {k}: n={len(v)} p50={v[len(v) // 2] * 1000:.0f}ms p99={v[int(len(v) * 0.99)] * 1000:.0f}ms max={v[-1] * 1000:.0f}ms")
        worst.append((v[-1], k))
    return max(worst) if worst else (0, "")


def sec_mini2():
    kw = dict(n_teams=5, n_deps=60, n_pk=32, per_pk=15, n_adv=120, pkgs_per_dep=12)
    loss_s, timing, w, m = run_quarter2(5, 6, 45, 15, label="mini", **kw)
    mx = timing_report("mini", timing)
    check("mini quarter (4 ecosystems, yanks, freezes, requirements): every request within 1 s", mx[0] < 1.0, mx)
    check_asof_samples(w, "mini")
    loss_b, *_ = run_quarter2(5, 6, 45, 15, service=False, label="mini-base", **kw)
    print(f"INFO mini loss: service {loss_s} vs stage-3 starting policy {loss_b}")


def sec_quarter2():
    loss_s, timing, w, m = run_quarter2(11, 40, 180, 30, label="quarter")
    mx = timing_report("quarter", timing)
    check("quarter: every request within 1 s at full volume", mx[0] < 1.0, mx)
    check_asof_samples(w, "quarter")
    loss_b, *_ = run_quarter2(11, 40, 180, 30, service=False, label="baseline")
    print(f"INFO quarter loss: service {loss_s} vs stage-3 starting policy {loss_b} (ratio {loss_s / max(1, loss_b):.3f})")
    r = call("POST", "/plans", {"day": 180, "slots": 1000}, w.tok["ops"], nk())
    check("full volume: plan with 1000 slots within 1 s", r.status == 201 and r.el < 1.0, (r.status, r.el))
    if r.status == 201:
        m.note_day(180)
        errs = m.plan_errors(180, 1000, r.json["plan"]["upgrades"])
        check("full volume: 1000-slot plan follows rules", not errs, errs)
    ex_ = call("GET", "/_test/export")
    check(f"full volume: export within 1 s ({len(ex_.raw) / 1e6:.1f} MB)", ex_.status == 200 and ex_.el < 1.0, (ex_.status, ex_.el))
    r = call("POST", "/_test/import", raw=ex_.raw)
    check("full volume: import within 10 s", r.status == 204 and r.el < 10, (r.status, r.el))
    w.verify("full volume: after import")


def concentrated2(eco, n_pkgs, label, days=6):
    rnd = random.Random(17 + n_pkgs)
    teams = [f"team-{i:02d}" for i in range(20)]
    deps = [(f"dep-{i:03d}", teams[i % 20], rnd.randint(1, 5), ALLW) for i in range(300)]
    w = World(deps, teams=teams)
    pkgs = [(eco, f"hot-{i}") for i in range(n_pkgs)]
    per = 3000 // n_pkgs

    def vt(i):
        a, b, c = i // 1000, (i // 10) % 100, i % 10
        return {"plain": f"{a}.{b}.{c}", "wren": f"{a}.{b}.{c}", "heron": f"{a}.{b}.{c}", "crane": f"{a}.{b}.{c}-1"}[eco]
    vs = {p: [vt(i) for i in range(per)] for p in pkgs}
    timing = {}

    def rec(k, r, ok):
        timing.setdefault(k, []).append(r.el)
        if not ok:
            check(f"{label} {k} accepted", False, r)
    items = [(p, v) for p in pkgs for v in vs[p]]
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda it: call("POST", "/releases", {"ecosystem": it[0][0], "package": it[0][1], "version": it[1], "day": 0}, w.tok["feed"], nk()), items))
    for (p, v), r in zip(items, rs):
        rec("release", r, r.status == 201)
        w.m.add_release(p, v, 0)
    scans = {dep: {p: vs[p][rnd.randrange(per // 2)] for p in pkgs} for dep, *_ in deps}
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda it: call("POST", f"/deployments/{it[0]}/scans", {"day": 1, "packages": [{"ecosystem": p[0], "package": p[1], "version": v} for p, v in it[1].items()]},
                                         w.tok["scanner"], nk()), sorted(scans.items())))
    for (dep, pk), r in zip(sorted(scans.items()), rs):
        rec("scan", r, r.status == 200)
        w.m.scan(dep, pk, 1)
    for i in range(600):
        p = pkgs[i % n_pkgs]
        cuts = sorted(rnd.sample(range(per), 20))
        rngs = tuple((None if (j == 0 and rnd.random() < 0.3) else vs[p][cuts[2 * j]], vs[p][cuts[2 * j + 1]]) for j in range(10))
        body = {"advisory_id": f"ADV-{i:03d}", "ecosystem": p[0], "package": p[1], "ranges": [{"introduced": a, "fixed": b} for a, b in rngs],
                "severity": rnd.randint(0, 100), "likelihood": rnd.randint(0, 1000), "day": 2}
        r = call("POST", "/advisories", body, w.tok["feed"], nk())
        rec("advisory", r, r.status == 201)
        w.m.add_adv(body["advisory_id"], p, rngs, body["severity"], body["likelihood"], 2)
    for p in pkgs:
        for v in rnd.sample(vs[p], 30):
            r = call("POST", "/yanks", {"ecosystem": p[0], "package": p[1], "version": v, "day": 2}, w.tok["feed"], nk())
            rec("yank", r, r.status == 200)
            w.m.do_yank(p, v, 2)
    print(f"     {label}: {len(w.m.exp)} open exposures after publication", flush=True)
    for d in range(3, 3 + days):
        slots = [1000, 40, 1, 300, 5, 1000][d % 6]
        with ThreadPoolExecutor(50) as ex:
            fut = ex.submit(lambda: call("POST", "/plans", {"day": d, "slots": slots}, w.tok["ops"], nk()))
            time.sleep(0.02)
            reads = list(ex.map(lambda i: call("GET", "/exposures?limit=500" if i % 2 else "/summary", token=w.tok["ops"]), range(49)))
            r = fut.result()
        timing.setdefault("read during plan", []).extend(x.el for x in reads)
        rec("plan", r, r.status == 201)
        if r.status != 201:
            continue
        w.m.note_day(d)
        ups = r.json["plan"]["upgrades"]
        errs = w.m.plan_errors(d, slots, ups)
        check(f"{label} d{d} slots={slots} plan follows rules ({len(ups)} upgrades)", not errs, errs)
        by = w.m.carry_out(d, ups if not errs else [])
        with ThreadPoolExecutor(16) as ex:
            rs = list(ex.map(lambda dep: call("POST", f"/deployments/{dep}/scans", {"day": d, "packages": [{"ecosystem": p[0], "package": p[1], "version": t} for p, (k, t) in w.m.deps[dep]["pk"].items()]},
                                              w.tok["scanner"], nk()), sorted(by)))
        for r in rs:
            rec("scan", r, r.status == 200)
    got, r = w.all_exposures()
    check(f"{label}: exposures equal oracle ({len(w.m.exp)})", got == w.m.exposures(), (len(got or []), len(w.m.exp)))
    with ThreadPoolExecutor(50) as ex:
        rs = list(ex.map(lambda i: call("GET", "/exposures?limit=500&ecosystem=" + eco + (f"&deployment_id=dep-{i % 300:03d}" if i % 2 else ""), token=w.tok["ops"]), range(100)))
    timing["exposure page"] = [r.el for r in rs]
    ex_ = call("GET", "/_test/export")
    timing["export"] = [ex_.el]
    r = call("POST", "/_test/import", raw=ex_.raw)
    timing["import (10 s)"] = [r.el]
    check(f"{label}: export 200 / import 204", ex_.status == 200 and r.status == 204, (ex_.status, r))
    timing_report(label, timing)
    slow = {k: max(v) for k, v in timing.items() if max(v) > (10 if "import" in k else 1.0)}
    check(f"{label}: every request within its limit", not slow, slow)


def sec_concentrated2():
    concentrated2("heron", 1, "conc-heron-1pkg")
    concentrated2("crane", 1, "conc-crane-1pkg")
    concentrated2("wren", 3, "conc-wren-3pkg")
    concentrated2("plain", 1, "conc-plain-1pkg")


# ----------------------------------------------------------------- import of a stage-1 export
def sec_import_s1():
    """S1_URL: a running stage-1 service (frozen stage-1 image). Build state there, export, import here."""
    s1 = os.environ.get("S1_URL")
    if not s1:
        warn("import_s1 skipped: set S1_URL to a running stage-1 service")
        return
    u1 = urlparse(s1)

    def c1(method, path, body=None, token=None, key=None, raw=None):
        c = http.client.HTTPConnection(u1.hostname, u1.port, timeout=30)
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = "Bearer " + token
        if key:
            h["Idempotency-Key"] = key
        c.request(method, path, body=raw if raw is not None else (None if body is None else json.dumps(body)), headers=h)
        r = c.getresponse()
        d = r.read()
        c.close()
        return r.status, d
    deps = [("d1", "t1", 3, ALLW), ("d2", "t2", 2, [1, 4]), ("d3", "t1", 4, [0, 2, 5])]
    tok = {"feed": "s1feed", "scanner": "s1scan", "ops": "s1ops", "t1": "s1t1", "t2": "s1t2"}
    reset = {"teams": [{"team_id": "t1", "token": "s1t1"}, {"team_id": "t2", "token": "s1t2"}],
             "deployments": [{"deployment_id": d, "team_id": t, "criticality": c, "windows": w} for d, t, c, w in deps],
             "feed_token": "s1feed", "scanner_token": "s1scan", "ops_token": "s1ops"}
    st, _ = c1("POST", "/_test/reset", reset)
    check("stage-1 service reset", st == 204, st)
    m = Model(deps)
    log = []

    def do(method, path, body, who, apply=None):
        k = nk()
        st, raw = c1(method, path, body, tok[who], k)
        log.append((method, path, body, who, k, st, raw))
        if st in (200, 201) and apply:
            apply()
        return st, raw
    for v in ["1.0.0", "1.1.0", "1.10.0", "2.0.0"]:
        do("POST", "/releases", {"package": "libz", "version": v, "day": 1}, "feed", lambda v=v: m.add_release("libz", v, 1))
    do("POST", "/releases", {"package": "liba", "version": "0.9.0", "day": 1}, "feed", lambda: m.add_release("liba", "0.9.0", 1))
    do("POST", "/deployments/d1/scans", {"day": 2, "packages": [{"package": "libz", "version": "1.0.0"}, {"package": "liba", "version": "0.9.0"}]}, "scanner",
       lambda: m.scan("d1", {"libz": "1.0.0", "liba": "0.9.0"}, 2))
    do("POST", "/deployments/d2/scans", {"day": 2, "packages": [{"package": "libz", "version": "1.1.0"}]}, "scanner", lambda: m.scan("d2", {"libz": "1.1.0"}, 2))
    do("POST", "/deployments/d3/scans", {"day": 2, "packages": [{"package": "libz", "version": "1.10.0"}]}, "scanner", lambda: m.scan("d3", {"libz": "1.10.0"}, 2))
    do("POST", "/advisories", {"advisory_id": "A1", "package": "libz", "ranges": [{"introduced": "1.0.0", "fixed": "1.10.0"}], "severity": 92, "likelihood": 5, "day": 3}, "feed",
       lambda: m.add_adv("A1", "libz", [("1.0.0", "1.10.0")], 92, 5, 3))
    do("POST", "/advisories", {"advisory_id": "B1", "package": "liba", "ranges": [{"introduced": None, "fixed": None}], "severity": 30, "likelihood": 5, "day": 3}, "feed",
       lambda: m.add_adv("B1", "liba", [(None, None)], 30, 5, 3))
    do("POST", "/advisories/A1/exploited", {"day": 4}, "feed", lambda: m.exploit("A1", 4))
    do("POST", "/deployments/d2/changes", {"day": 5, "criticality": 5}, "ops", lambda: m.change("d2", 5, 5))
    do("POST", "/deployments/d1/scans", {"day": 5, "packages": [{"package": "libz", "version": "9.9.9"}]}, "scanner")  # refusal 409
    st, raw = do("POST", "/plans", {"day": 7, "slots": 2}, "ops", lambda: m.note_day(7))
    plan1 = json.loads(raw) if st == 201 else None
    if plan1:
        ups = [dict(u, ecosystem="plain") for u in plan1["plan"]["upgrades"]]
        errs = m.plan_errors(7, 2, ups)
        check("stage-1 service plan valid (oracle)", not errs, errs)
        by = m.carry_out(7, ups)
        for dep in sorted(by):
            do("POST", f"/deployments/{dep}/scans", {"day": 7, "packages": [{"package": p[1], "version": t} for p, (k, t) in m.deps[dep]["pk"].items()]}, "scanner")
    st, raw = do("POST", "/tokens", {"team_id": "t1", "token": "s1t1-new", "day": 8}, "ops", lambda: m.note_day(8))
    tok["t1"] = "s1t1-new"
    do("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 2}, "feed")  # stale refusal
    st, exp1 = c1("GET", "/_test/export")
    check("stage-1 export 200", st == 200, st)
    # import into the stage-2 service
    r = call("POST", "/_test/import", raw=exp1)
    expect("stage-2 imports a stage-1 export -> 204", r, 204)
    w = World.__new__(World)
    w.tok = dict(tok)
    w.m = m
    w.reset_body = None
    w.verify("after stage-1 import: state equal oracle (every package in plain)")
    bad = []
    for method, path, body, who, k, st, raw in log:
        tk_ = tok[who] if who != "t1" else "s1t1-new"
        r = call(method, path, body, tk_, k)
        if r.status != st or r.raw != raw and r.json != json.loads(raw or b"null"):
            bad.append((path, body, st, raw[:100], r.status, r.raw[:100]))
    check(f"after stage-1 import: all {len(log)} completed responses repeat exactly (stage-1 shapes)", not bad, bad[:3])
    exact = sum(1 for method, path, body, who, k, st, raw in log if call(method, path, body, tok[who], k).raw == raw)
    if exact != len(log):
        warn(f"{len(log) - exact} repeated responses equal as JSON but not byte for byte")
    r = call("GET", "/deployments/d1", token="s1t1")
    expect("after stage-1 import: replaced team token unknown", r, 401)
    r = call("POST", "/releases", {"package": "libz", "version": "3.0.0", "day": 7}, tok["feed"], nk())
    expect("after stage-1 import: highest day 8 kept (7 is stale)", r, 409, "stale_time")
    r = call("POST", "/plans", {"day": 7, "slots": 1}, tok["ops"], nk())
    expect("after stage-1 import: day 7 still planned (stale or already_planned)", r, 409)
    # the quarter continues in stage-2 terms
    w.release(("heron", "libz"), "1.0", 9, name="after stage-1 import: new heron package")
    w.release("libz", "3.0.0", 9)
    w.scan("d3", {("heron", "libz"): "1.0", "libz": "1.10.0"}, 9)
    w.advisory("H1", ("heron", "libz"), [(None, "2.0")], 95, 1, 9)
    w.release(("heron", "libz"), "2.0", 9)
    w.freeze("d1", 10, 10, 9)
    w.plan(10, 3)
    w.verify("after stage-1 import: quarter continues")
    for j in [b"{}", json.dumps({"stage": 1}).encode(), exp1[: len(exp1) // 2]]:
        r = call("POST", "/_test/import", raw=j)
        expect(f"import of a broken document {j[:20]!r} -> 422", r, 422, "validation_failed")
    w.verify("broken imports changed nothing")


# ================================================================= stage-3 sections
def rq(*items):
    return [{"package": q, "range": {"introduced": i, "fixed": f}} for q, i, f in items]


def sec_requires():
    w = World([("d1", "t1", 3, ALLW)])
    tk = w.tok
    w.release(("wren", "libz"), "1.0.0", 1, name="release without requires shows requires []")
    w.release(("wren", "app"), "2.1.0", 1, requires=[("libz", "1.2.0", "2.0.0")], name="release with requires (spec example)")
    w.release(("wren", "app"), "2.2.0", 1, send_empty=True, name="release with requires [] accepted")
    w.release(("heron", "app"), "1.0", 1, requires=[("libz", None, None), ("liba", "1.0", None), ("libb", None, "2.0rc1")],
              name="heron release, bounds in heron grammar, required packages without releases")
    w.release(("crane", "app"), "1:1.0-1", 1, requires=[(f"p{i}", None, None) for i in range(10)], name="10 requirements accepted")
    w.release("app", "1.0.0", 1, requires=[("libz", "1.0.0", "1.0.1")], name="plain release with requires (no ecosystem field)")
    w.release(("wren", "app"), "2.1.0+other", 1, requires=[("libq", None, None)], want=409, code="already_released",
              name="same version, different text and different requires -> already_released")
    base = {"ecosystem": "wren", "package": "app", "version": "9.0.0", "day": 1}
    bad = {
        "requires null": None, "requires object": {"package": "libz"}, "requires string": "libz",
        "11 requirements": rq(*[(f"p{i}", None, None) for i in range(11)]),
        "names itself": rq(("app", None, None)),
        "same package twice": rq(("libz", None, None), ("libz", "1.0.0", None)),
        "item not object": ["libz"], "item missing range": [{"package": "libz"}], "item missing package": [{"range": {"introduced": None, "fixed": None}}],
        "item extra field": [{"package": "libz", "range": {"introduced": None, "fixed": None}, "ecosystem": "wren"}],
        "range extra field": [{"package": "libz", "range": {"introduced": None, "fixed": None, "x": 1}}],
        "range missing fixed": [{"package": "libz", "range": {"introduced": None}}],
        "range not object": [{"package": "libz", "range": [None, None]}],
        "bad package name": rq(("LibZ", None, None)), "package not string": [{"package": 7, "range": {"introduced": None, "fixed": None}}],
        "bound not wren": rq(("libz", "1.0", None)), "bound too long": rq(("libz", "1.0.0+" + "a" * 59, None)),
        "introduced == fixed": rq(("libz", "1.0.0", "1.0.0")), "introduced == fixed other text": rq(("libz", "1.0.0", "1.0.0+b")),
        "introduced > fixed": rq(("libz", "2.0.0", "1.0.0")), "bound number": rq(("libz", 1, None)),
    }
    for n, v in bad.items():
        r = call("POST", "/releases", dict(base, requires=v), tk["feed"], nk())
        expect(f"requires {n} -> 422", r, 422, "validation_failed")
    r = call("POST", "/releases", dict(base, requires=rq(("libz", None, None)), ecosystem="heron", version="9.0"), tk["scanner"], nk())
    expect("release with requires by scanner -> 403 (token before body)", r, 403, "forbidden")
    r = call("POST", "/releases", dict(base, requires="x", day=0), tk["feed"], nk())
    expect("invalid requires at a stale day -> 422 (body before stale_time)", r, 422, "validation_failed")
    k = nk()
    b = dict(base, version="3.0.0", requires=rq(("libz", None, "2.0.0")))
    r1 = call("POST", "/releases", b, tk["feed"], k)
    check("release with requires 201", r1.status == 201, r1)
    if r1.status == 201:
        w.m.add_release(("wren", "app"), "3.0.0", 1, [("libz", None, "2.0.0")])
    r2 = call("POST", "/releases", b, tk["feed"], k)
    check("release with requires repeat -> same answer", (r2.status, r2.raw) == (r1.status, r1.raw), r2)
    r3 = call("POST", "/releases", dict(b, requires=rq(("libz", None, "3.0.0"))), tk["feed"], k)
    expect("same key, other requires -> idempotency_key_reuse", r3, 409, "idempotency_key_reuse")
    w.verify("requires: nothing else changed", deps=False)


def sec_via():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t1", 2, ALLW), ("d3", "t2", 1, ALLW)])
    W = lambda n: ("wren", n)  # noqa: E731
    C = lambda n: ("crane", n)  # noqa: E731
    w.release(W("libz"), "1.4.0", 0)
    w.release(W("libz"), "1.5.0", 0)
    w.release(W("api"), "1.0.0", 0, requires=[("libz", "1.0.0", "2.0.0"), ("mid", None, None)])
    w.release(W("worker"), "1.0.0", 0, requires=[("libz", "9.0.0", None)])          # does not hold: edge still counts
    w.release(W("mid"), "1.0.0", 0, requires=[("libz", None, None), ("absent", None, None)])
    w.release(W("cyc-a"), "1.0.0", 0, requires=[("cyc-b", None, None)])
    w.release(W("cyc-b"), "1.0.0", 0, requires=[("cyc-a", None, None), ("libz", None, None)])
    w.release(W("top"), "1.0.0", 0, requires=[("cyc-a", None, None)])
    w.release(C("libz"), "1.4", 0)
    w.release(C("api"), "1.0", 0, requires=[("libz", None, None)])
    w.advisory("WZ", W("libz"), [(None, "2.0.0")], 80, 1, 1)
    w.advisory("WB", W("cyc-b"), [(None, None)], 30, 1, 1)
    w.advisory("WM", W("mid"), [(None, None)], 30, 1, 1)
    w.advisory("CZ", C("libz"), [(None, None)], 60, 1, 1)
    w.scan("d1", {W("libz"): "1.4.0", W("api"): "1.0.0", W("worker"): "1.0.0+b", W("mid"): "1.0.0", C("libz"): "1.4", C("api"): "1.0"}, 2,
           name="scan: shared dep (api, mid, worker), diamond, other-text run version, same name in crane")
    w.scan("d2", {W("libz"): "1.4.0", W("cyc-a"): "1.0.0", W("cyc-b"): "1.0.0"}, 2, name="scan: cycle with nothing on top")
    w.scan("d3", {W("libz"): "1.5.0"}, 2, name="scan: lone package is its own top-level")
    ex = {(e["deployment_id"], e["advisory_id"]): e["via"] for e in w.m.exposures()}
    check("oracle via self-check", ex.get(("d1", "WZ")) == ["api", "worker"] and ex.get(("d1", "WM")) == ["api"]
          and ex.get(("d2", "WZ")) == [] and ex.get(("d3", "WZ")) == ["libz"] and ex.get(("d1", "CZ")) == ["api"], ex)
    w.verify("via: shared deps, requirement not holding, cycles, ecosystems")
    w.scan("d2", {W("libz"): "1.4.0", W("cyc-a"): "1.0.0", W("cyc-b"): "1.0.0", W("top"): "1.0.0"}, 3, name="scan: a package on top of the cycle")
    w.verify("via: top-level above a cycle reaches the cycle and below")
    w.scan("d1", {W("libz"): "1.4.0", W("worker"): "1.0.0"}, 4)
    w.verify("via after a rescan drops api and mid")
    for d in ("d1", "d2", "d3"):
        r = call("GET", f"/exposures?deployment_id={d}", token=w.tok["t1"] if d != "d3" else w.tok["t2"])
        check(f"team view of {d} carries via", r.status == 200 and r.json == {"exposures": w.m.exposures(dep=d), "has_more": False}, r)


def spec_example(slots):
    w = World([("d1", "t1", 3, ALLW)])
    for v in ("1.0.0", "1.1.0", "2.0.0"):
        w.release("libz", v, 0)
    for p in ("api", "worker"):
        w.release(p, "1.0.0", 0, requires=[("libz", None, "1.1.0")])
    w.release("api", "2.0.0", 0, requires=[("libz", "1.1.0", None)])
    w.release("worker", "2.0.0", 0, requires=[("libz", "1.1.0", "2.0.0")])
    w.scan("d1", {"libz": "1.0.0", "api": "1.0.0", "worker": "1.0.0"}, 0)
    w.advisory("A1", "libz", [(None, "1.1.0")], 95, 10, 0)
    ups = w.plan(1, slots)
    return w, ups


def sec_rules34():
    w, ups = spec_example(3)
    check("spec example, 3 slots: plan moves api, worker to 2.0.0 and libz to 1.1.0",
          ups is not None and sorted((u["package"], u["version"]) for u in ups) == [("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")], ups)
    w.verify("spec example after carrying out: exposure closed")
    w, ups = spec_example(2)
    check("spec example, 2 slots: no set fits, plan has no upgrade breaking a requirement", ups is not None, ups)
    w, ups = spec_example(1000)
    for seed in range(int(os.environ.get("SMALL_SEEDS", "40"))):
        run_small(seed)
    print(f"     small worlds: rule-4 search exhaustive except {getattr(Model, 'nonexhaustive', 0)} cases")


def gen_small(seed):
    rnd = random.Random(seed)
    ecos = rnd.sample(vers.ECOS, 2)
    pkgs = [(e, f"{e[0]}{i}") for e in ecos for i in range(rnd.randint(3, 5))]
    vs = {p: gen_versions(rnd, p[0], rnd.randint(2, 4)) for p in pkgs}
    deps = [(f"d{i}", f"t{i % 2}", rnd.randint(1, 5), sorted(rnd.sample(range(7), rnd.randint(1, 7)))) for i in range(6)]
    return rnd, ecos, pkgs, vs, deps


def rand_req(rnd, p, pkgs, vs):
    same = [q for q in pkgs if q[0] == p[0] and q != p]
    out = []
    for q in rnd.sample(same, min(len(same), rnd.choice([0, 0, 1, 1, 2]))):
        L = vs[q]
        a = rnd.randrange(len(L) + 1)
        b = rnd.randrange(a + 1, len(L) + 2)
        out.append((q[1], None if a == 0 or rnd.random() < 0.2 else L[a - 1], None if b > len(L) else L[b - 1]))
    return out


def coupled_req(p, v, pkgs, vs):
    """lockstep chain inside an ecosystem: package i at version index j requires package i+1 in [L[j], L[j+1])"""
    same = [q for q in pkgs if q[0] == p[0]]
    i = same.index(p)
    if i + 1 >= len(same):
        return []
    q = same[i + 1]
    L = vs[q]
    j = min(vs[p].index(v), len(L) - 1)
    return [(q[1], None if j == 0 else L[j], L[j + 1] if j + 1 < len(L) else None)]


def run_small(seed, days=14):
    rnd, ecos, pkgs, vs, deps = gen_small(seed)
    coupled = seed % 2 == 1
    w = World(deps)
    m = w.m
    rel_day = {}
    for p in pkgs:
        for j, v in enumerate(vs[p]):
            rel_day.setdefault(0 if j < 2 else rnd.randint(1, days - 1), []).append((p, v))
    snaps = {}
    for d in range(days):
        if d > 2 and rnd.random() < 0.15:
            continue  # an idle day
        for p, v in rel_day.get(d, []):
            w.release(p, v, d, requires=coupled_req(p, v, pkgs, vs) if coupled else rand_req(rnd, p, pkgs, vs), name=f"s{seed} release")
        if d == 0:
            for dep, *_ in deps:
                have = [p for p in pkgs if m.rel.get(p)]
                run = rnd.sample(have, min(len(have), rnd.randint(2, 5)))
                w.scan(dep, {p: rnd.choice([m.rel[p][k] for k in sorted(m.rel[p])]) for p in run}, 0, name=f"s{seed} scan")
        if rnd.random() < 0.6:
            p = rnd.choice(pkgs)
            L = vs[p]
            b = rnd.randrange(1, len(L) + 1)
            aid = f"A{d}"
            w.advisory(aid, p, [(None, None if b == len(L) else L[b])], rnd.choice([20, 50, 75, 95]), rnd.randint(0, 1000), d, name=f"s{seed} advisory")
            if rnd.random() < 0.3:
                w.exploit(aid, d, name=f"s{seed} exploited")
        if rnd.random() < 0.2:
            w.change(rnd.choice(deps)[0], d, crit=rnd.randint(1, 5), name=f"s{seed} change")
        if rnd.random() < 0.2:
            f = d + rnd.randint(0, 2)
            w.freeze(rnd.choice(deps)[0], f, f + rnd.randint(0, 2), d, name=f"s{seed} freeze")
        if rnd.random() < 0.15:
            have = [q for q in pkgs if m.rel.get(q)]
            p = rnd.choice(have) if have else None
            k = rnd.choice(sorted(m.rel[p])) if p else None
            if p and k not in m.yank.get(p, set()):
                w.yank(p, m.rel[p][k], d, name=f"s{seed} yank")
        if d > 0 and rnd.random() < 0.3:
            dep = rnd.choice(deps)[0]
            pk = {q: t for q, (k, t) in m.deps[dep]["pk"].items()}
            if pk:
                q = rnd.choice(sorted(pk))
                pk[q] = m.rel[q][rnd.choice(sorted(m.rel[q]))]
                w.scan(dep, pk, d, name=f"s{seed} self-deploy")
        w.plan(d, rnd.choice([0, 1, 2, 3, 5, 1000]), name=f"s{seed} plan d{d} 201")
        snaps[d] = m.copy()
    verify_history(w, snaps, w.m.day, tag=f"s{seed}")


def verify_history(w, snaps, hi, lo=0, tag=""):
    """every day lo..hi against the replay oracle (each day as it is known now); snaps is ignored in stage 4"""
    for d in range(lo, hi + 1):
        r = w.m.replay(upto=d)
        verify_asof(w, d, r.exposures(day=d), r.summary(day=d), {dep: r.dep_json(dep) for dep in r.deps}, tag=tag)


def verify_asof(w, d, exps, summ, depj, tag=""):
    got, r = w.all_exposures(as_of=d, limit=3)
    check(f"{tag} as_of={d}: exposures (paged by 3) equal replay oracle ({len(exps)})", got == exps, (r, [x for x in (got or []) if x not in exps][:2], [x for x in exps if x not in (got or [])][:2]))
    r = call("GET", f"/summary?as_of={d}", token=w.tok["ops"])
    check(f"{tag} as_of={d}: summary equals replay oracle", r.status == 200 and r.json == summ, (r, summ))
    bad = []
    for dep, j in depj.items():
        r = call("GET", f"/deployments/{quote(dep, safe='')}?as_of={d}", token=w.tok["ops"])
        if r.status != 200 or nd(r.json) != {"deployment": j}:
            bad.append((dep, r, j))
    check(f"{tag} as_of={d}: deployment records equal replay oracle", not bad, bad[:2])
    t = w.m.deps[next(iter(depj))]["team"]
    got, r = w.all_exposures(tok=w.tok[t], as_of=d)
    want = [x for x in exps if w.m.deps[x["deployment_id"]]["team"] == t]
    check(f"{tag} as_of={d}: team view equals replay oracle", got == want, r)


def sec_asof():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 2, [1])])
    tk = w.tok
    snaps = {}
    w.release("libz", "1.0.0", 0)
    w.release("libz", "2.0.0", 0)
    snaps[0] = w.m.copy()
    w.scan("d1", {"libz": "1.0.0"}, 1)
    snaps[1] = w.m.copy()
    w.advisory("A", "libz", [(None, "2.0.0")], 95, 1, 3)
    w.change("d1", 3, crit=5, win=[2, 4])
    snaps[3] = w.m.copy()
    w.exploit("A", 6)
    snaps[6] = w.m.copy()
    w.release("libz", "3.0.0", 20)
    snaps[20] = w.m.copy()
    verify_history(w, snaps, 20, tag="asof")
    s3 = snaps[3].dep_json("d1")
    r = call("GET", "/summary?as_of=10", token=tk["ops"])
    check("as_of=10 (after exploit day 6, before fix_by overdue at 11): exploited_open 1, overdue 0",
          r.status == 200 and r.json.get("exploited_open") == 1 and r.json.get("overdue") == 0 and r.json.get("day") == 10, r)
    r = call("GET", "/summary?as_of=11", token=tk["ops"])
    check("as_of=11: overdue 1, risk crit5 x 95 x 10 x 5", r.status == 200 and r.json == {"day": 11, "open_exposures": 1, "overdue": 1, "exploited_open": 1, "risk": 5 * 95 * 10 * 5}, r)
    r = call("GET", "/exposures?as_of=5", token=tk["ops"])
    check("as_of=5: exposure not yet exploited (exploited_day 6)", r.status == 200 and r.json["exposures"] and r.json["exposures"][0]["exploited"] is False, r)
    for q in ["-1", "21", "1.0", "1e1", "", "abc", "%201", "0x1", "true", "99999999999999999999", "1&as_of=2", "+1"]:
        for path in ("/exposures", "/summary", "/deployments/d1"):
            r = call("GET", f"{path}?as_of={q}", token=tk["ops"])
            if q == "1&as_of=2":
                no5xx(f"GET {path}?as_of={q} (repeated) not 5xx", r)
            elif q == "+1":
                check(f"GET {path}?as_of=+1 -> 200 or 422", r.status in (200, 422), r)
            else:
                expect(f"GET {path}?as_of={q!r} -> 422", r, 422, "validation_failed")
    r = call("GET", "/exposures?as_of=0&limit=0", token=tk["ops"])
    expect("limit invalid with as_of valid -> 422", r, 422, "validation_failed")
    r = call("GET", "/exposures?as_of=999&after=x", token=tk["ops"])
    expect("after invalid and as_of invalid -> 422", r, 422, "validation_failed")
    r = call("GET", "/deployments/nope?as_of=1", token=tk["ops"])
    expect("unknown deployment with as_of -> 404", r, 404, "not_found")
    r = call("GET", "/deployments/d2?as_of=1", token=tk["t1"])
    expect("other team's deployment with as_of -> 404", r, 404, "not_found")
    r = call("GET", "/summary?as_of=1", token=tk["t1"])
    expect("team reads summary with as_of -> 403", r, 403, "forbidden")
    r = call("GET", "/exposures?as_of=1")
    expect("as_of without token -> 401", r, 401)
    r = call("GET", "/deployments/d1?as_of=3", token=tk["t1"])
    check("team reads own deployment as_of=3 (criticality 5, windows [2,4])", r.status == 200 and nd(r.json) == {"deployment": s3}, (r, s3))
    r = call("GET", "/deployments/d1?as_of=0", token=tk["ops"])
    check("deployment as_of=0: no scan yet, last_scan_day null, criticality 3",
          r.status == 200 and r.json["deployment"]["last_scan_day"] is None and r.json["deployment"]["packages"] == [] and r.json["deployment"]["criticality"] == 3, r)
    # persistence of history through the service's own export/import
    before = [(call("GET", f"/exposures?as_of={d}", token=tk["ops"]).raw, call("GET", f"/summary?as_of={d}", token=tk["ops"]).raw,
               call("GET", f"/deployments/d1?as_of={d}", token=tk["ops"]).raw) for d in range(0, 21)]
    ex = call("GET", "/_test/export")
    r = call("POST", "/_test/import", raw=ex.raw)
    expect("own export re-imported -> 204", r, 204)
    after = [(call("GET", f"/exposures?as_of={d}", token=tk["ops"]).raw, call("GET", f"/summary?as_of={d}", token=tk["ops"]).raw,
              call("GET", f"/deployments/d1?as_of={d}", token=tk["ops"]).raw) for d in range(0, 21)]
    check("as_of answers for days 0..20 identical after own export/import", before == after,
          [d for d in range(21) if before[d] != after[d]][:5])


def sec_asof_world():
    for seed in range(100, 100 + int(os.environ.get("ASOF_SEEDS", "6"))):
        run_small(seed, days=24)


# ----------------------------------------------------------------- import of a stage-2 export
def sec_import_s2():
    s2 = os.environ.get("S2_URL")
    if not s2:
        warn("import_s2 skipped: set S2_URL to a running stage-2 service")
        return
    u2 = urlparse(s2)

    def c2(method, path, body=None, token=None, key=None, raw=None):
        c = http.client.HTTPConnection(u2.hostname, u2.port, timeout=30)
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = "Bearer " + token
        if key:
            h["Idempotency-Key"] = key
        c.request(method, path, body=raw if raw is not None else (None if body is None else json.dumps(body)), headers=h)
        r = c.getresponse()
        d = r.read()
        c.close()
        return r.status, d
    deps = [("d1", "t1", 3, ALLW), ("d2", "t2", 2, [1, 4])]
    tok = {"feed": "s2feed", "scanner": "s2scan", "ops": "s2ops", "t1": "s2t1", "t2": "s2t2"}
    reset = {"teams": [{"team_id": "t1", "token": "s2t1"}, {"team_id": "t2", "token": "s2t2"}],
             "deployments": [{"deployment_id": d, "team_id": t, "criticality": c, "windows": w} for d, t, c, w in deps],
             "feed_token": "s2feed", "scanner_token": "s2scan", "ops_token": "s2ops"}
    st, _ = c2("POST", "/_test/reset", reset)
    check("stage-2 service reset", st == 204, st)
    m = Model(deps)
    log = []

    def do(method, path, body, who, apply=None):
        k = nk()
        st, raw = c2(method, path, body, tok[who], k)
        log.append((method, path, body, who, k, st, raw))
        if st in (200, 201) and apply:
            apply()
        return st, raw
    H, Cr = ("heron", "libz"), ("crane", "libz")
    for v in ["1.0", "2.0", "2.1"]:
        do("POST", "/releases", {"ecosystem": "heron", "package": "libz", "version": v, "day": 1}, "feed", lambda v=v: m.add_release(H, v, 1))
    do("POST", "/releases", {"ecosystem": "crane", "package": "libz", "version": "1.0-1", "day": 1}, "feed", lambda: m.add_release(Cr, "1.0-1", 1))
    do("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 1}, "feed", lambda: m.add_release("libz", "1.0.0", 1))
    do("POST", "/deployments/d1/scans", {"day": 2, "packages": [{"ecosystem": "heron", "package": "libz", "version": "1.0.0"},
                                                               {"ecosystem": "crane", "package": "libz", "version": "1.0-1"}]}, "scanner",
       lambda: m.scan("d1", {H: "1.0.0", Cr: "1.0-1"}, 2))
    do("POST", "/deployments/d2/scans", {"day": 2, "packages": [{"package": "libz", "version": "1.0.0"}]}, "scanner", lambda: m.scan("d2", {"libz": "1.0.0"}, 2))
    do("POST", "/advisories", {"advisory_id": "H1", "ecosystem": "heron", "package": "libz", "ranges": [{"introduced": None, "fixed": "2.0"}],
                               "severity": 92, "likelihood": 5, "day": 3}, "feed", lambda: m.add_adv("H1", H, [(None, "2.0")], 92, 5, 3))
    do("POST", "/advisories", {"advisory_id": "C1", "ecosystem": "crane", "package": "libz", "ranges": [{"introduced": None, "fixed": None}],
                               "severity": 40, "likelihood": 5, "day": 3}, "feed", lambda: m.add_adv("C1", Cr, [(None, None)], 40, 5, 3))
    do("POST", "/advisories", {"advisory_id": "P1", "package": "libz", "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                               "severity": 75, "likelihood": 5, "day": 3}, "feed", lambda: m.add_adv("P1", "libz", [(None, "2.0.0")], 75, 5, 3))
    do("POST", "/advisories/C1/exploited", {"day": 4}, "feed", lambda: m.exploit("C1", 4))
    do("POST", "/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 4}, "feed", lambda: m.do_yank(H, "2.0", 4))
    do("POST", "/freezes", {"deployment_id": "d2", "from": 5, "until": 6, "day": 4}, "ops", lambda: m.freeze("d2", 5, 6, 4))
    st, raw = do("POST", "/plans", {"day": 7, "slots": 2}, "ops", lambda: m.note_day(7))
    if st == 201:
        ups = json.loads(raw)["plan"]["upgrades"]
        check("stage-2 service plan valid (oracle)", not m.plan_errors(7, 2, ups), m.plan_errors(7, 2, ups))
        by = m.carry_out(7, ups)
        for dep in sorted(by):
            do("POST", f"/deployments/{dep}/scans", {"day": 7, "packages": [{"ecosystem": p[0], "package": p[1], "version": t} for p, (k, t) in m.deps[dep]["pk"].items()]}, "scanner")
    do("POST", "/yanks", {"ecosystem": "heron", "package": "libz", "version": "9.9", "day": 8}, "feed")  # refusal
    do("POST", "/releases", {"package": "libz", "version": "1.0.0", "day": 9}, "feed")  # already_released: day stays 7
    st, exp2 = c2("GET", "/_test/export")
    check("stage-2 export 200", st == 200, st)
    r = call("POST", "/_test/import", raw=exp2)
    expect("stage-3 imports a stage-2 export -> 204", r, 204)
    w = World.__new__(World)
    w.tok = dict(tok)
    w.m = m
    w.reset_body = None
    w.verify("after stage-2 import: state equal oracle (ecosystems kept, via present)")
    bad, notexact = [], 0
    for method, path, body, who, k, st, raw in log:
        r = call(method, path, body, tok[who], k)
        if r.status != st or r.json != json.loads(raw or b"null"):
            bad.append((path, body, st, raw[:100], r.status, r.raw[:100]))
        elif r.raw != raw:
            notexact += 1
    check(f"after stage-2 import: all {len(log)} completed responses repeat (stage-2 shapes, no requires/via)", not bad, bad[:3])
    if notexact:
        warn(f"{notexact} repeated responses equal as JSON but not byte for byte")
    hi = m.day
    for d in [0, hi - 1]:
        for path in ("/exposures", "/summary", "/deployments/d1"):
            r = call("GET", f"{path}?as_of={d}", token=tok["ops"])
            expect(f"after stage-2 import: {path}?as_of={d} (< highest day {hi} in the document) -> 422", r, 422, "validation_failed")
    verify_asof(w, hi, m.exposures(day=hi), m.summary(day=hi), {d: m.dep_json(d) for d in ("d1", "d2")}, tag="after stage-2 import")
    w.release(("heron", "app"), "1.0", hi + 1, requires=[("libz", "2.1", None)], name="after stage-2 import: new release with requires")
    w.release(("heron", "libz"), "2.1.0", hi + 1, want=409, code="already_released", name="after stage-2 import: imported heron release keeps its order")
    w.scan("d1", {("heron", "libz"): "1.0", ("heron", "app"): "1.0", Cr: "1.0-1"}, hi + 2, name="after stage-2 import: scan with a requiring package")
    w.verify("after stage-2 import: via from new requirement")
    snap = w.m.copy()
    w.plan(hi + 3, 5)
    verify_asof(w, hi + 2, snap.exposures(day=hi + 2), snap.summary(day=hi + 2), {d: snap.dep_json(d) for d in ("d1", "d2")}, tag="after stage-2 import (later day)")


# ----------------------------------------------------------------- adversarial dependency graphs
def chain_world(eco, n_pk, per, label, cycle=False, slots_seq=(1000, 40, 1, 300)):
    """packages c00..cNN in lockstep: c_i at index j requires c_{i+1} in [v_j, v_{j+1}) (and more, up to 10);
    the advisory sits on the last package; closing needs the whole chain moved together."""
    rnd = random.Random(7)
    teams = [f"team-{i:02d}" for i in range(20)]
    deps = [(f"dep-{i:03d}", teams[i % 20], rnd.randint(1, 5), ALLW) for i in range(300)]
    w = World(deps, teams=teams)
    pk = [(eco, f"c{i:02d}") for i in range(n_pk)]

    def vt(j):
        return {"plain": f"1.{j}.0", "wren": f"1.{j}.0", "heron": f"1.{j}", "crane": f"1.{j}-1"}[eco]
    timing = {}
    items = []
    for i, p in enumerate(pk):
        for j in range(per):
            req = []
            nxt = [(i + 1) % n_pk] if (cycle or i + 1 < n_pk) else []
            nxt += [x for x in range(i + 2, min(n_pk, i + 11)) if len(nxt) < 10]
            for x in nxt[:10]:
                req.append((pk[x][1], vt(j), vt(j + 1) if j + 1 < per else None))
            items.append((p, vt(j), req))
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda it: call("POST", "/releases", {"ecosystem": eco, "package": it[0][1], "version": it[1], "day": 0,
                                                                "requires": rq(*it[2])}, w.tok["feed"], nk()), items))
    for (p, v, req), r in zip(items, rs):
        timing.setdefault("release", []).append(r.el)
        if r.status != 201:
            check(f"{label} release", False, r)
        w.m.add_release(p, v, 0, req)
    starts = {dep: rnd.randrange(per // 3) for dep, *_ in deps}
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda dep: call("POST", f"/deployments/{dep}/scans", {"day": 1, "packages": [{"ecosystem": eco, "package": p[1], "version": vt(starts[dep])} for p in pk]},
                                          w.tok["scanner"], nk()), sorted(starts)))
    for dep, r in zip(sorted(starts), rs):
        timing.setdefault("scan", []).append(r.el)
        w.m.scan(dep, {p: vt(starts[dep]) for p in pk}, 1)
    for a in range(600):
        p = pk[-1] if a % 3 else pk[rnd.randrange(n_pk)]
        cuts = sorted(rnd.sample(range(per), 20))
        rng = [(vt(cuts[2 * j]) if j else None, vt(cuts[2 * j + 1])) for j in range(10)]
        sev = rnd.randint(0, 100)
        r = call("POST", "/advisories", {"advisory_id": f"ADV-{a:03d}", "ecosystem": eco, "package": p[1],
                                         "ranges": [{"introduced": x, "fixed": y} for x, y in rng], "severity": sev, "likelihood": 5, "day": 2},
                 w.tok["feed"], nk())
        timing.setdefault("advisory", []).append(r.el)
        if r.status != 201:
            check(f"{label} advisory", False, r)
        w.m.add_adv(f"ADV-{a:03d}", p, rng, sev, 5, 2)
    print(f"     {label}: {len(w.m.exp)} open exposures", flush=True)
    got, r = w.all_exposures(limit=500)
    check(f"{label}: exposures with via equal oracle ({len(w.m.exp)})", got == w.m.exposures(), (len(got or []), [x for x in (got or [])[:1]], w.m.exposures()[:1]))
    Model.SET_LIMIT = 2000
    for d, slots in zip(range(3, 3 + len(slots_seq)), slots_seq):
        with ThreadPoolExecutor(50) as ex:
            fut = ex.submit(lambda: call("POST", "/plans", {"day": d, "slots": slots}, w.tok["ops"], nk()))
            time.sleep(0.02)
            reads = list(ex.map(lambda i: call("GET", ["/exposures?limit=500", "/summary", f"/exposures?limit=500&as_of={1 + i % 2}",
                                                       f"/deployments/dep-{i:03d}?as_of=1"][i % 4], token=w.tok["ops"]), range(49)))
            r = fut.result()
        timing.setdefault("read during plan", []).extend(x.el for x in reads)
        timing.setdefault("plan", []).append(r.el)
        if r.status != 201:
            check(f"{label} d{d} plan 201", False, r)
            continue
        w.m.note_day(d)
        ups = r.json["plan"]["upgrades"]
        t0 = time.time()
        errs = w.m.plan_errors(d, slots, ups)
        check(f"{label} d{d} slots={slots}: plan follows rules 3 and 4 ({len(ups)} upgrades; checked in {time.time() - t0:.0f}s)", not errs, errs[:2])
        by = w.m.carry_out(d, ups if not errs else [])
        with ThreadPoolExecutor(16) as ex:
            rs = list(ex.map(lambda dep: call("POST", f"/deployments/{dep}/scans", {"day": d, "packages": [{"ecosystem": p[0], "package": p[1], "version": t} for p, (k, t) in w.m.deps[dep]["pk"].items()]},
                                              w.tok["scanner"], nk()), sorted(by)))
        timing.setdefault("scan", []).extend(x.el for x in rs)
    Model.SET_LIMIT = 20000
    got, r = w.all_exposures(limit=500)
    check(f"{label}: exposures with via equal oracle after plans ({len(w.m.exp)})", got == w.m.exposures(), (len(got or []),))
    timing_report(label, timing)
    slow = {k: max(v) for k, v in timing.items() if max(v) > 1.0}
    check(f"{label}: every request within 1 s", not slow, slow)


def sec_graphs():
    chain_world("heron", 30, 100, "chain-heron-30x100")
    chain_world("plain", 30, 100, "chain-plain-30x100")
    chain_world("wren", 30, 100, "cycle-wren-30x100", cycle=True)
    chain_world("crane", 10, 300, "chain-crane-10x300")


def trap_world(k, B, label, secret=None, slots_seq=None):
    """rule 4 attack: one closing set exists, deep in a search tree.
    t00..t{k-1} run at 1.0.0; t_j 2.0.i requires t_{j+1} in [2.0.(2i mod B), +2) (two choices per level);
    at the leaf only 2.0.<secret> is usable: odd leaves are yanked, other even leaves require ghost >= 9.0.0 (never released).
    r00 runs 1.0.0 requiring t00 < 2.0.0; r00 2.0.i requires t00 in [2.0.i, 2.0.(i+1)), so it must move with t00.
    The advisory on t00 is closed only by moving all k+1 packages together (k+1 slots when every deployment shares the path)."""
    rnd = random.Random(k * 1000 + B)
    s = secret if secret is not None else 2 * rnd.randrange(B // 2)
    teams = [f"team-{i:02d}" for i in range(20)]
    deps = [(f"dep-{i:03d}", teams[i % 20], rnd.randint(1, 5), ALLW) for i in range(300)]
    w = World(deps, teams=teams)
    t = [("plain", f"t{j:02d}") for j in range(k)]
    R, G = ("plain", "r00"), ("plain", "ghost")
    v = lambda i: f"2.0.{i}"  # noqa: E731
    items = [(G, "1.0.0", []), (R, "1.0.0", [("t00", None, "2.0.0")])]
    for j, p in enumerate(t):
        items.append((p, "1.0.0", []))
        for i in range(B):
            if j + 1 < k:
                a = (2 * i) % B
                req = [(t[j + 1][1], v(a), v(a + 2) if a + 2 < B else None)]
            elif i == s or i % 2:
                req = []
            else:
                req = [("ghost", "9.0.0", None)]
            items.append((p, v(i), req))
    for i in range(B):
        items.append((R, v(i), [("t00", v(i), v(i + 1) if i + 1 < B else None)]))
    rnd.shuffle(items)
    timing = {}
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda it: call("POST", "/releases", {"package": it[0][1], "version": it[1], "day": 0, "requires": rq(*it[2])},
                                         w.tok["feed"], nk()), items))
    for (p, ver, req), r in zip(items, rs):
        timing.setdefault("release", []).append(r.el)
        if r.status != 201:
            check(f"{label} release", False, r)
        w.m.add_release(p, ver, 0, req)
    for i in range(1, B, 2):
        if i != s:
            r = call("POST", "/yanks", {"package": t[-1][1], "version": v(i), "day": 0}, w.tok["feed"], nk())
            timing.setdefault("yank", []).append(r.el)
            if r.status != 200:
                check(f"{label} yank", False, r)
            w.m.do_yank(t[-1], v(i), 0)
    pk = {p: "1.0.0" for p in t + [R, G]}
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda dep: call("POST", f"/deployments/{dep}/scans", {"day": 1, "packages": [{"package": p[1], "version": "1.0.0"} for p in pk]},
                                          w.tok["scanner"], nk()), [d[0] for d in deps]))
    for (dep, *_), r in zip(deps, rs):
        timing.setdefault("scan", []).append(r.el)
        w.m.scan(dep, pk, 1)
    w.advisory("TRAP", t[0], [(None, "2.0.0")], 90, 9, 2, name=f"{label} advisory")
    # the forced set: t_{k-1}=s, t_{j}=i with s's ancestors; r00 = t00's index
    idx = [None] * k
    idx[k - 1] = s
    for j in range(k - 2, -1, -1):
        c = [i for i in range(B) if (2 * i) % B in (idx[j + 1] - idx[j + 1] % 2,)]
        idx[j] = c[0]
    want_set = {t[j]: K("plain", v(idx[j])) for j in range(k)}
    want_set[R] = K("plain", v(idx[0]))
    ok_known = not w.m.req_violations("dep-000", want_set)
    check(f"{label}: oracle self-check, the constructed set (t00 at 2.0.{idx[0]} ... leaf 2.0.{s}, r00) satisfies rule 3", ok_known)
    seq = slots_seq or [(3, k), (4, k + 1)]
    for d, slots in seq:
        r = call("POST", "/plans", {"day": d, "slots": slots}, w.tok["ops"], nk())
        timing.setdefault("plan", []).append(r.el)
        if not check(f"{label} d{d} slots={slots} plan 201 within 1 s ({r.el * 1000:.0f} ms)", r.status == 201 and r.el < 1.0, r):
            continue
        w.m.note_day(d)
        ups = r.json["plan"]["upgrades"]
        by = {}
        for u in ups:
            by.setdefault(u["deployment_id"], {})[(u["ecosystem"], u["package"])] = K(u["ecosystem"], u["version"])
        keys = [((u["ecosystem"], u["package"]), K(u["ecosystem"], u["version"])) for u in ups]
        used = Model.slots_used(keys)
        bad3 = [dep for dep, ex_ in by.items() if w.m.req_violations(dep, ex_)]
        check(f"{label} d{d} slots={slots}: rule 3 holds on every deployment ({len(ups)} upgrades, {used} slots)", not bad3, bad3[:3])
        if slots >= k + 1:
            closed = sum(1 for dep, *_ in deps if t[0] in by.get(dep, {}))
            # rule 4: while slots remain, the known set (k+1 slots, shared groups cost nothing extra) must be added
            open_left = [dep for dep, *_ in deps if t[0] not in by.get(dep, {})]
            used_sets = [want_set] + [dict(x) for x in {tuple(sorted(x.items())) for x in by.values() if t[0] in x}]
            free_ok = [dep for dep in open_left if any(w.m._set_ok(dep, by.get(dep, {}), st, slots, keys) for st in used_sets)]
            check(f"{label} d{d} slots={slots}: rule 4, a closing set exists, so the exposure on t00 must be closed "
                  f"({closed}/300 closed, used {used} of {slots} slots)", not free_ok, (len(free_ok), free_ok[:3]))
        else:
            check(f"{label} d{d} slots={slots}: fewer slots than the only closing set needs, nothing closes t00",
                  not any(t[0] in x for x in by.values()), (used, len(ups)))
        if slots >= k + 1:
            w.m.carry_out(d, ups)
    timing_report(label, timing)
    slow = {kk: max(x) for kk, x in timing.items() if max(x) > 1.0}
    check(f"{label}: every request within 1 s", not slow, slow)


def sec_traps():
    trap_world(6, 16, "trap-6x16")
    trap_world(12, 64, "trap-12x64")
    trap_world(20, 64, "trap-20x64", secret=62)
    trap_world(28, 64, "trap-28x64")
    trap_world(28, 100, "trap-28x100", secret=0, slots_seq=[(3, 28), (4, 1000)])


# ======================================================================================
# Stage 4: amendments, withdrawals, exploits found late, exposures over time, late scans,
# reading what was known, accepted risk, failed upgrades, stage-3 import
# ======================================================================================

def verify_known(w, D, K, tag=""):
    """GET /exposures and /summary with as_of=D&known=K against a replay of what was accepted before the cut"""
    r_ = w.m.replay(upto=D, known=K)
    exps, summ = r_.exposures(day=D), r_.summary(day=D)
    out, after, r = [], None, None
    for _ in range(10000):
        q = f"/exposures?limit=7&as_of={D}&known={K}" + (f"&after={quote(after, safe='')}" if after else "")
        r = call("GET", q, token=w.tok["ops"])
        if r.status != 200:
            out = None
            break
        out += r.json["exposures"]
        if not r.json["has_more"]:
            break
        after = out[-1]["deployment_id"] + "/" + out[-1]["advisory_id"]
    check(f"{tag} as_of={D} known={K}: exposures equal replay of what was known ({len(exps)})", out == exps,
          (r, [x for x in (out or []) if x not in exps][:2], [x for x in exps if x not in (out or [])][:2]))
    r = call("GET", f"/summary?as_of={D}&known={K}", token=w.tok["ops"])
    check(f"{tag} as_of={D} known={K}: summary equals replay of what was known", r.status == 200 and r.json == summ, (r, summ))
    t = sorted({x[1] for x in w.m.init})[0]
    got = []
    r = call("GET", f"/exposures?limit=500&as_of={D}&known={K}", token=w.tok[t])
    want = [x for x in exps if w.m.deps[x["deployment_id"]]["team"] == t]
    check(f"{tag} as_of={D} known={K}: team view", r.status == 200 and r.json["exposures"] == want[:500], (r, want[:2]))


def sec_amend():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 2, ALLW)])
    for v in ("1.0.0", "1.2.0", "1.3.0", "2.0.0"):
        w.release("libz", v, 0)
    w.release(("heron", "libh"), "1.0", 0)
    w.release(("heron", "libh"), "2.0", 0)
    w.scan("d1", {"libz": "1.2.0", ("heron", "libh"): "1.0"}, 1)
    w.scan("d2", {"libz": "1.0.0"}, 1)
    w.advisory("A1", "libz", [("1.0.0", "1.2.0")], 50, 100, 2)   # d2 exposed, d1 not
    w.advisory("H1", ("heron", "libh"), [(None, "2.0")], 30, 100, 2)
    feed, ops = w.tok["feed"], w.tok["ops"]
    # auth and path
    for tok, st, nm in [(None, 401, "no token"), ("junk", 401, "unknown token"), (ops, 403, "ops"), (w.tok["scanner"], 403, "scanner"),
                        (w.tok["t1"], 403, "team")]:
        r = call("POST", "/advisories/A1/amendments", {"day": 3, "severity": 60}, tok, nk())
        expect(f"amendment: {nm} -> {st}", r, st, {401: "unauthenticated", 403: "forbidden"}[st])
        r = call("POST", "/advisories/A1/withdrawal", {"day": 3}, tok, nk())
        expect(f"withdrawal: {nm} -> {st}", r, st, {401: "unauthenticated", 403: "forbidden"}[st])
    r = call("POST", "/advisories/NOPE/amendments", {"day": 3, "severity": 60}, feed, nk())
    expect("amendment of unknown advisory -> 404", r, 404, "not_found")
    r = call("POST", "/advisories/NOPE/amendments", {"bad": 1}, feed, nk())
    expect("amendment of unknown advisory with a bad body -> 404 (path ids before the body)", r, 404, "not_found")
    r = call("POST", "/advisories/NOPE/withdrawal", {"day": 3}, feed, nk())
    expect("withdrawal of unknown advisory -> 404", r, 404, "not_found")
    r = call("POST", "/advisories/A1/amendments", {"day": 3, "severity": 60}, ops, nk())
    expect("amendment: ops token -> 403 before the body", r, 403, "forbidden")
    # validation
    bad = [({"day": 3}, "neither ranges nor severity"), ({}, "empty body"), ({"severity": 60}, "no day"),
           ({"day": 3, "severity": 101}, "severity 101"), ({"day": 3, "severity": -1}, "severity -1"),
           ({"day": 3, "severity": 50.0}, "severity 50.0"), ({"day": 3, "severity": "50"}, "severity string"),
           ({"day": 3, "severity": True}, "severity true"), ({"day": 3, "severity": None}, "severity null"),
           ({"day": 3, "ranges": []}, "zero ranges"), ({"day": 3, "ranges": [{"introduced": None, "fixed": None}] * 11}, "11 ranges"),
           ({"day": 3, "ranges": [{"introduced": "1.0", "fixed": None}]}, "plain range with heron text"),
           ({"day": 3, "ranges": [{"introduced": "1.2.0", "fixed": "1.0.0"}]}, "reversed range"),
           ({"day": 3, "ranges": [{"introduced": "1.0.0", "fixed": "1.0.0"}]}, "empty range"),
           ({"day": 3, "ranges": [{"introduced": "1.0.0"}]}, "range without fixed"),
           ({"day": 3, "ranges": [{"introduced": "1.0.0", "fixed": None, "x": 1}]}, "extra field in range"),
           ({"day": 3, "ranges": None}, "ranges null"), ({"day": 3, "ranges": "1.0.0"}, "ranges string"),
           ({"day": 3, "severity": 60, "likelihood": 5}, "likelihood is not amendable"),
           ({"day": 3, "severity": 60, "package": "libz"}, "package is not amendable"),
           ({"day": 3, "severity": 60, "extra": 1}, "unknown field"), ({"day": -1, "severity": 60}, "day -1"),
           ({"day": "3", "severity": 60}, "day string"), ({"day": 1e9, "severity": 60}, "day float"), ([], "array body")]
    for b, nm in bad:
        r = call("POST", "/advisories/A1/amendments", b, feed, nk())
        expect(f"amendment: {nm} -> 422", r, 422, "validation_failed")
    for b, nm in [({}, "empty"), ({"day": 3, "x": 1}, "extra field"), ({"day": 3, "severity": 5}, "severity on a withdrawal"),
                  ({"day": "3"}, "day string"), ({"day": None}, "day null")]:
        r = call("POST", "/advisories/A1/withdrawal", b, feed, nk())
        expect(f"withdrawal: {nm} -> 422", r, 422, "validation_failed")
    r = call("POST", "/advisories/A1/amendments", {"day": 3, "severity": 60}, feed)
    expect("amendment without Idempotency-Key -> 422", r, 422, "validation_failed")
    r = call("POST", "/advisories/A1/withdrawal", {"day": 3}, feed)
    expect("withdrawal without Idempotency-Key -> 422", r, 422, "validation_failed")
    r = call("POST", "/advisories/A1/amendments", {"day": 3, "severity": 60}, feed, nk(), raw=b'{"day": 3, "severity": 60', ctype="application/json")
    expect("amendment: truncated JSON -> 422", r, 422, "validation_failed")
    w.verify("no change after refused amendments")
    check("advisory record carries amended_day and withdrawn_day null", call("GET", "/advisories/A1", token=ops).json == {"advisory": w.m.adv_json("A1")},
          call("GET", "/advisories/A1", token=ops))
    # effects: severity moves fix_by; ranges open/close exposures
    w.amend("A1", 4, sev=95, name="amend A1 severity 95 (fix_by 2+7=9)")
    w.verify("after severity amendment")
    w.amend("A1", 5, ranges=[("1.0.0", "1.3.0")], name="amend A1 ranges [1.0.0,1.3.0): d1 at 1.2.0 now exposed, opened day 5")
    w.verify("after ranges amendment")
    w.amend("H1", 5, ranges=[(None, "1.0")], sev=95, name="amend heron H1 ranges below 1.0, severity 95: d1 libh 1.0 closes")
    w.verify("after heron amendment")
    w.amend("H1", 6, ranges=[(None, "2.0")], name="amend H1 back: d1 libh 1.0 reopens on day 6 as a new exposure")
    w.verify("after reopen")
    k = nk()
    w.amend("A1", 7, sev=20, key=k, name="amend A1 severity 20 with a key")
    r = call("POST", "/advisories/A1/amendments", {"day": 7, "severity": 20}, feed, k)
    check("amendment retry -> same response", r.status == 200 and r.json == {"advisory": w.m.adv_json("A1")}, r)
    r = call("POST", "/advisories/A1/amendments", {"day": 7, "severity": 21}, feed, k)
    expect("amendment: same key, other body -> idempotency_key_reuse", r, 409, "idempotency_key_reuse")
    r = call("POST", "/advisories/A1/withdrawal", {"day": 7}, feed, k)
    expect("amendment key reused on the withdrawal path -> idempotency_key_reuse", r, 409, "idempotency_key_reuse")
    w.amend("A1", 6, sev=30, want=409, code="stale_time", name="amendment at a stale day -> 409 stale_time")
    w.withdraw("A1", 6, want=409, code="stale_time", name="withdrawal at a stale day -> 409 stale_time")
    for dd in range(0, w.m.day + 1):
        r_ = w.m.replay(upto=dd)
        verify_asof(w, dd, r_.exposures(day=dd), r_.summary(day=dd), {x: r_.dep_json(x) for x in r_.deps}, tag="amendments")
    # withdrawal
    kw = nk()
    w.withdraw("A1", 8, key=kw, name="withdraw A1: its exposures close")
    w.verify("after withdrawal")
    r = call("POST", "/advisories/A1/withdrawal", {"day": 8}, feed, kw)
    check("withdrawal retry -> same response", r.status == 200 and r.json == {"advisory": w.m.adv_json("A1")}, r)
    w.withdraw("A1", 9, want=409, code="withdrawn", name="withdraw a withdrawn advisory -> 409 withdrawn")
    w.amend("A1", 9, sev=40, want=409, code="withdrawn", name="amend a withdrawn advisory -> 409 withdrawn")
    w.exploit("A1", 9, want=409, code="withdrawn", name="flag a withdrawn advisory -> 409 withdrawn")
    w.amend("A1", 7, sev=40, want=409, code="stale_time", name="amend a withdrawn advisory at a stale day -> 409 stale_time (stale before state)")
    w.scan("d2", {"libz": "1.0.0"}, 9, name="rescan after withdrawal: no exposure to A1")
    w.verify("withdrawn advisory exposes nothing")
    w.advisory("A1", "libz", [(None, None)], 50, 1, 9, want=409, code="already_exists", name="withdrawn id still taken -> 409 already_exists")
    r = call("GET", "/advisories/A1", token=ops)
    check("withdrawn advisory record: withdrawn_day 8, amended_day 7, current ranges and severity", r.status == 200 and r.json == {"advisory": w.m.adv_json("A1")},
          (r, w.m.adv_json("A1")))
    for dd in range(0, 10):
        r_ = w.m.replay(upto=dd)
        verify_asof(w, dd, r_.exposures(day=dd), r_.summary(day=dd), {x: r_.dep_json(x) for x in r_.deps}, tag="withdrawal")
    w.verify("end", deps=True)


def sec_since():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t1", 1, ALLW)])
    feed = w.tok["feed"]
    w.release("libz", "1.0.0", 0)
    w.scan("d1", {"libz": "1.0.0"}, 0)
    w.advisory("A1", "libz", [(None, None)], 50, 10, 3)
    w.advisory("A2", "libz", [(None, None)], 80, 10, 3)
    w.advisory("A3", "libz", [(None, None)], 95, 10, 3)
    w.change("d1", 10, crit=4)
    for b, nm in [({"day": 10, "since": 11}, "since after the flag's day"), ({"day": 10, "since": -1}, "since -1"),
                  ({"day": 10, "since": "4"}, "since string"), ({"day": 10, "since": 4.0}, "since 4.0"),
                  ({"day": 10, "since": True}, "since true"), ({"day": 10, "since": None}, "since null"),
                  ({"since": 4}, "since without day"), ({"day": 10, "since": 4, "x": 1}, "extra field")]:
        r = call("POST", "/advisories/A1/exploited", b, feed, nk())
        expect(f"flag: {nm} -> 422", r, 422, "validation_failed")
    w.exploit("A1", 10, since=2, want=409, code="before_publication", name="flag since 2 < published 3 -> 409 before_publication")
    w.exploit("A1", 9, since=2, want=409, code="stale_time", name="flag at a stale day with since before publication -> 409 stale_time")
    r = call("POST", "/advisories/NOPE/exploited", {"day": 10, "since": 11}, feed, nk())
    expect("flag unknown advisory with bad since -> 404 (path first)", r, 404, "not_found")
    w.verify("no change after refused flags")
    k = nk()
    w.exploit("A1", 10, since=4, key=k, name="flag A1 on day 10 since 4: exploited_day 4")
    r = call("POST", "/advisories/A1/exploited", {"day": 10, "since": 4}, feed, k)
    check("flag retry -> same response", r.status == 200 and r.json == {"advisory": w.m.adv_json("A1")}, r)
    r = call("POST", "/advisories/A1/exploited", {"day": 10, "since": 5}, feed, k)
    expect("flag: same key other since -> idempotency_key_reuse", r, 409, "idempotency_key_reuse")
    w.exploit("A1", 10, since=5, want=409, code="already_exploited", name="flag A1 again -> 409 already_exploited")
    w.exploit("A2", 10, since=10, name="flag A2 since its own day (10)")
    w.exploit("A3", 10, since=3, name="flag A3 since its publication day (3)")
    w.verify("after flags with since")
    for dd in range(0, 11):
        r_ = w.m.replay(upto=dd)
        verify_asof(w, dd, r_.exposures(day=dd), r_.summary(day=dd), {x: r_.dep_json(x) for x in r_.deps}, tag="since (as known now)")
    for D in (3, 4, 6, 9):
        verify_known(w, D, 9, tag="since, known before the flag")
        verify_known(w, D, 10, tag="since, known after the flag")
    w.withdraw("A2", 11)
    r = call("POST", "/advisories/A2/exploited", {"day": 11}, feed, nk())
    check("flag of a flagged and withdrawn advisory -> 409 withdrawn or already_exploited (order not pinned)",
          r.status == 409 and ecode(r) in ("withdrawn", "already_exploited"), r)
    w.verify("end")


def sec_late():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 2, ALLW), ("d3", "t1", 5, ALLW)])
    scn, ops = w.tok["scanner"], w.tok["ops"]
    for v in ("1.0.0", "1.1.0", "2.0.0"):
        w.release("libz", v, 0)
    w.release(("wren", "api"), "1.0.0", 0, requires=[("libw", None, "2.0.0")])
    w.release(("wren", "libw"), "1.0.0", 0)
    w.scan("d1", {"libz": "2.0.0"}, 1)
    w.advisory("A1", "libz", [(None, "2.0.0")], 95, 10, 2)
    w.advisory("W1", ("wren", "libw"), [(None, None)], 75, 10, 2)
    w.scan("d1", {"libz": "2.0.0"}, 6, name="d1 rescan day 6 (same)")
    w.change("d2", 20, crit=4)
    # late scan within the window: d1 ran libz 1.0.0 from day 3 (until the day-6 scan)
    k = nk()
    w.scan("d1", {"libz": "1.0.0"}, 6, name="late scan d1 day 6 (same day as an earlier scan, accepted later: it wins)", key=k)
    w.verify("late same-day scan wins")
    w.scan("d1", {"libz": "2.0.0"}, 7, name="late scan d1 day 7")
    w.scan("d1", {"libz": "1.0.0", ("wren", "api"): "1.0.0", ("wren", "libw"): "1.0.0"}, 6, name="third late scan d1 day 6 (runs from 6 until the day-7 scan)")
    w.verify("late scans before the day-7 scan change nothing now")
    check("d1 last_scan_day is the highest day among its scans (7)", call("GET", "/deployments/d1", token=ops).json["deployment"]["last_scan_day"] == 7)
    w.scan("d2", {"libz": "1.1.0"}, 6, name="late first scan of d2 at day 6 (exposed from day 6, overdue now)")
    w.verify("late first scan")
    w.scan("d3", {"libz": "1.0.0"}, 9, name="d3 late first scan day 9")
    w.scan("d3", {"libz": "1.1.0"}, 12, name="d3 late scan day 12")
    w.scan("d3", {"libz": "1.0.0"}, 8, name="d3 late scan day 8, before its other scans")
    w.scan("d3", {"libz": "2.0.0"}, 20 - 14, name="scan exactly 14 days back -> accepted")
    w.scan("d3", {"libz": "2.0.0"}, 20 - 15, want=409, code="stale_time", name="scan 15 days back -> 409 stale_time")
    w.scan("d3", {"libz": "9.9.9"}, 10, want=409, code="unknown_release", name="late scan of an unreleased version -> 409 unknown_release")
    w.verify("after late scans")
    for dd in range(0, 21):
        r_ = w.m.replay(upto=dd)
        verify_asof(w, dd, r_.exposures(day=dd), r_.summary(day=dd), {x: r_.dep_json(x) for x in r_.deps}, tag="late scans (as known now)")
    # retry of a late scan after its window has passed still repeats its answer
    w.change("d2", 30, crit=3)
    r = call("POST", "/deployments/d1/scans", {"day": 6, "packages": [{"package": "libz", "version": "1.0.0"}]}, scn, k)
    check("retry of a late scan after its window passed -> its first answer (200)", r.status == 200, r)
    w.scan("d1", {"libz": "1.0.0"}, 6, want=409, code="stale_time", name="a new scan 24 days back -> 409 stale_time")
    w.verify("end")


def sec_known():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 2, ALLW)])
    ops = w.tok["ops"]
    w.release("libz", "1.0.0", 0)
    w.release("libz", "2.0.0", 0)
    w.scan("d1", {"libz": "2.0.0"}, 0)
    w.advisory("A1", "libz", [(None, "2.0.0")], 75, 10, 1)
    w.advisory("A2", "libz", [(None, None)], 20, 10, 1)
    w.change("d1", 5, crit=4)                                    # day 5 known
    w.scan("d1", {"libz": "1.0.0"}, 2, name="late scan d1 day 2 (accepted while highest is 5)")
    w.change("d2", 6, crit=1)                                    # first request of day 6
    w.scan("d2", {"libz": "1.0.0"}, 3, name="late scan d2 day 3 (accepted after the first day-6 request)")
    w.exploit("A2", 7, since=1, name="flag A2 on day 7 since 1")
    w.amend("A1", 8, sev=95)
    w.accept_risk("d1", "A1", 9, 8)
    # validation
    for q, nm in [("/exposures?known=6", "known without as_of"), ("/summary?known=6", "summary: known without as_of"),
                  ("/exposures?as_of=4&known=3", "known < as_of"), ("/exposures?as_of=4&known=9", "known > highest day"),
                  ("/exposures?as_of=4&known=x", "known not a number"), ("/exposures?as_of=4&known=-1", "known -1"),
                  ("/exposures?as_of=4&known=5.0", "known 5.0"), ("/exposures?as_of=4&known=", "known empty"),
                  ("/summary?as_of=4&known=9", "summary known > highest"), ("/summary?as_of=x&known=5", "bad as_of with good known"),
                  ("/exposures?limit=0&as_of=4&known=5", "bad limit first"), ("/exposures?as_of=9&known=8", "as_of > highest")]:
        r = call("GET", q, token=ops)
        expect(f"read: {nm} -> 422", r, 422, "validation_failed")
    for q in ("/exposures?as_of=4&known=4", "/exposures?as_of=4&known=8", "/summary?as_of=0&known=0", "/summary?as_of=8&known=8"):
        r = call("GET", q, token=ops)
        check(f"read {q} -> 200", r.status == 200, r)
    r = call("GET", "/exposures?as_of=4&known=5", token=w.tok["feed"])
    expect("exposures known: feed -> 403", r, 403, "forbidden")
    r = call("GET", "/summary?as_of=4&known=5", token=w.tok["t1"])
    expect("summary known: team -> 403", r, 403, "forbidden")
    for D in range(0, 9):
        for K_ in range(D, 9):
            verify_known(w, D, K_, tag="known")
    # known equal to the highest day equals as_of alone
    for D in range(0, 9):
        a = call("GET", f"/summary?as_of={D}", token=ops)
        b = call("GET", f"/summary?as_of={D}&known=8", token=ops)
        check(f"summary as_of={D} with known=highest equals as_of alone", a.status == b.status == 200 and a.json == b.json, (a, b))


def sec_accept():
    w = World([("d1", "t1", 3, ALLW), ("d2", "t2", 2, ALLW), ("d3", "t1", 1, ALLW)])
    ops, t1, t2 = w.tok["ops"], w.tok["t1"], w.tok["t2"]
    for v in ("1.0.0", "2.0.0"):
        w.release("libz", v, 0)
    w.scan("d1", {"libz": "1.0.0"}, 0)
    w.scan("d2", {"libz": "1.0.0"}, 0)
    w.advisory("A1", "libz", [(None, "2.0.0")], 95, 10, 1)        # fix_by 8
    w.advisory("A2", "libz", [(None, "2.0.0")], 50, 10, 1)
    w.advisory("A0", "libz", [(None, "0.1.0")], 50, 10, 1)        # nobody exposed
    w.change("d3", 5, crit=2)
    body = lambda **o: {**{"deployment_id": "d1", "advisory_id": "A1", "until": 12, "day": 5}, **o}  # noqa: E731
    for tok, st, nm in [(None, 401, "no token"), ("junk", 401, "unknown token"), (w.tok["feed"], 403, "feed"), (w.tok["scanner"], 403, "scanner")]:
        r = call("POST", "/acceptances", body(), tok, nk())
        expect(f"acceptance: {nm} -> {st}", r, st, {401: "unauthenticated", 403: "forbidden"}[st])
    for b, nm in [(body(until=4), "until before day"), (body(until="12"), "until string"), (body(until=None), "until null"),
                  (body(until=12.0), "until 12.0"), (body(until=-1), "until -1"), ({k: v for k, v in body().items() if k != "until"}, "no until"),
                  ({k: v for k, v in body().items() if k != "day"}, "no day"), ({k: v for k, v in body().items() if k != "advisory_id"}, "no advisory_id"),
                  ({k: v for k, v in body().items() if k != "deployment_id"}, "no deployment_id"), (body(deployment_id=3), "deployment_id number"),
                  (body(advisory_id=None), "advisory_id null"), (body(x=1), "extra field"), (body(from_=5), "extra field from_"),
                  (body(day="5"), "day string"), ([], "array body")]:
        r = call("POST", "/acceptances", b, ops, nk())
        expect(f"acceptance: {nm} -> 422", r, 422, "validation_failed")
    r = call("POST", "/acceptances", body(), ops)
    expect("acceptance without Idempotency-Key -> 422", r, 422, "validation_failed")
    w.accept_risk("nope", "A1", 12, 5, want=404, code="not_found", name="acceptance: unknown deployment -> 404")
    w.accept_risk("d2", "A1", 12, 5, tok=t1, want=404, code="not_found", name="acceptance: team t1 for t2's deployment -> 404")
    w.accept_risk("d1", "NOPE", 12, 5, want=409, code="not_exposed", name="acceptance: unknown advisory -> 409 not_exposed")
    w.accept_risk("d1", "A0", 12, 5, want=409, code="not_exposed", name="acceptance: advisory without an open exposure -> 409 not_exposed")
    w.accept_risk("d3", "A1", 12, 5, want=409, code="not_exposed", name="acceptance: deployment that runs nothing -> 409 not_exposed")
    w.accept_risk("d1", "A1", 12, 4, want=409, code="stale_time", name="acceptance at a stale day -> 409 stale_time")
    w.verify("no change after refused acceptances")
    k = nk()
    w.accept_risk("d1", "A1", 12, 5, tok=t1, key=k, name="team t1 accepts d1/A1 from 5 until 12")
    r = call("POST", "/acceptances", body(), t1, k)
    check("acceptance retry -> same response", r.status == 201 and r.json == {"acceptance": {"deployment_id": "d1", "advisory_id": "A1", "from": 5, "until": 12}}, r)
    r = call("POST", "/acceptances", body(until=13), t1, k)
    expect("acceptance: same key other body -> idempotency_key_reuse", r, 409, "idempotency_key_reuse")
    w.accept_risk("d1", "A1", 9, 6, name="ops accepts d1/A1 from 6 until 9 (lower until: the highest still counts)")
    w.accept_risk("d2", "A2", 6, 6, tok=t2, name="team t2 accepts d2/A2 for day 6 only")
    w.verify("after acceptances")
    for d in (7, 8, 9, 10, 12, 13, 14):
        w.change("d3", d, crit=2 + d % 3)
        w.verify(f"day {d}: accepted_until, overdue and risk")
    for dd in range(0, 15):
        r_ = w.m.replay(upto=dd)
        verify_asof(w, dd, r_.exposures(day=dd), r_.summary(day=dd), {x: r_.dep_json(x) for x in r_.deps}, tag="acceptances")
    # the exposure closes and reopens: an acceptance of the deployment and advisory still covers it
    w.accept_risk("d1", "A1", 20, 14)
    w.scan("d1", {"libz": "2.0.0"}, 15)
    w.accept_risk("d1", "A1", 30, 15, want=409, code="not_exposed", name="acceptance after the exposure closed -> 409 not_exposed")
    w.scan("d1", {"libz": "1.0.0"}, 16)
    w.verify("reopened exposure covered by the day-14 acceptance (accepted_until 20)")
    # plans: rule 4 does not count accepted exposures
    w2 = World([("e1", "t1", 3, ALLW), ("e2", "t1", 3, ALLW)])
    for v in ("1.0.0", "2.0.0"):
        w2.release("libz", v, 0)
    w2.scan("e1", {"libz": "1.0.0"}, 0)
    w2.scan("e2", {"libz": "1.0.0"}, 0)
    w2.advisory("B1", "libz", [(None, "2.0.0")], 95, 10, 1)
    w2.accept_risk("e1", "B1", 3, 1)
    w2.accept_risk("e2", "B1", 3, 1)
    ups = w2.plan(2, 5, carry=False)
    check("plan with every exposure accepted may be empty; rules hold", ups is not None, ups)
    ups = w2.plan(4, 5, carry=False)
    check("plan after the acceptances end must close both (rule 4)", ups is not None and len(ups) == 2, ups)


def gen_world4(seed, days=16):
    return gen_small(seed)


def run_world4(seed, days=16):
    """a small world with every stage-4 request, checked day by day (as known now) and by (as_of, known) pairs"""
    rnd, ecos, pkgs, vs, deps = gen_small(seed)
    w = World(deps)
    m = w.m
    teams = sorted({d[1] for d in deps})
    rel_day, rel_on = {}, {}
    for p in pkgs:
        for j, v in enumerate(vs[p]):
            dd = 0 if j < 2 else rnd.randint(1, days - 1)
            rel_day.setdefault(dd, []).append((p, v))
            rel_on[(p, v)] = dd
    for d in range(days):
        for p, v in rel_day.get(d, []):
            w.release(p, v, d, requires=rand_req(rnd, p, pkgs, vs), name=f"w{seed} release")
        if d == 0:
            for dep, *_ in deps:
                have = [p for p in pkgs if m.rel.get(p)]
                run = rnd.sample(have, min(len(have), rnd.randint(2, 5)))
                w.scan(dep, {p: rnd.choice([m.rel[p][k] for k in sorted(m.rel[p])]) for p in run}, 0, name=f"w{seed} scan")
        if rnd.random() < 0.6:
            p = rnd.choice(pkgs)
            L = vs[p]
            b = rnd.randrange(1, len(L) + 1)
            w.advisory(f"A{d}", p, [(None, None if b == len(L) else L[b])], rnd.choice([20, 50, 75, 95]), rnd.randint(0, 1000), d, name=f"w{seed} advisory")
        live = [a for a in sorted(m.adv) if m.adv[a]["wd"] is None]
        if live and rnd.random() < 0.35:
            a = rnd.choice(live)
            L = vs[m.adv[a]["pkg"]]
            i = rnd.randrange(len(L))
            rg = [(None if i == 0 else L[i], None)] if rnd.random() < 0.5 else [(None, L[i])] if i else None
            sv = rnd.choice([None, 10, 45, 80, 99]) if rg else rnd.choice([10, 45, 80, 99])
            w.amend(a, d, ranges=rg, sev=sv, name=f"w{seed} amend")
        if live and rnd.random() < 0.12:
            w.withdraw(rnd.choice(live), d, name=f"w{seed} withdraw")
        live = [a for a in sorted(m.adv) if m.adv[a]["wd"] is None and m.adv[a]["expl"] is None]
        if live and rnd.random() < 0.3:
            a = rnd.choice(live)
            w.exploit(a, d, since=rnd.choice([None, rnd.randint(m.adv[a]["pub"], d)]), name=f"w{seed} flag")
        if rnd.random() < 0.15:
            w.change(rnd.choice(deps)[0], d, crit=rnd.randint(1, 5), name=f"w{seed} change")
        if m.exp and rnd.random() < 0.4:
            k = rnd.choice(sorted(m.exp))
            t = m.deps[k[0]]["team"]
            w.accept_risk(k[0], k[1], d + rnd.randint(0, 6), d, tok=w.tok[rnd.choice([t, "ops"])], name=f"w{seed} accept")
        # late scans: up to 14 days back, sometimes between two scans of the deployment
        for _ in range(rnd.randint(0, 3)):
            if d < 1:
                break
            dep = rnd.choice(deps)[0]
            ld = max(0, d - rnd.randint(1, 14))
            have = [p for p in pkgs if any(rel_on[(p, v)] <= ld for v in vs[p])]
            run = rnd.sample(have, min(len(have), rnd.randint(1, 4)))
            w.scan(dep, {p: rnd.choice([v for v in vs[p] if rel_on[(p, v)] <= ld]) for p in run}, ld, name=f"w{seed} late scan")
        if d > 0 and rnd.random() < 0.3:
            dep = rnd.choice(deps)[0]
            pk = {q: t for q, (k, t) in m.deps[dep]["pk"].items()}
            if pk:
                q = rnd.choice(sorted(pk))
                pk[q] = m.rel[q][rnd.choice(sorted(m.rel[q]))]
                w.scan(dep, pk, d, name=f"w{seed} self-deploy")
        w.plan(d, rnd.choice([0, 1, 2, 3, 5, 1000]), name=f"w{seed} plan d{d} 201", fail=0.3, rnd=rnd)
    verify_history(w, None, m.day, tag=f"w{seed}")
    for _ in range(KNOWN_PAIRS):
        D = rnd.randint(0, m.day)
        verify_known(w, D, rnd.randint(D, m.day), tag=f"w{seed}")
    w.verify(f"w{seed} end")


KNOWN_PAIRS = int(os.environ.get("KNOWN_PAIRS", "6"))
W4_SEEDS = int(os.environ.get("W4_SEEDS", "30"))


def sec_world4():
    for seed in range(W4_SEEDS):
        run_world4(1000 + seed)
    print(f"     small worlds: rule-4 search exhaustive except {getattr(Model, 'nonexhaustive', 0)} cases")


def sec_import_s3():
    """export from the frozen stage-3 image (fa8e83a), import into stage 4"""
    S3 = os.environ.get("S3_URL")
    if not S3:
        warn("import_s3 skipped: S3_URL not set")
        return
    global HOST, PORT
    keep = (HOST, PORT)
    u3 = urlparse(S3)
    drop_conn()
    HOST, PORT = u3.hostname, u3.port
    deps = [("d1", "t1", 3, ALLW), ("d2", "t2", 2, ALLW)]
    try:
        w = World(deps, tag="s3x")
        log = []

        def do(method, path, body, tok, key=None):
            key = key or nk()
            r = call(method, path, body, w.tok[tok], key)
            log.append((method, path, body, tok, key, r.status, r.raw))
            return r
        H = ("heron", "libh")
        rs = [do("POST", "/releases", {"package": "libz", "version": v, "day": 0}, "feed") for v in ("1.0.0", "2.0.0")]
        rs += [do("POST", "/releases", {"ecosystem": "heron", "package": "libh", "version": v, "day": 0,
                                        "requires": [{"package": "libq", "range": {"introduced": None, "fixed": None}}]}, "feed") for v in ("1.0", "2.0")]
        rs += [do("POST", "/releases", {"ecosystem": "heron", "package": "libq", "version": "1.0", "day": 0}, "feed")]
        rs += [do("POST", "/deployments/d1/scans", {"day": 1, "packages": [{"package": "libz", "version": "1.0.0"},
                                                                           {"ecosystem": "heron", "package": "libh", "version": "1.0"},
                                                                           {"ecosystem": "heron", "package": "libq", "version": "1.0"}]}, "scanner")]
        rs += [do("POST", "/deployments/d2/scans", {"day": 2, "packages": [{"package": "libz", "version": "1.0.0"}]}, "scanner")]
        rs += [do("POST", "/advisories", {"advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                          "severity": 95, "likelihood": 5, "day": 3}, "feed")]
        rs += [do("POST", "/advisories", {"advisory_id": "Q1", "ecosystem": "heron", "package": "libq", "ranges": [{"introduced": None, "fixed": None}],
                                          "severity": 40, "likelihood": 5, "day": 3}, "feed")]
        rs += [do("POST", "/advisories/A1/exploited", {"day": 5}, "feed")]
        rs += [do("POST", "/deployments/d2/changes", {"day": 6, "criticality": 5}, "ops")]
        rs += [do("POST", "/plans", {"day": 7, "slots": 1}, "ops")]
        check("stage-3 service: setup accepted", all(r.status in (200, 201) for r in rs), [r for r in rs if r.status not in (200, 201)][:2])
        hist3 = {d: (call("GET", f"/exposures?limit=500&as_of={d}", token=w.tok["ops"]).json,
                     call("GET", f"/summary?as_of={d}", token=w.tok["ops"]).json) for d in range(0, 8)}
        ex = call("GET", "/_test/export")
        check("stage-3 export 200", ex.status == 200, ex)
    finally:
        drop_conn()
        HOST, PORT = keep
    w2 = World(deps, tag="s3y")
    r = call("POST", "/_test/import", raw=ex.raw)
    if not check("stage 4 imports a stage-3 export -> 204", r.status == 204, r):
        return
    w2.tok = dict(w.tok)
    # each completed response repeats exactly
    diff = []
    for method, path, body, tok, key, st, raw in log:
        r = call(method, path, body, w.tok[tok], key)
        if r.status != st or json.loads(r.raw or b"null") != json.loads(raw or b"null"):
            diff.append((path, st, r.status, raw[:100], r.raw[:100]))
    check(f"after stage-3 import: all {len(log)} completed responses repeat (stage-3 shapes)", not diff, diff[:2])
    # history: stage-3 as_of answers plus the new fields (accepted_until null)
    bad = []
    for d, (e3, s3) in hist3.items():
        e4 = call("GET", f"/exposures?limit=500&as_of={d}", token=w.tok["ops"])
        s4 = call("GET", f"/summary?as_of={d}", token=w.tok["ops"])
        want = {"exposures": [{**x, "accepted_until": None} for x in e3["exposures"]], "has_more": e3["has_more"]}
        if e4.status != 200 or e4.json != want or s4.json != s3:
            bad.append((d, e4, s4))
    check("after stage-3 import: as_of history equals the stage-3 answers (accepted_until null)", not bad, bad[:2])
    r = call("GET", "/advisories/A1", token=w.tok["ops"])
    check("after stage-3 import: advisory record has amended_day and withdrawn_day null",
          r.status == 200 and r.json["advisory"].get("amended_day", "x") is None and r.json["advisory"].get("withdrawn_day", "x") is None, r)
    # scans before the document's highest day are stale; known must be at least it
    r = call("POST", "/deployments/d1/scans", {"day": 6, "packages": []}, w.tok["scanner"], nk())
    expect("after stage-3 import: scan dated before the document's highest day (7) -> 409 stale_time", r, 409, "stale_time")
    for q in ("/exposures?as_of=3&known=6", "/summary?as_of=3&known=5"):
        r = call("GET", q, token=w.tok["ops"])
        expect(f"after stage-3 import: {q} (known below 7) -> 422", r, 422, "validation_failed")
    r = call("GET", "/exposures?as_of=3&known=7", token=w.tok["ops"])
    check("after stage-3 import: as_of=3 known=7 -> 200 equal to the stage-3 history",
          r.status == 200 and r.json == {"exposures": [{**x, "accepted_until": None} for x in hist3[3][0]["exposures"]], "has_more": hist3[3][0]["has_more"]}, r)
    r = call("POST", "/deployments/d1/scans", {"day": 7, "packages": [{"package": "libz", "version": "2.0.0"}]}, w.tok["scanner"], nk())
    check("after stage-3 import: scan at the document's highest day -> 200", r.status == 200, r)
    r = call("POST", "/advisories/A1/amendments", {"day": 8, "severity": 40}, w.tok["feed"], nk())
    check("after stage-3 import: amendment of an imported advisory -> 200, amended_day 8", r.status == 200 and r.json["advisory"]["amended_day"] == 8, r)
    r = call("POST", "/acceptances", {"deployment_id": "d2", "advisory_id": "A1", "until": 20, "day": 8}, w.tok["ops"], nk())
    check("after stage-3 import: acceptance of an imported exposure -> 201", r.status == 201, r)
    r = call("POST", "/deployments/d1/scans", {"day": 8, "packages": []}, w.tok["scanner"], nk())
    r = call("POST", "/deployments/d2/scans", {"day": 9, "packages": [{"package": "libz", "version": "1.0.0"}]}, w.tok["scanner"], nk())
    r = call("POST", "/deployments/d1/scans", {"day": 8 - 0, "packages": [{"package": "libz", "version": "1.0.0"}]}, w.tok["scanner"], nk())
    check("after stage-3 import: a late scan at or after the document's highest day is accepted", r.status == 200, r)


SECTIONS = [("health", sec_health), ("reset", sec_reset), ("auth", sec_auth), ("order", sec_order), ("values", sec_values),
            ("windows", sec_windows_record), ("exposures", sec_exposures), ("plans", sec_plans), ("days", sec_days),
            ("idem", sec_idem), ("tokens", sec_tokens), ("transfer", sec_transfer), ("malformed", sec_malformed),
            ("parallel", sec_parallel), ("ecosystems", sec_ecosystems), ("order2", sec_order2), ("slots", sec_slots),
            ("yanks", sec_yanks), ("freezes", sec_freezes), ("s2input", sec_stage2_auth_and_input), ("import_s1", sec_import_s1),
            ("requires", sec_requires), ("via", sec_via), ("rules34", sec_rules34), ("asof", sec_asof), ("asof_world", sec_asof_world),
            ("import_s2", sec_import_s2), ("traps", sec_traps), ("mini", sec_mini2),
            ("amend", sec_amend), ("since", sec_since), ("late", sec_late), ("known", sec_known), ("accept", sec_accept),
            ("world4", sec_world4), ("import_s3", sec_import_s3)]
HEAVY_SECTIONS = [("quarter", sec_quarter2), ("concentrated", sec_concentrated2), ("graphs", sec_graphs)]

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
