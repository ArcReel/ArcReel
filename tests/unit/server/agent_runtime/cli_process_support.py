import asyncio
from collections.abc import Awaitable, Callable

import pytest


def stub_cli_spawn(monkeypatch: pytest.MonkeyPatch, spawn: Callable[..., Awaitable[object]]) -> None:
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
