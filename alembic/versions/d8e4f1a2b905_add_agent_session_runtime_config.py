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


def _credentials_has_autoincrement() -> bool:
    bind = op.get_bind()
    ddl = bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'agent_anthropic_credentials'")
    ).scalar_one_or_none()
    return isinstance(ddl, str) and "AUTOINCREMENT" in ddl.upper()


def _rebuild_credentials(autoincrement: bool) -> None:
    bind = op.get_bind()
    bind.execute(sa.text("DROP TABLE IF EXISTS _alembic_tmp_agent_anthropic_credentials"))
    with op.batch_alter_table(
        "agent_anthropic_credentials", recreate="always", table_kwargs={"sqlite_autoincrement": autoincrement}
    ):
        pass


def _reserve_credential_ids() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    queries = ["SELECT max(credential_id) FROM agent_sessions"]
    if "api_calls" in tables:
        queries.append(
            "SELECT max(CAST(substr(provider, 7) AS INTEGER)) FROM api_calls "
            "WHERE provider GLOB 'agent-[0-9]*' AND substr(provider, 7) NOT GLOB '*[^0-9]*'"
        )
    if "system_setting" in tables:
        queries.append(
            "SELECT max(CAST(value AS INTEGER)) FROM system_setting "
            "WHERE key = 'agent_default_credential_id' AND value != '' AND value NOT GLOB '*[^0-9]*'"
        )
    highest = max(bind.execute(sa.text(query)).scalar_one() or 0 for query in queries)
    name = "agent_anthropic_credentials"
    params = {"name": name, "highest": highest}
    bind.execute(sa.text("UPDATE sqlite_sequence SET seq = max(seq, :highest) WHERE name = :name"), params)
    bind.execute(
        sa.text(
            "INSERT INTO sqlite_sequence(name, seq) SELECT :name, :highest "
            "WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = :name)"
        ),
        params,
    )


def upgrade() -> None:
    existing = {col["name"] for col in sa.inspect(op.get_bind()).get_columns("agent_sessions")}
    if "credential_id" not in existing:
        op.add_column("agent_sessions", sa.Column("credential_id", sa.Integer(), nullable=True))
    if "model" not in existing:
        op.add_column("agent_sessions", sa.Column("model", sa.String(length=128), nullable=True))
    if "reasoning_effort" not in existing:
        op.add_column("agent_sessions", sa.Column("reasoning_effort", sa.String(length=32), nullable=True))

    if op.get_bind().dialect.name == "sqlite":
        if not _credentials_has_autoincrement():
            _rebuild_credentials(True)
        _reserve_credential_ids()


def downgrade() -> None:
    """Drop session config columns while keeping SQLite credential AUTOINCREMENT reservation."""
    existing = {col["name"] for col in sa.inspect(op.get_bind()).get_columns("agent_sessions")}
    if "reasoning_effort" in existing:
        op.drop_column("agent_sessions", "reasoning_effort")
    if "model" in existing:
        op.drop_column("agent_sessions", "model")
    if "credential_id" in existing:
        op.drop_column("agent_sessions", "credential_id")
