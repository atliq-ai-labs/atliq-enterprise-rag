"""JSON logs: one object per line on stdout.

Request lines carry ``ts, level, request_id, method, path, status, duration_ms, key_name``; every other line
carries ``ts, level, logger, msg`` and, inside a request, the ``request_id``.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

__all__ = ["JsonFormatter", "configure_logging", "current_request_id", "request_state"]

#: a mutable record of the request being served: the middleware creates it, authentication fills in the key name
request_state: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "atliq_rag_request", default=None
)

_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}
_REQUEST_FIELDS = ("request_id", "method", "path", "status", "duration_ms", "key_name")


def current_request_id() -> str | None:
    state = request_state.get()
    return state.get("request_id") if state else None


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        out: dict[str, Any] = {"ts": ts, "level": record.levelname.lower()}
        extras = {k: v for k, v in record.__dict__.items() if k not in _RESERVED}
        if extras.get("kind") == "request":
            out["msg"] = "request"
            for field in _REQUEST_FIELDS:
                out[field] = extras.get(field)
        else:
            out["logger"] = record.name
            out["msg"] = record.getMessage()
            request_id = extras.pop("request_id", None) or current_request_id()
            if request_id:
                out["request_id"] = request_id
            out.update(extras)
            if record.exc_info:
                out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str, ensure_ascii=False)


def configure_logging(level: str = "info") -> None:
    """Send all logs, the service's and the libraries', to stdout as JSON."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
    access = logging.getLogger("uvicorn.access")  # replaced by the request line
    access.handlers = []
    access.propagate = False
    for noisy in ("httpx", "httpcore", "sqlalchemy.engine", "psycopg.pool"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
