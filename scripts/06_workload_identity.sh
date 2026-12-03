#!/usr/bin/env bash
# Let the pods read a private assets bucket, authenticating with Workload Identity (and remove public access if it was granted).
#
# What it does:
#   1. creates a Google service account with objectViewer on the assets bucket only
#   2. binds it to the in-cluster ServiceAccount `smartpark` (no key files involved)
#   3. swaps the init container to `google/cloud-sdk:slim`, which uses that identity
#   4. removes public access from the bucket
#
# Usage: PROJECT_ID=... ./scripts/06_workload_identity.sh
set -euo pipefail
cd "$(dirname "$0")/.."; source scripts/env.sh
GSA="smartpark-assets@${PROJECT_ID}.iam.gserviceaccount.com"

echo "==> enabling Workload Identity on the cluster (in-place update, ~5 min)"
gcloud container clusters update "$CLUSTER" --zone "$ZONE" \
  --workload-pool="${PROJECT_ID}.svc.id.goog" --quiet
gcloud container node-pools update default-pool --cluster "$CLUSTER" --zone "$ZONE" \
  --workload-metadata=GKE_METADATA --quiet

echo "==> creating the Google service account"
gcloud iam service-accounts describe "$GSA" >/dev/null 2>&1 || \
gcloud iam service-accounts create smartpark-assets --display-name "SmartPark asset reader"

echo "==> granting read-only access to the assets bucket ONLY (least privilege)"
gcloud storage buckets add-iam-policy-binding "gs://$ASSETS_BUCKET" \
  --member="serviceAccount:$GSA" --role=roles/storage.objectViewer >/dev/null

echo "==> letting the Kubernetes SA impersonate it"
gcloud iam service-accounts add-iam-policy-binding "$GSA" \
  --role roles/iam.workloadIdentityUser \
  --member "serviceAccount:${PROJECT_ID}.svc.id.goog[default/smartpark]" >/dev/null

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
echo "verify: curl -s -o /dev/null -w '%{http_code}\n' https://storage.googleapis.com/$ASSETS_BUCKET/$MODEL_OBJECT   # expect 403"
