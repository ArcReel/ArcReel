"""Contract tests for the squashed v0.40.0 Alembic baseline and pre-flight upgrade guard."""

import asyncio
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import event, make_url, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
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
from lib.db.base import Base
from lib.db.models import register_models
from lib.infra.app_data_dir import reset_for_tests

pytestmark = pytest.mark.uses_db

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
_V040_SQLITE_DB = _PROJECT_ROOT / "tests/fixtures/released_archives/v0.40.0/arcreel.db"
_V040_PG_SQL = _PROJECT_ROOT / "tests/fixtures/released_archives/v0.40.0/arcreel_postgres.sql"
_V040_BASELINE_REV = "e9a1c3f4d812"
_POST_V040_HISTORICAL_CHAIN: tuple[str, ...] = (
    "e9a1c3f4d812",
    "f9c4e2a1b803",
    "a8d3f2c9e104",
    "c3e5f8a2b194",
    "c3e8f1a4b902",
    "d4f2a8c7e301",
    "e5f3b9a8c412",
    "f6a4c2d9e523",
)


def _live_alembic_head() -> str:
    cfg = Config()
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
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
    postgres: bool


@pytest.fixture
async def isolated_db(tmp_path: Path):
    """Per-test empty SQLite file DB, or fresh temporary PostgreSQL database when DATABASE_URL is PG."""
    configured = os.environ.get("DATABASE_URL", "").strip()
    admin: AsyncEngine | None = None
    db_name = f"guard_test_{uuid.uuid4().hex[:12]}"
    if configured.startswith("postgresql+asyncpg://"):
        admin = create_async_engine(configured, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        url = make_url(configured).set(database=db_name).render_as_string(hide_password=False)
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'guard.db'}"

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        yield _IsolatedDb(url=url, engine=engine, postgres=admin is not None)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.connect() as conn:
                await conn.execute(text(f'DROP DATABASE "{db_name}" WITH (FORCE)'))
            await admin.dispose()


def _run_alembic_cli(
    database_url: str | None,
    *args: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if database_url is None:
        env.pop("DATABASE_URL", None)
    else:
        env["DATABASE_URL"] = database_url
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=_PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def _compare_sqlite_datetime_compat(
    _context: Any,
    _inspected_column: Any,
    _metadata_column: Any,
    inspected_type: Any,
    metadata_type: Any,
) -> bool | None:
    if _context.dialect.name == "sqlite":
        if isinstance(inspected_type, sa.String) and isinstance(metadata_type, sa.DateTime):
            return False
        if isinstance(inspected_type, sa.DateTime) and isinstance(metadata_type, sa.String):
            return False
    return None


def _snapshot_sqlite_schema(db_path: Path) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], str]]:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    inspector = sa_inspect(engine)
    tables = sorted(t for t in inspector.get_table_names() if t not in ("alembic_version", "sqlite_sequence"))

    raw_conn = sqlite3.connect(db_path)
    try:
        autoinc_tables = {
            name
            for name, sql in raw_conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND sql IS NOT NULL"
            )
            if "AUTOINCREMENT" in sql.upper()
        }
        raw_indexes = {
            (tbl, name): sql
            for tbl, name, sql in raw_conn.execute(
                "SELECT tbl_name, name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
            )
        }
        table_info = {
            table: [
                (col_name, col_type.upper(), int(notnull), dflt_value, int(pk))
                for _cid, col_name, col_type, notnull, dflt_value, pk in raw_conn.execute(
                    f'PRAGMA table_info("{table}")'
                ).fetchall()
            ]
            for table in tables
        }
    finally:
        raw_conn.close()

    schema: dict[str, dict[str, Any]] = {}
    for table in tables:
        schema[table] = {
            "columns": {c["name"]: (str(c["type"]).upper(), bool(c["nullable"])) for c in inspector.get_columns(table)},
            "table_info": table_info[table],
            "pk": inspector.get_pk_constraint(table)["constrained_columns"],
            "fks": sorted(
                (
                    tuple(fk["constrained_columns"]),
                    fk["referred_table"],
                    tuple(fk["referred_columns"]),
                    fk.get("options", {}).get("ondelete"),
                )
                for fk in inspector.get_foreign_keys(table)
            ),
            "uniques": sorted(tuple(u["column_names"]) for u in inspector.get_unique_constraints(table)),
            "checks": sorted((c["name"], c["sqltext"]) for c in inspector.get_check_constraints(table)),
            "indexes": sorted(
                (
                    idx["name"],
                    tuple(idx["column_names"]),
                    bool(idx["unique"]),
                    str(idx.get("dialect_options", {}).get("sqlite_where", "")),
                )
                for idx in inspector.get_indexes(table)
            ),
            "autoinc": table in autoinc_tables,
        }
    engine.dispose()
    return schema, raw_indexes


@pytest.mark.sqlite_only
def test_squashed_baseline_matches_v040_golden_sqlite_schema(alembic_cfg) -> None:
    """Squashed e9a1c3f4d812 baseline produces the exact v0.40.0 schema and seed rows on SQLite."""
    cfg, db_path = alembic_cfg
    script = ScriptDirectory.from_config(cfg)
    revisions = list(reversed(list(script.walk_revisions())))
    assert script.get_bases() == [_V040_BASELINE_REV]
    assert len(script.get_heads()) == 1
    assert [rev.revision for rev in revisions[: len(_POST_V040_HISTORICAL_CHAIN)]] == list(_POST_V040_HISTORICAL_CHAIN)
    for parent_id, child_rev in zip(
        _POST_V040_HISTORICAL_CHAIN[:-1],
        revisions[1 : len(_POST_V040_HISTORICAL_CHAIN)],
        strict=True,
    ):
        assert child_rev.down_revision == parent_id

    command.upgrade(cfg, _V040_BASELINE_REV)

    fresh_schema, fresh_raw_indexes = _snapshot_sqlite_schema(db_path)
    golden_schema, golden_raw_indexes = _snapshot_sqlite_schema(_V040_SQLITE_DB)

    assert set(fresh_schema) == set(golden_schema)
    assert set(fresh_raw_indexes) == set(golden_raw_indexes)
    assert (
        fresh_raw_indexes[("tasks", "idx_tasks_dedupe_active")]
        == golden_raw_indexes[("tasks", "idx_tasks_dedupe_active")]
    )

    for table in sorted(fresh_schema):
        for aspect in ("columns", "table_info", "pk", "fks", "uniques", "checks", "indexes", "autoinc"):
            assert fresh_schema[table][aspect] == golden_schema[table][aspect], f"{table}.{aspect} mismatch"

    conn = sqlite3.connect(db_path)
    try:
        users = conn.execute("SELECT id, username, role, is_active FROM users").fetchall()
        assert users == [("default", "admin", "admin", 1)]
        hidden_agnes = conn.execute(
            "SELECT provider_id, model_id, enabled, user_added FROM builtin_provider_model ORDER BY model_id"
        ).fetchall()
        assert hidden_agnes == [
            ("agnes", "agnes-2.0-flash", 0, 0),
            ("agnes", "agnes-image-2.1-flash", 0, 0),
            ("agnes", "agnes-video-v2.0", 0, 0),
        ]
    finally:
        conn.close()


async def test_fresh_empty_db_initializes_and_matches_orm_metadata(isolated_db: _IsolatedDb) -> None:
    """Empty DB initializes cleanly via init_db(), reaches head, and matches Base.metadata with zero drift."""
    register_models()
    sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
    with bind_runtime_database(engine=isolated_db.engine, session_factory=sessions):
        await init_db()

    async with isolated_db.engine.connect() as conn:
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

        def _diff(sync_conn: sa.Connection) -> list[Any]:
            mc = MigrationContext.configure(
                sync_conn,
                opts={"compare_type": _compare_sqlite_datetime_compat, "compare_server_default": False},
            )
            return compare_metadata(mc, Base.metadata)

        diffs = await conn.run_sync(_diff)
        assert diffs == [], f"Schema drift vs Base.metadata: {diffs}"


@pytest.mark.parametrize("entry_point", ["init_db", "alembic_cli"])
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

    if entry_point == "init_db":
        sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
        with (
            bind_runtime_database(engine=isolated_db.engine, session_factory=sessions),
            pytest.raises(UnsupportedDatabaseUpgradeError, match=r"v0\.40\.0"),
        ):
            await init_db()
    else:
        await isolated_db.engine.dispose()
        result = await asyncio.to_thread(_run_alembic_cli, isolated_db.url, "upgrade", "head")
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert "v0.40.0" in combined
        assert _V040_BASELINE_REV in combined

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
        await conn.execute(
            text(
                'CREATE TABLE system_setting (id INTEGER PRIMARY KEY, "key" VARCHAR(64) NOT NULL, value TEXT NOT NULL)'
            )
        )
        await conn.execute(text("INSERT INTO system_setting (id, \"key\", value) VALUES (1, 'sentinel', 'keep')"))
        await conn.execute(text("CREATE TABLE users (id VARCHAR PRIMARY KEY, username VARCHAR NOT NULL)"))
        await conn.execute(text("INSERT INTO users (id, username) VALUES ('default', 'admin')"))

    if entry_point == "init_db":
        sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
        with (
            bind_runtime_database(engine=isolated_db.engine, session_factory=sessions),
            pytest.raises(UnsupportedDatabaseUpgradeError, match=rf"{old_revision}.*v0\.40\.0"),
        ):
            await init_db()
    else:
        await isolated_db.engine.dispose()
        result = await asyncio.to_thread(_run_alembic_cli, isolated_db.url, "upgrade", "head")
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert old_revision in combined
        assert "v0.40.0" in combined

    async with isolated_db.engine.connect() as conn:
        tables = set(await conn.run_sync(lambda c: sa_inspect(c).get_table_names()))
        assert tables == {"alembic_version", "system_setting", "users"}
        versions = list((await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all())
        assert versions == [old_revision]
        settings = (await conn.execute(text('SELECT "key", value FROM system_setting ORDER BY id'))).all()
        assert settings == [("sentinel", "keep")]


async def test_fresh_empty_db_alembic_cli_roundtrip_matches_orm_metadata(isolated_db: _IsolatedDb) -> None:
    """Fresh empty DB via alembic CLI: upgrade head -> idempotent upgrade -> downgrade base -> upgrade head."""
    register_models()
    await isolated_db.engine.dispose()

    for args in (
        ("upgrade", "head"),
        ("upgrade", "head"),
        ("downgrade", "base"),
        ("upgrade", "head"),
    ):
        result = await asyncio.to_thread(_run_alembic_cli, isolated_db.url, *args)
        assert result.returncode == 0, f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}"

    async with isolated_db.engine.connect() as conn:
        versions = list((await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all())
        assert versions == [_live_alembic_head()]

        def _diff(sync_conn: sa.Connection) -> list[Any]:
            mc = MigrationContext.configure(
                sync_conn,
                opts={"compare_type": _compare_sqlite_datetime_compat, "compare_server_default": False},
            )
            return compare_metadata(mc, Base.metadata)

        assert await conn.run_sync(_diff) == []


def _normalize_pg_indexdef(indexdef: str) -> str:
    """Normalize PG's pg_dump round-trip re-formatting of `IN ('queued', 'running')` array casts."""
    return indexdef.replace(
        "(ARRAY['queued'::character varying, 'running'::character varying])::text[]",
        "ARRAY[('queued'::character varying)::text, ('running'::character varying)::text]",
    )


def _snapshot_pg_schema(sync_conn: sa.Connection) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], str]]:
    inspector = sa_inspect(sync_conn)
    tables = sorted(t for t in inspector.get_table_names() if t != "alembic_version")
    raw_indexes = {
        (str(row[0]), str(row[1])): _normalize_pg_indexdef(str(row[2]))
        for row in sync_conn.execute(
            text("SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")
        ).all()
        if str(row[0]) != "alembic_version"
    }
    schema: dict[str, dict[str, Any]] = {}
    for table in tables:
        col_seqs: dict[str, bool] = {}
        cols: dict[str, tuple[str, bool, str | None]] = {}
        for col in inspector.get_columns(table):
            has_seq = bool(
                sync_conn.execute(
                    text("SELECT pg_get_serial_sequence(:tbl, :col) IS NOT NULL"),
                    {"tbl": table, "col": col["name"]},
                ).scalar_one()
            )
            col_seqs[col["name"]] = has_seq
            default = None if has_seq else col["default"]
            compiled_type = col["type"].compile(dialect=sync_conn.dialect).upper()
            cols[col["name"]] = (compiled_type, bool(col["nullable"]), default)
        schema[table] = {
            "columns": cols,
            "sequences": col_seqs,
            "pk": inspector.get_pk_constraint(table)["constrained_columns"],
            "fks": sorted(
                (
                    tuple(fk["constrained_columns"]),
                    fk["referred_table"],
                    tuple(fk["referred_columns"]),
                    fk.get("options", {}).get("ondelete"),
                )
                for fk in inspector.get_foreign_keys(table)
            ),
            "uniques": sorted(tuple(u["column_names"]) for u in inspector.get_unique_constraints(table)),
            "checks": sorted((c["name"], c["sqltext"]) for c in inspector.get_check_constraints(table)),
        }
    return schema, raw_indexes


async def test_squashed_baseline_matches_v040_golden_postgres_schema() -> None:
    """Squashed e9a1c3f4d812 baseline produces the exact v0.40.0 schema and seed rows on PostgreSQL."""
    pg_url = os.environ.get("DATABASE_URL", "").strip()
    if not pg_url.startswith("postgresql+asyncpg://"):
        pytest.skip("PostgreSQL DATABASE_URL is not configured")

    admin = create_async_engine(pg_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    fresh_name = f"v040_fresh_{uuid.uuid4().hex[:12]}"
    golden_name = f"v040_golden_cmp_{uuid.uuid4().hex[:12]}"
    fresh_url = make_url(pg_url).set(database=fresh_name).render_as_string(hide_password=False)
    golden_url = make_url(pg_url).set(database=golden_name).render_as_string(hide_password=False)
    fresh_engine = create_async_engine(fresh_url, poolclass=NullPool)
    golden_engine = create_async_engine(golden_url, poolclass=NullPool)
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{fresh_name}"'))
            await conn.execute(text(f'CREATE DATABASE "{golden_name}"'))

        sql_text = _V040_PG_SQL.read_text(encoding="utf-8")
        async with golden_engine.begin() as conn:
            raw_conn = await conn.get_raw_connection()
            await raw_conn.driver_connection.execute(sql_text)

        result = await asyncio.to_thread(_run_alembic_cli, fresh_url, "upgrade", _V040_BASELINE_REV)
        assert result.returncode == 0, f"alembic upgrade {_V040_BASELINE_REV} failed:\n{result.stdout}\n{result.stderr}"

        async with fresh_engine.connect() as conn:
            fresh_schema, fresh_indexes = await conn.run_sync(_snapshot_pg_schema)
            users = (await conn.execute(text("SELECT id, username, role, is_active FROM users"))).all()
            assert [tuple(r) for r in users] == [("default", "admin", "admin", True)]
            hidden_agnes = (
                await conn.execute(
                    text(
                        "SELECT provider_id, model_id, enabled, user_added FROM builtin_provider_model ORDER BY model_id"
                    )
                )
            ).all()
            assert [tuple(r) for r in hidden_agnes] == [
                ("agnes", "agnes-2.0-flash", False, False),
                ("agnes", "agnes-image-2.1-flash", False, False),
                ("agnes", "agnes-video-v2.0", False, False),
            ]
        async with golden_engine.connect() as conn:
            golden_schema, golden_indexes = await conn.run_sync(_snapshot_pg_schema)

        assert set(fresh_schema) == set(golden_schema)
        assert fresh_schema == golden_schema
        assert fresh_indexes == golden_indexes
    finally:
        await fresh_engine.dispose()
        await golden_engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{fresh_name}" WITH (FORCE)'))
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{golden_name}" WITH (FORCE)'))
        await admin.dispose()


@pytest.mark.sqlite_only
async def test_production_init_db_and_cli_refuse_delete_mode_sqlite_with_zero_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production init_db() (without bound test engine) and alembic CLI keep SHA-256 and journal_mode=delete intact."""
    db_path = tmp_path / "unversioned_delete.db"
    raw = sqlite3.connect(db_path)
    try:
        raw.execute("PRAGMA journal_mode=DELETE")
        raw.execute("CREATE TABLE users (id VARCHAR PRIMARY KEY, username VARCHAR NOT NULL)")
        raw.execute("INSERT INTO users (id, username) VALUES ('default', 'legacy-admin')")
        raw.commit()
    finally:
        raw.close()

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

        result = await asyncio.to_thread(_run_alembic_cli, db_url, "upgrade", "head")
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
        reset_for_tests()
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

    raw = sqlite3.connect(legacy_path)
    try:
        raw.execute("PRAGMA journal_mode=DELETE")
        raw.execute("CREATE TABLE users (id VARCHAR PRIMARY KEY, username VARCHAR NOT NULL)")
        raw.execute("INSERT INTO users (id, username) VALUES ('default', 'legacy-admin')")
        raw.commit()
    finally:
        raw.close()

    sha_before = _file_sha256(legacy_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    reset_for_tests()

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
            _run_alembic_cli,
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
        reset_for_tests()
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
            versions = list((await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all())
            assert versions == [_live_alembic_head()]
            admin_user = (await conn.execute(text("SELECT id, username, role FROM users WHERE id = 'default'"))).one()
            assert tuple(admin_user) == ("default", "admin", "admin")
            source_raw = (
                await conn.execute(
                    text("SELECT value FROM system_setting WHERE key = :key"),
                    {"key": upgrade_source.SOURCE_SETTING_KEY},
                )
            ).scalar_one()
            assert upgrade_source.parse(source_raw) == upgrade_source.Source(known=True, revision=None)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("entry_point", ["init_db", "alembic_cli"])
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
        await conn.execute(
            text(
                'CREATE TABLE system_setting (id INTEGER PRIMARY KEY, "key" VARCHAR(64) NOT NULL, value TEXT NOT NULL)'
            )
        )
        await conn.execute(text("INSERT INTO system_setting (id, \"key\", value) VALUES (1, 'sentinel', 'keep')"))
        await conn.execute(text("CREATE TABLE users (id VARCHAR PRIMARY KEY, username VARCHAR NOT NULL)"))
        await conn.execute(text("INSERT INTO users (id, username) VALUES ('default', 'admin')"))

    if entry_point == "init_db":
        sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
        with (
            bind_runtime_database(engine=isolated_db.engine, session_factory=sessions),
            pytest.raises(UnsupportedDatabaseUpgradeError, match=r"v0\.40\.0"),
        ):
            await init_db()
    else:
        await isolated_db.engine.dispose()
        result = await asyncio.to_thread(_run_alembic_cli, isolated_db.url, "upgrade", "head")
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert "v0.40.0" in combined
        assert _V040_BASELINE_REV in combined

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
        reset_for_tests()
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
        reset_for_tests()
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
        reset_for_tests()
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
        reset_for_tests()
        set_default_database_access_guard(previous_guard)


@pytest.mark.sqlite_only
async def test_init_db_sqlite_url_uri_semantics_match_driver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """URL target classification matches SQLAlchemy's dialect URI rules (no false skip or silent memory)."""
    previous_guard = set_default_database_access_guard(None)
    try:
        # 1. Without uri=true, ?mode=memory is ignored by pysqlite and opens on-disk data.db;
        #    preflight must still inspect it read-only before WAL hook runs.
        monkeypatch.chdir(tmp_path)
        legacy_db = tmp_path / "data.db"
        conn = sqlite3.connect(legacy_db)
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            conn.execute("INSERT INTO alembic_version (version_num) VALUES ('b942e8c5d545')")
            conn.commit()
        finally:
            conn.close()
        before_bytes = legacy_db.read_bytes()

        monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///data.db?mode=memory")
        await close_db()
        with pytest.raises(UnsupportedDatabaseUpgradeError, match=r"v0\.40\.0"):
            await init_db()
        assert legacy_db.read_bytes() == before_bytes
        assert not (tmp_path / "data.db-wal").exists()

        # 2. Without uri=true, file:release.db is a literal filename, not a file: URI.
        literal_db = tmp_path / "file:release.db"
        conn2 = sqlite3.connect(literal_db)
        try:
            conn2.execute("PRAGMA journal_mode=DELETE")
            conn2.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            conn2.execute("INSERT INTO alembic_version (version_num) VALUES ('b942e8c5d545')")
            conn2.commit()
        finally:
            conn2.close()
        literal_before = literal_db.read_bytes()

        monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///file:release.db")
        await close_db()
        with pytest.raises(UnsupportedDatabaseUpgradeError, match=r"v0\.40\.0"):
            await init_db()
        assert literal_db.read_bytes() == literal_before
        assert not (tmp_path / "file:release.db-wal").exists()

        # 3. Effective in-memory SQLite URI (uri=true + file::memory:) is rejected up front.
        monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///file::memory:?cache=shared&uri=true")
        await close_db()
        with pytest.raises(ValueError, match="not in-memory SQLite"):
            await init_db()
    finally:
        await close_db()
        reset_for_tests()
        set_default_database_access_guard(previous_guard)
