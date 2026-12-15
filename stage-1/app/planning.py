"""Calls the planner and makes sure the plan it returns keeps rules 3 and 4 of section 1.

The planner is chosen by the PLANNER environment variable: `a` -> app.planner_a,
`b` -> app.planner_b, unset -> app.planner. If that module cannot be loaded, or raises,
the plan falls back to the starting policy of section 14 (what `enforce` does with an
empty proposal).

`enforce` drops any proposed upgrade that breaks rule 3, then, while there are free slots,
adds upgrades in the order of the starting policy until no upgrade allowed by rule 3 would
close an open exposure (rule 4).
"""
from __future__ import annotations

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


def make_plan(snap: Snapshot, day: int, slots: int) -> list[tuple[str, str, domain.Version]]:
    proposal = []
    plan = _load()
    if plan is not None and slots > 0:
        try:
            proposal = list(plan(snap, day, slots))
        except Exception:
            print("planner raised; using the starting policy", file=sys.stderr)
            traceback.print_exc()
            proposal = []
    return enforce(snap, day, slots, proposal)


def enforce(snap: Snapshot, day: int, slots: int, proposal) -> list:
    out = []
    taken = set()
    released = {p: set(vs) for p, vs in snap.releases.items()}
    for item in proposal:
        if len(out) >= slots:
            break
        try:
            did, pkg, ver = item
            ver = tuple(ver)
        except Exception:
            continue
        d = snap.deployments.get(did)
        if d is None or not domain.in_windows(day, d.windows):
            continue
        cur = d.packages.get(pkg)
        if cur is None or (did, pkg) in taken:
            continue
        if ver not in released.get(pkg, ()) or not ver > cur:
            continue
        taken.add((did, pkg))
        out.append((did, pkg, ver))
    if len(out) < slots:
        dropped = len(proposal) - len(out)
        added = _top_up(snap, day, slots, out, taken)
        if added and proposal:
            print(f"plan day {day}: planner left {added} closing upgrade(s) out "
                  f"({dropped} dropped); filled by the starting policy", file=sys.stderr)
    return out


def _top_up(snap: Snapshot, day: int, slots: int, out: list, taken: set) -> int:
    cands = []
    for e in snap.exposures:
        d = snap.deployments[e.deployment_id]
        if not domain.in_windows(day, d.windows):
            continue
        if (e.deployment_id, e.package) in taken:
            continue
        a = snap.advisories[e.advisory_id]
        cur = d.packages.get(e.package)
        if cur is None:
            continue
        target = None
        for v in snap.releases.get(e.package, ()):
            if v > cur and not domain.in_ranges(v, a.ranges):
                target = v
                break
        if target is None:
            continue
        w = domain.weight(e, a, d.criticality, day)
        cands.append((-w, e.deployment_id, e.advisory_id, e.package, target))
    cands.sort()
    added = 0
    for _, did, _, pkg, target in cands:
        if len(out) >= slots:
            break
        if (did, pkg) in taken:
            continue
        taken.add((did, pkg))
        out.append((did, pkg, target))
        added += 1
    return added
