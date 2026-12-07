"""Alembic migration test for the unified ``mcp_servers`` registry table."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from alembic import command


def _tables(db_path: Path) -> set[str]:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        rows = conn.execute(sa.text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()
    engine.dispose()
    return {row[0] for row in rows}


def test_upgrade_creates_mcp_servers_table_and_downgrade_drops_it(alembic_at, migration_revisions) -> None:
    revision, down_revision = migration_revisions("*_add_mcp_servers_table.py")
    cfg, db_path = alembic_at(down_revision)
    assert "mcp_servers" not in _tables(db_path)

    command.upgrade(cfg, revision)
    assert "mcp_servers" in _tables(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(sa.text("PRAGMA table_info(mcp_servers)")).fetchall()}
        insert = sa.text(
            "INSERT INTO mcp_servers (user_id, scope, scope_id, name, created_at, updated_at) "
            "VALUES (:user_id, :scope, :scope_id, 'demo', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        conn.execute(insert, {"user_id": "creator", "scope": "instance", "scope_id": ""})
        project = {"user_id": "creator", "scope": "project", "scope_id": "demo"}
        conn.execute(insert, project)
        conn.execute(insert, {**project, "scope_id": "another"})
        conn.execute(insert, {**project, "user_id": "another"})
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(insert, project)
    engine.dispose()
    assert {
        "scope",
        "scope_id",
        "name",
        "transport",
        "secret_env_json",
        "secret_headers_json",
        "oauth_relay_mode",
        "oauth_client_secret_enc",
    }.issubset(cols)

    command.downgrade(cfg, down_revision)
    assert "mcp_servers" not in _tables(db_path)
