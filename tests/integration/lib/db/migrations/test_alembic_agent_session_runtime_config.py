"""Alembic 迁移：agent_sessions 新增会话级 credential_id、model 与 reasoning_effort 列。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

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
