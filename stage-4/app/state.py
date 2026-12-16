"""The service's state and every operation on it (stage 1 sections 4-13, stages 2 to 4).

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
    """Stage 4: history by moment. Every accepted change gets the next sequence number; a
    moment is (day, seq), and requests are ordered by day, then by acceptance (stage 4,
    "Exposures over time"). Only scans may arrive late, so every other change is appended
    at the end of the timeline and handled incrementally; a late scan recomputes the spans
    of the deployment's packages whose versions it changes."""

    def __init__(self):
        self.max_day = 0
        self.seq = 0                              # the last sequence number given
        self.raises: list[tuple[int, int]] = []   # (day, seq) when the highest day first rose
        self.team_ids: list[str] = []
        self.team_set: set[str] = set()
        self.token_of: dict[str, str] = {}       # caller -> current token
        self.caller_of: dict[str, str] = {}      # current token -> caller
        self.used_tokens: set[str] = set()       # every token ever held
        self.deployments: dict[str, Deployment] = {}   # packages: what runs now
        self.dep_order: list[str] = []           # all deployment ids, sorted
        self.team_deps: dict[str, list[str]] = {}  # team -> its deployment ids, sorted
        self.releases: dict[tuple, list] = {}    # package -> released versions, sorted
        self.released: dict[tuple, object] = {}  # (package, version) -> version as released
        self.release_log: list[tuple] = []       # (package, version as released, day)
        self.yanked: set[tuple] = set()          # (package, version)
        self.yank_log: list[tuple] = []          # (package, version as released, day)
        self.freeze_log: list[tuple] = []        # (deployment_id, from, until, day)
        self.advisories: dict[str, Advisory] = {}   # current values
        self.adv_order: list[str] = []           # publication order
        self.adv_by_pkg: dict[tuple, list[str]] = {}
        self.deps_by_pkg: dict[tuple, set[str]] = {}   # package -> deployments running it now
        self.plans: dict[int, int] = {}          # day -> slots
        self.plan_ups: dict[int, list] = {}      # day -> [[did, pkg, version, seq, done]]
        self.pending: dict[str, list] = {}       # deployment -> its plan items not yet done
        self.idem: dict[tuple[str, str], tuple] = {}  # (caller, key) -> record
        self.requires: dict[tuple, tuple] = {}   # (package, version) -> requirements
        self.version = 0                          # bumps on every change (caches)
        # history by moment
        self.scans: dict[str, list] = {}          # deployment -> [(day, seq, packages)]
        self.vt: dict[tuple, list] = {}           # (deployment, package) -> [(day, seq, version
                                                  # or None)] at each change of what runs
        self.revs: dict[str, list] = {}           # advisory -> [(day, seq, ranges or None when
                                                  # withdrawn, severity)], first = publication
        self.flags: dict[str, tuple] = {}         # advisory -> (seq, exploited_day)
        self.accepts: dict[tuple, list] = {}      # (deployment, advisory) -> [(from, until, seq)]
        self.crit_days: dict[str, list] = {}      # deployment -> days of criticality/windows
        self.crit_vals: dict[str, list] = {}      # ... and the (criticality, windows) from then
        self.runs: dict[tuple, list] = {}         # (deployment, advisory) -> spans
                                                  # [open day, open seq, close day, close seq]
        self.dep_aids: dict[str, set] = {}        # deployment -> advisories with any span
        self.late: dict[str, list] = {}           # deployment -> [(day, seq)] of late scans
        self.open: dict[tuple[str, str], int] = {}   # open now: (deployment, advisory) -> opened
        self.dep_open: dict[str, list[str]] = {}  # deployment -> sorted advisory ids open now
        # imports: reads and late scans start at the document's days
        self.floor = 0          # lowest as_of
        self.kfloor = 0         # lowest `known`, and the earliest day a scan may carry
        self.base_open: dict[tuple, int] = {}     # exposures open at an import: opened_day
        self.base_day: Optional[int] = None
        self._caches: dict = {}                    # cleared by every change
        self._via_cache: dict = {}
        self._past: dict = {}       # day -> {key: view}: past views, kept until a change at
                                    # or before that day (see _touch)
        self._flatc: dict = {}      # deployment -> its spans, flat (see _flat)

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
            s._add_deployment(did, tid, crit, tuple(wins), (), [(0, crit, tuple(wins))])
        s._sort_deployments()
        return s

    def _add_team(self, tid: str) -> None:
        self.team_ids.append(tid)
        self.team_set.add(tid)
        self.team_deps[tid] = []

    def _add_deployment(self, did, tid, crit, wins, freezes, settings) -> None:
        self.deployments[did] = Deployment(deployment_id=did, team_id=tid, criticality=crit,
                                           windows=tuple(wins), packages={},
                                           freezes=tuple(freezes))
        self.team_deps[tid].append(did)
        self.scans[did] = []
        self.dep_open[did] = []
        self.dep_aids[did] = set()
        self.crit_days[did] = [d for d, _c, _w in settings]
        self.crit_vals[did] = [(c, tuple(w)) for _d, c, w in settings]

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

    # ---- moments ---------------------------------------------------------------------------

    def check_day(self, day: int, scan: bool = False) -> None:
        if scan:
            low = max(self.max_day - LATE_DAYS, self.kfloor)
            if day < low:
                raise ApiError(409, "stale_time",
                               f"a scan's day must be at least {low}")
            return
        if day < self.max_day:
            raise ApiError(409, "stale_time",
                           f"day {day} is before the highest accepted day {self.max_day}")

    def _begin(self, day: int) -> int:
        """Called first by every accepted change: its sequence number."""
        self.seq += 1
        if day > self.max_day:
            self.raises.append((day, self.seq))
        self._caches.clear()
        self._touch(day)
        return self.seq

    def _past_for(self, day: int) -> dict:
        """The cache of views of `day`; all are dropped past a bound, to bound memory."""
        got = self._past.get(day)
        if got is None:
            if len(self._past) > 400 or sum(len(v) for v in self._past.values()) > 300_000:
                self._past.clear()
            got = self._past[day] = {}
        elif len(got) > 100_000:
            got.clear()
        return got

    def _touch(self, day: int) -> None:
        """A change that can alter views of `day` and later ones: drop those cached. Only a
        late scan (its day) and a flag (its `since`) reach below the highest day."""
        past = self._past
        if past:
            for d in [d for d in past if d >= day]:
                del past[d]

    def _accept(self, day: int) -> None:
        if day > self.max_day:
            self.max_day = day
        self.version += 1

    def cut(self, known: Optional[int]) -> Optional[int]:
        """Sequence numbers known at the end of day `known` are those below this (None: all):
        those accepted before the first request with a later day."""
        if known is None:
            return None
        i = bisect.bisect_right(self.raises, (known, 1 << 62))
        return self.raises[i][1] if i < len(self.raises) else None

    # ---- spans -----------------------------------------------------------------------------

    def _vt_from(self, scans, pkg) -> list:
        out = []
        cur = None
        for day, seq, pk in scans:
            v = pk.get(pkg)
            if v != cur:
                out.append((day, seq, v))
                cur = v
        return out

    def _runs_from(self, did, aid, vts) -> list:
        revs = self.revs.get(aid, ())
        out = []
        i = j = 0
        v = rng = None
        holding = False
        nv, nr = len(vts), len(revs)
        while i < nv or j < nr:
            if j < nr and (i >= nv or (revs[j][0], revs[j][1]) <= (vts[i][0], vts[i][1])):
                d, s, rng = revs[j][0], revs[j][1], revs[j][2]
                j += 1
            else:
                d, s, v = vts[i]
                i += 1
            h = rng is not None and v is not None and domain.in_ranges(v, rng)
            if h != holding:
                if h:
                    out.append([d, s, None, None])
                else:
                    out[-1][2], out[-1][3] = d, s
                holding = h
        base = self.base_open.get((did, aid))
        if base is not None:
            b = self.base_day
            for r in out:
                if r[0] <= b and (r[2] is None or r[2] > b):
                    r[0], r[1] = base, -1
                    break
        return out

    def _set_runs(self, did, aid, runs) -> None:
        self._flatc.pop(did, None)
        key = (did, aid)
        if runs:
            self.runs[key] = runs
            self.dep_aids[did].add(aid)
        else:
            self.runs.pop(key, None)
            self.dep_aids[did].discard(aid)
        now_open = bool(runs) and runs[-1][2] is None
        if now_open:
            self._mark_open(did, aid, runs[-1][0])
        else:
            self._mark_closed(did, aid)

    def _mark_open(self, did, aid, opened) -> None:
        key = (did, aid)
        if key not in self.open:
            bisect.insort(self.dep_open[did], aid)
        self.open[key] = opened

    def _mark_closed(self, did, aid) -> None:
        if self.open.pop((did, aid), None) is None:
            return
        lst = self.dep_open[did]
        i = bisect.bisect_left(lst, aid)
        if i < len(lst) and lst[i] == aid:
            del lst[i]

    def _hold(self, did, aid, day, seq, h) -> None:
        """An appended moment at which the pair holds (h) or not."""
        key = (did, aid)
        runs = self.runs.get(key)
        is_open = runs is not None and runs[-1][2] is None
        if h and not is_open:
            self._flatc.pop(did, None)
            if runs is None:
                runs = self.runs[key] = []
                self.dep_aids[did].add(aid)
            runs.append([day, seq, None, None])
            self._mark_open(did, aid, day)
        elif not h and is_open:
            self._flatc.pop(did, None)
            runs[-1][2], runs[-1][3] = day, seq
            self._mark_closed(did, aid)

    def _cur_ranges(self, aid):
        revs = self.revs.get(aid)
        return revs[-1][2] if revs else None

    def _rebuild_dep(self, did) -> None:
        """Recompute what runs and every span of the deployment from its scans (late scan)."""
        scans = self.scans[did]
        pkgs = set()
        for _d, _s, pk in scans:
            pkgs.update(pk)
        for pkg in pkgs:
            new = self._vt_from(scans, pkg)
            old = self.vt.get((did, pkg))
            if old == new:
                continue
            if new:
                self.vt[(did, pkg)] = new
            else:
                self.vt.pop((did, pkg), None)
            for aid in self.adv_by_pkg.get(pkg, ()):
                self._set_runs(did, aid, self._runs_from(did, aid, new))

    def _rebuild_all(self) -> None:
        """Every span from the scans and revisions (after an import)."""
        self.vt.clear()
        self.runs.clear()
        self.open.clear()
        self._flatc.clear()
        self._past.clear()
        for did in self.deployments:
            self.dep_open[did] = []
            self.dep_aids[did] = set()
            scans = self.scans[did]
            pkgs = set()
            for _d, _s, pk in scans:
                pkgs.update(pk)
            for pkg in pkgs:
                vts = self._vt_from(scans, pkg)
                if vts:
                    self.vt[(did, pkg)] = vts
                for aid in self.adv_by_pkg.get(pkg, ()):
                    runs = self._runs_from(did, aid, vts)
                    if runs:
                        self._set_runs(did, aid, runs)
        for did in self.deployments:
            self._sync_current(did)

    def _sync_current(self, did) -> None:
        d = self.deployments[did]
        scans = self.scans[did]
        new = scans[-1][2] if scans else {}
        for p in d.packages:
            s = self.deps_by_pkg.get(p)
            if s is not None:
                s.discard(did)
        for p in new:
            self.deps_by_pkg.setdefault(p, set()).add(did)
        self.deployments[did] = replace(d, packages=new)

    # ---- views -----------------------------------------------------------------------------

    def _filtered(self, did, cut) -> dict:
        """advisory -> spans of the deployment knowing only sequence numbers below cut, for
        the advisories whose spans that changes (the others keep self.runs). Leaving out a
        scan changes a package's timeline only where that scan's version of the package
        differs from the scan before it."""
        key = ("f", did, cut)
        got = self._caches.get(key)
        if got is None:
            full = self.scans[did]
            affected = set()
            prev = {}
            for _d, seq, pk in full:
                if seq >= cut:
                    for p in set(pk) | set(prev):
                        if pk.get(p) != prev.get(p):
                            affected.add(p)
                prev = pk
            got = {}
            if affected:
                scans = [x for x in full if x[1] < cut]
                for pkg in affected:
                    vts = self._vt_from(scans, pkg)
                    for aid in self.adv_by_pkg.get(pkg, ()):
                        got[aid] = self._runs_from(did, aid, vts)
            self._caches[key] = got
        return got

    def _flat(self, did) -> list:
        """Every span of the deployment as (open day, close day or BIG, advisory, open
        seq-free), rebuilt after a change."""
        got = self._flatc.get(did)
        if got is None:
            got = []
            runs = self.runs
            for aid in self.dep_aids[did]:
                for r in runs[(did, aid)]:
                    got.append((r[0], _BIG if r[2] is None else r[2], aid))
            self._flatc[did] = got
        return got

    def _open_at(self, did, day, cut) -> list:
        """[(advisory, opened_day)] open at the end of `day`, by advisory id."""
        cache = self._past_for(day)
        key = ("o", did, cut)
        got = cache.get(key)
        if got is not None:
            return got
        over = None
        if cut is not None:
            late = self.late.get(did)
            if late and any(s >= cut and d <= day for d, s in late):
                over = self._filtered(did, cut)
        out = [(a, s) for s, e, a in self._flat(did) if s <= day < e]
        if over:
            out = [x for x in out if x[0] not in over]
            for aid, runs in over.items():
                for r in reversed(runs):
                    if r[0] <= day:
                        if r[2] is None or r[2] > day:
                            out.append((aid, r[0]))
                        break
        out.sort()
        cache[key] = out
        return out

    def _packages_at(self, did: str, day: int, cut=None):
        """What the deployment's latest scan up to `day` reported, and that scan's day."""
        scans = self.scans[did]
        i = bisect.bisect_right(scans, (day, 1 << 62)) - 1
        while i >= 0 and cut is not None and scans[i][1] >= cut:
            i -= 1
        if i < 0:
            return {}, None
        return scans[i][2], scans[i][0]

    def _crit_at(self, did, day) -> tuple:
        return self.crit_vals[did][bisect.bisect_right(self.crit_days[did], day) - 1]

    def _sev_at(self, aid, day) -> int:
        revs = self.revs[aid]
        i = bisect.bisect_right(revs, (day, 1 << 62)) - 1
        return revs[max(i, 0)][3]

    def _exploited(self, aid, day, cut) -> bool:
        f = self.flags.get(aid)
        return f is not None and (cut is None or f[0] < cut) and f[1] <= day

    def _acc_until(self, did, aid, day, cut) -> Optional[int]:
        best = None
        for frm, until, seq in self.accepts.get((did, aid), ()):
            if frm <= day <= until and (cut is None or seq < cut):
                if best is None or until > best:
                    best = until
        return best

    def _facts(self, did, aid, opened, day, cut) -> tuple:
        """(fix_by, exploited, accepted_until, overdue, weight) of an exposure read on day."""
        sev = self._sev_at(aid, day)
        fix_by = domain.fix_by_for(sev, opened)
        exploited = self._exploited(aid, day, cut)
        acc = self._acc_until(did, aid, day, cut)
        overdue = day > fix_by and acc is None
        if acc is not None:
            w = 0
        else:
            w = self._crit_at(did, day)[0] * sev
            if exploited:
                w *= 10
            if overdue:
                w *= 5
        return fix_by, exploited, acc, overdue, w

    # ---- records ---------------------------------------------------------------------------

    def deployment_record(self, did: str, as_of: Optional[int] = None) -> dict:
        d = self.deployments[did]
        crit, wins, packages = d.criticality, d.windows, d.packages
        scans = self.scans[did]
        last = max((x[0] for x in scans), default=None)
        if as_of is not None and as_of < self.max_day:
            crit, wins = self._crit_at(did, as_of)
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

    def _via(self, packages) -> dict:
        """package -> its `via` names (cached: a scan's packages are never changed)."""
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
            "amended_day": a.amended_day,
            "withdrawn_day": a.withdrawn_day,
        }

    def _exposure_record(self, did, aid, opened, packages, day, cut) -> dict:
        a = self.advisories[aid]
        pkg = a.package
        fix_by, exploited, acc, overdue, _w = self._facts(did, aid, opened, day, cut)
        return {
            "deployment_id": did,
            "advisory_id": aid,
            **pkg_fields(pkg),
            "version": _txt(packages[pkg]),
            "via": self._via(packages).get(pkg, []),
            "opened_day": opened,
            "fix_by": fix_by,
            "exploited": exploited,
            "overdue": overdue,
            "accepted_until": acc,
        }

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
        seq = self._begin(day)
        adv = Advisory(a["advisory_id"], a["package"], tuple(a["ranges"]), a["severity"],
                       a["likelihood"], day, None)
        self._add_advisory(adv)
        self.revs[adv.advisory_id] = [(day, seq, adv.ranges, adv.severity)]
        for did in sorted(self.deps_by_pkg.get(adv.package, ())):
            v = self.deployments[did].packages[adv.package]
            if domain.in_ranges(v, adv.ranges):
                self._hold(did, adv.advisory_id, day, seq, True)
        self._accept(day)
        return {"advisory": self.advisory_record(adv)}

    def _add_advisory(self, adv: Advisory) -> None:
        self.advisories[adv.advisory_id] = adv
        self.adv_order.append(adv.advisory_id)
        self.adv_by_pkg.setdefault(adv.package, []).append(adv.advisory_id)

    def _check_not_withdrawn(self, aid) -> None:
        if self.advisories[aid].withdrawn_day is not None:
            raise ApiError(409, "withdrawn", f"advisory {aid} is withdrawn")

    def check_exploit(self, aid: str, a: dict) -> None:
        self._check_not_withdrawn(aid)
        adv = self.advisories[aid]
        if adv.exploited_day is not None:
            raise ApiError(409, "already_exploited", f"advisory {aid} is already exploited")
        if a.get("since") is not None and a["since"] < adv.published_day:
            raise ApiError(409, "before_publication",
                           f"since is before the advisory's publication on day "
                           f"{adv.published_day}")

    def apply_exploit(self, aid: str, a: dict) -> dict:
        seq = self._begin(a["day"])
        since = a["day"] if a.get("since") is None else a["since"]
        adv = replace(self.advisories[aid], exploited_day=since)
        self.advisories[aid] = adv
        self.flags[aid] = (seq, since)
        self._touch(since)
        self._accept(a["day"])
        return {"advisory": self.advisory_record(adv)}

    def check_amend(self, aid: str, a: dict) -> None:
        self._check_not_withdrawn(aid)

    def apply_amend(self, aid: str, a: dict) -> dict:
        day = a["day"]
        seq = self._begin(day)
        adv = self.advisories[aid]
        ranges = adv.ranges if a.get("ranges") is None else tuple(a["ranges"])
        sev = adv.severity if a.get("severity") is None else a["severity"]
        adv = replace(adv, ranges=ranges, severity=sev, amended_day=day)
        self.advisories[aid] = adv
        self.revs[aid].append((day, seq, ranges, sev))
        dids = set(self.deps_by_pkg.get(adv.package, ())) | \
            {d for d in self.deployments if (d, aid) in self.open}
        for did in sorted(dids):
            v = self.deployments[did].packages.get(adv.package)
            self._hold(did, aid, day, seq, v is not None and domain.in_ranges(v, ranges))
        self._accept(day)
        return {"advisory": self.advisory_record(adv)}

    def check_withdraw(self, aid: str, a: dict) -> None:
        self._check_not_withdrawn(aid)

    def apply_withdraw(self, aid: str, a: dict) -> dict:
        day = a["day"]
        seq = self._begin(day)
        adv = replace(self.advisories[aid], withdrawn_day=day)
        self.advisories[aid] = adv
        self.revs[aid].append((day, seq, None, adv.severity))
        for did in sorted(d for d in self.deployments if (d, aid) in self.open):
            self._hold(did, aid, day, seq, False)
        self._accept(day)
        return {"advisory": self.advisory_record(adv)}

    # ---- scans, changes, freezes and acceptances -------------------------------------------

    def check_scan(self, did: str, a: dict) -> None:
        for pkg, v in a["packages"].items():
            if (pkg, v) not in self.released:
                raise ApiError(409, "unknown_release",
                               f"{pkg[0]} {pkg[1]} {_txt(v)} has not been released")

    def apply_scan(self, did: str, a: dict) -> dict:
        day = a["day"]
        late = day < self.max_day
        seq = self._begin(day)
        new = dict(a["packages"])
        scans = self.scans[did]
        if not late:
            scans.append((day, seq, new))
            self._scan_outcomes(did, day, new)
            old = self.deployments[did].packages
            changed = sorted(p for p in set(old) | set(new) if old.get(p) != new.get(p))
            self._sync_current(did)
            for pkg in changed:
                v = new.get(pkg)
                self.vt.setdefault((did, pkg), []).append((day, seq, v))
                for aid in self.adv_by_pkg.get(pkg, ()):
                    rng = self._cur_ranges(aid)
                    self._hold(did, aid, day, seq,
                               rng is not None and v is not None and domain.in_ranges(v, rng))
        else:
            scans.insert(bisect.bisect_right(scans, (day, 1 << 62)), (day, seq, new))
            self._scan_outcomes(did, day, new)
            self.late.setdefault(did, []).append((day, seq))
            self._sync_current(did)
            self._rebuild_dep(did)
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

    def check_accept(self, a: dict, team: Optional[str]) -> None:
        d = self.deployments.get(a["deployment_id"])
        if d is None or (team is not None and d.team_id != team):
            raise not_found(f"deployment {a['deployment_id']} not found")
        if (a["deployment_id"], a["advisory_id"]) not in self.open:
            raise ApiError(409, "not_exposed",
                           f"deployment {a['deployment_id']} has no open exposure to "
                           f"advisory {a['advisory_id']}")

    def apply_accept(self, a: dict) -> dict:
        seq = self._begin(a["day"])
        did, aid = a["deployment_id"], a["advisory_id"]
        self.accepts.setdefault((did, aid), []).append((a["day"], a["until"], seq))
        self._accept(a["day"])
        return {"acceptance": {"deployment_id": did, "advisory_id": aid, "from": a["day"],
                               "until": a["until"]}}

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
        """What the planner sees: open exposures not accepted on the plan's day, with fix_by
        from the current severity; current advisories, withdrawn ones left out."""
        day = max(day, self.max_day)
        exposures = []
        advs = self.advisories
        for did in self.dep_order:
            for aid in self.dep_open[did]:
                if self._acc_until(did, aid, day, None) is not None:
                    continue
                a = advs[aid]
                exposures.append(Exposure(did, aid, a.package, self.open[(did, aid)],
                                          domain.fix_by_for(a.severity, self.open[(did, aid)])))
        accepted = {}
        for key, lst in self.accepts.items():
            later = tuple((f, u) for f, u, _s in lst if u > day)
            if later:
                accepted[key] = later
        return Snapshot(
            day=day,
            deployments=dict(self.deployments),
            releases={p: list(vs) for p, vs in self.releases.items()},
            advisories={k: a for k, a in advs.items() if a.withdrawn_day is None},
            exposures=exposures,
            yanked=frozenset(self.yanked),
            requires=self.requires,
            accepted=accepted,
            outcomes=self.outcomes(day),
        )

    def apply_plan(self, a: dict) -> dict:
        """a = {"day", "slots", "upgrades": [[deployment_id, ecosystem, package, text], ...]}"""
        seq = self._begin(a["day"])
        plan = {"day": a["day"], "slots": a["slots"],
                "upgrades": [{"deployment_id": d, "ecosystem": e, "package": p, "version": v}
                             for d, e, p, v in a["upgrades"]]}
        self.plans[a["day"]] = a["slots"]
        self._add_plan_ups(a["day"], seq, [
            (d, (e, p), domain.parse_version(e, v)) for d, e, p, v in a["upgrades"]])
        self._accept(a["day"])
        return {"plan": plan}

    def _add_plan_ups(self, day, seq, ups) -> None:
        items = [[d, pkg, v, seq, False, day] for d, pkg, v in ups]
        if items:
            self.plan_ups[day] = items
            for it in items:
                self.pending.setdefault(it[0], []).append(it)

    def _scan_outcomes(self, did, day, packages) -> None:
        """A scan (accepted after every plan so far) carries out the deployment's planned
        upgrades it reports, from plans of its day or earlier."""
        lst = self.pending.get(did)
        if not lst:
            return
        keep = []
        for it in lst:
            if packages.get(it[1]) == it[2] and day >= it[5]:
                it[4] = True
            else:
                keep.append(it)
        self.pending[did] = keep

    def outcomes(self, day) -> dict:
        out = {}
        for p in sorted(self.plan_ups):
            if p >= day:
                break
            per = {}
            for it in self.plan_ups[p]:
                t = self.deployments[it[0]].team_id
                n = per.setdefault(t, [0, 0])
                n[0] += 1
                n[1] += it[4]
            for t, (n, k) in per.items():
                out.setdefault(t, []).append((p, n, k))
        return {t: tuple(v) for t, v in out.items()}

    # ---- reads -----------------------------------------------------------------------------

    def list_exposures(self, team: Optional[str], deployment_id: Optional[str],
                       limit: int, after: Optional[tuple[str, str]],
                       ecosystem: Optional[str] = None, as_of: Optional[int] = None,
                       known: Optional[int] = None) -> dict:
        if deployment_id is not None:
            dep_ids = [deployment_id]
        elif team is not None:
            dep_ids = self.team_deps.get(team, [])
        else:
            dep_ids = self.dep_order
        day = self.max_day if as_of is None else as_of
        cut = self.cut(known)
        now = as_of is None or (as_of >= self.max_day and cut is None)
        start = 0
        if after is not None:
            start = bisect.bisect_left(dep_ids, after[0])
        out = []
        has_more = False
        advs = self.advisories
        for i in range(start, len(dep_ids)):
            did = dep_ids[i]
            if now:
                opened = self.open
                items = [(aid, opened[(did, aid)]) for aid in self.dep_open[did]]
            else:
                items = self._open_at(did, day, cut)
            if not items:
                continue
            j = 0
            if after is not None and did == after[0]:
                j = bisect.bisect_right([x[0] for x in items], after[1])
            packages = None
            while j < len(items):
                aid, opened_day = items[j]
                j += 1
                if ecosystem is not None and advs[aid].package[0] != ecosystem:
                    continue
                if len(out) == limit:
                    has_more = True
                    break
                if packages is None:
                    packages = self.deployments[did].packages if now else \
                        self._packages_at(did, day, cut)[0]
                out.append(self._exposure_record(did, aid, opened_day, packages, day, cut))
            if has_more:
                break
        return {"exposures": out, "has_more": has_more}

    def summary(self, as_of: Optional[int] = None, known: Optional[int] = None) -> dict:
        day = self.max_day if as_of is None else as_of
        cut = self.cut(known)
        now = as_of is None or (as_of >= self.max_day and cut is None)
        cache = self._caches if now else self._past_for(day)
        key = ("s", cut, now)
        got = cache.get(key)
        if got is not None:
            return got
        n = overdue = exploited = risk = 0
        # what every exposure read on `day` shares: severity and fix-by days per advisory,
        # flags, criticality per deployment (as _facts gives them, one at a time)
        sev = {}
        expl = {aid for aid, (q, since) in self.flags.items()
                if since <= day and (cut is None or q < cut)}
        accepts = self.accepts
        for did in self.dep_order:
            if now:
                items = [(aid, self.open[(did, aid)]) for aid in self.dep_open[did]]
            else:
                items = self._open_at(did, day, cut)
            if not items:
                continue
            crit = self._crit_at(did, day)[0]
            for aid, opened in items:
                sv = sev.get(aid)
                if sv is None:
                    v = self._sev_at(aid, day)
                    sv = sev[aid] = (v, domain.fix_by_for(v, 0))
                n += 1
                ex = aid in expl
                exploited += ex
                if accepts and (did, aid) in accepts and \
                        self._acc_until(did, aid, day, cut) is not None:
                    continue                    # accepted: weight 0, not overdue
                w = crit * sv[0]
                if ex:
                    w *= 10
                if day > opened + sv[1]:
                    overdue += 1
                    w *= 5
                risk += w
        out = {"day": day, "open_exposures": n, "overdue": overdue,
               "exploited_open": exploited, "risk": risk}
        cache[key] = out
        return out

    # ---- idempotency -----------------------------------------------------------------------

    def idem_get(self, caller: str, key: str):
        return self.idem.get((caller, key))

    def idem_put(self, caller: str, key: str, rec) -> None:
        """rec = (method, path, body_canonical, status, response_text)"""
        self.idem[(caller, key)] = tuple(rec)

    # ---- transfer --------------------------------------------------------------------------

    def to_doc(self) -> dict:
        """The state as plain JSON (format 4: history by moment)."""
        def pv(pkg, v):
            return [pkg[0], pkg[1], _txt(v)]

        def reqs(pkg, v):
            return [[r[1], _vt(rng[0][0]), _vt(rng[0][1])]
                    for r, rng in self.requires.get((pkg, v), ())]

        def rng(ranges):
            return None if ranges is None else \
                [[None if i is None else _txt(i), None if f is None else _txt(f)]
                 for i, f in ranges]

        return {
            "max_day": self.max_day,
            "seq": self.seq,
            "raises": [list(r) for r in self.raises],
            "floor": self.floor,
            "kfloor": self.kfloor,
            "base_day": self.base_day,
            "base_open": [[d, a, o] for (d, a), o in sorted(self.base_open.items())],
            "teams": list(self.team_ids),
            "token_of": dict(self.token_of),
            "used_tokens": sorted(self.used_tokens),
            "deployments": [
                [d.deployment_id, d.team_id, [list(f) for f in d.freezes],
                 [[day, c, list(w)] for day, (c, w) in zip(self.crit_days[did],
                                                           self.crit_vals[did])],
                 [[day, seq, [pv(p, v) for p, v in sorted(pk.items())]]
                  for day, seq, pk in self.scans[did]],
                 [list(x) for x in self.late.get(did, ())]]
                for did, d in self.deployments.items()],
            "releases": [pv(p, v) + [day, reqs(p, v)] for p, v, day in self.release_log],
            "yanks": [pv(p, v) + [day] for p, v, day in self.yank_log],
            "freezes": [list(f) for f in self.freeze_log],
            "advisories": [
                [a.advisory_id, a.package[0], a.package[1], a.likelihood, a.published_day,
                 [[day, seq, rng(r), sev] for day, seq, r, sev in self.revs[a.advisory_id]],
                 list(self.flags[a.advisory_id]) if a.advisory_id in self.flags else None,
                 a.amended_day, a.withdrawn_day]
                for a in (self.advisories[x] for x in self.adv_order)],
            "accepts": [[d, a, f, u, s] for (d, a), lst in sorted(self.accepts.items())
                        for f, u, s in lst],
            "plans": [[d, self.plans[d]] for d in sorted(self.plans)],
            "plan_ups": [[d, [[it[0], it[1][0], it[1][1], _txt(it[2]), it[3]]
                              for it in self.plan_ups[d]]] for d in sorted(self.plan_ups)],
            "idem": [[c, k, *rec] for (c, k), rec in self.idem.items()],
        }

    @classmethod
    def from_doc(cls, doc: dict) -> "State":
        """Rebuild from to_doc(). Raises on any inconsistency (the caller maps it to 422)."""
        s = cls()
        s.max_day = _int(doc["max_day"])
        s.seq = _int(doc["seq"])
        s.raises = [(_int(d), _int(q)) for d, q in doc["raises"]]
        s.floor = _int(doc["floor"])
        s.kfloor = _int(doc["kfloor"])
        s.base_day = None if doc["base_day"] is None else _int(doc["base_day"])
        s.base_open = {(_str(d), _str(a)): _int(o) for d, a, o in doc["base_open"]}
        for tid in doc["teams"]:
            s._add_team(_str(tid))
        _load_tokens(s, doc)
        for did, tid, freezes, settings, scans, late in doc["deployments"]:
            if tid not in s.team_set:
                raise ValueError("deployment of an unknown team")
            if not settings:
                raise ValueError("no settings")
            sets = [(_int(d), _int(c), tuple(_int(x) for x in w)) for d, c, w in settings]
            s._add_deployment(_str(did), tid, sets[-1][1], sets[-1][2],
                              tuple((_int(f), _int(u)) for f, u in freezes), sets)
            for day, seq, pkgs in scans:
                packages = {}
                for e, n, t in pkgs:
                    packages[(_eco(e), _str(n))] = domain.parse_version(e, _str(t))
                s.scans[did].append((_int(day), _int(seq), packages))
            s.late[did] = [(_int(d), _int(q)) for d, q in late]
        s._sort_deployments()
        for e, n, t, day, rq in doc["releases"]:
            pkg, v = (_eco(e), _str(n)), domain.parse_version(e, _str(t))
            reqs = []
            for name, intro, fixed in rq:
                reqs.append(((pkg[0], _str(name)),
                             ((None if intro is None else domain.parse_version(e, intro),
                               None if fixed is None else domain.parse_version(e, fixed)),)))
            s._add_release(pkg, v, _int(day), reqs)
        for e, n, t, day in doc["yanks"]:
            pkg, v = (_eco(e), _str(n)), domain.parse_version(e, _str(t))
            rel = s.released[(pkg, v)]
            s.yanked.add((pkg, rel))
            s.yank_log.append((pkg, rel, _int(day)))
        for did, frm, until, day in doc["freezes"]:
            if did not in s.deployments:
                raise ValueError("freeze of an unknown deployment")
            s.freeze_log.append((did, _int(frm), _int(until), _int(day)))
        for aid, eco, name, lik, pub, revs, flag, amended, withdrawn in doc["advisories"]:
            def pr(r):
                return None if r is None else tuple(
                    (None if i is None else domain.parse_version(eco, i),
                     None if f is None else domain.parse_version(eco, f)) for i, f in r)
            rv = [(_int(d), _int(q), pr(r), _int(sv)) for d, q, r, sv in revs]
            cur = next((r for _d, _q, r, _s in reversed(rv) if r is not None), ())
            s._add_advisory(Advisory(_str(aid), (_eco(eco), _str(name)), cur, rv[-1][3],
                                     _int(lik), _int(pub),
                                     None if flag is None else _int(flag[1]),
                                     None if amended is None else _int(amended),
                                     None if withdrawn is None else _int(withdrawn)))
            s.revs[aid] = rv
            if flag is not None:
                s.flags[aid] = (_int(flag[0]), _int(flag[1]))
        for d, a, f, u, q in doc["accepts"]:
            s.accepts.setdefault((_str(d), _str(a)), []).append((_int(f), _int(u), _int(q)))
        for d, slots in doc["plans"]:
            s.plans[_int(d)] = _int(slots)
        for d, items in doc.get("plan_ups", ()):
            for did, e, n, t, q in items:
                if did not in s.deployments:
                    raise ValueError("plan upgrade of an unknown deployment")
                it = [did, (_eco(e), _str(n)), domain.parse_version(e, _str(t)), _int(q), False,
                      _int(d)]
                s.plan_ups.setdefault(_int(d), []).append(it)
                # carried out when a scan accepted after the plan, dated on or after it,
                # reported the version
                for day, seq, pk in s.scans[did]:
                    if seq > it[3] and day >= it[5] and pk.get(it[1]) == it[2]:
                        it[4] = True
                        break
                if not it[4]:
                    s.pending.setdefault(did, []).append(it)
        _load_idem(s, doc)
        s._rebuild_all()
        return s

    # ---- older documents -------------------------------------------------------------------

    def _from_old(self, scan_hist: dict, settings: dict, open_base: dict, floor: int) -> None:
        """Finish loading an older service's document: its scans (day -> packages per
        deployment), settings and open exposures become history by moment. Reads start at
        `floor`; `known` and scans at its last day."""
        for did in self.deployments:
            self.crit_days[did] = [d for d, _c, _w in settings[did]]
            self.crit_vals[did] = [(c, tuple(w)) for _d, c, w in settings[did]]
            self.scans[did] = [(day, 0, pk) for day, pk in scan_hist.get(did, ())]
        for aid in self.adv_order:
            a = self.advisories[aid]
            self.revs[aid] = [(a.published_day, 0, a.ranges, a.severity)]
            if a.exploited_day is not None:
                self.flags[aid] = (0, a.exploited_day)
        self.base_open = dict(open_base)
        self.base_day = self.max_day
        self.floor = floor
        self.kfloor = self.max_day
        self.seq = 1
        self._rebuild_all()
        for key in open_base:
            if key not in self.open:
                raise ValueError("an open exposure the scans and advisories do not give")

    @classmethod
    def from_doc_v3(cls, doc: dict) -> "State":
        """A stage-3 service's document: no amendments, withdrawals or acceptances."""
        s = _load_common(cls(), doc, with_requires=True)
        floor = _int(doc["floor"])
        h = doc["history"]
        open_base = {}
        for did, aid, opened, fix_by, closed in h["intervals"]:
            if did not in s.deployments or aid not in s.advisories:
                raise ValueError("interval of an unknown deployment or advisory")
            if closed is None:
                open_base[(did, aid)] = _int(opened)
        settings = {did: [] for did in s.deployments}
        for did, day, c, w in h["settings"]:
            _hist_put3(settings[did], _int(day), _int(c), tuple(_int(x) for x in w))
        scan_hist = {did: [] for did in s.deployments}
        for did, day, pkgs in h["scans"]:
            packages = {}
            for e, n, t in pkgs:
                packages[(_eco(e), _str(n))] = domain.parse_version(e, _str(t))
            scan_hist[did].append((_int(day), packages))
        for did in s.deployments:
            if not settings[did]:
                d = s.deployments[did]
                settings[did] = [(0, d.criticality, d.windows)]
            scan_hist[did].sort(key=lambda x: x[0])
        s._from_old(scan_hist, settings, open_base, floor)
        return s

    @classmethod
    def from_doc_v2(cls, doc: dict) -> "State":
        """A stage-2 service's document. Its releases require nothing, and its past cannot
        be read: as_of starts at its last day."""
        s = _load_common(cls(), doc, with_requires=False)
        open_base = _open_base(s, doc["exposures"])
        s._from_old(_last_scans(s), _settings_now(s), open_base, s.max_day)
        return s

    @classmethod
    def from_doc_v1(cls, doc: dict) -> "State":
        """A stage-1 service's document: every package is in `plain`, no yanks and no
        freezes. Stored responses stay exactly as the stage-1 service sent them."""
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
            wins = tuple(_int(w) for w in wins)
            s._add_deployment(_str(did), tid, _int(crit), wins, (), [(0, _int(crit), wins)])
            s._old_scan = getattr(s, "_old_scan", {})
            s._old_scan[did] = (None if last is None else _int(last),
                                dict(pv(*x) for x in pkgs))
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
        open_base = _open_base(s, doc["exposures"])
        for plan in doc["plans"]:
            s.plans[_int(plan["day"])] = _int(plan["slots"])
        _load_idem(s, doc)
        s._from_old(_last_scans(s), _settings_now(s), open_base, s.max_day)
        return s


LATE_DAYS = 14   # a scan may be this many days older than the highest accepted day
_BIG = 1 << 62


def _load_common(s: State, doc: dict, with_requires: bool) -> State:
    """The parts of a stage-2 or stage-3 document they share."""
    def pv(e, n, t):
        return (_eco(e), _str(n)), domain.parse_version(e, _str(t))

    s.max_day = _int(doc["max_day"])
    for tid in doc["teams"]:
        s._add_team(_str(tid))
    _load_tokens(s, doc)
    s._old_scan = {}
    for did, tid, crit, wins, pkgs, last, freezes in doc["deployments"]:
        if tid not in s.team_set:
            raise ValueError("deployment of an unknown team")
        wins = tuple(_int(w) for w in wins)
        s._add_deployment(_str(did), tid, _int(crit), wins,
                          tuple((_int(f), _int(u)) for f, u in freezes),
                          [(0, _int(crit), wins)])
        s._old_scan[did] = (None if last is None else _int(last), dict(pv(*x) for x in pkgs))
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


def _last_scans(s: State) -> dict:
    """The one scan an older document without history keeps for each deployment."""
    out = {}
    for did, (last, pk) in s._old_scan.items():
        out[did] = [] if last is None else [(last, pk)]
    return out


def _settings_now(s: State) -> dict:
    return {did: [(0, d.criticality, d.windows)] for did, d in s.deployments.items()}


def _open_base(s: State, exposures) -> dict:
    out = {}
    for did, aid, opened, _fix_by in exposures:
        if did not in s.deployments or aid not in s.advisories:
            raise ValueError("exposure of an unknown deployment or advisory")
        out[(_str(did), _str(aid))] = _int(opened)
    return out


def _hist_put3(lst: list, day: int, c: int, w: tuple) -> None:
    if lst and lst[-1][0] == day:
        lst[-1] = (day, c, w)
    else:
        lst.append((day, c, w))


def _load_tokens(s: State, doc: dict) -> None:
    for caller, tok in doc["token_of"].items():
        _str(caller), _str(tok)
        s.token_of[caller] = tok
        s.caller_of[tok] = caller
    s.used_tokens = set(_str(t) for t in doc["used_tokens"])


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
