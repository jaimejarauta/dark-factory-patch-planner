"""Patch plan policy for stage 3 (stage 1 spec sections 1, 10, 11, 14; stage 2 spec: ecosystems,
plans, yanked releases, freezes; stage 3 spec: requirements and rules 3 and 4). Bake-off
variant B.

plan(snapshot, day, slots) is pure and deterministic.

Rules it keeps:
  3. Only deployments whose windows include `day` and that are not frozen on `day`, only
     packages they run, only to a released, not yanked version newer than the running one.
     Upgrades of one wren/heron/crane package to one version share one slot; each plain
     upgrade takes its own. At most `slots` slots, at most one upgrade per deployment and
     package.
     Stage 3: after a deployment's upgrades in the plan are carried out together, every
     requirement of an upgraded package holds, and so does every requirement on one.
  4. It takes fewer than `slots` slots only when no set of upgrades of one deployment, which
     rule 3 allows to be added to the plan together, would close an open exposure.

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
  * Requirements (stage 3): every step above adds an upgrade only when rule 3 still holds
    for its deployment with the upgrades it already has. Then, for each pair still without
    an upgrade, a search looks for the cheapest set of upgrades of its deployment (in slots)
    that rule 3 allows and that moves the pair's package to a closing version: required
    packages move into their ranges, or requiring packages move to releases whose
    requirements hold. Sets that fit the slots left are added until none is found; once the
    slots are full, only sets that cost no slot. The search is exact on small worlds and
    bounded by node budgets on large adversarial requirement graphs, where it may miss a
    set (the general question is satisfiability).
  * Without requirements, plans are the stage 2 plans, unchanged.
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
from itertools import accumulate, repeat
from operator import add, mod, mul, sub

_NONE = 1 << 62  # stands for "no release to pick in this segment" in the cost arrays
_M = 1 << 32      # version indexes are below this
_BAD = -(1 << 400)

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
        self.new_total = sum(new_base[a.advisory_id] for a in self.advs)
        self.no_pick = [j for j, k in enumerate(self.pick) if k < 0]
        for j in range(len(self.starts)):
            for aid in self.leaves[j]:
                total -= new_base[aid]
            for aid in self.enters[j]:
                total += new_base[aid]
            self.cost.append(total if self.pick[j] >= 0 else _NONE)

    def options(self, i: int, crit: int, open_cost: dict[str, int],
                new_base: dict[str, int]) -> list[tuple[int, int]]:
        spans = self.spans
        n = sum(len(spans.get(aid, ())) for aid in open_cost)
        if 3 * n >= len(self.starts):
            return self._options_arrays(i, crit, open_cost, new_base)
        return self._options_pieces(i, crit, open_cost, new_base)

    def _options_pieces(self, i: int, crit: int, open_cost: dict[str, int],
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

    def _options_arrays(self, i: int, crit: int, open_cost: dict[str, int],
                new_base: dict[str, int]) -> list[tuple[int, int]]:
        """The best OPTIONS_PER_PAIR (gain, version index) for a pair running a version just
        below versions[i], over every segment with a closing release to pick, best gain first
        (ties: newest).

        One pass over the pair's own advisory spans fills a difference array whose running
        sum is corr(j) + W * (how many of the pair's open advisories contain segment j); the
        rest runs over whole arrays in C (accumulate, map). W is larger than any cost sum, so
        x(j) = C + W * n_open - that sum - crit * N[j] is at least W/2 exactly when segment j
        closes something and has a release to pick, and then gain(j) = x(j) mod W, shifted
        back into [-W/2, W/2)."""
        starts, pick, cost = self.starts, self.pick, self.cost
        n_seg = len(starts)
        j0 = bisect_right(starts, i) - 1
        # Every |cost sum| here is at most C + crit * (all new costs of the package).
        bound = sum(open_cost.values()) + crit * self.new_total
        W = 1 << (bound.bit_length() + 2)
        H = W >> 1
        diff = [0] * (n_seg + 1)
        for aid, c in open_cost.items():
            e = c - crit * new_base[aid] + W
            for js, je in self.spans.get(aid, ()):
                diff[js] += e
                diff[je] -= e
        acc = list(accumulate(diff[:n_seg]))[j0:]
        T = sum(open_cost.values()) + W * len(open_cost)
        x = list(map(sub, repeat(T), map(add, acc, map(mul, repeat(crit), cost[j0:]))))
        if pick[j0] < i:
            x[0] = 0  # no release >= i to pick in the running version's own segment
        # key = gain * M + version index keeps the (gain, newest) order in one integer;
        # segments that close nothing or have no release get key < 0 * M - H * M.
        keys = list(map(add, map(mul, map(sub, map(mod, map(add, x, repeat(H)), repeat(W)),
                                              repeat(H)), repeat(_M)), pick[j0:]))
        bad = [j for j, v in enumerate(x) if v < H] if min(x) < H else []
        bad.extend(j - j0 for j in self.no_pick if j >= j0)
        for j in bad:
            keys[j] = _BAD
        out = []
        for key in heapq.nlargest(OPTIONS_PER_PAIR, keys):
            if key == _BAD:
                break
            gain, k = divmod(key, _M)
            out.append((gain, k))
        return out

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

    # Rule 3, third sentence: a deployment's upgrades are carried out together, and then
    # every requirement of and on an upgraded package holds. dep_up keeps each deployment's
    # upgrades so far; fits() checks one more (or a moved) upgrade against them.
    requires = getattr(snapshot, "requires", None) or {}
    dep_up: dict[str, dict[PackageId, Version]] = {}
    dep_gen: dict[str, int] = {}
    dep_need: dict[str, dict] = {}  # deployment -> package -> {upgraded package: ranges}
    rev_cache: dict[str, dict] = {}
    fit_cache: dict = {}

    def requirers(dep_id: str) -> dict:
        """package -> [(requiring package, ranges)] from the releases the deployment runs."""
        got = rev_cache.get(dep_id)
        if got is None:
            got = {}
            for z, zv in deployments[dep_id].packages.items():
                for y, rs in requires.get((z, zv), ()):
                    got.setdefault(y, []).append((z, rs))
            rev_cache[dep_id] = got
        return got

    def fits(dep_id: str, pkg: PackageId, v: Version) -> bool:
        if not requires:
            return True
        key = (dep_id, pkg, v)
        gen = dep_gen.get(dep_id, 0)
        hit = fit_cache.get(key)
        if hit is not None and hit[0] == gen:
            return hit[1]
        ok = _fits(deployments[dep_id].packages, dep_up.get(dep_id, {}),
                   dep_need.get(dep_id, {}).get(pkg, {}), requirers(dep_id), requires, pkg, v)
        fit_cache[key] = (gen, ok)
        return ok

    def assign(pair, g) -> None:
        dep_id, pkg = pair
        ups = dep_up.setdefault(dep_id, {})
        need = dep_need.setdefault(dep_id, {})
        old = ups.get(pkg)
        if old is not None:
            for y, _ in requires.get((pkg, old), ()):
                del need[y][pkg]
        v = ups[pkg] = packages[pkg].versions[g[1]]
        for y, rs in requires.get((pkg, v), ()):
            need.setdefault(y, {})[pkg] = rs
        dep_gen[dep_id] = dep_gen.get(dep_id, 0) + 1

    def marginal(g, check=True) -> int:
        """What taking group g adds; with check=False, rule 3 is not checked, which gives an
        upper bound (enough to seed the lazy greedy below)."""
        total = 0
        v = packages[g[0]].versions[g[1]]
        for pair, gain in members[g]:
            b = best_gain.get(pair)
            if b is None:
                if gain > 0 and (not check or fits(pair[0], pair[1], v)):
                    total += gain
            elif gain > b and (not check or fits(pair[0], pair[1], v)):
                total += gain - b
        return total

    def order(g):
        # Tie-break: ecosystem, package, newest version first, deployment_id.
        pkg, k, dep_id = g
        return (pkg, -k, dep_id)

    def take(g, only_positive: bool):
        nonlocal used
        v = packages[g[0]].versions[g[1]]
        for pair, gain in members[g]:
            b = best_gain.get(pair)
            if (b is None and (gain > 0 or not only_positive)) or (b is not None and gain > b):
                if not fits(pair[0], pair[1], v):
                    continue
                assign(pair, g)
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

    # 2a. Lazy greedy by marginal gain. The heap starts from marginals without the rule-3
    # check (upper bounds); a popped group is re-scored, and taken only when its score is
    # current. Marginals mostly fall as pairs find better groups; one can rise when a
    # deployment's upgrades make another upgrade fit, and is then re-scored when popped.
    heap = [(-marginal(g, check=False), order(g), g) for g in members]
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
            versions = packages[pkg].versions
            joined = None
            if pkg[0] != "plain":
                for gain, k in opts:  # best gain first: join a chosen group for free
                    g = group_of(dep_id, pkg, k)
                    if size.get(g, 0) > 0 and fits(dep_id, pkg, versions[k]):
                        joined = (g, gain)
                        break
            if joined is None:
                for gain, k in opts:  # else its best option that rule 3 allows alone
                    if fits(dep_id, pkg, versions[k]):
                        joined = (group_of(dep_id, pkg, k), gain)
                        break
            if joined is None:
                continue  # left to the joint sets of step 3
            g, gain = joined
            assign(pair, g)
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
            if k < i or not fits(dep_id, pkg, pk.versions[k]):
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
            assign(pair, g)
            owner[pair] = g
            size[g] += 1

    out = []
    for (dep_id, pkg), g in owner.items():
        out.append((dep_id, pkg, packages[pkg].versions[g[1]]))

    # ---- 3. Rule 4 with joint sets: a deployment's exposure that no single upgrade can close
    # (rule 3) may still be closed by upgrading several of its packages together. Search each
    # remaining pair for the cheapest such set (in slots) and add it; repeat until a whole pass
    # adds nothing. Once the slots are full, only sets that cost no slot are added (shared
    # upgrades already in the plan), as in 2c.
    if requires:
        shared = {(g[0], packages[g[0]].versions[g[1]]) for g, n in size.items()
                  if n > 0 and g[0][0] != "plain"}
        solver = _Solver(snapshot, day, requires, packages, pair_open, new_base, dep_up,
                         requirers, shared)
        waiting = sorted((p for p in pair_opts if p[1] not in dep_up.get(p[0], {})),
                         key=lambda p: (-pair_opts[p][0][0], p[0], p[1]))
        tried: dict = {}  # pair -> (deployment generation, shared generation) of its last miss
        added = True
        while added and waiting:
            added = False
            for pair in waiting:
                dep_id, pkg = pair
                if pkg in dep_up.get(dep_id, {}):
                    continue
                stamp = (dep_gen.get(dep_id, 0), solver.shared_gen)
                if tried.get(pair) == stamp:
                    continue
                found = solver.solve(dep_id, pkg, max(slots - used, 0))
                if found is None:
                    tried[pair] = stamp
                    continue
                upgrades, cost = found
                for q, w in sorted(upgrades.items()):
                    dep_up.setdefault(dep_id, {})[q] = w
                    out.append((dep_id, q, w))
                    solver.add_shared(q, w)
                dep_gen[dep_id] = dep_gen.get(dep_id, 0) + 1
                used += cost
                added = True
            waiting = [p for p in waiting if p[1] not in dep_up.get(p[0], {})]

    out.sort(key=lambda u: (u[0], u[1]))
    return out


def _inside(key: tuple, ranges) -> bool:
    """in_ranges for a version given by its order key. A requirement names a package of its
    own release's ecosystem, so comparing the keys is comparing the versions."""
    for lo, hi in ranges:
        if (lo is None or key >= lo.key) and (hi is None or key < hi.key):
            return True
    return False


def _fits(running: dict, ups: dict, need: dict, rev: dict, requires, pkg: PackageId,
          v: Version) -> bool:
    """Rule 3 for a deployment running `running`, with upgrades `ups` already in the plan,
    when pkg moves to v as well (or instead of its upgrade in ups): pkg's new requirements
    hold, and so does every requirement on pkg. need: upgraded package -> the ranges its new
    release requires of pkg; rev: package -> [(running package, ranges it requires)]."""
    for y, rs in requires.get((pkg, v), ()):
        w = ups.get(y) or running.get(y)
        if w is None or not _inside(w.key, rs):
            return False
    vk = v.key
    for z, rs in rev.get(pkg, ()):
        if z not in ups and not _inside(vk, rs):
            return False
    for z, rs in need.items():
        if z != pkg and not _inside(vk, rs):
            return False
    return True


class _Budget(Exception):
    pass


class _Solver:
    """Finds, for one deployment and one of its packages with open exposures, the cheapest set
    of upgrades of that deployment (in slots) that rule 3 allows to be added to the plan
    together and that moves the package to a version closing one of its exposures.

    Search: the package is set to a closing version first; then, while some requirement of or
    on a changed package fails, either the required package moves into the range or the
    requiring package moves to a release whose requirement holds. Each package is set at most
    once on a branch, so the search is complete. Versions that no requirement range and no
    release's requirements tell apart are tried once. Branch and bound on the slot cost: the
    first set found fits the slots left, and the rest of the node budget looks for cheaper
    ones. Node budgets bound the worst case (the general problem is satisfiability)."""

    NODES_PER_SOLVE = 1500
    NODES_TOTAL = 6000

    def __init__(self, snapshot, day, requires, packages, pair_open, new_base, dep_up,
                 requirers, shared):
        self.snap = snapshot
        self.day = day
        self.requires = requires
        self.packages = packages
        self.pair_open = pair_open
        self.new_base = new_base
        self.dep_up = dep_up
        self.requirers = requirers
        self.shared = set()       # (package, version) of shared-slot upgrades in the plan
        self.shared_by_pkg = {}   # package -> those versions
        self.shared_gen = 0
        for q, w in shared:
            self.add_shared(q, w)
        self.total = 0
        self._bounds = None
        self._yanked = None
        self._paid = {}   # target class -> closing releases, best gain first
        self._memo = {}   # solve inputs -> result, for deployments running the same packages
        self._run_key = {}

    def add_shared(self, q, w):
        if q[0] != "plain" and (q, w) not in self.shared:
            self.shared.add((q, w))
            self.shared_by_pkg.setdefault(q, []).append(w)
            self.shared_gen += 1

    # -- versions -----------------------------------------------------------------------------
    def bounds(self, pkg):
        """Sorted ends of every requirement range on pkg: versions between two ends lie in the
        same requirement ranges."""
        if self._bounds is None:
            b: dict = {}
            for reqs in self.requires.values():
                for y, rs in reqs:
                    for lo, hi in rs:
                        s = b.setdefault(y, set())
                        if lo is not None:
                            s.add(lo)
                        if hi is not None:
                            s.add(hi)
            self._bounds = {y: sorted(s) for y, s in b.items()}
        return self._bounds.get(pkg, ())

    def yanked(self, pkg):
        if self._yanked is None:
            y: dict = {}
            for p, v in self.snap.yanked:
                y.setdefault(p, set()).add(v)
            self._yanked = y
        return self._yanked.get(pkg, ())

    def cost(self, pkg, v) -> int:
        return 0 if pkg[0] != "plain" and (pkg, v) in self.shared else 1

    def candidates(self, pkg, above, ok=None, within=None):
        """Releases of pkg newer than `above`, not yanked, inside the range `within` (if given)
        and for which ok(v) holds (if given), one per kind (requirement-range cell, its own
        requirements, slot cost), slot-free first, then oldest."""
        versions = self.snap.releases.get(pkg, ())
        yanked = self.yanked(pkg)
        bounds = self.bounds(pkg)
        lo, hi = bisect_right(versions, above), len(versions)
        if within is not None:
            introduced, fixed = within
            if introduced is not None:
                lo = max(lo, bisect_left(versions, introduced))
            if fixed is not None:
                hi = bisect_left(versions, fixed)
        seen = set()
        free, paid = [], []
        for v in versions[lo:hi]:
            if v in yanked or (ok is not None and not ok(v)):
                continue
            c = self.cost(pkg, v)
            # The requirement tuple by identity: equal lists in different objects are just
            # tried twice, never confused.
            kind = (bisect_right(bounds, v), id(self.requires.get((pkg, v), ())), c)
            if kind in seen:
                continue
            seen.add(kind)
            (free if c == 0 else paid).append(v)
        return free + paid

    def targets(self, dep_id, pkg, free_only):
        """Closing releases of pkg for this deployment: first those already shared in the plan
        (no slot), best gain first; then, unless free_only, one release per kind (advisory
        cell, requirement-range cell, own requirements), best gain first, ties newest."""
        i, crit, open_cost = self.pair_open[(dep_id, pkg)]
        pk = self.packages[pkg]
        C = sum(open_cost.values())

        def gain(k):
            j = bisect_right(pk.starts, k) - 1
            inside = pk.containing_at(pk.starts[j])
            if all(aid in inside for aid in open_cost):
                return None  # closes nothing
            corr = sum(cst - crit * self.new_base[aid] for aid, cst in open_cost.items()
                       if aid in inside)
            return C - corr - crit * sum(self.new_base[aid] for aid in inside)

        free = []  # i is the index of the first release newer than the one running
        for v in self.shared_by_pkg.get(pkg, ()):
            k = bisect_left(pk.versions, v)
            if k >= i:
                g = gain(k)
                if g is not None:
                    free.append((-g, -k, v))
        free.sort()
        out = [v for _, _, v in free]
        if free_only:
            return out
        key = (pkg, i, crit, frozenset(open_cost.items()))
        paid = self._paid.get(key)
        if paid is None:
            yanked = self.yanked(pkg)
            bounds = self.bounds(pkg)
            seen = set()
            found = []
            for k in range(i, len(pk.versions)):
                v = pk.versions[k]
                if v in yanked:
                    continue
                j = bisect_right(pk.starts, k) - 1
                kind = (j, bisect_right(bounds, v), id(self.requires.get((pkg, v), ())))
                if kind in seen:
                    continue
                g = gain(k)
                if g is None:
                    continue
                seen.add(kind)
                found.append((-g, -k, v))
            found.sort()
            paid = self._paid[key] = [v for _, _, v in found]
        return out + paid

    # -- search -------------------------------------------------------------------------------
    def solve(self, dep_id, pkg, remaining):
        self.running = self.snap.deployments[dep_id].packages
        self.fixed = self.dep_up.get(dep_id, {})
        run_key = self._run_key.get(dep_id)
        if run_key is None:
            run_key = self._run_key[dep_id] = frozenset(self.running.items())
        i, crit, open_cost = self.pair_open[(dep_id, pkg)]
        memo_key = (pkg, run_key, frozenset(self.fixed.items()), crit,
                    frozenset(open_cost.items()), self.shared_gen, remaining)
        if memo_key in self._memo:
            return self._memo[memo_key]
        if self.total >= self.NODES_TOTAL:
            return None
        self.rev = self.requirers(dep_id)
        self.nodes = 0
        self.best = None
        self.bound = remaining  # a set must cost at most this; lowered as cheaper sets appear
        self.seen = set()  # partial sets already searched: the bound only falls, so a second
        #                    visit cannot find anything the first did not
        complete = True
        try:
            for t in self.targets(dep_id, pkg, free_only=remaining == 0):
                c = self.cost(pkg, t)
                if c <= self.bound:
                    self._dfs({pkg: t}, c)
                if self.best is not None and self.best[1] == 0:
                    break
        except _Budget:
            complete = False
        finally:
            self.total += self.nodes
        if complete:
            self._memo[memo_key] = self.best
        return self.best

    def _after(self, assign, q):
        return assign.get(q) or self.fixed.get(q) or self.running.get(q)

    def _violation(self, assign):
        """The first requirement of or on a changed package that fails, as (requiring
        package, required package, ranges), or None."""
        req = self.requires
        changed = sorted(set(assign) | set(self.fixed))
        for q in changed:
            for y, rs in req.get((q, self._after(assign, q)), ()):
                w = self._after(assign, y)
                if w is None or not _inside(w.key, rs):
                    return q, y, rs
        for q in changed:
            wk = self._after(assign, q).key
            for z, rs in self.rev.get(q, ()):
                if z not in assign and z not in self.fixed and not _inside(wk, rs):
                    return z, q, rs
        return None

    def _dfs(self, assign, cost):
        """Search the completions of assign; record each cheaper consistent set in best."""
        state = frozenset(assign.items())
        if state in self.seen:
            return
        self.seen.add(state)
        self.nodes += 1
        if self.nodes > self.NODES_PER_SOLVE or self.total + self.nodes > self.NODES_TOTAL:
            raise _Budget
        bad = self._violation(assign)
        if bad is None:
            self.best = (dict(assign), cost)
            self.bound = cost - 1
            return
        z, y, rs = bad
        # (a) move the required package into the range
        if y in self.running and y not in assign and y not in self.fixed:
            if len(rs) == 1:
                found = self.candidates(y, self.running[y], within=rs[0])
            else:
                found = self.candidates(y, self.running[y], ok=lambda v: in_ranges(v, rs))
            for w in found:
                c = cost + self.cost(y, w)
                if c > self.bound:
                    continue
                assign[y] = w
                self._dfs(assign, c)
                del assign[y]
        # (b) move the requiring package to a release whose requirement on y holds
        if z not in assign and z not in self.fixed:
            yv = self._after(assign, y)

            def holds(v):
                for q, qrs in self.requires.get((z, v), ()):
                    if q == y and (yv is None or not in_ranges(yv, qrs)):
                        return False
                return True
            for w in self.candidates(z, self.running[z], holds):
                c = cost + self.cost(z, w)
                if c > self.bound:
                    continue
                assign[z] = w
                self._dfs(assign, c)
                del assign[z]
