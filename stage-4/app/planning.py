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

# a set search tries at most this many versions per choice and this many steps per exposure
MAX_CHOICES = 40
MAX_STEPS = 20000
SHRINK_STEPS = 3000   # of them, for looking for a smaller set once one is found
QUICK_STEPS = 300     # for a first search without pruning (per root version)
# versions per package a set search considers (oldest first), pruned to arc consistency
DOMAIN_CAP = 300
# seconds a plan may spend looking for sets of upgrades (GUARD_SET_SECONDS); past it the
# plan is answered with what it has
SET_SECONDS = float(os.environ.get("GUARD_SET_SECONDS", "0.3"))
# seconds a whole plan (planner and guard) aims to take (PLAN_SECONDS); the planner gets
# most of it, the guard what is left (at least 50 ms)
PLAN_SECONDS = float(os.environ.get("PLAN_SECONDS", "0.6"))
SET_MIN_SECONDS = 0.06
# a plan request stops adding upgrades this long after it started, whatever is left: the
# plan keeps rules 1 to 3 and the request answers well inside the 1 s limit
HARD_SECONDS = float(os.environ.get("HARD_SECONDS", "0.75"))
_hard = None   # perf_counter time at which the current plan request stops adding upgrades


def _load():
    global _planner, _planner_name
    # S4-06 bake-off: PLANNER=a or b selects a variant; anything else the current planner
    name = {"a": "app.planner_a", "b": "app.planner_b"}.get(
        os.environ.get("PLANNER", "").strip().lower(), "app.planner")
    if _planner_name != name:
        _planner_name = name
        try:
            _planner = importlib.import_module(name).plan
        except Exception:
            print(f"planner {name} unavailable; using the starting policy", file=sys.stderr)
            traceback.print_exc()
            _planner = None
    return _planner


def make_plan(snap: Snapshot, day: int, slots: int, start=None) -> list:
    """The plan for the day. `start` is when the request began (perf_counter seconds;
    default now): the planner aims to finish by start + PLAN_SECONDS, and no upgrade is
    added after start + HARD_SECONDS."""
    global _hard
    if start is None:
        start = time.perf_counter()
    end = start + PLAN_SECONDS
    _hard = start + HARD_SECONDS
    try:
        proposal = []
        plan = _load()
        if plan is not None:
            try:
                proposal = list(plan(snap, day, slots, deadline=start + PLAN_SECONDS * 0.8))
            except Exception:
                print("planner raised; using the starting policy", file=sys.stderr)
                traceback.print_exc()
                proposal = []
        return enforce(snap, day, slots, proposal,
                       deadline=max(end, time.perf_counter() + 0.05))
    finally:
        _hard = None


def shares_slots(pkg) -> bool:
    return pkg[0] != "plain"


class _Plan:
    """Upgrades so far and the slots they take."""

    def __init__(self, slots: int):
        self.slots = slots
        self.used = 0
        self.groups = set()   # (package, version) of non-plain upgrades
        self.groups_of = {}   # package -> its versions in groups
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
            self.groups_of.setdefault(pkg, []).append(v)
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


class _Masks:
    """Rule 3's checks for one upgrade as bit masks over a package's releases (oldest
    first): bit i stands for the i-th release. They depend on the snapshot only, so the
    planner and the guard share one set per snapshot."""

    def __init__(self, snap: Snapshot):
        self.snap = snap
        self.requires = getattr(snap, "requires", None) or {}
        self.yanked = getattr(snap, "yanked", frozenset())
        self._mask_cache = {}
        self._index_cache = {}
        self._target_cache = {}
        self._accept_cache = {}
        self._closing_cache = {}
        self._newer_cache = {}
        self._on0 = {}
        self._req_mask_cache = {}
        self._requirers = None
        self._acc = {}   # pkg -> required package -> release index (-2: not run) -> mask
        self._allowed0 = {}

    def mask(self, pkg, ranges) -> int:
        """Bit i set when the i-th release of pkg is inside the ranges."""
        key = (pkg, ranges)
        got = self._mask_cache.get(key)
        if got is None:
            vs = self.snap.releases.get(pkg, ())
            got = 0
            for lo_v, hi_v in ranges:
                lo = 0 if lo_v is None else bisect.bisect_left(vs, lo_v)
                hi = len(vs) if hi_v is None else bisect.bisect_left(vs, hi_v)
                if hi > lo:
                    got |= (1 << hi) - (1 << lo)
            self._mask_cache[key] = got
        return got

    def index(self, pkg, v) -> int:
        """Index of v among pkg's releases, or -1."""
        key = (pkg, v)
        got = self._index_cache.get(key)
        if got is None:
            vs = self.snap.releases.get(pkg, ())
            got = bisect.bisect_left(vs, v)
            if got >= len(vs) or vs[got] != v:
                got = -1
            self._index_cache[key] = got
        return got

    def targets(self, pkg) -> dict:
        """{required package: [(release index, ranges, mask of the ranges)]} over pkg's
        releases."""
        got = self._target_cache.get(pkg)
        if got is None:
            got = {}
            for i, v in enumerate(self.snap.releases.get(pkg, ())):
                for t, ranges in self.requires.get((pkg, v), ()):
                    got.setdefault(t, []).append((i, ranges, self.mask(t, ranges)))
            self._target_cache[pkg] = got
        return got

    def accept(self, pkg, t, x) -> int:
        """Releases of pkg whose requirement on t, if any, holds with t at x (None: not run)."""
        xi = None if x is None else self.index(t, x)
        key = (pkg, t, xi if xi is None or xi >= 0 else x)
        got = self._accept_cache.get(key)
        if got is None:
            got = (1 << len(self.snap.releases.get(pkg, ()))) - 1
            for i, ranges, m in self.targets(pkg)[t]:
                if x is None:
                    ok = False
                elif xi >= 0:
                    ok = (m >> xi) & 1
                else:
                    ok = domain.in_ranges(x, ranges)
                if not ok:
                    got &= ~(1 << i)
            self._accept_cache[key] = got
        return got

    def newer_index(self, pkg, cur) -> int:
        """Index of the oldest release of pkg newer than cur."""
        key = (pkg, cur)
        got = self._newer_cache.get(key)
        if got is None:
            got = bisect.bisect_right(self.snap.releases.get(pkg, ()), cur)
            self._newer_cache[key] = got
        return got

    def closing_mask(self, pkg, a) -> int:
        """Unyanked releases of pkg outside every range of advisory a."""
        key = (pkg, a.advisory_id)
        got = self._closing_cache.get(key)
        if got is None:
            vs = self.snap.releases.get(pkg, ())
            got = ((1 << len(vs)) - 1) & ~self.mask(pkg, a.ranges)
            for i, v in enumerate(vs):
                if (pkg, v) in self.yanked:
                    got &= ~(1 << i)
            self._closing_cache[key] = got
        return got

    def on_masks(self, after: dict) -> dict:
        """{package: mask of its releases that every requirement on it allows}, for a
        deployment running `after`."""
        masks: dict = {}
        req_masks = self.req_masks
        for q, vq in after.items():
            for t, m in req_masks(q, vq):
                masks[t] = masks.get(t, -1) & m
        return masks

    def requirers(self, pkg) -> tuple:
        """Packages some release of which requires pkg."""
        if self._requirers is None:
            rev: dict = {}
            for (q, _v), reqs in self.requires.items():
                for t, _r in reqs:
                    if t != q:
                        rev.setdefault(t, set()).add(q)
            self._requirers = {t: tuple(sorted(qs)) for t, qs in rev.items()}
        return self._requirers.get(pkg, ())

    def req_masks(self, q, v) -> tuple:
        """The requirements of release (q, v) as (required package, mask) pairs."""
        key = (q, v)
        got = self._req_mask_cache.get(key)
        if got is None:
            got = self._req_mask_cache[key] = tuple(
                (t, self.mask(t, ranges)) for t, ranges in self.requires.get(key, ())
                if t != q)
        return got

    def allowed(self, after: dict, on: dict, pkg) -> int:
        m = on.get(pkg, -1)
        if not m:
            return 0
        by_t = self._acc.get(pkg)
        if by_t is None:
            by_t = self._acc[pkg] = {}
        index = self.index
        for t in self.targets(pkg):
            x = after.get(t)
            xi = -2 if x is None else index(t, x)
            d = by_t.get(t)
            if d is None:
                d = by_t[t] = {}
            got = d.get(xi)
            if got is None:
                got = self.accept(pkg, t, x)
                if xi != -1:   # -1: not a release; such versions are not shared
                    d[xi] = got
            m &= got
            if not m:
                return 0
        return m

    def allowed0(self, did: str, pkg) -> int:
        """The releases of pkg the deployment may move to as its only upgrade (rule 3)."""
        key = (did, pkg)
        got = self._allowed0.get(key)
        if got is None:
            if not self.requires:
                return -1
            after = self.snap.deployments[did].packages
            on = self._on0.get(did)
            if on is None:
                on = self._on0[did] = self.on_masks(after)
            got = self._allowed0[key] = self.allowed(after, on, pkg)
        return got


_shared = None


def masks_for(snap: Snapshot) -> _Masks:
    """The masks of this snapshot (kept for the last snapshot asked about)."""
    global _shared
    got = _shared
    if got is None or got.snap is not snap:
        got = _shared = _Masks(snap)
    return got


class _Guard:
    def __init__(self, snap: Snapshot, day: int, slots: int, deadline=None):
        self.snap = snap
        self.day = day
        self.requires = getattr(snap, "requires", None) or {}
        self.yanked = getattr(snap, "yanked", frozenset())
        self.plan = _Plan(slots)
        self.deadline = time.perf_counter() + SET_SECONDS if deadline is None else deadline
        self.out_of_time = False
        self.set_start = None
        self.hard = _hard
        self.stopped = False   # the hard stop came: add nothing more
        self._dom_cache = {}
        self.m = masks_for(snap)
        self._group_cache = {}
        self._allowed_cache = {}
        self._set_memo = {}
        self._dom_info = {}
        self._state_ac = {}
        self._cut_memo = {}
        self._quick_lists = {}
        self._quick_memo = {}
        self._list_cache = {}
        self._skeys = {}
        self._skey_cache = {}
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

    def _allowed_mask(self, did: str, pkg) -> int:
        """The releases of pkg that single_ok allows for the deployment, as a bit mask."""
        if not self.requires:
            return -1
        stamp = self.dep_stamp.get(did, 0)
        if stamp == 0 and did not in self.plan.by_dep:
            return self.m.allowed0(did, pkg)   # it runs what the snapshot says
        got = self._allowed_cache.get((did, pkg))
        if got is not None and got[0] == stamp:
            return got[1]
        after = self._after(did)
        M = self.m
        on = -1   # what the packages it runs require of pkg
        for q in M.requirers(pkg):
            vq = after.get(q)
            if vq is not None:
                for t, mq in M.req_masks(q, vq):
                    if t == pkg:
                        on &= mq
        m = M.allowed(after, {pkg: on}, pkg)
        self._allowed_cache[(did, pkg)] = (stamp, m)
        return m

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
        hard = self.hard
        for k, e in enumerate(snap.exposures):
            if hard is not None and not k & 4095 and time.perf_counter() > hard:
                self._stop()
                return 0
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
                if not got or self.stopped:
                    break
            if self.stopped:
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
        vs = self.snap.releases[pkg]
        if plan.used < plan.slots:
            start = self.m.newer_index(pkg, cur)
            m = self.m.closing_mask(pkg, a) >> start
            if not m:
                return None
            m &= self._allowed_mask(did, pkg) >> start
            if not m:
                return None
            return vs[start + (m & -m).bit_length() - 1]
        if not shares_slots(pkg):
            return None
        # the oldest group of pkg newer than cur that closes the exposure and rule 3 allows
        gm, at = self._group_mask(pkg)
        start = self.m.newer_index(pkg, cur)
        m = (gm & ~self.m.mask(pkg, a.ranges)) >> start
        while m:
            low = m & -m
            g = at[start + low.bit_length() - 1]
            if self.single_ok(did, pkg, g):
                return g
            m ^= low
        return None

    def _group_mask(self, pkg):
        """(mask of the release indexes of pkg's groups, index -> the group's version)."""
        vs = self.plan.groups_of.get(pkg, ())
        got = self._group_cache.get(pkg)
        if got is None or got[0] != len(vs):
            gm, at = 0, {}
            for v in vs:
                i = self.m.index(pkg, v)
                if i >= 0 and i not in at:
                    gm |= 1 << i
                    at[i] = v
            got = (len(vs), gm, at)
            self._group_cache[pkg] = got
        return got[1], got[2]

    def _apply(self, did: str, ups: dict) -> None:
        """Adds a deployment's new upgrades and marks what they may change."""
        plan = self.plan
        before = self._after(did) if self.requires else None
        affected = set()
        if self.requires:
            # the packages whose single upgrades these can change: those the old or new
            # releases require, and those whose releases require a moved package
            M = self.m
            for pkg, v in ups.items():
                old = before.get(pkg)
                if old is not None:
                    affected.update(t for t, _m in M.req_masks(pkg, old))
                affected.update(t for t, _m in M.req_masks(pkg, v))
                affected.update(M.requirers(pkg))
        self.dep_stamp[did] = self.dep_stamp.get(did, 0) + 1
        new_group = False
        for pkg, v in ups.items():
            new_group |= plan.add(did, pkg, v)
            for j in self.by_dp_idx.get((did, pkg), ()):
                self.pending[j] = False
        if self.requires:
            cands = self.cands
            for j in self.by_dep_idx.get(did, ()):
                if self.pending[j]:
                    if cands[j][3] in affected:
                        self._mark(j)
                    else:
                        self._mark_set(j)   # a set may still be possible now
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
        hard = self.hard
        count = 0
        while heap:
            count += 1
            if hard is not None and not count & 127 and time.perf_counter() > hard:
                self._stop()
                break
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

    def _stop(self) -> None:
        if not self.stopped:
            self.stopped = True
            print("plan: hard stop; the plan keeps what it has", file=sys.stderr)

    def _add_a_set(self) -> int:
        """The first candidate (in list order) that some allowed set of upgrades of its
        deployment closes gets such a set with the fewest upgrades."""
        if not self.requires:
            return 0  # with no requirements a set never closes what a single upgrade can't
        if self.plan.used >= self.plan.slots and not self.plan.groups:
            return 0  # nothing more fits
        heap = self.set_dirty
        if self.set_start is None:
            # the set phase gets SET_MIN_SECONDS even when the walks used up the deadline
            self.set_start = time.perf_counter()
            self.deadline = max(self.deadline, self.set_start + SET_MIN_SECONDS)
            if self.hard is not None:
                self.deadline = min(self.deadline, self.hard)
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
        sk = self._state_key(did)
        memo_key = (sk, pkg, a.advisory_id)
        got = self._set_memo.get(memo_key)
        if got is not None:
            if sum(self.plan.cost(q, v) for q, v in got.items()) <= free:
                return dict(got), False
        elif memo_key in self._set_memo:
            return None, False
        cut_key = (memo_key, len(self.plan.groups))
        if self._cut_memo.get(cut_key, -1) >= free:
            return None, True   # cut by slots before with as many free or more
        # a short search without pruning first: requirements that pin versions (chains)
        # need none, and it is cheap
        quick = self._quick_set(did, sk, pkg, a, free)
        if quick is not None:
            found, cut = quick
            if found is not None:
                self._set_memo[memo_key] = dict(found)
            elif not cut:
                self._set_memo[memo_key] = None
            else:
                self._cut_memo[cut_key] = free
            return found, cut
        info = self._dom_info.get((sk, pkg))
        if info is None:
            dom = self._domains(did, pkg)
            must = plain_must = 0
            if dom is not None:
                D, _base, fixed = dom
                # every package whose versions no longer include staying put must move;
                # each such plain package takes a slot of its own
                must = [q for q in D if q not in fixed and D[q] and D[q][0] is not None]
                plain_must = sum(1 for q in must if not shares_slots(q))
            info = self._dom_info[(sk, pkg)] = (dom, must, plain_must)
        dom, must, plain_must = info
        if dom is None:
            return None, False
        lb = plain_must
        if lb <= free:
            # a forced shared package takes a slot too unless one of its versions is already
            # a group of the plan
            D0 = dom[0]
            for q in must:
                if shares_slots(q):
                    gm, _at = self._group_mask(q)
                    if not gm & self._list_info(q, D0[q])[0]:
                        lb += 1
        if lb > free:
            self._cut_memo[cut_key] = free
            return None, True
        D, base, fixed = dom
        firsts = [v for v in D[pkg] if self._closes(pkg, v, a)]
        state = {"steps": 0, "cut": False, "failed": {}, "deep": False}
        movable = sum(1 for q in D if q not in fixed)
        # any set first (arc consistency leaves few dead ends), then a smaller one if a
        # bounded search finds it
        best = None
        for v in firsts:
            cost = self.plan.cost(pkg, v)
            if cost > free:
                state["cut"] = True
                continue
            best = self._dfs(D, base, fixed, {pkg: v}, cost, free, movable, state)
            if best is not None or state["steps"] > MAX_STEPS:
                break
        if best is None:
            if not state["cut"] and state["steps"] <= MAX_STEPS:
                self._set_memo[memo_key] = None   # no set at all, whatever the slots
            elif state["cut"] and state["steps"] <= MAX_STEPS:
                self._cut_memo[cut_key] = free
            return None, state["cut"]
        if len(best) <= max(2, len(must)):
            self._set_memo[memo_key] = dict(best)
            return best, state["cut"]
        state["steps"] = MAX_STEPS - SHRINK_STEPS
        for limit in range(1, len(best)):
            state["deep"] = False
            for v in firsts:
                cost = self.plan.cost(pkg, v)
                if cost > free:
                    continue
                got = self._dfs(D, base, fixed, {pkg: v}, cost, free, limit, state)
                if got is not None:
                    self._set_memo[memo_key] = dict(got)
                    return got, state["cut"]
                if state["steps"] > MAX_STEPS:
                    self._set_memo[memo_key] = dict(best)
                    return best, state["cut"]
            if not state["deep"]:
                break  # no branch was stopped by the limit: nothing smaller exists
        self._set_memo[memo_key] = dict(best)
        return best, state["cut"]

    def _quick_set(self, did: str, sk: int, pkg, a, free: int):
        """(set or None, cut) from a search over unpruned domains with a small step
        budget per root version, or None when a budget ran out (the pruned search then
        decides)."""
        lists = self._quick_lists.get(sk)
        if lists is None:
            base = self._after(did)
            planned = self.plan.by_dep.get(did, {})
            L = {}
            for q in base:
                if q in planned:
                    L[q] = [planned[q]]
                    continue
                vals = [None]
                for v in self.upgradable(q, base[q]):
                    if all(t in base for t, _ in self.requires.get((q, v), ())):
                        vals.append(v)
                        if len(vals) > DOMAIN_CAP:
                            break
                L[q] = vals
            lists = self._quick_lists[sk] = (L, dict(base), set(planned))
        L, base, fixed = lists
        if pkg in fixed or pkg not in L:
            return None, False
        cut = False
        # every move costs a slot when no package of the deployment can join a group
        groups_of = self.plan.groups_of
        plain = not any(shares_slots(q) and groups_of.get(q) for q in L)
        ng = len(self.plan.groups)
        for v in L[pkg]:
            if v is None or not self._closes(pkg, v, a):
                continue
            entry = self._quick_memo.get((sk, pkg, v))
            if entry is None:
                entry = self._quick_memo[(sk, pkg, v)] = {"set": None, "none": False,
                                                          "none_upto": (-1, 0)}
            got = entry["set"]
            if got is not None:
                if sum(self.plan.cost(q, w) for q, w in got.items()) <= free:
                    return dict(got), cut
                cut = True
                continue
            if entry["none"]:
                continue
            if plain and entry["none_upto"][0] == ng and free <= entry["none_upto"][1]:
                cut = True
                continue
            found = self._quick_from(L, base, fixed, pkg, v, free, plain)
            if found == "undecided":
                return None
            if isinstance(found, dict):
                entry["set"] = found
                return dict(found), cut
            if found == "none":
                entry["none"] = True
            else:   # "cut": none within the free slots
                cut = True
                if plain:
                    old = entry["none_upto"]
                    entry["none_upto"] = (ng, max(old[1], free) if old[0] == ng else free)
        return None, cut

    def _quick_from(self, L, base, fixed, pkg, v, free, plain):
        """A set of upgrades with pkg moved to v that rule 3 allows and that fits in the
        free slots, from a search over unpruned domains with a small step budget; "none"
        when there is none at all, "cut" when none fits, "undecided" when the budget ran
        out first."""
        D = dict(L)
        D[pkg] = [w for w in L[pkg] if w is not None]
        movable = sum(1 for q in D if q not in fixed)
        limit = min(movable, free) if plain else movable
        state = {"steps": MAX_STEPS - QUICK_STEPS, "cut": False, "failed": {}, "deep": False}
        cost = self.plan.cost(pkg, v)
        if cost > free:
            return "cut"
        best = self._dfs(D, base, fixed, {pkg: v}, cost, free, limit, state)
        if best is not None:
            return best
        if state["steps"] > MAX_STEPS:
            return "undecided"
        if state["cut"] or (state["deep"] and limit < movable):
            return "cut"
        return "none"

    def _state_key(self, did: str) -> int:
        """A number for what the deployment runs with its planned upgrades (deployments in
        the same state share it)."""
        stamp = self.dep_stamp.get(did, 0)
        got = self._skey_cache.get(did)
        if got is None or got[0] != stamp:
            key = (frozenset(self._after(did).items()),
                   frozenset(self.plan.by_dep.get(did, ())))
            n = self._skeys.get(key)
            if n is None:
                n = self._skeys[key] = len(self._skeys)
            got = self._skey_cache[did] = (stamp, n)
        return got[1]

    def _domains(self, did: str, root):
        """The versions each package of the deployment may be at in a set of upgrades that
        moves `root` (None: stays where it is), pruned to arc consistency over the
        requirements between pairs of packages; None when root has none left. The pruning
        is done once per deployment state with every package free to stay, then per root by
        propagating root's move; deployments in the same state share both."""
        sk = self._state_key(did)
        got = self._dom_cache.get((sk, root))
        if got is not None:
            return got[0]
        st = self._state_ac.get(sk)
        if st is None:
            st = self._state_ac[sk] = self._base_ac(did)
        result = None
        if st is not None and root in st["D"] and root not in st["planned"]:
            D = dict(st["D"])
            none_bit, nb, revise, bits = st["none_bit"], st["nb"], st["revise"], st["bits"]
            D[root] &= ~none_bit[root]
            ok = D[root] != 0
            queue = [(r, root) for r in sorted(nb.get(root, ()))]
            queued = set(queue)
            while ok and queue:
                q, t = queue.pop()
                queued.discard((q, t))
                dq = D[q]
                keep = revise(D, q, t)
                if keep != dq:
                    if not keep:
                        ok = False
                        break
                    D[q] = keep
                    for r in nb[q]:
                        if r != t and (r, q) not in queued:
                            queue.append((r, q))
                            queued.add((r, q))
            if ok:
                at = st["at"]
                lists = {}
                for q, m in D.items():
                    vals = [None] if m & none_bit[q] else []
                    vals.extend(at[q][b] for b in bits(m & (none_bit[q] - 1)))
                    lists[q] = vals
                result = (lists, st["base"], set(st["planned"]))
        if len(self._dom_cache) > 5000:
            self._dom_cache.clear()
            self._state_ac.clear()
        self._dom_cache[(sk, root)] = (result,)
        return result

    def _base_ac(self, did: str):
        """Arc consistency for a deployment's state with every unplanned package free to
        stay where it is: the domains (bit masks: bit i for the i-th release, bit
        len(releases) for staying) and what _domains needs to propagate a root's move."""
        base = self._after(did)
        planned = self.plan.by_dep.get(did, {})
        req = self.requires
        M = self.m
        rel = self.snap.releases
        # a domain is a bit mask: bit i for the i-th release, bit len(releases) for staying
        # where it is (None); at[q] maps a bit back to the version
        D, at, none_bit = {}, {}, {}
        for q in base:
            nq = len(rel.get(q, ()))
            none_bit[q] = 1 << nq
            m, back = 0, {}
            if q in planned:
                vals = [planned[q]]
            else:
                vals = []
                for v in self.upgradable(q, base[q]):
                    # a moved package whose release requires a package the deployment does
                    # not run can never keep rule 3
                    if all(t in base for t, _ in req.get((q, v), ())):
                        vals.append(v)
                        if len(vals) >= DOMAIN_CAP:
                            break
            for v in vals:
                b = M.index(q, v)
                if b >= 0 and b not in back:
                    back[b] = v
                    m |= 1 << b
            if q not in planned:
                m |= none_bit[q]
            D[q], at[q] = m, back

        def bits(m):
            while m:
                low = m & -m
                yield low.bit_length() - 1
                m ^= low

        def value(q, b):
            return base[q] if b == none_bit[q].bit_length() - 1 else at[q][b]

        nb: dict = {}
        for q, m in D.items():
            for b in bits(m):
                for t, _ in req.get((q, value(q, b)), ()):
                    if t in D and t != q:
                        nb.setdefault(q, set()).add(t)
                        nb.setdefault(t, set()).add(q)

        rows: dict = {}   # (q, t) -> [support of q's bit b, or None until asked]

        def support(q, b, t):
            """t's values that may go with q at value b (bit b)."""
            xv = value(q, b)
            nt = none_bit[t]
            got = (nt << 1) - 1
            for tt, rs in req.get((q, xv), ()):
                if tt == t:
                    got &= M.mask(t, rs) | (nt if domain.in_ranges(base[t], rs) else 0)
            if q in M.targets(t):
                acc = M.accept(t, q, xv)
            else:
                acc = (nt - 1)
            none_ok = all(domain.in_ranges(xv, rs)
                          for qq, rs in req.get((t, base[t]), ()) if qq == q)
            got &= acc | (nt if none_ok else 0)
            if b == none_bit[q].bit_length() - 1:
                got |= nt   # both staying put changes nothing rule 3 looks at
            return got

        def revise(D, q, t) -> int:
            """q's values with some support among t's."""
            row = rows.get((q, t))
            if row is None:
                row = rows[(q, t)] = [None] * (none_bit[q].bit_length())
            dt = D[t]
            m = D[q]
            keep = 0
            while m:
                low = m & -m
                b = low.bit_length() - 1
                v = row[b]
                if v is None:
                    v = row[b] = support(q, b, t)
                if v & dt:
                    keep |= low
                m ^= low
            return keep

        queue = [(q, t) for q in sorted(nb) for t in sorted(nb[q])]
        queued = set(queue)
        while queue:
            q, t = queue.pop()
            queued.discard((q, t))
            dq = D[q]
            keep = revise(D, q, t)
            if keep != dq:
                if not keep:
                    return None
                D[q] = keep
                for r in nb[q]:
                    if r != t and (r, q) not in queued:
                        queue.append((r, q))
                        queued.add((r, q))
        return {"D": D, "at": at, "none_bit": none_bit, "nb": nb, "revise": revise,
                "bits": bits, "base": dict(base), "planned": dict(planned)}

    def _list_info(self, pkg, lst):
        """(mask of the releases in a domain list, bit -> its version); None entries left
        out. Cached per list object."""
        got = self._list_cache.get(id(lst))
        if got is not None and got[0] is lst:
            return got[1], got[2]
        m, at = 0, {}
        for v in lst:
            if v is None:
                continue
            b = self.m.index(pkg, v)
            if b >= 0 and b not in at:
                at[b] = v
                m |= 1 << b
        self._list_cache[id(lst)] = (lst, m, at)
        return m, at

    def _holds(self, t, v, ranges) -> bool:
        if v is None:
            return False
        b = self.m.index(t, v)
        if b < 0:
            return domain.in_ranges(v, ranges)
        return (self.m.mask(t, ranges) >> b) & 1 == 1

    def _violations(self, after: dict, upgraded: set) -> list:
        """The requirements rule 3 checks that do not hold, in a fixed order: (requiring
        package, required package, range)."""
        req = self.requires
        holds = self._holds
        out = []
        for p in sorted(upgraded):
            for t, ranges in req.get((p, after[p]), ()):
                if not holds(t, after.get(t), ranges):
                    out.append((p, t, ranges))
        for p in sorted(after):
            if p in upgraded:
                continue
            for t, ranges in req.get((p, after[p]), ()):
                if t in upgraded and not holds(t, after.get(t), ranges):
                    out.append((p, t, ranges))
        return out

    def _dfs(self, D, base, fixed, chosen, cost, free, limit, state):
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
            state["deep"] = True
            return None
        key = frozenset(chosen.items())
        seen = state["failed"].get(key, -1)
        if seen >= left:
            if seen < 1 << 30:
                state["deep"] = True   # it failed for want of upgrades: a larger limit may not
            return None
        # each violation needs a package that can still move: the required one into its
        # range, or the requiring one to another of its versions
        singles = set()
        M = self.m
        for q, t, ranges in bads:
            ok_t = t in D and t not in fixed and t not in chosen and \
                (self._list_info(t, D[t])[0] & M.mask(t, ranges)) != 0
            ok_q = q in D and q not in fixed and q not in chosen and \
                self._list_info(q, D[q])[0] != 0
            if not ok_t and not ok_q:
                state["failed"][key] = 1 << 30
                return None
            if ok_t != ok_q:
                singles.add(t if ok_t else q)
        if len(singles) > left:
            state["failed"][key] = max(state["failed"].get(key, -1), left)
            state["deep"] = True
            return None
        q, t, ranges = bads[0]
        options = []
        if t in D and t not in fixed and t not in chosen:
            options.append((t, ranges))      # move the required package into the range
        if q in D and q not in fixed and q not in chosen:
            options.append((q, None))        # move the requiring package to another release
        for p, need in options:
            n = 0
            lm, at = self._list_info(p, D[p])
            if need is not None:
                lm &= M.mask(p, need)
            elif t in chosen or t in fixed:
                # t stays as it is: only versions of p whose requirement on t accepts it
                if t in M.targets(p):
                    lm &= M.accept(p, t, after.get(t))
            while lm:
                low = lm & -lm
                lm ^= low
                v = at[low.bit_length() - 1]
                c = self.plan.cost(p, v)
                if cost + c > free:
                    state["cut"] = True
                    continue
                chosen[p] = v
                got = self._dfs(D, base, fixed, chosen, cost + c, free, limit, state)
                del chosen[p]
                if got is not None:
                    return got
                n += 1
                if n >= MAX_CHOICES or state["steps"] > MAX_STEPS:
                    break
        if state["steps"] <= MAX_STEPS:
            state["failed"][key] = max(state["failed"].get(key, -1), left)
        return None


_last = None   # (snapshot, day, slots, plan) of the last plan enforce returned


def enforce(snap: Snapshot, day: int, slots: int, proposal, deadline=None) -> list:
    """The proposal with every upgrade rules 1 to 3 refuse dropped, then filled by the
    starting policy (rule 4). Set searches stop at `deadline` (perf_counter seconds;
    default SET_SECONDS from now). A proposal that is the plan this function just returned
    for the same snapshot, day and slots is returned as it is."""
    global _last
    last = _last
    if last is not None and last[0] is snap and last[1] == day and last[2] == slots \
            and list(proposal) == last[3]:
        return list(last[3])
    g = _Guard(snap, day, slots, deadline)
    dropped = g.take_proposal(proposal)
    added = g.fill()
    if proposal and (dropped or added):
        print(f"plan day {day}: dropped {dropped} proposed upgrade(s), added {added} by the "
              f"starting policy", file=sys.stderr)
    _last = (snap, day, slots, list(g.plan.out))
    return g.plan.out
