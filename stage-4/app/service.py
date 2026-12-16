"""The request pipeline, independent of HTTP (spec sections 4, 5, 12 and 13).

`Service.handle(req)` checks a request in the order section 4 gives: the token, what the
caller may do, the ids in the path, the body, a repeated key, stale_time, then the state the
request needs. One lock guards the state, so concurrent requests see each other whole.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from typing import Callable, Optional
from urllib.parse import parse_qs, unquote

from . import domain, planning, validate
from .domain import format_version
from .errors import ApiError, invalid, not_found
from .state import State
from .store import Store

EXPORT_FORMAT = "exposure-service-export"
EXPORT_VERSION = 4            # stage 4: history by moment (late scans, revisions, known)
STAGE3_EXPORT_VERSION = 3     # a stage-3 service's export, accepted by import
STAGE2_EXPORT_VERSION = 2     # a stage-2 service's export, accepted by import
STAGE1_EXPORT_VERSION = 1     # a stage-1 service's export, accepted by import
_EXPORT_KEY = b"exposure-stage-1/export-integrity/v1"   # same key: stage-1 exports verify

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DASHBOARD_FILE = os.path.join(APP_DIR, "dashboard.html")
STATIC_DIR = os.path.join(APP_DIR, "static")
_STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".html": "text/html; charset=utf-8", ".svg": "image/svg+xml",
                 ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json",
                 ".woff2": "font/woff2"}

FEED, SCANNER, OPS, TEAM = "feed", "scanner", "ops", "team"


class Request:
    def __init__(self, method: str, target: str, headers, read_body: Callable[[], bytes]):
        self.method = method
        path, _, query = target.partition("?")
        self.path = path
        self.query = query
        self.headers = headers
        self._read_body = read_body
        self.body_bytes: Optional[bytes] = None

    def header(self, name: str) -> Optional[str]:
        return self.headers.get(name)

    def body(self):
        """Parsed JSON body; 422 for anything that is not a JSON object."""
        ctype = (self.header("Content-Type") or "").split(";")[0].strip().lower()
        raw = self._read_body()
        self.body_bytes = raw
        if ctype and ctype != "application/json" and not ctype.endswith("+json"):
            raise invalid(f"content type {ctype} is not application/json")
        return parse_json(raw)


def _no_dupes(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError(f"duplicate key {k!r}")
        d[k] = v
    return d


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def parse_json(raw: bytes):
    if not raw:
        raise invalid("a JSON body is required")
    try:
        text = raw.decode("utf-8")
        return json.loads(text, object_pairs_hook=_no_dupes, parse_constant=_no_constant)
    except RecursionError:
        raise invalid("body is nested too deeply") from None
    except (ValueError, UnicodeDecodeError):
        raise invalid("body is not valid JSON") from None


def canonical(body) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# Each mutating operation: name -> (validator, needs path id?, check, apply)
_ROUTES = [
    # method, regex, handler name, allowed callers, idempotent op name
    ("GET", re.compile(r"/health"), "health", None),
    ("GET", re.compile(r"/dashboard"), "dashboard", None),
    ("GET", re.compile(r"/static/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)"), "static", None),
    ("POST", re.compile(r"/_test/reset"), "reset", None),
    ("GET", re.compile(r"/_test/export"), "export", None),
    ("POST", re.compile(r"/_test/import"), "import_", None),
    ("POST", re.compile(r"/releases"), "release", {FEED}),
    ("POST", re.compile(r"/yanks"), "yank", {FEED}),
    ("POST", re.compile(r"/freezes"), "freeze", {TEAM, OPS}),
    ("POST", re.compile(r"/advisories"), "advisory", {FEED}),
    ("POST", re.compile(r"/advisories/([^/]+)/exploited"), "exploit", {FEED}),
    ("POST", re.compile(r"/advisories/([^/]+)/amendments"), "amend", {FEED}),
    ("POST", re.compile(r"/advisories/([^/]+)/withdrawal"), "withdraw", {FEED}),
    ("POST", re.compile(r"/acceptances"), "accept", {TEAM, OPS}),
    ("GET", re.compile(r"/advisories/([^/]+)"), "get_advisory", {OPS}),
    ("POST", re.compile(r"/deployments/([^/]+)/scans"), "scan", {SCANNER}),
    ("POST", re.compile(r"/deployments/([^/]+)/changes"), "change", {OPS}),
    ("GET", re.compile(r"/deployments/([^/]+)"), "get_deployment", {TEAM, OPS}),
    ("GET", re.compile(r"/exposures"), "exposures", {TEAM, OPS}),
    ("GET", re.compile(r"/summary"), "summary", {OPS}),
    ("POST", re.compile(r"/plans"), "plan", {OPS}),
    ("POST", re.compile(r"/tokens"), "token", {OPS}),
]

# mutating operations: name -> (body validator, check method, apply method, takes path id)
_OPS = {
    "release": (validate.release_body, "check_release", "apply_release", False),
    "yank": (validate.yank_body, "check_yank", "apply_yank", False),
    "freeze": (validate.freeze_body, "check_freeze", "apply_freeze", False),
    "advisory": (validate.advisory_body, "check_advisory", "apply_advisory", False),
    "exploit": (validate.exploit_body, "check_exploit", "apply_exploit", True),
    "amend": (validate.amend_body, "check_amend", "apply_amend", True),
    "withdraw": (validate.day_body, "check_withdraw", "apply_withdraw", True),
    "accept": (validate.accept_body, None, "apply_accept", False),
    "scan": (validate.scan_body, "check_scan", "apply_scan", True),
    "change": (validate.change_body, None, "apply_change", True),
    "token": (validate.token_body, "check_token", "apply_token", False),
    "plan": (validate.plan_body, "check_plan", None, False),
}


class Service:
    def __init__(self, data_dir: str):
        self.lock = threading.Lock()
        self.store = Store(data_dir)
        self.state = State()
        doc, entries = self.store.load()
        if doc is not None:
            self.state = State.from_doc(doc)
        for e in entries:
            self._replay(e)

    # ---- dispatch --------------------------------------------------------------------------

    def match(self, method: str, path: str):
        """(handler, path args, allowed callers) or raises 404 / 405."""
        path_ok = False
        for m, rx, name, allowed in _ROUTES:
            mt = rx.fullmatch(path)
            if mt is None:
                continue
            if m == method:
                return name, [unquote(g) for g in mt.groups()], allowed
            path_ok = True
        if path_ok:
            raise ApiError(405, "method_not_allowed", f"{method} is not allowed on {path}")
        raise not_found(f"no route for {path}")

    def handle(self, req: Request):
        """Returns (status, body object or None)."""
        name, args, allowed = self.match(req.method, req.path)
        if allowed is None:
            return getattr(self, "h_" + name)(req)
        # 1. the token
        auth = req.header("Authorization") or ""
        scheme, _, tok = auth.partition(" ")
        if scheme.lower() != "bearer" or not tok.strip():
            raise ApiError(401, "unauthenticated", "a bearer token is required")
        with self.lock:
            caller = self.state.caller_for_token(tok.strip())
        if caller is None:
            raise ApiError(401, "unauthenticated", "unknown token")
        # 2. what the caller may do
        role = TEAM if caller.startswith("team:") else caller
        if role not in allowed:
            raise ApiError(403, "forbidden", f"{role} may not do this")
        team = caller[5:] if role == TEAM else None
        # 3. the ids in the path
        with self.lock:
            self._check_path(name, args, team)
        if name in _OPS:
            return self._mutate(name, req, args, caller, team)
        return getattr(self, "h_" + name)(req, args, team)

    def _check_path(self, name: str, args: list, team: Optional[str]) -> None:
        st = self.state
        if name in ("exploit", "get_advisory", "amend", "withdraw"):
            if args[0] not in st.advisories:
                raise not_found(f"advisory {args[0]} not found")
        elif name in ("scan", "change", "get_deployment"):
            d = st.deployments.get(args[0])
            if d is None or (team is not None and d.team_id != team):
                raise not_found(f"deployment {args[0]} not found")

    # ---- mutating requests -----------------------------------------------------------------

    def _mutate(self, name: str, req: Request, args: list, caller: str, team: Optional[str]):
        arrived = time.perf_counter()   # a plan's time budget counts from here
        validator = _OPS[name][0]
        # 4. the body
        body = req.body()
        a = validator(body)
        if name == "amend":
            with self.lock:
                eco = self.state.advisories[args[0]].package[0]
            a = validate.amend_ranges(eco, a)
        # 5. a repeated key
        key = req.header("Idempotency-Key")
        if key is None or not 1 <= len(key) <= 200:
            raise invalid("an Idempotency-Key header of 1 to 200 characters is required")
        canon = canonical(body)
        with self.lock:
            self._arrived = arrived
            st = self.state
            rec = st.idem_get(caller, key)
            if rec is not None:
                method, path, canon0, status, text = rec
                if method != req.method or path != req.path or canon0 != canon:
                    raise ApiError(409, "idempotency_key_reuse",
                                   "this key was used for a different request")
                return status, RawJson(text)
            try:
                # 6. stale_time, 7. the state the request needs
                st.check_day(a["day"], scan=name == "scan")
                status, out, entry = self._run(name, args, a, team)
            except ApiError as e:
                status, out, entry = e.status, error_body(e), None
            text = json.dumps(out, separators=(",", ":"))
            rec = (req.method, req.path, canon, status, text)
            journal = {"op": name if entry is not None else None, "args": args,
                       "body": body if entry is not None else None,
                       "extra": entry, "idem": [caller, key, *rec]}
            self.store.append(journal)
            st.idem_put(caller, key, rec)
        return status, RawJson(text)

    def _run(self, name: str, args: list, a: dict, team: Optional[str]):
        """Check and apply one mutating op; returns (status, body, journal extra)."""
        st = self.state
        _, check, apply, with_id = _OPS[name]
        if name == "freeze":
            st.check_freeze(a, team)
        elif name == "accept":
            st.check_accept(a, team)
        elif check:
            getattr(st, check)(*([args[0]] if with_id else []), a)
        if name == "plan":
            start = getattr(self, "_arrived", None) or time.perf_counter()
            snap = st.snapshot(a["day"])
            ups = planning.make_plan(snap, a["day"], a["slots"], start=start)
            upgrades = [[d, p[0], p[1], format_version(v)] for d, p, v in ups]
            out = st.apply_plan({"day": a["day"], "slots": a["slots"], "upgrades": upgrades})
            return 201, out, {"upgrades": upgrades}
        out = getattr(st, apply)(*([args[0]] if with_id else []), a)
        status = 201 if name in ("release", "advisory", "freeze", "accept") else 200
        return status, out, {}

    def _replay(self, e: dict) -> None:
        st = self.state
        name = e.get("op")
        if name is not None:
            a = _OPS[name][0](e["body"])
            if name == "amend":
                a = validate.amend_ranges(st.advisories[e["args"][0]].package[0], a)
            if name == "plan":
                st.apply_plan({"day": a["day"], "slots": a["slots"],
                               "upgrades": e["extra"]["upgrades"]})
            else:
                _, _, apply, with_id = _OPS[name]
                getattr(st, apply)(*([e["args"][0]] if with_id else []), a)
        c, k, *rec = e["idem"]
        st.idem_put(c, k, rec)

    # ---- reads -----------------------------------------------------------------------------

    def h_health(self, req):
        return 200, {"status": "ok"}

    def h_dashboard(self, req):
        try:
            with open(DASHBOARD_FILE, "rb") as f:
                return 200, RawBody(f.read(), "text/html; charset=utf-8")
        except OSError:
            raise not_found("the dashboard page is not installed") from None

    def h_static(self, req, args=None):
        rel = unquote(req.path[len("/static/"):])
        parts = rel.split("/")
        if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
            raise not_found("no such file")
        path = os.path.join(STATIC_DIR, *parts)
        ctype = _STATIC_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream")
        try:
            with open(path, "rb") as f:
                return 200, RawBody(f.read(), ctype)
        except OSError:
            raise not_found("no such file") from None

    def h_get_advisory(self, req, args, team):
        with self.lock:
            return 200, {"advisory": self.state.advisory_record(self.state.advisories[args[0]])}

    def h_get_deployment(self, req, args, team):
        q = _query(req)
        with self.lock:
            st = self.state
            day = _as_of(q, st)
            return 200, {"deployment": st.deployment_record(args[0], day)}

    def h_summary(self, req, args, team):
        q = _query(req)
        with self.lock:
            st = self.state
            day = _as_of(q, st)
            return 200, st.summary(day, _known(q, st, day))

    def h_exposures(self, req, args, team):
        q = _query(req)
        dep = q.get("deployment_id", [None])[0]
        limit = 100
        if "limit" in q:
            raw = q["limit"][0]
            if not re.fullmatch(r"[0-9]{1,4}", raw) or not 1 <= int(raw) <= 500:
                raise invalid("limit must be an integer from 1 to 500")
            limit = int(raw)
        eco = None
        if "ecosystem" in q:
            eco = q["ecosystem"][0]
            if eco not in domain.ECOSYSTEMS:
                raise invalid("ecosystem must be one of " + ", ".join(domain.ECOSYSTEMS))
        after = None
        if "after" in q:
            parts = q["after"][0].split("/")
            if len(parts) != 2 or not all(domain.is_id(p) for p in parts):
                raise invalid("after must be <deployment_id>/<advisory_id>")
            after = (parts[0], parts[1])
        with self.lock:
            st = self.state
            day = _as_of(q, st)
            if dep is not None:
                d = st.deployments.get(dep)
                if d is None or (team is not None and d.team_id != team):
                    raise not_found(f"deployment {dep} not found")
            return 200, st.list_exposures(team, dep, limit, after, eco, day,
                                          _known(q, st, day))

    # ---- test endpoints --------------------------------------------------------------------

    def h_reset(self, req):
        r = validate.reset_body(req.body())
        new = State.from_reset(r)
        with self.lock:
            self.store.write_base(new.to_doc())
            self.state = new
        return 204, None

    def h_export(self, req):
        with self.lock:
            doc = self.state.to_doc()
        # one serialization: the state's canonical text is both the document's state and
        # what the integrity code covers (an import re-serializes it the same way)
        text = canonical(doc)
        mac = hmac.new(_EXPORT_KEY, text.encode(), hashlib.sha256).hexdigest()
        return 200, RawJson(f'{{"format":"{EXPORT_FORMAT}","version":{EXPORT_VERSION},'
                            f'"mac":"{mac}","state":{text}}}')

    def h_import_(self, req):
        body = req.body()
        try:
            if not isinstance(body, dict) or set(body) != {"format", "version", "state", "mac"}:
                raise ValueError("not an export")
            if body["format"] != EXPORT_FORMAT or type(body["version"]) is not int or \
                    body["version"] not in (EXPORT_VERSION, STAGE3_EXPORT_VERSION,
                                            STAGE2_EXPORT_VERSION, STAGE1_EXPORT_VERSION):
                raise ValueError("not an export of this service")
            if not isinstance(body["mac"], str) or not hmac.compare_digest(
                    body["mac"], _mac(body["state"])):
                raise ValueError("export does not match its integrity code")
            if body["version"] == STAGE1_EXPORT_VERSION:
                new = State.from_doc_v1(body["state"])
            elif body["version"] == STAGE2_EXPORT_VERSION:
                new = State.from_doc_v2(body["state"])
            elif body["version"] == STAGE3_EXPORT_VERSION:
                new = State.from_doc_v3(body["state"])
            else:
                new = State.from_doc(body["state"])
        except ApiError:
            raise
        except Exception:
            raise invalid("this is not a document exported by this service") from None
        with self.lock:
            self.store.write_base(new.to_doc())
            self.state = new
        return 204, None


class RawBody:
    """A response body that is not JSON (the dashboard page and its files)."""

    def __init__(self, data: bytes, ctype: str):
        self.data = data
        self.ctype = ctype


class RawJson:
    """A response body that is already JSON text (a stored idempotent response)."""

    def __init__(self, text: str):
        self.text = text


def _query(req) -> dict:
    try:
        return parse_qs(req.query, keep_blank_values=True, strict_parsing=False)
    except ValueError:
        raise invalid("bad query string") from None


def _as_of(q: dict, st: State) -> Optional[int]:
    """The optional `as_of` day (stage 3): from the state's floor to its highest day."""
    if "as_of" not in q:
        return None
    return validate.as_of(q["as_of"][0], st.floor, st.max_day)


def _known(q: dict, st: State, as_of: Optional[int]) -> Optional[int]:
    """The optional `known` day (stage 4): with as_of, from as_of to the highest day."""
    if "known" not in q:
        return None
    if as_of is None:
        raise invalid("known needs as_of")
    return validate.known(q["known"][0], max(as_of, st.kfloor), st.max_day)


def error_body(e: ApiError) -> dict:
    return {"error": {"code": e.code, "message": e.message}}


def _mac(doc) -> str:
    return hmac.new(_EXPORT_KEY, canonical(doc).encode(), hashlib.sha256).hexdigest()


def data_dir() -> str:
    return os.environ.get("DATA_DIR", "/data")
