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

None recorded yet.

### Verdicts

- Verifier: pending (S1-05)
- Evaluator: pending (S1-06)

### Usage and spend

Pending the stage gate: usage file and per-seat spend (`band usage agents --json`) to be written at close.
