#!/usr/bin/env bash
# Run the Locust step-load benchmark against 1, 2, 4 and 8 pods. Results -> results/pods_N_*.csv
# Usage: ./scripts/05_benchmark.sh http://<LB-IP>   (run from a machine with locust installed)
#   env: PODS="1 2 4 8" STEP_USERS=10 STEP_SECONDS=60 MAX_USERS=120 SPAWN_RATE=10
set -euo pipefail
cd "$(dirname "$0")/.."
HOST="${1:?usage: $0 http://<LB-IP>}"
PODS="${PODS:-1 2 4 8}"
# The shape that produced the shipped results, and the default so that the script and the
# documentation cannot drift apart: 12 steps of 30 users, 40 s each, up to 360. An earlier
# default of 6 users up to 60 could not differentiate the configurations, because one pod
# alone serves ~29 req/s and 60 users with 1-3 s think time can only demand ~30 req/s.
export LOCUST_SHAPE=step STEP_USERS="${STEP_USERS:-30}" STEP_SECONDS="${STEP_SECONDS:-40}" \
       MAX_USERS="${MAX_USERS:-360}" SPAWN_RATE="${SPAWN_RATE:-30}"
mkdir -p results
kubectl delete hpa smartpark-api --ignore-not-found      # the HPA would fight manual scaling
for n in $PODS; do
  echo "=== scaling to $n pod(s) ==="
  kubectl scale deploy/smartpark-api --replicas="$n"
  kubectl rollout status deploy/smartpark-api --timeout=600s
  kubectl get pods -l app=smartpark -o wide
  # Wait for every replica to appear in the Service endpoints, then let the LB settle.
  until [ "$(kubectl get endpoints smartpark-api -o jsonpath='{.subsets[0].addresses}' | tr -cd '{' | wc -c)" -ge "$n" ]; do sleep 5; done
  # Endpoints being ready is not the load balancer being ready: it programs its backends
  # asynchronously, and requests sent before that finishes fail at the connection layer
  # (HTTP 0) and are charged to the service. Wait for 10 consecutive successes instead.
  ok=0
  for _ in $(seq 1 120); do
    if curl -fsS -m 5 -o /dev/null "$HOST/healthz"; then ok=$((ok + 1)); else ok=0; fi
    [ "$ok" -ge 10 ] && break
    sleep 2
  done
  # Locust appends to an existing _stats_history.csv, which silently merges two runs into one
  # file. Start each configuration from an empty set.
  rm -f "results/pods_${n}"_*.csv "results/pods_${n}.html"
  # --exit-code-on-error 0: load shedding (503) is deliberate behaviour under overload,
  # so a run with failures must not abort the remaining configurations under `set -e`.
  locust -f locust/locustfile.py --host "$HOST" --headless --only-summary \
         --exit-code-on-error 0 \
         --csv "results/pods_${n}" --html "results/pods_${n}.html"
done
echo "done – now: python scripts/plot_results.py"
