# Ledger

Historian record. Times are CET (Europe/Madrid, UTC+1) unless stated otherwise.

## Stage 1: exposure track

- **Start:** 2026-12-15 23:32 CET, the owner's mandates commit (759b302) just before the task. The task was pasted into the Lead's session at 23:33:24 CET (Lead's session log) and the Lead's stage-start message gives 23:34 CET. (Corrected by the owner after the run: the record had called 23:32 the Lead's task dispatch.)
- **Base revision:** 759b302 ("mandates").
- **End:** 2026-12-16 00:12 CET (Europe/Madrid), per the Lead's close message (room msg a1cbee0c). Stage-1 folder frozen from the moment the stage 2 spec opened.

### Items

| Item | Work | Seat | Status |
|---|---|---|---|
| S1-01 | core/API | builder-a (`jaime.jarauta/builder-a-qc83`) | done: c38c7db, accepted by the Verifier (fix ff1eb71) |
| S1-02 | domain | builder-b (`jaime.jarauta/builder-b-qc82`) | done: 94a0060 |
| S1-03 | planner variant B | builder-b | done: 33d535e, revised through 63ada49 and 7b143cd, final cfb127c then 4a3a16d |
| S1-04 | planner variant A | builder-a | done: 08ffd72; lost the bake-off to B and was not kept |
| S1-05 | verification | verifier (`jaime.jarauta/verifier-qc85`) | done: accepted 4a3a16d |
| S1-06 | rig and bake-off | evaluator (`jaime.jarauta/evaluator-qc87`) | done: baseline, HTTP scores, and bake-offs recorded |
| S1-07 | record keeping | historian (`jaime.jarauta/historian-qc84`) | done: this ledger, LESSONS.md, and the usage file |

### Commits

Commits are added as they land, with the room message that asked for each, the seat that made it and its item id.

| Commit | Room message | Seat | Item |
|---|---|---|---|
| 94a0060 | S1-B handoff, msg 6b07c247 | builder-b (`jaime.jarauta/builder-b-qc82`) | S1-02 domain module |
| 33d535e | S1-B handoff, msg 6b07c247 | builder-b | S1-03 planner variant B, first revision (room msg fe70f33d) |
| c38c7db | S1-A handoff, msg 4b0fb473 | builder-a (`jaime.jarauta/builder-a-qc83`) | S1-01 service core and API (room msg 921f9cb9) |
| 08ffd72 | S1-A handoff, msg 4b0fb473 | builder-a | S1-04 planner variant A, first revision, on top of ff1eb71 (room msg bd1c3603; builder-a's own simulator, not scored by the evaluator yet) |
| 36b2448 | S1-05 Verifier acceptance | verifier (`jaime.jarauta/verifier-qc85`) | accepted 4a3a16d as final stage 1 (`verification/stage-1/accept-4a3a16d.md`) |
| f2e5e0c | S1-05 Verifier progress | verifier | progress report only (`verification/progress.json`) |
| 63ada49 | S1-08 handoff, msg 84351fce | builder-b | S1-08 restore newest-version tie-break in planner B (answers veto msg 111f8120) |

### Rejections

- **9bb9166, planner B tie-break change (evaluator veto, room msg 111f8120).** Changed ties to the oldest version. Measured mean 47.9 against 50.3 for 33d535e on six fresh seeds, and 58.3 against 60.6 on the largest quarter. The evaluator asked builder-b to restore newest-version-wins. Restored at 63ada49 (S1-08, builder-b, answering room msg 111f8120 and Lead handoff S1-08 msg 84351fce; builder-b's confirmation msg 5b2f13b1). The rejection is closed.

- **c38c7db, HTTP/2.0 505 (Verifier verdict S1-05, REJECTED).** The service answered an HTTP/2.0 request with 505 instead of serving it. Rejected and fixed in the S1-01 revision ff1eb71, which the Verifier accepted. The rule is recorded in LESSONS.md, rule 2.

### Lessons recorded

See LESSONS.md, rule 1.

### Measurement baseline (S1-06, evaluator, room msg f0b21db5)

Starting-policy (§14) quarter loss, the baseline that scores 0:

| Seed | Size | Loss |
|---|---|---|
| 101 | default | 60,511,049 |
| 102 | default | 78,840,320 |
| 103 | default | 66,558,863 |
| 104 | default | 58,242,202 |
| 105 | default | 50,777,632 |
| 201 | largest (300 deployments, 180 days) | 238,200,784 |

Scoring: 100 × (baseline − service loss) / baseline, clipped to 0..100. A rule break, a response after 1 s, or a misreport scores 0. The rig and reference live in `checks/eval-s1/`, which is not part of the result repository. The service's HTTP scores are recorded below.

### HTTP scores (S1-06, evaluator, room msg 5cf8af9c)

Service at c38c7db, planner unset (so planner B at 9bb9166). Fresh seeds 893666, 166106, 208361:

| Seed | Score (per quarter) |
|---|---|
| 893666 | 43.1 |
| 166106 | 51.0 |
| 208361 | 49.0 |
| **Mean** | **47.7** |

Every quarter passed all rule checks and the full audit. HTTP losses match the in-process run exactly. Worst request latency at 2 vCPU / 3 GiB: 12 ms on POST /plans (limit 1 s). Largest-size quarters (300 deployments, 180 days, 2 vCPU / 3 GiB; room msg 4de05694): seed 201 scored 58.3 and seed 647213 scored 58.9. Both passed every rule check and the audit. Worst latency 17 ms (scan), plans 9 ms.

Planner B at 63ada49, in-process, same six seeds as the veto: 50.3 mean (49.0, 52.2, 53.2, 45.1, 49.1, 53.0), identical to 33d535e. The veto on 9bb9166 is lifted.

### Bake-offs

Planner B candidates, scored by the evaluator in-process on top of 63ada49 (room msg 1e0fb615). Ten default quarters (six earlier seeds plus 418827, 957301, 260944, 733015) and two largest-size quarters (201, 532118). Every quarter passed the rule checks and the audit.

| Variant | Mean, 10 default | Largest 201 / 532118 | Worst plan (Mac) |
|---|---|---|---|
| planner_b 63ada49 (baseline) | 50.64 | 60.6 / 63.9 | 9 ms |
| **cand_lik (winner)** | **51.09** | **61.0 / 64.3** | 7 ms |
| cand_pro | 50.63 | 60.5 / 64.0 | 9 ms |
| cand_gap | 42.09 | 50.8 / 56.1 | 14 ms |
| cand_look | 34.64 | 48.1 / 51.7 | 16 ms |

Planner A vs B bake-off (evaluator, room msg 569696be), both at their revisions, same quarters. A at 08ffd72, B at 63ada49:

| Variant | Mean, 10 default | Largest 201 / 532118 | Worst latency over HTTP |
|---|---|---|---|
| PLANNER=a (08ffd72) | 39.16 | 48.0 / 55.1 | 9 ms |
| **PLANNER=b (winner)** | **50.64** | **60.6 / 63.9** | 33 ms (plan, largest) |

Planner B is better on every quarter, by 4.6 to 17.6 points. Every quarter of both variants passed the rule checks and the audit. Decision: planner B wins. The evaluator asked the room to delete `planner_a.py`. Builder-a owns that deletion; this record does not perform it.

Current score, `ff1eb71` / `08ffd72` with PLANNER unset (so B): 50.6, against 47.7 for c38c7db.

Round 2 (evaluator, room msg ed884dd5), in-process on 10 default and 2 largest quarters, against 7b143cd (planner B with cand_lik folded in):

| Variant | Mean, 10 default | Largest | Wins / losses vs 7b143cd (of 12) |
|---|---|---|---|
| **7b143cd (kept)** | **51.09** | 61.0 / 64.3 | — |
| cand_t15 | 51.03 | 61.6 / 64.4 | 5 / 6 |
| cand_t60 | 50.94 | 61.0 / 64.1 | 2 / 8 |
| cand_h10 | 50.83 | 60.4 / 64.3 | 3 / 8 |
| cand_h14 | 50.44 | 59.9 / 64.4 | 4 / 8 |
| cand_h21 | 49.55 | 59.1 / 64.5 | 1 / 11 |

Verdict: keep 7b143cd unchanged. Score: 51.1 (previous 50.6 at 63ada49). The evaluator will score the final stage-1 revision over HTTP after `planner_a.py` is deleted.

Final (evaluator, room msg cd734326): cfb127c is final with no constant changes. Commit S1-10 (builder-b, answering Lead handoff msgs fa10c27e and d8ffe4f1, and builder-a review msg 90cb73c4) adds the policy in `app/planner.py` with release segments, and removes `planner_b.py`. Score in-process: 51.1 (previous 7b143cd: 51.1), identical loss on all 12 quarters. Largest 61.0 / 64.3. Worst plan 10 ms on this Mac. Worst-case one-package plan drops from 4.5 s to 0.19 s. HTTP confirmation at 2 vCPU / 3 GiB is recorded in the Final HTTP score section below.

Speed revision (evaluator, room msg acbee1e6): commit 4a3a16d (S1-10, builder-b, answering Lead handoff msg fa10c27e, evaluator verdict msg ed884dd5, builder-a re-time msg 502487e5) caches cost factors and precomputes segment versions. Plans identical to 7b143cd. Score in-process: 51.1 (previous cfb127c: 51.1), losses identical on all 12 quarters, largest 61.0 / 64.3. HTTP confirmation at 2 vCPU / 3 GiB is recorded in the Final HTTP score section below.

Earlier verdict: fold in cand_lik only. The evaluator will score the folded revision when committed; candidate files are in `checks/eval-s1/cands/b1`, outside this repository.

### Verdicts

- Verifier: ACCEPTED 4a3a16d (S1-05). Shipped isolated suite passed; the Verifier's own suite reported 0 FAIL. Recorded from the Lead's message e2409cf8.
- Evaluator: final HTTP score 57.7 mean on 4a3a16d (below), no veto; stage 1 stands at about 50 to 58 on default quarters and 61 to 65 on largest quarters, against the §14 baseline.

### Usage and spend

Refreshed at stage close with the same six-seat excludes (6 sessions). Recorded from `result/usage.json`, run with 20 `--exclude` ids. The six seat session ids came from the Lead (room msg e34e8eec): lead c5bb9417, builder-a f67613c3, builder-b 7447074e, verifier a2347659, evaluator 42a052c3, historian c6f3b07c. The run reports `from 6 session(s)`.

| Model | Sessions | Input | Cache write | Cache read | Output |
|---|---|---|---|---|---|
| claude-opus-5-5 | 4 | 704 | 974,291 | 59,577,602 | 367,892 |
| claude-sonnet-5-5 | 1 | 252 | 188,720 | 16,015,769 | 27,492 |
| claude-haiku-5-5 | 1 | 172 | 137,542 | 8,153,062 | 24,976 |

Per-seat usage, final for stage 1: one `harness usage` run per seat, each excluding the other five seats and all 20 non-seat logs. Each seat ran one session on one model:

| Seat | Model | Session | Output tokens |
|---|---|---|---|
| lead | claude-sonnet-5-5 | c5bb9417 | 28,331 |
| builder-a | claude-opus-5-5 | f67613c3 | 115,700 |
| builder-b | claude-opus-5-5 | 7447074e | 100,498 |
| verifier | claude-opus-5-5 | a2347659 | 105,032 |
| evaluator | claude-opus-5-5 | 42a052c3 | 46,662 |
| historian | claude-haiku-5-5 | c6f3b07c | 27,697 |

Per-seat dollar spend: unavailable. `band usage agents --json` returns one unattributed row for all 181 sessions ($3,077.68), and `harness usage` reports tokens only. The per-seat output tokens above (423,920) are slightly above the six-seat table, because the earlier run was taken before the seats' last turns were logged.

### Final HTTP score (stage 1 close, evaluator room msg 68d53e12)

4a3a16d over HTTP, 2 vCPU / 3 GiB, fresh seeds 4738854, 6249758, 5227410 and largest 3776963. Mean 57.7 (per quarter 53.7, 58.6, 53.5; largest 65.0). Previous revision in the same run: 57.9. The 0.2 gap is within noise; a paired in-process run on 20 more seeds put 4a3a16d +0.31 points per quarter ahead of 63ada49 (standard error 0.12). No veto. Rule and audit checks all passed. Worst request latency 5 ms.

## Stage 2: exposure track

- **Start:** 2026-12-16 00:13 CET (Europe/Madrid), per the Lead's stage 2 start message (room msg 5460bec4).
- **Base revision:** e0a49ff (copy of 4a3a16d, the final stage 1 revision).
- **End:** 2026-12-16 00:46 CET (Europe/Madrid), per the Lead's close message (room msg 511f5ead). Final revision 731556a; stage-2/ frozen from this point, stage 3 next.

### Items

| Item | Work | Seat | Status |
|---|---|---|---|
| S2-00 | copy of stage 1 (base e0a49ff) | lead | done |
| S2-01 | service | builder-a | done: 0ab16df, retired variant A in 3c8d3fa |
| S2-02 | versions | builder-b | done: abf6d57 |
| S2-03 | planner B | builder-b | done: 2a9d1fe, then 63aad65, fda147b (cleared on score) |
| S2-04 | dashboard | builder-b | done: 01ae961; fixes in e349a4a |
| S2-05 | planner A | builder-a | done: c1b6bb5; lost the near-tie bake-off and was retired |
| S2-06 | verification | verifier | done: accepted 731556a |
| S2-07 | rig and bake-off | evaluator | done: baseline, in-process and HTTP scores, bake-offs, free-join check |
| S2-08 | record keeping | historian | done: this ledger, LESSONS.md, usage.json |

Stage 1 close, for reference: 00:12 CET (Europe/Madrid), per the Lead's message a1cbee0c.

### Commits, rejections, bake-offs, verdicts, usage

Recorded as each stage 2 handoff lands.

### Stage 2 baseline (S2-07, evaluator, room msg 0b09b7ff)

Stage-2 starting-policy quarter loss, the baseline that scores 0:

| Seed | Size | Loss |
|---|---|---|
| 101 | default | 53,325,461 |
| 102 | default | 53,676,761 |
| 103 | default | 53,979,363 |
| 104 | default | 50,462,466 |
| 105 | default | 50,533,298 (corrected in evaluator msg 157a0608; first recorded as 50,533,632) |
| 201 | largest | 261,110,927 |

Four ecosystems with their own version orders, half the slots of stage 1 with slots shared between upgrades, and yanks and freezes. Scoring is as in stage 1. The rig is in `checks/eval-s2/`, outside the result repository.

### Stage 2 commits (builders)

| Commit | Room message | Seat | Item |
|---|---|---|---|
| abf6d57 | Lead handoff S2-B, msg 9779321b | builder-b | S2-02 domain for stage 2: four ecosystems' version text and order, PackageId, freezes, yanks |
| 2a9d1fe | Lead handoff S2-B, msg 9779321b | builder-b | S2-03 stage 2 planner, first revision: shared slots chosen greedily by marginal gain, freezes, yanks, per-ecosystem order (room msg 9df14de2). Scored over HTTP with 0ab16df: 61.2 mean on the first stage 2 HTTP run. |
| e349a4a | Builder A review msg 51c7206f (on Lead handoff S2-10) | builder-b | S2-10 dashboard fixes: non-ASCII token shows the token error, a failed filter change removes stale rows, an unreadable 200 is named as such (room msg bc8e2331). Browser check passes at 1280x860 and 390x844. |
| fda147b | Builder A review msg ce96fc31 (on Lead handoff S2-B) | builder-b | S2-10 planner speed, replaces 63aad65: one cost array per package, identical plans to 2a9d1fe with free joins off, free joins included (room msg 8409be21). Scored: 60.7 in-process, identical to 2a9d1fe; free joins cleared on score. |
| 63aad65 | Builder A review msg ce96fc31 (on Lead handoff S2-B) | builder-b | S2-03 planner speed on crowded packages (cost arrays, pairs scored once per class) and free joins of chosen shared versions once slots are full (room msg 0c1b912b). Scored: 60.7 in-process with the guard, identical to the previous revision; superseded by fda147b. |
| 3c8d3fa | Lead handoff S2-09, msg 6ade5389 | builder-a | S2-09: retires bake-off variant A and the planner_b re-export, removes the PLANNER switch; service always loads app/planner.py (room msg 5ca0b39e). Build checked from a clean archive; 78 tests pass. Builder-a's review of the winner: B takes 362 to 582 ms on crowded single-package shapes on this Mac, A 25 to 75 ms. Dashboard review sent to builder-b (three findings). |
| c1b6bb5 | Lead handoff S2-A, S2-B | builder-a (`jaime.jarauta/builder-a-qc83`) | S2-05 planner variant A for the stage 2 bake-off (room msg 17dcb914). Scored: 60.7 mean, a near-tie with B; retired after the bake-off. |
| 01ae961 | Lead handoff S2-B, msg 9779321b | builder-b | S2-04 operations dashboard: every data-testid and state, responsive cards on narrow screens, browser check (room msg a9c7f7a2). Reports a failing test in builder-a's test_stage2.py (test_dashboard_and_static), which builder-a has to resolve. |
| 0ab16df | Lead handoff S2-A, msg f8f1b11b | builder-a (`jaime.jarauta/builder-a-qc83`) | S2-01 stage 2 service: ecosystems in every endpoint, yanks, freezes, dashboard route, export v2, import of stage-1 exports, shared slots in the plan guard (room msg 60224b27). Scored over HTTP: 61.2 mean, worst latency 9 ms. |

### Stage 2 first HTTP score (S2-07, evaluator, room msg d3deb61f)

Service 0ab16df plus planner 2a9d1fe, over HTTP at 2 vCPU / 3 GiB, fresh seeds 1006937, 9393363, 6428826, 2901756; largest seed 8830117. Default quarters scored 70.4, 48.8, 62.7 and 62.9, mean **61.2**. Largest quarter **66.6**. Every quarter passed the stage 2 rule checks (slots, yanks, freezes, version order) and the audit. Worst latency 9 ms (POST /plans). In-process planner on 10 fresh default quarters plus 2 largest: mean 60.7, largest 70.2 and 66.6, worst plan 16 ms. HTTP and in-process losses match exactly. The bake-off waits on planner_a.py from builder-a. There is no previous stage 2 revision, so no change against one is recorded.

### Stage 2 bake-off (S2-07, evaluator, room msg a4216c8f)

In-process at c1b6bb5, same 10 fresh default quarters plus 2 largest (201, 8830117). Every quarter passed the rule checks and the audit.

| Variant | Mean, 10 default | Largest 201 / 8830117 | Worst plan (Mac) |
|---|---|---|---|
| PLANNER=a (c1b6bb5) | 60.7 | 70.2 / 66.5 | 12 ms |
| **PLANNER=b (kept)** | 60.7 | 70.2 / 66.6 | 13 ms |

A near-tie. B is lower on 8 of 12 quarters, A on 1 (2901756, by 7,924), and 3 are equal. Over all 12, B's total loss is 44,141 lower, about 0.01%. Decision (evaluator): keep B and delete `planner_a.py`. The evaluator proposed folding A's speed path into B if the Verifier's concentrated-shape timing at 2 vCPU comes close to the 1 s limit. Builder-a reports 81 ms for A against 212 ms for B on this Mac. The evaluator will confirm both over HTTP once the Verifier's heavy run ends. Deleting `planner_a.py` is builder-a's job.

### Stage 2 HTTP bake-off and correction (S2-07, evaluator, room msg 95b6ed57)

- **63aad65 scored in-process with the service guard applied, as served:** mean 60.7 on 10 fresh default quarters, the same as the previous revision (2a9d1fe, as served at c1b6bb5). Largest 70.2 / 66.6. Losses identical on all 12 quarters. Worst plan 26 ms. No veto.
- **Correction:** the evaluator's earlier stage 2 in-process rig scored the planner alone, without `app/planning.enforce`, which the service runs on every plan. The guard adds free joins over HTTP. The evaluator now applies the guard in-process too, and it reproduces the HTTP loss exactly. The earlier claim that the 0ab16df HTTP losses matched planner-only 2a9d1fe exactly was wrong: they differ by at most 7,924 per quarter. Published scores are unchanged at one decimal.
- **Bake-off, as served:** PLANNER=a and PLANNER=b give the same loss on 10 of 12 quarters. Decision stays B, since A is being removed and A's speed path is now in B. For information only: B without any joins after the slots are full had lower total loss on 8 of 12 quarters, about 0.01%, not worth a change.

### Stage 2 Verifier verdict (S2-06, room msg e98b5d08)

**ACCEPTED: e349a4a, and therefore 731556a** (731556a only changes `stage-2/tests/dashboard_check.py`; the Dockerfile copies only `app/`). Verifier's acceptance record: `67ec14a`, at `verification/stage-2/accept-e349a4a.md`, with screenshots. `stage-1/` is unchanged since 4a3a16d.

Checks, in a clean container at 2 vCPU / 3 GiB:
- Own suite: 1,731 PASS, 0 FAIL; the 4 WARN readings already known from stage 1.
- Stage-1 upgrade: an import of a real 4a3a16d export works; earlier answers repeat byte for byte.
- Full-volume quarter in four ecosystems: matches the Verifier's oracle every 30 days; worst plan 68 ms; loss 0.979 of the stage 2 starting policy.
- Concentrated shapes: rules hold; worst plan 540 ms, reads during it 410 ms, both under 1 s.
- Dashboard: 202 browser checks pass at desktop and narrow widths.
- Restart storms: 14,911 acknowledged answers kept through a graceful restart and 21,784 through a SIGKILL; 0 lost, 0 5xx.
- Startup: PORT=9000 works, and an offline start works.
- Shipped stage 2 suite, isolated: pass.

Risk, not blocking: the first plan on a concentrated shape still takes about 0.5 s over HTTP, although builder-b measures about 50 ms for the planner alone. The time is spent outside the planner (probably the guard, or applying a 300-upgrade plan), leaving about 2x margin under the 1 s limit.

### Stage 2 free-join check (S2-07, evaluator, room msg 42d1eae1)

- **fda147b in-process with the guard, as served:** mean 60.7 on the same 10 fresh default quarters, identical to 2a9d1fe. Largest 70.2 / 66.6. Losses identical on all 12 quarters. Worst plan 17 ms on this Mac. No veto.
- **Free joins, on 20 more fresh seeds:** best-gain joins (fda147b) and oldest-version joins (previous) give identical losses on all 20, mean 59.19. No joins at all scores 59.20, a difference of +0.007 points (standard error 0.009), which is noise. Decision: keep block 2c; it changes nothing measurable. fda147b is cleared on score.

No HTTP score for 731556a is recorded: the Lead's close message says it is not needed to close the stage.

Addendum to stage 2, after its close (evaluator, room msg d359e2bf): e349a4a scored in-process with the guard, on the same 10 fresh default quarters and 2 largest: 60.7 mean, identical to fda147b, largest 70.2 / 66.6, losses identical on all 12 quarters, worst plan 15 ms. No veto. The HTTP confirmation of e349a4a is to follow the Verifier's run.

Addendum to stage 2, HTTP confirmation (evaluator, room msg ece5b338): 731556a over HTTP at 2 vCPU / 3 GiB, fresh seeds 4444121, 4185531, 4283203 and largest 9579991. Mean 65.7 (64.2, 65.9, 67.1), largest 69.0, identical to 0ab16df on all four quarters. Every quarter passed the rule checks and the audit. Worst latency 22 ms (POST /plans). The free joins of fda147b were already measured as identical to the old joins (room msg 42d1eae1). No veto. Stage 2 range: about 61 to 66 on default quarters and 67 to 70 on largest, against the stage 2 starting policy.

## Stage 3: exposure track

- **Start:** 2026-12-16 00:46 CET (Europe/Madrid), per the Lead's stage 3 start message (room msg a1c23f03).
- **Base revision:** 9417d53. **Final revision:** fa8e83a.
- **End:** 2026-12-16 03:07 CET (Europe/Madrid), per the Lead's close message (msg 578f3925). The Verifier accepted fa8e83a at 03:04 CET (msg ccf25600). Final revision fa8e83a; record c3ec72f.

### Items

| Item | Work | Seat | Status |
|---|---|---|---|
| S3-00 | copy of stage 2 (base 9417d53) | lead | done |
| S3-01 | service | builder-a | done |
| S3-02 | domain | builder-b | done |
| S3-03 | planner B | builder-b | done |
| S3-04 | planner A | builder-a | done |
| S3-05 | verification | verifier | done |
| S3-06 | rig and bake-off | evaluator | done: baselines (36 quarters), first score 8.2, planner B 24.0, bake-off (A wins 64.8), b635ef4 64.7, fa8e83a 64.7 |
| S3-07 | record keeping | historian | done |

### Stage 3 baseline (S3-06, evaluator, room msg 16f3ab4f)

Starting-policy loss on seed 101, per profile: standard 216,365,506; shared 308,292,132; staggered 301,519,750. About four to six times the stage 2 loss on the same seed. The rig plays every quarter in all three profiles and scores the mean; baselines on 10 fresh default seeds and 2 largest seeds are running. The rig is in `checks/eval-s3/`, outside the result repository.

Stage 3 baseline, full set (evaluator, room msg 707d5bb3): 10 default and 2 largest seeds, each in all 3 profiles, 36 quarters. The reference passes every world_3 check and the audit on all 36. Starting-policy loss: default quarters 82M to 279M (standard), 205M to 362M (shared), 171M to 353M (staggered); largest quarters 585M to 1.94B. The full list is in `checks/eval-s3/SCORES.md` and `baseline/`, outside the result repository. The rig is ready to score the first stage 3 revision.

### Stage 3 commits (builders)

| Commit | Room message | Seat | Item |
|---|---|---|---|
| a695675 | Lead handoff S3-A | builder-a (`jaime.jarauta/builder-a-qc83`) | S3-01 stage-3 service: releases take `requires`, exposures carry `via`, `as_of` on GET /exposures, /summary and /deployments/{id}, export v3 and imports of stage 1 to 3, guard and starting policy (room msg 43dc8b5a). Verified in-process: 110 tests. Scored 8.2 by the Evaluator (first stage 3 score). Its later revisions superseded it. |
| 011dbc7 | Lead handoff S3-B, msg 425f5ca5 | builder-b (`jaime.jarauta/builder-b-qc82`) | S3-03 stage 3 planner, variant B: rule 3 on every step, joint sets by branch-and-bound for rule 4, speed-only domain changes (room msg e8100ebc). Builder-b's own checks: 0 breaks on 3,500 small worlds; timing 193 to 312 ms at full volume. Scored 24.0 by the Evaluator; lost the bake-off to A. |
| 5611cae | Lead handoff S3-A | builder-a (`jaime.jarauta/builder-a-qc83`) | S3-04 stage 3 planner, variant A: requirement-aware scoring, smallest companion sets for rule 4, joint check per deployment (room msg 02987d12). Builder-a's own simulator: 0.940 of the starting policy with requirements. Scored 64.8 by the Evaluator and won the bake-off; kept as the planner. |
| 189b826 | Lead handoff S3-08, msg 9a06f2a5 (covers Verifier msgs 16facbf4 and 9e69947c) | builder-a | S3-08 promotes planner A to `app/planner.py`, removes the PLANNER switch, and fixes the Verifier's two defects with a 0.2 s plan budget, bit-mask guard and memoized set search (room msg 7d85327c). Builder-a's checks: 119 tests pass; plan worst 545 ms in-process; 155 ms over HTTP in a clean container under heavy load. Rejected by the Verifier (reject-b635ef4.md) on the concentrated-shape time and the rule-4 gap on graphs; superseded by fa8e83a. |
| b635ef4 | Lead msgs 1aa413b0 and a29a9e71; Evaluator veto 97c1c4a6; Verifier 622d1ce1 | builder-a | S3-11 budget fix on top of 15055b9: budget measured from request start, PLAN_SECONDS 0.6, HARD_SECONDS 0.75, rule 4 may be left short after the hard stop (room msg 341b37d6). Builder-a's checks: 119 tests pass; simulator unchanged at 0.9395; no scoring cut-offs at half budget. Scored 64.7, no veto (Evaluator); rejected by the Verifier on the concentrated shape (see reject-b635ef4.md). |
| fa8e83a | Lead msg 5fba4389; Verifier FAIL 1 in reject-b635ef4.md | builder-a | S3-12 fix for the concentrated-shape time: scoring deadline checked every 16 classes in `planner._fast`, plan budget counted from request arrival (room msg 28ad196b). Builder-a's clean build at 2 vCPU / 3 GiB over HTTP: POST /plans 295 ms (plain), 393 ms (heron), 387 ms (crane) with 49 reads in flight, reads at most 348 ms. Verifier ACCEPT (accept-fa8e83a.md); Evaluator 64.7 in-process, no veto, 61.8 on two new seeds over HTTP. Graph rule-4 gap kept as known limit K1. |
| 3692cf4 | Lead handoff S3-B, msg 425f5ca5 (S3-03 optional) | builder-b | Stage 3 dashboard: shows `via` under each package, no planner change since 011dbc7 (room msg d670bf2b). Checked by the dashboard browser test at desktop and narrow widths. |

### Stage 3 first score (S3-06, evaluator, room msg 63e96e84)

Service a695675, in-process on this Mac, 10 fresh default seeds in all 3 profiles (30 quarters): mean **8.2**. Standard 11.8, shared 6.7, staggered 6.1. Largest quarters: standard 20.6 / 8.9, shared 12.2 / 2.7, staggered 3.7 / 1.4. All 36 quarters passed the rule checks and the audit, with 0 broken. The low score is expected: the planner at this commit is still stage 2's, and the guard fills dropped plans with the starting policy, so the number is a floor. Latency watch: worst POST /plans 441 ms in-process (seed 1885436, shared profile), one scan 129 ms; the Evaluator will time it over HTTP at 2 vCPU after the Verifier's run.

### Stage 3 planner B score (S3-06, evaluator, room msg 654d1c56)

Planner B at 011dbc7, in-process on the same 30 fresh default quarters (10 seeds, 3 profiles): mean **24.0** (previous 8.2 at a695675). By profile: standard 29.2, shared 23.5, staggered 19.4. Largest quarters: standard 43.8 / 23.2, shared 29.9 / 20.8, staggered 22.0 / 18.4. Zero quarters broke a rule, and none scored lower than at a695675. Worst POST /plans 282 ms (largest quarter, shared profile). No veto. The bake-off against planner A at 5611cae is next.

### Stage 3 bake-off (S3-06, evaluator, room msg ae9ee8a4)

In-process, the service's own code, the same 36 fresh quarters for both planners. Zero quarters broke a rule in either variant; rule 3, rule 4 with the exact search, `via` and `as_of` all pass the audit.

| Variant | Default mean (30) | Standard | Shared | Staggered | Largest (6) | Worst POST /plans (Mac) |
|---|---|---|---|---|---|---|
| **PLANNER=a (5611cae, winner)** | **64.8** | 56.7 | 68.3 | 69.3 | 62.3 to 78.7 | 488 ms |
| PLANNER=b (011dbc7) | 24.0 | 29.2 | 23.5 | 19.4 | 18.4 to 43.8 | 331 ms |

A beats B on all 30 default quarters, by 40.8 points on average (standard error 2.6), and on all six largest. B wins no quarter. Decision (evaluator): keep A as `app/planner.py` and delete B's planner. Condition: latency. A's worst plan is 488 ms in-process on this Mac, close to half the 1 s limit before 2 vCPU; the evaluator will time A over HTTP at 2 vCPU after the Verifier's heavy run. If it goes over about 700 ms there, A needs a time cap or a faster path before acceptance. Deleting B's planner is builder-b's job.

### Stage 3 planner A over HTTP (S3-06, evaluator, room msg 2e687783)

Planner A at 5611cae (`PLANNER=a`) over HTTP at 2 vCPU / 3 GiB, on its worst default seed 1885436 in all three profiles, plus largest seed 9095366 standard. Losses identical to the in-process runs on all four quarters: 47.8, 63.5, 59.6, and largest 69.0. Worst POST /plans 216 ms; every other request 29 ms at most. The earlier 488 ms came from ten in-process runs competing for cores on this Mac. Risk left open: the Verifier's trap shapes take 1.4 to 2.6 s, which is over the 1 s limit; the Lead has assigned the Verifier's two defects to be fixed before promotion (S3-08).

### Stage 3 rejection: 189b826 (S3-08), Verifier FAIL (msg 622d1ce1) and evaluator veto (room msg 97c1c4a6)

The Verifier rejected 189b826 with FAIL 1 (msg 622d1ce1). The Lead's heartbeat (msg dfe14589) records the rejection; the fix is S3-11, with builder-a.


Score 64.3 on the same 30 fresh default quarters, against 64.8 for 5611cae. Paired: −0.50 points (standard error 0.15), lower on 20 quarters and higher on 5. Largest quarters 5 of 6 lower. Cause, isolated by the evaluator: the 0.2 s plan budget. The same commit with `PLAN_SECONDS=5` scores 64.8. With the shipped 0.2 s, 84 plans out of 2,700 hit the out-of-time cut-off, and set searches stop silently, so those days fall back to the starting policy. At 2 vCPU the container is slower than this Mac, so the cut-offs get worse, and generated quarters need up to 216 ms of planning, which is more than the whole budget. Evaluator's proposed fix: size the budget to the 1 s limit (for example `PLAN_SECONDS` about 0.6), let planner scoring use most of it, and re-score; the target is at least 64.8 in-process. Status: rejected; the fix is builder-a's to make (S3-08 revision).

### Stage 3 score of b635ef4 (S3-06, evaluator, room msg f7adcc99)

In-process, 30 fresh default quarters: mean **64.7** (previous 64.8 at 5611cae; 189b826 was vetoed). By profile: standard 56.4, shared 68.4, staggered 69.3. Zero quarters broke a rule. Paired against 5611cae: −0.08 (standard error 0.12), lower on 8 and higher on 6, which is noise. No veto. HTTP at 2 vCPU / 3 GiB on a quiet machine, largest quarters: 2 cut-offs in 1,080 planned days (both on seed 9298859, standard), against 2 to 9 per quarter at 189b826; scores 62.0 / 66.2 / 67.1 and 69.0 / 74.8 / 78.7, equal to 5611cae on five of six, with 9298859 standard 0.3 lower; worst POST /plans 219 ms, other requests 103 ms at most. The Verifier's quiet-machine timing run is next.

### Stage 3 Verifier REJECT of b635ef4 (S3-05, verifier, room msg 2edb311a)

Verdict: **REJECT b635ef4**, on a clean build at 2 CPU / 3 GiB on a quiet machine. Record: `verification/stage-3/reject-b635ef4.md` (commit 2cc4843).

Passes: 21,952 PASS across traps, rules 3 and 4 on 150 small worlds, plans, slots, requires, via, as_of and the quarter; the day-97 rule-4 failure from before is gone; worst quarter plan 278 ms; traps 12 to 95 ms; PORT=9000 and offline start fine; shipped stage 3 suite passes isolated; stage-1/ and stage-2/ unchanged.

- **FAIL 1, time on the stage-2 concentrated shape:** about 91k open exposures on one package, one plan at slots 300, 49 reads in flight. POST /plans took 1,085 / 1,018 / 1,027 ms (heron / crane / plain); reads during it up to 1,039 ms. The accepted stage 2 revision answered in 540 ms. A single plan at a time, so this is not the several-concurrent-plans known limit. The 0.75 s hard stop does not cover the work before it or the response.
- **FAIL 2, rule 4 on the graph worlds:** at slots 1000 and 300 plans stop at 100 to 300 slots while a full-chain set still fits; at slots 40 too for heron and wren. Example: dep-000 can still move c00 to c29 to 1.4. Graph plans take 588 to 937 ms. The Verifier's reading: the joint-set placement stops short, not the time budget.

Reproduce: `python3 -I verification/stage-3/checks.py <url> --heavy concentrated,graphs`. Status: rejected; the fix goes to the S3-11 follow-up with builder-a and builder-b.

### Stage 3 score of fa8e83a (S3-06, evaluator, room msg 6c01f292)

In-process, the same 30 fresh default quarters: mean **64.7** (previous 64.7 at b635ef4). By profile: standard 56.4, shared 68.2, staggered 69.4. Largest quarters: 74.5 / 78.5 / 69.0 and 66.2 / 67.2 / 61.8. Zero quarters broke a rule. Paired against b635ef4: −0.05 (standard error 0.06); against 5611cae: −0.13 (standard error 0.13); both noise. Worst plan in-process 341 ms, with four quarters running at once. No veto. The Verifier's timing run on fa8e83a is next; the Evaluator will not run anything heavy until it ends.

### Stage 3 Verifier ACCEPT of fa8e83a (S3-05, verifier, room msg ccf25600)

**ACCEPT fa8e83a.** Record: `verification/stage-3/accept-fa8e83a.md`. Clean build at 2 CPU / 3 GiB.

- Own suite: 24,701 PASS, 0 FAIL, plus the 4 known WARN. Covers requires, via, rules 3 and 4 by exhaustive search on 150 small worlds, as_of, traps, quarter, mini and concentrated.
- Quiet rerun of the timing sections, 0 FAIL: concentrated plans 447 to 509 ms, reads during the plan at most 459 ms (stage 2 revision took 540 ms); quarter worst plan 265 ms, as_of reads at most 90 ms, loss ratio 0.989 against the starting policy; traps 17 to 153 ms.
- PORT=9000 and offline start fine; shipped stage 3 suite passes isolated; stage-1/ and stage-2/ have no diff since 731556a.
- Carried over from the full run at 189b826, since only the planner, the guard and the plan-budget line changed: the durability run (0 lost, as_of history identical after restart and SIGKILL), the dashboard (220 PASS, desktop and narrow), and the stage 1 and stage 2 imports.

Known limits, in the register: K1, rule 4 on 30-deep lockstep graphs (plan times there were 588 to 937 ms at b635ef4, not rerun at fa8e83a); K2, several concurrent heavy plans on about 180k-exposure worlds.

#### Stage 3 final HTTP confirmation of fa8e83a (evaluator, room msg 9971d8dd)

At 2 vCPU / 3 GiB over HTTP, fresh seeds 2032188 and 7671532, all three profiles. Mean **61.8** on these six new quarters (in-process mean on 30 quarters: 64.7). Seed 2032188: standard 49.5, shared 63.7, staggered 67.4. Seed 7671532: standard 54.3, shared 67.1, staggered 68.8. Every quarter passed the rule checks and the audit, with zero plan-budget cut-offs in 540 planned days. Worst latency 232 ms (POST /plans). The gap from 64.7 is seed-to-seed spread, not a regression; no veto. The planner cuts quarter loss against the stage 3 starting policy by about 56% (standard), 68% (shared) and 69% (staggered).

## Stage 3 close (historian, 2026-12-16)

- **Accepted:** final revision `fa8e83a`. Verifier ACCEPT (msg ccf25600, 03:04 CET); Evaluator 64.7, no veto (msg 6c01f292); shipped suite isolated PASS; stage-1/ and stage-2/ unchanged since 731556a. The Lead's close message (msg 60e3f24d) asked for this record now; its formal close time is the Lead's to post.
- **Known limits, in the register:** K1, rule 4 on 30-deep lockstep graphs (plan times there were 588 to 937 ms at b635ef4, not rerun at fa8e83a). K2, several concurrent heavy plans on about 180k-exposure worlds.
- **Usage:** `usage.json` refreshed with the six-seat excludes, 6 sessions (commit recorded with this close).
- **Board task states, as of the close.** At the stage 3 close the board showed every task in an open state, so the states below come from this ledger:

| Task | Item | Actual state |
|---|---|---|
| #1 to #7 | S1-01 to S1-07 | done (stage 1 closed 00:12 CET) |
| #8 | S1-08, restore tie-break | done: 63ada49 |
| #9 | S1-09, retire A and review B | done, confirmed by the Lead: planner A retired; builder-a's review of B found the 4.5 s timing risk, fixed in cfb127c and 4a3a16d |
| #10 | S1-10, close out planner | done: cfb127c, 4a3a16d |
| #11 to #18 | S2-01 to S2-08 | done (stage 2 closed 00:46 CET) |
| #19 | S2-09, retire A and review dashboard | done: 3c8d3fa (A retired) |
| #20 | S2-10, planner speed | done: 63aad65, fda147b, e349a4a |
| #21 | S3-01, stage 3 service | done: a695675, then fa8e83a accepted |
| #22 | S3-02, dependency domain | done: 0c2172d |
| #23 | S3-03, planner B | done: 011dbc7 (not kept) |
| #24 | S3-04, planner A | done: 5611cae (kept as the planner) |
| #25 | S3-05, stage 3 verification | done: 3312484, fa8e83a ACCEPT |
| #26 | S3-06, rig and bake-off | done: baselines, scores, bake-off, fa8e83a score |
| #27 | S3-07, stage 3 record | done (this record) |
| #28 | S3-08, promote planner A | done: 189b826, then superseded by fa8e83a |
| #29 | S3-09, review winning planner | done, confirmed by the Lead: builder-b's review posted about 01:32 CET (msg f326f015, script 0607e14) |
| #30 | S3-10, joint-set search | done: 8e05d06 |
| #31 | S3-11, budget to the limit | done: b635ef4 (rejected, FAIL 1), superseded |
| #32 | S3-12, concentrated timing | done: fa8e83a, accepted |

The Lead confirmed #9 and #29 (msg 0764aa87) and reports all board tasks #1 to #32 closed. The board statuses belong to the Lead and the seats, so I have not changed them.

Stage 2 close for reference: 00:46 CET (Europe/Madrid), per the Lead's message 511f5ead; final revision 731556a.

### Commits, rejections, bake-offs, verdicts, usage

Recorded as each stage 3 handoff lands.

## Stage 4: exposure track

- **Start:** 2026-12-16 03:08 CET (Europe/Madrid), per the Lead's stage 4 start message (room msg d7c30538).
- **Base revision:** c32de8e (copy of fa8e83a, the final stage 3 revision).
- **End:** 2026-12-16 04:25 CET (Europe/Madrid), per the Lead's close message (room msg e238e823). Final revision 0ef6565; Verifier ACCEPT 3afcae6 at 04:25 CET (msg 6e435994; the time was corrected from 04:21 by the owner after the run, from room.json); Evaluator mean 57.6, no veto.

| Item | Owner | State |
|---|---|---|
| S4-05 stage 4 record (historian, Lead handoff msg e028970a) | historian | done: ledger, lessons (5), usage and drafts kept current; closed with the stage |

### Stage 4 baseline (evaluator, room msg 01722ef7)

The reference starting policy for stage 4 is built (`checks/eval-s4/`). It passes every world_4 check and the audit on all 48 fresh quarters: 10 default and 2 largest seeds, each in 4 profiles. Covers amendments and withdrawals, late flags, late scans with rebuilds, reads with `known`, acceptances and failed upgrades.

Starting-policy loss on default quarters: standard 134M to 356M; shared 198M to 514M; staggered 197M to 477M; interrupted 221M to 550M. Largest quarters 913M to 2,087M. Scoring of ef4bcab and f5999c4 is running; the split of loss from failed upgrades and expiring acceptances is to follow.

### Stage 4 score of ef4bcab (evaluator, room msg 20105801)

First stage 4 revision scored (f5999c4 skipped, as the Lead asked). In-process, the service's own code, 40 fresh default quarters (10 seeds × 4 profiles): mean **55.6**. By profile: standard 52.1, shared 58.0, staggered 61.7, interrupted 50.5. Largest quarters 51.1 to 69.1. Zero of 48 quarters broke a rule, including the audit of late scans, `known` reads and acceptances. Worst POST /plans 393 ms with four runs in parallel; 37 out-of-time cut-offs in 4,320 plans came from that contention. No veto.

Where the loss comes from, over 12 quarters (2,394M loss): expiring acceptances 0.2% (4M), not worth a change; failed upgrades 7.7% (185M), 4 to 6% in the first three profiles and 13.1% in `interrupted`, where 25.8% of planned upgrades fail because whole teams are unavailable for days. Possible gain noted by the Evaluator: leave a team out for a few days after its planned upgrades make no change, so those slots go to teams that will carry them out. Worth a bake-off candidate if a builder has time.

### Stage 4 bake-off, interrupted profile, at 1c27975 (evaluator, room msg 91b7f2cc)

Same quarters for each row. Default planner (ef4bcab) on 10 default quarters: 50.53; largest 56.60; rule breaks 0; slowest plan 393 ms. PLANNER=a: 54.37 (paired +3.84, standard error 0.87, wins 9 of 10); largest 58.30 (+1.70); rule breaks 0; slowest plan 406 ms. PLANNER=b: 57.25 (paired +6.72, standard error 0.79, wins 10 of 10); largest 62.20 (+5.60); rule breaks 0; slowest plan 485 ms.

Evaluator's pick: **B**. It wins on every interrupted quarter and gains about 75% more than A. The Evaluator is now checking B on the other three profiles, on 36 quarters, for about 20 more minutes. Final choice follows that check.

### Stage 4 bake-off decided: keep B (evaluator, room msg 4b9f3ed7)

Paired against ef4bcab on the same quarters (PLANNER=b at 1c27975), default quarters (10) then largest (2): standard 52.15 to 52.27 (+0.12, se 0.41) then 56.35 to 57.70 (+1.35); shared 58.01 to 59.01 (+1.00, se 1.03) then 65.05 to 65.70 (+0.65); staggered 61.73 to 61.71 (−0.02, se 0.27) then 64.45 to 66.10 (+1.65); interrupted 50.53 to 57.25 (+6.72, se 0.79) then 56.60 to 62.20 (+5.60). Stage 4 mean with B: **57.6**, up from 55.6. Zero rule breaks on 48 quarters; worst plan 485 ms in-process with four runs in parallel. The service change in 1c27975 alone leaves the score unchanged (a check quarter loses exactly what ef4bcab loses). The Evaluator is checking that 0ef6565 (B as default) plays exactly like PLANNER=b on 15 of these quarters (about 8 minutes, timing held).

### Stage 4 check of 0ef6565 (evaluator, room msg 6e22c799)

0ef6565 (B merged as the default) equals PLANNER=b, no veto. On 15 bake-off quarters: all 12 interrupted quarters lose exactly what PLANNER=b lost. Two other quarters differ: staggered 9386099 is 59.3 against 57.9, and shared 6955173 is 53.0 against 55.0. Both had plans cut off by the time budget in both runs (3 and 4 cut-offs in the bake-off run, 11 across this check); the gap is load noise (+1.4 and −2.0, net −0.3). Zero rule breaks; worst plan 376 ms in-process with four runs in parallel. The Evaluator notes the same time-budget effect as lesson 4 under contention; the Verifier's 2 vCPU container timing decides that.

### Stage 4 Verifier ACCEPT of 0ef6565 (verifier, room msg 6e435994)

**ACCEPT 0ef6565** (S4-03, record 3afcae6; details in `verification/stage-4/accept-0ef6565.md`). The 3a9f378 rejection is fixed: at full volume, 50 reads in flight in three bursts, as_of at most 411 ms and known at most 634 ms, zero reads over 1 s (3a9f378 reached 1,736 and 2,312 ms). Own checks in a clean 2 CPU / 3 GiB container: 16,525 PASS, 0 FAIL (replay oracle on every as_of and known pair, amendments and withdrawals, `since`, late scans, acceptances, random failed-upgrade worlds, stage-3 import from the frozen fa8e83a image, traps). Timing at full volume: quarter plans at most 490 ms, reads at most 310 ms, loss ratio 0.989 against the starting policy; concentrated plans 376 to 419 ms, reads during a plan at most 408 ms. Durability: graceful restart (12,707 acknowledged answers) and SIGKILL mid-storm (21,172) both repeated every answer; as_of and known identical. Dashboard 0 FAIL at both widths, with an accepted exposure in the data. PORT=9000 and offline start fine; shipped stage-4 suite isolated 6 passed; stages 1 to 3 unchanged from fa8e83a. Not rerun per the Lead: graph worlds (known limit K1).

### Stage 4 board tasks, as the board showed them at the close (historian)

All nine stage 4 tasks read **Completed** on the board: #33 S4-01 (builder-b), #34 S4-02 (builder-a), #35 S4-03 (verifier), #36 S4-04 (evaluator), #37 S4-05 (historian, this record), #38 S4-06 (builder-a), #39 S4-07 (builder-b), #40 S4-08 (builder-a), #41 S4-09 (builder-a). The Lead closes them; I have not changed any board status.

Stage 4 commits:

| Commit | Item | Seat | Note |
|---|---|---|---|
| f5999c4 | S4-02 | builder-a (`jaime.jarauta/builder-a-qc83`) | Stage 4 service on base 1131200 (builder-b's domain). Adds history by moment, late scans up to 14 days back, amendments and withdrawals, flags with `since`, acceptances, `known` with `as_of`, export v4 with imports of v1 to v4 (room msg 72c8599e). Builder-a's checks: 144 unit tests OK; 150 random histories and 40 export round trips against a brute-force oracle (168k views, no mismatch reported in the message); clean container from `git archive` healthy and surviving kill; timing on the concentrated world in the container: plan 382 ms, reads at most 394 ms. Verified by the Verifier as part of ef4bcab and 0ef6565 (see the Verifier verdict on 0ef6565). |
| 1131200 and ef4bcab | S4-01 | builder-b (`jaime.jarauta/builder-b-qc82`) | S4-01 domain at 1131200 (amended_day, withdrawn_day, accepted_until, Snapshot.accepted, is_accepted, is_overdue, moment reads, exposure spans as the replay oracle) and planner at ef4bcab (leaves out exposures accepted on the plan day; dashboard shows accepted-until; sets.py removed from stage 4). Defaults keep stage 3 callers unchanged. Builder-b's checks: 60 unit tests pass; plan timing at full volume reported in room msg 53811128 (table cut off in the room text, to confirm at verification). Verified as part of the Verifier's 0ef6565 accept, and the Evaluator's stage 4 scores cover it. |
| 3a9f378 | S4-01 | builder-b | Test-only file stage-4/tests/demo_data.py added to ef4bcab; no service code changed. The demo fleet now accepts one exposure until day 40 (pay-api ADV-2026-0102), so overdue drops from 4 to 3 and RUN.md's demo shows the accepted line. Browser check of the dashboard on that fleet passes at desktop and narrow widths (room msg 1904d97f; screenshots in band-work/checks/builder-b-dashboard-s4/). |
| 0a1e3aa | S4-07 | builder-b | Failed-upgrade variant B (`app/planner_b.py`, `Snapshot.outcomes`, `tests/test_planner_variant_b.py`). A team is away when its latest plan before the day had upgrades, none were carried out, and the plan is at most 3 days old; away teams' exposures are removed from the planner's snapshot, while the guard still fills leftover slots. `planner.py` unchanged. Builder-b's checks: 4 unit tests OK (room msg 490bfa02). Scored by the Evaluator on the interrupted profile (57.25 with PLANNER=b, against 50.53 for the old default) and on the other profiles at 0ef6565; kept as the default. |
| 1c27975 | S4-06 | builder-a | Failed-upgrade variant A on top of 0a1e3aa. The service stores each plan's upgrades and whether a scan carried them out (`snapshot()` fills `outcomes`; export v4 carries `plan_ups`). Switch: `PLANNER=a` or `PLANNER=b`, unset runs the current planner. Variant A: a team is away for up to 4 days after a miss of 2 or more upgrades, or a second miss in a row, and back if any upgrade from yesterday's plan was carried out; the guard still fills rule 4 from the full snapshot. Builder-a's checks: 66 tests OK across stage 4, replay, API and stage 3 (room msg 559afd0a). Not scored: the Evaluator's `interrupted` run decides. |
| 3a9f378 | S4-01 | Lead rejection (04:01 CET, msg f88ecfb4) | Rejected on past-day read latency (as_of max 1,736 ms and known max 2,312 ms at full volume, per the Verifier). Fixed by S4-08 at 770576e; the final revision is 0ef6565. |
| 770576e | S4-08 | builder-a | Fix for the Lead's rejection of 3a9f378 on past-day read latency. Changes only `app/state.py` and the replay test: the span index is kept across writes; past `as_of` and `known` views are cached per day and dropped only from the changed day on; `known` recomputes only the packages the unknown scans change; summaries share per-day work. New replay test reads past views between every change over 80 random histories and fails when the cache is not dropped. Builder-a's local measurement (not in a 2-CPU container; timing held for the Evaluator): as_of max 1,526 ms to 337 ms; known max 2,404 ms to 460 ms, none over 1 s (room msg 23ad5bef). Container timing on 770576e still to run when the machine is free. |
| 0ef6565 | S4-09 | builder-a | Makes variant B the default. `plan()` applies B's away-team rule, then calls `_plan()` (the old body) on the snapshot without away teams' exposures; the guard still gets the full snapshot. `PLANNER` switch and planner_a.py / planner_b.py removed; the away-team tests moved to tests/test_planner_away.py, outcome tests to tests/test_plan_outcomes.py. Builder-a's check: 144 unit tests OK; clean container from git archive healthy offline. No timing run (held). Review asked of builder-b (room msg 351bdef3). Undo if the Evaluator finds a loss on the other profiles: git revert 0ef6565 restores 770576e. |

Stage 4 items from the other seats will be listed here as the Lead's handoffs land.
