"""Database package — ORM models, engine, and session factory."""

import logging

from lib.db.base import Base
from lib.db.engine import (
    AsyncSessionFactory,
    DefaultDatabaseAccessGuard,
    RuntimeDatabaseBinding,
    async_session_factory,
    bind_runtime_database,
    close_db,
    dispose_pool,
    get_async_engine,
    get_async_session,
    get_async_session_factory,
    get_database_url,
    get_runtime_database_binding,
    is_sqlite_backend,
    runtime_session_identity,
    safe_session_factory,
    set_default_database_access_guard,
    set_runtime_database,
)

_log = logging.getLogger(__name__)


async def init_db() -> None:
    """Run Alembic migrations to initialise / upgrade the database schema.

    Handles the transition from create_all to Alembic: if tables already exist
    but no alembic_version table is present, stamps the current head revision
    before running upgrade so existing databases migrate smoothly.

    使用 Config() 空构造 + set_main_option 编程式调用 alembic，
    而非 Config("alembic.ini")，避免 env.py 的 fileConfig() 覆盖应用日志配置。

    升级前的 revision 由 env.py 在改写它之前记下（``lib.db.upgrade_source``），与命令行迁移同一条路径。
    """
    import asyncio
    from pathlib import Path

    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy import text

    binding = get_runtime_database_binding()
    if binding is not None and binding.engine is None:
        raise ValueError(
            "init_db() requires a bound AsyncEngine when a runtime database binding is active; "
            "pass engine=... to bind_runtime_database()"
        )

    engine = await asyncio.to_thread(get_async_engine)
    if engine.url.drivername.startswith("sqlite") and engine.url.database in (None, "", ":memory:"):
        raise ValueError("init_db() requires a file-backed or networked database engine, not in-memory SQLite")
    migration_url = engine.url.render_as_string(hide_password=False)
    async with engine.connect() as conn:
        tables = await conn.run_sync(lambda c: sa_inspect(c).get_table_names())
        has_app_tables = any(t in tables for t in ("tasks", "agent_sessions", "api_calls"))
        has_version = False
        if "alembic_version" in tables:
            row = (await conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))).first()
            has_version = row is not None

    need_stamp = has_app_tables and not has_version

    from alembic.config import Config

    from alembic import command

    def _run_alembic():
        project_root = Path(__file__).parent.parent.parent
        cfg = Config()
        cfg.set_main_option("script_location", str(project_root / "alembic"))
        cfg.attributes["database_url"] = migration_url
        if need_stamp:
            from alembic.script import ScriptDirectory

            base = ScriptDirectory.from_config(cfg).get_base()
            if base is None:
                raise RuntimeError("No base revision found in alembic migrations")
            _log.info("Detected pre-Alembic database, stamping base revision %s", base)
            command.stamp(cfg, base)
        command.upgrade(cfg, "head")

    await asyncio.to_thread(_run_alembic)
    _log.info("Database schema is up to date")


__all__ = [
    "AsyncSessionFactory",
    "Base",
    "DefaultDatabaseAccessGuard",
    "RuntimeDatabaseBinding",
    "async_session_factory",
    "bind_runtime_database",
    "close_db",
    "dispose_pool",
    "get_async_engine",
    "get_async_session",
    "get_async_session_factory",
    "get_database_url",
    "get_runtime_database_binding",
    "init_db",
    "is_sqlite_backend",
    "runtime_session_identity",
    "safe_session_factory",
    "set_default_database_access_guard",
    "set_runtime_database",
]
