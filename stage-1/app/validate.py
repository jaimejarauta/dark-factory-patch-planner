"""Strict checks of request bodies (spec sections 3-10).

Every function takes the parsed JSON value and returns plain Python values, or raises a
422 validation_failed ApiError. A field that is not named for a body or an object inside it
is refused.
"""
from __future__ import annotations

from . import domain
from .errors import invalid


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


def package(x, where: str = "package") -> str:
    if not domain.is_package_name(x):
        raise invalid(f"{where} must be a package name")
    return x


def version(x, where: str = "version") -> domain.Version:
    try:
        return domain.parse_version(x)
    except ValueError:
        raise invalid(f"{where} must be a version MAJOR.MINOR.PATCH") from None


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


def a_range(x, where: str) -> domain.Range:
    obj(x, where, ("introduced", "fixed"))
    intro = None if x["introduced"] is None else version(x["introduced"], f"{where}.introduced")
    fixed = None if x["fixed"] is None else version(x["fixed"], f"{where}.fixed")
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
    obj(b, "body", ("package", "version", "day"))
    return {"package": package(b["package"]), "version": version(b["version"]),
            "day": day(b["day"])}


def advisory_body(b) -> dict:
    obj(b, "body", ("advisory_id", "package", "ranges", "severity", "likelihood", "day"))
    rs = b["ranges"]
    if not isinstance(rs, list) or not 1 <= len(rs) <= 10:
        raise invalid("ranges must hold 1 to 10 ranges")
    return {
        "advisory_id": an_id(b["advisory_id"], "advisory_id"),
        "package": package(b["package"]),
        "ranges": tuple(a_range(r, f"ranges[{i}]") for i, r in enumerate(rs)),
        "severity": int_in(b["severity"], "severity", 0, 100),
        "likelihood": int_in(b["likelihood"], "likelihood", 0, 1000),
        "day": day(b["day"]),
    }


def day_body(b) -> dict:
    obj(b, "body", ("day",))
    return {"day": day(b["day"])}


def scan_body(b) -> dict:
    obj(b, "body", ("day", "packages"))
    ps = b["packages"]
    if not isinstance(ps, list):
        raise invalid("packages must be a list")
    out = {}
    for i, p in enumerate(ps):
        obj(p, f"packages[{i}]", ("package", "version"))
        name = package(p["package"], f"packages[{i}].package")
        v = version(p["version"], f"packages[{i}].version")
        if name in out:
            raise invalid(f"package {name} listed twice")
        out[name] = v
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


def token_body(b) -> dict:
    if not isinstance(b, dict):
        raise invalid("body must be an object")
    has_role, has_team = "role" in b, "team_id" in b
    if has_role == has_team:
        raise invalid("name exactly one of role and team_id")
    if has_role:
        obj(b, "body", ("role", "token", "day"))
        if b["role"] not in ("feed", "scanner") or not isinstance(b["role"], str):
            raise invalid("role must be feed or scanner")
        target = ("role", b["role"])
    else:
        obj(b, "body", ("team_id", "token", "day"))
        target = ("team", an_id(b["team_id"], "team_id"))
    return {"target": target, "token": token(b["token"], "token"), "day": day(b["day"])}


def plan_body(b) -> dict:
    obj(b, "body", ("day", "slots"))
    return {"day": day(b["day"]), "slots": int_in(b["slots"], "slots", 0, 1000)}
