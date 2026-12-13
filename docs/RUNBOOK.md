# Runbook: deploying and operating SmartPark on GKE

The original project README, kept as an operations guide: prerequisites, the layout of the
repository, the API, local runs with the real model, a step-by-step GKE deployment, swapping the
model without rebuilding the image, and tear-down. For the design see
[ARCHITECTURE.md](ARCHITECTURE.md); for the evidence behind each value see
[DECISIONS.md](DECISIONS.md). To try the service without a cloud account or the model, use
`make demo` from the repository root.

A FastAPI web service that finds the car parks with the most free spaces by running a
pre-trained YOLO model on images from simulated cameras (a dataset, not a live camera integration), packaged in Docker and deployed on
Google Kubernetes Engine with CPU-based autoscaling.

```
End users ──HTTP──▶ GCP Load Balancer ──▶ Service ──▶ smartpark-api pods (FastAPI + YOLO)
                                                        │   ▲
                                        /api/takephoto  │   │ init container pulls
                                        (simulated      ▼   │ model + images from
                                         cameras)   emptyDir ◀── GCS bucket
Operator ──▶ /api/ops/dashboard  (matplotlib, per pod)
```

## Prerequisites

The pre-trained model and the image dataset are **not included in this repository**. They were
provided as inputs, not produced here. Put your own copies alongside the project:

```
release/
├── model/model.pt          # 44 MB, the fine-tuned YOLO weights  (your copy)
├── images/                 # 1010 car-park JPEGs                 (your copy)
└── smartpark/              # ← this project
```

`scripts/02_upload_assets.sh` defaults to `../model/model.pt` and `../images`, so with that
layout no paths need editing. Both can be overridden:

```bash
./scripts/02_upload_assets.sh /path/to/model.pt /path/to/images
```

Tooling required: `gcloud` (authenticated), `kubectl`, and Python 3.12 for the local test suite.
Docker is **not** required — images are built by Cloud Build. Everything else is provisioned by
`scripts/01_setup_gcp.sh` into whatever project `gcloud config get-value project` returns.

**The test suite needs neither the model nor a cloud account** — it runs against a fake detector:

```bash
pip install -r requirements-dev.txt && pytest      # runs on the fake detector, a few seconds
```

## Repository layout

| Path | What it is |
|---|---|
| `app/main.py` | FastAPI app factory, lifespan (loads model → marks pod ready), global error handlers |
| `app/config.py` | All settings, overridable with `SMARTPARK_*` env vars (ConfigMap in K8s) |
| `app/routers/core.py` | `/api/find-carparks` and `/api/annotate-carpark`, the two calls a driver's app makes |
| `app/routers/camera.py` | Simulated camera `/api/takephoto` |
| `app/routers/ops.py` | Operator calls: `/api/ops/carparks`, `/api/ops/active-users`, `/api/ops/requests`, `/api/ops/stats` and `/api/ops/dashboard` |
| `app/routers/health.py` | `/healthz` (liveness) and `/readyz` (readiness) probes |
| `app/services/detector.py` | YOLO wrapper: model pool + thread pool, batched inference, annotated JPEG |
| `app/services/parking.py` | Business logic: 2n sampling, caches, single-flight, load shedding, ranking |
| `app/services/shared_cache.py` | Optional Redis tier behind the detection cache: shared counts and annotated frames, one detection per car park across pods, 5 s fallback to local caches on any Redis error |
| `app/services/registry.py` | Car park discovery (10–99 car parks) + last-known status |
| `app/services/camera.py` | Camera client (HTTP or in-process) |
| `app/services/cache.py`, `request_log.py`, `dashboard.py` | TTL cache, request log ring buffer, matplotlib dashboard |
| `app/middleware.py`, `app/logging_config.py` | Request ids, JSON structured logs, access log → request log |
| `tests/` | pytest suite (runs with a fake detector, no weights needed) |
| `Dockerfile`, `requirements.txt` | Multi-stage image, CPU-only torch, no weights baked in |
| `k8s/` | ConfigMap, Deployment (init container + probes + resources), Service, HPA, PDB, Ingress, workload identity; `k8s/experiments/` for the in-cluster load generator, the inference benchmark and the Redis used by the shared-cache experiment |
| `terraform/` | The same infrastructure as `scripts/01_setup_gcp.sh`, as code; it made and destroyed the test clusters of the later experiments, see its README |
| `locust/locustfile.py` | Load-generation script (+ optional step-load shape for benchmarking) |
| `scripts/` | Numbered GCP scripts (setup → upload assets → build → deploy → benchmark → workload identity → in-cluster benchmark → liveness and capacity experiment → Ingress experiment → shared-cache experiment), the result validator, plotting and per-pod analysis, the CI smoke test of the production image (`ci_smoke.sh`), and the detector evaluation (`acpds_*.py`, `cnr_prepare.py`) |
| `results/` | Raw data behind every number in the docs: the first benchmark's Locust CSVs and plots, `incluster/` for the second, `liveness/`, `ingress/` and `shared-cache/` for the later experiments, `shared-cache-local/` for the laptop check of the shared cache, `evaluation/` for the detector evaluation, `memory/` for the inference memory reproduction and `private-bucket/` for the Workload Identity test |

## API

| Endpoint | Purpose | Example |
|---|---|---|
| `GET /api/find-carparks?uuid=<id>&n=3` | Top-n car parks by free spaces. Queries `min(2n, total)` random car parks. `n` is clamped to `SMARTPARK_MAX_N` (10). | see below |
| `GET /api/annotate-carpark?carpark_id=CBD_001` | JSON with base64 JPEG annotated with bounding boxes | 404 for unknown id |
| `GET /api/takephoto?carpark_id=CBD_001` | Camera simulation – random dataset image as base64 | |
| `GET /api/ops/carparks` | All car parks with last-known availability | |
| `GET /api/ops/active-users?window=30` | Distinct uuids that hit the core API in the last 30 s (from the request log) | |
| `GET /api/ops/requests?limit=100` | Newest request-log entries | |
| `GET /api/ops/stats` | Cache hit-rates, inference queue depth, shed requests (per pod) | |
| `GET /api/ops/dashboard` | HTML dashboard (auto-refresh) embedding `/api/ops/dashboard.png` | |
| `GET /healthz`, `GET /readyz` | Probes | |
| `GET /docs` | OpenAPI UI | |

```json
{
  "uuid": "unique-user-id-12345", "status": "success", "msg": "success",
  "speed_inference": "1068.6 ms", "requested_n": 3, "returned_n": 3, "queried_carparks": 6, "cached": false,
  "results": [
    {"carpark_id": "CBD_019", "name": "Southbank Street East", "available_spaces": 100, "occupied_spaces": 0, "confidence_score": 0.933},
    {"carpark_id": "CBD_015", "name": "Little Collins Street East", "available_spaces": 96, "occupied_spaces": 4, "confidence_score": 0.929},
    {"carpark_id": "CBD_018", "name": "Docklands Street East", "available_spaces": 28, "occupied_spaces": 0, "confidence_score": 0.91}
  ]
}
```

Errors always carry `"status": "error"`, a human-readable `msg` and a `request_id` (also sent as
the `x-request-id` header): `422` invalid parameters, `404` unknown car park, `502` camera unreachable,
`503` (+ `Retry-After: 1`) when the pod is shedding load, `504` (+ `Retry-After: 5`) past the 60 s deadline.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install --index-url https://download.pytorch.org/whl/cpu torch torchvision
pip install -r requirements-dev.txt
cp .env.example .env                # points at ../model/model.pt and ../images
uvicorn app.main:app --port 8000    # http://localhost:8000/docs
pytest                              # uses the fake detector, a few seconds
```

**What is not in this repository, and why.** Two inputs are deliberately absent: the pre-trained
model weights and the 1010-image dataset (300 MB). The cloud deployments measured in these docs
served a 300-image subset of it, which keeps the download at pod start small; `IMAGE_LIMIT` in
`scripts/02_upload_assets.sh` sets how many are uploaded. Set the two paths at your copies:

```bash
export SMARTPARK_MODEL_PATH=/path/to/model/model.pt
export SMARTPARK_IMAGES_DIR=/path/to/images
```

`.env.example` already assumes this repository sits next to them, i.e. `../model/model.pt` and
`../images`. Nothing else is missing: `pytest` runs with no model at all (fake detector), and
`scripts/02_upload_assets.sh <model> <images>` takes the two paths as arguments for the GKE
deployment.

Without the weights: `SMARTPARK_DETECTOR_BACKEND=fake uvicorn app.main:app`.

## Deploy to GKE (about 40 minutes, no local Docker needed)

```bash
gcloud auth login
export PROJECT_ID=<your-gcp-project>
./scripts/01_setup_gcp.sh        # APIs, Artifact Registry, GCS bucket, zonal GKE cluster (e2-standard-4, autoscaling 1–3 nodes)
./scripts/02_upload_assets.sh    # model.pt + images.tar.gz → the (private) bucket
./scripts/03_build_image.sh      # Cloud Build → Artifact Registry (≈8 min)
./scripts/04_deploy.sh           # ConfigMap + Deployment + Service + PDB; times out here, see below
./scripts/06_workload_identity.sh  # lets the pods read the private bucket (≈17 min), then waits for them
WITH_HPA=1 ./scripts/04_deploy.sh  # add the HorizontalPodAutoscaler (CPU 60 %, 1–8 pods)
```

### The assets bucket is private

The model weights were provided to me and are not mine to publish, so `scripts/02_upload_assets.sh` leaves the
bucket private. (An earlier deployment made it world-readable, because the shipped init container is a plain `curl`
with no credentials; it was made private on 3 December 2026.) The shipped init container therefore cannot fetch
from it as it is. Two ways to deploy:

- **Workload Identity (the private way).** After `04_deploy.sh`, run `PROJECT_ID=... ./scripts/06_workload_identity.sh`
  (for a cluster made by `terraform/`, add `CLUSTER=<its name> NODE_POOL=main`). It enables Workload Identity on
  the cluster, gives the pods a read-only Google service account for this bucket, swaps the init container for one
  that uses it, and restarts the Deployment. Until it has run, the pods stop at their init container with a 403,
  so `04_deploy.sh` reports that the rollout timed out; that is expected, and `06` waits for the rollout itself.

  Tested end to end on 3 December 2026 on a one-node cluster made by `terraform/` (GKE 1.36), against this
  bucket. Before `06`, the pod stopped at `Init:Error` with curl's `403`. `06` then exited 0. After it, the
  `google/cloud-sdk:slim` init container exited 0 and logged `model: 42M, images: 300`; the pod ran under the
  `smartpark` service account, kept Guaranteed QoS, and answered `/readyz` with `ready` (detector `yolo`), a real
  `find-carparks` query, and stats showing 300 images and 20 car parks. Anonymous requests got 403 before and after.
  `06` took about 18 minutes, nearly all of it the two in-place updates: in an earlier run, enabling Workload
  Identity took 10 minutes and the node pool update about 7. Three earlier runs found three bugs, all fixed: the
  scripts used gcloud's default project instead of `PROJECT_ID`, the script's last line failed under `set -u` after
  a good run, and the first IAM binding on the new service account failed because IAM could not see the account yet
  ([POSTMORTEMS.md](POSTMORTEMS.md), entry 11). The output of the passing run and of each failed one is in
  [`results/private-bucket/`](../results/private-bucket/).
- **Temporarily public.** `PUBLIC_READ=1 ./scripts/02_upload_assets.sh`, then revoke it as soon as the pods are
  up. Only for files you are allowed to publish.

If the camera images are ever real, the bucket must stay private.

Useful commands:

```bash
kubectl get pods -l app=smartpark -o wide          # pods and the node they run on
kubectl logs -l app=smartpark -f --max-log-requests 8   # JSON logs from every pod
kubectl logs <pod> -c fetch-assets                 # init container: asset download
kubectl top pods                                   # CPU / memory vs limits
kubectl get hpa smartpark-api -w                   # watch autoscaling decisions
kubectl scale deploy/smartpark-api --replicas=4    # manual scaling (delete the HPA first)
kubectl describe pod <pod>                         # probe failures, OOMKilled, scheduling
kubectl rollout restart deploy/smartpark-api       # pick up a new model / ConfigMap change
```

### Updating the model without rebuilding the image  *(verified 16 Sep 2026)*

```bash
gcloud storage cp new_model.pt "gs://$ASSETS_BUCKET/model/model-v2.pt"
kubectl patch configmap smartpark-config --type merge -p '{"data":{"MODEL_OBJECT":"model/model-v2.pt"}}'
kubectl rollout restart deploy/smartpark-api
kubectl rollout status deploy/smartpark-api
```

Verified end to end on the live cluster:

| | Before | After |
|---|---|---|
| Image digest | `sha256:067bb95d…` | `sha256:067bb95d…` — **unchanged** |
| `MODEL_OBJECT` | `model/model.pt` | `model/model-v2.pt` |
| Init container fetched | `…/model/model.pt` | `…/model/model-v2.pt` |
| Service after swap | — | `200 OK`, inference 780–2900 ms, annotated JPEG 225 KB |

The rolling update (`maxUnavailable: 0`) means old pods keep serving until the new pods pass
`/readyz` with the new weights loaded. The container path stays `/models/model.pt`; only the
*source object* changes, so the application needs no knowledge of model versioning.

### Shared detection cache (optional)

Off by default. To share detection results across pods through one Redis pod:

```bash
kubectl apply -f k8s/experiments/redis.yaml
kubectl set env deploy/smartpark-api -c api SMARTPARK_REDIS_URL=redis://smartpark-redis:6379/0
```

`/api/ops/stats` then reports `shared_cache` counters per pod (hits, locks won and lost, waits, errors). Setting
the variable to an empty value turns it off again. The Redis manifest has no persistence and no replica; it is
what the experiment used, not a production setup. Tuning: `SMARTPARK_REDIS_TIMEOUT_SECONDS` (0.25),
`SMARTPARK_SHARED_LOCK_SECONDS` (20), `SMARTPARK_SHARED_WAIT_SECONDS` (15).

### Tear down (protect the budget)

```bash
kubectl delete svc smartpark-api                 # releases the load balancer / external IP
gcloud container clusters delete smartpark --zone australia-southeast1-a --quiet
```

## Benchmark (the first one, generated from a laptop)

This is the early benchmark. The in-cluster runs and the 1, 2, 4 and 8 pod capacities are in
[EXPERIMENTS.md](EXPERIMENTS.md); their scripts are `scripts/07_incluster.sh`, `08_liveness.sh`, `09_ingress.sh` and `10_shared_cache.sh`.

```bash
pip install locust
./scripts/05_benchmark.sh http://<LB-IP>         # scales 1→2→4→8 pods, step-load Locust run per config
python scripts/plot_results.py                   # results/results_table.md + 3 PNG plots
```

Interactive mode: `locust -f locust/locustfile.py --host http://<LB-IP>` then open http://localhost:8089.

## Design decisions

* **Non-blocking inference.** YOLO runs in a `ThreadPoolExecutor` via `run_in_executor`; the
  event loop keeps serving health checks, camera calls and cached answers while a batch runs.
* **Batching.** The `2n` images of one request go to YOLO in chunks of
  `SMARTPARK_MAX_BATCH_SIZE` (6) – one pre/post-processing pass per chunk, measured 25 % faster
  than the same images one at a time (5341 ms vs 7152 ms for 6). The chunking is not optional:
  at imgsz 640, one forward pass over all 20 images of an `n=10` request exceeded the 1.5 GiB
  limit and the kernel OOM-killed the pod, and at 448 it comes close to the limit.
* **Four caches.** Per-car-park detection count (60 s TTL), per-(uuid, n) response (5 s), the
  camera frame behind each count (60 s), and the annotated image (60 s). Plus *single-flight*:
  concurrent misses for the same car park share one inference. The frame cache keeps the picture
  and the ranking describing the same moment, and a ranking draws the annotated image in the same pass.
  The 60 s came from measurement: at 10 s the hit rate is 47 % and the pod serves 3.65 req/s;
  at 60 s it is 93.7 % and 11.81 req/s.
* **Load shedding.** Above `SMARTPARK_INFERENCE_QUEUE_LIMIT` in-flight batches the pod answers
  `503 Retry-After: 1` immediately instead of queueing until everything times out.
* **Input hardening.** `n` is validated (`≥1`) and clamped to 10, so `n=100000` cannot trigger
  thousands of inferences; `uuid` length is bounded; unknown car parks are 404.
* **Guaranteed QoS pods.** `requests == limits` (1 vCPU, 1.5 GiB). `torch_threads = 1` matches
  the CPU limit, which keeps throttling small rather than absent: 14 throttle events against 287 at
  4 threads. A pod is the unit of scaling.
* **Runtime-mounted model.** A 10 MB `curl` init container pulls the weights and dataset from
  GCS into an `emptyDir`; the image (≈1 GB, CPU-only torch) never changes when the model does.
* **Probes.** `startupProbe` gives the model up to 3 min to load; `readinessProbe` on `/readyz`
  keeps a pod out of the load balancer until the model is warmed up.
* **Autoscaling, verified.** The HPA scaled 1→2 at 97 % CPU, held at 2 while utilisation sat at
  50 % of target, and scaled back to 1 after the 120 s stabilisation window: the scale-down
  landed at 135 s, one sync interval past the configured value.
* **Observability.** JSON logs with timestamp, level, service, request id and user uuid on every
  line; in-memory request log feeds the active-users count and the dashboard.

### Known limitations

* The request log, the per-user cache and the dashboard are **per pod**, and so are the detection caches unless the shared cache is on: with N replicas each pod sees ~1/N of the
  traffic. The active-users count is the one place where that would change the answer, because the question is "the
  number of users who used the platform" — so it fans out: the pod that receives the query
  resolves the headless Service `smartpark-api-peers`, which DNS answers with one address per
  ready pod, asks each for the **set of uuids** in its own log (`?scope=local`) and merges them.
  Sets, not counts: adding counts would double count a user who reached two pods. Measured on
  three replicas with 30 distinct users: the pods held 14, 8 and 8 locally, which happens to sum
  to 30 because no user reached two pods in that run, and the platform query returned
  **30, pods_counted 3**. The overlap case is the test with one user on both of two pods. A peer that does not answer within 1.5 s is reported in
  `pods_unreachable`, which makes the count an explicit floor rather than a silent undercount.
  The dashboard and the per-user cache remain per pod. Detection results can be shared through Redis
  (`SMARTPARK_REDIS_URL`, off by default; see "Shared detection cache" above and docs/EXPERIMENTS.md, section 6).
* **L4 connection pinning.** `type: LoadBalancer` balances per TCP *connection*, not per request,
  so keep-alive clients stay bound to one pod. Measured: one pod at 994m CPU while a second sat
  at 3m with zero requests; with `Connection: close` the same load split 16/16. This also skews
  the HPA, which averages across pods. A controlled A/B showed the skew is specific to
  scale-out - once two pods are running, work splits 8:6 either way - because existing
  keep-alive connections never migrate to a pod that appears later. The proper fix is L7
  balancing (`k8s/ingress.yaml`), which works but, measured, costs about a fifth of the throughput while the
  caches are per pod (docs/EXPERIMENTS.md, section 5). `SMARTPARK_MAX_REQUESTS_PER_CONNECTION` is an application-layer
  mitigation that closes a connection after N responses; it is set to 0 (off) in `k8s/configmap.yaml`, and
  the benchmarks ran without it.
* Car parks are simulated in-process; each pod owns "its" cameras (`camera_base_url = 127.0.0.1`).
