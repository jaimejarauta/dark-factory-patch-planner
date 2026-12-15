"""Patch plan policy (stage 1 spec sections 1, 10, 11 and 14). Won the stage 1 bake-off
as variant B.

plan(snapshot, day, slots) is pure and deterministic.

Rules it keeps (spec section 1):
  3. Only deployments whose windows include `day`, only packages they run, only to a
     released version newer than the running one; at most `slots` upgrades and at most one
     per deployment and package.
  4. It returns fewer than `slots` upgrades only when no deployment/package pair is left on
     which some newer released version would close an open exposure.

How it chooses (to lower the quarter's loss, section 11):
  * A candidate is a (deployment, package) pair in today's windows where some newer
    release closes at least one open exposure. Each candidate gets one upgrade.
  * Its target is the newer release, among those that close an open exposure, with the
    largest gain: the cost of the exposures the version closes minus the cost of the
    exposures it would newly open (advisories whose ranges contain the target but not the
    running version). Ties go to the newest such version (measured better than the oldest).
  * A cost is an exposure's expected weight summed over the next HORIZON days, starting
    today: x5 on days after its fix-by day, x10 once exploited, and for an advisory not yet
    exploited the expected multiplier from its likelihood (see EXPLOIT_T).
  * Candidates are taken by gain, highest first; ties go to the lower deployment_id, then the
    lower package name.

Speed: each advisory range covers a contiguous run of a package's sorted releases, so the
releases split into segments whose versions lie in exactly the same advisories. A pair is
scored once per segment (at the segment's newest version), updating the gain as advisories
enter and leave, instead of once per version and advisory.

All ranking arithmetic is in integers, so the result never depends on float rounding.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right

from app.domain import Advisory, Snapshot, Version, fix_by_for, in_ranges

# Days of weight counted for an exposure. 7 measured better than "until the next window"
# and than a forward schedule of the next 14 days (Evaluator, real generator).
HORIZON = 7

# An advisory not yet exploited is expected to become exploited with probability
# likelihood / 1000, reached linearly over EXPLOIT_T days. Its expected multiplier on the
# k-th day ahead is 1 + 9 * min(1, likelihood * k / (1000 * EXPLOIT_T)). Measured better than
# ignoring likelihood (Evaluator: 51.09 vs 50.64 over 10 quarters).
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


def plan(snapshot: Snapshot, day: int, slots: int) -> list[tuple[str, str, Version]]:
    if slots <= 0:
        return []

    advisories = snapshot.advisories
    deployments = snapshot.deployments

    # Open exposures grouped by (deployment, package), for deployments in today's window.
    open_by_pair: dict[tuple[str, str], list] = {}
    for e in snapshot.exposures:
        dep = deployments.get(e.deployment_id)
        if dep is None or day % 7 not in dep.windows or e.package not in dep.packages:
            continue
        open_by_pair.setdefault((e.deployment_id, e.package), []).append(e)
    if not open_by_pair:
        return []

    advs_by_pkg: dict[str, list[Advisory]] = {}
    for a in advisories.values():
        advs_by_pkg.setdefault(a.package, []).append(a)

    packages: dict[str, _Package] = {}
    # Cost of an exposure a version would newly open depends only on (criticality, advisory).
    new_cost_cache: dict[tuple[int, str], int] = {}

    def new_cost(crit: int, aid: str) -> int:
        got = new_cost_cache.get((crit, aid))
        if got is None:
            a = advisories[aid]
            got = _cost(crit * a.severity, a, day, fix_by_for(a.severity, day))
            new_cost_cache[(crit, aid)] = got
        return got

    # An open exposure's cost is criticality x severity x a factor that depends only on the
    # advisory and how many horizon days fall after its fix-by day.
    factor_cache: dict[tuple[str, int], int] = {}

    def open_cost_of(crit: int, a: Advisory, fix_by: int) -> int:
        overdue_from = min(max(0, fix_by + 1 - day), HORIZON)
        f = factor_cache.get((a.advisory_id, overdue_from))
        if f is None:
            f = _cost(1, a, day, fix_by)
            factor_cache[(a.advisory_id, overdue_from)] = f
        return crit * a.severity * f

    scored = []  # (-gain, deployment_id, package, version)
    for (dep_id, pkg), exps in open_by_pair.items():
        dep = deployments[dep_id]
        cur = dep.packages[pkg]
        p = packages.get(pkg)
        if p is None:
            p = _Package(sorted(snapshot.releases.get(pkg, ())), advs_by_pkg.get(pkg, []))
            packages[pkg] = p
        versions = p.versions
        i = bisect_right(versions, cur)  # first newer release
        if i >= len(versions):
            continue
        crit = dep.criticality

        open_cost = {}
        for e in exps:
            a = advisories[e.advisory_id]
            open_cost[e.advisory_id] = open_cost_of(crit, a, e.fix_by)

        # Gain and number of closed exposures at versions[i].
        inside = p.containing_at(i)
        gain, n_closed = 0, 0
        for aid, c in open_cost.items():
            if aid not in inside:
                gain += c
                n_closed += 1
        for aid in inside:
            if aid not in open_cost:
                gain -= new_cost(crit, aid)

        # Walk the segments from the one holding index i; score each at its newest version.
        newest, leaves, enters = p.newest, p.leaves, p.enters
        j = bisect_right(p.starts, i) - 1
        last = len(newest) - 1
        best_gain, best_version = 0, None
        while True:
            if n_closed and (best_version is None or gain >= best_gain):  # ties: newest
                best_gain, best_version = gain, newest[j]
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
        if best_version is not None:
            scored.append((-best_gain, dep_id, pkg, best_version))

    scored.sort()
    return [(dep_id, pkg, v) for _, dep_id, pkg, v in scored[:slots]]
