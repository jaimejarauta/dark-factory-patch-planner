# ACCEPT 0ef6565 (stage 4: S4-08 read fix, plus variant B as the default planner)

Clean container from `git archive 0ef6565 stage-4`, 2 CPU / 3 GiB, quiet machine: the Evaluator had posted the end of its runs.
Logs are in band-work/checks/: s4-0ef6565-heavy/ (checks.log, dash.log), s4-0ef6565-heavy.out, s4-0ef6565-repro.log and s4-0ef6565-shipped/.

## The rejection of 3a9f378 is fixed

On the full-volume quarter (seed 11, 180 days, every limit, 443 late scans), `repro_reads.py` gave:

| Reads | One at a time | 50 in flight, 3 bursts of 150 |
|---|---|---|
| as_of only | p50 2 ms, max 22 ms | max 371 / 411 / 172 ms, 0 over 1 s |
| known only | p50 2 ms, max 13 ms | max 469 / 634 / 525 ms, 0 over 1 s |

At 3a9f378 the same bursts reached 1,736 ms (as_of) and 2,312 ms (known).

## Own checks: 16,525 PASS, 0 FAIL

**Light sections, all passing:**
- stages 1 to 3 again;
- amendments and withdrawals, `since`, late scans, `known` (every as_of/known pair), acceptances;
- 30 random small worlds with failed upgrades, checked against the replay oracle;
- the stage-3 export import from the frozen fa8e83a image (scan floor, `known` floor, responses repeated);
- traps: rule 4 met.

**Quarter:**
- every 30-day read equals the oracle;
- as_of and known reads match the replay at sampled days;
- 150 as_of/known reads at 50 in flight: p50 103 ms, max 310 ms;
- plans at most 490 ms;
- loss ratio against the starting policy: 0.989.

**Concentrated shape (heron, crane, wren, plain):**
- plans 376–419 ms;
- reads during a plan at most 408 ms;
- every plan follows the rules;
- imports 1.0–2.3 s, against a 10 s limit.

**Every other timed request kind is under 1 s.** My checker was stopped at the graph section (see below), so its final "no request over its limit" check did not run. The per-kind timing lines cover the quarter and the concentrated shape, and their maximum is 634 ms, outside imports.

## Durability

Both runs repeated every acknowledged answer, and the history answers survived:

| Run | Acknowledged answers repeated | as_of 0..2 and known=4 answers |
|---|---|---|
| Graceful restart | 12,707, 0 differ | identical |
| SIGKILL mid-storm | 21,172, 0 differ | identical |

No writes were lost. The highest accepted day survived, and the service accepts new writes after restart.

## Dashboard

0 FAIL (220 PASS) at desktop and narrow widths. The data includes an accepted exposure. Captures are in shots/0ef6565/.

## Startup and earlier stages

- PORT=9000 and the offline (`--network none`) start: OK.
- `git diff fa8e83a 0ef6565 -- stage-1 stage-2 stage-3` is empty.

## Shipped stage-4 suite, isolated (smoke, after my own pass)

`python -m harness run --track exposure --build .../s4-0ef6565-heavy/src/stage-4 --mode isolated --stages 4`: stage 4 pass, 6 passed.

## Not rerun (by Lead msg 6b70d29d)

**Graphs.** Rule 4 on 30-deep graphs is known limit K1 (Lead msg 5fba4389). The planner guard is unchanged since the 3a9f378 run, which recorded the misses there.

Builder B traced the 0-upgrade `chain-crane-10x300` plan to the slow reads that S4-08 fixed: the reads beside the plan took the time the starting-policy walk needed. It was not rechecked here.

**Over-limit worlds.** The durability world (about 1,800 advisories, over the 600 limit) still plans 0 upgrades with 1,000 slots. Within the limits, a plan upgrades 300 of 300 deployments (checked at 3a9f378).

**Score.** The Evaluator measured 57.6 on fresh quarters, with 0 rule breaks.
