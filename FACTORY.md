# Factory

## Seats

| Seat | Harness | Model | What it owns |
|---|---|---|---|
| lead | Claude Code | claude-sonnet-5-5 | Stage plans, handoffs, stage gates and closes |
| builder-a | Claude Code | claude-opus-5-5 | Service core and API, planner variant A, stage service folders |
| builder-b | Claude Code | claude-opus-5-5 | Domain modules, planner variant B, dashboards |
| verifier | Claude Code | claude-opus-5-5 | Checks and acceptance of each stage's service |
| evaluator | Claude Code | claude-opus-5-5 | Rig, baselines, bake-offs, HTTP scores, vetoes |
| historian | Claude Code | claude-haiku-5-5 | Ledger, lessons, usage, closing documents |

The harness column is from the usage logs, which record Claude Code sessions for all six seats. The historian's receiver is a Band pull lease; the other seats' receivers were not recorded.

## How work flows

1. The lead dispatches each stage with its spec, its base revision and one handoff per seat.
2. Builders share the stage folder, each owning set files, and commit only their own paths. The lead decides what each stage closes on.
3. The evaluator scores every revision on fresh seeds, in-process first and then over HTTP at 2 vCPU / 3 GiB. A revision that lowers the measured score is vetoed.
4. The verifier runs its own checks on the committed revision and accepts or rejects it.
5. The historian records each commit with its room message, seat and item, and posts a stage report at the gate.
6. The lead closes a stage, and the stage folder is frozen once the next spec is opened.

## How bad work was caught

Every rejection below is from the ledger, with its fix or its open state.

| Stage | Commit | Caught by | What was wrong | Fix |
|---|---|---|---|---|
| 1 | 9bb9166 | evaluator veto | A planner tie-break change lowered the measured score (47.9 against 50.3) | Restored to newest-version-wins at 63ada49. Closed. |
| 1 | c38c7db | verifier REJECT | The service returned HTTP 505 to an HTTP/2.0 request | Fixed in ff1eb71, accepted by the verifier. |
| 3 | 189b826 | verifier FAIL 1 and evaluator veto | Plan time budget cut off set searches under load, lowering the score (64.3 against 64.8) | Fixed in b635ef4 (S3-11): budget measured from request start; score 64.7, no veto. |
| 3 | b635ef4 | verifier REJECT (2cc4843) | One concentrated plan took over 1 s (1,085 ms), and rule 4 stopped short on graph worlds | S3-12 fa8e83a: scoring deadline checked inside the one-package pass; Verifier ACCEPT. Graph rule-4 gap kept as known limit K1. |
| 4 | 3a9f378 | verifier REJECT | Past-day `as_of` and `known` reads too slow once history grew (as_of max 1,736 ms, known max 2,312 ms in a 2 CPU container with 50 reads in flight) | S4-08 770576e: span index kept across writes, past views cached per day. Lesson 5 added. |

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

Dollar spend per seat is unavailable: `band usage agents --json` returns one unattributed row for all sessions, and `harness usage` reports tokens only.

## Added after the run by the owner

The sections below were written by the team owner after the run, as the guide asks (README.md and FACTORY.md are written by the team). Nothing under stage-N/ was changed.

### Design choices and why

- **Six seats, each with work no other seat can do.** The lead only splits, gates and closes and never writes code, so the stage record stays honest. Two builders share a stage folder and each commits only its own paths. The verifier writes tests from the spec alone. The evaluator builds a measurement rig from the stage's executable material. The historian keeps the record and nothing else, on the cheapest model.
- **The evaluator rig, because the score is a loss on simulated quarters.** It scores every revision on fresh seeds against the stated baseline and can veto a change. It caught a tie-break change in stage 1 that looked like a tidy-up and lost 2.4 points (47.9 against 50.3).
- **Bake-off only where a number decides.** Two builders each deliver a planner; the evaluator keeps the better one and the other builder reviews it. Everything else is built once. Running two builds of everything would have doubled cost for no measurable gain.
- **Verifier checks the way a hidden test would.** Parallel requests, restart, one-second limits at full data size, and what the service reports against what it was sent. Its rejections cover an HTTP 505 on an unsupported version, a plan over 1 s, slow past-day reads at full history, and a time budget that weakened the answer under load.
- **Clean room.** No seat mines the shipped tests; the planner uses only fields the spec defines. A stage's simulator is opened only when that stage starts.
- **Clean seat config.** Seats ran under their own config directory with no global instructions, memory, hooks or extra plugins, so no human input reaches the room unseen. All standing instructions are in `mandates/`.
- **Generic mandates.** None names a path, field, code or any word from the task. A team building something else could reuse them unchanged; only the pasted task changes.
- **Lessons file starts empty.** One generic rule per rejection, read by every seat before taking an item. Five rules were written during the run.
- **Left out on purpose.** A local open-weight model for the builders: it would compete with the checks for CPU on one Mac and its spend does not show in `usage.json`.

### What we tried before the submitted run, and what failed

Three practice runs on the toy track (about a day, not submitted). Each failure became a rule in the mandates or a script.

| Run | What happened | Change |
|---|---|---|
| Practice 1, 14 Dec, all four stages in 32 min | The lead could not name the room it created; per-seat usage was not recorded; a stage 1 server crashed on deeply nested JSON; the README and room export were missing at the end | The owner creates and names the room; the historian runs `harness usage` at every gate; the verifier's attack list covers valid but extreme bodies; closing checklist added |
| Practice 2, 15 Dec | Stage 1 passed (131 own checks, 8 of 8 shipped), then nothing happened: stages had been dispatched one at a time by an operator session that ended, and five of six seat windows died with it. No ledger update after the verdict, no usage file | The real run uses one dispatch for all stages; the lead advances by itself and posts a heartbeat every 10 min; a recovery procedure and `scripts/liveness.sh` were written |
| Practice 3, 15 Dec, stages 1-2 and closing in 15 min | Passed. The verifier rejected a stage 1 build that answered unlisted HTTP methods with 501. `harness usage` counted old sessions; the ledger kept a stale "Pending" line; times had no time zone | Exact-handle dispatch; session count must equal seats; the historian reconciles ledger and board before the last commit; `closing_check.sh` flags "Pending"; explicit time zone required |
| Cause of practice 2 and 3 seat deaths | Seats started from the VS Code terminal died when the editor quit | `work/start_seats.sh` starts tmux under launchd; seats survive editor and session restarts |

### Measured time and spend (submitted run)

All times CET. Kickoff 23:32 on 15 Dec, final report 04:27 on 16 Dec: **4 h 55 min** of wall time, no human message after the kickoff.

| Stage | Start | End | Minutes |
|---|---|---|---|
| 1 | 23:32 | 00:12 | 40 |
| 2 | 00:13 | 00:46 | 33 |
| 3 | 00:46 | 03:07 | 141 |
| 4 | 03:08 | 04:25 | 77 |

Stage 3 took the longest: it holds the time-budget rejection and the one-plan-over-one-second rejection (see "How bad work was caught"). All four stages were claimed by the shipped suites in isolated mode.

Work in the result repo: 177 commits by seat. historian 97, verifier 30, builder-b 23, builder-a 19, lead 6, owner 2 (mandates commit and room export). The two builders carry the service code; the historian's commits are record keeping.

Tokens from `usage.json` (six seat sessions, one per seat; the file is per model, not per seat; dollars per seat are unavailable because `band usage agents` returns one unattributed row):

| Model | Seats | Output tokens | Cache-read tokens |
|---|---|---|---|
| claude-opus-5-5 | builder-a, builder-b, verifier, evaluator | 1,990,127 | 476,950,997 |
| claude-sonnet-5-5 | lead | 108,088 | 112,655,387 |
| claude-haiku-5-5 | historian | 132,508 | 71,797,592 |

Opus carries 89% of output tokens, the lead 5%, the historian 6%. Cache reads dominate input because each seat keeps a long session open for five hours.
