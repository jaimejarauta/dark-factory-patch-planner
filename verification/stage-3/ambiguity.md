# Stage 3 ambiguity register (Verifier)

Stage-1 and stage-2 points (`../stage-1/ambiguity.md`, `../stage-2/ambiguity.md`) still apply.

| # | Point | Reading checked | Why |
|---|---|---|---|
| 1 | Does a requirement that does not hold still make the required package non-top-level, and still lead to it in `via`? | yes | "A package requires another ... when the release ... lists it"; holding is a separate notion used only by rule 3. |
| 2 | A requirement naming a package the deployment does not run | no edge | via follows "requirements between packages the deployment runs". |
| 3 | `requires: null` | 422 | wrong type; "a release without `requires`" means the field absent. |
| 4 | `requires: []` | accepted, record shows `[]` | a list of up to 10. |
| 5 | Requirement range with both bounds null | accepted (any version) | ranges as in §3 allow nulls. |
| 6 | Equal bounds written differently (`1.0.0` / `1.0.0+b`) | 422 | introduced must be older than fixed in the ecosystem's order. |
| 7 | Release record keeps requirement bound texts as written | yes | "Records keep a version as the request that gave it wrote it". |
| 8 | Rule 3 when a deployment already breaks a requirement before the plan, between packages not upgraded | allowed | the sentence covers requirements of and on upgraded packages only. |
| 9 | Rule 4 "would close an open exposure" when the plan already closes it | the set must close an exposure the plan's upgrades leave open | otherwise rule 4 would demand redundant upgrades. |
| 10 | Rule 4 set "allowed to be added to the plan together" | includes the slot limit and joining existing shared groups at no cost | rule 3 counts slots. |
| 11 | as_of `+1`, leading zeros | `+1` either 200 or 422 accepted; leading zeros not tested | "a day, an integer" does not pin the text form. |
| 12 | as_of with a repeated parameter | any client answer; only 5xx fails | not addressed. |
| 13 | Order of as_of validation versus deployment_id not found | not tested | the spec places as_of after limit and after only. |
| 14 | as_of for a team: deployment of another team | 404 | as without as_of. |
| 15 | After a stage-1 import (not stage-2), as_of below the document's highest day | not a FAIL; reported only | the bound is stated for stage-2 documents. |
| 16 | `exploited` with as_of before exploited_day | false | stated. |
| 17 | History through the service's own export/import | kept: every as_of answer identical | §13 "behaves as the exporting one would have". |
| 18 | via names when the top-level is in another ecosystem | impossible: requirements stay in one ecosystem; via names only, ordered by name | "named by its package name, in package order". |
| 19 | Starting policy: "fewest upgrades" ties, walk restart granularity | full walks repeated while one adds; ties by package order then oldest versions | used for loss INFO only. |
| 20 | Rule 4 when the planner stops its search on a time budget | still a FAIL when my oracle shows a closing set that fits | rule 4 has no exception for search effort; the 1 s limit and rule 4 both bind. My oracle reports only sets it has found and checked, so every rule-4 FAIL names a concrete counterexample. |
| 21 | Rule 4 on large worlds where my oracle cannot search exhaustively | no FAIL from absence of evidence | the oracle reports only sets it found (singles, related pairs, requirement repair, constructed trap sets); counted as `nonexhaustive`. |

## Known limits accepted by the Lead

| # | Limit | Decision | Evidence |
|---|---|---|---|
| K1 | Rule 4 on 30-deep lockstep dependency graphs (chain-heron, chain-plain, cycle-wren 30×100; chain-crane 10×300): plans stop at 100–300 slots while a full-chain set still fits | Accepted as a known limit by the Lead (msg 5fba4389): these worlds are far outside generated data. The section still runs; its rule-4 FAILs are reported, not counted against the verdict. My reading in point 20 stays as written, overruled for these worlds only. | reject-b635ef4.md; `checks.py <url> --heavy graphs` |
| K2 | Several concurrent heavy plans on ~180k-exposure worlds can exceed 1 s | Accepted as a known limit by the Lead (msg 6beb9435) | Builder A, S3-11 report |
