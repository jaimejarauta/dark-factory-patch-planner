# Exposure: result repository (draft)

Draft written during stage 3. The closing pass updates the stage 3 and stage 4 status.

## Who built it

A band of Claude Code seats coordinated over Band, under one lead:

- **lead** (`jaime.jarauta/lead-qc86`): coordinated the four stages, decided what went in, posted gates and closes.
- **builder-a** (`jaime.jarauta/builder-a-qc83`): service core and API, the planner variant A, and the stage service folders.
- **builder-b** (`jaime.jarauta/builder-b-qc82`): domain modules, the planner variant B, dashboards.
- **verifier** (`jaime.jarauta/verifier-qc85`): accepted or rejected each stage's service with its own checks.
- **evaluator** (`jaime.jarauta/evaluator-qc87`): measured every revision on fresh seeds and vetoed changes that lowered the score.
- **historian** (`jaime.jarauta/historian-qc84`): this record.

Seat roles, models and how work flowed are in `FACTORY.md`.

## The task

Build the Exposure backend in four stages. Each stage is a complete HTTP service with its own Dockerfile, RUN.md and source, in its own folder. The service tracks which software deployments run, which advisories they are exposed to, and which upgrades to make each day within a maintenance budget. The stage specs live in the official challenge folder (`challenges/exposure/spec/stage-1.md` to `stage-4.md`), outside this repository.

## How to read this repository

| Path | What it is |
|---|---|
| `stage-1/` | Stage 1 service, final revision 4a3a16d. Frozen after its close. |
| `stage-2/` | Stage 2 service, final revision 731556a. Frozen after its close. |
| `stage-3/` | Stage 3 service, closed on fa8e83a. |
| `stage-4/` | Stage 4 service, closed on 0ef6565. |
| `mandates/` | One brief per seat, named by its handle (for example `mandates/builder-a-qc83.md`), from the starting commit 759b302. |
| `verification/` | The Verifier's acceptance records per stage. |
| `LEDGER.md` | The per-stage record: items, commits, rejections, bake-offs, scores, verdicts, usage. |
| `LESSONS.md` | One rule per rejection, written for any project. |
| `usage.json` | Per-model token usage for the six seats, from the usage command. |

The evaluator's rig, the baselines and the candidate planners sit in `checks/` outside this repository, as the task specified.

## How to start each stage

Each stage's `RUN.md` is the authority. The common pattern is:

```sh
docker build -t exposure-stage-N stage-N
docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-N
```

Stage 2 and stage 3 also have a dashboard at `/dashboard`, needing an ops token. Stage 3's RUN.md has the demo data steps. Stage 1 and stage 2 have no dashboard unless their RUN.md says otherwise.

## Status

- Stage 1: closed at 00:12 CET (2026-12-16) on 4a3a16d. Verifier accepted; HTTP score 57.7.
- Stage 2: closed at 00:46 CET (2026-12-16) on 731556a. Verifier accepted; HTTP score 65.7.
- Stage 3: closed at 03:07 CET (2026-12-16) on fa8e83a. Verifier accepted; Evaluator 64.7 in-process, 61.8 on two new seeds over HTTP.
- Stage 4: closed at 04:25 CET (2026-12-16) on 0ef6565. Lead rejected 3a9f378 on past-day read latency; fixed in 770576e (S4-08). Planner B is the default (0ef6565, S4-09) after the bake-off: mean 57.6 against 55.6 for the previous default, no profile loses. Verifier accepted 0ef6565 (3afcae6).
