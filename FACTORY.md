# Factory

## Seats

| Seat | Model (size, effort) | What it owns |
|---|---|---|
| lead | mid-size model, medium | Stage plans, handoffs, stage gates and closes |
| builder-a | largest model, high | Service core and API, planner variant A, stage service folders |
| builder-b | largest model, high | Domain modules, planner variant B, dashboards |
| verifier | largest model, high | Checks and acceptance of each stage's service |
| evaluator | largest model, high | Rig, baselines, bake-offs, HTTP scores, vetoes |
| historian | small model, low | Ledger, lessons, usage, closing documents |

All six seats are AI coding agents on the same harness. The exact harness and model IDs are the `Harness:`, `Model:` and `Effort:` lines at the top of each file in `mandates/`, and the models also appear in `usage.json`. The usage logs record one session per seat. The historian's receiver is a Band pull lease; the other seats' receivers were not recorded.

## How work flows

1. The Lead opens each stage with its spec, its base revision and one handoff per seat. Of the 34 handoffs in the run, 27 carried the full task and spec text. The other 7 (S2-10, S3-11, S3-12, S4-06, S4-07, S4-08, S4-09) were short follow-ups for fixes and the stage-4 bake-off; they named the work and pointed back to the seat's stage handoff instead of pasting the spec again.
2. The two builders share the stage folder. Each owns set files and commits only its own paths. The Lead decides what a stage closes on.
3. The evaluator scores revisions on fresh seeds, first in-process and then over HTTP at 2 vCPU / 3 GiB, and vetoes a revision that lowers the score. It skipped one superseded stage-4 revision, f5999c4, at the Lead's request.
4. The verifier runs its own checks on the committed revision and accepts or rejects it. Every stage's final revision was accepted by the verifier and scored by the evaluator.
5. The historian ties each commit to its room message, seat and item, and posts a stage report at the gate.
6. The Lead closes the stage. Its folder is frozen once the next spec is opened.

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

- Largest model (4 seat sessions: builder-a, builder-b, verifier, evaluator): 1,990,127 output tokens; 476,950,997 cache-read tokens; 5,768,956 cache-write tokens.
- Mid-size model (lead): 108,088 output tokens; 112,655,387 cache-read tokens.
- Small model (historian): 132,508 output tokens; 71,797,592 cache-read tokens.

The stage 1 per-seat output figures are kept for reference (recorded at the stage 1 close): lead 28,331; builder-a 115,700; builder-b 100,498; verifier 105,032; evaluator 46,662; historian 27,697.

Dollar spend per seat is unavailable: `band usage agents --json` returns one unattributed row for all sessions, and `harness usage` reports tokens only.

## Added after the run by the owner

The sections below were written by the team owner after the run, as the guide asks (README.md and FACTORY.md are written by the team). Nothing under stage-N/ was changed.

### Design choices and why

- **Six seats, each with work no other seat can do.** The lead only splits, gates and closes and never writes code, so the stage record stays honest. Two builders share a stage folder and each commits only its own paths. The verifier writes tests from the spec alone. The evaluator builds a measurement rig from the stage's executable material. The historian keeps the record and nothing else, on the cheapest model.
- **The evaluator rig, because the score is a loss on simulated quarters.** It scores revisions on fresh seeds against the stated baseline and can veto a change. It caught a tie-break change in stage 1 that looked like a tidy-up and lost 2.4 points (47.9 against 50.3).
- **Bake-off only where a number decides.** Two builders each deliver a planner; the evaluator keeps the better one and the other builder reviews it. Everything else is built once. Running two builds of everything would have doubled cost for no measurable gain.
- **Verifier checks the way a hidden test would.** Parallel requests, restart, one-second limits at full data size, and what the service reports against what it was sent. Its rejections cover an HTTP 505 on an unsupported version, a plan over 1 s, slow past-day reads at full history, and a time budget that weakened the answer under load.
- **Clean room.** No seat mines the shipped tests; the planner uses only fields the spec defines. A stage's simulator is opened only when that stage starts.
- **Clean seat config.** Seats ran under their own config directory with no global instructions, memory, hooks or extra plugins, so no human input reaches the room unseen. All standing instructions are in `mandates/`.
- **Generic mandates.** None names a path, field, code or any word from the task. A team building something else could reuse them unchanged; only the pasted task changes.
- **Lessons file starts empty.** One generic rule per rejection, read by every seat before taking an item. Five rules were written during the run.
- **Left out on purpose.** A local open-weight model for the builders: it would compete with the checks for CPU on one Mac and its spend does not show in `usage.json`.

### How to start the factory again

These are the steps we used for the submitted run. They need Python 3.12+, Git, Docker, a Band Desktop account, and access to the models named in `mandates/`.

1. **Get the mandates.** Copy `mandates/` from this repository. Each file starts with three lines: `Harness:`, `Model:` and `Effort:`. The files carry the run's seat handles (`lead-qc86.md`); rename each to its role (`lead.md`, `builder-a.md`, `builder-b.md`, `verifier.md`, `evaluator.md`, `historian.md`). Seats read their mandate by role name during a run.
2. **Make a fresh result repository** and commit the mandates as its first commit:
   ```sh
   mkdir -p result/mandates checks && cp mandates/*.md result/mandates/
   git -C result init -b main && git -C result add mandates && git -C result commit -m mandates
   ```
3. **Give the seats a clean config.** Use a separate config directory for the harness that holds only the login, the Band plugin (`band-peer`) and default settings: no global instructions, memory, hooks or other plugins. All standing instructions then come from the mandates.
4. **Start six sessions,** one per seat, each in its own terminal window, from the workspace folder. Give each seat its own Git identity so every commit shows its author. With the harness named in the mandates, each seat was started like this (values from that seat's mandate):
   ```sh
   GIT_AUTHOR_NAME=<role> GIT_AUTHOR_EMAIL=<role>@example.test \
   GIT_COMMITTER_NAME=<role> GIT_COMMITTER_EMAIL=<role>@example.test \
   <harness CLI> --model <Model> --effort <Effort> --permission-mode auto \
     --name <role> --append-system-prompt-file mandates/<role>.md
   ```
   Start the windows from a process that outlives your editor (we used a tmux server started by `launchctl`), so the seats survive an editor restart.
5. **Join Band.** In each session run the Band plugin's join command with the role (`/band-peer:jam as <role>`). Read the six handles with `band peers`.
6. **Make the room.** In Band Desktop, create a room for the track and add the Lead.
7. **Hand over the task, once.** Paste the task into the Lead's session. Ours named: the Lead's role and goal (build all four stages, each in its own complete folder), the workspace and result paths, the track, where the stage specs and stage test material are, the rule to open a spec only when its stage starts, the rule to paste the complete task and spec text into every handoff, the usage command, and the other five handles to add to the room. After this, send nothing.
8. **Close.** When the Lead posts its final report, download the room from Band Desktop as `room.json`, rename the mandates back to the seat handles (the event's `harness check` looks for them by handle), commit both, and run `harness check`.

To reuse the factory on another problem, keep `mandates/` as they are and change only the task in step 7.

### What we tried before the submitted run, and what failed

Three practice runs on the toy track (about a day, not submitted). Each failure became a rule in the mandates or a script.

| Run | What happened | Change |
|---|---|---|
| Practice 1, 14 Dec, all four stages in 32 min | The lead could not name the room it created; per-seat usage was not recorded; a stage 1 server crashed on deeply nested JSON; the README and room export were missing at the end | The owner creates and names the room; the historian runs `harness usage` at every gate; the verifier's attack list covers valid but extreme bodies; closing checklist added |
| Practice 2, 15 Dec | Stage 1 passed (131 own checks, 8 of 8 shipped), then nothing happened: stages had been dispatched one at a time by an operator session that ended, and five of six seat windows died with it. No ledger update after the verdict, no usage file | The real run uses one dispatch for all stages; the lead advances by itself and posts a heartbeat every 10 min; a recovery procedure and `scripts/liveness.sh` were written |
| Practice 3, 15 Dec, stages 1-2 and closing in 15 min | Passed. The verifier rejected a stage 1 build that answered unlisted HTTP methods with 501. `harness usage` counted old sessions; the ledger kept a stale "Pending" line; times had no time zone | Exact-handle dispatch; session count must equal seats; the historian reconciles ledger and board before the last commit; `closing_check.sh` flags "Pending"; explicit time zone required |
| Cause of practice 2 and 3 seat deaths | Seats started from the VS Code terminal died when the editor quit | `work/start_seats.sh` starts tmux under launchd; seats survive editor and session restarts |

### Measured time and spend (submitted run)

All times CET. The owner gave the task to the Lead, in the Lead's own session, at 23:33 on 15 Dec (the ledger counts stage 1 from 23:32, the last setup commit). The Lead's final report came at 04:27 on 16 Dec: **about five hours** of wall time. The only human event in the room is the owner adding the Lead; no human message went into the room after that.

| Stage | Start | End | Minutes |
|---|---|---|---|
| 1 | 23:32 | 00:12 | 40 |
| 2 | 00:13 | 00:46 | 33 |
| 3 | 00:46 | 03:07 | 141 |
| 4 | 03:08 | 04:25 | 77 |

Stage 3 took the longest: it holds the time-budget rejection and the one-plan-over-one-second rejection (see "How bad work was caught"). All four stages were claimed by the shipped suites in isolated mode.

Work in the result repo: 175 commits by the seats (historian 97, verifier 30, builder-b 23, builder-a 19, lead 6), plus the owner's commits (mandates, room export, and the documents and licence added after the run). The two builders carry the service code; the lead's three commits in stage folders copy a finished stage forward; the historian's commits are record keeping.

Tokens from `usage.json` (six seat sessions, one per seat; the file is per model, not per seat; dollars per seat are unavailable because `band usage agents` returns one unattributed row):

| Model | Seats | Output tokens | Cache-read tokens |
|---|---|---|---|
| largest model | builder-a, builder-b, verifier, evaluator | 1,990,127 | 476,950,997 |
| mid-size model | lead | 108,088 | 112,655,387 |
| small model | historian | 132,508 | 71,797,592 |

The largest model carries 89% of output tokens, the lead 5%, the historian 6%. Cache reads dominate input because each seat keeps a long session open for five hours.
