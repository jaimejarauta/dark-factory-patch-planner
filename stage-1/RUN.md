# Exposure service — stage 1

Python 3.12, standard library only. No third-party packages; nothing is fetched at run time.

## Build and start

```sh
docker build -t exposure-stage-1 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-1
```

`GET /health` answers `200` once the service is ready (well under a second).

State lives in `/data` inside the container (`DATA_DIR`), so it survives `docker restart`
and `docker kill` + `docker start` of the same container. To keep it across containers,
add `-v exposure-data:/data`.

## Settings (environment)

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | port to listen on |
| `DATA_DIR` | `/data` | where the base document and the journal are kept |
| `PLANNER` | unset | `a` or `b` selects `app/planner_a.py` or `app/planner_b.py` (bake-off); unset uses `app/planner.py` |
| `FSYNC` | `0` | `1` also flushes each journal line to the disk (survives a machine crash, slower) |

## Without Docker

```sh
cd stage-1 && PORT=8080 DATA_DIR=./data python3.12 -m app.server
```

## Tests

From `stage-1/`:

```sh
python3.12 -m unittest discover -s tests -t .     # API, domain and planner tests
python3.12 -m tests.load                           # timing at the spec's largest volume
HEAVY=1 python3.12 -m tests.load                   # same, with ~54,000 open exposures
python3.12 -m tests.load http://127.0.0.1:8080     # against a running service
```

## Layout

| File | Role |
|---|---|
| `app/server.py` | HTTP: body reading (Content-Length or chunked, size limits), every method answered |
| `app/service.py` | request check order (token, caller, path ids, body, key, day, state), retries, export/import |
| `app/validate.py` | strict body checks |
| `app/state.py` | state and operations; exposures opened and closed by scans and advisories |
| `app/store.py` | durability: base document + append-only journal, replayed at start |
| `app/planning.py` | calls the planner and enforces rules 3 and 4 of section 1 on its result |
| `app/domain.py`, `app/planner*.py` | domain values and the plan policy (Builder B / bake-off) |

Durability: every accepted request (and every refusal under an `Idempotency-Key`) is
appended to the journal before its response is sent; reset and import write a new base
document. A start loads the base and replays the journal.
