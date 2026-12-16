#!/usr/bin/env python3
"""Verifier's dashboard checks (stage 2 'Dashboard'), Playwright, desktop and narrow widths.
Usage: <official venv python> dash.py BASE_URL SHOTS_DIR
Every state the spec names is asserted and captured: before open, wrong token, team token, opened (all ecosystems),
filtered by each ecosystem, refreshed after a state change (filter and token kept), wrong token after a good open,
empty fleet. Also: no request leaves the service's host.
"""
import http.client
import json
import os
import sys
import uuid
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

BASE, SHOTS = sys.argv[1], sys.argv[2]
U = urlparse(BASE)
os.makedirs(SHOTS, exist_ok=True)
FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {str(detail)[:600]}"), flush=True)
    if not cond:
        FAILS.append(name)


def api(method, path, body=None, token=None):
    c = http.client.HTTPConnection(U.hostname, U.port, timeout=30)
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    if method == "POST" and not path.startswith("/_test"):
        h["Idempotency-Key"] = uuid.uuid4().hex
    c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
    r = c.getresponse()
    d = r.read()
    c.close()
    return r.status, (json.loads(d) if d else None)


OPS, FEED, SCAN, TEAM = "dash-ops", "dash-feed", "dash-scan", "dash-team"


def build(empty=False):
    deps = [{"deployment_id": f"dep:{i:02d}", "team_id": "t1", "criticality": 1 + i % 5, "windows": [0, 1, 2, 3, 4, 5, 6]} for i in range(30)]
    st, _ = api("POST", "/_test/reset", {"teams": [{"team_id": "t1", "token": TEAM}], "deployments": deps,
                                          "feed_token": FEED, "scanner_token": SCAN, "ops_token": OPS})
    assert st == 204, st
    if empty:
        return
    pk = {"plain": ("libz", "1.0.0"), "wren": ("libw", "1.0.0-rc.1"), "heron": ("libh", "2.0"), "crane": ("libc", "1:1.2-3")}
    for e, (n, v) in pk.items():
        assert api("POST", "/releases", {"ecosystem": e, "package": n, "version": v, "day": 0}, FEED)[0] == 201
    # stage 3: requirements, so via is non-trivial: apiw requires libw on even deployments; cyca/cycb form a cycle on dep:00..dep:02
    assert api("POST", "/releases", {"ecosystem": "wren", "package": "apiw", "version": "1.0.0", "day": 0,
                                     "requires": [{"package": "libw", "range": {"introduced": None, "fixed": None}}]}, FEED)[0] == 201
    for a, b in (("cyca", "cycb"), ("cycb", "cyca")):
        assert api("POST", "/releases", {"package": a, "version": "1.0.0", "day": 0,
                                         "requires": [{"package": b, "range": {"introduced": None, "fixed": None}}]}, FEED)[0] == 201
    for i, d in enumerate(deps):
        pkgs = [{"ecosystem": e, "package": n, "version": (v if not (e == "heron" and i % 2) else "2.0.0")} for e, (n, v) in pk.items()]
        if i % 2 == 0:
            pkgs.append({"ecosystem": "wren", "package": "apiw", "version": "1.0.0"})
        if i < 3:
            pkgs += [{"package": "cyca", "version": "1.0.0"}, {"package": "cycb", "version": "1.0.0"}]
        assert api("POST", f"/deployments/{d['deployment_id']}/scans", {"day": 1, "packages": pkgs}, SCAN)[0] == 200
    sev = {"plain": 95, "wren": 50, "heron": 75, "crane": 20}
    for e, (n, v) in pk.items():
        for j in range(2):
            assert api("POST", "/advisories", {"advisory_id": f"{e[0].upper()}{j}", "ecosystem": e, "package": n,
                                               "ranges": [{"introduced": None, "fixed": None}], "severity": sev[e], "likelihood": 10, "day": 2}, FEED)[0] == 201
    assert api("POST", "/advisories", {"advisory_id": "CYC", "package": "cyca", "ranges": [{"introduced": None, "fixed": None}],
                                       "severity": 100, "likelihood": 1000, "day": 2}, FEED)[0] == 201
    assert api("POST", "/advisories/W0/exploited", {"day": 3}, FEED)[0] == 200
    assert api("POST", "/releases", {"package": "tick", "version": "1.0.0", "day": 20}, FEED)[0] == 201  # plain P* overdue (fix_by 9)
    # stage 4: one accepted exposure (not overdue while accepted; the dashboard must still follow the API)
    assert api("POST", "/acceptances", {"deployment_id": deps[0]["deployment_id"], "advisory_id": "P0", "until": 40, "day": 20}, OPS)[0] == 201


def expected(eco):
    q = "/exposures?limit=50" + (f"&ecosystem={eco}" if eco else "")
    st, j = api("GET", q, token=OPS)
    assert st == 200, (st, j)
    return j["exposures"]


def state_of(x):
    return "exploited" if x["exploited"] else "overdue" if x["overdue"] else "open"


def visible(page, tid):
    loc = page.locator(f'[data-testid="{tid}"]')
    return loc.count() > 0 and loc.first.is_visible()


def any_fleet_visible(page):
    for sel in ['[data-testid^="summary-"]', '[data-testid^="exposure-"]']:
        loc = page.locator(sel)
        for i in range(min(loc.count(), 400)):
            if loc.nth(i).is_visible():
                return True
    return False


def assert_fleet(page, tag, eco):
    st, s = api("GET", "/summary", token=OPS)
    for f, tid in [("day", "summary-day"), ("open_exposures", "summary-open-exposures"), ("overdue", "summary-overdue"),
                   ("exploited_open", "summary-exploited-open"), ("risk", "summary-risk")]:
        loc = page.locator(f'[data-testid="{tid}"]')
        txt = loc.first.inner_text().strip() if loc.count() else None
        check(f"{tag}: {tid} shows {s[f]}", loc.count() == 1 and loc.first.is_visible() and txt == str(s[f]), txt)
    want = expected(eco)
    rows = page.locator('[data-testid="exposures"] > *')
    got = [rows.nth(i).get_attribute("data-testid") for i in range(rows.count())]
    wid = [f"exposure-{x['deployment_id']}/{x['advisory_id']}" for x in want]
    check(f"{tag}: exposures children = first {len(wid)} of GET /exposures{'?ecosystem=' + eco if eco else ''}, in order",
          got == wid, (got[:5], wid[:5], len(got), len(wid)))
    bad = []
    for x in want:
        b = f"exposure-{x['deployment_id']}/{x['advisory_id']}"
        for suf, val in [("-package", f"{x['ecosystem']} {x['package']}"), ("-version", x["version"]), ("-due", str(x["fix_by"])),
                         ("-state", state_of(x))]:
            loc = page.locator(f'[data-testid="{b}{suf}"]')
            t = loc.first.inner_text().strip() if loc.count() else None
            if t != val:
                bad.append((b + suf, t, val))
    check(f"{tag}: every row's package, version, due and state", not bad, bad[:4])
    vbad, vseen = [], 0
    for x in want:
        if "via" not in x:
            continue
        loc = page.locator(f'[data-testid="exposure-{x["deployment_id"]}/{x["advisory_id"]}-via"]')
        t = loc.first.inner_text().strip() if loc.count() and loc.first.is_visible() else ""
        if x["via"] == [x["package"]]:
            ok = t == ""
        elif x["via"]:
            ok = all(v in t for v in x["via"])
        else:
            ok = t != ""
        vseen += bool(t)
        if not ok:
            vbad.append((x["deployment_id"], x["advisory_id"], x["via"], t))
    print(("PASS" if not vbad else "WARN") + f" {tag}: via line (optional) agrees with via on every row ({vseen} rows show one) {vbad[:3]}")
    check(f"{tag}: dashboard-error hidden", not visible(page, "dashboard-error"))


def run(pw, width, height, label):
    hosts = set()
    browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
    page = browser.new_page(viewport={"width": width, "height": height})
    page.on("request", lambda r: hosts.add(urlparse(r.url).netloc))
    build()
    page.goto(BASE + "/dashboard")
    page.wait_for_load_state("networkidle")
    shot = lambda n: page.screenshot(path=f"{SHOTS}/{label}-{n}.png", full_page=True)  # noqa: E731
    for tid in ["dashboard-token", "dashboard-open", "dashboard-refresh", "exposures-ecosystem"]:
        check(f"{label}: {tid} present", page.locator(f'[data-testid="{tid}"]').count() == 1)
    opts = page.locator('[data-testid="exposures-ecosystem"] option')
    vals = [opts.nth(i).get_attribute("value") for i in range(opts.count())]
    check(f"{label}: exposures-ecosystem is a select with values '', plain, wren, heron, crane",
          page.locator('select[data-testid="exposures-ecosystem"]').count() == 1 and sorted(vals) == sorted(["", "plain", "wren", "heron", "crane"]), vals)
    check(f"{label}: before open, no summary-* or exposure-* visible", not any_fleet_visible(page))
    check(f"{label}: before open, dashboard-error absent or hidden", not visible(page, "dashboard-error"))
    shot("1-before-open")
    for n, t in [("wrong token", "not-a-token"), ("team token", TEAM), ("feed token", FEED), ("empty token", ""), ("non-Latin-1 token", "токен-✓"), ("token with spaces", "dash ops")]:
        page.fill('[data-testid="dashboard-token"]', t)
        page.click('[data-testid="dashboard-open"]')
        page.wait_for_timeout(400)
        err = page.locator('[data-testid="dashboard-error"]')
        check(f"{label}: {n}: dashboard-error visible with a message", visible(page, "dashboard-error") and err.first.inner_text().strip() != "",
              err.first.inner_text() if err.count() else None)
        check(f"{label}: {n}: no part of the fleet shown", not any_fleet_visible(page))
        if n == "wrong token":
            shot("2-wrong-token")
    page.fill('[data-testid="dashboard-token"]', OPS)
    page.click('[data-testid="dashboard-open"]')
    page.wait_for_timeout(600)
    assert_fleet(page, f"{label} opened", "")
    shot("3-opened-all")
    for eco in ["heron", "crane", "wren", "plain"]:
        page.select_option('[data-testid="exposures-ecosystem"]', eco)
        page.wait_for_timeout(500)
        assert_fleet(page, f"{label} filter {eco}", eco)
        shot(f"4-filter-{eco}")
    page.select_option('[data-testid="exposures-ecosystem"]', "heron")
    page.wait_for_timeout(300)
    # change state, then refresh
    assert api("POST", "/advisories", {"advisory_id": "H9", "ecosystem": "heron", "package": "libh", "ranges": [{"introduced": None, "fixed": None}],
                                       "severity": 99, "likelihood": 1, "day": 21}, FEED)[0] == 201
    assert api("POST", "/advisories/H0/exploited", {"day": 22}, FEED)[0] == 200
    page.click('[data-testid="dashboard-refresh"]')
    page.wait_for_timeout(600)
    check(f"{label}: refresh keeps the ecosystem filter", page.locator('[data-testid="exposures-ecosystem"]').input_value() == "heron")
    check(f"{label}: refresh keeps the token", page.locator('[data-testid="dashboard-token"]').input_value() == OPS)
    assert_fleet(page, f"{label} refreshed (heron)", "heron")
    shot("5-refreshed-heron")
    page.select_option('[data-testid="exposures-ecosystem"]', "")
    page.wait_for_timeout(500)
    assert_fleet(page, f"{label} back to all", "")
    for bad in ["ops\u2019", "\U0001F600", "wrong-again"]:
        page.fill('[data-testid="dashboard-token"]', OPS)
        page.click('[data-testid="dashboard-open"]')
        page.wait_for_timeout(400)
        page.fill('[data-testid="dashboard-token"]', bad)
        page.click('[data-testid="dashboard-open"]')
        page.wait_for_timeout(500)
        check(f"{label}: token {bad!r} after a good open: error visible", visible(page, "dashboard-error"))
        check(f"{label}: token {bad!r} after a good open: fleet hidden", not any_fleet_visible(page))
    shot("6-wrong-after-open")
    page.fill('[data-testid="dashboard-token"]', OPS)
    page.click('[data-testid="dashboard-open"]')
    page.wait_for_timeout(500)
    assert_fleet(page, f"{label} reopened", "")
    # empty fleet
    build(empty=True)
    page.click('[data-testid="dashboard-refresh"]')
    page.wait_for_timeout(500)
    assert_fleet(page, f"{label} empty fleet", "")
    shot("7-empty-fleet")
    # layout sanity at this width: no horizontal overflow of the page
    sw = page.evaluate("document.documentElement.scrollWidth")
    check(f"{label}: no horizontal page overflow at width {width} (scrollWidth {sw})", sw <= width + 1, sw)
    check(f"{label}: no request left the service's host", hosts <= {U.netloc}, hosts)
    browser.close()


with sync_playwright() as pw:
    run(pw, 1366, 900, "desktop")
    run(pw, 375, 812, "narrow")
print(f"\nSUMMARY: {len(FAILS)} FAIL")
sys.exit(1 if FAILS else 0)
