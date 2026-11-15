# syntax=docker/dockerfile:1

# ── Build stage: resolve and install dependencies into a virtualenv ───────────
FROM python:3.11-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /app

# Dependencies only (cached unless pyproject.toml / uv.lock change).
# --frozen: install exactly what uv.lock pins, never re-resolve at build time.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project


# ── Runtime stage ─────────────────────────────────────────────────────────────
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    APP_ENV=production \
    PORT=8000

# Run as an unprivileged user.
RUN groupadd --system app && useradd --system --gid app --home-dir /app app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=app:app . .

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health/live', timeout=3)"

# Apply migrations, then start the API.
#
# One worker on purpose: WebSocket fan-out is in-process (see
# api/v1/websocket/manager.py). Scale by adding a shared pub/sub first.
#
# --proxy-headers makes the client IP (used for rate limiting) come from
# X-Forwarded-For. Set FORWARDED_ALLOW_IPS to your proxy's address; it
# defaults to 127.0.0.1, i.e. forwarded headers from elsewhere are ignored.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --no-server-header"]
