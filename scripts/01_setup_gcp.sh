#!/usr/bin/env bash
# One-time project setup: APIs, Artifact Registry repo, assets bucket, GKE cluster.
# Usage: PROJECT_ID=my-project ./scripts/01_setup_gcp.sh
set -euo pipefail
cd "$(dirname "$0")/.."; source scripts/env.sh
[ -n "$PROJECT_ID" ] || { echo "set PROJECT_ID"; exit 1; }

gcloud config set project "$PROJECT_ID"
gcloud services enable container.googleapis.com artifactregistry.googleapis.com \
                       cloudbuild.googleapis.com storage.googleapis.com

gcloud artifacts repositories describe "$REPO" --location="$REGION" >/dev/null 2>&1 || \
gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" \
       --description="SmartPark images"

gcloud storage buckets describe "gs://$ASSETS_BUCKET" >/dev/null 2>&1 || \
gcloud storage buckets create "gs://$ASSETS_BUCKET" --location="$REGION" --uniform-bucket-level-access

# Zonal Standard cluster (the GKE free tier covers one zonal cluster's management fee).
# Node autoscaling 1..MAX_NODES so 8 pods x 1 vCPU fit during the benchmark, and we
# scale back to a single node (or delete the cluster) when idle: a running node is billed by the hour.
gcloud container clusters describe "$CLUSTER" --zone "$ZONE" >/dev/null 2>&1 || \
gcloud container clusters create "$CLUSTER" --zone "$ZONE" \
       --machine-type "$MACHINE_TYPE" --disk-type "$DISK_TYPE" --disk-size 50 \
       --num-nodes 1 --enable-autoscaling --min-nodes 1 --max-nodes "$MAX_NODES" \
       --release-channel regular --enable-ip-alias \
       --scopes gke-default --no-enable-basic-auth --quiet
gcloud container clusters get-credentials "$CLUSTER" --zone "$ZONE"
kubectl get nodes
echo "setup complete – next: ./scripts/02_upload_assets.sh && ./scripts/03_build_image.sh && ./scripts/04_deploy.sh"
