# Stage 2 ambiguity register (Verifier)

Each unclear point, the reading I check against, and why. Stage-1 points are in `../stage-1/ambiguity.md` and
still apply.

| # | Point | Reading checked | Why |
|---|---|---|---|
| 1 | Freeze with `from` < `day` or `until` < `from`: 422 or 409? | 422 validation_failed | "`from` is a day, at least `day`" states a value range; §4 makes a value out of range 422. |
| 2 | Yank of an unreleased version at a stale day | 409 stale_time | §4 order: stale_time comes before the state the request needs. |
| 3 | Yank named by another text of a released version | accepted; answer names the release text; a second yank by any text is already_yanked | "every rule about a released version means the same version, not the same text". |
| 4 | Advisory range whose `introduced` and `fixed` are the same version written differently | 422 | §3 requires introduced older than fixed, and order now means the ecosystem's order. |
| 5 | Crane `1.0.` vs `1.0.0` | the same version | Runs: trailing digit run is empty, and "an empty run is 0". The service agreed. |
| 6 | Crane `1.0~` vs `1.0~rc1` | `1.0~` is older | Within a non-digit run the shorter run ends first; end of run is older than a letter. |
| 7 | Heron `2.0.rc1`, `2.0post1`, `2.0-rc1`, `2.0RC1` | invalid | "`a`, `b` or `rc` followed by a number, or `.post` or `.dev` followed by a number. Nothing else may follow the release." |
| 8 | Wren numeric build identifiers with leading zeros (`1.0.0+001`) | valid | Only pre-release numeric identifiers "must be a number". |
| 9 | 64-character limit | whole text, build metadata included | "text ... longer than 64 characters". |
| 10 | Scan listing one package twice with different texts of the same version | 422 | "A package listed twice" is about the package, not the text. |
| 11 | Rule 4 when slots are all used but another upgrade could join an existing non-plain group at no slot cost | not required | Rule 4 constrains only plans taking *fewer* than `slots` slots. Builder A's guard adds such upgrades anyway; that is allowed. |
| 12 | Repeated stage-1 responses after import: "exactly" | JSON-equal is a FAIL line; byte-equal is a WARN line | "repeated exactly as it was" read strictly; byte check reported separately so a whitespace-only difference is visible. 0ab16df is byte-exact. |
| 13 | Dashboard error for a team or feed token | error shown, fleet hidden | "when the token is not the ops token". |
| 14 | Dashboard filter: does choosing an option need a refresh click? | no: choosing shows the matching exposures | "Choosing one shows the matching exposures". |
| 15 | `GET /exposures?ecosystem=heron&ecosystem=x` | any client answer or a correct result; only 5xx fails | the spec does not address repeated parameters. |
| 16 | Starting policy "oldest version that closes the exposure and leaves the plan's upgrades taking at most `slots` slots" | per exposure, walk its closing versions oldest first and take the first that fits (joining an existing group fits at no cost) | direct reading; used only for loss comparison (INFO), never as a pass/fail on the service's own policy. |
| 17 | Freeze validation versus unknown deployment when both fail | not tested | §4 puts the body before the state; deployment_id is in the body, so the 404 is a state check, but the order is not pinned in the stage-2 text. |
