"""Domain values and rules of the Exposure service (stage 1 spec sections 3, 9 and 11, and the
stage 2 spec: ecosystems, versions, yanks and freezes).

Plain data only: no I/O and no state. Both the state layer and the planner use it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import total_ordering
from typing import Mapping, Optional, Sequence

ECOSYSTEMS = ("plain", "wren", "heron", "crane")

# A package is its ecosystem and its name together: ("heron", "libz").
PackageId = tuple[str, str]

MAX_VERSION_TEXT = 64

_NUM = r"(?:0|[1-9][0-9]{0,8})"  # a "number": at most 9 digits, no leading zero

_PLAIN_RE = re.compile(rf"({_NUM})\.({_NUM})\.({_NUM})")

_WREN_IDENT = r"[0-9A-Za-z-]+"
_WREN_RE = re.compile(
    rf"({_NUM})\.({_NUM})\.({_NUM})"
    rf"(?:-({_WREN_IDENT}(?:\.{_WREN_IDENT})*))?"
    rf"(?:\+({_WREN_IDENT}(?:\.{_WREN_IDENT})*))?")
_DIGITS_RE = re.compile(r"[0-9]+")
_NUM_RE = re.compile(_NUM)

_HERON_RE = re.compile(
    rf"(?:({_NUM})!)?({_NUM}(?:\.{_NUM}){{0,4}})"
    rf"(?:(a|b|rc)({_NUM})|\.(post|dev)({_NUM}))?")
_HERON_SUFFIX_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}

_CRANE_CHARS = r"[0-9A-Za-z.+~]"
_CRANE_RE = re.compile(rf"(?:({_NUM}):)?([0-9]{_CRANE_CHARS}*)(?:-({_CRANE_CHARS}+))?")
_CRANE_RUN_RE = re.compile(r"([^0-9]*)([0-9]*)")
_CRANE_MAX_PAIRS = 40  # a part of at most 64 characters has at most 33 (non-digit, digit) pairs
_CRANE_END = 1           # the end of a non-digit run
_CRANE_NEUTRAL = ((_CRANE_END,), 0)  # an empty non-digit run, then an empty digit run


@total_ordering
class Version:
    """A version of one ecosystem. Equality, order and hash use the ecosystem's order only,
    so two texts of "the same version" (e.g. heron "2.0" and "2.0.0") are equal.
    `text` keeps the version as it was written."""

    __slots__ = ("ecosystem", "text", "key", "_hash")

    def __init__(self, ecosystem: str, text: str, key: tuple):
        object.__setattr__(self, "ecosystem", ecosystem)
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "_hash", hash((ecosystem, key)))  # keys can be long tuples

    def __setattr__(self, name, value):
        raise AttributeError("Version is immutable")

    def __eq__(self, other):
        if not isinstance(other, Version):
            return NotImplemented
        return self.ecosystem == other.ecosystem and self.key == other.key

    def __lt__(self, other):
        if not isinstance(other, Version):
            return NotImplemented
        if self.ecosystem != other.ecosystem:
            return self.ecosystem < other.ecosystem
        return self.key < other.key

    # Written out rather than derived by total_ordering: the planner compares versions a lot.
    def __le__(self, other):
        if not isinstance(other, Version):
            return NotImplemented
        if self.ecosystem != other.ecosystem:
            return self.ecosystem < other.ecosystem
        return self.key <= other.key

    def __gt__(self, other):
        if not isinstance(other, Version):
            return NotImplemented
        if self.ecosystem != other.ecosystem:
            return self.ecosystem > other.ecosystem
        return self.key > other.key

    def __ge__(self, other):
        if not isinstance(other, Version):
            return NotImplemented
        if self.ecosystem != other.ecosystem:
            return self.ecosystem > other.ecosystem
        return self.key >= other.key

    def __hash__(self):
        return self._hash

    def __repr__(self):
        return f"Version({self.ecosystem!r}, {self.text!r})"

    def __reduce__(self):
        return (parse_version, (self.ecosystem, self.text))


Range = tuple[Optional[Version], Optional[Version]]  # (introduced, fixed)


def _parse_plain(text: str) -> tuple:
    m = _PLAIN_RE.fullmatch(text)
    if m is None:
        raise ValueError(f"not a plain version: {text!r}")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _parse_wren(text: str) -> tuple:
    m = _WREN_RE.fullmatch(text)
    if m is None:
        raise ValueError(f"not a wren version: {text!r}")
    core = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    pre = m.group(4)
    if pre is None:
        return core + ((1,),)  # no pre-release: newer than any pre-release
    idents = []
    for ident in pre.split("."):
        if _DIGITS_RE.fullmatch(ident):
            if not _NUM_RE.fullmatch(ident):
                raise ValueError(f"numeric pre-release identifier is not a number: {text!r}")
            idents.append((1, int(ident)))  # numeric: newer than alphanumeric
        else:
            idents.append((0, ident))
    # A shorter pre-release that is a prefix of a longer one is older: tuple order does that.
    return core + ((0, tuple(idents)),)


def _parse_heron(text: str) -> tuple:
    m = _HERON_RE.fullmatch(text)
    if m is None:
        raise ValueError(f"not a heron version: {text!r}")
    epoch = int(m.group(1)) if m.group(1) is not None else 0
    release = [int(x) for x in m.group(2).split(".")]
    release += [0] * (5 - len(release))  # the shorter release is taken as followed by zeros
    if m.group(3) is not None:
        kind, num = m.group(3), int(m.group(4))
    elif m.group(5) is not None:
        kind, num = m.group(5), int(m.group(6))
    else:
        kind, num = None, 0
    return (epoch, tuple(release), _HERON_SUFFIX_RANK[kind], num)


def _crane_char(c: str) -> int:
    # '~' < end of run < letters (as strings) < '.' < '+'
    if c == "~":
        return 0
    if c == ".":
        return 300
    if c == "+":
        return 301
    return 2 + ord(c)  # letters


def _crane_part(part: str) -> tuple:
    pairs = []
    pos = 0
    while pos < len(part):
        m = _CRANE_RUN_RE.match(part, pos)
        letters, digits = m.group(1), m.group(2)
        if len(digits) > 9:
            raise ValueError("a run of digits is longer than 9")
        pairs.append((tuple(_crane_char(c) for c in letters) + (_CRANE_END,),
                      int(digits) if digits else 0))
        pos = m.end()
    # Missing runs compare as empty: pad to a fixed length so tuple order and hash agree.
    pairs += [_CRANE_NEUTRAL] * (_CRANE_MAX_PAIRS - len(pairs))
    return tuple(pairs)


def _parse_crane(text: str) -> tuple:
    m = _CRANE_RE.fullmatch(text)
    if m is None:
        raise ValueError(f"not a crane version: {text!r}")
    epoch = int(m.group(1)) if m.group(1) is not None else 0
    upstream = m.group(2)
    revision = m.group(3) if m.group(3) is not None else "0"
    return (epoch, _crane_part(upstream), _crane_part(revision))


_PARSERS = {"plain": _parse_plain, "wren": _parse_wren, "heron": _parse_heron,
            "crane": _parse_crane}


def parse_version(ecosystem, text=None) -> Version:
    """Parse `text` as a version of `ecosystem`. Raise ValueError if it is not one, or is
    longer than 64 characters. parse_version(text) with one argument means `plain`."""
    if text is None:
        ecosystem, text = "plain", ecosystem
    if not isinstance(text, str):
        raise ValueError("version must be a string")
    if ecosystem not in _PARSERS:
        raise ValueError(f"unknown ecosystem: {ecosystem!r}")
    if len(text) > MAX_VERSION_TEXT:
        raise ValueError("version is longer than 64 characters")
    return Version(ecosystem, text, _PARSERS[ecosystem](text))


def format_version(v: Version) -> str:
    return v.text


def is_ecosystem(text) -> bool:
    return isinstance(text, str) and text in ECOSYSTEMS


_PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def is_package_name(text) -> bool:
    return isinstance(text, str) and _PACKAGE_RE.fullmatch(text) is not None


def is_id(text) -> bool:
    return isinstance(text, str) and _ID_RE.fullmatch(text) is not None


def in_range(v: Version, r: Range) -> bool:
    introduced, fixed = r
    return (introduced is None or v >= introduced) and (fixed is None or v < fixed)


def in_ranges(v: Version, ranges: Sequence[Range]) -> bool:
    """True when v is inside at least one range (stage 1 spec section 3, rule 2)."""
    for r in ranges:
        if in_range(v, r):
            return True
    return False


def in_windows(day: int, windows: Sequence[int]) -> bool:
    return day % 7 in windows


def is_frozen(day: int, freezes: Sequence[tuple[int, int]]) -> bool:
    """True when `day` lies in some freeze (from_day .. until_day, both included)."""
    for start, until in freezes:
        if start <= day <= until:
            return True
    return False


def fix_by_for(severity: int, opened_day: int) -> int:
    """Fix-by day of an exposure opened on opened_day (stage 1 spec section 9)."""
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
    package: PackageId
    ranges: tuple[Range, ...]
    severity: int
    likelihood: int
    published_day: int
    exploited_day: Optional[int]
    # stage 4: the day of the last amendment, and of the withdrawal (None when there is none)
    amended_day: Optional[int] = None
    withdrawn_day: Optional[int] = None


@dataclass(frozen=True)
class Deployment:
    deployment_id: str
    team_id: str
    criticality: int
    windows: tuple[int, ...]
    packages: Mapping[PackageId, Version]
    freezes: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class Exposure:
    deployment_id: str
    advisory_id: str
    package: PackageId
    opened_day: int
    fix_by: int
    # stage 4: the highest `until` among the acceptances covering the day read, or None
    accepted_until: Optional[int] = None


@dataclass(frozen=True)
class Snapshot:
    """What the planner sees. `day` is the highest accepted day, including the plan request.

    releases: package -> released versions, sorted oldest first, each with its text as
    released. exposures: the open exposures. yanked: (package, version) of yanked releases.
    """
    day: int
    deployments: Mapping[str, Deployment]
    releases: Mapping[PackageId, list[Version]]
    advisories: Mapping[str, Advisory]
    exposures: Sequence[Exposure]
    yanked: frozenset = field(default_factory=frozenset)
    # (package, version) -> the requirements its release lists; absent = requires nothing.
    requires: Mapping = field(default_factory=dict)
    # stage 4: (deployment_id, advisory_id) -> ((from_day, until), ...) of acceptances that
    # cover days after the plan day (exposures accepted on the plan day are not in
    # `exposures`). The weight is 0 on the days they cover.
    accepted: Mapping = field(default_factory=dict)
    # stage 4 (S4-06): team_id -> ((plan_day, planned, carried_out), ...) oldest first, one
    # per earlier plan day with upgrades for the team's deployments; carried_out counts those
    # a later scan of the deployment (dated on or after plan_day) reported at the version.
    outcomes: Mapping = field(default_factory=dict)


# ---- Stage 3: requirements between packages ----------------------------------------------
#
# A requirement names another package of the same ecosystem and one range of its versions:
# Requirement = (PackageId, ((introduced or None, fixed or None),)). The ranges are a tuple
# of one range so in_ranges() applies unchanged.
Requirement = tuple  # (PackageId, tuple[Range, ...])
MAX_REQUIREMENTS = 10

_NO_REQUIREMENTS: tuple = ()


def requirements_of(requires: Mapping, package: PackageId, version: Version) -> tuple:
    """The requirements the release (package, version) lists, () when it lists none."""
    return requires.get((package, version), _NO_REQUIREMENTS)


def requirement_holds(packages: Mapping[PackageId, Version], requirement) -> bool:
    """True when the deployment runs the required package at a version inside the range."""
    required, ranges = requirement
    v = packages.get(required)
    return v is not None and in_ranges(v, ranges)


def requirements_ok(packages_after: Mapping[PackageId, Version], upgraded,
                    requires: Mapping) -> bool:
    """Rule 3, third sentence: after the deployment's upgrades are carried out together
    (packages_after is what it then runs), every requirement of an upgraded package holds,
    and so does every requirement on an upgraded package (of any package it runs)."""
    upgraded = set(upgraded)
    if not upgraded:
        return True
    for pkg in upgraded:
        for req in requirements_of(requires, pkg, packages_after[pkg]):
            if not requirement_holds(packages_after, req):
                return False
    for pkg, v in packages_after.items():
        for req in requirements_of(requires, pkg, v):
            if req[0] in upgraded and not requirement_holds(packages_after, req):
                return False
    return True


def requirement_graph(packages: Mapping[PackageId, Version],
                      requires: Mapping) -> dict[PackageId, list[PackageId]]:
    """For each package the deployment runs, the other packages it runs that its release
    requires (edges followed by via, whether or not the requirement holds)."""
    graph: dict[PackageId, list[PackageId]] = {}
    for pkg, v in packages.items():
        graph[pkg] = [req[0] for req in requirements_of(requires, pkg, v)
                      if req[0] in packages and req[0] != pkg]
    return graph


def via_all(packages: Mapping[PackageId, Version],
            requires: Mapping) -> dict[PackageId, list[str]]:
    """via() for every package the deployment runs, in one pass (cycles allowed)."""
    graph = requirement_graph(packages, requires)
    required = {q for qs in graph.values() for q in qs}
    tops = sorted(p for p in packages if p not in required)  # package order
    reached: dict[PackageId, list[str]] = {p: [] for p in packages}
    for top in tops:
        seen = {top}
        stack = [top]
        while stack:
            p = stack.pop()
            reached[p].append(top[1])
            for q in graph[p]:
                if q not in seen:
                    seen.add(q)
                    stack.append(q)
    return reached


def via(packages: Mapping[PackageId, Version], requires: Mapping,
        target: PackageId) -> list[str]:
    """The top-level packages (no other package the deployment runs requires them) from
    which `target` is reached by following requirements between packages the deployment
    runs, the target itself included when it is top-level: names in package order, no
    repeats, [] when none reaches it (for example inside a cycle nothing outside requires)."""
    if target not in packages:
        return []
    return via_all(packages, requires)[target]


def is_accepted(exposure: Exposure, day: int) -> bool:
    """Accepted on `day` (stage 4, accepted risk). `accepted_until` is set for the day the
    record was read; an acceptance covering that day covers every day up to its until."""
    return exposure.accepted_until is not None and day <= exposure.accepted_until


def is_overdue(exposure: Exposure, day: int) -> bool:
    """Overdue on `day`: later than fix_by and not accepted on that day (stage 4)."""
    return day > exposure.fix_by and not is_accepted(exposure, day)


def weight(exposure: Exposure, advisory: Advisory, criticality: int, day: int) -> int:
    """Weight of an open exposure on `day` (stage 1 spec section 11; 0 on a day it is
    accepted, stage 4)."""
    if is_accepted(exposure, day):
        return 0
    w = criticality * advisory.severity
    if advisory.exploited_day is not None and advisory.exploited_day <= day:
        w *= 10
    if day > exposure.fix_by:
        w *= 5
    return w


# ---- Stage 4: revisions, late scans and accepted risk --------------------------------------
#
# Requests are ordered by `day`, and requests with the same day by the order the service
# accepted them: a Moment is (day, sequence number), compared as a tuple.
Moment = tuple  # (int, int)


@dataclass(frozen=True)
class AdvisoryRevision:
    """An advisory from `moment` on: its ranges and severity, or ranges None once withdrawn.
    An advisory's history is its revisions sorted by moment; the first is its publication."""
    moment: Moment
    ranges: Optional[tuple]
    severity: int


def advisory_at(revisions: Sequence[AdvisoryRevision], moment: Moment):
    """The revision in force at `moment`: the last one at or before it. None before the
    publication and from the withdrawal on (the advisory covers nothing then)."""
    lo, hi = 0, len(revisions)
    while lo < hi:
        mid = (lo + hi) // 2
        if revisions[mid].moment <= moment:
            lo = mid + 1
        else:
            hi = mid
    if lo == 0:
        return None
    r = revisions[lo - 1]
    return None if r.ranges is None else r


def exposure_spans(scans: Sequence, revisions: Sequence[AdvisoryRevision], package: PackageId):
    """When rule 2 holds for one deployment and one advisory, by moment (stage 4, exposures
    over time). scans: [(moment, {package: Version})] of the deployment, sorted by moment;
    each replaces what it runs until the next. revisions: the advisory's history.
    Returns [(open moment, close moment or None while it still holds)], oldest first; an
    exposure's opened_day is its open moment's day. A reference for tests and oracles."""
    events = [(m, 0, pk) for m, pk in scans] + [(r.moment, 1, r) for r in revisions]
    events.sort(key=lambda e: (e[0], e[1]))
    running = None   # version of the package at the current moment, or None
    rev = None       # revision in force (None: not published yet, or withdrawn)
    spans = []
    holding = False
    for m, kind, x in events:
        if kind == 0:
            running = x.get(package)
        else:
            rev = None if x.ranges is None else x
        now = running is not None and rev is not None and in_ranges(running, rev.ranges)
        if now and not holding:
            spans.append([m, None])
        elif holding and not now:
            spans[-1][1] = m
        holding = now
    return [tuple(sp) for sp in spans]


@dataclass(frozen=True)
class Acceptance:
    deployment_id: str
    advisory_id: str
    from_day: int
    until: int


def accepted_until(acceptances: Sequence[Acceptance], day: int) -> Optional[int]:
    """The highest `until` among the acceptances covering `day` (from_day <= day <= until),
    or None (stage 4, accepted risk)."""
    best = None
    for a in acceptances:
        if a.from_day <= day <= a.until and (best is None or a.until > best):
            best = a.until
    return best
