#!/usr/bin/env bash
# Each case in a fresh container with the pod's limits: 1 CPU, 1.5 GiB and no swap, as in k8s/deployment.yaml.
set -u
D=$(cd "$(dirname "$0")" && pwd)
R="${ASSETS_DIR:?set ASSETS_DIR to the folder holding model/model.pt and images/}"
run() {
  echo "== imgsz $1, ${3:-chunk $2}"
  docker run --rm --cpus=1 --memory=1536m --memory-swap=1536m \
    -e OMP_NUM_THREADS=1 -e MKL_NUM_THREADS=1 -e YOLO_CONFIG_DIR=/tmp/yolo \
    -v "$R/model:/models:ro" -v "$R/images:/data/images:ro" -v "$D:/probe:ro" \
    "${IMAGE:-smartpark-memtest}" python /probe/probe.py "$@" 2>&1 | grep -vE "^\s*$|WARNING|Creating new Ultralytics"
  echo "   exit ${PIPESTATUS[0]}  (137 = killed for memory)"
}
docker info --format 'docker: {{.OSType}} {{.Architecture}}, {{.NCPU}} CPUs, {{.MemTotal}} bytes'
run 448 6
run 448 20
run 640 6
run 640 20
run 448 20 walk
run 640 20 walk
