"""The in-process ingestion worker (6.5): ``INGEST_CONCURRENCY`` tasks take queued jobs, oldest first.

A document that fails is marked ``failed`` with the reason and counted on the job; the job goes on with the next
document. Jobs left ``running`` by a previous process are queued again at start-up.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from pathlib import PurePosixPath
from typing import Any

from atliq.rag.engine.ingest import IngestOutcome, ingest_document
from atliq.rag.protocols import Document
from atliq.rag.util import content_bytes
from sqlalchemy import delete, select, update

from atliq_rag.config import Settings
from atliq_rag.core.errors import failure_text
from atliq_rag.core.ids import new_id
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow, DocumentRow, IngestJobRow, SourceRow
from atliq_rag.db.session import Database
from atliq_rag.ingest.blobs import BlobStore
from atliq_rag.ingest.netguard import HostPolicy, require_public
from atliq_rag.ingest.parsers import content_type_for
from atliq_rag.ingest.pipelines import PipelineFactory
from atliq_rag.ingest.sources import apply_rules, build_source

__all__ = ["IngestWorker"]

log = logging.getLogger("atliq_rag.worker")
POLL_SECONDS = 1.0


def _basename(value: str | None) -> str:
    return PurePosixPath((value or "document").replace("\\", "/")).name or "document"


def _explicit_title(row: DocumentRow) -> str | None:
    """A title the engine should keep. A title that is just the file name was a placeholder: the engine derives a
    better one (an HTML ``<title>``, the first heading) from the content."""
    if content_type_for(row.title) is not None and "." in row.title:
        return None
    return row.title


class IngestWorker:
    def __init__(
        self, db: Database, pipelines: PipelineFactory, blobs: BlobStore, settings: Settings
    ) -> None:
        self._db = db
        self._pipelines = pipelines
        self._blobs = blobs
        self._settings = settings
        self._tasks: list[asyncio.Task[None]] = []
        self._wake: asyncio.Event | None = None
        self._stopping = False

    # -- lifecycle ----------------------------------------------------------------------------------

    async def start(self) -> None:
        async with self._db.session() as session:
            requeued = await repo.requeue_running_jobs(session)
        if requeued:
            log.info("queued interrupted jobs again", extra={"jobs": requeued})
        self._wake = asyncio.Event()
        self._stopping = False
        self._tasks = [
            asyncio.create_task(self._loop(n), name=f"ingest-{n}")
            for n in range(self._settings.ingest_concurrency)
        ]
        self.wake()

    async def stop(self) -> None:
        self._stopping = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def _loop(self, number: int) -> None:
        assert self._wake is not None
        while not self._stopping:
            try:
                async with self._db.session() as session:
                    job_id = await repo.claim_next_job(session)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("could not claim a job")
                job_id = None
                await asyncio.sleep(POLL_SECONDS * 3)
            if job_id is None:
                self._wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=POLL_SECONDS)
                continue
            await self.run_job(job_id)

    async def drain(self, timeout: float = 60.0) -> None:
        """Wait until no job is queued or running (tests and shutdown)."""
        from sqlalchemy import func

        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            async with self._db.session() as session:
                busy = (
                    await session.execute(
                        select(func.count())
                        .select_from(IngestJobRow)
                        .where(IngestJobRow.status.in_(("queued", "running")))
                    )
                ).scalar_one()
            if not busy:
                return
            self.wake()
            await asyncio.sleep(0.05)
        raise TimeoutError("ingestion jobs did not finish in time")

    # -- jobs ---------------------------------------------------------------------------------------

    async def run_job(self, job_id: str) -> None:
        try:
            async with self._db.session() as session:
                job = await repo.get_job(session, job_id)
                collection = await session.get(CollectionRow, job.collection_id) if job else None
            if job is None or collection is None:
                return
            log.info("job started", extra={"job": job.id, "kind": job.kind})
            pipeline = await self._pipelines.for_collection(collection)
            if job.kind in ("document", "reindex"):
                await self._run_document_job(job, pipeline)
            elif job.kind == "source_sync":
                await self._run_source_sync(job, collection, pipeline)
            else:
                raise ValueError(f"unknown job kind {job.kind!r}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("job failed", extra={"job": job_id})
            await self._finish(job_id, "failed", error=failure_text(exc)[:2000])

    async def _finish(self, job_id: str, status: str, *, error: str | None = None, **values: Any) -> None:
        async with self._db.session() as session:
            await repo.update_job(
                session, job_id, status=status, error=error, finished_at=repo.now(), **values
            )

    async def _progress(self, job_id: str, processed: int, failed: int, total: int | None = None) -> None:
        values: dict[str, Any] = {"processed": processed, "failed": failed}
        if total is not None:
            values["total"] = total
        async with self._db.session() as session:
            await repo.update_job(session, job_id, **values)

    # -- one document -------------------------------------------------------------------------------

    async def _ingest(
        self,
        pipeline: Any,
        document: DocumentRow,
        data: bytes,
        *,
        force: bool,
        source_name: str | None = None,
    ) -> IngestOutcome:
        engine_doc = Document(
            id=document.id,
            content=data,
            content_type=document.content_type,
            filename=_basename(document.external_id or document.title),
            title=_explicit_title(document),
            metadata=dict(document.metadata_),
            external_id=document.external_id,
            source=document.external_id,
        )
        return await ingest_document(
            engine_doc,
            parser=pipeline.parser,
            chunker=pipeline.chunker,
            enrichers=[],
            embedder=pipeline.embedder,
            index=pipeline.index,
            hooks=pipeline.hooks,
            chunk_settings=None,
            force=force,
            source_name=source_name,
        )

    async def _process(
        self,
        pipeline: Any,
        document: DocumentRow,
        data: bytes | None,
        *,
        force: bool,
        source_name: str | None = None,
    ) -> bool:
        """Index one stored document; returns whether it succeeded. A failure marks the document ``failed``."""
        try:
            if data is None:
                raise FileNotFoundError("the stored file is missing")
            outcome = await self._ingest(pipeline, document, data, force=force, source_name=source_name)
            if outcome.skipped:
                await self._fail_document(document.id, outcome.reason or "nothing to index")
                return False
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("document failed", extra={"document": document.id, "error": str(exc)[:300]})
            await self._fail_document(document.id, failure_text(exc))
            return False

    async def _fail_document(self, document_id: str, error: str) -> None:
        async with self._db.session() as session:
            await repo.set_document_failed(session, document_id, error)

    async def _run_document_job(self, job: IngestJobRow, pipeline: Any) -> None:
        async with self._db.session() as session:
            document = await session.get(DocumentRow, job.document_id) if job.document_id else None
        if document is None:
            await self._finish(job.id, "failed", error="The document no longer exists")
            return
        data = await self._blobs.read(document.id)
        ok = await self._process(pipeline, document, data, force=job.kind == "reindex")
        if ok:
            await self._finish(job.id, "succeeded", processed=1, failed=0)
        else:
            async with self._db.session() as session:
                failed = await session.get(DocumentRow, document.id)
            await self._finish(
                job.id, "failed", error=failed.error if failed else None, processed=0, failed=1
            )

    # -- source sync --------------------------------------------------------------------------------

    async def _run_source_sync(self, job: IngestJobRow, collection: CollectionRow, pipeline: Any) -> None:
        async with self._db.session() as session:
            source = await session.get(SourceRow, job.source_id) if job.source_id else None
        if source is None:
            await self._finish(job.id, "failed", error="The source no longer exists")
            return
        connector = build_source(
            source.type,
            source.config,
            data_dir=self._settings.data_dir,
            allow_hosts=self._settings.crawl_allow_hosts,
        )
        try:
            if source.type == "crawl":
                await require_public(
                    HostPolicy([self._settings.crawl_allow_hosts]), source.config["base_url"]
                )
            await self._sync_connector(job, collection, pipeline, source, connector)
        finally:
            owned = getattr(connector, "owned_client", None)
            if owned is not None:
                await owned.aclose()

    async def _sync_connector(
        self, job: IngestJobRow, collection: CollectionRow, pipeline: Any, source: SourceRow, connector: Any
    ) -> None:
        total: int | None = None
        files = getattr(connector, "_files", None)
        if source.type == "folder" and callable(files):
            total = len(files())
        await self._progress(job.id, 0, 0, total)
        processed = failed = 0
        seen: set[str] = set()
        async for item in connector.items():
            if item.external_id:
                seen.add(item.external_id)
            result = await self._sync_item(pipeline, collection, source, item)
            if result == "failed":
                failed += 1
            else:
                processed += 1
            await self._progress(job.id, processed, failed)
        deleted = 0
        if source.delete_missing:
            deleted = await self._delete_missing(source, seen)
        async with self._db.session() as session:
            await session.execute(
                update(SourceRow).where(SourceRow.id == source.id).values(last_sync_at=repo.now())
            )
        log.info(
            "source synced",
            extra={"source": source.id, "processed": processed, "failed": failed, "deleted": deleted},
        )
        await self._finish(job.id, "succeeded", processed=processed, failed=failed, total=processed + failed)

    async def _sync_item(
        self, pipeline: Any, collection: CollectionRow, source: SourceRow, item: Document
    ) -> str:
        """``indexed``, ``unchanged``, ``skipped`` or ``failed`` for one item of a source."""
        data = content_bytes(item.content)
        path = item.external_id or item.filename or ""
        content_type = content_type_for(item.filename or path, item.content_type)
        if content_type is None:
            return "skipped"
        if len(data) > self._settings.max_upload_bytes or not data:
            return "skipped" if not data else "failed"
        digest = hashlib.sha256(data).hexdigest()
        metadata = {**source.metadata_defaults, **apply_rules(source.metadata_rules, path)}
        async with self._db.session() as session:
            same = await repo.document_by_hash(session, collection.id, digest)
            if same is not None and same.status != "failed":
                if same.external_id == item.external_id and same.source_id is None:
                    same.source_id = source.id
                return "unchanged"
            document = same
            if document is None and item.external_id:
                document = await repo.document_by_external_id(session, collection.id, item.external_id)
            if document is not None:
                document.content_type = content_type
                document.bytes = len(data)
                document.status = "processing"
                document.error = None
                document.metadata_ = metadata
                document.source_id = source.id
                document.updated_at = repo.now()
            else:
                document_id = new_id("doc")
                document = await repo.create_document(
                    session,
                    document_id=document_id,
                    collection_id=collection.id,
                    source_id=source.id,
                    external_id=item.external_id,
                    title=_basename(path),
                    content_type=content_type,
                    content_hash=digest,
                    size=len(data),
                    metadata=metadata,
                )
        await self._blobs.write(document.id, data)
        ok = await self._process(pipeline, document, data, force=True, source_name=source.name)
        return "indexed" if ok else "failed"

    async def _delete_missing(self, source: SourceRow, seen: set[str]) -> int:
        async with self._db.session() as session:
            stale = list(
                (
                    await session.execute(
                        select(DocumentRow.id).where(
                            DocumentRow.source_id == source.id,
                            DocumentRow.external_id.is_not(None),
                            DocumentRow.external_id.not_in(seen) if seen else DocumentRow.id.is_not(None),
                        )
                    )
                ).scalars()
            )
            if stale:
                await session.execute(delete(DocumentRow).where(DocumentRow.id.in_(stale)))
        await self._blobs.delete_many(stale)
        return len(stale)
