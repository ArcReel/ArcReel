import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import event


class CliProcess:
    def __init__(self, argv: tuple[str, ...], *, account_email: str | None = None) -> None:
        self.argv = argv
        self.account_email = account_email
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
            response = {"subtype": "success", "request_id": frame["request_id"]}
            if frame["request"]["subtype"] == "initialize" and self.account_email:
                response["response"] = {"account": {"email": self.account_email}}
            self.emit(type="control_response", response=response)

    def emit(self, **frame: Any) -> None:
        self.stdout.feed_data((json.dumps(frame) + "\n").encode())

    def exit(self, code: int) -> None:
        self.returncode = code
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.exited.set()

    async def communicate(self) -> tuple[bytes, bytes]:
        await self.wait()
        return await self.stdout.read(), await self.stderr.read()

    async def wait(self) -> int | None:
        await self.exited.wait()
        return self.returncode


def oauth_cli_process(args: tuple[str, ...], *, email: str = "b@example.test") -> CliProcess:
    process = CliProcess(args)
    match args:
        case ("--version",):
            process.stdout.feed_data(b"2.1.337 (Claude Code)\n")
        case ("auth", "status", "--json"):
            process.emit(loggedIn=True, email=email)
        case ("auth", "login", "--claudeai"):
            process.stdout.feed_data(b"Login successful\n")
        case _:
            raise AssertionError(f"Unexpected OAuth CLI arguments: {args}")
    process.exit(0)
    return process


def set_effective_uid(monkeypatch: pytest.MonkeyPatch, uid: int | None) -> None:
    if uid is None:
        monkeypatch.delattr(os, "geteuid", raising=False)
    else:
        monkeypatch.setattr(os, "geteuid", lambda: uid, raising=False)


def stub_cli_spawn(monkeypatch: pytest.MonkeyPatch, spawn: Callable[..., Awaitable[object]]) -> None:
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)


@contextmanager
def database_event(target, name, callback):
    event.listen(target, name, callback)
    try:
        yield
    finally:
        event.remove(target, name, callback)
