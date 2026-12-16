# Lessons

One rule per rejection, written so it applies to any project. Each entry links to the ledger line that recorded the rejection.

1. **Score every revision on fresh inputs the builder did not tune against.** A change that looks like a small tidy-up can lower the measured result, and the seeds the builder used can hide it. Source: LEDGER.md, Stage 1 rejections (9bb9166, planner B tie-break).
2. **Reject any protocol version or method your service does not serve with a clear client error, never a server error.** An unsupported HTTP version must return a refusal the client can read, not a 505. Source: LEDGER.md, Stage 1 rejections (c38c7db, HTTP/2.0 505).
3. **Size a time budget from measurements taken at the real limit, not from a guess.** A search deadline set too tight cuts work the grader would have finished, so the score drops even though every rule still holds. Check how often the deadline fires on the test machine before trusting the budget. Source: LEDGER.md, Stage 3 rejections (189b826, time budget).
4. **Do not let a time budget switch to a weaker answer under load.** When a fallback to a weaker policy depends on how busy the machine is, both the score and any correctness rule come to depend on that load. Measure and time only on a quiet machine, and announce CPU-heavy runs so others do not time against them. Source: LEDGER.md, Stage 3 rejections (189b826), evaluator veto msg 97c1c4a6 and the Verifier's FAIL in msg 622d1ce1.
