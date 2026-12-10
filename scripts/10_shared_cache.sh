#!/usr/bin/env bash
# What does a shared detection cache buy? docs/EXPERIMENTS.md (section 2) found each pod repeating its
# neighbours' detector work, 40% to 65% of its CPU. This runs the capacity benchmark of section 1 on four and
# eight pods twice each, in the same cluster, once with each pod's own caches and once with counts and pictures
# shared through one Redis (k8s/experiments/redis.yaml). Only SMARTPARK_REDIS_URL changes between the two.
# Redis runs in both, so the pods are packed the same way.
#
# Needs a cluster with three service nodes for four pods, four for eight (see below), a tainted `loadgen` pool, the image (built from this commit) and
# the assets already uploaded, and the deployment created and set up by scripts/06_workload_identity.sh.
#
# Usage: PROJECT_ID=... CLUSTER=... TAG=v15 DEADLINE=<epoch s> ./scripts/10_shared_cache.sh
#        ONLY="shared8" runs just the named configurations.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -n "${PROJECT_ID:-}" ] || { echo "set PROJECT_ID explicitly"; exit 1; }
source scripts/env.sh
OUT=${OUT:-results/shared-cache}
WORKERS=${WORKERS:-5}
export STEP_SECONDS=${STEP_SECONDS:-120}
export HOST=${HOST:-http://smartpark-api}
DEADLINE=${DEADLINE:-0}     # epoch seconds; 0 = none. Checked before every configuration.
REDIS_URL="redis://smartpark-redis:6379/0"

render() { sed -e "s|\${IMAGE}|$IMAGE|g" -e "s|\${ASSETS_BUCKET}|$ASSETS_BUCKET|g" "$1"; }

check_time() {
  if [ "$DEADLINE" -gt 0 ] && [ "$(date -u +%s)" -ge "$DEADLINE" ]; then
    echo "deadline reached, stopping before $1"; exit 3
  fi
}

evidence() {   # dir
  local d=$1
  kubectl get pods -o wide > "$d/pods.txt"
  kubectl get pods -l app=smartpark \
    -o jsonpath='{range .items[*]}{.metadata.name}{" restarts="}{.status.containerStatuses[0].restartCount}{" last="}{.status.containerStatuses[0].lastState.terminated.reason}{" exit="}{.status.containerStatuses[0].lastState.terminated.exitCode}{"\n"}{end}' \
    > "$d/restarts.txt"
  kubectl get events --sort-by=.lastTimestamp -o wide > "$d/events.txt"
  kubectl top pod -l app=smartpark-redis --no-headers > "$d/redis_cpu_end.txt" 2>/dev/null || true
  kubectl exec deploy/smartpark-redis -- redis-cli info stats > "$d/redis_stats.txt" 2>/dev/null || true
  kubectl exec deploy/smartpark-redis -- redis-cli info memory > "$d/redis_memory.txt" 2>/dev/null || true
  for p in $(kubectl get pods -l app=smartpark -o name); do
    kubectl logs "$p" -c api --tail=-1 | grep -E '"level": "(ERROR|WARNING)"' > "$d/warnings_$(basename "$p").log" || true
  done
}

sample() {     # dir: one snapshot of every service pod, the load workers and Redis
  local d=$1 ts; ts=$(date +%s)
  kubectl top pods -l app=smartpark --no-headers 2>/dev/null | awk -v t="$ts" '{print t","$1","$2","$3}' >> "$d/cpu.csv" || true
  kubectl top pods -l app=locust-worker --no-headers 2>/dev/null | awk -v t="$ts" '{print t","$1","$2","$3}' >> "$d/loadgen_cpu.csv" || true
  kubectl top pods -l app=smartpark-redis --no-headers 2>/dev/null | awk -v t="$ts" '{print t","$1","$2","$3}' >> "$d/redis_cpu.csv" || true
  for p in $(kubectl get pods -l app=smartpark -o name); do
    kubectl exec "$p" -c api -- python -c "
import json, urllib.request as u
g = lambda p: json.load(u.urlopen('http://127.0.0.1:8000' + p, timeout=10))
s, a = g('/api/ops/stats'), g('/api/ops/active-users?scope=local&window=$STEP_SECONDS')
print(json.dumps({'ts': $ts, 'pod': s['pod'], 'requests_in_step': a['requests_in_window'], 'stats': s}))
" >> "$d/podstats.jsonl" 2>/dev/null || true
  done
}

one() {   # name pods start step max redis_url
  local name=$1 pods=$2 start=$3 step=$4 max=$5 redis=$6 d="$OUT/$1"
  check_time "$name"
  mkdir -p "$d"
  echo "== $name: $pods pod(s), $start to $max users in steps of $step, redis='$redis'"
  echo "pods=$pods start=$start step=$step max=$max step_seconds=$STEP_SECONDS redis_url=$redis image=$TAG host=$HOST workers=$WORKERS" > "$d/config.txt"
  kubectl set env deploy/smartpark-api -c api SMARTPARK_REDIS_URL="$redis"
  kubectl scale deploy/smartpark-api --replicas="$pods"
  # Cold caches for every configuration, in the pods and in Redis.
  kubectl rollout restart deploy/smartpark-api
  kubectl rollout status deploy/smartpark-api --timeout=600s || {
    echo "rollout did not finish"; kubectl get pods -o wide; evidence "$d"
    kubectl describe pods -l app=smartpark > "$d/describe_pods.txt"; return 1; }
  kubectl exec deploy/smartpark-redis -- redis-cli flushall >/dev/null
  sleep 20
  WORKERS=$WORKERS PODS=$pods START=$start STEP=$step MAX=$max \
    envsubst '${WORKERS} ${PODS} ${START} ${STEP} ${MAX} ${STEP_SECONDS} ${HOST}' < k8s/experiments/master.yaml | kubectl apply -f -
  kubectl wait --for=condition=Ready pod/locust-master --timeout=180s
  until kubectl exec locust-master -- test -f /out/done 2>/dev/null; do
    [ "$(kubectl get pod locust-master -o jsonpath='{.status.phase}')" = Failed ] && {
      echo "locust-master failed"; kubectl logs locust-master --tail=40; evidence "$d"; return 1; }
    sleep "$STEP_SECONDS"; sample "$d"
    kubectl cp locust-master:/out "$d/partial" >/dev/null 2>&1 || true   # survives a cloud-side stop
  done
  evidence "$d"
  kubectl cp locust-master:/out "$d/tmp" >/dev/null
  mv "$d"/tmp/* "$d/"; rm -rf "$d/tmp" "$d/partial"
  kubectl logs locust-master > "$d/master.log"
  kubectl delete pod locust-master --wait=true
  echo "== $name done"
}

mkdir -p "$OUT"
render k8s/configmap.yaml | kubectl apply -f -
# Applied only if absent: scripts/06_workload_identity.sh patches the init container and service account
# of the deployment it finds, and applying the manifest again would undo that.
kubectl get deploy smartpark-api >/dev/null 2>&1 || render k8s/deployment.yaml | kubectl apply -f -
kubectl apply -f k8s/service.yaml -f k8s/pdb.yaml -f k8s/experiments/redis.yaml
kubectl rollout status deploy/smartpark-redis --timeout=300s
kubectl create configmap locustfile --from-file=locustfile.py=locust/locustfile.py \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f k8s/experiments/locust.yaml
kubectl scale deploy/locust-worker --replicas="$WORKERS"
kubectl rollout status deploy/locust-worker --timeout=300s

run() {
  if [ -z "${ONLY:-}" ] || [[ " $ONLY " == *" $1 "* ]]; then one "$@"; fi
}
# 8 pods need a fourth service node: with 1 vCPU each, three e2-standard-4 nodes hold the 8 pods but not
# the extra pod a rolling restart adds, once Redis takes half a core.
# The per-pod ramps are the ones behind the published capacities (700 and 1,000 users). The shared runs go
# higher, in case sharing moves the capacity past the old ramp's top step.
run local4   4 200 100 800  ""
run shared4  4 200 100 1600 "$REDIS_URL"
run local8   8 400 200 2000 ""
run shared8  8 400 200 3000 "$REDIS_URL"
