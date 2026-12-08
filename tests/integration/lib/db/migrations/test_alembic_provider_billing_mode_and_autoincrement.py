"""Alembic 迁移测试：provider_billing_mode_and_credential_autoincrement。

验证升级为 provider_credential 启用 SQLite AUTOINCREMENT、保留部分唯一索引、
为 provider_credential / custom_provider 新增 billing_mode 并回填 ark-agent-plan，
以及降级后列移除且保留 AUTOINCREMENT（不倒退主键复用语义）。
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command


def _column_map(db_path: Path, table: str) -> dict[str, dict[str, object]]:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        insp = sa.inspect(engine)
        return {str(col["name"]): dict(col) for col in insp.get_columns(table)}
    finally:
        engine.dispose()


def _table_sql(db_path: Path, table: str) -> str:
    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        return str(row[0]) if row and row[0] else ""


def _index_names(db_path: Path, table: str) -> set[str]:
    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=?", (table,)).fetchall()
        return {str(r[0]) for r in rows}


def test_provider_billing_mode_and_credential_autoincrement_migration(
    alembic_at: Callable[[str], tuple[Config, Path]],
    migration_revisions: Callable[[str], tuple[str, str]],
):
    revision, parent = migration_revisions("*_provider_billing_mode_and_credential_autoincrement.py")

    cfg, db_path = alembic_at(parent)
    assert "billing_mode" not in _column_map(db_path, "provider_credential")
    assert "billing_mode" not in _column_map(db_path, "custom_provider")

    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            """
            INSERT INTO provider_credential (provider, name, api_key, is_active, created_at, updated_at)
            VALUES ('ark', 'Ark PAYG', 'sk-payg', 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00'),
                   ('ark-agent-plan', 'Ark Agent', 'sk-plan', 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """
        )
        conn.execute(
            """
            INSERT INTO custom_provider (display_name, discovery_format, base_url, api_key, created_at, updated_at)
            VALUES ('My Relay', 'openai', 'https://relay.example.com', 'sk-relay', '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """
        )

    command.upgrade(cfg, revision)

    assert "billing_mode" in _column_map(db_path, "provider_credential")
    assert "billing_mode" in _column_map(db_path, "custom_provider")
    assert "AUTOINCREMENT" in _table_sql(db_path, "provider_credential").upper()
    assert {"ix_provider_credential_provider", "uq_provider_credential_one_active"} <= _index_names(
        db_path, "provider_credential"
    )

    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        rows = dict(conn.execute("SELECT provider, billing_mode FROM provider_credential").fetchall())
        assert rows == {"ark": "metered", "ark-agent-plan": "subscription"}
        custom_mode = conn.execute("SELECT billing_mode FROM custom_provider WHERE display_name='My Relay'").fetchone()
        assert custom_mode == ("metered",)

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO provider_credential (provider, name, api_key, is_active, billing_mode, created_at, updated_at)
                VALUES ('ark', 'Duplicate Active', 'sk-2', 1, 'metered', '2026-01-02 00:00:00', '2026-01-02 00:00:00')
                """
            )

        max_id = conn.execute("SELECT MAX(id) FROM provider_credential").fetchone()[0]
        conn.execute("DELETE FROM provider_credential WHERE id = ?", (max_id,))
        conn.execute(
            """
            INSERT INTO provider_credential (provider, name, api_key, is_active, billing_mode, created_at, updated_at)
            VALUES ('ark-coding-plan', 'Coding Key', 'sk-coding', 1, 'subscription', '2026-01-03 00:00:00', '2026-01-03 00:00:00')
            """
        )
        new_id = conn.execute("SELECT id FROM provider_credential WHERE provider='ark-coding-plan'").fetchone()[0]
        assert new_id > max_id

    command.downgrade(cfg, parent)
    assert "billing_mode" not in _column_map(db_path, "provider_credential")
    assert "billing_mode" not in _column_map(db_path, "custom_provider")
    assert "AUTOINCREMENT" in _table_sql(db_path, "provider_credential").upper()
    assert {"ix_provider_credential_provider", "uq_provider_credential_one_active"} <= _index_names(
        db_path, "provider_credential"
    )

    command.upgrade(cfg, revision)
    assert "billing_mode" in _column_map(db_path, "provider_credential")
    assert "billing_mode" in _column_map(db_path, "custom_provider")


@pytest.mark.parametrize("reupgrade", [False, True], ids=["downgrade", "round_trip"])
def test_rebuild_preserves_deleted_ids(alembic_at, migration_revisions, reupgrade):
    revision, parent = migration_revisions("*_provider_billing_mode_and_credential_autoincrement.py")
    cfg, db_path = alembic_at(revision)
    inserts = {
        "provider_credential": """
            INSERT INTO provider_credential (provider, name, is_active, created_at, updated_at)
            VALUES ('ark', ?, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """,
        "custom_provider": """
            INSERT INTO custom_provider (display_name, discovery_format, base_url, api_key, created_at, updated_at)
            VALUES (?, 'openai', 'https://relay.example.com', '', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """,
    }
    deletes = {
        "provider_credential": "DELETE FROM provider_credential WHERE id = 2",
        "custom_provider": "DELETE FROM custom_provider WHERE id = 2",
    }
    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        for table, statement in inserts.items():
            assert conn.execute(statement, ("one",)).lastrowid == 1
            assert conn.execute(statement, ("two",)).lastrowid == 2
            conn.execute(deletes[table])

    command.downgrade(cfg, parent)
    if reupgrade:
        command.upgrade(cfg, revision)

    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        for statement in inserts.values():
            new_id = conn.execute(statement, ("three",)).lastrowid
            assert new_id is not None
            assert new_id >= 3


def test_first_upgrade_reserves_deleted_builtin_credential_referenced_by_binding(alembic_at, migration_revisions):
    revision, parent = migration_revisions("*_provider_billing_mode_and_credential_autoincrement.py")
    cfg, db_path = alembic_at(parent)
    insert = """
        INSERT INTO provider_credential (provider, name, is_active, created_at, updated_at)
        VALUES ('ark', ?, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
    """
    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        assert conn.execute(insert, ("one",)).lastrowid == 1
        assert conn.execute(insert, ("two",)).lastrowid == 2
        conn.execute("""
            INSERT INTO asset_library_account
                (site, name, region, project_name, access_key_id, secret_access_key, created_at, updated_at)
            VALUES ('cn', 'library', 'cn', 'test', '', '', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """)
        conn.execute("""
            INSERT INTO asset_library_binding
                (account_id, credential_type, credential_id, confirmed_fingerprint, confirmed_at, created_at, updated_at)
            VALUES (1, 'builtin', 2, 'fingerprint', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """)
        conn.execute("DELETE FROM provider_credential WHERE id = 2")

    command.upgrade(cfg, revision)

    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        new_id = conn.execute(insert, ("three",)).lastrowid
        assert new_id is not None
        assert new_id >= 3
