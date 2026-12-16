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
        # stage 3: requirements between packages
        self.requires: dict[tuple, tuple] = {}   # (package, version) -> requirements
        # stage 3: the past (reading as_of). Days only move forward, so the fleet at the end
        # of a day d < max_day is the state just before the first request with a later day.
        self.floor = 0                            # lowest as_of (an older export's last day)
        self.ivals: dict[str, list] = {}          # deployment -> [aid, opened, fix_by, closed]
        self.open_iv: dict[tuple, list] = {}      # (deployment, aid) -> its open interval
        self.crit_days: dict[str, list] = {}      # deployment -> days of criticality/windows
        self.crit_vals: dict[str, list] = {}      # ... and the (criticality, windows) from then
        self.scan_days: dict[str, list] = {}      # deployment -> days of its scans
        self.scan_vals: dict[str, list] = {}      # ... and the packages each reported
        self.epochs: list[tuple] = []             # closed days: (start, end, summary stats)
        self.epoch_ends: list[int] = []
        self._via_cache: dict[int, tuple] = {}
        self._past_cache: dict[tuple, list] = {}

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
        s._init_history()
        return s

    def _init_history(self) -> None:
        """History from the state as it is now: valid from `floor` on."""
        for did, d in self.deployments.items():
            self.crit_days[did] = [0]
            self.crit_vals[did] = [(d.criticality, tuple(d.windows))]
            last = self.last_scan[did]
            self.scan_days[did] = [] if last is None else [last]
            self.scan_vals[did] = [] if last is None else [d.packages]
        for key, e in self.open.items():
            iv = [e.advisory_id, e.opened_day, e.fix_by, None]
            self.ivals[e.deployment_id].append(iv)
            self.open_iv[key] = iv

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
        self.ivals[did] = []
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

    def deployment_record(self, did: str, as_of: Optional[int] = None) -> dict:
        d = self.deployments[did]
        crit, wins, packages, last = d.criticality, d.windows, d.packages, self.last_scan[did]
        if as_of is not None and as_of < self.max_day:
            crit, wins = self.crit_vals[did][bisect.bisect_right(self.crit_days[did], as_of) - 1]
            packages, last = self._packages_at(did, as_of)
        return {
            "deployment_id": d.deployment_id,
            "team_id": d.team_id,
            "criticality": crit,
            "windows": list(wins),
            "packages": [dict(pkg_fields(p), version=_txt(packages[p]))
                         for p in sorted(packages)],
            "last_scan_day": last,
        }

    def _packages_at(self, did: str, day: int):
        """What the deployment's latest scan up to `day` reported, and that scan's day."""
        i = bisect.bisect_right(self.scan_days[did], day) - 1
        if i < 0:
            return {}, None
        return self.scan_vals[did][i], self.scan_days[did][i]

    def _via(self, packages) -> dict:
        """package -> its `via` names, for a deployment running `packages` (cached: a
        packages mapping is never changed once a scan has stored it)."""
        got = self._via_cache.get(id(packages))
        if got is None or got[0] is not packages:
            if len(self._via_cache) > 20000:
                self._via_cache.clear()
            got = (packages, domain.via_all(packages, self.requires))
            self._via_cache[id(packages)] = got
        return got[1]

    def release_record(self, pkg, v, day) -> dict:
        return {"release": dict(pkg_fields(pkg), version=_txt(v), day=day,
                                requires=[{"package": r[1],
                                           "range": {"introduced": _vt(rng[0][0]),
                                                     "fixed": _vt(rng[0][1])}}
                                          for r, rng in self.requires.get((pkg, v), ())])}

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
        packages = self.deployments[e.deployment_id].packages
        return self._exposure_record(e.deployment_id, e.advisory_id, e.opened_day, e.fix_by,
                                     packages, self.max_day)

    def _exposure_record(self, did, aid, opened, fix_by, packages, day) -> dict:
        a = self.advisories[aid]
        pkg = a.package
        return {
            "deployment_id": did,
            "advisory_id": aid,
            **pkg_fields(pkg),
            "version": _txt(packages[pkg]),
            "via": self._via(packages).get(pkg, []),
            "opened_day": opened,
            "fix_by": fix_by,
            "exploited": a.exploited_day is not None and a.exploited_day <= day,
            "overdue": day > fix_by,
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

    def _begin(self, day: int) -> None:
        """Called first by every change: a later day closes the days before it."""
        if day > self.max_day:
            self.epochs.append((self.max_day, day - 1) + self._stats())
            self.epoch_ends.append(day - 1)

    def _stats(self) -> tuple:
        """The open exposures summed for the summary of any day until the next change:
        (open, exploited open, base weight, fix_by keys, counts and weights before each)."""
        groups: dict[int, list] = {}
        nexp = total = 0
        deps, advs = self.deployments, self.advisories
        for (did, aid), e in self.open.items():
            a = advs[aid]
            w = deps[did].criticality * a.severity
            if a.exploited_day is not None:
                w *= 10
                nexp += 1
            total += w
            g = groups.get(e.fix_by)
            if g is None:
                groups[e.fix_by] = [1, w]
            else:
                g[0] += 1
                g[1] += w
        keys = sorted(groups)
        cnt, wsum = [0], [0]
        for k in keys:
            cnt.append(cnt[-1] + groups[k][0])
            wsum.append(wsum[-1] + groups[k][1])
        return (len(self.open), nexp, total, keys, cnt, wsum)

    # ---- exposures -------------------------------------------------------------------------

    def _open(self, did: str, a: Advisory, day: int) -> None:
        key = (did, a.advisory_id)
        if key in self.open:
            return
        fix_by = domain.fix_by_for(a.severity, day)
        self.open[key] = Exposure(did, a.advisory_id, a.package, day, fix_by)
        bisect.insort(self.dep_open[did], a.advisory_id)
        iv = [a.advisory_id, day, fix_by, None]
        self.ivals[did].append(iv)
        self.open_iv[key] = iv

    def _close(self, did: str, aid: str, day: int) -> None:
        if self.open.pop((did, aid), None) is None:
            return
        self.open_iv.pop((did, aid))[3] = day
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

    def _add_release(self, pkg, v, day, reqs=()) -> None:
        self.released[(pkg, v)] = v
        bisect.insort(self.releases.setdefault(pkg, []), v)
        self.release_log.append((pkg, v, day))
        if reqs:
            self.requires[(pkg, v)] = tuple(reqs)

    def apply_release(self, a: dict) -> dict:
        pkg, v, day = a["package"], a["version"], a["day"]
        self._begin(day)
        self._add_release(pkg, v, day, a.get("requires", ()))
        self._accept(day)
        return self.release_record(pkg, v, day)

    def check_yank(self, a: dict) -> None:
        pkg, v = a["package"], a["version"]
        if (pkg, v) not in self.released:
            raise ApiError(409, "unknown_release",
                           f"{pkg[0]} {pkg[1]} {_txt(v)} has not been released")
        if (pkg, v) in self.yanked:
            raise ApiError(409, "already_yanked", f"{pkg[0]} {pkg[1]} {_txt(v)} is yanked")

    def apply_yank(self, a: dict) -> dict:
        pkg, day = a["package"], a["day"]
        self._begin(day)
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
        self._begin(day)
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
        self._begin(a["day"])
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
        self._begin(day)
        new = dict(a["packages"])
        _hist_put(self.scan_days[did], self.scan_vals[did], day, new)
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
                    self._close(did, aid, day)
        self._accept(day)
        return {"deployment": self.deployment_record(did)}

    def apply_change(self, did: str, a: dict) -> dict:
        d = self.deployments[did]
        crit = d.criticality if a["criticality"] is None else a["criticality"]
        wins = d.windows if a["windows"] is None else tuple(a["windows"])
        self._begin(a["day"])
        self.deployments[did] = replace(d, criticality=crit, windows=wins)
        _hist_put(self.crit_days[did], self.crit_vals[did], a["day"], (crit, tuple(wins)))
        self._accept(a["day"])
        return {"deployment": self.deployment_record(did)}

    def check_freeze(self, a: dict, team: Optional[str]) -> None:
        d = self.deployments.get(a["deployment_id"])
        if d is None or (team is not None and d.team_id != team):
            raise not_found(f"deployment {a['deployment_id']} not found")

    def apply_freeze(self, a: dict) -> dict:
        self._begin(a["day"])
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
        self._begin(a["day"])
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
            requires=self.requires,
        )

    def apply_plan(self, a: dict) -> dict:
        """a = {"day", "slots", "upgrades": [[deployment_id, ecosystem, package, text], ...]}"""
        self._begin(a["day"])
        plan = {"day": a["day"], "slots": a["slots"],
                "upgrades": [{"deployment_id": d, "ecosystem": e, "package": p, "version": v}
                             for d, e, p, v in a["upgrades"]]}
        self.plans[a["day"]] = a["slots"]
        self._accept(a["day"])
        return {"plan": plan}

    # ---- reads -----------------------------------------------------------------------------

    def list_exposures(self, team: Optional[str], deployment_id: Optional[str],
                       limit: int, after: Optional[tuple[str, str]],
                       ecosystem: Optional[str] = None, as_of: Optional[int] = None) -> dict:
        if as_of is not None and as_of < self.max_day:
            return self._list_past(team, deployment_id, limit, after, ecosystem, as_of)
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

    def _open_at(self, did: str, day: int) -> list:
        """The deployment's intervals open at the end of `day` (< max_day), by advisory id."""
        key = (did, day)
        got = self._past_cache.get(key)
        if got is None:
            got = sorted((iv for iv in self.ivals[did]
                          if iv[1] <= day and (iv[3] is None or iv[3] > day)),
                         key=lambda iv: iv[0])
            if len(self._past_cache) > 50000:
                self._past_cache.clear()
            self._past_cache[key] = got
        return got

    def _list_past(self, team, deployment_id, limit, after, ecosystem, day) -> dict:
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
        advs = self.advisories
        for i in range(start, len(dep_ids)):
            did = dep_ids[i]
            ivs = self._open_at(did, day)
            if not ivs:
                continue
            j = 0
            if after is not None and did == after[0]:
                j = bisect.bisect_right([iv[0] for iv in ivs], after[1])
            packages = None
            while j < len(ivs):
                iv = ivs[j]
                j += 1
                if ecosystem is not None and advs[iv[0]].package[0] != ecosystem:
                    continue
                if len(out) == limit:
                    has_more = True
                    break
                if packages is None:
                    packages = self._packages_at(did, day)[0]
                out.append(self._exposure_record(did, iv[0], iv[1], iv[2], packages, day))
            if has_more:
                break
        return {"exposures": out, "has_more": has_more}

    def summary(self, as_of: Optional[int] = None) -> dict:
        if as_of is not None and as_of < self.max_day:
            k = bisect.bisect_left(self.epoch_ends, as_of)
            start, end, n, nexp, total, keys, cnt, wsum = self.epochs[k]
            i = bisect.bisect_left(keys, as_of)   # fix_by < as_of: overdue that day
            return {"day": as_of, "open_exposures": n, "overdue": cnt[i],
                    "exploited_open": nexp, "risk": total + 4 * wsum[i]}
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
        """The state as plain JSON (format 3: release requirements and the history that
        `as_of` reads)."""
        def pv(pkg, v):
            return [pkg[0], pkg[1], _txt(v)]

        def reqs(pkg, v):
            return [[r[1], _vt(rng[0][0]), _vt(rng[0][1])]
                    for r, rng in self.requires.get((pkg, v), ())]

        return {
            "max_day": self.max_day,
            "floor": self.floor,
            "teams": list(self.team_ids),
            "token_of": dict(self.token_of),
            "used_tokens": sorted(self.used_tokens),
            "deployments": [
                [d.deployment_id, d.team_id, d.criticality, list(d.windows),
                 [pv(p, v) for p, v in sorted(d.packages.items())], self.last_scan[did],
                 [list(f) for f in d.freezes]]
                for did, d in self.deployments.items()],
            "releases": [pv(p, v) + [day, reqs(p, v)] for p, v, day in self.release_log],
            "yanks": [pv(p, v) + [day] for p, v, day in self.yank_log],
            "freezes": [list(f) for f in self.freeze_log],
            "advisories": [
                [a.advisory_id, a.package[0], a.package[1],
                 [[None if i is None else _txt(i), None if f is None else _txt(f)]
                  for i, f in a.ranges],
                 a.severity, a.likelihood, a.published_day, a.exploited_day]
                for a in (self.advisories[x] for x in self.adv_order)],
            "plans": [[d, self.plans[d]] for d in sorted(self.plans)],
            "idem": [[c, k, *rec] for (c, k), rec in self.idem.items()],
            "history": {
                "intervals": [[did, *iv] for did in self.dep_order for iv in self.ivals[did]],
                "settings": [[did, day, c, list(w)] for did in self.dep_order
                             for day, (c, w) in zip(self.crit_days[did], self.crit_vals[did])],
                "scans": [[did, day, [pv(p, v) for p, v in sorted(pk.items())]]
                          for did in self.dep_order
                          for day, pk in zip(self.scan_days[did], self.scan_vals[did])],
                "epochs": [[st, en, n, nexp, tot, [[k, cnt[x + 1] - cnt[x],
                                                    ws[x + 1] - ws[x]]
                                                   for x, k in enumerate(keys)]]
                           for st, en, n, nexp, tot, keys, cnt, ws in self.epochs],
            },
        }

    @classmethod
    def from_doc(cls, doc: dict) -> "State":
        """Rebuild from to_doc(). Raises on any inconsistency (the caller maps it to 422)."""
        s = _load_common(cls(), doc, with_requires=True)
        s.floor = _int(doc["floor"])
        if not 0 <= s.floor <= s.max_day:
            raise ValueError("bad floor")
        h = doc["history"]
        for did, aid, opened, fix_by, closed in h["intervals"]:
            if did not in s.deployments or aid not in s.advisories:
                raise ValueError("interval of an unknown deployment or advisory")
            iv = [aid, _int(opened), _int(fix_by), None if closed is None else _int(closed)]
            s.ivals[did].append(iv)
            if closed is None:
                key = (did, aid)
                if key in s.open_iv:
                    raise ValueError("two open intervals")
                a = s.advisories[aid]
                if a.package not in s.deployments[did].packages:
                    raise ValueError("exposure on a package the deployment does not run")
                s.open_iv[key] = iv
                s.open[key] = Exposure(did, aid, a.package, iv[1], iv[2])
                s.dep_open[did].append(aid)
        for did in s.dep_open:
            s.dep_open[did].sort()
        for did in s.deployments:
            s.crit_days[did], s.crit_vals[did] = [], []
            s.scan_days[did], s.scan_vals[did] = [], []
        for did, day, c, w in h["settings"]:
            _hist_put(s.crit_days[did], s.crit_vals[did], _int(day),
                      (_int(c), tuple(_int(x) for x in w)))
        for did, day, pkgs in h["scans"]:
            packages = {}
            for e, n, t in pkgs:
                packages[(_eco(e), _str(n))] = domain.parse_version(e, _str(t))
            _hist_put(s.scan_days[did], s.scan_vals[did], _int(day), packages)
        for did, d in s.deployments.items():
            if not s.crit_days[did] or s.crit_vals[did][-1] != (d.criticality, d.windows):
                raise ValueError("settings history does not end at the deployment")
            if s.scan_vals[did]:
                if s.scan_vals[did][-1] != d.packages:
                    raise ValueError("scan history does not end at the deployment")
                s.deployments[did] = replace(d, packages=s.scan_vals[did][-1])
        prev = s.floor
        for st, en, n, nexp, tot, groups in h["epochs"]:
            if _int(st) != prev or _int(en) < st:
                raise ValueError("epochs do not cover the days")
            prev = en + 1
            keys, cnt, ws = [], [0], [0]
            for k, c, w in groups:
                keys.append(_int(k))
                cnt.append(cnt[-1] + _int(c))
                ws.append(ws[-1] + _int(w))
            s.epochs.append((st, en, _int(n), _int(nexp), _int(tot), keys, cnt, ws))
            s.epoch_ends.append(en)
        if prev != s.max_day:
            raise ValueError("epochs do not reach the last day")
        return s

    @classmethod
    def from_doc_v2(cls, doc: dict) -> "State":
        """Rebuild from a stage-2 service's state document. Its releases require nothing,
        and its past cannot be read: as_of starts at its last day."""
        s = _load_common(cls(), doc, with_requires=False)
        exposures = doc["exposures"]
        _load_open(s, exposures)
        s.floor = s.max_day
        s._init_history()
        return s

    @classmethod
    def from_doc_v1(cls, doc: dict) -> "State":
        """Rebuild from a stage-1 service's state document: every package is in `plain`,
        no yanks and no freezes. Stored responses stay exactly as the stage-1 service sent
        them. As for stage 2, as_of starts at its last day."""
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
        _load_open(s, doc["exposures"])
        for plan in doc["plans"]:
            s.plans[_int(plan["day"])] = _int(plan["slots"])
        _load_idem(s, doc)
        s.floor = s.max_day
        s._init_history()
        return s


def _load_common(s: State, doc: dict, with_requires: bool) -> State:
    """The parts of a stage-2 or stage-3 document they share."""
    def pv(e, n, t):
        return (_eco(e), _str(n)), domain.parse_version(e, _str(t))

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
    for rel in doc["releases"]:
        if with_requires:
            e, n, t, day, rq = rel
        else:
            e, n, t, day = rel
            rq = []
        pkg, v = pv(e, n, t)
        reqs = []
        for name, intro, fixed in rq:
            r = (pkg[0], _str(name))
            reqs.append((r, ((None if intro is None else domain.parse_version(e, intro),
                              None if fixed is None else domain.parse_version(e, fixed)),)))
        s._add_release(pkg, v, _int(day), reqs)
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
    for d, slots in doc["plans"]:
        s.plans[_int(d)] = _int(slots)
    _load_idem(s, doc)
    return s


def _load_tokens(s: State, doc: dict) -> None:
    for caller, tok in doc["token_of"].items():
        _str(caller), _str(tok)
        s.token_of[caller] = tok
        s.caller_of[tok] = caller
    s.used_tokens = set(_str(t) for t in doc["used_tokens"])


def _load_open(s: State, exposures) -> None:
    for did, aid, opened, fix_by in exposures:
        a = s.advisories[aid]
        if a.package not in s.deployments[did].packages:
            raise ValueError("exposure on a package the deployment does not run")
        s.open[(did, aid)] = Exposure(did, aid, a.package, _int(opened), _int(fix_by))
        s.dep_open[did].append(aid)
    for did in s.dep_open:
        s.dep_open[did].sort()


def _load_idem(s: State, doc: dict) -> None:
    for c, k, *rec in doc["idem"]:
        if len(rec) != 5:
            raise ValueError("bad idempotency record")
        s.idem[(_str(c), _str(k))] = tuple(rec)


def _hist_put(days: list, vals: list, day: int, val) -> None:
    """Record `val` from `day` on; a later value on the same day replaces it."""
    if days and days[-1] == day:
        vals[-1] = val
    else:
        days.append(day)
        vals.append(val)


def _vt(v):
    return None if v is None else _txt(v)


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
