# When the service misbehaves: how I debug it

A short playbook for this service, built from the signals it actually exposes and the order in which the problems in
[POSTMORTEMS.md](POSTMORTEMS.md) were worked out. It is not an on-call history: nobody was paged, and every incident here
was found in testing. Commands that need a cluster assume the deployment in [RUNBOOK.md](RUNBOOK.md).

## The order I work in

1. **Is it the service, the pod, or the load?** Decide this before reading any code.
2. **Read the symptom as a status code.** The service uses a different code for each kind of failure, on purpose.
3. **Look at one pod, not the average.** Pods differ (a restart resets caches), and the Service load-balances per connection.
4. **Check what the process is doing, not what it was told.** Configuration and logs say what was intended.
5. **Collect evidence before changing or destroying anything.** Postmortem 7 is what happens otherwise.

## 1. Read the status code

| You see | It means | First look |
|---|---|---|
| `503` with `Retry-After: 1` | Admission control shed the request (32 in flight on this pod). Deliberate. | `requests_shed` and `in_flight` in `/api/ops/stats`; is the pod at its CPU limit? |
| `504` with `Retry-After: 5` | A request ran past 60 s. | `avg_inference_ms`, whether CPU is throttled, whether the batch is large |
| `404` | Unknown car park. A client mistake. | The `carpark_id` in the error body |
| `422` | Request failed validation. | The `errors` list in the body |
| `500` | An unhandled exception. | Search the logs for the error's `request_id` |
| `502` with a SmartPark error body and a `request_id` | The service answered: the simulated camera or its frame failed, which happens when a pod is overloaded. | The `request_id` in the logs; `requests_shed` and CPU throttling |
| `HTTP 0`, `Connection refused`, or a `502` with no SmartPark error body and no matching log line | **Not sent by the service.** The pod or the path to it is gone. | `kubectl get pods` (restarts), `kubectl describe pod` |
| `/readyz` 503 `starting` | Warm-up not finished. Normal for a new pod. | Wait; check the init container if it never ends |
| `/readyz` 503 `degraded` | Inference failed, or has made no progress for 60 s. | Postmortem 4; the `readiness probe has not completed` log line |

The split between responses the service chooses (`503`, `504`, and a `502` with its error body) and failures it cannot
send (connection refused, `HTTP 0`, a proxy's own `502`) is the single most useful distinction. The first means
"working as designed, overloaded". The second means something is broken or restarting. In the in-cluster runs, only the second kind led to the open question in postmortem 7.

## 2. Follow one request

Every API error carries a `request_id` in the body and in the `x-request-id` header, and the same id is written to the
server log.

```bash
kubectl logs -l app=smartpark --max-log-requests 8 | grep <request_id>
```

The logs are JSON, one line per event, from every pod. The id tells you which pod handled it, so the next steps are on
that pod.

## 3. Look at one pod

```bash
kubectl get pods -l app=smartpark -o wide     # RESTARTS and AGE: did a pod restart? which node?
kubectl top pods -l app=smartpark             # CPU and memory against the limit
kubectl describe pod <pod>                    # Last State, probe failures, OOMKilled, events
kubectl exec <pod> -c api -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/api/ops/stats').read().decode())"
```

`/api/ops/stats` is per pod and answers most of the next questions:

| Field | What it tells you |
|---|---|
| `uptime_seconds` | A small number on one pod means it restarted |
| `detector.in_flight` | Work in progress on this pod right now |
| `detector.avg_inference_ms` | Wall-clock time per image, averaged since the pod started. It includes waiting for the CPU, so it rises with load: on the fixed build it was 434 to 521 ms with one pod and a median of 820 ms (up to 939) with four, against 350 ms for one image on an idle pod |
| `detection_cache`, `user_cache`, `annotation_cache` | Hit rates. A cold pod has low ones, which explains latency right after a restart |
| `pending_single_flight` | Detector runs shared between concurrent requests |
| `admitted`, `requests_shed` | Admission control state |

`/api/ops/requests?limit=50` lists the pod's most recent requests with path, status and latency, which is enough to see
whether one car park or one user is responsible.

## 4. Questions I ask in each situation

**Latency is high but nothing fails.**
Look at CPU, `in_flight` and cache hit rates first: a pod at its CPU limit with a cold cache is simply busy, and
`avg_inference_ms` doubles under load on a healthy pod, so a high value alone proves little. Suspect the thread count
when inference is slow on a pod that is *not* busy, because that exact fault produced 2.17 times slower inference and
was invisible in the configuration. Two checks settle it: the `warmup complete` log line prints the thread count
actually in force, and the throttling counters (the `nr_throttled` and `throttled_usec` lines in the container's
`cpu.stat`) climb fast when threads exceed the quota: 4 threads on a 1 vCPU quota gave 287 throttle events, 1 thread 14.

**Requests are shed (`503`) and the pod is healthy.**
That is the admission limit doing its job. Ask whether it is the right level of load for the capacity (about 200 users
per pod at the service level in [EXPERIMENTS.md](EXPERIMENTS.md)), and whether the autoscaler is reacting
(`kubectl get hpa smartpark-api -w`). Shedding while CPU is low would be a bug: that is how postmortem 2 looked.

**A pod keeps leaving the Service.**
Read readiness before liveness. Readiness failing means "do not send traffic here", and a busy pod should not trip it
(postmortem 4). A pod being restarted means liveness failed or the container was killed; `describe pod` shows which, and
whether the last exit was 137 (out of memory, postmortem 6) or a probe kill. Capture this **before** the pod is replaced
or the cluster deleted.

**Numbers from a test do not make sense.**
Suspect the measurement before the service. Run `python scripts/validate_results.py`: it rejects merged runs, gaps,
overlapping runs and failures that are not HTTP responses, and flags points where the load generator may have been the
limit (postmortem 5). Then look at the per-pod data, not only the totals.

**Active users look too low.**
`/api/ops/active-users` merges the user ids from every pod through the headless Service. Check `pods_counted` and
`pods_unreachable` in the response: a count that omits a pod says so.

## 5. Before declaring it fixed

- Reproduce the failure first, with a limit small enough to reach (postmortem 2 passed at the production value).
- Change one thing and measure again with the same input.
- Add a test that fails on the old code, and run it against the old code to see it fail.
- Write down what was not established, and keep the evidence that could establish it. The restarts at four and eight
  pods stayed an open question until a rerun saved the cluster's events before deleting it (postmortem 7).
