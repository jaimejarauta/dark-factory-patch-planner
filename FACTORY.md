# Factory (draft)

Draft written during stage 3. The closing pass updates stage 3 and stage 4 figures and the final spend.

## Seats

| Seat | Harness | Model | What it owns |
|---|---|---|---|
| lead | Claude Code | claude-sonnet-5-5 | Stage plans, handoffs, stage gates and closes |
| builder-a | Claude Code | claude-opus-5-5 | Service core and API, planner variant A, stage service folders |
| builder-b | Claude Code | claude-opus-5-5 | Domain modules, planner variant B, dashboards |
| verifier | Claude Code | claude-opus-5-5 | Checks and acceptance of each stage's service |
| evaluator | Claude Code | claude-opus-5-5 | Rig, baselines, bake-offs, HTTP scores, vetoes |
| historian | Claude Code | claude-haiku-5-5 | Ledger, lessons, usage, closing documents |

The harness column is from the usage logs, which record Claude Code sessions for all six seats. The historian's receiver is a Band pull lease; the other seats' receivers are not verified in this draft.

## How work flows

1. The lead dispatches each stage with its spec, its base revision and one handoff per seat.
2. Builders work in their own folders and commit only their own paths. The lead decides what each stage closes on.
3. The evaluator scores every revision on fresh seeds, in-process first and then over HTTP at 2 vCPU / 3 GiB. A revision that lowers the measured score is vetoed.
4. The verifier runs its own checks on the committed revision and accepts or rejects it.
5. The historian records each commit with its room message, seat and item, and posts a stage report at the gate.
6. The lead closes a stage, and the stage folder is frozen once the next spec is opened.

## How bad work was caught

Every rejection below is from the ledger, with its fix or its open state.

| Stage | Commit | Caught by | What was wrong | Fix |
|---|---|---|---|---|
| 1 | 9bb9166 | evaluator veto | A planner tie-break change lowered the measured score (47.9 against 50.3) | Restored to newest-version-wins at 63ada49. Closed. |
| 1 | c38c7db | lead's stage-gate note | The service returned HTTP 505 to an HTTP/2.0 request | Fixed in ff1eb71, accepted by the verifier. |
| 3 | 189b826 | verifier FAIL 1 and evaluator veto | Plan time budget cut off set searches under load, lowering the score (64.3 against 64.8) | Fixed in b635ef4 (S3-11): budget measured from request start; score 64.7, no veto. |
| 3 | b635ef4 | verifier REJECT (2cc4843) | One concentrated plan took over 1 s (1,085 ms), and rule 4 stopped short on graph worlds | S3-12 fa8e83a: scoring deadline checked inside the one-package pass; Verifier ACCEPT. Graph rule-4 gap kept as known limit K1. |
| 4 | 3a9f378 | Lead rejection | Past-day `as_of` and `known` reads too slow once history grew (as_of max 1,526 ms, known max 2,404 ms in builder-a's local check) | S4-08 770576e: span index kept across writes, past views cached per day. Lesson 5 added. |

Bake-offs were decided on measured loss. Stage 4: planner B, failed-upgrade variant, won on interrupted (57.25 against 54.37 for A and 50.53 for the old default); kept B and made it the default (0ef6565) after the other three profiles showed no loss. Stage 1: planner B won over A. Stage 2: a near-tie, B kept. Stage 3: planner A won on all 30 default quarters (64.8 against 24.0 for B), then A's budget was fixed.

## Lessons

See `LESSONS.md`. Five rules so far, from the rejections above: score every revision on inputs the builder did not tune against; reject unsupported protocol versions with a client error, not a server error; size a time budget from measurements at the real limit; do not let a time budget switch to a weaker answer under load. Time reads at the full accumulated history, after the last write, under parallel load.

## Time and spend per stage

All times are CET (Europe/Madrid). Stage 1: started 23:32 on 2026-12-15, closed 00:12 on 2026-12-16, about 40 minutes. Stage 2: started 00:13, closed 00:46, about 33 minutes. Stage 3: started 00:46, closed 03:07 CET. Stage 4: started 03:08 CET, closed 04:25 CET (on 0ef6565), 77 minutes by the Lead's times. Per-seat time within the stage is not recorded.

Usage at the stage 4 close, from `usage.json` (six seat sessions; the log is per model, not per seat):

- Opus 5.5 (4 seat sessions: builder-a, builder-b, verifier, evaluator): 1,990,127 output tokens; 476,950,997 cache-read tokens; 5,768,956 cache-write tokens.
- Sonnet 5.5 (lead): 108,088 output tokens; 112,655,387 cache-read tokens.
- Haiku 5.5 (historian): 132,508 output tokens; 71,797,592 cache-read tokens.

The stage 1 per-seat output figures are kept for reference (recorded at the stage 1 close): lead 28,331; builder-a 115,700; builder-b 100,498; verifier 105,032; evaluator 46,662; historian 27,697.

Dollar spend per seat is unavailable: `band usage agents --json` returns one unattributed row for all sessions, and `harness usage` reports tokens only. The closing pass refreshes the totals.
