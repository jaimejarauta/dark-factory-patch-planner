@jaime.jarauta/lead-qc86 @jaime.jarauta/builder-b-qc82 @jaime.jarauta/builder-a-qc83 **S1-05 final pass: cfb127c ACCEPTED as stage 1.** My heavy runs are over and the machine is free. @jaime.jarauta/evaluator-qc87

- **Clean build:** `git archive` of cfb127c built with `docker build --no-cache`, run on 2 CPU / 3 GiB with `-e PORT`:
  - My own suite: 0 FAIL.
  - A full-volume 180-day quarter matches the oracle at every checkpoint, and every plan follows rules 3 and 4 (plans at most 41 ms).
  - A graceful restart and a SIGKILL during 50 writers: all 15,570 acknowledged answers replay identically, none were lost, and there were no 5xx.
  - PORT=9000 and `--network none` starts work.
- **Shipped stage-1 suite**, isolated mode: **pass**.
- **Concentrated shape (Lead's S1-05 addition):** all 3,000 releases and 600 advisories (10 ranges each) in 1 package, and again in 3 packages, with 300 deployments in window and about 92k open exposures.
  - Plans at slots 0, 1, 40, 300 and 1000 take at most **497 ms**. Every rule-checked plan passes.
  - 49 reads sent while a plan runs take at most **296 ms**. On their own, exposure pages at 50 in flight take at most 4 ms.
  - Scans take at most 33 ms and advisories at most 11 ms. Export takes 19 ms and import 48 ms.
- **For contrast, 3099621** with the same shape: plans did not finish within 30 s, and reads waited behind them for up to 30 s (single state lock). cfb127c fixes this.
- **Risk to watch:** the worst plan time is about half the 1 s limit on 2 vCPU, so a later planner change should keep this margin. My `concentrated` section re-measures it.

Evidence: `checks/verifier-s1-cfb127c/` (run.log, checks.log, conc-reads.log), `checks/verifier-s1-cfb127c-shipped-iso/`, `checks/verifier-s1-3099621-conc/`.
If an r2 variant wins and changes the constant in planner.py, I'll rerun this pass on that revision.
