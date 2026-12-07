"""Unified MCP server registry ORM model (instance -> project -> session scopes)."""

from __future__ import annotations

from sqlalchemy import JSON, Boolean, Index, String, Text, UniqueConstraint, false, true
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import DEFAULT_USER_ID, Base, TimestampMixin


class McpServer(TimestampMixin, Base):
    """Persistent third-party MCP server entry with encrypted secrets and Phase-2 OAuth metadata."""

    __tablename__ = "mcp_servers"
    __table_args__ = (
        UniqueConstraint("user_id", "scope", "scope_id", "name", name="uq_mcp_server_scope_name"),
        Index("ix_mcp_server_user_scope", "user_id", "scope", "scope_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, default=DEFAULT_USER_ID, server_default="default")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="instance", server_default="instance")
    scope_id: Mapped[str] = mapped_column(String(128), nullable=False, default="", server_default="")
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    transport: Mapped[str] = mapped_column(String(16), nullable=False, default="stdio", server_default="stdio")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    override_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="define", server_default="define")

    command: Mapped[str | None] = mapped_column(Text, nullable=True)
    args_json: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    cwd: Mapped[str | None] = mapped_column(Text, nullable=True)
    env_json: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    secret_env_json: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)

    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    headers_json: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    secret_headers_json: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)

    oauth_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    oauth_relay_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="direct", server_default="direct")
    oauth_client_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_client_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_authorization_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_token_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    oauth_scopes_json: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    source: Mapped[str] = mapped_column(String(64), nullable=False, default="manual", server_default="manual")
    needs_secrets: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    missing_secret_keys_json: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
