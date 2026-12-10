#!/usr/bin/env bash
# Three API containers with the pod's CPU limit, behind one round-robin proxy, under the same fixed Locust load
# three times:
#   local   each container keeps its own caches (the deployed design)
#   shared  counts shared through one Redis (SMARTPARK_REDIS_URL)
#   outage  shared, but Redis is stopped one third of the way in and started again at two thirds
# It reports how many images each container ran through the model, and the requests Locust saw fail.
#
# This is a laptop check of the mechanism, not a capacity measurement: the public yolov8n stands in for
# the project's model (much cheaper per image), Docker shares one machine's cores, and the proxy balances
# requests, not connections. What it can show is how much detection work is duplicated across replicas
# and whether an unreachable Redis costs any requests.
#
# Usage: results/shared-cache-local/run.sh [image]      (from the repository root)
set -euo pipefail
cd "$(dirname "$0")/../.."
IMAGE="${1:-smartpark-api:shared}"
USERS="${USERS:-60}"
SECONDS_PER_RUN="${SECONDS_PER_RUN:-300}"
OUT="${OUT:-results/shared-cache-local}"
RUNS="${RUNS:-local shared outage}"
NET="smartpark-shared-test"
MODEL_URL="https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov8n.pt"
MODEL_SHA256="f59b3d833e2ff32e194b5bb8e08d211dc7c5bdf144b90d2c8412c47ccfc83b36"
WORK="$(mktemp -d)"
PODS=(pod-1 pod-2 pod-3)
cleanup() {
  docker rm -f "${PODS[@]}" proxy redis >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
cleanup; WORK="$(mktemp -d)"

curl -fsSL --retry 3 -o "$WORK/model.pt" "$MODEL_URL"
python3 -c "import hashlib,sys; h=hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest(); sys.exit(0 if h==sys.argv[2] else 'checksum')" "$WORK/model.pt" "$MODEL_SHA256"
mkdir -p "$WORK/images" && chmod 777 "$WORK/images"
docker run --rm -v "$WORK/images:/out" "$IMAGE" python -c \
  "from app.services.demo_lot import render
for i in range(36): render(i)[0].save(f'/out/demo_{i:03d}.jpg', 'JPEG', quality=85)"
python3 - "$WORK/env" <<'EOF'
import re, sys
with open("k8s/configmap.yaml") as src, open(sys.argv[1], "w") as out:
    for line in src:
        m = re.match(r'\s*(SMARTPARK_[A-Z_]+):\s*"([^"]*)"', line)
        if m and m.group(1) != "SMARTPARK_PEER_SERVICE":
            out.write(f"{m.group(1)}={m.group(2)}\n")
EOF
cat > "$WORK/nginx.conf" <<'EOF'
events {}
http {
  upstream pods { server pod-1:8000; server pod-2:8000; server pod-3:8000; }
  server { listen 80; location / { proxy_pass http://pods; proxy_read_timeout 90s; } }
}
EOF
docker network create "$NET" >/dev/null

start_pods() {   # $1 = redis url or empty
  docker rm -f "${PODS[@]}" proxy >/dev/null 2>&1 || true
  local i=0
  for p in "${PODS[@]}"; do
    i=$((i + 1))
    docker run -d --name "$p" --hostname "$p" --network "$NET" --cpus=1 --memory=1200m --memory-swap=1200m \
      -p "1809$i:8000" --env-file "$WORK/env" -e "SMARTPARK_REDIS_URL=$1" \
      -v "$WORK/model.pt:/models/model.pt:ro" -v "$WORK/images:/data/images:ro" "$IMAGE" >/dev/null
  done
  for i in 1 2 3; do
    for _ in $(seq 1 90); do
      [ "$(curl -s -o /dev/null -w '%{http_code}' "localhost:1809$i/readyz")" = 200 ] && break; sleep 2
    done
  done
  docker run -d --name proxy --network "$NET" -p 18090:80 -v "$WORK/nginx.conf:/etc/nginx/nginx.conf:ro" \
    nginx:1.29-alpine >/dev/null
  sleep 2
}

snapshot() {   # $1 = file
  python3 - "$1" <<'EOF'
import json, sys, urllib.request
out = {}
for i in (1, 2, 3):
    with urllib.request.urlopen(f"http://localhost:1809{i}/api/ops/stats", timeout=10) as r:
        s = json.loads(r.read())
    out[f"pod-{i}"] = {"images": s["detector"]["total_images"], "annotate_images": s["annotate_inferences"],
                       "detection_cache": s["detection_cache"], "shed": s["requests_shed"],
                       "shared_cache": s["shared_cache"]}
json.dump(out, open(sys.argv[1], "w"), indent=1)
EOF
}

run() {   # $1 = label, $2 = redis url
  echo "==> $1"
  : >"$OUT/$1_warnings.log"
  start_pods "$2"
  snapshot "$OUT/$1_start.json"
  .venv/bin/locust -f locust/locustfile.py --headless -u "$USERS" -r 20 -t "${SECONDS_PER_RUN}s" \
    --host http://localhost:18090 --csv "$OUT/$1" --only-summary >"$OUT/$1_locust.log" 2>&1 &
  local lp=$!
  if [ "$1" = outage ]; then
    sleep $((SECONDS_PER_RUN / 3));     docker stop redis >/dev/null;  echo "    redis stopped at $((SECONDS_PER_RUN / 3)) s"
    sleep $((SECONDS_PER_RUN / 3));     docker start redis >/dev/null; echo "    redis started at $((2 * SECONDS_PER_RUN / 3)) s"
  fi
  wait "$lp" || true
  snapshot "$OUT/$1_end.json"
  for p in "${PODS[@]}"; do
    docker inspect -f "{{.Name}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}" "$p"
    docker logs "$p" 2>&1 | grep -E '"level": "(ERROR|WARNING)"' | sed "s/^/$p /" >>"$OUT/$1_warnings.log" || true
  done
}

docker run -d --name redis --network "$NET" redis:8.2-alpine >/dev/null
for r in $RUNS; do
  docker exec redis redis-cli FLUSHALL >/dev/null
  if [ "$r" = local ]; then run local ""; else run "$r" "redis://redis:6379/0"; fi
done
python3 "$OUT/summarise.py" "$OUT" | tee "$OUT/summary.txt"
