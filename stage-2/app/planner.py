"""Patch plan policy for stage 2 (stage 1 spec sections 1, 10, 11, 14; stage 2 spec: ecosystems,
plans, yanked releases, freezes). Bake-off variant B.

plan(snapshot, day, slots) is pure and deterministic.

Rules it keeps:
  3. Only deployments whose windows include `day` and that are not frozen on `day`, only
     packages they run, only to a released, not yanked version newer than the running one.
     Upgrades of one wren/heron/crane package to one version share one slot; each plain
     upgrade takes its own. At most `slots` slots, at most one upgrade per deployment and
     package.
  4. It takes fewer than `slots` slots only when no further upgrade would close an open
     exposure.

How it chooses (to lower the quarter's loss):
  * A pair is a (deployment, package) eligible today with an open exposure that some
    allowed version closes. For each pair and each allowed version that closes something,
    the gain is the cost of the exposures it closes minus the cost of those it would newly
    open. A cost is an exposure's expected weight over the next HORIZON days: x5 after
    fix-by, x10 once exploited, and the expected exploit multiplier from likelihood.
  * A slot is a group: one (package, version) for wren/heron/crane, shared by every pair
    that moves to it; one pair's upgrade for plain.
  * Groups are chosen greedily by marginal gain: the sum, over their pairs, of how much the
    group beats the best group already chosen for that pair. Each pair ends in the chosen
    group that gains it most (ties to the newest version). A group left without pairs frees
    its slot.
  * If slots remain, every pair still without an upgrade gets one (rule 4): it joins a chosen
    group that closes one of its exposures, at no slot cost, or opens its own best group.
  * Once the slots are full, a wren/heron/crane pair still without an upgrade joins the chosen
    version that gains it most, if one is newer than its own and closes one of its exposures
    (the service would add such joins itself, choosing the oldest version).
Ties are broken by ecosystem, package name, version and deployment_id, so the result is
deterministic. All ranking arithmetic is in integers.

Speed: each advisory range covers a contiguous run of a package's sorted releases, so the
releases split into segments whose versions lie in exactly the same advisories; a segment is
scored at its newest release that is not yanked. A pair's gain at segment j is
C - crit * N[j] - corr(j): N is one array per package, and corr changes only where the pair's
own open advisories start or stop, so between two such points the best segment is one C-level
min over a slice of N. Pairs alike in package, running version, criticality and open costs
are scored once.
"""
from __future__ import annotations

import heapq
from bisect import bisect_left, bisect_right

_NONE = 1 << 62  # stands for "no release to pick in this segment" in the cost arrays

from app.domain import (
    Advisory, PackageId, Snapshot, Version, fix_by_for, in_ranges, is_frozen,
)

# Days of weight counted for an exposure (stage 1: 7 measured best on the real generator).
HORIZON = 7

# An advisory not yet exploited is expected to become exploited with probability
# likelihood / 1000, reached linearly over EXPLOIT_T days (stage 1: measured better than
# ignoring likelihood).
EXPLOIT_T = 30

# Versions kept per pair as group options (its best gains, plus its best closing version).
OPTIONS_PER_PAIR = 6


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
    containing the versions when moving from segment j - 1 into segment j. pick[j] is the
    index of the segment's newest release that is not yanked, or -1.
    """

    def __init__(self, versions: list[Version], advs: list[Advisory], yanked: set):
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
        self.pick: list[int] = []
        ends = self.starts[1:] + [n]
        for start, end in zip(self.starts, ends):
            k = end - 1
            while k >= start and versions[k] in yanked:
                k -= 1
            self.pick.append(k if k >= start else -1)
        self._containing: dict[int, frozenset] = {}
        # spans[aid]: the segment ranges [js, je) whose versions the advisory contains.
        self.spans: dict[str, list[tuple[int, int]]] = {}
        opened: dict[str, int] = {}
        for j in range(len(self.starts)):
            for aid in self.leaves[j]:
                self.spans.setdefault(aid, []).append((opened.pop(aid), j))
            for aid in self.enters[j]:
                opened[aid] = j
        for aid, js in opened.items():
            self.spans.setdefault(aid, []).append((js, len(self.starts)))
        self.cost: list[int] = []  # N[j], set by price()

    def price(self, new_base: dict[str, int]) -> None:
        """N[j]: cost per criticality point of the advisories containing segment j, or _NONE
        where the segment has no release to pick."""
        total = 0
        self.cost = []
        for j in range(len(self.starts)):
            for aid in self.leaves[j]:
                total -= new_base[aid]
            for aid in self.enters[j]:
                total += new_base[aid]
            self.cost.append(total if self.pick[j] >= 0 else _NONE)

    def options(self, i: int, crit: int, open_cost: dict[str, int],
                new_base: dict[str, int]) -> list[tuple[int, int]]:
        """The best OPTIONS_PER_PAIR (gain, version index) for a pair running a version just
        below versions[i], over every segment with a closing release to pick, best gain first
        (ties: newest)."""
        starts, pick, cost = self.starts, self.pick, self.cost
        n_seg = len(starts)
        j0 = bisect_right(starts, i) - 1
        C = sum(open_cost.values())
        # events[j] = (change in corr, change in how many open advisories contain segment j)
        events: dict[int, list[int]] = {}
        corr, inside = 0, 0
        for aid, c in open_cost.items():
            d = c - crit * new_base[aid]
            for js, je in self.spans.get(aid, ()):
                if je <= j0:
                    continue
                if js <= j0:
                    corr += d
                    inside += 1
                else:
                    ev = events.setdefault(js, [0, 0])
                    ev[0] += d
                    ev[1] += 1
                if je < n_seg:
                    ev = events.setdefault(je, [0, 0])
                    ev[0] -= d
                    ev[1] -= 1
        n_open = len(open_cost)
        # Best entry of each stretch: (gain, version index, lo, hi, C - corr).
        found: list[tuple[int, int, int, int, int]] = []
        # Segment j0 holds the running version's successors; only releases >= i count.
        if inside < n_open and pick[j0] >= i:
            found.append((C - corr - crit * cost[j0], pick[j0], j0, j0 + 1, C - corr))
        cuts = sorted(j for j in events if j > j0)
        lo = j0 + 1
        for hi in cuts + [n_seg]:
            if lo < hi and inside < n_open:
                part = cost[lo:hi]
                m = min(part)
                if m != _NONE:
                    j = hi - 1 - part[::-1].index(m)  # newest segment with that cost
                    found.append((C - corr - crit * m, pick[j], lo, hi, C - corr))
            if hi < n_seg:
                corr += events[hi][0]
                inside += events[hi][1]
            lo = hi
        # The best OPTIONS_PER_PAIR segments overall all lie in the stretches whose best
        # entries rank in the top OPTIONS_PER_PAIR, so only those stretches are opened up.
        found.sort(reverse=True)  # best gain first, then newest
        out: list[tuple[int, int]] = []
        for _, _, lo, hi, base in found[:OPTIONS_PER_PAIR]:
            for j in range(lo, hi):
                if cost[j] != _NONE and pick[j] >= i:
                    out.append((base - crit * cost[j], pick[j]))
            if len(out) > 4 * OPTIONS_PER_PAIR:
                out.sort(reverse=True)
                del out[OPTIONS_PER_PAIR:]
        out.sort(reverse=True)
        return out[:OPTIONS_PER_PAIR]

    def containing_at(self, i: int) -> frozenset:
        """Ids of the advisories whose ranges contain versions[i]."""
        got = self._containing.get(i)
        if got is None:
            v = self.versions[i]
            got = frozenset(a.advisory_id for a in self.advs if in_ranges(v, a.ranges))
            self._containing[i] = got
        return got


def plan(snapshot: Snapshot, day: int, slots: int) -> list[tuple[str, PackageId, Version]]:
    if slots <= 0:
        return []
    advisories = snapshot.advisories
    deployments = snapshot.deployments

    # Open exposures grouped by (deployment, package), for deployments allowed today.
    open_by_pair: dict[tuple[str, PackageId], list] = {}
    allowed: dict[str, bool] = {}
    for e in snapshot.exposures:
        ok = allowed.get(e.deployment_id)
        dep = deployments.get(e.deployment_id)
        if ok is None:
            ok = (dep is not None and day % 7 in dep.windows
                  and not is_frozen(day, dep.freezes))
            allowed[e.deployment_id] = ok
        if not ok or e.package not in dep.packages:
            continue
        open_by_pair.setdefault((e.deployment_id, e.package), []).append(e)
    if not open_by_pair:
        return []

    advs_by_pkg: dict[PackageId, list[Advisory]] = {}
    for a in advisories.values():
        advs_by_pkg.setdefault(a.package, []).append(a)
    yanked_by_pkg: dict[PackageId, set] = {}
    for pkg, v in snapshot.yanked:
        yanked_by_pkg.setdefault(pkg, set()).add(v)

    packages: dict[PackageId, _Package] = {}
    factor_cache: dict[tuple[str, int], int] = {}
    new_base: dict[str, int] = {}  # cost of newly opening an advisory, per criticality point

    def open_cost_of(crit: int, a: Advisory, fix_by: int) -> int:
        overdue_from = min(max(0, fix_by + 1 - day), HORIZON)
        f = factor_cache.get((a.advisory_id, overdue_from))
        if f is None:
            f = _cost(1, a, day, fix_by)
            factor_cache[(a.advisory_id, overdue_from)] = f
        return crit * a.severity * f

    def package(pkg: PackageId) -> _Package:
        p = packages.get(pkg)
        if p is None:
            p = _Package(sorted(snapshot.releases.get(pkg, ())), advs_by_pkg.get(pkg, []),
                         yanked_by_pkg.get(pkg, set()))
            for a in p.advs:
                if a.advisory_id not in new_base:
                    new_base[a.advisory_id] = _cost(a.severity, a, day,
                                                    fix_by_for(a.severity, day))
            p.price(new_base)
            packages[pkg] = p
        return p

    # ---- 1. Score each pair: its best options (gain, version index) among closing versions.
    # gain at segment j = C - crit * N[j] - corr(j), where C is the cost of all the pair's open
    # exposures, N[j] the new-exposure cost of segment j per criticality point (one array per
    # package) and corr(j) = sum over the pair's open advisories containing segment j of
    # (open cost - crit * new cost). corr changes only at the pair's own advisories' range
    # ends, so between two of those the best segment is a min over a slice of N.
    # Pairs with the same package, running version, criticality and open costs score alike.
    pair_opts: dict[tuple[str, PackageId], list[tuple[int, int]]] = {}
    pair_open: dict[tuple[str, PackageId], tuple[int, int, dict]] = {}
    class_opts: dict = {}
    for (dep_id, pkg), exps in open_by_pair.items():
        dep = deployments[dep_id]
        p = package(pkg)
        i = bisect_right(p.versions, dep.packages[pkg])  # first newer release
        if i >= len(p.versions):
            continue
        crit = dep.criticality
        open_cost = {}
        for e in exps:
            aid = e.advisory_id
            f = factor_cache.get((aid, min(max(0, e.fix_by + 1 - day), HORIZON)))
            if f is None:
                open_cost[aid] = open_cost_of(crit, advisories[aid], e.fix_by)
            else:
                open_cost[aid] = crit * advisories[aid].severity * f
        pair_open[(dep_id, pkg)] = (i, crit, open_cost)
        key = (pkg, i, crit, frozenset(open_cost.items()))
        opts = class_opts.get(key)
        if opts is None:
            opts = p.options(i, crit, open_cost, new_base)
            class_opts[key] = opts
        if opts:
            pair_opts[(dep_id, pkg)] = opts

    if not pair_opts:
        return []

    # ---- 2. Groups: (package, version index) for shared ecosystems; (package, index, dep)
    # for plain, where a pair keeps only its best option.
    def group_of(dep_id: str, pkg: PackageId, k: int):
        return (pkg, k, dep_id) if pkg[0] == "plain" else (pkg, k, "")

    members: dict[tuple, list[tuple[tuple[str, PackageId], int]]] = {}
    for pair, opts in pair_opts.items():
        dep_id, pkg = pair
        use = opts[:1] if pkg[0] == "plain" else opts
        for gain, k in use:
            members.setdefault(group_of(dep_id, pkg, k), []).append((pair, gain))

    best_gain: dict = {}   # pair -> gain in its current group
    owner: dict = {}       # pair -> group
    size: dict = {}        # group -> number of pairs in it
    used = 0

    def marginal(g) -> int:
        total = 0
        for pair, gain in members[g]:
            b = best_gain.get(pair)
            if b is None:
                if gain > 0:
                    total += gain
            elif gain > b:
                total += gain - b
        return total

    def order(g):
        # Tie-break: ecosystem, package, newest version first, deployment_id.
        pkg, k, dep_id = g
        return (pkg, -k, dep_id)

    def take(g, only_positive: bool):
        nonlocal used
        for pair, gain in members[g]:
            b = best_gain.get(pair)
            if (b is None and (gain > 0 or not only_positive)) or (b is not None and gain > b):
                old = owner.get(pair)
                if old is not None:
                    size[old] -= 1
                    if size[old] == 0:
                        used -= 1
                best_gain[pair] = gain
                owner[pair] = g
                size[g] = size.get(g, 0) + 1
                if size[g] == 1:
                    used += 1

    # 2a. Lazy greedy by marginal gain (marginals only fall as pairs find better groups).
    heap = [(-marginal(g), order(g), g) for g in members]
    heap = [h for h in heap if h[0] < 0]
    heapq.heapify(heap)
    while heap and used < slots:
        neg, _, g = heapq.heappop(heap)
        m = marginal(g)
        if m <= 0:
            continue
        if m != -neg:
            heapq.heappush(heap, (-m, order(g), g))
            continue
        take(g, only_positive=True)

    # 2b. Rule 4: with slots left, every pair still without an upgrade gets one.
    if used < slots:
        waiting = sorted((p for p in pair_opts if p not in owner),
                         key=lambda p: (-pair_opts[p][0][0], p[0], p[1]))
        for pair in waiting:
            if used >= slots:
                break  # every slot is taken: rule 4 asks for nothing more
            dep_id, pkg = pair
            opts = pair_opts[pair]
            joined = None
            if pkg[0] != "plain":
                for gain, k in opts:  # best gain first: join a chosen group for free
                    g = group_of(dep_id, pkg, k)
                    if size.get(g, 0) > 0:
                        joined = (g, gain)
                        break
            if joined is None:
                gain, k = opts[0]
                joined = (group_of(dep_id, pkg, k), gain)
            g, gain = joined
            best_gain[pair] = gain
            owner[pair] = g
            size[g] = size.get(g, 0) + 1
            if size[g] == 1:
                used += 1

    # 2c. Slots full: a wren/heron/crane pair still without an upgrade joins, at no slot cost,
    # the chosen version that gains it most among those newer than its own that close one of
    # its exposures (the service would otherwise add the oldest such version).
    chosen: dict[PackageId, list[int]] = {}
    for g, n in size.items():
        if n > 0 and g[0][0] != "plain":
            chosen.setdefault(g[0], []).append(g[1])
    for pair in sorted(p for p in pair_opts if p not in owner and p[1] in chosen):
        dep_id, pkg = pair
        i, crit, open_cost = pair_open[pair]
        pk = packages[pkg]
        best = None
        for k in chosen[pkg]:
            if k < i:
                continue
            inside = pk.containing_at(k)
            if all(aid in inside for aid in open_cost):
                continue  # closes nothing
            corr = sum(c - crit * new_base[aid] for aid, c in open_cost.items() if aid in inside)
            j = bisect_right(pk.starts, k) - 1
            gain = sum(open_cost.values()) - corr - crit * pk.cost[j]
            if best is None or (gain, k) > best:
                best = (gain, k)
        if best is not None:
            g = (pkg, best[1], "")
            owner[pair] = g
            size[g] += 1

    out = []
    for (dep_id, pkg), g in owner.items():
        out.append((dep_id, pkg, packages[pkg].versions[g[1]]))
    out.sort(key=lambda u: (u[0], u[1]))
    return out
