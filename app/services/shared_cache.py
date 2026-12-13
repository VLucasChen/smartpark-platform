"""Detection counts shared by every pod through Redis.

Each pod keeps its own TTL caches (see cache.py). Without this module every pod detects every
car park once per TTL, so the background work grows with the number of pods: measured at 40-65%
of each pod's CPU. With it, the first pod to detect a car park publishes the count and the
others read it, so each car park is detected about once per TTL across the whole deployment.

What is shared, and what is not:

- The counts (a few dozen bytes each), and the annotated image of the frame each count came from
  (about 280 KB of base64: under 6 MB for 20 car parks, under 28 MB for 99). Measured locally with
  three replicas, sharing only the counts still left 282 of 311 inferences repeated, because every
  replica annotated every car park itself.
- Every count carries a random frame id, and an annotated image is stored under the id of the frame
  it was drawn on. An image is served only when its id matches the current count's, so the picture
  and the number always come from the same photo, as they do within one pod.
- The raw frames are not shared; a pod that needs to draw on a frame it does not have takes a new photo.
- A short lock (``SET NX`` with an expiry) makes one pod the owner of a missing car park; the
  others poll for its result instead of running the same inference. Rankings and pictures take the
  same lock, because a pod drawing a picture on a car park it has no frame for detects it and
  publishes both. The expiry means a pod that dies holding the lock blocks the others for at most
  ``lock_seconds``.

Redis is an accelerator, never a dependency. Every call has a short timeout, and after an
error the cache stops calling Redis for ``backoff_seconds``. While it is down a pod works alone,
as it does with no Redis configured: it detects every car park itself, from its own caches.
"""

import asyncio
import contextlib
import json
import logging
import os
import socket
import time
import uuid

from app.services.detector import DetectionResult

log = logging.getLogger("smartpark.shared_cache")

# Delete the lock only if this pod still owns it. Without the check, a pod whose lock had
# already expired could delete the lock another pod took after it.
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"


class SharedCountCache:
    def __init__(self, client, ttl_seconds: float, lock_seconds: float, wait_seconds: float,
                 poll_seconds: float = 0.05, backoff_seconds: float = 5.0, prefix: str = "smartpark",
                 owner: str | None = None):
        self.client = client
        self.ttl = ttl_seconds
        self.lock_seconds = lock_seconds
        self.wait_seconds = wait_seconds
        self.poll_seconds = poll_seconds
        self.backoff_seconds = backoff_seconds
        self.prefix = prefix
        self.owner = owner or f"{socket.gethostname()}:{os.getpid()}"   # the pod name in Kubernetes
        self._down_until = 0.0
        self.hits = 0
        self.misses = 0
        self.locks_won = 0
        self.locks_lost = 0
        self.waited_hits = 0
        self.wait_gave_up = 0
        self.wait_reclaimed = 0       # car parks whose lock was released without a count, then taken here
        self.image_hits = 0
        self.image_waited_hits = 0
        self.image_wait_gave_up = 0
        self.image_wait_reclaimed = 0
        self.late_hits = 0            # results published between a pod's read and its lock: not run again
        self.errors = 0

    # ------------------------------------------------------------------ keys
    def _count_key(self, carpark_id: str) -> str:
        return f"{self.prefix}:count:{carpark_id}"

    def _image_key(self, carpark_id: str) -> str:
        return f"{self.prefix}:image:{carpark_id}"

    def _lock_key(self, carpark_id: str) -> str:
        return f"{self.prefix}:lock:{carpark_id}"

    # ------------------------------------------------------------------ availability
    @property
    def available(self) -> bool:
        return time.monotonic() >= self._down_until

    def _failed(self, what: str, exc: Exception) -> None:
        self.errors += 1
        if self.available:
            log.warning("redis unavailable, using local caches only",
                        extra={"data": {"op": what, "error": repr(exc), "retry_in_s": self.backoff_seconds}})
        self._down_until = time.monotonic() + self.backoff_seconds

    # ------------------------------------------------------------------ reads
    async def get_many(self, carpark_ids: list[str]) -> dict[str, tuple[DetectionResult, float]]:
        """Return ``{carpark_id: (result, seconds_left)}`` for the counts that are in Redis.

        ``seconds_left`` lets the caller cache the count locally only for what remains of its
        shared lifetime. Caching it for a full TTL would let a count be served up to twice the TTL
        after the frame it came from.
        """
        if not carpark_ids or not self.available:
            return {}
        try:
            raw = await self.client.mget([self._count_key(c) for c in carpark_ids])
        except Exception as exc:                                      # noqa: BLE001
            self._failed("mget", exc)
            return {}
        now = time.time()
        found: dict[str, tuple[DetectionResult, float]] = {}
        for cid, value in zip(carpark_ids, raw, strict=True):
            if (count := self._count(value, now)) is not None:
                found[cid] = count
        self.hits += len(found)
        self.misses += len(carpark_ids) - len(found)
        return found

    def _count(self, value, now: float) -> tuple[DetectionResult, float] | None:
        """Parse a stored count into ``(result, seconds_left)``; None if absent, expired or malformed."""
        if value is None:
            return None
        try:
            d = json.loads(value)
            left = self.ttl - (now - d["at"])
            if left <= 0:
                return None
            return DetectionResult(d["free"], d["occupied"], d["confidence"], 0.0), left
        except (ValueError, KeyError, TypeError):
            return None                                               # a malformed entry is a miss

    # ------------------------------------------------------------------ writes
    async def put(self, carpark_id: str, det: DetectionResult) -> str | None:
        """Publish a count, and its annotated image if it has one, and release this pod's lock.
        Returns the frame id the count was stored under (None if Redis is unavailable)."""
        if not self.available:
            return None
        frame = uuid.uuid4().hex[:16]
        px = int(self.ttl * 1000)
        value = json.dumps({"free": det.available_spaces, "occupied": det.occupied_spaces,
                            "confidence": det.confidence_score, "at": time.time(), "frame": frame})
        try:
            # A transaction (MULTI/EXEC), so the count and its picture are written with nothing in
            # between. Without one, two pods publishing the same car park at once (a waiter that gave
            # up, an expired lock) could interleave and leave one pod's count with the other's picture.
            # The frame id would still catch that, but the picture would then go unused.
            async with self.client.pipeline(transaction=True) as pipe:
                pipe.set(self._count_key(carpark_id), value, px=px)
                if det.annotated_jpeg_b64:
                    pipe.set(self._image_key(carpark_id), json.dumps({"frame": frame, "jpeg_b64": det.annotated_jpeg_b64}),
                             px=px)
                pipe.eval(_RELEASE, 1, self._lock_key(carpark_id), self.owner)
                await pipe.execute()
        except Exception as exc:                                      # noqa: BLE001
            self._failed("put", exc)
            return None
        return frame

    async def put_image(self, carpark_id: str, frame: str, jpeg_b64: str) -> None:
        """Publish the annotated image of an already published count's frame."""
        if not self.available:
            return
        try:
            await self.client.set(self._image_key(carpark_id), json.dumps({"frame": frame, "jpeg_b64": jpeg_b64}),
                                  px=int(self.ttl * 1000))
        except Exception as exc:                                      # noqa: BLE001
            self._failed("put_image", exc)

    async def get_annotated(self, carpark_id: str) -> tuple[DetectionResult, float] | None:
        """The current count with the annotated image of its own frame, if another pod drew it."""
        if not self.available:
            return None
        try:
            count, image = await self.client.mget([self._count_key(carpark_id), self._image_key(carpark_id)])
        except Exception as exc:                                      # noqa: BLE001
            self._failed("get_annotated", exc)
            return None
        found = self._annotated(count, image)
        if found is not None:
            self.image_hits += 1
        return found

    def _annotated(self, count, image) -> tuple[DetectionResult, float] | None:
        if count is None or image is None:
            return None
        try:
            c, i = json.loads(count), json.loads(image)
            left = self.ttl - (time.time() - c["at"])
            if left <= 0 or c.get("frame") is None or c["frame"] != i["frame"]:
                return None                                           # drawn on a different photo
            return DetectionResult(c["free"], c["occupied"], c["confidence"], 0.0, i["jpeg_b64"]), left
        except (ValueError, KeyError, TypeError):
            return None

    async def wait_for_annotated(self, carpark_id: str) -> tuple[tuple[DetectionResult, float] | None, bool]:
        """Poll for the picture another pod is drawing, as ``wait_for`` does for counts.

        Returns ``(picture, claimed)``. The pod holding the lock publishes the count and its picture
        together, so this waits for both and returns them. If the lock is gone without them (the
        owner failed, or published a count without a picture), this pod takes the lock itself and
        returns ``(None, True)``: the caller then draws under it. If another pod took the lock
        first, it waits for that one. After ``wait_seconds`` it returns ``(None, False)`` and the
        caller draws without the lock, so a slow owner delays a request by at most the wait.
        """
        deadline = time.monotonic() + self.wait_seconds
        while self.available and time.monotonic() < deadline:
            await asyncio.sleep(self.poll_seconds)
            try:
                async with self.client.pipeline(transaction=False) as pipe:
                    pipe.mget([self._count_key(carpark_id), self._image_key(carpark_id)])
                    pipe.exists(self._lock_key(carpark_id))
                    (count, image), held = await pipe.execute()
            except Exception as exc:                                  # noqa: BLE001
                self._failed("wait_annotated", exc)
                break
            if (found := self._annotated(count, image)) is not None:
                self.image_waited_hits += 1
                return found, False
            if not held:
                # Taking the lock, not drawing without it: otherwise this pod and one retrying the
                # failed drawing could both draw it.
                won, found = await self.claim_annotated(carpark_id)
                if found is not None:
                    self.image_waited_hits += 1
                    return found, False
                if won:
                    self.image_wait_reclaimed += 1
                    return None, True
        self.image_wait_gave_up += 1
        return None, False

    # ------------------------------------------------------------------ locks
    async def claim(self, carpark_ids: list[str],
                    found: dict[str, tuple[DetectionResult, float]] | None = None) -> tuple[list[str], list[str]]:
        """Split car parks into ``(mine, theirs)``: the ones this pod should detect, and the ones
        another pod is already detecting. With Redis down, every car park is this pod's.

        With ``found``, the counts are read in the same transaction as the locks are taken. A count
        can be published between the caller's last read and this call (its owner then releases the
        lock, so this pod would win it and detect again). A car park whose count is there goes
        into ``found`` instead of ``mine``, and its lock is released at once.
        """
        if not carpark_ids or not self.available:
            return list(carpark_ids), []
        try:
            async with self.client.pipeline(transaction=found is not None) as pipe:
                for cid in carpark_ids:
                    pipe.set(self._lock_key(cid), self.owner, nx=True, px=int(self.lock_seconds * 1000))
                if found is not None:
                    pipe.mget([self._count_key(c) for c in carpark_ids])
                    *won, raw = await pipe.execute()
                else:
                    won = await pipe.execute()
        except Exception as exc:                                      # noqa: BLE001
            self._failed("claim", exc)
            return list(carpark_ids), []
        mine = [c for c, ok in zip(carpark_ids, won, strict=True) if ok]
        theirs = [c for c, ok in zip(carpark_ids, won, strict=True) if not ok]
        if found is not None:
            now = time.time()
            late = {c: n for c, value, ok in zip(carpark_ids, raw, won, strict=True)
                    if ok and (n := self._count(value, now)) is not None}
            if late:
                found.update(late)
                mine = [c for c in mine if c not in late]
                self.late_hits += len(late)
                await self.release(list(late))
        self.locks_won += len(mine)
        self.locks_lost += len(theirs)
        return mine, theirs

    async def claim_annotated(self, carpark_id: str) -> tuple[bool, tuple[DetectionResult, float] | None]:
        """``claim`` for a picture: take the lock and read the count and picture in one transaction.

        Returns ``(won, picture)``. If the picture of the current count is already there, it is
        returned, the lock is released at once and ``won`` is False.
        """
        if not self.available:
            return True, None
        try:
            async with self.client.pipeline(transaction=True) as pipe:
                pipe.set(self._lock_key(carpark_id), self.owner, nx=True, px=int(self.lock_seconds * 1000))
                pipe.mget([self._count_key(carpark_id), self._image_key(carpark_id)])
                won, (count, image) = await pipe.execute()
        except Exception as exc:                                      # noqa: BLE001
            self._failed("claim", exc)
            return True, None
        if (found := self._annotated(count, image)) is not None:
            if won:
                self.late_hits += 1
                await self.release([carpark_id])
            return False, found
        if won:
            self.locks_won += 1
        else:
            self.locks_lost += 1
        return bool(won), None

    async def release(self, carpark_ids: list[str]) -> None:
        """Give up locks without publishing a count, so waiting pods stop waiting at once
        (used when the photo or the inference failed)."""
        if not carpark_ids or not self.available:
            return
        try:
            async with self.client.pipeline(transaction=False) as pipe:
                for cid in carpark_ids:
                    pipe.eval(_RELEASE, 1, self._lock_key(cid), self.owner)
                await pipe.execute()
        except Exception as exc:                                      # noqa: BLE001
            self._failed("release", exc)

    async def wait_for(self, carpark_ids: list[str], reclaimed: list[str]) -> dict[str, tuple[DetectionResult, float]]:
        """Poll for counts another pod is producing.

        Stops waiting for a car park as soon as its count appears. If its lock is gone without a
        count (the owner failed and released it), this pod takes the lock itself and appends the car
        park to ``reclaimed``; if another pod took it first, it waits for that one. After
        ``wait_seconds`` it stops. Whatever is not returned, the caller detects itself, under the
        lock for the ones in ``reclaimed``. ``reclaimed`` is the caller's list, filled as each lock
        is taken, so the caller can release them even if this wait is cancelled.
        """
        found: dict[str, tuple[DetectionResult, float]] = {}
        taken = len(reclaimed)
        pending = list(carpark_ids)
        deadline = time.monotonic() + self.wait_seconds
        while pending and self.available and time.monotonic() < deadline:
            await asyncio.sleep(self.poll_seconds)
            try:
                async with self.client.pipeline(transaction=False) as pipe:
                    pipe.mget([self._count_key(c) for c in pending])
                    for cid in pending:
                        pipe.exists(self._lock_key(cid))
                    raw, *locked = await pipe.execute()
            except Exception as exc:                                  # noqa: BLE001
                self._failed("wait", exc)
                break
            still = []
            released = []
            now = time.time()
            for cid, value, held in zip(pending, raw, locked, strict=True):
                if (count := self._count(value, now)) is not None:
                    found[cid] = count
                    continue
                (still if held else released).append(cid)
            if released:
                # As in wait_for_annotated: take the lock rather than detect without it.
                late: dict[str, tuple[DetectionResult, float]] = {}
                won, lost = await self.claim(released, late)
                found.update(late)
                reclaimed += won
                still += lost
            pending = still
        taken = len(reclaimed) - taken
        self.waited_hits += len(found)
        self.wait_reclaimed += taken
        self.wait_gave_up += len(carpark_ids) - len(found) - taken
        return found

    async def aclose(self) -> None:
        with contextlib.suppress(Exception):
            await self.client.aclose()

    def stats(self) -> dict:
        return {"enabled": True, "available": self.available, "hits": self.hits, "misses": self.misses,
                "locks_won": self.locks_won, "locks_lost": self.locks_lost, "waited_hits": self.waited_hits,
                "image_hits": self.image_hits,
                "wait_gave_up": self.wait_gave_up, "wait_reclaimed": self.wait_reclaimed,
                "image_waited_hits": self.image_waited_hits, "image_wait_gave_up": self.image_wait_gave_up,
                "image_wait_reclaimed": self.image_wait_reclaimed, "late_hits": self.late_hits,
                "errors": self.errors}


def build_shared_cache(settings) -> SharedCountCache | None:
    if not settings.redis_url:
        return None
    import redis.asyncio as redis  # imported only when the shared cache is enabled

    client = redis.from_url(settings.redis_url, socket_timeout=settings.redis_timeout_seconds,
                            socket_connect_timeout=settings.redis_timeout_seconds,
                            health_check_interval=30)
    return SharedCountCache(client, ttl_seconds=settings.cache_ttl_seconds,
                            lock_seconds=settings.shared_lock_seconds,
                            wait_seconds=settings.shared_wait_seconds)
