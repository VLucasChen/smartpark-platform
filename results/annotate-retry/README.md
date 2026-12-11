# A retry for picture requests that joined a failed drawing, GKE, 11 December 2026

Raw output of `scripts/10_shared_cache.sh`, written up in [docs/EXPERIMENTS.md](../../docs/EXPERIMENTS.md),
section 8. The question: with single-flight on pictures ([`../annotate-lock/`](../annotate-lock/)), every request
that joined a drawing also gets its failure, so one failed camera fetch fails all of them. If a joined request
tries once more when the drawing it joined fails at the camera, how many picture 502s go, and at what cost?

| Folder | Image | Pods | Load (users) | Redis | Pictures |
|---|---|---|---|---|---|
| `locked8/` | `v16` | 8 | 400 to 4,000 by 200 | used | the shared lock and single-flight, as in `../annotate-lock/locked8/` |
| `retry8/` | `v17` | 8 | 400 to 4,000 by 200 | used | the same, and a joined request retries once after a camera error |

**Setup.** As in `../annotate-lock/`: one GKE cluster with four `e2-standard-4` service nodes and two tainted
`e2-standard-4` nodes for Locust (5 workers), the project's model through Workload Identity, the settings in
`k8s/configmap.yaml`, Redis from `k8s/experiments/redis.yaml`. `v17` differs from `v16` only in `annotate` in
`app/services/parking.py` and its `annotate_retried` counter: a request that joined a drawing and got a
`CameraError` from it goes round once more, and those retrying at the same time join one new drawing. The ramp goes to 4,000 users, because `v16` had passed
at 3,000, the top of the earlier ramp. The two runs differ only in the image:
`TAG=v16 LOCK_TAG=v16 RETRY_TAG=v17 ONLY="locked8 retry8" MAX8=4000 OUT=results/annotate-retry`. Each starts from restarted pods and an emptied Redis, and
`images.txt` records the image each pod ran. The cluster had a Cloud Scheduler job set to delete it 135 minutes
after it came up.

`results_table.md` and the plots in each folder come from
`RESULTS_DIR=<folder> DROP_FIRST_STEP=1 python scripts/plot_results.py`. Both folders pass
`RESULTS_DIR=<folder> STEP_SECONDS=120 python scripts/validate_results.py`. `summary.txt` comes from
`python results/annotate-retry/summarise.py`.

## Failures

| | `locked8` (no retry) | `retry8` (retry) |
|---|---|---|
| Picture requests | 277,126 | 262,723 |
| Picture 502s | 9,103 | **4,927** |
| Picture 502s per 1,000 picture requests | 32.8 | **18.8** |
| Ranking 502s | 434 | 403 |
| All failures, whole run | 9,546 (0.63%) | 5,330 (0.37%) |
| Joined requests that retried | | 8,906 |
| 503s (shed) / pods restarted | 0 / 0 | 0 / 0 |

- **The retry removed about 43% of the picture 502s per picture request**, from 32.8 to 18.8 per 1,000. Ranking
  502s, which it does not touch, were about the same. The rest are requests whose retry failed too, and requests
  that drew the picture themselves, which do not retry; no counter separates the two. The `warnings_*.log` files
  hold only about each pod's last 15 s to 3 min of log (older lines had been rotated away), so their `camera error`
  counts are not totals.

## Capacity

| Users | `locked8` | `retry8` |
|---|---|---|
| 1,000 | 0.00% / 308 ms | 0.00% / 400 ms |
| 2,000 | 0.12% / 1,134 ms | 0.06% / 1,162 ms |
| 2,600 | 0.41% / 1,569 ms | 0.12% / 1,920 ms |
| 3,000 | 0.89% / 2,015 ms | 0.43% / 2,367 ms |
| 3,200 | 0.71% / 2,176 ms | 0.34% / 2,545 ms |
| 3,400 | **1.25%** / 2,438 ms | 0.42% / 2,443 ms |
| 3,600 | 0.98% / 2,428 ms | 0.94% / 2,447 ms |
| 3,800 | 1.60% / 2,427 ms | 0.83% / 3,190 ms |
| 4,000 | 1.35% / 2,832 ms | **1.21%** / 3,100 ms |

(Failure rate / average latency per step, as `plot_results.py` measures it.)

| | `locked8` | `retry8` |
|---|---|---|
| Highest step meeting the service level | 3,600 (3,400 missed at 1.25%) | 3,800 |
| First failing step | 3,400 | 4,000 |
| Peak goodput | 861 req/s at 3,800 users | 806 req/s at 3,600 users |

- **`v16` found its limit this time**: 3,200 users up to the first failing step, 3,600 by the rule. That fits
  `../annotate-lock/locked8/`, which passed at 3,000, the top of its ramp.
- **With the retry, every step to 3,800 passed.** That is one to three steps more than without it, depending on
  the reading. The failure rate in each step is what moved, which is what the retry changes. A difference of a
  step or two is within the noise of one run (see `../shared-cache/`), so this is not a measured capacity gain.
- **Peak goodput did not rise.** It was 861 req/s without the retry and 806 with it.

## What the retry costs

From `summary.txt`. The detector counters are each pod's totals, read every 120 s. In `locked8` some samples
were missed under load, and five pods' last samples came 245 to 429 s before the end of the run, so
`summarise.py` divides the counts by the requests over the same window (Locust's, split evenly over the pods):
88% of `locked8`'s requests and all of `retry8`'s. The detection ratios are estimates on that basis, and rough:
the pods did not share the load evenly, and each sample's time is the start of its sampling round, up to about
30 s early. Cutting both runs at the same points gives `retry8` 12% to 16% more detection per request, for
rankings as much as for pictures, though the retry only touches pictures. A difference of that size is within
what this method can resolve.

| | `locked8` | `retry8` |
|---|---|---|
| Images run by the detector, per 1,000 requests | 3.2 | 3.4 |
| Picture images per 1,000 picture requests | 8.5 | 9.4 |
| Ranking images per 1,000 ranking requests | 2.3 | 2.4 |
| Picture latency, average / 95th percentile, whole run | 799 ms / 4.5 s | 1,019 ms / 6.2 s |
| Ranking latency, average, whole run | 1,683 ms | 1,872 ms |

- **A little more detection, too little to measure here.** A successful retry draws the picture again, so some
  extra detection is expected. The estimates above put it at 6% to 16% per request depending on where the runs
  are cut, with rankings, which the retry does not touch, moving by as much. Pictures stayed about half of the
  detector's work (48% and 50%).
- **Picture requests were slower.** A retried request waits for a second camera fetch, which can take up to the
  5 s camera timeout, so the picture's 95th percentile rose from 4.5 to 6.2 s. Ranking latency also rose, by
  about a tenth. Both were within the service level at every step to 3,800.

## Limits

- One run per configuration, eight pods only.
- The camera failures here come from each pod fetching its simulated cameras from itself under load, the
  weakness in [docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md). Real cameras would fail differently: a camera
  that is down for longer gains nothing from a retry, and a retry would add a second wait.

## Cost

Six `e2-standard-4` nodes, with cluster creation from 06:10 to the end of teardown at 08:05 UTC, just under two
hours, roughly **AUD 3.3** at the rate in [docs/EXPERIMENTS.md](../../docs/EXPERIMENTS.md#cost) (about AUD 1.73 an
hour), not read from a bill. Building `v17` with Cloud Build took about four minutes. The leftover check after
teardown found nothing but the project's default service account.
