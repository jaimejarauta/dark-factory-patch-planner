"""Browser check of the dashboard against a running stage-3 service, with screenshots.

Needs Playwright (not part of the service). Seed the service first with tests/demo_data.py:

    python3.12 -m tests.demo_data http://127.0.0.1:8080
    python -m tests.dashboard_check http://127.0.0.1:8080 <screenshot folder>

Set CHROMIUM=<path to a chromium binary> if Playwright's own browser is not installed.

It checks every data-testid and state the stage 2 spec names: nothing of the fleet before a
successful open, the error for an unknown and for a non-ops token, the summary and the first
50 exposures in order (with `via` when another package brings one in), the ecosystem filter, refresh keeping token and filter, the empty and
loading states, narrow widths, and that the page loads nothing from another host.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

OPS = "demo-ops-token"
TEAM = "demo-team-payments"


def api(base, path):
    req = urllib.request.Request(base + path, headers={"Authorization": "Bearer " + OPS})
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read())


def visible_testids(page, prefix):
    return page.eval_on_selector_all(
        f'[data-testid^="{prefix}"]',
        "els => els.filter(e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length))"
        ".map(e => e.getAttribute('data-testid'))")


def check_rows(page, want):
    rows = page.eval_on_selector_all(
        '[data-testid="exposures"] > *', "els => els.map(e => e.getAttribute('data-testid'))")
    assert rows == [f"exposure-{e['deployment_id']}/{e['advisory_id']}" for e in want], rows
    for e in want:
        rid = f"exposure-{e['deployment_id']}/{e['advisory_id']}"
        state = "exploited" if e["exploited"] else "overdue" if e["overdue"] else "open"
        got = {k: page.get_by_test_id(f"{rid}-{k}").inner_text().strip()
               for k in ("package", "version", "due", "state")}
        assert got == {"package": f"{e['ecosystem']} {e['package']}", "version": e["version"],
                       "due": str(e["fix_by"]), "state": state}, (rid, got)
        # Stage 3 `via`, under the package name; nothing when the package is top-level alone.
        via = e.get("via")
        if via is None or via == [e["package"]]:
            want_via = None
        elif via == []:
            want_via = "not reached from a top-level package"
        else:
            want_via = "via " + ", ".join(via)
        shown = page.get_by_test_id(f"{rid}-via")
        got_via = shown.inner_text().strip() if shown.count() else None
        assert got_via == want_via, (rid, got_via, want_via)
        # Stage 4 accepted risk, under the state; nothing when accepted_until is null.
        until = e.get("accepted_until")
        want_acc = None if until is None else f"accepted until day {until}"
        shown = page.get_by_test_id(f"{rid}-accepted")
        got_acc = shown.inner_text().strip() if shown.count() else None
        assert got_acc == want_acc, (rid, got_acc, want_acc)


def main(argv):
    base = argv[0].rstrip("/")
    shots = argv[1] if len(argv) > 1 else "dashboard-shots"
    os.makedirs(shots, exist_ok=True)
    host = urlparse(base).netloc
    summary = api(base, "/summary")
    every = api(base, "/exposures?limit=50")["exposures"]

    with sync_playwright() as pw:
        # CHROMIUM may name a browser binary when the installed Playwright build has none.
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
        for width, height, tag in ((1280, 860, "desktop"), (390, 844, "narrow")):
            page = browser.new_page(viewport={"width": width, "height": height})
            foreign = []
            page.on("request", lambda r: foreign.append(r.url) if urlparse(r.url).netloc != host else None)
            page.goto(base + "/dashboard")

            # Before open: nothing of the fleet is visible.
            assert visible_testids(page, "summary-") == [], "summary visible before open"
            assert visible_testids(page, "exposure-") == [], "exposures visible before open"
            assert not page.get_by_test_id("dashboard-error").is_visible()
            page.screenshot(path=f"{shots}/{tag}-1-before-open.png", full_page=True)

            # Unknown token, then a team token: error, no fleet.
            for token, name in (("not-a-token", "unknown"), (TEAM, "team")):
                page.get_by_test_id("dashboard-token").fill(token)
                page.get_by_test_id("dashboard-open").click()
                page.wait_for_selector('body[aria-busy="false"]')
                page.get_by_test_id("dashboard-error").wait_for(state="visible")
                assert page.get_by_test_id("dashboard-error").inner_text().strip()
                assert visible_testids(page, "summary-") == [] and visible_testids(page, "exposure-") == []
            page.screenshot(path=f"{shots}/{tag}-2-wrong-token.png", full_page=True)

            # Loading state: photographed while the summary request is held.
            loading_shot = f"{shots}/{tag}-3-loading.png"

            def hold(route):
                assert page.locator("#loading").is_visible(), "no loading indicator"
                page.screenshot(path=loading_shot, full_page=True)
                route.continue_()
            page.route("**/summary", hold)
            page.get_by_test_id("dashboard-token").fill(OPS)
            page.get_by_test_id("dashboard-open").click()

            # Normal: summary and the first 50 exposures, in order.
            page.get_by_test_id("summary-day").wait_for(state="visible")
            page.unroute("**/summary")
            assert not page.get_by_test_id("dashboard-error").is_visible()
            for key, tid in (("day", "summary-day"), ("open_exposures", "summary-open-exposures"),
                             ("overdue", "summary-overdue"), ("exploited_open", "summary-exploited-open"),
                             ("risk", "summary-risk")):
                assert page.get_by_test_id(tid).inner_text().strip() == str(summary[key]), tid
            check_rows(page, every)
            page.screenshot(path=f"{shots}/{tag}-4-fleet.png", full_page=True)

            # Filter, then refresh keeps token and filter.
            page.get_by_test_id("exposures-ecosystem").select_option("heron")
            heron = api(base, "/exposures?limit=50&ecosystem=heron")["exposures"]
            page.wait_for_function(
                "n => document.querySelectorAll('[data-testid=\"exposures\"] > *').length === n",
                arg=len(heron))
            check_rows(page, heron)
            page.get_by_test_id("dashboard-refresh").click()
            page.wait_for_timeout(300)
            assert page.get_by_test_id("exposures-ecosystem").input_value() == "heron"
            assert page.get_by_test_id("dashboard-token").input_value() == OPS
            check_rows(page, heron)
            page.screenshot(path=f"{shots}/{tag}-5-filter-heron.png", full_page=True)

            # No matching exposures (the answer is replaced by an empty list).
            page.route("**/exposures?*ecosystem=wren*", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"exposures": [], "has_more": False})))
            page.get_by_test_id("exposures-ecosystem").select_option("wren")
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid=\"exposures\"] > *').length === 0")
            assert visible_testids(page, "summary-")  # the summary stays
            page.screenshot(path=f"{shots}/{tag}-6-no-matching.png", full_page=True)

            # `via` cases the demo fleet does not have (the answer is replaced): a package no
            # top-level package reaches (a requirement cycle), two top-level packages, and an
            # answer without `via` (a stage-2 record). Stage 4: two rows accepted until a day.
            fake = [dict(deployment_id="d1", advisory_id=f"A{i}", ecosystem="plain", package=p,
                         version="1.0.0", fix_by=30, exploited=False, overdue=False, **extra)
                    for i, (p, extra) in enumerate((("libz", {"via": [], "accepted_until": 40}),
                                                    ("libz", {"via": ["api", "worker"],
                                                              "accepted_until": None}),
                                                    ("libz", {"accepted_until": 7})))]
            page.route("**/exposures?*ecosystem=plain*", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"exposures": fake, "has_more": False})))
            page.get_by_test_id("exposures-ecosystem").select_option("plain")
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid=\"exposures\"] > *').length === 3")
            check_rows(page, fake)
            page.screenshot(path=f"{shots}/{tag}-6b-via-cases.png", full_page=True)

            # A failed filter change takes the stale rows away; the select keeps its choice.
            page.route("**/exposures?*ecosystem=crane*", lambda route: route.fulfill(
                status=500, content_type="application/json",
                body=json.dumps({"error": {"code": "internal", "message": "boom"}})))
            page.get_by_test_id("exposures-ecosystem").select_option("crane")
            page.wait_for_selector('body[aria-busy="false"]')
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid=\"exposures\"] > *').length === 0")
            assert visible_testids(page, "exposure-") == []
            assert page.locator("#problem").is_visible()
            page.screenshot(path=f"{shots}/{tag}-7-filter-failed.png", full_page=True)

            # A 200 that is not JSON is reported as an unreadable answer, not as unreachable.
            page.route("**/summary", lambda route: route.fulfill(
                status=200, content_type="text/html", body="<html>proxy page</html>"))
            page.get_by_test_id("exposures-ecosystem").select_option("")
            page.get_by_test_id("dashboard-refresh").click()
            page.wait_for_selector('body[aria-busy="false"]')
            assert "cannot read" in page.locator("#problem").inner_text()
            page.unroute("**/summary")

            # A token with characters a header cannot carry (above U+00FF, here a smart quote,
            # which makes fetch throw) is not the ops token.
            page.get_by_test_id("dashboard-token").fill("demo\u2019ops-token")
            page.get_by_test_id("dashboard-open").click()
            page.get_by_test_id("dashboard-error").wait_for(state="visible")
            assert visible_testids(page, "summary-") == [] and visible_testids(page, "exposure-") == []

            # Open again, then a wrong token after a good one hides the fleet again.
            page.get_by_test_id("dashboard-token").fill(OPS)
            page.get_by_test_id("dashboard-open").click()
            page.get_by_test_id("summary-day").wait_for(state="visible")
            page.get_by_test_id("dashboard-token").fill("not-a-token")
            page.get_by_test_id("dashboard-refresh").click()
            page.get_by_test_id("dashboard-error").wait_for(state="visible")
            assert visible_testids(page, "summary-") == [] and visible_testids(page, "exposure-") == []

            assert foreign == [], foreign
            page.close()
            print(f"{tag}: all checks passed")
        browser.close()
    print(f"screenshots in {shots}")


if __name__ == "__main__":
    main(sys.argv[1:])
