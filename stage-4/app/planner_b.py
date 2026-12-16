"""Stage 4 bake-off, variant B (selected by PLANNER=b): teams that did not carry out
their last plan are planned last for a few days.

Evidence is Snapshot.outcomes: team_id -> ((plan_day, planned, carried_out), ...), oldest
first, derived by the service from its own plans and scans only. A team is "away" today when
its latest earlier plan had upgrades, none of them was carried out, and that plan is at most
AWAY_DAYS days old. Away teams' exposures are left out of the snapshot handed to the planner,
so the other teams' upgrades take the slots first. The guard (planning.enforce) still sees the
whole snapshot and fills any slot left over with allowed upgrades, the away teams' included:
rule 4 holds, and an away team only ever loses slots to other teams.

Pure and deterministic: the same snapshot, day and slots give the same plan.
"""
from __future__ import annotations

from dataclasses import replace

from app import planner
from app.domain import Snapshot

AWAY_DAYS = 3


def away_teams(snapshot: Snapshot, day: int) -> set:
    """Teams whose latest plan before `day` had upgrades, none carried out, within AWAY_DAYS."""
    away = set()
    for team, entries in (getattr(snapshot, "outcomes", None) or {}).items():
        last = None
        for entry in entries:
            if entry[0] < day:
                last = entry
        if last is None:
            continue
        plan_day, planned, carried_out = last[0], last[1], last[2]
        if planned > 0 and carried_out == 0 and day - plan_day <= AWAY_DAYS:
            away.add(team)
    return away


def plan(snapshot: Snapshot, day: int, slots: int, deadline=None) -> list:
    away = away_teams(snapshot, day) if slots > 0 else set()
    if away:
        deps = snapshot.deployments
        keep = [e for e in snapshot.exposures
                if e.deployment_id not in deps or deps[e.deployment_id].team_id not in away]
        if len(keep) < len(snapshot.exposures):
            snapshot = replace(snapshot, exposures=keep)
    return planner.plan(snapshot, day, slots, deadline)
