"""Task queue ORM models."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import Base, UserOwnedMixin

PENDING_EVALUATIONS = ("queued", "preparing", "sending")
PENDING_PICKS = ("waiting", "picking")
_ACTIVE = text("eval_state IN ('queued','preparing','sending') OR pick_state IN ('waiting','picking')")
_EVAL_QUEUED = text("eval_state = 'queued'")
_PICK_WAITING = text("pick_state = 'waiting'")
_PICK_PICKING = text("pick_state = 'picking'")


class Task(UserOwnedMixin, Base):
    __tablename__ = "tasks"

    task_id: Mapped[str] = mapped_column(String, primary_key=True)
    batch_id: Mapped[str | None] = mapped_column(ForeignKey("batches.batch_id"), index=True)
    scope_kind: Mapped[str] = mapped_column(String, server_default="project")
    project_name: Mapped[str | None] = mapped_column(String)
    client_request_id: Mapped[str | None] = mapped_column(String)
    candidate_group_id: Mapped[str | None] = mapped_column(String, index=True)
    candidate_index: Mapped[int | None] = mapped_column(Integer)
    eval_state: Mapped[str | None] = mapped_column(String)
    eval_reason: Mapped[str | None] = mapped_column(String)
    eval_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pick_state: Mapped[str | None] = mapped_column(String)
    task_type: Mapped[str] = mapped_column(String, nullable=False)
    media_type: Mapped[str] = mapped_column(String, nullable=False)
    resource_id: Mapped[str] = mapped_column(String, nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String)
    script_file: Mapped[str | None] = mapped_column(String)
    payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String, nullable=False)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error_message: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String, nullable=False, server_default="webui")
    dependency_task_id: Mapped[str | None] = mapped_column(String)
    dependency_group: Mapped[str | None] = mapped_column(String)
    dependency_index: Mapped[int | None] = mapped_column(Integer)
    cancelled_by: Mapped[str | None] = mapped_column(String)
    provider_id: Mapped[str | None] = mapped_column(String)
    provider_job_id: Mapped[str | None] = mapped_column(String)
    provider_endpoint: Mapped[str | None] = mapped_column(String)
    submitted_base_url: Mapped[str | None] = mapped_column(Text)
    execution_checkpoint_json: Mapped[Any | None] = mapped_column(JSON)
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index(
            "idx_tasks_post_generation",
            "eval_state",
            "pick_state",
            "eval_changed_at",
            sqlite_where=_ACTIVE,
            postgresql_where=_ACTIVE,
        ),
        Index(
            "idx_tasks_eval_queued",
            "queued_at",
            "task_id",
            sqlite_where=_EVAL_QUEUED,
            postgresql_where=_EVAL_QUEUED,
        ),
        Index(
            "idx_tasks_pick_waiting",
            "queued_at",
            "task_id",
            sqlite_where=_PICK_WAITING,
            postgresql_where=_PICK_WAITING,
        ),
        Index(
            "idx_tasks_pick_picking",
            "queued_at",
            sqlite_where=_PICK_PICKING,
            postgresql_where=_PICK_PICKING,
        ),
        Index("idx_tasks_scope_user_updated", "scope_kind", "user_id", "updated_at"),
        Index("idx_tasks_status_queued_at", "status", "queued_at"),
        Index("idx_tasks_project_updated_at", "project_name", "updated_at"),
        Index("idx_tasks_project_status_updated", "project_name", "status", "updated_at"),
        Index("idx_tasks_updated_queued", "updated_at", "queued_at"),
        Index("idx_tasks_status_media_queued", "status", "media_type", "queued_at"),
        Index("idx_tasks_dependency_task_id", "dependency_task_id"),
        Index("idx_tasks_status_provider_queued", "status", "provider_id", "queued_at"),
        Index(
            "idx_tasks_dedupe_active",
            "project_name",
            "user_id",
            "task_type",
            "resource_id",
            text("COALESCE(script_file, '')"),
            text("COALESCE(resource_type, '')"),
            text("COALESCE(candidate_index, 0)"),
            unique=True,
            sqlite_where=text(
                "status IN ('queued', 'running') AND scope_kind = 'project' AND task_type NOT IN ('free_image', 'free_video')"
            ),
            postgresql_where=text(
                "status IN ('queued', 'running') AND scope_kind = 'project' AND task_type NOT IN ('free_image', 'free_video')"
            ),
        ),
    )


class GenerationBatch(UserOwnedMixin, Base):
    __tablename__ = "batches"

    batch_id: Mapped[str] = mapped_column(String, primary_key=True)
    scope_kind: Mapped[str] = mapped_column(String, server_default="project")
    project_name: Mapped[str | None] = mapped_column(String)
    client_request_id: Mapped[str | None] = mapped_column(String)
    operation: Mapped[str] = mapped_column(String, nullable=False)
    requested_json: Mapped[Any] = mapped_column(JSON, nullable=False)
    blocked_json: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False)
    submission_state: Mapped[str] = mapped_column(
        String, nullable=False, default="submitting", server_default="submitted"
    )
    origin_session_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    origin_tool_call_id: Mapped[str | None] = mapped_column(String, nullable=True)
    origin_input_command: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index(
            "uq_batches_client_request",
            "user_id",
            "scope_kind",
            text("COALESCE(project_name, '')"),
            "client_request_id",
            unique=True,
            sqlite_where=text("client_request_id IS NOT NULL"),
            postgresql_where=text("client_request_id IS NOT NULL"),
        ),
    )


class BatchTask(Base):
    __tablename__ = "batch_tasks"

    batch_id: Mapped[str] = mapped_column(ForeignKey("batches.batch_id", ondelete="CASCADE"), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.task_id"), primary_key=True)
    unit_id: Mapped[str] = mapped_column(String)
    additional_unit_ids: Mapped[list[str] | None] = mapped_column(JSON)
    candidate_index: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    deduped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    __table_args__ = (
        UniqueConstraint("batch_id", "unit_id", "candidate_index", name="uq_batch_tasks_batch_unit"),
        Index("idx_batch_tasks_task_id", "task_id", "batch_id"),
    )


class WorkerLease(Base):
    __tablename__ = "worker_lease"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    owner_id: Mapped[str] = mapped_column(String, nullable=False)
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
