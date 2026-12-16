"""Joint upgrade sets (stage 3, rules 3 and 4).

Rule 4: a plan may leave slots unused only when no set of upgrades of one deployment, which
rule 3 allows to be added to the plan together, would close an open exposure. Rule 3: after a
deployment's upgrades are carried out together, every requirement of an upgraded package
holds, and so does every requirement on an upgraded package.

    s = SetSearch(snapshot, day)
    s.add(dep_id, pkg, version)          # each upgrade the plan takes
    ups = s.find(dep_id, pkg, slots_left=k, deadline=t)
    s.status                             # "found", "none" (proven) or "timeout"
    s.complete                           # True when the search finished (so a found set
                                         # is the cheapest, and "none" is a proof)

find() looks for a set of new upgrades of one deployment that moves `pkg` to a version
closing one of its open exposures (or the given advisory), that rule 3 allows together with
the deployment's upgrades already in the plan, and that takes at most `slots_left` slots
(a wren/heron/crane package and version already in the plan takes none). Among the sets it
finds it returns one with the fewest slots (or upgrades). It never changes the plan.

How it searches. Start with `pkg` at a closing version. While some requirement of or on a
changed package fails, either move the required package into the range, or move the
requiring package to a release whose requirement holds. Each package is set at most once
on a branch, so the search is complete; branch and bound keeps the cheapest set.
What keeps it fast:
  * Every failing requirement forces one package to move (the requiring one if it has not
    moved on this branch, else the required one); the search branches on the forced
    package with the fewest usable releases.
  * A lower bound on what a release still costs: the cheapest chain of moves its
    requirements force, through releases newer than the running ones (cycles count as
    free when a chain comes back to them, so it never overestimates). A release whose requirements
    cannot be met at all is dead and never tried. Branches and starting versions whose
    bound does not fit the slots left, or cannot beat the best set found, are cut.
  * Releases that no requirement range tells apart and that require the same things are
    tried once; candidate lists, bounds and finished answers are memoised per deployment
    state, and a finished answer for fewest slots also answers other slot bounds.
A deadline (absolute time.perf_counter() value) or the node budget stops it: then complete
is False, and status is "found" if a set was found by then (it may not be the cheapest),
else "timeout". Pass a deadline: without one a hard search runs up to NODES_PER_FIND nodes.
"""
from __future__ import annotations

import time
from bisect import bisect_left, bisect_right

from app.domain import PackageId, Version, in_windows, is_frozen

NODES_PER_FIND = 50_000  # safety bound besides the caller's deadline
_INF = 1 << 60
_MISSING = object()


class _Stop(Exception):
    pass


def _inside(key: tuple, ranges) -> bool:
    """in_ranges for a version given by its order key (a requirement names a package of its
    own ecosystem, so comparing keys is comparing versions)."""
    for lo, hi in ranges:
        if (lo is None or key >= lo.key) and (hi is None or key < hi.key):
            return True
    return False


class SetSearch:
    def __init__(self, snapshot, day: int):
        self.snap = snapshot
        self.day = day
        self.requires = getattr(snapshot, "requires", None) or {}
        self.yanked: dict[PackageId, set] = {}
        for p, v in getattr(snapshot, "yanked", ()) or ():
            self.yanked.setdefault(p, set()).add(v)
        self.plan: dict[str, dict[PackageId, Version]] = {}
        self.shared: set = set()       # (package, version) of wren/heron/crane upgrades
        self.shared_gen = 0
        self.status = None
        self.complete = True
        self._rel: dict = {}           # package -> (non-yanked releases, their keys)
        self._bounds = None            # package -> sorted keys of every requirement bound on it
        self._open = None              # (deployment, package) -> open advisory ids
        self._rev: dict = {}           # deployment -> package -> [(running requirer, ranges)]
        self._run_key: dict = {}
        self._need_by_ctx: dict = {}
        self._infl_by_ctx: dict = {}
        self._cand_by_ctx: dict = {}
        self._holds: dict = {}
        self._cells: dict = {}
        self._reach: dict = {}
        self._fwd = None
        self._stack: set = set()       # packages on the chain the lower bound is following
        self._memo: dict = {}

    # -- the plan --------------------------------------------------------------------------
    def add(self, dep_id: str, pkg: PackageId, version: Version) -> None:
        """Record an upgrade the plan takes."""
        self.plan.setdefault(dep_id, {})[pkg] = version
        if pkg[0] != "plain" and (pkg, version) not in self.shared:
            self.shared.add((pkg, version))
            self.shared_gen += 1

    # -- indexes -----------------------------------------------------------------------------
    def releases(self, pkg):
        got = self._rel.get(pkg)
        if got is None:
            y = self.yanked.get(pkg, ())
            vs = [v for v in self.snap.releases.get(pkg, ()) if v not in y]
            got = self._rel[pkg] = (vs, [v.key for v in vs])
        return got

    def bounds(self, pkg):
        if self._bounds is None:
            b: dict = {}
            for reqs in self.requires.values():
                for y, rs in reqs:
                    s = b.setdefault(y, set())
                    for lo, hi in rs:
                        if lo is not None:
                            s.add(lo.key)
                        if hi is not None:
                            s.add(hi.key)
            self._bounds = {y: sorted(s) for y, s in b.items()}
        return self._bounds.get(pkg, ())

    def open_advisories(self, dep_id, pkg):
        if self._open is None:
            o: dict = {}
            for e in self.snap.exposures:
                o.setdefault((e.deployment_id, e.package), []).append(e.advisory_id)
            self._open = o
        return self._open.get((dep_id, pkg), ())

    def requirers(self, dep_id):
        got = self._rev.get(dep_id)
        if got is None:
            got = {}
            for z, zv in self.snap.deployments[dep_id].packages.items():
                for y, rs in self.requires.get((z, zv), ()):
                    got.setdefault(y, []).append((z, rs))
            self._rev[dep_id] = got
        return got

    def cost(self, q, v) -> int:
        """Slots an upgrade of q to v adds to the plan."""
        return 0 if q[0] != "plain" and (q, v) in self.shared else 1

    # -- the search --------------------------------------------------------------------------
    def forward(self, pkg):
        """Packages some release of pkg requires."""
        if self._fwd is None:
            f: dict = {}
            for (q, _v), reqs in self.requires.items():
                for y, _rs in reqs:
                    f.setdefault(q, set()).add(y)
            self._fwd = f
        return self._fwd.get(pkg, ())

    def reach(self, p):
        """Packages that some chain of requirements from a release of p names."""
        got = self._reach.get(p)
        if got is None:
            got = set()
            todo = [p]
            while todo:
                for y in self.forward(todo.pop()):
                    if y not in got:
                        got.add(y)
                        todo.append(y)
            self._reach[p] = got
        return got

    def influence(self, p):
        """Packages a change of p can force to change on this deployment: those its releases
        require, those whose running release requires it, and so on."""
        got = self.infl_memo.get(p)
        if got is None:
            got = set()
            todo = [p]
            while todo:
                q = todo.pop()
                for y in self.forward(q):
                    if y in self.run and y not in got:
                        got.add(y)
                        todo.append(y)
                for z, _rs in self.rev.get(q, ()):
                    if z not in got:
                        got.add(z)
                        todo.append(z)
            got.discard(p)
            self.infl_memo[p] = got
        return got

    def find(self, dep_id: str, pkg: PackageId, slots_left=None, deadline=None,
             advisory_id=None, fewest: str = "slots", targets=None):
        snap = self.snap
        d = snap.deployments.get(dep_id)
        self.status = "none"  # also for early returns: not in a window, frozen, not run, ...
        self.complete = True
        if d is None or not in_windows(self.day, d.windows) \
                or is_frozen(self.day, getattr(d, "freezes", ())):
            return None
        run = d.packages
        fixed = self.plan.get(dep_id, {})
        if pkg not in run or pkg in fixed:
            return None
        aids = [advisory_id] if advisory_id is not None else list(self.open_advisories(dep_id, pkg))
        advs = [snap.advisories[a] for a in aids if a in snap.advisories]
        rk = run[pkg].key
        advs = [a for a in advs if _inside(rk, a.ranges)]  # only exposures that are open
        if not advs:
            return None
        bound = _INF if slots_left is None else slots_left
        if bound < 0:
            return None
        run_key = self._run_key.get(dep_id)
        if run_key is None:
            run_key = self._run_key[dep_id] = frozenset(run.items())
        fixed_key = frozenset(fixed.items())
        by_upgrades = fewest == "upgrades"
        memo_key = (run_key, fixed_key, pkg, tuple(a.advisory_id for a in advs),
                    by_upgrades, self.shared_gen,
                    tuple(targets) if targets is not None else None)
        hit = self._recall(memo_key, bound, by_upgrades)
        if hit is not None:
            self.status, best = hit
            return dict(best) if best else None
        if deadline is not None and time.perf_counter() > deadline:
            self.status = "timeout"
            self.complete = False
            return None

        # per-find state
        self.run, self.fixed, self.rev = run, fixed, self.requirers(dep_id)
        ctx = (run_key, fixed_key)
        self.infl_memo = self._infl_by_ctx.setdefault(ctx, {})
        self.cand_memo = self._cand_by_ctx.setdefault((ctx, self.shared_gen), {})
        self.need_memo = self._need_by_ctx.setdefault((ctx, by_upgrades, self.shared_gen), {})
        self.by_upgrades = by_upgrades
        self.slot_bound = bound
        self.best = None
        self.best_metric = _INF
        self.seen = set()
        self._stack.clear()
        self.nodes = 0
        self.deadline = deadline

        def closes(v):
            k = v.key
            return [a.advisory_id for a in advs if not _inside(k, a.ranges)]

        vs, keys = self.releases(pkg)
        if targets is None:
            cands = vs[bisect_right(keys, rk):]
        else:
            cands = [v for v in targets if v > run[pkg] and v not in self.yanked.get(pkg, ())
                     and v in self.snap.releases.get(pkg, ())]
        bnds = self.bounds(pkg)
        roots, kinds = [], set()
        for v in cands:
            closed = closes(v)
            if not closed:
                continue
            kind = (tuple(closed), bisect_right(bnds, v.key),
                    id(self.requires.get((pkg, v), ())), self.cost(pkg, v))
            if kind in kinds:
                continue
            kinds.add(kind)
            roots.append(v)
        complete = True
        try:
            for v in roots:
                if deadline is not None and time.perf_counter() > deadline:
                    raise _Stop
                if not self.alive(pkg, v):
                    continue
                # a lower bound on what its requirements still cost, with pkg itself at v
                n = self._need_at(pkg, v, {pkg: v}, {})
                if n is None:
                    continue
                c = self.cost(pkg, v)
                if c > self.slot_bound or self.metric(c, 1) + n >= self.best_metric:
                    continue
                if not by_upgrades and c + n > self.slot_bound:
                    continue
                self._dfs({pkg: v}, c, 1)
                if self.best is not None and self.best_metric == (1 if by_upgrades else 0):
                    break  # nothing can be cheaper
        except _Stop:
            complete = False
        self.complete = complete
        if self.best is not None:
            self.status = "found"
        else:
            self.status = "none" if complete else "timeout"
        if complete:
            self._memo.setdefault(memo_key, []).append(
                (bound, self.status, self.best, self.best_metric))
        return dict(self.best) if self.best else None

    def _recall(self, memo_key, bound, by_upgrades):
        """A finished search of the same question. Fewest slots does not depend on the slot
        bound once the bound admits it: a set of m slots found under bound B is the cheapest
        of all, so it answers every bound >= m, and every bound < m has none; 'none' under
        B answers every bound <= B. Fewest upgrades is recalled for the same bound only."""
        for b, status, best, m in self._memo.get(memo_key, ()):
            if by_upgrades:
                if b == bound:
                    return status, best
            elif status == "found":
                return (status, best) if m <= bound else ("none", None)
            elif bound <= b:
                return status, None
        return None

    def metric(self, slots, ups):
        return ups if self.by_upgrades else slots

    def unit(self, q, v):
        """What one upgrade adds to the metric being minimised."""
        return 1 if self.by_upgrades else self.cost(q, v)

    def need(self, q, v):
        """A lower bound on what the requirements of release v of q still cost (in the metric)
        on this deployment, or None when (q, v) is dead (see the module docstring). It is the
        dearest of the cheapest chains of moves its requirements force. A package already on
        the chain being followed counts as free (it is paid for once, at its first place), so
        the bound never overestimates and nothing alive is ever called dead."""
        memo = self.need_memo
        got = memo.get((q, v), _MISSING)
        if got is not _MISSING:
            return got
        memo[(q, v)] = 0
        run, fixed, stack = self.run, self.fixed, self._stack
        pushed = q not in stack
        stack.add(q)
        worst = 0
        for y, rs in self.requires.get((q, v), ()):
            if y in stack:
                continue  # already counted on this chain
            if y in fixed:
                if not _inside(fixed[y].key, rs):
                    worst = None
                    break
                continue
            ry = run.get(y)
            if ry is None:
                worst = None
                break
            if _inside(ry.key, rs):
                continue
            floor = 1 if self.by_upgrades or y[0] == "plain" else 0
            best = None
            for w in self._in_range(y, ry, rs):
                n = self.need(y, w)
                if n is None:
                    continue
                c = self.unit(y, w) + n
                if best is None or c < best:
                    best = c
                    if best <= floor:
                        break
            if best is None:
                worst = None
                break
            if best > worst:
                worst = best
        if pushed:
            stack.discard(q)
        memo[(q, v)] = worst
        return worst

    def alive(self, q, v) -> bool:
        return self.need(q, v) is not None

    def _need_at(self, q, v, assign, memo):
        """need(q, v) on the current branch: packages already set on it count as they are set
        (a requirement they fail cannot be mended), the others as running. A lower bound on
        what moving q to v still costs, or None when it cannot be done on this branch."""
        key = (q, v)
        if key in memo:
            return memo[key]
        if assign.keys().isdisjoint(self.reach(q)):
            return self.need(q, v)  # nothing on this branch can touch it
        memo[key] = 0
        run, fixed, stack = self.run, self.fixed, self._stack
        pushed = q not in stack
        stack.add(q)
        worst = 0
        for y, rs in self.requires.get((q, v), ()):
            w = assign.get(y) or fixed.get(y)
            if w is not None:
                if not _inside(w.key, rs):
                    worst = None
                    break
                continue
            if y in stack:
                continue  # already counted on this chain
            ry = run.get(y)
            if ry is None:
                worst = None
                break
            if _inside(ry.key, rs):
                continue
            floor = 1 if self.by_upgrades or y[0] == "plain" else 0
            best = None
            for w in self._in_range(y, ry, rs):
                if not self.alive(y, w):
                    continue
                n = self._need_at(y, w, assign, memo)
                if n is None:
                    continue
                c = self.unit(y, w) + n
                if best is None or c < best:
                    best = c
                    if best <= floor:
                        break
            if best is None:
                worst = None
                break
            if best > worst:
                worst = best
        if pushed:
            stack.discard(q)
        memo[key] = worst
        return worst

    def _in_range(self, y, above, rs):
        """Non-yanked releases of y newer than `above` and inside the ranges, oldest first."""
        vs, keys = self.releases(y)
        lo0 = bisect_right(keys, above.key)
        for lo, hi in rs:
            a = lo0 if lo is None else max(lo0, bisect_left(keys, lo.key))
            b = len(vs) if hi is None else bisect_left(keys, hi.key)
            for i in range(a, b):
                yield vs[i]

    def _candidates(self, q, conds):
        """Live releases of q newer than the running one that meet every condition, one per
        kind (requirement-range cell, own requirements, slot cost), slot-free first, then
        oldest. A condition is ("in", ranges): the release lies in the ranges, or
        ("holds", y, w): its requirements on y hold for y at w."""
        # a requirement on y holds or fails alike for every version of y in one cell of y's
        # requirement bounds, so conditions are keyed by cell
        norm = []
        for c in conds:
            if c[0] == "in":
                norm.append(c)
            else:
                w = c[2]
                norm.append(("holds", c[1],
                             None if w is None else bisect_right(self.bounds(c[1]), w.key)))
        key = (q, tuple(norm))
        got = self.cand_memo.get(key)
        if got is not None:
            return got
        vs, keys = self.releases(q)
        start = bisect_right(keys, self.run[q].key)
        pool = None
        for c in norm:
            if c[0] == "in":
                idx = set()
                for lo, hi in c[1]:
                    a = start if lo is None else max(start, bisect_left(keys, lo.key))
                    b = len(vs) if hi is None else bisect_left(keys, hi.key)
                    idx.update(range(a, b))
            else:
                idx = self._holding(q, c[1], c[2], conds[norm.index(c)][2])
            pool = idx if pool is None else pool & idx
        order = sorted(i for i in pool if i >= start) if pool is not None \
            else range(start, len(vs))
        bnds = self.bounds(q)
        seen = set()
        free, paid = [], []
        for i in order:
            v = vs[i]
            c = self.cost(q, v)
            kind = (bisect_right(bnds, v.key), id(self.requires.get((q, v), ())), c)
            if kind in seen:
                continue
            seen.add(kind)
            if self.alive(q, v):
                (free if c == 0 else paid).append(v)
        got = self.cand_memo[key] = free + paid
        return got

    def _holding(self, z, y, cell, w):
        """Indices of z's (non-yanked) releases whose requirements on y hold for y at w (a
        version in the given cell of y's requirement bounds; None: y is not running)."""
        key = (z, y, cell)
        got = self._holds.get(key)
        if got is not None:
            return got
        cells = self._cells.get((z, y))
        if cells is None:
            # per release of z: free of requirements on y, or the bound cells of y each of its
            # requirements on y accepts. A range [lo, hi) accepts the cells cell(lo) ..
            # cell(hi) - 1, where cell(x) counts the bounds <= x.
            bnds = self.bounds(y)
            top = len(bnds) + 1
            free, ruled = set(), []
            by_cell: dict = {}
            budget = 64 * (len(self.releases(z)[0]) + 1)
            for i, v in enumerate(self.releases(z)[0]):
                spans = [[(0 if lo is None else bisect_right(bnds, lo.key),
                           top if hi is None else bisect_right(bnds, hi.key)) for lo, hi in rs]
                         for r, rs in self.requires.get((z, v), ()) if r == y]
                if not spans:
                    free.add(i)
                elif len(spans) == 1 and sum(b - a for a, b in spans[0]) <= budget:
                    for a, b in spans[0]:
                        budget -= b - a
                        for c in range(a, b):
                            by_cell.setdefault(c, set()).add(i)
                else:
                    ruled.append((i, spans))
            cells = self._cells[(z, y)] = (free, by_cell, ruled)
        free, by_cell, ruled = cells
        got = set(free)
        if cell is not None:
            got |= by_cell.get(cell, set())
            for i, spans in ruled:
                if all(any(a <= cell < b for a, b in sp) for sp in spans):
                    got.add(i)
        self._holds[key] = got
        return got

    def _after(self, assign, q):
        return assign.get(q) or self.fixed.get(q) or self.run.get(q)

    def _violations(self, assign):
        """Every requirement of or on a changed package that fails, as (requiring package,
        required package, ranges)."""
        req = self.requires
        out = []
        changed = sorted(set(assign) | set(self.fixed))
        for q in changed:
            for y, rs in req.get((q, self._after(assign, q)), ()):
                w = self._after(assign, y)
                if w is None or not _inside(w.key, rs):
                    out.append((q, y, rs))
        for q in changed:
            wk = self._after(assign, q).key
            for z, rs in self.rev.get(q, ()):
                if z not in assign and z not in self.fixed and not _inside(wk, rs):
                    out.append((z, q, rs))
        return out

    def _dfs(self, assign, slots, ups):
        metric = self.metric(slots, ups)
        if metric >= self.best_metric:
            return
        state = frozenset(assign.items())
        if state in self.seen:
            return
        self.seen.add(state)
        self.nodes += 1
        if self.nodes > NODES_PER_FIND or (
                self.deadline is not None and time.perf_counter() > self.deadline):
            raise _Stop
        bad = self._violations(assign)
        if not bad:
            self.best = dict(assign)
            self.best_metric = metric
            return
        run, fixed = self.run, self.fixed
        # Each failing requirement forces one package to move: the required one when the
        # requiring package has changed (it cannot change again), else the requiring one.
        forced: dict = {}
        for z, y, rs in bad:
            if z in assign or z in fixed:
                if y in assign or y in fixed or y not in run:
                    return  # nothing can mend it on this branch
                forced.setdefault(y, []).append(("in", rs))
            else:
                forced.setdefault(z, []).append(("holds", y, self._after(assign, y)))
        options = {p: self._candidates(p, conds) for p, conds in forced.items()}
        # Lower bound: the forced package whose cheapest completion costs most, plus the
        # direct cost of each other forced package that its changes cannot reach. Candidates
        # that cannot be completed on this branch are dropped.
        memo: dict = {}
        full = {}
        for p in list(options):
            kept, low = [], None
            for w in options[p]:
                n = self._need_at(p, w, assign, memo)
                if n is None:
                    continue
                kept.append(w)
                c = self.unit(p, w) + n
                if low is None or c < low:
                    low = c
            if not kept:
                return
            options[p] = kept
            full[p] = low
        direct = {p: min(self.unit(p, w) for w in c) for p, c in options.items()}
        extra = 0
        for p in options:
            infl = self.influence(p)
            e = full[p] + sum(direct[q] for q in options if q != p and q not in infl)
            if e > extra:
                extra = e
        if metric + extra >= self.best_metric:
            return
        if not self.by_upgrades and slots + extra > self.slot_bound:
            return
        p = min(options, key=lambda q: (len(options[q]), q))
        for w in options[p]:
            c = slots + self.cost(p, w)
            if c > self.slot_bound:
                continue
            assign[p] = w
            self._dfs(assign, c, ups + 1)
            del assign[p]


def find_set(snapshot, day: int, dep_id: str, pkg: PackageId, proposed=(), slots_left=None,
             deadline=None, advisory_id=None, fewest: str = "slots", targets=None):
    """One-shot form: `proposed` is the plan so far, as (deployment_id, package, version)."""
    s = SetSearch(snapshot, day)
    for d, p, v in proposed:
        s.add(d, p, v)
    return s.find(dep_id, pkg, slots_left=slots_left, deadline=deadline,
                  advisory_id=advisory_id, fewest=fewest, targets=targets)
