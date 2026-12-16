"""Patch plan policy for stages 3 and 4 (variant A, chosen in the stage 3 bake-off).

Stage 4, teams that do not carry out upgrades (variant B of the S4-06/S4-07 bake-off): a
team whose latest earlier plan had upgrades, none of them carried out (Snapshot.outcomes),
within AWAY_DAYS days, is "away": its exposures are left out of the snapshot this policy
scores, so other teams' upgrades take the slots first. The guard (planning.enforce) still
gets the whole snapshot and fills any slot left with allowed upgrades, the away teams'
included: rule 4 holds, and an away team only loses slots to other teams.

Stage 4: exposures accepted on the plan's day (accepted_until >= day) are left out before
anything else, as the starting policy and rule 4 leave them out. Amendments, withdrawals and
late exploits need nothing here: the snapshot carries each advisory's current ranges and
severity, exploited_day (the `since` day when given) and fix_by by the current severity.

plan(snapshot, day, slots) is pure and deterministic. It is the stage 2 variant A (expected
cost over a short horizon, segments of identical advisory membership, plain upgrades and
shared groups taken by value per slot) with what stage 3 changes:

* Requirements. A package that requires something, or that something requires, is scored per
  deployment: in each segment it moves to the newest version that rule 3 allows for that one
  upgrade on that deployment (segments with none are left out). For a shared package, the
  versions other deployments move to are candidate groups for every deployment that may take
  them.
* Sets. A fix that no single allowed upgrade gives (a library whose clients pin it below
  the fix, say) is searched for a smallest set of upgrades of its deployment that keeps the
  requirements; the set competes by value per slot (its gain, plus what its companion moves
  close or open, over the slots it takes).
* Together. Each deployment keeps its upgrades best first while the requirements hold for
  all of them together, so the plan keeps rule 3 as a whole.
* A check. When requirements exist (and the day is not huge), the stage-3 starting policy's
  plan is worked out too, and the plan that gains more by this model's costs is returned.

A cost is an exposure's expected weight over the next HORIZON days (x5 after fix-by, the
expected exploit multiplier from likelihood). Integer arithmetic throughout.
"""
from __future__ import annotations

import heapq
import sys
import time
from dataclasses import replace
from bisect import bisect_left, bisect_right

from app.domain import (Advisory, Snapshot, Version, fix_by_for, in_ranges, in_windows,
                        is_frozen)

HORIZON = 7
# shares of the planner's time: scoring stops at SCORE_SHARE (sooner when its progress
# shows it cannot finish by then, judged after PROJECT_AFTER seconds), searches for sets
# of upgrades at SET_SHARE; the guard's repair and fill use the rest
SCORE_SHARE = 0.6
SET_SHARE = 0.7
PROJECT_AFTER = 0.03
# a day too large to score is planned by the starting policy, its set searches stopping at
# FALLBACK_SHARE (the guard gives them SET_MIN_SECONDS at least)
FALLBACK_SHARE = 0.4
# about what the guard needs per open exposure to repair and fill a scored plan
GUARD_SECONDS_PER_EXPOSURE = 1.5e-6
EXPLOIT_T = 30


def _multiplier_sum(a: Advisory, day: int, first: int, last: int) -> int:
    """Sum over k in [first, last) of the expected exploited multiplier on day + k,
    times 1000 * EXPLOIT_T (kept in integers)."""
    if last <= first:
        return 0
    T = EXPLOIT_T
    if a.exploited_day is not None and a.exploited_day <= day:
        return 10000 * T * (last - first)
    total = 1000 * T * (last - first)
    lik = a.likelihood
    if lik <= 0:
        return total
    # The term for k is 1000T + min(9000T, 9 * lik * k); it reaches the cap at k = kcap.
    kcap = -(-1000 * T // lik)
    lo, hi = first, min(last, kcap)
    if hi > lo:
        total += 9 * lik * (lo + hi - 1) * (hi - lo) // 2
    lo = max(first, kcap)
    if last > lo:
        total += 9000 * T * (last - lo)
    return total


def _cost(rate: int, a: Advisory, day: int, fix_by: int) -> int:
    """Expected weight summed over days day .. day + HORIZON - 1, with rate =
    criticality x severity: x5 on days after fix_by, and the expected exploited multiplier."""
    overdue_from = min(max(0, fix_by + 1 - day), HORIZON)
    return rate * (_multiplier_sum(a, day, 0, HORIZON)
                   + 4 * _multiplier_sum(a, day, overdue_from, HORIZON))


class _Package:
    """A package's sorted releases split into segments of identical advisory membership.

    starts[j] is the index in `versions` where segment j begins; it ends where segment j + 1
    begins (or at the end). enters[j] / leaves[j] list the advisories that start / stop
    containing the versions when moving from segment j - 1 into segment j.
    """

    def __init__(self, versions: list[Version], advs: list[Advisory]):
        self.versions = versions
        self.advs = advs
        n = len(versions)
        delta: dict[int, list[tuple[str, int]]] = {}
        for a in advs:
            for introduced, fixed in a.ranges:
                lo = 0 if introduced is None else bisect_left(versions, introduced)
                hi = n if fixed is None else bisect_left(versions, fixed)
                if lo < hi:
                    delta.setdefault(lo, []).append((a.advisory_id, 1))
                    delta.setdefault(hi, []).append((a.advisory_id, -1))
        self.starts: list[int] = []
        self.enters: list[list[str]] = []
        self.leaves: list[list[str]] = []
        count: dict[str, int] = {}
        for b in sorted(set(delta) | {0}):
            if b >= n:
                break
            changes = delta.get(b, ())
            was_in = {aid: count.get(aid, 0) > 0 for aid, _ in changes}
            for aid, d in changes:
                count[aid] = count.get(aid, 0) + d
            self.starts.append(b)
            self.enters.append(sorted(aid for aid, w in was_in.items() if not w and count[aid] > 0))
            self.leaves.append(sorted(aid for aid, w in was_in.items() if w and count[aid] <= 0))
        # newest[j]: the newest version of segment j (all its versions score the same).
        self.newest = [versions[e - 1] for e in self.starts[1:] + [n]]
        self._containing: dict[int, frozenset] = {}

    def containing_at(self, i: int) -> frozenset:
        """Ids of the advisories whose ranges contain versions[i]."""
        got = self._containing.get(i)
        if got is None:
            v = self.versions[i]
            got = frozenset(a.advisory_id for a in self.advs if in_ranges(v, a.ranges))
            self._containing[i] = got
        return got



# A package where (classes x segments) is above this is scored by _fast instead of _walk.
EXACT_BUDGET = 60_000


def _walk(p, i, crit, open_cost, new_cost) -> dict:
    """Gain at every segment from the one holding versions[i] on that closes an exposure."""
    inside = p.containing_at(i)
    gain, n_closed = 0, 0
    for aid, c in open_cost.items():
        if aid not in inside:
            gain += c
            n_closed += 1
    for aid in inside:
        if aid not in open_cost:
            gain -= new_cost(crit, aid)
    newest, leaves, enters = p.newest, p.leaves, p.enters
    j = bisect_right(p.starts, i) - 1
    last = len(newest) - 1
    gains = {}
    while True:
        if n_closed:
            gains[j] = gain
        if j == last:
            break
        j += 1
        for aid in leaves[j]:
            c = open_cost.get(aid)
            if c is None:
                gain += new_cost(crit, aid)
            else:
                gain += c
                n_closed += 1
        for aid in enters[j]:
            c = open_cost.get(aid)
            if c is None:
                gain -= new_cost(crit, aid)
            else:
                gain -= c
                n_closed -= 1
    return gains


class _OutOfTime(Exception):
    """Scoring ran past its deadline."""


def _fast(p, rows, shares, advisories, day, deadline=None):
    """Crowded package: many classes over many segments. A version's gain for a class is
    C - crit * B[j] - corr, where B[j] is the per-criticality cost of the advisories that
    contain segment j and corr only changes where the class's own open advisories start or
    stop. Each class gets its best segment (and, for a shared package, its gain at every
    class's best segment, the candidate group versions)."""
    starts = p.starts
    S = len(starts)
    n = len(p.versions)

    def seg(x):
        return S if x >= n else bisect_right(starts, x) - 1

    spans = {}
    for a in p.advs:
        for introduced, fixed in a.ranges:
            lo = 0 if introduced is None else bisect_left(p.versions, introduced)
            hi = n if fixed is None else bisect_left(p.versions, fixed)
            if lo < hi:
                spans.setdefault(a.advisory_id, []).append((seg(lo), seg(hi)))
    for aid, sp in spans.items():
        sp.sort()
        merged = [list(sp[0])]
        for l, r in sp[1:]:
            if l <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], r)
            else:
                merged.append([l, r])
        spans[aid] = merged
    unit = {}
    diff = [0] * (S + 1)
    for aid, sp in spans.items():
        a = advisories[aid]
        b = _cost(a.severity, a, day, fix_by_for(a.severity, day))
        unit[aid] = b
        for l, r in sp:
            diff[l] += b
            diff[r] -= b
    B = []
    run = 0
    for j in range(S):
        run += diff[j]
        B.append(run)

    pieces_of = []
    best_of = []
    for r_no, (dids, crit, i, oc) in enumerate(rows):
        if deadline is not None and not r_no & 15 and time.perf_counter() > deadline:
            raise _OutOfTime
        j0 = bisect_right(starts, i) - 1
        events = {}
        for aid in oc:
            for l, r in spans.get(aid, ()):
                if r <= j0:
                    continue
                events.setdefault(max(l, j0), []).append((aid, 1))
                if r < S:
                    events.setdefault(r, []).append((aid, -1))
        C = sum(oc.values())
        k = len(oc)
        inside = {}
        corr = n_in = 0
        bounds = sorted(set(events) | {j0})
        pieces = []  # (start, corr, n_in)
        for x in bounds:
            for aid, d in events.get(x, ()):
                was = inside.get(aid, 0)
                now = was + d
                inside[aid] = now
                if was == 0 and now > 0:
                    corr += oc[aid] - crit * unit[aid]
                    n_in += 1
                elif was > 0 and now == 0:
                    corr -= oc[aid] - crit * unit[aid]
                    n_in -= 1
            if pieces and pieces[-1][0] == x:
                pieces[-1] = (x, corr, n_in)
            else:
                pieces.append((x, corr, n_in))
        best = None
        for t, (l, cr, ni) in enumerate(pieces):
            if ni >= k:
                continue
            r = pieces[t + 1][0] if t + 1 < len(pieces) else S
            seg_b = B[l:r]
            m = min(seg_b)
            j = r - 1 - seg_b[::-1].index(m)
            g = C - crit * m - cr
            if best is None or g > best[1] or (g == best[1] and j > best[0]):
                best = (j, g)
        pieces_of.append((C, crit, k, [x[0] for x in pieces], pieces))
        best_of.append(best)

    cands = sorted({b[0] for b in best_of if b is not None}) if shares else []
    out = []
    for r_no, ((dids, crit, i, oc), (C, _c, k, pstarts, pieces), best) in enumerate(
            zip(rows, pieces_of, best_of)):
        if deadline is not None and not r_no & 15 and time.perf_counter() > deadline:
            raise _OutOfTime
        if best is None:
            continue
        gains = {best[0]: best[1]}
        for j in cands:
            if j < pstarts[0] or j in gains:
                continue
            l, cr, ni = pieces[bisect_right(pstarts, j) - 1]
            if ni < k:
                gains[j] = C - crit * B[j] - cr
        out.append((dids, gains))
    return out


def _shares(pkg) -> bool:
    return pkg[0] != "plain"


# a set of upgrades for a fix that needs companions: at most this many upgrades, versions
# tried per choice, steps per search, and searches per plan
SET_MAX = 4
SET_CHOICES = 12
SET_STEPS = 400
SET_SEARCHES = 300
# the starting-policy check runs on days with at most this many open exposures
CHECK_EXPOSURES = 20_000
# a shared package's segment offers at most this many versions as candidate groups
GROUP_SAMPLE = 12


AWAY_DAYS = 3


def away_teams(snapshot: Snapshot, day: int) -> set:
    """Teams whose latest plan before `day` had upgrades, none carried out, within AWAY_DAYS."""
    away = set()
    for team, entries in (getattr(snapshot, "outcomes", None) or {}).items():
        last = None
        for entry in entries:
            if entry[0] < day:
                last = entry
        if last is None:
            continue
        plan_day, planned, carried_out = last[0], last[1], last[2]
        if planned > 0 and carried_out == 0 and day - plan_day <= AWAY_DAYS:
            away.add(team)
    return away


def plan(snapshot: Snapshot, day: int, slots: int, deadline=None) -> list:
    """The plan, with away teams' exposures left out of what is scored (see the module
    doc); the guard sees the full snapshot."""
    away = away_teams(snapshot, day) if slots > 0 else set()
    if away:
        deps = snapshot.deployments
        keep = [e for e in snapshot.exposures
                if e.deployment_id not in deps or deps[e.deployment_id].team_id not in away]
        if len(keep) < len(snapshot.exposures):
            snapshot = replace(snapshot, exposures=keep)
    return _plan(snapshot, day, slots, deadline)


def _plan(snapshot: Snapshot, day: int, slots: int, deadline=None) -> list:
    """The plan: A's scored upgrades and sets, repaired and filled by the service's guard
    (app/planning.py), or the guard's starting policy when that gains more. Searches stop
    by `deadline` (perf_counter seconds; default 80% of PLAN_SECONDS from now)."""
    if slots <= 0:
        return []
    from app import planning
    start = time.perf_counter()
    # stage 4: an exposure accepted on the plan's day weighs 0 that day, rule 4 does not
    # count it and the starting policy leaves it off the list, so it is not planned for
    if any(e.accepted_until is not None and e.accepted_until >= day
           for e in snapshot.exposures):
        snapshot = replace(snapshot, exposures=[
            e for e in snapshot.exposures
            if e.accepted_until is None or e.accepted_until < day])
    if deadline is None:
        deadline = start + planning.PLAN_SECONDS * 0.8   # as make_plan gives it
    span = max(0.0, deadline - start)
    # the guard's repair after scoring takes time in step with the day's open exposures
    reserve = GUARD_SECONDS_PER_EXPOSURE * len(snapshot.exposures)
    score_deadline = start + max(0.0, span * SCORE_SHARE - reserve)
    set_deadline = start + max(0.0, span * SET_SHARE - reserve)
    advisories = snapshot.advisories
    deployments = snapshot.deployments
    yanked = getattr(snapshot, "yanked", frozenset())
    requires = getattr(snapshot, "requires", None) or {}

    # packages whose releases require something or that something requires: their
    # upgrades depend on the rest of the deployment, so they are scored per deployment
    touched = set()
    for (rp, _v), reqs in requires.items():
        if reqs:
            touched.add(rp)
            for t, _r in reqs:
                touched.add(t)

    eligible: dict[str, bool] = {}

    def ok(did):
        got = eligible.get(did)
        if got is None:
            d = deployments.get(did)
            got = (d is not None and in_windows(day, d.windows)
                   and not is_frozen(day, getattr(d, "freezes", ())))
            eligible[did] = got
        return got

    # rule 3 for one upgrade, as bit masks over a package's releases (shared with the guard)
    masks = planning.masks_for(snapshot)
    index = masks.index
    allowed = masks.allowed0

    def feasible(did, pkg, v):
        """Rule 3's requirements for this one upgrade alone on the deployment."""
        i = index(pkg, v)
        return i >= 0 and (allowed(did, pkg) >> i) & 1 == 1

    by_pair: dict[tuple, list] = {}
    for e in snapshot.exposures:
        if ok(e.deployment_id) and e.package in deployments[e.deployment_id].packages:
            by_pair.setdefault((e.deployment_id, e.package), []).append(e)
    if not by_pair:
        return planning.enforce(snapshot, day, slots, [], deadline=deadline)

    advs_by_pkg: dict = {}
    for a in advisories.values():
        advs_by_pkg.setdefault(a.package, []).append(a)

    new_cost_cache: dict = {}

    def new_cost(crit, aid):
        got = new_cost_cache.get((crit, aid))
        if got is None:
            a = advisories[aid]
            got = _cost(crit * a.severity, a, day, fix_by_for(a.severity, day))
            new_cost_cache[(crit, aid)] = got
        return got

    factor_cache: dict = {}

    def overdue_from(fix_by):
        return min(max(0, fix_by + 1 - day), HORIZON)

    def open_factor(a, od):
        f = factor_cache.get((a.advisory_id, od))
        if f is None:
            f = _cost(1, a, day, day + od - 1)
            factor_cache[(a.advisory_id, od)] = f
        return f

    def open_costs(did, pkg):
        crit = deployments[did].criticality
        return {e.advisory_id: crit * advisories[e.advisory_id].severity
                * open_factor(advisories[e.advisory_id], overdue_from(e.fix_by))
                for e in by_pair.get((did, pkg), ())}

    # classes: (package, running version, criticality, open profile, deployment when the
    # package is touched by requirements) -> deployment ids
    classes: dict = {}
    for (did, pkg), exps in by_pair.items():
        d = deployments[did]
        prof = tuple(sorted((e.advisory_id, overdue_from(e.fix_by)) for e in exps))
        classes.setdefault((pkg, d.packages[pkg], d.criticality, prof,
                            did if pkg in touched else None), []).append(did)

    packages: dict = {}
    pkg_classes: dict = {}
    for key in classes:
        pkg_classes.setdefault(key[0], []).append(key)
    # scored: (pkg, deployment ids, {version index: gain}); set_cands: fixes no single
    # allowed upgrade gives: (gain, did, pkg, {segment: gain}, first index)
    scored = []
    set_cands = []
    # scoring work, by package, to see early when a day is too large to score in time
    work = {pkg: sum(len(classes[k]) for k in keys) + 1 for pkg, keys in pkg_classes.items()}
    total_work = sum(work.values())
    done_work = 0
    score_start = time.perf_counter()
    for pkg in sorted(pkg_classes):
        now = time.perf_counter()
        elapsed = now - score_start
        if now > score_deadline or (
                done_work and elapsed > PROJECT_AFTER
                and score_start + elapsed * total_work / done_work > score_deadline):
            # too large a day to score in time: the guard's starting policy plans it
            print("plan: out of time scoring; using the starting policy", file=sys.stderr)
            return planning.enforce(snapshot, day, slots, [],
                                    deadline=min(deadline, start + span * FALLBACK_SHARE))
        done_work += work[pkg]
        vs = [v for v in sorted(snapshot.releases.get(pkg, ())) if (pkg, v) not in yanked]
        if not vs:
            continue
        p = _Package(vs, advs_by_pkg.get(pkg, []))
        packages[pkg] = p
        n = len(vs)
        S = len(p.starts)
        ends = [(p.starts[j + 1] if j + 1 < S else n) - 1 for j in range(S)]
        keys = sorted(pkg_classes[pkg], key=lambda k: classes[k][0])
        rows = []
        for key in keys:
            _, cur, crit, prof, _one = key
            i = bisect_right(p.versions, cur)
            if i >= n:
                continue
            oc = {aid: crit * advisories[aid].severity * open_factor(advisories[aid], od)
                  for aid, od in prof}
            rows.append((sorted(classes[key]), crit, i, oc))
        if not rows:
            continue
        if len(rows) * S <= EXACT_BUDGET:
            # rows that differ only by deployment (packages touched by requirements) walk
            # the same segments: walk each distinct one once
            walked: dict = {}
            seg_gains = []
            for dids, crit, i, oc in rows:
                wk = (i, crit, tuple(sorted(oc.items())))
                gs = walked.get(wk)
                if gs is None:
                    gs = walked[wk] = _walk(p, i, crit, oc, new_cost)
                seg_gains.append(((dids, crit, i), gs))
        else:
            try:
                fast = _fast(p, rows, _shares(pkg), advisories, day, deadline=score_deadline)
            except _OutOfTime:
                print("plan: out of time scoring; using the starting policy", file=sys.stderr)
                return planning.enforce(snapshot, day, slots, [],
                                        deadline=min(deadline, start + span * FALLBACK_SHARE))
            by_dids = {tuple(dids): g for dids, g in fast}
            seg_gains = [((dids, crit, i), by_dids.get(tuple(dids), {}))
                         for dids, crit, i, oc in rows]
        if pkg not in touched:
            for (dids, _c, _i), gs in seg_gains:
                if gs:
                    scored.append((pkg, dids, {ends[j]: g for j, g in gs.items()}))
            continue
        # touched: per deployment, the newest version of each segment this one upgrade
        # may move to; segments with none are left out
        rel_idx = [index(pkg, v) for v in vs]
        start_n = len(scored)
        row_gs = []   # (index in scored, segment gains, first newer index)
        for (dids, _c, i), gs in seg_gains:
            if not gs:
                continue
            did = dids[0]
            vg = {}
            ok_mask = allowed(did, pkg)
            for j, g in gs.items():
                lo = max(p.starts[j], i)
                tries = 0
                for idx in range(ends[j], lo - 1, -1):
                    ri = rel_idx[idx]
                    if ri >= 0 and (ok_mask >> ri) & 1:
                        vg[idx] = g
                        break
                    tries += 1
                    if tries >= 50:
                        break
            if vg:
                row_gs.append((len(scored), gs, i))
                scored.append((pkg, dids, vg))
            best = max(gs.values())
            if best > 0 and (not vg or max(vg.values()) < best):
                set_cands.append((best, did, pkg, gs, i))
        if _shares(pkg):
            # every deployment may join any version it may move to: candidates are the
            # versions of the segments that close something (spread out in a long segment)
            # and the versions deployments picked above
            cand_of_seg: dict = {}
            for k, gs, i in row_gs:
                for j in gs:
                    if j not in cand_of_seg:
                        lo, hi = p.starts[j], ends[j]
                        if hi - lo < GROUP_SAMPLE:
                            cand_of_seg[j] = set(range(lo, hi + 1))
                        else:
                            step = (hi - lo) / (GROUP_SAMPLE - 1)
                            cand_of_seg[j] = {lo + round(step * t) for t in range(GROUP_SAMPLE)}
                for idx in scored[k][2]:
                    cand_of_seg.setdefault(bisect_right(p.starts, idx) - 1, set()).add(idx)
            for k, gs, i in row_gs:
                _pkg, dids, vg = scored[k]
                ok_mask = allowed(dids[0], pkg)
                for j, g in gs.items():
                    for c in cand_of_seg.get(j, ()):
                        if c >= i and c not in vg and rel_idx[c] >= 0 \
                                and (ok_mask >> rel_idx[c]) & 1:
                            vg[c] = g

    # ---- sets of upgrades for fixes that need companions ------------------------------
    set_items = []   # (value, did, {pkg: version})
    set_cands.sort(key=lambda c: (-c[0], c[1], c[2]))
    set_memo: dict = {}
    for best, did, pkg, gs, i in set_cands[:SET_SEARCHES]:
        if time.perf_counter() > set_deadline:
            break
        # deployments that run the same versions and gain the same get the same set
        key = (frozenset(deployments[did].packages.items()), pkg, tuple(sorted(gs.items())), i)
        if key in set_memo:
            found = set_memo[key]
        else:
            found = _find_set(deployments[did], pkg, packages[pkg], gs, i, requires, snapshot,
                              yanked)
            set_memo[key] = found
        if found is None:
            continue
        gain, ups = found
        crit = deployments[did].criticality
        for q, w in ups.items():
            if q == pkg:
                continue
            gain += _companion_gain(q, w, crit, open_costs(did, q), advs_by_pkg, new_cost)
        if gain > 0:
            set_items.append((gain, did, ups))

    # ---- choose: plain items, groups and sets by value per slot -----------------------
    heap = []
    group_members: dict = {}   # (pkg, idx) -> list of class indexes with positive gain there
    plain_rest = []            # plain items with gain <= 0 (only for rule 4)
    for ci, (pkg, dids, gains) in enumerate(scored):
        if _shares(pkg):
            for j, g in gains.items():
                if g > 0:
                    group_members.setdefault((pkg, j), []).append(ci)
        else:
            bj, bg = None, None
            for j in sorted(gains):
                g = gains[j]
                if bg is None or g >= bg:  # ties: newest
                    bj, bg = j, g
            for did in dids:
                if bg > 0:
                    heap.append((-bg, pkg, bj, did, 0))
                else:
                    plain_rest.append((-bg, pkg, bj, did))
    assigned: dict = {}  # class index -> (idx, gain)

    def marginal(pkg, j):
        m = 0
        for ci in group_members[(pkg, j)]:
            g = scored[ci][2][j]
            a = assigned.get(ci)
            if a is None:
                m += g * len(scored[ci][1])
            elif g > a[1]:
                m += (g - a[1]) * len(scored[ci][1])
        return m

    for (pkg, j) in group_members:
        heap.append((-marginal(pkg, j), pkg, j, "", 0))
    for si, (gain, did, ups) in enumerate(set_items):
        heap.append((-(gain // len(ups)), ("set",), si, did, len(ups)))
    heapq.heapify(heap)

    chosen_plain = []
    chosen_sets = []
    used = 0

    def slots_used():
        return len(chosen_plain) + sum(len(set_items[si][2]) for si in chosen_sets) + \
            len({(scored[ci][0], a[0]) for ci, a in assigned.items()})

    while heap and used < slots:
        negv, pkg, j, did, size = heapq.heappop(heap)
        if size:
            if used + size <= slots:
                chosen_sets.append(j)
                used = slots_used()
            continue
        if did:
            chosen_plain.append((did, pkg, j, -negv))
            used += 1
            continue
        m = marginal(pkg, j)
        if m != -negv:
            if m > 0:
                heapq.heappush(heap, (-m, pkg, j, "", 0))
            continue
        for ci in group_members[(pkg, j)]:
            g = scored[ci][2][j]
            a = assigned.get(ci)
            if a is None or g > a[1]:
                assigned[ci] = (j, g)
        used = slots_used()

    # rule 4: free slots left -> the best remaining (even if net negative) upgrades
    plain_rest.sort()
    for negv, pkg, j, did in plain_rest:
        if used >= slots:
            break
        chosen_plain.append((did, pkg, j, -negv))
        used += 1
    live = {(scored[ci][0], a[0]) for ci, a in assigned.items()}
    for ci, (pkg, dids, gains) in enumerate(scored):
        if not _shares(pkg) or ci in assigned:
            continue
        best = None
        for (gp, gj) in live:
            if gp == pkg and gj in gains and (best is None or gains[gj] > best[1]):
                best = (gj, gains[gj])
        if best is None and used < slots:
            bj = max(gains, key=lambda x: (gains[x], x))
            best = (bj, gains[bj])
            live.add((pkg, bj))
            used += 1
        if best is not None:
            assigned[ci] = best

    # ---- per deployment: keep the upgrades that keep rule 3 together, best first ---------
    units: dict = {}   # did -> [(value, {pkg: version})]
    for did, pkg, j, g in chosen_plain:
        units.setdefault(did, []).append((g, {pkg: packages[pkg].versions[j]}))
    for ci, (j, g) in assigned.items():
        pkg, dids, _g = scored[ci]
        v = packages[pkg].versions[j]
        for did in dids:
            units.setdefault(did, []).append((g, {pkg: v}))
    for si in chosen_sets:
        gain, did, ups = set_items[si]
        units.setdefault(did, []).append((gain, dict(ups)))
    out = []
    for did in sorted(units):
        mine = units[did]
        if requires:
            mine.sort(key=lambda u: -u[0])
            kept: dict = {}
            d = deployments[did]
            rev: dict = {}   # package -> [(requiring package, ranges)] as the deployment runs
            for q, vq in d.packages.items():
                for t, rs in requires.get((q, vq), ()):
                    rev.setdefault(t, []).append((q, rs))
            after = dict(d.packages)
            for _g, ups in mine:
                if any(q in kept for q in ups):
                    continue
                if _joint_ok(after, kept, ups, rev, requires):
                    kept.update(ups)
                    after.update(ups)
            ups_all = kept
        else:
            ups_all = {}
            for _g, ups in mine:
                for q, w in ups.items():
                    ups_all.setdefault(q, w)
        for q, w in ups_all.items():
            out.append((did, q, w))
    out.sort(key=lambda u: (u[0], u[1]))
    # the guard drops nothing here (every unit keeps rule 3) but fills what rule 4 asks for
    now = time.perf_counter()
    out = planning.enforce(snapshot, day, slots, out,
                           deadline=now + max(0.03, (deadline - now) * 0.5))
    kept = planning._last
    if requires and len(snapshot.exposures) <= CHECK_EXPOSURES \
            and time.perf_counter() < deadline:
        # the stage-3 starting policy may do better where requirements decide: keep the
        # plan that gains more by this model (skipped on very large days, for time)
        other = planning.enforce(snapshot, day, slots, [], deadline=deadline)

        def plan_gain(ups):
            total = 0
            for did, q, w in ups:
                crit = deployments[did].criticality
                total += _companion_gain(q, w, crit, open_costs(did, q), advs_by_pkg, new_cost)
            return total
        if plan_gain(other) > plan_gain(out):
            return other
        planning._last = kept   # the service's guard then returns this plan as it is
    return out


def _joint_ok(after, kept, ups, rev, requires) -> bool:
    """requirements_ok for the upgrades kept plus ups, given that the kept ones keep it:
    only requirements of ups and requirements on ups can change. `after` is what the
    deployment runs with the kept upgrades; rev indexes the requirements of what it ran
    before any upgrade."""
    trial = dict(after)
    trial.update(ups)
    for q, w in ups.items():
        for t, rs in requires.get((q, w), ()):
            x = trial.get(t)
            if x is None or not in_ranges(x, rs):
                return False
    for t, w in ups.items():
        for q, rs in rev.get(t, ()):
            if q not in kept and q not in ups and not in_ranges(w, rs):
                return False
    for q, wq in kept.items():
        for t, rs in requires.get((q, wq), ()):
            if t in ups and not in_ranges(trial[t], rs):
                return False
    return True


def _companion_gain(q, w, crit, oc, advs_by_pkg, new_cost) -> int:
    """What moving companion package q to w gains: its open exposures w closes, less the
    expected cost of the advisories w falls into that are not open now."""
    gain = 0
    inside = set()
    for a in advs_by_pkg.get(q, ()):
        if in_ranges(w, a.ranges):
            inside.add(a.advisory_id)
    for aid, c in oc.items():
        if aid not in inside:
            gain += c
    for aid in inside:
        if aid not in oc:
            gain -= new_cost(crit, aid)
    return gain


def _find_set(d, pkg, p, gs, i, requires, snapshot, yanked):
    """A smallest set of upgrades of deployment d, including pkg moved into a segment with
    positive gain, that keeps rule 3 (requirements) on its own: (gain of pkg's move,
    {package: version}), or None. Versions newest first within the best segments."""
    vs = p.versions
    starts = p.starts
    S = len(starts)
    n = len(vs)
    roots = []
    for j in sorted(gs, key=lambda x: (-gs[x], -x)):
        if gs[j] <= 0:
            break
        hi = (starts[j + 1] if j + 1 < S else n) - 1
        lo = max(starts[j], i)
        for idx in range(hi, lo - 1, -1):
            roots.append((gs[j], vs[idx]))
            if len(roots) >= SET_CHOICES * 2:
                break
        if len(roots) >= SET_CHOICES * 2:
            break
    base = d.packages
    rel = snapshot.releases
    newer_cache: dict = {}

    def newer(q, rs):
        key = (q, rs)
        got = newer_cache.get(key)
        if got is None:
            cur = base[q]
            got = [v for v in reversed(rel.get(q, ())) if v > cur and (q, v) not in yanked
                   and (rs is None or in_ranges(v, rs))][:SET_CHOICES]
            newer_cache[key] = got
        return got

    def violations(chosen):
        after = dict(base)
        after.update(chosen)
        out = []
        for q in sorted(chosen):
            for t, rs in requires.get((q, after[q]), ()):
                x = after.get(t)
                if x is None or not in_ranges(x, rs):
                    out.append((q, t, rs))
        for q in sorted(after):
            if q in chosen:
                continue
            for t, rs in requires.get((q, after[q]), ()):
                if t in chosen:
                    x = after.get(t)
                    if x is None or not in_ranges(x, rs):
                        out.append((q, t, rs))
        return out

    steps = [0]

    def dfs(chosen, limit):
        steps[0] += 1
        if steps[0] > SET_STEPS:
            return None
        bads = violations(chosen)
        if not bads:
            return dict(chosen)
        if len(chosen) >= limit:
            return None
        q, t, rs = bads[0]
        options = []
        if t not in chosen and t in base:
            options.append((t, rs))
        if q not in chosen:
            options.append((q, None))
        for x, need in options:
            for v in newer(x, need):
                chosen[x] = v
                got = dfs(chosen, limit)
                del chosen[x]
                if got is not None:
                    return got
        return None

    for limit in range(2, SET_MAX + 1):
        for g, v in roots:
            got = dfs({pkg: v}, limit)
            if got is not None:
                return g, got
            if steps[0] > SET_STEPS:
                return None
    return None
