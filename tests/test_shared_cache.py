"""The optional Redis-backed count cache shared by all pods.

Several ParkingService instances share one in-memory fake Redis server, standing in for several
pods and one Redis. The fake runs the same commands, including the Lua script that releases a lock.
"""

import asyncio
import json
import time

import fakeredis
import pytest
from PIL import Image

from app.config import Settings
from app.services.camera import CameraError, CameraService
from app.services.detector import DetectionResult, FakeDetector
from app.services.parking import ParkingService
from app.services.registry import CarParkRegistry
from app.services.shared_cache import SharedCountCache

NUM = 10


@pytest.fixture
def images(tmp_path):
    for i in range(3):
        Image.new("RGB", (32, 18), (i * 50, 90, 140)).save(tmp_path / f"img{i}.jpg", "JPEG")
    return str(tmp_path)


@pytest.fixture
def server():
    return fakeredis.FakeServer()


def make_pod(images, server=None, name="pod-a", wait_seconds=2.0, lock_seconds=5.0, client=None, delay=0.01):
    settings = Settings(detector_backend="fake", camera_mode="local", images_dir=images, num_carparks=NUM,
                        cache_ttl_seconds=5, user_cache_ttl_seconds=5, inference_queue_limit=32, _env_file=None)
    shared = None
    if server is not None or client is not None:
        client = client or fakeredis.FakeAsyncRedis(server=server)
        shared = SharedCountCache(client, ttl_seconds=5, lock_seconds=lock_seconds, wait_seconds=wait_seconds,
                                  poll_seconds=0.01, backoff_seconds=0.3, owner=name)
    registry = CarParkRegistry(NUM, settings.camera_base_url)
    camera = CameraService(images, mode="local")
    return ParkingService(settings, registry, camera, FakeDetector(delay_seconds=delay), shared)


def inferred(*pods):
    return sum(p.detector.total_images for p in pods)


async def ask_for_everything(pod, user):
    return await pod.find_carparks(user, n=NUM // 2)          # 2n = every car park


# ---------------------------------------------------------------- the point of it
async def test_without_a_shared_cache_every_pod_detects_every_car_park(images):
    pods = [make_pod(images, name=f"pod-{i}") for i in range(3)]
    await asyncio.gather(*(ask_for_everything(p, f"u{i}") for i, p in enumerate(pods)))
    assert inferred(*pods) == 3 * NUM                          # the duplicated work this module removes


async def test_with_a_shared_cache_each_car_park_is_detected_once_across_pods(images, server):
    pods = [make_pod(images, server, name=f"pod-{i}") for i in range(3)]
    outs = await asyncio.gather(*(ask_for_everything(p, f"u{i}") for i, p in enumerate(pods)))
    assert inferred(*pods) == NUM
    assert all(len(o.results) == NUM // 2 and o.failed == 0 for o in outs)
    # Every pod reports the same count for a car park, because they share it.
    seen: dict[str, set[int]] = {}
    for o in outs:
        for r in o.results:
            seen.setdefault(r["carpark_id"], set()).add(r["available_spaces"])
    assert all(len(v) == 1 for v in seen.values())


async def test_a_pod_that_arrives_later_reads_the_counts_instead_of_detecting(images, server):
    a, b = make_pod(images, server, "pod-a"), make_pod(images, server, "pod-b")
    await ask_for_everything(a, "u1")
    out = await ask_for_everything(b, "u2")
    assert (a.detector.total_images, b.detector.total_images) == (NUM, 0)
    assert out.inference_ms == 0.0
    assert b.shared.stats()["hits"] == NUM
    # The pod's own view of the car parks (/api/ops/carparks) is filled in from the shared counts.
    assert sum(1 for _, s in b.registry.snapshot() if s is not None) == NUM


async def test_a_shared_count_is_kept_locally_only_for_what_is_left_of_its_lifetime(images, server):
    pod = make_pod(images, server)
    client = fakeredis.FakeAsyncRedis(server=server)
    cid = pod.registry.sample(NUM)[0].carpark_id
    old = {"free": 7, "occupied": 3, "confidence": 0.9, "at": time.time() - 4.8}    # 0.2 s of 5 s left
    await client.set(f"smartpark:count:{cid}", json.dumps(old))
    found = await pod.shared.get_many([cid])
    assert found[cid][0].available_spaces == 7 and 0 < found[cid][1] <= 0.2
    pod._adopt(pod.registry.get(cid), *found[cid])
    assert pod.detection_cache.get(cid) is not None
    await asyncio.sleep(0.25)
    assert pod.detection_cache.get(cid) is None                # not kept for a fresh 5 s


async def test_an_expired_shared_count_is_a_miss(images, server):
    pod = make_pod(images, server)
    client = fakeredis.FakeAsyncRedis(server=server)
    stale = {"free": 1, "occupied": 9, "confidence": 0.9, "at": time.time() - 60}
    await client.set("smartpark:count:X", json.dumps(stale))
    assert await pod.shared.get_many(["X"]) == {}


# ---------------------------------------------------------------- locks
async def test_a_pod_waits_for_the_count_another_pod_is_detecting(images, server):
    slow = make_pod(images, server, "slow", delay=0.05)        # 10 images: about 0.5 s
    fast = make_pod(images, server, "fast")
    first = asyncio.create_task(ask_for_everything(slow, "u1"))
    await asyncio.sleep(0.05)                                  # slow pod now holds every lock
    await ask_for_everything(fast, "u2")
    await first
    assert fast.detector.total_images == 0
    assert fast.shared.stats()["waited_hits"] == NUM


async def test_a_lock_left_by_a_dead_pod_costs_at_most_the_wait(images, server):
    pod = make_pod(images, server, "alive", wait_seconds=0.3)
    client = fakeredis.FakeAsyncRedis(server=server)
    for cp in pod.registry.sample(NUM):                        # a pod took every lock and died
        await client.set(f"smartpark:lock:{cp.carpark_id}", "dead-pod", px=60_000)
    t0 = time.monotonic()
    out = await ask_for_everything(pod, "u1")
    assert 0.3 <= time.monotonic() - t0 < 2
    assert pod.detector.total_images == NUM and out.failed == 0
    assert pod.shared.stats()["wait_gave_up"] == NUM


async def test_a_failed_detection_releases_its_locks_so_others_stop_waiting(images, server, monkeypatch):
    broken = make_pod(images, server, "broken")
    waiting = make_pod(images, server, "waiting", wait_seconds=5)

    async def no_photo(cp):
        await asyncio.sleep(0.1)
        raise CameraError("camera offline")
    monkeypatch.setattr(broken.camera, "take_photo", no_photo)

    first = asyncio.create_task(ask_for_everything(broken, "u1"))
    await asyncio.sleep(0.03)
    t0 = time.monotonic()
    await ask_for_everything(waiting, "u2")
    await first
    assert time.monotonic() - t0 < 1                           # not the 5 s wait
    assert waiting.detector.total_images == NUM                # it detected them itself
    assert waiting.shared.stats()["wait_reclaimed"] == NUM     # under the locks the broken pod released
    client = fakeredis.FakeAsyncRedis(server=server)
    assert await client.keys("smartpark:lock:*") == []


async def test_pods_waiting_on_a_failed_detection_detect_it_once_between_them(images, server, monkeypatch):
    # Both see the lock released without a count. Before, each detected every car park itself.
    broken = make_pod(images, server, "broken")
    waiters = [make_pod(images, server, f"waiting-{i}", wait_seconds=5) for i in range(2)]

    async def no_photo(cp):
        await asyncio.sleep(0.1)
        raise CameraError("camera offline")
    monkeypatch.setattr(broken.camera, "take_photo", no_photo)

    first = asyncio.create_task(ask_for_everything(broken, "u1"))
    await asyncio.sleep(0.03)
    await asyncio.gather(*(ask_for_everything(w, f"u{i + 2}") for i, w in enumerate(waiters)))
    await first
    assert inferred(*waiters) == NUM                           # one of them took each lock; not 2 x NUM
    client = fakeredis.FakeAsyncRedis(server=server)
    assert await client.keys("smartpark:lock:*") == []


async def test_a_count_published_after_a_pod_read_redis_is_used_not_detected_again(images, server):
    # The window between reading Redis and taking the lock: another pod publishes and releases its
    # lock in it, so this pod wins the lock. Its read is made to miss to put it there for certain.
    publisher, late = make_pod(images, server, "publisher"), make_pod(images, server, "late")
    await ask_for_everything(publisher, "u1")                  # counts published, locks released

    async def missed(ids):
        return {}
    late.shared.get_many = missed
    await ask_for_everything(late, "u2")
    assert late.detector.total_images == 0                     # read back with the locks, not detected
    assert late.shared.stats()["late_hits"] == NUM
    client = fakeredis.FakeAsyncRedis(server=server)
    assert await client.keys("smartpark:lock:*") == []


async def test_a_picture_published_after_a_pod_read_redis_is_used_not_drawn_again(images, server):
    publisher, late = make_pod(images, server, "publisher"), make_pod(images, server, "late")
    cid = publisher.registry.sample(1)[0].carpark_id
    await publisher.annotate(cid)                              # count and picture published

    async def missed(c):
        return None
    late.shared.get_annotated = missed
    out = await late.annotate(cid)
    assert out.cached is True and late.annotate_inferences == 0
    assert late.shared.stats()["late_hits"] == 1
    client = fakeredis.FakeAsyncRedis(server=server)
    assert await client.keys("smartpark:lock:*") == []


async def test_a_pod_can_only_release_its_own_lock(server):
    client = fakeredis.FakeAsyncRedis(server=server)
    a = SharedCountCache(client, 5, 5, 1, owner="pod-a")
    b = SharedCountCache(client, 5, 5, 1, owner="pod-b")
    assert await a.claim(["X"]) == (["X"], [])
    assert await b.claim(["X"]) == ([], ["X"])
    await b.release(["X"])                                     # not b's lock
    assert await client.get("smartpark:lock:X") == b"pod-a"
    await a.release(["X"])
    assert await client.get("smartpark:lock:X") is None


async def test_a_count_and_its_picture_are_published_in_one_transaction(server):
    # Two pods publishing one car park at once must not leave one's count with the other's picture.
    client = fakeredis.FakeAsyncRedis(server=server)
    pipelines = []
    real = client.pipeline
    client.pipeline = lambda transaction=True, **kw: pipelines.append(transaction) or real(transaction, **kw)
    a = SharedCountCache(client, 5, 5, 1, owner="pod-a")
    b = SharedCountCache(client, 5, 5, 1, owner="pod-b")
    await asyncio.gather(a.put("X", DetectionResult(3, 7, 0.9, 0.0, "pic-a")),
                         b.put("X", DetectionResult(9, 1, 0.9, 0.0, "pic-b")))
    assert pipelines == [True, True]
    count = json.loads(await client.get("smartpark:count:X"))
    image = json.loads(await client.get("smartpark:image:X"))
    assert count["frame"] == image["frame"]


# ---------------------------------------------------------------- Redis is never required
class DownRedis:
    """A client whose every call fails the way a refused connection does."""

    def __init__(self):
        self.calls = 0

    async def mget(self, *a, **k):
        self.calls += 1
        raise ConnectionError("connection refused")

    def pipeline(self, *a, **k):
        self.calls += 1
        raise ConnectionError("connection refused")

    async def aclose(self):
        pass


async def test_with_redis_down_a_pod_serves_from_its_own_caches(images):
    down = DownRedis()
    pod = make_pod(images, client=down)
    out = await ask_for_everything(pod, "u1")
    assert out.failed == 0 and len(out.results) == NUM // 2
    assert pod.detector.total_images == NUM                    # detected locally, as before the module
    st = pod.stats()["shared_cache"]
    assert st["available"] is False and st["errors"] == 1
    calls = down.calls
    await ask_for_everything(pod, "u2")                        # within the back-off: no more Redis calls
    assert down.calls == calls


async def test_after_the_back_off_a_pod_tries_redis_again(images, server):
    pod = make_pod(images, server)
    pod.shared._failed("test", ConnectionError("blip"))
    assert pod.shared.available is False
    await asyncio.sleep(0.35)
    assert pod.shared.available is True
    await ask_for_everything(pod, "u1")
    client = fakeredis.FakeAsyncRedis(server=server)
    assert len(await client.keys("smartpark:count:*")) == NUM  # publishing again


async def test_disabled_by_default(images):
    pod = make_pod(images)
    assert pod.shared is None
    assert pod.stats()["shared_cache"] == {"enabled": False}
    assert Settings(_env_file=None).redis_url == ""


# ---------------------------------------------------------------- annotate
async def test_annotate_does_not_draw_an_old_frame_next_to_a_shared_count(images, server):
    a, b = make_pod(images, server, "pod-a"), make_pod(images, server, "pod-b")
    cid = a.registry.sample(1)[0].carpark_id
    await b.annotate(cid)                                      # b has a frame and annotation of its own
    client = fakeredis.FakeAsyncRedis(server=server)
    await client.delete(f"smartpark:count:{cid}")
    b.detection_cache.discard(cid)
    await ask_for_everything(a, "u1")                          # a publishes a newer count
    await ask_for_everything(b, "u2")                          # b adopts it
    assert b.frame_cache.get(cid) is None and b.annotation_cache.get(cid) is None
    out = await b.annotate(cid)
    # The picture a drew with the count, not b's older frame.
    assert out.detection.annotated_jpeg_b64 == a.annotation_cache.get(cid).annotated_jpeg_b64
    assert out.detection.available_spaces == b.detection_cache.get(cid).available_spaces


async def test_a_shed_request_stops_waiting_for_other_pods(images, server):
    from app.services.parking import ServiceOverloaded
    pod = make_pod(images, server, "busy", wait_seconds=5)
    client = fakeredis.FakeAsyncRedis(server=server)
    ids = [cp.carpark_id for cp in pod.registry.sample(NUM)]
    for cid in ids[:5]:                                        # half are being detected elsewhere
        await client.set(f"smartpark:lock:{cid}", "other-pod", px=60_000)
    pod._admitted = pod.settings.inference_queue_limit         # and this pod is full
    t0 = time.monotonic()
    with pytest.raises(ServiceOverloaded):
        await ask_for_everything(pod, "u1")
    assert time.monotonic() - t0 < 1                           # shed at once, not after the 5 s wait
    assert pod._pending == {}
    assert sorted(await client.keys("smartpark:lock:*")) == sorted(f"smartpark:lock:{c}".encode() for c in ids[:5])


async def test_an_annotated_image_drawn_by_one_pod_is_served_by_the_others(images, server):
    a, b = make_pod(images, server, "pod-a"), make_pod(images, server, "pod-b")
    cid = a.registry.sample(1)[0].carpark_id
    first = await a.annotate(cid)
    second = await b.annotate(cid)
    assert (a.annotate_inferences, b.annotate_inferences) == (1, 0)
    assert second.cached is True
    assert second.detection.annotated_jpeg_b64 == first.detection.annotated_jpeg_b64
    assert second.detection.available_spaces == first.detection.available_spaces
    # b's ranking uses the same count as the picture it served.
    assert b.detection_cache.get(cid).available_spaces == first.detection.available_spaces


async def test_a_picture_is_never_served_with_a_count_from_another_photo(images, server):
    a, b, c = (make_pod(images, server, n) for n in ("pod-a", "pod-b", "pod-c"))
    cid = a.registry.sample(1)[0].carpark_id
    await a.annotate(cid)                                      # count and picture of frame 1
    from app.services.detector import DetectionResult
    await b.shared.put(cid, DetectionResult(1, 99, 0.9, 0.0))   # a newer count, frame 2, no picture yet
    out = await c.annotate(cid)
    assert out.cached is False and c.annotate_inferences == 1  # drew a new photo instead


async def test_a_pod_shares_the_picture_of_its_own_frame(images, server):
    a, b = make_pod(images, server, "pod-a"), make_pod(images, server, "pod-b")
    await ask_for_everything(a, "u1")                          # a holds frames and published counts
    cid = a.registry.sample(1)[0].carpark_id
    a.annotation_cache.discard(cid)                            # as if a's picture had been dropped
    await a.annotate(cid)                                      # drawn again on a's own frame, no new photo
    assert a.detector.total_images == NUM + 1
    out = await b.annotate(cid)
    assert out.cached is True and b.detector.total_images == 0


async def test_with_a_shared_cache_a_detected_count_comes_with_its_picture(images, server):
    a, b = make_pod(images, server, "pod-a"), make_pod(images, server, "pod-b")
    await ask_for_everything(a, "u1")
    for cp in a.registry.sample(NUM):
        out = await b.annotate(cp.carpark_id)
        assert out.cached is True and out.detection.annotated_jpeg_b64
        assert out.detection.available_spaces == b.detection_cache.get(cp.carpark_id).available_spaces
    assert inferred(a, b) == NUM                               # no inference at all for the pictures
    assert (await a.annotate(a.registry.sample(1)[0].carpark_id)).cached is True


async def test_without_a_shared_cache_rankings_still_draw(images):
    # Drawing costs a few percent of an inference; a picture asked for later costs a whole one.
    pod = make_pod(images)
    await ask_for_everything(pod, "u1")
    assert len(pod.annotation_cache) == NUM
    out = await pod.annotate(pod.registry.sample(1)[0].carpark_id)
    assert out.cached is True and out.detection.annotated_jpeg_b64
    assert inferred(pod) == NUM                                # no inference for the picture


# ---------------------------------------------------------------- pictures take the lock too
# On GKE, before these, pictures were 80% to 84% of the detection left with sharing on
# (results/shared-cache/): a picture request that found no picture drew its own, on every pod
# asked and for every concurrent request on one pod.
async def test_concurrent_pictures_on_one_pod_are_drawn_once(images):
    pod = make_pod(images, delay=0.05)                         # no Redis: single-flight alone
    cid = pod.registry.sample(1)[0].carpark_id
    outs = await asyncio.gather(*(pod.annotate(cid) for _ in range(8)))
    assert pod.annotate_inferences == 1 and pod.detector.total_images == 1
    assert len({o.detection.annotated_jpeg_b64 for o in outs}) == 1
    assert pod.stats()["annotate_joined"] == 7 and pod._pending_annotate == {}


async def test_concurrent_pictures_across_pods_are_drawn_once(images, server):
    pods = [make_pod(images, server, f"pod-{i}", delay=0.05) for i in range(3)]
    cid = pods[0].registry.sample(1)[0].carpark_id
    outs = await asyncio.gather(*(p.annotate(cid) for p in pods for _ in range(4)))
    assert inferred(*pods) == 1                                # was up to 12
    assert len({o.detection.annotated_jpeg_b64 for o in outs}) == 1
    assert len({o.detection.available_spaces for o in outs}) == 1
    assert sum(p.shared.stats()["image_waited_hits"] for p in pods) == 2
    # Every pod now ranks with the count behind the picture it served.
    assert {p.detection_cache.get(cid).available_spaces for p in pods} == {outs[0].detection.available_spaces}


async def test_a_picture_waits_for_a_ranking_detecting_the_car_park_on_another_pod(images, server):
    ranking = make_pod(images, server, "ranking", delay=0.05)
    picture = make_pod(images, server, "picture")
    first = asyncio.create_task(ask_for_everything(ranking, "u1"))
    await asyncio.sleep(0.05)                                  # the ranking pod holds every lock
    cid = ranking.registry.sample(1)[0].carpark_id
    out = await picture.annotate(cid)
    await first
    assert picture.detector.total_images == 0 and out.cached is True
    assert out.detection.annotated_jpeg_b64 == ranking.annotation_cache.get(cid).annotated_jpeg_b64


async def test_a_failed_picture_releases_its_lock_so_others_stop_waiting(images, server, monkeypatch):
    broken = make_pod(images, server, "broken")
    waiting = make_pod(images, server, "waiting", wait_seconds=5)

    async def no_photo(cp):
        await asyncio.sleep(0.1)
        raise CameraError("camera offline")
    monkeypatch.setattr(broken.camera, "take_photo", no_photo)

    cid = broken.registry.sample(1)[0].carpark_id
    first = asyncio.create_task(broken.annotate(cid))
    await asyncio.sleep(0.03)
    t0 = time.monotonic()
    out = await waiting.annotate(cid)
    with pytest.raises(CameraError):
        await first
    assert time.monotonic() - t0 < 1                           # not the 5 s wait
    assert out.cached is False and waiting.annotate_inferences == 1
    stats = waiting.shared.stats()
    assert stats["image_wait_reclaimed"] == 1 and stats["image_wait_gave_up"] == 0   # took the lock, then drew
    client = fakeredis.FakeAsyncRedis(server=server)
    assert await client.keys("smartpark:lock:*") == []


async def test_a_shed_picture_releases_its_lock(images, server):
    from app.services.parking import ServiceOverloaded
    pod = make_pod(images, server, "full")
    pod._admitted = pod.settings.inference_queue_limit
    cid = pod.registry.sample(1)[0].carpark_id
    with pytest.raises(ServiceOverloaded):
        await pod.annotate(cid)
    assert await fakeredis.FakeAsyncRedis(server=server).keys("smartpark:lock:*") == []
    assert pod._pending_annotate == {}


async def test_a_picture_request_survives_the_one_it_joined_being_cancelled(images):
    pod = make_pod(images, delay=0.2)
    cid = pod.registry.sample(1)[0].carpark_id
    owner = asyncio.create_task(asyncio.wait_for(pod.annotate(cid), timeout=0.05))   # its deadline is short
    await asyncio.sleep(0.01)
    joiner = asyncio.create_task(pod.annotate(cid))
    with pytest.raises(TimeoutError):
        await owner
    out = await joiner                                         # drew it itself instead of failing
    assert out.detection.annotated_jpeg_b64 and pod._pending_annotate == {}


async def test_with_redis_down_pictures_are_still_drawn_once_per_pod(images):
    class Down:
        def __getattr__(self, name):
            raise ConnectionError("redis down")
    pod = make_pod(images, client=Down(), delay=0.05)
    cid = pod.registry.sample(1)[0].carpark_id
    outs = await asyncio.gather(*(pod.annotate(cid) for _ in range(4)))
    assert pod.annotate_inferences == 1 and all(o.detection.annotated_jpeg_b64 for o in outs)


# ---------------------------------------------------------------- a camera failure is not passed to every joiner
# With single-flight, every request that had joined a drawing whose camera fetch failed got its failure.
# On GKE a retry cut picture 502s per picture request by 43% (results/annotate-retry/).
def flaky_camera(pod, failures):
    """The next `failures` photos fail after a short wait; later ones succeed. Returns the call log."""
    calls = []
    real = pod.camera.take_photo

    async def take_photo(cp):
        calls.append(cp.carpark_id)
        await asyncio.sleep(0.05)
        if len(calls) <= failures:
            raise CameraError("camera timed out")
        return await real(cp)
    pod.camera.take_photo = take_photo
    return calls


async def test_requests_that_joined_a_failed_picture_retry_it_once_together(images):
    pod = make_pod(images)
    calls = flaky_camera(pod, failures=1)
    cid = pod.registry.sample(1)[0].carpark_id
    outs = await asyncio.gather(*(pod.annotate(cid) for _ in range(8)), return_exceptions=True)
    failed = [o for o in outs if isinstance(o, Exception)]
    assert len(failed) == 1 and isinstance(failed[0], CameraError)   # only the request that drew it
    assert len(calls) == 2                                     # one retry for all seven, not seven
    assert pod.stats()["annotate_retried"] == 7
    assert len({o.detection.annotated_jpeg_b64 for o in outs if not isinstance(o, Exception)}) == 1
    assert pod._pending_annotate == {}


async def test_a_joined_request_retries_only_once(images):
    pod = make_pod(images)
    calls = flaky_camera(pod, failures=10)                     # the camera stays down
    cid = pod.registry.sample(1)[0].carpark_id
    outs = await asyncio.gather(*(pod.annotate(cid) for _ in range(8)), return_exceptions=True)
    assert all(isinstance(o, CameraError) for o in outs)
    assert len(calls) == 2                                     # the first drawing and one retry
    assert pod.stats()["annotate_retried"] == 7 and pod._pending_annotate == {}


async def test_a_retried_picture_still_takes_the_shared_lock(images, server):
    pods = [make_pod(images, server, f"pod-{i}") for i in range(2)]
    flaky_camera(pods[0], failures=1)
    cid = pods[0].registry.sample(1)[0].carpark_id
    outs = await asyncio.gather(*(p.annotate(cid) for p in pods for _ in range(3)), return_exceptions=True)
    assert sum(isinstance(o, Exception) for o in outs) <= 1
    assert inferred(*pods) == 1                                # the retry did not add a second drawing
    assert await fakeredis.FakeAsyncRedis(server=server).keys("smartpark:lock:*") == []


async def test_a_retry_and_a_pod_waiting_on_the_failed_picture_draw_it_once(images, server):
    # The pod waiting on the failed drawing sees its lock released while the owner's pod retries.
    # Before, it drew without the lock and the retry took the free lock: two drawings. A short
    # delay before the retry makes that ordering certain; it was what failed on CI.
    pods = [make_pod(images, server, f"pod-{i}") for i in range(2)]
    flaky_camera(pods[0], failures=1)
    lookup, calls = pods[0].shared.get_annotated, []

    async def slow_retry(cid):
        calls.append(cid)
        if len(calls) > 1:
            await asyncio.sleep(0.01)
        return await lookup(cid)
    pods[0].shared.get_annotated = slow_retry
    cid = pods[0].registry.sample(1)[0].carpark_id
    outs = await asyncio.gather(*(p.annotate(cid) for p in pods for _ in range(3)), return_exceptions=True)
    assert sum(isinstance(o, Exception) for o in outs) <= 1
    assert inferred(*pods) == 1
    assert await fakeredis.FakeAsyncRedis(server=server).keys("smartpark:lock:*") == []
