"""Calls the planner and makes sure the plan it returns keeps rules 3 and 4, as stage 3 states
them.

Slots (stage 2, "Plans"): the upgrades of one `wren`, `heron` or `crane` package to the same
version take one slot together; each upgrade of a `plain` package takes its own slot.
Rule 3 excludes yanked releases and deployments frozen on the plan's day (stage 2) and, since
stage 3, needs every requirement of an upgraded package, and every requirement on one, to hold
once a deployment's upgrades are carried out together.

The planner is app/planner.py. If it cannot be loaded, or raises, the plan is the starting
policy (what `enforce` does with an empty proposal).

`enforce` keeps a valid proposal as it is. From an invalid one it drops the upgrades that break
rule 3 on their own or go over the slots, then every upgrade of a deployment whose upgrades
together break a requirement. It names each upgrade's version as it was released and then runs
the stage-3 starting policy on top of what is left, which leaves no set of upgrades of one
deployment that rule 3 allows to be added and that would close an open exposure (rule 4):

* a walk takes the open exposures by weight (ties: lower deployment_id, then advisory_id) and
  gives each one whose deployment and package have no upgrade yet the oldest version that
  closes it and that rule 3 allows to be added; when a walk adds an upgrade, walk again;
* when a walk adds nothing, the first exposure on the list that some set of upgrades of its
  deployment, allowed together, would close gets such a set with the fewest upgrades, and the
  walks start again; stop when there is none.
"""
from __future__ import annotations

import bisect
import heapq
import importlib
import os
import sys
import time
import traceback

from . import domain
from .domain import Snapshot

_planner = None
_planner_name = None

# a set of upgrades is searched among at most this many upgrades, versions per choice and
# search steps per exposure (the sets the rules ask for are small)
MAX_SET = 6
MAX_CHOICES = 40
MAX_STEPS = 4000
# seconds a plan may spend looking for sets of upgrades (GUARD_SET_SECONDS); past it the
# plan is answered with what it has
SET_SECONDS = float(os.environ.get("GUARD_SET_SECONDS", "0.3"))


def planner_module() -> str:
    """PLANNER=a selects app/planner_a.py; b or unset selects app/planner.py."""
    return "app.planner_a" if os.environ.get("PLANNER", "").strip().lower() == "a" \
        else "app.planner"


def _load():
    global _planner, _planner_name
    name = planner_module()
    if _planner_name != name:
        _planner_name = name
        try:
            _planner = importlib.import_module(name).plan
        except Exception:
            print(f"planner {name} unavailable; using the starting policy", file=sys.stderr)
            traceback.print_exc()
            _planner = None
    return _planner


def make_plan(snap: Snapshot, day: int, slots: int) -> list:
    proposal = []
    plan = _load()
    if plan is not None:
        try:
            proposal = list(plan(snap, day, slots))
        except Exception:
            print("planner raised; using the starting policy", file=sys.stderr)
            traceback.print_exc()
            proposal = []
    return enforce(snap, day, slots, proposal)


def shares_slots(pkg) -> bool:
    return pkg[0] != "plain"


class _Plan:
    """Upgrades so far and the slots they take."""

    def __init__(self, slots: int):
        self.slots = slots
        self.used = 0
        self.groups = set()   # (package, version) of non-plain upgrades
        self.taken = set()    # (deployment, package)
        self.by_dep = {}      # deployment -> {package: version}
        self.out = []

    def cost(self, pkg, v) -> int:
        return 0 if shares_slots(pkg) and (pkg, v) in self.groups else 1

    def add(self, did, pkg, v) -> bool:
        """Adds an upgrade; True when it opened a new shared group."""
        self.used += self.cost(pkg, v)
        new_group = False
        if shares_slots(pkg) and (pkg, v) not in self.groups:
            self.groups.add((pkg, v))
            new_group = True
        self.taken.add((did, pkg))
        self.by_dep.setdefault(did, {})[pkg] = v
        self.out.append((did, pkg, v))
        return new_group


def _eligible(snap: Snapshot, day: int, did: str):
    d = snap.deployments.get(did)
    if d is None or not domain.in_windows(day, d.windows):
        return None
    if domain.is_frozen(day, getattr(d, "freezes", ())):
        return None
    return d


class _Guard:
    def __init__(self, snap: Snapshot, day: int, slots: int):
        self.snap = snap
        self.day = day
        self.requires = getattr(snap, "requires", None) or {}
        self.yanked = getattr(snap, "yanked", frozenset())
        self.plan = _Plan(slots)
        self.deadline = time.perf_counter() + SET_SECONDS
        self.out_of_time = False
        self._range_cache = {}
        self.dep_stamp = {}
        self._after_cache = {}
        self._on_cache = {}
        self.released = {}
        for pkg, vs in snap.releases.items():
            for v in vs:
                self.released.setdefault((pkg, v), v)

    # ---- rule 3 ----------------------------------------------------------------------------

    def reqs_ok(self, did: str, extra: dict) -> bool:
        """Rule 3's requirements for deployment `did` with its planned upgrades plus `extra`."""
        if not self.requires:
            return True
        d = self.snap.deployments[did]
        planned = self.plan.by_dep.get(did)
        after = dict(d.packages)
        upgraded = set(extra)
        if planned:
            after.update(planned)
            upgraded.update(planned)
        after.update(extra)
        return domain.requirements_ok(after, upgraded, self.requires)

    def _after(self, did: str) -> dict:
        """What the deployment runs once its planned upgrades are carried out (cached until
        its upgrades change)."""
        stamp = self.dep_stamp.get(did, 0)
        got = self._after_cache.get(did)
        if got is None or got[0] != stamp:
            after = dict(self.snap.deployments[did].packages)
            after.update(self.plan.by_dep.get(did, {}))
            got = (stamp, after)
            self._after_cache[did] = got
        return got[1]

    def single_ok(self, did: str, pkg, v) -> bool:
        """Rule 3's requirements when one more upgrade (pkg to v) joins a deployment whose
        planned upgrades keep them: v's own requirements hold, and every requirement on pkg
        of the other packages it then runs."""
        if not self.requires:
            return True
        after = self._after(did)
        stamp = self.dep_stamp.get(did, 0)
        got = self._on_cache.get((did, pkg))
        if got is None or got[0] != stamp:
            on = []
            for q, vq in after.items():
                if q != pkg:
                    for t, ranges in self.requires.get((q, vq), ()):
                        if t == pkg:
                            on.append(ranges)
            got = (stamp, on)
            self._on_cache[(did, pkg)] = got
        for ranges in got[1]:
            if not domain.in_ranges(v, ranges):
                return False
        for t, ranges in self.requires.get((pkg, v), ()):
            x = after.get(t)
            if x is None or not domain.in_ranges(x, ranges):
                return False
        return True

    def upgradable(self, pkg, cur, start=None):
        """Released, unyanked versions of `pkg` newer than `cur`, oldest first."""
        vs = self.snap.releases.get(pkg, ())
        i = bisect.bisect_right(vs, cur) if start is None else start
        yanked = self.yanked
        for j in range(i, len(vs)):
            v = vs[j]
            if (pkg, v) not in yanked:
                yield v

    # ---- the proposal ----------------------------------------------------------------------

    def take_proposal(self, proposal) -> int:
        snap, day = self.snap, self.day
        trial = _Plan(self.plan.slots)
        kept = []
        dropped = 0
        for item in proposal:
            try:
                did, pkg, ver = item
                pkg = tuple(pkg)
                rel = self.released.get((pkg, ver))
            except Exception:
                dropped += 1
                continue
            d = _eligible(snap, day, did)
            cur = d.packages.get(pkg) if d is not None else None
            if (cur is None or rel is None or (pkg, rel) in self.yanked or not rel > cur
                    or (did, pkg) in trial.taken
                    or trial.used + trial.cost(pkg, rel) > trial.slots):
                dropped += 1
                continue
            trial.add(did, pkg, rel)
            kept.append((did, pkg, rel))
        bad = set()
        if self.requires:
            for did, ups in trial.by_dep.items():
                d = snap.deployments[did]
                after = dict(d.packages)
                after.update(ups)
                if not domain.requirements_ok(after, set(ups), self.requires):
                    bad.add(did)
        for did, pkg, rel in kept:
            if did in bad:
                dropped += 1
            else:
                self.plan.add(did, pkg, rel)
        return dropped

    # ---- the starting policy ---------------------------------------------------------------

    def fill(self) -> int:
        snap, day, plan = self.snap, self.day, self.plan
        cands = []
        for e in snap.exposures:
            if (e.deployment_id, e.package) in plan.taken:
                continue
            d = _eligible(snap, day, e.deployment_id)
            if d is None:
                continue
            cur = d.packages.get(e.package)
            if cur is None:
                continue
            a = snap.advisories[e.advisory_id]
            cands.append((-domain.weight(e, a, d.criticality, day), e.deployment_id,
                          e.advisory_id, e.package, cur, a))
        if not cands:
            return 0
        cands.sort(key=lambda c: (c[0], c[1], c[2]))
        self.cands = cands
        n = len(cands)
        self.pending = [True] * n
        by_dep: dict[str, list[int]] = {}
        by_dp: dict[tuple, list[int]] = {}
        for i, c in enumerate(cands):
            by_dep.setdefault(c[1], []).append(i)
            by_dp.setdefault((c[1], c[3]), []).append(i)
        self.by_dep_idx = by_dep
        self.by_dp_idx = by_dp
        self.first_closing = {}   # (advisory, running version) -> index or None
        # the walk: every candidate is checked once, and again only when its deployment's
        # upgrades changed (with no free slot no new shared group can appear, so slots never
        # turn a failed candidate into one that fits)
        self.walk_dirty = set(range(n))
        # the sets: candidates whose search may succeed (cleared when it fails, until their
        # deployment changes or a new shared group appears while the search was cut by slots)
        self.set_dirty = list(range(n))
        self.set_dirty_in = set(range(n))
        self.slot_cut = set()
        self._heap = None
        added = 0
        while True:
            while True:
                got = self._walk()
                added += got
                if not got:
                    break
            got = self._add_a_set()
            if not got:
                break
            added += got
        return added

    def _closes(self, pkg, v, a) -> bool:
        return not domain.in_ranges(v, a.ranges)

    def _first_closing_index(self, i: int):
        """Index in releases[pkg] of the oldest version newer than the running one that
        closes the exposure, or None (cached: it depends only on the candidate)."""
        _, _, aid, pkg, cur, a = self.cands[i]
        got = self.first_closing.get((aid, cur), -1)
        if got != -1:
            return got
        vs = self.snap.releases.get(pkg, ())
        found = None
        for j in range(bisect.bisect_right(vs, cur), len(vs)):
            v = vs[j]
            if (pkg, v) not in self.yanked and self._closes(pkg, v, a):
                found = j
                break
        self.first_closing[(aid, cur)] = found
        return found

    def _allowed_version(self, i: int):
        """The oldest version that closes candidate i and that rule 3 allows to be added."""
        _, did, _, pkg, cur, a = self.cands[i]
        plan = self.plan
        if plan.used >= plan.slots and not shares_slots(pkg):
            return None
        start = self._first_closing_index(i)
        if start is None:
            return None
        vs = self.snap.releases[pkg]
        if plan.used < plan.slots:
            for j in range(start, len(vs)):
                v = vs[j]
                if (pkg, v) in self.yanked or not self._closes(pkg, v, a):
                    continue
                if self.single_ok(did, pkg, v):
                    return v
            return None
        if not shares_slots(pkg):
            return None
        first = vs[start]
        for g in sorted(v for p, v in plan.groups if p == pkg):
            if g >= first and self._closes(pkg, g, a) and self.single_ok(did, pkg, g):
                return g
        return None

    def _apply(self, did: str, ups: dict) -> None:
        """Adds a deployment's new upgrades and marks what they may change."""
        plan = self.plan
        self.dep_stamp[did] = self.dep_stamp.get(did, 0) + 1
        new_group = False
        for pkg, v in ups.items():
            new_group |= plan.add(did, pkg, v)
            for j in self.by_dp_idx.get((did, pkg), ()):
                self.pending[j] = False
        if self.requires:
            for j in self.by_dep_idx.get(did, ()):
                if self.pending[j]:
                    self._mark(j)
        if new_group and self.slot_cut:
            for j in list(self.slot_cut):
                self._mark_set(j)
            self.slot_cut.clear()

    def _mark(self, j: int) -> None:
        # a candidate still ahead in the running walk is checked in it; others in the next
        if self._heap is not None and j > self._pos:
            if j not in self._in_heap:
                heapq.heappush(self._heap, j)
                self._in_heap.add(j)
        else:
            self.walk_dirty.add(j)
        self._mark_set(j)

    def _mark_set(self, j: int) -> None:
        if j not in self.set_dirty_in:
            self.set_dirty_in.add(j)
            heapq.heappush(self.set_dirty, j)

    def _walk(self) -> int:
        heap = sorted(self.walk_dirty)  # a sorted list is a heap
        self.walk_dirty = set()
        self._heap, self._in_heap, self._pos = heap, set(heap), -1
        added = 0
        while heap:
            i = heapq.heappop(heap)
            self._in_heap.discard(i)
            self._pos = i
            if not self.pending[i]:
                continue
            v = self._allowed_version(i)
            if v is None:
                continue
            self._apply(self.cands[i][1], {self.cands[i][3]: v})
            added += 1
        self._heap = None
        return added

    def _add_a_set(self) -> int:
        """The first candidate (in list order) that some allowed set of upgrades of its
        deployment closes gets such a set with the fewest upgrades."""
        if not self.requires:
            return 0  # with no requirements a set never closes what a single upgrade can't
        if self.plan.used >= self.plan.slots and not self.plan.groups:
            return 0  # nothing more fits
        heap = self.set_dirty
        while heap:
            if time.perf_counter() > self.deadline:
                if not self.out_of_time:
                    self.out_of_time = True
                    print("plan: out of time looking for sets of upgrades", file=sys.stderr)
                return 0
            i = heapq.heappop(heap)
            self.set_dirty_in.discard(i)
            if not self.pending[i]:
                continue
            found, cut = self._search_set(i)
            if found is None:
                if cut:
                    self.slot_cut.add(i)
                continue
            self._apply(self.cands[i][1], found)
            return len(found)
        return 0

    # ---- sets of upgrades ------------------------------------------------------------------

    def _search_set(self, i: int):
        """(fewest-upgrades set closing candidate i that rule 3 allows to be added, or None;
        whether slots cut the search)."""
        _, did, _, pkg, cur, a = self.cands[i]
        start = self._first_closing_index(i)
        if start is None:
            return None, False
        free = self.plan.slots - self.plan.used
        if free <= 0 and not shares_slots(pkg):
            return None, True
        d = self.snap.deployments[did]
        planned = self.plan.by_dep.get(did, {})
        base = dict(d.packages)
        base.update(planned)
        fixed = set(planned)
        vs = self.snap.releases[pkg]
        firsts = []
        for j in range(start, len(vs)):
            v = vs[j]
            if (pkg, v) in self.yanked or not self._closes(pkg, v, a):
                continue
            firsts.append(v)
            if len(firsts) >= MAX_CHOICES:
                break
        state = {"steps": 0, "cut": False, "failed": {}}
        for limit in range(1, min(MAX_SET, len(d.packages)) + 1):
            for v in firsts:
                cost = self.plan.cost(pkg, v)
                if cost > free:
                    state["cut"] = True
                    continue
                got = self._dfs(did, base, fixed, {pkg: v}, cost, free, limit, state)
                if got is not None:
                    return got, state["cut"]
                if state["steps"] > MAX_STEPS:
                    return None, state["cut"]
        return None, state["cut"]

    def _violations(self, after: dict, upgraded: set) -> list:
        """The requirements rule 3 checks that do not hold, in a fixed order: (requiring
        package, required package, range)."""
        req = self.requires
        out = []
        for p in sorted(upgraded):
            for t, ranges in req.get((p, after[p]), ()):
                v = after.get(t)
                if v is None or not domain.in_ranges(v, ranges):
                    out.append((p, t, ranges))
        for p in sorted(after):
            if p in upgraded:
                continue
            for t, ranges in req.get((p, after[p]), ()):
                if t in upgraded:
                    v = after.get(t)
                    if v is None or not domain.in_ranges(v, ranges):
                        out.append((p, t, ranges))
        return out

    def _newer_in(self, pkg, cur, ranges) -> bool:
        """Some released, unyanked version of pkg newer than cur is inside `ranges`."""
        key = (pkg, cur, ranges)
        got = self._range_cache.get(key)
        if got is None:
            got = any(ranges is None or domain.in_ranges(v, ranges)
                      for v in self.upgradable(pkg, cur))
            self._range_cache[key] = got
        return got

    def _dfs(self, did, base, fixed, chosen, cost, free, limit, state):
        state["steps"] += 1
        if state["steps"] > MAX_STEPS:
            return None
        if state["steps"] % 256 == 0 and time.perf_counter() > self.deadline:
            state["steps"] = MAX_STEPS + 1
            return None
        after = dict(base)
        after.update(chosen)
        bads = self._violations(after, fixed | set(chosen))
        if not bads:
            return dict(chosen)
        left = limit - len(chosen)
        if left <= 0:
            return None
        key = frozenset(chosen.items())
        if state["failed"].get(key, -1) >= left:
            return None
        # every violation needs a package that can still move: the required one into its
        # range, or the requiring one to another release
        movable = set()
        for q, t, ranges in bads:
            ok_t = t not in fixed and t not in chosen and t in base and \
                self._newer_in(t, base[t], ranges)
            ok_q = q not in fixed and q not in chosen and self._newer_in(q, base[q], None)
            if not ok_t and not ok_q:
                state["failed"][key] = max(state["failed"].get(key, -1), 99)
                return None
            movable.add(t if ok_t and not ok_q else q if ok_q and not ok_t else (q, t))
        singles = {m for m in movable if not isinstance(m, tuple)}
        if len(singles) > left:
            state["failed"][key] = max(state["failed"].get(key, -1), left)
            return None
        q, t, ranges = bads[0]
        options = []
        if t not in fixed and t not in chosen and t in base:
            options.append((t, ranges))      # move the required package into the range
        if q not in fixed and q not in chosen:
            options.append((q, None))        # move the requiring package to another release
        for p, need in options:
            n = 0
            for v in self.upgradable(p, base[p]):
                if need is not None and not domain.in_ranges(v, need):
                    continue
                c = self.plan.cost(p, v)
                if cost + c > free:
                    state["cut"] = True
                    continue
                chosen[p] = v
                got = self._dfs(did, base, fixed, chosen, cost + c, free, limit, state)
                del chosen[p]
                if got is not None:
                    return got
                n += 1
                if n >= MAX_CHOICES or state["steps"] > MAX_STEPS:
                    break
        if state["steps"] <= MAX_STEPS:
            state["failed"][key] = max(state["failed"].get(key, -1), left)
        return None


def enforce(snap: Snapshot, day: int, slots: int, proposal) -> list:
    g = _Guard(snap, day, slots)
    dropped = g.take_proposal(proposal)
    added = g.fill()
    if proposal and (dropped or added):
        print(f"plan day {day}: dropped {dropped} proposed upgrade(s), added {added} by the "
              f"starting policy", file=sys.stderr)
    return g.plan.out
