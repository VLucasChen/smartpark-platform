# Experiments after the first benchmark

The first benchmark ([DECISIONS.md](DECISIONS.md#what-the-final-run-measured)) left three questions open. This page records how each
was tested and what came out, including where the answer is "not established". The criteria were written
before the runs. Raw data is in [`results/incluster/`](../results/incluster/).

**Summary.** The in-cluster load changed the picture. One pod meets the service level up to about 200 users,
not 330. The first in-cluster runs at two, four and eight pods started too high to find their capacity, and at
four and eight pods the pods restarted under overload. Later runs (section 4) found the cause of the restarts,
the liveness probe, fixed it, and measured all four capacities: 200, 300, 700 and 1,000 users for 1, 2, 4 and 8
pods. Faster inference runtimes did not help on the target hardware. A pod spends about half its CPU on detector
work that the other pods repeat.

## 1. What is the real capacity of 2, 4 and 8 pods?

**Why it was open.** The load came from one laptop to Sydney. A probe with almost no think time peaked near
160 req/s at every replica count, so above one pod the path to the service, not the service, set the ceiling.
Only the one-pod row was a measured capacity.

**Method.** Locust runs inside the cluster on its own node pool (two `e2-standard-4` nodes, tainted so no
service pod lands there), with five workers of one CPU each, using the same task mix and think time (1 to 3 s).
Service pods keep the production shape: 1 vCPU and 1.5 GiB, requests equal to limits, three per node on three
nodes. Each configuration restarts its pods, so every run starts on cold caches. Steps last 120 s, twice the
detection cache's 60 s TTL, and the first step of each run is dropped as warm-up.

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
  the gap cannot be assigned to one cause.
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

The first eight-pod attempt overran its estimate of AUD 1 to 1.5. The laptop lost its network mid-run and its
local timers stopped; the scheduler deleted the cluster on time, but it had been set 1.5 hours out, and the load
test's results, which were only copied at the end, were lost with the cluster. The runs after it copied the
results out after every step and set the scheduler about 15 minutes after the expected end.

## What this changes

- The first benchmark's table is a laptop measurement. Its one-pod row overstated capacity, and its
  two, four and eight pod rows were lower bounds, as stated. Measured in the cluster, a pod carries 125 to 200
  users at the service level.
- The restarts under overload were the liveness probe, and the relaxed probe removes them.
- The leading cost on a pod is duplicated detection. A cache shared across replicas is the fix to test next;
  it has not been tried, so there is no claim here that it helps.
