"""Keys, the query log, the About page with the product documentation, and the command palette's data."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from markdown_it import MarkdownIt
from markdown_it.token import Token
from markupsafe import Markup

from atliq_rag import __version__
from atliq_rag.core.auth import UI_KEY, KeyFileError
from atliq_rag.core.errors import NotFound
from atliq_rag.core.pagination import decode_cursor, encode_cursor
from atliq_rag.db import repositories as repo
from atliq_rag.ui.common import Protected, State
from atliq_rag.ui.render import NAV, fragment, page, shell, toast_header

__all__ = ["router"]

router = APIRouter(prefix="/ui", include_in_schema=False, dependencies=[Protected])

DOC_ORDER = ("overview", "concepts", "api", "mcp", "access-control", "operations", "known-limitations")
DOC_TITLES = {
    "overview": "Overview",
    "concepts": "Concepts",
    "api": "REST API",
    "mcp": "MCP server",
    "access-control": "Access control",
    "operations": "Operations",
    "known-limitations": "Known limitations",
}


# ---------------------------------------------------------------------------------------------- keys


@router.get("/keys", response_class=HTMLResponse)
async def keys(request: Request, state: State) -> Response:
    return page(
        request,
        "keys.html",
        title="Keys",
        active="keys",
        keys=state.keys.definitions(),
    )


@router.post("/keys/reload", response_class=HTMLResponse)
async def reload_keys(request: Request, state: State) -> Response:
    try:
        count = state.keys.reload()
    except KeyFileError as exc:
        problems = [f"{d['field'] or 'file'}: {d['message']}" for d in exc.details]
        return fragment(
            request,
            "partials/key_table.html",
            status_code=200,
            headers=toast_header("The key file is invalid. The current keys stay in place.", "error"),
            keys=state.keys.definitions(),
            problems=problems or [exc.message],
        )
    return fragment(
        request,
        "partials/key_table.html",
        headers=toast_header(f"Reloaded {count} key{'s' if count != 1 else ''} from the key file."),
        keys=state.keys.definitions(),
        problems=[],
    )


# ---------------------------------------------------------------------------------------------- queries


async def _queries(
    state: Any, collection: str, kind: str, cursor: str | None, text: str = ""
) -> dict[str, Any]:
    before = decode_cursor(cursor)
    async with state.db.session() as session:
        collections = await repo.list_collections(session, UI_KEY, 200)
        rows = await repo.list_query_log(
            session,
            50,
            collection_id=collection or None,
            kind=kind or None,
            before_id=before if isinstance(before, int) else None,
            text_contains=text or None,
        )
    names = {c.id: c.name for c in collections}
    more = len(rows) > 50
    return {
        "rows": rows[:50],
        "names": names,
        "collections": collections[:200],
        "collection": collection,
        "kind": kind,
        "q": text,
        "next_cursor": encode_cursor(rows[49].id) if more else None,
    }


@router.get("/queries", response_class=HTMLResponse)
async def queries(
    request: Request,
    state: State,
    collection: str = "",
    kind: str = "",
    cursor: str | None = None,
    pipeline: str = "",
    q: str = "",
) -> Response:
    """The query log. ``pipeline`` (a name or an identifier) and ``q`` (a fragment of the query text) filter it from
    the address, so other products can link to the queries of one pipeline."""
    kind = kind if kind in ("query", "answer", "mcp") else ""
    if pipeline and not collection:
        async with state.db.session() as session:
            found = await repo.get_collection(session, pipeline)
        collection = found.id if found is not None else pipeline  # an unknown pipeline matches nothing
    context = await _queries(state, collection, kind, cursor, q.strip()[:200])
    if request.headers.get("hx-request") == "true" and request.headers.get("hx-boosted") != "true":
        return fragment(
            request, "partials/query_rows.html" if cursor else "partials/query_table.html", **context
        )
    return page(request, "queries.html", title="Queries", active="queries", **context)


# ---------------------------------------------------------------------------------------------- about


@dataclass
class Doc:
    slug: str
    title: str
    html: Markup
    headings: list[tuple[int, str, str]]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"


def render_markdown(source: str, base: str = "") -> tuple[Markup, list[tuple[int, str, str]]]:
    """Markdown to HTML (raw HTML in the source is not passed through), with ids on the headings and the list of
    headings for a table of contents."""
    md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
    tokens = md.parse(source)
    headings: list[tuple[int, str, str]] = []
    used: set[str] = set()
    for i, token in enumerate(tokens):
        if token.type == "heading_open":
            inline: Token = tokens[i + 1]
            slug = base = _slug(inline.content)
            n = 2
            while slug in used:
                slug, n = f"{base}-{n}", n + 1
            used.add(slug)
            token.attrSet("id", slug)
            level = int(token.tag[1])
            if 2 <= level <= 3:
                headings.append((level, inline.content, slug))
    for token in tokens:
        for child in token.children or []:  # links live in the children of an inline token
            if child.type != "link_open":
                continue
            href = str(child.attrGet("href") or "")
            page_link = re.fullmatch(r"(?:\./)?([a-z-]+)\.md(#.*)?", href)
            if page_link:
                child.attrSet("href", f"{base}/ui/about/{page_link.group(1)}{page_link.group(2) or ''}")
            elif href.startswith("http"):
                child.attrSet("rel", "noopener noreferrer")
                child.attrSet("target", "_blank")
    return Markup(md.renderer.render(tokens, md.options, {})), headings


def load_docs(directory: Path, base: str = "") -> dict[str, Doc]:
    docs: dict[str, Doc] = {}
    if not directory.is_dir():
        return docs
    found = {p.stem: p for p in directory.glob("*.md")}
    for slug in [*DOC_ORDER, *sorted(set(found) - set(DOC_ORDER))]:
        path = found.get(slug)
        if path is None:
            continue
        html, headings = render_markdown(path.read_text(encoding="utf-8"), base)
        docs[slug] = Doc(slug, DOC_TITLES.get(slug, slug.replace("-", " ").title()), html, headings)
    return docs


@router.get("/about", response_class=HTMLResponse)
@router.get("/about/{slug}", response_class=HTMLResponse)
async def about(request: Request, state: State, slug: str = "overview") -> Response:
    docs = load_docs(state.settings.docs_path, state.settings.base_path)
    if docs and slug not in docs:
        raise NotFound(f"No page '{slug}' in the documentation")
    current = docs.get(slug)
    return page(
        request,
        "about.html",
        title=current.title if current else "About",
        active="about",
        docs=list(docs.values()),
        current=current,
        info={
            "version": __version__,
            "embedding_model": state.settings.embedding_model_name,
            "parser": state.settings.effective_parser,
            "parser_fallback": state.settings.parser_fallback,
            "llm_mode": state.settings.llm_mode,
            "llm_model": state.settings.llm_model,
            "telemetry": "OTLP" if state.settings.otlp_endpoint else "off",
        },
    )


# ---------------------------------------------------------------------------------------------- palette


@router.get("/palette.json")
async def palette(state: State) -> Response:
    settings = state.settings
    async with state.db.session() as session:
        rows = await repo.list_collections(session, UI_KEY, 200)
    data: dict[str, Any] = {
        "pages": [{"title": title, "url": settings.url(url)} for _, title, url in NAV],
        "pipelines": [
            {
                "title": r.name,
                "url": settings.url(f"/ui/pipelines/{r.id}"),
                "hint": r.description or "Pipeline",
                "search": settings.url(f"/ui/search?pipeline={r.name}"),
            }
            for r in rows[:200]
        ],
        "docs": [{"title": DOC_TITLES.get(s, s), "url": settings.url(f"/ui/about/{s}")} for s in DOC_ORDER],
    }
    shell_data = shell(settings)
    if shell_data is not None:
        data["products"] = [
            {"title": "Atliq AI home", "hint": "Platform", "url": shell_data["home"]},
            *[{"title": p["label"], "hint": "Product", "url": p["url"]} for p in shell_data["products"]],
            {"title": "AgentBuilder tools", "hint": "AgentBuilder", "url": shell_data["builder_tools"]},
        ]
    return JSONResponse(data)
