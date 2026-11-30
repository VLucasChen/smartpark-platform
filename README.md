<h1 align="center">SmartPark</h1>

<p align="center">
  <b>Which car park has a space, answered from camera images.</b><br>
  A YOLO detection service on Google Kubernetes Engine, built to stay fast under load and measured to prove it.
</p>

<p align="center">
  <a href="https://smartpark-demo-839212554526.australia-southeast1.run.app/"><b>Live demo</b></a> ·
  <a href="#run-it-in-two-minutes"><b>Run it</b></a> ·
  <a href="https://vlucaschen.github.io/smartpark-platform/"><b>Project page</b></a> ·
  <a href="docs/ARCHITECTURE.md"><b>Architecture</b></a> ·
  <a href="#benchmark"><b>Benchmark</b></a> ·
  <a href="docs/DECISIONS.md"><b>Decisions</b></a>
</p>

<p align="center">
  <a href="https://github.com/VLucasChen/smartpark-platform/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/VLucasChen/smartpark-platform/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white">
  <img alt="YOLO" src="https://img.shields.io/badge/YOLO-Ultralytics-111F68">
  <img alt="Kubernetes on GKE" src="https://img.shields.io/badge/Kubernetes-GKE-326CE5?logo=kubernetes&logoColor=white">
  <img alt="Locust" src="https://img.shields.io/badge/load%20test-Locust-2C9F45">
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-blue"></a>
</p>

A driver wants the nearest car park with free bays, and the only live signal is a camera over each lot. SmartPark samples
the cameras, counts free and occupied bays with a YOLO detector, and returns the car parks with the most free spaces. The
hard part is not the model but the service around it: inference takes about half a second per image on one CPU, so
answering hundreds of users at once depends on caching, load shedding, autoscaling and honest measurement.

<p align="center">
  <img src="docs/images/detection.jpg" width="85%" alt="A car park seen from above, each bay boxed and labelled empty or occupied with a confidence score">
  <br><sub>One camera frame through <code>GET /api/annotate-carpark</code>: 47 free and 53 occupied bays, from the real model.</sub>
</p>

## Architecture

<p align="center">
  <img src="docs/images/architecture.svg" width="100%" alt="Clients reach an L4 load balancer on GKE. Each pod runs FastAPI with three caches, admission control and a YOLO worker thread. An autoscaler scales the pods on CPU, a headless Service lets pods merge active users, and an init container pulls the model and images from Cloud Storage.">
</p>

1. A request reaches a pod through the load balancer. The pod samples `2n` car parks and looks each one up in the
   detection cache; concurrent requests for the same car park share one inference instead of repeating it.
2. Only the misses are photographed, concurrently, and sent to YOLO in batches of at most six on a single worker thread,
   so the event loop keeps answering health checks and cached requests while the model runs.
3. Beyond 32 requests in flight the pod answers `503` with `Retry-After` at once, rather than queueing work it cannot
   finish before the 60 s deadline.
4. The autoscaler adds pods on CPU. Each pod keeps its own request log, so the active-user count fans out over a
   headless Service and merges the sets of user ids rather than adding counts.

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) has the request flow, every status code and the defects found by measuring.

## Screens

<p align="center">
  <img src="docs/images/demo.gif" width="85%" alt="Walkthrough: find six car parks, keep those with at least 30 free, sort by the emptiest, then open the camera frame behind a count">
  <br><sub>Four steps in one session, recorded from the running page: find, filter, sort, and open the frame behind a count.</sub>
</p>

<p align="center">
  <img src="docs/images/web-light.jpg" width="49%" alt="The web client in light mode: a schematic map of the car parks, the ranked list, an annotated camera frame and the operations tiles">
  <img src="docs/images/web-dark.jpg" width="49%" alt="The same page in dark mode with a filter keeping car parks with at least 30 free">
</p>
<p align="center"><sub>The web client served by the API, running in Docker with the real model. Every number on the page comes from the API.</sub></p>

The client is three static files with no build step. A schematic map shows every car park as a block, coloured by how
full it is, and the ranked list sits beside it. Choosing a car park on the map or in the list shows the camera frame
behind its count. The list sorts by most free, emptiest or name, and a slider keeps only car parks with at least N free;
the map dims the ones it hides. A shared link such as `/?n=5&min=30&sort=share` restores the view. The map is a
schematic, laid out in order and labelled as such, because the platform has no coordinates for its car parks.

The API has a reference page at `/reference` with request and response examples, and Swagger UI at `/docs` for trying
calls.

## Engineering decisions

Each value below was chosen by measuring the alternatives on the deployed service; [DECISIONS.md](docs/DECISIONS.md)
has the full evidence.

- **Cache detections for 60 s, with single-flight.** Raising the detection TTL from 10 s to 60 s took the hit rate from
  47% to 94% and throughput 3.2x. The cost stops being *requests x images per request* and becomes *car parks / TTL*,
  independent of traffic.
- **Shed load instead of queueing.** A limit of 16 in flight failed 3.0% of requests under load and 32 failed none. The
  slot is held until the worker thread really finishes, because cancelling an `await` does not stop a running thread.
- **Bound memory by chunking.** A 20-image pass was OOM-killed at 1.5 GiB; chunks of 6 peak at 851 MiB.
- **One vCPU, requests equal limits, one torch thread.** The scheduler packs pods by requests, so this fits exactly three
  pods per `e2-standard-4` node. Threads beyond the quota made the kernel throttle the container: 4 threads ran at
  951 ms per image with 287 throttle events, 1 thread at 481 ms with 14.
- **Readiness that tests the model without blocking on it.** `/readyz` reports the result of a real forward pass that
  is refreshed in the background. Awaiting inference inside the probe timed out 16 times in 99 s under load and marked
  a healthy, busy pod as down.
- **Count users across replicas correctly.** Three pods saw 14, 8 and 8 users; the platform answer was 30, the size of
  the union, not 14 + 8 + 8.

A silent bug worth knowing about: ultralytics resets `torch.set_num_threads()` during the first `predict()`, so the pods
ran at 3 threads while every setting said 1. Re-asserting it took inference from 1019.9 to 471.1 ms per image. The same
defect had produced a convincing but false "99 car parks collapse the service" result, which was withdrawn after
re-measuring.

## Benchmark

### First benchmark: load from a laptop

Step load of 30 users every 40 s up to 360, think time 1 to 3 s, on `e2-standard-4` nodes with 1 vCPU and 1.5 GiB per
pod. The service level is at most 1% failures and at most 4 s average latency. Every figure in a row comes from the same
load step.

| Pods | Highest step meeting the SLO | Avg latency there | Goodput there | Peak goodput |
|---|---|---|---|---|
| 1 | 330 users | 456 ms | 141.04 req/s | 141.04 @ 330 |
| 2 | 360 users | 199 ms | 164.28 req/s | 164.28 @ 360 |
| 4 | 360 users | 505 ms | 140.13 req/s | 153.42 @ 330 |
| 8 | 360 users | 1398 ms | 105.98 req/s | 133.42 @ 330 |

<p align="center"><img src="results/plot_latency_grid.png" width="85%" alt="Average latency by replica count and load step"></p>

**Only the one-pod row was a capacity.** It met the SLO at 330 users and broke at 360 (3850 ms, 1.4% failures). The other
rows passed the top step, so they were lower bounds. A probe with the think time cut to 0.1 s peaked at 152 to 171 req/s at
every replica count, so the limit there was the load generator's path (one laptop to Sydney), not the service. The second
benchmark below was run to remove that limit, and it changes the one-pod row.

### Second benchmark: load generated inside the cluster

Locust ran on its own node pool in the same cluster, with 120 s steps (twice the cache TTL), cold caches for each
configuration and the first step dropped. The busiest load worker used at most 16% of its CPU, so the generator was not
the limit.

| Pods | Highest step meeting the SLO | Peak goodput, with failures | Result validator |
|---|---|---|---|
| 1 | 200 users (326 ms, 0.3% failed) | 108.5 req/s | passed |
| 2 | none; the first step run, 400 users, had 3.2% failures | 138.7 req/s | passed |
| 4 | none; the first step run, 800 users, had 8.2% failures | 215.1 req/s | **failed** |
| 8 | none; the first step run, 1600 users, had 11.1% failures | 392.5 req/s | **failed** |

- **One pod meets the service level to about 200 users, not 330.** The two runs differ in more than the load path (the
  code, the client library and the step length), so the gap is not put down to one cause.
- **The two, four and eight pod rows are empty because I started them too high,** using the laptop numbers. They show
  that capacity at the service level is below 400, 800 and 1600 users, about 200 users per pod or fewer.
- **At four and eight pods the pods restarted under overload,** and those two runs fail the validator, so they are not
  capacities. The cause is not confirmed: the cluster's event log went with the cluster. Memory stayed under 70% of the
  limit and CPU sat at the limit, so the leading hypothesis is that a saturated pod could not answer its liveness probe.
- **Eight pods were not slower than four** with the load generated in the cluster; peak goodput rose 108, 139, 215, 393 req/s.
  The first benchmark's result is best explained by its load path.
- **About 40% to 65% of a pod's CPU went on detector work its neighbours also do,** even at a 85% to 95% cache hit rate, and
  requests were spread unevenly across pods (the busiest took about twice the quietest at four pods).
- **ONNX Runtime and OpenVINO were not faster than PyTorch** on the serving hardware (347 and 395 against 351 ms per image);
  the static exports were slower and changed the answer on one frame in seven.

[docs/EXPERIMENTS.md](docs/EXPERIMENTS.md) has the method, the criteria written before the runs, and the cost, which
overran what I had agreed.

`scripts/validate_results.py` rejects a result set that merges two runs, has time gaps, mixes transport errors into load
shedding, or came from a load generator that was itself the limit. CI runs it on the committed data.

## Run it in two minutes

A [live demo](https://smartpark-demo-839212554526.australia-southeast1.run.app/) runs on Google Cloud Run, scaled to zero
when idle, so the first visit after a quiet spell takes a moment to wake it. It uses the stand-in detector described
below. To run it yourself, no cloud account, GPU or model weights are needed:

```bash
make demo
```

Open <http://localhost:8000> for the web client and <http://localhost:8000/docs> for Swagger. The demo uses a stand-in
detector on synthetic images, so the counts are made up; the request path, caching, admission control, error handling
and operations data are the real ones, and the page says so in a banner. `make test` runs the 63 tests and `make load`
runs a 60 s Locust test against the demo.

To run the real model, point `SMARTPARK_MODEL_PATH` at a YOLO weights file. Deploying to GKE takes about 20 minutes with
the numbered scripts; see [docs/RUNBOOK.md](docs/RUNBOOK.md).

## API

| Endpoint | What it does |
|---|---|
| `GET /api/find-carparks?uuid=&n=` | Samples 2n car parks and returns the n with the most free spaces |
| `GET /api/annotate-carpark?carpark_id=` | The frame behind the current count, with detections drawn on it |
| `GET /api/takephoto?carpark_id=` | The simulated camera |
| `GET /api/ops/carparks` | Every car park with its last known availability |
| `GET /api/ops/active-users` | Distinct users in the last 30 s, merged across pods |
| `GET /api/ops/requests`, `/stats`, `/dashboard` | Request log, per-pod internals, operations dashboard |
| `GET /healthz`, `/readyz` | Liveness (shallow) and readiness (a real forward pass) |

Errors keep one shape, `{status, msg, request_id}`, with a code for each failure: 404 unknown car park, 422 bad
parameters, 502 a camera or frame failed, 503 overloaded, 504 past the 60 s deadline, 499 client went away.

## Tech stack

| Layer | Choice |
|---|---|
| Service | Python 3.12, FastAPI, asyncio, Pydantic |
| Model | Ultralytics YOLO on CPU PyTorch |
| Web client | HTML, CSS and plain JavaScript served by the API |
| Container | Multi-stage Docker image, non-root, no weights baked in |
| Platform | Google Kubernetes Engine, HPA, PodDisruptionBudget, Cloud Storage, Artifact Registry, Cloud Build |
| Load testing | Locust step-load shape, a result validator, matplotlib plots |
| Quality | pytest (63 tests, including Kubernetes manifest invariants, a client/API contract and the API reference), ruff, GitHub Actions |

## Status and limitations

- **The model was supplied, not trained here.** The YOLO weights and the camera images were provided to me and are not in this repository. The work here is everything around the model. The input size and
  confidence threshold were chosen by agreement across resolutions, without labels, so detection accuracy has not been
  measured against ground truth.
- **Only the one-pod row is a measured capacity.** The in-cluster runs at two, four and eight pods started above the
  service level, and the four and eight pod runs had pods restart. Finding their real capacity needs a run that starts
  lower, and a fix for the restarts has not been tried.
- **Caches and the request log are per pod.** A shared store such as Redis would remove the duplicated work across
  replicas; it was left out to stay within the budget.
- The cluster ran in one zone, and the layer-7 Ingress included in `k8s/` never became healthy, so the deployment uses
  an L4 load balancer.
- The frame cache behind `/api/annotate-carpark` was added after the first benchmark, so its figures do not include it.

The camera frames shown are from the PKLot dataset (Almeida et al., 2015).

## Contact

**Lucas Huang** · [github.com/VLucasChen](https://github.com/VLucasChen) · [linkedin.com/in/lucasvchen](https://www.linkedin.com/in/lucasvchen)

MIT licence, see [LICENSE](LICENSE).
