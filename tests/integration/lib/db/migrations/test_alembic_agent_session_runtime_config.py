"""Alembic 迁移：agent_sessions 新增会话级 credential_id、model 与 reasoning_effort 列。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command

_GLOB = "*_add_agent_session_runtime_config.py"
_INSERT = (
    "INSERT INTO agent_sessions "
    "(id, sdk_session_id, project_name, title, status, user_id, created_at, updated_at) "
    "VALUES ('row-1', 'sdk-legacy-1', 'demo', '旧会话', 'idle', 'default', "
    "'2026-10-15 00:00:00', '2026-10-15 00:00:00')"
)


def _columns(engine: sa.Engine) -> set[str]:
    with engine.begin() as conn:
        return {row[1] for row in conn.execute(sa.text("PRAGMA table_info(agent_sessions)")).fetchall()}


def test_upgrade_adds_nullable_session_config_columns_and_preserves_legacy_rows(
    alembic_cfg: tuple[Config, Path], migration_revisions: Callable[[str], tuple[str, str]]
):
    revision, parent = migration_revisions(_GLOB)
    cfg, db_path = alembic_cfg
    command.upgrade(cfg, parent)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(_INSERT))

        command.upgrade(cfg, revision)

        with engine.begin() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT credential_id, model, reasoning_effort, title "
                    "FROM agent_sessions WHERE sdk_session_id = 'sdk-legacy-1'"
                )
            ).one()
        assert (row.credential_id, row.model, row.reasoning_effort, row.title) == (None, None, None, "旧会话")
    finally:
        engine.dispose()


def test_downgrade_drops_session_config_columns_and_keeps_rows(
    alembic_cfg: tuple[Config, Path], migration_revisions: Callable[[str], tuple[str, str]]
):
    revision, parent = migration_revisions(_GLOB)
    cfg, db_path = alembic_cfg
    command.upgrade(cfg, revision)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(_INSERT))
            conn.execute(
                sa.text(
                    "UPDATE agent_sessions SET credential_id = 7, model = 'claude-opus-4-6', "
                    "reasoning_effort = 'high' WHERE sdk_session_id = 'sdk-legacy-1'"
                )
            )

        command.downgrade(cfg, parent)

        assert not {"credential_id", "model", "reasoning_effort"} & _columns(engine)
        with engine.begin() as conn:
            title = conn.execute(
                sa.text("SELECT title FROM agent_sessions WHERE sdk_session_id = 'sdk-legacy-1'")
            ).scalar_one()
        assert title == "旧会话"
    finally:
        engine.dispose()


@pytest.mark.parametrize("default_id", [17, 51])
def test_sqlite_new_credentials_never_reuse_deleted_or_referenced_ids(alembic_cfg, migration_revisions, default_id):
    revision, parent = migration_revisions(_GLOB)
    cfg, db_path = alembic_cfg
    command.upgrade(cfg, parent)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as db:
            db.execute(
                sa.text(
                    "INSERT INTO api_calls(project_name, call_type, model, provider, started_at, created_at, updated_at) "
                    "VALUES ('demo','text','model','agent-45',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            db.execute(
                sa.text(
                    "INSERT INTO system_setting(key,value,updated_at) "
                    "VALUES ('agent_default_credential_id',:default_id,CURRENT_TIMESTAMP)"
                ),
                {"default_id": str(default_id)},
            )
        command.upgrade(cfg, revision)
        with engine.begin() as db:
            insert = sa.text(
                "INSERT INTO agent_anthropic_credentials(user_id,preset_id,display_name,base_url,api_key,is_active,created_at,updated_at) "
                "VALUES ('default','custom','GW','https://gw.example','test',0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP) RETURNING id"
            )
            first = db.execute(insert).scalar_one()
            assert first > max(45, default_id)
            db.execute(sa.text("DELETE FROM agent_anthropic_credentials WHERE id=:id"), {"id": first})
            second = db.execute(insert).scalar_one()
            assert second > first
            db.execute(sa.text("DELETE FROM agent_anthropic_credentials WHERE id=:id"), {"id": second})

        command.downgrade(cfg, parent)
        with engine.begin() as db:
            after_downgrade = db.execute(insert).scalar_one()
            assert after_downgrade > second

        with engine.begin() as db:
            db.execute(sa.text("ALTER TABLE agent_sessions ADD COLUMN credential_id INTEGER"))
        command.upgrade(cfg, revision)
        assert {"credential_id", "model", "reasoning_effort"} <= _columns(engine)

        with engine.begin() as db:
            db.execute(sa.text("ALTER TABLE agent_sessions DROP COLUMN reasoning_effort"))
        command.downgrade(cfg, parent)
        assert not ({"credential_id", "model", "reasoning_effort"} & _columns(engine))
    finally:
        engine.dispose()
