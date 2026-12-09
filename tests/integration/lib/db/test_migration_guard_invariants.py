"""Hypothesis invariant tests for migration_guard and upgrade_source classification."""

import pytest
import sqlalchemy as sa
from hypothesis import example, given
from hypothesis import strategies as st
from sqlalchemy import text

from lib.db import upgrade_source
from lib.db.migration_guard import (
    UnsupportedDatabaseUpgradeError,
    ensure_supported_migration_source,
)

pytestmark = pytest.mark.invariant

_KNOWN_REVISIONS: frozenset[str] = frozenset({"e9a1c3f4d812", "f9c4e2a1b803", "f6a4c2d9e523"})
_APP_TABLE_POOL = ("users", "tasks", "api_calls", "system_setting", "task_events", "agent_anthropic_credentials")
_FOREIGN_TABLE_POOL = ("other_app", "external_audit_log", "shared_metrics")

_VERSION_VALUE = st.one_of(
    st.sampled_from(sorted(_KNOWN_REVISIONS)),
    st.sampled_from([" e9a1c3f4d812 ", "e9a1c3f4d812\n", "\tf9c4e2a1b803", "", "   ", "b5d1e8f3a627", "156fe0aa0414"]),
    st.none(),
)


@given(
    has_version_table=st.booleans(),
    version_rows=st.lists(_VERSION_VALUE, min_size=0, max_size=3),
    app_tables=st.lists(st.sampled_from(_APP_TABLE_POOL), unique=True, max_size=3),
    foreign_tables=st.lists(st.sampled_from(_FOREIGN_TABLE_POOL), unique=True, max_size=2),
)
@example(has_version_table=True, version_rows=[" e9a1c3f4d812 "], app_tables=["users"], foreign_tables=[])
@example(
    has_version_table=True,
    version_rows=["e9a1c3f4d812", "f9c4e2a1b803"],
    app_tables=["users"],
    foreign_tables=[],
)
@example(has_version_table=True, version_rows=["e9a1c3f4d812", ""], app_tables=["users"], foreign_tables=[])
@example(has_version_table=True, version_rows=[""], app_tables=[], foreign_tables=[])
@example(has_version_table=True, version_rows=["   "], app_tables=[], foreign_tables=["other_app"])
@example(has_version_table=True, version_rows=[None], app_tables=[], foreign_tables=[])
@example(has_version_table=True, version_rows=[], app_tables=[], foreign_tables=["other_app"])
@example(has_version_table=False, version_rows=[], app_tables=[], foreign_tables=["other_app"])
@example(has_version_table=True, version_rows=[], app_tables=["users"], foreign_tables=[])
@example(has_version_table=False, version_rows=[], app_tables=["task_events"], foreign_tables=["other_app"])
@example(has_version_table=True, version_rows=["e9a1c3f4d812"], app_tables=["users"], foreign_tables=["other_app"])
@example(has_version_table=True, version_rows=["b5d1e8f3a627"], app_tables=["users"], foreign_tables=[])
def test_migration_guard_and_source_classification_invariants(
    has_version_table: bool,
    version_rows: list[str | None],
    app_tables: list[str],
    foreign_tables: list[str],
) -> None:
    """Guard accepts iff DB is either freshly empty of ArcReel tables or has one exact known revision."""
    effective_rows = version_rows if has_version_table else []
    expected_allowed = (len(effective_rows) == 1 and effective_rows[0] in _KNOWN_REVISIONS) or (
        len(effective_rows) == 0 and len(app_tables) == 0
    )

    engine = sa.create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            for table in [*app_tables, *foreign_tables]:
                conn.execute(text(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY)'))
            if has_version_table:
                conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
                for row in version_rows:
                    conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:rev)"), {"rev": row})

        with engine.connect() as conn:
            if expected_allowed:
                ensure_supported_migration_source(conn, _KNOWN_REVISIONS)
                observed_revision = upgrade_source.current_revision(conn)
                if effective_rows:
                    assert observed_revision == effective_rows[0]
                else:
                    assert observed_revision is None
            else:
                with pytest.raises(UnsupportedDatabaseUpgradeError):
                    ensure_supported_migration_source(conn, _KNOWN_REVISIONS)
    finally:
        engine.dispose()
