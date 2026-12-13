"""The explorer UI's session: one account (``UI_USER``, ``UI_PASSWORD``) and a signed cookie.

The cookie holds the user name and an expiry, signed with HMAC-SHA256 (the key derives from the account, or
``SESSION_SECRET``). Unsafe requests carry a CSRF token derived from the cookie; the UI acts as an ``admin`` key with
every grant.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Request

from atliq_rag.config import Settings
from atliq_rag.core.errors import Forbidden
from atliq_rag.core.platform import COOKIE as PLATFORM_COOKIE
from atliq_rag.core.platform import verify_cookie as verify_platform_cookie

__all__ = [
    "COOKIE",
    "LoginRequired",
    "Session",
    "check_credentials",
    "csrf_protect",
    "current_session",
    "issue_cookie",
    "read_cookie",
    "read_platform_cookie",
]

COOKIE = "atliq_rag_session"
LIFETIME_SECONDS = 12 * 3600


class LoginRequired(Exception):
    """The request needs a session: the UI answers with a redirect to the login page."""


@dataclass(frozen=True)
class Session:
    user: str
    expires: int
    csrf: str
    #: the session came from the platform's shared sign-in, not from this service's own login
    platform: bool = False


def _sign(key: bytes, payload: str) -> str:
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()


def _csrf(key: bytes, cookie: str) -> str:
    return _sign(key, "csrf:" + cookie)[:32]


def issue_cookie(settings: Settings, user: str, now: float | None = None) -> str:
    expires = int((now if now is not None else time.time()) + LIFETIME_SECONDS)
    payload = base64.urlsafe_b64encode(f"{user}|{expires}".encode()).decode().rstrip("=")
    return f"{payload}.{_sign(settings.session_key, payload)}"


def read_cookie(settings: Settings, cookie: str | None, now: float | None = None) -> Session | None:
    """The session in a cookie value, or ``None`` when it is missing, forged or expired."""
    if not cookie or "." not in cookie:
        return None
    payload, _, signature = cookie.rpartition(".")
    if not hmac.compare_digest(signature, _sign(settings.session_key, payload)):
        return None
    try:
        user, _, expires = (
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode().rpartition("|")
        )
        expires_at = int(expires)
    except (ValueError, UnicodeDecodeError):
        return None
    if expires_at < (now if now is not None else time.time()) or user != settings.ui_user:
        return None
    return Session(user=user, expires=expires_at, csrf=_csrf(settings.session_key, cookie))


def check_credentials(settings: Settings, user: str, password: str) -> bool:
    """Constant-time comparison of both fields."""
    ok_user = hmac.compare_digest(user.encode(), settings.ui_user.encode())
    ok_password = hmac.compare_digest(password.encode(), settings.ui_password.encode())
    return ok_user and ok_password


def read_platform_cookie(settings: Settings, cookie: str | None) -> Session | None:
    """The session of a valid platform cookie (``None`` when the platform is not configured or the cookie is bad)."""
    principal = verify_platform_cookie(settings, cookie)
    if principal is None or not cookie:
        return None
    return Session(
        user=principal.id,
        expires=int(time.time()) + LIFETIME_SECONDS,
        csrf=_csrf(settings.session_key, cookie),
        platform=True,
    )


def current_session(request: Request) -> Session:
    settings: Settings = request.app.state.settings
    own = None if settings.platform_login_url else read_cookie(settings, request.cookies.get(COOKIE))
    session = own or read_platform_cookie(settings, request.cookies.get(PLATFORM_COOKIE))
    if session is None:
        raise LoginRequired()
    request.state.ui_session = session
    return session


UiSession = Annotated[Session, Depends(current_session)]


async def csrf_protect(request: Request, session: UiSession) -> Session:
    """For POST, PUT, PATCH and DELETE: the ``X-CSRF-Token`` header must match the session, and an ``Origin`` header,
    when the browser sends one, must be this host."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        supplied = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(supplied, session.csrf):
            raise Forbidden("The form has expired: reload the page and try again", required_role="admin")
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get(
            "host", urlsplit(str(request.url)).netloc
        ):
            raise Forbidden("Cross-origin requests are not allowed", required_role="admin")
    return session
