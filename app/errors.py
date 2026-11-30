"""One way to build an error response, so every error in the API has the same fields.

Every error body has `status`, `msg` and `request_id`. A call may add the fields it is about (`uuid`,
`carpark_id`), and a validation error adds `errors`. The request id is also sent as the `x-request-id`
header on every response, errors or not, and is written to the server log. The health probes
(`/healthz`, `/readyz`) are for Kubernetes and answer with a small `status` body of their own.
"""

from fastapi import Request
from fastapi.responses import JSONResponse

from app.logging_config import request_id_var


def request_id_of(request: Request) -> str | None:
    return getattr(request.state, "request_id", None) or request_id_var.get()


def error_response(request: Request, status_code: int, msg: str, *, headers: dict | None = None,
                   **extra) -> JSONResponse:
    rid = request_id_of(request)
    body = {"status": "error", "msg": msg, "request_id": rid, **extra}
    # Set the header here as well as in the middleware: an unhandled exception is answered by
    # Starlette's outermost error middleware, which our middleware never sees.
    return JSONResponse(status_code=status_code, content=body, headers={**(headers or {}), "x-request-id": rid})
