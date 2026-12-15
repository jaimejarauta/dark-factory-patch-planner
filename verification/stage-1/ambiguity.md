# Stage 1 ambiguity register (verifier)

Each line: the unclear point, the reading the checks take, why. "WARN" = the checks accept either reading and report which one the service chose.

| # | Point | Reading | Why |
|---|---|---|---|
| 1 | Is `day: 1.0` an integer? | WARN; prefer 422 | JSON has one number type; spec says "integer" and "wrong type is 422". `1.5`, `true`, `"1"`, NaN are hard 422. |
| 2 | Reset ids outside the §3 id pattern | WARN | §4 reset text only asks for "unique non-empty strings"; §3 says ids match the pattern. Either 204 or 422 accepted. |
| 3 | Content type other than application/json with a valid JSON body | WARN; any non-5xx accepted | Spec names no content type. `application/json; charset=utf-8` must be accepted. |
| 4 | Chunked request bodies | WARN if refused with 4xx; FAIL on 5xx/hang | HTTP/1.1 clients may send chunked; spec silent. |
| 5 | Same key, same JSON with different spacing/key order | WARN either way | "same body" could be bytes or JSON value. |
| 6 | Answer of `POST /tokens` for a role | WARN unless `{"token":{"role":…,"day":…}}` | Spec shows only the team form; it must not repeat the token (hard check). |
| 7 | `windows` order in the deployment record | WARN if echoed unsorted; checks compare as a set where it matters; oracle sorts | Spec gives no order for windows. Oracle comparisons of full records use sorted order; if the service echoes input order the record checks will flag it and this line decides (no hard requirement → not a rejection by itself). |
| 8 | `after` naming an exposure that does not exist | Continue with exposures sorting after (deployment_id, advisory_id) as a pair | "the list continues with the exposures that sort after it" + sort is by deployment_id then advisory_id. |
| 9 | `after` / ids with characters outside the id pattern | 422 | "an after that is not two ids joined by /". |
| 10 | Unknown query parameters, repeated parameters | Any non-5xx | Spec silent. |
| 11 | Huge `day` (10**15) | Accept exactly or refuse with 4xx; never 5xx | No upper bound in §3; "value out of range" is 422. |
| 12 | Import of an export with a key removed | WARN if accepted; never 5xx | "a document the service did not produce" — service cannot always tell; obvious foreign docs are hard 422. |
| 13 | Missing Idempotency-Key position in the check order | Treated as part of "the body" step (after path ids) | §12 says 422 validation_failed, same code as body errors. `order` checks unknown path id beats missing key. |
| 14 | Changes `{"day", "criticality": null}` | 422 | Either "null is a wrong type" or "null = absent → neither field given" leads to 422. |
| 15 | Quarter loss vs §14 policy | INFO / WARN, not a rejection | §14 is "a starting point, not a requirement"; scored by the Evaluator. |
| 16 | Methods not in the spec (PUT, DELETE, …) and GET on POST paths | Any 4xx (405 or 404) | LESSONS.md: never 5xx; spec lists only its methods. |
| 17 | 20 MiB body | 4xx or connection closed; service stays up | "client error or a correct result, and stay up". |
