# Stage 3 verdict: REJECT b635ef4 (S3-11)

Clean build (`git archive b635ef4 stage-3`, `docker build --no-cache`), run at 2 CPU / 3 GiB on a quiet machine (the Evaluator was idle).

## Passed
- Sections run: traps, rules34 (150 small worlds, exhaustive), plans, slots, requires, via, asof and quarter. 21,952 PASS.
- Traps: every one closes; plans took 12–95 ms.
- Quarter (seed 11): worst plan 278 ms, loss ratio 0.989 against the stage-3 starting policy. The day-97 rule-4 FAIL from 189b826 is gone.
- PORT=9000 and offline start: fine.
- Shipped stage-3 suite, isolated: pass.
- stage-1/ and stage-2/ are unchanged since 731556a.

## Failed
1. **Time, with one plan and 49 reads in flight.** This is the stage-2 concentrated shape: about 91k open exposures on a single package, the first plan of the series at slots=300. POST /plans took 1,085 ms (heron), 1,018 ms (crane) and 1,027 ms (plain), and reads issued during it took up to 1,039 ms. A rerun gave plain 1,075 ms with reads at 1,063 ms, and heron 885 ms and crane 969 ms. The accepted stage-2 revision e349a4a answered this shape in 540 ms. Only one plan runs at a time here, so this is not the known limit for "several concurrent heavy plans".
2. **Rule 4 in the graph worlds.** At slots 1000 and 300 (and at 40 for heron and wren), plans stop at 100–300 slots while a full-chain set that keeps rule 3 still fits, for example dep-000 moving c00..c29 to 1.4. This happens in every graph world: chain-heron, chain-plain, cycle-wren and chain-crane. The graph plans themselves now answer in 588–937 ms.

## Reproduce
On a b635ef4 container: `python3 -I verification/stage-3/checks.py <url> --heavy concentrated,graphs`.
