"""Kubernetes probes.

/healthz  — liveness: is the process alive? Deliberately shallow. A deep check here would
            restart a pod that is merely slow, turning a hiccup into a crash loop.
/readyz   — readiness: can this pod actually serve a request? Deep enough to catch a model
            that loaded but cannot infer, because a pod that answers 200 while broken keeps
            receiving traffic from the load balancer.

The deep check never runs *inside* the probe request. Measured under overload (99 car parks,
30 users, one pod): a probe that awaited inference exceeded the kubelet's 3 s timeout 16 times
in 99 s and the pod was marked NotReady while it was healthy, only busy — which removes the
last endpoint from the Service and turns congestion into an outage. The verdict is therefore
refreshed in the background and the probe answers from the last known result immediately.
"""

import asyncio
import logging
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from PIL import Image

router = APIRouter(tags=["Health"])
log = logging.getLogger("smartpark.health")

# (monotonic timestamp, healthy). timestamp 0.0 means "never probed".
_last_probe: tuple[float, bool] = (0.0, False)
_refresh: asyncio.Task | None = None
_refresh_started: float = 0.0
_refresh_images: int = 0

# How long a background probe may stay unfinished before the pod is called degraded. It is
# deliberately not a plain timeout: under overload the probe queues behind admitted work and a
# short deadline would evict a pod that is busy but healthy - the failure this file exists to
# avoid. The test is "pending for this long AND the detector completed no image in the
# meantime", which a busy pod never satisfies and a wedged one always does.
_WEDGED_SECONDS = 60.0


def _images_done(detector) -> int:
    try:
        return int(detector.stats().get("total_images") or 0)
    except Exception:                                  # noqa: BLE001 - stats must never break a probe
        return 0


async def _run_probe(detector) -> None:
    """Prove the model can still run a forward pass. Never raises."""
    global _last_probe
    try:
        await detector.predict_batch([Image.new("RGB", (64, 64), (128, 128, 128))])
        healthy = True
    except Exception as exc:  # noqa: BLE001 - any failure means this pod cannot serve
        log.warning("readiness probe inference failed", extra={"data": {"error": str(exc)}})
        healthy = False
    _last_probe = (time.monotonic(), healthy)


@router.get("/healthz", summary="Liveness: is the process alive?")
async def healthz():
    """Deliberately shallow. A deep check here would restart a pod that is merely slow."""
    return {"status": "ok"}


@router.get(
    "/readyz", summary="Readiness: can this pod serve a request?",
    responses={503: {"description": "Still starting, or the model cannot run inference.",
                     "content": {"application/json": {"example": {"status": "starting"}}}}})
async def readyz(request: Request):
    """Reports the result of a real forward pass, refreshed in the background.

    The probe answers from the last result at once instead of waiting for inference, because a
    probe that waits times out on a busy pod and takes a healthy pod out of the Service.
    """
    global _refresh
    if not getattr(request.app.state, "ready", False):
        return JSONResponse(status_code=503, content={"status": "starting"})

    detector = request.app.state.parking.detector
    cache_seconds = request.app.state.settings.readiness_probe_cache_seconds
    cached_at, cached_ok = _last_probe
    # "Never probed" must not be inferred from the clock: time.monotonic() counts from the
    # host's boot, so on a freshly started host (Cloud Run's sandboxes) `now - 0.0` can be
    # smaller than the cache window and a first probe would be skipped, leaving nothing to await.
    stale = cached_at == 0.0 or cache_seconds <= 0 or time.monotonic() - cached_at >= cache_seconds

    global _refresh_started, _refresh_images
    if stale and (_refresh is None or _refresh.done()):
        _refresh = asyncio.create_task(_run_probe(detector))
        _refresh_started, _refresh_images = time.monotonic(), _images_done(detector)
    elif (_refresh is not None and not _refresh.done()
          and time.monotonic() - _refresh_started > _WEDGED_SECONDS
          and _images_done(detector) == _refresh_images):
        # The probe has not come back and nothing else finished either: this pod is not slow,
        # it is stuck, and a cached "ready" would keep sending it traffic for ever.
        log.warning("readiness probe has not completed and no inference finished",
                    extra={"data": {"pending_s": round(time.monotonic() - _refresh_started)}})
        return JSONResponse(status_code=503,
                            content={"status": "degraded", "msg": "inference is not making progress"})

    if cached_at == 0.0:
        # No verdict yet. This only happens during start-up, where the startupProbe is
        # the caller and the pod is not carrying traffic, so waiting here is safe.
        await _refresh
        cached_at, cached_ok = _last_probe

    if not cached_ok:
        return JSONResponse(status_code=503,
                            content={"status": "degraded", "msg": "model cannot run inference"})
    return {"status": "ready", "detector": detector.backend}
