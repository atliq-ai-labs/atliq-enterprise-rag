"""The explorer inside the platform: one origin behind a path-stripping gateway, the shared sign-in cookie, CSRF
protection, the product switcher and the links to AgentBuilder.

The gateway is stood in for by a small ASGI wrapper that does what the real one does: it removes the ``/rag`` prefix,
sets ``X-Forwarded-Prefix`` and drops anything the client sent as ``X-Forwarded-*``. The same flow was also run through
an nginx container (see ``docs/operations.md``)."""

from __future__ import annotations

import dataclasses
import html
import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from atliq.agents import Principal, PrincipalSigner
from starlette.types import ASGIApp, Receive, Scope, Send

from atliq_rag.config import Settings
from tests.conftest import ADMIN_KEY, VIEWER_KEY, Api

pytestmark = pytest.mark.integration

SESSION_KEY = b"s" * 40
PREFIX = "/rag"
HX = {"HX-Request": "true"}
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "test-client", "version": "1.0"},
}


def make_token(
    user: str = "ada",
    *,
    key: bytes = SESSION_KEY,
    issuer: str = "atliq-platform",
    now: float | None = None,
    ttl_s: int = 43200,
) -> str:
    signer = PrincipalSigner(key, ttl_s=ttl_s, issuer=issuer, now=(lambda: now) if now is not None else None)
    return signer.sign(Principal(id=user, roles=["ops"]), run_id="platform", agent="platform")


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return dataclasses.replace(
        settings,
        base_path=PREFIX,
        platform_url="/",
        platform_login_url="/login",
        platform_session_key=SESSION_KEY,
    )


class Gateway:
    """What the platform's gateway does to a request for ``/rag/...`` before the service sees it."""

    def __init__(self, app: ASGIApp, prefix: str = PREFIX) -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope["path"]
        if path != self.prefix and not path.startswith(self.prefix + "/"):
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b"gateway: no route"})
            return
        stripped = path[len(self.prefix) :] or "/"
        headers = [
            (k, v)
            for k, v in scope["headers"]
            if not k.startswith(b"x-forwarded-") and not k.startswith(b"x-atliq-")
        ]
        host = dict(scope["headers"]).get(b"host", b"platform.test")
        headers += [
            (b"x-forwarded-prefix", self.prefix.encode()),
            (b"x-forwarded-proto", b"http"),
            (b"x-forwarded-host", host),
        ]
        await self.app(
            {**scope, "path": stripped, "raw_path": stripped.encode(), "headers": headers}, receive, send
        )


class Browser:
    """A browser talking to the gateway on one origin, with the platform cookie when it has one."""

    def __init__(self, api: Api, token: str | None) -> None:
        transport = httpx.ASGITransport(app=Gateway(api.app))
        self.http = httpx.AsyncClient(transport=transport, base_url="http://platform.test", timeout=30)
        self.token = token
        self.csrf = ""

    @property
    def cookie(self) -> dict[str, str]:
        return {"Cookie": f"atliq_session={self.token}"} if self.token else {}

    async def get(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.get(path, headers={**self.cookie, **kw.pop("headers", {})}, **kw)

    async def send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        return await self.http.request(method, path, headers={**self.cookie, **kw.pop("headers", {})}, **kw)

    async def open_explorer(self) -> None:
        page = await self.get(f"{PREFIX}/ui/pipelines")
        assert page.status_code == 200, page.text[:300]
        self.csrf = re.search(r'data-csrf="([0-9a-f]+)"', page.text).group(1)  # type: ignore[union-attr]

    def ui(self, **extra: str) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf, **HX, **extra}


@pytest.fixture
async def browser(api: Api) -> AsyncIterator[Browser]:
    b = Browser(api, make_token())
    try:
        yield b
    finally:
        await b.http.aclose()


async def seed(api: Api) -> None:
    await api.create_collection("docs", description="Warranty documents")
    await api.ingest("docs", "warranty.md", metadata={"allowed_roles": ["public"]})


# ------------------------------------------------------------------------------- signing in through the platform


async def test_an_anonymous_browser_is_sent_to_the_platform_sign_in(api: Api) -> None:
    anonymous = Browser(api, None)
    try:
        page = await anonymous.get(f"{PREFIX}/ui/pipelines")
        assert page.status_code == 303
        assert page.headers["location"] == "/login?next=/rag/ui/pipelines"
        deep = await anonymous.get(f"{PREFIX}/ui/pipelines/docs")
        assert deep.headers["location"] == "/login?next=/rag/ui/pipelines/docs"
        login = await anonymous.get(f"{PREFIX}/ui/login")
        assert login.status_code == 303 and login.headers["location"].startswith("/login?next=/rag/ui/")
        # an htmx request is told to navigate, not handed a page
        swap = await anonymous.get(f"{PREFIX}/ui/pipelines", headers=HX)
        assert swap.status_code == 401 and swap.headers["hx-redirect"] == "/login"
        root = await anonymous.get(f"{PREFIX}/")
        assert root.status_code == 303 and root.headers["location"] == "/rag/ui"
    finally:
        await anonymous.http.aclose()


async def test_the_platform_session_opens_the_explorer_as_the_explorer_account(
    api: Api, browser: Browser
) -> None:
    await seed(api)
    page = await browser.get(f"{PREFIX}/ui/pipelines")
    assert page.status_code == 200 and "docs" in page.text and "Signed in as ada" in page.text
    assert page.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(lambda: make_token(key=b"x" * 40), id="wrong-key"),
        pytest.param(lambda: make_token(issuer="atliq"), id="wrong-issuer"),
        pytest.param(lambda: make_token(now=time.time() - 13 * 3600), id="expired"),
        pytest.param(lambda: make_token()[:-3] + "AAA", id="forged-signature"),
        pytest.param(lambda: "not-a-token", id="garbage"),
    ],
)
async def test_a_cookie_that_does_not_verify_is_not_a_session(api: Api, bad: Any) -> None:
    stranger = Browser(api, bad())
    try:
        page = await stranger.get(f"{PREFIX}/ui/pipelines")
        assert page.status_code == 303 and page.headers["location"].startswith("/login")
        listed = await stranger.get(f"{PREFIX}/v1/collections")
        assert listed.status_code == 401 and listed.json()["error"]["code"] == "INVALID_API_KEY"
        mcp = await stranger.send(
            "POST",
            f"{PREFIX}/mcp",
            headers={"X-Requested-By": "test"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert mcp.status_code == 401
    finally:
        await stranger.http.aclose()


async def test_the_explorers_own_sign_in_is_off_behind_the_platform(api: Api) -> None:
    stranger = Browser(api, None)
    try:
        for _ in range(12):  # no credential check, so nothing to guess and no throttle to get around
            response = await stranger.send(
                "POST", f"{PREFIX}/ui/login", data={"username": "admin", "password": "secret-password"}
            )
            assert response.status_code == 303 and response.headers["location"].startswith("/login?next=")
            assert "set-cookie" not in response.headers
    finally:
        await stranger.http.aclose()


async def test_an_own_session_cookie_is_not_honoured_behind_the_platform(
    api: Api, settings: Settings
) -> None:
    from atliq_rag.ui.session import COOKIE, issue_cookie

    old = issue_cookie(settings, settings.ui_user)
    stranger = Browser(api, None)
    try:
        page = await stranger.get(f"{PREFIX}/ui/pipelines", headers={"Cookie": f"{COOKIE}={old}"})
        assert page.status_code == 303 and page.headers["location"].startswith("/login")
    finally:
        await stranger.http.aclose()


async def test_the_sign_in_redirect_keeps_the_query_string_encoded(api: Api) -> None:
    anonymous = Browser(api, None)
    try:
        page = await anonymous.get(f"{PREFIX}/ui/queries?pipeline=handbook&q=a%26b")
        assert page.status_code == 303
        assert page.headers["location"] == "/login?next=/rag/ui/queries%3Fpipeline%3Dhandbook%26q%3Da%2526b"
    finally:
        await anonymous.http.aclose()


async def test_signing_out_ends_the_shared_session_too(api: Api, browser: Browser) -> None:
    await browser.open_explorer()
    response = await browser.send("POST", f"{PREFIX}/ui/logout", headers=browser.ui())
    assert response.status_code == 204 and response.headers["hx-redirect"] == "/login"
    cookies = " ".join(response.headers.get_list("set-cookie"))
    assert "atliq_session=" in cookies and "Path=/" in cookies and "atliq_rag_session=" in cookies


# ------------------------------------------------------------------------------- the explorer behind /rag

FOLLOWABLE = re.compile(r'(?:href|hx-get|data-refresh|data-live-url)="(/[^"]*)"')
ATTRIBUTE = re.compile(
    r"\b(?:href|src|action|hx-get|hx-post|hx-put|hx-patch|hx-delete|hx-push-url|data-url|data-refresh|"
    r'data-live-url|data-export-base)="(/[^"]*)"'
)
OTHER_PRODUCTS = ("/builder/", "/login")


def absolute_urls(text: str) -> list[str]:
    return [html.unescape(u) for u in ATTRIBUTE.findall(text)]


def stays_in_the_gateway(url: str) -> bool:
    return url.startswith("/rag/") or url == "/" or url.startswith(OTHER_PRODUCTS)


async def test_every_absolute_url_of_every_page_carries_the_prefix(api: Api, browser: Browser) -> None:
    await seed(api)
    await browser.open_explorer()
    pipeline = (await api.get("/v1/collections/docs")).json()["id"]
    documents = (await api.get("/v1/collections/docs/documents")).json()["data"]
    paths = [
        f"{PREFIX}/ui/pipelines",
        f"{PREFIX}/ui/pipelines/{pipeline}",
        f"{PREFIX}/ui/pipelines/{pipeline}?tab=sources",
        f"{PREFIX}/ui/pipelines/{pipeline}?tab=jobs",
        f"{PREFIX}/ui/pipelines/{pipeline}/tab/documents",
        f"{PREFIX}/ui/pipelines/{pipeline}/tab/sources",
        f"{PREFIX}/ui/pipelines/{pipeline}/tab/jobs",
        f"{PREFIX}/ui/pipelines/{pipeline}/export",
        f"{PREFIX}/ui/pipelines/{pipeline}/documents/{documents[0]['id']}",
        *[
            f"{PREFIX}/ui/pipelines/{pipeline}/stage/{s}"
            for s in ("parse", "chunk", "embed", "index", "retrieve")
        ],
        f"{PREFIX}/ui/search?pipeline=docs",
        f"{PREFIX}/ui/answer",
        f"{PREFIX}/ui/keys",
        f"{PREFIX}/ui/queries",
        f"{PREFIX}/ui/about",
        f"{PREFIX}/ui/about/api",
        f"{PREFIX}/ui/about/known-limitations",
    ]
    seen: set[str] = set()
    followable: set[str] = set()
    for path in paths:
        response = await browser.get(path, headers=HX if "/tab/" in path or "/stage/" in path else {})
        assert response.status_code == 200, (path, response.status_code, response.text[:200])
        for url in absolute_urls(response.text):
            assert stays_in_the_gateway(url), (path, url)
            seen.add(url)
        followable.update(html.unescape(u) for u in FOLLOWABLE.findall(response.text))
    assert len(seen) > 40
    # the links a person can follow all resolve
    for url in sorted(u for u in followable if u.startswith("/rag/")):
        path = url.split("#")[0]
        if "/export.zip" in path:
            continue
        got = await browser.get(path, headers=HX if "/ui/pipelines/" in path else {})
        assert got.status_code < 400, (url, got.status_code)


async def test_static_assets_the_palette_and_the_scripts_follow_the_prefix(
    api: Api, browser: Browser
) -> None:
    await seed(api)
    await browser.open_explorer()
    css = await browser.get(f"{PREFIX}/ui/static/app.css")
    assert css.status_code == 200
    script = await browser.get(f"{PREFIX}/ui/static/app.js")
    assert script.status_code == 200 and 'getAttribute("data-base")' in script.text
    assert "/rag/ui/static/atliq-ui/atliq-ui.css" in (await browser.get(f"{PREFIX}/ui/pipelines")).text
    palette = (await browser.get(f"{PREFIX}/ui/palette.json")).json()
    urls = [i["url"] for k in ("pages", "pipelines", "docs") for i in palette[k]]
    assert urls and all(u.startswith("/rag/ui/") for u in urls)
    assert all(i["search"].startswith("/rag/ui/search") for i in palette["pipelines"])
    products = {i["title"]: i["url"] for i in palette["products"]}
    assert products["Atliq AI home"] == "/"
    assert products["Enterprise RAG"] == "/rag/ui/pipelines" and products["AgentBuilder"] == "/builder/"
    assert products["AgentBuilder tools"] == "/builder/tools"


async def test_documentation_pages_link_to_each_other_under_the_prefix(browser: Browser) -> None:
    page = await browser.get(f"{PREFIX}/ui/about/overview")
    links = [u for u in absolute_urls(page.text) if "/ui/about/" in u]
    assert links and all(u.startswith("/rag/ui/about/") for u in links)


async def test_actions_answer_with_prefixed_locations(api: Api, browser: Browser) -> None:
    await browser.open_explorer()
    created = await browser.send(
        "POST",
        f"{PREFIX}/ui/pipelines",
        headers=browser.ui(),
        data={"name": "handbook", "chunk_max_tokens": "300", "chunk_overlap_tokens": "30", "top_k": "8"},
    )
    assert created.status_code == 204, created.text
    location = json.loads(created.headers["hx-location"])
    assert location["path"].startswith("/rag/ui/pipelines/")
    ingest = await browser.send("POST", f"{PREFIX}/ui/pipelines/handbook/ingest", headers=browser.ui())
    assert ingest.status_code == 200
    assert ingest.headers["hx-push-url"] == f"/rag/ui/pipelines/{location['path'].rsplit('/', 1)[1]}?tab=jobs"
    deleted = await browser.send(
        "DELETE", f"{PREFIX}/ui/pipelines/handbook", headers=browser.ui(), data={"confirm": "handbook"}
    )
    assert (
        deleted.status_code == 204
        and json.loads(deleted.headers["hx-location"])["path"] == "/rag/ui/pipelines"
    )


async def test_the_setting_undo_url_carries_the_prefix(api: Api, browser: Browser) -> None:
    await seed(api)
    pipeline_id = (await api.get("/v1/collections/docs")).json()["id"]
    await browser.open_explorer()
    patched = await browser.send(
        "PATCH",
        f"{PREFIX}/ui/pipelines/docs/settings/retrieve",
        headers=browser.ui(),
        data={"mode": "keyword", "top_k": "5"},
    )
    assert patched.status_code == 200, patched.text[:300]
    toast = json.loads(patched.headers["hx-trigger"])["toast"]
    assert toast["undo"]["url"] == f"/rag/ui/pipelines/{pipeline_id}/settings/retrieve"


async def test_the_api_reference_follows_the_prefix(browser: Browser) -> None:
    spec = (await browser.get(f"{PREFIX}/openapi.json")).json()
    assert spec["servers"] == [{"url": "/rag"}]
    docs = await browser.get(f"{PREFIX}/docs")
    assert docs.status_code == 200 and "/rag/openapi.json" in docs.text


async def test_the_standard_redirect_keeps_the_prefix(browser: Browser) -> None:
    redirected = await browser.get(f"{PREFIX}/ui/pipelines/")
    assert redirected.status_code in (307, 308) and redirected.headers["location"].endswith(
        "/rag/ui/pipelines"
    )


# ------------------------------------------------------------------------------- the shell


async def test_every_page_has_the_product_switcher(api: Api, browser: Browser) -> None:
    await seed(api)
    for path in ("/ui/pipelines", "/ui/search", "/ui/answer", "/ui/keys", "/ui/queries", "/ui/about"):
        text = (await browser.get(f"{PREFIX}{path}")).text
        assert 'class="au-topbar__brand" href="/" hx-boost="false"' in text, path
        assert 'aria-label="Switch product, now in Enterprise RAG"' in text
        # one honest list of links (no menu roles that promise arrow keys): Home, then the products, current marked
        assert 'role="menu' not in text.split("rag-switcher")[1].split("</details>")[0], path
        assert re.search(
            r'<nav class="au-menu au-menu--toggle rag-switcher__menu" aria-label="Products">', text
        )
        assert re.search(r'href="/" hx-boost="false"><span class="au-menu__label">Home</span>', text), path
        assert re.search(r'href="/rag/ui/pipelines" hx-boost="false" aria-current="page"', text), path
        assert re.search(r'href="/builder/" hx-boost="false"><span', text), path
        assert "AgentBuilder" in text


async def test_the_pipeline_page_offers_to_use_it_in_an_agent(api: Api, browser: Browser) -> None:
    await seed(api)
    text = (await browser.get(f"{PREFIX}/ui/pipelines/docs")).text
    assert 'href="/builder/tools?new=knowledge&amp;collection=docs"' in text and "Use in an agent" in text


# ------------------------------------------------------------------------------- the query log filters


async def test_the_query_log_filters_by_pipeline_and_text_from_the_address(
    api: Api, browser: Browser
) -> None:
    await seed(api)
    await api.create_collection("other")
    await api.ingest("other", "remote-work.md")
    for pipeline, text in (
        ("docs", "warranty period for repairs"),
        ("docs", "how long is the guarantee"),
        ("other", "warranty of the office chair"),
    ):
        assert (await api.query(pipeline, text)).status_code == 200

    both = (await browser.get(f"{PREFIX}/ui/queries")).text
    assert "warranty period for repairs" in both and "warranty of the office chair" in both

    docs = (await browser.get(f"{PREFIX}/ui/queries?pipeline=docs")).text
    assert "warranty period for repairs" in docs and "how long is the guarantee" in docs
    assert "office chair" not in docs
    assert re.search(r'<option value="[^"]+" selected>docs</option>', docs)

    narrowed = (await browser.get(f"{PREFIX}/ui/queries?pipeline=docs&q=GUARANTEE")).text
    assert "how long is the guarantee" in narrowed and "warranty period" not in narrowed
    assert 'value="GUARANTEE"' in narrowed

    by_text = (await browser.get(f"{PREFIX}/ui/queries?q=warranty")).text
    assert by_text.count("warranty") >= 2 and "guarantee" not in by_text

    unknown = (await browser.get(f"{PREFIX}/ui/queries?pipeline=missing")).text
    assert "No queries logged for these filters" in unknown
    wildcard = (await browser.get(f"{PREFIX}/ui/queries?q=%25")).text
    assert "No queries logged for these filters" in wildcard  # a percent sign is text, not a pattern

    fragment = await browser.get(f"{PREFIX}/ui/queries?pipeline=docs&q=guarantee", headers=HX)
    assert (
        fragment.status_code == 200
        and "<html" not in fragment.text
        and "how long is the guarantee" in fragment.text
    )


# ------------------------------------------------------------------------------- the API with the cookie


async def test_the_cookie_acts_as_an_admin_key_for_the_api(api: Api, browser: Browser) -> None:
    await seed(api)
    listed = await browser.get(f"{PREFIX}/v1/collections")
    assert listed.status_code == 200 and [c["name"] for c in listed.json()["data"]] == ["docs"]
    me = await browser.get(f"{PREFIX}/v1/me")
    assert (
        me.json()["name"] == "platform:ada"
        and me.json()["role"] == "admin"
        and me.json()["pipelines"] == ["*"]
    )
    queried = await browser.send(
        "POST",
        f"{PREFIX}/v1/collections/docs/query",
        headers={"X-Requested-By": "console"},
        json={"query": "warranty"},
    )
    assert queried.status_code == 200 and queried.json()["results"]
    log = await api.get("/v1/queries")
    assert any(row["key_name"] == "platform:ada" for row in log.json()["data"])


async def test_a_state_changing_api_call_with_the_cookie_must_prove_its_origin(
    api: Api, browser: Browser
) -> None:
    body = {"name": "fresh"}
    bare = await browser.send("POST", f"{PREFIX}/v1/collections", json=body)
    assert bare.status_code == 403 and bare.json()["error"]["code"] == "FORBIDDEN"
    foreign = await browser.send(
        "POST",
        f"{PREFIX}/v1/collections",
        json=body,
        headers={"Origin": "https://evil.example", "X-Requested-By": "console"},
    )
    assert foreign.status_code == 403
    opaque = await browser.send("POST", f"{PREFIX}/v1/collections", json=body, headers={"Origin": "null"})
    assert opaque.status_code == 403
    assert (await api.get("/v1/collections/fresh")).status_code == 404  # nothing was created
    same_origin = await browser.send(
        "POST", f"{PREFIX}/v1/collections", json=body, headers={"Origin": "http://platform.test"}
    )
    assert same_origin.status_code == 201, same_origin.text
    with_header = await browser.send(
        "POST", f"{PREFIX}/v1/collections", json={"name": "second"}, headers={"X-Requested-By": "console"}
    )
    assert with_header.status_code == 201
    removed = await browser.send("DELETE", f"{PREFIX}/v1/collections/second")
    assert removed.status_code == 403
    removed = await browser.send(
        "DELETE", f"{PREFIX}/v1/collections/second", headers={"X-Requested-By": "console"}
    )
    assert removed.status_code == 204


async def test_a_bad_body_with_the_cookie_is_a_validation_error_not_a_401(browser: Browser) -> None:
    response = await browser.send(
        "POST", f"{PREFIX}/v1/collections", headers={"X-Requested-By": "console"}, json={"nope": 1}
    )
    assert response.status_code == 422


async def test_bearer_keys_are_unchanged(api: Api, browser: Browser) -> None:
    await seed(api)
    # a bearer key works with no header and no origin, as before
    created = await api.post("/v1/collections", ADMIN_KEY, json={"name": "via-key"})
    assert created.status_code == 201
    # a bearer key keeps its own role even when the browser also sends the admin cookie
    viewer = await browser.send(
        "POST",
        f"{PREFIX}/v1/collections",
        json={"name": "nope"},
        headers={"Authorization": f"Bearer {VIEWER_KEY}", "X-Requested-By": "console"},
    )
    assert viewer.status_code == 403 and viewer.json()["error"]["details"]["required_role"] == "admin"
    # a wrong bearer key is not rescued by a valid cookie
    wrong = await browser.get(f"{PREFIX}/v1/collections", headers={"Authorization": "Bearer nope"})
    assert wrong.status_code == 401
    # bearer calls from another origin are not subject to the cookie rule
    foreign = await api.http.post(
        "/v1/collections",
        headers={**Api.bearer(ADMIN_KEY), "Origin": "https://elsewhere.example"},
        json={"name": "cross-origin-key"},
    )
    assert foreign.status_code == 201


async def test_the_mcp_endpoint_accepts_the_cookie_under_the_same_rules(api: Api, browser: Browser) -> None:
    await seed(api)
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/list",
    }
    payload = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": META}}
    unproven = await browser.send("POST", f"{PREFIX}/mcp", headers=headers, json=payload)
    assert unproven.status_code == 403
    foreign = await browser.send(
        "POST",
        f"{PREFIX}/mcp",
        headers={**headers, "Origin": "https://evil.example", "X-Requested-By": "x"},
        json=payload,
    )
    assert foreign.status_code == 403
    listed = await browser.send(
        "POST", f"{PREFIX}/mcp", headers={**headers, "X-Requested-By": "console"}, json=payload
    )
    assert listed.status_code == 200, listed.text
    assert {t["name"] for t in listed.json()["result"]["tools"]} == {"search", "list_collections"}


# ------------------------------------------------------------------------------- the explorer's CSRF still holds


async def test_explorer_actions_with_the_platform_session_need_the_token_and_the_origin(
    api: Api, browser: Browser
) -> None:
    await browser.open_explorer()
    form = {"name": "guarded", "chunk_max_tokens": "300", "chunk_overlap_tokens": "30", "top_k": "8"}
    no_token = await browser.send("POST", f"{PREFIX}/ui/pipelines", headers=HX, data=form)
    assert no_token.status_code == 403
    cross = await browser.send(
        "POST", f"{PREFIX}/ui/pipelines", headers=browser.ui(Origin="https://evil.example"), data=form
    )
    assert cross.status_code == 403
    wrong = await browser.send(
        "POST", f"{PREFIX}/ui/pipelines", headers={**HX, "X-CSRF-Token": "0" * 32}, data=form
    )
    assert wrong.status_code == 403
    assert (await api.get("/v1/collections/guarded")).status_code == 404
    ok = await browser.send(
        "POST", f"{PREFIX}/ui/pipelines", headers=browser.ui(Origin="http://platform.test"), data=form
    )
    assert ok.status_code == 204


async def test_a_token_from_one_session_does_not_work_for_another(api: Api, browser: Browser) -> None:
    await browser.open_explorer()
    other = Browser(api, make_token("grace"))
    try:
        form = {"name": "borrowed", "chunk_max_tokens": "300", "chunk_overlap_tokens": "30", "top_k": "8"}
        stolen = await other.send("POST", f"{PREFIX}/ui/pipelines", headers=browser.ui(), data=form)
        assert stolen.status_code == 403
    finally:
        await other.http.aclose()


async def test_the_api_reference_is_self_contained_and_points_at_the_prefixed_spec(
    api: Api, browser: Browser
) -> None:
    page = await browser.get(f"{PREFIX}/docs")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert 'fetch("/rag/openapi.json"' in page.text
    assert "jsdelivr" not in page.text and "https://" not in page.text and "unpkg" not in page.text
    spec = (await browser.get(f"{PREFIX}/openapi.json")).json()
    assert spec["servers"] == [{"url": PREFIX}]
