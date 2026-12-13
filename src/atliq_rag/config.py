"""Environment-driven settings. Nothing here opens a connection or reads a file."""

from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import importlib.util
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "HASH_EMBEDDING_MODEL",
    "Settings",
    "SettingsError",
    "default_docs_dir",
    "docling_installed",
    "normalize_base_path",
]

#: ``EMBEDDING_MODEL`` value that selects the offline hash embedder (tests and local development)
HASH_EMBEDDING_MODEL = "hash"
DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIMENSIONS = 384
EMBEDDING_INPUT_LIMIT = 512


class SettingsError(ValueError):
    """An environment variable has an unusable value (the service refuses to start)."""


@functools.cache
def docling_installed() -> bool:
    """Whether the optional ``docling`` package can be imported (the standard image does not include it)."""
    try:
        return importlib.util.find_spec("docling") is not None
    except (ImportError, ValueError):
        return False


def default_docs_dir() -> Path:
    """The product documentation: ``/app/docs`` in the image, ``docs/`` of the checkout otherwise."""
    for candidate in (Path("/app/docs"), Path(__file__).resolve().parents[2] / "docs"):
        if candidate.is_dir():
            return candidate
    return Path("docs")


_BASE_PATH = re.compile(r"/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*")


def normalize_base_path(value: str) -> str:
    """``""`` (standalone) or ``/prefix`` without a trailing slash. Raises :class:`SettingsError` for anything else."""
    cleaned = value.strip().rstrip("/")
    if not cleaned:
        return ""
    if not _BASE_PATH.fullmatch(cleaned) or {".", ".."} & set(cleaned.split("/")):
        raise SettingsError(
            f"BASE_PATH must look like /rag (letters, digits, - . _ ~ and slashes), got {value!r}"
        )
    return cleaned


def _session_key(raw: str) -> bytes:
    if not raw:
        return b""
    try:
        key = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SettingsError("PLATFORM_SESSION_KEY must be base64") from exc
    if len(key) < 32:
        raise SettingsError("PLATFORM_SESSION_KEY must decode to at least 32 bytes")
    return key


def _int(env: Mapping[str, str], name: str, default: int, minimum: int = 0) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise SettingsError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise SettingsError(f"{name} must be at least {minimum}, got {value}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = env.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise SettingsError(f"{name} must be true or false, got {raw!r}")


@dataclass(frozen=True)
class Settings:
    database_url: str = "postgresql+psycopg://rag:rag@localhost:5433/rag"
    api_keys: str = ""
    api_keys_file: str = "/app/config/keys.yaml"
    ui_user: str = "admin"
    ui_password: str = "admin"
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    parser: str = "light"
    max_upload_mb: int = 25
    export_max_document_mb: int = 100
    ingest_concurrency: int = 1
    llm_mode: str = "stub"
    llm_base_url: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = "default"
    otlp_endpoint: str = ""
    otel_capture_content: bool = False
    log_level: str = "info"
    #: where folder sources may read from, and where uploaded originals are kept (``<data_dir>/blobs``)
    data_dir: str = "/data"
    #: hosts, addresses or CIDR ranges a crawl source may reach although they are not public (``CRAWL_ALLOW_HOSTS``)
    crawl_allow_hosts: str = ""
    blobs_dir: str = ""
    docs_dir: str = ""
    session_secret: str = field(default="", repr=False)
    #: the path prefix this service is served under behind the gateway (``/rag``); empty when it runs on its own
    base_path: str = ""
    #: the platform home as the browser reaches it (``/``, or a full URL); empty switches the shell off
    platform_url: str = ""
    #: where an unauthenticated browser is sent to sign in (``/login``); empty keeps the explorer's own sign-in
    platform_login_url: str = ""
    #: the key that signs the platform's session cookie, shared with the platform and AgentBuilder; empty means the
    #: platform cookie is not accepted
    platform_session_key: bytes = field(default=b"", repr=False)

    # -- derived ----------------------------------------------------------------------------------

    @property
    def sqlalchemy_url(self) -> str:
        """The URL in SQLAlchemy's form (``postgresql+psycopg://``)."""
        url = self.database_url
        for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        return url

    @property
    def dsn(self) -> str:
        """The URL in libpq form, for the engine's connection pool."""
        return "postgresql://" + self.sqlalchemy_url[len("postgresql+psycopg://") :]

    @property
    def effective_parser(self) -> str:
        """The parser in use. ``PARSER=docling`` only takes effect where the ``docling`` package is installed;
        elsewhere the light parser reads the documents and nothing fails on a missing package."""
        return "docling" if self.parser == "docling" and docling_installed() else "light"

    @property
    def parser_fallback(self) -> bool:
        """``PARSER=docling`` was asked for but the light parser is in use because Docling is not installed."""
        return self.parser == "docling" and self.effective_parser == "light"

    @property
    def uses_hash_embeddings(self) -> bool:
        return self.embedding_model.strip().lower() == HASH_EMBEDDING_MODEL

    @property
    def embedding_model_name(self) -> str:
        """The model name stored on a collection."""
        return HASH_EMBEDDING_MODEL if self.uses_hash_embeddings else self.embedding_model

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def export_max_document_bytes(self) -> int:
        return self.export_max_document_mb * 1024 * 1024

    @property
    def blobs_path(self) -> Path:
        return Path(self.blobs_dir) if self.blobs_dir else Path(self.data_dir) / "blobs"

    @property
    def docs_path(self) -> Path:
        return Path(self.docs_dir) if self.docs_dir else default_docs_dir()

    @property
    def session_key(self) -> bytes:
        """The key that signs UI session cookies: ``SESSION_SECRET``, else derived from the UI account."""
        material = self.session_secret or f"{self.ui_user}\x00{self.ui_password}"
        return hashlib.sha256(("atliq-rag-session\x00" + material).encode()).digest()

    def url(self, path: str) -> str:
        """An address on this service as the browser reaches it: ``path`` (starting with a slash) behind the base
        path. Every absolute path the service emits (links, redirects, cookie paths) goes through here."""
        return self.base_path + path

    @property
    def platform_home(self) -> str:
        """The platform home URL without a trailing slash (``""`` for ``/``)."""
        return self.platform_url.rstrip("/")

    def platform_link(self, path: str) -> str:
        """An address on the platform origin (``path`` starts with a slash)."""
        return self.platform_home + path

    @property
    def cookie_path(self) -> str:
        return self.base_path or "/"

    # -- loading ----------------------------------------------------------------------------------

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        e: Mapping[str, str] = os.environ if env is None else env
        defaults = cls()

        def text(name: str, default: str) -> str:
            value = e.get(name)
            return default if value is None or value.strip() == "" else value.strip()

        parser = text("PARSER", defaults.parser).lower()
        if parser not in ("light", "docling"):
            raise SettingsError(f"PARSER must be 'light' or 'docling', got {parser!r}")
        llm_mode = text("LLM_MODE", defaults.llm_mode).lower()
        if llm_mode not in ("stub", "live"):
            raise SettingsError(f"LLM_MODE must be 'stub' or 'live', got {llm_mode!r}")
        if llm_mode == "live" and not e.get("LLM_BASE_URL", "").strip():
            raise SettingsError("LLM_MODE=live needs LLM_BASE_URL")
        level = text("LOG_LEVEL", defaults.log_level).lower()
        if level not in ("debug", "info", "warning", "error", "critical"):
            raise SettingsError(f"LOG_LEVEL must be debug, info, warning, error or critical, got {level!r}")
        return cls(
            database_url=text("DATABASE_URL", defaults.database_url),
            api_keys=e.get("API_KEYS", "").strip(),
            api_keys_file=text("API_KEYS_FILE", defaults.api_keys_file),
            ui_user=text("UI_USER", defaults.ui_user),
            ui_password=e.get("UI_PASSWORD", defaults.ui_password) or defaults.ui_password,
            embedding_model=text("EMBEDDING_MODEL", defaults.embedding_model),
            parser=parser,
            max_upload_mb=_int(e, "MAX_UPLOAD_MB", defaults.max_upload_mb, 1),
            export_max_document_mb=_int(e, "EXPORT_MAX_DOCUMENT_MB", defaults.export_max_document_mb, 1),
            ingest_concurrency=_int(e, "INGEST_CONCURRENCY", defaults.ingest_concurrency, 1),
            llm_mode=llm_mode,
            llm_base_url=e.get("LLM_BASE_URL", "").strip(),
            llm_api_key=e.get("LLM_API_KEY", "").strip(),
            llm_model=text("LLM_MODEL", defaults.llm_model),
            otlp_endpoint=e.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip(),
            otel_capture_content=_bool(e, "OTEL_CAPTURE_CONTENT", False),
            log_level=level,
            data_dir=text("DATA_DIR", defaults.data_dir),
            crawl_allow_hosts=e.get("CRAWL_ALLOW_HOSTS", "").strip(),
            blobs_dir=e.get("BLOBS_DIR", "").strip(),
            docs_dir=e.get("DOCS_DIR", "").strip(),
            session_secret=e.get("SESSION_SECRET", "").strip(),
            base_path=normalize_base_path(e.get("BASE_PATH", "")),
            platform_url=e.get("PLATFORM_URL", "").strip(),
            platform_login_url=e.get("PLATFORM_LOGIN_URL", "").strip(),
            platform_session_key=_session_key(e.get("PLATFORM_SESSION_KEY", "").strip()),
        )
