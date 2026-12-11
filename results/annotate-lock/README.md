# Annotated pictures under the shared cache's lock, GKE, 11 December 2026

Raw output of `scripts/10_shared_cache.sh`, written up in [docs/EXPERIMENTS.md](../../docs/EXPERIMENTS.md),
section 7. The question: the shared-cache runs in [`../shared-cache/`](../shared-cache/) found that pictures
(`/api/annotate-carpark`) took no lock and were 80% to 84% of the detection left. Once pictures take the same
lock as rankings, with single-flight on each pod, how much more do eight pods carry?

| Folder | Image | Pods | Load (users) | Redis | Pictures |
|---|---|---|---|---|---|
| `shared8/` | `v15` | 8 | 400 to 3,000 by 200 | used | read from Redis, no lock (as in `../shared-cache/shared8/`) |
| `locked8/` | `v16` | 8 | 400 to 3,000 by 200 | used | the same lock as rankings, single-flight on each pod |

**Setup.** One GKE cluster, as for the eight-pod pair in `../shared-cache/`: four `e2-standard-4` service nodes,
two tainted `e2-standard-4` nodes for Locust (5 workers), the project's model through Workload Identity, the
settings in `k8s/configmap.yaml`, Redis from `k8s/experiments/redis.yaml`. `v15` is the image of the earlier runs.
`v16` adds only the picture path (`annotate` and `_draw` in `app/services/parking.py`, `wait_for_annotated` in
`app/services/shared_cache.py`, and their counters); it is the code here without the retry of
[`../annotate-retry/`](../annotate-retry/) (the `except CameraError` branch in `annotate`). The two runs differ only
in the image: `TAG=v15 LOCK_TAG=v16 ONLY="shared8 locked8" OUT=results/annotate-lock`. Each starts from restarted pods and an emptied Redis.
`images.txt` in each folder records the image every pod was running at the end. The cluster was made and deleted
by the same wrapper as before, with a Cloud Scheduler job set to delete it two hours after it came up.

`results_table.md` and the plots in each folder come from
`RESULTS_DIR=<folder> DROP_FIRST_STEP=1 python scripts/plot_results.py`. Both folders pass
`RESULTS_DIR=<folder> STEP_SECONDS=120 python scripts/validate_results.py`. `summary.txt` comes from
`python results/annotate-lock/summarise.py`.

## Capacity

The service level is the one used throughout: failures at most 1% and average latency at most 4 s, over the
last two-thirds of a step.

| | `shared8` (no lock on pictures) | `locked8` (lock on pictures) |
|---|---|---|
| Highest step meeting the service level | 1,600 | **3,000, the top of the ramp** (2,800 missed at 1.11%) |
| Average latency there | 1,067 ms | 2,064 ms |
| Failure rate there | 0.2% | 0.8% |
| Goodput there | 519 req/s | 725 req/s |
| 503s (load shed), whole run | 10,678 | **0** |
| Pods restarted | 7 of 8, at 2,800 to 3,000 users | none |

Per step, as `plot_results.py` measures it (failure rate / average latency):

| Users | `shared8` | `locked8` |
|---|---|---|
| 600 | 0.00% / 64 ms | 0.00% / 56 ms |
| 1,000 | 0.00% / 467 ms | 0.00% / 248 ms |
| 1,400 | 0.34% / 877 ms | 0.00% / 549 ms |
| 1,600 | 0.23% / 1,067 ms | 0.03% / 1,216 ms |
| 1,800 | **2.43%** / 2,907 ms | 0.14% / 1,135 ms |
| 2,000 | 1.71% / 2,989 ms | 0.31% / 1,385 ms |
| 2,200 | 1.44% / 3,178 ms | 0.45% / 1,447 ms |
| 2,400 | 3.18% / 4,515 ms | 0.33% / 1,403 ms |
| 2,600 | 2.34% / 3,357 ms | 0.62% / 2,006 ms |
| 2,800 | 4.78% / 3,189 ms | **1.11%** / 1,840 ms |
| 3,000 | 5.37% / 4,359 ms | 0.80% / 2,064 ms |

- **The baseline repeated.** `shared8` met the service level up to 1,600 users, the same as `../shared-cache/shared8/`
  on another cluster a day earlier, and this time every step up to it passed.
- **With the lock: at least 2,600 users, and 3,000 by the rule.** Every step to 2,600 passed. 2,800 missed by 0.11
  points, and 3,000, the top of the ramp, passed. Up to the first failing step, that is 1.6 times the users of
  `shared8`; by the rule, at least about 1.9 times. 3,000 is a lower bound: the ramp stopped
  there, and `validate_results.py` marks the run as at the limit of the load Locust offered, so the service's own
  limit was not reached. Peak goodput rose 1.4 times, from 519 to 725 req/s.
- **No pod shed load or restarted with the lock.** Without it, seven of the eight pods failed their liveness
  probe and were restarted, between 02:34 and 02:39 UTC (from `events.txt`): one at the very end of the 2,800 step
  and six in the 3,000 step, which ran from 02:34:50 to 02:38:47. That was well past the run's capacity, and with
  the relaxed probe of `docs/EXPERIMENTS.md` section 4. Single liveness failures, which do not restart a pod,
  began at about 1,400 to 1,600 users. The earlier `shared8` restarted none at the same load, so one run cannot
  show how often this happens.

## Detection work

From `summary.txt`. The detector counters are each pod's own totals, read every 120 s, and they do not cover
the whole run. Under load some samples were missed, so in `locked8` three pods' last samples came 275 to 440 s
before the end. In `shared8` the seven restarted containers lost what they did after their last sample, about 125 to
430 s before they were killed. `summarise.py` therefore divides each container's counts by the requests over the
same window (from its start to its last sample, Locust's requests split evenly over the pods). The windows hold
84% of `shared8`'s requests and 88% of `locked8`'s. The ratios are estimates on that basis, and rough ones: the
pods did not share the load evenly (their own request counts differed by up to a third within a step), and each
sample's time is the start of its sampling round, up to about 30 s before the pod was read. Cutting both runs at
the same points gives 5.1 to 5.6 times for pictures and 2.9 to 3.0 times overall, so the factors below hold;
the counts are those inside the windows.

| | `shared8` | `locked8` |
|---|---|---|
| Requests, whole run | 745,993 | 984,712 |
| Images run by the detector, in the windows | 6,718 | 3,192 |
| Images per 1,000 requests | 10.8 | **3.7** |
| Ranking images per 1,000 `find-carparks` requests | 2.6 | 2.7 |
| Picture images per 1,000 `annotate-carpark` requests | 49.2 | **9.6** |
| Pictures, share of the images run | 83% | **47%** |
| Joins of a picture already being drawn on the same pod | | 10,079 (65 per 1,000 picture requests) |
| Picture waits that ended in another pod's picture / gave up | | 826 / 328 |
| Redis CPU, highest sample | 19m of 500m | 25m of 500m |

- **The lock did what it was for.** Picture detection per request fell about 5 times, total detection per
  request about 2.9 times, and pictures went from 83% of the work left to 47%. Ranking work was about the same.
  Most of the saving was on each pod: 10,079 joins of a picture already being drawn on the same pod, against 826
  waits that ended in another pod's picture.
- **`shared8` agrees with the day before.** The same configuration in `../shared-cache/shared8/`, whose counters
  covered the whole run, ran 11.1 images per 1,000 requests and 51.5 picture images per 1,000 picture requests.
- **More requests on about a third of the detector work per request.** In `shared8` most pods were at their
  1 vCPU limit from about 1,200 users, in `locked8` from about 2,200 (about one `cpu.csv` sample per pod per step).
  The likely reading is that with the lock less of that CPU went on the detector and more on serving requests;
  this was not measured as a split.

## 502s: a camera failure is shared by every request waiting on it

| | `shared8` | `locked8` |
|---|---|---|
| 502, `annotate-carpark` | 2,773 (20.4 per 1,000 picture requests) | 3,978 (22.3 per 1,000) |
| 502, `find-carparks` | 1,008 (1.9 per 1,000 ranking requests) | 132 (0.2 per 1,000) |

The 502s are camera fetches that failed: each pod serves its simulated cameras to itself over HTTP with a 5 s
timeout, a weakness listed in [docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md). Per picture request they were
about the same in the two runs, while `locked8` carried a third more load. With single-flight, though, every
request that joined a drawing gets its failure as well as its result. These runs cannot show how many 502s that
added: the pods log one `camera error` per failed request, not per failed fetch, and the logs saved
(`warnings_*.log`, from `kubectl logs`) hold only about the last 15 s to 3 min of each pod's log (older lines had
been rotated away, and for the restarted pods `kubectl logs` returned only the new container's). A retry for joined requests was built next and measured in
[`../annotate-retry/`](../annotate-retry/). The 502s were inside the failure rates above, and every step to 2,600
stayed under 1% with them.

## Limits

- One run per configuration, on one cluster, and the ramp stopped before `locked8` reached its limit.
- Eight pods only. Four pods were not rerun with the lock.
- `shared8`'s restarts at 3,000 users were not seen in the earlier run at the same load, so how often they happen
  without the lock is not known.

## Cost

Six `e2-standard-4` nodes from about 01:56 to 03:27 UTC, plus cluster creation from 01:48, about an hour and
forty minutes, roughly **AUD 2.9** (about AUD 1.73 an hour for six nodes and the management fee) at the rate used in [docs/EXPERIMENTS.md](../../docs/EXPERIMENTS.md#cost), not read
from a bill. Building `v16` with Cloud Build took about four minutes. The leftover check after teardown found nothing but the
project's default service account.
