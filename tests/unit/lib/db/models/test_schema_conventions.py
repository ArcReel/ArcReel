"""Deterministic schema-convention guardrails over SQLAlchemy Base.metadata.

Prevents regression back into SQLite/PostgreSQL dialect divergence:
- No bounded ``String(N)`` / ``VARCHAR(N)`` lengths (SQLite ignores ``N`` while PG raises
  ``StringDataRightTruncation``; domain/Pydantic validation enforces length caps).
- No dual-track ``*_json`` ``Text``/``String`` columns (all structured JSON columns use ``sa.JSON``).
- Uniform UTC ``DateTime(timezone=True)`` semantics for all timestamp/deadline columns.
- Consistent ``Text`` usage for error diagnostic messages, URLs, and filesystem paths.
"""

import sqlalchemy as sa

from lib.db.base import Base
from lib.db.models import register_models

register_models()

_ERROR_MESSAGE_COLUMNS = frozenset({"error_message", "last_error", "check_error"})


def test_no_bounded_varchar_columns_in_orm_metadata() -> None:
    """All String columns must be unbounded (String() or Text) to prevent PG truncation traps."""
    bounded = [
        f"{table_name}.{col.name} ({col.type})"
        for table_name, table in sorted(Base.metadata.tables.items())
        for col in table.columns
        if isinstance(col.type, sa.String) and not isinstance(col.type, sa.Text) and col.type.length is not None
    ]
    assert bounded == [], f"Bounded VARCHAR(N) columns are forbidden (use String or Text): {bounded}"


def test_all_json_named_columns_use_structured_json_type() -> None:
    """No dual-track *_json Text/String columns; structured JSON columns must use sa.JSON."""
    violations = [
        f"{table_name}.{col.name} ({col.type})"
        for table_name, table in sorted(Base.metadata.tables.items())
        for col in table.columns
        if (col.name.endswith("_json") or "_json_" in col.name) and not isinstance(col.type, sa.JSON)
    ]
    assert violations == [], f"*_json columns must use sa.JSON, not {violations}"


def test_all_timestamp_columns_use_timezone_aware_datetime() -> None:
    """Every DateTime column and every *_at/*_until column must be DateTime(timezone=True)."""
    naive_datetimes = [
        f"{table_name}.{col.name}"
        for table_name, table in sorted(Base.metadata.tables.items())
        for col in table.columns
        if isinstance(col.type, sa.DateTime) and not col.type.timezone
    ]
    assert naive_datetimes == [], f"DateTime columns must set timezone=True: {naive_datetimes}"

    non_datetime_timestamps = [
        f"{table_name}.{col.name} ({col.type})"
        for table_name, table in sorted(Base.metadata.tables.items())
        for col in table.columns
        if (col.name.endswith("_at") or col.name.endswith("_until")) and not isinstance(col.type, sa.DateTime)
    ]
    assert non_datetime_timestamps == [], (
        f"*_at / *_until columns must use DateTime(timezone=True): {non_datetime_timestamps}"
    )


def test_error_url_and_path_columns_use_text() -> None:
    """Error messages, URLs, and file paths must consistently use sa.Text."""
    violations = [
        f"{table_name}.{col.name} ({col.type})"
        for table_name, table in sorted(Base.metadata.tables.items())
        for col in table.columns
        if (col.name in _ERROR_MESSAGE_COLUMNS or col.name.endswith(("_url", "_path", "_relpath")) or col.name == "url")
        and not isinstance(col.type, sa.Text)
    ]
    assert violations == [], f"Error/URL/path columns must use sa.Text: {violations}"
