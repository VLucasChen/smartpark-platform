#!/usr/bin/env bash
# Does the layer-7 Ingress in k8s/ingress.yaml work, and does it spread requests more evenly than the
# layer-4 Service? An earlier deployment never saw the Ingress backend become healthy, and the in-cluster
# benchmark measured one pod taking twice the requests of another behind the Service.
#
# Deploys the service with three pods and the Ingress, runs a load through the Service while Google builds
# the HTTP load balancer, waits for the Ingress to report healthy backends, checks it answers, then runs
# the same load through it. Saves the Ingress's state and the load balancer's backend health either way.
#
# Needs one service node (three pods) and one tainted `loadgen` node (terraform/ with min_nodes = 1,
# max_nodes = 1, loadgen_nodes = 1), and the image and assets already uploaded. Delete the Ingress before
# the cluster: the load balancer it creates lives outside the cluster and is not deleted with it.
#
# Usage: PROJECT_ID=... TAG=v13 ./scripts/09_ingress.sh
set -euo pipefail
cd "$(dirname "$0")/.."
[ -n "${PROJECT_ID:-}" ] || { echo "set PROJECT_ID explicitly"; exit 1; }
source scripts/env.sh
export OUT=${OUT:-results/ingress} WORKERS=${WORKERS:-2} RESTART_BY_SCALE=1
mkdir -p "$OUT"

render() { sed -e "s|\${IMAGE}|$IMAGE|g" -e "s|\${ASSETS_BUCKET}|$ASSETS_BUCKET|g" "$1"; }
render k8s/configmap.yaml | kubectl apply -f -
render k8s/deployment.yaml | kubectl apply -f -
kubectl scale deploy/smartpark-api --replicas=3
kubectl apply -f k8s/service.yaml -f k8s/pdb.yaml -f k8s/ingress.yaml

# 1. Layer 4, while the HTTP load balancer is being built.
ONLY=l4 ./scripts/08_liveness.sh

# 2. Wait up to 20 minutes for an address and for every backend to report HEALTHY.
ip="" backends="" waited=0
until [ "$waited" -ge 1200 ]; do
  ip=$(kubectl get ingress smartpark-api -o jsonpath='{.status.loadBalancer.ingress[0].ip}' 2>/dev/null || true)
  backends=$(kubectl get ingress smartpark-api -o jsonpath='{.metadata.annotations.ingress\.kubernetes\.io/backends}' 2>/dev/null || true)
  if [ -n "$ip" ] && [[ "$backends" == *HEALTHY* ]] && [[ "$backends" != *UNHEALTHY* ]] && [[ "$backends" != *Unknown* ]]; then
    break
  fi
  sleep 20; waited=$((waited + 20))
done
echo "address=${ip:-none} after ${waited}s; backends=${backends:-none}" | tee "$OUT/ingress_status.txt"
kubectl describe ingress smartpark-api > "$OUT/ingress_describe.txt" 2>&1 || true
kubectl get events --sort-by=.lastTimestamp -o wide > "$OUT/ingress_events.txt" 2>&1 || true
for bs in $(gcloud compute backend-services list --project "$PROJECT_ID" --format='value(name)' 2>/dev/null); do
  echo "== $bs"; gcloud compute backend-services get-health "$bs" --global --project "$PROJECT_ID" 2>&1
done > "$OUT/backend_health.txt" || true
if [ -z "$ip" ] || [[ "$backends" != *HEALTHY* ]] || [[ "$backends" == *UNHEALTHY* ]] || [[ "$backends" == *Unknown* ]]; then
  echo "the Ingress did not become healthy within 20 minutes; evidence is in $OUT"; exit 4
fi

# 3. It answers: ten consecutive 200s from /readyz through the load balancer, then one real query.
ok=0
for _ in $(seq 1 60); do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://$ip/readyz" || true)
  if [ "$code" = 200 ]; then ok=$((ok + 1)); else ok=0; fi
  [ "$ok" -ge 10 ] && break
  sleep 3
done
{ echo "consecutive 200s from /readyz: $ok"
  curl -s --max-time 30 "http://$ip/api/find-carparks?uuid=ingress-check&n=3" | head -c 600; echo; } | tee "$OUT/smoke.txt"
[ "$ok" -ge 10 ] || { echo "the Ingress is healthy but does not answer reliably"; exit 5; }

# 4. Layer 7: the same load, through the Ingress.
ONLY=l7 HOST="http://$ip" SETTLE_SECONDS=90 ./scripts/08_liveness.sh
