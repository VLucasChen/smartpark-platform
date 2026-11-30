"""The public, user-facing endpoints: find the best car parks and view a car park's frame."""

import asyncio
import logging

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.routers import _docs
from app.schemas import AnnotateResponse, FindCarparksResponse
from app.services.camera import CameraError
from app.services.parking import CarParkNotFound, ParkingService, ServiceOverloaded

log = logging.getLogger("smartpark.core")
router = APIRouter(prefix="/api", tags=["Car parks"])


def _svc(request: Request) -> ParkingService:
    return request.app.state.parking


@router.get(
    "/find-carparks", response_model=FindCarparksResponse,
    summary="Find the car parks with the most free spaces",
    responses={422: _docs.INVALID, 502: _docs.CAMERA_FAILED, 503: _docs.OVERLOADED, 504: _docs.DEADLINE})
async def find_carparks(
    request: Request,
    uuid: str = Query(..., min_length=1, max_length=128, examples=["6f1c2e9a-6c0e-4c53-9d8a-2f7a8d1c0b11"],
                      description="An id for the caller. It is echoed back and used to count active users, "
                                  "so use one stable id per user, such as a random UUID."),
    n: int = Query(3, ge=1, examples=[3],
                   description="How many car parks to return. Capped at the configured maximum and at half "
                               "the number of car parks; the response says so in `msg` when it clamps."),
):
    """Sample car parks, count free bays in each camera frame, and return the best `n`.

    The service picks `2n` car parks at random, takes a frame from each camera, and runs the
    detector on the frames it does not already have a recent count for. It ranks the car parks
    by free spaces, then by confidence, and returns the top `n`.

    **Caching.** A car park's count is reused for 60 seconds, and a repeat of the same
    `(uuid, n)` query is answered from a 5 second cache, so `speed_inference` is often `0.0 ms`.
    Concurrent requests for the same car park share one detector run.

    **Load shedding.** Beyond 32 requests in flight the service answers `503` with `Retry-After`
    rather than queueing work it cannot finish.
    """
    svc = _svc(request)
    settings = request.app.state.settings
    notes: list[str] = []
    requested_n = n          # what the caller asked for, echoed back unchanged
    # The design requires at least 2n car parks to be queried, so the effective cap is not
    # max_n alone but also half the registry. With the smallest configuration
    # allowed (10 car parks) and max_n=10, a request for n=10 used to return 10 results
    # after querying only 10 car parks, which silently breaks the 2n rule. Clamping to
    # both bounds keeps every supported configuration compliant.
    ceiling = min(settings.max_n, len(svc.registry) // 2)
    if n > ceiling:
        why = "max_n" if settings.max_n <= len(svc.registry) // 2 else f"{len(svc.registry)} car parks (2n must fit)"
        notes.append(f"n clamped from {n} to {ceiling} by {why}")
        n = ceiling
    try:
        out = await asyncio.wait_for(svc.find_carparks(uuid, n),
                                     timeout=settings.request_timeout_seconds)
    except TimeoutError:
        log.warning("request timed out", extra={"data": {"uuid": uuid, "n": n,
                                                         "timeout_s": settings.request_timeout_seconds}})
        return JSONResponse(status_code=504, headers={"Retry-After": "5"},
                            content={"uuid": uuid, "status": "error", "requested_n": requested_n, "results": [],
                                     "msg": f"request exceeded {settings.request_timeout_seconds:.0f}s deadline"})
    except ServiceOverloaded:
        return JSONResponse(status_code=503, headers={"Retry-After": "1"},
                            content={"uuid": uuid, "status": "error", "msg": "service overloaded, retry shortly",
                                     "requested_n": requested_n, "results": []})
    if not out.results:
        return JSONResponse(status_code=502,
                            content={"uuid": uuid, "status": "error", "msg": "all car park cameras failed",
                                     "requested_n": requested_n, "results": []})
    if out.failed:
        notes.append(f"{out.failed} camera(s) unavailable and skipped")
    if out.cached:
        notes.append("served from cache")
    elif len(out.results) < n:
        notes.append(f"only {len(out.results)} car park(s) could be evaluated")
    return FindCarparksResponse(
        uuid=uuid, msg="; ".join(notes) or "success", speed_inference=f"{out.inference_ms:.1f} ms",
        requested_n=requested_n, returned_n=len(out.results), queried_carparks=out.queried,
        cached=out.cached,
        results=out.results,
    )


@router.get(
    "/annotate-carpark", response_model=AnnotateResponse,
    summary="View a car park's camera frame with the detections drawn on it",
    responses={404: _docs.NOT_FOUND, 422: _docs.INVALID, 502: _docs.CAMERA_FAILED, 503: _docs.OVERLOADED,
               504: _docs.DEADLINE})
async def annotate_carpark(
    request: Request,
    carpark_id: str = Query(..., min_length=1, max_length=32, examples=["CBD_006"],
                            description="Id of the car park, as returned by `find-carparks` or `ops/carparks`."),
):
    """Return a frame with every bay boxed and labelled empty or occupied, as a base64 JPEG.

    When the car park has a current count, the frame is the one that count was made from, so
    this image and the ranking from `find-carparks` describe the same moment. Only a car park
    with no recent count gets a new photo.
    """
    svc = _svc(request)
    timeout = request.app.state.settings.request_timeout_seconds
    try:
        out = await asyncio.wait_for(svc.annotate(carpark_id), timeout=timeout)
    except TimeoutError:
        log.warning("annotate timed out", extra={"data": {"carpark_id": carpark_id, "timeout_s": timeout}})
        return JSONResponse(status_code=504, headers={"Retry-After": "5"},
                            content={"carpark_id": carpark_id, "status": "error",
                                     "msg": f"request exceeded {timeout:.0f}s deadline"})
    except CarParkNotFound:
        return JSONResponse(status_code=404, content={"carpark_id": carpark_id, "status": "error",
                                                     "msg": f"unknown carpark_id {carpark_id!r}"})
    except ServiceOverloaded:
        return JSONResponse(status_code=503, headers={"Retry-After": "1"},
                            content={"carpark_id": carpark_id, "status": "error", "msg": "service overloaded, retry shortly"})
    except CameraError as exc:
        log.warning("camera error", extra={"data": {"carpark_id": carpark_id, "error": str(exc)}})
        return JSONResponse(status_code=502, content={"carpark_id": carpark_id, "status": "error", "msg": str(exc)})
    d = out.detection
    return AnnotateResponse(
        carpark_id=carpark_id, msg="served from cache" if out.cached else "success", name=out.carpark.name,
        available_spaces=d.available_spaces, occupied_spaces=d.occupied_spaces,
        speed_inference=f"{d.inference_ms:.1f} ms", cached=out.cached, image_base64=d.annotated_jpeg_b64,
    )
