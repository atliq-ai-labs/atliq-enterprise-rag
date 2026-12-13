"""Templates, filters and the page and fragment helpers of the explorer UI."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atliq.rag.util import STOPWORDS
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from atliq_rag import __version__
from atliq_rag.config import Settings
from atliq_rag.core.errors import plain_error

__all__ = ["NAV", "fragment", "highlight", "page", "shell", "templates", "toast_header"]

UI_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(UI_DIR / "templates"))

NAV = (
    ("pipelines", "Pipelines", "/ui/pipelines"),
    ("search", "Search lab", "/ui/search"),
    ("answer", "Answer lab", "/ui/answer"),
    ("keys", "Keys", "/ui/keys"),
    ("queries", "Queries", "/ui/queries"),
    ("about", "About", "/ui/about"),
)


def filesize(value: int | None) -> str:
    if value is None:
        return ""
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def number(value: int | float | None) -> str:
    return f"{int(value or 0):,}"


def ago(value: datetime | None) -> str:
    if value is None:
        return "never"
    seconds = int((datetime.now(UTC) - value).total_seconds())
    if seconds < 45:
        return "just now"
    for limit, unit, div in ((3600, "min", 60), (86400, "h", 3600), (86400 * 30, "d", 86400)):
        if seconds < limit:
            return f"{max(seconds // div, 1)} {unit} ago"
    return value.strftime("%Y-%m-%d")


def stamp(value: datetime | None) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S") + " UTC" if value else ""


def clock(value: datetime | None) -> str:
    return value.astimezone(UTC).strftime("%H:%M:%S") if value else ""


_QUESTION_WORDS = frozenset(
    [
        "what",
        "how",
        "who",
        "whom",
        "whose",
        "when",
        "where",
        "which",
        "why",
        "does",
        "did",
        "can",
        "could",
        "should",
        "would",
        "about",
        "into",
    ]
)


def highlight(text: str, terms: list[str]) -> Markup:
    """The text with each query term (whole words, stop words left out) wrapped in ``<mark>``; the text itself is
    escaped first."""
    escaped = str(escape(text))
    words = sorted(
        {t for t in terms if len(t) > 1 and t.lower() not in STOPWORDS | _QUESTION_WORDS},
        key=len,
        reverse=True,
    )
    if not words:
        return Markup(escaped)
    pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(str(escape(w))) for w in words) + r")(?!\w)", re.IGNORECASE
    )
    return Markup(pattern.sub(lambda m: f'<mark class="au-hit">{m.group(0)}</mark>', escaped))


def duration(milliseconds: int | None) -> str:
    if milliseconds is None:
        return ""
    return f"{milliseconds} ms" if milliseconds < 1000 else f"{milliseconds / 1000:.2f} s"


templates.env.filters.update(
    filesize=filesize,
    number=number,
    ago=ago,
    stamp=stamp,
    clock=clock,
    highlight=highlight,
    duration=duration,
    plain_error=plain_error,
)
templates.env.globals.update(nav=NAV, version=__version__)


def shell(settings: Settings) -> dict[str, Any] | None:
    """The product switcher's data, or ``None`` when the explorer runs on its own (``PLATFORM_URL`` unset)."""
    if not settings.platform_url:
        return None
    return {
        "home": settings.platform_url,
        "products": [
            {
                "key": "rag",
                "label": "Enterprise RAG",
                "url": settings.platform_link("/rag/ui/pipelines"),
                "current": True,
            },
            {
                "key": "builder",
                "label": "AgentBuilder",
                "url": settings.platform_link("/builder/"),
                "current": False,
            },
        ],
        "builder_tools": settings.platform_link("/builder/tools"),
    }


def _context(request: Request, extra: dict[str, Any]) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    session = getattr(request.state, "ui_session", None)
    return {
        "request": request,
        "settings": settings,
        "base": settings.base_path,
        "platform": shell(settings),
        "csrf": session.csrf if session else "",
        "signed_in": session is not None,
        "user": session.user if session else "",
        **extra,
    }


def page(request: Request, name: str, *, status_code: int = 200, **context: Any) -> HTMLResponse:
    """A full page (also what a boosted navigation receives: htmx swaps the body)."""
    response = templates.TemplateResponse(request, name, _context(request, context), status_code=status_code)
    response.headers["Vary"] = "HX-Request, HX-Boosted"
    response.headers["Cache-Control"] = "no-store"
    return response


def fragment(
    request: Request,
    name: str,
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    **context: Any,
) -> HTMLResponse:
    """A piece of a page for an htmx swap."""
    response = templates.TemplateResponse(request, name, _context(request, context), status_code=status_code)
    response.headers["Vary"] = "HX-Request, HX-Boosted"
    response.headers["Cache-Control"] = "no-store"
    for key, value in (headers or {}).items():
        response.headers[key] = value
    return response


def toast_header(
    message: str, kind: str = "info", undo: dict[str, Any] | None = None, **extra: Any
) -> dict[str, str]:
    """The ``HX-Trigger`` header that shows a toast (and, with ``undo``, an Undo link that sends a request)."""
    payload: dict[str, Any] = {"toast": {"message": message, "kind": kind, **extra}}
    if undo:
        payload["toast"]["undo"] = undo
    return {"HX-Trigger": json.dumps(payload)}
