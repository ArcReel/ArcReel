"""单元层不启动子进程、不连接 SQLite、不占用端口。"""

import socket
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from typing import Never

import pytest


@pytest.fixture(autouse=True)
def isolate_unit_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(operation: str) -> Callable[..., Never]:
        def forbidden(*args: object, **kwargs: object) -> Never:
            pytest.fail(f"单元测试不能{operation}，请将真实协作用例移到 tests/integration/", pytrace=True)

        return forbidden

    monkeypatch.setattr(subprocess.Popen, "__init__", reject("启动子进程"))
    monkeypatch.setattr(sqlite3, "connect", reject("连接 SQLite"))
    monkeypatch.setattr(sqlite3.dbapi2, "connect", reject("连接 SQLite"))

    bind = socket.socket.bind

    def guard_bind(sock: socket.socket, address: object, /) -> None:
        # Windows 的 asyncio 用 socketpair 的 TCP 回退实现创建内部唤醒通道。
        # 只放行标准库这条调用链，业务协程绑定回环地址或端口 0 仍然失败。
        caller = sys._getframe(1)
        if (
            caller.f_code is getattr(socket.socketpair, "__code__", None)
            and caller.f_back is not None
            and caller.f_back.f_globals.get("__package__") == "asyncio"
        ):
            bind(sock, address)
            return
        pytest.fail("单元测试不能绑定端口，请将真实协作用例移到 tests/integration/")

    monkeypatch.setattr(socket.socket, "bind", guard_bind)
