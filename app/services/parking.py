"""Business logic for the two core APIs.

``find_carparks``:
  1. per-(uuid, n) response cache – a user hammering the same query gets the
     same answer for a few seconds at zero cost;
  2. pick ``k = min(2n, total)`` random car parks (at least 2n are queried);
  3. for each car park: serve from the per-car-park detection cache, or join
     an in-progress detection ("single-flight"), or fetch the photo + run YOLO;
  4. all uncached photos are fetched concurrently and sent to YOLO as **one
     batch**; results are cached and pushed to the registry (for /api/ops/carparks);
  5. sort by available spaces and return the top n.

Load shedding: if more than ``inference_queue_limit`` batches are already in
flight the request is rejected immediately with 503 instead of queuing and
timing out – fast failure keeps latency bounded under overload.
"""

import asyncio
import io
import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass

from PIL import Image

from app.config import Settings
from app.services.cache import TTLCache
from app.services.camera import CameraError, CameraService, Photo
from app.services.detector import BaseDetector, DetectionResult
from app.services.registry import CarPark, CarParkRegistry
from app.services.shared_cache import SharedCountCache

log = logging.getLogger("smartpark.parking")


class ServiceOverloaded(Exception):
    pass


class CarParkNotFound(Exception):
    pass


@dataclass
class FindOutcome:
    results: list[dict]
    queried: int
    failed: int
    inference_ms: float
    cached: bool


@dataclass
class AnnotateOutcome:
    carpark: CarPark
    detection: DetectionResult
    cached: bool


class ParkingService:
    def __init__(self, settings: Settings, registry: CarParkRegistry, camera: CameraService, detector: BaseDetector,
                 shared: SharedCountCache | None = None):
        self.settings = settings
        self.shared = shared        # counts shared with the other pods through Redis; None = per pod only
        self.registry = registry
        self.camera = camera
        self.detector = detector
        self.detection_cache = TTLCache(settings.cache_ttl_seconds)
        self.user_cache = TTLCache(settings.user_cache_ttl_seconds)
        self.annotation_cache = TTLCache(settings.cache_ttl_seconds)
        # The frame each cached count came from. Without it, viewing a car park took a new
        # photo, so within one TTL the ranking described frame A while the image showed
        # frame B with different numbers, and the new count silently replaced the old one.
        # One JPEG per car park, about 150 KB: under 20 MB at 99 car parks.
        self.frame_cache = TTLCache(settings.cache_ttl_seconds)
        self._pending: dict[str, asyncio.Future] = {}   # single-flight per car park
        self._pending_annotate: dict[str, asyncio.Future] = {}   # and per car park picture
        self.annotate_joined = 0        # joins of a picture already being drawn (a retry joins again)
        self.annotate_retried = 0       # joined picture requests that tried again after a camera error
        self.shed_count = 0
        self.annotate_inferences = 0    # images run for /api/annotate-carpark, apart from the rankings
        # Frame id under which this pod published the count it holds for a car park, so an annotated
        # image drawn later on the same frame can be shared under the same id.
        self._published_frame: dict[str, str] = {}
        # Admission control. The previous version asked the detector for its in-flight
        # count, but that counter only rises inside predict_batch, which happens after the
        # photos have been fetched and decoded. Every request that arrived during those
        # awaits saw a stale zero and was admitted: with a limit of 2 and 20 concurrent
        # annotate calls, the peak in-flight was 20 and nothing was shed. The slot is now
        # taken synchronously at admission and released in a finally, so the limit holds.
        self._admitted = 0
        self._admit_lock = threading.Lock()

    # ------------------------------------------------------------------ find-carparks
    async def find_carparks(self, user_uuid: str, n: int) -> FindOutcome:
        key = (user_uuid, n)
        if (hit := self.user_cache.get(key)) is not None:
            return FindOutcome(hit.results, hit.queried, hit.failed, 0.0, cached=True)

        selected = self.registry.sample(2 * n)
        detections, failed, inference_ms = await self._detect_many(selected)
        ranked = sorted(
            ({"carpark_id": cp.carpark_id, "name": cp.name, "available_spaces": d.available_spaces,
              "occupied_spaces": d.occupied_spaces, "confidence_score": d.confidence_score}
             for cp, d in detections.items()),
            key=lambda r: (-r["available_spaces"], -r["confidence_score"]),
        )
        outcome = FindOutcome(ranked[:n], len(selected), failed, inference_ms, cached=False)
        if ranked:
            self.user_cache.set(key, outcome)
        return outcome

    async def _detect_many(self, carparks: list[CarPark]) -> tuple[dict[CarPark, DetectionResult], int, float]:
        loop = asyncio.get_running_loop()
        results: dict[CarPark, DetectionResult] = {}
        mine: list[tuple[CarPark, asyncio.Future]] = []
        to_wait: list[tuple[CarPark, asyncio.Future]] = []

        # Synchronous up to here: the local single-flight entries are registered before the first
        # await, so a request arriving while this one talks to Redis joins it instead of starting
        # a second lookup of the same car parks.
        for cp in carparks:
            if (d := self.detection_cache.get(cp.carpark_id)) is not None:
                results[cp] = d
            elif (fut := self._pending.get(cp.carpark_id)) is not None:
                to_wait.append((cp, fut))                 # someone is already detecting this one
            else:
                fut = loop.create_future()
                self._pending[cp.carpark_id] = fut
                mine.append((cp, fut))

        failed = 0
        inference_ms = 0.0
        owned = list(mine)                                # the futures this request must settle
        if mine:
            claimed: list[str] = []
            reclaimed: list[str] = []         # locks taken over from a pod that failed, while waiting
            try:
                theirs: list[tuple[CarPark, asyncio.Future]] = []
                if self.shared is not None:
                    # 1. Another pod may already have this count.
                    found = await self.shared.get_many([cp.carpark_id for cp, _ in mine])
                    rest = []
                    for cp, fut in mine:
                        if cp.carpark_id in found:
                            det, left = found[cp.carpark_id]
                            self._adopt(cp, det, left)
                            results[cp] = det
                            if not fut.done():
                                fut.set_result(det)
                        else:
                            rest.append((cp, fut))
                    # 2. Of the rest, run only what no other pod is running. The counts are read again
                    # with the locks, in one transaction: one published since step 1 is used, not
                    # detected again.
                    late: dict[str, tuple[DetectionResult, float]] = {}
                    won, _ = await self.shared.claim([cp.carpark_id for cp, _ in rest], late)
                    claimed = won
                    won_set = set(won)
                    mine, theirs = [], []
                    for cp, fut in rest:
                        if cp.carpark_id in late:
                            det, left = late[cp.carpark_id]
                            self._adopt(cp, det, left)
                            results[cp] = det
                            if not fut.done():
                                fut.set_result(det)
                        elif cp.carpark_id in won_set:
                            mine.append((cp, fut))
                        else:
                            theirs.append((cp, fut))

                # Wait for the other pods while detecting this pod's share. If this pod's part fails
                # (shed, deadline), stop waiting too rather than leave a task polling Redis.
                waiting = (asyncio.ensure_future(self._await_other_pods(theirs, results, reclaimed))
                           if theirs else None)
                try:
                    f1, ms1 = await self._run_local(mine, results)
                except BaseException:
                    if waiting is not None:
                        waiting.cancel()
                    raise
                waited = await waiting if waiting is not None else []
                failed += f1
                inference_ms += ms1
                if waited:                                # the other pod failed or was too slow
                    f2, ms2 = await self._run_local(waited, results)
                    failed += f2
                    inference_ms += ms2
            except BaseException as exc:        # make sure waiters never hang
                for _, fut in owned:
                    _fail_single_flight(fut, exc)
                raise
            finally:
                claimed = claimed + reclaimed
                if self.shared is not None and claimed:
                    # Publishing a count already released its lock. Free the rest (a failed photo
                    # or inference) at once, so other pods stop waiting for a result that will not
                    # come. Done before the local entries are removed, so no request on this pod
                    # can take a lock in between that this would then delete.
                    done_ids = {cp.carpark_id for cp in results}
                    await self.shared.release([c for c in claimed if c not in done_ids])
                for cp, fut in owned:
                    if self._pending.get(cp.carpark_id) is fut:
                        del self._pending[cp.carpark_id]

        for cp, fut in to_wait:
            try:
                # shield: awaiting a future directly means cancelling this request also
                # cancels the SHARED future, and the request that owns the inference then
                # fails with InvalidStateError when it tries to publish its result. One
                # caller timing out must not take the others down with it.
                results[cp] = await asyncio.shield(fut)
            except asyncio.CancelledError:
                raise
            except Exception:
                failed += 1
        return results, failed, inference_ms

    async def _await_other_pods(self, theirs: list[tuple[CarPark, asyncio.Future]],
                                results: dict[CarPark, DetectionResult],
                                reclaimed: list[str]) -> list[tuple[CarPark, asyncio.Future]]:
        """Wait for counts another pod is detecting; return the ones that did not arrive. Car parks
        whose lock this pod took over while waiting are appended to ``reclaimed``."""
        if not theirs:
            return []
        found = await self.shared.wait_for([cp.carpark_id for cp, _ in theirs], reclaimed)
        missing = []
        for cp, fut in theirs:
            if cp.carpark_id in found:
                det, left = found[cp.carpark_id]
                self._adopt(cp, det, left)
                results[cp] = det
                if not fut.done():
                    fut.set_result(det)
            else:
                missing.append((cp, fut))
        return missing

    async def _run_local(self, to_run: list[tuple[CarPark, asyncio.Future]],
                         results: dict[CarPark, DetectionResult]) -> tuple[int, float]:
        """Photograph, decode and detect ``to_run`` on this pod, under one admission slot."""
        failed = 0
        inference_ms = 0.0
        if not to_run:
            return failed, inference_ms
        with self._admission() as hold:
            photos = await asyncio.gather(
                *(self.camera.take_photo(cp) for cp, _ in to_run), return_exceptions=True)
            ok: list[tuple[CarPark, asyncio.Future, Photo]] = []
            for (cp, fut), photo in zip(to_run, photos, strict=True):
                if isinstance(photo, Exception):
                    failed += 1
                    log.warning("photo failed", extra={"data": {"carpark_id": cp.carpark_id, "error": str(photo)}})
                    _fail_single_flight(fut, photo)
                else:
                    ok.append((cp, fut, photo))
            if ok:
                # return_exceptions: a single corrupt frame used to fail the whole
                # gather, so one bad camera lost every car park in the batch.
                decoded = await asyncio.gather(
                    *(asyncio.to_thread(_decode, p.data) for _, _, p in ok),
                    return_exceptions=True)
                usable, images = [], []
                for (cp, fut, photo), img in zip(ok, decoded, strict=True):
                    if isinstance(img, Exception):
                        failed += 1
                        log.warning("decode failed", extra={"data": {"carpark_id": cp.carpark_id,
                                                                    "error": str(img)}})
                        _fail_single_flight(fut, img)
                    else:
                        usable.append((cp, fut, photo))
                        images.append(img)
                ok = usable
            if ok:
                # Draw the picture in the same pass. With a shared cache it is published with the count,
                # so every shared count comes with the picture of its own frame (measured locally with
                # three replicas: without this, pods that had a count but not its frame took new photos
                # to draw it, and annotate stayed 195 of 284 inferences). Without one it still pays:
                # drawing, JPEG and base64 cost about 4% to 5% of an inference (21 ms against 389 ms on
                # one e2-standard-4 core, the GKE node type, imgsz 448, 1280x720 photos; 29 ms against
                # 776 ms under a 1-CPU quota), while a picture asked for later on an undrawn frame costs
                # a whole inference. Drawing wins once a car park's picture is asked for in more than
                # about 5% of its cache lifetimes. It adds about 0.4 to 0.6 s of CPU to a 20-car-park
                # ranking.
                dets = await self.detector.predict_batch(images, annotate=True, hold=hold)
                for (cp, fut, photo), det in zip(ok, dets, strict=True):
                    inference_ms += det.inference_ms
                    self._store(cp, det, photo.data)
                    if det.annotated_jpeg_b64:
                        self.annotation_cache.set(cp.carpark_id, det)
                    results[cp] = det
                    # A waiter that timed out may already have finished this future.
                    if not fut.done():
                        fut.set_result(det)
                if self.shared is not None:
                    await asyncio.gather(*(self._publish(cp.carpark_id, det)
                                           for (cp, _, _), det in zip(ok, dets, strict=True)))
        return failed, inference_ms

    # ------------------------------------------------------------------ annotate-carpark
    async def annotate(self, carpark_id: str) -> AnnotateOutcome:
        cp = self.registry.get(carpark_id)
        if cp is None:
            raise CarParkNotFound(carpark_id)
        # Single-flight, as for rankings: concurrent requests for one car park's picture share one
        # drawing. Before this, a cache miss drew once per request.
        retried = False
        while True:
            if (hit := self.annotation_cache.get(carpark_id)) is not None:
                return AnnotateOutcome(cp, hit, cached=True)
            fut = self._pending_annotate.get(carpark_id)
            if fut is None:
                break
            self.annotate_joined += 1
            try:
                return await asyncio.shield(fut)            # shield: see _detect_many
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise                                   # this request was cancelled
                # The request drawing it was cancelled (its own deadline), not this one: draw it here.
            except CameraError:
                # The drawing this request joined failed at the camera, and without this every request
                # waiting on it got the same 502 (results/annotate-retry/). Each joined request tries
                # once more, and those that fail together retry together, as one new drawing. A request
                # that drew for itself does not retry.
                if retried:
                    raise
                retried = True
                self.annotate_retried += 1
        fut = asyncio.get_running_loop().create_future()
        self._pending_annotate[carpark_id] = fut            # registered before the first await
        try:
            out = await self._draw(cp)
        except BaseException as exc:
            _fail_single_flight(fut, exc)
            raise
        finally:
            if self._pending_annotate.get(carpark_id) is fut:
                del self._pending_annotate[carpark_id]
        if not fut.done():
            fut.set_result(out)
        return out

    async def _draw(self, cp: CarPark) -> AnnotateOutcome:
        carpark_id = cp.carpark_id
        claimed = False
        # Another pod may have drawn the current count's frame already. Only asked when this pod has
        # no frame of its own: one it has is the frame behind its own count, and it draws that one.
        if self.shared is not None and self.frame_cache.get(carpark_id) is None:
            if (found := await self.shared.get_annotated(carpark_id)) is not None:
                return self._adopt_annotated(cp, *found)
            # No picture to share: take the car park's lock, the one rankings take, so only one pod
            # photographs and detects it. The others wait for the count and picture it publishes.
            # The lock and a fresh read of the picture in one transaction: one published since the
            # read above is used, not drawn again.
            claimed, found = await self.shared.claim_annotated(carpark_id)
            if found is not None:
                return self._adopt_annotated(cp, *found)
            if not claimed:
                # On (None, True) the owner failed and this pod took its lock: draw under it.
                found, claimed = await self.shared.wait_for_annotated(carpark_id)
                if found is not None:
                    return self._adopt_annotated(cp, *found)
        released = False
        try:
            # Draw on the frame behind the current count when there is one, so the image and the
            # ranking agree. Only a car park with no fresh count gets a new photo.
            frame = self.frame_cache.get(carpark_id)
            with self._admission() as hold:
                data = frame if frame is not None else (await self.camera.take_photo(cp)).data  # may raise CameraError
                image = await asyncio.to_thread(_decode, data)
                det = (await self.detector.predict_batch([image], annotate=True, hold=hold))[0]
                self.annotate_inferences += 1
            if frame is None:
                self._store(cp, det, data)
                if self.shared is not None:
                    await self._publish(carpark_id, det)              # the count and its picture; frees the lock
                    released = True
            elif self.shared is not None and (fid := self._published_frame.get(carpark_id)) is not None:
                await self.shared.put_image(carpark_id, fid, det.annotated_jpeg_b64)
            # A detection that finished while this one ran has a newer frame; do not pin an
            # annotation of the older one in front of it.
            if frame is None or self.frame_cache.get(carpark_id) is frame:
                self.annotation_cache.set(carpark_id, det)
            return AnnotateOutcome(cp, det, cached=False)
        finally:
            if claimed and not released:
                # Shed, camera failure, deadline, or a ranking on this pod supplied the frame meanwhile:
                # free the lock now so other pods stop waiting for a picture that will not come.
                await self.shared.release([carpark_id])

    def _adopt_annotated(self, cp: CarPark, det: DetectionResult, seconds_left: float) -> AnnotateOutcome:
        self._adopt(cp, DetectionResult(det.available_spaces, det.occupied_spaces, det.confidence_score, 0.0),
                    seconds_left)
        self.annotation_cache.set(cp.carpark_id, det, ttl=seconds_left)
        return AnnotateOutcome(cp, det, cached=True)

    # ------------------------------------------------------------------ helpers
    @contextmanager
    def _admission(self):
        """Hold one inference slot for the whole life of the work, or shed.

        Entered before the photos are fetched, not just before predict_batch, because the
        fetch and decode are awaits during which further requests would otherwise be
        admitted against a counter that has not moved yet.
        """
        with self._admit_lock:
            if self._admitted >= self.settings.inference_queue_limit:
                self.shed_count += 1
                raise ServiceOverloaded()
            self._admitted += 1
        hold: dict = {}
        try:
            yield hold
        finally:
            # A cancelled request does not stop the worker thread it already started, so
            # releasing here would free a slot while the CPU is still occupied. If the batch
            # is still running, let the thread's own completion release it.
            work = hold.get("work")
            if work is not None and not work.done():
                work.add_done_callback(lambda _f: self._release_slot())
            else:
                self._release_slot()

    def _release_slot(self) -> None:
        with self._admit_lock:
            self._admitted -= 1

    @property
    def in_flight(self) -> int:
        return self._admitted

    def _store(self, cp: CarPark, det: DetectionResult, frame: bytes) -> None:
        # Cache the count-only result (drop the annotated image to keep memory small).
        self.detection_cache.set(cp.carpark_id, DetectionResult(det.available_spaces, det.occupied_spaces,
                                                                det.confidence_score, det.inference_ms))
        self.frame_cache.set(cp.carpark_id, frame)
        self.annotation_cache.discard(cp.carpark_id)    # it showed the previous frame
        self.registry.update_status(cp.carpark_id, det.available_spaces, det.occupied_spaces, det.confidence_score)

    async def _publish(self, carpark_id: str, det: DetectionResult) -> None:
        frame = await self.shared.put(carpark_id, det)
        if frame is not None:
            self._published_frame[carpark_id] = frame
        else:
            self._published_frame.pop(carpark_id, None)

    def _adopt(self, cp: CarPark, det: DetectionResult, seconds_left: float) -> None:
        """Take a count another pod detected. It is cached here only for what is left of its shared
        lifetime, and this pod's frame and annotation of the car park are dropped: they show a
        different moment, and /api/annotate-carpark must not draw an old frame next to a new count."""
        self.detection_cache.set(cp.carpark_id, det, ttl=seconds_left)
        self._published_frame.pop(cp.carpark_id, None)
        self.frame_cache.discard(cp.carpark_id)
        self.annotation_cache.discard(cp.carpark_id)
        self.registry.update_status(cp.carpark_id, det.available_spaces, det.occupied_spaces, det.confidence_score)

    def stats(self) -> dict:
        return {
            "detector": self.detector.stats(),
            "detection_cache": self.detection_cache.stats(),
            "user_cache": self.user_cache.stats(),
            "annotation_cache": self.annotation_cache.stats(),
            "pending_single_flight": len(self._pending),
            "admitted": self._admitted,
            "requests_shed": self.shed_count,
            "annotate_inferences": self.annotate_inferences,
            "annotate_joined": self.annotate_joined,
            "annotate_retried": self.annotate_retried,
            "pending_annotate": len(self._pending_annotate),
            "shared_cache": self.shared.stats() if self.shared is not None else {"enabled": False},
        }



def _fail_single_flight(fut: asyncio.Future, exc: BaseException) -> None:
    """Fail a single-flight future without asyncio logging an unretrieved exception.

    A future that no second request joined has no waiter to consume its exception, so
    asyncio logs a full traceback at ERROR when it is collected. Measured during an
    overload run (99 car parks on one pod): 124 such ERROR lines in 90 s, each one a
    multi-line traceback written while the CPU was already exhausted - load shedding,
    a handled condition, was reported as if the service were faulting. Retrieving the
    exception in a done-callback marks it consumed and leaves the log clean.
    """
    if fut.done():
        return
    fut.set_exception(exc)
    fut.add_done_callback(lambda f: f.cancelled() or f.exception())


def _decode(data: bytes) -> Image.Image:
    """Decode camera bytes, reporting a corrupt frame as a camera fault.

    PIL raises UnidentifiedImageError (an OSError), which no router catches, so one
    truncated or non-image response turned into HTTP 500 - a server fault for what is a
    bad frame from one camera.
    """
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        return img.convert("RGB")
    except Exception as exc:                                  # noqa: BLE001
        raise CameraError(f"undecodable image ({exc})") from exc
