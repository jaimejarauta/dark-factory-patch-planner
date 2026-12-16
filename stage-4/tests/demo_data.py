"""Fill a running stage-4 service with a small demo fleet, so the dashboard has something to
show: packages in all four ecosystems, open, overdue and exploited exposures, packages
brought in by others (the exposure's `via`, shown under the package name) and an accepted
risk (shown as "accepted until day 40" under the state).

    python3.12 -m tests.demo_data [base_url]      (default http://127.0.0.1:8080)

It resets the service. Then open <base_url>/dashboard and paste the ops token it prints.
Standard library only.
"""
from __future__ import annotations

import json
import sys
import urllib.request

OPS, FEED, SCANNER = "demo-ops-token", "demo-feed-token", "demo-scanner-token"
_key = 0


def call(base, method, path, body=None, token=None):
    global _key
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if method == "POST" and not path.startswith("/_test/"):
        _key += 1
        req.add_header("Idempotency-Key", f"demo-{_key}")
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            raw = res.read()
            return res.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as err:
        raw = err.read()
        return err.code, (json.loads(raw) if raw else None)


def seed(base):
    teams = [{"team_id": "payments", "token": "demo-team-payments"},
             {"team_id": "search", "token": "demo-team-search"}]
    deployments = [
        {"deployment_id": "pay-api", "team_id": "payments", "criticality": 5, "windows": [1, 4]},
        {"deployment_id": "pay-worker", "team_id": "payments", "criticality": 3, "windows": [2]},
        {"deployment_id": "search-api", "team_id": "search", "criticality": 4, "windows": [0, 3, 5]},
        {"deployment_id": "search-index", "team_id": "search", "criticality": 2, "windows": [6]},
    ]
    status, _ = call(base, "POST", "/_test/reset", {
        "teams": teams, "deployments": deployments,
        "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS})
    assert status == 204, status

    releases = [
        ("plain", "libz", ["1.2.11", "1.2.13", "1.3.0"]),
        ("wren", "http-kit", ["2.3.0", "2.4.0-rc.1", "2.4.0", "2.4.1"]),
        ("heron", "yamlparse", ["5.3", "5.4.1", "6.0", "6.0.1"]),
        ("crane", "openssl", ["1.1.1n-0", "1.1.1w-0", "3.0.2-0ubuntu1", "3.0.13-0ubuntu1"]),
        ("heron", "requests", ["2.25.1", "2.31.0"]),
        ("crane", "curl", ["7.81.0-1"]),
    ]
    # Stage 3 requirements: (ecosystem, package, version) -> [(package, introduced, fixed)].
    requires = {
        ("heron", "requests", "2.25.1"): [("yamlparse", "5.0", None)],
        ("heron", "requests", "2.31.0"): [("yamlparse", "5.4", None)],
        ("crane", "curl", "7.81.0-1"): [("openssl", "1.1.1a", None)],
    }
    for eco, pkg, versions in releases:
        for v in versions:
            body = {"ecosystem": eco, "package": pkg, "version": v, "day": 0}
            reqs = requires.get((eco, pkg, v))
            if reqs:
                body["requires"] = [{"package": q, "range": {"introduced": lo, "fixed": hi}}
                                    for q, lo, hi in reqs]
            status, _ = call(base, "POST", "/releases", body, FEED)
            assert status == 201, (eco, pkg, v, status)

    scans = {
        "pay-api": [("plain", "libz", "1.2.11"), ("crane", "openssl", "1.1.1n-0"),
                    ("heron", "requests", "2.25.1"), ("crane", "curl", "7.81.0-1")],
        "pay-worker": [("wren", "http-kit", "2.3.0"), ("heron", "yamlparse", "5.3"),
                       ("crane", "openssl", "1.1.1n-0")],
        "search-api": [("wren", "http-kit", "2.3.0"), ("heron", "yamlparse", "5.4.1"),
                       ("plain", "libz", "1.2.13")],
        "search-index": [("heron", "yamlparse", "5.3"), ("heron", "requests", "2.25.1")],
    }
    for dep, pkgs in scans.items():
        status, _ = call(base, "POST", f"/deployments/{dep}/scans", {
            "day": 1, "packages": [{"ecosystem": e, "package": p, "version": v} for e, p, v in pkgs]},
            SCANNER)
        assert status == 200, (dep, status)

    advisories = [
        ("ADV-2026-0101", "plain", "libz", [(None, "1.2.13")], 72, 300),
        ("ADV-2026-0102", "crane", "openssl", [("1.1.1a", "1.1.1w")], 95, 800),
        ("ADV-2026-0103", "wren", "http-kit", [("2.0.0", "2.4.0")], 64, 150),
        ("ADV-2026-0104", "heron", "yamlparse", [(None, "5.4")], 91, 600),
        ("ADV-2026-0105", "heron", "yamlparse", [("5.4", "6.0")], 45, 90),
        ("ADV-2026-0106", "heron", "requests", [(None, "2.31")], 33, 40),
    ]
    for aid, eco, pkg, ranges, sev, lik in advisories:
        status, _ = call(base, "POST", "/advisories", {
            "advisory_id": aid, "ecosystem": eco, "package": pkg,
            "ranges": [{"introduced": i, "fixed": f} for i, f in ranges],
            "severity": sev, "likelihood": lik, "day": 2}, FEED)
        assert status == 201, (aid, status)
    status, _ = call(base, "POST", "/advisories/ADV-2026-0102/exploited", {"day": 5}, FEED)
    assert status == 200, status
    # Day 12: the severity-90+ exposures opened on day 2 are now overdue (fix-by day 9).
    status, _ = call(base, "POST", "/freezes",
                     {"deployment_id": "search-index", "from": 12, "until": 14, "day": 12}, OPS)
    assert status == 201, status
    # Stage 4: ops accepts the risk of the first overdue exposure until day 40, so the
    # dashboard shows "accepted until day 40" on it (and it is no longer overdue).
    status, page = call(base, "GET", "/exposures?limit=500", token=OPS)
    assert status == 200, status
    first = next(e for e in page["exposures"] if e["overdue"])
    status, _ = call(base, "POST", "/acceptances",
                     {"deployment_id": first["deployment_id"],
                      "advisory_id": first["advisory_id"], "until": 40, "day": 12}, OPS)
    assert status == 201, status
    return OPS


def main(argv):
    base = (argv[0] if argv else "http://127.0.0.1:8080").rstrip("/")
    token = seed(base)
    status, summary = call(base, "GET", "/summary", token=token)
    print(f"Demo fleet loaded: {summary['summary'] if 'summary' in (summary or {}) else summary}")
    print(f"Open {base}/dashboard and paste the ops token: {token}")


if __name__ == "__main__":
    main(sys.argv[1:])
