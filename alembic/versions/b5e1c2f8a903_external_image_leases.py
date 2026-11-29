"""新增统一外部图片取图租约表（支持对象存储直签、对象存储中转与实例公网单文件回源）

Revision ID: b5e1c2f8a903
Revises: a3e8b1c4d7f2
Create Date: 2026-11-29 06:00:00.000000

新建 ``external_image_lease`` 表，统一登记 ``ingest:``、``task:`` 与 ``trial_run:`` 三类持有方的外部取图租约：
- 对象存储直签（``formal_object``）与中转副本（``s3_relay``）绑定 ``connection_id``；
- 实例公网单文件回源（``public_relay``）仅保存高熵凭证的 SHA-256 摘要（``token_sha256``）与数据根独立受管目录内
  的冻结文件名（``local_relpath``），``connection_id`` 为空，不受对象存储连接处置影响。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b5e1c2f8a903"
down_revision: str | Sequence[str] | None = "a3e8b1c4d7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "external_image_lease"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("lease_id", sa.String(length=64), nullable=False),
        sa.Column("holder_kind", sa.String(length=16), nullable=False),
        sa.Column("holder_id", sa.String(length=128), nullable=False),
        sa.Column("holder_key", sa.String(length=160), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("content_version_id", sa.String(length=64), nullable=True),
        sa.Column("content_digest", sa.String(length=64), nullable=False),
        sa.Column("file_ext", sa.String(length=16), nullable=False),
        sa.Column("content_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=True),
        sa.Column("bucket", sa.String(length=255), nullable=True),
        sa.Column("object_key", sa.Text(), nullable=True),
        sa.Column("relay_object_id", sa.Integer(), nullable=True),
        sa.Column("local_relpath", sa.String(length=128), nullable=True),
        sa.Column("token_sha256", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleanup_attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=128), nullable=True),
        sa.Column("cleaned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index("uq_external_image_lease_lease_id", _TABLE, ["lease_id"], unique=True)
    op.create_index("ix_external_image_lease_holder_key", _TABLE, ["holder_key"])
    op.create_index("ix_external_image_lease_state_next", _TABLE, ["state", "next_attempt_at"])
    op.create_index("ix_external_image_lease_connection", _TABLE, ["connection_id", "state"])
    op.create_index("ix_external_image_lease_relay_object", _TABLE, ["relay_object_id"])


def downgrade() -> None:
    op.drop_index("ix_external_image_lease_relay_object", table_name=_TABLE)
    op.drop_index("ix_external_image_lease_connection", table_name=_TABLE)
    op.drop_index("ix_external_image_lease_state_next", table_name=_TABLE)
    op.drop_index("ix_external_image_lease_holder_key", table_name=_TABLE)
    op.drop_index("uq_external_image_lease_lease_id", table_name=_TABLE)
    op.drop_table(_TABLE)
