"""Bake-off planner, variant A (spec sections 1, 10, 11).

The loss of a quarter is the sum, over its days, of the weights of the exposures still open
after that day's plan. An upgrade done today instead of at the deployment's next window
saves the weight its exposures would carry until then. So:

1. For every deployment in its window today and every package it runs with an open
   exposure, look at every released version newer than the one it runs. Upgrading to a
   version closes the open exposures whose advisories do not contain it, keeps the others,
   and opens new exposures for advisories that contain it but are not open now.
   Versions with the same set of containing advisories behave the same, so each package's
   versions are grouped into segments once per plan.
2. Each choice is valued as  closed weight - newly opened weight, both summed over the days
   until the deployment's next window (the days the choice decides), with the overdue
   multiplier switching on after fix_by, and an expected exploitation multiplier for
   advisories not yet exploited (likelihood is per mille).
3. Per deployment and package keep the best version (ties: the most remaining weight
   closed, then the oldest version, the smallest change). Take the best choices, highest
   value first, up to `slots`. Rule 4 is kept: a choice that closes an exposure is never
   left out while slots remain, even if its value is low.

Pure and deterministic; no state between calls.
"""
from __future__ import annotations

import bisect

from .domain import Snapshot

_TOP = (float("inf"),)
# at most this many version segments are weighed per deployment and package (plus the
# newest); only matters for packages with very many releases and advisories
MAX_SEGMENTS = 64

# expected extra multiplier for an advisory that is not exploited yet: weight x (1 + 9 q),
# q = likelihood/1000 x EXPLOIT_FACTOR (chance it is exploited while the exposure lasts)
EXPLOIT_FACTOR = 0.25
# how far beyond the next window a choice is assumed to matter, in windows: 1 = only until
# the next window. Larger values favour deployments with rare windows a little more.
HORIZON_WINDOWS = 1


def _gap(day: int, windows) -> int:
    """Days from today until the deployment's next window day (1..7)."""
    ws = set(windows)
    for k in range(1, 8):
        if (day + k) % 7 in ws:
            return k
    return 7


def _span_weight(base: int, exploited: bool, fix_by: int, day: int, span: int,
                 likelihood: int) -> float:
    """Sum of an exposure's weight over days day .. day+span-1."""
    mult = 10.0 if exploited else 1.0 + 9.0 * likelihood / 1000.0 * EXPLOIT_FACTOR
    normal_days = max(0, min(span, fix_by - day + 1))  # days with d <= fix_by
    over_days = span - normal_days
    return base * mult * (normal_days + 5 * over_days)


def plan(snapshot: Snapshot, day: int, slots: int):
    if slots <= 0:
        return []
    deps = snapshot.deployments
    advs = snapshot.advisories
    releases = snapshot.releases

    # open exposures by (deployment, package)
    open_by = {}
    for e in snapshot.exposures:
        d = deps.get(e.deployment_id)
        if d is None or day % 7 not in d.windows:
            continue
        open_by.setdefault((e.deployment_id, e.package), []).append(e)
    if not open_by:
        return []

    # per package: advisories, and released versions grouped by containing-advisory set
    adv_by_pkg = {}
    for a in advs.values():
        adv_by_pkg.setdefault(a.package, []).append(a)
    seg_cache = {}

    def segments(pkg):
        s = seg_cache.get(pkg)
        if s is None:
            s = _segments(releases.get(pkg, []), adv_by_pkg.get(pkg, []))
            seg_cache[pkg] = s
        return s

    choices = []  # (closes_something, value, closed_now, did, pkg, version)
    for (did, pkg), opens in open_by.items():
        d = deps[did]
        cur = d.packages.get(pkg)
        if cur is None:
            continue
        span = _gap(day, d.windows) * HORIZON_WINDOWS
        crit = d.criticality
        open_ids = {}
        for e in opens:
            a = advs[e.advisory_id]
            ex = a.exploited_day is not None and a.exploited_day <= day
            open_ids[e.advisory_id] = (
                _span_weight(crit * a.severity, ex, e.fix_by, day, span, a.likelihood),
                crit * a.severity * (10 if ex else 1) * (5 if day > e.fix_by else 1))
        total_open = sum(w for w, _ in open_ids.values())
        total_now = sum(n for _, n in open_ids.values())
        best = None
        segs = segments(pkg)
        lo = bisect.bisect_right(segs, (cur, _TOP, _TOP)) - 1  # segment holding cur
        lo = max(lo, 0)
        cand = segs[lo:lo + MAX_SEGMENTS]
        if len(segs) - lo > MAX_SEGMENTS:
            cand.append(segs[-1])
        for first, last, ids in cand:
            if last <= cur:
                continue
            v = first if first > cur else _first_newer(releases[pkg], cur)
            kept = 0.0
            kept_now = 0
            kept_n = 0
            opened = 0.0
            for aid in ids:
                if aid in open_ids:
                    kept += open_ids[aid][0]
                    kept_now += open_ids[aid][1]
                    kept_n += 1
                else:
                    a = advs[aid]
                    ex = a.exploited_day is not None and a.exploited_day <= day
                    # a new exposure opens today with a fresh fix_by: not overdue in the span
                    opened += _span_weight(crit * a.severity, ex, 10 ** 9, day, span,
                                           a.likelihood)
            closed = total_open - kept
            closed_now = total_now - kept_now
            if kept_n == len(open_ids):
                continue  # closes nothing (rule 4 counts exposures, even weightless ones)
            value = closed - opened
            key = (value, closed_now, -_vkey(v))
            if best is None or key > best[0]:
                best = (key, v, value, closed_now)
        if best is not None:
            choices.append((best[2], best[3], did, pkg, best[1]))

    # highest value first; ties: more weight closed today, then lower ids
    choices.sort(key=lambda c: (-c[0], -c[1], c[2], c[3]))
    return [(did, pkg, v) for _, _, did, pkg, v in choices[:slots]]


def _segments(versions, alist):
    """Group sorted versions into runs with the same set of containing advisories:
    [(first version, last version, frozenset of advisory ids)]. Each range covers a
    contiguous run of the sorted versions, so one sweep over range ends does it."""
    n = len(versions)
    if n == 0:
        return []
    events = {}
    for a in alist:
        for intro, fixed in a.ranges:
            i = 0 if intro is None else bisect.bisect_left(versions, intro)
            j = n if fixed is None else bisect.bisect_left(versions, fixed)
            if i < j:
                events.setdefault(i, []).append((a.advisory_id, 1))
                events.setdefault(j, []).append((a.advisory_id, -1))
    active = {}
    out = []
    cuts = sorted(set(events) | {0, n})
    for k in range(len(cuts) - 1):
        i = cuts[k]
        for aid, delta in events.get(i, ()):
            c = active.get(aid, 0) + delta
            if c:
                active[aid] = c
            else:
                active.pop(aid, None)
        j = cuts[k + 1]
        ids = frozenset(active)
        if out and out[-1][2] == ids:
            out[-1] = (out[-1][0], versions[j - 1], ids)
        else:
            out.append((versions[i], versions[j - 1], ids))
    return out


def _first_newer(versions, cur):
    for v in versions:
        if v > cur:
            return v
    return None


def _vkey(v) -> int:
    return v[0] * 10 ** 20 + v[1] * 10 ** 10 + v[2]
