"""
Rate Limiting Middleware
=========================
Sliding-window rate limiter for auth-related endpoints.

Uses Redis (INCR + EXPIRE) when REDIS_URL is configured, so the limit is
shared and enforced correctly across multiple processes/instances. Falls
back to an in-memory window for local development when no Redis is
configured — that fallback is single-process only and will NOT enforce
correctly if you scale to multiple workers/instances.

Default: 10 requests per minute per IP on paths starting with /api/v1/auth
"""

import logging
import time
from collections import defaultdict, deque

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from core.config import settings

logger = logging.getLogger("cloud_clipboard")

_RATE_LIMITED_RESPONSE_KWARGS = dict(
    status_code=429,
    content={
        "success": False,
        "error": {
            "message": "Too many requests. Please wait before retrying.",
            "code": "RATE_LIMITED",
        },
        "detail": "Too many requests. Please wait before retrying.",
    },
    headers={"Retry-After": "60"},
)


def _build_redis_client():
    if not settings.REDIS_URL:
        return None
    try:
        import redis as redis_lib
        client = redis_lib.from_url(settings.REDIS_URL, decode_responses=True)
        client.ping()
        return client
    except Exception as exc:
        # REDIS_URL can embed a password — never log it.
        logger.error("Could not connect to Redis — falling back to in-memory rate limiting: %s",
                     type(exc).__name__)
        return None


class RateLimitMiddleware(BaseHTTPMiddleware):
    """
    Sliding-window rate limiter.

    Attributes
    ----------
    rate_limit_paths : tuple of path prefixes that should be rate-limited
    rpm             : maximum requests per minute per IP
    """

    rate_limit_paths = ("/api/v1/auth",)

    def __init__(self, app, rpm: int | None = None):
        super().__init__(app)
        self.rpm = rpm or settings.RATE_LIMIT_AUTH_RPM
        self._redis = _build_redis_client()
        self._last_sweep = time.time()

        if self._redis is not None:
            logger.info("Rate limiting backed by Redis")
        else:
            if settings.is_production:
                logger.warning(
                    "Rate limiting is using the in-memory fallback in production — it will NOT "
                    "enforce correctly across multiple workers/instances. Set REDIS_URL."
                )
            # ip -> deque of timestamps (epoch seconds), in-memory fallback only
            self._windows: dict[str, deque] = defaultdict(deque)

    def _is_rate_limited_path(self, path: str) -> bool:
        return any(path.startswith(prefix) for prefix in self.rate_limit_paths)

    def _check_rate_limit_redis(self, ip: str) -> bool:
        """Return True if the request should be blocked (Redis-backed fixed window)."""
        key = f"ratelimit:{ip}:{int(time.time() // 60)}"
        try:
            count = self._redis.incr(key)
            if count == 1:
                self._redis.expire(key, 60)
            return count > self.rpm
        except Exception as exc:
            # Redis unreachable mid-flight — fail open rather than taking the API down.
            logger.error("Redis rate-limit check failed, allowing request: %s", exc)
            return False

    def _check_rate_limit_memory(self, ip: str) -> bool:
        """Return True if the request should be blocked (in-memory sliding window)."""
        now = time.time()
        window = self._windows[ip]

        # Evict timestamps older than 60 seconds
        while window and window[0] < now - 60:
            window.popleft()

        if len(window) >= self.rpm:
            return True

        window.append(now)
        self._sweep(now)
        return False

    def _sweep(self, now: float) -> None:
        """Drop idle clients once a minute so the table cannot grow without bound."""
        if now - self._last_sweep < 60:
            return
        self._last_sweep = now
        for ip in [ip for ip, w in self._windows.items() if not w or w[-1] < now - 60]:
            del self._windows[ip]

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.method != "OPTIONS" and self._is_rate_limited_path(request.url.path):
            client_ip = request.client.host if request.client else "unknown"
            is_limited = (
                self._check_rate_limit_redis(client_ip)
                if self._redis is not None
                else self._check_rate_limit_memory(client_ip)
            )
            if is_limited:
                return JSONResponse(**_RATE_LIMITED_RESPONSE_KWARGS)
        return await call_next(request)
