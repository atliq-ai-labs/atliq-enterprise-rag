.PHONY: up down logs test lint format seed-examples openapi corpus ui-assets migrate dev evaluate

up:            ; docker compose up -d --build
down:          ; docker compose down
logs:          ; docker compose logs -f --tail=100
test:          ; uv run pytest -q
lint:          ; uv run ruff check . && uv run ruff format --check . && uv run mypy src
format:        ; uv run ruff check --fix . && uv run ruff format .
seed-examples: ; ./examples/seed.sh
openapi:       ; uv run python -m atliq_rag.main --dump-openapi > openapi/openapi.json
corpus:        ; uv run python examples/generate_corpus.py
migrate:       ; uv run alembic upgrade head
dev:           ; uv run python -m atliq_rag.main --host 127.0.0.1 --port 8701
evaluate:      ; uv run python examples/evaluate.py --key "$$RAG_KEY" --collection handbook

# Refresh the vendored copy of the design kit's CSS distribution (default: the sibling atliq-ui checkout).
UI_CSS_DIST ?= ../atliq-ui/dist/css
ui-assets:
	rm -rf vendor/atliq-ui-css && mkdir -p vendor/atliq-ui-css
	cp -R $(UI_CSS_DIST)/. vendor/atliq-ui-css/
	rm -rf src/atliq_rag/ui/static/atliq-ui && mkdir -p src/atliq_rag/ui/static/atliq-ui
	cp -R vendor/atliq-ui-css/. src/atliq_rag/ui/static/atliq-ui/
