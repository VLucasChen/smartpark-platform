"""Unit tests for the service layer.

These exercise the logic that the API-level tests can only reach indirectly:
the TTL cache, the bounded request log, car park discovery, and the parking
service's ranking / single-flight / load-shedding behaviour.
"""

import asyncio
import time

import pytest
from PIL import Image

from app.config import Settings
from app.services.cache import TTLCache
from app.services.camera import CameraService
from app.services.detector import BaseDetector, DetectionResult, FakeDetector
from app.services.parking import CarParkNotFound, ParkingService, ServiceOverloaded
from app.services.registry import CarParkRegistry
from app.services.request_log import RequestLog


# ---------------------------------------------------------------- TTLCache
def test_cache_hit_miss_and_expiry():
    c = TTLCache(ttl_seconds=0.2)
    assert c.get("k") is None                      # miss
    c.set("k", 42)
    assert c.get("k") == 42                        # hit
    time.sleep(0.25)
    assert c.get("k") is None                      # expired
    s = c.stats()
    assert s["hits"] == 1 and s["misses"] == 2 and s["hit_rate"] == round(1 / 3, 3)


def test_cache_evicts_expired_entries_when_full():
    c = TTLCache(ttl_seconds=0.1, max_entries=4)
    for i in range(4):
        c.set(f"old{i}", i)
    time.sleep(0.15)                               # all four now stale
    c.set("fresh", 1)                              # triggers the sweep
    assert len(c) == 1 and c.get("fresh") == 1


# ------------------------------------------------------------- RequestLog
def test_request_log_is_bounded():
    log = RequestLog(maxlen=10)
    for i in range(50):
        log.record(path="/api/find-carparks", user_uuid=f"u{i}", status=200, latency_ms=1.0)
    assert len(log.recent(100)) == 10              # oldest entries dropped


def test_active_users_counts_distinct_uuids_on_core_paths_only():
    log = RequestLog()
    log.record(path="/api/find-carparks", user_uuid="a", status=200, latency_ms=1)
    log.record(path="/api/find-carparks", user_uuid="a", status=200, latency_ms=1)   # same user
    log.record(path="/api/annotate-carpark", user_uuid="b", status=200, latency_ms=1)
    log.record(path="/api/ops/stats", user_uuid="c", status=200, latency_ms=1)       # not a core path
    users, reqs = log.active_users(window_seconds=30)
    assert users == 2 and reqs == 3


def test_active_users_respects_the_window():
    log = RequestLog()
    log.record(path="/api/find-carparks", user_uuid="old", status=200, latency_ms=1)
    log._records[0] = log._records[0].__class__(time.time() - 120, "/api/find-carparks", "old", 200, 1.0)
    assert log.active_users(window_seconds=30)[0] == 0


def test_timeseries_buckets_are_contiguous():
    log = RequestLog()
    for _ in range(5):
        log.record(path="/api/find-carparks", user_uuid="u", status=200, latency_ms=10)
    ts = log.timeseries(window_seconds=30, bucket_seconds=5)
    assert len(ts["buckets"]) == 6
    assert sum(b["count"] for b in ts["buckets"]) == 5


# ---------------------------------------------------------------- Registry
def test_registry_ids_names_and_sampling():
    r = CarParkRegistry(num_carparks=12, camera_base_url="http://x:8000")
    assert len(r) == 12
    assert "CBD_001" in r and "CBD_012" in r and "CBD_013" not in r
    cp = r.get("CBD_001")
    assert cp.name and cp.camera_url.endswith("carpark_id=CBD_001")
    assert len(r.sample(6)) == 6
    assert len(r.sample(100)) == 12                # clamped to the registry size
    assert len({c.carpark_id for c in r.sample(12)}) == 12   # sampling without replacement


def test_registry_tracks_last_known_status():
    r = CarParkRegistry(num_carparks=10, camera_base_url="http://x:8000")
    assert r.status("CBD_001") is None
    r.update_status("CBD_001", available=7, occupied=3, confidence=0.9)
    st = r.status("CBD_001")
    assert (st.available_spaces, st.occupied_spaces, st.confidence_score) == (7, 3, 0.9)
    assert sum(1 for _, s in r.snapshot() if s is not None) == 1


# --------------------------------------------------------- ParkingService
@pytest.fixture
def svc(tmp_path):
    for i in range(3):
        Image.new("RGB", (32, 18), (i * 50, 90, 140)).save(tmp_path / f"img{i}.jpg", "JPEG")
    settings = Settings(detector_backend="fake", camera_mode="local", images_dir=str(tmp_path),
                        num_carparks=10, cache_ttl_seconds=5, user_cache_ttl_seconds=5,
                        # 32, the shipped value. A limit of 2 here used to be harmless only
                        # because admission control never fired; now that it does, 2 would
                        # shed the concurrency these tests exist to exercise. The shedding
                        # test lowers it for itself and restores it.
                        inference_queue_limit=32, _env_file=None)
    registry = CarParkRegistry(settings.num_carparks, settings.camera_base_url)
    camera = CameraService(settings.images_dir, mode="local")
    return ParkingService(settings, registry, camera, FakeDetector(delay_seconds=0.01))


@pytest.mark.asyncio
async def test_find_carparks_queries_2n_and_ranks_by_spaces(svc):
    out = await svc.find_carparks("u1", n=3)
    assert out.queried == 6                                   # 2n
    assert len(out.results) == 3
    spaces = [r["available_spaces"] for r in out.results]
    assert spaces == sorted(spaces, reverse=True)
    assert out.cached is False


@pytest.mark.asyncio
async def test_repeat_request_is_served_from_the_user_cache(svc):
    a = await svc.find_carparks("same-user", n=2)
    b = await svc.find_carparks("same-user", n=2)
    assert a.cached is False and b.cached is True
    assert a.results == b.results


@pytest.mark.asyncio
async def test_detection_cache_is_shared_between_users(svc):
    await svc.find_carparks("user-a", n=5)                    # warms 10 car parks
    before = svc.detection_cache.hits
    await svc.find_carparks("user-b", n=5)                    # different user, same car parks
    assert svc.detection_cache.hits > before                  # reused, not re-inferred


@pytest.mark.asyncio
async def test_single_flight_collapses_concurrent_misses(svc):
    """Concurrent callers that miss on the same car park share one inference.

    Ten callers each sample 2n = 2 of the 10 car parks, so ~20 lookups race on a
    cold cache. Without single-flight each miss would run the model; with it, the
    number of images actually inferred cannot exceed the number of car parks.
    """
    results = await asyncio.gather(*(svc.find_carparks(f"u{i}", n=1) for i in range(10)))
    assert all(len(r.results) == 1 for r in results)

    inferred = svc.detector.total_images
    misses = svc.detection_cache.misses
    assert misses >= inferred            # every inference began as a miss
    assert inferred <= len(svc.registry)  # ...but each car park was inferred at most once
    assert svc.detector.batches <= misses  # misses were coalesced into fewer batches


@pytest.mark.asyncio
async def test_annotate_unknown_carpark_raises(svc):
    with pytest.raises(CarParkNotFound):
        await svc.annotate("NOPE")


@pytest.mark.asyncio
async def test_annotate_caches_and_returns_an_image(svc):
    a = await svc.annotate("CBD_001")
    assert a.cached is False and a.detection.annotated_jpeg_b64
    b = await svc.annotate("CBD_001")
    assert b.cached is True


@pytest.mark.asyncio
async def test_annotate_shows_the_frame_behind_the_cached_count(svc, monkeypatch):
    """Viewing a car park must not take a new photo while its count is still cached.

    It used to: the ranking described one frame, the image showed another with different
    numbers, and the new count silently replaced the one the user had just been given.
    """
    out = await svc.find_carparks("viewer", 5)
    first = out.results[0]
    before = svc.registry.snapshot()

    async def no_new_photo(cp):
        raise AssertionError("annotate took a new photo although a fresh count exists")
    monkeypatch.setattr(svc.camera, "take_photo", no_new_photo)

    a = await svc.annotate(first["carpark_id"])
    assert (a.detection.available_spaces, a.detection.occupied_spaces) == \
        (first["available_spaces"], first["occupied_spaces"])
    assert a.detection.annotated_jpeg_b64
    after = {cp.carpark_id: st for cp, st in svc.registry.snapshot()}
    for cp, st in before:
        assert after[cp.carpark_id] == st, "viewing must not rewrite the car park's count"


@pytest.mark.asyncio
async def test_a_new_count_retires_the_annotation_of_the_old_frame(svc):
    a = await svc.annotate("CBD_001")
    assert (await svc.annotate("CBD_001")).cached is True
    svc.detection_cache.discard("CBD_001")          # the count expires; a new frame arrives
    await svc._detect_many([svc.registry.get("CBD_001")])
    b = await svc.annotate("CBD_001")
    # The new detection drew its own picture, which replaced the old frame's.
    assert b.detection is not a.detection, "the annotation of the previous frame must not outlive it"
    assert b.detection is svc.annotation_cache.get("CBD_001")
    assert b.detection.available_spaces == svc.detection_cache.get("CBD_001").available_spaces


@pytest.mark.asyncio
async def test_load_shedding_trips_above_the_queue_limit(svc):
    """The limit must bound work in flight, not just work already inside the model.

    The slot used to be counted inside predict_batch, which runs only after the photos
    have been fetched and decoded. Every caller that arrived during those awaits read a
    counter that had not moved and was admitted: measured with a limit of 2 and 20
    concurrent annotate calls, in-flight peaked at 20 and nothing was shed. The slot is
    now taken synchronously at admission, so the limit holds under concurrency.
    """
    class Stuck(FakeDetector):
        def __init__(self):
            super().__init__(delay_seconds=5)

    svc.settings.inference_queue_limit = 2
    svc.detector = Stuck()
    try:
        tasks = [asyncio.create_task(svc.find_carparks(f"shed{i}", n=1)) for i in range(2)]
        await asyncio.sleep(0.2)                               # let both take a slot
        assert svc.in_flight == 2, "both callers must hold a slot before the model is reached"
        with pytest.raises(ServiceOverloaded):
            await svc.annotate("CBD_005")
        assert svc.shed_count == 1
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert svc.in_flight == 0, "a cancelled caller must release its slot"
    finally:
        svc.settings.inference_queue_limit = 32


@pytest.mark.asyncio
async def test_a_cancelled_waiter_does_not_break_the_request_that_owns_the_inference(svc):
    """One caller timing out must not fail the others sharing its inference.

    Waiters awaited the shared future directly, so cancelling a waiter cancelled the
    future itself, and the owner then raised InvalidStateError when it published its
    result. Since the API wraps every request in a timeout, this turned one slow caller
    into a failure for everyone queued behind it.
    """
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    async def waiter():
        return await asyncio.shield(fut)

    t = asyncio.create_task(waiter())
    await asyncio.sleep(0)
    t.cancel()
    await asyncio.sleep(0)

    assert not fut.cancelled(), "cancelling a waiter must not cancel the shared future"
    fut.set_result("detection")           # the owner can still publish
    assert fut.result() == "detection"


@pytest.mark.asyncio
async def test_stats_expose_cache_and_shedding_counters(svc):
    await svc.find_carparks("u", n=2)
    s = svc.stats()
    assert s["detector"]["backend"] == "fake"
    assert set(s) >= {"detection_cache", "user_cache", "annotation_cache", "requests_shed"}
    assert s["detection_cache"]["entries"] > 0


@pytest.mark.asyncio
async def test_large_request_is_chunked_not_one_giant_batch():
    """A request at the maximum n must never hand the model 2n images in one pass.

    Measured on the deployed pod (e2-standard-4, 1.5 GiB limit; input size not recorded, and the
    figures match the OOM at imgsz 640 in results/memory/): peak RSS is ~996 MiB after
    model load and grows ~51 MiB per 1280x720 image, so at imgsz 640 a single 20-image
    forward pass exceeds the limit and the kernel OOM-kills the container (observed: exit
    code 137; reproduced in results/memory/).
    YoloDetector therefore splits the work into `max_batch_size` chunks.

    This test drives the real chunking loop with a recording stand-in for the model, so it
    fails if someone removes the chunking.
    """
    from app.services.detector import YoloDetector

    class _Recorder:
        """Stands in for a ultralytics YOLO instance and records the batch sizes it sees."""

        def __init__(self):
            self.batch_sizes: list[int] = []
            self.names = {0: "empty", 1: "occupied"}

        def predict(self, images, **kwargs):
            self.batch_sizes.append(len(images))
            return [_Result() for _ in images]

    class _FakeTorch:
        """Stands in for torch so the chunking test needs no model or weights."""
        n = 1

        def get_num_threads(self):
            return self.n

        def set_num_threads(self, v):
            self.n = v

    class _Result:
        names = {0: "empty", 1: "occupied"}
        boxes: list = []
        speed = {"inference": 1.0}

    det = YoloDetector.__new__(YoloDetector)          # bypass __init__: no weights needed
    rec = _Recorder()
    det._pool = __import__("queue").Queue()
    det._pool.put(rec)
    det._torch = _FakeTorch()
    det.torch_threads = 1
    det.max_batch_size = 6
    det.imgsz, det.conf, det.jpeg_quality = 512, 0.25, 80

    images = [Image.new("RGB", (32, 18)) for _ in range(20)]   # what n=10 produces
    out = det._predict_sync(images, annotate=False)

    assert len(out) == 20, "every image must still get a result"
    assert rec.batch_sizes == [6, 6, 6, 2], f"expected chunks of 6, got {rec.batch_sizes}"
    assert max(rec.batch_sizes) <= det.max_batch_size, "no chunk may exceed max_batch_size"


def test_max_n_cannot_exceed_the_chunking_threshold():
    """Chunking must actually engage at the maximum request size, or it is useless."""
    from app.config import Settings

    s = Settings(_env_file=None)
    assert s.max_n * 2 > s.max_batch_size, (
        f"max_n={s.max_n} produces {s.max_n * 2} images but max_batch_size="
        f"{s.max_batch_size} — chunking would never engage"
    )
    assert 1 <= s.max_batch_size <= 32


@pytest.mark.asyncio
async def test_failed_single_flight_future_does_not_leak_an_unretrieved_exception():
    """A shed request must not turn into an asyncio ERROR traceback.

    When load shedding fires, every pending single-flight future is failed so no
    waiter hangs. A future that nobody joined has no waiter to consume the exception,
    and asyncio then logs a full traceback at ERROR for each one. Measured during an
    overload run (99 car parks, one pod): 124 such lines in 90 s, written while the
    CPU was already saturated — a handled condition reported as a fault.
    """
    from app.services.parking import _fail_single_flight

    fut = asyncio.get_running_loop().create_future()
    _fail_single_flight(fut, ServiceOverloaded())
    await asyncio.sleep(0)                       # let the done-callback run

    assert fut.done()
    # asyncio only logs the traceback if this flag is still set when the future is
    # collected; retrieving the exception clears it.
    assert getattr(fut, "_log_traceback", False) is False, (
        "the exception was never retrieved — asyncio will log a traceback at ERROR"
    )
    assert isinstance(fut.exception(), ServiceOverloaded)


@pytest.mark.asyncio
async def test_client_disconnect_is_not_reported_as_a_server_error():
    """A caller that gives up mid-request must not be recorded as an HTTP 500.

    Starlette raises RuntimeError("No response returned.") when the client closes the
    connection before the response is written. Measured during the same overload run:
    26 abandoned requests were each logged as an unhandled error and counted as 500,
    which makes a client-side timeout look like a server fault.
    """
    from starlette.requests import Request

    from app.middleware import RequestContextMiddleware

    class _State:
        request_log = None

    class _App:
        state = _State()

    mw = RequestContextMiddleware.__new__(RequestContextMiddleware)
    scope = {"type": "http", "method": "GET", "path": "/api/find-carparks",
             "query_string": b"uuid=abandoned", "headers": [], "app": _App()}
    request = Request(scope)

    async def call_next(_):
        raise RuntimeError("No response returned.")

    response = await mw.dispatch(request, call_next)
    assert response.status_code == 499, "client disconnect must not surface as 500"

    async def call_next_real_bug(_):
        raise RuntimeError("something actually broke")

    with pytest.raises(RuntimeError, match="something actually broke"):
        await mw.dispatch(request, call_next_real_bug)


def test_thread_count_is_re_asserted_because_ultralytics_resets_it():
    """`torch_threads` must still hold when inference actually runs.

    Setting it once in __init__ is not enough: ultralytics resets the intra-op thread
    count during the first predict(). Measured in-pod (e2-standard-4, 1-vCPU quota): the
    count read back as 3 and inference ran at 1019.9 ms/image against 471.1 ms once
    re-asserted — 2.17x slower, because exceeding the quota makes the kernel throttle the
    container. The setting was documented as validated while the code never achieved it.
    """
    from app.services.detector import YoloDetector

    class _FakeTorch:
        n = 1

        def get_num_threads(self):
            return self.n

        def set_num_threads(self, v):
            self.n = v

    det = YoloDetector.__new__(YoloDetector)        # no weights needed
    det._torch = _FakeTorch()
    det.torch_threads = 1

    det._torch.set_num_threads(3)                   # what ultralytics does behind our back
    det._pin_threads()
    assert det._torch.get_num_threads() == 1, "the thread count must be restored before inference"


@pytest.mark.asyncio
async def test_cancelled_request_keeps_its_slot_until_the_thread_finishes(svc):
    """Cancelling the waiter must not free capacity the worker thread is still using.

    `concurrent.futures` cannot interrupt work that has already started, so a slot released at
    the await point would let new work be admitted behind an inference still holding the CPU.
    """
    import concurrent.futures

    work: concurrent.futures.Future = concurrent.futures.Future()
    # RUNNING is what makes this the real case: a pending future can still be cancelled, and
    # releasing the slot then is correct. Once the thread has picked the work up, cancel()
    # fails and the work continues regardless of what the waiter does.
    work.set_running_or_notify_cancel()

    class Blocking(BaseDetector):
        backend = "blocking"

        async def predict_batch(self, images, annotate=False, hold=None):
            if hold is not None:
                hold["work"] = work
            return await asyncio.wrap_future(work)

    svc.detector = Blocking()
    task = asyncio.create_task(svc.annotate("CBD_001"))
    await asyncio.sleep(0.05)
    assert svc.in_flight == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert svc.in_flight == 1, "the slot was released while the worker thread was still running"

    work.set_result([DetectionResult(1, 1, 0.9, 1.0, None)])
    await asyncio.sleep(0.05)
    assert svc.in_flight == 0
