"""The simulated car-park camera: GET /api/takephoto?carpark_id=CBD_001."""

import base64
import logging

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.routers import _docs
from app.schemas import TakePhotoResponse

log = logging.getLogger("smartpark.camera")
router = APIRouter(prefix="/api", tags=["Camera"])


@router.get("/takephoto", response_model=TakePhotoResponse, summary="Take a photo from a car park's camera",
            responses={404: _docs.NOT_FOUND, 422: _docs.INVALID, 502: _docs.CAMERA_FAILED})
async def take_photo(
    request: Request,
    carpark_id: str = Query(..., min_length=1, max_length=32, examples=["CBD_006"],
                            description="Id of the car park whose camera to read."),
):
    """The simulated camera. It returns a stored frame as a base64 JPEG, with no detection.

    The platform calls this endpoint on each car park's camera URL, so it stands in for the
    cameras a real deployment would have. A frame that cannot be read is a camera fault, so it
    answers `502`, not `500`.
    """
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
