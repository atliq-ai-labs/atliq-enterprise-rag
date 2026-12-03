"""The SDK code that is equivalent to each stage of a pipeline: the console teaches the library."""

from __future__ import annotations

import json
from typing import Any

from atliq_rag.core.collection_settings import merge_settings
from atliq_rag.db.models import CollectionRow, SourceRow

__all__ = ["STAGES", "Stage", "snippet_for"]


class Stage:
    def __init__(self, key: str, label: str, editable: bool = False) -> None:
        self.key = key
        self.label = label
        self.editable = editable


STAGES = (
    Stage("sources", "Sources"),
    Stage("parse", "Parse"),
    Stage("chunk", "Chunk"),
    Stage("metadata", "Metadata"),
    Stage("embed", "Embed"),
    Stage("index", "Index"),
    Stage("retrieve", "Retrieve", editable=True),
    Stage("answer", "Answer", editable=True),
)


def _py(value: Any) -> str:
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("true", "True")
        .replace("false", "False")
        .replace("null", "None")
    )


def _source(source: SourceRow) -> str:
    cfg = source.config
    if source.type == "folder":
        parts = [_py(cfg.get("path", "./data"))]
        if cfg.get("include") and cfg["include"] != ["*"]:
            parts.append(f"include={_py(cfg['include'])}")
        if cfg.get("exclude"):
            parts.append(f"exclude={_py(cfg['exclude'])}")
        return f"FolderSource({', '.join(parts)})"
    parts = [_py(cfg.get("base_url", ""))]
    for key, default in (("max_pages", 200), ("max_depth", 3), ("same_origin", True)):
        if cfg.get(key, default) != default:
            parts.append(f"{key}={_py(cfg[key])}")
    if cfg.get("include"):
        parts.append(f"include={_py(cfg['include'])}")
    return f"CrawlSource({', '.join(parts)})"


def snippet_for(stage: str, row: CollectionRow, sources: list[SourceRow], parser: str, llm_mode: str) -> str:
    """Python (the Atliq SDK) that builds this stage the way the collection is configured."""
    settings = merge_settings(row.settings, None)
    retrieval, answer = settings["retrieval"], settings["answer"]
    if stage == "sources":
        if not sources:
            return (
                "from atliq.rag import FolderSource\n\n"
                "# No source is defined yet: documents arrive by upload. A folder under /data is a source:\n"
                'source = FolderSource("/data/corpus", include=["*.pdf", "*.md"])\n'
                'await pipeline.ingest(source, source_name="corpus")'
            )
        lines = ["from atliq.rag import CrawlSource, FolderSource", ""]
        for source in sources:
            lines.append(f"{source.name.replace('-', '_')} = {_source(source)}")
        lines.append("")
        lines.append("await pipeline.ingest_sources()   # sources with their metadata rules and defaults")
        return "\n".join(lines)
    if stage == "parse":
        if parser == "docling":
            return "from atliq.rag import DoclingParser\n\nparser = DoclingParser()   # layout- and table-aware (extra: docling)"
        return "from atliq.rag import LightParser\n\nparser = LightParser()   # PDF, DOCX, XLSX, HTML, Markdown, text; no OCR"
    if stage == "chunk":
        return (
            "from atliq.rag import StructureChunker\n\n"
            f"chunker = StructureChunker(max_tokens={row.chunk_max_tokens}, overlap={row.chunk_overlap_tokens})"
        )
    if stage == "metadata":
        rules = [r for s in sources for r in s.metadata_rules]
        defaults: dict[str, Any] = {}
        for s in sources:
            defaults.update(s.metadata_defaults)
        lines = ["from atliq.rag import MetadataFromPath, StaticMetadata", ""]
        lines.append(
            f"enrichers = [MetadataFromPath({_py(rules)})]"
            if rules
            else "enrichers = []   # no metadata rules"
        )
        if defaults:
            lines.append(f"enrichers.append(StaticMetadata({_py(defaults)}))")
        return "\n".join(lines)
    if stage == "embed":
        if row.embedding_model == "hash":
            return "from atliq.rag import HashEmbedder\n\nembedder = HashEmbedder(dimensions=384)   # offline stand-in for tests"
        return f'from atliq.rag import FastEmbedEmbedder\n\nembedder = FastEmbedEmbedder("{row.embedding_model}")'
    if stage == "index":
        return (
            "from atliq.rag import PgVectorIndex\n\n"
            f'index = PgVectorIndex(dsn=os.environ["DATABASE_URL"], collection="{row.name}")'
        )
    if stage == "retrieve":
        return (
            "from atliq.rag import HybridRetriever\n\n"
            f"retriever = HybridRetriever(top_k={retrieval['top_k']})\n"
            f'result = await pipeline.query("refund window", mode="{retrieval["mode"]}", filters={{"doc_type": "policy"}})'
        )
    if stage == "answer":
        instructions = answer["instructions"]
        model = (
            "OpenAICompatible(base_url=..., api_key=..., model=...)" if llm_mode == "live" else "MockModel()"
        )
        return (
            "from atliq.rag import NumberedCitationAnswerer\n\n"
            f"answerer = NumberedCitationAnswerer({model}, instructions={_py(instructions)})\n"
            'answer = await pipeline.answer("How long is the refund window?")'
        )
    return ""
