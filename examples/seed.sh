#!/usr/bin/env bash
# Create a collection `handbook`, ingest examples/corpus through a folder source and print three sample queries.
#
#   KEY=rag-admin-key-0001 ./examples/seed.sh
#
# BASE_URL (default http://localhost:8701) and CORPUS_PATH (default /data/corpus: where the compose file mounts the
# corpus inside the container) can be overridden. Needs curl and Python 3.
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8701}"
KEY="${KEY:-${RAG_KEY:-rag-admin-key-0001}}"
CORPUS_PATH="${CORPUS_PATH:-/data/corpus}"
AUTH=(-H "Authorization: Bearer ${KEY}")
JSON=(-H "Content-Type: application/json")

# A real interpreter: on Windows `python3` can be a Store stub that only prints "Python was not found".
if [ -z "${PYTHON:-}" ]; then
  for candidate in python3 python py; do
    if "${candidate}" -c "import sys" >/dev/null 2>&1; then PYTHON="${candidate}"; break; fi
  done
fi
PYTHON="${PYTHON:?no working python on PATH (set PYTHON=...)}"
json() { "${PYTHON}" -c "import json,sys; d=json.load(sys.stdin); print($1)"; }

echo "Waiting for ${BASE_URL}/health ..."
for _ in $(seq 1 60); do
  curl -fsS "${BASE_URL}/health" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "${BASE_URL}/health" >/dev/null || { echo "The service does not answer at ${BASE_URL}" >&2; exit 1; }

collection=$(curl -sS "${AUTH[@]}" "${BASE_URL}/v1/collections/handbook" | json "d.get('id', '')")
if [ -z "${collection}" ]; then
  collection=$(curl -fsS -X POST "${BASE_URL}/v1/collections" "${AUTH[@]}" "${JSON[@]}" \
    -d '{"name": "handbook", "description": "Northwind Outfitters handbook and policies"}' | json "d['id']")
  echo "Created collection handbook (${collection})"
else
  echo "Collection handbook exists (${collection})"
fi

source_id=$(curl -sS "${AUTH[@]}" "${BASE_URL}/v1/collections/${collection}/sources" | json "next((s['id'] for s in d.get('data', []) if s['name'] == 'corpus'), '')")
if [ -z "${source_id}" ]; then
  source_id=$(curl -fsS -X POST "${BASE_URL}/v1/collections/${collection}/sources" "${AUTH[@]}" "${JSON[@]}" -d "{
    \"type\": \"folder\", \"name\": \"corpus\",
    \"config\": {\"path\": \"${CORPUS_PATH}\", \"exclude\": [\"index.html\"]},
    \"metadata_defaults\": {\"allowed_roles\": [\"staff\", \"public\"]},
    \"metadata_rules\": [{\"path_regex\": \"\\\\.([a-z]+)\$\", \"set\": {\"format\": \"\$1\"}}]
  }" | json "d['id']")
  echo "Created folder source corpus (${source_id})"
fi

job=$(curl -fsS -X POST "${BASE_URL}/v1/collections/${collection}/sources/${source_id}/sync" "${AUTH[@]}" | json "d['id']")
echo "Syncing (job ${job}) ..."
for _ in $(seq 1 120); do
  status=$(curl -fsS "${AUTH[@]}" "${BASE_URL}/v1/jobs/${job}" | json "d['status']")
  [ "${status}" = "succeeded" ] || [ "${status}" = "failed" ] && break
  sleep 1
done
echo "Job ${status}"
curl -fsS "${AUTH[@]}" "${BASE_URL}/v1/collections/${collection}" | json "'%d documents, %d chunks' % (d['documents'], d['chunks'])"

ask() {
  echo
  echo "Query: $1"
  curl -fsS -X POST "${BASE_URL}/v1/collections/${collection}/query" "${AUTH[@]}" "${JSON[@]}" \
    -d "{\"query\": \"$1\", \"top_k\": 3}" |
    json "'\n'.join('  %d. %s (%s)  score %.4f' % (i, r['title'], r['citation'], r['score']) for i, r in enumerate(d['results'], 1))"
}
ask "How many days of annual leave do employees get each year?"
ask "What is part ZP-4471?"
ask "How long is the warranty period for manufacturing defects?"

echo
echo "Open ${BASE_URL}/ui to explore. Ask a question with the answer endpoint:"
echo "  curl -X POST ${BASE_URL}/v1/collections/${collection}/answer -H 'Authorization: Bearer ${KEY}' -H 'Content-Type: application/json' -d '{\"question\": \"What is the returns window?\"}'"
