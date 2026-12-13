"""Without the platform settings the service behaves as it does on its own: no switcher, no prefix, and a platform
cookie is not a credential."""

from __future__ import annotations

import re

import httpx
import pytest
from atliq.agents import Principal, PrincipalSigner

from tests.conftest import Api

pytestmark = pytest.mark.integration

KEY = b"s" * 40


def token() -> str:
    return PrincipalSigner(KEY, ttl_s=43200, issuer="atliq-platform").sign(
        Principal(id="ada", roles=["ops"]), run_id="platform", agent="platform"
    )


async def test_a_platform_cookie_means_nothing_without_the_shared_key(api: Api) -> None:
    cookie = {"Cookie": f"atliq_session={token()}"}
    assert (await api.http.get("/v1/collections", headers=cookie)).status_code == 401
    page = await api.http.get("/ui/pipelines", headers=cookie)
    assert page.status_code == 303 and page.headers["location"] == "/ui/login?next=/ui/pipelines"


async def test_the_pages_carry_no_platform_markup(api: Api) -> None:
    transport = httpx.ASGITransport(app=api.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        await http.post("/ui/login", data={"username": "admin", "password": "secret-password"})
        for path in ("/ui/pipelines", "/ui/queries", "/ui/about"):
            text = (await http.get(path)).text
            assert "rag-switcher" not in text and "data-base" not in text and "Use in an agent" not in text
            assert 'class="au-topbar__brand" href="/ui/pipelines"' in text
            urls = re.findall(r'\b(?:href|src|action|hx-get|hx-post)="(/[^"]*)"', text)
            assert urls and all(u.startswith(("/ui", "/docs")) for u in urls), path
        palette = (await http.get("/ui/palette.json")).json()
        assert "products" not in palette
        login = await http.post("/ui/login", data={"username": "admin", "password": "secret-password"})
        assert "Path=/;" in login.headers["set-cookie"] and login.headers["location"] == "/ui/pipelines"


async def test_openapi_has_no_servers_entry(api: Api) -> None:
    spec = (await api.http.get("/openapi.json")).json()
    assert "servers" not in spec or spec["servers"] == [{"url": "/"}] or not spec["servers"]
