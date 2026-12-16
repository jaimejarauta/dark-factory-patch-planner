# Stage 4 ambiguity register (verifier, item S4-03)

The stage-3 register (verification/stage-3/ambiguity.md) still applies. Stage-4 points:

| # | Unclear point | Reading the band checks | Why |
|---|---|---|---|
| 1 | A flag on day 30 `since` 24: is day 26 "exploited" when read later? | Yes. `exploited_day` is an attribute, and "reading the past shows each day as it is known now". With `known` before the flag, it is not. | Stage 4 says exploited_day becomes since, and reading the past uses what is known now. `known` cuts requests, so a flag accepted after the cut is absent. |
| 2 | `summary.exploited_open` for a past day | Counts open exposures whose `exploited_day` ≤ the day read | Matches the record's `exploited` field for the same day. Stage 3 agrees: stage-3 as_of with a later flag counted 0. |
| 3 | Flag a withdrawn advisory that is also already flagged: withdrawn or already_exploited? | Either is accepted (not pinned) | Both are state checks, and the spec doesn't order them. |
| 4 | Amend/withdraw a withdrawn advisory at a stale day | 409 stale_time | §3/§4 order: stale_time comes before state checks. |
| 5 | Unknown advisory id on an amendment with a bad body | 404 not_found | Stage-1 order: path ids before the body. |
| 6 | Acceptance: unknown or foreign deployment_id combined with a stale day or bad advisory | Not tested in combination | deployment_id is in the body, so 404 is a state check. The spec doesn't order 404 against stale_time for body ids (same as stage-2 freezes, stage-2 register #17). |
| 7 | "No open exposure": open at which moment? | Open now (holds at the highest accepted day, as the spec defines "open") | "An open exposure is one that holds now." |
| 8 | Does an acceptance cover a later reopening of the same deployment and advisory? | Yes. Acceptances belong to the (deployment, advisory) pair and a day range. | "An exposure is accepted on a day when an acceptance of its deployment and advisory has from ≤ day ≤ until." No interval identity is mentioned. |
| 9 | Several acceptances of the same pair | All are kept; accepted_until = the highest until among those covering the day | Spec text. |
| 10 | Late scan naming a version released after the scan's day | Not tested; generators avoid it (late scans pick versions released on or before their day) | "Released" at the scan's day vs now is not pinned. It would also change the `via` paths of earlier days. |
| 11 | A late scan's response | The deployment record as it is now (current packages, last_scan_day = max) | Stage-1 scans answer with the deployment record. Stage 4 defines last_scan_day as the max. |
| 12 | Are plan, token, reset-free requests part of the `known` cut? | Every accepted request counts, plans and token rotations included | "the only requests made were those it accepted before it first accepted a request with a day greater than known". |
| 13 | Does `known` apply to /deployments/{id}?as_of? | Not tested | The spec lists only GET /exposures and GET /summary. |
| 14 | A same-day amendment and scan: order | Acceptance order within the day | "requests with the same day by the order the service accepted them". |
| 15 | Rule 4 with an accepted exposure: may the plan still upgrade it? | Allowed (not required) | Rule 4 does not count it; rule 3 still constrains the upgrade. |
| 16 | Failed upgrades in simulations | Failed upgrades get no scan; the next day's plan must follow rules 3 and 4 from the real state | "the scanner reports a change only when there is one". |
| 17 | After a stage-3 import, the advisory record | Responses completed before the export repeat in their stage-3 shape; fresh reads carry amended_day/withdrawn_day null | "A response completed before the export is repeated exactly as it was." The record "always carries" the new fields. |
| 18 | Late scans at or after the document's highest day after an import | Accepted (within 14 of the highest day) | The import rule only forbids days before the document's highest. |
| 19 | Amendment `ranges` in a non-plain ecosystem | Versions are written in that ecosystem's syntax and compared in its order, as §7/stage-2 | "each as in §7". |
| 20 | Acceptance `until` upper bound | None beyond being an integer day | Only "a day, at least day" is stated. |
