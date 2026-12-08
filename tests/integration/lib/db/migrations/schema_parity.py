"""Shared strict ORM ↔ Alembic schema parity verification for SQLite and PostgreSQL."""

from typing import Any

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text

from lib.db.base import Base
from lib.db.models import register_models

# PostgreSQL stores SQL-standard ``FLOAT`` (unqualified) as ``DOUBLE PRECISION`` (float8).
_PG_CANONICAL_TYPE_ALIASES: dict[str, str] = {
    "FLOAT": "DOUBLE PRECISION",
}


def _compare_sqlite_datetime_compat(
    context: Any,
    _inspected_column: Any,
    _metadata_column: Any,
    inspected_type: Any,
    metadata_type: Any,
) -> bool | None:
    if context.dialect.name == "sqlite":
        if isinstance(inspected_type, sa.String) and isinstance(metadata_type, sa.DateTime):
            return False
        if isinstance(inspected_type, sa.DateTime) and isinstance(metadata_type, sa.String):
            return False
    return None


def _canonical_pg_type(compiled: str) -> str:
    upper = compiled.upper()
    return _PG_CANONICAL_TYPE_ALIASES.get(upper, upper)


def assert_strict_orm_parity(sync_conn: sa.Connection) -> None:
    """Assert zero Alembic metadata drift plus strict per-column PostgreSQL compiled-type parity."""
    register_models()
    mc = MigrationContext.configure(
        sync_conn,
        opts={"compare_type": _compare_sqlite_datetime_compat, "compare_server_default": False},
    )
    diffs = compare_metadata(mc, Base.metadata)
    assert diffs == [], f"Schema drift vs Base.metadata: {diffs}"

    if sync_conn.dialect.name == "postgresql":
        inspector = sa_inspect(sync_conn)
        for table_name, table in sorted(Base.metadata.tables.items()):
            inspected = {c["name"]: c for c in inspector.get_columns(table_name)}
            for orm_col in table.columns:
                actual = _canonical_pg_type(inspected[orm_col.name]["type"].compile(dialect=sync_conn.dialect))
                expected = _canonical_pg_type(orm_col.type.compile(dialect=sync_conn.dialect))
                assert actual == expected, (
                    f"PG column type drift on {table_name}.{orm_col.name}: {actual} != {expected}"
                )
    else:
        has_dedupe = sync_conn.execute(
            text(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = 'tasks' AND name = 'idx_tasks_dedupe_active'"
            )
        ).scalar_one_or_none()
        assert has_dedupe == 1, "SQLite expression index idx_tasks_dedupe_active missing"
