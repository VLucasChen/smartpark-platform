# Decisions: the chain behind every value

Each decision has an evidence trail. The evidence may be a measurement, a derivation, or an explicit
unresolved assumption; the document states which. Each entry answers the same four questions: what
constrains the value, how the value follows from that constraint, what was measured, and why the
neighbouring value was rejected.

Everything marked "measured" was run in the pod on the real node (`e2-standard-4`, Intel Xeon
2.20 GHz, 1 vCPU and 1.5 GiB cgroup), not on a laptop. Earlier figures taken on Apple silicon
were discarded and re-measured, because the two differ by roughly eight times.

Several of these values are **bounded** rather than uniquely optimal: the measurement rules out a
region and leaves a range, and the entry says which. A range that the evidence establishes is
still evidence; a single number the evidence cannot distinguish is not claimed as one.

---

## 1. Model and inference

### `imgsz: 448`

| | |
|---|---|
| Constraint | Inference is the dominant cost; the model's max stride is 32, so the parameter is a grid and not continuous. `imgsz=513` is silently rounded up to 544 |
| Chain | Cost scales with pixel count, so input size is the cheapest lever that needs no code change. The candidates are 320, 352, 384, 416, 448, 480, 512, 544, 576, 608, 640 |
| Measured | Five disjoint sets of 20 images, thread count pinned, against the 640 reference: 416 = 323 ms and 2.31 % count drift; **448 = 350 ms and 0.11 %**; 480 = 413 ms and 1.88 %; 512 = 444 ms and 0.30 %; 640 = 734 ms |
| Why not 512 | 448 is both more accurate on the drift measure and 21 % faster, so it dominates |
| Why not 416 or 480 | Both drift more than ten times as much as 448 |

### `torch_threads: 1`

| | |
|---|---|
| Constraint | The container has a 1 vCPU quota that the kernel enforces by throttling |
| Chain | More intra-op threads than the quota means threads contend for one core and burn the quota faster, so CFS throttles the whole container |
| Measured | 1 thread = 481.2 ms/image, 14 throttle events, 28 ms throttled. 2 = 529.9 ms, 160 events, 6 918 ms. 4 = 951.2 ms, 287 events, 38 402 ms |
| Why not 2 or 4 | Not a trade-off: more threads are slower *and* throttle more. There is no axis on which they win |
| **The defect** | The setting was correct and the experiment was correct, and the code still ran at 3 threads: **ultralytics resets the count during the first `predict()`**, which happens at warm-up. Controlled comparison, same image and quota, only the ordering changed: **1019.9 ms/image at the reset value against 471.1 ms once re-asserted, 2.17x**. Nothing observed the value at run time, so the config, the startup log and the documentation all said 1 |
| Fix | `_pin_threads()` re-asserts after warm-up and before each batch, and the warm-up log now prints the value actually in force |

### `inference_workers: 1`

| | |
|---|---|
| Constraint | One vCPU per pod, and a 1.5 GiB memory limit; each worker holds its own model instance |
| Measured, in Docker with the pod's limits ([results/memory/](../results/memory/)) | torch and ultralytics imported: 170 to 189 MiB. One instance loaded and warmed up: 567 to 585 MiB (38 %). A second instance adds about 250 MiB: 825 to 832 MiB (54 %). Two `n=10` requests at once, one per instance, in chunks of 6 at imgsz 448: peak 1323 to 1350 MiB (86 to 88 %), not killed, in three runs |
| Withdrawn | An earlier entry here said the floor was 1118 MiB, one instance 1416 MiB and two instances were OOM-killed. Its conditions were not recorded and it did not reproduce, so it is not used. The reproduction ran on arm64, not on the nodes, so its megabytes are indicative |
| Verdict | Memory does not force one worker: two fit, with about 12 % to spare. The CPU does: a pod has one vCPU and runs torch on one thread, so a second worker would share the same core rather than add capacity (derived, not measured). Scaling happens by adding pods |

### `max_batch_size: 6`

| | |
|---|---|
| Constraint | 1.5 GiB limit; an `n=10` request produces 2n = 20 images |
| Chain | At imgsz 640, the library default, one forward pass over 20 images needed about 2 GiB and the container was **OOMKilled, exit 137**. Chunking makes memory a function of the chunk, not of `n` |
| Measured, in the running pod at imgsz 448, cold cache, n=10 | chunk 4 = 7.92 s and 821 MiB (53 %); **chunk 6 = 7.94 s and 851 MiB (55 %)**; chunk 10 = 8.03 s and 1013 MiB (66 %); chunk 20 = 8.18 s and 1220 MiB (79 %) |
| Where the cliff is | Walking the batch up in one process at imgsz 640: 11 images survive at **98.6 %** of the limit, 12 kills the container |
| Which input size | The records did not say at which size the OOM and the cliff were measured, while a 20-image pass at 448 measured 1220 MiB. A reproduction in Docker with the same limit ([results/memory/](../results/memory/)) settles it: at 640 a 20-image pass was killed and the batch walk died at 14 after 12 survived at 93 %; at 448 the pass survived at the limit. It ran on arm64, not on the nodes, so it confirms the pattern, not the megabytes. At 448 one 20-image pass is still too close to the limit, so chunking stays |
| Why not larger | Larger chunks are slightly **slower** and use far more memory, so there is nothing to buy above 6. Batching is worth having but not dramatic: 6 images in one call measured 5341 ms against about 7152 ms one at a time, 25 % |
| Would change if | The model, the image size or the memory limit changes. Any of those moves the baseline and the chunk size must be re-derived |

### `conf_threshold: 0.40`

| | |
|---|---|
| Constraint | None. 0.25 is the library default |
| Chain | No ground truth exists, so correctness cannot be measured directly. A label-free criterion does exist: the true number of free spaces does not depend on input resolution, so a well-placed threshold should give the same count at 448 and at 640 |
| Measured | Mean disagreement over four disjoint sets: 0.10 = 1.33 %, 0.20 = 0.41 %, 0.25 = 0.29 %, 0.30 = 0.13 %, **0.40 = 0.04 %**, 0.50 = 0.10 % |
| Why this is not a degenerate optimum | A very high threshold would also be "stable" because almost nothing is detected. The count falls only 2 % across the whole range (548 to 537), so 0.40 is not in a sparse region, and the disagreement rises again at 0.50 |
| Earlier framing, now superseded | A sweep showed the count moves only ±2.4 % across 0.10 to 0.50, which proves the parameter is not load-bearing but does not pick a value |

### `annotation_jpeg_quality: 80`

| | |
|---|---|
| Constraint | Images are returned base64 encoded inside JSON and the load balancer bills 0.008 AUD per GB |
| Measured (PSNR against the quality-95 render) | 60 = 31.95 dB, 70 = 33.34, 75 = 34.47, **80 = 35.48**, 85 = 37.64, 90 = 38.57. Payload at 80 is 282 KB base64 against 528 KB at 95 |
| Why 80 | The cheapest setting above 35 dB PSNR, the engineering threshold this project chose (PSNR has no single visual threshold that holds for every image), at 53 % of the payload of quality 95 |
| Bounded, not unique | 80 and 85 are both defensible: 85 is where marginal efficiency peaks at 0.059 dB per KB against 0.013 for 85 to 90. 80 is taken because bandwidth is billed and it already clears the 35 dB threshold chosen above |

---

## 2. Caching and admission

### `cache_ttl_seconds: 60`

| | |
|---|---|
| Constraint | Budget. Without caching an average request costs 7.75 images at about 890 ms, so one pod serves 0.145 req/s and the measured load would need roughly 59 pods, which at three a node is 20 `e2-standard-4` nodes, about AUD 3,900 per month at the 0.2644 AUD an hour below |
| Chain | Caching changes the cost model from `requests x 2n` to **`N / TTL`**, which is independent of how many users arrive. TTL is then the dial between backend cost and staleness |
| Measured | 10 s = 47.0 % hit, 3.65 req/s; 12 s = 60.8 %, 4.51; 16 s = 68.4 %, 4.77; 20 s = 76.4 %, 6.09; 24 s = 85.6 %, 9.39; 30 s = 91.7 %, 11.13; **60 s = 93.7 %, 11.81** |
| Why not 10 | It was the original guess and cost **3.2x throughput** and 91 % of the latency |
| Why not 30 | Only 6 % throughput, but twice the headroom: a pod carries a fixed background load of `N / TTL` images per second, so the car parks one pod can keep cached is `TTL x inference rate`. At 60 s that is about 74 car parks and 27 % of capacity; at 30 s it is 37 and 54 % |

### `user_cache_ttl_seconds: 5`

| | |
|---|---|
| Constraint | This cache keys on `(uuid, n)`, a whole ranked answer for one user, so a stale entry pins that user to one answer |
| Measured | 0 s = 0 % hit, 5482 detection lookups, 10.34 req/s, 675 ms. **5 s = 23.1 %, 4648 lookups, 11.56 req/s, 577 ms.** 15 s = 43.9 %, 3654 lookups, 11.72 req/s, 484 ms |
| Why not 0 | Removing the layer raises detection-cache traffic by 18 % and latency by 17 % |
| Why not 15 | 15 s buys a further 16 % on latency, but this cache holds a whole ranked answer keyed to one user, so its TTL is the interval over which a user who refreshes sees a frozen list. 5 s keeps that inside a single interaction while still removing 18 % of the detection-cache traffic |

### `inference_queue_limit: 32`

| | |
|---|---|
| Constraint | An unbounded queue converts overload into unbounded latency: everyone waits, then everyone times out |
| Measured under overload (99 car parks, one pod, 40 users) | 4 = 11.68/s goodput, 212 rejected, 815 ms. 8 = 11.87/s, 226, 699 ms. 16 = 10.92/s, 30, 1408 ms. **32 = 10.91/s, 0, 1680 ms.** 64 = 11.24/s, 0, 1444 ms |
| What it actually controls | **Not throughput.** Goodput moves less than 9 % across a sixteen-fold range. It trades rejections against latency: a low limit refuses early and keeps survivors fast, a high limit admits everything and makes everyone wait |
| Why 32 rather than 16 | This project's own service level is "failures at most 1 % and average at most 4 s". At 16 the failure rate is **3.0 %** and misses it; at 32 it is **0 %** and latency is still well inside 4 s |
| **The defect** | The limit was not a limit. The slot was counted inside `predict_batch`, which runs after the photos are fetched and decoded, so every request arriving during those awaits read a counter that had not moved. Measured with a limit of 2 and 20 concurrent annotate calls: **in-flight peaked at 20 and nothing was shed**. The slot is now taken synchronously at admission and released in a `finally`; the same test now admits 2 and sheds 18 |

### Draw the picture in every detection

| | |
|---|---|
| Constraint | A ranking detects a car park's frame; opening that car park's picture later needs the same frame drawn on. If the ranking did not draw, the picture cost a second inference on that frame |
| Chain | Drawing up front costs `d` on every detection; not drawing costs one inference `i` for each cache lifetime in which the picture is opened. Drawing wins when the share of lifetimes with a picture opened exceeds `d / i` |
| Measured, on a VM, not in the pod | One `e2-standard-4` core, imgsz 448, 1280x720 frames: **d = 21 ms, i = 389 ms, 5.4 %**. Under Docker's 1-CPU quota: 29 ms against 776 ms, 3.8 %. Picture 272 KB base64 ([EXPERIMENTS.md](EXPERIMENTS.md), section 9) |
| Why draw | Above about one opened picture in 20 cache lifetimes, drawing is cheaper. In the load test pictures are 2 of every 11 tasks, so at load almost every car park's picture is opened in every lifetime. With Redis, rankings already drew, so every shared count came with its picture |
| Cost | About 0.4 to 0.6 s more CPU for a 20-car-park ranking, and up to 20 pictures of about 272 KB in the annotation cache |
| Bounded, not unique | How often real drivers open a picture is unknown. If it is under about 5 %, not drawing is cheaper. Not load-tested |

### Single-flight de-duplication

| | |
|---|---|
| Constraint | Thirty users can ask about the same car park within a second, and a cache entry expires for all of them at once |
| Measured | 12 concurrent requests produce **8 inferences**, against 24 without de-duplication |
| Opportunity for more | Sampling concurrent distinct misses at 1 Hz for 95 s: 83.2 % of samples have none, 11.6 % have more than one, and the peak is 20 distinct car parks at once. Cross-request batching would merge exactly those, so the opportunity is real but confined to the busiest moments |
| **Defect 1** | Futures that no second request joined were failed and never read, so asyncio logged a full traceback at ERROR for each: **124 lines in 90 s** during overload, written while the CPU was already exhausted. Load shedding, a handled condition, was reported as a fault. Fixed with a done-callback that consumes the exception |
| **Defect 2** | Waiters awaited the shared future directly, so cancelling a waiter cancelled the **shared** future and the owner then raised `InvalidStateError` when publishing its result. Since every request is wrapped in a timeout, one slow caller failed everyone queued behind it. Fixed with `asyncio.shield` on the waiter side and a `done()` guard on the owner side |

---

## 3. Container and cluster

### `cpu: 1000m`, `memory: 1.5Gi`, requests equal to limits

| | |
|---|---|
| Constraint | The node has 4000m raw, **3920m allocatable**, of which kube-system requests **753m**, leaving **3167m** |
| Chain | The scheduler packs by **requests**, not limits, so 3167m divided by 1000m gives **3 pods per node**, and 8 pods need 3 nodes |
| Why requests equal limits | Not for the QoS label. If requests were lower the scheduler would believe six pods fit where four vCPUs exist. The consequence of CPU starvation is measured: exceeding the quota cost up to 98 % in the thread experiment. Guaranteed QoS is a side effect |
| What Guaranteed does **not** buy | Three claims that our own data contradicts. "The kernel never throttles the pod": at 1 thread we measured 14 throttle events and 28 ms, so the honest claim is 28 ms against 38 402 ms at 4 threads. "Never throttled below its request": that comes from `cpu.weight`, which is proportional to requests for every QoS class. "Headroom so a spike causes throttling, not an OOMKilled": memory is not throttleable and we did get exit 137 |
| **The defect** | The pod was **Burstable**, not Guaranteed. The API container matched but the init container was `100m/64Mi` against limits of `500m/128Mi`, and Kubernetes requires every container to match. Found with `kubectl describe pod` |
| Memory is a plateau | Any limit from about 1.0 GiB (measured peak of a full `n=10` request in chunks of 6 at imgsz 448: 851 MiB) to 3.9 GiB gives the same 3 pods per node, because CPU binds first. 1.5 GiB sits inside that range |
| Fragility worth naming | Only 167m of the node is left over. The 753m belongs to components outside our control, so one more DaemonSet would stop the third pod scheduling |

### `machine-type: e2-standard-4`, `disk-type: pd-standard`

| | |
|---|---|
| Constraint | Must fit three 1-vCPU pods and stay inside the budget |
| Chain | Every 4 vCPU / 16 GiB machine the zone offers was priced from the Cloud Billing API in AUD. e2 is cheapest per hour at 0.2644, ahead of n4 (+19 %), n2d and t2d (+26 %), c3 (+33 %), c2d (+36 %) and n2 (+45 %) |
| Measured the other way too | Per image the ranking reverses. One core does **154.5 ms on n4-standard-4** (Xeon Platinum 8581C) against **349.5 ms on e2**, so n4 is 47 % cheaper per thousand images. T2D (EPYC 7B13) is 336.6 ms at imgsz 512 against e2's 453.7, which is 25.8 % faster for 26 % more money, effectively a tie |
| Why e2 was kept | When this was decided, the load generator capped near 30 req/s, which one pod absorbed with zero shedding, so faster inference would only have left the cluster idle sooner. Costed over the 24.7 node hours used up to then, **n4 would have cost 20 % more**, AUD 8.02 against 6.66 |
| Revisit: now due | That premise no longer holds. In the later benchmarks the pods sat at their CPU limit under load ([EXPERIMENTS.md](EXPERIMENTS.md)), so the workload is inference bound and n4's lower cost per image is the stronger case. Not re-tested. Note n4 also forces hyperdisk, which is 0.1390 AUD per GiB-month against 0.0751 for pd-standard |
| Disk | The boot disk is read once at node start; the init container then pulls assets over the network. IOPS are irrelevant, so the cheapest class wins |

### `region: australia-southeast1`

| | |
|---|---|
| Original reasoning, and it was wrong | "I am in Melbourne, so `southeast2`." Network distance is not geographic distance |
| Measured | Sydney 20.7 to 20.9 ms against Melbourne 21.4 to 23.6 ms, repeated with alternating order. A first measurement showed a 10 ms gap that turned out to be a TCP warm-up artefact and disappeared once the order alternated |
| Honest weight | 1 to 3 ms against a 530 ms response is 0.4 %. Pricing later confirmed Sydney is also the cheaper region, and capacity is better, which mattered when a `c2d-highcpu-4` pool could not be provisioned even there |

---

## 4. Reliability

### Deep `/readyz`, refreshed in the background

| | |
|---|---|
| Constraint | Readiness decides whether the load balancer sends traffic. If it can be true while the pod cannot serve, the balancer delivers users to a broken pod |
| **Defect 1** | `/readyz` returned 200 whenever a boolean flag set at startup was true, so a pod whose model had since died stayed in rotation. It now runs a real forward pass |
| **Defect 2** | The first deep version awaited the inference. Under overload the probe queues behind the user requests, can miss the kubelet's 3 s timeout, and marks a healthy but busy pod NotReady, which with one replica empties the Service entirely. The probe now answers from the last verdict and refreshes in the background. An early measurement of this came from the 99-car-park setup that had the thread defect below, so no rate is quoted; the argument rests on how the probe queues, not on a number |
| Cache of 30 s | A forward pass costs 500 to 900 ms and the probe fires every 5 s, so probing every time would spend 10 to 18 % of a pod's capacity proving it has capacity. At 30 s that is 2 to 3 %. The cost is detection latency for a dead model |
| Why `/healthz` stays shallow | A deep liveness check restarts a merely slow pod. Under the load of the in-cluster runs at four pods, even the shallow probe timed out and restarted saturated pods, so its window was widened to 10 s and six failures ([EXPERIMENTS.md](EXPERIMENTS.md), section 4) |

### `request_timeout_seconds: 60`

| | |
|---|---|
| Constraint | Nothing bounded how long one request could hold a worker |
| Measured | Worst legitimate request is 8.6 s, cold cache at n=10. Swept under overload: 10 s gives 0.20/s goodput with 65 self-inflicted 504s, 30 s gives 1.39/s, **60 s gives 1.53/s** with 2 timeouts |
| Why not shorter | A short deadline kills work that was nearly finished, throws away the inference already spent, and the client retries, which adds load |
| Why 504 and not 503 | 503 says "I am overloaded, do not come in"; 504 says "I accepted this and ran out of time". Collapsing them loses information the caller needs |

### Graceful shutdown: uvicorn 20 s, pod 30 s

| | |
|---|---|
| Constraint | SIGTERM and removal from the load balancer are not ordered, so in-flight requests must be allowed to finish |
| Chain | uvicorn's window must exceed the worst request; the pod's grace period must exceed uvicorn's, or the kubelet kills it mid-drain |
| Measured | Worst request 8.6 s, so 10 s left only 1.16x and 20 s gives 2.3x. **Drain test, three trials: a rollout restart triggered 2.5 s into a cold n=10 request returned HTTP 200 in 8.08 to 8.48 s with all ten results**, every time |
| Why the old evidence did not count | The previous check fired 25 sequential requests across a rollout, but 24 of them hit the cache and returned in about 50 ms, so nothing ever reached the shutdown window. It passed without testing what it claimed to test |
| Why a larger window is free | The grace period is an upper bound, not a delay: uvicorn exits as soon as in-flight requests finish |

### `maxSurge: 1`, `maxUnavailable: 0`, PDB `minAvailable: 1`

| | |
|---|---|
| Constraint | A rollout must not reduce serving capacity below what is already deployed, and a bad image must not be able to empty the Service |
| Chain | `maxUnavailable: 0` means an old pod is only removed once a new one is Ready, and `maxSurge: 1` gives the scheduler the one free slot it needs to place that new pod. The PDB then stops a voluntary eviction taking the last healthy replica |
| Measured | A deployment whose new pods can never pass readiness does not take the service down: the new pod never enters Endpoints and the old one keeps serving, observed for 134 s with the rollout stalled |

---

## 5. Requirement-derived values

### `num_carparks: 20` and `max_n`

| | |
|---|---|
| Constraint | The requirements fix the car-park count to a configurable 10 to 99 and require at least 2n of them to be queried |
| Chain | `max_n` is **derived**: the effective ceiling is `min(max_n, num_carparks / 2)`. It is not an independent choice, and the earlier justification, "20 is the minimum that satisfies n=10", was circular |
| **The defect** | With the smallest configuration allowed, 10 car parks and `max_n=10`, a request for n=10 returned 10 results after querying only 10 car parks, silently breaking the 2n rule. Clamping to both bounds fixes every supported configuration |
| **A conclusion this project got wrong** | An experiment appeared to show that 99 car parks collapse the service: 1.79 req/s against 11.81, a 55 % failure rate, 41 % hit rate, 94 shed. A capacity model was built on it. **It was an artefact of the thread defect.** Re-running on the fixed build: **10.24 req/s, 21 failures in 1532 (1.4 %), 90.5 % hit rate**, capacity 2.73 images/s and a ceiling near 164 car parks. There is no collapse, and at this scale the car-park count is not a performance constraint. A performance bug produced a plausible, quantified, internally consistent conclusion that was false |
| Why 20 | Inside the required 10 to 99, and measured not to be a performance constraint anywhere in that range. 20 keeps the cache dense, since the background refresh cost is `N / TTL` and fewer car parks means more of the traffic lands on warm entries |

### `maxReplicas: 8`, `minReplicas: 1`

Derived. The requirements call for the benchmark at 1, 2, 4 and 8 pods, and three pods fit per node on a
three-node cluster, which is nine slots. Both 8 and 9 are legal; 8 matches the largest
configuration the requirements ask to demonstrate and leaves one slot spare for a rolling update.

### Locust `n` distribution `[1, 2, 3, 3, 3, 4, 5, 10]`

Weighted to the requirements' example of n=3 and **including the maximum**. The earlier version stopped
at 5, so it never generated a 20-image request, which is precisely why an OOM kill survived a
complete 1/2/4/8 benchmark undetected. Including n=10 raises the mean images per request by
29 % and makes the reported throughput lower, which is the correct trade.

**A load model that cannot reach the boundary cannot validate behaviour at the boundary.** This
is the most transferable finding in the project.

---

## 6. Observability

### Active users across replicas

| | |
|---|---|
| Constraint | The requirements ask for "the number of users who used the platform in the last 30 seconds", derived from the request log. That log is in one pod's memory, and the load balancer sends the operator's query to a single replica |
| Chain | Counts cannot be summed, because a user who reached two pods would be counted twice; the **sets** of uuids can be merged. Discovery has to work without a shared store (cost) and without the Kubernetes API (permissions), which a headless Service provides: no cluster IP, so its DNS name answers with one address per ready pod |
| Measured, three replicas, 30 distinct users | the pods' own views were **14, 8 and 8**; the platform query returned **30** with `pods_counted: 3`, `pods_unreachable: 0`. The replica that answered had itself seen only 14. No user reached two pods in this run, so 14 + 8 + 8 happens to equal the union: it shows that one pod undercounts, not that adding is wrong |
| Also measured | two app instances in a test: alice reaches both, bob only the second. Local answers are 1 and 2, adding gives 3, the merged answer is 2. The overlap is what makes summing wrong, and the test fixes it |
| Why not Redis | It could answer this too, but the fan-out costs one HTTP call per replica per operator query, which is an operator-rate endpoint, not a user-rate one, and it needs no other service. Redis was later added for the detector's results, where the duplicated work is per request ([EXPERIMENTS.md](EXPERIMENTS.md), section 6); this query still uses the fan-out |
| Honest limit | A peer that does not answer inside 1.5 s is excluded and counted in `pods_unreachable`, so the number is a floor whenever that is non-zero. The dashboard and the per-user cache are still per pod; detection results can be shared through Redis |



`request_log_size: 20000` was justified with an estimate of about 200 B per record. Measured with
`tracemalloc` on a full log: **205 B per record**, 3.92 MiB, 0.26 % of the memory limit, covering
25.9 minutes at the peak rate. The estimate held, which is worth recording because most did not.

`dashboard_window: 300 s` is 60 five-second buckets, long enough to contain a full autoscaler
cycle (trigger at 45 s, Ready at 90 s, scale-down at 135 s). Anything from about 200 to 600 s
satisfies that, so this is a plateau.

Probe intervals: liveness every 15 s with a 10 s timeout and six failures, so 90 s before declaring
death, and readiness every 5 s with a 3 s timeout and three failures. The asymmetry is deliberate,
because a false readiness failure only removes traffic while a false liveness failure restarts the
process. The liveness probe was 3 s and three failures until an experiment showed it restarting
saturated pods: two restarts in one overload run at four pods, none with the longer window under the
same load ([EXPERIMENTS.md](EXPERIMENTS.md), section 4).

Two defects in this area were found by reading the code rather than by measurement. `/api/ops/requests`
reported `count` as the requested limit rather than the number of records returned, so an empty
log claimed 100 requests. `find-carparks` overwrote `requested_n` with the clamped value, so a
request for 1000 came back saying 10 was requested and the original survived only in a text
message.

---

## 7. First laptop-generated benchmark (superseded by EXPERIMENTS.md)

> **Superseded.** This section describes the first benchmark, with the load generated from a laptop. Its capacity
> figures are early results, not the current ones. With the load generated inside the cluster, one pod was reliable at
> about 200 users, and a later run that started from a lower load measured 200, 300, 700 and 1,000 users for 1, 2, 4 and
> 8 pods ([EXPERIMENTS.md](EXPERIMENTS.md)).

### The statistics were wrong, and the fix

Locust's `Total Average Response Time` column is cumulative from the start of the run, not the
average for that row. The plot script averaged that column per user level, so every step carried
the ramp, the cold cache and all earlier steps with it. The worst instance: a step whose own
requests averaged **87.2 ms** was reported as **618.8 ms**. The script now differences the
cumulative totals across the window, `(a1 x (n0 + reqs) - a0 x n0) / reqs`, which is the average
of that window and nothing else.

Two related errors were fixed with it. Averaging per-row 95th percentiles does not give the
window's 95th percentile, so that column now reports the worst per-row value and is named for it.
Throughput is now completed requests divided by elapsed time across the same window, rather than
the mean of Locust's rolling rate.

### The load shape: 30 users every 40 s up to 360

| | |
|---|---|
| Constraint | The requirements ask for the maximum load each pod count sustains, so the load has to exceed what the smallest configuration can serve |
| Measured | With `wait_time between(1, 3)`, 60 virtual users can demand at most about 30 requests per second. One pod measured **28.9 req/s with zero shedding**, so at 60 users every configuration passes and the column cannot differentiate |
| Chain | The ceiling is therefore raised to 360 users, six times the first attempt, in twelve steps of 30 users lasting 40 s each. At the measured rate a 40 s step holds roughly a thousand requests, enough for a stable window average once the 1 s spawn transient is past, and twelve steps keep the whole sweep inside a single run per configuration |
| Reported honestly | A configuration that never fails establishes a floor, not a ceiling, so the column is named "users sustained" |

These are the defaults in `scripts/05_benchmark.sh`, so the script and this document cannot
drift apart; the run is reproduced by `./scripts/05_benchmark.sh http://<LB-IP>`.

Two further things the table reports separately, because merging them would attribute the
client's failures to the service. **Failure rate** is every failed request. **503 shed** is the
service refusing work on purpose, which is the capacity signal. **Client/network errors** are
`HTTP 0`, connection resets and `OSError`, where no HTTP response was received at all; an
earlier 8-pod run recorded 283 of these, which had been read as the service failing when the
cause was the load balancer still programming its backends and the load generator running out
of ephemeral ports. The script now waits for ten consecutive successes through the load
balancer before starting, and each configuration starts from empty CSV files, because Locust
appends to an existing `_stats_history.csv` and silently merges two runs into one file.

### The transport-layer failures, and what they were not

The 4-pod and 8-pod points each recorded a few dozen failures that carried no HTTP status: 35
and 37, or 0.07 % and 0.08 % of requests, confined to the top of the ramp. Cloud Logging settles
what they were. Across both failure windows the application logged **no 5xx, no 499 and no
ERROR**, while ordinary request lines from the same seconds are present. A refusal by the
service would be a 5xx; a request the application accepted and the client then abandoned would
be a 499, which the middleware records. Neither exists, so these requests never reached the
application: they failed in the client, the network path or the layer-4 load balancer. They stay
in the failure rate, because the user's request did fail, and out of the shed count, because the
service never made that decision.

### Reading the results table

Every column left of "Peak goodput" is taken from the **same load step**, the highest one that
met the service level. An earlier version mixed them: it reported the peak goodput of any step
next to the latency of the top step, so the 4-pod row paired 505 ms with 153.42 req/s although
that throughput happened at 330 users, where latency was 154 ms. A row that describes a point
the run never visited is wrong even when every number in it is real. The peak is still reported,
with the load it occurred at, in its own column. The 503 and transport counts are totals for the
whole run, not for that step, and "worst sampled p95" is the largest per-row 95th percentile
inside the step, not the percentile of its raw samples.

### What the first laptop-generated run measured

One pod passes at 330 users (456 ms, 141.04 req/s goodput, 55 shed) and breaks at 360: 3850 ms
and 1.4 % failures. That is the only row in the table that is a capacity. Two, four and eight
pods all carry 360 users, and their goodput is within 133 to 164 req/s of each other, because a
closed-loop user with 1-3 s think time issues about one request per 2.2 s and 360 users can
therefore demand only about 164 req/s.

A separate probe cut think time to 0.1-0.3 s and spread the client over four processes to remove
that cap. It peaked at 162, 171, 144 and 152 req/s for 1, 2, 4 and 8 pods: **no growth with
replica count**, and transport-layer failures from the middle of the ramp. The limit it found is
the measurement path from one laptop to Sydney, not the service, so the probe is reported as a
bound on the method rather than as a capacity. Reaching the real ceiling of 8 pods needs
distributed load generation, which this project did not have.

One service-side effect does show through: **eight pods are slower than four at every step above
240 users**, 1398 against 505 ms at 360. Each replica keeps its own cache, so 20 car parks at a
60 s TTL cost one pod 0.33 inferences/s and eight pods 2.7 for the same traffic, with less of it
landing on a warm entry. Per-pod caching is what makes one pod cheap and eight pods expensive.
With the load generated inside the cluster, eight pods out-carried four and this effect did not reproduce, so the
laptop's path is the better explanation ([EXPERIMENTS.md](EXPERIMENTS.md), section 2); the duplicated detector work
is real and measured there.

Per-configuration Locust CSVs, the plots and the results table are in `../results/` (the HTML reports are
regenerable from the CSVs and are not committed), all
four points from one run on one cluster, gated by `scripts/validate_results.py`, which checks
that each file holds one contiguous run, that time moves forward without long gaps, that the
four points do not overlap, that failures are HTTP responses rather than transport errors, and
whether each point was limited by the service or by the offered load.
