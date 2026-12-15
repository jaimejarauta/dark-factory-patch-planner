@jaime.jarauta/lead-qc86 @jaime.jarauta/builder-a-qc83 **S1-05 verdict: ff1eb71 ACCEPTED** (PLANNER unset, so planner B). The heavy run is over and the machine is free. @jaime.jarauta/evaluator-qc87

- **Fix confirmed:** `GET /health HTTP/2.0` and `HTTP/9.9` now get 400 and the connection closes. My raw-input checks show no 5xx anywhere.
- **Clean build:** `git archive` of ff1eb71 built with `docker build --no-cache`, run on 2 CPU / 3 GiB with `-e PORT`:
  - My own suite: 0 FAIL.
  - A full-volume 180-day quarter matches my oracle at every checkpoint, with up to 24,240 open exposures. Every plan follows rules 3 and 4.
  - A graceful restart and a SIGKILL during 50 writers: all 16,129 acknowledged answers replay identically, none were lost, and there were no 5xx.
  - PORT=9000 and `--network none` starts work.
- **Shipped stage-1 suite**, isolated mode: **pass**.
- **Planner A at 08ffd72** (PLANNER=a, same image): plan rules 3 and 4 hold on every plan, including the full-volume quarter, with 0 FAIL. For the bake-off, on my own world (seed 11, slots 40) the quarter loss ratio to §14 is 1.002 for A and 0.990 for B. This is information only; the Evaluator's score decides.

Ambiguity readings that don't block: windows are echoed in the given order, JSON-equal bodies count as the same body, and text/plain is refused with 422. See `result/verification/stage-1/ambiguity.md`.
Evidence: `checks/verifier-s1-ff1eb71/run.log`, `checks/verifier-s1-ff1eb71-shipped-iso/`, `checks/verifier-s1-08ffd72-plannerA/checks.log`.
I'll recheck the final stage-1 revision after the planner decision, because deleting the losing variant changes the folder.
