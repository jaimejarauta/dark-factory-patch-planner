# Exposure service — stage 2

Stage 2 adds ecosystems (`plain`, `wren`, `heron`, `crane`), shared plan slots, yanks,
freezes, the operations dashboard at `GET /dashboard`, and import of a stage-1 export.

Python 3.12, standard library only. No third-party packages; nothing is fetched at run time.

## Build and start

```sh
docker build -t exposure-stage-2 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-2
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
| `PLANNER` | unset | bake-off only: `a` or `b` selects `app/planner_a.py` or `app/planner_b.py`; unset uses `app/planner.py` |
| `FSYNC` | `0` | `1` also flushes each journal line to the disk (survives a machine crash, slower) |

## Without Docker

```sh
cd stage-2 && PORT=8080 DATA_DIR=./data python3.12 -m app.server
```

To show the dashboard with data:

```sh
cd stage-2 && PORT=8080 DATA_DIR=./data python3.12 -m app.server
python3.12 -m tests.demo_data http://127.0.0.1:8080     # resets, seeds 4 ecosystems, open/overdue/exploited; prints the ops token
open http://127.0.0.1:8080/dashboard                     # paste demo-ops-token, Open
```

## Tests

From `stage-2/`:

```sh
python3.12 -m unittest discover -s tests -t .     # API, stage-2, domain and planner tests
python3.12 -m tests.load                           # timing at the spec's largest volume
HEAVY=1 python3.12 -m tests.load                   # same, with ~54,000 open exposures
python3.12 -m tests.load http://127.0.0.1:8080     # against a running service
```

## Layout

| File | Role |
|---|---|
| `app/server.py` | HTTP: body reading (Content-Length or chunked, size limits), every method answered |
| `app/service.py` | request check order (token, caller, path ids, body, key, day, state), retries, export/import (stage-2 and stage-1 documents), dashboard route |
| `app/validate.py` | strict body checks |
| `app/state.py` | state and operations; exposures opened and closed by scans and advisories; yanks, freezes |
| `app/store.py` | durability: base document + append-only journal, replayed at start |
| `app/planning.py` | calls the planner and enforces rules 3 and 4 on its result, counting slots as stage 2 does (one per non-plain package and version), without yanked releases or frozen deployments |
| `app/domain.py`, `app/planner.py`, `app/dashboard.html` | ecosystem versions and domain values, the plan policy, the dashboard page (Builder B) |

Durability: every accepted request (and every refusal under an `Idempotency-Key`) is
appended to the journal before its response is sent; reset and import write a new base
document. A start loads the base and replays the journal.

## Taking over a stage-1 service

```sh
curl -s http://stage1:8080/_test/export > s1.json
curl -s -X POST -H 'Content-Type: application/json' --data-binary @s1.json http://stage2:8080/_test/import
```

Every package of a stage-1 export is in `plain`; the quarter continues from the export, and a
retried request answered before the export gets exactly the stage-1 answer.
