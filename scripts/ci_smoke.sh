#!/usr/bin/env bash
# Start the production image and check the real inference path: torch and ultralytics load a YOLO model and
# serve requests, with the deployed settings and the pod's CPU and memory limits.
#
# The project's own weights and camera images are not in this repository, so this uses the public yolov8n
# model and the synthetic demo pictures. yolov8n does not know the `empty` and `occupied` classes, so the counts
# are meaningless here: this checks that the service starts, warms up and answers, not that its answers are right.
#
# Usage: scripts/ci_smoke.sh [image]        (default smartpark-api:ci; CI runs it after building the image)
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE="${1:-smartpark-api:ci}"
PORT="${PORT:-18080}"
NAME="smartpark-smoke-$$"
MODEL_URL="https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov8n.pt"
MODEL_SHA256="f59b3d833e2ff32e194b5bb8e08d211dc7c5bdf144b90d2c8412c47ccfc83b36"
WORK="$(mktemp -d)"
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT
fail() { echo "SMOKE FAILED: $*"; echo "--- container log (last 40 lines)"; docker logs "$NAME" 2>&1 | tail -40 || true; exit 1; }

echo "==> public model"
curl -fsSL --retry 3 -o "$WORK/model.pt" "$MODEL_URL"
python3 -c "import hashlib,sys; h=hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest(); sys.exit(0 if h==sys.argv[2] else f'yolov8n.pt checksum {h} != {sys.argv[2]}')" "$WORK/model.pt" "$MODEL_SHA256"

echo "==> synthetic camera images, drawn by the image's own code"
mkdir -p "$WORK/images" && chmod 777 "$WORK/images"      # the image runs as uid 1000
docker run --rm -v "$WORK/images:/out" "$IMAGE" python -c \
  "from app.services.demo_lot import render
for i in range(36): render(i)[0].save(f'/out/demo_{i:03d}.jpg', 'JPEG', quality=85)"

echo "==> deployed settings from k8s/configmap.yaml"
python3 - "$WORK/env" <<'EOF'
import re, sys
with open("k8s/configmap.yaml") as src, open(sys.argv[1], "w") as out:
    for line in src:
        m = re.match(r'\s*(SMARTPARK_[A-Z_]+):\s*"([^"]*)"', line)
        if m and m.group(1) != "SMARTPARK_PEER_SERVICE":      # no headless Service outside Kubernetes
            out.write(f"{m.group(1)}={m.group(2)}\n")
EOF

echo "==> start with the pod's limits (1 CPU, 1.5 GiB, no swap)"
docker run -d --name "$NAME" --cpus=1 --memory=1536m --memory-swap=1536m -p "$PORT:8000" --env-file "$WORK/env" \
  -v "$WORK/model.pt:/models/model.pt:ro" -v "$WORK/images:/data/images:ro" "$IMAGE" >/dev/null
for _ in $(seq 1 120); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "localhost:$PORT/readyz")" = 200 ] && break
  [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" = true ] || fail "container exited"
  sleep 2
done

echo "==> checks"
python3 - "$PORT" <<'EOF' || fail "a check did not pass"
import json, sys, urllib.request
base = f"http://localhost:{sys.argv[1]}"
def get(path):
    with urllib.request.urlopen(base + path, timeout=120) as r:
        return r.status, json.loads(r.read())
def check(ok, what):
    print(("  ok    " if ok else "  FAIL  ") + what)
    if not ok:
        sys.exit(1)
s, d = get("/readyz");                        check(s == 200 and d == {"status": "ready", "detector": "yolo"}, f"/readyz {d}")
s, d = get("/api/find-carparks?uuid=ci&n=3"); check(s == 200 and d["status"] == "success" and d["returned_n"] == 3, "find-carparks n=3 answers with 3 car parks")
s, d = get("/api/find-carparks?uuid=ci2&n=10"); check(d["returned_n"] == 10 and d["queried_carparks"] == 20, "find-carparks n=10 queries 20 car parks (2n) and returns 10")
s, d = get("/api/annotate-carpark?carpark_id=CBD_001"); check(s == 200 and len(d.get("image_base64") or "") > 1000, "annotate-carpark returns a drawn frame")
s, d = get("/api/ops/stats");                 check(d["detector"]["backend"] == "yolo" and d["detector"]["total_images"] >= 20, f"the model ran on {d['detector']['total_images']} images")
EOF
LOG="$(docker logs "$NAME" 2>&1)"
echo "$LOG" | grep -q '"msg": "warmup complete", "torch_threads": 1' || fail "the warm-up log does not show 1 torch thread in force"
echo "  ok    warm-up reports 1 torch thread in force (the ultralytics reset is undone)"
! echo "$LOG" | grep -q '"level": "ERROR"' || fail "the log has ERROR lines"
echo "  ok    no ERROR in the log"
[ "$(docker inspect -f '{{.RestartCount}} {{.State.OOMKilled}}' "$NAME")" = "0 false" ] || fail "restarted or OOM-killed"
echo "  ok    no restart, no OOM kill"
echo "SMOKE PASSED"
