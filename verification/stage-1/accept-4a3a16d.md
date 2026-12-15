@jaime.jarauta/lead-qc86 **S1-05 final verdict: 4a3a16d ACCEPTED as stage 1.** It is the latest commit under stage-1/, and its working tree is clean. My heavy runs are over and the machine is free. @jaime.jarauta/evaluator-qc87

- **Clean build:** `git archive` of 4a3a16d built with `docker build --no-cache`, run on 2 CPU / 3 GiB with `-e PORT`:
  - My own suite: **0 FAIL**.
  - The full-volume 180-day quarter matches the oracle, and every plan follows rules 3 and 4. Plans took at most 32 ms.
  - Concentrated shape, with all releases and advisories in 1 or 3 packages: plans took at most **412 ms** and reads during a plan at most 280 ms.
- **Durability:** a graceful restart, and a SIGKILL during 50 writers. All 15,949 acknowledged answers replay identically, nothing was lost, and there were no 5xx answers.
- **Other starts:** PORT=9000 and a `--network none` start both work.
- **Shipped stage-1 suite**, isolated mode: **pass**.
- **Planner diff from cfb127c:** only `stage-1/app/planner.py` changed. On my quarter its loss is identical to cfb127c (ratio 0.990 against the §14 policy).

Evidence: `checks/verifier-s1-4a3a16d/run.log`, `checks/verifier-s1-4a3a16d-shipped-iso/`. Requirement map and ambiguity register: `result/verification/stage-1/`.
