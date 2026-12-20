# What did each rejection protect? Replay of the rejected builds

Made by the owner on 2026-12-18, after the run. Nothing here touches the result repo: each build was taken out with `git archive <rev> stage-N` into a scratch folder and built from there.

## Question

Five builds were sent back during the run. If they had shipped instead of their fixes, how many points would the judges' Exposure score have lost?

## Method

- Builds: each rejected revision and the revision that replaced it, built from its own `stage-N/Dockerfile` and run in its own container with `docker run --cpus 2 --memory 3g` (the size the Verifier used).
- Quarters: the room's own fresh seeds (stage 3: 10 default seeds x 3 profiles + 2 largest x 3; stage 4: 10 x 4 + 2 x 4; stage 1: 3 default + 2 largest), played over HTTP by the official simulator (`world_N.World(...).play()` then `world_N.audit`), which sends requests **one at a time** and enforces the 1-second limit, exactly as for the judges' held quarters.
- Score: as `test/held.py` does, `100 x (start loss - loss) / start loss` against the Evaluator's build of the starting policy on the same quarter; a broken quarter (rule broken, answer after 1 s, misreport) scores 0.
- Exposure-score points: stage N weighs N/10, so a stage-3 drop of 1 point is 0.3 Exposure points. The Exposure score is 30% of the grade. This ignores the organisers' full-mark cap and the pass-rate scaling (held-back checks we cannot see).
- Public here: `scripts/checks_seq.diff` (adds the `READS` switch to the Verifier's stage-3 `checks.py`), `summarize.py` and the raw rows and logs in `results/`. The batch scripts and the Evaluator's rigs stay in the owner's workspace (they hold scratch paths).

## Result

Quarters played one request at a time by the official simulator, rejected build vs the build that replaced it, same seeds (raw table: `python3 summarize.py results`):

| Stage | Rejected build | Caught by | Quarters | Broken (rejected / fix) | Mean score, rejected -> fix | Paired difference | Exposure-score points | Slowest plan, rejected / fix |
|---|---|---|---|---|---|---|---|---|
| 1 | c38c7db (carries the 9bb9166 tie-break) | Evaluator veto of 9bb9166 + Verifier reject (HTTP/2.0 answered 505); both fixed by ff1eb71 | 5 | 0 / 0 | 52.1 -> 55.2 | +3.16 (se 0.84) | +0.32 | 27 / 7 ms |
| 3 | 189b826 (0.2 s plan budget) | Evaluator veto + Verifier FAIL | 36 | 0 / 0 | 64.9 -> 65.5 | +0.67 (se 0.14) | +0.20 | 546 / 480 ms |
| 3 | b635ef4 (slow concentrated plan) | Verifier | 36 | 0 / 0 | 65.5 -> 65.5 | +0.05 (se 0.04) | +0.01 | 689 / 480 ms |
| 4 | 3a9f378 (slow past-day reads) | Verifier; compared with 770576e, the fix with the same planner | 48 | 0 / 0 | 56.5 -> 56.5 | +0.07 (se 0.09) | +0.03 | 858 / 518 ms |

The stage-1 row mixes two fixes: the HTTP/2.0 change cannot touch the score (the simulator speaks HTTP/1.1), so the +3.16 is the Evaluator's veto of the tie-break change (the room measured -2.4 in-process on 6 other seeds, LEDGER.md).

Stress case, the Verifier's stage-2 "concentrated" shape (91,505 open exposures on one package, first plan at 300 slots), run with and without the 49 reads the Verifier sent alongside (`scripts/checks_seq.diff` adds a `READS` switch):

| Build | Reads in flight | Slowest single plan (heron / crane / wren / plain) | Over 1 s? |
|---|---|---|---|
| b635ef4 | 49 (the Verifier's setup) | plain 1,114 ms, reads during it up to 1,116 ms | yes |
| b635ef4 | 0, run 1 | 884 / 973 / 441 / 1,030 ms | yes (plain) |
| b635ef4 | 0, run 2 | 895 / 1,018 / 452 / 1,098 ms | yes (crane, plain) |
| fa8e83a (fix) | 0 | 416 / 471 / 424 / 467 ms | no |

Stage 4: the Verifier's own record has one past-day read alone at 4 to 15 ms on 3a9f378; in the 48 replayed quarters the slowest read was 259 ms. Its problem showed only with 50 reads in flight.

## What this means

- Each row compares two builds, not one veto: the rejected build and the build that replaced it differ by more than the change the Evaluator or Verifier asked for (the stage-1 pair spans two fixes, the stage-3 pair compares with a build two fixes later). The paired differences (+3.2 on stage 1, +0.7 on stage 3, +0.05 and +0.07 on the two timing rejections) are what the later build scored over the earlier one on the same quarters. They are not the credit of any one veto. In Exposure-score units (stage N weighs N/10) the two larger gaps are about 0.5 of 100, about 0.15 points of the whole grade.
- On 84 sample quarters the later builds that followed the Verifier's timing rejections scored essentially the same as the rejected ones: the simulator sends one request at a time and those quarters never reach the heavy shapes. The guide's caution holds: the 3a9f378 slowdown needs parallel reads and would not break a simulated quarter.
- The one claim that survives a sequential replay: b635ef4 needs just over 1 second (1,030 to 1,098 ms in two runs, `READS=0`) for a single plan on the concentrated stress shape, with nothing else running. Any quarter with that shape would answer late and score 0. None of our 36 generated quarters had it, so we cannot say how likely the judges' held quarters are to have it.
- What we cannot measure: the held-back contract checks (they test concurrent requests and scale the Exposure score by pass rate). The Verifier's parallel-load rejections aim at exactly those; their value there is plausible but unmeasured.
- Honest line for slides and form: "later builds scored 3.2 and 0.7 points higher than two builds the Evaluator vetoed (paired builds, not the credit of one change); one rejected build was over the 1-second limit for a single plan on a stress case." Do not claim the Verifier saved score points on the sample quarters.

Caveats: 2 CPU / 3 GiB containers on a shared Mac (two or three replays ran side by side for part of the time, as the Evaluator did in the room); stage-1 sample is small (5 quarters); the seeds are the room's own, not the judges' held ones.
