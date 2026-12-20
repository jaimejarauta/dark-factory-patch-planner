# Owner analysis after the run

Everything in this folder was written by the owner after the factory run ended. None of it is factory output, and none of it changes the stage code. It only replays or inspects what the agents built.

- `REPLAY_ONE_CASE.md`: re-run the rejected build (b635ef4) and its fix (fa8e83a) on the same stress case.
- `verifier-replay/`: the five rejected builds replayed against their fixes; includes the exact logs behind the 1,098 and 467 ms headline.
- `COST_ESTIMATE.md`: token cost at list prices, with the rate table.
- `replay-one-case/`: files for that replay.
- `patch-decision/`: one patch decision of the final stage-4 service, from warning to chosen upgrades.
- `rule4-limit/`: reproduces the known limit (planning rule 4 on a chain of 30 linked packages).
