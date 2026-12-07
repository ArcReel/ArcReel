"""Agent connection ORM model (replaces legacy ``agent_anthropic_credentials``)."""

from __future__ import annotations

from sqlalchemy import JSON, Boolean, Float, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import DEFAULT_USER_ID, Base, TimestampMixin


class AgentConnection(TimestampMixin, Base):
    """Outbound agent connection supporting subscription OAuth and upstream API keys.

    Explicitly decouples ``auth_mode`` (``subscription`` / ``api_key``) from
    ``billing_mode`` (``metered`` / ``subscription``), while preserving integer primary keys
    so historical ``agent-<id>`` usage tags remain intact across the 1.0.0-rc migration.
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
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, default=DEFAULT_USER_ID)
    engine_kind: Mapped[str] = mapped_column(
        String(64), nullable=False, default="claude_code", server_default="claude_code"
    )
    auth_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="api_key", server_default="api_key")
    protocol: Mapped[str | None] = mapped_column(String(64), nullable=True)
    billing_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="metered", server_default="metered")
    engine_override: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    preset_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="__custom__", server_default="__custom__"
    )
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    haiku_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sonnet_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    opus_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    subagent_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    multiplier: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, server_default=text("1"))
    tier_bindings: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    cli_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    cli_args: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    state_dir: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    account_label: Mapped[str | None] = mapped_column(String(256), nullable=True)
    plan_tier: Mapped[str | None] = mapped_column(String(64), nullable=True)
