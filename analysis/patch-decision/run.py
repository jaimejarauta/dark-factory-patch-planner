"""Owner analysis after the run (not agent code). One patch decision end to end, offline, on the final
stage-4 service and its own demo fleet (stage-4/tests/demo_data.py). Starts the service on a free port, loads the
demo fleet, then prints: the warning, what it exposes, the day's upgrade slot limit, and the plan for 1, 2 and 3 slots.
Run: python3 -I run.py <path to result repo>/stage-4   (needs only Python 3.12; makes no network call beyond localhost)"""
import json, os, socket, subprocess, sys, tempfile, time
stage = os.path.abspath(sys.argv[1]); sys.path.insert(0, stage)
from tests import demo_data as d
with socket.socket() as s: s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
tmp = tempfile.mkdtemp()
srv = subprocess.Popen([sys.executable, "-B", "-m", "app.server"], cwd=stage, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={**os.environ, "PORT": str(port), "DATA_DIR": tmp, "PYTHONDONTWRITEBYTECODE": "1"})
B = f"http://127.0.0.1:{port}"
try:
    for _ in range(50):
        try: socket.create_connection(("127.0.0.1", port), 0.2).close(); break
        except OSError: time.sleep(.2)
    d.seed(B)
    _, page = d.call(B, "GET", "/exposures?limit=500", token=d.OPS)
    print("WARNING  ADV-2026-0102: crane/openssl before 1.1.1w-0, severity 95, marked exploited on day 5")
    print("FLEET    pay-api and pay-worker (team payments) both run openssl 1.1.1n-0\n")
    for e in page["exposures"]:
        if e["advisory_id"] == "ADV-2026-0102":
            print(f"EXPOSURE {e['deployment_id']:<10} fix_by day {e['fix_by']}  overdue={e['overdue']}  accepted_until={e['accepted_until']}")
    print("\nRULE     each deployment can only be upgraded on a day whose number mod 7 is in its windows (pay-worker: [2]); 16 mod 7 = 2")
    print("RULE     the plan for a day may hold at most `slots` upgrades\n")
    for slots in (1, 2, 3):
        d.seed(B)  # reset to the same starting fleet, so the three plans are comparable
        st, r = d.call(B, "POST", "/plans", {"day": 16, "slots": slots}, d.OPS)
        assert st == 201, (st, r)
        print(f"PLAN day 16, slots={slots}:")
        for u in r["plan"]["upgrades"]: print(f"   {u['deployment_id']}  {u['package']} ({u['ecosystem']}) -> {u['version']}")
finally:
    srv.terminate()
