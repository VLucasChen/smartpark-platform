# Experiments after the first benchmark

The first benchmark ([DECISIONS.md](DECISIONS.md#what-the-first-laptop-generated-run-measured)) left three questions open, and testing them raised
six more. This page records how each was tested and what came out, including where the answer is "not
established". The criteria were written before the runs. Raw data is in [`results/incluster/`](../results/incluster/),
[`results/liveness/`](../results/liveness/), [`results/ingress/`](../results/ingress/),
[`results/shared-cache/`](../results/shared-cache/), [`results/annotate-lock/`](../results/annotate-lock/),
[`results/annotate-retry/`](../results/annotate-retry/) and [`results/draw-cost/`](../results/draw-cost/).

**Summary.** The in-cluster load changed the picture. One pod meets the service level up to about 200 users,
not 330. The first in-cluster runs at two, four and eight pods started too high to find their capacity, and at
four and eight pods the pods restarted under overload. Later runs (section 4) found the cause of the restarts,
the liveness probe, fixed it, and measured all four capacities: 200, 300, 700 and 1,000 users for 1, 2, 4 and 8
pods. The layer-7 Ingress, which had never worked, was found to be ignored by GKE and fixed (section 5); it spreads
requests evenly but costs throughput while caches are per pod. Faster inference runtimes did not help on the
target hardware. A pod spends about half its CPU on detector work that the other pods repeat. Sharing the
detector's results through Redis (section 6) cut that work per request by 2.5 to 3 times. Measured against a
baseline run on the same cluster, it raised four pods from 600 to 1,300 users and eight pods from 1,000 to 1,200
or 1,600 users, depending on how one marginal step is read. Annotated pictures were then most of the detection
left; once they took the same lock (section 7), eight pods carried at least 2,600 users, and a later run found
their limit at 3,200 to 3,600 (section 8). Letting requests that shared a failed picture retry it cut picture
failures by 43% (section 8). Drawing a picture costs about 5% of an inference, so rankings now draw every picture,
with Redis or without (section 9).

## 1. What is the real capacity of 2, 4 and 8 pods?

**Why it was open.** The load came from one laptop to Sydney. A probe with almost no think time peaked near
160 req/s at every replica count, so above one pod the path to the service, not the service, set the ceiling.
Only the one-pod row was a measured capacity.

**Method.** Locust runs inside the cluster on its own node pool (two `e2-standard-4` nodes, tainted so no
service pod lands there), with five workers of one CPU each, using the same task mix and think time (1 to 3 s).
Service pods keep the production shape: 1 vCPU and 1.5 GiB, requests equal to limits, three per node on three
nodes. Each configuration restarts its pods, so every run starts on cold caches. Steps last 120 s, twice the
detection cache's 60 s TTL, and the first step of each run is dropped as warm-up.
The pods fetched the model from the assets bucket by plain HTTPS, which at the time of these runs was readable by
anyone; the bucket is private now, so rerunning the scripts needs one of the two routes in
[RUNBOOK.md](RUNBOOK.md#the-assets-bucket-is-private).

**Criteria.** Same service level as before: at most 1% failures and at most 4 s average latency. A run counts
only if `scripts/validate_results.py` passes and no load worker sat above 70% of its CPU at the step that
decides the row; otherwise the generator, not the service, may be the limit.

**Result.**

| Pods | Highest step meeting the service level | Avg latency there | Goodput there | Peak goodput, with failures | Validator |
|---|---|---|---|---|---|
| 1 | 200 users | 326 ms | 85.7 req/s | 108.5 req/s @ 450 (9.8% failed) | passed; the peak is flagged as possibly limited by the offered load |
| 2 | none; first step run (400) had 3.2% failures | | | 138.7 req/s @ 900 (13.3% failed) | passed; the peak is flagged the same way |
| 4 | none; first step run (800) had 8.2% failures | | | 215.1 req/s @ 800 (8.2% failed) | passed after a fix to the validator, see below |
| 8 | none; first step run (1600) had 11.1% failures | | | 392.5 req/s @ 2400 (11.1% failed) | passed after a fix to the validator, see below |

- **The generator was not the limit.** The busiest load worker used at most 156 m of its 1000 m in any run.
- **One pod meets the service level to 200 users and fails it at 250** (1.2% failures). The earlier benchmark
  said 330. User counts are not comparable between the two, because a laptop's network delay lowers how fast a
  closed-loop user can ask; goodput is. One pod's peak goodput was 141 req/s from the laptop and 108 req/s here.
  The two runs also differ in code (the frame cache was added in between), client library and step length, so
  the two figures are not directly comparable.
- **The two, four and eight pod rows are empty because I started them too high.** The lowest step run was
  already past the service level. The start points were chosen from the laptop numbers, which overstated per-pod
  capacity. The capacities were measured later, from lower starts (below).
- **Four and eight pods restarted under overload.** Pod uptimes reset three times in the four-pod run and once
  in the eight-pod run, three eight-pod pods were at times unreachable, and the failure files hold 502s,
  `HTTP 0` and `Connection refused` alongside the 503s the service sends on purpose. The cause was not confirmed
  at the time, because the cluster's event log was deleted with the cluster. Section 4 confirmed it: the liveness
  probe restarted saturated pods.
- **The validator first rejected these two runs, for the wrong reason.** It counted every failure that was not a
  503 as "not an HTTP response", but 1,455 of the 1,459 such failures at four pods, and 3,071 of 4,141 at eight,
  were 502s the service itself returned. With failures split into shed, other HTTP errors and no response, both
  runs pass ([POSTMORTEMS.md](POSTMORTEMS.md), entry 9). They are still not capacities, because they started
  above the service level.
- **Peak goodput still rose with pods:** 108, 139, 215 and 393 req/s. The first benchmark's result that eight
  pods were slower than four did not reproduce here. The eight-pod peak comes from a step with 11% failures, so
  it is a peak under overload, not a capacity.

**Measured again, from lower starts.** Same method, cluster shape and service level; the first step is still
dropped as warm-up, so each run starts below the capacity it is looking for. The liveness probe is the relaxed
one from section 4 for four and eight pods; the two-pod run used the original probe and did not restart. Raw data
is in [`results/liveness/`](../results/liveness/).

| Pods | Steps (users) | Highest step meeting the service level | Avg latency there | Goodput there | Per pod | Restarts | Validator |
|---|---|---|---|---|---|---|---|
| 1 | 150 to 450 by 50 (table above) | 200 users | 326 ms | 85.7 req/s | 200 users | 0 | passed |
| 2 | 200 to 800 by 100 | 300 users | 840 ms | 108.9 req/s | 150 users | 0 | passed |
| 4 | 200 to 800 by 100 | 700 users | 1,780 ms | 189.9 req/s | 175 users | 0 | passed |
| 8 | 400 to 2,000 by 200 | 1,000 users (1.0% failures, on the limit) | 2,777 ms | 197.2 req/s | 125 users | 0 | passed |

- **Capacity grows with pods, but less than in proportion.** A pod carries between 125 and 200 users. The trend
  is downward from one pod to eight, which fits the duplicated detector work in section 2, but it is not monotone:
  four pods carried more per pod than two.
- **How fast the load arrives matters.** The two earlier four-pod runs (section 4) stepped by 200 users from 400
  and failed the service level at 600 (2.3% and 1.9% failures). This run stepped by 100 from 200 and carried 600
  users with no failures. Detection-cache hit rates at that step were close, 93% in the earlier runs and 95% in
  this one, so most of the difference is the burst of 200 users arriving at once, not cache warmth. These capacities hold for this ramp, and a steeper one gives less.
- **Throughput per pod falls further than users per pod** at the service level: 85.7 req/s for one pod, and
  197.2 for eight, which is 24.7 per pod. Latency at the service level also rises with pods, from 326 ms to
  2,777 ms, so the larger configurations reach their limit closer to the 4 s ceiling.

## 2. Why were eight pods slower than four?

**Candidates, and what would show each.**

| Candidate | Evidence for it |
|---|---|
| Uneven spread of requests across pods (connections are balanced, not requests) | Per-pod request counts in a step differ by much more than chance |
| Duplicated per-pod caches | Each pod runs the detector on every car park it sees, so per-pod images inferred stays flat while its request share falls |
| Pods on one node competing for shared resources | Latency differs by node at equal request share |
| The load path, not the service | The effect disappears when the load is generated in the cluster |

**Method.** During every step, each service pod's `/api/ops/stats` and its own request count for that step are
recorded, with `kubectl top` for every service pod and every load worker, and each pod's node. The tables are
in [`results/incluster/per_pod.md`](../results/incluster/per_pod.md).

**Result.**

- **The load path: supported.** With the generator in the cluster, eight pods out-carried four. The original
  result is best explained by the laptop's path, not by the service.
- **Uneven spread: supported from two pods up.** The coefficient of variation of per-pod request counts rose
  from 0.03 to 0.14 at two pods to 0.09 to 0.28 at four pods, where the busiest pod took about twice the
  requests of the quietest (9515 against 4670 at 1200 users). The eight-pod steps are contaminated by restarts
  and say nothing.
- **Duplicated caches: supported, and larger than expected.** Each pod ran the detector on about 130 to 230
  images per 120 s step whether it was alone or one of four, while its share of the requests fell to a quarter.
  At the 352 ms per image measured on this hardware (section 3), that is roughly 40% to 65% of a pod's CPU spent
  on detection that its neighbours repeat, even at detection-cache hit rates of 79% to 95%. Total inference work
  therefore grows with the number of pods. This was not isolated by an experiment that removes the duplication,
  so it is evidence of where the CPU goes, not proof of what a shared cache would buy.
- **Node competition: not tested.** Placement was recorded (three, three and two pods on three nodes) and
  nothing was varied.

## 3. Does a different inference runtime make a pod faster?

**Method.** `scripts/bench_inference.py` on a service node, in a pod with the same 1 vCPU quota (Intel Xeon
2.20 GHz): PyTorch (the service today), ONNX Runtime with a dynamic and a static 448 export, and OpenVINO with a
dynamic and a static export, on the same 120 camera frames, at the service's input size (448) and confidence
threshold (0.40), one thread each. It reports milliseconds per image and how often each backend's free and
occupied counts match PyTorch's. PyTorch was timed again in each run and stayed within 1% (351 to 353 ms).

**Criteria.** A backend is worth adopting only if it is faster at batch 1 and gives the same counts on at
least 99% of frames. Faster with different answers is not an optimisation.

**Result.**

| Backend | ms per image, batch 1 | Same counts as PyTorch |
|---|---|---|
| PyTorch (current) | 351 | reference |
| ONNX Runtime, dynamic | 347 | 100% |
| ONNX Runtime, static | 596 | 85.8% |
| OpenVINO, dynamic | 395 | 100% |
| OpenVINO, static | 675 | 85.8% |

**No backend meets the criteria.** ONNX Runtime with a dynamic shape is about 1% faster with identical counts,
which is within the run-to-run noise, so it is not worth a new dependency. The static exports are slower and
change the answer on one frame in seven. The ordering on an Apple-silicon laptop was different (OpenVINO about
2.5 times faster than PyTorch), which is the reason to measure on the hardware that serves the traffic.

## 4. Why did pods restart under overload?

**Why it was open.** Section 1 saw pods restart at four and eight pods, and the cluster's events were deleted
before anyone read them. The leading hypothesis was the liveness probe: `/healthz` every 15 s with a 3 s timeout,
three failures before a restart.

**Method.** `scripts/08_liveness.sh` on a cluster made with `terraform/` (three service nodes, two load nodes).
Four pods, the same load twice, 400 to 1,600 users in steps of 200, 120 s each, cold caches each time. The only
change between the two runs is the liveness probe: the shipped 3 s and three failures, then 10 s and six
failures. After each run, before anything is deleted, the script saves every pod's restart count, last exit
reason and code, `kubectl describe`, the cluster's events and the logs of each restarted container.

**Criteria.** If the hypothesis holds, the shipped probe restarts pods, the events name the liveness probe, the
containers exit cleanly rather than crash or run out of memory, and the relaxed probe under the same load restarts
none.

**Result.**

| Liveness probe | Restarts | Peak goodput | 503 shed | Other HTTP errors (502) | No response | Requests |
|---|---|---|---|---|---|---|
| 3 s timeout, 3 failures (shipped) | 2 | 201.6 req/s @ 800 users | 19,334 | 100 | 1 | 201,256 |
| 10 s timeout, 6 failures | 0 | 241.5 req/s @ 1,600 users | 23,591 | 381 | 5 | 222,182 |

- **Confirmed.** Both restarts follow the same sequence in the events: `Liveness probe failed: ... context
  deadline exceeded`, then `Container api failed liveness probe, will be restarted`. Both containers ended with
  exit code 0 and reason `Completed`, a clean shutdown on the kubelet's signal, not a crash or an out-of-memory
  kill. With the longer window, the same load restarted nothing, and so did eight pods loaded to 2,000 users.
- **Neither run is a capacity.** Both start at 400 users, the first step is dropped as warm-up, and the next step,
  600, already misses the service level. Section 1 measures four pods from a lower start.
- **The relaxed run served more and failed more.** Its pods stayed up, so it completed about 10% more requests,
  and peak goodput was 20% higher. It also returned more 502s, because pods that are not restarted stay saturated.
- **The 502s are a second weakness.** The logs read `camera CBD_007 unreachable`. Each pod fetches frames from
  its own simulated camera over HTTP, so a saturated pod cannot answer its own camera request within the 5 s
  camera timeout and fails the request. A real deployment, with cameras elsewhere, would not couple the two.

**Change.** The relaxed probe is now the shipped one in `k8s/deployment.yaml`. The cost is that a pod which is
truly hung is restarted after 90 s instead of 45 s; readiness is unchanged and still stops traffic to a pod that
cannot answer.

## 5. Does the layer-7 Ingress work, and does it spread load better?

**Why it was open.** Behind the layer-4 Service, which picks a pod once per connection, the busiest of four
pods took twice the requests of the quietest (section 2). The fix on paper is `k8s/ingress.yaml`, a Google HTTP
load balancer that balances per request, but in an earlier deployment its backend never became healthy.

**Method.** `scripts/09_ingress.sh` on a cluster made with `terraform/`: one service node with three pods, one
load node. It applies the Ingress, runs a load through the Service while Google builds the load balancer, waits
for every backend to report `HEALTHY`, requires ten consecutive 200s from `/readyz` through the load balancer, and
then runs the same load through it: 100 to 400 users in steps of 100, 120 s each, fresh pods each time. Each pod's
request count is recorded every step.

**Criteria.** The Ingress works if it gets an address, its backends report healthy and it answers. It spreads load
better if the pods' request counts are closer together than behind the Service, at no cost in throughput.

**Why it did not work here.** After 20 minutes the Ingress had no address, no backend status and not a single
event: GKE's controller had never picked it up. The manifest named its class with `spec.ingressClassName: gce`,
and this cluster (GKE 1.36) had no IngressClass of that name. The original deployment had failed differently, with
a partly built load balancer ([POSTMORTEMS.md](POSTMORTEMS.md), entry 10). Replacing the field with the
annotation `kubernetes.io/ingress.class: gce` made the controller act at once, and the backends were healthy
about nine minutes later. The change was made by hand mid-run (the manifest before it is in
`results/ingress/ingress_before_fix.yaml`); `k8s/ingress.yaml` now uses the annotation, and a manifest test
fails on the old form.

**Result.**

| | Layer 4 (Service) | Layer 7 (Ingress) |
|---|---|---|
| Spread of requests across the three pods, per step | coefficient of variation 0.03 to 0.24; busiest up to 1.78 times the quietest | 0.00 to 0.04; busiest at most 1.12 times |
| Goodput at 200 / 300 / 400 users | 96.2 / 117.4 / 110.8 req/s | 74.6 / 90.9 / 92.9 req/s |
| Average latency at 200 / 300 / 400 users | 139 / 649 / 1,681 ms | 618 / 1,374 / 2,316 ms |
| Median latency, whole run | 9 ms | 14 ms |
| `/api/ops/active-users` average (never runs the model) | 129 ms | 128 ms |
| `find-carparks` 95th percentile, whole run | 6.9 s | 10 s |
| Per-user cache hit rate | 21% to 22% | 8% to 9% |
| Images the detector ran, all pods | 1,960 | 1,971 |
| Failures | none but shedding: 23 requests shed | at most 0.4% per step: 74 requests shed |

- **The Ingress works.** Address, healthy backends on all three pods, ten consecutive 200s, and a full load run
  through it with no restarts and no failure that was not a 503.
- **It spreads requests almost perfectly,** as intended.
- **But in this design it costs about a fifth of the throughput.** The load balancer itself is not the cost: the
  endpoint that never runs the model took the same 128 ms either way, and the median rose by 5 ms. The cost is in
  the tail, the requests that wait for the model. Balancing per request sends one user's repeated requests to
  different pods, and the per-user cache lives in each pod, so its hit rate fell from 22% to 8% and more requests
  joined the queue for the detector. The detector ran on the same number of images; more requests waited on it.
- **Decision: the deployment stays on the Service.** Per-request balancing pays off only once the caches are
  shared across pods, which is the same change section 2 points to. Until then, uneven load is the cheaper
  problem.
- **Limits.** One run of each, on three pods, below their capacity. The layer-7 run's top step is flagged by the
  validator as possibly limited by the offered load. Locust ran inside the cluster and reached the load balancer
  through its public address, which is not the path of a user on the internet.

## 6. Does a cache shared across pods raise capacity?

**Why it was open.** Section 2 found each pod running the detector on every car park, alone or as one of
four, and section 5 found the per-pod caches making the Ingress expensive. Both point to sharing the detector's
results across pods.

**What was built.** `app/services/shared_cache.py` puts a second cache tier in Redis behind each pod's own.
- A pod looks in its own cache first, then in Redis. A count found in Redis is kept locally only for what is
  left of its 60 s lifetime.
- For a ranking that needs a car park that is in neither, the pod takes a short lock in Redis (`SET NX PX`), so
  only one pod runs the detector. The others wait up to 15 s for its result and then detect for themselves. A lock is released
  only by its owner.
- The detecting pod draws the annotated picture in the same pass and stores it with the count under one frame
  id, so a picture is never shown next to another photo's count.
- Any Redis error sends the pod back to its own caches for 5 s. Redis is never required.

The design was checked on a laptop first, where it cut detection work 5.5 times and losing Redis cost no
requests ([`results/shared-cache-local/`](../results/shared-cache-local/)). The two versions before it, and
why they did not work, are kept there. 19 unit tests, most of them against an in-memory Redis, covered this
version (`tests/test_shared_cache.py`, which now has 34 with sections 7 and 8 and the fixes after them).

**Method.** `scripts/10_shared_cache.sh`, on GKE with the project's model, one Redis pod (500m CPU) and the
in-cluster Locust of section 1. Two pairs:
- four pods, with and without sharing, on three service nodes;
- eight pods, with and without sharing, on a second cluster with four service nodes. The first attempt at
  eight pods on three nodes did not start; see the results README.

Within a pair, the runs differ in `SMARTPARK_REDIS_URL` and in how high the ramp goes: the ramps are those behind
the published capacities, and the shared runs go higher. Each run starts from restarted pods and an empty Redis.

**Criteria.** Sharing helps if it raises the highest step that meets the service level against a baseline run
in the same pair. It does its job if the detector's images per request fall. It is safe if Redis is not the
new limit and its failures do not fail requests.

**Result.**

| | 4 pods | 4 pods, shared | 8 pods | 8 pods, shared |
|---|---|---|---|---|
| Highest step meeting the service level | 600 | **1,300** | 1,000 | **1,600** (1,400 missed at 1.03%) |
| Peak goodput | 196 req/s | 296 req/s | 324 req/s | 536 req/s |
| Detector images per 1,000 requests | 30.3 | 11.9 | 33.2 | 11.1 |
| Pictures, share of those images | 73% | 80% | 73% | 84% |
| Redis CPU, highest sample | | 24m of 500m | | 19m of 500m |

- **Helps: yes.** Four pods carried 2.2 times the users. At eight pods the rule gives 1.6 times. Read
  conservatively, stopping at the first failing step (1,400, which missed by 0.03 points), it gives 1.2 times.
  Peak goodput rose 1.5 times at four pods and 1.66 times at eight.
- **Does its job: for rankings, and only partly for pictures.** Detection work per request fell 2.5 to 3 times
  overall. For rankings it fell 3.4 to 4.9 times; for pictures, 2.3 to 2.6 times, and pictures became 80% to 84%
  of what was left. `annotate` read a picture from Redis but took no lock, so when the picture was not there for
  it, each pod that was asked drew its own, as did each concurrent request on one pod. The laptop check, at much
  lighter load, did not show this. Pictures now take the same lock, with single-flight on each pod, measured
  in section 7; the figures here are from before it.
- **Redis is not the limit.** Under 5% of its CPU limit and 12 MiB of memory, nothing evicted. 306 and 937
  Redis calls failed. The ones in the saved logs, the 46 and 79 that started a 5 s back-off, were all 250 ms client
  timeouts, at loads where the pods were at their CPU limit. During a back-off the pods detected for themselves,
  as designed.
- **The baselines differ from the published run by up to a step.** `local8` matched the published 1,000 users.
  `local4` carried 600 against the published 700 on the same ramp, its 700 step failing at 1.74%. That run also
  used a newer image and another cluster, so the gap is not isolated. Either way, it is why each comparison is
  within a pair, and why a one-step difference is not treated as a result.
- **Not changed by sharing:** the 502s from each pod's simulated camera under overload (363 and 3,121 in the
  shared runs, which were driven much harder; 264 in `local8`), and no pod restarted.
- **Limits.** One run per configuration, one Redis pod with no replica, and losing Redis was tested only on the
  laptop. The layer-7 Ingress, which section 5 said would pay off once caches are shared, was not rerun.

## 7. Does the lock on pictures raise capacity further?

**Why it was open.** Section 6 found pictures (`/api/annotate-carpark`) reading Redis but taking no lock, and
making up 80% to 84% of the detection left.

**What was built.** `annotate` first joins a picture already being drawn on its own pod (single-flight). Failing
that, it reads Redis, then takes the same per-car-park lock as rankings; a pod that loses the lock waits up to 15 s
for the winner's picture and draws its own if the lock goes without one, the 15 s run out or Redis fails. A lock
is released at once when the drawing fails or the request is shed. Seven unit tests cover it
(`tests/test_shared_cache.py`); four of them fail on the code before it for what it did, and the other three test
paths it did not have. After these runs, a pod that sees a lock go without its result, for a picture or a count,
takes the lock before drawing or detecting instead of going ahead without it. Before, it could duplicate the work
of a pod retrying the failed one; a unit test caught that on CI. A pod also reads the result again in the transaction that takes the lock, so one published between its first read and the lock is used, not run again. Neither change was re-measured on GKE.

**Method.** One cluster, as for section 6's eight-pod pair: eight pods with Redis, 400 to 3,000 users, twice, once
on the image of section 6 (`v15`) and once on one with the lock (`v16`). Nothing else differs.

**Criteria.** The same service level. The lock helps if it raises the highest step that meets it against the
`v15` run on the same cluster, and does its job if picture detection per request falls.

**Result** ([`results/annotate-lock/`](../results/annotate-lock/)).

| | 8 pods, shared (`v15`) | 8 pods, shared, pictures locked (`v16`) |
|---|---|---|
| Highest step meeting the service level | 1,600 | **3,000, the top of the ramp** (2,800 missed at 1.11%) |
| Peak goodput | 519 req/s | 725 req/s |
| Detector images per 1,000 requests (estimate) | 10.8 | 3.7 |
| Picture images per 1,000 picture requests (estimate) | 49.2 | 9.6 |
| Pictures, share of those images | 83% | 47% |
| 503s (shed), whole run | 10,678 | 0 |

The detection figures are estimates: the pods' counters were sampled every 120 s, and samples missed under load
or lost to restarts leave 84% and 88% of the requests covered, so each count is divided by the requests over its
own window (the results README explains how).

- **Helps: yes.** Every step to 2,600 passed, then 2,800 missed by 0.11 points and 3,000 passed: 1.6 times the
  users up to the first failing step, at least about 1.9 times by the rule. 3,000 is a lower bound, because the
  ramp ended there. The `v15` run repeated section 6's 1,600.
- **Does its job: yes.** Picture detection per request fell about 5 times, most of it from requests on one pod
  joining one drawing (10,079 joins, against 826 waits that ended in another pod's picture).
- **A side effect.** A request that joins a drawing also gets its failure. Picture 502s per picture request were
  about the same in the two runs (20.4 and 22.3 per 1,000), and how many of them single-flight added could not be
  told from these runs. Section 8 measures a retry for them.
- **Restarts.** Without the lock, seven of eight pods were restarted by their liveness probe at 2,800 to 3,000
  users, past that run's capacity, with the relaxed probe of section 4; with it, none. Section 6's `v15` run
  restarted none at the same load, so this is one observation.
- **Limits.** One run each, eight pods only, and the ramp ended before the pods' limit.

## 8. Should a request that joined a failed picture retry?

**Why it was open.** Section 7's single-flight passed one camera failure on to every request waiting on it.

**What was built.** A request that joined a drawing and got a camera error from it goes round once more, and
those that fail together retry together, as one new drawing. A request retries once at most, and one that drew
for itself does not retry. Three unit tests cover it and fail without it.

**Method.** As section 7, on a new cluster: eight pods with Redis, 400 to 4,000 users, twice, on `v16` (section
7's image) and on `v17` (with the retry). The ramp goes to 4,000 because `v16` had not reached its limit at 3,000.

**Criteria.** It helps if picture 502s per picture request fall without the highest step meeting the service
level falling.

**Result** ([`results/annotate-retry/`](../results/annotate-retry/)).

| | 8 pods, `v16` | 8 pods, `v17` (retry) |
|---|---|---|
| Picture 502s per 1,000 picture requests | 32.8 | **18.8** |
| All failures, whole run | 0.63% | 0.37% |
| Highest step meeting the service level | 3,600 (3,400 missed at 1.25%) | 3,800 |
| Peak goodput | 861 req/s | 806 req/s |
| Detector images per 1,000 requests (estimate) | 3.2 | 3.4 |
| Picture latency, average / 95th percentile | 799 ms / 4.5 s | 1,019 ms / 6.2 s |

- **Helps: yes, for failures.** Picture 502s per picture request fell 43%. Every step to 3,800 passed with the
  retry, one to three steps more than without it, but that is within one run's noise and peak goodput did not
  rise, so it is not claimed as capacity.
- **It costs** slower pictures: a retried request waits for a second camera fetch, and the picture 95th
  percentile rose from 4.5 to 6.2 s. It should also cost some detection, since a successful retry draws again,
  but the difference (6% to 16% by the estimate) was no larger than the same estimate's change for rankings,
  which the retry does not touch.
- **`v16` reached its limit here**, at 3,200 users up to the first failing step and 3,600 by the rule, which fits
  section 7's lower bound of 3,000.
- **Limits.** One run each, eight pods only, and the camera failures are the simulated cameras' own; a real
  camera that is down for longer would gain nothing from a retry.

## 9. Should a ranking draw the pictures when there is no Redis?

**Why it was open.** With Redis, a ranking drew each car park's picture in the same pass as the count, so the
shared count came with its picture (section 6). Without Redis it did not, and opening a picture after a ranking
ran the model a second time on the same frame.

**Method.** `results/draw-cost/bench_draw.py`, in the service image under Docker on one `e2-standard-4` VM, the
node type: 30 camera images (1280x720), each twice, at imgsz 448 and confidence 0.40, one torch thread. It times
the inference and, separately, what annotating adds: drawing the boxes, JPEG at quality 80 and base64. Run once
on one whole core and once under a 1-CPU quota. Not in a pod and not under load.

**Criteria.** Drawing every time costs `d` per detection; not drawing costs an inference `i` in each cache
lifetime in which the picture is opened. Drawing is worth it if `d / i` is small against how often pictures are
opened.

**Result** ([`results/draw-cost/`](../results/draw-cost/)).

| | Inference, median | Drawing + JPEG + base64, median (p90) | Share |
|---|---|---|---|
| One whole core | 389 ms | 20.9 ms (28.0) | 5.4% |
| 1-CPU quota | 776 ms | 29.1 ms (92.7) | 3.8% |

- **Draw: yes.** Drawing first is cheaper once a car park's picture is opened in more than about 1 in 20 of its
  60 s lifetimes. In the load test pictures are 2 of every 11 tasks, so at load nearly every picture is opened in
  every lifetime. Rankings now draw whether or not Redis is configured.
- **It costs** about 0.4 to 0.6 s more CPU per 20-car-park ranking, and up to 20 pictures of 272 KB held per pod.
- **Not settled.** How often real drivers open a picture. The whole-core inference time is close to section 3's
  351 ms in a pod; under Docker's quota it doubled, which section 3's pod under the same quota did not, and why
  was not looked into. The effect on capacity was not load-tested. A first run at the library defaults (imgsz 640,
  confidence 0.25) was discarded.

## Cost

The cluster (five `e2-standard-4` nodes, about AUD 1.46 an hour including the management fee) ran from about
07:06 to 13:31 UTC, six and a half hours, about **AUD 9.4** by that rate. I had agreed a four-hour limit of about
AUD 6, and the run overran it.

The experiments finished at 09:58. The cluster should have been deleted then, and was not, for two reasons that
were mine: the deletion timer ran on the laptop that drives the cluster, and the laptop slept overnight and
froze it; and I waited for a completion notice instead of checking. Roughly three and a half hours of idle
nodes were paid for. The cluster was deleted by hand and checked for leftover instances, disks, load balancers
and addresses. The next cloud run needs a deletion that does not depend on the laptop being awake.

The liveness and capacity runs of section 4 and section 1 took four clusters on 2 December, each made and
destroyed by `terraform/`, with a Cloud Scheduler job set to delete the cluster at a fixed time whatever happened
to the laptop. By the same hourly rate applied from `terraform apply` to the end of `terraform destroy`, which
overstates slightly because the nodes are not all up for that whole time, and not read from a bill:

| Run | Cluster up (UTC) | Estimate |
|---|---|---|
| Four pods twice, then two pods | 08:09 to 09:27 | AUD 1.9 |
| Eight pods, first attempt | 09:28 to about 11:03 | AUD 2.3 |
| Eight pods | 11:58 to 12:49 | AUD 1.2 |
| Four pods from 200 users | 13:20 to 14:01 | AUD 1.0 |
| Total | | about AUD 6.4 |

The Ingress run of section 5 used a smaller cluster, one service node and one load node, from 14:23 to 15:25:
about AUD 0.7 including the HTTP load balancer, by the same method. Its cleanup deleted the Ingress before the
cluster, because the load balancer it creates lives outside the cluster, and the leftover check covered the URL
map, proxy, backend service, health check, network endpoint group and firewall rules as well.

The first eight-pod attempt overran its estimate of AUD 1 to 1.5. The laptop lost its network mid-run and its
local timers stopped; the scheduler deleted the cluster on time, but it had been set 1.5 hours out, and the load
test's results, which were only copied at the end, were lost with the cluster. The runs after it copied the
results out after every step and set the scheduler about 15 minutes after the expected end.

The shared-cache runs of section 6 took two clusters on 10 December, made and deleted by one command that also set a
Cloud Scheduler deletion before any load ran. By the same method, scaling the hourly rate to the node count:

| Run | Cluster up (UTC) | Estimate |
|---|---|---|
| Four pods twice, eight pods failed to start (five nodes) | 12:53 to 14:21 | AUD 2.1 |
| Eight pods twice (six nodes) | 15:26 to 16:50 | AUD 2.5 |
| Total | | about AUD 4.6 |

Both finished well before their scheduled deletion, and the leftover check after each found nothing but the
project's default service account.

The run of section 7 took one cluster of six nodes on 11 December, made and deleted the same way, from 01:48 to
03:27 UTC: about **AUD 2.9** by the same method, plus about four minutes of Cloud Build for the image. The run of
section 8 took another six-node cluster, from 06:10 to 08:05 UTC: about **AUD 3.3**, plus about four minutes of
Cloud Build. The leftover check after each found nothing but the project's default service account.

The measurement of section 9 took one `e2-standard-4` VM for about ten minutes in all on 13 December, across
two creations, each set to delete itself after at most 45 minutes: a few cents at the node rate. The first
creation ran at the wrong input size and was discarded. Both were deleted by hand, and no instance or disk was
left.

## What this changes

- The first benchmark's table is a laptop measurement. Its one-pod row overstated capacity, and its
  two, four and eight pod rows were lower bounds, as stated. Measured in the cluster, a pod carries 125 to 200
  users at the service level.
- The restarts under overload were the liveness probe, and the relaxed probe removed them at the loads of
  section 4. Far past capacity it does not always: in one run of section 7, at 2,800 to 3,000 users on eight pods
  sized for 1,600, it restarted seven.
- The Ingress works now, and balances requests evenly, but loses about a fifth of the throughput because each
  pod's caches stop matching the traffic it gets. The deployment stays on the layer-4 Service.
- The leading cost on a pod was duplicated detection. A cache shared through Redis removes most of it, and
  carries 2.2 times the users at four pods and 1.2 to 1.6 times at eight, against a baseline run on the same
  cluster (section 6). Pictures did not take its lock in those runs, and were most of the detection left; with
  it, eight pods carried at least 2,600 users instead of 1,600 on the same cluster (section 7), and their limit
  was later found at 3,200 to 3,600 (section 8). A retry for requests that share a failed picture cut picture
  failures by 43%, at the price of slower pictures (section 8). It is off by
  default (`SMARTPARK_REDIS_URL` empty), and the deployment does not yet include Redis. The layer-7 Ingress has not been measured with it.
- A ranking now draws every picture, with Redis or without: drawing costs about 5% of an inference, and a
  picture opened later otherwise cost a whole one (section 9). Its effect on capacity was not load-tested.
