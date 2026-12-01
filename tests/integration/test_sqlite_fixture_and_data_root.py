"""文件 SQLite 测试模板、标准连接池与惰性隔离数据根的契约测试。

保护三项关键不变量：
- ``isolated_data_root`` 仅在 ``ARCREEL_DATA_DIR`` 写入每例独占路径，未触达 ``app_data_dir()``
  时不建物理目录，首次访问时由生产逻辑按需创建；
- 文件 SQLite 测试夹具使用对齐生产的标准异步队列连接池与 ``PRAGMA synchronous=OFF``，
  多任务并发会话仍各自持有独立连接；
- ``concurrent_session_factory`` 在 ``DATABASE_URL`` 指向 PostgreSQL 时先完成方言分流，
  不复制 SQLite 模板文件。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import pool, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.infra.app_data_dir import app_data_dir

_REPO_ROOT = Path(__file__).resolve().parents[2]


async def _assert_independent_concurrent_connections(factory: async_sessionmaker[AsyncSession]) -> None:
    """两个并发任务同时持有会话时各自拿到独立连接，且写事务未提交前另一会话可正常查询。"""
    a_holding = asyncio.Event()
    b_checked = asyncio.Event()
    raw_conns: dict[str, object] = {}

    async def holder() -> None:
        async with factory() as session:
            conn = await session.connection()
            raw_conns["a"] = (await conn.get_raw_connection()).driver_connection
            await session.execute(
                text(
                    "INSERT INTO users (id, username, role, is_active, created_at, updated_at) "
                    "VALUES ('concurrent-probe', 'concurrent-probe', 'user', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
            a_holding.set()
            await b_checked.wait()
            await session.commit()

    async def reader() -> int:
        await a_holding.wait()
        try:
            async with factory() as session:
                conn = await session.connection()
                raw_conns["b"] = (await conn.get_raw_connection()).driver_connection
                result = await session.execute(text("SELECT COUNT(*) FROM users WHERE id = 'concurrent-probe'"))
                return int(result.scalar_one())
        finally:
            b_checked.set()

    _, visible_before_commit = await asyncio.gather(holder(), reader())
    assert raw_conns["a"] is not raw_conns["b"]
    assert visible_before_commit == 0

    async with factory() as session:
        visible_after_commit = int(
            (await session.execute(text("SELECT COUNT(*) FROM users WHERE id = 'concurrent-probe'"))).scalar_one()
        )
    assert visible_after_commit == 1


def test_isolated_data_root_is_lazy_until_app_data_dir_is_called(tmp_path_factory: pytest.TempPathFactory) -> None:
    configured = Path(os.environ["ARCREEL_DATA_DIR"])
    assert configured.is_relative_to(tmp_path_factory.getbasetemp())
    assert not configured.exists()

    resolved = app_data_dir()
    assert resolved == configured.resolve()
    assert resolved.is_dir()


@pytest.mark.sqlite_only
async def test_file_sqlite_fixture_uses_queue_pool_synchronous_off_and_independent_connections(
    file_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    engine = file_session_factory.kw["bind"]
    assert engine.dialect.name == "sqlite"
    assert isinstance(engine.sync_engine.pool, pool.AsyncAdaptedQueuePool)

    async with file_session_factory() as session:
        journal_mode = str((await session.execute(text("PRAGMA journal_mode"))).scalar_one()).lower()
        synchronous = int((await session.execute(text("PRAGMA synchronous"))).scalar_one())
    assert journal_mode == "wal"
    assert synchronous == 0

    await _assert_independent_concurrent_connections(file_session_factory)


async def test_concurrent_session_factory_respects_dialect_and_independent_connections(
    concurrent_session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    engine = concurrent_session_factory.kw["bind"]
    if os.environ.get("DATABASE_URL", "").startswith("postgresql+asyncpg://"):
        assert engine.dialect.name == "postgresql"
        assert not (tmp_path / "concurrency-aware.db").exists()
    else:
        assert engine.dialect.name == "sqlite"
        assert (tmp_path / "concurrency-aware.db").is_file()
        assert isinstance(engine.sync_engine.pool, pool.AsyncAdaptedQueuePool)

    await _assert_independent_concurrent_connections(concurrent_session_factory)


def test_isolated_data_root_cleans_up_on_pass_and_preserves_on_teardown_failure(tmp_path: Path) -> None:
    basetemp = tmp_path / "data-root-retention-basetemp"
    probe_file = tmp_path / "test_data_root_retention_probe.py"
    probe_file.write_text(
        """from __future__ import annotations

import pytest

from lib.infra.app_data_dir import app_data_dir


@pytest.fixture
def failing_teardown():
    yield
    raise RuntimeError("teardown boom")


@pytest.mark.integration
def test_passing_case_removes_data_root() -> None:
    root = app_data_dir()
    (root / "passed.txt").write_text("ok", encoding="utf-8")


@pytest.mark.integration
def test_teardown_failure_keeps_data_root(failing_teardown: None) -> None:
    root = app_data_dir()
    (root / "teardown-failed.txt").write_text("keep", encoding="utf-8")
""",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "ARCREEL_DATA_DIR"}
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-c",
            str(_REPO_ROOT / "pyproject.toml"),
            "-p",
            "no:cacheprovider",
            "-p",
            "tests.conftest",
            f"--basetemp={basetemp}",
            str(probe_file),
        ],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )

    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert "ERROR at teardown of test_teardown_failure_keeps_data_root" in completed.stdout, (
        completed.stdout + completed.stderr
    )
    assert not list(basetemp.rglob("passed.txt"))
    preserved = list(basetemp.rglob("teardown-failed.txt"))
    assert len(preserved) == 1, completed.stdout + completed.stderr


def test_concurrent_session_factory_routes_postgresql_before_copying_sqlite_template(tmp_path: Path) -> None:
    basetemp = tmp_path / "pg-route-basetemp"
    env = {k: v for k, v in os.environ.items() if k != "ARCREEL_TEST_OWNED_DB"}
    env["DATABASE_URL"] = "postgresql+asyncpg://127.0.0.1:1/arcreel"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"--basetemp={basetemp}",
            f"{Path(__file__).relative_to(_REPO_ROOT)}::test_concurrent_session_factory_respects_dialect_and_independent_connections",
        ],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )

    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert (
        "ERROR at setup of test_concurrent_session_factory_respects_dialect_and_independent_connections"
        in completed.stdout
    ), completed.stdout + completed.stderr
    assert not list(basetemp.rglob("concurrency-aware.db"))
    combined = (completed.stdout + completed.stderr).lower()
    assert "asyncpg" in combined, completed.stdout + completed.stderr
    assert "connectionrefusederror" in combined or "connection refused" in combined, completed.stdout + completed.stderr
