"""Agent 会话元数据新增上下文窗口用量快照列

Revision ID: e9a1c3f4d812
Revises: d8e4f1a2b905
Create Date: 2026-12-01 18:05:00.000000

为 ``agent_sessions`` 新增可空文本列 ``context_usage_json``，用于以单一原子 JSON
快照持久化会话最后一次观测到的上下文窗口用量（来源、模型、已用/上限 token 与占比）。
存量会话默认为 ``NULL``；切换模型/凭证、会话重置或创建分支会话时置空。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e9a1c3f4d812"
down_revision: str | Sequence[str] | None = "d8e4f1a2b905"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_sessions", sa.Column("context_usage_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_sessions", "context_usage_json")
