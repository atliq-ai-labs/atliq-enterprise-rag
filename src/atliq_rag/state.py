"""The objects a running service shares: database, keys, pipelines, worker and the services built on them."""

from __future__ import annotations

from dataclasses import dataclass

from atliq_rag.config import Settings
from atliq_rag.core.auth import KeyStore
from atliq_rag.db.session import Database
from atliq_rag.ingest.blobs import BlobStore
from atliq_rag.ingest.documents import DocumentService
from atliq_rag.ingest.pipelines import PipelineFactory
from atliq_rag.ingest.worker import IngestWorker
from atliq_rag.llm.client import LlmProvider
from atliq_rag.retrieval.service import RetrievalService

__all__ = ["AppState"]


@dataclass
class AppState:
    settings: Settings
    db: Database
    keys: KeyStore
    blobs: BlobStore
    llm: LlmProvider
    pipelines: PipelineFactory
    retrieval: RetrievalService
    documents: DocumentService
    worker: IngestWorker
