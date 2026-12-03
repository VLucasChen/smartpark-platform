#!/usr/bin/env bash
# Upload the model weights and the image dataset to the assets bucket. The bucket stays private; the pods
# read it with Workload Identity (scripts/06_workload_identity.sh). PUBLIC_READ=1 makes it world-readable,
# which lets the 10 MB curl init container fetch the files with no credentials: only ever for files you are
# allowed to publish, and revoke it afterwards.
# Usage: ./scripts/02_upload_assets.sh [path/to/model.pt] [path/to/images_dir]
#   IMAGE_LIMIT=200 ./scripts/02_upload_assets.sh   # upload only the first 200 images (smaller pods)
# Neither the model nor the dataset is in this repository, so
# pass your copies explicitly if they are not in the default ../model and ../images:
#   ./scripts/02_upload_assets.sh /path/to/model.pt /path/to/images
set -euo pipefail
cd "$(dirname "$0")/.."; source scripts/env.sh
MODEL="${1:-../model/model.pt}"; IMAGES="${2:-../images}"; LIMIT="${IMAGE_LIMIT:-0}"
[ -f "$MODEL" ] || { echo "model not found: $MODEL"; exit 1; }
[ -d "$IMAGES" ] || { echo "images dir not found: $IMAGES"; exit 1; }

TMP="$(mktemp -d)"; mkdir -p "$TMP/images"
if [ "$LIMIT" -gt 0 ]; then ls "$IMAGES" | grep -iE '\.(jpe?g|png)$' | head -n "$LIMIT" | xargs -I{} cp "$IMAGES/{}" "$TMP/images/";
else cp "$IMAGES"/*.jp* "$TMP/images/" 2>/dev/null || cp "$IMAGES"/* "$TMP/images/"; fi
# COPYFILE_DISABLE stops macOS bsdtar emitting ._* AppleDouble sidecars,
# which are not images and crash the decoder when picked by the camera.
COPYFILE_DISABLE=1 tar --exclude="._*" --exclude=".DS_Store" -czf "$TMP/images.tar.gz" -C "$TMP" images
echo "images.tar.gz: $(du -h "$TMP/images.tar.gz" | cut -f1) ($(ls "$TMP/images" | wc -l) files)"

gcloud storage cp "$MODEL" "gs://$ASSETS_BUCKET/model/model.pt"
gcloud storage cp "$TMP/images.tar.gz" "gs://$ASSETS_BUCKET/images.tar.gz"
if [ "${PUBLIC_READ:-0}" = 1 ]; then
  gcloud storage buckets add-iam-policy-binding "gs://$ASSETS_BUCKET" --member=allUsers --role=roles/storage.objectViewer >/dev/null
  echo "WARNING: gs://$ASSETS_BUCKET is now readable by anyone. Revoke it when the deployment is up:"
  echo "  gcloud storage buckets remove-iam-policy-binding gs://$ASSETS_BUCKET --member=allUsers --role=roles/storage.objectViewer"
else
  echo "bucket left private: deploy, then run scripts/06_workload_identity.sh so the pods can read it"
fi
rm -rf "$TMP"
echo "assets in gs://$ASSETS_BUCKET/"
