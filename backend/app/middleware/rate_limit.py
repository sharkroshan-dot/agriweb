"""ASGI-native rate limiting for API requests.

This middleware avoids BaseHTTPMiddleware's task-group response bridge, which
can attempt to send a 500 after a browser has already closed the connection.
"""
import logging
import time
from typing import Any, Awaitable, Callable

from starlette.responses import JSONResponse

from app.core.config import settings
from app.database.redis import RedisClient
from app.middleware.disconnect import disconnect_safe_send, is_client_disconnect_error

logger = logging.getLogger(__name__)

DEFAULT_RULES: list[tuple[str, int, int]] = [
    ("/api/v1/auth/login", 5, 60),
    ("/api/v1/auth/login/otp", 5, 60),
    ("/api/v1/auth/verify-otp", 5, 60),
    ("/api/v1/auth/register", 5, 60),
    ("/api/v1/auth/forgot-password", 5, 60),
    ("/api/v1/auth/reset-password", 5, 60),
    ("/api/v1/auth/refresh", 15, 60),
    ("/api/", settings.RATE_LIMIT_PER_MINUTE, 60),
]


class RateLimitExceeded(Exception):
    """Raised when a client exceeds its rate limit budget."""


def get_rule_for_path(path: str) -> tuple[int, int]:
    for prefix, limit, window in DEFAULT_RULES:
        if path.startswith(prefix):
            return limit, window
    return settings.RATE_LIMIT_PER_MINUTE, 60


def _header(scope: dict[str, Any], name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _client_ip(scope: dict[str, Any]) -> str:
    forwarded = _header(scope, b"x-forwarded-for")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    client = scope.get("client")
    return str(client[0]) if client else "unknown"


def _window_start(now: float, window: int) -> int:
    return int(now) // window


async def _increment_count(redis_key: str) -> int:
    """Increment a counter, setting an expiry the first time it is created."""
    if RedisClient.client:
        pipe = RedisClient.client.pipeline()
        await pipe.incr(redis_key)
        await pipe.expire(redis_key, settings.RATE_LIMIT_PER_HOUR)
        results = await pipe.execute()
        return int(results[0])

    current = await RedisClient.increment(redis_key)
    exists = await RedisClient.exists(redis_key)
    if exists and not await RedisClient.get_cache(f"{redis_key}:ttl"):
        await RedisClient.set_cache(
            f"{redis_key}:ttl", 1, ttl=settings.RATE_LIMIT_PER_HOUR
        )
    return int(current)


class RateLimitMiddleware:
    """Enforce per-IP limits without wrapping the ASGI app in a task group."""

    def __init__(self, app: Callable[..., Awaitable[None]], enabled: bool = True):
        self.app = app
        self.enabled = enabled

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        method = str(scope.get("method") or "GET").upper()
        # CORS preflight and non-API/static traffic bypass rate limiting.
        if (
            not self.enabled
            or method == "OPTIONS"
            or not path.startswith("/api/")
            or (_header(scope, b"upgrade") or "").lower() == "websocket"
        ):
            await self.app(scope, receive, disconnect_safe_send(send))
            return

        limit, window = get_rule_for_path(path)
        ip = _client_ip(scope)
        now = time.time()
        counter_key = f"ratelimit:{ip}:{path}:{_window_start(now, window)}"

        try:
            count = await _increment_count(counter_key)
        except Exception as exc:
            # Preserve the existing fail-open behavior if Redis is unavailable.
            logger.warning("Rate limiter error (failing open): %s", exc)
            await self.app(scope, receive, disconnect_safe_send(send))
            return

        safe_send = disconnect_safe_send(send)
        if count > limit:
            retry_after = window - (int(now) % window)
            response = JSONResponse(
                status_code=429,
                content={
                    "detail": "Too many requests. Please try again later.",
                    "retry_after_seconds": retry_after,
                },
                headers={
                    "Retry-After": str(retry_after),
                    "Cache-Control": "no-store",
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                },
            )
            await response(scope, receive, safe_send)
            return

        async def add_rate_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.extend([
                    (b"x-ratelimit-limit", str(limit).encode("ascii")),
                    (b"x-ratelimit-remaining", str(max(0, limit - count)).encode("ascii")),
                ])
                message = {**message, "headers": headers}
            try:
                await safe_send(message)
            except Exception as exc:
                if is_client_disconnect_error(exc):
                    return
                raise

        await self.app(scope, receive, add_rate_headers)
