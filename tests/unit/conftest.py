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
    # Windows 的 asyncio 会为内部唤醒通道绑定本地端口，端口边界统一由 Linux 单元作业检查。
    if sys.platform != "win32":
        monkeypatch.setattr(socket.socket, "bind", reject("绑定端口"))
