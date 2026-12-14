# FastAPI runtime image.
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# System libraries and tools for document handling, PostgreSQL, and egress filtering.
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libmagic1t64 \
    libpq-dev \
    nftables \
    poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# The package build requires README.md.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --no-dev --frozen

# Cache tokenizer data so token counting works offline.
ENV TIKTOKEN_CACHE_DIR=/app/.tiktoken_cache
RUN .venv/bin/python -c "import tiktoken; tiktoken.get_encoding('o200k_base'); tiktoken.get_encoding('cl100k_base')"

COPY src ./src

# Reference prompt templates for Open WebUI operators.
COPY openwebui/prompts ./openwebui/prompts

ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

# Install egress rules and migrate the database before accepting requests.
# Disable proxy headers so peer checks use the TCP address.
CMD ["sh", "-c", "bash src/scripts/egress_filter.sh && bash src/scripts/db_migrate.sh && exec .venv/bin/uvicorn src.main:app --host 0.0.0.0 --port 8000 --no-proxy-headers"]
