# Shared detection cache on GKE, 10 December 2026

Raw output of `scripts/10_shared_cache.sh`, written up in [docs/EXPERIMENTS.md](../../docs/EXPERIMENTS.md),
section 6. The question: with a Redis cache shared by the pods (`app/services/shared_cache.py`), do four and
eight pods carry more users at the service level than without it? The mechanism itself was checked first on a
laptop, in [`../shared-cache-local/`](../shared-cache-local/).

| Folder | Pods | Load (users) | Redis | Service nodes |
|---|---|---|---|---|
| `local4/` | 4 | 200 to 800 by 100 | running, not used | 3 |
| `shared4/` | 4 | 200 to 1,600 by 100 | used | 3 |
| `local8/` | 8 | 400 to 2,000 by 200 | running, not used | 4 |
| `shared8/` | 8 | 400 to 3,000 by 200 | used | 4 |

**Setup.** One GKE cluster per pair, in the same zone, with `e2-standard-4` service nodes and two tainted
`e2-standard-4` nodes for Locust (5 workers), image `v15`. The project's model, read from the private bucket
through Workload Identity (`scripts/06_workload_identity.sh`). The deployed settings from `k8s/configmap.yaml`
(1 vCPU per pod, 20 car parks, 60 s TTL). Redis from `k8s/experiments/redis.yaml`: one pod, 500m CPU, no
persistence. The ramps are those behind the published capacities (`../liveness/pods4/` and `../liveness/pods8/`),
120 s per step. The shared runs go higher, in case sharing moved the capacity past the old ramp's top. Every
configuration starts from restarted pods and an emptied Redis. Within a pair, the two runs differ in
`SMARTPARK_REDIS_URL` and in how high the ramp goes.

The clusters were made by a wrapper that is not in the repository, because it holds the project ID. It does
what `scripts/07_incluster.sh cluster` does, plus `--workload-pool` and `--workload-metadata=GKE_METADATA`, and
a Cloud Scheduler job that deletes the cluster at a fixed time. It then runs `06_workload_identity.sh` and this
experiment, and deletes everything it made on exit.

The first cluster had three service nodes and ran all four configurations in turn. `local8` never started: the
rolling restart to eight pods stayed at one updated pod until its 10-minute timeout. The likely cause is room.
Three nodes hold eight 1 vCPU pods, but not the extra pod that a rolling restart adds once Redis takes half a
core. This was not confirmed, because the events were not saved before the cluster was deleted. The script now
saves them when a rollout fails. The eight-pod pair ran again on a new cluster with four service nodes.

`results_table.md` and the plots in each folder come from
`RESULTS_DIR=<folder> DROP_FIRST_STEP=1 python scripts/plot_results.py`. Every folder passes
`RESULTS_DIR=<folder> STEP_SECONDS=120 python scripts/validate_results.py`. `summary.txt` comes from
`python results/shared-cache/summarise.py`.

## Capacity

The service level is the one used throughout: failures at most 1% and average latency at most 4 s, over the
last two-thirds of a step. Each figure is the highest step that meets it, as `plot_results.py` reports it.

| | 4 pods, no sharing | 4 pods, shared | 8 pods, no sharing | 8 pods, shared |
|---|---|---|---|---|
| Highest step meeting the service level | 600 | **1,300** | 1,000 | **1,600** |
| Average latency there | 1,288 ms | 3,028 ms | 2,245 ms | 1,058 ms |
| Failure rate there | 0.3% | 0.4% | 0.8% | 0.2% |
| Goodput there | 182 req/s | 253 req/s | 237 req/s | 536 req/s |
| Peak goodput, at any step | 196 req/s at 500 users | 296 req/s at 1,000 users | 324 req/s at 2,000 users | 536 req/s at 1,600 users |

Per step, as `plot_results.py` measures it (failure rate / average latency):

| Users | `local4` | `shared4` |
|---|---|---|
| 300 | 0.00% / 160 ms | 0.00% / 28 ms |
| 400 | 0.00% / 282 ms | 0.00% / 114 ms |
| 500 | 0.09% / 640 ms | 0.00% / 75 ms |
| 600 | 0.33% / 1,288 ms | 0.00% / 325 ms |
| 700 | **1.74%** / 2,193 ms | 0.00% / 396 ms |
| 800 | 4.37% / 2,521 ms | 0.49% / 806 ms |
| 900 to 1,300 | | 0.03% to 0.49% / 1,539 to 3,546 ms |
| 1,400 | | **4.13%** / 2,891 ms |

| Users | `local8` | `shared8` |
|---|---|---|
| 600 | 0.00% / 499 ms | 0.00% / 67 ms |
| 800 | 0.09% / 1,344 ms | 0.00% / 130 ms |
| 1,000 | 0.78% / 2,245 ms | 0.00% / 355 ms |
| 1,200 | **2.42%** / 2,570 ms | 0.01% / 723 ms |
| 1,400 | 6.70% / 3,082 ms | **1.03%** / 1,798 ms |
| 1,600 | 4.96% / 4,127 ms | 0.20% / 1,058 ms |
| 1,800 | 8.92% / 4,282 ms | 1.05% / 4,056 ms |
| 2,000 and up | 13.43% at 2,000 | 1.10% to 4.15% |

- **Four pods: 600 to 1,300 users, 2.2 times.** Every step up to 1,300 met the service level, and the next
  failed clearly.
- **Eight pods: 1,000 to 1,600 users by the rule above, 1.6 times; 1,200 if the first failing step is the
  limit.** The 1,400 step missed by 0.03 points (1.03%), and 1,600 then passed. Read conservatively, sharing
  carried 1.2 times the users at eight pods. Peak goodput rose 1.66 times, from 324 to 536 req/s.
- **The baselines.** `local8` matches the published eight-pod capacity of 1,000 users. `local4` carried 600,
  where the published four-pod run (`../liveness/pods4/`, same ramp) carried 700. The 700 step failed here at
  1.74%. The two runs also differ in image (`v15` against `v13`) and cluster, so the gap is not isolated, but it
  means a one-step difference is not a safe result. That is why each comparison here is made within a pair, on
  one cluster on one day, and not against the published numbers.

## Detection work

From `summary.txt`. Images are the detector's own counter, read from each pod at its last sample. That sample
came 12 s before the end of the Locust run in `shared4` and after it in the other three, so `shared4` undercounts
by a few seconds of work at most. The split between rankings and pictures uses the pods' `annotate_inferences`
counter, the images run for `/api/annotate-carpark`.

| | 4 pods, no sharing | 4 pods, shared | 8 pods, no sharing | 8 pods, shared |
|---|---|---|---|---|
| Requests, whole run | 156,912 | 455,368 | 325,584 | 762,293 |
| Images run by the detector | 4,757 | 5,441 | 10,821 | 8,468 |
| Images per 1,000 requests | 30.3 | **11.9** | 33.2 | **11.1** |
| Ranking images per 1,000 `find-carparks` requests | 11.3 | 3.3 | 12.2 | 2.5 |
| Picture images per 1,000 `annotate-carpark` requests | 122.0 | 53.0 | 134.9 | 51.5 |
| Pictures, share of the images run | 73% | **80%** | 73% | **84%** |
| Locks won / waits that ended in another pod's result | | 475 / 880 | | 287 / 1,429 |
| Waits that gave up and detected locally | | 158 | | 174 |
| Redis calls that failed / times a pod went to its local caches for 5 s | | 306 / 46 | | 937 / 79 |
| Redis CPU, highest sample | | 24m of 500m | | 19m of 500m |
| Redis memory, peak | | 12.2 MiB | | 11.7 MiB |

- **Detection per request fell 2.5 to 3 times, unevenly.** For rankings it fell 3.4 to 4.9 times: one pod takes
  the lock and detects, and the others wait for its result. For pictures it fell only 2.3 to 2.6 times, and
  pictures became 80% to 84% of the remaining work. That is a gap in the design, not noise: `annotate` read a
  picture from Redis but took no lock, so when the picture was not there for it (for example because it expired,
  its upload failed, or the pod was in a Redis back-off), each pod that was asked drew its own, and so did each
  concurrent request on one pod. Which of these
  dominated was not measured. The laptop check, at much lighter load,
  ran only 9 picture images and did not show it. The fix, the same lock for pictures with single-flight on each pod,
  was added after these runs (`annotate` in `app/services/parking.py`) and measured in [`../annotate-lock/`](../annotate-lock/). The shared runs did more work in total only because they carried two to three times the requests.
- **Redis was nowhere near a limit.** Under 5% of its CPU limit and about 6% of its memory cap, with nothing
  evicted.
- **The Redis failures point at the pods, not Redis.** A pod logs a warning when a failure starts its 5 s
  back-off, and further failures inside it are only counted. Every one in the saved logs (46 and 79) is a 250 ms client
  timeout (`network:TimeoutError`, mostly on `get_annotated`), at loads where the pods were at their 1 vCPU limit
  and Redis was below 5% of its own. The likely reading is that a pod whose event loop is busy with inference
  cannot read Redis's reply in time; this was not isolated. During the back-off a pod uses its own caches, which
  is the designed fallback. A failed Redis call is not passed on to the request (the unit tests cover this),
  but the logs cannot rule out that the extra local detection slowed some requests.

## Failures that were not shedding

| | `local4` | `shared4` | `local8` | `shared8` |
|---|---|---|---|---|
| 503 (load shed) | 2,367 | 6,089 | 18,863 | 7,744 |
| 502 | 0 | 363 | 264 | 3,121 |
| No response | 0 | 5 | 0 | 12 |

The 502s are camera fetches that failed. In this deployment each pod serves its simulated cameras to itself
over HTTP (`SMARTPARK_CAMERA_BASE_URL` is `127.0.0.1`), with a 5 s timeout, and a pod at its CPU limit cannot
answer itself in time. The pods logged them as `camera error` and `photo failed` with `camera ... unreachable`.
That is the weakness already listed in [docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md), not something sharing
introduced. The shared runs reached it more often because they were driven much harder. Locust does not record
which step each failure came from, so how many fell inside the capacity steps is not known; the failure rate of
those steps, all failures included, is in the tables above.

The saved logs also hold `peer unreachable` warnings: 4,797 in `shared4`, 8,152 in `local8` and 18,696 in `shared8`.
These come from the active-users query, which asks every pod and gives up after 1.5 s. `shared8` also logged 104
`peer discovery failed`, a DNS lookup failing under the same load. Both are about the operator query, not the
cache. No pod restarted in any run (`restarts.txt`).

The saved logs (`warnings_*.log`, from `kubectl logs` at the end of each run) are not complete: older lines had
been rotated away, and they reach back only the last four to five minutes of the three runs with warnings. All
the log counts above are counts in those files, not totals for the run.

## Limits

- One run per configuration. The `local4` baseline differs from the published four-pod run by a step, so a
  difference of one step in either pair is within the noise.
- One Redis pod, no replica. If it is lost, the pods fall back to their own caches, which the laptop check
  measured, but it was not tested on GKE.
- The four-pod pair ran on three service nodes and the eight-pod pair on four, so the two pairs are not
  comparable with each other, only within themselves.
