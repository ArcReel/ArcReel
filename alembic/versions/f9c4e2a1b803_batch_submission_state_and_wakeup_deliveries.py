"""批次提交状态与持久完成唤醒投递表

Revision ID: f9c4e2a1b803
Revises: e9a1c3f4d812
Create Date: 2026-12-07 02:00:00.000000

1. 为 ``batches`` 新增 ``submission_state``（存量行默认 ``submitted``）、``origin_session_id``
   与 ``origin_tool_call_id``，避免批次仍在逐个入队时被提前判为终态。
2. 新建 ``agent_wakeup_deliveries`` 表，持久化 per-session 的异步批次/托管子任务完成唤醒状态机
   （``pending`` -> ``dispatched`` -> ``acknowledged`` / ``suppressed``）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f9c4e2a1b803"
down_revision: str | Sequence[str] | None = "e9a1c3f4d812"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("batches", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("submission_state", sa.String(length=32), nullable=False, server_default="submitted")
        )
        batch_op.add_column(sa.Column("origin_session_id", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("origin_tool_call_id", sa.String(), nullable=True))
        batch_op.create_index(batch_op.f("ix_batches_origin_session_id"), ["origin_session_id"], unique=False)

    op.create_table(
        "agent_wakeup_deliveries",
        sa.Column("delivery_id", sa.String(), nullable=False),
        sa.Column("origin_session_id", sa.String(), nullable=False),
        sa.Column("project_name", sa.String(), nullable=False),
        sa.Column("tool_call_id", sa.String(), nullable=True),
        sa.Column("source_kind", sa.String(length=32), nullable=False, server_default="generation_batch"),
        sa.Column("batch_id", sa.String(), nullable=True),
        sa.Column("delegated_session_id", sa.String(), nullable=True),
        sa.Column("operation", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("suppression_reason", sa.String(length=128), nullable=True),
        sa.Column("terminal_payload_json", sa.Text(), nullable=True),
        sa.Column("dispatch_attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suppressed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["batches.batch_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("delivery_id"),
    )
    with op.batch_alter_table("agent_wakeup_deliveries", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_agent_wakeup_deliveries_user_id"), ["user_id"], unique=False)
        batch_op.create_index("idx_wakeup_deliveries_session_status", ["origin_session_id", "status"], unique=False)
        batch_op.create_index("idx_wakeup_deliveries_status", ["status"], unique=False)
        batch_op.create_index("idx_wakeup_deliveries_batch", ["batch_id"], unique=False)
        batch_op.create_index(
            "uq_wakeup_deliveries_session_batch",
            ["origin_session_id", "batch_id"],
            unique=True,
            sqlite_where=sa.text("batch_id IS NOT NULL"),
            postgresql_where=sa.text("batch_id IS NOT NULL"),
        )
        batch_op.create_index(
            "uq_wakeup_deliveries_session_delegated",
            ["origin_session_id", "delegated_session_id"],
            unique=True,
            sqlite_where=sa.text("delegated_session_id IS NOT NULL"),
            postgresql_where=sa.text("delegated_session_id IS NOT NULL"),
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_wakeup_deliveries", schema=None) as batch_op:
        batch_op.drop_index("uq_wakeup_deliveries_session_delegated")
        batch_op.drop_index("uq_wakeup_deliveries_session_batch")
        batch_op.drop_index("idx_wakeup_deliveries_batch")
        batch_op.drop_index("idx_wakeup_deliveries_status")
        batch_op.drop_index("idx_wakeup_deliveries_session_status")
        batch_op.drop_index(batch_op.f("ix_agent_wakeup_deliveries_user_id"))
    op.drop_table("agent_wakeup_deliveries")

    with op.batch_alter_table("batches", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_batches_origin_session_id"))
        batch_op.drop_column("origin_tool_call_id")
        batch_op.drop_column("origin_session_id")
        batch_op.drop_column("submission_state")
