"""Agent direct connection ORM model (OAuth subscriptions and local ACP commands)."""

from sqlalchemy import JSON, Boolean, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import DEFAULT_USER_ID, Base, TimestampMixin


class AgentConnection(TimestampMixin, Base):
    """Direct agent connection for official OAuth subscriptions (``oauth``) and local ACP CLIs (``local_acp``).

    API-key upstream models live exclusively in unified API providers (``provider_credential`` /
    ``custom_provider``). Integer primary keys use ``sqlite_autoincrement=True`` so deleted
    connection IDs are never reused across session references or ``agent-<id>`` usage tags.
    """

    __tablename__ = "agent_connections"
    __table_args__ = (
        Index("ix_agent_connection_user", "user_id"),
        Index(
            "uq_agent_connection_one_active_per_user",
            "user_id",
            unique=True,
            sqlite_where=text("is_active = 1"),
            postgresql_where=text("is_active"),
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, default=DEFAULT_USER_ID)
    engine_kind: Mapped[str] = mapped_column(
        String, nullable=False, default="claude_code", server_default="claude_code"
    )
    auth_mode: Mapped[str] = mapped_column(String, nullable=False, default="oauth", server_default="oauth")
    billing_mode: Mapped[str] = mapped_column(
        String, nullable=False, default="subscription", server_default="subscription"
    )
    preset_id: Mapped[str | None] = mapped_column(String, nullable=True)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    models: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cli_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    cli_args: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    state_dir: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    account_label: Mapped[str | None] = mapped_column(String, nullable=True)
    plan_tier: Mapped[str | None] = mapped_column(String, nullable=True)
