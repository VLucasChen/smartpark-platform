"""Application factory + lifespan.

Startup order matters: registry → camera → detector (slow: loads weights) →
parking service → mark ready.  Kubernetes' readiness probe hits /readyz, so a
pod receives traffic only once the model is loaded and warmed up.
"""

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.config import Settings, get_settings
from app.errors import error_response
from app.logging_config import configure_logging
from app.middleware import ConnectionRecyclingMiddleware, RequestContextMiddleware
from app.routers import camera, core, health, ops
from app.services.camera import CameraService
from app.services.dashboard import DashboardRenderer
from app.services.detector import build_detector
from app.services.parking import ParkingService
from app.services.registry import CarParkRegistry
from app.services.request_log import RequestLog
from app.services.shared_cache import build_shared_cache

log = logging.getLogger("smartpark.main")
STATIC_DIR = Path(__file__).parent / "static"

API_DESCRIPTION = """\
Find the car parks with the most free spaces, counted by a YOLO detector on camera frames.

**How a count is made.** Each car park has a camera. A request samples some of them, runs the detector on the
frames it has no recent count for, and ranks the car parks by free bays. The count describes the frame it was
made from, not the live car park, and it can be up to 60 seconds old.

**Errors.** Every error has `status`, `msg` and `request_id`, and its own status code: `404` unknown car park or
path, `422` invalid parameters, `502` a camera or frame failed, `503` overloaded (with `Retry-After`), `504` past
the 60 second deadline. Some add the fields of the call, such as `carpark_id`, and a validation error adds `errors`.
The `request_id` is also sent as the `x-request-id` header and written to the server log. The health probes are for
Kubernetes and answer with a small `status` body of their own.

**Demo mode.** A hosted demo runs a stand-in detector, not YOLO, that counts the cars in synthetic pictures, so its counts match the picture but are not real detections. The
`/api/ops/stats` response says which detector is running.
"""

API_TAGS = [
    {"name": "Car parks", "description": "The two calls a driver's app makes: rank car parks by free spaces, "
                                         "and view the camera frame behind a count."},
    {"name": "Camera", "description": "The simulated camera the platform reads frames from."},
    {"name": "Operations", "description": "For the people running the service: the status of every car park, "
                                          "active users across pods, the request log, cache and load-shedding "
                                          "statistics, and a dashboard."},
    {"name": "Health", "description": "Kubernetes probes. Liveness is shallow; readiness runs a real forward pass."},
]

REFERENCE_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>SmartPark API reference</title></head>
<body>
<script id="api-reference" data-url="/openapi.json"
        data-configuration='{"theme":"default","layout":"modern","hideDownloadButton":false}'></script>
<script src="https://cdn.jsdelivr.net/npm/@scalar/api-reference@1.75.0/dist/browser/standalone.js"></script>
</body></html>
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.service_name, settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.started_at = time.time()
        app.state.ready = False
        app.state.request_log = RequestLog(settings.request_log_size)
        app.state.registry = CarParkRegistry(settings.num_carparks, settings.camera_base_url)
        app.state.camera = CameraService(settings.images_dir, settings.camera_mode, settings.camera_timeout_seconds)
        log.info("loading detector", extra={"data": {"backend": settings.detector_backend}})
        detector = await asyncio.to_thread(build_detector, settings)   # don't block the loop while torch loads
        await asyncio.to_thread(detector.warmup)
        shared = build_shared_cache(settings)
        app.state.parking = ParkingService(settings, app.state.registry, app.state.camera, detector, shared)
        app.state.dashboard = DashboardRenderer(app.state.registry, app.state.request_log,
                                                settings.dashboard_window_seconds, settings.active_window_seconds)
        app.state.ready = True
        log.info("startup complete", extra={"data": {"carparks": len(app.state.registry), "version": __version__}})
        try:
            yield
        finally:
            app.state.ready = False
            detector.close()
            await app.state.camera.aclose()
            if shared is not None:
                await shared.aclose()
            log.info("shutdown complete")

    app = FastAPI(title="SmartPark API", version=__version__, lifespan=lifespan,
                  description=API_DESCRIPTION, openapi_tags=API_TAGS,
                  contact={"name": "Lucas Huang", "url": "https://github.com/VLucasChen/smartpark-platform"},
                  license_info={"name": "MIT", "url": "https://opensource.org/licenses/MIT"})
    app.add_middleware(RequestContextMiddleware)
    if settings.max_requests_per_connection:
        app.add_middleware(ConnectionRecyclingMiddleware,
                           max_requests=settings.max_requests_per_connection)
    app.include_router(core.router)
    app.include_router(camera.router)
    app.include_router(ops.router)
    app.include_router(health.router)

    # The web client is three static files served by the API itself: same origin, so no CORS,
    # and nothing to build or deploy separately.
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/reference", include_in_schema=False, response_class=HTMLResponse)
    async def reference():
        """The API reference page. Swagger UI stays at /docs for trying calls."""
        return HTMLResponse(REFERENCE_HTML)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        return error_response(request, 422, "invalid request parameters", errors=jsonable_encoder(exc.errors()))

    @app.exception_handler(StarletteHTTPException)
    async def http_handler(request: Request, exc: StarletteHTTPException):
        # The framework's own errors, such as an unknown path or a wrong method, would otherwise
        # answer {"detail": ...}, a shape no other error in this API has.
        return error_response(request, exc.status_code, str(exc.detail), headers=getattr(exc, "headers", None))

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        log.exception("unhandled error")
        return error_response(request, 500, "internal server error")

    return app


app = create_app()
