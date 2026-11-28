"""The simulated car-park camera: GET /api/takephoto?carpark_id=CBD_001."""

import base64
import logging

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.schemas import TakePhotoResponse

log = logging.getLogger("smartpark.camera")
router = APIRouter(prefix="/api", tags=["camera"])


@router.get("/takephoto", response_model=TakePhotoResponse, responses={404: {"description": "Unknown carpark_id"}})
async def take_photo(request: Request, carpark_id: str = Query(..., min_length=1, max_length=32)):
    registry = request.app.state.registry
    if carpark_id not in registry:
        return JSONResponse(status_code=404, content={"carpark_id": carpark_id, "status": "error",
                                                     "msg": f"unknown carpark_id {carpark_id!r}"})
    try:
        photo = await request.app.state.camera.capture(carpark_id)
    except OSError as exc:
        # An unreadable or truncated file is a camera fault, not a server bug: the platform
        # side already maps that to 502, and this endpoint should agree with it.
        log.warning("capture failed", extra={"data": {"carpark_id": carpark_id, "error": str(exc)}})
        return JSONResponse(status_code=502, content={"carpark_id": carpark_id, "status": "error",
                                                     "msg": f"camera read failed: {exc}"})
    return TakePhotoResponse(carpark_id=carpark_id, image_filename=photo.filename, captured_at=photo.captured_at,
                             image_base64=base64.b64encode(photo.data).decode("ascii"))
