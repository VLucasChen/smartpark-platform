"""Structured (JSON-lines) logging with per-request correlation ids.

Every log line carries: timestamp, level, service, logger, message, and – when
inside a request – the request_id and the caller's uuid.  The ids are stored
in ``contextvars`` so any module can log without threading them through
function arguments.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
user_uuid_var: ContextVar[str | None] = ContextVar("user_uuid", default=None)


class JsonFormatter(logging.Formatter):
    def __init__(self, service_name: str):
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": self.service_name,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if (rid := request_id_var.get()) is not None:
            payload["request_id"] = rid
        if (uid := user_uuid_var.get()) is not None:
            payload["uuid"] = uid
        # Extra structured fields passed via logger.info("...", extra={"data": {...}})
        data = getattr(record, "data", None)
        if isinstance(data, dict):
            payload.update(data)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(service_name: str, level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service_name))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())
    # Keep third-party libraries quieter than our own code.
    for noisy in ("uvicorn.access", "httpx", "httpcore", "ultralytics", "matplotlib", "PIL"):
        logging.getLogger(noisy).setLevel("WARNING")
