"""升级前的 revision 在 Alembic 改写它之前记下，迁移从哪里发起都一样。

部署时可以先在命令行执行 ``alembic upgrade head`` 再启动应用，也可以让应用启动时迁移。迁移后库里只剩新 revision，
来源若只在应用启动时记，先跑命令行的实例就会被当成新版本。

用例在真实数据库上跑真实的迁移入口：本地是 SQLite 文件库；``DATABASE_URL`` 指向 PostgreSQL 时（postgres-compat
job）每个用例另建一个空库。故障用数据库触发器在写入处注入。
"""

import asyncio
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, event, make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from lib.config import pre_upgrade_recommendations
from lib.config.repository import SystemSettingRepository
from lib.db import init_db, upgrade_source
from lib.db.repositories.credential_repository import CredentialRepository
from tests.fakes import bind_session_factory

pytestmark = pytest.mark.uses_db

_ROOT = Path(__file__).resolve().parents[5]

V040_BASELINE_REVISION = "e9a1c3f4d812"
_FAILING = "test_source_write_fails"


@dataclass(frozen=True)
class _Database:
    sessions: async_sessionmaker[AsyncSession]
    postgres: bool


@pytest.fixture
async def database(tmp_path, monkeypatch):
    """本用例独占的空库，迁移入口（命令行、``init_db``）与用例读写的都是它。"""
    configured = os.environ.get("DATABASE_URL", "")
    admin = None
    name = f"upgrade_source_{uuid.uuid4().hex[:12]}"
    if configured.startswith("postgresql"):
        admin = create_async_engine(configured, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
        url = make_url(configured).set(database=name).render_as_string(hide_password=False)
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'upgrade.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    bind_session_factory(monkeypatch, sessions, engine=engine)
    yield _Database(sessions, postgres=admin is not None)
    await engine.dispose()
    if admin is not None:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        await admin.dispose()


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """部署文档里的命令行迁移：``alembic`` 读仓库根目录的 alembic.ini，库由 ``DATABASE_URL`` 指定。"""
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=_ROOT, env=os.environ.copy(), capture_output=True, text=True
    )


async def _cli_upgrade() -> None:
    result = await asyncio.to_thread(_cli, "upgrade", "head")
    assert result.returncode == 0, result.stderr


async def _v040_instance(db: _Database) -> None:
    """停在 v0.40.0 基线（``e9a1c3f4d812``）的存量实例：清除首次建库来源记录以模拟真实存量库升级。"""
    cfg = Config()
    cfg.set_main_option("script_location", str(_ROOT / "alembic"))
    await asyncio.to_thread(command.upgrade, cfg, V040_BASELINE_REVISION)
    async with db.sessions() as session:
        await session.execute(
            text("DELETE FROM system_setting WHERE key = :key"), {"key": upgrade_source.SOURCE_SETTING_KEY}
        )
        await session.commit()


async def _revision(db: _Database) -> str | None:
    async with db.sessions() as session:
        has_table = await session.run_sync(
            lambda sync: sync.connection().dialect.has_table(sync.connection(), "alembic_version")
        )
        if not has_table:
            return None
        return (await session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one_or_none()


async def _source(db: _Database) -> upgrade_source.Source:
    async with db.sessions() as session:
        return upgrade_source.parse(await SystemSettingRepository(session).get(upgrade_source.SOURCE_SETTING_KEY, ""))


async def _fail_writes(db: _Database, table: str, event_name: str, condition: str) -> None:
    """``table`` 上满足 ``condition`` 的写入一律失败，模拟一次写库故障。"""
    async with db.sessions() as session:
        if db.postgres:
            await session.execute(
                text(
                    f"CREATE FUNCTION {_FAILING}() RETURNS trigger LANGUAGE plpgsql AS "
                    "'BEGIN RAISE EXCEPTION ''write failed''; END'"
                )
            )
            await session.execute(
                text(
                    f"CREATE TRIGGER {_FAILING} BEFORE {event_name} ON {table} FOR EACH ROW "
                    f"WHEN ({condition}) EXECUTE FUNCTION {_FAILING}()"
                )
            )
        else:
            await session.execute(
                text(
                    f"CREATE TRIGGER {_FAILING} BEFORE {event_name} ON {table} WHEN {condition} "
                    "BEGIN SELECT RAISE(ABORT, 'write failed'); END"
                )
            )
        await session.commit()


async def _restore_writes(db: _Database, table: str) -> None:
    async with db.sessions() as session:
        await session.execute(text(f"DROP TRIGGER {_FAILING}" + (f" ON {table}" if db.postgres else "")))
        await session.commit()


_SOURCE_WRITE = f"NEW.key = '{upgrade_source.SOURCE_SETTING_KEY}'"


@pytest.mark.parametrize("entry", ["command-line", "init_db"])
async def test_migrating_before_the_first_start_keeps_the_pre_upgrade_revision(entry, database):
    """先在命令行（或直接调用 ``init_db``）迁移存量 v0.40.0 库再重复启动：来源记录保持 ``e9a1c3f4d812`` 不变。"""
    await _v040_instance(database)

    if entry == "command-line":
        await _cli_upgrade()
    else:
        await init_db()

    assert await _source(database) == upgrade_source.Source(known=True, revision=V040_BASELINE_REVISION)
    await init_db()
    await _cli_upgrade()
    assert await _source(database) == upgrade_source.Source(known=True, revision=V040_BASELINE_REVISION)


async def test_a_failed_source_record_stops_before_the_revision_changes(database):
    """记不下来源就不迁移：库里仍是 v0.40.0 基线 revision，修复后重试照常记下并完成升级。"""
    await _v040_instance(database)
    await _fail_writes(database, "system_setting", "INSERT", _SOURCE_WRITE)

    result = await asyncio.to_thread(_cli, "upgrade", "head")

    assert result.returncode != 0
    assert "write failed" in result.stderr
    assert await _revision(database) == V040_BASELINE_REVISION
    await _restore_writes(database, "system_setting")
    await _cli_upgrade()
    assert await _source(database) == upgrade_source.Source(known=True, revision=V040_BASELINE_REVISION)


async def test_a_fresh_database_records_null_source_and_uses_current_recommendations(database):
    """全新的库在建出 ``system_setting`` 那一步记为全新安装（``revision=None``），启动算当前目录推荐。"""
    await _cli_upgrade()

    assert await _source(database) == upgrade_source.Source(known=True, revision=None)
    await init_db()
    async with database.sessions() as session:
        await CredentialRepository(session).create(provider="ark", name="主 Key", api_key="TEST-ark")
        await session.commit()
        table = await pre_upgrade_recommendations.capture(session)
    assert table.auto_pick("image").kind == "builtin"


async def test_a_failure_after_the_settings_table_is_created_keeps_the_revision_it_started_from(
    database, migration_revisions
):
    """基线建表步已提交、下一步失败：库停在 ``e9a1c3f4d812``，记下的仍是迁移开始时的 ``None``，重试不会改写它。"""
    _, baseline = migration_revisions("f9c4e2a1b803_*.py")
    assert baseline == V040_BASELINE_REVISION

    def fail_next_step_ddl(connection, cursor, statement, parameters, context, executemany):
        del connection, cursor, parameters, context, executemany
        if "ALTER TABLE batches" in statement:
            raise OSError("simulated failure on next migration step")

    event.listen(Engine, "before_cursor_execute", fail_next_step_ddl)
    try:
        with pytest.raises(OSError, match="simulated failure on next migration step"):
            await init_db()
    finally:
        event.remove(Engine, "before_cursor_execute", fail_next_step_ddl)

    assert await _revision(database) == V040_BASELINE_REVISION
    assert await _source(database) == upgrade_source.Source(known=True, revision=None)
    await init_db()
    assert await _source(database) == upgrade_source.Source(known=True, revision=None)


def test_offline_migrations_are_refused():
    """离线模式生成的 SQL 在别处执行，改写 revision 前记不了来源：直接拒绝，不输出改写 revision 的语句。"""
    result = _cli("upgrade", "head", "--sql")

    assert result.returncode != 0
    assert "离线模式（--sql）不受支持" in result.stderr
    assert "alembic_version" not in result.stdout


async def test_a_failed_source_insert_in_the_settings_step_can_be_retried(database):
    """建表步里的来源写失败后，PostgreSQL 与 SQLite 均整步回滚，修复后重试完成并保留全新安装来源。"""

    def fail_source_insert(connection, cursor, statement, parameters, context, executemany):
        del connection, cursor, context, executemany
        if statement.startswith("INSERT INTO system_setting") and upgrade_source.SOURCE_SETTING_KEY in str(parameters):
            raise OSError("source insert temporarily unavailable")

    event.listen(Engine, "before_cursor_execute", fail_source_insert)
    try:
        with pytest.raises(OSError, match="source insert temporarily unavailable"):
            await init_db()
    finally:
        event.remove(Engine, "before_cursor_execute", fail_source_insert)

    assert await _revision(database) is None
    await init_db()
    assert await _source(database) == upgrade_source.Source(known=True, revision=None)


async def test_fresh_install_in_shared_db_with_unrelated_table_records_null_source(database):
    """共享库里仅有无关应用表时，全新安装仍记为 ``revision=None``，而非旧库空串。"""
    async with database.sessions() as session:
        await session.execute(text("CREATE TABLE other_app (id INTEGER PRIMARY KEY, label VARCHAR(64))"))
        await session.execute(text("INSERT INTO other_app (id, label) VALUES (1, 'external')"))
        await session.commit()

    await init_db()

    assert await _source(database) == upgrade_source.Source(known=True, revision=None)
    async with database.sessions() as session:
        rows = (await session.execute(text("SELECT id, label FROM other_app"))).all()
        assert [tuple(r) for r in rows] == [(1, "external")]
