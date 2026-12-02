#!/usr/bin/env bash
# The second benchmark: load generated inside the cluster, so the service, not the path to it,
# sets the ceiling. See docs/EXPERIMENTS.md for what each step answers.
#
# Usage (PROJECT_ID must be set explicitly; nothing falls back to the gcloud default):
#   PROJECT_ID=... ./scripts/07_incluster.sh cluster    # 3 service nodes + 2 tainted load nodes
#   PROJECT_ID=... ./scripts/07_incluster.sh run        # 1, 2, 4, 8 pods, one after the other
#   PROJECT_ID=... ./scripts/07_incluster.sh bench      # inference backends on a service node
#   PROJECT_ID=... ./scripts/07_incluster.sh teardown   # delete the cluster, check for leftovers
set -euo pipefail
cd "$(dirname "$0")/.."
[ -n "${PROJECT_ID:-}" ] || { echo "set PROJECT_ID explicitly"; exit 1; }
source scripts/env.sh
G="--project $PROJECT_ID"
OUT=${OUT:-results/incluster}
WORKERS=${WORKERS:-5}
export STEP_SECONDS=${STEP_SECONDS:-120}      # two cache TTLs per step, so each step sees refreshes
export HOST=${HOST:-http://smartpark-api}      # where Locust sends the load; an Ingress IP for the L7 runs
# Wait for a pod to write its done-file; stop at once if the pod fails instead of waiting for ever.
wait_done() {   # pod file [every]
  until kubectl exec "$1" -- test -f "$2" 2>/dev/null; do
    case "$(kubectl get pod "$1" -o jsonpath='{.status.phase}')" in
      Failed|Succeeded) echo "$1 stopped before writing $2"; kubectl logs "$1" --all-containers --tail=40; return 1;;
    esac
    sleep "${3:-30}"
  done
}
render() { sed -e "s|\${IMAGE}|$IMAGE|g" -e "s|\${ASSETS_BUCKET}|$ASSETS_BUCKET|g" \
               -e "s|\${ASSETS_BASE_URL}|https://storage.googleapis.com/$ASSETS_BUCKET|g" "$1"; }

cluster() {
  gcloud container clusters create "$CLUSTER" $G --zone "$ZONE" --machine-type "$MACHINE_TYPE" \
    --disk-type "$DISK_TYPE" --disk-size 50 --num-nodes 3 --release-channel regular \
    --enable-ip-alias --scopes gke-default --no-enable-basic-auth --quiet
  gcloud container node-pools create loadgen $G --cluster "$CLUSTER" --zone "$ZONE" \
    --machine-type "$MACHINE_TYPE" --disk-type "$DISK_TYPE" --disk-size 50 --num-nodes 2 \
    --node-taints dedicated=loadgen:NoSchedule --quiet
  gcloud container clusters get-credentials "$CLUSTER" $G --zone "$ZONE"
  kubectl get nodes -L cloud.google.com/gke-nodepool
}

sample() {   # one snapshot of every service pod and every load worker
  local pods=$1 ts; ts=$(date +%s)
  kubectl top pods -l app=smartpark --no-headers 2>/dev/null | awk -v t="$ts" '{print t","$1","$2","$3}' >> "$OUT/pods_${pods}_cpu.csv" || true
  kubectl top pods -l app=locust-worker --no-headers 2>/dev/null | awk -v t="$ts" '{print t","$1","$2","$3}' >> "$OUT/pods_${pods}_loadgen_cpu.csv" || true
  for p in $(kubectl get pods -l app=smartpark -o name); do
    kubectl exec "$p" -c api -- python -c "
import json, urllib.request as u
g = lambda p: json.load(u.urlopen('http://127.0.0.1:8000' + p, timeout=10))
s, a = g('/api/ops/stats'), g('/api/ops/active-users?scope=local&window=$STEP_SECONDS')
print(json.dumps({'ts': $ts, 'pod': s['pod'], 'requests_in_step': a['requests_in_window'], 'stats': s}))
" >> "$OUT/pods_${pods}_podstats.jsonl" 2>/dev/null || true
  done
}

one() {   # pods start step max
  local pods=$1 start=$2 step=$3 max=$4
  echo "== $pods pod(s): $start to $max users in steps of $step, $STEP_SECONDS s each"
  kubectl scale deploy/smartpark-api --replicas="$pods"
  kubectl rollout restart deploy/smartpark-api          # every configuration starts on cold caches
  kubectl rollout status deploy/smartpark-api --timeout=600s
  kubectl get pods -l app=smartpark -o wide > "$OUT/pods_${pods}_placement.txt"
  sleep 20
  WORKERS=$WORKERS PODS=$pods START=$start STEP=$step MAX=$max \
    envsubst '${WORKERS} ${PODS} ${START} ${STEP} ${MAX} ${STEP_SECONDS} ${HOST}' < k8s/experiments/master.yaml | kubectl apply -f -
  kubectl wait --for=condition=Ready pod/locust-master --timeout=180s
  until kubectl exec locust-master -- test -f /out/done 2>/dev/null; do
    [ "$(kubectl get pod locust-master -o jsonpath='{.status.phase}')" = Failed ] && {
      echo "locust-master failed"; kubectl logs locust-master --tail=40; return 1; }
    sleep "$STEP_SECONDS"; sample "$pods"
  done
  kubectl cp locust-master:/out "$OUT/tmp_$pods" >/dev/null
  mv "$OUT/tmp_$pods"/pods_"${pods}"_* "$OUT/"; rm -rf "$OUT/tmp_$pods"
  kubectl logs locust-master > "$OUT/pods_${pods}_master.log"
  kubectl logs -l app=locust-worker --tail=-1 --prefix > "$OUT/pods_${pods}_workers.log" || true
  kubectl delete pod locust-master --wait=true
}

run() {
  mkdir -p "$OUT"
  render k8s/configmap.yaml | kubectl apply -f -
  render k8s/deployment.yaml | kubectl apply -f -
  kubectl apply -f k8s/service.yaml -f k8s/pdb.yaml
  kubectl create configmap locustfile --from-file=locustfile.py=locust/locustfile.py \
    --dry-run=client -o yaml | kubectl apply -f -
  kubectl apply -f k8s/experiments/locust.yaml
  kubectl scale deploy/locust-worker --replicas="$WORKERS"
  kubectl rollout status deploy/locust-worker --timeout=300s
  # "pods start step max", one configuration per entry; override with CONFIGS="8 1200 400 3600;4 600 200 1800"
  local list
  if [ -n "${CONFIGS:-}" ]; then IFS=';' read -ra list <<< "$CONFIGS"
  else list=("1 150 50 450" "2 300 100 900" "4 600 200 1800" "8 1200 400 3600"); fi
  for cfg in "${list[@]}"; do
    # shellcheck disable=SC2086
    one $cfg
  done
}

bench() {
  mkdir -p "$OUT"
  kubectl create configmap bench-inference --from-file=bench_inference.py=scripts/bench_inference.py \
    --dry-run=client -o yaml | kubectl apply -f -
  render k8s/experiments/bench-inference.yaml | kubectl apply -f -
  kubectl wait --for=condition=Ready pod/bench-inference --timeout=900s
  wait_done bench-inference /work/done 30
  kubectl cp bench-inference:/work/result.json "$OUT/inference_backends.json" >/dev/null
  kubectl logs bench-inference > "$OUT/inference_backends.log"
  kubectl delete pod bench-inference --wait=false
}

teardown() {
  kubectl delete svc smartpark-api --wait=true || true     # release the load balancer first
  gcloud container clusters delete "$CLUSTER" $G --zone "$ZONE" --quiet
  echo "== leftovers (each list should be empty)"
  gcloud compute forwarding-rules list $G --format="value(name)"
  gcloud compute target-pools list $G --format="value(name)"
  gcloud compute disks list $G --format="value(name)"
  gcloud compute addresses list $G --format="value(name)"
  gcloud compute instances list $G --format="value(name)"
}

"${1:?usage: $0 cluster|run|bench|teardown}"
