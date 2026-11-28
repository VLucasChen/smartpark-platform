#!/usr/bin/env bash
# Render the manifests (image + bucket) and apply them. Safe to re-run.
# Usage: ./scripts/04_deploy.sh            # deployment + service + PDB (no HPA)
#        WITH_HPA=1 ./scripts/04_deploy.sh # also apply the autoscaler
set -euo pipefail
cd "$(dirname "$0")/.."; source scripts/env.sh
render() { sed -e "s|\${IMAGE}|$IMAGE|g" -e "s|\${ASSETS_BUCKET}|$ASSETS_BUCKET|g" "$1"; }
render k8s/configmap.yaml | kubectl apply -f -
render k8s/deployment.yaml | kubectl apply -f -
kubectl apply -f k8s/service.yaml -f k8s/pdb.yaml
[ "${WITH_HPA:-0}" = "1" ] && kubectl apply -f k8s/hpa.yaml
kubectl rollout status deploy/smartpark-api --timeout=300s
echo "waiting for external IP..."
for _ in $(seq 1 60); do
  IP=$(kubectl get svc smartpark-api -o jsonpath='{.status.loadBalancer.ingress[0].ip}' 2>/dev/null || true)
  [ -n "$IP" ] && break; sleep 5
done
echo "API: http://$IP/   docs: http://$IP/docs   dashboard: http://$IP/api/ops/dashboard"
curl -s "http://$IP/api/find-carparks?uuid=smoke&n=3" | head -c 600; echo
