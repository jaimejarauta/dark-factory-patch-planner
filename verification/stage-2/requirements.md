# Stage 2 requirement map (Verifier)

Written from the stage-2 spec text, read line by line. Each requirement names the check that covers it.
`checks.py` = `verification/stage-2/checks.py` (sections in brackets), `dash.py` = the browser checks,
`durability.py` = restart and SIGKILL storms, `run-stage.sh` = the clean-container run (2 vCPU / 3 GiB, `-e PORT`,
offline start). Stage-1 requirements are carried over by the stage-1 sections, which run unchanged against the
stage-2 service (see `../stage-1/requirements.md` for their map).

## Ecosystems

| Requirement (spec line) | Check |
|---|---|
| Four ecosystems; a package is ecosystem + name; `libz` in two ecosystems is two packages | [ecosystems] libz 1.0.0 released in all four; scan of libz in three ecosystems is three packages; [order2] per ecosystem |
| `ecosystem` optional on release, advisory, scan entry; absent = plain | [ecosystems] explicit plain then absent -> already_released; every stage-1 section sends no ecosystem |
| Any other value -> 422 | [ecosystems] null, "", PLAIN, npm, 1, list, " plain", "plain ", true, object on release, advisory, scan entry, yank |
| Every record names its ecosystem beside the package | oracle compares full records: release, advisory, deployment packages, exposures, plan upgrades, yank |
| Deployment packages in ecosystem then name order | [ecosystems] explicit order check; every deployment record compare |
| `GET /exposures?ecosystem=`; other values -> 422 | [ecosystems] each ecosystem paged with limit 1 vs oracle, team view filtered; "", PLAIN, npm, "plain " -> 422; [concentrated] filter under load |

## Versions

| Requirement | Check |
|---|---|
| Per-ecosystem grammar; invalid text -> 422 at release, range, scan | [ecosystems] VALID / INVALID lists per ecosystem (vers.py oracle agrees on every one); invalid bound in advisory; invalid text in scan |
| Longer than 64 characters -> 422; exactly 64 accepted | [ecosystems] 64 accepted for crane and wren, 65+ refused for crane, wren, heron (release and range) |
| A range's bounds are in its advisory's ecosystem | [ecosystems] heron-grammar bound on a plain advisory -> 422; heron/crane/wren advisories open the right exposures |
| Same version = neither older; rules about a released version mean the same version | [ecosystems] SAME pairs -> already_released; scan with another text of a released version accepted; yank by another text; [ecosystems] heron same-version bounds (introduced == fixed by order) -> 422 |
| Records keep text as written (release, ranges, scan, exposure version, upgrade) | [ecosystems] scan with other texts, record keeps them; exposure `version` = scan text; [yanks] answer names release text; plan upgrades must name release as released (plan_errors) |
| plain order | stage-1 [order] |
| wren order: core, no pre-release newer, identifiers left to right, numeric newer than alphanumeric (the twist), longer pre-release newer, build ignored | [order2] wren ordered list of 16, deployments on every version, 6 cuts; vers.py selftest |
| heron order: epoch, release zero-padded, dev < a < b < rc < none < post, same-kind by number | [order2] heron list of 15 including epoch; SAME pairs |
| crane order: epoch, upstream, revision; runs; ~ < end < letters < . < +; digits as numbers with leading zeros | [order2] crane list of 17; SAME pairs (1.02, 1.2-0, 0:1.2) |

## Plans

| Requirement | Check |
|---|---|
| Non-plain upgrades of a package to the same version share one slot; plain one each | plan_errors counts slots (Model.slots_used); [slots] 8 slot levels on a mixed fleet |
| Rule 3 in slots; one upgrade per deployment and package | plan_errors on every plan in every section, mini, quarter, concentrated |
| Rule 4 in slots | plan_errors rule-4 search (any eligible, unfrozen, closable pair left while slots remain) |
| Upgrade names the release as released | plan_errors text check |

## Yanks

| Requirement | Check |
|---|---|
| POST /yanks feed only; 200 with release text | [yanks] ops/scanner/team -> 403, none -> 401; 2.0.0 yanks 2.0, answer says 2.0 |
| unknown_release, already_yanked (also by another text) | [yanks] |
| Idempotency-Key required; repeat returns first; reuse -> 409 | [yanks]; durability storms replay yanks after restart |
| stale_time; order stale before state | [yanks] stale beats unknown_release |
| Body validation, extra fields, hostile bodies | [yanks], [s2input] empty, syntax, array, null, 100k-deep nesting, NaN, {} |
| Plans never upgrade to a yanked release; scans may report one | [yanks] scan of yanked accepted; plan_errors yank check in every plan; quarter yanks ~3% of releases; concentrated yanks 30 per package; durability plan after restart |

## Freezes

| Requirement | Check |
|---|---|
| POST /freezes team (own) or ops; 201 echo | [freezes] team own, ops; feed/scanner -> 403; none -> 401 |
| from >= day, until >= from; types; extra fields | [freezes] 12 invalid bodies -> 422 |
| unknown deployment, other team's -> 404 | [freezes] |
| Idempotency-Key; stale_time | [freezes]; durability replay after restart |
| Frozen on every day from..until of each freeze; no upgrade whatever the windows | [freezes] plans day 6..14 around 4 freezes; plan_errors freeze check everywhere; quarter ~70 freezes; durability plan after restart |

## Upgrade from stage 1

| Requirement | Check |
|---|---|
| Import accepts a stage-1 export; packages plain; quarter continues | [import_s1] export from the frozen stage-1 image (4a3a16d), import, full state vs oracle, then new heron package, freeze, plan |
| Responses completed before export repeated exactly | [import_s1] 17 logged requests (successes and refusals, incl. a plan) replayed: status and JSON equal (FAIL) and byte-equal (WARN) |
| Highest day and rotated tokens carried | [import_s1] old team token 401, day 7 stale, day 7 still planned |
| Import of other documents -> 422, changes nothing | [import_s1] {}, foreign doc, truncated export |
| Full-volume export/import within limits | [quarter] export < 1 s, import < 10 s, state equal after |

## Dashboard

| Requirement | Check |
|---|---|
| GET /dashboard, no token, served by the service, nothing from other hosts | [s2input] 200 HTML without and with junk token; no external src/href/url/@import; dash.py records every request host |
| testids present; select with 5 option values | dash.py |
| Nothing summary-*/exposure-* visible before a successful open | dash.py before open, after wrong/team/feed/empty token |
| dashboard-error visible with message for non-ops token, fleet hidden; hidden otherwise | dash.py 4 bad tokens, wrong token after a good open |
| summary-* = GET /summary fields as plain decimal integers | dash.py exact text compare after open, filter, refresh, empty fleet |
| exposures = first 50 of GET /exposures in the chosen ecosystem, in order; package "eco name", version, due, state precedence | dash.py, 30 deployments x 8 advisories (>50 rows), every row's 4 fields, each ecosystem |
| refresh keeps token and filter, re-reads | dash.py state changed through the API, then refresh |
| Desktop and narrow | dash.py at 1366x900 and 375x812, screenshots per state; no horizontal overflow |

## A starting policy

| Requirement | Check |
|---|---|
| §14 with ecosystems, slots, freezes, yanks; oldest version that keeps slots; walk to the end | Model.baseline_plan (my reading); plans of the baseline pass my own rule checks offline (4 slot levels, 45 days); loss compared in mini and quarter (INFO) |

## Limits carried over (§2)

| Requirement | Check |
|---|---|
| 1 s per request at full volume, 50 in flight | [quarter] 300 deps x 30 pkgs over 100 packages in 4 ecosystems, 3,000 releases, 600 advisories, 180 days; [concentrated] 3,000 releases and 600 x 10-range advisories in one heron / crane / plain package and three wren packages, 49 reads in flight during each plan |
| Restart and SIGKILL keep every sent response true | durability.py storms with releases in 4 ecosystems, advisories, scans, yanks, freezes; replay all, fresh-key yank -> already_yanked, plan respects freezes and yanks |
| `-e PORT`, start within 60 s, offline | run-stage.sh |
