# Architecture

One page. The numbers below were measured on the real deployment (GKE, `e2-standard-4` nodes,
Intel Xeon 2.20 GHz, 1 vCPU and 1.5 GiB per pod); the evidence for each is in
[DECISIONS.md](DECISIONS.md) and `results/`. A few are calculated from the configuration rather than measured,
and are marked as derived: the 0.33 images a second (car parks / TTL) and the three pods per node
(3167m of CPU left after kube-system, divided by 1000m a pod).

## The system

```mermaid
flowchart LR
    client(["Client: web UI, Swagger, apps"])
    lb["L4 LoadBalancer Service: spreads connections, not requests"]
    bucket[("GCS bucket: weights + images")]
    subgraph gke["GKE cluster (e2-standard-4 nodes, node pool autoscaled 1 to 3, up to three pods per node)"]
        subgraph pods["N pods: FastAPI + YOLO, 1 vCPU, 1.5 GiB, requests = limits (Guaranteed QoS)"]
            a["Pod A"]
            b["Pod B"]
            c["Pod C"]
        end
        hs{{"Headless Service (DNS)"}}
        hpa["HPA: scales pods, not nodes. CPU 60%, 1 to 8 pods"]
    end
    client -->|HTTP| lb
    lb --> a & b & c
    a <-.-> hs
    b <-.-> hs
    c <-.-> hs
    hpa -.-> pods
    bucket -.->|"downloaded once into the pod at start (init container)"| pods
```

Every pod serves the web client at `/` as well as the API, so there is no separate front end. Each pod asks the headless
Service, whose DNS name answers with the address of every ready pod, for its peers and exchanges the sets of user ids
with all of them, which is how the active-user count merges across pods. The bucket is read once when a pod starts and
never during a request.

The layer-4 load balancer spreads connections, not requests, so pods can receive different shares of the traffic (see
"Where the design is weak"). The HorizontalPodAutoscaler adds and removes pods only; the number of nodes is set
separately, by the node pool's own autoscaling between one and three nodes. "Three pods per node" is the most that fit:
3167m of CPU is left after kube-system, and each pod requests 1000m.

One FastAPI process per pod, so a pod is the unit of scaling and 1 pod is about 1 vCPU of
inference. A node has 3920m allocatable and kube-system takes 753m, which fits **three** pods per
node. The model and the image set are not in the container image: an init container pulls them
from a bucket into an `emptyDir`, so changing the model means replacing an object, not rebuilding.

## One request, inside a pod

```mermaid
flowchart TD
    req["GET /api/find-carparks?uuid=&n="] --> clamp["clamp n to min(max_n, car parks // 2)"]
    clamp --> uc{"user cache, 5 s"}
    uc -->|hit| done["respond"]
    uc -->|miss| samp["sample 2n car parks"]
    samp --> dc{"detection cache, 60 s, or already in flight?"}
    dc -->|"hit or join"| rank
    dc -->|miss| adm{"admission: at most 32 in flight"}
    adm -->|full| shed["503 + Retry-After"]
    adm -->|slot| fetch["fetch photos concurrently"]
    fetch --> dec["decode on threads"]
    dec --> yolo["YOLO batch of at most 6, one worker thread"]
    yolo --> rank["rank by free spaces"]
    rank --> done
```

Photos are I/O, so they are awaited concurrently on the event loop. Inference is CPU-bound, so it
runs on a worker thread; on the event loop it would freeze every other request.

`GET /api/annotate-carpark` draws on the frame behind the car park's current count when one is
cached, so the image and the ranking always describe the same moment. A ranking draws each picture in the same
pass as its count, at about 5% of the inference, so a picture opened after a ranking is served from the cache
without running the model again. The web client at `/` is
three static files served by the same process: a schematic map, a ranked list with sort and filter, and the
operations data. The API reference is at `/reference`.

**With the shared cache on** (`SMARTPARK_REDIS_URL`, off by default), a detection-cache miss checks Redis before
it runs the detector. If another pod already published a count, this pod uses it. If not, it takes a short lock,
so that only one pod detects each car park for rankings. The other pods wait up to 15 s for that result, then
detect for themselves. `/api/annotate-carpark` takes the same path: concurrent requests on one pod share one
drawing (single-flight), which reads the shared picture first and, if there is none, takes the same lock. Before it
did, a pod that did not find a picture drew its own, and pictures were 80% to 84% of the detection left with sharing
on; with the lock they were 47%, and eight pods carried at least 2,600 users instead of 1,600
([EXPERIMENTS.md](EXPERIMENTS.md), section 7). A request that shared a drawing which failed at the camera tries once
more, which cut picture 502s per request by 43% (section 8). The detecting pod draws the annotated frame in the same
pass and publishes the count and the picture under one frame id. Any Redis error puts the pod back on its own caches for 5 s
(`app/services/shared_cache.py`).

## Decisions that carry the design

| Decision | Why | Evidence |
|---|---|---|
| Cache detections for 60 s | Aims to bound the cost by *car parks / TTL* (derived, not measured: 0.33 images a second for 20 car parks, since each detection draws the picture too) instead of *requests x 2n* | 10 s: 47% hit, 3.65 req/s. 60 s: 93.7%, 11.81 req/s (3.2x) |
| 1 vCPU, requests = limits, 1 torch thread | The scheduler packs by requests; threads beyond the quota make the kernel throttle the container | 4 threads: 951 ms/img and 287 throttle events. 1 thread: 481 ms and 14 |
| Chunk inference at 6 images | At imgsz 640, one 20-image pass needed about 2 GiB and was OOM-killed (exit 137); at 448 it is still near the limit | A separate test at imgsz 448, n=10: chunk 6 peaks at 851 MiB, chunk 20 at 1220 MiB and is slower |
| Draw the picture in every detection | A picture opened later otherwise costs a second inference on the same frame | Drawing, JPEG and base64: 21 ms against 389 ms for the inference on one core of the node type, measured on a VM ([EXPERIMENTS.md](EXPERIMENTS.md), section 9) |
| Shed above 32 in flight (503) | An unbounded queue turns overload into everyone timing out | Limit 16: 3.0% failures. Limit 32: 0% |
| `imgsz` 448, confidence 0.40 | Cheapest input size that did not move the count; threshold chosen without labels, by agreement across resolutions | 448: 350 ms and 0.11% drift. 0.40: 0.04% disagreement |
| Deep `/readyz`, refreshed in the background | A shallow probe keeps a dead model in rotation; awaiting inference in the probe evicts a busy pod | Argued from how the probe queues behind inference on a busy pod; not measured on the fixed build |
| Optional Redis tier for detections, with a per-car-park lock | Without it every pod detects every car park; with it one pod does, for rankings and pictures alike, and the others wait for its result. Redis is never required: an error means 5 s on local caches | Detector images per 1,000 requests 30.3 to 11.9 at four pods; four pods 600 to 1,300 users against a same-cluster baseline ([EXPERIMENTS.md](EXPERIMENTS.md), section 6). With pictures under the lock, eight pods 1,600 to at least 2,600 (section 7) |
| Merge uuid **sets** across pods for active users | One pod sees only part of the traffic, and counts cannot be added: a user who reached two pods would count twice | One pod saw 14 of 30 users, the merged answer was 30. With a user on both of two pods the pods answer 1 and 2, the sum is 3 and the merged answer is 2 |

## Failure modes have their own status codes

| Code | Meaning |
|---|---|
| 404 | Unknown car park |
| 422 | Invalid parameters, in the same `{status, msg, errors, request_id}` shape as every other error |
| 502 | A camera failed or returned a frame that cannot be decoded; the rest of the batch still answers |
| 503 | Admission limit reached, with `Retry-After` |
| 504 | Request exceeded its 60 s deadline |
| 499 | The client went away before the response (recorded, not counted as a server fault) |
| 500 | Anything unforeseen, still carrying the `request_id` |

## What the benchmark does and does not show

The numbers below are from the first benchmark, with load from a laptop. Later runs with the load generated
in the cluster ([EXPERIMENTS.md](EXPERIMENTS.md)) replace them: 200, 300, 700 and 1,000 users at the service
level for 1, 2, 4 and 8 pods, after finding and fixing the liveness probe that restarted saturated pods.

One pod met the service level (failures at most 1%, average at most 4 s) up to 330 users at
141 req/s and 456 ms, and broke at 360. Two, four and eight pods passed 360 users, but a probe with
the think time cut to 0.1 s peaked near 160 req/s at every replica count, so those rows are **lower
bounds**: the limit was the load generator's path, not the service. Eight pods were slower than
four above 240 users from the laptop; with the load generated in the cluster this did not reproduce.

## Defects found by measuring

| Defect | Effect |
|---|---|
| ultralytics resets the torch thread count during the first `predict()` | Ran at 3 threads while every config said 1: 1019.9 vs 471.1 ms/image. It also produced a false "99 car parks collapse the service" result, withdrawn after re-measuring (10.24 req/s, 1.4% failures) |
| A cancelled waiter cancelled the shared in-flight future | The request that owned the inference then failed; fixed with `asyncio.shield` |
| The admission slot was taken after the photos were fetched | With a limit of 2, 20 concurrent requests were all admitted; now 2 admitted, 18 shed. The slot is also held until the worker thread finishes, because cancelling an `await` does not stop a running thread |
| The benchmark script averaged Locust's cumulative average | A step that averaged 87.2 ms was reported as 618.8 ms |
| Locust appends to an existing history CSV | Two runs merged into one file produced negative rates; each point now starts from empty files, and a validator checks it |
| Viewing a car park took a new photo while its count was still cached | Found when the web client put both on one screen: the ranking said 57 free, the image said 15, and the new count overwrote the old. The frame behind each count is now cached with it for the same 60 s, annotation draws on that frame, and a new count retires the old annotation. Added after the benchmark |

## Where the design is weak

Each row names a weakness, the evidence for it, and what it would take to fix. Two have been fixed or
mitigated and are kept here with their evidence; the rest are open.

| Weakness | Evidence | Fix, and its cost |
|---|---|---|
| **Mitigated, optional:** caches are per pod, so every pod runs the detector on the same car parks | About 130 to 230 images per pod per 120 s step whether it ran alone or as one of four; at 352 ms per image that is roughly 40% to 65% of a pod's CPU ([EXPERIMENTS.md](EXPERIMENTS.md), section 2) | Built: a Redis tier behind each pod's caches (`SMARTPARK_REDIS_URL`), off by default. Measured, detector images per 1,000 requests fell from 30.3 to 11.9 at four pods and from 33.2 to 11.1 at eight ([EXPERIMENTS.md](EXPERIMENTS.md), section 6). The cost is one more service to run; any Redis error sends the pods back to their own caches |
| **Fixed:** a saturated pod was restarted | At four and eight pods under overload, pod uptimes reset. A controlled rerun kept the events: with a 3 s, three-failure liveness probe the kubelet killed two of four pods for `failed liveness probe`, and they exited cleanly ([EXPERIMENTS.md](EXPERIMENTS.md), section 4) | Done: a 10 s, six-failure probe, under which the same load restarted none, at four pods or eight. The cost is 90 s instead of 45 s to restart a pod that is truly hung. Far past capacity it can still restart pods: seven of eight at 2,800 to 3,000 users in one run sized for 1,600 (section 7) |
| Capacity per pod trends down as pods are added | 200 users on one pod, 150 each on two, 175 on four and 125 on eight ([EXPERIMENTS.md](EXPERIMENTS.md), section 1), consistent with the duplicated detector work above | The shared cache above. Against baselines on the same cluster it took four pods from 600 to 1,300 users and eight from 1,000 to 1,600 (1,200 up to a step that missed by 0.03 points); with pictures under its lock, eight pods reached 3,200 to 3,600 ([EXPERIMENTS.md](EXPERIMENTS.md), sections 7 and 8). One run each, and one more service to run |
| The layer-4 load balancer balances connections, not requests | Per-pod request counts differed by a factor of two at four pods (9515 against 4670 requests in one step) | The layer-7 Ingress in `k8s/`, now working: it spread three pods' requests within 12% of each other, against up to 78% here, but cost about a fifth of the throughput because the per-user cache is per pod ([EXPERIMENTS.md](EXPERIMENTS.md), section 5). Worth measuring again with the shared cache, which shares detection results but not the per-user cache |
| One cluster in one zone | By construction | A regional cluster, at a higher price |
| The cameras are simulated and local to each pod | A pod fetches its own frames over HTTP, so under overload it cannot answer its own camera within 5 s and returns 502s: 381 of them in one four-pod overload run. The network path to a real camera, and its failure modes, are not exercised | Real camera endpoints, or serving the simulated frames from outside the pod |

## Next

The shared cache in the deployment by default, with a managed or replicated Redis, after a run on GKE that
takes Redis away under load ([EXPERIMENTS.md](EXPERIMENTS.md), section 6, measured it only with Redis up).
A detector that transfers: on two datasets of car parks it has not seen, the model found 1 to 2% of labelled spaces
([EVALUATION.md](EVALUATION.md)), so a new site needs labelled images and retraining. With the shared cache on,
a second look at the layer-7 Ingress, which balances evenly but was slower than layer 4 with per-pod caches.
