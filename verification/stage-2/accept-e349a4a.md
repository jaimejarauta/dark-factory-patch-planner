# Stage 2 verdict: ACCEPTED e349a4a (and 731556a)

Revision checked: e349a4a4fa3ca0381e3dde7aa6349c7e848285f4. 731556a differs only in stage-2/tests/dashboard_check.py
(`git diff --stat e349a4a 731556a -- stage-1 stage-2`), and the Dockerfile copies only app/, so it builds the same service.
stage-1/ is unchanged since 4a3a16d (`git diff --stat 4a3a16d e349a4a -- stage-1` is empty).

Reproduce: `bash result/verification/stage-2/run-stage.sh e349a4a stage-2 <out> --heavy` and
`python -m harness run --track exposure --build <out>/src/stage-2 --mode isolated --stages 2 --out <dir>`.

| Check | Result |
|---|---|
| Clean build (git archive, --no-cache), 2 vCPU / 3 GiB, -e PORT | healthy after 0.3 s |
| Own suite: stage-1 sections carried over + ecosystems, order per ecosystem, slots, yanks, freezes, hostile input, stage-1 import, mini, quarter, concentrated | 1,731 PASS, 0 FAIL, 4 WARN (known readings from stage 1) |
| Import of a real export from the frozen stage-1 image (4a3a16d) | state equals oracle, 17 earlier answers repeated byte for byte, quarter continues |
| Full-volume quarter, 4 ecosystems, yanks, freezes | every check day equals oracle; worst plan 68 ms; export 54.5 MB within 1 s; import within 10 s; loss 0.979 of the stage-2 starting policy |
| Concentrated shapes (3,000 releases, 600 advisories x 10 ranges in one heron/crane/plain package or three wren packages, 49 reads in flight during each plan) | rules hold; worst plan 540 ms (crane, first plan of 300 upgrades), reads during it up to 410 ms; all under 1 s |
| Dashboard, Playwright at 1366x900 and 375x812 | 202 PASS, 0 FAIL; screenshots in shots/e349a4a |
| Graceful restart storm | 14,911 acknowledged, 0 lost, 0 5xx; freezes and yanks respected after restart |
| SIGKILL mid-storm | 21,784 acknowledged, 0 lost, 0 5xx |
| PORT=9000, --network none start | healthy / 200 |
| Shipped stage-2 suite, isolated (smoke, after own pass) | stage 2: pass |

Risk carried, not blocking: the first plan on a concentrated shape still takes about 0.5 s over HTTP at 2 vCPU (the
planner alone is about 50 ms per Builder B, so the rest is outside the planner). Margin to 1 s is about 2x.
Note: the Evaluator's bake-off run overlapped the first minute (build phase) of this run.
