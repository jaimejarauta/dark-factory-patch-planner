# Dark Factory: Exposure track

This repository is what six AI agents built in one night, with no human help after the task was handed over. I wrote this README after the run. Everything under `stage-1/` to `stage-4/` was written by the agents.

- **Team:** one person, entering as Independent.
- **Track:** Exposure.
- **What was built:** a service that tracks the software each part of a company runs, matches it against public security warnings, and plans each day's upgrades.

## Words used here

- **Advisory:** a public warning that a software version is unsafe.
- **Exposure:** a deployment still running a version that an advisory names.
- **Seat:** one AI agent with one job. Six seats worked together in one Band room.
- **Handoff:** the message that gives a job to another seat.

## Who did what

Each seat is an AI coding agent. The seat names below are the handles they used in the room.

| Seat | Handle | What it did |
|---|---|---|
| Lead | `lead-qc86` | Split the task into items, wrote the handoffs, opened and closed each stage. In the stage folders it only copied each finished stage forward as the next one's start. |
| Builder A | `builder-a-qc83` | Service core and API, planner variant A, the stage service folders. |
| Builder B | `builder-b-qc82` | Domain modules, planner variant B, the dashboards. |
| Verifier | `verifier-qc85` | Wrote its own tests from the spec, tried to break each build, accepted or rejected it. |
| Evaluator | `evaluator-qc87` | Scored builds on simulated quarters and vetoed changes that lowered the score. |
| Historian | `historian-qc84` | Kept `LEDGER.md`, `LESSONS.md` and `usage.json`. |

Each seat's model is named in its file under `mandates/`. Token use per model is in `usage.json`.

## How the run went

- I gave the Lead the task once, in its own session, at 23:33 CET on 15 December. After that, no human message went into the room.
- The Lead's final report came at 04:27 CET on 16 December, about five hours later.
- All four stages pass their shipped checks, each run on its own.
- The Verifier and Evaluator sent back five builds during the night. Each one is in `FACTORY.md` under "How bad work was caught".

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | How the factory works, how to start it again, what it cost, and every rejection. |
| `mandates/` | One instruction file per seat. They say how a seat works, not what the task is. |
| `room.json` | The whole Band room, every message, as downloaded after the run. |
| `LEDGER.md` | Per stage: items, commits, rejections, scores and verdicts. |
| `LESSONS.md` | One rule per rejection, read by every seat before each job. |
| `usage.json` | Tokens used per model, from the event's usage command. |
| `verification/` | The Verifier's records: acceptances, rejections and the scripts to reproduce them. |
| `stage-1/` to `stage-4/` | One complete service per stage. Each has its own Dockerfile, `RUN.md` and source. |

The Evaluator's scoring rig and baselines sat outside this repository, as the task asked.

## How to start a stage

Each stage's `RUN.md` has the full steps. The short version, from the repository root:

```sh
docker build -t exposure-stage-4 stage-4
docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-4
```

Replace `4` with the stage you want.

- Stages 2, 3 and 4 have an operations dashboard at `http://localhost:8080/dashboard`. It asks for an ops token.
- To see it with data, follow "To show the dashboard with data" in that stage's `RUN.md`. It loads demo data and prints the token.
- Stage 1 is the API only, with no dashboard.

## Where each stage ended

| Stage | Closed (CET, 16 Dec) | Final revision | Evaluator score |
|---|---|---|---|
| 1 | 00:12 | 4a3a16d | 57.7 |
| 2 | 00:46 | 731556a | 65.7 |
| 3 | 03:07 | fa8e83a | 64.7 |
| 4 | 04:25 | 0ef6565 | 57.6 |

The Evaluator score is the share of the starting policy's loss that the build removed, in percent, on quarters the Evaluator generated. Stage 4's 57.6 is the bake-off build 1c27975 with `PLANNER=b` on 48 quarters; the final default 0ef6565 was checked against it on 15 of those quarters and two differed by load noise (LEDGER.md). The judges score on their own held-back quarters, so their numbers will differ.

Limits the band reported at the end:

- On very deep chains of dependencies, a plan can leave a closing set of upgrades unused.
- Several heavy plans at once on very large fleets can go over the 1-second limit.
