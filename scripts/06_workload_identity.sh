#!/usr/bin/env bash
# Let the pods read a private assets bucket, authenticating with Workload Identity (and remove public access if it was granted).
#
# What it does:
#   1. enables Workload Identity on the cluster and its node pool (two in-place updates, measured at 10 and 7 min)
#   2. creates a Google service account with objectViewer on the assets bucket only
#   3. binds it to the in-cluster ServiceAccount `smartpark` (no key files involved)
#   4. swaps the init container to `google/cloud-sdk:slim`, which uses that identity
#   5. removes public access from the bucket, restarts the Deployment and waits for the rollout
#
# Usage: PROJECT_ID=... ./scripts/06_workload_identity.sh
#        (for a cluster made by terraform/, add CLUSTER=<its name> NODE_POOL=main)
set -euo pipefail
cd "$(dirname "$0")/.."; source scripts/env.sh
GSA="smartpark-assets@${PROJECT_ID}.iam.gserviceaccount.com"
NODE_POOL="${NODE_POOL:-default-pool}"      # the pool made by 01_setup_gcp.sh; terraform/ calls it "main"

echo "==> enabling Workload Identity on the cluster (in-place update: measured 10 min, then the node pool update below took about 7 more)"
# Skipped when already done, for example on a cluster created with --workload-pool.
if [ "$(gcloud container clusters describe "$CLUSTER" --zone "$ZONE" --format='value(workloadIdentityConfig.workloadPool)')" \
     = "${PROJECT_ID}.svc.id.goog" ]; then
  echo "   already enabled on the cluster"
else
  gcloud container clusters update "$CLUSTER" --zone "$ZONE" \
    --workload-pool="${PROJECT_ID}.svc.id.goog" --quiet
fi
if [ "$(gcloud container node-pools describe "$NODE_POOL" --cluster "$CLUSTER" --zone "$ZONE" \
        --format='value(config.workloadMetadataConfig.mode)')" = GKE_METADATA ]; then
  echo "   already enabled on the node pool"
else
  gcloud container node-pools update "$NODE_POOL" --cluster "$CLUSTER" --zone "$ZONE" \
    --workload-metadata=GKE_METADATA --quiet
fi

echo "==> creating the Google service account"
gcloud iam service-accounts describe "$GSA" >/dev/null 2>&1 || \
gcloud iam service-accounts create smartpark-assets --display-name "SmartPark asset reader"

# A service account that has just been created can take a while to be visible to IAM: a binding made at once
# failed once with "does not exist" (docs/POSTMORTEMS.md, entry 11). Retry for up to two minutes.
retry() {
  local i
  for i in $(seq 1 12); do
    "$@" >/dev/null 2>&1 && return 0
    echo "   not visible to IAM yet; retrying in 10 s ($i/12)"; sleep 10
  done
  "$@"    # the last try shows its error
}

echo "==> granting read-only access to the assets bucket ONLY (least privilege)"
retry gcloud storage buckets add-iam-policy-binding "gs://$ASSETS_BUCKET" \
  --member="serviceAccount:$GSA" --role=roles/storage.objectViewer

echo "==> letting the Kubernetes SA impersonate it"
retry gcloud iam service-accounts add-iam-policy-binding "$GSA" \
  --role roles/iam.workloadIdentityUser \
  --member "serviceAccount:${PROJECT_ID}.svc.id.goog[default/smartpark]"

sed -e "s|\${PROJECT_ID}|$PROJECT_ID|g" k8s/workload-identity.yaml | kubectl apply -f -

# A merge patch REPLACES the initContainers array rather than merging into it, so every field
# the new entry omits is dropped. Leaving out resources here silently demoted the Pod from
# Guaranteed to Burstable QoS - the same defect this project already fixed once in the manifest.
echo "==> pointing the Deployment at the new ServiceAccount and an SDK-capable init image"
kubectl patch deploy smartpark-api --type merge -p '{
  "spec": {"template": {"spec": {
    "serviceAccountName": "smartpark",
    "initContainers": [{
      "name": "fetch-assets",
      "image": "google/cloud-sdk:slim",
      "command": ["/bin/sh","-ec"],
      "args": ["gcloud storage cp \"gs://$ASSETS_BUCKET/$MODEL_OBJECT\" /models/model.pt && gcloud storage cat \"gs://$ASSETS_BUCKET/$IMAGES_OBJECT\" | tar -xz -C /data && echo \"model: $(du -h /models/model.pt | cut -f1), images: $(ls /data/images | wc -l)\""],
      "envFrom": [{"configMapRef": {"name": "smartpark-config"}}],
      "env": [{"name":"ASSETS_BUCKET","value":"'"$ASSETS_BUCKET"'"}],
      "resources": {"requests": {"cpu":"500m","memory":"128Mi"}, "limits": {"cpu":"500m","memory":"128Mi"}},
      "volumeMounts": [{"name":"models","mountPath":"/models"},{"name":"data","mountPath":"/data"}]
    }]
  }}}}'

echo "==> removing public access from the bucket"
gcloud storage buckets remove-iam-policy-binding "gs://$ASSETS_BUCKET" \
  --member=allUsers --role=roles/storage.objectViewer >/dev/null 2>&1 || true

kubectl rollout restart deploy/smartpark-api
kubectl rollout status deploy/smartpark-api --timeout=600s
echo "done — the bucket is now private and pods authenticate with no key file."
# MODEL_OBJECT lives in the ConfigMap, not in this shell, and set -u made the last line fail once after a good run.
echo "verify: curl -s -o /dev/null -w '%{http_code}\n' https://storage.googleapis.com/$ASSETS_BUCKET/${MODEL_OBJECT:-model/model.pt}   # expect 403"
