"""Move the default Agent's session preferences to system settings."""

import sqlalchemy as sa

from alembic import op

revision: str = "d7a94c8621bf"
down_revision: str = "ce20ef9a01d7"
branch_labels = depends_on = None


def _ensure_sqlite_ddl_transaction(bind: sa.Connection) -> None:
    if bind.dialect.name != "sqlite":
        return
    raw = getattr(bind.connection, "dbapi_connection", None)
    inner = getattr(raw, "_connection", None)
    if raw is not None and not getattr(raw, "in_transaction", False) and not getattr(inner, "in_transaction", False):
        bind.exec_driver_sql("BEGIN")


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_sqlite_ddl_transaction(bind)
    row = (
        bind.execute(sa.text("SELECT model, reasoning_effort FROM agents WHERE user_id = 'default' AND is_default"))
        .mappings()
        .one_or_none()
    )
    if row:
        for field, raw in row.items():
            if value := (raw or "").strip():
                bind.execute(
                    sa.text(
                        "INSERT INTO system_setting (key, value, updated_at) VALUES (:key, :value, CURRENT_TIMESTAMP) "
                        "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP"
                    ),
                    {"key": f"agent_default_{field}", "value": value},
                )
    op.drop_column("agents", "model")
    op.drop_column("agents", "reasoning_effort")


def downgrade() -> None:
    bind = op.get_bind()
    _ensure_sqlite_ddl_transaction(bind)
    op.add_column("agents", sa.Column("model", sa.String, nullable=True))
    op.add_column("agents", sa.Column("reasoning_effort", sa.String, nullable=True))
    keys = "key IN ('agent_default_model', 'agent_default_reasoning_effort')"
    settings = {
        key: value.strip() or None
        for key, value in bind.execute(sa.text(f"SELECT key, value FROM system_setting WHERE {keys}"))
    }
    if any(settings.values()):
        bind.execute(
            sa.text(
                "UPDATE agents SET model = :model, reasoning_effort = :effort WHERE user_id = 'default' AND is_default"
            ),
            {"model": settings.get("agent_default_model"), "effort": settings.get("agent_default_reasoning_effort")},
        )
    bind.execute(sa.text(f"DELETE FROM system_setting WHERE {keys}"))
