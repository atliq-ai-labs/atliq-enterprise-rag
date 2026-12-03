# Calling the API with curl

The examples use the development keys of `config/keys.example.yaml`. Set them once:

```bash
export BASE=http://localhost:8701
export ADMIN="Authorization: Bearer rag-admin-key-0001"
```

## Health and identity

```bash
curl $BASE/health
curl -H "$ADMIN" $BASE/v1/me
curl -H "$ADMIN" $BASE/v1/version
```

## Create a collection

```bash
curl -X POST $BASE/v1/collections -H "$ADMIN" -H "Content-Type: application/json" \
  -d '{"name": "policies", "description": "Company policies", "chunk_max_tokens": 400, "chunk_overlap_tokens": 50}'
```

`chunk_max_tokens + 32` must not exceed 512. The chunk settings and the embedding model are fixed once the collection exists.

## Upload documents

```bash
curl -X POST $BASE/v1/collections/policies/documents -H "$ADMIN" \
  -F "file=@examples/corpus/returns-policy.pdf" \
  -F 'metadata={"allowed_roles": ["staff", "public"], "doc_type": "policy"}' \
  -F "external_id=policies/returns-policy.pdf"
```

A new file answers `202` with `{document, job, duplicate: false}`. Uploading the same bytes again answers `200` with
`"duplicate": true`. Uploading a changed file under the same `external_id` replaces the document in place.

```bash
curl -H "$ADMIN" "$BASE/v1/jobs?collection_id=<collection id>&status=running"
curl -H "$ADMIN" "$BASE/v1/collections/policies/documents?status=ready&filter.doc_type=policy"
curl -H "$ADMIN" "$BASE/v1/collections/policies/documents/<document id>/chunks"
```

## A folder source and a crawl source

```bash
# the folder must be under /data (the compose file mounts examples/corpus at /data/corpus)
curl -X POST $BASE/v1/collections/policies/sources -H "$ADMIN" -H "Content-Type: application/json" -d '{
  "type": "folder", "name": "corpus",
  "config": {"path": "/data/corpus", "include": ["*.pdf", "*.md"]},
  "metadata_defaults": {"allowed_roles": ["staff"]},
  "metadata_rules": [{"path_regex": "\\.([a-z]+)$", "set": {"format": "$1"}}],
  "delete_missing": true
}'

# with `docker compose --profile examples up -d` the corpus is also served at http://sample-site
curl -X POST $BASE/v1/collections/policies/sources -H "$ADMIN" -H "Content-Type: application/json" -d '{
  "type": "crawl", "name": "site",
  "config": {"base_url": "http://sample-site/", "max_pages": 50, "max_depth": 2}
}'

curl -X POST $BASE/v1/collections/policies/sources/<source id>/sync -H "$ADMIN"
```

## Query

```bash
curl -X POST $BASE/v1/collections/policies/query -H "$ADMIN" -H "Content-Type: application/json" -d '{
  "query": "What is part ZP-4471?", "mode": "hybrid", "top_k": 5
}'
```

With a metadata filter, which is applied inside the retrieval query (a string, `any_of` or `in`):

```bash
curl -X POST $BASE/v1/collections/policies/query -H "$ADMIN" -H "Content-Type: application/json" -d '{
  "query": "refund window",
  "filters": {"allowed_roles": {"any_of": ["traveller", "public"]}, "doc_type": "policy"}
}'
```

## Answer

```bash
curl -X POST $BASE/v1/collections/policies/answer -H "$ADMIN" -H "Content-Type: application/json" -d '{
  "question": "How many days do shoppers have to return an unused item?",
  "top_k": 4, "instructions": "Answer in one sentence."
}'
```

## Settings

```bash
curl -X PATCH $BASE/v1/collections/policies -H "$ADMIN" -H "Content-Type: application/json" \
  -d '{"description": "HR and returns", "settings": {"retrieval": {"mode": "hybrid", "top_k": 6}}}'
```

## Export

```bash
curl -X POST "$BASE/v1/collections/policies/export?include_documents=true&include_queries=true" \
  -H "$ADMIN" -o policies-pipeline.zip
```

## Keys and the query log

```bash
curl -H "$ADMIN" $BASE/v1/keys
curl -X POST -H "$ADMIN" $BASE/v1/keys/reload
curl -H "$ADMIN" "$BASE/v1/queries?kind=answer&limit=10"
```

## MCP

```bash
curl -X POST $BASE/mcp -H "$ADMIN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "initialize",
       "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "curl", "version": "1"}}}'

curl -X POST $BASE/mcp -H "$ADMIN" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -H "MCP-Protocol-Version: 2025-11-25" \
  -d '{"jsonrpc": "2.0", "id": 2, "method": "tools/call",
       "params": {"name": "search", "arguments": {"collection": "policies", "query": "annual leave", "top_k": 3}}}'
```

## Errors

Every error has the same shape and every response carries `X-Request-Id`:

```json
{ "error": { "code": "COLLECTION_NOT_FOUND", "message": "No collection 'col_01H...'", "request_id": "req_01H..." } }
```
