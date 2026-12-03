"""Settings and the key file."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import pytest

from atliq_rag.config import Settings, SettingsError
from atliq_rag.core.auth import KeyFileError, KeyStore, parse_key_file, parse_legacy_keys


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# ------------------------------------------------------------------------------------------- settings


def test_defaults_follow_the_documented_values() -> None:
    s = Settings.from_env({})
    assert s.embedding_model == "BAAI/bge-small-en-v1.5" and s.parser == "light" and s.llm_mode == "stub"
    assert (s.max_upload_mb, s.export_max_document_mb, s.ingest_concurrency, s.log_level) == (
        25,
        100,
        1,
        "info",
    )
    assert (s.ui_user, s.ui_password, s.otel_capture_content) == ("admin", "admin", False)
    assert not s.uses_hash_embeddings and s.embedding_model_name == "BAAI/bge-small-en-v1.5"


def test_hash_is_an_offline_embedding_model() -> None:
    s = Settings.from_env({"EMBEDDING_MODEL": " HASH "})
    assert s.uses_hash_embeddings and s.embedding_model_name == "hash"


def test_database_urls_are_normalised() -> None:
    for url in ("postgresql://u:p@h:1/d", "postgres://u:p@h:1/d", "postgresql+psycopg://u:p@h:1/d"):
        s = Settings.from_env({"DATABASE_URL": url})
        assert s.sqlalchemy_url == "postgresql+psycopg://u:p@h:1/d" and s.dsn == "postgresql://u:p@h:1/d"


@pytest.mark.parametrize(
    "env",
    [
        {"PARSER": "ocr"},
        {"LLM_MODE": "maybe"},
        {"LLM_MODE": "live"},
        {"MAX_UPLOAD_MB": "0"},
        {"INGEST_CONCURRENCY": "x"},
        {"LOG_LEVEL": "loud"},
        {"OTEL_CAPTURE_CONTENT": "perhaps"},
    ],
)
def test_invalid_values_stop_start_up(env: dict[str, str]) -> None:
    with pytest.raises(SettingsError):
        Settings.from_env(env)


def test_secrets_stay_out_of_repr_and_the_session_key_depends_on_the_account() -> None:
    s = Settings.from_env({"LLM_API_KEY": "sk-secret", "SESSION_SECRET": "abc", "UI_PASSWORD": "pw"})
    assert "sk-secret" not in repr(s) and "abc" not in repr(s)
    assert (
        Settings.from_env({"UI_PASSWORD": "a"}).session_key
        != Settings.from_env({"UI_PASSWORD": "b"}).session_key
    )
    assert (
        Settings.from_env({"SESSION_SECRET": "x"}).session_key
        == Settings.from_env({"SESSION_SECRET": "x", "UI_PASSWORD": "other"}).session_key
    )


# ------------------------------------------------------------------------------------------- key file


GOOD = f"""
keys:
  - name: admin-bot
    key_sha256: "{sha("k1")}"
    role: admin
    pipelines: ["*"]
  - name: ingest
    key: plain-key
    role: editor
    pipelines: ["policies"]
"""


def test_a_valid_file_parses_to_keys_without_secrets() -> None:
    entries = parse_key_file(GOOD)
    assert [(e.key.name, e.key.role, e.key.pipelines, e.plain) for e in entries] == [
        ("admin-bot", "admin", ("*",), False),
        ("ingest", "editor", ("policies",), True),
    ]
    assert all("plain-key" not in repr(e.key) for e in entries)


@pytest.mark.parametrize(
    ("text", "field"),
    [
        ("keys:\n  - {name: a, role: admin, pipelines: ['*']}", "keys[0]"),  # neither key nor key_sha256
        (
            f"keys:\n  - {{name: a, key: x, key_sha256: '{sha('x')}', role: admin, pipelines: ['*']}}",
            "keys[0]",
        ),  # both
        ("keys:\n  - {name: a, key: x, role: boss, pipelines: ['*']}", "keys[0].role"),
        ("keys:\n  - {name: a, key: x, role: admin, pipelines: []}", "keys[0].pipelines"),
        ("keys:\n  - {name: a, key: x, role: admin}", "keys[0].pipelines"),
        ("keys:\n  - {name: a, key_sha256: nothex, role: admin, pipelines: ['*']}", "keys[0].key_sha256"),
        (
            "keys:\n  - {name: a, key: x, role: admin, pipelines: ['*']}\n  - {name: a, key: y, role: admin, pipelines: ['*']}",
            "keys[1].name",
        ),
        ("keys:\n  - {key: x, role: admin, pipelines: ['*']}", "keys[0].name"),
        ("keys: nope", "keys"),
        ("- just a list", "keys"),
    ],
)
def test_invalid_files_name_the_problem(text: str, field: str) -> None:
    with pytest.raises(KeyFileError) as raised:
        parse_key_file(text)
    assert field in [d["field"] for d in raised.value.details], raised.value.details


def test_every_problem_is_reported_at_once() -> None:
    with pytest.raises(KeyFileError) as raised:
        parse_key_file("keys:\n  - {name: a, key: x, role: boss, pipelines: []}")
    assert len(raised.value.details) == 2


def test_legacy_keys_are_admin_keys_with_every_grant() -> None:
    entries = parse_legacy_keys("one:abc, two:def ,")
    assert [(e.key.name, e.key.role, e.key.pipelines) for e in entries] == [
        ("one", "admin", ("*",)),
        ("two", "admin", ("*",)),
    ]
    with pytest.raises(KeyFileError):
        parse_legacy_keys("nocolon")


def test_authenticate_hashed_plain_and_wrong_keys(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "keys.yaml"
    path.write_text(GOOD, encoding="utf-8")
    store = KeyStore(path)
    with caplog.at_level(logging.WARNING, logger="atliq_rag.auth"):
        store.load()
    assert any("plain" in r.getMessage() and "ingest" in r.getMessage() for r in caplog.records)
    assert "plain-key" not in caplog.text
    assert store.authenticate("k1").name == "admin-bot"  # type: ignore[union-attr]
    assert store.authenticate("plain-key").pipelines == ("policies",)  # type: ignore[union-attr]
    assert (
        store.authenticate("K1") is None
        and store.authenticate("") is None
        and store.authenticate(None) is None
    )
    assert store.authenticate(sha("k1")) is None  # the digest is not the key


def test_reload_is_atomic(tmp_path: Path) -> None:
    path = tmp_path / "keys.yaml"
    path.write_text(GOOD, encoding="utf-8")
    store = KeyStore(path)
    store.load()
    path.write_text("keys:\n  - {name: z, role: nope, pipelines: []}", encoding="utf-8")
    with pytest.raises(KeyFileError):
        store.reload()
    assert [k.name for k in store.definitions()] == ["admin-bot", "ingest"]
    path.write_text(GOOD + "  - {name: more, key: m, role: viewer, pipelines: ['*']}\n", encoding="utf-8")
    assert store.reload() == 3 and store.authenticate("m").role == "viewer"  # type: ignore[union-attr]


def test_start_up_refuses_missing_or_empty_definitions(tmp_path: Path) -> None:
    with pytest.raises(KeyFileError):
        KeyStore(tmp_path / "missing.yaml").load()
    empty = tmp_path / "empty.yaml"
    empty.write_text("keys: []", encoding="utf-8")
    with pytest.raises(KeyFileError):
        KeyStore(empty).load()
    KeyStore(tmp_path / "missing.yaml", legacy="dev:key").load()  # API_KEYS alone is enough
    path = tmp_path / "keys.yaml"
    path.write_text(GOOD, encoding="utf-8")
    with pytest.raises(KeyFileError):
        KeyStore(path, legacy="admin-bot:again").load()


def test_roles_and_grants() -> None:
    from atliq_rag.core.auth import ApiKey
    from atliq_rag.core.errors import Forbidden

    viewer = ApiKey("v", "viewer", ("docs",))
    admin = ApiKey("a", "admin", ("docs",))
    root = ApiKey("r", "admin", ("*",))
    assert viewer.grants("docs") and not viewer.grants("other") and root.grants("anything")
    assert viewer.allows("viewer") and not viewer.allows("editor") and admin.allows("editor")
    with pytest.raises(Forbidden) as no_role:
        viewer.require("editor", action="upload documents")
    assert no_role.value.details == {"required_role": "editor"}
    with pytest.raises(Forbidden) as no_grant:
        admin.require("admin", all_pipelines=True, action="create a pipeline")
    assert no_grant.value.details["required_grant"] == "*"
    root.require("admin", all_pipelines=True)
