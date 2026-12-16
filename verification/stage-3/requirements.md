# Stage 3 requirement map (Verifier)

Written from the stage-3 spec text, read line by line. `checks.py` sections in brackets; stage-1 and stage-2 requirements
are carried over by their sections, which run unchanged against the stage-3 service (maps in `../stage-1/`, `../stage-2/`).
Oracle: `Model` in checks.py (requirements, via, rule 3 third sentence, rule 4 by set search, as_of by model copies).

## Requirements

| Requirement | Check |
|---|---|
| Release may carry `requires`, up to 10, each a package of the same ecosystem and a range | [requires] 10 accepted, 11 refused; heron and crane bounds in their grammar; [via] wren/crane graphs |
| Without `requires` requires nothing; the record always shows `requires`, `[]` when none | [requires] record compare on every release in every section (World.release) |
| Ranges as in §3 in the ecosystem's order (introduced older than fixed) | [requires] equal bounds (same text and other text of the same version), reversed, wrong grammar, too long, numbers |
| Names a package other than its own, at most once | [requires] itself, twice |
| The named package need not have a release | [requires] heron app requiring unreleased packages |
| Malformed: wrong types, missing/extra fields in item and range, null | [requires] 21 bad shapes -> 422; check order: token before body, body before stale_time |
| Retries with requires | [requires] repeat returns the same bytes; other requires with the same key -> idempotency_key_reuse |
| Same version, other text, other requires | [requires] -> already_released |

## Top-level packages and via

| Requirement | Check |
|---|---|
| A package requires another when the release of the version the deployment runs lists it | [via] run version written with other text (`1.0.0+b`) still uses that release's requires |
| Top-level: no other run package requires it | [via] |
| via: top-level packages reaching the package by requirements between run packages, itself when top-level, names in order, no repeats, `[]` when none | [via] shared dep (api, worker, mid diamond), requirement that does not hold still an edge, required package not run, cycle with nothing on top -> [], package above a cycle, same name in two ecosystems, rescans; every exposure compare in every section carries via |
| via in team views and paging | [via] team view; [asof_world] paged by 3 |

## Plans

| Requirement | Check |
|---|---|
| Rule 3: after a deployment's upgrades are carried out together, every requirement of an upgraded package holds, and every requirement on an upgraded package | plan_errors `req_violations` on every plan of every section |
| Rule 4: fewer than `slots` slots only when no set of one deployment's upgrades, allowed together by rule 3, would close an open exposure | plan_errors `further_set`: exhaustive (fewest first) on small fleets [rules34] 40 random worlds x 14 days, slot levels 0-1000; singles, related pairs and requirement repair on large ones (a found set is always a true counterexample) |
| Spec example (api, worker, libz) with 3 and 2 slots | [rules34] |
| Upgrades of one deployment carried out at the same time | oracle carries out per deployment in one scan |
| Deep forced joint sets (rule 4 and time) | [traps] chains of 6 to 28 packages, two choices per level, a single usable leaf (others yanked or requiring an unreleased version), plus a package requiring the top: the only closing set moves k+1 packages; with k slots nothing closes, with k+1 the exposure must close on every deployment; every plan < 1 s |
| Adversarial graphs, timing | [graphs] lockstep chains of 30 packages x 100 releases (heron, plain), a 30-package cycle (wren), 10 x 300 (crane), each release requiring up to 10 others; 600 advisories x 10 ranges; 300 deployments; plans at slots 1000/40/1/300 with 49 reads in flight (incl. as_of); rules and via checked, every request < 1 s |

## Reading the past

| Requirement | Check |
|---|---|
| `as_of` on /exposures, /summary, /deployments/{id}: integer 0..highest accepted day; else 422 | [asof] -1, highest+1, 1.0, 1e1, empty, abc, " 1", 0x1, true, 20 digits on all three |
| checked after limit and after | [asof] invalid limit with valid as_of; invalid after with invalid as_of (both 422) |
| Fleet at the end of that day: exposures open then with version and via then, exploited by exploited_day <= as_of, overdue by as_of > fix_by | [asof] exploit on day 6 read at 5/6/10, overdue at 11, idle days; [asof_world] replay oracle: model copies at the end of every day, all three reads every day, ops and team views, 6 worlds x 24 days; [quarter] sampled days at full volume |
| Summary day = as_of, counts and risk with weights on that day (criticality then) | same, plus change of criticality on day 3 read before/after |
| Other query parameters apply | [asof_world] paging by 3; [quarter] ecosystem and deployment_id filters with as_of |
| Deployment as_of: criticality and windows then, latest scan up to that day, last_scan_day null when none | [asof] day 0 before any scan, team reads own as_of=3 |
| Auth unchanged with as_of | [asof] team summary 403, unknown/other team's deployment 404, no token 401 |
| History survives restart and own export/import | durability.py: as_of answers for days 0..4 identical after graceful restart and SIGKILL; [asof] own export/import keeps every as_of answer for days 0..20 |
| Timing | [quarter] 150 as_of reads with 50 in flight < 1 s; [graphs] as_of reads during plans |

## Upgrade from stage 2

| Requirement | Check |
|---|---|
| Import accepts a stage-2 export; releases require nothing; ecosystems kept; quarter continues | [import_s2] export from the frozen 731556a image with heron, crane and plain packages, yanks, freezes, exploited advisory, a plan; state vs oracle (via = the package itself) |
| Responses completed before the export repeated exactly | [import_s2] 17 logged requests, JSON-equal (FAIL) and byte-equal (WARN) |
| After such an import, as_of below the document's highest day -> 422; at it -> the imported state | [import_s2] as_of 0 and highest-1 on all three reads; as_of = highest equals oracle; later days after new requests |
| Stage-1 export still accepted (stage-2 requirement carried) | [import_s1] |

## A starting policy

| Requirement | Check |
|---|---|
| §14 with rule 3 per upgrade, oldest allowed closing version, repeated walks, fewest-upgrade set fallback | Model.baseline_plan; its plans pass my own rule checks (180 plans offline); loss compared as INFO |

## Carried over

Dashboard still passing (dash.py, desktop and narrow), §2 limits, restart, PORT, offline start (run-stage.sh), stage-1/ and stage-2/ unchanged (`git diff --stat`).
