"""Unify 1.0.0 DB schema: unbounded strings, JSON columns, UTC timestamps, and worker_lease.

Revision ID: a9b4e7c2d615
Revises: f6a4c2d9e523
Create Date: 2026-12-09 03:00:00.000000

1. Removes all bounded ``VARCHAR(N)`` lengths across ORM tables (converging identifiers,
   names, keys, and enums to unbounded ``VARCHAR`` / ``String`` and error messages, paths,
   and URLs to ``TEXT``) to eliminate PostgreSQL ``StringDataRightTruncation`` hazards that
   SQLite silently accepts.
2. Converges all 10 legacy ``Text`` ``*_json`` columns (``tasks``, ``batches``,
   ``agent_sessions``, ``agent_memory_search_docs``, ``agent_wakeup_deliveries``,
   ``api_calls``) to native ``sa.JSON()`` with safe conversion of NULL, blank, and
   malformed legacy rows on both SQLite and PostgreSQL.
3. Converts ``worker_lease.lease_until`` from epoch ``Float`` (``double precision``) to
   ``DateTime(timezone=True)`` and idempotently normalizes any drifted PostgreSQL
   ``timestamp without time zone`` columns from older v0.x installations to
   ``timestamp with time zone`` (interpreting naive wall times as UTC).
"""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import sqlalchemy as sa
from alembic.operations import BatchOperations

from alembic import op
from lib.db.migration_helpers import preserve_sqlite_indexes

revision: str = "a9b4e7c2d615"
down_revision: str | Sequence[str] | None = "f6a4c2d9e523"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_LEGACY_MALFORMED_TEXT_KEY = "__legacy_malformed_text__"
_SQLITE_BATCH_SIZE = 500


def _reject_non_finite(constant: str) -> None:
    raise ValueError(f"Non-standard JSON constant not allowed: {constant}")


@dataclass(frozen=True, slots=True)
class _ColumnAlter:
    name: str
    old_type: sa.types.TypeEngine[object]
    new_type: sa.types.TypeEngine[object]
    nullable: bool
    old_server_default: str | sa.TextClause | Literal[False] | None = False
    new_server_default: str | sa.TextClause | Literal[False] | None = False
    json_fallback: str | None = None
    wrap_invalid_json: bool = False


@dataclass(frozen=True, slots=True)
class _TableSpec:
    name: str
    columns: tuple[_ColumnAlter, ...]
    sqlite_autoincrement: bool = False


# Frozen inventory of every application-owned UTC timestamp column at a9b4e7c2d615.
_UTC_COLUMNS: dict[str, tuple[str, ...]] = {
    "agent_connections": ("created_at", "updated_at"),
    "agent_memory_search_docs": ("updated_at",),
    "agent_session_event_log": ("created_at", "updated_at"),
    "agent_session_user_message_links": ("created_at", "updated_at"),
    "agent_sessions": ("created_at", "updated_at"),
    "agent_wakeup_deliveries": ("dispatched_at", "acknowledged_at", "suppressed_at", "created_at", "updated_at"),
    "api_calls": ("started_at", "finished_at", "created_at", "updated_at"),
    "api_keys": ("expires_at", "last_used_at", "created_at", "updated_at"),
    "asset_derivatives": ("created_at", "updated_at"),
    "asset_library_account": ("created_at", "updated_at"),
    "asset_library_binding": ("confirmed_at", "created_at", "updated_at"),
    "assets": ("created_at", "updated_at"),
    "batches": ("created_at",),
    "builtin_provider_model": ("created_at", "updated_at"),
    "catalog_official_sync": ("last_success_at", "created_at", "updated_at"),
    "catalog_user_entry": ("created_at", "updated_at"),
    "custom_endpoint": ("created_at", "updated_at"),
    "custom_provider": ("created_at", "updated_at"),
    "custom_provider_model": ("created_at", "updated_at"),
    "external_image_lease": (
        "signed_at",
        "expires_at",
        "outcome_at",
        "next_attempt_at",
        "cleaned_at",
        "created_at",
        "updated_at",
    ),
    "market_installation": ("installed_at",),
    "market_source": ("fetched_at", "created_at", "updated_at"),
    "market_submission": ("submitted_at",),
    "mcp_servers": ("created_at", "updated_at"),
    "object_storage_connection": ("created_at", "updated_at"),
    "object_storage_formal_object": ("next_attempt_at", "deleted_at", "created_at", "updated_at"),
    "object_storage_formal_object_ref": ("created_at", "updated_at"),
    "object_storage_relay_object": ("url_expires_at", "next_attempt_at", "deleted_at", "created_at", "updated_at"),
    "provider_asset_link": ("unlinked_at", "submitted_at", "settled_at", "next_check_at", "created_at", "updated_at"),
    "provider_config": ("updated_at",),
    "provider_credential": ("created_at", "updated_at"),
    "system_setting": ("updated_at",),
    "tasks": ("queued_at", "started_at", "finished_at", "updated_at"),
    "users": ("created_at", "updated_at"),
    "worker_lease": ("lease_until", "updated_at"),
}


_TABLE_SPECS: tuple[_TableSpec, ...] = (
    _TableSpec(
        "agent_connections",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("user_id", sa.String(64), sa.String(), False),
            _ColumnAlter("engine_kind", sa.String(64), sa.String(), False),
            _ColumnAlter("auth_mode", sa.String(32), sa.String(), False),
            _ColumnAlter("billing_mode", sa.String(32), sa.String(), False),
            _ColumnAlter("preset_id", sa.String(64), sa.String(), True),
            _ColumnAlter("display_name", sa.String(128), sa.String(), False),
            _ColumnAlter("model", sa.String(128), sa.String(), True),
            _ColumnAlter("account_ref", sa.String(256), sa.String(), True),
            _ColumnAlter("account_label", sa.String(256), sa.String(), True),
            _ColumnAlter("plan_tier", sa.String(64), sa.String(), True),
        ),
    ),
    _TableSpec(
        "agent_memory_search_docs",
        columns=(
            _ColumnAlter("scope_kind", sa.String(16), sa.String(), False),
            _ColumnAlter("scope_key", sa.String(255), sa.String(), False),
            _ColumnAlter("filename", sa.String(128), sa.String(), False),
            _ColumnAlter("content_sha256", sa.String(64), sa.String(), False),
            _ColumnAlter("title", sa.String(255), sa.String(), False),
            _ColumnAlter("memory_type", sa.String(32), sa.String(), True),
            _ColumnAlter(
                "wiki_links_json",
                sa.Text(),
                sa.JSON(),
                False,
                old_server_default="[]",
                new_server_default=sa.text("'[]'"),
                json_fallback="[]",
            ),
        ),
    ),
    _TableSpec(
        "agent_sessions",
        columns=(
            _ColumnAlter("source_kind", sa.String(32), sa.String(), False),
            _ColumnAlter("engine_kind", sa.String(64), sa.String(), False),
            _ColumnAlter("provider_id", sa.String(128), sa.String(), True),
            _ColumnAlter("credential_type", sa.String(32), sa.String(), True),
            _ColumnAlter("wire_protocol", sa.String(64), sa.String(), True),
            _ColumnAlter("state_namespace", sa.String(128), sa.String(), True),
            _ColumnAlter("engine_thread_id", sa.String(256), sa.String(), True),
            _ColumnAlter("account_ref", sa.String(256), sa.String(), True),
            _ColumnAlter("permission_mode", sa.String(32), sa.String(), False),
            _ColumnAlter("migration_status", sa.String(64), sa.String(), True),
            _ColumnAlter("handoff_metadata_json", sa.Text(), sa.JSON(), True),
            _ColumnAlter("model", sa.String(128), sa.String(), True),
            _ColumnAlter("reasoning_effort", sa.String(32), sa.String(), True),
            _ColumnAlter("context_usage_json", sa.Text(), sa.JSON(), True),
        ),
    ),
    _TableSpec(
        "agent_wakeup_deliveries",
        columns=(
            _ColumnAlter("source_kind", sa.String(32), sa.String(), False),
            _ColumnAlter("operation", sa.String(128), sa.String(), False),
            _ColumnAlter("status", sa.String(32), sa.String(), False),
            _ColumnAlter("suppression_reason", sa.String(128), sa.String(), True),
            _ColumnAlter("terminal_payload_json", sa.Text(), sa.JSON(), True),
        ),
    ),
    _TableSpec(
        "api_calls",
        columns=(
            _ColumnAlter("billing_mode", sa.String(32), sa.String(), False),
            _ColumnAlter("billing_snapshot_json", sa.Text(), sa.JSON(), True),
            _ColumnAlter("provider_display_name", sa.String(128), sa.String(), True),
        ),
    ),
    _TableSpec(
        "assets",
        columns=(
            _ColumnAlter("id", sa.String(36), sa.String(), False),
            _ColumnAlter("type", sa.String(32), sa.String(), False),
            _ColumnAlter("name", sa.String(200), sa.String(), False),
            _ColumnAlter("image_path", sa.String(500), sa.Text(), True),
            _ColumnAlter("audio_path", sa.String(500), sa.Text(), True),
            _ColumnAlter("source_project", sa.String(200), sa.String(), True),
            _ColumnAlter("image_digest", sa.String(64), sa.String(), True),
            _ColumnAlter("image_content_id", sa.String(64), sa.String(), True),
        ),
    ),
    _TableSpec(
        "asset_derivatives",
        columns=(
            _ColumnAlter("id", sa.String(36), sa.String(), False),
            _ColumnAlter("asset_id", sa.String(36), sa.String(), False),
            _ColumnAlter("name", sa.String(200), sa.String(), False),
            _ColumnAlter("image_path", sa.String(500), sa.Text(), True),
            _ColumnAlter("image_digest", sa.String(64), sa.String(), True),
            _ColumnAlter("image_content_id", sa.String(64), sa.String(), True),
        ),
    ),
    _TableSpec(
        "asset_library_account",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("site", sa.String(16), sa.String(), False),
            _ColumnAlter("name", sa.String(128), sa.String(), False),
            _ColumnAlter("region", sa.String(64), sa.String(), False),
            _ColumnAlter("project_name", sa.String(128), sa.String(), False),
        ),
    ),
    _TableSpec(
        "asset_library_binding",
        columns=(
            _ColumnAlter("credential_type", sa.String(16), sa.String(), False),
            _ColumnAlter("confirmed_fingerprint", sa.String(64), sa.String(), False),
        ),
    ),
    _TableSpec(
        "batches",
        columns=(
            _ColumnAlter("requested_json", sa.Text(), sa.JSON(), False, json_fallback="{}"),
            _ColumnAlter("blocked_json", sa.Text(), sa.JSON(), False, json_fallback="[]"),
            _ColumnAlter("submission_state", sa.String(32), sa.String(), False),
        ),
    ),
    _TableSpec(
        "builtin_provider_model",
        columns=(
            _ColumnAlter("provider_id", sa.String(64), sa.String(), False),
            _ColumnAlter("model_id", sa.String(128), sa.String(), False),
            _ColumnAlter("media_type", sa.String(16), sa.String(), True),
            _ColumnAlter("entry_binding", sa.String(255), sa.String(), True),
            _ColumnAlter("endpoint", sa.String(64), sa.String(), True),
            _ColumnAlter("image_input_mode", sa.String(16), sa.String(), True),
        ),
    ),
    _TableSpec(
        "catalog_official_sync",
        columns=(_ColumnAlter("dataset_version", sa.String(32), sa.String(), True),),
    ),
    _TableSpec(
        "catalog_user_entry",
        columns=(
            _ColumnAlter("maker", sa.String(128), sa.String(), False),
            _ColumnAlter("name", sa.String(255), sa.String(), False),
            _ColumnAlter("media_type", sa.String(16), sa.String(), False),
        ),
    ),
    _TableSpec(
        "custom_endpoint",
        columns=(
            _ColumnAlter("kind", sa.String(32), sa.String(), False),
            _ColumnAlter("schema_version", sa.String(32), sa.String(), False),
            _ColumnAlter("media_type", sa.String(16), sa.String(), False),
            _ColumnAlter("display_name", sa.String(128), sa.String(), False),
        ),
    ),
    _TableSpec(
        "custom_provider",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("display_name", sa.String(128), sa.String(), False),
            _ColumnAlter("discovery_format", sa.String(32), sa.String(), False),
            _ColumnAlter("billing_mode", sa.String(32), sa.String(), False),
        ),
    ),
    _TableSpec(
        "custom_provider_model",
        columns=(
            _ColumnAlter("model_id", sa.String(128), sa.String(), False),
            _ColumnAlter("display_name", sa.String(128), sa.String(), False),
            _ColumnAlter("endpoint", sa.String(32), sa.String(), False),
            _ColumnAlter("resolution", sa.String(64), sa.String(), True),
            _ColumnAlter("entry_binding", sa.String(255), sa.String(), True),
            _ColumnAlter("image_input_mode", sa.String(16), sa.String(), True),
        ),
    ),
    _TableSpec(
        "external_image_lease",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("lease_id", sa.String(64), sa.String(), False),
            _ColumnAlter("holder_kind", sa.String(16), sa.String(), False),
            _ColumnAlter("holder_id", sa.String(128), sa.String(), False),
            _ColumnAlter("holder_key", sa.String(160), sa.String(), False),
            _ColumnAlter("purpose", sa.String(32), sa.String(), False),
            _ColumnAlter("mode", sa.String(16), sa.String(), False),
            _ColumnAlter("content_version_id", sa.String(64), sa.String(), True),
            _ColumnAlter("content_digest", sa.String(64), sa.String(), False),
            _ColumnAlter("file_ext", sa.String(16), sa.String(), False),
            _ColumnAlter("content_type", sa.String(64), sa.String(), False),
            _ColumnAlter("bucket", sa.String(255), sa.String(), True),
            _ColumnAlter("local_relpath", sa.String(128), sa.Text(), True),
            _ColumnAlter("token_sha256", sa.String(64), sa.String(), True),
            _ColumnAlter("state", sa.String(16), sa.String(), False),
            _ColumnAlter("outcome", sa.String(16), sa.String(), True),
            _ColumnAlter("last_error", sa.String(128), sa.Text(), True),
        ),
    ),
    _TableSpec(
        "market_installation",
        columns=(
            _ColumnAlter("source_key", sa.String(2048), sa.Text(), False),
            _ColumnAlter("slug", sa.String(64), sa.String(), False),
            _ColumnAlter("installed_digest", sa.String(64), sa.String(), False),
        ),
    ),
    _TableSpec(
        "market_source",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("kind", sa.String(16), sa.String(), False),
            _ColumnAlter("display_name", sa.String(128), sa.String(), False),
            _ColumnAlter("address", sa.String(2048), sa.Text(), False),
            _ColumnAlter("index_url", sa.String(2048), sa.Text(), False),
            _ColumnAlter("canonical_key", sa.String(2048), sa.Text(), False),
            _ColumnAlter("etag", sa.String(512), sa.Text(), True),
            _ColumnAlter("status", sa.String(32), sa.String(), False),
        ),
    ),
    _TableSpec(
        "market_submission",
        columns=(
            _ColumnAlter("token", sa.String(64), sa.String(), False),
            _ColumnAlter("type", sa.String(32), sa.String(), False),
            _ColumnAlter("slug", sa.String(64), sa.String(), False),
            _ColumnAlter("status", sa.String(16), sa.String(), False),
        ),
    ),
    _TableSpec(
        "mcp_servers",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("user_id", sa.String(64), sa.String(), False),
            _ColumnAlter("scope", sa.String(16), sa.String(), False),
            _ColumnAlter("scope_id", sa.String(128), sa.String(), False),
            _ColumnAlter("name", sa.String(128), sa.String(), False),
            _ColumnAlter("display_name", sa.String(128), sa.String(), True),
            _ColumnAlter("transport", sa.String(16), sa.String(), False),
            _ColumnAlter("override_mode", sa.String(16), sa.String(), False),
            _ColumnAlter("oauth_relay_mode", sa.String(32), sa.String(), False),
            _ColumnAlter("source", sa.String(64), sa.String(), False),
        ),
    ),
    _TableSpec(
        "object_storage_connection",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("kind", sa.String(16), sa.String(), False),
            _ColumnAlter("region", sa.String(64), sa.String(), False),
            _ColumnAlter("bucket", sa.String(255), sa.String(), False),
            _ColumnAlter("addressing_style", sa.String(16), sa.String(), False),
            _ColumnAlter("relocate_mode", sa.String(16), sa.String(), True),
        ),
    ),
    _TableSpec(
        "object_storage_formal_object",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("bucket", sa.String(255), sa.String(), False),
            _ColumnAlter("content_digest", sa.String(64), sa.String(), False),
            _ColumnAlter("state", sa.String(16), sa.String(), False),
            _ColumnAlter("created_attempt", sa.String(32), sa.String(), True),
            _ColumnAlter("last_error", sa.String(128), sa.Text(), True),
        ),
    ),
    _TableSpec(
        "object_storage_formal_object_ref",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("project_name", sa.String(255), sa.String(), False),
            _ColumnAlter("content_version_id", sa.String(64), sa.String(), True),
            _ColumnAlter("attempt_id", sa.String(32), sa.String(), True),
            _ColumnAlter("state", sa.String(16), sa.String(), False),
        ),
    ),
    _TableSpec(
        "object_storage_relay_object",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("bucket", sa.String(255), sa.String(), False),
            _ColumnAlter("state", sa.String(16), sa.String(), False),
            _ColumnAlter("last_error", sa.String(128), sa.Text(), True),
        ),
    ),
    _TableSpec(
        "provider_asset_link",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("project_name", sa.String(255), sa.String(), False),
            _ColumnAlter("content_version_id", sa.String(64), sa.String(), False),
            _ColumnAlter("content_digest", sa.String(64), sa.String(), False),
            _ColumnAlter("resource_type", sa.String(64), sa.String(), False),
            _ColumnAlter("resource_id", sa.Text(), sa.String(), False),
            _ColumnAlter("origin", sa.String(16), sa.String(), False),
            _ColumnAlter("account_identity", sa.String(64), sa.String(), False),
            _ColumnAlter("site", sa.String(16), sa.String(), False),
            _ColumnAlter("region", sa.String(64), sa.String(), False),
            _ColumnAlter("provider_project_name", sa.String(128), sa.String(), False),
            _ColumnAlter("state", sa.String(16), sa.String(), False),
            _ColumnAlter("submit_name", sa.String(64), sa.String(), False),
            _ColumnAlter("error_code", sa.String(128), sa.String(), True),
            _ColumnAlter("check_error", sa.String(128), sa.Text(), True),
        ),
    ),
    _TableSpec(
        "provider_config",
        columns=(
            _ColumnAlter("provider", sa.String(32), sa.String(), False),
            _ColumnAlter("key", sa.String(64), sa.String(), False),
        ),
    ),
    _TableSpec(
        "provider_credential",
        sqlite_autoincrement=True,
        columns=(
            _ColumnAlter("provider", sa.String(32), sa.String(), False),
            _ColumnAlter("name", sa.String(128), sa.String(), False),
            _ColumnAlter("billing_mode", sa.String(32), sa.String(), False),
        ),
    ),
    _TableSpec(
        "system_setting",
        columns=(_ColumnAlter("key", sa.String(64), sa.String(), False),),
    ),
    _TableSpec(
        "tasks",
        columns=(
            _ColumnAlter("payload_json", sa.Text(), sa.JSON(), True),
            _ColumnAlter("result_json", sa.Text(), sa.JSON(), True),
            _ColumnAlter("submitted_base_url", sa.String(), sa.Text(), True),
            _ColumnAlter(
                "execution_checkpoint_json",
                sa.Text(),
                sa.JSON(),
                True,
                wrap_invalid_json=True,
            ),
        ),
    ),
)


@contextmanager
def _preserve_sqlite_sequence(bind: sa.Connection, table: str) -> Iterator[None]:
    """Keep SQLite AUTOINCREMENT high-water marks intact across batch table rebuilds."""
    max_id = bind.scalar(sa.text(f'SELECT MAX(id) FROM "{table}"')) or 0
    seq = 0
    if bind.scalar(sa.text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'")):
        seq = bind.scalar(sa.text("SELECT seq FROM sqlite_sequence WHERE name = :table"), {"table": table}) or 0
    high_water = max(int(max_id), int(seq))
    yield
    if high_water > 0:
        params = {"table": table, "hw": high_water}
        updated = bind.execute(sa.text("UPDATE sqlite_sequence SET seq = MAX(seq, :hw) WHERE name = :table"), params)
        if updated.rowcount == 0:
            bind.execute(sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES (:table, :hw)"), params)


def _sanitize_sqlite_json_column(bind: sa.Connection, table: str, col: _ColumnAlter) -> None:
    """Normalize blank or malformed legacy Text JSON values in bounded batches before switching to JSON."""
    quoted_table = bind.dialect.identifier_preparer.quote(table)
    quoted_col = bind.dialect.identifier_preparer.quote(col.name)
    last_rowid: int | None = None
    while True:
        if last_rowid is None:
            rows = bind.execute(
                sa.text(f"SELECT rowid, {quoted_col} FROM {quoted_table} ORDER BY rowid LIMIT :limit"),
                {"limit": _SQLITE_BATCH_SIZE},
            ).all()
        else:
            rows = bind.execute(
                sa.text(
                    f"SELECT rowid, {quoted_col} FROM {quoted_table} "
                    f"WHERE rowid > :last_rowid ORDER BY rowid LIMIT :limit"
                ),
                {"last_rowid": last_rowid, "limit": _SQLITE_BATCH_SIZE},
            ).all()
        if not rows:
            break
        last_rowid = rows[-1][0]

        for rowid, raw in rows:
            if raw is None:
                if not col.nullable and col.json_fallback is not None:
                    bind.execute(
                        sa.text(f"UPDATE {quoted_table} SET {quoted_col} = :val WHERE rowid = :rowid"),
                        {"val": col.json_fallback, "rowid": rowid},
                    )
                continue

            raw_str = str(raw)
            if col.wrap_invalid_json:
                keep_native = False
                try:
                    parsed = json.loads(raw_str, parse_constant=_reject_non_finite)
                except ValueError:
                    parsed = None
                else:
                    is_marker_shape = (
                        isinstance(parsed, dict)
                        and len(parsed) == 1
                        and _LEGACY_MALFORMED_TEXT_KEY in parsed
                        and isinstance(parsed[_LEGACY_MALFORMED_TEXT_KEY], str)
                    )
                    keep_native = isinstance(parsed, dict) and not is_marker_shape
                if not keep_native:
                    replacement = json.dumps({_LEGACY_MALFORMED_TEXT_KEY: raw_str}, ensure_ascii=False)
                    bind.execute(
                        sa.text(f"UPDATE {quoted_table} SET {quoted_col} = :val WHERE rowid = :rowid"),
                        {"val": replacement, "rowid": rowid},
                    )
                continue

            if not raw_str.strip():
                replacement = None if col.nullable else col.json_fallback
                bind.execute(
                    sa.text(f"UPDATE {quoted_table} SET {quoted_col} = :val WHERE rowid = :rowid"),
                    {"val": replacement, "rowid": rowid},
                )
                continue

            try:
                json.loads(raw_str, parse_constant=_reject_non_finite)
            except ValueError:
                replacement = None if col.nullable else col.json_fallback
                bind.execute(
                    sa.text(f"UPDATE {quoted_table} SET {quoted_col} = :val WHERE rowid = :rowid"),
                    {"val": replacement, "rowid": rowid},
                )


def _unwrap_sqlite_legacy_malformed_json_column(bind: sa.Connection, table: str, col: _ColumnAlter) -> None:
    """Unwrap opaque legacy malformed-text JSON wrappers back to exact raw text on SQLite downgrade."""
    quoted_table = bind.dialect.identifier_preparer.quote(table)
    quoted_col = bind.dialect.identifier_preparer.quote(col.name)
    last_rowid: int | None = None
    while True:
        if last_rowid is None:
            rows = bind.execute(
                sa.text(
                    f"SELECT rowid, {quoted_col} FROM {quoted_table} "
                    f"WHERE {quoted_col} IS NOT NULL ORDER BY rowid LIMIT :limit"
                ),
                {"limit": _SQLITE_BATCH_SIZE},
            ).all()
        else:
            rows = bind.execute(
                sa.text(
                    f"SELECT rowid, {quoted_col} FROM {quoted_table} "
                    f"WHERE rowid > :last_rowid AND {quoted_col} IS NOT NULL ORDER BY rowid LIMIT :limit"
                ),
                {"last_rowid": last_rowid, "limit": _SQLITE_BATCH_SIZE},
            ).all()
        if not rows:
            break
        last_rowid = rows[-1][0]

        for rowid, raw in rows:
            if not isinstance(raw, str):
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            if (
                isinstance(parsed, dict)
                and len(parsed) == 1
                and _LEGACY_MALFORMED_TEXT_KEY in parsed
                and isinstance(parsed[_LEGACY_MALFORMED_TEXT_KEY], str)
            ):
                bind.execute(
                    sa.text(f"UPDATE {quoted_table} SET {quoted_col} = :val WHERE rowid = :rowid"),
                    {"val": parsed[_LEGACY_MALFORMED_TEXT_KEY], "rowid": rowid},
                )


def _pg_text_to_json_using(quoted_col: str, col: _ColumnAlter) -> str:
    if col.wrap_invalid_json:
        return f"{quoted_col}::json"
    if col.nullable:
        return (
            f"CASE WHEN {quoted_col} IS NULL OR BTRIM({quoted_col}) = '' THEN NULL "
            f"WHEN {quoted_col} IS JSON THEN {quoted_col}::json "
            f"ELSE NULL END"
        )
    fallback = f"'{col.json_fallback or '{}'}'::json"
    return (
        f"CASE WHEN {quoted_col} IS NULL OR BTRIM({quoted_col}) = '' THEN {fallback} "
        f"WHEN {quoted_col} IS JSON THEN {quoted_col}::json "
        f"ELSE {fallback} END"
    )


def _pg_prepare_wrapped_text_before_json(bind: sa.Connection, table: str, col: _ColumnAlter) -> None:
    """Wrap any non-object, malformed, or marker-colliding text before PG ``TEXT -> JSON``."""
    quoted_table = bind.dialect.identifier_preparer.quote(table)
    quoted_col = bind.dialect.identifier_preparer.quote(col.name)
    key = _LEGACY_MALFORMED_TEXT_KEY
    bind.execute(
        sa.text(
            f"UPDATE {quoted_table} "
            f"SET {quoted_col} = json_build_object('{key}', {quoted_col})::text "
            f"WHERE CASE "
            f"WHEN {quoted_col} IS NULL THEN FALSE "
            f"WHEN NOT ({quoted_col} IS JSON OBJECT) THEN TRUE "
            f"WHEN NOT ({quoted_col} ~ '^\\s*\\{{\\s*\"{key}\"\\s*:') THEN FALSE "
            f"WHEN strpos(lower({quoted_col}), '\\u0000') > 0 THEN TRUE "
            f"ELSE ("
            f"(SELECT count(*) FROM json_object_keys({quoted_col}::json)) = 1 "
            f"AND json_typeof({quoted_col}::json -> '{key}') = 'string'"
            f") "
            f"END"
        )
    )


def _pg_unwrap_wrapped_text_after_downgrade(bind: sa.Connection, table: str, col: _ColumnAlter) -> None:
    """Restore opaque wrapper objects back to exact original text after PG ``JSON -> TEXT``."""
    quoted_table = bind.dialect.identifier_preparer.quote(table)
    quoted_col = bind.dialect.identifier_preparer.quote(col.name)
    key = _LEGACY_MALFORMED_TEXT_KEY
    bind.execute(
        sa.text(
            f"UPDATE {quoted_table} "
            f"SET {quoted_col} = ({quoted_col}::json ->> '{key}') "
            f"WHERE CASE "
            f"WHEN {quoted_col} IS NULL THEN FALSE "
            f"WHEN NOT ({quoted_col} ~ '^\\s*\\{{\\s*\"{key}\"\\s*:') THEN FALSE "
            f"WHEN NOT ({quoted_col} IS JSON OBJECT) THEN FALSE "
            f"WHEN {quoted_col} ~* '(^|[^\\\\])(\\\\\\\\)*\\\\u0000' THEN FALSE "
            f"ELSE ("
            f"(SELECT count(*) FROM json_object_keys({quoted_col}::json)) = 1 "
            f"AND json_typeof({quoted_col}::json -> '{key}') = 'string'"
            f") "
            f"END"
        )
    )


def _normalize_postgres_utc_columns(bind: sa.Connection) -> None:
    """Convert any historical PG ``timestamp without time zone`` columns to ``timestamp with time zone``."""
    drifted = bind.execute(
        sa.text(
            "SELECT table_schema, table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND data_type = 'timestamp without time zone' "
            "ORDER BY table_name, ordinal_position"
        )
    ).all()
    for schema, table, column in drifted:
        if column in _UTC_COLUMNS.get(table, ()):
            quoted_col = bind.dialect.identifier_preparer.quote(column)
            op.alter_column(
                table,
                column,
                schema=schema,
                type_=sa.DateTime(timezone=True),
                postgresql_using=f"{quoted_col} AT TIME ZONE 'UTC'",
            )


def _upgrade_worker_lease(bind: sa.Connection) -> None:
    if bind.dialect.name == "postgresql":
        op.alter_column(
            "worker_lease",
            "lease_until",
            existing_type=sa.Float(),
            type_=sa.DateTime(timezone=True),
            existing_nullable=False,
            postgresql_using="to_timestamp(lease_until)",
        )
        return

    rows = bind.execute(sa.text("SELECT name, lease_until FROM worker_lease")).all()
    converted = [(name, datetime.fromtimestamp(float(epoch), tz=UTC)) for name, epoch in rows]

    with (
        preserve_sqlite_indexes("worker_lease"),
        op.batch_alter_table("worker_lease", schema=None) as batch_op,
    ):
        batch_op.alter_column(
            "lease_until",
            existing_type=sa.Float(),
            type_=sa.DateTime(timezone=True),
            existing_nullable=False,
        )

    if converted:
        stmt = sa.text("UPDATE worker_lease SET lease_until = :lease_until WHERE name = :name").bindparams(
            sa.bindparam("lease_until", type_=sa.DateTime(timezone=True))
        )
        for name, dt in converted:
            bind.execute(stmt, {"name": name, "lease_until": dt})


def _downgrade_worker_lease(bind: sa.Connection) -> None:
    if bind.dialect.name == "postgresql":
        op.alter_column(
            "worker_lease",
            "lease_until",
            existing_type=sa.DateTime(timezone=True),
            type_=sa.Float(),
            existing_nullable=False,
            postgresql_using="EXTRACT(EPOCH FROM lease_until)",
        )
        return

    rows = bind.execute(sa.text("SELECT name, lease_until FROM worker_lease")).all()
    converted: list[tuple[str, float]] = []
    for name, raw in rows:
        if isinstance(raw, int | float):
            epoch = float(raw)
        else:
            parsed = datetime.fromisoformat(str(raw))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            epoch = parsed.timestamp()
        converted.append((name, epoch))

    with (
        preserve_sqlite_indexes("worker_lease"),
        op.batch_alter_table("worker_lease", schema=None) as batch_op,
    ):
        batch_op.alter_column(
            "lease_until",
            existing_type=sa.DateTime(timezone=True),
            type_=sa.Float(),
            existing_nullable=False,
        )

    for name, epoch in converted:
        bind.execute(
            sa.text("UPDATE worker_lease SET lease_until = :lease_until WHERE name = :name"),
            {"name": name, "lease_until": epoch},
        )


def _apply_table_spec_postgres(bind: sa.Connection, spec: _TableSpec, *, downgrade: bool) -> None:
    for col in reversed(spec.columns) if downgrade else spec.columns:
        src_type = col.new_type if downgrade else col.old_type
        dst_type = col.old_type if downgrade else col.new_type
        quoted_col = bind.dialect.identifier_preparer.quote(col.name)

        if not downgrade and isinstance(dst_type, sa.JSON):
            if col.wrap_invalid_json:
                _pg_prepare_wrapped_text_before_json(bind, spec.name, col)
            if col.old_server_default is not False or col.new_server_default is not False:
                op.alter_column(
                    spec.name,
                    col.name,
                    existing_type=src_type,
                    server_default=None,
                    existing_nullable=col.nullable,
                )
            op.alter_column(
                spec.name,
                col.name,
                existing_type=src_type,
                type_=dst_type,
                existing_nullable=col.nullable,
                postgresql_using=_pg_text_to_json_using(quoted_col, col),
            )
            if col.new_server_default not in (False, None):
                op.alter_column(
                    spec.name,
                    col.name,
                    existing_type=dst_type,
                    server_default=col.new_server_default,
                    existing_nullable=col.nullable,
                )
            continue

        if downgrade and isinstance(src_type, sa.JSON):
            if col.new_server_default not in (False, None):
                op.alter_column(
                    spec.name,
                    col.name,
                    existing_type=src_type,
                    server_default=None,
                    existing_nullable=col.nullable,
                )
            op.alter_column(
                spec.name,
                col.name,
                existing_type=src_type,
                type_=dst_type,
                existing_nullable=col.nullable,
                postgresql_using=f"{quoted_col}::text",
            )
            if col.wrap_invalid_json:
                _pg_unwrap_wrapped_text_after_downgrade(bind, spec.name, col)
            if col.old_server_default not in (False, None):
                op.alter_column(
                    spec.name,
                    col.name,
                    existing_type=dst_type,
                    server_default=col.old_server_default,
                    existing_nullable=col.nullable,
                )
            continue

        op.alter_column(
            spec.name,
            col.name,
            existing_type=src_type,
            type_=dst_type,
            existing_nullable=col.nullable,
        )


def _apply_table_spec_sqlite(bind: sa.Connection, spec: _TableSpec, *, downgrade: bool) -> None:
    if not downgrade:
        for col in spec.columns:
            if isinstance(col.new_type, sa.JSON):
                _sanitize_sqlite_json_column(bind, spec.name, col)

    table_kwargs = {"sqlite_autoincrement": True} if spec.sqlite_autoincrement else {}
    seq_ctx = _preserve_sqlite_sequence(bind, spec.name) if spec.sqlite_autoincrement else None

    if seq_ctx is not None:
        with (
            seq_ctx,
            preserve_sqlite_indexes(spec.name),
            op.batch_alter_table(spec.name, schema=None, table_kwargs=table_kwargs) as batch_op,
        ):
            _emit_sqlite_column_alters(batch_op, spec.columns, downgrade=downgrade)
    else:
        with preserve_sqlite_indexes(spec.name), op.batch_alter_table(spec.name, schema=None) as batch_op:
            _emit_sqlite_column_alters(batch_op, spec.columns, downgrade=downgrade)

    if downgrade:
        for col in spec.columns:
            if col.wrap_invalid_json:
                _unwrap_sqlite_legacy_malformed_json_column(bind, spec.name, col)


def _emit_sqlite_column_alters(
    batch_op: BatchOperations,
    columns: tuple[_ColumnAlter, ...],
    *,
    downgrade: bool,
) -> None:
    for col in reversed(columns) if downgrade else columns:
        src_type = col.new_type if downgrade else col.old_type
        dst_type = col.old_type if downgrade else col.new_type
        target_default = col.old_server_default if downgrade else col.new_server_default
        if target_default is not False:
            batch_op.alter_column(
                col.name,
                existing_type=src_type,
                type_=dst_type,
                existing_nullable=col.nullable,
                server_default=target_default,
            )
        else:
            batch_op.alter_column(
                col.name,
                existing_type=src_type,
                type_=dst_type,
                existing_nullable=col.nullable,
            )


def upgrade() -> None:
    """Apply 1.0.0 schema type unification across SQLite and PostgreSQL."""
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    for spec in _TABLE_SPECS:
        if is_pg:
            _apply_table_spec_postgres(bind, spec, downgrade=False)
        else:
            _apply_table_spec_sqlite(bind, spec, downgrade=False)

    _upgrade_worker_lease(bind)

    if is_pg:
        _normalize_postgres_utc_columns(bind)


def downgrade() -> None:
    """Revert 1.0.0 schema type unification back to f6a4c2d9e523 types."""
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    _downgrade_worker_lease(bind)

    for spec in reversed(_TABLE_SPECS):
        if is_pg:
            _apply_table_spec_postgres(bind, spec, downgrade=True)
        else:
            _apply_table_spec_sqlite(bind, spec, downgrade=True)
