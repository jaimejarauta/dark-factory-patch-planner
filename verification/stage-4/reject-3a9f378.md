# REJECT 3a9f378 (stage 4; service code equal to ef4bcab)

Clean container from `git archive 3a9f378 stage-4`, 2 CPU / 3 GiB, quiet machine (the Evaluator held its runs).
Full log: band-work/checks/s4-3a9f378-heavy/ (checks.log, dash.log, durability) and s4-3a9f378-heavy.out.

## Blocking: history reads over 1 s at 50 in flight, at full volume

The quarter world is seed 11, 180 days, at every limit: 300 deployments, 3,000 releases and 600 advisories. It also has 263 amendments, 40 withdrawals, 263 acceptances, 443 late scans and `since` flags. On it, 150 `as_of` and `known` reads at 50 in flight take up to 1.53 s. "no request over its time limit" lists:

- `GET /exposures?limit=500&as_of=93` 1.283 s
- `GET /summary?as_of=151&known=170` 1.307 s
- `GET /exposures?limit=500&as_of=112` 1.269 s
- and others.

Reproduction on a fresh container, with only reads after the quarter is built:

| Reads | One at a time | Burst 0 | Burst 1 | Burst 2 |
|---|---|---|---|---|
| as_of only | p50 4 ms, max 152 ms | max 1,736 ms, 16 over 1 s | max 1,034 ms, 1 over 1 s | max 485 ms |
| known only | p50 15 ms, max 32 ms | max 2,312 ms, 33 over 1 s | max 1,693 ms, 13 over 1 s | max 2,304 ms, 26 over 1 s |

Each burst is 150 reads with 50 in flight.

The accepted stage-3 revision fa8e83a answered the same as_of burst at p50 8–23 ms, max 90–247 ms. One read is quick on its own. Under 50 in flight they queue, so each read's own cost is now too high for the 1 s limit (§ limits: 1 s per request with 50 in flight).

Reproduce:
```
cd result && git archive 3a9f378 stage-4 | tar -x -C /tmp/r && docker build -t s4 /tmp/r/stage-4
docker run -d --cpus 2 --memory 3g -p 127.0.0.1:18592:8080 s4
python3 -I verification/stage-4/repro_reads.py http://127.0.0.1:18592     # about 3 min to build the quarter, then the bursts
```

## Not blocking (known limits, for the record)

- Graphs, rule 4 on 30-deep chains and cycles: the same kind of miss as stage-3 limit K1 (Lead msg 5fba4389).
  - New: `chain-crane-10x300` d3 with 1,000 slots now returns **0 upgrades**. Stage 3 returned 220–230.
  - The durability world also gave 0 upgrades with 1,000 slots, against about 200 in stage 3. That world is over the advisory limit, but it looks like the same fallback.
  - Within the limits, the plan is right: 300 of 300 deployments upgraded with 1, 100 and 600 advisories, in at most 526 ms.
- Graph plans take 680–935 ms, with reads behind them at up to 923 ms. That is inside 1 s but with little margin.

## Everything else passed

- Own checks: 16,543 PASS. Besides the read timing and the graph rule-4 misses above (K1), there are no failures. The checks include:
  - amendments and withdrawals, `since`, late scans, `known` (every pair), acceptances;
  - 30 random small worlds with failed upgrades, checked by replay;
  - the stage-3 export import from the frozen fa8e83a image;
  - the quarter: every request type within 1 s except the reads above. Plans are at most 393 ms. Each 30-day check matches the oracle.
- Quarter loss: 3.328 G for the service against 3.365 G for the starting policy (ratio 0.989).
- Concentrated shape: plans 378–496 ms, reads during a plan at most 538 ms, imports 1.0–2.3 s.
- Traps: plans 12–109 ms, with rule 4 met.
- Durability: graceful restart and SIGKILL mid-storm, 12,228 and 21,924 acknowledged answers repeated, as_of and known=4 answers identical.
- Dashboard: 0 FAIL at desktop and narrow widths. Captures are in shots/3a9f378/, and the data includes an accepted exposure.
- PORT=9000 and the offline start work. stage-1/2/3 are unchanged from fa8e83a.
- Not yet run: the shipped stage-4 suite. It runs on the fixed revision, after my own pass.
