"""Persistent per-session wakeup delivery ORM model."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import Base, TimestampMixin, UserOwnedMixin


class AgentWakeupDelivery(TimestampMixin, UserOwnedMixin, Base):
    """Per-session completion wakeup record for async generation batches and delegated tasks.

    Lifecycle: ``pending`` -> ``dispatched`` -> ``acknowledged`` | ``suppressed``.
    """

    __tablename__ = "agent_wakeup_deliveries"

    delivery_id: Mapped[str] = mapped_column(String, primary_key=True)
    origin_session_id: Mapped[str] = mapped_column(String, nullable=False)
    project_name: Mapped[str] = mapped_column(String, nullable=False)
    tool_call_id: Mapped[str | None] = mapped_column(String, nullable=True)
    source_kind: Mapped[str] = mapped_column(String, nullable=False, server_default="generation_batch")
    batch_id: Mapped[str | None] = mapped_column(ForeignKey("batches.batch_id", ondelete="CASCADE"), nullable=True)
    delegated_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    operation: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending", server_default="pending")
    suppression_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    terminal_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    dispatch_attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suppressed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_wakeup_deliveries_session_status", "origin_session_id", "status"),
        Index("idx_wakeup_deliveries_status", "status"),
        Index("idx_wakeup_deliveries_batch", "batch_id"),
        Index(
            "uq_wakeup_deliveries_session_batch",
            "origin_session_id",
            "batch_id",
            unique=True,
            sqlite_where=text("batch_id IS NOT NULL"),
            postgresql_where=text("batch_id IS NOT NULL"),
        ),
        Index(
            "uq_wakeup_deliveries_session_delegated",
            "origin_session_id",
            "delegated_session_id",
            unique=True,
            sqlite_where=text("delegated_session_id IS NOT NULL"),
            postgresql_where=text("delegated_session_id IS NOT NULL"),
        ),
    )
