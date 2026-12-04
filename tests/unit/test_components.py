"""The stub model, source validation, the export spec, sessions and snippets."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from atliq.agents.models.base import Message, ModelSettings
from atliq.rag.protocols import Hit
from atliq.rag.stages.answer import NumberedCitationAnswerer

from atliq_rag.config import Settings
from atliq_rag.core.errors import ValidationFailed
from atliq_rag.export.builder import _document_paths, build_spec
from atliq_rag.ingest.parsers import content_type_for
from atliq_rag.ingest.sources import apply_rules, validate_defaults, validate_rules, validate_source_config
from atliq_rag.llm.client import LlmProvider
from atliq_rag.llm.stub import StubModel
from atliq_rag.ui.session import check_credentials, issue_cookie, read_cookie
from atliq_rag.ui.snippets import STAGES, snippet_for

# ------------------------------------------------------------------------------------------- the stub model


async def stub_answer(text: str, title: str = "Billing FAQ", page: int | None = 2) -> str:
    hit = Hit(chunk_id="chk_1", document_id="doc_1", text=text, score=1.0, document_title=title, page=page)
    messages, _ = NumberedCitationAnswerer().build_messages("How long?", [hit])
    response = await StubModel().request(messages, [], ModelSettings())
    assert response.text
    return response.text


async def test_the_stub_answers_from_the_first_excerpt_and_cites_it() -> None:
    answer = await stub_answer("Annual plans can be cancelled within 30 days. Monthly plans end at once.")
    assert answer == "According to the first excerpt: Annual plans can be cancelled within 30 days. [1]"
    assert (
        await stub_answer("Annual plans can be cancelled within 30 days. Monthly plans end at once.")
        == answer
    )  # deterministic


async def test_the_stub_joins_a_bare_heading_with_the_next_sentence() -> None:
    answer = await stub_answer("HB-3.1 Annual leave. Employees receive 24 days of paid leave per year.")
    assert answer.startswith(
        "According to the first excerpt: HB-3.1 Annual leave. Employees receive 24 days"
    ) and answer.endswith("[1]")


async def test_the_stub_uses_only_the_first_of_several_excerpts() -> None:
    hits = [
        Hit(
            chunk_id=f"c{i}",
            document_id="d",
            text=f"Sentence number {i} says something useful here.",
            score=1.0,
        )
        for i in (1, 2)
    ]
    messages, _ = NumberedCitationAnswerer().build_messages("q", hits)
    response = await StubModel().request(messages, [], ModelSettings())
    assert "number 1" in (response.text or "") and "number 2" not in (response.text or "")
    assert response.usage.input_tokens > 0 and response.usage.output_tokens > 0 and response.model == "stub"


async def test_the_stub_without_excerpts_says_it_cannot_find_the_answer() -> None:
    response = await StubModel().request([Message.user("no excerpts here")], [], ModelSettings())
    assert "cannot find" in (response.text or "")


def test_the_provider_resolves_models() -> None:
    stub = LlmProvider(Settings.from_env({}))
    assert (
        stub.model_for(None).name == "stub"
        and stub.model_for("default").name == "stub"
        and stub.model_for("other").name == "other"
    )
    live = LlmProvider(
        Settings.from_env(
            {
                "LLM_MODE": "live",
                "LLM_BASE_URL": "http://llm.test/v1",
                "LLM_API_KEY": "sk-secret",
                "LLM_MODEL": "m1",
            }
        )
    )
    assert live.resolve_name("default") == "m1" and live.resolve_name("x") == "x"
    model = live.model_for(None)
    assert model.name == "m1" and "sk-secret" not in repr(model)


def test_content_types_come_from_the_extension_first() -> None:
    assert content_type_for("A.PDF", "application/octet-stream") == "application/pdf"
    assert content_type_for("notes", "text/plain; charset=utf-8") == "text/plain"
    assert content_type_for("x.md", None) == "text/markdown" and content_type_for("x.htm") == "text/html"
    assert content_type_for("x.png", "image/png") is None and content_type_for("x.csv", "text/csv") is None


# ------------------------------------------------------------------------------------------- sources


def test_folder_paths_must_be_under_the_data_directory(tmp_path: Path) -> None:
    (tmp_path / "corpus").mkdir()
    ok = validate_source_config("folder", {"path": str(tmp_path / "corpus"), "exclude": ["a"]}, str(tmp_path))
    assert ok == {"path": str(tmp_path / "corpus"), "include": ["*"], "exclude": ["a"]}
    for bad in (str(tmp_path.parent), str(tmp_path / ".." / "x"), "/etc", ""):
        with pytest.raises(ValidationFailed):
            validate_source_config("folder", {"path": bad}, str(tmp_path))
    with pytest.raises(ValidationFailed):
        validate_source_config("folder", {"path": str(tmp_path), "depth": 1}, str(tmp_path))
    with pytest.raises(ValidationFailed):
        validate_source_config("ftp", {}, str(tmp_path))


def test_crawl_configuration_is_normalised_and_validated() -> None:
    config = validate_source_config("crawl", {"base_url": "http://site.test/"}, "/data")
    assert config == {
        "base_url": "http://site.test/",
        "max_pages": 200,
        "max_depth": 3,
        "same_origin": True,
        "include": [],
    }
    for bad in (
        {"base_url": "ftp://x"},
        {"base_url": "nothing"},
        {"base_url": "http://x", "max_pages": 0},
        {"base_url": "http://x", "max_depth": 11},
        {},
    ):
        with pytest.raises(ValidationFailed):
            validate_source_config("crawl", bad, "/data")


def test_metadata_rules_are_evaluated_against_the_item_path() -> None:
    rules = validate_rules(
        [
            {"path_regex": "^/policies/([^/]+)/", "set": {"doc_type": "$1"}},
            {"path_regex": r"\.(pdf|md)$", "set": {"format": "$1"}},
        ]
    )
    assert apply_rules(rules, "policies/hr/leave.pdf") == {"doc_type": "hr", "format": "pdf"}
    assert apply_rules(rules, "/policies/it/security.md") == {"doc_type": "it", "format": "md"}
    assert apply_rules(rules, "other/x.txt") == {} and apply_rules([], "x") == {}
    later_wins = validate_rules(
        [{"path_regex": "x", "set": {"a": "1"}}, {"path_regex": "x", "set": {"a": "2"}}]
    )
    assert apply_rules(later_wins, "x") == {"a": "2"}


@pytest.mark.parametrize(
    "rules",
    [
        [{"path_regex": "(", "set": {"a": "b"}}],
        [{"path_regex": "x"}],
        [{"set": {"a": "b"}}],
        [{"path_regex": "x", "set": {}}],
        [{"path_regex": "x", "set": {"a": 1}}],
        [{"path_regex": "x", "set": {"a": "b"}, "extra": 1}],
        ["x"],
    ],
)
def test_invalid_rules_are_rejected(rules: list[object]) -> None:
    with pytest.raises(ValidationFailed):
        validate_rules(rules)  # type: ignore[arg-type]


def test_defaults_are_strings_or_lists_of_strings() -> None:
    assert validate_defaults({"a": "b", "n": 3, "l": ["x", 2]}) == {"a": "b", "n": "3", "l": ["x", "2"]}
    with pytest.raises(ValidationFailed):
        validate_defaults({"a": {"b": 1}})


# ------------------------------------------------------------------------------------------- export


def row(**kw: object) -> SimpleNamespace:
    base = {
        "name": "handbook",
        "description": "d",
        "embedding_model": "hash",
        "chunk_max_tokens": 300,
        "chunk_overlap_tokens": 30,
        "settings": {"retrieval": {"mode": "vector", "top_k": 4}, "answer": {"instructions": "Be brief."}},
    }
    return SimpleNamespace(**{**base, **kw})


def source(name: str, kind: str = "folder", **kw: object) -> SimpleNamespace:
    cfg = (
        {"path": "/data/x", "include": ["*.md"], "exclude": ["a"]}
        if kind == "folder"
        else {"base_url": "http://s/", "max_pages": 5}
    )
    return SimpleNamespace(
        **{
            "id": f"src_{name}",
            "name": name,
            "type": kind,
            "config": cfg,
            "metadata_rules": [],
            "metadata_defaults": {},
            "delete_missing": False,
            **kw,
        }
    )


def test_the_spec_mirrors_the_collection() -> None:
    spec = build_spec(
        row(),
        [
            source(
                "policies",
                metadata_rules=[{"path_regex": "x", "set": {"a": "b"}}],
                metadata_defaults={"team": "hr"},
                delete_missing=True,
            )
        ],
        parser="light",
        include_documents=True,
        has_uploads=True,
    )  # type: ignore[arg-type]
    body = spec["spec"]
    assert (
        spec["apiVersion"] == "atliq.rag/v1"
        and spec["kind"] == "Pipeline"
        and spec["metadata"] == {"name": "handbook", "description": "d"}
    )
    assert body["chunker"] == {"type": "structure", "max_tokens": 300, "overlap": 30}
    assert body["embedder"] == {"type": "hash", "dimensions": 384} and body["index"] == {
        "type": "pgvector",
        "collection": "handbook",
    }
    assert body["retriever"] == {
        "type": "hybrid",
        "mode": "vector",
        "top_k": 4,
        "fusion": {"type": "rrf", "k": 60},
    }
    assert body["answer"] == {"model": "default", "instructions": "Be brief.", "citations": "numbered"}
    assert body["metadata_rules"] == [{"path_regex": "x", "set": {"a": "b"}}] and "parser" not in body
    assert body["sources"][0] == {
        "name": "policies",
        "metadata_defaults": {"team": "hr"},
        "delete_missing": True,
        "type": "folder",
        "config": {"path": "./data/policies", "include": ["*.md"], "exclude": ["a"]},
    }
    assert body["sources"][1]["name"] == "uploads"
    real = build_spec(
        row(embedding_model="BAAI/bge-small-en-v1.5"),
        [],
        parser="docling",
        include_documents=False,
        has_uploads=False,
    )  # type: ignore[arg-type]
    assert real["spec"]["embedder"] == {"type": "fastembed", "model": "BAAI/bge-small-en-v1.5"} and real[
        "spec"
    ]["parser"] == {"type": "docling"}
    assert real["spec"]["sources"] == [
        {
            "type": "folder",
            "name": "data",
            "config": {"path": "./data", "exclude": ["README.md"]},
            "metadata_defaults": {},
        }
    ]


def test_crawl_sources_are_always_exported_as_crawl_sources() -> None:
    crawl = source("site", "crawl")
    live = build_spec(row(), [crawl], parser="light", include_documents=False, has_uploads=False)["spec"][
        "sources"
    ]  # type: ignore[arg-type]
    assert [s["type"] for s in live] == ["crawl"] and live[0]["config"]["base_url"] == "http://s/"
    both = build_spec(row(), [crawl], parser="light", include_documents=True, has_uploads=False)["spec"][
        "sources"
    ]  # type: ignore[arg-type]
    assert [(s["name"], s["type"]) for s in both] == [("site", "crawl"), ("site-snapshot", "folder")]
    assert both[0]["config"]["base_url"] == "http://s/" and both[1]["config"]["path"] == "./data/site"


def test_credentials_in_a_crawl_url_are_not_exported() -> None:
    crawl = source("site", "crawl")
    crawl.config = {**crawl.config, "base_url": "http://user:pass@s:8080/docs/"}
    for include in (False, True):
        spec = build_spec(row(), [crawl], parser="light", include_documents=include, has_uploads=False)
        assert (
            "pass" not in str(spec)
            and spec["spec"]["sources"][0]["config"]["base_url"] == "http://s:8080/docs/"
        )  # type: ignore[index]


def test_document_paths_are_unique_and_safe() -> None:
    def doc(
        i: str, external_id: str | None, title: str, source_id: str | None, ctype: str = "text/markdown"
    ) -> SimpleNamespace:
        return SimpleNamespace(
            id=i, external_id=external_id, title=title, source_id=source_id, content_type=ctype
        )

    docs = [
        doc("doc_1", "../../etc/passwd", "x", None),
        doc("doc_2", "a/b.md", "B", "src_s"),
        doc("doc_3", None, "Annual Report", None, "application/pdf"),
        doc("doc_4", None, "Annual Report", None, "application/pdf"),
    ]
    paths = _document_paths(docs, {"src_s": source("s")})  # type: ignore[arg-type]
    assert (
        paths["doc_2"] == "s/a/b.md"
        and paths["doc_3"] == "uploads/Annual-Report.pdf"
        and paths["doc_4"] == "uploads/Annual-Report-2.pdf"
    )
    assert all(".." not in p for p in paths.values()) and len(set(paths.values())) == 4


# ------------------------------------------------------------------------------------------- sessions


def test_session_cookies_are_signed_and_expire() -> None:
    settings = Settings.from_env({"UI_USER": "ada", "UI_PASSWORD": "pw"})
    cookie = issue_cookie(settings, "ada", now=1_000_000)
    session = read_cookie(settings, cookie, now=1_000_100)
    assert session is not None and session.user == "ada" and len(session.csrf) == 32
    assert read_cookie(settings, cookie, now=1_000_000 + 13 * 3600) is None  # expired
    assert (
        read_cookie(settings, cookie[:-1] + ("0" if cookie[-1] != "0" else "1"), now=1_000_100) is None
    )  # tampered
    assert (
        read_cookie(Settings.from_env({"UI_USER": "ada", "UI_PASSWORD": "other"}), cookie, now=1_000_100)
        is None
    )  # another secret
    assert (
        read_cookie(settings, None) is None
        and read_cookie(settings, "nodot") is None
        and read_cookie(settings, "a.b") is None
    )
    assert (
        read_cookie(
            Settings.from_env({"UI_USER": "bob", "UI_PASSWORD": "pw", "SESSION_SECRET": "s"}),
            issue_cookie(
                Settings.from_env({"UI_USER": "bob", "UI_PASSWORD": "pw", "SESSION_SECRET": "s"}),
                "ada",
                now=1,
            ),
            now=2,
        )
        is None
    )
    assert (
        check_credentials(settings, "ada", "pw")
        and not check_credentials(settings, "ada", "PW")
        and not check_credentials(settings, "Ada", "pw")
    )


# ------------------------------------------------------------------------------------------- snippets


def test_snippets_describe_the_collection_in_sdk_code() -> None:
    r = SimpleNamespace(
        name="handbook",
        embedding_model="hash",
        chunk_max_tokens=300,
        chunk_overlap_tokens=30,
        settings={"retrieval": {"mode": "keyword", "top_k": 4}, "answer": {"instructions": "Be brief."}},
    )
    folder = source(
        "docs", metadata_rules=[{"path_regex": "x", "set": {"a": "b"}}], metadata_defaults={"team": "hr"}
    )
    crawl = source("site", "crawl")
    out = {s.key: snippet_for(s.key, r, [folder, crawl], "light", "stub") for s in STAGES}  # type: ignore[arg-type]
    assert (
        "FolderSource(\"/data/x\", include=['*.md']".replace("'", '"') in out["sources"]
        and 'CrawlSource("http://s/", max_pages=5)' in out["sources"]
    )
    assert (
        "StructureChunker(max_tokens=300, overlap=30)" in out["chunk"]
        and "HashEmbedder(dimensions=384)" in out["embed"]
    )
    assert (
        'collection="handbook"' in out["index"]
        and "HybridRetriever(top_k=4)" in out["retrieve"]
        and 'mode="keyword"' in out["retrieve"]
    )
    assert (
        "Be brief." in out["answer"]
        and "MetadataFromPath" in out["metadata"]
        and "'team'" not in out["metadata"]
        and '"team": "hr"' in out["metadata"]
    )
    for code in out.values():
        compile(code.replace("await ", ""), "<snippet>", "exec")  # every snippet is valid Python
    assert "DoclingParser" in snippet_for("parse", r, [], "docling", "stub")  # type: ignore[arg-type]
    assert "BAAI/bge-small-en-v1.5" in snippet_for(
        "embed",
        SimpleNamespace(**{**r.__dict__, "embedding_model": "BAAI/bge-small-en-v1.5"}),
        [],
        "light",
        "stub",
    )  # type: ignore[arg-type]
