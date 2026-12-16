"""Reproduce: as_of / known reads on a full-volume stage-4 quarter (seed 11, 180 days), 50 in flight.
  python3 -I repro_reads.py BASE_URL        # builds the quarter through the API (about 3 min), then times reads
"""
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.argv = [sys.argv[0], sys.argv[1], "none"]
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import checks as c  # noqa: E402

loss, timing, w, m = c.run_quarter2(11, 40, 180, 1000, label="repro")
hi = m.day
dl = sorted(m.deps)


def timed(q):
    r = c.call("GET", q, token=w.tok["ops"], limit=100)
    return r.status, r.el, q


for name, mk in [("as_of only", lambda r: [f"/exposures?limit=500&as_of={r.randint(0, hi)}", f"/summary?as_of={r.randint(0, hi)}"][r.randint(0, 1)]),
                 ("known only", lambda r: (lambda d: [f"/exposures?limit=500&as_of={d}&known={r.randint(d, hi)}", f"/summary?as_of={d}&known={r.randint(d, hi)}"][r.randint(0, 1)])(r.randint(0, hi)))]:
    rnd = random.Random(5)
    qs = [mk(rnd) for _ in range(20)]
    seq = [timed(q) for q in qs]
    v = sorted(x[1] for x in seq)
    print(f"{name}, one at a time: p50={v[10] * 1000:.0f}ms max={v[-1] * 1000:.0f}ms  slowest {max(seq, key=lambda x: x[1])[2]}")
    for burst in range(3):
        qs = [mk(rnd) for _ in range(150)]
        with ThreadPoolExecutor(50) as ex:
            rs = list(ex.map(timed, qs))
        v = sorted(x[1] for x in rs)
        print(f"{name}, 150 reads 50 in flight (burst {burst}): p50={v[75] * 1000:.0f}ms max={v[-1] * 1000:.0f}ms over 1 s: {sum(1 for x in v if x > 1.0)} non-200: {sum(1 for x in rs if x[0] != 200)}")
