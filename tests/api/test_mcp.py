"""MCP over Streamable HTTP: the official SDK's server with the service's bearer authentication, grants and filters.

The SDK's own client (``atliq.agents.mcp.McpClient``) is the test client."""

from __future__ import annotations

from typing import Any

import pytest
from atliq.agents.mcp import McpClient

from tests.conftest import ADMIN_KEY, SCOPED_VIEWER_KEY, Api

pytestmark = pytest.mark.integration

PROTOCOL = "2026-07-28"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "test-client", "version": "1.0"},
}


def modern(method: str, name: str | None = None, key: str = ADMIN_KEY) -> dict[str, str]:
    """The headers of a 2026-07-28 request: the protocol version, the method and (for named methods) the name."""
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL,
        "Mcp-Method": method,
    }
    if name:
        headers["Mcp-Name"] = name
    return headers


def client_for(api: Api, key: str | None = ADMIN_KEY) -> McpClient:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return McpClient("http://test/mcp", headers, client=api.http)


async def seed(api: Api) -> None:
    await api.create_collection("docs", description="Warranty documents")
    await api.create_collection("hidden")
    await api.ingest("docs", "warranty.md", metadata={"allowed_roles": ["public"], "team": "support"})
    await api.ingest("docs", "remote-work.md", metadata={"allowed_roles": ["staff"], "team": "people"})
    await api.ingest("hidden", "it-security.html")


async def test_a_request_without_a_key_is_401(api: Api) -> None:
    response = await api.http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_API_KEY"
    assert response.headers["www-authenticate"] == "Bearer"
    wrong = await api.http.post(
        "/mcp",
        headers={"Authorization": "Bearer nope"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert wrong.status_code == 401


async def test_the_sdk_client_negotiates_and_lists_the_tools(api: Api) -> None:
    client = client_for(api)
    result = await client.initialize()
    assert result["serverInfo"]["name"] == "atliq-rag"
    assert client.protocol_version in ("2026-07-28", "2025-11-25")
    tools = {t["name"]: t for t in await client.list_tools()}
    assert set(tools) == {"search", "list_collections"}
    schema = tools["search"]["inputSchema"]
    assert schema["required"] == ["collection", "query"]
    assert schema["properties"]["top_k"]["minimum"] == 1 and schema["properties"]["top_k"]["maximum"] == 20
    assert schema["properties"]["top_k"]["default"] == 5
    assert set(schema["properties"]) == {"collection", "query", "top_k", "filters", "mode"}
    assert tools["search"]["annotations"]["readOnlyHint"] is True


async def test_discover_and_modern_requests_carry_the_protocol_version_in_meta(api: Api) -> None:
    meta = dict(META)
    discover = await api.http.post(
        "/mcp",
        headers=modern("server/discover"),
        json={"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": meta}},
    )
    assert discover.status_code == 200, discover.text
    result = discover.json()["result"]
    assert PROTOCOL in result["supportedVersions"]
    assert "tools" in result["capabilities"]
    server_info = (
        result.get("serverInfo") or result.get("_meta", {}).get("io.modelcontextprotocol/serverInfo") or {}
    )
    assert server_info.get("name") == "atliq-rag", result
    listed = await api.http.post(
        "/mcp",
        headers=modern("tools/list"),
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": meta}},
    )
    assert listed.status_code == 200, listed.text
    assert {t["name"] for t in listed.json()["result"]["tools"]} == {"search", "list_collections"}


async def test_search_returns_structured_results_and_a_text_rendering(api: Api) -> None:
    await seed(api)
    client = client_for(api)
    await client.initialize()
    result = await client.call_tool("search", {"collection": "docs", "query": "WAR-3.4 claim requirements"})
    assert not result.get("isError")
    structured = result["structuredContent"]
    assert structured["query"] == "WAR-3.4 claim requirements" and structured["mode"] == "hybrid"
    first = structured["results"][0]
    assert (
        "ranks" not in first
        and first["title"] == "Northwind Outfitters Warranty Terms"
        and first["citation"].startswith("doc_")
    )
    assert set(first) == {
        "chunk_id",
        "document_id",
        "title",
        "page",
        "section",
        "text",
        "score",
        "metadata",
        "citation",
    }
    text = result["content"][0]["text"]
    assert (
        result["content"][0]["type"] == "text"
        and text.startswith("[1] (Northwind Outfitters Warranty Terms")
        and "citation: doc_" in text
    )
    by_id = await client.call_tool(
        "search",
        {
            "collection": structured["results"][0]["metadata"]["doc_id"][:0] or "docs",
            "query": "warranty",
            "top_k": 2,
        },
    )
    assert len(by_id["structuredContent"]["results"]) <= 2


async def test_search_applies_filters_modes_and_top_k(api: Api) -> None:
    await seed(api)
    client = client_for(api)
    await client.initialize()
    only_public = await client.call_tool(
        "search",
        {
            "collection": "docs",
            "query": "policy",
            "filters": {"allowed_roles": {"any_of": ["public"]}},
            "mode": "vector",
        },
    )
    titles = {r["metadata"]["team"] for r in only_public["structuredContent"]["results"]}
    assert titles == {"support"}
    nothing = await client.call_tool(
        "search", {"collection": "docs", "query": "policy", "filters": {"team": "nobody"}}
    )
    assert nothing["structuredContent"]["results"] == [] and "No results" in nothing["content"][0]["text"]
    limited = await client.call_tool("search", {"collection": "docs", "query": "policy", "top_k": 1})
    assert len(limited["structuredContent"]["results"]) == 1


async def test_tool_errors_are_reported_as_results_not_protocol_errors(api: Api) -> None:
    await seed(api)
    client = client_for(api)
    await client.initialize()
    missing = await client.call_tool("search", {"collection": "nothing", "query": "x"})
    assert missing["isError"] is True and "COLLECTION_NOT_FOUND" in missing["content"][0]["text"]
    bad_filter = await client.call_tool("search", {"collection": "docs", "query": "x", "filters": {"a": 5}})
    assert bad_filter["isError"] is True and "VALIDATION_ERROR" in bad_filter["content"][0]["text"]
    too_many = await client.call_tool("search", {"collection": "docs", "query": "x", "top_k": 99})
    assert too_many["isError"] is True  # the input schema is enforced: top_k is 1 to 20


async def test_list_collections_follows_the_grants(api: Api) -> None:
    await seed(api)
    admin = client_for(api)
    await admin.initialize()
    everything = (await admin.call_tool("list_collections", {}))["structuredContent"]["collections"]
    assert {c["name"] for c in everything} == {"docs", "hidden"}
    docs = next(c for c in everything if c["name"] == "docs")
    assert (
        set(docs) == {"id", "name", "description", "documents"}
        and docs["documents"] == 2
        and docs["description"] == "Warranty documents"
    )
    scoped = client_for(api, SCOPED_VIEWER_KEY)
    await scoped.initialize()
    visible = (await scoped.call_tool("list_collections", {}))["structuredContent"]["collections"]
    assert [c["name"] for c in visible] == ["docs"]
    denied = await scoped.call_tool("search", {"collection": "hidden", "query": "encryption"})
    assert denied["isError"] is True and "COLLECTION_NOT_FOUND" in denied["content"][0]["text"]
    text = (await scoped.call_tool("list_collections", {}))["content"][0]["text"]
    assert '"documents": 2' in text


async def test_mcp_calls_are_written_to_the_query_log(api: Api) -> None:
    await seed(api)
    client = client_for(api, SCOPED_VIEWER_KEY)
    await client.initialize()
    await client.call_tool(
        "search",
        {"collection": "docs", "query": "warranty claims", "filters": {"team": "support"}, "top_k": 3},
    )
    entry = (await api.get("/v1/queries", params={"kind": "mcp"})).json()["data"][0]
    assert entry["kind"] == "mcp" and entry["key_name"] == "viewer-docs" and entry["role"] == "viewer"
    assert (
        entry["query"] == "warranty claims"
        and entry["filters"] == {"team": "support"}
        and entry["top_k"] == 3
    )
    assert entry["result_count"] >= 1


async def test_unsupported_protocol_versions_and_methods(api: Api) -> None:
    headers = {"Authorization": f"Bearer {ADMIN_KEY}"}
    unknown_version = await api.http.post(
        "/mcp",
        headers={**headers, "MCP-Protocol-Version": "1999-01-01"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert unknown_version.status_code in (400, 200)
    if unknown_version.status_code == 200:
        assert "error" in unknown_version.json()
    method = await api.http.post(
        "/mcp",
        headers={**headers, "MCP-Protocol-Version": "2025-11-25"},
        json={"jsonrpc": "2.0", "id": 9, "method": "foo/bar"},
    )
    body: dict[str, Any] = method.json()
    assert "error" in body and body["error"]["code"] == -32601


async def test_modern_tools_call_with_a_traceparent_in_meta(api: Api) -> None:
    await seed(api)
    meta = {**META, "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}
    call = await api.http.post(
        "/mcp",
        headers=modern("tools/call", "search"),
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "search",
                "arguments": {"collection": "docs", "query": "warranty"},
                "_meta": meta,
            },
        },
    )
    assert call.status_code == 200, call.text
    result = call.json()["result"]
    assert result["structuredContent"]["results"] and not result.get("isError")
    missing = await api.http.post(
        "/mcp",
        headers=modern("tools/list"),
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/list",
            "params": {"_meta": {META_VERSION: PROTOCOL}},
        },
    )
    assert missing.status_code == 400  # the other envelope keys are required


async def test_a_2025_11_25_client_is_accepted(api: Api) -> None:
    headers = {"Authorization": f"Bearer {ADMIN_KEY}", "Accept": "application/json, text/event-stream"}
    init = await api.http.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "older-client", "version": "1"},
            },
        },
    )
    assert init.status_code == 200, init.text
    assert init.json()["result"]["protocolVersion"] == "2025-11-25"
    listed = await api.http.post(
        "/mcp",
        headers={**headers, "MCP-Protocol-Version": "2025-11-25"},
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    assert {t["name"] for t in listed.json()["result"]["tools"]} == {"search", "list_collections"}
    note = await api.http.post(
        "/mcp",
        headers={**headers, "MCP-Protocol-Version": "2025-11-25"},
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert note.status_code == 202
