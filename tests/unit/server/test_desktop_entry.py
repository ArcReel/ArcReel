import asyncio
import io
import json
import socket
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.types import Scope

from server import desktop_entry as entry

pytestmark = pytest.mark.unit


def test_event_flushes_one_utf8_line(monkeypatch):
    stream = Mock(wraps=io.StringIO())
    monkeypatch.setattr(sys, "stdout", stream)
    entry.emit_boot_event("error", message="启动\n失败")
    assert stream.getvalue() == '__ARCREEL_BOOT__:{"stage": "error", "message": "启动\\n失败"}\n'
    stream.flush.assert_called_once_with()


@pytest.mark.local_port
def test_prefers_available_port_and_falls_back_on_conflict():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        preferred = free.getsockname()[1]
    first, port = entry.bind_loopback_socket(preferred_port=preferred)
    with first:
        assert port == preferred
        first.listen()
        second, fallback = entry.bind_loopback_socket(preferred_port=port)
        with second:
            assert fallback > 0
            assert fallback != port
            assert second.getsockname() == ("127.0.0.1", fallback)


@pytest.mark.parametrize("host", [b"127.0.0.1", b"LOCALHOST:123", b"[::1]:12410", b"::1", b"[::1]"])
async def test_loopback_hosts_pass(host):
    app = AsyncMock()
    guard = entry.LoopbackHostGuardMiddleware(app)
    scope: Scope = {"type": "websocket", "headers": [(b"Host", host)]}
    receive, send = AsyncMock(), AsyncMock()
    await guard(scope, receive, send)
    app.assert_awaited_once_with(scope, receive, send)
    send.assert_not_called()


async def test_lifespan_passes_without_headers():
    app = AsyncMock()
    guard = entry.LoopbackHostGuardMiddleware(app)
    receive, send = AsyncMock(), AsyncMock()
    await guard({"type": "lifespan"}, receive, send)
    app.assert_awaited_once_with({"type": "lifespan"}, receive, send)


@pytest.mark.parametrize("kind", ["http", "websocket"])
@pytest.mark.parametrize(
    "hosts",
    [
        [],
        [b"attacker.example"],
        [b"localhost", b"localhost"],
        [b"127.0.0.1:80@evil"],
        [b"localhost:abc"],
        [b"[::1].evil"],
        [b"127.0.0.1.evil"],
        [b"localhost:80:80"],
    ],
)
async def test_invalid_hosts_are_denied_before_routing(kind, hosts):
    app, send = AsyncMock(), AsyncMock()
    scope: Scope = {
        "type": kind,
        "headers": [(b"host", host) for host in hosts],
        "extensions": {"websocket.http.response": {}},
    }
    await entry.LoopbackHostGuardMiddleware(app)(scope, AsyncMock(), send)
    app.assert_not_called()
    start, body = [call.args[0] for call in send.await_args_list]
    assert start["status"] == 403
    assert start["type"] == ("websocket.http.response.start" if kind == "websocket" else "http.response.start")
    assert json.loads(body["body"]) == {"detail": "Invalid Host header"}


@pytest.mark.parametrize(
    "headers",
    [
        [(b"host", b"127.0.0.1:12410"), (b"origin", b"https://evil.example")],
        [(b"host", b"127.0.0.1:12410"), (b"sec-fetch-site", b"cross-site")],
        [(b"host", b"127.0.0.1:12410"), (b"sec-fetch-site", b"same-site")],
        [(b"host", b"127.0.0.1:12410"), (b"origin", b"null")],
    ],
)
async def test_cross_site_mutating_requests_are_denied(headers):
    app, send = AsyncMock(), AsyncMock()
    scope: Scope = {"type": "http", "method": "POST", "headers": headers}
    await entry.LoopbackHostGuardMiddleware(app)(scope, AsyncMock(), send)
    app.assert_not_called()
    start, body = [call.args[0] for call in send.await_args_list]
    assert start["status"] == 403
    assert json.loads(body["body"]) == {"detail": "Cross-site request rejected"}


@pytest.mark.parametrize(
    "headers",
    [
        [(b"host", b"127.0.0.1:12410")],
        [(b"host", b"127.0.0.1:12410"), (b"origin", b"arcreel-app://local"), (b"sec-fetch-site", b"same-origin")],
        [(b"host", b"127.0.0.1:12410"), (b"origin", b"http://127.0.0.1:12410"), (b"sec-fetch-site", b"same-origin")],
        [(b"host", b"localhost:12410"), (b"origin", b"http://localhost:12410"), (b"sec-fetch-site", b"none")],
    ],
)
async def test_local_and_cli_mutating_requests_pass(headers):
    app, send = AsyncMock(), AsyncMock()
    scope: Scope = {"type": "http", "method": "POST", "headers": headers}
    await entry.LoopbackHostGuardMiddleware(app)(scope, AsyncMock(), send)
    app.assert_awaited_once()
    send.assert_not_called()


async def test_cross_site_websocket_origin_is_denied():
    app, send = AsyncMock(), AsyncMock()
    scope: Scope = {
        "type": "websocket",
        "headers": [(b"host", b"127.0.0.1:12410"), (b"origin", b"https://evil.example")],
        "extensions": {"websocket.http.response": {}},
    }
    await entry.LoopbackHostGuardMiddleware(app)(scope, AsyncMock(), send)
    app.assert_not_called()
    start, body = [call.args[0] for call in send.await_args_list]
    assert start["status"] == 403
    assert json.loads(body["body"]) == {"detail": "Cross-site request rejected"}


@pytest.mark.parametrize("early", [True, False])
async def test_watchdog_handles_closed_pipe_before_or_after_loop_attachment(monkeypatch, early):
    timer = Mock()
    monkeypatch.setattr(entry.threading, "Timer", timer)
    requested = asyncio.Event()
    server = Mock(should_exit=False)
    pipe = io.BytesIO(b"ignored")
    watchdog = entry.StdinShutdownWatchdog(pipe)
    if early:
        pipe.close()
        watchdog.run()
    watchdog.attach(server, requested.set)
    if not early:
        assert not server.should_exit
        watchdog.run()
    await asyncio.wait_for(requested.wait(), timeout=1)
    assert server.should_exit
    timer.assert_called_once_with(3.0, entry._hard_exit)
    timer.return_value.start.assert_called_once_with()
