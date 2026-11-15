"""
Cloud Clipboard — FastAPI Application Entry Point
=================================================
Wires up the application, middleware, lifespan handler, and health checks.
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from api.v1.router import router
from core.config import settings
from core.exceptions import register_exception_handlers
from db import models  # noqa: F401 — registers every model on Base.metadata
from db.models.base import Base
from db.session import SessionLocal, engine
from middleware.logging import LoggingMiddleware
from middleware.rate_limit import RateLimitMiddleware

# ── Logging configuration ─────────────────────────────────────────────────────

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("cloud_clipboard")


# ── Security headers middleware ───────────────────────────────────────────────

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add standard security headers to every response."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cache-Control"] = "no-store"
        if settings.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response


def _database_is_reachable() -> bool:
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        return True
    except Exception:
        logger.exception("Database connectivity check failed")
        return False


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting %s v%s [%s]", settings.APP_NAME, settings.APP_VERSION, settings.APP_ENV)

    if settings.is_production:
        # The schema is owned by Alembic in production (`alembic upgrade head`
        # runs before the server starts). A dead database is fatal: fail the
        # boot so the orchestrator restarts us instead of serving 500s.
        if not _database_is_reachable():
            raise RuntimeError("Database is not reachable — refusing to start")
    else:
        # Development convenience: create any missing tables.
        try:
            Base.metadata.create_all(bind=engine)
        except Exception:
            logger.exception("Could not create database tables")

    yield
    logger.info("Shutting down.")


# ── Application ───────────────────────────────────────────────────────────────

# Interactive API docs are a development tool; they are not served in production.
_docs_enabled = not settings.is_production

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="REST + WebSocket API for the Cloud Clipboard app.",
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
    lifespan=lifespan,
)

# ── Register global exception handlers ────────────────────────────────────────
register_exception_handlers(app)

# ── Middleware (the LAST one added is the outermost wrapper) ──────────────────
#
# Outermost → innermost: CORS, security headers, logging, rate limiting.
# CORS must be outermost so that even error and rate-limit responses carry
# CORS headers; logging wraps rate limiting so rejected requests are logged
# and get an X-Request-ID too.

app.add_middleware(RateLimitMiddleware)
app.add_middleware(LoggingMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

# Credentials (cookies/Authorization headers) cannot be used together with a
# wildcard origin per the CORS spec — browsers reject it outright. Treat a
# wildcard as "no credentials" rather than shipping a spec-violating config.
# (A wildcard is rejected at startup in production — see core/config.py.)
_cors_origins = settings.cors_origins_list
_cors_wildcard = _cors_origins == ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=not _cors_wildcard,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID", "Retry-After"],
)

# ── Routers ───────────────────────────────────────────────────────────────────

app.include_router(router)


# ── Utility endpoints ─────────────────────────────────────────────────────────

@app.get("/", tags=["utility"])
def read_root():
    return {"app": settings.APP_NAME, "version": settings.APP_VERSION}


@app.get("/health/live", tags=["utility"])
def liveness():
    """Liveness probe: the process is up. Does not touch dependencies."""
    return {"status": "alive"}


@app.get("/health", tags=["utility"])
def health():
    """
    Readiness probe: verifies database connectivity.

    Returns 503 when the database is unreachable so load balancers stop
    routing traffic here. Failure details go to the logs, not the response.
    """
    db_ok = _database_is_reachable()
    body = {
        "status": "healthy" if db_ok else "degraded",
        "services": {"database": "healthy" if db_ok else "unhealthy"},
        "version": settings.APP_VERSION,
    }
    return JSONResponse(status_code=200 if db_ok else 503, content=body)


# ── Dev server entry-point ────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
