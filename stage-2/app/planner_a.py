"""Patch plan policy, variant A for the stage 2 bake-off.

plan(snapshot, day, slots) is pure and deterministic. Starts from the stage-1 winner (its
expected-cost model and segment sweep) and adds what stage 2 changes:

* Slots. A `wren`, `heron` or `crane` package moved to one version takes one slot however
  many deployments move, so for those packages the unit of choice is a group (package,
  version): every eligible deployment whose gain at that version is positive joins it. A
  `plain` upgrade takes its own slot, as in stage 1.
* Choice. Plain upgrades and groups are taken by value per slot, highest first (lazy greedy:
  a group's value is what it adds over the versions its deployments already got). A
  deployment moves to the group that gains it most; groups never cost more than one slot.
* Eligibility. Only deployments in today's windows and not frozen today; never a yanked
  release (yanked versions are left out of the segments).
* Speed. Deployments that run the same version of a package with the same criticality and
  the same open exposures (and the same days left to fix-by) score identically, so each such
  class is scored once over the package's segments.

A cost is an exposure's expected weight over the next HORIZON days (x5 after fix-by, the
expected exploit multiplier from likelihood). Integer arithmetic throughout.
"""
from __future__ import annotations

import heapq
from bisect import bisect_left, bisect_right

from app.domain import Advisory, Snapshot, Version, fix_by_for, in_ranges, in_windows, is_frozen

HORIZON = 7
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


def _fast(p, rows, shares, advisories, day):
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
    for dids, crit, i, oc in rows:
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
    for (dids, crit, i, oc), (C, _c, k, pstarts, pieces), best in zip(rows, pieces_of, best_of):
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


def plan(snapshot: Snapshot, day: int, slots: int) -> list:
    if slots <= 0:
        return []
    advisories = snapshot.advisories
    deployments = snapshot.deployments
    yanked = getattr(snapshot, "yanked", frozenset())

    eligible: dict[str, bool] = {}

    def ok(did):
        got = eligible.get(did)
        if got is None:
            d = deployments.get(did)
            got = (d is not None and in_windows(day, d.windows)
                   and not is_frozen(day, getattr(d, "freezes", ())))
            eligible[did] = got
        return got

    by_pair: dict[tuple, list] = {}
    for e in snapshot.exposures:
        if ok(e.deployment_id) and e.package in deployments[e.deployment_id].packages:
            by_pair.setdefault((e.deployment_id, e.package), []).append(e)
    if not by_pair:
        return []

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

    # classes: (package, running version, criticality, open profile) -> deployment ids
    classes: dict = {}
    for (did, pkg), exps in by_pair.items():
        d = deployments[did]
        prof = tuple(sorted((e.advisory_id, overdue_from(e.fix_by)) for e in exps))
        classes.setdefault((pkg, d.packages[pkg], d.criticality, prof), []).append(did)

    packages: dict = {}
    pkg_classes: dict = {}
    for key in classes:
        pkg_classes.setdefault(key[0], []).append(key)
    scored = []  # (pkg, deployment ids, {segment: gain} over segments that close something)
    for pkg in sorted(pkg_classes):
        vs = [v for v in sorted(snapshot.releases.get(pkg, ())) if (pkg, v) not in yanked]
        if not vs:
            continue
        p = _Package(vs, advs_by_pkg.get(pkg, []))
        packages[pkg] = p
        keys = sorted(pkg_classes[pkg], key=lambda k: classes[k][0])
        rows = []
        for key in keys:
            _, cur, crit, prof = key
            i = bisect_right(p.versions, cur)
            if i >= len(p.versions):
                continue
            oc = {aid: crit * advisories[aid].severity * open_factor(advisories[aid], od)
                  for aid, od in prof}
            rows.append((sorted(classes[key]), crit, i, oc))
        if not rows:
            continue
        if len(rows) * len(p.starts) <= EXACT_BUDGET:
            for dids, crit, i, oc in rows:
                gains = _walk(p, i, crit, oc, new_cost)
                if gains:
                    scored.append((pkg, dids, gains))
        else:
            scored.extend((pkg, dids, g) for dids, g in
                          _fast(p, rows, _shares(pkg), advisories, day))

    # ---- choose: plain items and groups by value per slot ------------------------------
    heap = []
    group_members: dict = {}   # (pkg, j) -> list of class indexes with positive gain at j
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
                    heap.append((-bg, pkg, bj, did))
                else:
                    plain_rest.append((-bg, pkg, bj, did))
    assigned: dict = {}  # class index -> (j, gain)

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
        heap.append((-marginal(pkg, j), pkg, j, ""))
    heapq.heapify(heap)

    chosen_plain = []
    chosen_groups = set()
    used = 0
    while heap and used < slots:
        negv, pkg, j, did = heapq.heappop(heap)
        if did:
            chosen_plain.append((did, pkg, j))
            used += 1
            continue
        m = marginal(pkg, j)
        if m != -negv:
            if m > 0:
                heapq.heappush(heap, (-m, pkg, j, ""))
            continue
        for ci in group_members[(pkg, j)]:
            g = scored[ci][2][j]
            a = assigned.get(ci)
            if a is None or g > a[1]:
                assigned[ci] = (j, g)
        chosen_groups.add((pkg, j))
        used = len(chosen_plain) + len({(scored[ci][0], a[0]) for ci, a in assigned.items()})

    # rule 4: free slots left -> the best remaining (even if net negative) upgrades
    plain_rest.sort()
    for negv, pkg, j, did in plain_rest:
        if used >= slots:
            break
        chosen_plain.append((did, pkg, j))
        used += 1
    live = {(scored[ci][0], a[0]) for ci, a in assigned.items()}
    for ci, (pkg, dids, gains) in enumerate(scored):
        if not _shares(pkg) or ci in assigned:
            continue
        # join the chosen version of this package that does best for it (free), else
        # take a new slot when one is left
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

    out = []
    for did, pkg, j in chosen_plain:
        out.append((did, pkg, packages[pkg].newest[j]))
    for ci, (j, _) in assigned.items():
        pkg, dids, _g = scored[ci]
        v = packages[pkg].newest[j]
        for did in dids:
            out.append((did, pkg, v))
    out.sort(key=lambda u: (u[0], u[1]))
    return out
