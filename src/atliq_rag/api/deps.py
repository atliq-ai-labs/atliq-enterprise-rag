"""Request dependencies: the shared state, bearer authentication, roles and pipeline grants."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from atliq_rag.core.auth import ApiKey
from atliq_rag.core.errors import InvalidApiKey, collection_not_found
from atliq_rag.core.platform import check_cookie_origin, cookie_api_key, request_principal
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow
from atliq_rag.state import AppState
from atliq_rag.telemetry.logging import request_state

__all__ = [
    "Admin",
    "AdminAll",
    "Editor",
    "State",
    "Viewer",
    "authenticated",
    "load_collection",
    "require",
]


def get_state(request: Request) -> AppState:
    state: AppState = request.app.state.rag
    return state


State = Annotated[AppState, Depends(get_state)]


_bearer = HTTPBearer(
    auto_error=False, description="An API key from the key file: `Authorization: Bearer <key>`."
)


async def authenticated(
    request: Request,
    state: State,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> ApiKey:
    """The key behind ``Authorization: Bearer <key>``; 401 ``INVALID_API_KEY`` when missing or unknown. Without a
    bearer header a valid platform session cookie (when the platform is configured) acts as the explorer's admin key;
    a request that carries a bearer header never falls back to the cookie."""
    key = state.keys.authenticate(credentials.credentials.strip() if credentials else None)
    if key is None and credentials is None:
        principal = request_principal(request)
        if principal is not None:
            check_cookie_origin(request, state.settings)
            key = cookie_api_key(principal)
    if key is None:
        raise InvalidApiKey()
    holder = request_state.get()
    if holder is not None:
        holder["key_name"] = key.name
    request.state.key = key
    return key


def require(
    role: str, *, all_pipelines: bool = False, action: str = "this operation"
) -> Callable[..., Awaitable[ApiKey]]:
    """A dependency that authenticates and then checks the role (and, for some operations, the grant ``*``)."""

    async def dependency(key: Annotated[ApiKey, Depends(authenticated)]) -> ApiKey:
        key.require(role, all_pipelines=all_pipelines, action=action)
        return key

    return dependency


Viewer = Annotated[ApiKey, Depends(require("viewer"))]
Editor = Annotated[ApiKey, Depends(require("editor", action="this operation"))]
Admin = Annotated[ApiKey, Depends(require("admin", action="this operation"))]
AdminAll = Annotated[ApiKey, Depends(require("admin", all_pipelines=True, action="this operation"))]


async def load_collection(state: AppState, key: ApiKey, ref: str) -> CollectionRow:
    """The collection ``ref`` (an id, or a name) if it exists and ``key`` is granted it; otherwise 404
    ``COLLECTION_NOT_FOUND``, the same answer in both cases so existence is not disclosed."""
    async with state.db.session() as session:
        row = await repo.get_collection(session, ref)
    if row is None or not key.grants(row.name):
        raise collection_not_found(ref)
    return row
