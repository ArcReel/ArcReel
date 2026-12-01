"""fork 出的子进程能继续使用模块级 engine，且不误删父进程的测试主目录。"""

import asyncio
import atexit
import os
import signal
from pathlib import Path

import pytest
from sqlalchemy import text

from lib.db import async_session_factory, close_db, set_default_database_access_guard


async def _select_one() -> int:
    async with async_session_factory() as session:
        return (await session.execute(text("SELECT 1"))).scalar_one()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="平台无 fork")
def test_forked_child_can_query_module_level_engine_after_parent_used_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'fork.db'}")
    previous_guard = set_default_database_access_guard(None)
    asyncio.run(close_db())
    try:
        assert asyncio.run(_select_one()) == 1

        pid = os.fork()
        if pid == 0:  # pragma: no cover - 子进程
            # 挂起的查询连事件循环的收尾也一并挂住，故用 SIGALRM 直接退出而非抛异常。
            signal.signal(signal.SIGALRM, lambda *_: os._exit(4))
            signal.setitimer(signal.ITIMER_REAL, 10)
            try:
                value = asyncio.run(_select_one())
            except BaseException:
                os._exit(3)
            os._exit(0 if value == 1 else 2)

        reaped = False
        try:
            _, status = os.waitpid(pid, 0)
            reaped = True
        finally:
            # 父进程侧的期限由 pytest-timeout 的 SIGALRM 打断 ``waitpid`` 提供，子进程连
            # 自己的定时器都没跑到时也在这里被回收。
            if not reaped:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
    finally:
        asyncio.run(close_db())
        set_default_database_access_guard(previous_guard)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="平台无 fork")
def test_forked_child_running_atexit_handlers_keeps_shared_test_home_dir():
    home_dir = Path(os.environ["CLAUDE_CONFIG_DIR"]).parent
    assert home_dir.is_dir()

    pid = os.fork()
    if pid == 0:  # pragma: no cover - 子进程
        try:
            atexit._run_exitfuncs()
        except BaseException:
            os._exit(3)
        os._exit(0)

    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    assert home_dir.is_dir()
