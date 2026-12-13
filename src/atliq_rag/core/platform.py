"""The platform's shared sign-in: the ``atliq_session`` cookie and the rules for accepting it.

Behind the platform gateway one service signs users in and the others only read its cookie: a compact HS256 token
made with the SDK (``PrincipalSigner``), verified here with the key every process shares (``PLATFORM_SESSION_KEY``).
Without that key nothing here accepts a cookie, and the service behaves as it does on its own.

A browser sends the cookie on every request to the origin, including requests a hostile page makes. For that reason
a state-changing request authenticated by the cookie must prove it came from this origin: it carries a custom header
(``X-Requested-By``, which a foreign page cannot add without a cross-origin pre-flight this service never grants) or
an ``Origin`` equal to the host. Requests with a bearer key never use the cookie and are not affected.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from atliq.agents import Principal, verify_principal
from atliq.errors import InvalidPrincipal
from fastapi import Request

from atliq_rag.config import Settings
from atliq_rag.core.auth import ALL_PIPELINES, ApiKey
from atliq_rag.core.errors import Forbidden

__all__ = [
    "COOKIE",
    "ISSUER",
    "MAX_AGE_SECONDS",
    "UNSAFE_METHODS",
    "check_cookie_origin",
    "cookie_api_key",
    "request_principal",
    "verify_cookie",
]

COOKIE = "atliq_session"
ISSUER = "atliq-platform"
MAX_AGE_SECONDS = 12 * 3600
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def verify_cookie(settings: Settings, cookie: str | None) -> Principal | None:
    """The principal in a platform cookie, or ``None`` when there is no key, no cookie, or the token is forged,
    expired, made by another issuer or signed with another key."""
    if not settings.platform_session_key or not cookie:
        return None
    try:
        return verify_principal(
            cookie, settings.platform_session_key, max_age_s=MAX_AGE_SECONDS, issuer=ISSUER
        )
    except InvalidPrincipal:
        return None


def request_principal(request: Request) -> Principal | None:
    settings: Settings = request.app.state.settings
    return verify_cookie(settings, request.cookies.get(COOKIE))


def cookie_api_key(principal: Principal) -> ApiKey:
    """A platform session acts like the explorer account: an admin key with every grant."""
    return ApiKey(name=f"platform:{principal.id}", role="admin", pipelines=(ALL_PIPELINES,))


def _hosts(request: Request, settings: Settings) -> set[str]:
    hosts = {request.headers.get("host", "")}
    if (
        settings.base_path or settings.platform_url
    ):  # behind the gateway, which sets the forwarded host itself
        forwarded = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        if forwarded:
            hosts.add(forwarded)
    return {h.lower() for h in hosts if h}


def check_cookie_origin(request: Request, settings: Settings) -> None:
    """Refuse a state-changing request that does not come from this origin (403 ``FORBIDDEN``)."""
    if request.method not in UNSAFE_METHODS:
        return
    origin = request.headers.get("origin")
    if origin is not None and origin != "null":
        if urlsplit(origin).netloc.lower() not in _hosts(request, settings):
            raise Forbidden("Cross-origin requests are not allowed", required_role="admin")
        return
    if origin == "null" or not request.headers.get("x-requested-by", "").strip():
        raise Forbidden(
            "A request authenticated by the session cookie needs the X-Requested-By header",
            required_role="admin",
        )
