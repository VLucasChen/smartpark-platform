# Shared detection cache, checked locally in Docker, 10 December 2026

[docs/EXPERIMENTS.md](../../docs/EXPERIMENTS.md) (section 2) found that each pod ran the detector on every car
park whether it was alone or one of four: about 40% to 65% of a pod's CPU went on work its neighbours repeated.
`app/services/shared_cache.py` shares counts and annotated pictures through Redis so a car park is detected
once per TTL across all pods. This is a laptop check that the mechanism removes the duplicated work and that
losing Redis costs no requests. **It is not a capacity measurement**; that needs the GKE benchmark.

**Setup** (`run.sh`). The project's production image, three containers with the pod's CPU limit (1 CPU each),
the deployed settings from `k8s/configmap.yaml` (20 car parks, 60 s TTL, imgsz 448), one nginx proxy in front,
and Locust with the repository's task mix: 60 users, 1 to 3 s think time, 5 minutes per run. Each run starts
from new containers and an empty Redis.

- `local`: no Redis, the deployed design.
- `shared`: `SMARTPARK_REDIS_URL` set, one Redis 8.2 container.
- `outage`: as `shared`, but Redis is stopped at 100 s and started again at 200 s.

Run with `docker build -t smartpark-api:shared . && results/shared-cache-local/run.sh` from the repository root.

**Limits of this setup.**

- The public `yolov8n` stands in for the project's model, which is not public. It is much cheaper per image,
  so the containers were never CPU-bound, and the latencies and request rates here say nothing about capacity.
  Images inferred is the measure that does not depend on the model.
- The three containers share one laptop's cores, and the proxy balances requests, not connections, unlike the
  layer-4 Service on GKE.
- One run per case.
- At this light load almost no pictures were drawn twice (9 picture images in `shared`). Under GKE load they were,
  because the picture path took no lock at the time: see [`../shared-cache/`](../shared-cache/).

## Result (this folder, `summary.txt`)

| Run | Images inferred | for pictures | for rankings | Per container | Requests | Failed |
|---|---|---|---|---|---|---|
| `local` | 599 | 299 | 300 | 200, 200, 199 | 8,845 | 0 |
| `shared` | **108** | 9 | 99 | 47, 27, 34 | 8,860 | 0 |
| `outage` | 299 | 122 | 177 | 111, 93, 95 | 8,866 | 0 |

- **5.5 times less detection work.** 108 images is close to the floor for this load: 20 car parks, each detected
  once per 60 s, over 5 minutes, is about 100. Without sharing, each container did that work itself (300
  ranking images is 3 x 100), and drew every car park's picture on top.
- **Each car park was detected once.** 99 locks were won and 98 lookups waited for another container's
  result instead of running it again; none gave up waiting.
- **Losing Redis cost no requests.** While it was down the containers detected for themselves, which is why
  `outage` falls between the other two runs. They logged a WARNING each time a call failed after a back-off
  (`outage_warnings.log`, 8 lines, all `redis unavailable, using local caches only`), and no ERROR lines. This
  run does not show when they started using Redis again; the unit tests check that a pod resumes after its
  5 s back-off.

## How the design got here

The first two versions are kept, because the step between them is the useful part.

| Version | Folder | `shared` images | of which pictures |
|---|---|---|---|
| 1. Share counts only | `counts-only/` | 311 | 282 |
| 2. Also share pictures, drawn when someone asks | `images-on-demand/` | 284 | 195 |
| 3. Draw the picture in the same pass as the count | this folder | **108** | 9 |

1. Sharing only the counts cut ranking images from 300 to 29, but every container still drew every car park's
   picture for `/api/annotate-carpark`, so the total only halved.
2. Sharing pictures barely helped. A container that had a count from Redis but not the frame it came from had
   to take a new photo to draw one, and that photo made a newer count, which retired the picture the others had.
3. With Redis on, the container that detects a car park draws the picture in the same pass and publishes the
   count and the picture together, under one frame id. A picture is served only with the count of its own frame.

**Not explained.** In version 1's `outage` run each container logged one ERROR line; the harness did not keep
the text, and two later runs of the same case logged none. In version 2's `shared` run one
`/api/annotate-carpark` request returned 502, a camera fetch failing; the warnings were not kept either. Neither
appeared in version 3, which keeps every WARNING and ERROR line.
