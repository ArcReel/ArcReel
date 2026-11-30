"""新增供应商模型级图片传入方式本地偏好列（custom_provider_model / builtin_provider_model）

Revision ID: c6f2d3a9b014
Revises: b5e1c2f8a903
Create Date: 2026-11-29 07:10:00.000000

为自定义供应商模型（``custom_provider_model``）与内置供应商模型本地状态（``builtin_provider_model``）
各新增可空列 ``image_input_mode``（``NULL`` 表示跟随端点默认，``"url"`` 表示通过外部图片 URL 传入），
以实例本地偏好保存模型级传图方式，不改动官方模型目录或市场条目定义。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c6f2d3a9b014"
down_revision: str | Sequence[str] | None = "b5e1c2f8a903"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("custom_provider_model", sa.Column("image_input_mode", sa.String(length=16), nullable=True))
    op.add_column("builtin_provider_model", sa.Column("image_input_mode", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("builtin_provider_model", "image_input_mode")
    op.drop_column("custom_provider_model", "image_input_mode")
