"""运行时数据库引擎惰性生命周期、清理所有权与单点绑定契约测试。"""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.db import (
    async_session_factory,
    bind_runtime_database,
    close_db,
    dispose_pool,
    get_async_engine,
    get_async_session,
    get_database_url,
    init_db,
    is_sqlite_backend,
    runtime_session_identity,
    safe_session_factory,
    set_default_database_access_guard,
)
from lib.infra.app_data_dir import reset_for_tests

_REPO_ROOT = Path(__file__).resolve().parents[4]


def _clean_subprocess_env(data_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env.pop("ARCREEL_TEST_OWNED_DB", None)
    env["ARCREEL_DATA_DIR"] = str(data_dir)
    env["PYTHON_DOTENV_DISABLED"] = "1"
    return env


def test_cold_import_and_uninitialized_cleanup_have_no_db_side_effects(tmp_path: Path):
    """冷子进程导入 lib.db.engine / lib.db 并调用未初始化清理，不建目录、不改名旧库、不触守卫。"""
    missing_dir = tmp_path / "never-created-data-root"
    script_missing = """
import asyncio
from pathlib import Path
import lib.db.engine as engine_mod
import lib.db as db_mod

triggered = []
engine_mod.set_default_database_access_guard(lambda caller: triggered.append(caller))
engine_mod.dispose_pool()
engine_mod.dispose_pool(close=False)
asyncio.run(db_mod.close_db())
_ = engine_mod.runtime_session_identity()
assert triggered == [], f"unexpected guard calls: {triggered}"
"""
    res_missing = subprocess.run(
        [sys.executable, "-c", script_missing],
        cwd=_REPO_ROOT,
        env=_clean_subprocess_env(missing_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_missing.returncode == 0, res_missing.stderr
    assert not missing_dir.exists()

    legacy_dir = tmp_path / "legacy-data-root"
    legacy_dir.mkdir()
    for suffix in ("", "-wal", "-shm"):
        (legacy_dir / f".arcreel.db{suffix}").write_bytes(f"legacy{suffix}".encode())

    res_legacy = subprocess.run(
        [sys.executable, "-c", script_missing],
        cwd=_REPO_ROOT,
        env=_clean_subprocess_env(legacy_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_legacy.returncode == 0, res_legacy.stderr
    assert sorted(p.name for p in legacy_dir.iterdir()) == [".arcreel.db", ".arcreel.db-shm", ".arcreel.db-wal"]


async def test_runtime_binding_propagates_across_entries_and_bare_threads_with_caller_ownership(tmp_path: Path):
    """单点绑定覆盖所有会话入口与裸线程池，且 dispose_pool/close_db 不释放调用方借入的引擎。"""
    engine_a = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'a.db'}")
    engine_b = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'b.db'}")
    factory_a = async_sessionmaker(engine_a, expire_on_commit=False)
    factory_b = async_sessionmaker(engine_b, expire_on_commit=False)
    try:
        async with engine_a.begin() as conn:
            await conn.execute(text("CREATE TABLE marker (val TEXT)"))
            await conn.execute(text("INSERT INTO marker VALUES ('from-a')"))
        async with engine_b.begin() as conn:
            await conn.execute(text("CREATE TABLE marker (val TEXT)"))
            await conn.execute(text("INSERT INTO marker VALUES ('from-b')"))

        async def _read_via_async_factory() -> str:
            async with async_session_factory() as session:
                return (await session.execute(text("SELECT val FROM marker"))).scalar_one()

        async def _read_via_safe_factory() -> str:
            async with safe_session_factory() as session:
                return (await session.execute(text("SELECT val FROM marker"))).scalar_one()

        async def _read_via_depends() -> str:
            gen = get_async_session()
            session = await anext(gen)
            try:
                return (await session.execute(text("SELECT val FROM marker"))).scalar_one()
            finally:
                await gen.aclose()

        with bind_runtime_database(engine=engine_a, session_factory=factory_a):
            id_a = runtime_session_identity()
            assert get_async_engine() is engine_a
            assert await _read_via_async_factory() == "from-a"
            assert await _read_via_safe_factory() == "from-a"
            assert await _read_via_depends() == "from-a"

            def _run_in_worker_thread() -> tuple[object, str]:
                return get_async_engine(), asyncio.run(_read_via_safe_factory())

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                worker_engine, worker_value = pool.submit(_run_in_worker_thread).result()
            assert worker_engine is engine_a
            assert worker_value == "from-a"

            with bind_runtime_database(engine=engine_b, session_factory=factory_b):
                assert runtime_session_identity() != id_a
                assert get_async_engine() is engine_b
                assert await _read_via_async_factory() == "from-b"

            assert runtime_session_identity() == id_a
            assert get_async_engine() is engine_a

            dispose_pool()
            await close_db()
            assert await _read_via_async_factory() == "from-a"
    finally:
        await engine_a.dispose()
        await engine_b.dispose()


async def test_default_access_guard_blocks_unbound_access_without_blocking_url_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """未绑定默认触库守卫拦截引擎与会话工厂首次获取（可穿透 except Exception），但不阻断 get_database_url。"""

    class _UnboundGuardTriggered(BaseException):
        pass

    data_root = tmp_path / "guarded-data"
    data_root.mkdir()
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    reset_for_tests()

    def _guard(caller: str) -> None:
        raise _UnboundGuardTriggered(caller)

    previous_guard = set_default_database_access_guard(_guard)
    try:
        assert get_database_url() == f"sqlite+aiosqlite:///{data_root.resolve() / 'arcreel.db'}"
        assert is_sqlite_backend() is True

        with pytest.raises(_UnboundGuardTriggered, match="get_async_engine"):
            get_async_engine()
        with pytest.raises(_UnboundGuardTriggered, match="async_session_factory"):
            async_session_factory()
        with pytest.raises(_UnboundGuardTriggered, match="async_session_factory"):
            safe_session_factory()
        with pytest.raises(_UnboundGuardTriggered, match="get_async_engine"):
            await init_db()

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            with bind_runtime_database(engine=engine):
                async with async_session_factory() as session:
                    assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
        finally:
            await engine.dispose()
    finally:
        set_default_database_access_guard(previous_guard)


async def test_init_db_adopts_legacy_sqlite_and_warms_default_engine_without_blocking_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """init_db 在可阻塞上下文内完成默认库解析、旧库改名与迁移，不触发事件循环阻塞守卫。"""
    data_root = tmp_path / "startup-data"
    data_root.mkdir()
    legacy_path = data_root / ".arcreel.db"
    conn = sqlite3.connect(legacy_path)
    try:
        conn.execute("CREATE TABLE legacy_marker (tag TEXT)")
        conn.execute("INSERT INTO legacy_marker VALUES ('adopted')")
        conn.commit()
    finally:
        conn.close()

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    reset_for_tests()

    await close_db()
    try:
        await init_db()
        assert not legacy_path.exists()
        assert (data_root / "arcreel.db").is_file()

        async with async_session_factory() as session:
            assert (await session.execute(text("SELECT tag FROM legacy_marker"))).scalar_one() == "adopted"
            revision = (await session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert revision
    finally:
        await close_db()
