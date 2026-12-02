#!/usr/bin/env bash
# Does the liveness probe restart saturated pods? The in-cluster benchmark saw pods restart at four and
# eight replicas and could not say why, because the cluster's events were deleted with it. This runs the
# same load twice on four pods, changing only the liveness probe, and keeps the evidence each time.
# A third run measures two pods from a lower start, which the first benchmark never reached.
#
# Needs a cluster with three service nodes and a tainted `loadgen` pool (terraform/ with
# loadgen_nodes = 2, or scripts/07_incluster.sh cluster), and the image and assets already uploaded.
#
# Usage: PROJECT_ID=... CLUSTER=... TAG=v13 ./scripts/08_liveness.sh
set -euo pipefail
cd "$(dirname "$0")/.."
[ -n "${PROJECT_ID:-}" ] || { echo "set PROJECT_ID explicitly"; exit 1; }
source scripts/env.sh
OUT=${OUT:-results/liveness}
WORKERS=${WORKERS:-5}
export STEP_SECONDS=${STEP_SECONDS:-120}
export HOST=${HOST:-http://smartpark-api}      # where Locust sends the load; an Ingress IP for the L7 runs
DEADLINE=${DEADLINE:-0}     # epoch seconds; 0 = none. Checked before every configuration.

render() { sed -e "s|\${IMAGE}|$IMAGE|g" -e "s|\${ASSETS_BUCKET}|$ASSETS_BUCKET|g" "$1"; }

check_time() {
  if [ "$DEADLINE" -gt 0 ] && [ "$(date -u +%s)" -ge "$DEADLINE" ]; then
    echo "deadline reached, stopping before $1"; exit 3
  fi
}

liveness() {   # timeoutSeconds failureThreshold
  kubectl patch deploy/smartpark-api --type=json -p "[
    {\"op\":\"replace\",\"path\":\"/spec/template/spec/containers/0/livenessProbe/timeoutSeconds\",\"value\":$1},
    {\"op\":\"replace\",\"path\":\"/spec/template/spec/containers/0/livenessProbe/failureThreshold\",\"value\":$2}]"
}

evidence() {   # dir: what a later reader needs to say why a pod restarted
  local d=$1
  kubectl get pods -l app=smartpark -o wide > "$d/pods.txt"
  kubectl get pods -l app=smartpark \
    -o jsonpath='{range .items[*]}{.metadata.name}{" restarts="}{.status.containerStatuses[0].restartCount}{" last="}{.status.containerStatuses[0].lastState.terminated.reason}{" exit="}{.status.containerStatuses[0].lastState.terminated.exitCode}{" at="}{.status.containerStatuses[0].lastState.terminated.finishedAt}{"\n"}{end}' \
    > "$d/restarts.txt"
  kubectl describe pods -l app=smartpark > "$d/describe.txt"
  kubectl get events --sort-by=.lastTimestamp -o wide > "$d/events.txt"
  for p in $(kubectl get pods -l app=smartpark -o name); do
    kubectl logs "$p" -c api --previous --tail=300 > "$d/previous_$(basename "$p").log" 2>/dev/null || rm -f "$d/previous_$(basename "$p").log"
  done
}

sample() {     # dir pods: one snapshot of every service pod and load worker
  local d=$1 ts; ts=$(date +%s)
  kubectl top pods -l app=smartpark --no-headers 2>/dev/null | awk -v t="$ts" '{print t","$1","$2","$3}' >> "$d/cpu.csv" || true
  kubectl top pods -l app=locust-worker --no-headers 2>/dev/null | awk -v t="$ts" '{print t","$1","$2","$3}' >> "$d/loadgen_cpu.csv" || true
  kubectl get pods -l app=smartpark --no-headers 2>/dev/null | awk -v t="$ts" '{print t","$1","$2","$4}' >> "$d/pod_status.csv" || true
  for p in $(kubectl get pods -l app=smartpark -o name); do
    kubectl exec "$p" -c api -- python -c "
import json, urllib.request as u
g = lambda p: json.load(u.urlopen('http://127.0.0.1:8000' + p, timeout=10))
s, a = g('/api/ops/stats'), g('/api/ops/active-users?scope=local&window=$STEP_SECONDS')
print(json.dumps({'ts': $ts, 'pod': s['pod'], 'requests_in_step': a['requests_in_window'], 'stats': s}))
" >> "$d/podstats.jsonl" 2>/dev/null || true
  done
}

one() {   # name pods start step max liveness_timeout liveness_failures
  local name=$1 pods=$2 start=$3 step=$4 max=$5 d="$OUT/$1"
  check_time "$name"
  mkdir -p "$d"
  echo "== $name: $pods pod(s), $start to $max users in steps of $step, liveness timeout $6 s x $7 failures"
  echo "pods=$pods start=$start step=$step max=$max step_seconds=$STEP_SECONDS liveness_timeout=$6 liveness_failures=$7 image=$TAG host=$HOST workers=$WORKERS" > "$d/config.txt"
  kubectl scale deploy/smartpark-api --replicas="$pods"
  liveness "$6" "$7"
  # Every configuration starts on cold caches. A rolling restart needs a free slot for the surge
  # pod; on a single full node, RESTART_BY_SCALE=1 replaces the pods by scaling to zero instead.
  if [ "${RESTART_BY_SCALE:-0}" = 1 ]; then
    kubectl scale deploy/smartpark-api --replicas=0
    kubectl wait --for=delete pod -l app=smartpark --timeout=180s || true
    kubectl scale deploy/smartpark-api --replicas="$pods"
  else
    kubectl rollout restart deploy/smartpark-api
  fi
  kubectl rollout status deploy/smartpark-api --timeout=600s
  # Behind an Ingress the load balancer has to register the new pods' addresses first.
  sleep "${SETTLE_SECONDS:-20}"
  WORKERS=$WORKERS PODS=$pods START=$start STEP=$step MAX=$max \
    envsubst '${WORKERS} ${PODS} ${START} ${STEP} ${MAX} ${STEP_SECONDS} ${HOST}' < k8s/experiments/master.yaml | kubectl apply -f -
  kubectl wait --for=condition=Ready pod/locust-master --timeout=180s
  until kubectl exec locust-master -- test -f /out/done 2>/dev/null; do
    [ "$(kubectl get pod locust-master -o jsonpath='{.status.phase}')" = Failed ] && {
      echo "locust-master failed"; kubectl logs locust-master --tail=40; evidence "$d"; return 1; }
    sleep "$STEP_SECONDS"; sample "$d"
    # Copy Locust's files out after every step, so a cluster deleted by a cloud-side stop
    # does not take the whole run with it.
    kubectl cp locust-master:/out "$d/partial" >/dev/null 2>&1 || true
  done
  evidence "$d"
  kubectl cp locust-master:/out "$d/tmp" >/dev/null
  mv "$d"/tmp/* "$d/"; rm -rf "$d/tmp"
  kubectl logs locust-master > "$d/master.log"
  kubectl delete pod locust-master --wait=true
  echo "== $name done: $(grep -c . "$d/restarts.txt") pods; $(awk -F'restarts=' '{split($2,a," "); s+=a[1]} END {print s}' "$d/restarts.txt") restarts"
}

mkdir -p "$OUT"
render k8s/configmap.yaml | kubectl apply -f -
render k8s/deployment.yaml | kubectl apply -f -
kubectl apply -f k8s/service.yaml -f k8s/pdb.yaml
kubectl create configmap locustfile --from-file=locustfile.py=locust/locustfile.py \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f k8s/experiments/locust.yaml
kubectl scale deploy/locust-worker --replicas="$WORKERS"
kubectl rollout status deploy/locust-worker --timeout=300s

# Same load both times; only the liveness probe changes. 3 s x 3 is the shipped probe.
# ONLY="pods8" runs just the named configurations.
run() {
  if [ -z "${ONLY:-}" ] || [[ " $ONLY " == *" $1 "* ]]; then one "$@"; fi
}
run baseline 4 400 200 1600 3 3
run relaxed  4 400 200 1600 10 6
run pods2    2 200 100 800  3 3
# Eight and four pods with the relaxed probe, from a start low enough to find the capacity:
# the first step is dropped as warm-up, so it must sit below the capacity being measured.
run pods8    8 400 200 2000 10 6
run pods4    4 200 100 800  10 6
# Layer 4 against layer 7 (scripts/09_ingress.sh): the same load on three pods, below their capacity,
# sent once through the Service and once through the Ingress, whose address 09 passes in HOST.
run l4       3 100 100 400  10 6
run l7       3 100 100 400  10 6
