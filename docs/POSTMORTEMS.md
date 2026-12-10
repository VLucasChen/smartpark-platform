# Postmortems from testing

These are problems found while building and load-testing SmartPark. **None of them happened in production:** there
were no real users, and the load came from my own test scripts. They are written the way a postmortem would be, because
the useful part is the reasoning: what was observed, what was assumed, what turned out to be true, and what stops it
coming back. Where the records do not say how something was noticed, this page says so instead of inventing a story.

Each entry has the evidence it rests on in [DECISIONS.md](DECISIONS.md), [EXPERIMENTS.md](EXPERIMENTS.md) or the code.

| # | What went wrong | Status |
|---|---|---|
| 1 | A setting everyone read as correct was silently undone at run time | Fixed |
| 2 | The admission limit did not limit anything | Fixed |
| 3 | One slow request could fail everyone waiting behind it | Fixed |
| 4 | The readiness probe took a busy pod out of service | Fixed |
| 5 | Benchmark numbers that looked fine were wrong | Fixed, and checked by a validator |
| 6 | A 20-image request killed the container | Fixed |
| 7 | Pods restarted under overload | Cause confirmed, fixed and re-measured |
| 8 | A paid test cluster ran 3.5 hours longer than intended | Fixed, process changed; a later overrun was capped by the fix |
| 9 | The result validator rejected two runs for the wrong reason | Fixed |
| 10 | The Ingress had never worked, and nothing said so | Fixed and load-tested |
| 11 | The private-bucket script looked for the cluster in another project | Fixed and tested |
| 12 | An eight-pod run never started, and its evidence went with the cluster | Evidence now kept; likely cause worked around, not confirmed |

---

## 1. The torch thread count was reset after it was set

**Impact.** Inference ran at 1019.9 ms per image instead of 471.1 ms, 2.17 times slower. It also produced a false
result: an experiment with 99 car parks appeared to show the service collapsing (1.79 req/s against 11.81, a 55%
failure rate), and a capacity model was built on it. On the fixed build the same experiment gave 10.24 req/s with 1.4% failures,
so the "collapse" was withdrawn.

**What was believed.** `torch_threads` was set to 1 in the config, the startup log said 1, and the documentation said
1. A separate experiment had shown that more threads than the 1-vCPU quota is slower and gets the container throttled.

**What was true.** ultralytics resets the thread count during the first `predict()`, which runs at warm-up, so the
process ran at 3 threads. Nothing read the value at run time, so every place that reported it repeated the setting rather than the fact.

**How it was found.** The records show the controlled comparison that confirmed it (same image and quota, only the
order of setting and warm-up changed). They do not record what first made me suspect it.

**Fix.** `_pin_threads()` re-asserts the count after warm-up and before each batch, and the warm-up log prints the value
actually in force.

**What it taught.** A number that is only ever read from the place that set it proves nothing. The reading that matters is
the one taken from the running process. This is also why one wrong measurement is more dangerous than a missing one: it
carried a confident, quantified, false conclusion for a while.

## 2. The admission limit did not limit anything

**Impact.** The service was meant to refuse work above 32 requests in flight. With the limit lowered to 2 and 20
concurrent `annotate` calls, in-flight peaked at 20 and nothing was shed.

**Cause.** The slot was counted inside `predict_batch`, which runs after the photos are fetched and decoded. Every
request arriving during those `await`s read a counter that had not moved yet.

**Fix.** The slot is taken synchronously at admission and released in a `finally`. The same test now admits 2 and sheds 18.
A second, related rule: a cancelled `await` does not stop a running thread, so the slot is held until the worker thread
really finishes; releasing it on cancellation would free capacity the CPU is still using.

**What it taught.** A limit has to be tested at its boundary, with a limit small enough to reach. At the shipped value of
32 the defect would not have shown.

## 3. One slow request could fail everyone waiting behind it

**Impact.** Concurrent requests for the same car park share one detector run. Waiters awaited the shared future directly,
so cancelling a waiter (a request timing out) cancelled the shared future, and the request that owned the run then raised
`InvalidStateError` when it tried to publish. Every request is wrapped in a timeout, so one slow caller failed the others
queued behind it. A second defect in the same code logged a full traceback for every shed request: 124 lines in 90 s during
overload, written while the CPU was already exhausted, and reporting a handled condition as a fault.

**Fix.** Waiters await through `asyncio.shield`, the owner checks `done()` before publishing, and a done-callback consumes
exceptions that nobody joined.

**What it taught.** Sharing work between requests couples their failures. The shared object needs the same care as a
shared lock.

## 4. The readiness probe took a busy pod out of service

**Impact.** The first deep `/readyz` awaited a real forward pass. Under overload the probe queues behind the user requests,
can miss the kubelet's 3 s timeout, and marks a healthy, busy pod NotReady. With one replica that empties the
Service's endpoints, so congestion becomes an outage.

**Before that.** The first version returned 200 whenever a boolean set at startup was true, so a pod whose model had since
died stayed in rotation. The deep probe was the fix for that, and it created this problem.

**Fix.** The probe answers from the last result at once and refreshes it in the background. A pod is only called
degraded if the background probe has been pending for 60 s and no image finished in that time, which a busy pod never meets
and a wedged one always does. Liveness stays shallow on purpose, so a slow pod is not restarted.

**Caveat.** An early measurement of this (99 car parks, 30 users, one pod) was taken on the build that still had the
thread defect (entry 1) and was not repeated, so no rate is quoted. The mechanism is an argument from how the probe queues.

**What it taught.** Fixing one failure mode can build the next. The check that proves a pod can serve must not depend on
the thing that is saturated when the pod is busy.

## 5. Benchmark numbers that looked fine were wrong

Three separate defects, each found by checking the data rather than trusting it:

- **Averaging an average.** The script averaged Locust's cumulative average response time, which includes every earlier
  load step. A step that averaged 87.2 ms was reported as 618.8 ms. The fix differences the cumulative totals.
- **Merged runs.** Locust appends to an existing history file, so re-running left two runs in one CSV and the counters
  restarted, producing negative rates. Each point now starts from empty files.
- **A generator that was the limit.** A probe with almost no think time peaked near 160 req/s at every replica count, which
  pointed at the load path from one laptop to Sydney rather than the service. The in-cluster rerun then showed the first
  benchmark had also overstated one pod's peak goodput (141 req/s from the laptop, 108 req/s in the cluster); the
  runs differ in more than the load path, so the two figures are not directly comparable.

**Fix.** `scripts/validate_results.py` turns "the numbers look fine" into a check: it rejects merged runs, gaps and
overlapping runs, and failures that are not HTTP responses, and flags points where the generator may have been the limit.
CI runs it on the first benchmark's committed data.

**What it taught.** Every conclusion this project got wrong came from data that looked reasonable. A result needs a check
that can fail.

## 6. A 20-image request killed the container

**Impact.** At imgsz 640, the library default, one forward pass over the 20 images of an `n=10` request needed about
2 GiB, and the container was OOMKilled (exit 137) at its 1.5 GiB limit. The records did not name the input size; a
reproduction in Docker ([results/memory/](../results/memory/)) shows the kill at 640 and not at 448.

**Fix.** Inference is chunked, so memory depends on the chunk and not on `n`. Two separate measurements back it. At
imgsz 640, the size of the OOM, walking the batch up in one process, 11 images survive at 98.6% of the limit and 12
kill the container. At imgsz 448, the size the service now runs at, an `n=10` request peaks at 851 MiB in chunks of
6 and at 1220 MiB in one chunk of 20, which is also slower.

**Why it survived this long.** The load model stopped at `n=5`, so no test ever generated a 20-image request. The load
model now includes the maximum. A load model that cannot reach the boundary cannot validate behaviour at the boundary.

## 7. Pods restarted under overload

**What was observed.** In the in-cluster runs at four and eight pods, pod uptimes reset (three times at four pods, once at
eight), three of the eight pods were at times unreachable, and the failure files held 502s, `HTTP 0` and `Connection
refused` alongside the 503s the service sends on purpose. Memory peaked at 69% of the limit and CPU sat at the 1000 m limit.

**First investigation, left open.** The leading hypothesis was that a saturated pod could not answer its liveness probe
(3 s timeout, three failures) and was restarted. It could not be confirmed, because the cluster's events were deleted
with the cluster before anyone read them.

**Second investigation, closed.** `scripts/08_liveness.sh` ran the same overload on four pods twice, changing only the
liveness probe, and saved the pod events, `kubectl describe` and the logs of every restarted container before teardown
([EXPERIMENTS.md](EXPERIMENTS.md), section 4).

- With the shipped probe, two pods restarted. The events read `Liveness probe failed: ... context deadline exceeded`
  and then `Container api failed liveness probe, will be restarted`. Both containers ended with exit code 0, a clean
  shutdown after the kubelet's signal: not a crash and not an out-of-memory kill.
- With the probe relaxed to a 10 s timeout and six failures, the same load restarted no pod. Eight pods under the relaxed
  probe, loaded to 2,000 users, restarted none either.

**Fix.** The relaxed probe is now the shipped one in `k8s/deployment.yaml`. The cost is that a pod which is truly hung
is restarted after 90 s instead of 45 s; readiness is unchanged and still stops traffic to a pod that cannot answer.

**What it taught.** Collect the evidence before destroying the environment. The first time I had not, and the question
stayed open for two days; the second time the answer was in the saved events.

## 8. A paid test cluster ran 3.5 hours longer than intended

**Impact.** A five-node cluster was approved for four hours (about AUD 6). It ran 6.5 hours (about AUD 9.4, estimated at the
hourly rate, not read from a bill). The experiments finished at 09:58 UTC and the cluster was deleted at 13:31.

**Cause.** The deletion timer was a `sleep` process on the laptop that drove the cluster, and the laptop slept overnight,
freezing it. I also waited for a completion notice instead of checking the time.

**Fix.** Deletion now happens in the same process as the work, in a `finally` block that runs however the run ends, and
every step checks the elapsed time first. The later video recording used this, with a hard 55-minute guard and a check for
leftover resources after deletion.

**What it taught.** A safety mechanism that depends on the thing it protects against is not a safety mechanism. The
overrun is also disclosed in [EXPERIMENTS.md](EXPERIMENTS.md) instead of being left out.

**Tested again.** The later liveness experiments added a stop that does not depend on the laptop: a one-off Cloud
Scheduler job that deletes the cluster through the GKE API at a fixed time, run as a temporary service account that is
deleted afterwards. During one run the laptop lost its network and its local timers stopped; the scheduler deleted the
cluster on time. That run still overran its estimate by about AUD 1, because the stop had been set 1.5 hours out, and
its load-test results were lost, because they were only copied out at the end. The runs after it copied results out
after every step and set the stop about 15 minutes after the expected end.

## 9. The result validator rejected two runs for the wrong reason

**Impact.** The in-cluster runs at four and eight pods were reported as failing the validator because "failures were not
HTTP responses". Of the 1,459 such failures at four pods, 1,455 were HTTP 502 responses that the service itself sent
when a saturated pod could not fetch a frame from its own camera endpoint. At eight pods it was 3,071 of 4,141.

**Cause.** The validator and the table script counted every failure that was not a 503 as a transport failure. That was
true of the first benchmark, where the only other failures were `HTTP 0` and connection resets, and became false once the
service started returning its own 502s under heavier load. A second weakness hid in the same check: the newer Locust in
the cluster does not record when an error was first seen, so the rule that transport failures must sit at the top of the
ramp silently never ran, while the note still said they did.

**Fix.** Failures are now split three ways: 503 (shed), other HTTP responses, and no response at all; only the last
counts against the 0.5% limit. When the timing is not recorded, the validator says so instead of reporting a check it
did not make. With the fix, both runs pass the validator. They are still not capacities, because they started above
the service level.

**What it taught.** A check is only as good as the assumption under it, and this one was written against data that had
since changed shape. The fix was found by reading what the failures actually were, not by rerunning the check.

## 10. The Ingress had never worked, and nothing said so

**Impact.** `k8s/ingress.yaml` was described as the fix for uneven load behind the layer-4 Service, but it never
worked: in the original deployment its backend never became healthy, and that stayed an open limitation.

**First failure, original deployment.** The manifest's comments record that Google's controller built the URL map,
proxy and forwarding rule but never the backend service, and attribute it to a health-check port pinned in the
BackendConfig. The port was removed. Whether that fixed it was never checked.

**Second failure, this time.** On a fresh GKE 1.36 cluster the same manifest sat for 20 minutes with no address, no
backend status and no events at all: not a failing load balancer, but one that was never started. The manifest
chose its controller with `spec.ingressClassName: gce`. That field refers to an IngressClass object, this cluster
had none, and GKE's controller left the Ingress alone without a word. With the annotation
`kubernetes.io/ingress.class: gce` instead, the controller logged its first sync at once and the backends were
healthy about nine minutes later.

**Fix.** The manifest uses the annotation, and a manifest test fails if `ingressClassName` comes back. The working
Ingress was then load-tested against the Service ([EXPERIMENTS.md](EXPERIMENTS.md), section 5): it balanced evenly
but cost throughput, so it is not the default.

**What it taught.** "No events" is a finding, not an absence of one: the first question is whether anything acted
on the object at all. And a fix that is written down but never re-run, like the removed port, is still an open
question.

## 11. The private-bucket script looked for the cluster in another project

**Impact.** After the assets bucket was made private, `scripts/06_workload_identity.sh` is the only way for the pods
to read it. Its first test run failed at its first step: `Kubernetes Engine API has not been used in project`,
naming a different project on the same Google account.

**Cause.** `scripts/env.sh` reads `PROJECT_ID`, but the `gcloud` commands in the scripts did not pass it, so every
one ran against whatever project `gcloud` defaulted to on the machine. `01_setup_gcp.sh` hid the problem by setting the default as its first step, and `07_incluster.sh`
passed `--project` itself; `06` did neither.

**Fix.** `env.sh` now exports `CLOUDSDK_CORE_PROJECT=$PROJECT_ID`, so every script that sources it uses that
project whatever the default is, without changing the default. Later runs found three smaller faults, all
fixed:

- The node pool's name was fixed to `default-pool`, while `terraform/` calls it `main`. It is now `NODE_POOL`.
- The script's last line read a variable that only exists in the ConfigMap, so under `set -u` it failed after the
  work had succeeded. The second run reached a Ready pod reading the private bucket, but exited 1.
- The third run failed when it granted the bucket role to the service account it had created moments before: IAM
  is eventually consistent, and the new account was not yet visible to it. Both bindings now retry for up to two
  minutes.

The fourth run exited 0, and its pod read the private bucket and answered queries
([RUNBOOK.md](RUNBOOK.md#the-assets-bucket-is-private)).

**What it taught.** A script that works on its author's machine has been tested against that machine's defaults,
not against its own inputs. Running it from a fresh cluster, rather than the one it grew up with, is what found all
four faults. It also showed that a test run must collect its evidence whatever the script's exit code: the second
run had done its work before failing, and only what was captured before the cluster was deleted could show it.

## 12. An eight-pod run never started, and its evidence went with the cluster

**What happened.** The shared-cache experiment ran four configurations in turn on one cluster with three service
nodes. After the two four-pod runs, the rolling restart to eight pods stayed at one updated pod until its 10-minute
timeout. The script exited, the teardown deleted the cluster, and the eight-pod pair produced no data.

**Cause, likely but not confirmed.** Room on the nodes. Three `e2-standard-4` nodes had held eight 1 vCPU pods in
the earlier eight-pod runs. This time they also held the Redis pod (half a core), and a rolling restart with
`maxSurge: 1` needs a ninth pod's worth of room. The events that would show a `FailedScheduling` were not saved:
the script saved evidence only after a load test, not when the rollout before it failed.

**Fix.** `scripts/10_shared_cache.sh` now saves the pods, events and `kubectl describe` output when a rollout does
not finish. The eight-pod pair ran again on a new cluster with four service nodes and started normally, which fits
the cause above without proving it. The extra node took the cluster to the project's limit of 24 E2 vCPUs,
checked before the run.

**What it taught.** The same lesson as entry 11, one step earlier: evidence has to be collected on every way out of
a script, including a failure before the measurement starts. An added component needs its share of the capacity
plan, including the headroom a rolling update borrows.
