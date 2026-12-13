"""The error model: ``{"error": {"code", "message", "request_id", "details"?}}`` with an HTTP status per error."""

from __future__ import annotations

from typing import Any

__all__ = [
    "ApiError",
    "Conflict",
    "Forbidden",
    "InvalidApiKey",
    "LlmUnavailable",
    "NotFound",
    "PayloadTooLarge",
    "ServiceUnavailable",
    "UnsupportedMediaType",
    "ValidationFailed",
    "collection_not_found",
    "failure_text",
    "plain_error",
]


class ApiError(Exception):
    """An error that is reported to the client. ``code`` is upper snake case."""

    status = 500
    code = "INTERNAL_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        self.details = details
        self.headers = headers or {}

    def body(self, request_id: str) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message, "request_id": request_id}
        if self.details is not None:
            error["details"] = self.details
        return {"error": error}


class InvalidApiKey(ApiError):
    status = 401
    code = "INVALID_API_KEY"

    def __init__(self, message: str = "Missing or unknown API key") -> None:
        super().__init__(message, headers={"WWW-Authenticate": "Bearer"})


class Forbidden(ApiError):
    status = 403
    code = "FORBIDDEN"

    def __init__(self, message: str, *, required_role: str, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message, details={"required_role": required_role, **(extra or {})})


class NotFound(ApiError):
    status = 404
    code = "NOT_FOUND"


class Conflict(ApiError):
    status = 409
    code = "CONFLICT"


class PayloadTooLarge(ApiError):
    status = 413
    code = "PAYLOAD_TOO_LARGE"


class UnsupportedMediaType(ApiError):
    status = 415
    code = "UNSUPPORTED_MEDIA_TYPE"


class ValidationFailed(ApiError):
    """422 ``VALIDATION_ERROR`` with ``details: [{field, message}]``."""

    status = 422
    code = "VALIDATION_ERROR"

    def __init__(
        self, message: str = "Request validation failed", details: list[dict[str, str]] | None = None
    ) -> None:
        super().__init__(message, details=details or [])

    @classmethod
    def field(cls, field: str, message: str) -> ValidationFailed:
        return cls(message, [{"field": field, "message": message}])


class LlmUnavailable(ApiError):
    status = 502
    code = "LLM_UNAVAILABLE"


class ServiceUnavailable(ApiError):
    status = 503
    code = "SERVICE_UNAVAILABLE"


MISSING_COMPONENT = (
    "A component this step needs is not available in this installation. Details are in the service log."
)


def plain_error(text: str | None) -> str | None:
    """A stored failure reason as people see it in the API and the explorer.

    The service is a finished image, so a reason that tells the reader to install a package is no use to them. It is
    replaced by a plain sentence, also for reasons stored before the service learned to avoid them.
    """
    if text and "pip install" in text:
        return MISSING_COMPONENT
    return text


def failure_text(exc: BaseException) -> str:
    """The reason a document, job or query failed, to be stored and shown (the caller logs the original first)."""
    if isinstance(exc, ImportError):
        return MISSING_COMPONENT
    return plain_error(f"{type(exc).__name__}: {exc}") or ""


def collection_not_found(ref: str) -> NotFound:
    """The same answer for a missing pipeline and one the key is not granted (existence is not disclosed)."""
    return NotFound(f"No collection '{ref}'", code="COLLECTION_NOT_FOUND")
