"""Alembic environment configuration.

Supports async engines (aiosqlite / asyncpg) by using run_sync().
The database URL is read from the DATABASE_URL environment variable via
lib.db.engine.get_database_url(), falling back to SQLite in projects/arcreel.db.
"""

import asyncio
from logging.config import fileConfig

from alembic.util import CommandError
from sqlalchemy import DateTime, String, event, pool
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from lib.db.base import Base
from lib.db.engine import get_database_url, peek_sqlite_target_without_adoption
from lib.db.migration_guard import (
    UnsupportedDatabaseUpgradeError,
    ensure_supported_migration_source,
    ensure_supported_sqlite_file_readonly,
    load_known_revisions,
)
from lib.db.models import register_models as register_db_models
from lib.db.upgrade_source import SourceRecorder

register_db_models()

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (no DB connection required).

    不支持：生成的脚本在别处执行，改写 revision 之前没法记下升级前的版本（``lib.db.upgrade_source``），
    升级固化会把旧库当成新版本。
    """
    raise CommandError(
        "离线模式（--sql）不受支持：生成的 SQL 改写 revision 前无法记录升级前的版本。请直接对数据库执行 alembic upgrade。"
    )


def _compare_type(context, inspected_column, metadata_column, inspected_type, metadata_type):
    """Suppress VARCHAR ↔ DateTime drift on SQLite.

    We intentionally keep datetime columns as VARCHAR in SQLite DDL to avoid
    Alembic batch_alter_table's CAST truncation bug (see b942e8c5d545).
    SQLAlchemy handles str↔datetime conversion at the Python level.
    """
    if context.dialect.name == "sqlite":
        if isinstance(inspected_type, String) and isinstance(metadata_type, DateTime):
            return False
        if isinstance(inspected_type, DateTime) and isinstance(metadata_type, String):
            return False
    return None


def do_run_migrations(connection, known_revisions: frozenset[str]) -> None:
    try:
        ensure_supported_migration_source(connection, known_revisions)
    except UnsupportedDatabaseUpgradeError as exc:
        raise CommandError(str(exc)) from exc
    source = SourceRecorder(connection)
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
        transaction_per_migration=True,
        transactional_ddl=True,
        compare_type=_compare_type,
        on_version_apply=source.after_step,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations(known_revisions: frozenset[str]) -> None:
    """Run migrations using an async engine."""
    explicit_url = config.attributes.get("database_url")
    sqlite_target = peek_sqlite_target_without_adoption(explicit_url)
    if sqlite_target is not None and not sqlite_target.is_memory and sqlite_target.path is not None:
        try:
            ensure_supported_sqlite_file_readonly(sqlite_target.path, known_revisions, wal_path=sqlite_target.wal_path)
        except UnsupportedDatabaseUpgradeError as exc:
            raise CommandError(str(exc)) from exc

    url = explicit_url or get_database_url()
    connectable = create_async_engine(url, poolclass=pool.NullPool, hide_parameters=True)
    if connectable.url.drivername.startswith("sqlite"):

        @event.listens_for(connectable.sync_engine, "connect")
        def _disable_sqlite_implicit_tx(dbapi_connection, _connection_record) -> None:
            dbapi_connection.isolation_level = None

        @event.listens_for(connectable.sync_engine, "begin")
        def _emit_sqlite_begin(conn) -> None:
            conn.exec_driver_sql("BEGIN")

    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations, known_revisions)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    known_revisions = load_known_revisions(config)
    asyncio.run(run_async_migrations(known_revisions))


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
