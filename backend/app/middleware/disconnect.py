"""ASGI-level handling for clients that disconnect while a response is sending.

A browser closing an HTTP request is not an application failure. Uvicorn's h11
protocol can raise LocalProtocolError when middleware attempts to send another
response after the peer has already closed the connection. Keep that transport
condition at the ASGI boundary instead of letting it cascade through Starlette's
error middleware and produce a second, impossible 500 response.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

ASGISend = Callable[[dict[str, Any]], Awaitable[None]]


def is_client_disconnect_error(exc: Exception) -> bool:
    """Return True only for errors that mean the client transport is gone."""
    if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
        return True

    error_type = type(exc)
    error_name = str(getattr(error_type, "__name__", ""))
    error_module = str(getattr(error_type, "__module__", ""))
    message = str(exc).lower()

    if error_name in {"ClientDisconnect", "WebSocketDisconnect"}:
        return True

    # h11 enters ERROR after a protocol event is attempted in an invalid state.
    # Once the transport is already closed, another response cannot be sent.
    if error_name == "LocalProtocolError" and error_module.startswith("h11."):
        return (
            "state is error" in message
            or "connectionclosed" in message
            or "connection closed" in message
        )

    return False


def disconnect_safe_send(send: ASGISend) -> ASGISend:
    """Wrap an ASGI send callable and stop sending after peer disconnect."""
    disconnected = False

    async def safe_send(message: dict[str, Any]) -> None:
        nonlocal disconnected
        if disconnected:
            return

        try:
            await send(message)
        except Exception as exc:
            if not is_client_disconnect_error(exc):
                raise
            disconnected = True

    return safe_send


class DisconnectSafeASGIMiddleware:
    """Outermost ASGI guard for HTTP and WebSocket response sends."""

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Callable[..., Awaitable[dict[str, Any]]], send: ASGISend) -> None:
        if scope.get("type") not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        await self.app(scope, receive, disconnect_safe_send(send))
