"""Alembic 迁移：agent_sessions 新增上下文窗口用量快照列 context_usage_json。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config

from alembic import command

_GLOB = "*_add_agent_session_context_usage.py"
_INSERT = (
    "INSERT INTO agent_sessions "
    "(id, sdk_session_id, project_name, title, status, user_id, created_at, updated_at) "
    "VALUES ('row-1', 'sdk-legacy-1', 'demo', '旧会话', 'idle', 'default', "
    "'2026-10-15 00:00:00', '2026-10-15 00:00:00')"
)


def _columns(engine: sa.Engine) -> set[str]:
    with engine.begin() as conn:
        return {row[1] for row in conn.execute(sa.text("PRAGMA table_info(agent_sessions)")).fetchall()}


def test_upgrade_adds_nullable_context_usage_column_and_preserves_rows(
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

        assert "context_usage_json" in _columns(engine)
        with engine.begin() as conn:
            row = conn.execute(
                sa.text("SELECT context_usage_json, title FROM agent_sessions WHERE sdk_session_id = 'sdk-legacy-1'")
            ).one()
        assert (row.context_usage_json, row.title) == (None, "旧会话")
    finally:
        engine.dispose()


def test_downgrade_drops_context_usage_column_and_keeps_rows(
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
                    "UPDATE agent_sessions SET context_usage_json = :payload WHERE sdk_session_id = 'sdk-legacy-1'"
                ),
                {"payload": ('{"source":"sdk_context_usage","used_tokens":1000,"max_tokens":10000,"percentage":10.0}')},
            )

        command.downgrade(cfg, parent)

        assert "context_usage_json" not in _columns(engine)
        with engine.begin() as conn:
            title = conn.execute(
                sa.text("SELECT title FROM agent_sessions WHERE sdk_session_id = 'sdk-legacy-1'")
            ).scalar_one()
        assert title == "旧会话"
    finally:
        engine.dispose()
