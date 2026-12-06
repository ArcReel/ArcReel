"""Alembic coverage for batch submission_state and agent_wakeup_deliveries."""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa

from alembic import command

REVISION = "f9c4e2a1b803"
DOWN_REVISION = "e9a1c3f4d812"


def _table_names(db_path: Path) -> set[str]:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        names = set(sa.inspect(conn).get_table_names())
    engine.dispose()
    return names


def test_upgrade_adds_submission_state_and_wakeup_deliveries_preserving_existing_batches(alembic_at) -> None:
    cfg, db_path = alembic_at(DOWN_REVISION)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO batches (batch_id, project_name, operation, requested_json, blocked_json, "
                "source, created_at) VALUES ('B-old', 'demo', 'generate_assets', '{}', '[]', 'mcp', "
                "'2026-12-01 00:00:00')"
            )
        )
    engine.dispose()

    command.upgrade(cfg, REVISION)

    assert "agent_wakeup_deliveries" in _table_names(db_path)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        row = conn.execute(
            sa.text("SELECT batch_id, submission_state, origin_session_id FROM batches WHERE batch_id='B-old'")
        ).one()
        assert tuple(row) == ("B-old", "submitted", None)
        indexes = {idx["name"] for idx in sa.inspect(conn).get_indexes("agent_wakeup_deliveries")}
        assert {
            "idx_wakeup_deliveries_session_status",
            "idx_wakeup_deliveries_status",
            "idx_wakeup_deliveries_batch",
            "uq_wakeup_deliveries_session_batch",
            "uq_wakeup_deliveries_session_delegated",
        } <= indexes
        fks = {fk["referred_table"] for fk in sa.inspect(conn).get_foreign_keys("agent_wakeup_deliveries")}
        assert fks == {"batches", "users"}
    engine.dispose()


def test_downgrade_removes_wakeup_deliveries_and_batch_columns(alembic_at) -> None:
    cfg, db_path = alembic_at(REVISION)
    command.downgrade(cfg, DOWN_REVISION)

    assert "agent_wakeup_deliveries" not in _table_names(db_path)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        columns = {col["name"] for col in sa.inspect(conn).get_columns("batches")}
    engine.dispose()
    assert {"submission_state", "origin_session_id", "origin_tool_call_id"}.isdisjoint(columns)
