"""统一 MCP 服务注册表（实例 / 项目 / 会话三层覆盖 + 加密密钥存储）

Revision ID: c3e5f8a2b194
Revises: a8d3f2c9e104
Create Date: 2026-12-07 12:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3e5f8a2b194"
down_revision: str | Sequence[str] | None = "a8d3f2c9e104"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mcp_servers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), server_default="default", nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="instance", nullable=False),
        sa.Column("scope_id", sa.String(length=128), server_default="", nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=True),
        sa.Column("transport", sa.String(length=16), server_default="stdio", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("override_mode", sa.String(length=16), server_default="define", nullable=False),
        sa.Column("command", sa.Text(), nullable=True),
        sa.Column("args_json", sa.JSON(), nullable=True),
        sa.Column("cwd", sa.Text(), nullable=True),
        sa.Column("env_json", sa.JSON(), nullable=True),
        sa.Column("secret_env_json", sa.JSON(), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("headers_json", sa.JSON(), nullable=True),
        sa.Column("secret_headers_json", sa.JSON(), nullable=True),
        sa.Column("oauth_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("oauth_relay_mode", sa.String(length=32), server_default="direct", nullable=False),
        sa.Column("oauth_client_id", sa.Text(), nullable=True),
        sa.Column("oauth_client_secret_enc", sa.Text(), nullable=True),
        sa.Column("oauth_authorization_url", sa.Text(), nullable=True),
        sa.Column("oauth_token_url", sa.Text(), nullable=True),
        sa.Column("oauth_scopes_json", sa.JSON(), nullable=True),
        sa.Column("source", sa.String(length=64), server_default="manual", nullable=False),
        sa.Column("needs_secrets", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("missing_secret_keys_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "scope", "scope_id", "name", name="uq_mcp_server_scope_name"),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("mcp_servers", schema=None) as batch_op:
        batch_op.create_index("ix_mcp_server_user_scope", ["user_id", "scope", "scope_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("mcp_servers", schema=None) as batch_op:
        batch_op.drop_index("ix_mcp_server_user_scope")
    op.drop_table("mcp_servers")
