"""The public, user-facing endpoints."""

import asyncio
import logging

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.schemas import AnnotateResponse, FindCarparksResponse
from app.services.camera import CameraError
from app.services.parking import CarParkNotFound, ParkingService, ServiceOverloaded

log = logging.getLogger("smartpark.core")
router = APIRouter(prefix="/api", tags=["core"])


def _svc(request: Request) -> ParkingService:
    return request.app.state.parking


@router.get("/find-carparks", response_model=FindCarparksResponse,
            responses={503: {"description": "Service overloaded – retry later"}})
async def find_carparks(
    request: Request,
    uuid: str = Query(..., min_length=1, max_length=128, description="Caller id, echoed back in the response"),
    n: int = Query(3, ge=1, description="How many car parks to return (capped at SMARTPARK_MAX_N)"),
):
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


@router.get("/annotate-carpark", response_model=AnnotateResponse,
            responses={404: {"description": "Unknown carpark_id"}, 502: {"description": "Camera unavailable"},
                       503: {"description": "Service overloaded"}})
async def annotate_carpark(request: Request, carpark_id: str = Query(..., min_length=1, max_length=32)):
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
