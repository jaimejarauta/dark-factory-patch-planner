# Ledger

Historian record. Times are CET (Europe/Madrid, UTC+1) unless stated otherwise.

## Stage 1: exposure track

- **Start:** 2026-12-15 23:32 CET (Lead's task dispatch, per handoff S1-H). The Lead's stage-start message gives 23:34 CET; the record uses the dispatch time as the earlier of the two.
- **Base revision:** 759b302 ("mandates").
- **End:** pending.

### Items

| Item | Work | Seat | Status |
|---|---|---|---|
| S1-01 | core/API | builder-a (`jaime.jarauta/builder-a-qc83`) | pending |
| S1-02 | domain | builder-b (`jaime.jarauta/builder-b-qc82`) | pending |
| S1-03 | planner variant B | builder-b | pending |
| S1-04 | planner variant A | builder-a | pending |
| S1-05 | verification | verifier (`jaime.jarauta/verifier-qc85`) | pending |
| S1-06 | rig and bake-off | evaluator (`jaime.jarauta/evaluator-qc87`) | pending |
| S1-07 | record keeping | historian (`jaime.jarauta/historian-qc84`) | in progress |

### Commits

Commits are added as they land, with the room message that asked for each, the seat that made it and its item id.

| Commit | Room message | Seat | Item |
|---|---|---|---|
| 94a0060 | S1-B handoff, msg 6b07c247 | builder-b (`jaime.jarauta/builder-b-qc82`) | S1-02 domain module |
| 33d535e | S1-B handoff, msg 6b07c247 | builder-b | S1-03 planner variant B, first revision (room msg fe70f33d) |
| c38c7db | S1-A handoff, msg 4b0fb473 | builder-a (`jaime.jarauta/builder-a-qc83`) | S1-01 service core and API (room msg 921f9cb9) |
| 08ffd72 | S1-A handoff, msg 4b0fb473 | builder-a | S1-04 planner variant A, first revision, on top of ff1eb71 (room msg bd1c3603; builder-a's own simulator, not scored by the evaluator yet) |
| 63ada49 | S1-08 handoff, msg 84351fce | builder-b | S1-08 restore newest-version tie-break in planner B (answers veto msg 111f8120) |

### Rejections

- **9bb9166, planner B tie-break change (evaluator veto, room msg 111f8120).** Changed ties to the oldest version. Measured mean 47.9 against 50.3 for 33d535e on six fresh seeds, and 58.3 against 60.6 on the largest quarter. The evaluator asked builder-b to restore newest-version-wins. Restored at 63ada49 (S1-08, builder-b, answering room msg 111f8120 and Lead handoff S1-08 msg 84351fce; builder-b's confirmation msg 5b2f13b1). The rejection is closed.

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

Scoring: 100 × (baseline − service loss) / baseline, clipped to 0..100. A rule break, a response after 1 s, or a misreport scores 0. The rig and reference live in `checks/eval-s1/`, which is not part of the result repository. Still pending: the service's HTTP scores and worst latency by endpoint.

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

Final (evaluator, room msg cd734326): cfb127c is final with no constant changes. Commit S1-10 (builder-b, answering Lead handoff msgs fa10c27e and d8ffe4f1, and builder-a review msg 90cb73c4) adds the policy in `app/planner.py` with release segments, and removes `planner_b.py`. Score in-process: 51.1 (previous 7b143cd: 51.1), identical loss on all 12 quarters. Largest 61.0 / 64.3. Worst plan 10 ms on this Mac. Worst-case one-package plan drops from 4.5 s to 0.19 s. HTTP confirmation at 2 vCPU / 3 GiB is pending the Verifier's end-of-run post.

Speed revision (evaluator, room msg acbee1e6): commit 4a3a16d (S1-10, builder-b, answering Lead handoff msg fa10c27e, evaluator verdict msg ed884dd5, builder-a re-time msg 502487e5) caches cost factors and precomputes segment versions. Plans identical to 7b143cd. Score in-process: 51.1 (previous cfb127c: 51.1), losses identical on all 12 quarters, largest 61.0 / 64.3. HTTP confirmation at 2 vCPU / 3 GiB pending the Verifier's heavy-run end.

Earlier verdict: fold in cand_lik only. The evaluator will score the folded revision when committed; candidate files are in `checks/eval-s1/cands/b1`, outside this repository.

### Verdicts

- Verifier: ACCEPTED 4a3a16d (S1-05). Shipped isolated suite passed; the Verifier's own suite reported 0 FAIL. Recorded from the Lead's message e2409cf8.
- Evaluator: pending (S1-06)

### Usage and spend

Recorded from `result/usage.json`, run with 20 `--exclude` ids. The six seat session ids came from the Lead (room msg e34e8eec): lead c5bb9417, builder-a f67613c3, builder-b 7447074e, verifier a2347659, evaluator 42a052c3, historian c6f3b07c. The run reports `from 6 session(s)`.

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
