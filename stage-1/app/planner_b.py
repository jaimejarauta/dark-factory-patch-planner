"""Patch plan policy, variant B (stage 1 spec sections 1, 10, 11 and 14).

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
    running version). Ties go to the newest such
    version (the Evaluator measured it better than the oldest on the real world).
  * A cost is an exposure's weight summed over the next HORIZON days, starting today, so an
    exposure about to pass its fix-by day (x5) counts more than its weight today says.
    Exploited advisories count x10 as in the weight; others count their expected multiplier
    from likelihood (see EXPLOIT_T).
  * Candidates are taken by gain, highest first; ties go to the lower deployment_id, then the
    lower package name.

All ranking arithmetic is in integers, so the result never depends on float rounding.
"""
from __future__ import annotations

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

    # (package, version) -> ids of the advisories whose ranges contain that version.
    containing_cache: dict[tuple[str, Version], frozenset] = {}

    def containing(pkg: str, v: Version) -> frozenset:
        got = containing_cache.get((pkg, v))
        if got is None:
            got = frozenset(a.advisory_id for a in advs_by_pkg.get(pkg, ())
                            if in_ranges(v, a.ranges))
            containing_cache[(pkg, v)] = got
        return got

    scored = []  # (-gain, deployment_id, package, version)
    for (dep_id, pkg), exps in open_by_pair.items():
        dep = deployments[dep_id]
        cur = dep.packages[pkg]
        newer = sorted(v for v in snapshot.releases.get(pkg, ()) if v > cur)
        if not newer:
            continue
        crit = dep.criticality

        open_cost = {}
        for e in exps:
            a = advisories[e.advisory_id]
            open_cost[e.advisory_id] = _cost(crit * a.severity, a, day, e.fix_by)
        open_ids = frozenset(open_cost)

        # Only versions that close at least one open exposure are targets.
        best_gain, best_version = 0, None
        for v in newer:
            inside = containing(pkg, v)
            closed = open_ids - inside
            if not closed:
                continue
            gain = sum(open_cost[aid] for aid in closed)
            for aid in inside - open_ids:
                a = advisories[aid]
                gain -= _cost(crit * a.severity, a, day, fix_by_for(a.severity, day))
            if best_version is None or gain >= best_gain:  # ascending: ties go to the newest
                best_gain, best_version = gain, v
        if best_version is not None:
            scored.append((-best_gain, dep_id, pkg, best_version))

    scored.sort()
    return [(dep_id, pkg, v) for _, dep_id, pkg, v in scored[:slots]]
