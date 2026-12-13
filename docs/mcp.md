# MCP server

`POST /mcp` implements the Model Context Protocol over Streamable HTTP, so agents and tools can search your collections.
It is built on the official Python MCP SDK and shares the REST API's bearer authentication, roles, pipeline grants and
filters.

## Protocol revisions

* **2026-07-28**: every request carries its protocol version in `_meta`
  (`io.modelcontextprotocol/protocolVersion`, with the client information and capabilities) and the standard routing
  headers (`MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`). `server/discover` advertises the capabilities.
* **2025-11-25**: clients that open with `initialize` are accepted.

The endpoint is stateless: no session id is needed. A request without a valid key is `401`.

## Tools

| Tool | Input | Result |
|---|---|---|
| `search` | `{collection, query, top_k?, filters?, mode?}`: `collection` is a name or id, `top_k` is 1 to 20 (default 5), `filters` as in [Concepts](concepts.md), `mode` is `hybrid`, `vector` or `keyword` | The query response without the `ranks` field |
| `list_collections` | `{}` | `[{id, name, description, documents}]` for the collections the key may use |

Tools return `structuredContent` and a text rendering. `list_collections` wraps its list as
`{"collections": [...]}` in `structuredContent` (the protocol requires an object there) and renders the plain array as
text. A failed call (an unknown or ungranted collection, a malformed filter) is a tool result with `isError: true`, not a
protocol error. Every call writes a row to the query log with `kind = "mcp"`.

Behind the platform gateway the endpoint is `/rag/mcp` on the platform's origin (the gateway removes `/rag`); inside the
network it stays `http://rag:8701/mcp`. Agents and tools keep using a bearer key. A browser session of the platform can
call it too, with the `X-Requested-By` header (see Operations, "Inside the platform").

## Tracing

A `traceparent` in `_meta` continues the caller's trace: the `retrieval` span is created as its child.

## Example with the Atliq SDK

```python
from atliq.agents.mcp import McpClient

client = McpClient("http://localhost:8701/mcp", {"Authorization": f"Bearer {key}"})
await client.initialize()
result = await client.call_tool("search", {"collection": "handbook", "query": "annual leave", "top_k": 3})
for hit in result["structuredContent"]["results"]:
    print(hit["title"], hit["citation"])
```

An agent can also use the whole server as a toolkit: `agent.add_mcp("http://localhost:8701/mcp", headers={"Authorization": ...})`.
