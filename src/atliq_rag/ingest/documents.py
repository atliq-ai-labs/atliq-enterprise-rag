"""Uploads (6.1): duplicates by content hash, replacement in place by ``external_id``, and the ingest job."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from atliq.rag.engine import InvalidMetadata, normalize_metadata
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from atliq_rag.config import Settings
from atliq_rag.core.auth import ApiKey
from atliq_rag.core.errors import Conflict, NotFound, PayloadTooLarge, UnsupportedMediaType, ValidationFailed
from atliq_rag.core.ids import new_id
from atliq_rag.core.text import reject_nul, reject_system_keys
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow, DocumentRow, IngestJobRow
from atliq_rag.db.session import Database
from atliq_rag.ingest.blobs import BlobStore
from atliq_rag.ingest.parsers import SUPPORTED_TYPES, content_type_for

__all__ = ["DocumentService", "UploadOutcome", "parse_metadata_field"]

log = logging.getLogger("atliq_rag.documents")


@dataclass
class UploadOutcome:
    document: DocumentRow
    job: IngestJobRow | None
    duplicate: bool


def parse_metadata_field(raw: str | None) -> dict[str, Any] | None:
    """The ``metadata`` form field: a JSON object string. ``None`` when absent."""
    import json

    if raw is None or not raw.strip():
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationFailed.field("metadata", f"metadata must be a JSON object string: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise ValidationFailed.field("metadata", "metadata must be a JSON object")
    reject_nul(value, "metadata")
    reject_system_keys(value, "metadata")
    return normalize(value)


def normalize(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Metadata values are strings or lists of strings; numbers and dates are stored in their string form and any
    other type is a 422."""
    try:
        return dict(normalize_metadata(metadata))
    except InvalidMetadata as exc:
        raise ValidationFailed.field(f"metadata.{exc.key}" if exc.key else "metadata", str(exc)) from exc


class DocumentService:
    def __init__(self, db: Database, blobs: BlobStore, settings: Settings, wake: Callable[[], None]) -> None:
        self._db = db
        self._blobs = blobs
        self._settings = settings
        self._wake = wake

    async def upload(
        self,
        key: ApiKey,
        collection: CollectionRow,
        *,
        filename: str,
        declared_type: str | None,
        data: bytes,
        title: str | None = None,
        external_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> UploadOutcome:
        reject_nul(filename, "file")
        reject_nul(title, "title")
        reject_nul(external_id, "external_id")
        if len(data) > self._settings.max_upload_bytes:
            raise PayloadTooLarge(
                f"The file is larger than the upload limit of {self._settings.max_upload_mb} MB"
            )
        content_type = content_type_for(filename, declared_type)
        if content_type is None:
            raise UnsupportedMediaType(
                f"Unsupported file type for '{filename}'. Supported: PDF, DOCX, XLSX, HTML, Markdown and plain text.",
                details={"supported": list(SUPPORTED_TYPES)},
            )
        if not data:
            raise ValidationFailed.field("file", "the file is empty")
        digest = hashlib.sha256(data).hexdigest()
        external_id = external_id.strip() if external_id and external_id.strip() else None
        try:
            outcome = await self._register(
                key, collection, filename, content_type, data, digest, title, external_id, metadata
            )
        except IntegrityError:
            # a concurrent upload of the same file or external id won the race
            async with self._db.session() as session:
                existing = await repo.document_by_hash(session, collection.id, digest)
            if existing is None:
                raise Conflict(
                    "Another upload for the same external_id is in progress", code="UPLOAD_CONFLICT"
                ) from None
            return UploadOutcome(existing, None, True)
        if outcome.job is not None:
            self._wake()
        return outcome

    async def _register(
        self,
        key: ApiKey,
        collection: CollectionRow,
        filename: str,
        content_type: str,
        data: bytes,
        digest: str,
        title: str | None,
        external_id: str | None,
        metadata: dict[str, Any] | None,
    ) -> UploadOutcome:
        async with self._db.session() as session:
            if external_id is not None:
                # uploads that share an external_id take turns, so each one replaces the previous version cleanly
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                    {"k": f"{collection.id}:{external_id}"},
                )
            same = await repo.document_by_hash(session, collection.id, digest)
            if same is not None and same.status != "failed":
                return UploadOutcome(same, None, True)
            target = same
            if target is None and external_id is not None:
                target = await repo.document_by_external_id(session, collection.id, external_id)
            if target is not None:
                # a failed document is retried; a changed file under the same external_id replaces the document in place
                target.content_type = content_type
                target.bytes = len(data)
                target.status = "processing"
                target.error = None
                target.updated_at = repo.now()
                if title:
                    target.title = title
                if metadata is not None:
                    target.metadata_ = metadata
                if external_id and target.external_id is None:
                    target.external_id = external_id
                document = target
                await self._blobs.write(document.id, data)
            else:
                document_id = new_id("doc")
                await self._blobs.write(document_id, data)
                try:
                    document = await repo.create_document(
                        session,
                        document_id=document_id,
                        collection_id=collection.id,
                        source_id=None,
                        external_id=external_id,
                        title=title or filename,
                        content_type=content_type,
                        content_hash=digest,
                        size=len(data),
                        metadata=metadata or {},
                    )
                except Exception:
                    await self._blobs.delete(document_id)
                    raise
            job = await repo.create_job(
                session,
                collection_id=collection.id,
                kind="document",
                created_by=key.name,
                document_id=document.id,
                total=1,
            )
            return UploadOutcome(document, job, False)

    async def reindex(self, key: ApiKey, collection: CollectionRow, document: DocumentRow) -> IngestJobRow:
        """Re-chunk and re-embed the stored file."""
        if await self._blobs.read(document.id) is None:
            raise NotFound(
                "The stored file of this document is missing, so it cannot be reindexed", code="FILE_MISSING"
            )
        async with self._db.session() as session:
            await repo.set_document_processing(session, document.id)
            job = await repo.create_job(
                session,
                collection_id=collection.id,
                kind="reindex",
                created_by=key.name,
                document_id=document.id,
                total=1,
            )
        self._wake()
        return job

    async def delete(self, document: DocumentRow) -> None:
        async with self._db.session() as session:
            row = await session.get(DocumentRow, document.id)
            if row is not None:
                await repo.delete_document(session, row)
        await self._blobs.delete(document.id)
