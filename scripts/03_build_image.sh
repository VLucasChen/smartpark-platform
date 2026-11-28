#!/usr/bin/env bash
# Build the container image with Cloud Build (no local Docker needed) and push to Artifact Registry.
# Usage: TAG=v2 ./scripts/03_build_image.sh
set -euo pipefail
cd "$(dirname "$0")/.."; source scripts/env.sh
echo "building $IMAGE"
gcloud builds submit --tag "$IMAGE" --timeout=30m .
gcloud artifacts docker images describe "$IMAGE" --format='value(image_summary.digest)'
