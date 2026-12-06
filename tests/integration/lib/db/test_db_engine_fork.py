"""fork 出的子进程能继续使用模块级 engine，且不误删父进程的测试主目录。"""

import asyncio
import atexit
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from lib.db import async_session_factory, close_db, set_default_database_access_guard

_REPO_ROOT = Path(__file__).resolve().parents[4]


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


@pytest.mark.skipif(not hasattr(os, "fork"), reason="平台无 fork")
def test_forked_child_can_query_bound_engine_without_conftest_and_under_held_state_lock(tmp_path: Path):
    """独立进程（无 pytest conftest）下：仅使用绑定引擎也会注册 fork 清池，且他线程持状态锁时 fork 不死锁。"""
    db_path = tmp_path / "bound-fork.db"
    script = f"""
import asyncio
import os
import signal
import threading
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
import lib.db.engine as engine_mod
from lib.db import async_session_factory, bind_runtime_database

async def _select_one() -> int:
    async with async_session_factory() as session:
        return (await session.execute(text("SELECT 1"))).scalar_one()

engine = create_async_engine("sqlite+aiosqlite:///{db_path}")
try:
    with bind_runtime_database(engine=engine):
        assert asyncio.run(_select_one()) == 1

        # 1) 仅绑定引擎（从未构造默认引擎）且无 conftest 回调时，fork 子进程能正常查询
        pid = os.fork()
        if pid == 0:
            signal.signal(signal.SIGALRM, lambda *_: os._exit(4))
            signal.setitimer(signal.ITIMER_REAL, 8)
            try:
                val = asyncio.run(_select_one())
            except BaseException:
                os._exit(3)
            os._exit(0 if val == 1 else 2)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0, f"bound fork exit={{os.waitstatus_to_exitcode(status)}}"

        # 2) 后台线程持有 _state_lock 期间执行 fork：经 before-fork 回调事件握手放行，
        #    确保进入 os.fork() 时锁仍由后台线程持有，且 _before_fork 确实等待其释放后再完成 fork。
        lock_acquired = threading.Event()
        release_lock = threading.Event()
        holder_saw_release = threading.Event()

        def _hold_state_lock() -> None:
            with engine_mod._state_lock:
                lock_acquired.set()
                assert release_lock.wait(timeout=5)
                holder_saw_release.set()

        def _release_on_fork() -> None:
            if not lock_acquired.is_set():
                return
            assert not holder_saw_release.is_set()
            release_lock.set()

        # Python 按后注册先执行（LIFO）顺序调用 before 回调：先放行持锁线程，紧接着由
        # engine_mod._before_fork() 等待并获取 _state_lock，再进入内核 fork。
        os.register_at_fork(before=_release_on_fork)

        holder = threading.Thread(target=_hold_state_lock)
        holder.start()
        assert lock_acquired.wait(timeout=5)
        pid2 = os.fork()
        if pid2 == 0:
            signal.signal(signal.SIGALRM, lambda *_: os._exit(4))
            signal.setitimer(signal.ITIMER_REAL, 8)
            try:
                if not holder_saw_release.is_set():
                    os._exit(5)
                val = asyncio.run(_select_one())
            except BaseException:
                os._exit(3)
            os._exit(0 if val == 1 else 2)
        holder.join(timeout=5)
        assert not holder.is_alive()
        _, status2 = os.waitpid(pid2, 0)
        assert os.waitstatus_to_exitcode(status2) == 0, f"contended fork exit={{os.waitstatus_to_exitcode(status2)}}"
finally:
    asyncio.run(engine.dispose())
"""
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env["PYTHON_DOTENV_DISABLED"] = "1"
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
