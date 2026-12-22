# One image for both compose services (runner, dashboard).

# ---- web UI: static export (web/out) ----
FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN NEXT_TELEMETRY_DISABLED=1 npm run build

# ---- Python app ----
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.23 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
# dependencies first (cached until uv.lock changes), then the code
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md ./
COPY incubator ./incubator
COPY config ./config
RUN uv sync --frozen --no-dev
COPY --from=web /web/out ./web/out
RUN useradd --create-home --uid 1000 incubator \
    && mkdir -p data logs && chown incubator:incubator data logs
USER incubator
VOLUME ["/app/data", "/app/logs"]
CMD ["incubator", "--help"]
