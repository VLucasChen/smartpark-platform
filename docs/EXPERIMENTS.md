# Experiments after the first benchmark

The first benchmark ([README](../README.md#benchmark)) left three questions open. This page records how each
was tested and what came out, including where the answer is "not established". The criteria below were
written before the runs.

## 1. What is the real capacity of 2, 4 and 8 pods?

**Why it was open.** The load came from one laptop to Sydney. A probe with almost no think time peaked near
160 req/s at every replica count, so above one pod the path to the service, not the service, set the ceiling.
Only the one-pod row was a measured capacity.

**Method.** Locust runs inside the cluster on its own node pool (two `e2-standard-4` nodes, tainted so no
service pod lands there), with five workers of one CPU each, using the same task mix and think time (1 to 3 s).
Service pods keep the production shape: 1 vCPU and 1.5 GiB, requests equal to limits, three per node on three
nodes. Each configuration restarts its pods, so every run starts on cold caches. Steps last 120 s, twice the
detection cache's 60 s TTL, and the first step of each run is dropped as warm-up.

| Pods | Users, from / step / to |
|---|---|
| 1 | 150 / 50 / 450 |
| 2 | 300 / 100 / 900 |
| 4 | 600 / 200 / 1800 |
| 8 | 1200 / 400 / 3600 |

**Criteria.** Same service level as before: at most 1% failures and at most 4 s average latency. A run counts
only if `scripts/validate_results.py` passes and no load worker sat above 70% of its CPU at the step that
decides the row; otherwise the generator, not the service, may be the limit.

**Result.** _Pending._

## 2. Why were eight pods slower than four?

**Candidates, and what would show each.**

| Candidate | Evidence for it |
|---|---|
| Uneven spread of requests across pods (connections are balanced, not requests) | Per-pod request counts in a step differ by much more than chance |
| Duplicated per-pod caches | Each pod runs the detector on every car park it sees, so total inference work grows with pods; per-pod images inferred stays flat while the per-pod request share falls |
| Pods on one node competing for shared resources | Latency differs by node at equal request share |
| The load path, not the service | The effect disappears when the load is generated in the cluster |

**Method.** During every step, each service pod's `/api/ops/stats` and its own request count for that step are
recorded, with `kubectl top` for every service pod and every load worker, and each pod's node.

**Result.** _Pending._

## 3. Does a different inference runtime make a pod faster?

**Method.** `scripts/bench_inference.py` on a service node, in a pod with the same 1 vCPU quota: PyTorch (the
service today), ONNX Runtime with a dynamic and a static 448 export, and OpenVINO, on the same 120 camera
frames, at the service's input size (448) and confidence threshold (0.40), one thread each. It reports
milliseconds per image and how often each backend's free and occupied counts match PyTorch's.

**Criteria.** A backend is worth adopting only if it is faster at batch 1 and gives the same counts on at
least 99% of frames. Faster with different answers is not an optimisation.

**Result.** _Pending._

## Cost

_Pending._ The cluster had a hard four-hour limit after which it is deleted regardless of progress.
