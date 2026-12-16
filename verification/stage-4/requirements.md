# Stage 4 requirement map (verifier, item S4-03)

Every line of `spec/stage-4.md` mapped to the check that covers it. Sections are in `checks.py`
(`python3 -I checks.py BASE [sections] [--heavy]`), plus `durability.py`, `dash.py` and `run-stage.sh`.
Stage 1 to 3 requirements keep their stage-3 sections, which all run again against the stage-4 service.
The stage-3 sections now use the stage-4 oracle, so every exposure they compare carries `accepted_until`.

## The oracle

`Model` keeps a log of every accepted state change as (day, acceptance sequence, request). `Model.replay(upto, known)`
builds a fresh model from that log:
- It keeps only the requests accepted before the first accepted request with `day > known`.
- It sorts them by (day, acceptance order) and applies them up to day `upto`.
- Flags apply as attributes whatever their request day (exploited_day = since). This gives "each day as it is known now".

A late scan makes the model rebuild itself by replay. History checks (`verify_history`, `check_asof_samples`, `verify_known`)
compare the service against replays rather than snapshots.

Self-tests:
- Replay against end-of-day snapshots: 60 random worlds × 12 days with amendments, withdrawals, acceptances and changes, 0 mismatches.
- A full replay equals the incremental model on full-size worlds.
- With `COMPAT3=1`, the stage-4 oracle passes every stage-3 section against the accepted stage-3 image fa8e83a: 7,766 PASS, 0 FAIL.

| Spec line | Requirement | Check |
|---|---|---|
| Amendments 1 | POST /advisories/{id}/amendments, feed only, → 200 {advisory} | `amend`: 401/403 for no token, unknown token, ops, scanner and team; 404 for an unknown id (also with a bad body: path before body); 200 body equals the oracle record |
| Amendments 2 | day plus at least one of ranges/severity, each as §7 | `amend`: 25 bodies → 422 (neither field, empty, no day, severity 101/-1/50.0/"50"/true/null, zero or 11 ranges, wrong-ecosystem text, reversed or empty range, missing fixed, extra range field, ranges null/string, likelihood/package/unknown field, day -1/"3"/float, array body); truncated JSON; missing Idempotency-Key |
| Amendments 3 | from then on the new values: severity moves fix_by, ranges open and close exposures | `amend`: severity 50→95 moves fix_by; ranges widen (new exposure opened on the amendment day); heron ranges close an exposure, and amending back reopens it with a new opened_day; `as_of` 0..8 compared with replay |
| Withdrawal 1 | POST /advisories/{id}/withdrawal {day} → 200; exposes nothing from then on | `amend`: withdrawal closes exposures; a rescan after it opens nothing; `as_of` 0..9 compared with replay (exposures before the withdrawal stay in history) |
| Withdrawal 2 | both take an Idempotency-Key (§12) | `amend`: retry repeats the answer; same key with another body or path → idempotency_key_reuse; durability storm replays them |
| Withdrawal 3 | amend, withdraw or flag a withdrawn advisory → 409 withdrawn | `amend`: all three; stale day wins over withdrawn (order: stale_time before state); `since`: flagged + withdrawn accepts withdrawn or already_exploited |
| Record | current ranges/severity, amended_day, withdrawn_day (or null) | `amend`, `import_s3`, `durability.py` (amended_day/withdrawn_day 5 after restart); every advisory response is compared with `adv_json` |
| Since 1 | `since` an integer from 0 to the flag's day, else 422 | `since`: since > day, -1, "4", 4.0, true, null, since without day, extra field |
| Since 2 | since < published_day → 409 before_publication | `since`: since 2 vs published 3; stale_time first when the day is also stale; 404 first for an unknown advisory |
| Since 3 | exploited_day = since, or the flag's day | `since`: record shows since; since equal to the day; since equal to the publication day; already_exploited after a flag |
| Since 4 | (with "known now") an exploit found late multiplies weight for earlier days | `since`: as_of 0..10 against replay; known=9 (before the flag) vs known=10 |
| Over time 1 | requests ordered by (day, acceptance order) | replay oracle; `late`: two same-day scans, where the later accepted one wins |
| Over time 2 | a deployment runs its last scan up to the moment | `late`, `world4`, quarter late scans, all compared by replay |
| Over time 3 | an advisory has the ranges/severity of its last amendment up to the moment, and covers nothing before publication or after withdrawal | `amend` history; `world4`; quarter amendments and withdrawals |
| Over time 4 | an exposure runs from when rule 2 starts to hold until it stops; opened_day = its first day | reopen cases in `amend` and `accept`; replay oracle intervals |
| Rule 5 | fix_by = opened_day + §9 days for the severity on the day read (highest day or as_of) | `amend` (now), `world4` and quarter `as_of` (severity amended after the read day is not used) |
| Open | open = holds now; reading the past shows days as known now, late scans included | `late` as_of 0..20; `world4` every day; quarter samples |
| Late 1 | a scan may be up to 14 below the highest day; lower → 409 stale_time | `late`: exactly 14 accepted, 15 → stale; other requests keep §3 (`amend`, `since` and `accept` stale cases) |
| Late 2 | a lower-day scan changes what runs only until the later scan | `late`: day-6 scans before the day-7 scan; d3 day-8 scan before its day-9/12 scans |
| Late 3 | last_scan_day = the highest day among the scans | `late`: d1 record after late scans; every deployment record compared |
| Late (retry) | a retried late scan after its window passed repeats its first answer (§12) | `late` |
| Known 1 | /exposures and /summary accept `known` with `as_of`: from as_of to the highest day | `known`: every (as_of, known) pair 0..8 against `replay(upto, known)`; team view; paging by 7 |
| Known 2 | otherwise, or known without as_of → 422, checked after as_of | `known`: known without as_of (both endpoints), known < as_of, known > highest, non-number, -1, 5.0, empty; bad as_of with a good known; as_of > highest; 403 for feed and team on summary |
| Known 3 | the cut is before the first accepted request with day > known | `known`: a late scan accepted after the first day-6 request is outside known=5 |
| Accept 1 | POST /acceptances (team for own deployments, ops) → 201 {acceptance with from = day} | `accept`: 401/403 (feed, scanner); team and ops 201; body equal |
| Accept 2 | until ≥ day | `accept`: until 4 < day 5 → 422; types, nulls, missing fields, extra fields → 422; missing key → 422 |
| Accept 3 | unknown deployment, or another team's → 404 | `accept`: both |
| Accept 4 | no open exposure (or an unknown advisory) → 409 not_exposed | `accept`: unknown advisory, advisory nobody runs, deployment that runs nothing, exposure closed before the acceptance |
| Accept 5 | idempotent (§12) | `accept`: retry and key reuse; durability storm replays acceptances |
| Accept 6 | accepted when from ≤ day ≤ until; accepted_until = highest until covering the day read | `accept`: two overlapping acceptances (12 and 9); day-by-day reads 7..14; as_of 0..14; a reopened exposure covered by an earlier acceptance |
| Accept 7 | accepted → not overdue, weight 0 | `accept` (fix_by 8, read to day 14); summary risk and overdue compared |
| Accept 8 | rule 4 ignores exposures accepted on the plan's day | `accept` (plan while every exposure is accepted, then after it ends: must close both); rule-4 oracle (`further_set` skips accepted) in `world4`, `mini` and quarter |
| Failed upgrades | the deployment runs what it ran before; the scanner reports only real changes | `world4` (30% of upgrades fail), quarter (15%): no scan for failed ones; the next plans must still follow rules 3 and 4 |
| Import | a stage-3 export imports; responses repeat exactly; scan before the doc's highest day → 409; known ≥ that day, else 422 | `import_s3` (export from the frozen fa8e83a image): replays, as_of history (accepted_until null), stale scan, known 5/6 → 422 and 7 → 200, amend/accept after import |
| Starting policy | stage-3 policy minus exposures accepted on the plan's day | `baseline_plan` skips accepted exposures; quarter loss is compared with it (INFO) |
| Limits/timing | 1 s per request (10 s import), 50 in flight, at full volume | quarter (180 days, 300 deployments, 3,000 releases, 600 advisories, plus amendments, withdrawals, acceptances, late scans every 3 days, since flags); 150 as_of and known reads at 50 in flight; concentrated shape; traps; graphs |
| Durability | acknowledged stage-4 writes survive a graceful restart and SIGKILL mid-storm | `durability.py`: history with an amendment, late scan, acceptance and since flag; storm with amendments, withdrawals, acceptances and late scans; as_of 0..2 and known=4 for 0..4 identical after restart |
| Dashboard | stage-3 dashboard requirements unchanged | `dash.py` at desktop and narrow widths |
| Malformed | every new body endpoint: invalid JSON, wrong types, missing/extra fields, missing key | `amend`, `since`, `accept` lists above; `malformed` section (stage 1 to 3 endpoints) |
