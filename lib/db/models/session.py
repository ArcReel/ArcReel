"""Agent session ORM model."""

from typing import Any, Literal

from sqlalchemy import JSON, Boolean, ForeignKey, Index, Integer, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from lib.agent.permissions import DEFAULT_PERMISSION_MODE
from lib.db.base import Base, TimestampMixin, UserOwnedMixin


class AgentSession(TimestampMixin, UserOwnedMixin, Base):
    __tablename__ = "agent_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    sdk_session_id: Mapped[str] = mapped_column(String, unique=True)
    project_name: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, server_default="")
    status: Mapped[str] = mapped_column(String, server_default="idle")
    superseded_by: Mapped[str | None] = mapped_column(String, nullable=True)
    fork_parent_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    fork_anchor_uuid: Mapped[str | None] = mapped_column(String, nullable=True)
    source_kind: Mapped[str] = mapped_column(String, nullable=False, default="direct", server_default="direct")
    engine_kind: Mapped[str] = mapped_column(
        String, nullable=False, default="claude_code", server_default="claude_code"
    )
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    provider_id: Mapped[str | None] = mapped_column(String, nullable=True)
    credential_type: Mapped[str | None] = mapped_column(String, nullable=True)
    credential_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wire_protocol: Mapped[str | None] = mapped_column(String, nullable=True)
    state_namespace: Mapped[str | None] = mapped_column(String, nullable=True)
    engine_thread_id: Mapped[str | None] = mapped_column(String, nullable=True)
    account_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    permission_mode: Mapped[str] = mapped_column(
        String, nullable=False, default=DEFAULT_PERMISSION_MODE, server_default=DEFAULT_PERMISSION_MODE
    )
    archived_readonly: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    migration_status: Mapped[str | None] = mapped_column(String, nullable=True)
    handoff_metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String, nullable=True)
    context_usage_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    __table_args__ = (
        Index("idx_agent_sessions_project", "project_name", "updated_at"),
        Index("idx_agent_sessions_status", "status"),
    )


class SessionInput(Base):
    """An input owned by the server until a matching engine receipt reaches the event log."""

    __tablename__ = "agent_session_inputs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.sdk_session_id", ondelete="CASCADE"))
    client_key: Mapped[str] = mapped_column(String)
    entry: Mapped[dict[str, Any]] = mapped_column(JSON)
    position: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[Literal["queued", "delivering", "accepted", "unknown"]] = mapped_column(String, default="queued")
    command_id: Mapped[str | None] = mapped_column(String)

    __table_args__ = (UniqueConstraint("session_id", "client_key", name="uq_session_input_key"),)
