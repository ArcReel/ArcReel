"""Frozen v0.40.0 baseline schema (squashed from 88 pre-v0.40.0 migrations).

Revision ID: e9a1c3f4d812
Revises:
Create Date: 2026-12-09 00:00:00.000000

Squashes the 88 pre-v0.40.0 migrations into a single deterministic baseline root
revision preserving the exact v0.40.0 revision ID (``e9a1c3f4d812``) so that:

- Fresh installs run ``e9a1c3f4d812`` followed by all 7 post-v0.40.0 migrations.
- Existing v0.40.0 databases (already at ``e9a1c3f4d812``) advance directly
  through the 7 post-v0.40.0 migrations.
- Existing ``:edge`` databases continue linearly from their current revision.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "e9a1c3f4d812"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HIDDEN_AGNES_MODELS: tuple[tuple[str, str], ...] = (
    ("agnes", "agnes-2.0-flash"),
    ("agnes", "agnes-image-2.1-flash"),
    ("agnes", "agnes-video-v2.0"),
)


def _legacy_sqlite_varchar_timestamp() -> sa.types.TypeEngine:
    """Match v0.40.0 DDL: TIMESTAMPTZ on PostgreSQL, legacy VARCHAR on SQLite."""
    return sa.DateTime(timezone=True).with_variant(sa.String(), "sqlite")


def upgrade() -> None:
    """Create the frozen v0.40.0 schema and baseline seed rows."""
    now = datetime.now(UTC)

    users_table = op.create_table(
        "users",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("role", sa.String(), server_default="user", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )
    op.execute(
        users_table.insert().values(
            id="default",
            username="admin",
            role="admin",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
    )

    op.create_table(
        "agent_anthropic_credentials",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), server_default="default", nullable=False),
        sa.Column("preset_id", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("api_key", sa.Text(), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("haiku_model", sa.String(length=128), nullable=True),
        sa.Column("sonnet_model", sa.String(length=128), nullable=True),
        sa.Column("opus_model", sa.String(length=128), nullable=True),
        sa.Column("subagent_model", sa.String(length=128), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("multiplier", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("tier_bindings", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_agent_credential_user", "agent_anthropic_credentials", ["user_id"], unique=False)
    op.create_index(
        "uq_agent_credential_one_active_per_user",
        "agent_anthropic_credentials",
        ["user_id"],
        unique=True,
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active"),
    )

    op.create_table(
        "assets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("voice_style", sa.Text(), nullable=False),
        sa.Column("image_path", sa.String(length=500), nullable=True),
        sa.Column("source_project", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("audio_path", sa.String(length=500), nullable=True),
        sa.Column("image_digest", sa.String(length=64), nullable=True),
        sa.Column("image_content_id", sa.String(length=64), nullable=True),
        sa.Column("image_storage", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("type", "name", name="uq_asset_type_name"),
    )
    op.create_index("ix_asset_type", "assets", ["type"], unique=False)
    op.create_index("ix_asset_name", "assets", ["name"], unique=False)

    op.create_table(
        "asset_library_account",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("site", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=False),
        sa.Column("project_name", sa.String(length=128), nullable=False),
        sa.Column("access_key_id", sa.Text(), nullable=False),
        sa.Column("secret_access_key", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )

    builtin_model_table = op.create_table(
        "builtin_provider_model",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("provider_id", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("user_added", sa.Boolean(), nullable=False),
        sa.Column("media_type", sa.String(length=16), nullable=True),
        sa.Column("multiplier", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("entry_binding", sa.String(length=255), nullable=True),
        sa.Column("capability_overrides", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("endpoint", sa.String(length=64), nullable=True),
        sa.Column("image_input_mode", sa.String(length=16), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_id", "model_id", name="uq_builtin_provider_model"),
    )
    op.create_index("ix_builtin_provider_model_provider_id", "builtin_provider_model", ["provider_id"], unique=False)
    op.bulk_insert(
        builtin_model_table,
        [
            {
                "provider_id": provider_id,
                "model_id": model_id,
                "enabled": False,
                "user_added": False,
                "multiplier": 1.0,
                "created_at": now,
                "updated_at": now,
            }
            for provider_id, model_id in _HIDDEN_AGNES_MODELS
        ],
    )

    op.create_table(
        "catalog_official_sync",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("dataset_version", sa.String(length=32), nullable=True),
        sa.Column("catalog", sa.LargeBinary(), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "catalog_user_entry",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("maker", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("media_type", sa.String(length=16), nullable=False),
        sa.Column("entry", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_created", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("maker", "name", "media_type", name="uq_catalog_user_entry"),
    )

    op.create_table(
        "custom_endpoint",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("schema_version", sa.String(length=32), nullable=False),
        sa.Column("media_type", sa.String(length=16), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "custom_provider",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("api_key", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("discovery_format", sa.String(length=32), nullable=False),
        sa.Column("image_max_workers", sa.Integer(), nullable=True),
        sa.Column("video_max_workers", sa.Integer(), nullable=True),
        sa.Column("audio_max_workers", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "image_max_workers IS NULL OR image_max_workers >= 1",
            name="ck_custom_provider_image_max_workers_positive",
        ),
        sa.CheckConstraint(
            "video_max_workers IS NULL OR video_max_workers >= 1",
            name="ck_custom_provider_video_max_workers_positive",
        ),
        sa.CheckConstraint(
            "audio_max_workers IS NULL OR audio_max_workers >= 1",
            name="ck_custom_provider_audio_max_workers_positive",
        ),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )

    op.create_table(
        "external_image_lease",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("lease_id", sa.String(length=64), nullable=False),
        sa.Column("holder_kind", sa.String(length=16), nullable=False),
        sa.Column("holder_id", sa.String(length=128), nullable=False),
        sa.Column("holder_key", sa.String(length=160), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("content_version_id", sa.String(length=64), nullable=True),
        sa.Column("content_digest", sa.String(length=64), nullable=False),
        sa.Column("file_ext", sa.String(length=16), nullable=False),
        sa.Column("content_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=True),
        sa.Column("bucket", sa.String(length=255), nullable=True),
        sa.Column("object_key", sa.Text(), nullable=True),
        sa.Column("relay_object_id", sa.Integer(), nullable=True),
        sa.Column("local_relpath", sa.String(length=128), nullable=True),
        sa.Column("token_sha256", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleanup_attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=128), nullable=True),
        sa.Column("cleaned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index("uq_external_image_lease_lease_id", "external_image_lease", ["lease_id"], unique=True)
    op.create_index("ix_external_image_lease_holder_key", "external_image_lease", ["holder_key"], unique=False)
    op.create_index(
        "ix_external_image_lease_state_next",
        "external_image_lease",
        ["state", "next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "ix_external_image_lease_connection",
        "external_image_lease",
        ["connection_id", "state"],
        unique=False,
    )
    op.create_index("ix_external_image_lease_relay_object", "external_image_lease", ["relay_object_id"], unique=False)

    op.create_table(
        "market_source",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("address", sa.String(length=2048), nullable=False),
        sa.Column("index_url", sa.String(length=2048), nullable=False),
        sa.Column("canonical_key", sa.String(length=2048), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("cached_index", sa.JSON(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("etag", sa.String(length=512), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("canonical_key"),
        sqlite_autoincrement=True,
    )

    op.create_table(
        "object_storage_connection",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("bucket", sa.String(length=255), nullable=False),
        sa.Column("access_key_id", sa.Text(), nullable=False),
        sa.Column("secret_access_key", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("slot", sa.Integer(), nullable=True),
        sa.Column("addressing_style", sa.String(length=16), server_default="auto", nullable=False),
        sa.Column("needs_endpoint_review", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("relocating", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("relocate_delete_remote", sa.Boolean(), nullable=True),
        sa.Column("relocate_mode", sa.String(length=16), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index("uq_object_storage_connection_slot", "object_storage_connection", ["slot"], unique=True)

    op.create_table(
        "object_storage_formal_object",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("bucket", sa.String(length=255), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("content_digest", sa.String(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("created_attempt", sa.String(length=32), nullable=True),
        sa.Column("delete_attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=128), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "uq_object_storage_formal_object_key",
        "object_storage_formal_object",
        ["connection_id", "bucket", "object_key"],
        unique=True,
    )
    op.create_index(
        "ix_object_storage_formal_object_state_next",
        "object_storage_formal_object",
        ["state", "next_attempt_at"],
        unique=False,
    )

    op.create_table(
        "object_storage_formal_object_ref",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("object_id", sa.Integer(), nullable=False),
        sa.Column("project_name", sa.String(length=255), nullable=False),
        sa.Column("content_version_id", sa.String(length=64), nullable=True),
        sa.Column("attempt_id", sa.String(length=32), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_object_storage_formal_object_ref_object",
        "object_storage_formal_object_ref",
        ["object_id"],
        unique=False,
    )
    op.create_index(
        "ix_object_storage_formal_object_ref_version",
        "object_storage_formal_object_ref",
        ["project_name", "content_version_id"],
        unique=False,
    )
    op.create_index(
        "ix_object_storage_formal_object_ref_attempt",
        "object_storage_formal_object_ref",
        ["attempt_id"],
        unique=False,
    )

    op.create_table(
        "object_storage_relay_object",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("bucket", sa.String(length=255), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("link_id", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("url_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delete_attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=128), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_object_storage_relay_object_state_next",
        "object_storage_relay_object",
        ["state", "next_attempt_at"],
        unique=False,
    )

    op.create_table(
        "provider_asset_link",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_name", sa.String(length=255), nullable=False),
        sa.Column("content_version_id", sa.String(length=64), nullable=False),
        sa.Column("content_digest", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("locator_path", sa.Text(), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("site", sa.String(length=16), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=False),
        sa.Column("provider_project_name", sa.String(length=128), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("provider_asset_id", sa.Text(), nullable=True),
        sa.Column("provider_group_id", sa.Text(), nullable=True),
        sa.Column("submit_name", sa.String(length=64), nullable=False),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("check_error", sa.String(length=128), nullable=True),
        sa.Column("selected", sa.Boolean(), nullable=False),
        sa.Column("unlinked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check_attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("account_identity", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_provider_asset_link_content_version",
        "provider_asset_link",
        ["project_name", "content_version_id"],
        unique=False,
    )
    op.create_index("ix_provider_asset_link_next_check_at", "provider_asset_link", ["next_check_at"], unique=False)
    op.create_index(
        "uq_provider_asset_link_selected",
        "provider_asset_link",
        ["project_name", "content_version_id", "account_identity", "site", "region", "provider_project_name"],
        unique=True,
        sqlite_where=sa.text("selected = 1"),
        postgresql_where=sa.text("selected"),
    )

    op.create_table(
        "provider_config",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("is_secret", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "key", name="uq_provider_key"),
    )
    op.create_index("ix_provider_config_provider", "provider_config", ["provider"], unique=False)

    op.create_table(
        "provider_credential",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("api_key", sa.Text(), nullable=True),
        sa.Column("credentials_path", sa.Text(), nullable=True),
        sa.Column("base_url", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("access_key", sa.Text(), nullable=True),
        sa.Column("secret_key", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_provider_credential_provider", "provider_credential", ["provider"], unique=False)
    op.create_index(
        "uq_provider_credential_one_active",
        "provider_credential",
        ["provider"],
        unique=True,
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active"),
    )

    op.create_table(
        "system_setting",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key"),
    )

    op.create_table(
        "worker_lease",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("lease_until", sa.Float(), nullable=False),
        sa.Column("updated_at", _legacy_sqlite_varchar_timestamp(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )

    op.create_table(
        "agent_session_entries",
        sa.Column("project_key", sa.String(), nullable=False),
        sa.Column("session_id", sa.String(), nullable=False),
        sa.Column("subpath", sa.String(), server_default="", nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("uuid", sa.String(), nullable=True),
        sa.Column("entry_type", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("mtime_ms", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_key", "session_id", "subpath", "seq"),
    )
    op.create_index(
        "idx_agent_entries_listing",
        "agent_session_entries",
        ["project_key", "session_id", "mtime_ms"],
        unique=False,
    )
    op.create_index("ix_agent_session_entries_user_id", "agent_session_entries", ["user_id"], unique=False)
    op.create_index(
        "uq_agent_entries_uuid",
        "agent_session_entries",
        ["project_key", "session_id", "subpath", "uuid"],
        unique=True,
        sqlite_where=sa.text("uuid IS NOT NULL"),
        postgresql_where=sa.text("uuid IS NOT NULL"),
    )

    op.create_table(
        "agent_session_event_log",
        sa.Column("session_id", sa.String(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("entry_type", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("client_key", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "seq"),
    )
    op.create_index(
        "ix_agent_event_log_client_key",
        "agent_session_event_log",
        ["client_key"],
        unique=False,
        sqlite_where=sa.text("client_key IS NOT NULL"),
        postgresql_where=sa.text("client_key IS NOT NULL"),
    )
    op.create_index("ix_agent_session_event_log_user_id", "agent_session_event_log", ["user_id"], unique=False)
    op.create_index(
        "uq_agent_event_log_client_key",
        "agent_session_event_log",
        ["session_id", "client_key"],
        unique=True,
        sqlite_where=sa.text("client_key IS NOT NULL"),
        postgresql_where=sa.text("client_key IS NOT NULL"),
    )

    op.create_table(
        "agent_session_summaries",
        sa.Column("project_key", sa.String(), nullable=False),
        sa.Column("session_id", sa.String(), nullable=False),
        sa.Column("mtime_ms", sa.BigInteger(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_key", "session_id"),
    )
    op.create_index("ix_agent_session_summaries_user_id", "agent_session_summaries", ["user_id"], unique=False)

    op.create_table(
        "agent_session_user_message_links",
        sa.Column("session_id", sa.String(), nullable=False),
        sa.Column("user_entry_uuid", sa.String(), nullable=False),
        sa.Column("sdk_entry_uuid", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "user_entry_uuid"),
    )
    op.create_index(
        "ix_agent_session_user_message_links_user_id",
        "agent_session_user_message_links",
        ["user_id"],
        unique=False,
    )

    op.create_table(
        "agent_sessions",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("sdk_session_id", sa.String(), nullable=False),
        sa.Column("project_name", sa.String(), nullable=False),
        sa.Column("title", sa.String(), server_default="", nullable=False),
        sa.Column("status", sa.String(), server_default="idle", nullable=False),
        sa.Column("created_at", _legacy_sqlite_varchar_timestamp(), nullable=False),
        sa.Column("updated_at", _legacy_sqlite_varchar_timestamp(), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.Column("superseded_by", sa.String(), nullable=True),
        sa.Column("fork_parent_session_id", sa.String(), nullable=True),
        sa.Column("fork_anchor_uuid", sa.String(), nullable=True),
        sa.Column("credential_id", sa.Integer(), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("reasoning_effort", sa.String(length=32), nullable=True),
        sa.Column("context_usage_json", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_agent_sessions_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sdk_session_id", name="uq_agent_sessions_sdk_session_id"),
    )
    op.create_index("idx_agent_sessions_project", "agent_sessions", ["project_name", "updated_at"], unique=False)
    op.create_index("idx_agent_sessions_status", "agent_sessions", ["status"], unique=False)
    op.create_index("ix_agent_sessions_user_id", "agent_sessions", ["user_id"], unique=False)

    op.create_table(
        "api_calls",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_name", sa.String(), nullable=False),
        sa.Column("call_type", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=True),
        sa.Column("resolution", sa.String(), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("aspect_ratio", sa.String(), nullable=True),
        sa.Column("generate_audio", sa.Boolean(), nullable=True),
        sa.Column("status", sa.String(), server_default="pending", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("output_path", sa.Text(), nullable=True),
        sa.Column("started_at", _legacy_sqlite_varchar_timestamp(), nullable=False),
        sa.Column("finished_at", _legacy_sqlite_varchar_timestamp(), nullable=True),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_amount", sa.Float(), server_default="0.0", nullable=True),
        sa.Column("created_at", _legacy_sqlite_varchar_timestamp(), nullable=False),
        sa.Column("currency", sa.String(), server_default="USD", nullable=False),
        sa.Column("provider", sa.String(), server_default="gemini", nullable=False),
        sa.Column("usage_tokens", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("segment_id", sa.String(), nullable=True),
        sa.Column("image_input_tokens", sa.Integer(), nullable=True),
        sa.Column("image_output_tokens", sa.Integer(), nullable=True),
        sa.Column("text_input_tokens", sa.Integer(), nullable=True),
        sa.Column("text_output_tokens", sa.Integer(), nullable=True),
        sa.Column("last_provider_response", sa.JSON(), nullable=True),
        sa.Column("task_id", sa.String(), nullable=True),
        sa.Column("purpose", sa.String(), nullable=True),
        sa.Column("session_id", sa.String(), nullable=True),
        sa.Column("inputs", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("error_params", sa.JSON(), nullable=True),
        sa.Column("unpriced_reason", sa.String(), nullable=True),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_write_5m_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_write_1h_tokens", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_api_calls_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_api_calls_call_type", "api_calls", ["call_type"], unique=False)
    op.create_index("idx_api_calls_project_name", "api_calls", ["project_name"], unique=False)
    op.create_index("idx_api_calls_started_at", "api_calls", ["started_at"], unique=False)
    op.create_index("idx_api_calls_status", "api_calls", ["status"], unique=False)
    op.create_index("idx_api_calls_task_id", "api_calls", ["task_id"], unique=False)
    op.create_index("ix_api_calls_segment_id", "api_calls", ["segment_id"], unique=False)
    op.create_index("ix_api_calls_user_id", "api_calls", ["user_id"], unique=False)

    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("key_hash", sa.String(), nullable=False),
        sa.Column("key_prefix", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_api_keys_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_hash"),
        sa.UniqueConstraint("name"),
    )
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"], unique=False)

    op.create_table(
        "asset_derivatives",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("asset_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("image_path", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("image_digest", sa.String(length=64), nullable=True),
        sa.Column("image_content_id", sa.String(length=64), nullable=True),
        sa.Column("image_storage", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], name="fk_asset_derivative_asset_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("asset_id", "name", name="uq_asset_derivative_asset_name"),
    )
    op.create_index("ix_asset_derivative_asset_id", "asset_derivatives", ["asset_id"], unique=False)

    op.create_table(
        "asset_library_binding",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("credential_type", sa.String(length=16), nullable=False),
        sa.Column("credential_id", sa.Integer(), nullable=False),
        sa.Column("confirmed_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["asset_library_account.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("credential_type", "credential_id", name="uq_asset_library_binding_credential"),
    )
    op.create_index("ix_asset_library_binding_account_id", "asset_library_binding", ["account_id"], unique=False)

    op.create_table(
        "batches",
        sa.Column("batch_id", sa.String(), nullable=False),
        sa.Column("project_name", sa.String(), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("requested_json", sa.Text(), nullable=False),
        sa.Column("blocked_json", sa.Text(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id"),
    )
    op.create_index("ix_batches_user_id", "batches", ["user_id"], unique=False)

    op.create_table(
        "custom_provider_model",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("provider_id", sa.Integer(), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolution", sa.String(length=64), nullable=True),
        sa.Column("endpoint", sa.String(length=32), nullable=False),
        sa.Column("capability_overrides", sa.JSON(), nullable=True),
        sa.Column("path_overrides", sa.JSON(), nullable=True),
        sa.Column("multiplier", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("entry_binding", sa.String(length=255), nullable=True),
        sa.Column("image_input_mode", sa.String(length=16), nullable=True),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["custom_provider.id"],
            name="fk_custom_provider_model_provider_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_id", "model_id", name="uq_custom_provider_model"),
    )
    op.create_index("ix_custom_provider_model_provider_id", "custom_provider_model", ["provider_id"], unique=False)

    op.create_table(
        "market_installation",
        sa.Column("custom_endpoint_id", sa.Integer(), nullable=False),
        sa.Column("source_key", sa.String(length=2048), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("installed_version", sa.Text(), nullable=False),
        sa.Column("installed_digest", sa.String(length=64), nullable=False),
        sa.Column("installed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["custom_endpoint_id"], ["custom_endpoint.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("custom_endpoint_id"),
        sa.UniqueConstraint("source_key", "slug"),
    )

    op.create_table(
        "market_submission",
        sa.Column("custom_endpoint_id", sa.Integer(), nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("pr_url", sa.Text(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["custom_endpoint_id"], ["custom_endpoint.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("custom_endpoint_id"),
    )

    op.create_table(
        "tasks",
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("project_name", sa.String(), nullable=False),
        sa.Column("task_type", sa.String(), nullable=False),
        sa.Column("media_type", sa.String(), nullable=False),
        sa.Column("resource_id", sa.String(), nullable=False),
        sa.Column("script_file", sa.String(), nullable=True),
        sa.Column("payload_json", sa.Text(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("source", sa.String(), server_default="webui", nullable=False),
        sa.Column("dependency_task_id", sa.String(), nullable=True),
        sa.Column("dependency_group", sa.String(), nullable=True),
        sa.Column("dependency_index", sa.Integer(), nullable=True),
        sa.Column("queued_at", _legacy_sqlite_varchar_timestamp(), nullable=False),
        sa.Column("started_at", _legacy_sqlite_varchar_timestamp(), nullable=True),
        sa.Column("finished_at", _legacy_sqlite_varchar_timestamp(), nullable=True),
        sa.Column("updated_at", _legacy_sqlite_varchar_timestamp(), nullable=False),
        sa.Column("user_id", sa.String(), server_default="default", nullable=False),
        sa.Column("cancelled_by", sa.String(), nullable=True),
        sa.Column("provider_id", sa.String(), nullable=True),
        sa.Column("provider_job_id", sa.String(), nullable=True),
        sa.Column("resource_type", sa.String(), nullable=True),
        sa.Column("provider_endpoint", sa.String(), nullable=True),
        sa.Column("submitted_base_url", sa.String(), nullable=True),
        sa.Column("execution_checkpoint_json", sa.Text(), nullable=True),
        sa.Column("batch_id", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["batch_id"], ["batches.batch_id"], name="fk_tasks_batch_id_batches"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_tasks_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index("idx_tasks_dependency_task_id", "tasks", ["dependency_task_id"], unique=False)
    op.create_index("idx_tasks_project_updated_at", "tasks", ["project_name", "updated_at"], unique=False)
    op.create_index(
        "idx_tasks_status_provider_queued",
        "tasks",
        ["status", "provider_id", "queued_at"],
        unique=False,
    )
    op.create_index("idx_tasks_status_queued_at", "tasks", ["status", "queued_at"], unique=False)
    op.create_index("ix_tasks_batch_id", "tasks", ["batch_id"], unique=False)
    op.create_index("ix_tasks_user_id", "tasks", ["user_id"], unique=False)
    op.create_index(
        "idx_tasks_dedupe_active",
        "tasks",
        [
            "project_name",
            "user_id",
            "task_type",
            "resource_id",
            sa.text("COALESCE(script_file, '')"),
            sa.text("COALESCE(resource_type, '')"),
        ],
        unique=True,
        sqlite_where=sa.text("status IN ('queued', 'running')"),
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )

    op.create_table(
        "batch_tasks",
        sa.Column("batch_id", sa.String(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("unit_id", sa.String(), nullable=False),
        sa.Column("deduped", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["batches.batch_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"]),
        sa.PrimaryKeyConstraint("batch_id", "task_id", "unit_id"),
        sa.UniqueConstraint("batch_id", "unit_id", name="uq_batch_tasks_batch_unit"),
    )


def downgrade() -> None:
    """Drop all v0.40.0 baseline tables in reverse dependency order."""
    op.drop_table("batch_tasks")
    op.drop_table("tasks")
    op.drop_table("market_submission")
    op.drop_table("market_installation")
    op.drop_table("custom_provider_model")
    op.drop_table("batches")
    op.drop_table("asset_library_binding")
    op.drop_table("asset_derivatives")
    op.drop_table("api_keys")
    op.drop_table("api_calls")
    op.drop_table("agent_sessions")
    op.drop_table("agent_session_user_message_links")
    op.drop_table("agent_session_summaries")
    op.drop_table("agent_session_event_log")
    op.drop_table("agent_session_entries")
    op.drop_table("worker_lease")
    op.drop_table("system_setting")
    op.drop_table("provider_credential")
    op.drop_table("provider_config")
    op.drop_table("provider_asset_link")
    op.drop_table("object_storage_relay_object")
    op.drop_table("object_storage_formal_object_ref")
    op.drop_table("object_storage_formal_object")
    op.drop_table("object_storage_connection")
    op.drop_table("market_source")
    op.drop_table("external_image_lease")
    op.drop_table("custom_provider")
    op.drop_table("custom_endpoint")
    op.drop_table("catalog_user_entry")
    op.drop_table("catalog_official_sync")
    op.drop_table("builtin_provider_model")
    op.drop_table("asset_library_account")
    op.drop_table("assets")
    op.drop_table("agent_anthropic_credentials")
    op.drop_table("users")
