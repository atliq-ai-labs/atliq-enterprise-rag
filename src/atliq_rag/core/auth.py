"""API keys: the key file, roles and pipeline grants.

Keys identify services, never end users. Every key has a role (``viewer``, ``editor``, ``admin``) and a list of
pipeline grants (names, or ``["*"]``). Secrets are held only as SHA-256 digests and compared in constant time.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from atliq_rag.core.errors import Forbidden

__all__ = [
    "ALL_PIPELINES",
    "ROLES",
    "UI_KEY",
    "ApiKey",
    "KeyFileError",
    "KeyStore",
    "parse_key_file",
    "parse_legacy_keys",
]

log = logging.getLogger("atliq_rag.auth")

ROLES = ("viewer", "editor", "admin")
_RANK = {role: i for i, role in enumerate(ROLES)}
ALL_PIPELINES = "*"
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_ENTRY_FIELDS = frozenset({"name", "role", "pipelines", "key", "key_sha256"})


@dataclass(frozen=True)
class ApiKey:
    """What the service knows about a caller: never the secret itself."""

    name: str
    role: str
    pipelines: tuple[str, ...]

    @property
    def has_all_pipelines(self) -> bool:
        return ALL_PIPELINES in self.pipelines

    def grants(self, collection_name: str) -> bool:
        return self.has_all_pipelines or collection_name in self.pipelines

    def allows(self, role: str) -> bool:
        return _RANK[self.role] >= _RANK[role]

    def require(self, role: str, *, all_pipelines: bool = False, action: str = "this operation") -> None:
        """Raise 403 ``FORBIDDEN`` (with ``details.required_role``) unless the key may do ``action``."""
        if not self.allows(role):
            raise Forbidden(
                f"The {self.role} role cannot do {action}; it needs the {role} role", required_role=role
            )
        if all_pipelines and not self.has_all_pipelines:
            raise Forbidden(
                f"{action[0].upper() + action[1:]} needs an {role} key with the grant '*'",
                required_role=role,
                extra={"required_grant": ALL_PIPELINES},
            )

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "role": self.role, "pipelines": list(self.pipelines)}


#: the explorer UI acts as an admin key with every grant
UI_KEY = ApiKey(name="ui", role="admin", pipelines=(ALL_PIPELINES,))


class KeyFileError(ValueError):
    """The key file is invalid. ``details`` is a list of ``{field, message}``."""

    def __init__(self, message: str, details: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or []


@dataclass(frozen=True)
class _Entry:
    key: ApiKey
    digest: bytes
    plain: bool


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


def parse_key_file(text: str, source: str = "key file") -> list[_Entry]:
    """Parse and validate key definitions. Raises :class:`KeyFileError` listing every problem."""
    try:
        doc = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError as exc:
        raise KeyFileError(
            f"The {source} is not valid YAML", [{"field": "", "message": str(exc).splitlines()[0]}]
        ) from exc
    if doc is None:
        doc = {}
    if not isinstance(doc, dict) or not isinstance(doc.get("keys", []), list):
        raise KeyFileError(
            f"The {source} must be a mapping with a 'keys' list",
            [{"field": "keys", "message": "expected a list"}],
        )
    problems: list[dict[str, str]] = []
    entries: list[_Entry] = []
    seen: set[str] = set()
    for i, item in enumerate(doc.get("keys", [])):
        where = f"keys[{i}]"
        if not isinstance(item, dict):
            problems.append({"field": where, "message": "expected a mapping"})
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            problems.append({"field": f"{where}.name", "message": "a name is required"})
            continue
        if name in seen:
            problems.append({"field": f"{where}.name", "message": f"the name '{name}' is used twice"})
            continue
        seen.add(name)
        extra = sorted(str(k) for k in set(item) - _ENTRY_FIELDS)
        if extra:
            problems.append(
                {
                    "field": where,
                    "message": f"'{name}': unknown field(s) {', '.join(extra)}; "
                    f"allowed: {', '.join(sorted(_ENTRY_FIELDS))}",
                }
            )
            continue
        role = item.get("role")
        if role not in ROLES:
            problems.append({"field": f"{where}.role", "message": f"role must be one of {', '.join(ROLES)}"})
        pipelines = item.get("pipelines")
        if (
            not isinstance(pipelines, list)
            or not pipelines
            or not all(isinstance(p, str) and p for p in pipelines)
        ):
            problems.append(
                {"field": f"{where}.pipelines", "message": 'a non-empty list of pipeline names, or ["*"]'}
            )
        plain, hashed = item.get("key"), item.get("key_sha256")
        if (plain is None) == (hashed is None):
            problems.append(
                {"field": where, "message": f"'{name}': give exactly one of 'key' and 'key_sha256'"}
            )
            continue
        if plain is not None and (not isinstance(plain, str) or not plain):
            problems.append({"field": f"{where}.key", "message": "the key must be a non-empty string"})
            continue
        if hashed is not None and (not isinstance(hashed, str) or not _SHA256.match(hashed)):
            problems.append(
                {"field": f"{where}.key_sha256", "message": "expected 64 hexadecimal characters (SHA-256)"}
            )
            continue
        if (
            role in ROLES
            and isinstance(pipelines, list)
            and pipelines
            and all(isinstance(p, str) and p for p in pipelines)
        ):
            digest = _digest(plain) if plain is not None else bytes.fromhex(str(hashed))
            twin = next((e.key.name for e in entries if hmac.compare_digest(e.digest, digest)), None)
            if twin is not None:
                problems.append(
                    {
                        "field": where,
                        "message": f"'{name}' has the same secret as '{twin}'; every key needs its own secret",
                    }
                )
                continue
            entries.append(_Entry(ApiKey(name, str(role), tuple(pipelines)), digest, plain is not None))
    if problems:
        raise KeyFileError(f"The {source} is invalid", problems)
    return entries


def parse_legacy_keys(value: str) -> list[_Entry]:
    """The development-only ``API_KEYS`` variable: ``name:key`` pairs separated by commas, each an admin key
    with every grant."""
    entries: list[_Entry] = []
    problems: list[dict[str, str]] = []
    for part in (p.strip() for p in value.split(",")):
        if not part:
            continue
        name, sep, secret = part.partition(":")
        if not sep or not name.strip() or not secret:
            problems.append({"field": "API_KEYS", "message": f"'{name or part}': expected name:key"})
            continue
        entries.append(_Entry(ApiKey(name.strip(), "admin", (ALL_PIPELINES,)), _digest(secret), True))
    if problems:
        raise KeyFileError("API_KEYS is invalid", problems)
    return entries


class KeyStore:
    """The current key definitions. ``reload`` swaps them atomically: an invalid file changes nothing."""

    def __init__(self, path: str | Path | None, legacy: str = "") -> None:
        self._path = Path(path) if path else None
        self._legacy = legacy
        self._entries: tuple[_Entry, ...] = ()

    @classmethod
    def from_entries(cls, entries: Iterable[_Entry]) -> KeyStore:
        store = cls(None)
        store._entries = tuple(entries)
        return store

    def _read(self) -> tuple[_Entry, ...]:
        entries: list[_Entry] = []
        file_present = self._path is not None and self._path.is_file()
        if file_present:
            assert self._path is not None
            entries.extend(parse_key_file(self._path.read_text(encoding="utf-8"), f"key file {self._path}"))
        elif not self._legacy:
            raise KeyFileError(
                f"The key file {self._path} does not exist and API_KEYS is empty",
                [{"field": "API_KEYS_FILE", "message": "file not found"}],
            )
        names = {e.key.name for e in entries}
        for entry in parse_legacy_keys(self._legacy):
            if entry.key.name in names:
                raise KeyFileError(
                    "API_KEYS clashes with the key file",
                    [
                        {
                            "field": "API_KEYS",
                            "message": f"the name '{entry.key.name}' is also in the key file",
                        }
                    ],
                )
            twin = next((e.key.name for e in entries if hmac.compare_digest(e.digest, entry.digest)), None)
            if twin is not None:
                raise KeyFileError(
                    "API_KEYS clashes with the key file",
                    [
                        {
                            "field": "API_KEYS",
                            "message": f"'{entry.key.name}' has the same secret as '{twin}'",
                        }
                    ],
                )
            entries.append(entry)
        if not entries:
            raise KeyFileError(
                "No API keys are defined", [{"field": "keys", "message": "define at least one key"}]
            )
        return tuple(entries)

    def load(self) -> None:
        """Read the definitions (start-up). Raises :class:`KeyFileError`."""
        entries = self._read()
        self._warn_plain(entries)
        self._entries = entries

    def reload(self) -> int:
        """Re-read the file atomically; returns the number of keys. Raises :class:`KeyFileError` and keeps
        the current keys when the file is invalid."""
        entries = self._read()
        self._warn_plain(entries)
        self._entries = entries
        return len(entries)

    @staticmethod
    def _warn_plain(entries: Iterable[_Entry]) -> None:
        for entry in entries:
            if entry.plain:
                log.warning(
                    "key '%s' is stored in plain text: plain keys are for development only; use key_sha256",
                    entry.key.name,
                )

    def authenticate(self, token: str | None) -> ApiKey | None:
        """The key for a bearer token, or ``None``. Every definition is compared, in constant time."""
        if not token:
            return None
        presented = _digest(token)
        found: ApiKey | None = None
        for entry in self._entries:
            if hmac.compare_digest(presented, entry.digest):
                found = entry.key
        return found

    def definitions(self) -> list[ApiKey]:
        return [e.key for e in self._entries]

    def __len__(self) -> int:
        return len(self._entries)


def bearer_token(header: str | None) -> str | None:
    """The token of an ``Authorization: Bearer <token>`` header."""
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def key_summary(keys: Iterable[ApiKey]) -> list[Mapping[str, Any]]:
    return [k.describe() for k in keys]
