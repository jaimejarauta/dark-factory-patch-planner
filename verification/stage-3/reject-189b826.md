# Stage 3 verdict: REJECT 189b826 (S3-08)

Clean container at 2 CPU / 3 GiB (`run-stage.sh 189b826 stage-3 <out> --heavy`). The Evaluator's in-process scoring ran at the same time, so the times are high.

Passed:
- Own suite: 26,126 PASS.
- Traps: 17–181 ms, every one closed as it should be.
- Durability: 0 lost, and as_of history identical after restart and after SIGKILL.
- Dashboard: 220 PASS (screenshots in `shots/189b826`).
- PORT and offline start.

Failed:
1. Rule 4 on the quarter (seed 11, 40 slots, day 97). 6/40 slots were used, but dep-143 could add {pkg-18 1.17.0-3ubuntu1, pkg-14 0.14-6ubuntu1} and close an exposure.
2. Rule 4 on the graph worlds (chain-heron, chain-plain, cycle-wren, chain-crane) at slots 1000 and 300, and on heron and wren at slots 40. The plans stop at 100–270 slots while a full-chain set still fits.
3. Time: chain-plain POST /plans took 1,030 ms. The other graph plans took 734–983 ms, and the concentrated shapes up to 960 ms.

Reproduce: `python3 -I verification/stage-3/checks.py <url> --heavy quarter,graphs`.
