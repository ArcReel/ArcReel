"""Contract tests for the squashed v0.40.0 Alembic baseline and pre-flight upgrade guard."""

import asyncio
import hashlib
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import event, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from lib.db import (
    UnsupportedDatabaseUpgradeError,
    bind_runtime_database,
    close_db,
    init_db,
    set_default_database_access_guard,
    upgrade_source,
)
from lib.db.models import register_models
from lib.infra.app_data_dir import AppDataDirStore, set_app_data_dir_store
from tests.integration.lib.db.migrations.migration_support import isolated_database, run_alembic_cli
from tests.integration.lib.db.migrations.schema_parity import assert_strict_orm_parity
from tests.integration.lib.db.migrations.snapshot_cache import make_alembic_config

pytestmark = pytest.mark.uses_db

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
_V040_SQLITE_DB = _PROJECT_ROOT / "tests/fixtures/released_archives/v0.40.0/arcreel.db"
_V040_BASELINE_REV = "e9a1c3f4d812"


def _live_alembic_head() -> str:
    heads = ScriptDirectory.from_config(make_alembic_config()).get_heads()
    assert len(heads) == 1, f"Expected single Alembic head, got {heads}"
    return heads[0]


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sqlite_journal_mode_readonly(path: Path) -> str:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()


@dataclass(frozen=True)
class _IsolatedDb:
    url: str
    engine: AsyncEngine


@pytest.fixture
async def isolated_db(tmp_path: Path):
    """Per-test empty SQLite file DB, or fresh temporary PostgreSQL database when DATABASE_URL is PG."""
    async with isolated_database(tmp_path / "guard.db", prefix="guard_test_") as (url, engine):
        yield _IsolatedDb(url=url, engine=engine)


async def _assert_fresh_baseline(conn: AsyncConnection) -> None:
    versions = list((await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all())
    assert versions == [_live_alembic_head()]

    source_raw = (
        await conn.execute(
            text("SELECT value FROM system_setting WHERE key = :key"),
            {"key": upgrade_source.SOURCE_SETTING_KEY},
        )
    ).scalar_one()
    assert upgrade_source.parse(source_raw) == upgrade_source.Source(known=True, revision=None)

    admin_user = (await conn.execute(text("SELECT id, username, role FROM users WHERE id = 'default'"))).one()
    assert tuple(admin_user) == ("default", "admin", "admin")


async def test_fresh_empty_db_initializes_and_matches_orm_metadata(isolated_db: _IsolatedDb) -> None:
    """Empty DB initializes cleanly via init_db(), reaches head, and matches Base.metadata with zero drift."""
    register_models()
    sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
    with bind_runtime_database(engine=isolated_db.engine, session_factory=sessions):
        await init_db()

    async with isolated_db.engine.connect() as conn:
        await _assert_fresh_baseline(conn)
        await conn.run_sync(assert_strict_orm_parity)


async def _assert_upgrade_refused(db: _IsolatedDb, entry_point: str, *, old_revision: str | None = None) -> None:
    if entry_point == "init_db":
        sessions = async_sessionmaker(db.engine, expire_on_commit=False)
        match = rf"{old_revision}.*v0\.40\.0" if old_revision else r"v0\.40\.0"
        with (
            bind_runtime_database(engine=db.engine, session_factory=sessions),
            pytest.raises(UnsupportedDatabaseUpgradeError, match=match),
        ):
            await init_db()
        return

    await db.engine.dispose()
    if entry_point == "alembic_cli":
        result = await asyncio.to_thread(run_alembic_cli, db.url, "upgrade", "head")
        assert result.returncode != 0
        message = result.stdout + result.stderr
    elif entry_point == "alembic":
        # 版本表的输入组合走真实 env.py；未知版本和文件寻址另用独立 CLI 检查。
        cfg = make_alembic_config()
        cfg.attributes["database_url"] = db.url
        with pytest.raises(CommandError) as refused:
            await asyncio.to_thread(command.upgrade, cfg, "head")
        message = str(refused.value)
    else:
        pytest.fail(f"未知的迁移入口：{entry_point}")
    assert "v0.40.0" in message
    assert (old_revision or _V040_BASELINE_REV) in message


async def _seed_guard_sentinels(conn: AsyncConnection) -> None:
    await conn.execute(
        text('CREATE TABLE system_setting (id INTEGER PRIMARY KEY, "key" VARCHAR(64) NOT NULL, value TEXT NOT NULL)')
    )
    await conn.execute(text("INSERT INTO system_setting (id, \"key\", value) VALUES (1, 'sentinel', 'keep')"))
    await conn.execute(text("CREATE TABLE users (id VARCHAR PRIMARY KEY, username VARCHAR NOT NULL)"))
    await conn.execute(text("INSERT INTO users (id, username) VALUES ('default', 'admin')"))


@pytest.mark.parametrize("entry_point", ["init_db", "alembic"])
@pytest.mark.parametrize("empty_version_table", [False, True], ids=["no-alembic-version", "empty-alembic-version"])
async def test_refuses_pre_alembic_db_without_writing_or_stamping(
    isolated_db: _IsolatedDb,
    entry_point: str,
    empty_version_table: bool,
) -> None:
    """Pre-Alembic DB with existing app tables and no version fails before stamping or writing anything."""
    async with isolated_db.engine.begin() as conn:
        await conn.execute(text("CREATE TABLE users (id VARCHAR PRIMARY KEY, username VARCHAR NOT NULL)"))
        await conn.execute(text("INSERT INTO users (id, username) VALUES ('default', 'legacy-admin')"))
        await conn.execute(text("CREATE TABLE api_calls (id INTEGER PRIMARY KEY, project_name VARCHAR NOT NULL)"))
        await conn.execute(
            text(
                'CREATE TABLE system_setting (id INTEGER PRIMARY KEY, "key" VARCHAR(64) NOT NULL, value TEXT NOT NULL)'
            )
        )
        await conn.execute(text("INSERT INTO system_setting (id, \"key\", value) VALUES (1, 'sentinel', 'keep')"))
        if empty_version_table:
            await conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"))

    expected_tables = {"users", "api_calls", "system_setting"} | ({"alembic_version"} if empty_version_table else set())

    await _assert_upgrade_refused(isolated_db, entry_point)

    async with isolated_db.engine.connect() as conn:
        tables = set(await conn.run_sync(lambda c: sa_inspect(c).get_table_names()))
        assert tables == expected_tables
        if empty_version_table:
            assert (await conn.execute(text("SELECT version_num FROM alembic_version"))).all() == []
        settings = (await conn.execute(text('SELECT "key", value FROM system_setting ORDER BY id'))).all()
        assert settings == [("sentinel", "keep")]
        users = (await conn.execute(text("SELECT id, username FROM users"))).all()
        assert users == [("default", "legacy-admin")]


@pytest.mark.parametrize("entry_point", ["init_db", "alembic_cli"])
async def test_refuses_unknown_pre_v040_revision_without_writing_or_stamping(
    isolated_db: _IsolatedDb,
    entry_point: str,
) -> None:
    """Database on an unknown pre-v0.40.0 revision fails cleanly without mutating alembic_version or settings."""
    old_revision = "b5d1e8f3a627"
    async with isolated_db.engine.begin() as conn:
        await conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"))
        await conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:rev)"), {"rev": old_revision})
        await _seed_guard_sentinels(conn)

    await _assert_upgrade_refused(isolated_db, entry_point, old_revision=old_revision)

    async with isolated_db.engine.connect() as conn:
        tables = set(await conn.run_sync(lambda c: sa_inspect(c).get_table_names()))
        assert tables == {"alembic_version", "system_setting", "users"}
        versions = list((await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all())
        assert versions == [old_revision]
        settings = (await conn.execute(text('SELECT "key", value FROM system_setting ORDER BY id'))).all()
        assert settings == [("sentinel", "keep")]


def _create_legacy_db(db_path: Path) -> None:
    raw = sqlite3.connect(db_path)
    try:
        raw.execute("PRAGMA journal_mode=DELETE")
        raw.execute("CREATE TABLE users (id VARCHAR PRIMARY KEY, username VARCHAR NOT NULL)")
        raw.execute("INSERT INTO users (id, username) VALUES ('default', 'legacy-admin')")
        raw.commit()
    finally:
        raw.close()


@pytest.mark.sqlite_only
async def test_production_init_db_and_cli_refuse_delete_mode_sqlite_with_zero_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production init_db() (without bound test engine) and alembic CLI keep SHA-256 and journal_mode=delete intact."""
    db_path = tmp_path / "unversioned_delete.db"
    _create_legacy_db(db_path)

    assert _sqlite_journal_mode_readonly(db_path) == "delete"
    sha_before = _file_sha256(db_path)
    db_url = f"sqlite+aiosqlite:///{db_path}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    previous_guard = set_default_database_access_guard(None)
    await close_db()
    try:
        with pytest.raises(UnsupportedDatabaseUpgradeError, match=r"v0\.40\.0"):
            await init_db()

        assert _sqlite_journal_mode_readonly(db_path) == "delete"
        assert _file_sha256(db_path) == sha_before
        assert not (tmp_path / "unversioned_delete.db-wal").exists()
        assert not (tmp_path / "unversioned_delete.db-shm").exists()

        result = await asyncio.to_thread(run_alembic_cli, db_url, "upgrade", "head")
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert "v0.40.0" in combined
        assert _V040_BASELINE_REV in combined
        assert _sqlite_journal_mode_readonly(db_path) == "delete"
        assert _file_sha256(db_path) == sha_before
        assert not (tmp_path / "unversioned_delete.db-wal").exists()
        assert not (tmp_path / "unversioned_delete.db-shm").exists()
    finally:
        await close_db()
        set_app_data_dir_store(AppDataDirStore())
        set_default_database_access_guard(previous_guard)


@pytest.mark.sqlite_only
async def test_production_init_db_and_cli_refuse_legacy_dotfile_without_renaming(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refused legacy .arcreel.db is never renamed to arcreel.db and its bytes stay unchanged."""
    data_root = tmp_path / "legacy-root"
    data_root.mkdir()
    legacy_path = data_root / ".arcreel.db"
    adopted_path = data_root / "arcreel.db"

    _create_legacy_db(legacy_path)

    sha_before = _file_sha256(legacy_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    set_app_data_dir_store(AppDataDirStore())

    previous_guard = set_default_database_access_guard(None)
    await close_db()
    try:
        with pytest.raises(UnsupportedDatabaseUpgradeError, match=r"v0\.40\.0"):
            await init_db()

        assert legacy_path.is_file()
        assert not adopted_path.exists()
        assert _sqlite_journal_mode_readonly(legacy_path) == "delete"
        assert _file_sha256(legacy_path) == sha_before

        result = await asyncio.to_thread(
            run_alembic_cli,
            None,
            "upgrade",
            "head",
            extra_env={"ARCREEL_DATA_DIR": str(data_root)},
        )
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert "v0.40.0" in combined
        assert _V040_BASELINE_REV in combined
        assert legacy_path.is_file()
        assert not adopted_path.exists()
        assert _sqlite_journal_mode_readonly(legacy_path) == "delete"
        assert _file_sha256(legacy_path) == sha_before
    finally:
        await close_db()
        set_app_data_dir_store(AppDataDirStore())
        set_default_database_access_guard(previous_guard)


@pytest.mark.sqlite_only
async def test_fresh_sqlite_baseline_mid_install_failure_rolls_back_atomically_and_retries(
    tmp_path: Path,
) -> None:
    """Injecting a failure on baseline INSERT INTO users leaves zero orphaned tables so retry succeeds."""
    db_path = tmp_path / "atomic_baseline.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    injected = {"tripped": False}

    def _fail_users_seed_insert(connection, cursor, statement, parameters, context, executemany):
        del connection, cursor, parameters, context, executemany
        if not injected["tripped"] and statement.lstrip().upper().startswith("INSERT INTO USERS"):
            injected["tripped"] = True
            raise OSError("simulated mid-baseline users seed failure")

    try:
        event.listen(sa.Engine, "before_cursor_execute", _fail_users_seed_insert)
        try:
            with (
                bind_runtime_database(engine=engine, session_factory=sessions),
                pytest.raises(OSError, match="simulated mid-baseline users seed failure"),
            ):
                await init_db()
        finally:
            event.remove(sa.Engine, "before_cursor_execute", _fail_users_seed_insert)

        assert injected["tripped"] is True
        raw = sqlite3.connect(db_path)
        try:
            leftover_tables = [
                row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            ]
        finally:
            raw.close()
        assert leftover_tables == []

        with bind_runtime_database(engine=engine, session_factory=sessions):
            await init_db()

        async with engine.connect() as conn:
            await _assert_fresh_baseline(conn)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("entry_point", ["init_db", "alembic"])
@pytest.mark.parametrize(
    "version_rows",
    [
        [" e9a1c3f4d812 "],
        ["e9a1c3f4d812", "f9c4e2a1b803"],
        ["e9a1c3f4d812", ""],
        [""],
    ],
    ids=["whitespace-padded", "two-known-revisions", "known-plus-empty", "single-empty"],
)
async def test_refuses_malformed_alembic_version_rows_before_source_recorder_writes(
    isolated_db: _IsolatedDb,
    entry_point: str,
    version_rows: list[str],
) -> None:
    """Malformed alembic_version rows (padded, empty, or multiple) fail before SourceRecorder writes anything."""
    async with isolated_db.engine.begin() as conn:
        await conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"))
        for rev in version_rows:
            await conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:rev)"), {"rev": rev})
        await _seed_guard_sentinels(conn)

    await _assert_upgrade_refused(isolated_db, entry_point)

    async with isolated_db.engine.connect() as conn:
        versions = list((await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all())
        assert sorted(versions) == sorted(version_rows)
        settings = (await conn.execute(text('SELECT "key", value FROM system_setting ORDER BY id'))).all()
        assert settings == [("sentinel", "keep")]


@pytest.mark.sqlite_only
async def test_preflight_wal_mode_and_interrupted_legacy_adoption_create_no_sidecars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Checkpointed WAL DBs and interrupted legacy ``.arcreel.db`` + ``arcreel.db-wal`` states
    leave the real directory untouched on refusal and preserve committed WAL frames on adoption."""
    previous_guard = set_default_database_access_guard(None)
    try:
        # 1. Checkpointed WAL-mode pre-v0.40.0 DB: refusal must NOT create -wal/-shm sidecars.
        wal_dir = tmp_path / "checkpointed_wal"
        wal_dir.mkdir()
        wal_db = wal_dir / "arcreel.db"
        conn = sqlite3.connect(wal_db)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            conn.execute("INSERT INTO alembic_version (version_num) VALUES ('b942e8c5d545')")
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        before_bytes = wal_db.read_bytes()
        assert sorted(p.name for p in wal_dir.iterdir()) == ["arcreel.db"]

        monkeypatch.setenv("ARCREEL_DATA_DIR", str(wal_dir))
        monkeypatch.delenv("DATABASE_URL", raising=False)
        set_app_data_dir_store(AppDataDirStore())
        await close_db()
        with pytest.raises(UnsupportedDatabaseUpgradeError, match=r"v0\.40\.0"):
            await init_db()
        assert sorted(p.name for p in wal_dir.iterdir()) == ["arcreel.db"]
        assert wal_db.read_bytes() == before_bytes

        # 2. Interrupted legacy adoption (refusal): .arcreel.db + already-moved arcreel.db-wal
        #    holding an uncheckpointed unsupported revision must be refused without recreating .arcreel.db-wal.
        src_dir = tmp_path / "wal_source"
        src_dir.mkdir()
        live_db = src_dir / "live.db"
        c2 = sqlite3.connect(live_db)
        try:
            c2.execute("PRAGMA journal_mode=WAL")
            c2.execute("PRAGMA wal_autocheckpoint=0")
            c2.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            c2.execute("INSERT INTO alembic_version (version_num) VALUES ('e9a1c3f4d812')")
            c2.commit()
            c2.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            c2.execute("UPDATE alembic_version SET version_num = 'legacy_in_wal'")
            c2.commit()
            interrupted_dir = tmp_path / "interrupted_adopt"
            interrupted_dir.mkdir()
            shutil.copyfile(live_db, interrupted_dir / ".arcreel.db")
            shutil.copyfile(src_dir / "live.db-wal", interrupted_dir / "arcreel.db-wal")
        finally:
            c2.close()

        wal_before = (interrupted_dir / "arcreel.db-wal").read_bytes()
        db_before = (interrupted_dir / ".arcreel.db").read_bytes()
        monkeypatch.setenv("ARCREEL_DATA_DIR", str(interrupted_dir))
        set_app_data_dir_store(AppDataDirStore())
        await close_db()
        with pytest.raises(UnsupportedDatabaseUpgradeError, match="legacy_in_wal"):
            await init_db()
        assert sorted(p.name for p in interrupted_dir.iterdir()) == [".arcreel.db", "arcreel.db-wal"]
        assert (interrupted_dir / ".arcreel.db").read_bytes() == db_before
        assert (interrupted_dir / "arcreel.db-wal").read_bytes() == wal_before

        # 3. Interrupted legacy adoption (supported v0.40.0 golden DB with uncheckpointed WAL data):
        #    preflight must NOT create .arcreel.db-wal that would clobber arcreel.db-wal on rename.
        good_src = tmp_path / "good_wal_src"
        good_src.mkdir()
        good_live = good_src / "good.db"
        shutil.copyfile(_V040_SQLITE_DB, good_live)
        c3 = sqlite3.connect(good_live)
        try:
            c3.execute("PRAGMA journal_mode=WAL")
            c3.execute("PRAGMA wal_autocheckpoint=0")
            c3.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            c3.execute(
                'INSERT INTO system_setting ("key", value, updated_at) '
                "VALUES ('wal_only_sentinel', 'preserved', '2026-01-01 00:00:00')"
            )
            c3.commit()
            adopt_ok_dir = tmp_path / "interrupted_adopt_ok"
            adopt_ok_dir.mkdir()
            shutil.copyfile(good_live, adopt_ok_dir / ".arcreel.db")
            shutil.copyfile(good_src / "good.db-wal", adopt_ok_dir / "arcreel.db-wal")
        finally:
            c3.close()

        monkeypatch.setenv("ARCREEL_DATA_DIR", str(adopt_ok_dir))
        set_app_data_dir_store(AppDataDirStore())
        await close_db()
        await init_db()
        await close_db()
        assert not (adopt_ok_dir / ".arcreel.db").exists()
        assert (adopt_ok_dir / "arcreel.db").exists()
        c_check = sqlite3.connect(adopt_ok_dir / "arcreel.db")
        try:
            row = c_check.execute("SELECT value FROM system_setting WHERE \"key\" = 'wal_only_sentinel'").fetchone()
            assert row == ("preserved",)
            rev = c_check.execute("SELECT version_num FROM alembic_version").fetchone()
            assert rev == (_live_alembic_head(),)
        finally:
            c_check.close()
    finally:
        await close_db()
        set_app_data_dir_store(AppDataDirStore())
        set_default_database_access_guard(previous_guard)


@pytest.mark.sqlite_only
@pytest.mark.parametrize(
    ("filename", "url"),
    [
        ("data.db", "sqlite+aiosqlite:///data.db?mode=memory"),
        ("file:release.db", "sqlite+aiosqlite:///file:release.db"),
    ],
)
async def test_init_db_sqlite_url_uri_semantics_match_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str, url: str
) -> None:
    """Without uri=true, mode=memory is ignored and file: is part of the literal disk filename."""
    previous_guard = set_default_database_access_guard(None)
    try:
        monkeypatch.chdir(tmp_path)
        legacy_db = tmp_path / filename
        conn = sqlite3.connect(legacy_db)
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            conn.execute("INSERT INTO alembic_version (version_num) VALUES ('b942e8c5d545')")
            conn.commit()
        finally:
            conn.close()
        before_bytes = legacy_db.read_bytes()

        monkeypatch.setenv("DATABASE_URL", url)
        await close_db()
        with pytest.raises(UnsupportedDatabaseUpgradeError, match=r"v0\.40\.0"):
            await init_db()
        assert legacy_db.read_bytes() == before_bytes
        assert not (tmp_path / f"{filename}-wal").exists()
    finally:
        await close_db()
        set_app_data_dir_store(AppDataDirStore())
        set_default_database_access_guard(previous_guard)


@pytest.mark.sqlite_only
async def test_init_db_rejects_sqlite_memory_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    previous_guard = set_default_database_access_guard(None)
    try:
        monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///file::memory:?cache=shared&uri=true")
        await close_db()
        with pytest.raises(ValueError, match="not in-memory SQLite"):
            await init_db()
    finally:
        await close_db()
        set_app_data_dir_store(AppDataDirStore())
        set_default_database_access_guard(previous_guard)
