"""Business logic for the two core APIs.

``find_carparks``:
  1. per-(uuid, n) response cache – a user hammering the same query gets the
     same answer for a few seconds at zero cost;
  2. pick ``k = min(2n, total)`` random car parks (at least 2n are queried);
  3. for each car park: serve from the per-car-park detection cache, or join
     an in-progress detection ("single-flight"), or fetch the photo + run YOLO;
  4. all uncached photos are fetched concurrently and sent to YOLO as **one
     batch**; results are cached and pushed to the registry (for the car-park list);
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
    def __init__(self, settings: Settings, registry: CarParkRegistry, camera: CameraService, detector: BaseDetector):
        self.settings = settings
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
        self.shed_count = 0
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
        to_run: list[tuple[CarPark, asyncio.Future]] = []
        to_wait: list[tuple[CarPark, asyncio.Future]] = []

        for cp in carparks:
            if (d := self.detection_cache.get(cp.carpark_id)) is not None:
                results[cp] = d
            elif (fut := self._pending.get(cp.carpark_id)) is not None:
                to_wait.append((cp, fut))                 # someone is already detecting this one
            else:
                fut = loop.create_future()
                self._pending[cp.carpark_id] = fut
                to_run.append((cp, fut))

        failed = 0
        inference_ms = 0.0
        if to_run:
            try:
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
                        dets = await self.detector.predict_batch(images, hold=hold)
                        for (cp, fut, photo), det in zip(ok, dets, strict=True):
                            inference_ms += det.inference_ms
                            self._store(cp, det, photo.data)
                            results[cp] = det
                            # A waiter that timed out may already have finished this future.
                            if not fut.done():
                                fut.set_result(det)
            except BaseException as exc:        # make sure waiters never hang
                for _, fut in to_run:
                    _fail_single_flight(fut, exc)
                raise
            finally:
                for cp, _ in to_run:
                    self._pending.pop(cp.carpark_id, None)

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

    # ------------------------------------------------------------------ annotate-carpark
    async def annotate(self, carpark_id: str) -> AnnotateOutcome:
        cp = self.registry.get(carpark_id)
        if cp is None:
            raise CarParkNotFound(carpark_id)
        if (hit := self.annotation_cache.get(carpark_id)) is not None:
            return AnnotateOutcome(cp, hit, cached=True)
        # Draw on the frame behind the current count when there is one, so the image and the
        # ranking agree. Only a car park with no fresh count gets a new photo.
        frame = self.frame_cache.get(carpark_id)
        with self._admission() as hold:
            data = frame if frame is not None else (await self.camera.take_photo(cp)).data  # may raise CameraError
            image = await asyncio.to_thread(_decode, data)
            det = (await self.detector.predict_batch([image], annotate=True, hold=hold))[0]
        if frame is None:
            self._store(cp, det, data)
        # A detection that finished while this one ran has a newer frame; do not pin an
        # annotation of the older one in front of it.
        if frame is None or self.frame_cache.get(carpark_id) is frame:
            self.annotation_cache.set(carpark_id, det)
        return AnnotateOutcome(cp, det, cached=False)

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

    def stats(self) -> dict:
        return {
            "detector": self.detector.stats(),
            "detection_cache": self.detection_cache.stats(),
            "user_cache": self.user_cache.stats(),
            "annotation_cache": self.annotation_cache.stats(),
            "pending_single_flight": len(self._pending),
            "admitted": self._admitted,
            "requests_shed": self.shed_count,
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
