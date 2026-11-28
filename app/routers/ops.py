"""Operator endpoints (the car-park list, the active-users count, request log view, the dashboard dashboard)."""

import asyncio
import json
import logging
import socket
import time
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from app.schemas import ActiveUsersResponse, CarParkListResponse, CarParkStatus
from app.services.dashboard import DASHBOARD_HTML

router = APIRouter(prefix="/api/ops", tags=["ops"])
log = logging.getLogger("smartpark.ops")


@router.get("/carparks", response_model=CarParkListResponse, summary="All car parks + last known availability")
async def list_carparks(request: Request):
    snapshot = request.app.state.registry.snapshot()
    items = [
        CarParkStatus(carpark_id=cp.carpark_id, name=cp.name,
                      available_spaces=st.available_spaces if st else None,
                      occupied_spaces=st.occupied_spaces if st else None,
                      confidence_score=st.confidence_score if st else None,
                      last_updated=st.updated_at.isoformat(timespec="seconds") if st else None)
        for cp, st in snapshot
    ]
    scanned = [i for i in items if i.available_spaces is not None]
    return CarParkListResponse(count=len(items), scanned=len(scanned),
                               total_available_spaces=sum(i.available_spaces for i in scanned), carparks=items)


async def _peer_addresses(settings) -> list[str]:
    """Pod IPs behind the headless Service, minus this pod's own address.

    A headless Service has no cluster IP: its DNS name resolves to one A record per ready pod,
    which is the cheapest way to enumerate replicas without the Kubernetes API or RBAC.
    """
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(settings.peer_service, settings.peer_port,
                                       type=socket.SOCK_STREAM)
    except OSError as exc:
        log.warning("peer discovery failed", extra={"data": {"error": str(exc)}})
        return []
    mine = {socket.gethostbyname(socket.gethostname())}
    return sorted({info[4][0] for info in infos} - mine)


async def _peer_uuids(client, addr: str, port: int, window: int) -> set[str]:
    r = await client.get(f"http://{addr}:{port}/api/ops/active-users",
                         params={"window": window, "scope": "local"})
    r.raise_for_status()
    return set(r.json().get("uuids") or [])


@router.get("/active-users", response_model=ActiveUsersResponse, summary="Distinct users in the last 30 s")
async def active_users(request: Request, window: int | None = Query(None, ge=1, le=3600),
                       scope: str = Query("platform", pattern="^(platform|local)$")):
    """the active-users count, derived from the request log.

    ``scope=local`` answers from this pod's log only and includes the uuids, which is what
    peers call. The default merges every replica's set, because the requirement is the number
    of users of the platform and one pod only sees the traffic the load balancer sent it.
    """
    settings = request.app.state.settings
    window = window or settings.active_window_seconds
    uuids, reqs = request.app.state.request_log.active_uuids(window)
    as_of = datetime.now(UTC).isoformat(timespec="seconds")

    if scope == "local":
        return {"window_seconds": window, "active_users": len(uuids), "requests_in_window": reqs,
                "as_of": as_of, "uuids": sorted(uuids), "pods_counted": 1}

    pods, unreachable = 1, 0
    if settings.peer_service:
        peers = await _peer_addresses(settings)
        if peers:
            async with httpx.AsyncClient(timeout=settings.peer_timeout_seconds) as client:
                answers = await asyncio.gather(
                    *(_peer_uuids(client, a, settings.peer_port, window) for a in peers),
                    return_exceptions=True)
            for addr, ans in zip(peers, answers, strict=True):
                if isinstance(ans, BaseException):
                    unreachable += 1
                    log.warning("peer unreachable", extra={"data": {"peer": addr, "error": str(ans)}})
                else:
                    uuids |= ans
                    pods += 1
    return ActiveUsersResponse(window_seconds=window, active_users=len(uuids), requests_in_window=reqs,
                               as_of=as_of, pods_counted=pods, pods_unreachable=unreachable)


@router.get("/requests", summary="Most recent requests (newest first)")
async def recent_requests(request: Request, limit: int = Query(100, ge=1, le=2000)):
    # `count` is how many records came back, not how many were asked for. Reporting the
    # limit made an empty log look like 100 requests.
    records = request.app.state.request_log.recent(limit)
    return {"count": len(records), "limit": limit, "requests": records}


@router.get("/stats", summary="Per-pod internals: cache hit rates, inference queue, load shedding")
async def stats(request: Request):
    st = request.app.state
    return {"pod": socket.gethostname(), "uptime_seconds": round(time.time() - st.started_at, 1),
            "carparks": len(st.registry), "images": st.camera.image_count, **st.parking.stats()}


@router.get("/dashboard", response_class=HTMLResponse, summary="Operational dashboard")
async def dashboard(request: Request):
    st = request.app.state
    body = json.dumps({"uptime_seconds": round(time.time() - st.started_at, 1), **st.parking.stats()}, indent=2)
    return HTMLResponse(DASHBOARD_HTML.replace("{hostname}", socket.gethostname())
                        .replace("{ts}", str(int(time.time()))).replace("{stats}", body))


@router.get("/dashboard.png", summary="Dashboard image (matplotlib)")
async def dashboard_png(request: Request):
    png = await request.app.state.dashboard.render_png()
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})
