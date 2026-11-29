# SmartPark

[![ci](https://github.com/VLucasChen/smartpark-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/VLucasChen/smartpark-platform/actions/workflows/ci.yml)

A FastAPI service that ranks car parks by free spaces, running a YOLO detector on camera images.
It is containerised, deployed on Google Kubernetes Engine with CPU autoscaling, and benchmarked
at 1, 2, 4 and 8 replicas.

**The YOLO weights and the image set were provided to me and are not in this repository**, so the engineering here is everything
around the model: serving, caching, load shedding, deployment and measurement.

## Try it in two minutes, no cloud account

```bash
make demo
```

Then open <http://localhost:8000/docs> for Swagger and <http://localhost:8000/api/ops/dashboard>
for the dashboard. This uses a fake detector and synthetic images, so the occupancy numbers are
random; the request path, caching, admission control, error handling and dashboard are the real
ones. `make test` runs the suite and `make load` runs a 60 s Locust test against it.

## What is in it

- **Three-tier TTL cache with single-flight de-duplication.** Raising the detection TTL from 10 s
  to 60 s lifted the hit rate from 47% to 94% and throughput 3.2x. It turns the cost from
  *requests x images per request* into *car parks / TTL*, independent of traffic.
- **Admission control.** Beyond 32 requests in flight the service answers `503` with
  `Retry-After` instead of queuing. The slot is held until the worker thread actually finishes,
  because cancelling an `await` does not stop a running thread.
- **Memory-bounded inference.** A 20-image pass was OOM-killed at 1.5 GiB, so inference is chunked
  at 6 images (851 MiB).
- **Kubernetes done carefully.** Requests equal limits on every container for Guaranteed QoS,
  three pods per node by arithmetic, deep readiness that does not evict a busy pod, rollouts that
  never drop below the desired capacity, graceful shutdown verified with a drain test (an
  in-flight request survived a restart three times out of three), a PodDisruptionBudget and an HPA.
- **Users counted across replicas.** The request log is per pod, so the operator query fans out
  over a headless Service and merges sets of user ids. Measured on three pods: they saw 14, 8 and
  8 users and the platform answer was 30.
- **Benchmark methodology that checks itself.** `scripts/validate_results.py` rejects a result
  set that merges two runs, has time gaps, mixes transport errors into load shedding, or came from
  a load generator that was itself the limit. CI runs it on the committed data.

A silent bug worth knowing about: ultralytics resets `torch.set_num_threads()` during the first
`predict()`, so the pods ran at 3 threads while every config said 1. Re-asserting it took
inference from 1019.9 to 471.1 ms per image. The same defect had produced a convincing but false
"99 car parks collapse the service" result, which was withdrawn after re-measuring.

## Benchmark

Step load of 30 users every 40 s up to 360, think time 1 to 3 s, on `e2-standard-4` nodes with
1 vCPU and 1.5 GiB per pod. The service level is failures at most 1% and average latency at most
4 s. Every figure in a row comes from the same load step.

| Pods | Highest step meeting the SLO | Avg latency there | Goodput there | Peak goodput |
|---|---|---|---|---|
| 1 | 330 users | 456 ms | 141.04 req/s | 141.04 @ 330 |
| 2 | 360 users | 199 ms | 164.28 req/s | 164.28 @ 360 |
| 4 | 360 users | 505 ms | 140.13 req/s | 153.42 @ 330 |
| 8 | 360 users | 1398 ms | 105.98 req/s | 133.42 @ 330 |

![Average latency by replica count and load](results/plot_latency_grid.png)

**Only the one-pod row is a capacity.** It met the SLO at 330 users and broke at 360 (3850 ms,
1.4% failures). The other rows passed the top step, so they are lower bounds. A probe with the
think time cut to 0.1 s peaked at 152 to 171 req/s at every replica count, so the limit there was
the load generator's path (one laptop to Sydney), not the service. Eight pods were slower than
four above 240 users; duplicated per-pod caches are a candidate cause that was not isolated.

## API

| Endpoint | What it does |
|---|---|
| `GET /api/find-carparks?uuid=&n=` | Samples 2n car parks and returns the n with the most free spaces |
| `GET /api/annotate-carpark?carpark_id=` | The camera frame with detections drawn on it, base64 JPEG |
| `GET /api/takephoto?carpark_id=` | The simulated camera |
| `GET /api/ops/carparks` | Every car park with its last known availability |
| `GET /api/ops/active-users` | Distinct users in the last 30 s, merged across pods (`?scope=local` for one pod) |
| `GET /api/ops/requests`, `/stats`, `/dashboard` | Request log, per-pod internals, operations dashboard |
| `GET /healthz`, `/readyz` | Liveness (shallow) and readiness (runs a real forward pass) |

Errors keep one shape, `{status, msg, request_id}`, with a meaningful code each: 404 unknown car
park, 422 bad parameters, 502 a camera or frame failed, 503 overloaded, 504 past the 60 s
deadline, 499 client went away.

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): one page, with diagrams and the decisions that
  carry the design.
- [docs/DECISIONS.md](docs/DECISIONS.md): every tunable value with its constraint, the
  measurement behind it and why the neighbouring value lost.
- [docs/RUNBOOK.md](docs/RUNBOOK.md): deploying to GKE, swapping the model, tearing down.

## Layout

`app/` the service (`routers/`, `services/`), `k8s/` manifests, `locust/` the load model,
`scripts/` deploy, benchmark, plotting and result validation, `tests/` the suite and the
manifest checks, `results/` the raw Locust output and plots.

## Licence

MIT, see [LICENSE](LICENSE).
