"""Runtime configuration.

Every value can be overridden with an environment variable prefixed with
``SMARTPARK_`` (e.g. ``SMARTPARK_NUM_CARPARKS=40``).  In Kubernetes these are
injected from a ConfigMap, locally from a ``.env`` file or the shell.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SMARTPARK_", env_file=".env", extra="ignore")

    # --- identity / logging ---
    service_name: str = "smartpark-api"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # --- car parks (configurable 10-99) ---
    num_carparks: int = Field(20, ge=10, le=99)

    # --- model / data (mounted at runtime, never baked into the image) ---
    model_path: str = "/models/model.pt"
    images_dir: str = "/data/images"
    detector_backend: Literal["yolo", "fake"] = "yolo"
    inference_workers: int = Field(1, ge=1, le=8)   # model instances / threads per pod
    torch_threads: int = Field(1, ge=1, le=16)      # intra-op threads, keep == CPU limit
    # Library default; the deployed value is set in k8s/configmap.yaml (448, measured).
    # Must be a multiple of the model's max stride (32) or ultralytics rounds it up.
    imgsz: int = 640
    # Maximum images sent to the model in a single forward pass. At imgsz 640 an unchunked
    # n=10 request (2n = 20 images) once exceeded the 1.5 GiB limit and the kernel killed the
    # container (exit 137), so the work is split and memory is bounded by the chunk
    # rather than by n. Measured in the running pod at imgsz 448, cold cache, n=10:
    #     chunk  4 -> 7.92 s, peak  821 MiB (53%)
    #     chunk  6 -> 7.94 s, peak  851 MiB (55%)
    #     chunk 10 -> 8.03 s, peak 1013 MiB (66%)
    #     chunk 20 -> 8.18 s, peak 1220 MiB (79%)
    # Larger chunks are slightly slower AND use far more memory, so there is nothing to
    # buy above 6. Re-derive this if the model, the image size or the limit changes.
    max_batch_size: int = Field(6, ge=1, le=32)
    # Chosen by a label-free criterion, since no ground truth is available: the true
    # number of free spaces does not depend on input resolution, so a well-placed
    # threshold should give the same count at imgsz 448 and 640. Mean disagreement over
    # four disjoint sets of 20 images:
    #     0.10 -> 1.33%   0.20 -> 0.41%   0.25 -> 0.29%
    #     0.30 -> 0.13%   0.40 -> 0.04%   0.50 -> 0.10%
    # 0.40 is a genuine minimum, not a degenerate one: the count falls only 2% across
    # the whole range (548 -> 537), so the threshold is not being pushed into a sparse
    # region where everything agrees because nothing is detected.
    conf_threshold: float = Field(0.40, ge=0.0, le=1.0)
    # Max inference jobs in flight before shedding with HTTP 503. Swept under a
    # deliberate overload (99 car parks, one pod, 40 users). Goodput barely moves
    # (10.9-11.9/s across 4..64), so this is not a throughput dial - it trades
    # rejections against latency:
    #      4 -> 212 rejected,  815 ms      16 ->  30 rejected, 1408 ms
    #      8 -> 226 rejected,  699 ms      32 ->   0 rejected, 1680 ms
    #                                      64 ->   0 rejected, 1444 ms
    # This project's service level is "failures <= 1% and average <= 4 s". At 16 the
    # failure rate is 3.0% and misses it; 32 meets both. Hence 32, not 16.
    inference_queue_limit: int = Field(32, ge=1)
    # Server-side deadline for a single core-API request. Without it a slow request
    # occupies a worker indefinitely. The worst legitimate request measured 8.6 s (cold
    # cache, n=10), so 60 s is ~7x that and only fires when something is wrong.
    # Swept under a deliberate overload (99 car parks, one pod), shorter is worse:
    #     10 s -> goodput 0.20/s (65 self-inflicted 504s, work thrown away near the end)
    #     30 s -> goodput 1.39/s
    #     60 s -> goodput 1.53/s (2 timeouts; failures are cheap 503s at the door)
    request_timeout_seconds: float = Field(60.0, ge=1)
    # How long a /readyz verdict is reused. A forward pass costs 500-900 ms and the probe
    # fires every 5 s, so probing on every check would spend 10-18% of a pod's capacity
    # proving it has capacity; at 30 s that falls to 2-3%. The refresh runs in the
    # background and never blocks the probe, because a blocking probe queues behind user
    # requests under overload, can miss the kubelet's 3 s timeout and mark a healthy-but-busy
    # pod NotReady. The cost is detection latency: a dead model is noticed after at most
    # this value + one refresh + failureThreshold x periodSeconds (3 x 5 s).
    readiness_probe_cache_seconds: float = Field(30.0, ge=0)

    # --- API behaviour ---
    max_n: int = Field(10, ge=1, le=49)             # hard cap on requested n
    # Per-car-park detection cache. Measured under 30 concurrent users for 90 s on a
    # 1-vCPU pod (e2-standard-4 node):
    #     TTL=10s  hit rate 47.0%   3.65 req/s   avg 5590 ms   3 shed
    #     TTL=30s  hit rate 91.7%  11.13 req/s   avg  604 ms   0 shed
    #     TTL=60s  hit rate 93.7%  11.81 req/s   avg  484 ms   0 shed
    # 60 s gives 3.2x the throughput and 91% lower latency than 10 s. Returns flatten
    # after 30 s (91.7% -> 93.7%), so 60 s sits just past the knee. Car park occupancy
    # changes over minutes, so 60 s of staleness is acceptable for this use case.
    cache_ttl_seconds: float = 60.0
    # Shorter than the detection cache on purpose: this caches a whole ranked response
    # for one (uuid, n) pair, so stale entries would pin a user to one answer. 5 s is
    # enough to absorb a user refreshing the app repeatedly.
    user_cache_ttl_seconds: float = 5.0
    # PSNR against a quality-95 render: 75 -> 34.47 dB, 80 -> 35.48 dB, 85 -> 37.64 dB,
    # 90 -> 38.57 dB. 80 is the cheapest setting above 35 dB, a conventional
    # near-transparent threshold (chosen by us, not a standard), and costs 282 KB of
    # base64 against 528 KB at quality 95.
    annotation_jpeg_quality: int = Field(80, ge=1, le=95)

    # --- camera simulation ---
    camera_mode: Literal["http", "local"] = "http"
    camera_base_url: str = "http://127.0.0.1:8000"
    camera_timeout_seconds: float = 5.0

    # --- connection lifetime (mitigates L4 connection pinning) ---
    # A `Service type: LoadBalancer` picks a backend once per TCP connection, so a
    # keep-alive client stays bound to one pod. Closing a connection after N requests
    # forces the client to reconnect, giving the load balancer a chance to rebalance.
    # 0 disables the behaviour (use when an L7 load balancer is in front).
    max_requests_per_connection: int = Field(0, ge=0)

    # --- shared detection cache (optional) ---
    # Empty: every pod keeps its own caches only, as in all the measurements before this setting
    # existed. Set (e.g. "redis://smartpark-redis:6379/0"): counts are shared through Redis, so each car
    # park is detected about once per TTL across all pods instead of once per pod. See
    # app/services/shared_cache.py. Redis is never required: if it is unreachable, pods fall back
    # to their own caches.
    redis_url: str = ""
    # Every Redis call is bounded by this. A healthy Redis answers in about a millisecond; a call
    # that takes longer is treated as Redis being down, so a slow Redis cannot slow requests down.
    redis_timeout_seconds: float = Field(0.25, gt=0)
    # How long one pod may hold the right to detect a car park. Longer than a batch takes under
    # load, so a slow owner keeps it; short enough that a pod that died holding it costs at most
    # this long.
    shared_lock_seconds: float = Field(20.0, gt=0)
    # How long a pod waits for another pod's count before detecting the car park itself.
    shared_wait_seconds: float = Field(15.0, ge=0)

    # --- ops ---
    request_log_size: int = 20000
    active_window_seconds: int = 30

    # The active-users count covers the whole platform, but the request log it is derived from is per
    # pod: the load balancer sends the operator's query to one replica, which has only seen its
    # own share of the traffic. The endpoint therefore asks every replica for its set of uuids
    # and merges them. Peers are found through a headless Service (k8s/service.yaml), which
    # resolves to the pod IPs; empty disables the fan-out and the answer is that pod's own view.
    peer_service: str = ""                          # e.g. "smartpark-api-peers.default.svc.cluster.local"
    peer_port: int = 8000
    peer_timeout_seconds: float = 1.5               # an operator query must not wait on a sick pod
    dashboard_window_seconds: int = 300


@lru_cache
def get_settings() -> Settings:
    return Settings()
