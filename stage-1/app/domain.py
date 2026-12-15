"""Domain values and rules of the Exposure service (stage 1 spec, sections 3, 9 and 11).

Plain data only: no I/O and no state. Both the state layer and the planner use it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Optional, Sequence

Version = tuple[int, int, int]
Range = tuple[Optional[Version], Optional[Version]]  # (introduced, fixed)

_VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
_PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def parse_version(text) -> Version:
    """Parse MAJOR.MINOR.PATCH (spec section 3). Raise ValueError for anything else."""
    if not isinstance(text, str):
        raise ValueError("version must be a string")
    m = _VERSION_RE.fullmatch(text)
    if m is None:
        raise ValueError(f"not a version: {text!r}")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def format_version(v: Version) -> str:
    return f"{v[0]}.{v[1]}.{v[2]}"


def is_package_name(text) -> bool:
    return isinstance(text, str) and _PACKAGE_RE.fullmatch(text) is not None


def is_id(text) -> bool:
    return isinstance(text, str) and _ID_RE.fullmatch(text) is not None


def in_range(v: Version, r: Range) -> bool:
    introduced, fixed = r
    return (introduced is None or v >= introduced) and (fixed is None or v < fixed)


def in_ranges(v: Version, ranges: Sequence[Range]) -> bool:
    """True when v is inside at least one range (spec section 3, rule 2)."""
    for r in ranges:
        if in_range(v, r):
            return True
    return False


def in_windows(day: int, windows: Sequence[int]) -> bool:
    return day % 7 in windows


def fix_by_for(severity: int, opened_day: int) -> int:
    """Fix-by day of an exposure opened on opened_day (spec section 9)."""
    if severity >= 90:
        return opened_day + 7
    if severity >= 70:
        return opened_day + 30
    if severity >= 40:
        return opened_day + 90
    return opened_day + 180


@dataclass(frozen=True)
class Advisory:
    advisory_id: str
    package: str
    ranges: tuple[Range, ...]
    severity: int
    likelihood: int
    published_day: int
    exploited_day: Optional[int]


@dataclass(frozen=True)
class Deployment:
    deployment_id: str
    team_id: str
    criticality: int
    windows: tuple[int, ...]
    packages: Mapping[str, Version]


@dataclass(frozen=True)
class Exposure:
    deployment_id: str
    advisory_id: str
    package: str
    opened_day: int
    fix_by: int


@dataclass(frozen=True)
class Snapshot:
    """What the planner sees. `day` is the highest accepted day, including the plan request.

    releases: package -> released versions, sorted oldest first.
    exposures: the open exposures.
    """
    day: int
    deployments: Mapping[str, Deployment]
    releases: Mapping[str, list[Version]]
    advisories: Mapping[str, Advisory]
    exposures: Sequence[Exposure]


def weight(exposure: Exposure, advisory: Advisory, criticality: int, day: int) -> int:
    """Weight of an open exposure on `day` (spec section 11)."""
    w = criticality * advisory.severity
    if advisory.exploited_day is not None and advisory.exploited_day <= day:
        w *= 10
    if day > exposure.fix_by:
        w *= 5
    return w
