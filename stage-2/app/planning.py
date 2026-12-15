"""Calls the planner and makes sure the plan it returns keeps rules 3 and 4 of section 1, as
stage 2 counts them.

Slots (stage 2, "Plans"): the upgrades of one `wren`, `heron` or `crane` package to the same
version take one slot together; each upgrade of a `plain` package takes its own slot.
Rule 3 also excludes yanked releases and deployments frozen on the plan's day.

The planner is chosen by the PLANNER environment variable for the bake-off: `a` ->
app.planner_a, `b` -> app.planner_b, unset -> app.planner. If it cannot be loaded, or
raises, the plan falls back to the starting policy (what `enforce` does with an empty
proposal).

`enforce` drops any proposed upgrade that breaks rule 3 or would go over the slots, names
each upgrade's version as it was released, then walks the starting policy's list over the
result: it adds upgrades while some upgrade allowed by rule 3 would close an open exposure
and fit in the slots (rule 4), including upgrades that share a slot already taken.
"""
from __future__ import annotations

import bisect
import importlib
import os
import sys
import traceback

from . import domain
from .domain import Snapshot

_planner = None
_planner_name = None


def planner_module_name() -> str:
    which = os.environ.get("PLANNER", "").strip().lower()
    return {"a": "app.planner_a", "b": "app.planner_b"}.get(which, "app.planner")


def _load():
    global _planner, _planner_name
    name = planner_module_name()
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
        self.out = []

    def cost(self, pkg, v) -> int:
        return 0 if shares_slots(pkg) and (pkg, v) in self.groups else 1

    def add(self, did, pkg, v) -> None:
        self.used += self.cost(pkg, v)
        if shares_slots(pkg):
            self.groups.add((pkg, v))
        self.taken.add((did, pkg))
        self.out.append((did, pkg, v))


def _eligible(snap: Snapshot, day: int, did: str):
    d = snap.deployments.get(did)
    if d is None or not domain.in_windows(day, d.windows):
        return None
    if domain.is_frozen(day, getattr(d, "freezes", ())):
        return None
    return d


def enforce(snap: Snapshot, day: int, slots: int, proposal) -> list:
    released = {}
    for pkg, vs in snap.releases.items():
        for v in vs:
            released.setdefault((pkg, v), v)
    yanked = getattr(snap, "yanked", frozenset())
    plan = _Plan(slots)
    dropped = 0
    for item in proposal:
        try:
            did, pkg, ver = item
            pkg = tuple(pkg)
            rel = released.get((pkg, ver))
        except Exception:
            dropped += 1
            continue
        d = _eligible(snap, day, did)
        cur = d.packages.get(pkg) if d is not None else None
        if (cur is None or rel is None or (pkg, rel) in yanked or not rel > cur
                or (did, pkg) in plan.taken or plan.used + plan.cost(pkg, rel) > slots):
            dropped += 1
            continue
        plan.add(did, pkg, rel)
    added = _policy_walk(snap, day, plan, yanked)
    if proposal and (dropped or added):
        print(f"plan day {day}: dropped {dropped} proposed upgrade(s), added {added} by the "
              f"starting policy", file=sys.stderr)
    return plan.out


def _policy_walk(snap: Snapshot, day: int, plan: _Plan, yanked) -> int:
    """The starting policy's walk over the open exposures, on top of `plan`: highest weight
    first (ties: lower deployment_id, then advisory_id); each exposure whose deployment and
    package have no upgrade yet gets the oldest released, unyanked version newer than the
    one running that closes it and still fits in the slots; otherwise it is passed over."""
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
    oldest_cache = {}

    def closes(pkg, v, cur, a):
        return v > cur and (pkg, v) not in yanked and not domain.in_ranges(v, a.ranges)

    def oldest_closing(pkg, cur, a):
        key = (a.advisory_id, cur)
        if key not in oldest_cache:
            found = None
            vs = snap.releases.get(pkg, ())
            for v in vs[bisect.bisect_right(vs, cur):]:
                if closes(pkg, v, cur, a):
                    found = v
                    break
            oldest_cache[key] = found
        return oldest_cache[key]

    added = 0
    for _, did, _, pkg, cur, a in cands:
        if (did, pkg) in plan.taken:
            continue
        v = oldest_closing(pkg, cur, a)
        if v is None:
            continue
        if plan.used + plan.cost(pkg, v) > plan.slots:
            # no free slot: only a version already in the plan for this package fits
            shared = sorted(g[1] for g in plan.groups if g[0] == pkg) if shares_slots(pkg) \
                else []
            v = next((x for x in shared if closes(pkg, x, cur, a)), None)
            if v is None:
                continue
        plan.add(did, pkg, v)
        added += 1
    return added
