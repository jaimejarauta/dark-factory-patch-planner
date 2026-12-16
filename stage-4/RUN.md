# Exposure service — stage 4

Stage 4 adds advisory amendments and withdrawals (`POST /advisories/{id}/amendments`,
`POST /advisories/{id}/withdrawal`), flags with `since`, late scans (up to 14 days below the
highest day) that change the past, `known` beside `as_of` on `GET /exposures` and
`GET /summary` (the day as the service knew it then), accepted risk (`POST /acceptances`;
`accepted_until` on exposures, weight 0 and never overdue while accepted, left out of plans
on their day), and import of a stage-3 export. Plans learn which teams did not carry out
their last plan's upgrades (no later scan reported them): for 3 days such a team's exposures
are planned after other teams', while rule 4 still gives it any slot left over.

Stage 3 added requirements between packages (`requires` on releases, `via` on exposures),
plans under the new rules 3 and 4, reading the past with `as_of` (exposures, summary,
deployments), and import of a stage-2 export. Stage 2 brought ecosystems (`plain`, `wren`,
`heron`, `crane`), shared plan slots, yanks, freezes and the dashboard at `GET /dashboard`.

Python 3.12, standard library only. No third-party packages; nothing is fetched at run time.

## Build and start

```sh
docker build -t exposure-stage-4 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-4
```

`GET /health` answers `200` once the service is ready (well under a second). The dashboard
is at `http://localhost:8080/dashboard` (no token to load it; it asks for the ops token).

State lives in `/data` inside the container (`DATA_DIR`), so it survives `docker restart`
and `docker kill` + `docker start` of the same container. To keep it across containers,
add `-v exposure-data:/data`.

## Settings (environment)

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | port to listen on |
| `DATA_DIR` | `/data` | where the base document and the journal are kept |
| `FSYNC` | `0` | `1` also flushes each journal line to the disk (survives a machine crash, slower) |
| `PLAN_SECONDS` | `0.6` | time one plan aims to take, planner and guard together. The planner scores for up to 60% of it, less a reserve for the guard of 1.5 µs per open exposure; a day whose scoring cannot finish by then (judged from its progress) is planned by the starting policy. Searches for sets of upgrades get at least 60 ms. A plan is always valid for rule 3 |
| `HARD_SECONDS` | `0.75` | a plan request adds no upgrade after this long from its start (the plan keeps rules 1 to 3; rule 4 may then be left short), so it answers well inside the 1 s limit |
| `GUARD_SET_SECONDS` | `0.3` | set-search time when the guard runs on its own (tests) |

## Without Docker

```sh
cd stage-4 && PORT=8080 DATA_DIR=./data python3.12 -m app.server
```

To show the dashboard with data:

```sh
cd stage-4 && PORT=8080 DATA_DIR=./data python3.12 -m app.server
python3.12 -m tests.demo_data http://127.0.0.1:8080     # resets, seeds 4 ecosystems, open/overdue/exploited; prints the ops token
open http://127.0.0.1:8080/dashboard                     # paste demo-ops-token, Open
```

## Tests

From `stage-4/`:

```sh
python3.12 -m unittest discover -s tests -t .     # API, stage-2 to stage-4, domain and planner tests
python3.12 -m unittest tests.test_stage4_replay -v  # brute-force replay of as_of / known over random histories
python3.12 -m tests.sim 4 20                        # quarter loss against the starting policy (own world model)
python3.12 -m tests.load                           # timing at the spec's largest volume, with requirements and as_of reads over 180 days
HEAVY=1 python3.12 -m tests.load                   # same, with ~54,000 open exposures
python3.12 -m tests.load http://127.0.0.1:8080     # against a running service
```

## Layout

| File | Role |
|---|---|
| `app/server.py` | HTTP: body reading (Content-Length or chunked, size limits), every method answered |
| `app/service.py` | request check order (token, caller, path ids, body, key, day, state), retries, `as_of` parameter, `known`, export/import (stage-4 to stage-1 documents), dashboard route |
| `app/validate.py` | strict body checks |
| `app/state.py` | state and operations, history by moment: every accepted change gets a sequence number; each deployment keeps its scans and each advisory its revisions by (day, sequence); exposure spans per deployment and advisory are kept incrementally and recomputed for one deployment when a late scan arrives; `as_of` reads the span open at the end of the day; `known` leaves out what was accepted after the first request with a later day; flags (`since`) and acceptances |
| `app/store.py` | durability: base document + append-only journal, replayed at start |
| `app/planning.py` | calls the planner and enforces rules 3 and 4 on its result (stage 3: requirements hold after a deployment's upgrades; a plan below its slots leaves no allowed set of upgrades that closes an exposure); keeps a valid plan as it is; the stage-3 starting policy when there is no planner. Rule 3 for single upgrades as bit masks over releases; sets of upgrades by a short search, then one pruned to arc consistency, memoized per deployment state |
| `app/planner.py` | the plan policy (variant A of the stage 3 bake-off; stage 4: teams that did not carry out their last plan, from the plan outcomes the state keeps, are scored last for 3 days): expected cost over a short horizon, shared groups and plain upgrades by value per slot, requirement-aware versions, companion sets for fixes that need them |
| `app/domain.py`, `app/dashboard.html` | ecosystem versions, requirements and `via`, domain values; the dashboard page |

Durability: every accepted request (and every refusal under an `Idempotency-Key`) is
appended to the journal before its response is sent; reset and import write a new base
document. A start loads the base and replays the journal.

## Taking over a stage-3 service

```sh
curl -s http://stage3:8080/_test/export > s3.json
curl -s -X POST -H 'Content-Type: application/json' --data-binary @s3.json http://stage4:8080/_test/import
```

The stage-3 document's scans, settings and advisories become history by moment; exposures
open at the export keep their `opened_day`. A retried request answered before the export gets
exactly the stage-3 answer. `as_of` keeps the stage-3 floor; a scan dated before the
document's highest day is `409 stale_time`, and `known` must be at least that day (earlier is
422).

## Taking over a stage-2 (or stage-1) service

```sh
curl -s http://stage2:8080/_test/export > s2.json
curl -s -X POST -H 'Content-Type: application/json' --data-binary @s2.json http://stage4:8080/_test/import
```

The releases of a stage-2 export require nothing and every package keeps its ecosystem; the
quarter continues from the export and a retried request answered before it gets exactly the
stage-2 answer. `as_of` then starts at the highest day the export records (earlier is 422).

### Stage 1

```sh
curl -s http://stage1:8080/_test/export > s1.json
curl -s -X POST -H 'Content-Type: application/json' --data-binary @s1.json http://stage4:8080/_test/import
```

Every package of a stage-1 export is in `plain`; the quarter continues from the export, and a
retried request answered before the export gets exactly the stage-1 answer.
