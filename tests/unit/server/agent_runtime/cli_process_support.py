import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import event


class CliProcess:
    def __init__(self, argv: tuple[str, ...]) -> None:
        self.argv = argv
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.stdin = Mock(spec=asyncio.StreamWriter)
        self.stdin.write.side_effect = self.receive
        self.stdin.close.side_effect = lambda: self.exit(0)
        self.stdin.is_closing.side_effect = lambda: self.returncode is not None
        self.written: list[dict[str, Any]] = []
        self.response_written = asyncio.Event()
        self.returncode: int | None = None
        self.exited = asyncio.Event()

    def receive(self, raw: bytes) -> None:
        frame = json.loads(raw)
        self.written.append(frame)
        if frame["type"] == "control_response":
            self.response_written.set()
        if frame["type"] == "control_request":
            self.emit(type="control_response", response={"subtype": "success", "request_id": frame["request_id"]})

    def emit(self, **frame: Any) -> None:
        self.stdout.feed_data((json.dumps(frame) + "\n").encode())

    def exit(self, code: int) -> None:
        self.returncode = code
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.exited.set()

    async def wait(self) -> int | None:
        await self.exited.wait()
        return self.returncode


def stub_cli_spawn(monkeypatch: pytest.MonkeyPatch, spawn: Callable[..., Awaitable[object]]) -> None:
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)


@contextmanager
def database_event(target, name, callback):
    event.listen(target, name, callback)
    try:
        yield
    finally:
        event.remove(target, name, callback)
