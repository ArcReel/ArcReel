"""Add hot-path composite and partial indexes for tasks, batch_tasks, api_calls, global_materials, and assets.

Revision ID: b8e4c1d9f207
Revises: d7a94c8621bf
Create Date: 2026-12-25 17:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b8e4c1d9f207"
down_revision: str | Sequence[str] | None = "d7a94c8621bf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # tasks
    op.create_index("idx_tasks_project_status_updated", "tasks", ["project_name", "status", "updated_at"])
    op.create_index("idx_tasks_updated_queued", "tasks", ["updated_at", "queued_at"])
    op.create_index("idx_tasks_status_media_queued", "tasks", ["status", "media_type", "queued_at"])

    # batch_tasks
    op.create_index("idx_batch_tasks_task_id", "batch_tasks", ["task_id", "batch_id"])

    # api_calls
    task_not_null = sa.text("task_id IS NOT NULL")
    op.create_index(
        "idx_api_calls_task_started_id",
        "api_calls",
        ["task_id", "started_at", "id"],
        sqlite_where=task_not_null,
        postgresql_where=task_not_null,
    )
    session_not_null = sa.text("session_id IS NOT NULL")
    op.create_index(
        "idx_api_calls_session_started",
        "api_calls",
        ["session_id", "started_at", "id"],
        sqlite_where=session_not_null,
        postgresql_where=session_not_null,
    )
    op.create_index("idx_api_calls_project_started_id", "api_calls", ["project_name", "started_at", "id"])
    op.create_index("idx_api_calls_filter_opts", "api_calls", ["provider", "model", "purpose"])
    display_name_not_null = sa.text("provider_display_name IS NOT NULL")
    op.create_index(
        "idx_api_calls_provider_display_name",
        "api_calls",
        ["provider", "id"],
        sqlite_where=display_name_not_null,
        postgresql_where=display_name_not_null,
    )

    # global_materials
    op.create_index("idx_global_materials_created_id", "global_materials", ["created_at", "id"])
    op.create_index("idx_global_materials_updated_id", "global_materials", ["updated_at", "id"])

    # assets
    op.create_index("idx_assets_updated_id", "assets", ["updated_at", "id"])


def downgrade() -> None:
    op.drop_index("idx_assets_updated_id", table_name="assets")
    op.drop_index("idx_global_materials_updated_id", table_name="global_materials")
    op.drop_index("idx_global_materials_created_id", table_name="global_materials")
    op.drop_index("idx_api_calls_provider_display_name", table_name="api_calls")
    op.drop_index("idx_api_calls_filter_opts", table_name="api_calls")
    op.drop_index("idx_api_calls_project_started_id", table_name="api_calls")
    op.drop_index("idx_api_calls_session_started", table_name="api_calls")
    op.drop_index("idx_api_calls_task_started_id", table_name="api_calls")
    op.drop_index("idx_batch_tasks_task_id", table_name="batch_tasks")
    op.drop_index("idx_tasks_status_media_queued", table_name="tasks")
    op.drop_index("idx_tasks_updated_queued", table_name="tasks")
    op.drop_index("idx_tasks_project_status_updated", table_name="tasks")
