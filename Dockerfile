FROM ghcr.io/github/github-mcp-server:2.1.0 AS github_mcp
FROM ghcr.io/astral-sh/uv:0.12.0 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=github_mcp /server/github-mcp-server /usr/local/bin/github-mcp-server
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra parsing --no-install-project
COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations
COPY docs ./docs
COPY data/support-agent/sample-pack ./data/support-agent/sample-pack
RUN uv sync --locked --no-dev --extra parsing
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
CMD ["uvicorn", "techresearch.api:app", "--host", "0.0.0.0", "--port", "8000"]
