"""Strict checks of request bodies (stage 1 sections 3-10, stage 2 ecosystems, yanks, freezes).

Every function takes the parsed JSON value and returns plain Python values, or raises a
422 validation_failed ApiError. A field that is not named for a body or an object inside it
is refused. A package is returned as a PackageId: (ecosystem, name).
"""
from __future__ import annotations

import re

from . import domain
from .errors import invalid

DEFAULT_ECOSYSTEM = "plain"


def is_int(x) -> bool:
    return type(x) is int  # bool is not an int here


def obj(x, where: str, required: tuple, optional: tuple = ()) -> dict:
    if not isinstance(x, dict):
        raise invalid(f"{where} must be an object")
    allowed = set(required) | set(optional)
    for k in x:
        if k not in allowed:
            raise invalid(f"{where}: unknown field {k!r}")
    for k in required:
        if k not in x:
            raise invalid(f"{where}: missing field {k!r}")
    return x


def int_in(x, where: str, lo: int, hi: int | None = None) -> int:
    if not is_int(x) or x < lo or (hi is not None and x > hi):
        rng = f"{lo}..{hi}" if hi is not None else f">= {lo}"
        raise invalid(f"{where} must be an integer {rng}")
    return x


def day(x, where: str = "day") -> int:
    return int_in(x, where, 0)


def an_id(x, where: str) -> str:
    if not domain.is_id(x):
        raise invalid(f"{where} must be an id")
    return x


def ecosystem(x, where: str = "ecosystem") -> str:
    if not isinstance(x, str) or x not in domain.ECOSYSTEMS:
        raise invalid(f"{where} must be one of {', '.join(domain.ECOSYSTEMS)}")
    return x


def package(o: dict, where: str = "") -> tuple:
    """The PackageId named by an object's optional `ecosystem` and its `package`."""
    eco = ecosystem(o["ecosystem"], f"{where}ecosystem") if "ecosystem" in o \
        else DEFAULT_ECOSYSTEM
    name = o["package"]
    if not domain.is_package_name(name):
        raise invalid(f"{where}package must be a package name")
    return (eco, name)


def version(eco: str, x, where: str = "version"):
    if not isinstance(x, str) or len(x) > 64:
        raise invalid(f"{where} must be a {eco} version of at most 64 characters")
    try:
        return domain.parse_version(eco, x)
    except ValueError:
        raise invalid(f"{where} must be a {eco} version") from None


def token(x, where: str) -> str:
    if not isinstance(x, str) or x == "":
        raise invalid(f"{where} must be a non-empty string")
    return x


def criticality(x, where: str = "criticality") -> int:
    return int_in(x, where, 1, 5)


def windows(x, where: str = "windows") -> tuple:
    if not isinstance(x, list) or not x:
        raise invalid(f"{where} must be a non-empty list")
    seen = set()
    for i, w in enumerate(x):
        int_in(w, f"{where}[{i}]", 0, 6)
        if w in seen:
            raise invalid(f"{where} must hold distinct days")
        seen.add(w)
    return tuple(x)


def a_range(eco: str, x, where: str):
    obj(x, where, ("introduced", "fixed"))
    intro = None if x["introduced"] is None else version(eco, x["introduced"],
                                                          f"{where}.introduced")
    fixed = None if x["fixed"] is None else version(eco, x["fixed"], f"{where}.fixed")
    if intro is not None and fixed is not None and not intro < fixed:
        raise invalid(f"{where}: introduced must be older than fixed")
    return (intro, fixed)


# ---- bodies -------------------------------------------------------------------------------

def reset_body(b) -> dict:
    obj(b, "body", ("teams", "deployments", "feed_token", "scanner_token", "ops_token"))
    if not isinstance(b["teams"], list):
        raise invalid("teams must be a list")
    if not isinstance(b["deployments"], list):
        raise invalid("deployments must be a list")
    tokens = []
    teams = []
    team_ids = set()
    for i, t in enumerate(b["teams"]):
        obj(t, f"teams[{i}]", ("team_id", "token"))
        tid = an_id(t["team_id"], f"teams[{i}].team_id")
        if tid in team_ids:
            raise invalid(f"team_id {tid} listed twice")
        team_ids.add(tid)
        tokens.append(token(t["token"], f"teams[{i}].token"))
        teams.append((tid, t["token"]))
    deps = []
    dep_ids = set()
    for i, d in enumerate(b["deployments"]):
        w = f"deployments[{i}]"
        obj(d, w, ("deployment_id", "team_id", "criticality", "windows"))
        did = an_id(d["deployment_id"], f"{w}.deployment_id")
        if did in dep_ids:
            raise invalid(f"deployment_id {did} listed twice")
        dep_ids.add(did)
        tid = an_id(d["team_id"], f"{w}.team_id")
        if tid not in team_ids:
            raise invalid(f"{w}.team_id is not a listed team")
        deps.append((did, tid, criticality(d["criticality"], f"{w}.criticality"),
                     windows(d["windows"], f"{w}.windows")))
    roles = {}
    for r in ("feed", "scanner", "ops"):
        roles[r] = token(b[f"{r}_token"], f"{r}_token")
        tokens.append(roles[r])
    if len(set(tokens)) != len(tokens):
        raise invalid("tokens must be unique")
    return {"teams": teams, "deployments": deps, "roles": roles}


def release_body(b) -> dict:
    """A release, with its optional `requires` (stage 3): up to 10 requirements, each naming
    another package of the release's ecosystem, at most once, and a range of its versions."""
    obj(b, "body", ("package", "version", "day"), ("ecosystem", "requires"))
    pkg = package(b)
    reqs = []
    if "requires" in b:
        rs = b["requires"]
        if not isinstance(rs, list) or len(rs) > 10:
            raise invalid("requires must be a list of at most 10 requirements")
        seen = set()
        for i, r in enumerate(rs):
            where = f"requires[{i}]"
            obj(r, where, ("package", "range"))
            name = r["package"]
            if not domain.is_package_name(name):
                raise invalid(f"{where}.package is not a package name")
            if name == pkg[1]:
                raise invalid(f"{where}: a release cannot require its own package")
            if name in seen:
                raise invalid(f"{where}: {name} is required twice")
            seen.add(name)
            reqs.append(((pkg[0], name), (a_range(pkg[0], r["range"], f"{where}.range"),)))
    return {"package": pkg, "version": version(pkg[0], b["version"]), "day": day(b["day"]),
            "requires": tuple(reqs)}


def yank_body(b) -> dict:
    obj(b, "body", ("package", "version", "day"), ("ecosystem",))
    pkg = package(b)
    return {"package": pkg, "version": version(pkg[0], b["version"]), "day": day(b["day"])}


def advisory_body(b) -> dict:
    obj(b, "body", ("advisory_id", "package", "ranges", "severity", "likelihood", "day"),
        ("ecosystem",))
    aid = an_id(b["advisory_id"], "advisory_id")
    pkg = package(b)
    rs = b["ranges"]
    if not isinstance(rs, list) or not 1 <= len(rs) <= 10:
        raise invalid("ranges must hold 1 to 10 ranges")
    return {
        "advisory_id": aid,
        "package": pkg,
        "ranges": tuple(a_range(pkg[0], r, f"ranges[{i}]") for i, r in enumerate(rs)),
        "severity": int_in(b["severity"], "severity", 0, 100),
        "likelihood": int_in(b["likelihood"], "likelihood", 0, 1000),
        "day": day(b["day"]),
    }


def day_body(b) -> dict:
    obj(b, "body", ("day",))
    return {"day": day(b["day"])}


def exploit_body(b) -> dict:
    """A flag (stage 4: with an optional `since`, a day from 0 to the flag's day)."""
    obj(b, "body", ("day",), ("since",))
    d = day(b["day"])
    since = int_in(b["since"], "since", 0, d) if "since" in b else None
    return {"day": d, "since": since}


def amend_body(b) -> dict:
    """An amendment: `day` and at least one of `ranges` and `severity`. The ranges' versions
    are read in the advisory's ecosystem by amend_ranges once the advisory is known."""
    obj(b, "body", ("day",), ("ranges", "severity"))
    if "ranges" not in b and "severity" not in b:
        raise invalid("an amendment needs ranges or severity")
    rs = None
    if "ranges" in b:
        rs = b["ranges"]
        if not isinstance(rs, list) or not 1 <= len(rs) <= 10:
            raise invalid("ranges must hold 1 to 10 ranges")
    return {"day": day(b["day"]), "raw_ranges": rs,
            "severity": int_in(b["severity"], "severity", 0, 100) if "severity" in b else None}


def amend_ranges(eco: str, a: dict) -> dict:
    rs = a["raw_ranges"]
    out = dict(a)
    out["ranges"] = None if rs is None else \
        tuple(a_range(eco, r, f"ranges[{i}]") for i, r in enumerate(rs))
    return out


def accept_body(b) -> dict:
    obj(b, "body", ("deployment_id", "advisory_id", "until", "day"))
    d = day(b["day"])
    return {"deployment_id": an_id(b["deployment_id"], "deployment_id"),
            "advisory_id": an_id(b["advisory_id"], "advisory_id"),
            "until": int_in(b["until"], "until", d), "day": d}


def scan_body(b) -> dict:
    obj(b, "body", ("day", "packages"))
    ps = b["packages"]
    if not isinstance(ps, list):
        raise invalid("packages must be a list")
    out = {}
    for i, p in enumerate(ps):
        w = f"packages[{i}]"
        obj(p, w, ("package", "version"), ("ecosystem",))
        pkg = package(p, w + ".")
        v = version(pkg[0], p["version"], f"{w}.version")
        if pkg in out:
            raise invalid(f"package {pkg[0]} {pkg[1]} listed twice")
        out[pkg] = v
    return {"day": day(b["day"]), "packages": out}


def change_body(b) -> dict:
    obj(b, "body", ("day",), ("criticality", "windows"))
    if "criticality" not in b and "windows" not in b:
        raise invalid("a change needs criticality or windows")
    return {
        "day": day(b["day"]),
        "criticality": criticality(b["criticality"]) if "criticality" in b else None,
        "windows": windows(b["windows"]) if "windows" in b else None,
    }


def freeze_body(b) -> dict:
    obj(b, "body", ("deployment_id", "from", "until", "day"))
    d = day(b["day"])
    frm = int_in(b["from"], "from", d)
    until = int_in(b["until"], "until", frm)
    return {"deployment_id": an_id(b["deployment_id"], "deployment_id"), "from": frm,
            "until": until, "day": d}


def token_body(b) -> dict:
    if not isinstance(b, dict):
        raise invalid("body must be an object")
    has_role, has_team = "role" in b, "team_id" in b
    if has_role == has_team:
        raise invalid("name exactly one of role and team_id")
    if has_role:
        obj(b, "body", ("role", "token", "day"))
        if not isinstance(b["role"], str) or b["role"] not in ("feed", "scanner"):
            raise invalid("role must be feed or scanner")
        target = ("role", b["role"])
    else:
        obj(b, "body", ("team_id", "token", "day"))
        target = ("team", an_id(b["team_id"], "team_id"))
    return {"target": target, "token": token(b["token"], "token"), "day": day(b["day"])}


def plan_body(b) -> dict:
    obj(b, "body", ("day", "slots"))
    return {"day": day(b["day"]), "slots": int_in(b["slots"], "slots", 0, 1000)}


def known(raw: str, low: int, high: int) -> int:
    """The `known` query parameter (stage 4): a day from `low` (as_of, or an import's last
    day) to the highest accepted day."""
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,10}", raw) or \
            not low <= int(raw) <= high:
        raise invalid(f"known must be a day from {low} to {high}")
    return int(raw)


def as_of(raw: str, low: int, high: int) -> int:
    """The `as_of` query parameter (stage 3): a day from `low` to the highest accepted day."""
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,10}", raw) or \
            not low <= int(raw) <= high:
        raise invalid(f"as_of must be a day from {low} to {high}")
    return int(raw)
