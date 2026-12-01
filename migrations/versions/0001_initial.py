"""Initial schema: collections, sources, documents, chunks, ingest jobs and the query log.

Revision ID: 0001_initial
Revises:
Create Date: 2025-01-15
"""

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

# The embedding dimension, 384, is fixed in version 1.
STATEMENTS = [
    "CREATE EXTENSION IF NOT EXISTS vector",
    """
    CREATE TABLE collections (
      id                   text PRIMARY KEY,
      name                 text NOT NULL UNIQUE,
      description          text,
      embedding_model      text NOT NULL,
      embedding_dim        int  NOT NULL,
      chunk_max_tokens     int  NOT NULL DEFAULT 480,
      chunk_overlap_tokens int  NOT NULL DEFAULT 64,
      settings             jsonb NOT NULL DEFAULT '{}',
      created_at           timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE sources (
      id                text PRIMARY KEY,
      collection_id     text NOT NULL REFERENCES collections ON DELETE CASCADE,
      type              text NOT NULL,
      name              text NOT NULL,
      config            jsonb NOT NULL,
      metadata_rules    jsonb NOT NULL DEFAULT '[]',
      metadata_defaults jsonb NOT NULL DEFAULT '{}',
      delete_missing    boolean NOT NULL DEFAULT false,
      last_sync_at      timestamptz,
      created_at        timestamptz NOT NULL DEFAULT now(),
      UNIQUE (collection_id, name)
    )
    """,
    """
    CREATE TABLE documents (
      id            text PRIMARY KEY,
      collection_id text NOT NULL REFERENCES collections ON DELETE CASCADE,
      source_id     text REFERENCES sources ON DELETE SET NULL,
      external_id   text,
      title         text NOT NULL,
      content_type  text NOT NULL,
      content_hash  text NOT NULL,
      bytes         bigint NOT NULL,
      page_count    int,
      metadata      jsonb NOT NULL DEFAULT '{}',
      status        text NOT NULL,
      error         text,
      created_at    timestamptz NOT NULL DEFAULT now(),
      updated_at    timestamptz NOT NULL DEFAULT now(),
      UNIQUE (collection_id, content_hash),
      UNIQUE (collection_id, external_id)
    )
    """,
    """
    CREATE TABLE chunks (
      id            text PRIMARY KEY,
      collection_id text NOT NULL REFERENCES collections ON DELETE CASCADE,
      document_id   text NOT NULL REFERENCES documents ON DELETE CASCADE,
      ord           int  NOT NULL,
      text          text NOT NULL,
      token_count   int  NOT NULL,
      page          int,
      section       text,
      metadata      jsonb NOT NULL DEFAULT '{}',
      embedding     vector(384) NOT NULL,
      tsv           tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(section,'') || ' ' || text)) STORED
    )
    """,
    "CREATE INDEX ix_chunks_collection ON chunks (collection_id)",
    "CREATE INDEX ix_chunks_embedding  ON chunks USING hnsw (embedding vector_cosine_ops)",
    "CREATE INDEX ix_chunks_tsv        ON chunks USING gin (tsv)",
    "CREATE INDEX ix_chunks_metadata   ON chunks USING gin (metadata)",
    """
    CREATE TABLE ingest_jobs (
      id            text PRIMARY KEY,
      collection_id text NOT NULL REFERENCES collections ON DELETE CASCADE,
      kind          text NOT NULL,
      source_id     text,
      document_id   text,
      status        text NOT NULL,
      created_by    text,
      total         int,
      processed     int NOT NULL DEFAULT 0,
      failed        int NOT NULL DEFAULT 0,
      error         text,
      created_at    timestamptz NOT NULL DEFAULT now(),
      started_at    timestamptz,
      finished_at   timestamptz
    )
    """,
    """
    CREATE TABLE query_log (
      id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      ts            timestamptz NOT NULL DEFAULT now(),
      key_name      text,
      role          text,
      collection_id text,
      kind          text NOT NULL,
      query         text,
      mode          text,
      filters       jsonb,
      top_k         int,
      result_count  int,
      latency_ms    int,
      error         text
    )
    """,
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for table in ("query_log", "ingest_jobs", "chunks", "documents", "sources", "collections"):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
