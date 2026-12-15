"""The service's state and every operation on it (spec sections 4-13).

`State` holds plain data. Mutating operations come in two halves:

* `check_*` methods look at the state and raise ApiError for a refusal (they change nothing);
* `apply_*` methods take already-checked arguments and change the state. They are
  deterministic, so replaying the journal through them rebuilds the same state.

The caller (service.py) holds a lock around every check+apply pair.
"""
from __future__ import annotations

import bisect
from typing import Optional

from . import domain
from .domain import Advisory, Deployment, Exposure, Snapshot, Version, format_version
from .errors import ApiError, not_found


def team_caller(team_id: str) -> str:
    return "team:" + team_id


class State:
    def __init__(self):
        self.max_day = 0
        self.team_ids: list[str] = []
        self.team_set: set[str] = set()
        self.token_of: dict[str, str] = {}       # caller -> current token
        self.caller_of: dict[str, str] = {}      # current token -> caller
        self.used_tokens: set[str] = set()       # every token ever held
        self.deployments: dict[str, Deployment] = {}
        self.last_scan: dict[str, Optional[int]] = {}
        self.dep_order: list[str] = []           # all deployment ids, sorted
        self.team_deps: dict[str, list[str]] = {}  # team -> its deployment ids, sorted
        self.releases: dict[str, list[Version]] = {}  # package -> sorted versions
        self.release_set: set[tuple[str, Version]] = set()
        self.release_log: list[tuple[str, Version, int]] = []
        self.advisories: dict[str, Advisory] = {}
        self.adv_order: list[str] = []           # publication order
        self.adv_by_pkg: dict[str, list[str]] = {}
        self.deps_by_pkg: dict[str, set[str]] = {}
        self.open: dict[tuple[str, str], Exposure] = {}
        self.dep_open: dict[str, list[str]] = {}  # deployment -> sorted advisory ids open
        self.plans: dict[int, dict] = {}
        self.idem: dict[tuple[str, str], tuple] = {}  # (caller, key) -> record
        self.version = 0                          # bumps on every change (caches)
        self._summary_cache = None

    # ---- construction ----------------------------------------------------------------------

    @classmethod
    def from_reset(cls, r: dict) -> "State":
        s = cls()
        for tid, tok in r["teams"]:
            s.team_ids.append(tid)
            s.team_set.add(tid)
            s._set_token(team_caller(tid), tok)
            s.team_deps[tid] = []
        for role, tok in r["roles"].items():
            s._set_token(role, tok)
        for did, tid, crit, wins in r["deployments"]:
            s.deployments[did] = Deployment(did, tid, crit, tuple(wins), {})
            s.last_scan[did] = None
            s.dep_open[did] = []
            s.team_deps[tid].append(did)
        s.dep_order = sorted(s.deployments)
        for tid in s.team_deps:
            s.team_deps[tid].sort()
        return s

    def _set_token(self, caller: str, tok: str) -> None:
        old = self.token_of.get(caller)
        if old is not None:
            self.caller_of.pop(old, None)
        self.token_of[caller] = tok
        self.caller_of[tok] = caller
        self.used_tokens.add(tok)

    # ---- callers ---------------------------------------------------------------------------

    def caller_for_token(self, tok: str) -> Optional[str]:
        return self.caller_of.get(tok)

    # ---- records ---------------------------------------------------------------------------

    def deployment_record(self, did: str) -> dict:
        d = self.deployments[did]
        return {
            "deployment_id": d.deployment_id,
            "team_id": d.team_id,
            "criticality": d.criticality,
            "windows": list(d.windows),
            "packages": [{"package": p, "version": format_version(d.packages[p])}
                         for p in sorted(d.packages)],
            "last_scan_day": self.last_scan[did],
        }

    @staticmethod
    def advisory_record(a: Advisory) -> dict:
        return {
            "advisory_id": a.advisory_id,
            "package": a.package,
            "ranges": [{"introduced": None if i is None else format_version(i),
                        "fixed": None if f is None else format_version(f)}
                       for i, f in a.ranges],
            "severity": a.severity,
            "likelihood": a.likelihood,
            "published_day": a.published_day,
            "exploited_day": a.exploited_day,
        }

    def exposure_record(self, e: Exposure) -> dict:
        d = self.deployments[e.deployment_id]
        a = self.advisories[e.advisory_id]
        return {
            "deployment_id": e.deployment_id,
            "advisory_id": e.advisory_id,
            "package": e.package,
            "version": format_version(d.packages[e.package]),
            "opened_day": e.opened_day,
            "fix_by": e.fix_by,
            "exploited": a.exploited_day is not None,
            "overdue": self.max_day > e.fix_by,
        }

    # ---- day -------------------------------------------------------------------------------

    def check_day(self, day: int) -> None:
        if day < self.max_day:
            raise ApiError(409, "stale_time",
                           f"day {day} is before the highest accepted day {self.max_day}")

    def _accept(self, day: int) -> None:
        if day > self.max_day:
            self.max_day = day
        self.version += 1

    # ---- exposures -------------------------------------------------------------------------

    def _open(self, did: str, a: Advisory, day: int) -> None:
        key = (did, a.advisory_id)
        if key in self.open:
            return
        self.open[key] = Exposure(did, a.advisory_id, a.package, day,
                                  domain.fix_by_for(a.severity, day))
        bisect.insort(self.dep_open[did], a.advisory_id)

    def _close(self, did: str, aid: str) -> None:
        if self.open.pop((did, aid), None) is None:
            return
        lst = self.dep_open[did]
        i = bisect.bisect_left(lst, aid)
        if i < len(lst) and lst[i] == aid:
            del lst[i]

    # ---- releases --------------------------------------------------------------------------

    def check_release(self, a: dict) -> None:
        if (a["package"], a["version"]) in self.release_set:
            raise ApiError(409, "already_released",
                           f"{a['package']} {format_version(a['version'])} is already released")

    def apply_release(self, a: dict) -> dict:
        pkg, v, day = a["package"], a["version"], a["day"]
        self.release_set.add((pkg, v))
        bisect.insort(self.releases.setdefault(pkg, []), v)
        self.release_log.append((pkg, v, day))
        self._accept(day)
        return {"release": {"package": pkg, "version": format_version(v), "day": day}}

    # ---- advisories ------------------------------------------------------------------------

    def check_advisory(self, a: dict) -> None:
        if a["advisory_id"] in self.advisories:
            raise ApiError(409, "already_exists", f"advisory {a['advisory_id']} exists")

    def apply_advisory(self, a: dict) -> dict:
        day = a["day"]
        adv = Advisory(a["advisory_id"], a["package"], tuple(a["ranges"]), a["severity"],
                       a["likelihood"], day, None)
        self.advisories[adv.advisory_id] = adv
        self.adv_order.append(adv.advisory_id)
        self.adv_by_pkg.setdefault(adv.package, []).append(adv.advisory_id)
        for did in sorted(self.deps_by_pkg.get(adv.package, ())):
            if domain.in_ranges(self.deployments[did].packages[adv.package], adv.ranges):
                self._open(did, adv, day)
        self._accept(day)
        return {"advisory": self.advisory_record(adv)}

    def check_exploit(self, aid: str, a: dict) -> None:
        if self.advisories[aid].exploited_day is not None:
            raise ApiError(409, "already_exploited", f"advisory {aid} is already exploited")

    def apply_exploit(self, aid: str, a: dict) -> dict:
        old = self.advisories[aid]
        adv = Advisory(old.advisory_id, old.package, old.ranges, old.severity, old.likelihood,
                       old.published_day, a["day"])
        self.advisories[aid] = adv
        self._accept(a["day"])
        return {"advisory": self.advisory_record(adv)}

    # ---- scans and changes -----------------------------------------------------------------

    def check_scan(self, did: str, a: dict) -> None:
        for pkg, v in a["packages"].items():
            if (pkg, v) not in self.release_set:
                raise ApiError(409, "unknown_release",
                               f"{pkg} {format_version(v)} has not been released")

    def apply_scan(self, did: str, a: dict) -> dict:
        day = a["day"]
        new = dict(a["packages"])
        old_dep = self.deployments[did]
        old = old_dep.packages
        changed = sorted(p for p in set(old) | set(new) if old.get(p) != new.get(p))
        self.deployments[did] = Deployment(did, old_dep.team_id, old_dep.criticality,
                                           old_dep.windows, new)
        self.last_scan[did] = day
        for pkg in changed:
            if pkg in new:
                self.deps_by_pkg.setdefault(pkg, set()).add(did)
            else:
                s = self.deps_by_pkg.get(pkg)
                if s is not None:
                    s.discard(did)
            v = new.get(pkg)
            for aid in self.adv_by_pkg.get(pkg, ()):
                adv = self.advisories[aid]
                if v is not None and domain.in_ranges(v, adv.ranges):
                    self._open(did, adv, day)
                else:
                    self._close(did, aid)
        self._accept(day)
        return {"deployment": self.deployment_record(did)}

    def apply_change(self, did: str, a: dict) -> dict:
        d = self.deployments[did]
        crit = d.criticality if a["criticality"] is None else a["criticality"]
        wins = d.windows if a["windows"] is None else tuple(a["windows"])
        self.deployments[did] = Deployment(did, d.team_id, crit, wins, d.packages)
        self._accept(a["day"])
        return {"deployment": self.deployment_record(did)}

    # ---- tokens ----------------------------------------------------------------------------

    def check_token(self, a: dict) -> None:
        kind, name = a["target"]
        if kind == "team" and name not in self.team_set:
            raise not_found(f"team {name} not found")
        if a["token"] in self.used_tokens:
            raise ApiError(409, "token_taken", "that token is or was held by a caller")

    def apply_token(self, a: dict) -> dict:
        kind, name = a["target"]
        caller = team_caller(name) if kind == "team" else name
        self._set_token(caller, a["token"])
        self._accept(a["day"])
        if kind == "team":
            return {"token": {"team_id": name, "day": a["day"]}}
        return {"token": {"role": name, "day": a["day"]}}

    # ---- plans -----------------------------------------------------------------------------

    def check_plan(self, a: dict) -> None:
        if a["day"] in self.plans:
            raise ApiError(409, "already_planned", f"day {a['day']} already has a plan")

    def snapshot(self, day: int) -> Snapshot:
        exposures = []
        for did in self.dep_order:
            for aid in self.dep_open[did]:
                exposures.append(self.open[(did, aid)])
        return Snapshot(
            day=max(day, self.max_day),
            deployments=dict(self.deployments),
            releases={p: list(vs) for p, vs in self.releases.items()},
            advisories=dict(self.advisories),
            exposures=exposures,
        )

    def apply_plan(self, a: dict) -> dict:
        """a = {"day", "slots", "upgrades": [[deployment_id, package, "x.y.z"], ...]}"""
        plan = {"day": a["day"], "slots": a["slots"],
                "upgrades": [{"deployment_id": d, "package": p, "version": v}
                             for d, p, v in a["upgrades"]]}
        self.plans[a["day"]] = plan
        self._accept(a["day"])
        return {"plan": plan}

    # ---- reads -----------------------------------------------------------------------------

    def list_exposures(self, team: Optional[str], deployment_id: Optional[str],
                       limit: int, after: Optional[tuple[str, str]]) -> dict:
        if deployment_id is not None:
            dep_ids = [deployment_id]
        elif team is not None:
            dep_ids = self.team_deps.get(team, [])
        else:
            dep_ids = self.dep_order
        start = 0
        if after is not None:
            start = bisect.bisect_left(dep_ids, after[0])
        out = []
        has_more = False
        for i in range(start, len(dep_ids)):
            did = dep_ids[i]
            aids = self.dep_open[did]
            j = 0
            if after is not None and did == after[0]:
                j = bisect.bisect_right(aids, after[1])
            while j < len(aids):
                if len(out) == limit:
                    has_more = True
                    break
                out.append(self.exposure_record(self.open[(did, aids[j])]))
                j += 1
            if has_more:
                break
        return {"exposures": out, "has_more": has_more}

    def summary(self) -> dict:
        cache = self._summary_cache
        if cache is not None and cache[0] == self.version:
            return cache[1]
        day = self.max_day
        overdue = exploited = risk = 0
        for e in self.open.values():
            a = self.advisories[e.advisory_id]
            crit = self.deployments[e.deployment_id].criticality
            if day > e.fix_by:
                overdue += 1
            if a.exploited_day is not None:
                exploited += 1
            risk += domain.weight(e, a, crit, day)
        out = {"day": day, "open_exposures": len(self.open), "overdue": overdue,
               "exploited_open": exploited, "risk": risk}
        self._summary_cache = (self.version, out)
        return out

    # ---- idempotency -----------------------------------------------------------------------

    def idem_get(self, caller: str, key: str):
        return self.idem.get((caller, key))

    def idem_put(self, caller: str, key: str, rec: tuple) -> None:
        """rec = (method, path, body_canonical, status, response_text)"""
        self.idem[(caller, key)] = tuple(rec)

    # ---- transfer --------------------------------------------------------------------------

    def to_doc(self) -> dict:
        fv = format_version
        return {
            "max_day": self.max_day,
            "teams": list(self.team_ids),
            "token_of": dict(self.token_of),
            "used_tokens": sorted(self.used_tokens),
            "deployments": [
                [d.deployment_id, d.team_id, d.criticality, list(d.windows),
                 [[p, fv(v)] for p, v in sorted(d.packages.items())], self.last_scan[did]]
                for did, d in self.deployments.items()],
            "releases": [[p, fv(v), day] for p, v, day in self.release_log],
            "advisories": [
                [a.advisory_id, a.package,
                 [[None if i is None else fv(i), None if f is None else fv(f)]
                  for i, f in a.ranges],
                 a.severity, a.likelihood, a.published_day, a.exploited_day]
                for a in (self.advisories[x] for x in self.adv_order)],
            "exposures": [[e.deployment_id, e.advisory_id, e.opened_day, e.fix_by]
                          for _, e in sorted(self.open.items())],
            "plans": [self.plans[d] for d in sorted(self.plans)],
            "idem": [[c, k, *rec] for (c, k), rec in self.idem.items()],
        }

    @classmethod
    def from_doc(cls, doc: dict) -> "State":
        """Rebuild from to_doc(). Raises on any inconsistency (the caller maps it to 422)."""
        pv = domain.parse_version
        s = cls()
        s.max_day = _int(doc["max_day"])
        for tid in doc["teams"]:
            _str(tid)
            s.team_ids.append(tid)
            s.team_set.add(tid)
            s.team_deps[tid] = []
        for caller, tok in doc["token_of"].items():
            _str(caller), _str(tok)
            s.token_of[caller] = tok
            s.caller_of[tok] = caller
        s.used_tokens = set(_str(t) for t in doc["used_tokens"])
        for did, tid, crit, wins, pkgs, last in doc["deployments"]:
            if tid not in s.team_set:
                raise ValueError("deployment of an unknown team")
            packages = {_str(p): pv(v) for p, v in pkgs}
            s.deployments[_str(did)] = Deployment(did, tid, _int(crit),
                                                  tuple(_int(w) for w in wins), packages)
            s.last_scan[did] = None if last is None else _int(last)
            s.dep_open[did] = []
            s.team_deps[tid].append(did)
            for p in packages:
                s.deps_by_pkg.setdefault(p, set()).add(did)
        s.dep_order = sorted(s.deployments)
        for tid in s.team_deps:
            s.team_deps[tid].sort()
        for p, v, day in doc["releases"]:
            ver = pv(v)
            s.release_set.add((_str(p), ver))
            bisect.insort(s.releases.setdefault(p, []), ver)
            s.release_log.append((p, ver, _int(day)))
        for aid, pkg, ranges, sev, lik, pub, expl in doc["advisories"]:
            rs = tuple((None if i is None else pv(i), None if f is None else pv(f))
                       for i, f in ranges)
            s.advisories[_str(aid)] = Advisory(aid, _str(pkg), rs, _int(sev), _int(lik),
                                               _int(pub), None if expl is None else _int(expl))
            s.adv_order.append(aid)
            s.adv_by_pkg.setdefault(pkg, []).append(aid)
        for did, aid, opened, fix_by in doc["exposures"]:
            a = s.advisories[aid]
            if a.package not in s.deployments[did].packages:
                raise ValueError("exposure on a package the deployment does not run")
            s.open[(did, aid)] = Exposure(did, aid, a.package, _int(opened), _int(fix_by))
            s.dep_open[did].append(aid)
        for did in s.dep_open:
            s.dep_open[did].sort()
        for plan in doc["plans"]:
            s.plans[_int(plan["day"])] = plan
        for c, k, *rec in doc["idem"]:
            if len(rec) != 5:
                raise ValueError("bad idempotency record")
            s.idem[(_str(c), _str(k))] = tuple(rec)
        return s


def _int(x) -> int:
    if type(x) is not int:
        raise ValueError("expected an integer")
    return x


def _str(x) -> str:
    if not isinstance(x, str):
        raise ValueError("expected a string")
    return x
