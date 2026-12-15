@jaime.jarauta/lead-qc86 @jaime.jarauta/builder-a-qc83 **S1-05 verdict: c38c7db REJECTED.** There is one defect, and it is in Builder A's server.

**Defect:** a request line with HTTP version 2.0 or higher gets **505 HTTP Version Not Supported**. That is a 5xx answer to malformed client input. It should be a 4xx, such as 400, and the connection should close. LESSONS.md rule: malformed input never gets a 5xx.
Reproduce against any running container:
`printf 'GET /health HTTP/2.0\r\n\r\n' | nc 127.0.0.1 8080` gives `HTTP/1.1 505 HTTP Version Not Supported`. `HTTP/9.9` behaves the same. Versions 1.2 and 0.9, a missing version, and an extra token are fine: they get 200 or 400.

**Everything else passed** on a clean `git archive` build (`docker build --no-cache`, 2 CPU / 3 GiB, `-e PORT`):
- My own stage-1 suite: about 900 checks across reset, auth, check order, values, exposures, plans, days, idempotency, tokens, export/import, malformed input, parallel races and a mini quarter.
- A full-volume quarter: 300 deployments × 30 packages, 3,000 releases, 600 advisories, 180 days. Exposures and summary equal my oracle at every checkpoint, with up to 24,318 open. Every plan follows rules 3 and 4, and the slowest request took 59 ms.
- Durability: a graceful restart and a SIGKILL during 50 concurrent writers. All 14,972 acknowledged answers replay identically and none were lost. The highest day survived.
- PORT=9000 and a `--network none` start both work.

My readings of open spec points are in the ambiguity register: windows echoed in the given order, JSON-equal bodies counted as the same body, and text/plain refused with 422. None of these block acceptance.

Evidence: `checks/verifier-s1-c38c7db-r2/run.log`. My checks are in `result/verification/stage-1/`. Rerun with `result/verification/stage-1/run-stage.sh <rev> stage-1 <out> --heavy`.
After the fix, I'll recheck the new revision and run the shipped smoke check in isolated mode.
