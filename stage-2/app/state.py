"""The service's state and every operation on it (stage 1 sections 4-13, stage 2).

`State` holds plain data. Mutating operations come in two halves:

* `check_*` methods look at the state and raise ApiError for a refusal (they change nothing);
* `apply_*` methods take already-checked arguments and change the state. They are
  deterministic, so replaying the journal through them rebuilds the same state.

A package is a PackageId, (ecosystem, name). Versions are domain Version objects: they
compare and hash by their ecosystem's order ("the same version"), and keep their text as
written in `.text`. Records show a version as the request that gave it wrote it.

The caller (service.py) holds a lock around every check+apply pair.
"""
from __future__ import annotations

import bisect
from dataclasses import replace
from typing import Optional

from . import domain
from .domain import Advisory, Deployment, Exposure, Snapshot
from .errors import ApiError, not_found


def team_caller(team_id: str) -> str:
    return "team:" + team_id


def pkg_fields(pkg) -> dict:
    return {"ecosystem": pkg[0], "package": pkg[1]}


def _txt(v) -> str:
    return domain.format_version(v)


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
        self.releases: dict[tuple, list] = {}    # package -> released versions, sorted
        self.released: dict[tuple, object] = {}  # (package, version) -> version as released
        self.release_log: list[tuple] = []       # (package, version as released, day)
        self.yanked: set[tuple] = set()          # (package, version)
        self.yank_log: list[tuple] = []          # (package, version as released, day)
        self.freeze_log: list[tuple] = []        # (deployment_id, from, until, day)
        self.advisories: dict[str, Advisory] = {}
        self.adv_order: list[str] = []           # publication order
        self.adv_by_pkg: dict[tuple, list[str]] = {}
        self.deps_by_pkg: dict[tuple, set[str]] = {}
        self.open: dict[tuple[str, str], Exposure] = {}
        self.dep_open: dict[str, list[str]] = {}  # deployment -> sorted advisory ids open
        self.plans: dict[int, int] = {}          # day -> slots (the full answer is kept
                                                  # with the request's key, section 12)
        self.idem: dict[tuple[str, str], tuple] = {}  # (caller, key) -> record
        self.version = 0                          # bumps on every change (caches)
        self._summary_cache = None

    # ---- construction ----------------------------------------------------------------------

    @classmethod
    def from_reset(cls, r: dict) -> "State":
        s = cls()
        for tid, tok in r["teams"]:
            s._add_team(tid)
            s._set_token(team_caller(tid), tok)
        for role, tok in r["roles"].items():
            s._set_token(role, tok)
        for did, tid, crit, wins in r["deployments"]:
            s._add_deployment(did, tid, crit, tuple(wins), {}, (), None)
        s._sort_deployments()
        return s

    def _add_team(self, tid: str) -> None:
        self.team_ids.append(tid)
        self.team_set.add(tid)
        self.team_deps[tid] = []

    def _add_deployment(self, did, tid, crit, wins, packages, freezes, last) -> None:
        self.deployments[did] = Deployment(deployment_id=did, team_id=tid, criticality=crit,
                                           windows=tuple(wins), packages=packages,
                                           freezes=tuple(freezes))
        self.last_scan[did] = last
        self.dep_open[did] = []
        self.team_deps[tid].append(did)
        for p in packages:
            self.deps_by_pkg.setdefault(p, set()).add(did)

    def _sort_deployments(self) -> None:
        self.dep_order = sorted(self.deployments)
        for tid in self.team_deps:
            self.team_deps[tid].sort()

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
            "packages": [dict(pkg_fields(p), version=_txt(d.packages[p]))
                         for p in sorted(d.packages)],
            "last_scan_day": self.last_scan[did],
        }

    @staticmethod
    def advisory_record(a: Advisory) -> dict:
        return {
            "advisory_id": a.advisory_id,
            **pkg_fields(a.package),
            "ranges": [{"introduced": None if i is None else _txt(i),
                        "fixed": None if f is None else _txt(f)}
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
            **pkg_fields(e.package),
            "version": _txt(d.packages[e.package]),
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

    # ---- releases and yanks ----------------------------------------------------------------

    def check_release(self, a: dict) -> None:
        if (a["package"], a["version"]) in self.released:
            pkg = a["package"]
            raise ApiError(409, "already_released",
                           f"{pkg[0]} {pkg[1]} {_txt(a['version'])} is already released")

    def _add_release(self, pkg, v, day) -> None:
        self.released[(pkg, v)] = v
        bisect.insort(self.releases.setdefault(pkg, []), v)
        self.release_log.append((pkg, v, day))

    def apply_release(self, a: dict) -> dict:
        pkg, v, day = a["package"], a["version"], a["day"]
        self._add_release(pkg, v, day)
        self._accept(day)
        return {"release": dict(pkg_fields(pkg), version=_txt(v), day=day)}

    def check_yank(self, a: dict) -> None:
        pkg, v = a["package"], a["version"]
        if (pkg, v) not in self.released:
            raise ApiError(409, "unknown_release",
                           f"{pkg[0]} {pkg[1]} {_txt(v)} has not been released")
        if (pkg, v) in self.yanked:
            raise ApiError(409, "already_yanked", f"{pkg[0]} {pkg[1]} {_txt(v)} is yanked")

    def apply_yank(self, a: dict) -> dict:
        pkg, day = a["package"], a["day"]
        rel = self.released[(pkg, a["version"])]
        self.yanked.add((pkg, rel))
        self.yank_log.append((pkg, rel, day))
        self._accept(day)
        return {"yank": dict(pkg_fields(pkg), version=_txt(rel), day=day)}

    # ---- advisories ------------------------------------------------------------------------

    def check_advisory(self, a: dict) -> None:
        if a["advisory_id"] in self.advisories:
            raise ApiError(409, "already_exists", f"advisory {a['advisory_id']} exists")

    def apply_advisory(self, a: dict) -> dict:
        day = a["day"]
        adv = Advisory(a["advisory_id"], a["package"], tuple(a["ranges"]), a["severity"],
                       a["likelihood"], day, None)
        self._add_advisory(adv)
        for did in sorted(self.deps_by_pkg.get(adv.package, ())):
            if domain.in_ranges(self.deployments[did].packages[adv.package], adv.ranges):
                self._open(did, adv, day)
        self._accept(day)
        return {"advisory": self.advisory_record(adv)}

    def _add_advisory(self, adv: Advisory) -> None:
        self.advisories[adv.advisory_id] = adv
        self.adv_order.append(adv.advisory_id)
        self.adv_by_pkg.setdefault(adv.package, []).append(adv.advisory_id)

    def check_exploit(self, aid: str, a: dict) -> None:
        if self.advisories[aid].exploited_day is not None:
            raise ApiError(409, "already_exploited", f"advisory {aid} is already exploited")

    def apply_exploit(self, aid: str, a: dict) -> dict:
        adv = replace(self.advisories[aid], exploited_day=a["day"])
        self.advisories[aid] = adv
        self._accept(a["day"])
        return {"advisory": self.advisory_record(adv)}

    # ---- scans, changes and freezes --------------------------------------------------------

    def check_scan(self, did: str, a: dict) -> None:
        for pkg, v in a["packages"].items():
            if (pkg, v) not in self.released:
                raise ApiError(409, "unknown_release",
                               f"{pkg[0]} {pkg[1]} {_txt(v)} has not been released")

    def apply_scan(self, did: str, a: dict) -> dict:
        day = a["day"]
        new = dict(a["packages"])
        old_dep = self.deployments[did]
        old = old_dep.packages
        changed = sorted(p for p in set(old) | set(new) if old.get(p) != new.get(p))
        self.deployments[did] = replace(old_dep, packages=new)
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
        self.deployments[did] = replace(d, criticality=crit, windows=wins)
        self._accept(a["day"])
        return {"deployment": self.deployment_record(did)}

    def check_freeze(self, a: dict, team: Optional[str]) -> None:
        d = self.deployments.get(a["deployment_id"])
        if d is None or (team is not None and d.team_id != team):
            raise not_found(f"deployment {a['deployment_id']} not found")

    def apply_freeze(self, a: dict) -> dict:
        did = a["deployment_id"]
        d = self.deployments[did]
        self.deployments[did] = replace(d, freezes=tuple(d.freezes) + ((a["from"], a["until"]),))
        self.freeze_log.append((did, a["from"], a["until"], a["day"]))
        self._accept(a["day"])
        return {"freeze": {"deployment_id": did, "from": a["from"], "until": a["until"],
                           "day": a["day"]}}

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
            yanked=frozenset(self.yanked),
        )

    def apply_plan(self, a: dict) -> dict:
        """a = {"day", "slots", "upgrades": [[deployment_id, ecosystem, package, text], ...]}"""
        plan = {"day": a["day"], "slots": a["slots"],
                "upgrades": [{"deployment_id": d, "ecosystem": e, "package": p, "version": v}
                             for d, e, p, v in a["upgrades"]]}
        self.plans[a["day"]] = a["slots"]
        self._accept(a["day"])
        return {"plan": plan}

    # ---- reads -----------------------------------------------------------------------------

    def list_exposures(self, team: Optional[str], deployment_id: Optional[str],
                       limit: int, after: Optional[tuple[str, str]],
                       ecosystem: Optional[str] = None) -> dict:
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
                e = self.open[(did, aids[j])]
                j += 1
                if ecosystem is not None and e.package[0] != ecosystem:
                    continue
                if len(out) == limit:
                    has_more = True
                    break
                out.append(self.exposure_record(e))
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

    def idem_put(self, caller: str, key: str, rec) -> None:
        """rec = (method, path, body_canonical, status, response_text)"""
        self.idem[(caller, key)] = tuple(rec)

    # ---- transfer --------------------------------------------------------------------------

    def to_doc(self) -> dict:
        """The state as plain JSON (format 2: packages carry their ecosystem)."""
        def pv(pkg, v):
            return [pkg[0], pkg[1], _txt(v)]

        return {
            "max_day": self.max_day,
            "teams": list(self.team_ids),
            "token_of": dict(self.token_of),
            "used_tokens": sorted(self.used_tokens),
            "deployments": [
                [d.deployment_id, d.team_id, d.criticality, list(d.windows),
                 [pv(p, v) for p, v in sorted(d.packages.items())], self.last_scan[did],
                 [list(f) for f in d.freezes]]
                for did, d in self.deployments.items()],
            "releases": [pv(p, v) + [day] for p, v, day in self.release_log],
            "yanks": [pv(p, v) + [day] for p, v, day in self.yank_log],
            "freezes": [list(f) for f in self.freeze_log],
            "advisories": [
                [a.advisory_id, a.package[0], a.package[1],
                 [[None if i is None else _txt(i), None if f is None else _txt(f)]
                  for i, f in a.ranges],
                 a.severity, a.likelihood, a.published_day, a.exploited_day]
                for a in (self.advisories[x] for x in self.adv_order)],
            "exposures": [[e.deployment_id, e.advisory_id, e.opened_day, e.fix_by]
                          for _, e in sorted(self.open.items())],
            "plans": [[d, self.plans[d]] for d in sorted(self.plans)],
            "idem": [[c, k, *rec] for (c, k), rec in self.idem.items()],
        }

    @classmethod
    def from_doc(cls, doc: dict) -> "State":
        """Rebuild from to_doc(). Raises on any inconsistency (the caller maps it to 422)."""
        def pv(e, n, t):
            return (_eco(e), _str(n)), domain.parse_version(e, _str(t))

        s = cls()
        s.max_day = _int(doc["max_day"])
        for tid in doc["teams"]:
            s._add_team(_str(tid))
        _load_tokens(s, doc)
        for did, tid, crit, wins, pkgs, last, freezes in doc["deployments"]:
            if tid not in s.team_set:
                raise ValueError("deployment of an unknown team")
            packages = dict(pv(*x) for x in pkgs)
            s._add_deployment(_str(did), tid, _int(crit), tuple(_int(w) for w in wins),
                              packages, tuple((_int(f), _int(u)) for f, u in freezes),
                              None if last is None else _int(last))
        s._sort_deployments()
        for e, n, t, day in doc["releases"]:
            pkg, v = pv(e, n, t)
            s._add_release(pkg, v, _int(day))
        for e, n, t, day in doc["yanks"]:
            pkg, v = pv(e, n, t)
            rel = s.released[(pkg, v)]
            s.yanked.add((pkg, rel))
            s.yank_log.append((pkg, rel, _int(day)))
        for did, frm, until, day in doc["freezes"]:
            if did not in s.deployments:
                raise ValueError("freeze of an unknown deployment")
            s.freeze_log.append((did, _int(frm), _int(until), _int(day)))
        for aid, eco, name, ranges, sev, lik, pub, expl in doc["advisories"]:
            rs = tuple((None if i is None else domain.parse_version(eco, i),
                        None if f is None else domain.parse_version(eco, f))
                       for i, f in ranges)
            s._add_advisory(Advisory(_str(aid), (_eco(eco), _str(name)), rs, _int(sev),
                                     _int(lik), _int(pub),
                                     None if expl is None else _int(expl)))
        _load_rest(s, doc)
        return s

    @classmethod
    def from_doc_v1(cls, doc: dict) -> "State":
        """Rebuild from a stage-1 service's state document: every package is in `plain`,
        no yanks and no freezes. Stored responses stay exactly as the stage-1 service sent
        them."""
        def pv(n, t):
            return ("plain", _str(n)), domain.parse_version("plain", _str(t))

        s = cls()
        s.max_day = _int(doc["max_day"])
        for tid in doc["teams"]:
            s._add_team(_str(tid))
        _load_tokens(s, doc)
        for did, tid, crit, wins, pkgs, last in doc["deployments"]:
            if tid not in s.team_set:
                raise ValueError("deployment of an unknown team")
            packages = dict(pv(*x) for x in pkgs)
            s._add_deployment(_str(did), tid, _int(crit), tuple(_int(w) for w in wins),
                              packages, (), None if last is None else _int(last))
        s._sort_deployments()
        for n, t, day in doc["releases"]:
            pkg, v = pv(n, t)
            s._add_release(pkg, v, _int(day))
        for aid, name, ranges, sev, lik, pub, expl in doc["advisories"]:
            rs = tuple((None if i is None else domain.parse_version("plain", i),
                        None if f is None else domain.parse_version("plain", f))
                       for i, f in ranges)
            s._add_advisory(Advisory(_str(aid), ("plain", _str(name)), rs, _int(sev),
                                     _int(lik), _int(pub),
                                     None if expl is None else _int(expl)))
        plans = [[plan["day"], plan["slots"]] for plan in doc["plans"]]
        _load_rest(s, dict(doc, plans=plans))
        return s


def _load_tokens(s: State, doc: dict) -> None:
    for caller, tok in doc["token_of"].items():
        _str(caller), _str(tok)
        s.token_of[caller] = tok
        s.caller_of[tok] = caller
    s.used_tokens = set(_str(t) for t in doc["used_tokens"])


def _load_rest(s: State, doc: dict) -> None:
    for did, aid, opened, fix_by in doc["exposures"]:
        a = s.advisories[aid]
        if a.package not in s.deployments[did].packages:
            raise ValueError("exposure on a package the deployment does not run")
        s.open[(did, aid)] = Exposure(did, aid, a.package, _int(opened), _int(fix_by))
        s.dep_open[did].append(aid)
    for did in s.dep_open:
        s.dep_open[did].sort()
    for d, slots in doc["plans"]:
        s.plans[_int(d)] = _int(slots)
    for c, k, *rec in doc["idem"]:
        if len(rec) != 5:
            raise ValueError("bad idempotency record")
        s.idem[(_str(c), _str(k))] = tuple(rec)


def _int(x) -> int:
    if type(x) is not int:
        raise ValueError("expected an integer")
    return x


def _str(x) -> str:
    if not isinstance(x, str):
        raise ValueError("expected a string")
    return x


def _eco(x) -> str:
    if x not in domain.ECOSYSTEMS:
        raise ValueError("unknown ecosystem")
    return x
