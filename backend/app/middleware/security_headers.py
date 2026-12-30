"""ASGI-native security response headers."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from app.core.config import settings
from app.middleware.disconnect import disconnect_safe_send


class SecurityHeadersMiddleware:
    """Attach hardening headers without BaseHTTPMiddleware task groups."""

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        safe_send = disconnect_safe_send(send)
        docs_paths = {"/api/docs", "/api/redoc", "/docs/oauth2-redirect"}

        async def add_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                existing = {key.lower() for key, _ in headers}

                def add(name: str, value: str) -> None:
                    encoded = name.lower().encode("ascii")
                    if encoded not in existing:
                        headers.append((encoded, value.encode("latin-1")))
                        existing.add(encoded)

                path = str(scope.get("path") or "")
                if path in docs_paths:
                    add(
                        "content-security-policy",
                        "default-src 'none'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdn.redoc.ly; "
                        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdn.redoc.ly; "
                        "img-src 'self' data: https://fastapi.tiangolo.com; "
                        "font-src 'self' data: https://cdn.jsdelivr.net https://cdn.redoc.ly; "
                        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
                    )
                else:
                    add(
                        "content-security-policy",
                        "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
                    )
                add("x-content-type-options", "nosniff")
                add("x-frame-options", "DENY")
                add("referrer-policy", "no-referrer")
                add("permissions-policy", "camera=(), microphone=(), geolocation=(self)")
                if not settings.DEBUG:
                    add(
                        "strict-transport-security",
                        "max-age=31536000; includeSubDomains",
                    )
                message = {**message, "headers": headers}

            await safe_send(message)

        await self.app(scope, receive, add_headers)
