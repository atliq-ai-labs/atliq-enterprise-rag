"""Sources: validation of their definitions, the engine's folder and crawl connectors, and metadata rules.

A source is a recurring definition of where documents come from. ``folder`` walks a directory under the data
directory and ``crawl`` follows same-origin links from a base URL (honouring ``robots.txt``). For both,
``metadata_defaults`` apply to every document and ``metadata_rules`` (``{"path_regex": "...", "set": {"key":
"value or $1"}}``) are evaluated against the item path.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlsplit, urlunsplit

from atliq.errors import ConfigurationError, ConnectorError
from atliq.rag import CrawlSource, FolderSource, MetadataFromPath
from atliq.rag.engine import InvalidMetadata, normalize_metadata
from atliq.rag.protocols import Chunk, Document
from pydantic import ValidationError as PydanticValidationError

from atliq_rag.core.errors import ValidationFailed
from atliq_rag.core.text import reject_nul, reject_system_keys
from atliq_rag.ingest.netguard import HostPolicy, guarded_client

__all__ = [
    "SOURCE_TYPES",
    "apply_rules",
    "build_source",
    "redact_config",
    "redact_url",
    "validate_defaults",
    "validate_rules",
    "validate_source_config",
]

log = logging.getLogger("atliq_rag.sources")
SOURCE_TYPES = ("folder", "crawl")
_CRAWL_FIELDS = ("base_url", "max_pages", "max_depth", "same_origin", "include")
_FOLDER_FIELDS = ("path", "include", "exclude")


def _under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def validate_source_config(
    source_type: str, config: Mapping[str, Any], data_dir: str, allow_hosts: str = ""
) -> dict[str, Any]:
    """The normalized config of a source. Raises 422 ``VALIDATION_ERROR``; a folder must be under the data directory
    and a crawl must target a public host (``allow_hosts`` is the operator's ``CRAWL_ALLOW_HOSTS``)."""
    if source_type not in SOURCE_TYPES:
        raise ValidationFailed.field("type", f"type must be one of {', '.join(SOURCE_TYPES)}")
    allowed = _FOLDER_FIELDS if source_type == "folder" else _CRAWL_FIELDS
    unknown = sorted(set(config) - set(allowed))
    if unknown:
        raise ValidationFailed.field(
            "config", f"unknown field(s) {', '.join(unknown)}; allowed: {', '.join(allowed)}"
        )
    if source_type == "folder":
        raw = config.get("path")
        if not isinstance(raw, str) or not raw.strip():
            raise ValidationFailed.field("config.path", "a folder source needs a path")
        root = Path(data_dir).resolve()
        resolved = Path(raw).resolve()
        if not _under(resolved, root):
            raise ValidationFailed.field("config.path", f"the path must be under {Path(data_dir).as_posix()}")
        for field in ("include", "exclude"):
            value = config.get(field, [])
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValidationFailed.field(f"config.{field}", "expected a list of glob patterns")
        return {
            "path": raw,
            "include": list(config.get("include") or ["*"]),
            "exclude": list(config.get("exclude") or []),
        }
    base_url = config.get("base_url")
    if (
        not isinstance(base_url, str)
        or urlparse(base_url).scheme not in ("http", "https")
        or not urlparse(base_url).netloc
    ):
        raise ValidationFailed.field("config.base_url", "a crawl source needs an http or https base_url")
    problem = HostPolicy([allow_hosts]).check_syntax(base_url)
    if problem is not None:
        raise ValidationFailed.field("config.base_url", f"base_url is not allowed: {problem}")
    try:
        cfg = CrawlSource.Config.model_validate({k: v for k, v in config.items() if v is not None})
    except PydanticValidationError as exc:
        details = [
            {"field": "config." + ".".join(str(p) for p in err["loc"]), "message": err["msg"]}
            for err in exc.errors()
        ]
        raise ValidationFailed("Invalid crawl configuration", details) from exc
    for name, value, low, high in (
        ("max_pages", cfg.max_pages, 1, 5000),
        ("max_depth", cfg.max_depth, 0, 10),
    ):
        if not low <= value <= high:
            raise ValidationFailed.field(f"config.{name}", f"{name} must be between {low} and {high}")
    return {
        "base_url": cfg.base_url,
        "max_pages": cfg.max_pages,
        "max_depth": cfg.max_depth,
        "same_origin": cfg.same_origin,
        "include": list(cfg.include),
    }


def validate_rules(rules: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Check ``metadata_rules``: each is ``{path_regex, set}`` with a valid regular expression."""
    out: list[dict[str, Any]] = []
    problems: list[dict[str, str]] = []
    for i, rule in enumerate(rules or []):
        where = f"metadata_rules[{i}]"
        if not isinstance(rule, Mapping) or set(rule) - {"path_regex", "set"}:
            problems.append({"field": where, "message": "a rule has the fields path_regex and set"})
            continue
        regex, assignments = rule.get("path_regex"), rule.get("set")
        if not isinstance(regex, str) or not regex:
            problems.append({"field": f"{where}.path_regex", "message": "a regular expression is required"})
            continue
        try:
            re.compile(regex)
        except re.error as exc:
            problems.append({"field": f"{where}.path_regex", "message": f"invalid regular expression: {exc}"})
            continue
        if (
            not isinstance(assignments, Mapping)
            or not assignments
            or not all(isinstance(k, str) and k and isinstance(v, str) for k, v in assignments.items())
        ):
            problems.append(
                {
                    "field": f"{where}.set",
                    "message": "set is an object of metadata keys to strings (use $1 for a capture group)",
                }
            )
            continue
        reject_system_keys(assignments, f"{where}.set")
        out.append({"path_regex": regex, "set": dict(assignments)})
    if problems:
        raise ValidationFailed("Invalid metadata rules", problems)
    return out


def validate_defaults(defaults: Mapping[str, Any] | None, field: str = "metadata_defaults") -> dict[str, Any]:
    """Metadata values are strings or lists of strings; numbers are stored as strings, anything else is a 422."""
    reject_nul(defaults, field)
    reject_system_keys(defaults or {}, field)
    try:
        return dict(normalize_metadata(defaults or {}))
    except InvalidMetadata as exc:
        raise ValidationFailed.field(f"{field}.{exc.key}" if exc.key else field, str(exc)) from exc


class ContainedFolderSource(FolderSource):
    """A folder source that never reads outside its root: files reached through symbolic links or junctions whose
    target lies elsewhere are skipped."""

    def _files(self) -> list[tuple[str, Path]]:
        root = self.path.resolve()
        kept: list[tuple[str, Path]] = []
        for rel, file in super()._files():
            try:
                inside = _under(file.resolve(), root)
            except OSError:
                inside = False
            if inside:
                kept.append((rel, file))
            else:
                log.warning("folder source skipped a file outside its root", extra={"path": rel})
        return kept


def build_source(
    source_type: str, config: Mapping[str, Any], *, data_dir: str = "", allow_hosts: str = ""
) -> Any:
    """The engine's connector for a stored source definition. A folder is checked against the data directory again
    (a link may have been added since the source was created) and a crawl runs through the outbound host policy.
    A crawl connector carries its HTTP client as ``owned_client``: the caller closes it."""
    try:
        if source_type == "folder":
            if data_dir and not _under(Path(config["path"]).resolve(), Path(data_dir).resolve()):
                raise ConnectorError(f"folder source: {config['path']} is not under the data directory")
            return ContainedFolderSource(
                config["path"], include=config.get("include"), exclude=config.get("exclude")
            )
        same_origin = config.get("same_origin", True)
        client = guarded_client(HostPolicy([allow_hosts]), config["base_url"], same_origin=same_origin)
        connector = CrawlSource(
            config["base_url"],
            max_pages=config.get("max_pages", 200),
            max_depth=config.get("max_depth", 3),
            same_origin=same_origin,
            include=config.get("include"),
            client=client,
        )
        connector.owned_client = client  # type: ignore[attr-defined]
        return connector
    except ConfigurationError as exc:  # pragma: no cover - validated at creation
        raise ValidationFailed.field("config", str(exc)) from exc


def redact_url(url: str) -> str:
    """``url`` without a user name and password (older definitions may still hold them)."""
    parts = urlsplit(url)
    if parts.username is None and parts.password is None:
        return url
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def redact_config(source_type: str, config: Mapping[str, Any]) -> dict[str, Any]:
    """The source config as it is shown and exported: no credentials in a crawl's ``base_url``."""
    out = dict(config)
    if source_type == "crawl" and isinstance(out.get("base_url"), str):
        out["base_url"] = redact_url(out["base_url"])
    return out


def apply_rules(rules: Sequence[Mapping[str, Any]], path: str) -> dict[str, str]:
    """The metadata the rules assign to an item at ``path`` (later rules win)."""
    if not rules:
        return {}
    enricher = MetadataFromPath(list(rules))
    return enricher.enrich(Document(source=path.lstrip("/") or path), Chunk(text=""))
