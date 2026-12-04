"""The original of every document is kept in ``<data>/blobs/<doc_id>`` so that it can be re-indexed."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from pathlib import Path

__all__ = ["BlobStore"]


class BlobStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, document_id: str) -> Path:
        if "/" in document_id or "\\" in document_id or document_id.startswith("."):
            raise ValueError(f"invalid document id {document_id!r}")
        return self.root / document_id

    def _write(self, document_id: str, data: bytes) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        target = self._path(document_id)
        temporary = target.with_name(f"{target.name}.{uuid.uuid4().hex}.part")
        try:
            temporary.write_bytes(data)
            for attempt in range(40):
                try:
                    os.replace(temporary, target)
                    break
                except PermissionError:  # Windows: the worker has the previous version open
                    if attempt == 39:
                        raise
                    time.sleep(0.05)
        finally:
            temporary.unlink(missing_ok=True)

    async def write(self, document_id: str, data: bytes) -> None:
        await asyncio.to_thread(self._write, document_id, data)

    async def read(self, document_id: str) -> bytes | None:
        path = self._path(document_id)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            return None

    def _delete(self, document_id: str) -> None:
        self._path(document_id).unlink(missing_ok=True)

    async def delete(self, document_id: str) -> None:
        await asyncio.to_thread(self._delete, document_id)

    async def delete_many(self, document_ids: list[str]) -> None:
        for document_id in document_ids:
            await self.delete(document_id)
