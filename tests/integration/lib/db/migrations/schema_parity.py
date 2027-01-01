"""Shared strict ORM ↔ Alembic schema parity verification for SQLite and PostgreSQL."""

import re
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

# Exact 10 historical SQLite timestamp columns created as unbounded ``VARCHAR`` in the frozen
# v0.40.0 baseline (``e9a1c3f4d812``) that remain ``VARCHAR`` on SQLite after ``a9b4e7c2d615``.
# Every other DateTime column (including ``worker_lease.lease_until``) must be ``DATETIME``.
_SQLITE_HISTORICAL_VARCHAR_TIMESTAMPS: frozenset[tuple[str, str]] = frozenset(
    {
        ("agent_sessions", "created_at"),
        ("agent_sessions", "updated_at"),
        ("api_calls", "started_at"),
        ("api_calls", "finished_at"),
        ("api_calls", "created_at"),
        ("tasks", "queued_at"),
        ("tasks", "started_at"),
        ("tasks", "finished_at"),
        ("tasks", "updated_at"),
        ("worker_lease", "updated_at"),
    }
)

_SQLITE_DEDUPE_INDEX_RE = re.compile(
    r"^\s*CREATE\s+(?P<unique>UNIQUE\s+)?INDEX\s+"
    r'(?:"?idx_tasks_dedupe_active"?)\s+ON\s+(?:"?tasks"?)\s*'
    r"\((?P<exprs>.+)\)\s+WHERE\s+(?P<where>.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)
_SQL_STRING_LITERAL_RE = re.compile(r"('(?:''|[^'])*')")


def _compare_sqlite_datetime_compat(
    context: Any,
    _inspected_column: Any,
    metadata_column: Any,
    inspected_type: Any,
    metadata_type: Any,
) -> bool | None:
    if context.dialect.name == "sqlite":
        key = (metadata_column.table.name, metadata_column.name)
        if (
            key in _SQLITE_HISTORICAL_VARCHAR_TIMESTAMPS
            and type(inspected_type) in (sa.VARCHAR, sa.String)
            and inspected_type.length is None
            and isinstance(metadata_type, sa.DateTime)
        ):
            return False
    return None


def _canonical_pg_type(compiled: str) -> str:
    upper = compiled.upper()
    return _PG_CANONICAL_TYPE_ALIASES.get(upper, upper)


def _split_sql_expressions(raw: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_single = False
    for ch in raw:
        if ch == "'":
            in_single = not in_single
            buf.append(ch)
        elif not in_single:
            if ch == "(":
                depth += 1
                buf.append(ch)
            elif ch == ")":
                depth -= 1
                buf.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def _normalize_sql_non_literal(chunk: str) -> str:
    chunk = re.sub(r"\s+", " ", chunk)
    chunk = re.sub(r'"([A-Za-z_][A-Za-z0-9_]*)"', r"\1", chunk)
    chunk = re.sub(r"\s*,\s*", ", ", chunk)
    chunk = re.sub(r"\(\s+", "(", chunk)
    chunk = re.sub(r"\s+\)", ")", chunk)
    chunk = re.sub(r"\bcoalesce\s*\(", "COALESCE(", chunk, flags=re.IGNORECASE)
    return re.sub(r"\bin\s*\(", "IN (", chunk, flags=re.IGNORECASE)


def _normalize_sql_fragment(fragment: str) -> str:
    """Normalize SQL spacing, outer parens, and identifier quoting while preserving string literals verbatim."""
    trimmed = fragment.strip()
    while trimmed.startswith("(") and trimmed.endswith(")"):
        depth = 0
        in_single = False
        wraps_all = True
        idx = 0
        while idx < len(trimmed):
            ch = trimmed[idx]
            if ch == "'":
                if in_single and idx + 1 < len(trimmed) and trimmed[idx + 1] == "'":
                    idx += 2
                    continue
                in_single = not in_single
            elif not in_single:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0 and idx < len(trimmed) - 1:
                        wraps_all = False
                        break
            idx += 1
        if wraps_all and depth == 0 and not in_single:
            trimmed = trimmed[1:-1].strip()
        else:
            break

    tokens = _SQL_STRING_LITERAL_RE.split(trimmed)
    normalized = "".join(
        token if idx % 2 == 1 else _normalize_sql_non_literal(token) for idx, token in enumerate(tokens)
    )
    return normalized.strip()


def _assert_sqlite_columns_parity(sync_conn: sa.Connection) -> None:
    inspector = sa_inspect(sync_conn)
    for table_name, table in sorted(Base.metadata.tables.items()):
        pragma_types = {
            row[1]: str(row[2] or "").strip().upper()
            for row in sync_conn.execute(text(f'PRAGMA table_info("{table_name}")')).all()
        }
        inspected = {c["name"]: c for c in inspector.get_columns(table_name)}
        for orm_col in table.columns:
            expected = orm_col.type.compile(dialect=sync_conn.dialect).strip().upper()
            declared = pragma_types[orm_col.name]
            reflected = inspected[orm_col.name]["type"].compile(dialect=sync_conn.dialect).strip().upper()
            if (table_name, orm_col.name) in _SQLITE_HISTORICAL_VARCHAR_TIMESTAMPS and expected == "DATETIME":
                assert declared in ("DATETIME", "VARCHAR"), (
                    f"SQLite column type drift on {table_name}.{orm_col.name}: "
                    f"PRAGMA declared {declared!r} not in ('DATETIME', 'VARCHAR')"
                )
                assert reflected in ("DATETIME", "VARCHAR"), (
                    f"SQLite reflected type drift on {table_name}.{orm_col.name}: "
                    f"reflected {reflected!r} not in ('DATETIME', 'VARCHAR')"
                )
            else:
                assert declared == expected, (
                    f"SQLite column type drift on {table_name}.{orm_col.name}: "
                    f"PRAGMA declared {declared!r} != expected {expected!r}"
                )
                assert reflected == expected, (
                    f"SQLite reflected type drift on {table_name}.{orm_col.name}: "
                    f"reflected {reflected!r} != expected {expected!r}"
                )


def _assert_sqlite_dedupe_index_parity(sync_conn: sa.Connection) -> None:
    tasks_table = Base.metadata.tables["tasks"]
    orm_index = next((idx for idx in tasks_table.indexes if idx.name == "idx_tasks_dedupe_active"), None)
    assert orm_index is not None, "ORM tasks table is missing idx_tasks_dedupe_active"
    orm_ddl = str(sa.schema.CreateIndex(orm_index).compile(dialect=sync_conn.dialect)).strip()
    orm_match = _SQLITE_DEDUPE_INDEX_RE.match(orm_ddl)
    assert orm_match is not None, f"Compiled ORM idx_tasks_dedupe_active DDL did not match expected form: {orm_ddl!r}"
    expected_unique = bool(orm_index.unique)
    assert bool(orm_match.group("unique")) == expected_unique
    expected_exprs = tuple(_normalize_sql_fragment(part) for part in _split_sql_expressions(orm_match.group("exprs")))
    expected_where = _normalize_sql_fragment(orm_match.group("where"))

    index_rows = {
        row[1]: {"unique": int(row[2]), "partial": int(row[4])}
        for row in sync_conn.execute(text('PRAGMA index_list("tasks")')).all()
    }
    assert "idx_tasks_dedupe_active" in index_rows, "SQLite expression index idx_tasks_dedupe_active missing"
    meta = index_rows["idx_tasks_dedupe_active"]
    assert bool(meta["unique"]) == expected_unique, (
        f"SQLite idx_tasks_dedupe_active UNIQUE drift: db unique={bool(meta['unique'])} != orm unique={expected_unique}"
    )
    assert meta["partial"] == 1, f"SQLite idx_tasks_dedupe_active must be partial, got partial={meta['partial']}"

    ddl = sync_conn.execute(
        text(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = 'tasks' AND name = 'idx_tasks_dedupe_active'"
        )
    ).scalar_one_or_none()
    assert isinstance(ddl, str), "SQLite idx_tasks_dedupe_active DDL missing from sqlite_master"
    assert ddl.strip(), "SQLite idx_tasks_dedupe_active DDL empty in sqlite_master"

    match = _SQLITE_DEDUPE_INDEX_RE.match(ddl)
    assert match is not None, f"SQLite idx_tasks_dedupe_active DDL does not match expected structure: {ddl!r}"
    assert bool(match.group("unique")) == expected_unique, (
        f"SQLite idx_tasks_dedupe_active UNIQUE DDL drift: {ddl!r} (orm unique={expected_unique})"
    )

    actual_exprs = tuple(_normalize_sql_fragment(part) for part in _split_sql_expressions(match.group("exprs")))
    assert actual_exprs == expected_exprs, (
        f"SQLite idx_tasks_dedupe_active expressions drift: {actual_exprs!r} != {expected_exprs!r}"
    )

    actual_where = _normalize_sql_fragment(match.group("where"))
    assert actual_where == expected_where, (
        f"SQLite idx_tasks_dedupe_active WHERE predicate drift: {actual_where!r} != {expected_where!r}"
    )


def _assert_postgres_dedupe_index_parity(sync_conn: sa.Connection) -> None:
    from lib.generation.generation_queue import TaskType

    tasks_table = Base.metadata.tables["tasks"]
    orm_index = next((idx for idx in tasks_table.indexes if idx.name == "idx_tasks_dedupe_active"), None)
    assert orm_index is not None, "ORM tasks table is missing idx_tasks_dedupe_active"
    orm_where = orm_index.dialect_options["postgresql"].get("where")
    assert orm_where is not None, "ORM idx_tasks_dedupe_active is missing postgresql_where predicate"
    orm_where_sql = str(orm_where.compile(dialect=sync_conn.dialect, compile_kwargs={"literal_binds": True}))

    row = sync_conn.execute(
        text(
            "SELECT ix.indisunique, pg_get_expr(ix.indpred, ix.indrelid) "
            "FROM pg_index ix "
            "JOIN pg_class ic ON ic.oid = ix.indexrelid "
            "JOIN pg_namespace n ON n.oid = ic.relnamespace "
            "WHERE n.nspname = current_schema() AND ic.relname = 'idx_tasks_dedupe_active'"
        )
    ).one_or_none()
    assert row is not None, "PostgreSQL expression index idx_tasks_dedupe_active missing"
    db_unique, db_pred = bool(row[0]), row[1]
    assert db_unique == bool(orm_index.unique), (
        f"PostgreSQL idx_tasks_dedupe_active UNIQUE drift: db={db_unique} != orm={bool(orm_index.unique)}"
    )
    assert isinstance(db_pred, str), "PostgreSQL idx_tasks_dedupe_active is missing its partial WHERE predicate"
    assert db_pred.strip(), "PostgreSQL idx_tasks_dedupe_active has an empty partial WHERE predicate"
    probe_rows = sync_conn.execute(
        text(
            f"SELECT status, scope_kind, task_type, ({db_pred}) IS TRUE AS actual_match, ({orm_where_sql}) IS TRUE AS orm_match "
            "FROM (VALUES ('queued'), ('running'), ('succeeded'), ('failed'), ('cancelled'), ('\"queued\"')) "
            "AS probe(status) CROSS JOIN (VALUES ('project'),('global')) AS scope(scope_kind) "
            "CROSS JOIN unnest(CAST(:task_types AS text[])) AS kind(task_type)"
        ),
        {"task_types": [kind.value for kind in TaskType]},
    ).all()
    for status, scope_kind, task_type, actual_match, orm_match in probe_rows:
        assert actual_match == orm_match, (
            f"PostgreSQL idx_tasks_dedupe_active WHERE predicate drift for {status=}, {scope_kind=}, {task_type=}: "
            f"db ({db_pred})={actual_match} != orm ({orm_where_sql})={orm_match}"
        )


def assert_strict_orm_parity(sync_conn: sa.Connection) -> None:
    """Assert zero Alembic metadata drift plus strict per-column and index parity on SQLite and PostgreSQL."""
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
        _assert_postgres_dedupe_index_parity(sync_conn)
    else:
        _assert_sqlite_columns_parity(sync_conn)
        _assert_sqlite_dedupe_index_parity(sync_conn)
