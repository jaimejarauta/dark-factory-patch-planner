# Stage 3 verdict: ACCEPT fa8e83a (S3-12)

## Run at fa8e83a
Clean build (`git archive fa8e83a stage-3`, `docker build --no-cache`), 2 CPU / 3 GiB.

- **Own suite, light sections:** 24,701 PASS, 0 FAIL, 4 known WARN. Sections: health, reset, auth, order, values, windows, exposures, plans, days, idem, tokens, transfer, malformed, parallel, ecosystems, order2, slots, yanks, freezes, s2input, requires, via, rules34 (150 small worlds, exhaustive rule-4 search), asof, asof_world and traps. Also the timing sections mini, quarter and concentrated.
- **Quiet-machine rerun of the timing sections** (the Evaluator's run overlapped the first pass), 0 FAIL:
  - Quarter: worst plan 265 ms; 150 as_of reads with 50 in flight, max 90 ms; loss ratio 0.989 against the stage-3 starting policy.
  - Concentrated shapes (about 91k open exposures, one plan with 49 reads in flight): worst plan 509 ms, worst read during a plan 459 ms. The stage-2 accepted revision took 540 ms.
  - Traps: 17–153 ms, every one closed as it should be.
- **Startup:** PORT=9000 and offline start (`--network none`) are fine.
- **Shipped stage-3 suite, isolated:** pass (`python -m harness run --track exposure --build <src>/stage-3 --mode isolated --stages 3`).
- **Frozen stages:** stage-1/ and stage-2/ have no diff from 731556a.

## Carried over from the full run at 189b826
After 189b826 only planner.py, planning.py and the plan path of service.py changed: the arrival time is passed into the plan budget. So these results still hold:
- Durability: graceful restart and SIGKILL mid-storm, 0 lost, as_of history identical.
- Dashboard: 220 PASS at desktop and narrow width. Screenshots in `shots/189b826`.
- Imports of real stage-1 and stage-2 exports.

## Known limits, by Lead decision (ambiguity.md K1, K2)
- K1: rule 4 on 30-deep lockstep dependency graphs. Plans stop short of the slots there.
- K2: several concurrent heavy plans on ~180k-exposure worlds.

The graph worlds' plan times were 588–937 ms at b635ef4. I did not rerun them at fa8e83a.
