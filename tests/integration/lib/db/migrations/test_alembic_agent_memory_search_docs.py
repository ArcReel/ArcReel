"""Alembic migration test for the portable ``agent_memory_search_docs`` wiki memory index."""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa

from alembic import command


def _tables(db_path: Path) -> set[str]:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        rows = conn.execute(sa.text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()
    engine.dispose()
    return {row[0] for row in rows}


def test_upgrade_creates_memory_search_docs_and_downgrade_keeps_mcp_servers(alembic_at, migration_revisions) -> None:
    revision, down_revision = migration_revisions("*_add_agent_memory_search_docs.py")
    cfg, db_path = alembic_at(down_revision)
    tables = _tables(db_path)
    assert "agent_memory_search_docs" not in tables
    assert "mcp_servers" in tables

    command.upgrade(cfg, revision)
    assert "agent_memory_search_docs" in _tables(db_path)

    command.downgrade(cfg, down_revision)
    tables = _tables(db_path)
    assert "agent_memory_search_docs" not in tables
    assert "mcp_servers" in tables
