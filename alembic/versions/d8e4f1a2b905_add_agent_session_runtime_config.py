"""Agent 会话元数据新增会话级凭证、主对话模型与推理强度列

Revision ID: d8e4f1a2b905
Revises: c6f2d3a9b014
Create Date: 2026-12-01 17:15:00.000000

为 ``agent_sessions`` 新增三个可空列：``credential_id``、``model`` 与 ``reasoning_effort``。
``credential_id`` 不建外键与级联置空，保留被删凭证的原始 ID 以便区分「所引凭证已删除」
与「尚未初始化的旧会话」。存量会话三列均为 ``NULL``，首次恢复时按当前可解析默认初始化一次。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8e4f1a2b905"
down_revision: str | Sequence[str] | None = "c6f2d3a9b014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_sessions", sa.Column("credential_id", sa.Integer(), nullable=True))
    op.add_column("agent_sessions", sa.Column("model", sa.String(length=128), nullable=True))
    op.add_column("agent_sessions", sa.Column("reasoning_effort", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_sessions", "reasoning_effort")
    op.drop_column("agent_sessions", "model")
    op.drop_column("agent_sessions", "credential_id")
