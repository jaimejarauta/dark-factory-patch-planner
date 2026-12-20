# Cost estimate (owner analysis, not a bill)

Tokens from `usage.json` (six sessions, 15 Dec 22:32 to 16 Dec 03:25 UTC), priced at the public list prices on the provider's pricing page, read on **2026-12-20** (https://platform.claude.com/docs/en/about-claude/pricing). Dollars per million tokens:

| Model | Input | Output | Cache write, 5 min | Cache write, 1 h | Cache read |
|---|---|---|---|---|---|
| Opus 5.5 | 4 | 20 | 5 | 8 | 0.40 |
| Sonnet 5.5 | 2 | 10 | 2.50 | 4 | 0.20 |
| Haiku 5.5, prompts up to 100k | 0.10 | 0.50 | 0.125 | 0.20 | 0.01 |
| Haiku 5.5, prompts over 100k | 0.50 | 2.50 | 0.625 | 1 | 0.05 |

The page leaves the Opus and Sonnet cache-read cells empty and says other models use the standard 0.1x of input; that is what the 0.40 and 0.20 are. Haiku lists its read prices.

| Model | Input | Output | Cache write | Cache read |
|---|---|---|---|---|
| Opus 5.5 (4 seats) | 4,584 | 1,990,127 | 5,768,956 | 476,950,997 |
| Sonnet 5.5 (Lead) | 1,276 | 108,088 | 590,617 | 112,655,387 |
| Haiku 5.5 (Historian) | 914 | 132,508 | 528,575 | 71,797,592 |

Result: Opus $259.45 (5-minute writes) or $276.75 (1-hour), Sonnet $25.09 or $25.98, Haiku $0.85 to $4.45 (by prompt tier and write length). **Total about $285 to $307, quoted as roughly $285 to $310.**

Unknowns: the cache-write length of each call is not in `usage.json` (5 minutes is the low end, 1 hour the high end); the Haiku prompt-size tier is not recorded. If cache reads were billed at half the rate used here, the total would be about $180; the page's own multiplier note says otherwise. Subscription plans bill differently, and the actual bill was not measured.
