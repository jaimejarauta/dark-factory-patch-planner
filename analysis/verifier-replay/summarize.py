"""Summarise the replay: rejected build vs the build that replaced it, same quarters.

  python3 summarize.py OUT_DIR      (OUT_DIR holds <rev>.jsonl rows written by the evaluator rigs)
Score per quarter as the judges' held.py does: 100 * (start - loss) / start, 0 if the quarter broke.
Exposure-score points = stage weight (N/10) x score difference, before the pass-rate scaling and
the organisers' full-mark cap; the Exposure score is 30% of the grade.
"""
import json
import pathlib
import statistics
import sys

PAIRS = [  # stage, rejected, replaced by, who rejected
    (1, "c38c7db", "ff1eb71", "Verifier (HTTP/2.0 answered 505) + Evaluator veto of the 9bb9166 tie-break, both fixed by ff1eb71"),
    (3, "189b826", "fa8e83a", "Evaluator veto + Verifier FAIL"),
    (3, "b635ef4", "fa8e83a", "Verifier (plan 1,085 ms, 49 reads in flight)"),
    (4, "3a9f378", "770576e", "Verifier (past-day reads 1.7-2.3 s, 50 in flight)"),
]


def rows(out, rev):
    path = out / f"{rev}.jsonl"
    return {(r["seed"], r["largest"], r.get("profile")): r
            for r in map(json.loads, path.read_text().splitlines())} if path.exists() else {}


def main():
    out = pathlib.Path(sys.argv[1])
    print("| Stage | Rejected build | Rejected by | Quarters | Broken (rej / fix) | Mean score rej -> fix | Paired diff | Exposure-score pts (x N/10) | Slowest plan rej / fix |")
    print("|---|---|---|---|---|---|---|---|---|")
    for stage, bad, good, who in PAIRS:
        a, b = rows(out, bad), rows(out, good)
        keys = sorted(set(a) & set(b), key=str)
        if not keys:
            continue
        sa = [a[k]["score"] for k in keys]
        sb = [b[k]["score"] for k in keys]
        diff = [y - x for x, y in zip(sa, sb)]
        se = statistics.stdev(diff) / len(diff) ** .5 if len(diff) > 1 else 0
        broke = sum("broke" in a[k] for k in keys), sum("broke" in b[k] for k in keys)
        plan = lambda r: max(v.get("slowest_by_kind", {}).get("POST /plans", 0) for v in r.values())  # noqa: E731
        md = statistics.mean(diff)
        print(f"| {stage} | {bad} | {who} | {len(keys)} | {broke[0]} / {broke[1]} | "
              f"{statistics.mean(sa):.1f} -> {statistics.mean(sb):.1f} | {md:+.2f} (se {se:.2f}) | "
              f"{md * stage / 10:+.2f} | {plan(a) * 1000:.0f} / {plan(b) * 1000:.0f} ms |")
        for k in keys:
            if "broke" in a[k] or "broke" in b[k]:
                print(f"|  | broke {k}: {a[k].get('broke', '-')[:120]} / {b[k].get('broke', '-')[:120]} |")


if __name__ == "__main__":
    main()
