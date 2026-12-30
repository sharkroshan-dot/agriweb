"""Regression tests for HTTP client disconnects and ASGI middleware."""
from __future__ import annotations

import pytest
from h11 import LocalProtocolError

from app.middleware.disconnect import (
    DisconnectSafeASGIMiddleware,
    disconnect_safe_send,
    is_client_disconnect_error,
)
from app.middleware.rate_limit import RateLimitMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware


@pytest.mark.parametrize(
    "error",
    [
        BrokenPipeError("client closed"),
        ConnectionResetError("connection reset by peer"),
        ConnectionAbortedError("connection aborted"),
        LocalProtocolError("Can't send data when our state is ERROR"),
        LocalProtocolError("can't handle event type ConnectionClosed when role=SERVER"),
    ],
)
def test_known_closed_transport_errors_are_classified_as_disconnects(error):
    assert is_client_disconnect_error(error)


def test_unrelated_protocol_errors_are_not_hidden():
    assert not is_client_disconnect_error(LocalProtocolError("invalid framing"))
    assert not is_client_disconnect_error(RuntimeError("application bug"))


@pytest.mark.asyncio
async def test_disconnect_safe_send_stops_after_first_client_disconnect():
    sent = []

    async def send(message):
        sent.append(message)
        raise ConnectionResetError("client disconnected")

    safe_send = disconnect_safe_send(send)
    await safe_send({"type": "http.response.start", "status": 200})
    await safe_send({"type": "http.response.body", "body": b"later"})

    assert len(sent) == 1


@pytest.mark.asyncio
async def test_disconnect_safe_send_propagates_unexpected_failures():
    async def send(message):
        raise RuntimeError("unexpected application failure")

    safe_send = disconnect_safe_send(send)
    with pytest.raises(RuntimeError, match="unexpected application failure"):
        await safe_send({"type": "http.response.start", "status": 200})


@pytest.mark.asyncio
async def test_outer_disconnect_guard_prevents_second_response_send():
    sent = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"first"})
        await send({"type": "http.response.start", "status": 500, "headers": []})

    async def send(message):
        sent.append(message)
        if len(sent) == 2:
            raise LocalProtocolError("Can't send data when our state is ERROR")

    middleware = DisconnectSafeASGIMiddleware(app)
    await middleware({"type": "http"}, None, send)

    assert [item["type"] for item in sent] == [
        "http.response.start",
        "http.response.body",
    ]


@pytest.mark.asyncio
async def test_security_headers_middleware_adds_headers_without_base_http_bridge():
    sent = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def send(message):
        sent.append(message)

    middleware = SecurityHeadersMiddleware(app)
    await middleware({"type": "http", "path": "/api/v1/health"}, None, send)

    headers = dict(sent[0]["headers"])
    assert headers[b"x-content-type-options"] == b"nosniff"
    assert headers[b"x-frame-options"] == b"DENY"
    assert headers[b"referrer-policy"] == b"no-referrer"
    assert headers[b"content-security-policy"]


@pytest.mark.asyncio
async def test_rate_limit_middleware_bypasses_websocket_scopes():
    called = []

    async def app(scope, receive, send):
        called.append(scope["type"])
        await send({"type": "websocket.accept"})

    async def send(message):
        pass

    middleware = RateLimitMiddleware(app)
    await middleware({"type": "websocket", "path": "/api/v1/chat/ws/thread", "headers": []}, None, send)

    assert called == ["websocket"]
