"""Shared helpers of the UI routes: state, pipeline loading and error responses."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from atliq_rag.config import Settings
from atliq_rag.core.auth import UI_KEY, ApiKey
from atliq_rag.core.errors import ApiError, collection_not_found
from atliq_rag.core.platform import COOKIE as PLATFORM_COOKIE
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow
from atliq_rag.state import AppState
from atliq_rag.ui.render import page, toast_header
from atliq_rag.ui.session import (
    COOKIE,
    LoginRequired,
    csrf_protect,
    read_cookie,
    read_platform_cookie,
)

__all__ = [
    "Protected",
    "State",
    "key",
    "load_pipeline",
    "login_redirect",
    "platform_login_target",
    "signed_in",
    "ui_error",
    "wants_fragment",
]


def _state(request: Request) -> AppState:
    state: AppState = request.app.state.rag
    return state


State = Annotated[AppState, Depends(_state)]
Protected = Depends(csrf_protect)


def key() -> ApiKey:
    """The UI acts as an admin key with every grant."""
    return UI_KEY


def wants_fragment(request: Request) -> bool:
    """An htmx request that is not a boosted page navigation."""
    return request.headers.get("hx-request") == "true" and request.headers.get("hx-boosted") != "true"


async def load_pipeline(state: AppState, ref: str) -> CollectionRow:
    async with state.db.session() as session:
        row = await repo.get_collection(session, ref)
    if row is None:
        raise collection_not_found(ref)
    return row


def signed_in(request: Request) -> bool:
    """The request carries a valid explorer session or, when the platform is configured, a platform session."""
    settings: Settings = request.app.state.settings
    # behind the platform the one sign-in lives there: this service's own cookie is not honoured
    own = None if settings.platform_login_url else read_cookie(settings, request.cookies.get(COOKIE))
    return own is not None or read_platform_cookie(settings, request.cookies.get(PLATFORM_COOKIE)) is not None


def platform_login_target(settings: Settings, next_path: str | None = None) -> str:
    """The platform's sign-in address; ``next_path`` is the prefixed path to come back to (same origin only)."""
    target = settings.platform_login_url
    if next_path:
        target += ("&" if "?" in target else "?") + "next=" + quote(next_path, safe="/")
    return target


def login_redirect(request: Request, exc: LoginRequired) -> Response:
    settings: Settings = request.app.state.settings
    fragment_request = (
        request.headers.get("hx-request") == "true" and request.headers.get("hx-boosted") != "true"
    )
    comes_back = request.method == "GET" and request.url.path != "/ui" and not fragment_request
    if settings.platform_login_url:
        here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        target = platform_login_target(settings, settings.url(here) if comes_back else None)
    else:
        target = settings.url("/ui/login")
        if comes_back:
            target += "?next=" + quote(request.url.path, safe="/")
    if request.headers.get("hx-request") == "true":
        return Response(status_code=401, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


def ui_error(request: Request, exc: ApiError) -> Response:
    """An error of a UI route: a toast for an htmx fragment request, an error page otherwise."""
    if wants_fragment(request):
        headers = {"HX-Reswap": "none", **toast_header(exc.message, "error")}
        return Response(status_code=exc.status, headers=headers)
    html: HTMLResponse = page(request, "error.html", status_code=exc.status, error=exc, title=_title(exc))
    return html


def _title(exc: ApiError) -> str:
    return {404: "Not found", 403: "Not allowed", 401: "Sign in"}.get(exc.status, "Something went wrong")
