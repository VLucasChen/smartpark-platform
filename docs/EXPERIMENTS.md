# Experiments after the first benchmark

The first benchmark ([DECISIONS.md](DECISIONS.md#what-the-final-run-measured)) left three questions open. This page records how each
was tested and what came out, including where the answer is "not established". The criteria were written
before the runs. Raw data is in [`results/incluster/`](../results/incluster/).

**Summary.** The in-cluster load changed the picture. One pod meets the service level only up to about 200
users, not 330. Two, four and eight pods did not meet it at any step that was run, because the runs started
too high. At four and eight pods the pods themselves restarted under overload, so those two runs fail the
result validator and are not reported as capacities. Faster inference runtimes did not help on the target
hardware. What the data does show is where a pod's CPU goes: about half of it on detector work that the other
pods repeat.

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
| 1 | 200 users | 326 ms | 85.7 req/s | 108.5 req/s @ 450 (9.8% failed) | passed |
| 2 | none; first step run (400) had 3.2% failures | | | 138.7 req/s @ 900 (13.3% failed) | passed, with a warning |
| 4 | none; first step run (800) had 8.2% failures | | | 215.1 req/s @ 800 (8.2% failed) | **failed** |
| 8 | none; first step run (1600) had 11.1% failures | | | 392.5 req/s @ 2400 (11.1% failed) | **failed** |

- **The generator was not the limit.** The busiest load worker used at most 156 m of its 1000 m in any run.
- **One pod meets the service level to 200 users and fails it at 250** (1.2% failures). The earlier benchmark
  said 330. User counts are not comparable between the two, because a laptop's network delay lowers how fast a
  closed-loop user can ask; goodput is. One pod's peak goodput was 141 req/s from the laptop and 108 req/s here.
  The two runs also differ in code (the frame cache was added in between), client library and step length, so
  the gap cannot be assigned to one cause.
- **The two, four and eight pod rows are empty because I started them too high.** The lowest step run was
  already past the service level, so the capacity at that level lies below 400, 800 and 1600 users: about 200
  users per pod or fewer. The start points were chosen from the laptop numbers, which overstated per-pod
  capacity. Finding the lower edge needs another run starting lower.
- **Four and eight pods restarted under overload.** Pod uptimes reset three times in the four-pod run and once
  in the eight-pod run, three eight-pod pods were at times unreachable, and the failure files hold 502s,
  `HTTP 0` and `Connection refused` alongside the 503s the service sends on purpose. These runs fail the
  validator, which is what it is for, and they are not reported as capacities. **Cause not confirmed.** The
  cluster's event log was deleted with the cluster. Memory peaked at 69% of the limit, so it was not an
  out-of-memory kill, and CPU sat at the 1000 m limit, so the leading hypothesis is that a saturated pod could
  not answer the liveness probe (3 s timeout, three failures) and was restarted. That is a hypothesis.
- **Peak goodput still rose with pods:** 108, 139, 215 and 393 req/s. The first benchmark's result that eight
  pods were slower than four did not reproduce here. The eight-pod peak comes from a step with 11% failures and
  no restart, so it is a peak under overload, not a capacity.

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
- **Duplicated caches: supported, and larger than expected.** Each pod ran the detector on about 130 to 225
  images per 120 s step whether it was alone or one of four, while its share of the requests fell to a quarter.
  At the 352 ms per image measured on this hardware (section 3), that is roughly 40% to 65% of a pod's CPU spent
  on detection that its neighbours repeat, even at detection-cache hit rates of 85% to 95%. Total inference work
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

## Cost

The cluster (five `e2-standard-4` nodes, about AUD 1.46 an hour including the management fee) ran from about
07:06 to 13:31 UTC, six and a half hours, about **AUD 9.4** by that rate. I had agreed a four-hour limit of about
AUD 6, and the run overran it.

The experiments finished at 09:58. The cluster should have been deleted then, and was not, for two reasons that
were mine: the deletion timer ran on the laptop that drives the cluster, and the laptop slept overnight and
froze it; and I waited for a completion notice instead of checking. Roughly three and a half hours of idle
nodes were paid for. The cluster was deleted by hand and checked for leftover instances, disks, load balancers
and addresses. The next cloud run needs a deletion that does not depend on the laptop being awake.

## What this changes

- The first benchmark's table is a laptop measurement. Its one-pod row overstated capacity, and its
  two, four and eight pod rows were lower bounds, as stated; the new data puts per-pod capacity at about 200
  users at most.
- The leading cost on a pod is duplicated detection, and the leading failure at overload is restart, not
  shedding. Both are testable: a cache shared across replicas, and a liveness probe that survives saturation.
  Neither has been tried, so there is no claim here that either fixes anything.
