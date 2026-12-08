"""Database package — ORM models, engine, and session factory."""

import logging

from lib.db.base import Base
from lib.db.engine import (
    AsyncSessionFactory,
    DefaultDatabaseAccessGuard,
    RuntimeDatabaseBinding,
    async_session_factory,
    bind_runtime_database,
    check_default_database_access,
    close_db,
    dispose_pool,
    get_async_engine,
    get_async_session,
    get_async_session_factory,
    get_database_url,
    get_runtime_database_binding,
    is_sqlite_backend,
    peek_sqlite_file_path_without_adoption,
    runtime_session_identity,
    safe_session_factory,
    set_default_database_access_guard,
    set_runtime_database,
)
from lib.db.migration_guard import (
    UnsupportedDatabaseUpgradeError,
    ensure_supported_migration_source,
    ensure_supported_sqlite_file_readonly,
    load_known_revisions,
)

_log = logging.getLogger(__name__)


async def init_db() -> None:
    """Run Alembic migrations to initialise / upgrade the database schema.

    Refuses pre-Alembic databases (existing application tables without a recorded
    ``alembic_version``) and databases stuck on unknown pre-v0.40.0 revisions
    before writing or stamping anything, guiding operators to upgrade to v0.40.0
    first.

    使用 Config() 空构造 + set_main_option 编程式调用 alembic，
    而非 Config("alembic.ini")，避免 env.py 的 fileConfig() 覆盖应用日志配置。

    升级前的 revision 由 env.py 在改写它之前记下（``lib.db.upgrade_source``），与命令行迁移同一条路径。
    """
    import asyncio
    from pathlib import Path

    from alembic.config import Config

    from alembic import command

    binding = get_runtime_database_binding()
    if binding is not None and binding.engine is None:
        raise ValueError(
            "init_db() requires a bound AsyncEngine when a runtime database binding is active; "
            "pass engine=... to bind_runtime_database()"
        )

    if binding is None:
        check_default_database_access("get_async_engine")

    project_root = Path(__file__).parent.parent.parent
    cfg = Config()
    cfg.set_main_option("script_location", str(project_root / "alembic"))
    known_revisions = await asyncio.to_thread(load_known_revisions, cfg)

    bound_url = binding.engine.url if binding is not None and binding.engine is not None else None
    if (
        bound_url is not None
        and bound_url.drivername.startswith("sqlite")
        and bound_url.database in (None, "", ":memory:")
    ):
        raise ValueError("init_db() requires a file-backed or networked database engine, not in-memory SQLite")

    def _preflight_sqlite() -> bool:
        sqlite_path = peek_sqlite_file_path_without_adoption(bound_url)
        if sqlite_path is None:
            return False
        ensure_supported_sqlite_file_readonly(sqlite_path, known_revisions)
        return True

    checked_sqlite = await asyncio.to_thread(_preflight_sqlite)

    engine = await asyncio.to_thread(get_async_engine)
    if engine.url.drivername.startswith("sqlite") and engine.url.database in (None, "", ":memory:"):
        raise ValueError("init_db() requires a file-backed or networked database engine, not in-memory SQLite")
    migration_url = engine.url.render_as_string(hide_password=False)
    cfg.attributes["database_url"] = migration_url

    if not checked_sqlite:
        async with engine.connect() as conn:
            await conn.run_sync(ensure_supported_migration_source, known_revisions)

    def _run_alembic() -> None:
        command.upgrade(cfg, "head")

    await asyncio.to_thread(_run_alembic)
    _log.info("Database schema is up to date")


__all__ = [
    "AsyncSessionFactory",
    "Base",
    "DefaultDatabaseAccessGuard",
    "RuntimeDatabaseBinding",
    "UnsupportedDatabaseUpgradeError",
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
