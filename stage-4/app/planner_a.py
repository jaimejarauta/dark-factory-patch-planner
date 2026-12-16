"""Variant A of the S4-06 bake-off: teams that do not carry out upgrades.

A team is **away** on day D when the last plan day settled for it (at least two days
before D, so its scans have come in) asked it for upgrades and it carried out none of them,
and either that day asked for two or more, or the settled plan day before it was missed
too. A plan day one day before D with an upgrade carried out shows the team is back.
A team stays away for AWAY_DAYS days after its last miss.

The planner scores the day without the away teams' exposures, so their slots go to teams
that will carry them out. The service's guard then adds what rule 4 needs with the full
snapshot: an away team only loses slots to others; an allowed upgrade is never left unused
while slots remain. Derived from plans and scans only (Snapshot.outcomes): deterministic,
and durable across restart and export/import.
"""
from __future__ import annotations

from dataclasses import replace

from app import planner
from app.domain import Snapshot

AWAY_DAYS = 4


def away_teams(snapshot: Snapshot, day: int) -> set:
    away = set()
    for team, rows in snapshot.outcomes.items():
        rows = [r for r in rows if r[1] > 0 and r[0] < day]
        if not rows:
            continue
        if rows[-1][0] >= day - 1 and rows[-1][2] > 0:
            continue                         # carried out something yesterday: back
        settled = [r for r in rows if r[0] <= day - 2]
        if not settled:
            continue
        p, n, k = settled[-1]
        if k > 0 or day - p > AWAY_DAYS:
            continue
        if n >= 2 or (len(settled) > 1 and settled[-2][2] == 0):
            away.add(team)
    return away


def plan(snapshot: Snapshot, day: int, slots: int, deadline=None) -> list:
    away = away_teams(snapshot, day)
    if away:
        deps = snapshot.deployments
        snapshot = replace(snapshot, exposures=[
            e for e in snapshot.exposures if deps[e.deployment_id].team_id not in away])
    return planner.plan(snapshot, day, slots, deadline=deadline)
