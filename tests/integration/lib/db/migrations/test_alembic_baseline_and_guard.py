"""Contract tests for the squashed v0.40.0 Alembic baseline and pre-flight upgrade guard."""

import asyncio
import os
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
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from lib.db import UnsupportedDatabaseUpgradeError, bind_runtime_database, init_db, upgrade_source
from lib.db.base import Base
from lib.db.models import register_models

pytestmark = pytest.mark.uses_db

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
_V040_SQLITE_DB = _PROJECT_ROOT / "tests/fixtures/released_archives/v0.40.0/arcreel.db"
_V040_PG_SQL = _PROJECT_ROOT / "tests/fixtures/released_archives/v0.40.0/arcreel_postgres.sql"
_V040_BASELINE_REV = "e9a1c3f4d812"
_EXPECTED_HEAD_REV = "f6a4c2d9e523"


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


def _run_alembic_cli(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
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
    finally:
        raw_conn.close()

    schema: dict[str, dict[str, Any]] = {}
    for table in tables:
        schema[table] = {
            "columns": {c["name"]: (str(c["type"]).upper(), bool(c["nullable"])) for c in inspector.get_columns(table)},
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
    assert len(revisions) == 8
    assert script.get_bases() == [_V040_BASELINE_REV]
    assert script.get_heads() == [_EXPECTED_HEAD_REV]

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
        for aspect in ("pk", "fks", "uniques", "checks", "indexes", "autoinc"):
            assert fresh_schema[table][aspect] == golden_schema[table][aspect], f"{table}.{aspect} mismatch"
        fresh_cols = fresh_schema[table]["columns"]
        golden_cols = golden_schema[table]["columns"]
        assert set(fresh_cols) == set(golden_cols), f"{table} column names mismatch"
        for col_name in sorted(fresh_cols):
            if fresh_cols[col_name] != golden_cols[col_name]:
                # Fresh baseline creates timestamp columns as DATETIME instead of legacy VARCHAR.
                assert {fresh_cols[col_name][0], golden_cols[col_name][0]} == {"VARCHAR", "DATETIME"}
                assert fresh_cols[col_name][1] == golden_cols[col_name][1]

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
        assert versions == [_EXPECTED_HEAD_REV]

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
        assert versions == [_EXPECTED_HEAD_REV]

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
            cols[col["name"]] = (str(col["type"]).upper(), bool(col["nullable"]), default)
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
