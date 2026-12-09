"""运行时数据库引擎惰性生命周期、清理所有权与单点绑定契约测试。"""

import asyncio
import concurrent.futures
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import event, text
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
from lib.db.engine import register_sqlite_functions
from lib.infra.api_errors import NotFoundError
from lib.infra.app_data_dir import AppDataDirStore, set_app_data_dir_store
from server.http.error_handlers import register_error_handlers

_REPO_ROOT = Path(__file__).resolve().parents[4]


def _clean_subprocess_env(data_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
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
    disposed_a: list[object] = []

    @event.listens_for(engine_a.sync_engine, "engine_disposed")
    def _record_dispose(sync_engine) -> None:
        disposed_a.append(sync_engine)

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
            assert disposed_a == []
            assert await _read_via_async_factory() == "from-a"
    finally:
        await engine_a.dispose()
        await engine_b.dispose()
    assert len(disposed_a) == 1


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
    set_app_data_dir_store(AppDataDirStore(data_root))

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
    set_app_data_dir_store(AppDataDirStore(data_root))

    previous_guard = set_default_database_access_guard(None)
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
        set_default_database_access_guard(previous_guard)


async def test_session_unbound_guard_penetrates_real_error_handler_and_never_touches_pg_env(
    monkeypatch: pytest.MonkeyPatch,
):
    """测试会话默认未绑定守卫经真实异常处理器路径穿透 except Exception，且不连向环境中的 PG 地址。"""
    pg_url = "postgresql+asyncpg://127.0.0.1:1/arcreel"
    monkeypatch.setenv("DATABASE_URL", pg_url)
    assert get_database_url() == pg_url
    assert is_sqlite_backend() is False

    app = FastAPI()
    register_error_handlers(app)

    @app.get("/missing-segment")
    async def _missing_segment() -> None:
        raise NotFoundError("segment_not_found", id="E1S01")

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        with pytest.raises(pytest.fail.Exception, match="Unbound default database access"):
            await client.get("/missing-segment")


@pytest.mark.usefixtures("app_lifespan_stubs")
async def test_real_lifespan_startup_request_shutdown_share_single_isolated_db_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """真实 lifespan 启动迁移、HTTP 读写请求与关停操作同一独占库，不触发事件循环阻塞。"""
    import server.app as app_module

    db_path = tmp_path / "lifespan.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(app_module.app, "state", SimpleNamespace())

    engine = create_async_engine(url)

    @event.listens_for(engine.sync_engine, "connect")
    def _configure_sqlite(dbapi_conn, _record):
        register_sqlite_functions(dbapi_conn)
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    try:
        with bind_runtime_database(engine=engine):
            async with app_module.lifespan(app_module.app):
                assert db_path.is_file()
                async with async_session_factory() as session:
                    revision = (await session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
                    assert revision
                    seeded_sources = (await session.execute(text("SELECT COUNT(*) FROM market_source"))).scalar_one()
                    assert seeded_sources >= 1

                async with httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app_module.app), base_url="http://test"
                ) as client:
                    sources_resp = await client.get("/api/v1/market/sources")
                    assert sources_resp.status_code == 200, sources_resp.text
                    assert len(sources_resp.json()["sources"]) == seeded_sources

                    patch_resp = await client.patch(
                        "/api/v1/system/config",
                        json={"video_generate_audio": False},
                    )
                    assert patch_resp.status_code == 200, patch_resp.text

                async with async_session_factory() as session:
                    persisted = (
                        await session.execute(
                            text("SELECT value FROM system_setting WHERE key = 'video_generate_audio'")
                        )
                    ).scalar_one()
                    assert persisted == "false"

            async with async_session_factory() as session:
                after_shutdown = (
                    await session.execute(text("SELECT value FROM system_setting WHERE key = 'video_generate_audio'"))
                ).scalar_one()
                assert after_shutdown == "false"

        assert not (Path(os.environ["ARCREEL_DATA_DIR"]) / "arcreel.db").exists()
    finally:
        await engine.dispose()


async def test_init_db_migrates_bound_engine_without_touching_env_database_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """绑定运行时引擎 A 而 DATABASE_URL 指向 B 时，init_db 探测与迁移均只作用于 A，不触碰 B。"""
    bound_db = tmp_path / "bound.db"
    env_db = tmp_path / "env-other.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{env_db}")

    bound_engine = create_async_engine(f"sqlite+aiosqlite:///{bound_db}")
    try:
        with bind_runtime_database(engine=bound_engine):
            await init_db()
            async with async_session_factory() as session:
                revision = (await session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
                assert revision
        assert bound_db.is_file()
        assert not env_db.exists()
    finally:
        await bound_engine.dispose()


async def test_init_db_rejects_session_factory_only_binding_without_touching_default_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """仅绑定 session_factory（未绑定 engine）时，init_db 立即报错，不回退迁移默认库。"""
    env_db = tmp_path / "should-not-exist.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{env_db}")

    bound_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    bound_factory = async_sessionmaker(bound_engine, expire_on_commit=False)
    previous_guard = set_default_database_access_guard(None)
    await close_db()
    try:
        with bind_runtime_database(session_factory=bound_factory), pytest.raises(ValueError, match="bound AsyncEngine"):
            await init_db()
        assert not env_db.exists()
    finally:
        await close_db()
        set_default_database_access_guard(previous_guard)
        await bound_engine.dispose()


def test_pure_unit_test_runs_without_creating_temp_db_or_running_premigration(tmp_path: Path):
    """未触库单元测试在存活期间不伪造临时数据库目录、不设 DATABASE_URL，也不触发全局 Alembic 预迁移。"""
    clean_tmp = tmp_path / "clean-tmp"
    basetemp = tmp_path / "basetemp"
    plugin_dir = tmp_path / "probe-plugins"
    probe_marker = tmp_path / "probe-ran.txt"
    clean_tmp.mkdir()
    plugin_dir.mkdir()
    (plugin_dir / "probe_no_db.py").write_text(
        f"""
import os
import sys
from pathlib import Path

def pytest_runtest_call(item):
    del item
    tmp_root = Path({str(clean_tmp)!r})
    base_root = Path({str(basetemp)!r})
    assert "DATABASE_URL" not in os.environ, f"unexpected DATABASE_URL={{os.environ.get('DATABASE_URL')!r}}"
    assert "alembic.command" not in sys.modules, "unexpected alembic premigration during pure unit test"
    assert not list(tmp_root.glob("arcreel-test-db-*")), list(tmp_root.glob("arcreel-test-db-*"))
    assert not list(tmp_root.rglob("*.db")), list(tmp_root.rglob("*.db"))
    assert not list(tmp_root.rglob("*.sqlite*")), list(tmp_root.rglob("*.sqlite*"))
    assert not list(base_root.rglob("*.db")), list(base_root.rglob("*.db"))
    assert not list(base_root.rglob("*.sqlite*")), list(base_root.rglob("*.sqlite*"))
    Path({str(probe_marker)!r}).write_text("ok", encoding="utf-8")
""",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env.pop("ARCREEL_DATA_DIR", None)
    env["TMPDIR"] = str(clean_tmp)
    env["TEMP"] = str(clean_tmp)
    env["TMP"] = str(clean_tmp)
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{plugin_dir}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else str(plugin_dir)

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "probe_no_db",
            f"--basetemp={basetemp}",
            "tests/unit/lib/infra/test_app_data_dir.py",
        ],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert probe_marker.read_text(encoding="utf-8") == "ok"
    assert not list(clean_tmp.glob("arcreel-test-db-*"))
    assert not list(clean_tmp.rglob("*.db"))
    assert not list(clean_tmp.rglob("*.sqlite*"))
    assert not list(basetemp.rglob("*.db"))
    assert not list(basetemp.rglob("*.sqlite*"))
