#!/usr/bin/env bash
# Verifier clean-container run of one stage folder at one revision, the way it is graded:
# git-archive the revision (no working-tree leftovers), docker build, run with 2 CPUs / 3 GiB and -e PORT,
# wait <= 60 s for /health, run own checks, then graceful restart and SIGKILL-mid-storm durability,
# PORT override and a fully offline start.
# Stage 4 adds: import of a real stage-3 export (frozen fa8e83a image) as S3_URL. Stage 3 added: import of a real stage-2 export (frozen 731556a image). Stage 2 added: import of a real stage-1 export (frozen stage-1 image built from 4a3a16d), dashboard browser
# checks with screenshots (official venv Playwright), yanks and freezes in the durability storms.
# Usage: run-stage.sh <revision> <stage-dir> <out-dir> [--heavy] [host-port]
set -u
REV=$1; STAGE=$2; OUT=$3; HEAVY=${4:-}; HP=${5:-18281}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
mkdir -p "$OUT/src"
git -C "$REPO" archive "$REV" "$STAGE" | tar -x -C "$OUT/src"
cd "$OUT/src/$STAGE" || { echo "FAIL no $STAGE at $REV"; exit 1; }
echo "== revision $(git -C "$REPO" rev-parse "$REV")"
echo "== files"; find . -type f | sort | head -80
echo "== RUN.md"; cat RUN.md 2>/dev/null || echo "FAIL no RUN.md"
TAG=verif-$STAGE-${REV:0:8}
echo "== build (clean, no cache)"; T0=$(date +%s)
docker build --no-cache -q -t "$TAG" . || { echo "FAIL docker build"; exit 1; }
echo "build took $(( $(date +%s) - T0 )) s"
NAME=verif-$STAGE
docker rm -f $NAME $NAME-p $NAME-n >/dev/null 2>&1
wait_health() { # name port
  local t0=$(python3 -c 'import time;print(time.time())')
  for i in $(seq 1 600); do
    code=$(curl -s -m 1 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$2/health")
    if [ "$code" = "200" ]; then python3 -c "import time;print('healthy after %.1f s' % (time.time()-$t0))"; return 0; fi
    sleep 0.1
  done
  echo "FAIL not healthy within 60 s"; docker logs "$1" 2>&1 | tail -20; return 1
}
docker run -d --name $NAME --cpus 2 --memory 3g -e PORT=8080 -p 127.0.0.1:$HP:8080 "$TAG" >/dev/null
wait_health $NAME $HP || { docker rm -f $NAME; exit 1; }
RC=0
S1IMG=verif-stage-1-4a3a16d
docker image inspect $S1IMG >/dev/null 2>&1 || { mkdir -p "$OUT/s1src"; git -C "$REPO" archive 4a3a16d stage-1 | tar -x -C "$OUT/s1src"; docker build --no-cache -q -t $S1IMG "$OUT/s1src/stage-1"; }
docker rm -f $NAME-s1 >/dev/null 2>&1
docker run -d --name $NAME-s1 --cpus 1 --memory 1g -e PORT=8080 -p 127.0.0.1:$((HP+5)):8080 $S1IMG >/dev/null
wait_health $NAME-s1 $((HP+5)) || RC=1
S2IMG=verif-stage-2-731556a
docker image inspect $S2IMG >/dev/null 2>&1 || { mkdir -p "$OUT/s2src"; git -C "$REPO" archive 731556a stage-2 | tar -x -C "$OUT/s2src"; docker build --no-cache -q -t $S2IMG "$OUT/s2src/stage-2"; }
docker rm -f $NAME-s2 >/dev/null 2>&1
docker run -d --name $NAME-s2 --cpus 1 --memory 1g -e PORT=8080 -p 127.0.0.1:$((HP+6)):8080 $S2IMG >/dev/null
wait_health $NAME-s2 $((HP+6)) || RC=1
S3IMG=verif-stage-3-fa8e83a
docker image inspect $S3IMG >/dev/null 2>&1 || { mkdir -p "$OUT/s3src"; git -C "$REPO" archive fa8e83a stage-3 | tar -x -C "$OUT/s3src"; docker build --no-cache -q -t $S3IMG "$OUT/s3src/stage-3"; }
docker rm -f $NAME-s3 >/dev/null 2>&1
docker run -d --name $NAME-s3 --cpus 1 --memory 1g -e PORT=8080 -p 127.0.0.1:$((HP+7)):8080 $S3IMG >/dev/null
wait_health $NAME-s3 $((HP+7)) || RC=1
echo "== own checks (export sources: frozen images $S1IMG, $S2IMG, $S3IMG)"
S1_URL="http://127.0.0.1:$((HP+5))" S2_URL="http://127.0.0.1:$((HP+6))" S3_URL="http://127.0.0.1:$((HP+7))" python3 -I "$HERE/checks.py" "http://127.0.0.1:$HP" $HEAVY > "$OUT/checks.log" 2>&1 || RC=1
docker rm -f $NAME-s1 $NAME-s2 $NAME-s3 >/dev/null
echo "== dashboard in a browser (desktop 1366x900, narrow 375x812), screenshots in $OUT/shots"
OFFICIAL=$(cd "$REPO/../../../official" && pwd)
CHROMIUM=$(find ~/Library/Caches/ms-playwright -name chrome-headless-shell -type f 2>/dev/null | sort | tail -1) "$OFFICIAL/.venv/bin/python" -I "$HERE/dash.py" "http://127.0.0.1:$HP" "$OUT/shots" > "$OUT/dash.log" 2>&1 || RC=1
grep -E '^(FAIL|SUMMARY)' "$OUT/dash.log"
grep -E '^(FAIL|WARN|INFO|SUMMARY)|^     ' "$OUT/checks.log"
echo "== container: $(docker inspect -f '{{.State.Running}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}' $NAME)  mem $(docker stats --no-stream --format '{{.MemUsage}}' $NAME)"
echo "== graceful restart (docker restart) with acknowledged writes"
python3 -I "$HERE/durability.py" "http://127.0.0.1:$HP" write "$OUT/dur-graceful.jsonl" 3
T0=$(date +%s); docker restart $NAME >/dev/null; wait_health $NAME $HP
python3 -I "$HERE/durability.py" "http://127.0.0.1:$HP" verify "$OUT/dur-graceful.jsonl" || RC=1
echo "== SIGKILL in the middle of a 50-writer storm, then start"
python3 -I "$HERE/durability.py" "http://127.0.0.1:$HP" write "$OUT/dur-kill.jsonl" 6 &
SP=$!; sleep 2.5; docker kill $NAME >/dev/null; docker start $NAME >/dev/null; wait_health $NAME $HP; wait $SP
python3 -I "$HERE/durability.py" "http://127.0.0.1:$HP" verify "$OUT/dur-kill.jsonl" || RC=1
echo "== container after kill: $(docker inspect -f '{{.State.Running}} oom={{.State.OOMKilled}}' $NAME)"
docker logs $NAME > "$OUT/container.log" 2>&1
docker rm -f $NAME >/dev/null
echo "== PORT=9000 override"
docker run -d --name $NAME-p --cpus 2 --memory 3g -e PORT=9000 -p 127.0.0.1:$((HP+1)):9000 "$TAG" >/dev/null
wait_health $NAME-p $((HP+1)) || RC=1
docker rm -f $NAME-p >/dev/null
echo "== fully offline start (--network none), probed from inside the container"
docker run -d --name $NAME-n --network none --cpus 2 --memory 3g -e PORT=8080 "$TAG" >/dev/null
sleep 6
docker exec $NAME-n python3 -c "import urllib.request;print('offline health:',urllib.request.urlopen('http://127.0.0.1:8080/health').status)" 2>&1 || { echo "FAIL offline health"; RC=1; }
docker rm -f $NAME-n >/dev/null
echo "== exit code: $RC"
exit $RC
