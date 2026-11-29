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
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import Settings, get_settings
from app.logging_config import configure_logging, request_id_var
from app.middleware import ConnectionRecyclingMiddleware, RequestContextMiddleware
from app.routers import camera, core, health, ops
from app.services.camera import CameraService
from app.services.dashboard import DashboardRenderer
from app.services.detector import build_detector
from app.services.parking import ParkingService
from app.services.registry import CarParkRegistry
from app.services.request_log import RequestLog

log = logging.getLogger("smartpark.main")
STATIC_DIR = Path(__file__).parent / "static"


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
        app.state.parking = ParkingService(settings, app.state.registry, app.state.camera, detector)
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
            log.info("shutdown complete")

    app = FastAPI(title="SmartPark API", version=__version__, lifespan=lifespan,
                  description="ML-based cloud parking platform")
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

    def _request_id(request: Request) -> str:
        return getattr(request.state, "request_id", None) or request_id_var.get()

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        rid = _request_id(request)
        return JSONResponse(status_code=422, headers={"x-request-id": rid},
                            content={"status": "error", "msg": "invalid request parameters",
                                     "errors": exc.errors(), "request_id": rid})

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        log.exception("unhandled error")
        rid = _request_id(request)
        return JSONResponse(status_code=500, headers={"x-request-id": rid},
                            content={"status": "error", "msg": "internal server error", "request_id": rid})

    return app


app = create_app()
