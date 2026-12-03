"""YOLO inference wrapper.

The key design point of the whole service lives here: YOLO inference is
CPU-bound and synchronous.  If it ran inside an ``async def`` route it would
block the event loop and every other request would stall.  Instead:

* a small **pool of model instances** (one per worker) sits in a ``queue.Queue``;
* a dedicated ``ThreadPoolExecutor`` runs ``predict`` off the event loop;
* the coroutine ``predict_batch`` awaits ``run_in_executor`` so the loop keeps
  serving cheap requests (health checks, camera photos, cached answers) while
  the model works;
* images are passed to YOLO in batches, but **capped at max_batch_size**: one
  forward pass over the 20 images of an n=10 request once exceeded the memory
  limit and the kernel killed the pod, so a request is split into chunks and
  memory is bounded by the chunk instead of by n;
* batching is worth having but not dramatic - measured 5341 ms for 6 images in
  one call against ~7152 ms one at a time, i.e. 25%, and chunk sizes above 6
  buy no further speed at all while costing memory.

``FakeDetector`` returns made-up counts, fixed per frame, and is used by the test-suite and for
local development without the 44 MB weights.
"""

import asyncio
import base64
import hashlib
import io
import logging
import os
import queue
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from PIL import Image, ImageDraw

from app.services import demo_lot

log = logging.getLogger("smartpark.detector")


@dataclass
class DetectionResult:
    available_spaces: int
    occupied_spaces: int
    confidence_score: float      # mean confidence of all boxes in the image
    inference_ms: float          # YOLO forward pass only
    annotated_jpeg_b64: str | None = None


class BaseDetector:
    backend = "base"
    class_names: dict[int, str] = {}

    async def predict_batch(self, images: list[Image.Image], annotate: bool = False,
                            hold: dict | None = None) -> list[DetectionResult]:
        raise NotImplementedError

    def warmup(self) -> None:
        pass

    def stats(self) -> dict:
        return {"backend": self.backend}

    def close(self) -> None:
        pass


class YoloDetector(BaseDetector):
    backend = "yolo"

    def __init__(self, model_path: str, workers: int = 1, torch_threads: int = 1,
                 imgsz: int = 640, conf: float = 0.25, jpeg_quality: int = 80,
                 max_batch_size: int = 6):
        import torch
        from ultralytics import YOLO

        self._torch = torch
        self.torch_threads = torch_threads
        torch.set_num_threads(torch_threads)
        self.imgsz, self.conf, self.jpeg_quality = imgsz, conf, jpeg_quality
        self.max_batch_size = max_batch_size
        self.workers = workers
        if not os.path.exists(model_path):
            raise RuntimeError(
                f"model weights not found at {model_path!r}. The weights are not part of this "
                "repository: set SMARTPARK_MODEL_PATH to a YOLO weights file, or run with "
                "SMARTPARK_DETECTOR_BACKEND=fake (see `make demo`) to start without one."
            )
        self._pool: queue.Queue = queue.Queue()
        t0 = time.perf_counter()
        for _ in range(workers):
            self._pool.put(YOLO(model_path, task="detect"))
        first = self._pool.queue[0]
        self.class_names = dict(first.names)
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="yolo")
        self._in_flight = 0
        self._lock = threading.Lock()
        self.total_images = 0
        self.total_inference_ms = 0.0
        log.info("model loaded", extra={"data": {"model_path": model_path, "workers": workers,
                                                  "torch_threads": torch_threads, "classes": self.class_names,
                                                  "load_ms": round((time.perf_counter() - t0) * 1000)}})

    def _pin_threads(self) -> None:
        """Re-assert the intra-op thread count.

        `torch.set_num_threads()` in __init__ is not enough: ultralytics resets it during
        the first `predict()`, so the setting is silently undone before any real traffic
        arrives. Measured in-pod on an e2-standard-4 with a 1-vCPU quota: the count read
        back as 3 after the first predict, and inference ran at 1019.9 ms/image against
        471.1 ms/image once re-asserted - 2.17x slower, because exceeding the CPU quota
        makes the kernel throttle the container (see `torch_threads` in docs/DECISIONS.md).
        """
        if self._torch.get_num_threads() != self.torch_threads:
            self._torch.set_num_threads(self.torch_threads)

    def warmup(self) -> None:
        """Run one dummy prediction per model instance so first real requests are fast."""
        blank = Image.new("RGB", (1280, 720), (90, 90, 90))
        models = [self._pool.get() for _ in range(self.workers)]
        try:
            for m in models:
                m.predict(blank, imgsz=self.imgsz, conf=self.conf, verbose=False)
        finally:
            for m in models:
                self._pool.put(m)
        self._pin_threads()
        log.info("warmup complete",
                 extra={"data": {"torch_threads": self._torch.get_num_threads()}})

    @property
    def in_flight(self) -> int:
        return self._in_flight

    def _predict_sync(self, images: list[Image.Image], annotate: bool) -> list[DetectionResult]:
        """Run inference, splitting into chunks that fit the container's memory limit.

        Peak RSS grows roughly linearly with batch size (~51 MiB per 1280x720 image on
        top of a ~996 MiB baseline; the input size of that measurement was not recorded,
        and 996 + 20 x 51 matches the ~2 GiB OOM at imgsz 640). At imgsz 640 one forward pass over 2n=20 images
        exceeds a 1.5 GiB limit and the kernel OOM-kills the pod (results/memory/), and at
        448 it comes close, so the work is chunked.
        Chunking costs a little throughput versus one large pass, and buys bounded memory.
        """
        self._pin_threads()               # cheap; ultralytics resets it on the first predict
        model = self._pool.get()          # borrow a model instance (blocks if all busy)
        try:
            out: list[DetectionResult] = []
            for i in range(0, len(images), self.max_batch_size):
                chunk = images[i:i + self.max_batch_size]
                for r in model.predict(chunk, imgsz=self.imgsz, conf=self.conf, verbose=False):
                    out.append(self._to_result(r, annotate))
            return out
        finally:
            self._pool.put(model)

    def _to_result(self, r, annotate: bool) -> DetectionResult:
        names = r.names
        available = occupied = 0
        confs: list[float] = []
        for box in r.boxes:
            label = names[int(box.cls[0].item())]
            conf = float(box.conf[0].item())
            confs.append(conf)
            if label == "empty":
                available += 1
            elif label == "occupied":
                occupied += 1
        inference_ms = float(r.speed.get("inference", 0.0))
        b64 = None
        if annotate:
            rgb = r.plot()[:, :, ::-1]          # ultralytics returns BGR
            buf = io.BytesIO()
            Image.fromarray(rgb).save(buf, format="JPEG", quality=self.jpeg_quality)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return DetectionResult(
            available_spaces=available,
            occupied_spaces=occupied,
            confidence_score=round(sum(confs) / len(confs), 3) if confs else 0.0,
            inference_ms=round(inference_ms, 1),
            annotated_jpeg_b64=b64,
        )

    async def predict_batch(self, images: list[Image.Image], annotate: bool = False,
                            hold: dict | None = None) -> list[DetectionResult]:
        """Run one batch on the worker thread.

        Cancelling the awaiting coroutine does not stop a thread that has already started:
        `concurrent.futures` cannot interrupt running work. Releasing the accounting at the
        await point would therefore report capacity that the pool does not have, and let new
        work be admitted behind an inference that is still burning the only worker. Both the
        in-flight count and the caller's admission slot (via `hold`) are released from the
        thread's own completion callback instead, so they track the work and not the waiter.
        """
        t0 = time.perf_counter()
        cfut = self._executor.submit(self._predict_sync, images, annotate)
        if hold is not None:
            hold["work"] = cfut
        with self._lock:
            self._in_flight += 1
        cfut.add_done_callback(lambda f: self._batch_done(f, len(images), t0))
        return await asyncio.wrap_future(cfut)

    def _batch_done(self, fut, n_images: int, t0: float) -> None:
        with self._lock:
            self._in_flight -= 1
        if fut.cancelled() or fut.exception() is not None:
            return
        with self._lock:
            self.total_images += n_images
            self.total_inference_ms += sum(o.inference_ms for o in fut.result())
        log.debug("batch done", extra={"data": {"images": n_images, "wall_ms": round((time.perf_counter() - t0) * 1000)}})

    def stats(self) -> dict:
        return {"backend": self.backend, "in_flight": self._in_flight, "workers": self.workers,
                "max_batch_size": self.max_batch_size, "total_images": self.total_images,
                "avg_inference_ms": round(self.total_inference_ms / self.total_images, 1) if self.total_images else None}

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


class FakeDetector(BaseDetector):
    """Stand-in used by demo mode, local development and the tests (no weights needed).

    It is not a model. On a demo lot picture (see demo_lot.py) it counts the cars that were drawn and
    boxes the bays the way the real detector does, so the counts, the picture and the boxes agree. On any
    other image it returns made-up counts, fixed per frame."""

    backend = "fake"
    class_names = {0: "empty", 1: "occupied"}

    def __init__(self, delay_seconds: float = 0.02, jpeg_quality: int = 80):
        self.delay = delay_seconds
        self.jpeg_quality = jpeg_quality
        self._in_flight = 0
        self.total_images = 0
        self.batches = 0

    @property
    def in_flight(self) -> int:
        return self._in_flight

    async def predict_batch(self, images: list[Image.Image], annotate: bool = False,
                            hold: dict | None = None) -> list[DetectionResult]:
        self._in_flight += 1
        self.batches += 1
        self.total_images += len(images)
        try:
            await asyncio.sleep(self.delay * len(images))
        finally:
            self._in_flight -= 1
        out = []
        for img in images:
            # Seeded by the pixels: like the real model, the same frame always gives the same
            # result, so a cached count and the annotated image of its frame agree.
            rng = random.Random(hashlib.blake2b(img.tobytes(), digest_size=8).digest())
            lot = demo_lot.read(img)
            if lot is not None:
                taken = sum(1 for _, occupied in lot if occupied)
                free, occupied_n = len(lot) - taken, taken
                confidence = round(rng.uniform(0.85, 0.95), 3)
                frame = self._draw(img, lot, rng) if annotate else None
            else:
                free, occupied_n = rng.randint(0, 60), rng.randint(0, 60)
                confidence = round(rng.uniform(0.8, 0.95), 3)
                frame = img if annotate else None
            b64 = None
            if frame is not None:
                buf = io.BytesIO()
                frame.convert("RGB").save(buf, format="JPEG", quality=self.jpeg_quality)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            out.append(DetectionResult(free, occupied_n, confidence, self.delay * 1000, b64))
        return out

    @staticmethod
    def _draw(img: Image.Image, lot, rng: random.Random) -> Image.Image:
        """Box every bay, blue if empty and cyan if occupied, with a label, like the real detector's output."""
        frame = img.convert("RGB")
        d = ImageDraw.Draw(frame)
        for (x0, y0, x1, y1), occupied in lot:
            colour = (0, 200, 220) if occupied else (30, 60, 255)
            d.rectangle([x0 - 4, y0 - 4, x1 + 4, y1 + 4], outline=colour, width=2)
            label = f"{'occupied' if occupied else 'empty'} {rng.uniform(0.85, 0.95):.2f}"
            d.rectangle([x0 - 4, y0 - 15, x0 - 4 + 7 * len(label), y0 - 4], fill=colour)
            d.text((x0 - 2, y0 - 14), label, fill=(0, 0, 0) if occupied else (255, 255, 255))
        return frame

    def stats(self) -> dict:
        return {"backend": self.backend, "in_flight": self._in_flight,
                "total_images": self.total_images, "batches": self.batches}


def build_detector(settings) -> BaseDetector:
    if settings.detector_backend == "fake":
        log.warning("using FAKE detector – results are random")
        return FakeDetector(jpeg_quality=settings.annotation_jpeg_quality)
    return YoloDetector(settings.model_path, settings.inference_workers, settings.torch_threads,
                        settings.imgsz, settings.conf_threshold, settings.annotation_jpeg_quality,
                        settings.max_batch_size)
