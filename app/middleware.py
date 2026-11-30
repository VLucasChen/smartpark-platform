"""Request-context middleware: correlation ids, timing, access log, request log."""

import itertools
import logging
import time
import uuid as uuidlib

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.logging_config import request_id_var, user_uuid_var

log = logging.getLogger("smartpark.access")


class ConnectionRecyclingMiddleware(BaseHTTPMiddleware):
    """Bound the number of requests served on one TCP connection.

    A GCP network (L4) load balancer selects a backend pod when the *connection* is
    established, not per request, so an HTTP keep-alive client stays pinned to that
    pod for its whole session. Measured on this deployment: after the HPA scaled
    1 -> 2, the original pod sat at 994m CPU while the new pod served zero requests.

    Sending `Connection: close` every N responses forces the client to reconnect,
    which returns it to the load balancer for a fresh backend choice. The cost is one
    TCP handshake per N requests. Set ``max_requests_per_connection`` to 0 to disable
    this — the right choice when an L7 load balancer (which balances per request) is
    in front, as with k8s/ingress.yaml.
    """

    def __init__(self, app, max_requests: int):
        super().__init__(app)
        self.max_requests = max_requests
        self._counter = itertools.count(1)

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if self.max_requests and next(self._counter) % self.max_requests == 0:
            response.headers["connection"] = "close"
        return response


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuidlib.uuid4().hex[:16]
        user_uuid = request.query_params.get("uuid")
        # Also on request.state: the contextvar is reset in the finally below, which runs
        # before Starlette's outermost error handler, so a 500 built there would carry an
        # empty request id - the one case where the id matters most.
        request.state.request_id = request_id
        rid_token = request_id_var.set(request_id)
        uid_token = user_uuid_var.set(user_uuid)
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["x-request-id"] = request_id
            return response
        except RuntimeError as exc:
            # Starlette's BaseHTTPMiddleware raises RuntimeError("No response returned.")
            # when the client goes away before the response is sent: the inner stream
            # ends with anyio.EndOfStream and there is nothing left to write to. That is
            # the caller giving up, not a server fault. Measured during an overload run:
            # 26 abandoned requests were each logged as an unhandled error and counted as
            # HTTP 500, which turns a client-side timeout into a false server-fault
            # signal. 499 is nginx's "client closed request"; nothing is actually sent.
            if str(exc) != "No response returned.":
                raise
            status = 499
            return Response(status_code=status)
        finally:
            latency_ms = (time.perf_counter() - start) * 1000
            path = request.url.path
            # Keep an in-memory log of every request (feeds the active-users count and the dashboard).
            request_log = getattr(request.app.state, "request_log", None)
            if request_log is not None:
                request_log.record(path=path, user_uuid=user_uuid, status=status, latency_ms=latency_ms)
            log.info(
                "request",
                extra={"data": {"method": request.method, "path": path, "query": str(request.url.query),
                                "status": status, "latency_ms": round(latency_ms, 1)}},
            )
            request_id_var.reset(rid_token)
            user_uuid_var.reset(uid_token)
