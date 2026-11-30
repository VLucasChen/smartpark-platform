"""Shared OpenAPI response documentation for the routers."""

from app.schemas import ErrorResponse


def error(description: str, msg: str, **extra) -> dict:
    """One documented error response, with the shape every error in this API has."""
    body = {"status": "error", "msg": msg, "request_id": "3108f2f98b6846a4", **extra}
    return {"model": ErrorResponse, "description": description,
            "content": {"application/json": {"example": body}}}


NOT_FOUND = error("The car park id is not one the platform knows.", "unknown carpark_id 'NOPE_999'")

INVALID = {
    "description": "A parameter failed validation. Same shape as every other error, plus the validator's details.",
    "content": {"application/json": {"example": {
        "status": "error", "msg": "invalid request parameters", "request_id": "3108f2f98b6846a4",
        "errors": [{"type": "greater_than_equal", "loc": ["query", "n"], "msg": "Input should be greater than or equal to 1"}]}}},
}

CAMERA_FAILED = error("A camera failed or returned a frame that cannot be decoded.", "all car park cameras failed")

OVERLOADED = {
    **error("Too many requests are already in flight. The pod answers at once instead of queueing work it "
            "cannot finish; retry after the `Retry-After` header (1 second).", "service overloaded, retry shortly"),
    "headers": {"Retry-After": {"description": "Seconds to wait before retrying.", "schema": {"type": "integer", "example": 1}}},
}

DEADLINE = {
    **error("The request passed its 60 second deadline.", "request exceeded 60s deadline"),
    "headers": {"Retry-After": {"description": "Seconds to wait before retrying.", "schema": {"type": "integer", "example": 5}}},
}
