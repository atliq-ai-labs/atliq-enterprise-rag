FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir uv==0.6.14
# dependencies first, so that a code change does not reinstall them
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY wheels ./wheels
RUN uv sync --frozen --no-dev --no-install-project
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src PYTHONUNBUFFERED=1
# bake the embedding model weights into the image; a development build that runs with EMBEDDING_MODEL=hash can skip
# the download: docker build --build-arg BAKE_MODEL=false .
ARG BAKE_MODEL=true
RUN if [ "$BAKE_MODEL" = "true" ]; then python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"; fi
COPY src ./src
COPY migrations ./migrations
COPY config ./config
COPY docs ./docs
COPY alembic.ini ./
RUN mkdir -p /data/blobs
EXPOSE 8701
CMD ["sh", "-c", "alembic upgrade head && python -m atliq_rag.main --host 0.0.0.0 --port 8701"]
