<h1 align="center">SmartPark</h1>

<p align="center">
  <b>Which car park has a space, answered from camera images.</b><br>
  A YOLO detection service on Google Kubernetes Engine, built to stay fast under load, with its load tests and what they did not settle written down.
</p>

<p align="center">
  <a href="https://smartpark-demo-839212554526.australia-southeast1.run.app/"><b>Live demo (stand-in detector)</b></a> ·
  <a href="#run-it-in-two-minutes"><b>Run it</b></a> ·
  <a href="https://vlucaschen.github.io/smartpark-platform/"><b>Project page</b></a> ·
  <a href="docs/ARCHITECTURE.md"><b>Architecture</b></a> ·
  <a href="#load-testing"><b>Load testing</b></a> ·
  <a href="docs/DECISIONS.md"><b>Decisions</b></a> ·
  <a href="docs/EVALUATION.md"><b>Accuracy</b></a> ·
  <a href="docs/POSTMORTEMS.md"><b>Postmortems</b></a> ·
  <a href="docs/DEBUGGING.md"><b>Debugging</b></a>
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
hard part is not the model but the service around it: inference takes roughly 350 to 480 ms per image on one CPU, so
answering hundreds of users at once depends on caching, load shedding, autoscaling and honest measurement.

*Began as an individual university assignment (2026) to design a few API features, with the model and camera images provided. I then extended it on my own with the load-testing harness, the experiments and the web client.*

## Highlights

- Detection cache hit rate from 47% to 94% and throughput up 3.2x, by raising the cache TTL from 10 s to 60 s.
- Inference from 1019.9 to 471.1 ms per image, after finding that ultralytics silently reset the torch thread count.
- Load-tested from inside the cluster: 200 to 1,000 users for 1 to 8 pods, with a validator that rejects unsound result sets.
- Pod restarts under overload traced to the liveness probe and fixed by changing only the probe, confirmed by a controlled rerun.
- An optional Redis cache shared across pods: detector work per request down 2.5 to 3x, four pods from 600 to 1,300 users against a baseline on the same cluster, and eight pods from 1,600 to at least 2,600 once annotated pictures took its lock.

<p align="center">
  <img src="docs/images/detection.jpg" width="85%" alt="A car park seen from above, each bay boxed and labelled empty or occupied with a confidence score">
  <br><sub>One camera frame through <code>GET /api/annotate-carpark</code>: 47 free and 53 occupied bays, from the real model at its default input size of 640 px (the deployed service uses 448, which counts 48 free on this frame).</sub>
</p>

## Architecture

<p align="center">
  <img src="docs/images/architecture.svg" width="100%" alt="Clients reach an L4 load balancer on GKE. Each pod runs FastAPI with four caches, admission control and a YOLO worker thread. An autoscaler scales the pods on CPU, a headless Service lets pods merge active users, and an init container pulls the model and images from Cloud Storage.">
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
  <a href="https://vlucaschen.github.io/smartpark-platform/video/smartpark-pod.mp4"><img src="docs/images/pod-poster.jpg" width="85%" alt="Play the 105-second recording: a pod starting on GKE, its resource limits, the web client running the real model, and three pods merging their user counts"></a>
  <br><sub>Watch the 105-second recording of the real deployment: a pod starting on GKE with the real model, its limits and probes, the web client, and three pods merging their user counts. It was recorded on a one-node cluster created for the video and deleted afterwards. The terminal output is real; the command line is typed for the video and waits are cut.</sub>
</p>

<p align="center">
  <img src="docs/images/web-light.jpg" width="49%" alt="The web client in light mode: a schematic map of the car parks, the ranked list, an annotated camera frame and the operations tiles">
  <img src="docs/images/web-dark.jpg" width="49%" alt="The same page in dark mode with a filter keeping car parks with at least 30 free">
</p>
<p align="center"><sub>The web client served by the API, running in Docker with the real model. Every number on the page comes from the API.<br>Left: the default view in light mode. Right: the same page in dark mode, with the filter set to keep car parks with at least 30 free; the map dims the ones it hides.</sub></p>

The client is three static files with no build step. A schematic map shows every car park as a block, coloured by how
full it is, and the ranked list sits beside it. Choosing a car park on the map or in the list shows the camera frame
behind its count. The list sorts by most spaces, highest share free or name, and a slider keeps only car parks with at least N free.
The map is schematic because the car parks have no geographic coordinates.

The API has a reference page at `/reference` with request and response examples, and Swagger UI at `/docs` for trying
calls.

## Engineering decisions

The numbers below were chosen by measuring alternatives on the deployed service, except where an entry says
otherwise, and the last two entries are design choices with the test or run that checks them; [DECISIONS.md](docs/DECISIONS.md) has the evidence for each.

- **Cache detections for 60 s.** Raising the detection TTL from 10 s to 60 s took the hit rate from 47% to 94% and
  throughput 3.2x on one pod. The design target is that the detector's work depends on *car parks / TTL*
  rather than on traffic: 0.33 images a second for 20 car parks at 60 s, since each detection also draws the car park's picture.
- **Share one inference between concurrent requests (single-flight).** Measured separately from the TTL: 12
  concurrent requests ran 8 inferences, against 24 without it.
- **Shed load instead of queueing.** A limit of 16 in flight failed 3.0% of requests under load and 32 failed none. The
  slot is held until the worker thread really finishes, because cancelling an `await` does not stop a running thread.
- **Bound memory by chunking.** A 20-image pass at the default input size of 640 was OOM-killed at 1.5 GiB, which a
  reproduction in Docker confirms; chunks of 6 at the deployed size of 448 peak at 851 MiB.
- **One vCPU, requests equal limits, one torch thread.** The scheduler packs pods by requests, so this fits exactly three
  pods per `e2-standard-4` node. Threads beyond the quota made the kernel throttle the container: 4 threads ran at
  951 ms per image with 287 throttle events, 1 thread at 481 ms with 14.
- **Draw the picture in the same pass as the count.** Drawing the boxes, JPEG and base64 cost 21 ms against 389 ms
  for the inference, about 5%, on one core of the node type (measured on a VM, not in the service). Without it,
  opening a car park's picture ran the model again on the frame the ranking had just detected. Drawing first is
  cheaper once a car park's picture is opened in more than about 1 in 20 cache lifetimes; it adds about 0.4 to
  0.6 s of CPU to a 20-car-park ranking.
- **Readiness that tests the model without blocking on it.** `/readyz` reports the result of a real forward pass that
  is refreshed in the background. A probe that waits for inference queues behind the user requests on a busy pod, can
  miss the kubelet's 3 s timeout, and would mark a healthy, busy pod as down
  ([POSTMORTEMS.md](docs/POSTMORTEMS.md), entry 4).
- **Count users across replicas correctly.** Each pod logs only the requests it served, so one pod undercounts: in a
  measured run a pod saw 14 of 30 users. Adding the pods' counts is wrong too, because a user who reaches two pods is
  counted twice, so the pods exchange sets of user ids and the answer is the size of the union. A test with one user on
  both of two pods has them answer 1 and 2: the sum is 3, the right answer is 2.

A silent bug worth knowing about: ultralytics resets `torch.set_num_threads()` during the first `predict()`, so the pods
ran at 3 threads while every setting said 1. Re-asserting it took inference from 1019.9 to 471.1 ms per image. The same
defect had produced a convincing but false "99 car parks collapse the service" result, which was withdrawn after
re-measuring.

## Load testing

The service is load-tested with Locust, and the harness is as much of the work as any number it produced:

- A step-load shape with think time, run first from a laptop and then from inside the cluster on a node pool of its
  own, so the generator's CPU never competes with the pods being measured.
- `scripts/validate_results.py` rejects a result set that merges two runs, has time gaps or runs that overlap, or has
  more than a small share of requests that got no HTTP response at all. It flags, but does not reject, a point where
  the offered load rather than the service may have set the limit. CI runs it on the first benchmark's committed data.
- The infrastructure for the later runs was created and destroyed with `terraform/`, with a scheduled job in Google
  Cloud that deletes the cluster at a fixed time even if the laptop driving it goes to sleep.

What it found, with the evidence and the criteria in [docs/EXPERIMENTS.md](docs/EXPERIMENTS.md):

- **The first benchmark did not carry over to the cluster.** In the cluster, one pod met the service level at 200 users with
  85.7 req/s goodput. The laptop test had peaked at 141 req/s, but the code, client and step length differed, so the two
  figures are not a direct before-and-after ([docs/EXPERIMENTS.md](docs/EXPERIMENTS.md)).
- **Capacity in the cluster: 200, 300, 700 and 1,000 users for 1, 2, 4 and 8 pods,** so a pod carries 125 to 200
  users. It grows with pods, but less than in proportion, and it depends on how fast load arrives: four pods failed at
  600 users when the load jumped by 200 at a time, and carried 700 when it rose by 100.
- **Pods restarted under overload, and the liveness probe was the cause.** A first run could not say why, because the
  cluster's events were deleted with it. A second ran the same overload twice on four pods, changing only the probe,
  and kept the events: with a 3 s timeout and three failures, two pods were killed by the kubelet with
  `failed liveness probe` and exited cleanly; with 10 s and six failures, none were, at four pods or at eight. The
  longer window is now the shipped one. Far past capacity it can still restart pods: one later run at 2,800 to 3,000
  users on eight pods sized for 1,600 restarted seven.
- **Layer 7 balances evenly but, here, costs throughput.** The Ingress had never worked. On a current GKE cluster it was silently
  ignored, because it named its class with a field that needs an IngressClass the cluster did not have. Fixed, it spread requests
  across three pods within 12% of each other, against up to 78% behind the layer-4 Service, but delivered about a
  fifth less throughput, because each user's requests now land on pods whose per-user cache has not seen them.
  The deployment stays on layer 4; it has not been re-measured with the shared cache below.
- **A cache shared across pods raised capacity.** Without it every pod ran the detector on every car park. With an
  optional Redis tier, one pod detects a car park for rankings and the others read its result, and detector work per
  request fell 2.5 to 3 times. Against a baseline run on the same cluster, four pods went from 600 to 1,300 users. Eight pods went
  from 1,000 to 1,600 by the usual rule, or 1,200 up to a step that missed by 0.03 points. Redis stayed under 5% of
  its CPU. That four-pod baseline carried 600 users where the published run carried 700, so each comparison is
  within one cluster.
- **Pictures under the same lock took eight pods further.** In those runs annotated pictures took no lock and were
  80% to 84% of the detection left. With the same lock, and single-flight on each pod, picture detection per request
  fell about 5 times. Eight pods met the service level at every step to 2,600 users and at 3,000, the top of the
  ramp (2,800 missed at 1.11%), against 1,600 for the same pods without it on the same cluster. No request was
  shed. A second run, on a ramp to 4,000, found their limit at 3,200 to 3,600.
- **Requests that share a failed picture now retry it once.** With single-flight, one failed camera fetch failed
  every picture request waiting on it. Letting those requests retry once, together, cut picture 502s per picture
  request by 43%, at the price of slower pictures (95th percentile 4.5 to 6.2 s).
- **CI then caught races in the lock, now closed.** A pod that saw a lock released without a result went ahead
  without the lock, so it and a pod retrying the failed work could both do it. One unit test hit that ordering on
  every CI run while passing locally. A waiting pod now takes the released lock first. A pod also reads the result
  again in the transaction that takes the lock, so one published just before is used, not computed again, and a
  count and its picture are written in one transaction. These came after the GKE runs and were not re-measured there.

The mistakes I made and corrected along the way, including a validator that rejected two runs for the wrong reason, are
in [docs/POSTMORTEMS.md](docs/POSTMORTEMS.md). [docs/EXPERIMENTS.md](docs/EXPERIMENTS.md) also covers the duplicated detector work
across pods, the shared cache that removes it, what drawing a picture costs against an inference, and why ONNX Runtime and OpenVINO were not faster than PyTorch. Raw results are in `results/`.

## Run it in two minutes

A [live demo](https://smartpark-demo-839212554526.australia-southeast1.run.app/) runs on Google Cloud Run, scaled to zero
when idle, so the first visit after a quiet spell takes a moment to wake it. It uses the stand-in detector described
below. To run it yourself, no cloud account, GPU or model weights are needed:

```bash
make demo
```

Open <http://localhost:8000> for the web client and <http://localhost:8000/docs> for Swagger. The demo uses a stand-in
detector, not YOLO, that counts the cars in synthetic pictures, so the counts match the picture but are not real
detections; the request path, caching, admission control, error handling and operations data are the real ones, and the
page says so in a banner. `make test` runs the test suite and `make load`
runs a 60 s Locust test against the demo.

To run the real model locally, you need the YOLO weights and image dataset used by the simulated cameras; neither is
included in this repository. Install `requirements.txt` and the CPU build of PyTorch, then set `SMARTPARK_MODEL_PATH`, `SMARTPARK_IMAGES_DIR` and
`SMARTPARK_CAMERA_MODE=local` (steps in [docs/RUNBOOK.md](docs/RUNBOOK.md#run-locally)). Deploying to GKE takes about 40
minutes with the numbered scripts, including the Workload Identity setup the private assets bucket needs; the steps
are in the runbook.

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

Every error from an API call has `status`, `msg` and `request_id`, which is also sent as the `x-request-id` header; some
add the fields of the call, such as `carpark_id`, and a validation error adds `errors`. The codes are 404 for an unknown
car park or path, 422 for bad parameters, 502 when a camera or frame failed, 503 when overloaded (with `Retry-After`) and
504 past the 60 s deadline. A client that disconnects is logged as 499, but nothing is sent. The health probes answer
with a small `status` body of their own, and on the Cloud Run demo `/healthz` is intercepted by Google's front end and
answers 404; `/readyz` works.

## Tech stack

| Layer | Choice |
|---|---|
| Service | Python 3.12, FastAPI, asyncio, Pydantic |
| Model | Ultralytics YOLO on CPU PyTorch |
| Web client | HTML, CSS and plain JavaScript served by the API |
| Container | Multi-stage Docker image, non-root, no weights baked in |
| Platform | Google Kubernetes Engine, HPA, PodDisruptionBudget, Cloud Storage, Artifact Registry, Cloud Build |
| Load testing | Locust step-load shape, a result validator, matplotlib plots |
| Quality | pytest (including Kubernetes manifest invariants, a client/API contract, the API reference and the error shapes), ruff, and GitHub Actions, which also starts the production image under the pod's limits and serves real YOLO inference with a public model |

## Status and limitations

- **The model failed on both unseen car-park datasets it was tested on.** The YOLO weights and the camera images were provided to
  me, are not in this repository, and the work here is everything around the model. On two labelled datasets from
  other car parks (ACPDS and CNR-EXT, 20,836 spaces) only 1 to 2% of the spaces were matched to a predicted box, and the service would have reported
  0.2 to 1.0 free spaces per image where there were 16 to 20 ([EVALUATION.md](docs/EVALUATION.md)). Its counts should be relied on
  only for its training cameras, and a new site should be expected to need its own labelled images and retraining.
- **The shared cache is optional and not in the default deployment.** Without it, caches are per pod, every pod runs the
  detector on the same car parks, and capacity per pod trends down as pods are added. With it (`SMARTPARK_REDIS_URL`
  and `k8s/experiments/redis.yaml`), the gain was measured once per configuration, with one Redis pod and no
  replica. Losing Redis was tested only on a laptop, where the pods fell back to their own caches and no request failed.
  Pictures under the lock were measured at eight pods only, in three runs: two without the retry and one with it.
- **The cameras are simulated inside each pod.** Under overload a pod cannot answer its own camera in time and
  returns 502s, a failure that real cameras elsewhere would not cause.
- **Capacities are for one load shape.** Each was measured once, with load rising by 50 to 200 users every two
  minutes; a steeper ramp gives less.
- The cluster ran in one zone. The deployment uses the layer-4 load balancer, which balances connections rather than
  requests; the layer-7 Ingress in `k8s/` works but is slower while caches are per pod.
- The frame cache behind `/api/annotate-carpark` was added after the laptop benchmark, so that run does not include it.

The camera frames shown are from the PKLot dataset (Almeida et al., 2015). The training notebook I was given builds the
model from PKLot with a random, unseeded split, so the detections pictured may be on frames it was trained on and are
not evidence of how it generalises; the evaluation above is.

## Contact

**Lucas Huang** · [github.com/VLucasChen](https://github.com/VLucasChen) · [linkedin.com/in/lucasvchen](https://www.linkedin.com/in/lucasvchen)

MIT licence, see [LICENSE](LICENSE).
