# Run it yourself: one rejected build, its fix, and the limit we did not fix

Owner analysis after the run, not agent work. The `analysis/` paths below are in this repository. Nothing here changes the result repo: each revision is taken out with `git archive` into a scratch folder.

## The case

The Verifier rejected build `b635ef4` (stage 3, item S3-11, Builder A, 16 Dec 2026 02:31 CET) in room message `2edb311a`: one plan on a stress shape took about 1,000 ms or more. The Lead handed the fix to Builder A as item S3-12 (message `5fba4389`, seven seconds later). Builder A committed `fa8e83a` (delivery message `28ad196b`, 02:55 CET) and the Verifier accepted it at 03:04 CET (`ccf25600`). The Verifier's own record is `verification/stage-3/reject-b635ef4.md` in the result repo.

- Input: the Verifier's "concentrated" shape, `conc-plain-1pkg`: 91,505 open exposures on one package, the first plan of the series at `slots = 300`.
- Question: does `POST /plans` answer within the spec's 1 second?

## Numbers (verified on 2026-12-20 against the saved rows and by a fresh rerun)

| Run | b635ef4 | fa8e83a |
|---|---|---|
| Saved replay of 2026-12-18, one request at a time, 2 CPU / 3 GiB container (`analysis/verifier-replay/results/conc-*-reads0*.log`) | 1,098 ms (second run; the first run gave 1,030 ms) | 467 ms |
| Fresh rerun 2026-12-20, same method, container, two runs (`analysis/replay-one-case/seq-*.txt`) | 1,048 and 1,104 ms | 434 and 429 ms |
| Fresh rerun, the Verifier's own script unchanged, with its 49 reads in flight (`stock-*.txt`) | FAIL: `POST /plans 1.053s > 1.0s` | PASS: slowest plan 446 ms |

The three rows differ by the machine's load and by whether reads run alongside. All three say the same: `b635ef4` is over the limit on this case, `fa8e83a` answers in well under half of it. Without a container limit (native Python on a fast laptop) the rejected build took 882 ms and the fix 408 ms: the direction holds, but it is under the limit there, so use the container to see the failure.

## Commands

Needs Docker, curl and Python 3.12. After the first image build it works offline. The headline numbers (1,098 and 467 ms) compare the two builds with **no reads in flight** (`READS=0`, step 3). Step 2 is the Verifier's stock check with its 49 reads, which gives pass or fail but different milliseconds.

```sh
# 1. get both revisions and build them
git clone https://github.com/jaimejarauta/dark-factory-patch-planner.git repo && cd repo
for r in b635ef4 fa8e83a; do
  mkdir ../$r && git archive $r stage-3 verification/stage-3 | tar -x -C ../$r
  docker build -t replay-$r ../$r/stage-3
done

# 2. stock check, 49 reads in flight (shown for b635ef4; repeat with fa8e83a)
docker run -d --name replay --cpus 2 --memory 3g -p 18090:8080 replay-b635ef4
until curl -fs http://127.0.0.1:18090/health >/dev/null; do sleep 1; done    # wait for the server
(cd ../b635ef4/verification/stage-3 && python3 -I checks.py http://127.0.0.1:18090 concentrated --heavy)
docker rm -f replay

# 3. the headline: one plan at a time, no reads (READS=0)
for r in b635ef4 fa8e83a; do
  (cd ../$r/verification/stage-3 && patch checks.py ../../../repo/analysis/verifier-replay/scripts/checks_seq.diff)
  docker run -d --name replay --cpus 2 --memory 3g -p 18090:8080 replay-$r
  until curl -fs http://127.0.0.1:18090/health >/dev/null; do sleep 1; done
  (cd ../$r/verification/stage-3 && READS=0 python3 -I checks.py http://127.0.0.1:18090 concentrated --heavy)
  docker rm -f replay
done
```

Expected for `b635ef4` in step 2 (our rerun): `FAIL conc-plain-1pkg: every request within its limit` and `FAIL no request over its time limit -> ['POST /plans 1.053s > 1.0s', ...]`. Expected for `fa8e83a`: every `conc-*` line `PASS`, `SUMMARY: 0 FAIL`, plan lines at 400 to 510 ms. In step 3 the plain plan is about 1,000 to 1,100 ms on `b635ef4` and about 430 to 470 ms on `fa8e83a`. Each run takes about a minute per revision. Exact milliseconds vary by machine; the pass/fail split should not. The checks use `heron`, `crane`, `wren` and `plain` shapes; `plain` is the case on the slides.

The exact logs behind the headline are in `analysis/verifier-replay/results/`: `conc-b635ef4-reads0-rep2.log` (1,098 ms), `conc-b635ef4-reads0.log` (first run, 1,030 ms), `conc-fa8e83a-reads0.log` (467 ms) and `conc-b635ef4-reads49.log` (the stock setup).

## Beside it: the limit we did not fix

The same Verifier message (`2edb311a`) had a second failure: planning rule 4 on very deep dependency chains. The Lead recorded it as a known limit, and the final stage-4 planner still has it. On a chain of 30 linked packages it stops on its time budget and leaves daily slots unused although a valid set of upgrades still fits. A held quarter with that shape would score zero.

```sh
python3 -I analysis/rule4-limit/repro.py <repo>/stage-4      # about 3 seconds, stdlib only
```

Our run on a laptop (`analysis/rule4-limit/output.txt`): plain 300 of 300 slots, wren 30, heron 0, crane 120. Earlier runs gave wren 60 and an audit run gave 120 in three ecosystems: the exact counts move with machine speed (the planner stops on a clock), the shortfall in three of four ecosystems did not. We did not hand-edit the agents' code to hide it.

## What this does and does not show

- It shows one autonomous rejection with a measured consequence on one input shape. It does not show how often the judges' quarters have that shape (none of our 36 generated quarters did).
- The one-second claim holds on the workloads we measured, one plan at a time. Several heavy plans at once on a very large fleet can go over; the Verifier recorded that too.
