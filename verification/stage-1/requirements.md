# Stage 1: each requirement and the check that covers it

Written from the stage-1 spec text only. Sections refer to `checks.py`; `dur` = `durability.py`; `run` = `run-stage.sh`.

| Spec | Requirement | Check |
|---|---|---|
| §1 r1 | What runs = latest scan; nothing else changes it | `plans` (a plan changes nothing a deployment runs), `exposures`/`values` deployment record = oracle after every scan |
| §1 r2 | Exposed exactly while running a version inside a range | `exposures` hand-computed set, oracle comparison after every step, `mini`/`quarter` oracle compare |
| §1 r3 | Plan: windows include day, packages run, released newer version, ≤ slots, ≤ 1 per deployment/package | oracle `plan_errors` on every plan in `plans`, `values`, `parallel`, `mini`, `quarter` (180 daily plans at full volume) |
| §1 r4 | Fewer than slots only if no further allowed upgrade would close an open exposure | `plan_errors` rule-4 search on every plan |
| §1 r5 | fix-by set at open, never changes | `exposures` (in-range upgrade keeps opened/fix_by; change criticality keeps fix_by), oracle compare |
| §1 | Day arithmetic exact | huge day 10**15 reported exactly (`days`) |
| §2 | Dockerfile + RUN.md build/start w/o manual setup | `run` (git archive of the revision, `docker build --no-cache`) |
| §2 | Started with -e PORT and port mapping | `run` PORT=8080 and PORT=9000 |
| §2 | No outbound network at run time | `run` `--network none` start; final harness run `--mode isolated` |
| §2 | 2 vCPU / 3 GiB | `run` `--cpus 2 --memory 3g`, OOM flag reported |
| §2 | Healthy within 60 s | `run` wait_health timing |
| §2 | 50 in flight | `parallel` (50-way races, 1000-request mixed storm), `quarter` (200 reads at 50 in flight) |
| §2 | Data volume max | `quarter` (20 teams, 300 deps × 30 pkgs, 100 pkgs, 3000 releases, 600 advisories, 180 days) |
| §2 | 1 s per request, 10 s reset/import | every request timed (`no request over its time limit`), `quarter` export/import/reset at full volume |
| §2 | State survives restart incl. no-shutdown; every sent response stays true | `dur` graceful restart and SIGKILL mid-storm: replay of every acknowledged answer, presence of acknowledged writes, highest day |
| §3 | day from request; stale if lower than highest accepted, changes nothing | `days`, `order`, `idem` |
| §3 | Highest day rises only with 200/201 | `days` (409/422/404/403/401/missing-key at higher days do not raise it) |
| §3 | windows: d mod 7 | `plans` windows checks, `plan_errors` |
| §3 | Version grammar, ≤ 9 digits, no leading zero, numeric compare | `values` VERS_BAD (incl. unicode digits, `_`, `+`, whitespace, trailing newline), `exposures` 1.10.0 > 1.2.0 |
| §3 | Ranges semantics, introduced < fixed | `values` (== and > refused), `exposures` multi-range, null bounds |
| §3 | Package name / id patterns (trailing newline etc.) | `values` NAMES_BAD, IDS_BAD, `exposures` after with bad id |
| §3 | Ordering char by char | `exposures` D1 < d1 < d10 < d2, `values` package order `0`,`9lib`,`a-`,`a…` |
| §4 | /health 200 | `health`, `auth` (with and without tokens) |
| §4 | Error shape + statuses | `expect()` checks `{"error":{"code","message"}}` on every refusal |
| §4 | Malformed/missing/wrong type/out of range → 422 | `values`, `reset`, `malformed` (every body endpoint × 16 payloads incl. deep nesting) |
| §4 | Unknown field anywhere → 422 | `values`/`reset`/`tokens` extra field at top and nested (range, package item, team, deployment) |
| §4 | Unknown path id → 404 | `auth`, `order` |
| §4 | Check order token → permission → path ids → body → key → stale → state | `order` |
| §4 | reset replaces state, 204; invalid → 422, changes nothing | `reset` |
| §4 | reset body rules (unique ids/tokens, crit 1–5, windows) | `reset` invalid matrix |
| §4 | After reset day 0, no releases/advisories/scans/plans | `reset` summary zero, day 0 accepted |
| §5 | Bearer token; 401 missing/unknown; 403 not allowed | `auth` full role × endpoint matrix |
| §5 | Another team's deployment 404 for a team | `auth`, `order`, `exposures` filter |
| §5 | /tokens: exactly one of role/team_id, 404 unknown team, 409 token_taken (held or has held), old token unknown, answer without token | `tokens` |
| §6 | Release 201 body; duplicate 409 already_released | `values`, `parallel` 50-way race |
| §7 | Advisory 201 body (published_day, exploited_day null), 1–10 ranges, severity/likelihood ranges, unreleased package ok, 409 already_exists | `values`, `exposures` |
| §7 | exploited 200, already_exploited; GET advisory ops | `values`, `parallel`, `auth` |
| §8 | Scan replaces, empty list, dup package 422, unknown_release 409, record shape, package order, last_scan_day null then day | `values`, `exposures`, `auth` |
| §8 | Change: day + at least one, values as §4, record/weights/plans use new values; fix-by unchanged | `values`, `exposures` (risk uses new criticality), `plans` (new windows) |
| §9 | Exposure opens by scan or publication, closes, reopen = new | `exposures` |
| §9 | Exposure fields; fix_by thresholds; exploited; overdue = day > fix_by | `exposures` (100/90/89/70/69/40/39/0; day == fix_by not overdue) |
| §9 | GET /exposures order, team scope, filters, limit 1–500 default 100, after, 404/422 | `exposures`, `auth` |
| §10 | Plan 201 shape, slots 0–1000, already_planned, plan changes nothing, upgrade closes when outside ranges | `plans`, `values`, `parallel` |
| §11 | weight formula, summary fields as of highest day | oracle summary compare everywhere, `exposures` day 9 vs 10 overdue ×5 and exploited ×10 |
| §11 | loss | `mini`/`quarter` report service loss vs §14 policy (INFO; scored by Evaluator) |
| §12 | Idempotency-Key required on 7 endpoints, 1–200 chars | `idem` (missing, empty, 201, 200) |
| §12 | Repeat → first response, no second effect; refusals too; different body/path → 409 reuse; per caller; kept across token change; before stale | `idem`, `parallel` (50 concurrent repeats) |
| §12 | Repeat recognised after restart | `dur` replays every acknowledged answer after SIGKILL |
| §13 | export/import round trip, all listed state, behaves as exporter, foreign doc 422 and unchanged | `transfer`, `quarter` (import at full volume) |
| §14 | Starting policy (reference only) | oracle `baseline_plan` used for the loss comparison |
| LESSONS | Unlisted methods answer 4xx, never 5xx | `malformed` PUT/DELETE/PATCH/OPTIONS/TRACE/FOO on every path |
