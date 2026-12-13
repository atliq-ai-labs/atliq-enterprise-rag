"""Health, version, the calling key and key management."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Response

from atliq_rag import __version__
from atliq_rag.api.deps import AdminAll, State, Viewer
from atliq_rag.api.schemas import ErrorResponse, Health, KeyInfo, KeyList, KeysReloaded, VersionInfo
from atliq_rag.core.auth import KeyFileError
from atliq_rag.core.errors import ServiceUnavailable, ValidationFailed

__all__ = ["router"]

log = logging.getLogger("atliq_rag.keys")
router = APIRouter()

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing or unknown API key (`INVALID_API_KEY`)."},
    403: {
        "model": ErrorResponse,
        "description": "The key's role does not allow the operation (`FORBIDDEN`).",
    },
}


@router.get(
    "/health",
    tags=["system"],
    summary="Health check",
    response_model=Health,
    responses={503: {"model": ErrorResponse, "description": "The database does not answer."}},
)
async def health(state: State) -> Health:
    """Checks the database and returns `{"status": "ok", "version": ...}`. The only unauthenticated API path."""
    if not await state.db.ping():
        raise ServiceUnavailable("The database does not answer")
    return Health(status="ok", version=__version__)


@router.get(
    "/v1/version",
    tags=["system"],
    summary="Version, embedding model and parser",
    response_model=VersionInfo,
    responses=_ERRORS,
)
async def version(state: State, key: Viewer) -> VersionInfo:
    return VersionInfo(
        version=__version__,
        embedding_model=state.settings.embedding_model_name,
        parser=state.settings.effective_parser,
    )


@router.get("/v1/me", tags=["system"], summary="The calling key", response_model=KeyInfo, responses=_ERRORS)
async def me(key: Viewer) -> KeyInfo:
    """The calling key's name, role and pipeline grants (never the key itself)."""
    return KeyInfo(**key.describe())


@router.get(
    "/v1/keys", tags=["keys"], summary="List key definitions", response_model=KeyList, responses=_ERRORS
)
async def list_keys(state: State, key: AdminAll) -> KeyList:
    """Names, roles and grants of every key in the key file. Secrets are never returned. Needs an admin key with the grant `*`."""
    return KeyList(data=[KeyInfo(**k.describe()) for k in state.keys.definitions()])


@router.post(
    "/v1/keys/reload",
    tags=["keys"],
    summary="Reload the key file",
    response_model=KeysReloaded,
    responses={
        **_ERRORS,
        422: {"model": ErrorResponse, "description": "The file is invalid; the current keys stay in place."},
    },
)
async def reload_keys(state: State, key: AdminAll, response: Response) -> KeysReloaded:
    """Re-reads the key file atomically. An invalid file returns 422 and leaves the current keys in place."""
    try:
        count = state.keys.reload()
    except KeyFileError as exc:
        log.warning("key reload refused", extra={"problems": exc.details})
        raise ValidationFailed(exc.message, exc.details) from exc
    log.info("keys reloaded", extra={"keys": count, "by": key.name})
    return KeysReloaded(reloaded=True, keys=count)
