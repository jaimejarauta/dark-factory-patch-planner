# Lessons

One rule per rejection, written so it applies to any project. Each entry links to the ledger line that recorded the rejection.

1. **Score every revision on fresh inputs the builder did not tune against.** A change that looks like a small tidy-up can lower the measured result, and the seeds the builder used can hide it. Source: LEDGER.md, Stage 1 rejections (9bb9166, planner B tie-break).
2. **Reject any protocol version or method your service does not serve with a clear client error, never a server error.** An unsupported HTTP version must return a refusal the client can read, not a 505. Source: LEDGER.md, Stage 1 rejections (c38c7db, HTTP/2.0 505).
3. **Size a time budget from measurements taken at the real limit, not from a guess.** A search deadline set too tight cuts work the grader would have finished, so the score drops even though every rule still holds. Check how often the deadline fires on the test machine before trusting the budget. Source: LEDGER.md, Stage 3 rejections (189b826, time budget).
