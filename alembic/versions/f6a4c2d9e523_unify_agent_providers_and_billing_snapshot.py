"""Unify Agent upstream API providers, slim agent_connections to OAuth/local ACP, and add billing snapshots.

Revision ID: f6a4c2d9e523
Revises: e5f3b9a8c412
Create Date: 2026-12-08 16:00:00.000000

1. Adds typed unified provider source columns on ``agent_sessions`` (``source_kind``,
   ``provider_id``, ``credential_type``, ``credential_id``, ``wire_protocol``,
   ``state_namespace``) and billing snapshot / historical display name columns on
   ``api_calls`` (``billing_snapshot_json``, ``provider_display_name``).
2. Backfills non-sensitive ``provider_display_name`` on historical ``agent-<id>`` API
   calls and retags historical bare ``anthropic`` assistant calls to ``legacy-anthropic``.
3. Migrates ``agent_connections`` rows with ``auth_mode='api_key'`` (for ``user_id='default'``;
   non-default users are skipped with warning and never merged cross-user):
   - ``arcreel`` preset is materialized as a ``CustomProvider`` with its model & multiplier.
   - Official builtin channel presets with default URL & multiplier=1.0 migrate into
     ``provider_credential`` (deduplicating identical credentials without hijacking active).
   - Remaining ``api_key`` connections materialize into ``CustomProvider`` + models.
4. Migrates native ``agent_sessions`` to ``source_kind='provider'`` with opaque
   ``state_namespace=str(old_conn_id)`` so on-disk CLI state directories cold-resume
   losslessly; preserves ``legacy_sdk`` sessions as ``archived_readonly=True``.
5. Splits remaining ``agent_connections`` into ``oauth`` and ``local_acp``, drops legacy
   API-key/5-tier columns, and preserves SQLite ``sqlite_sequence`` high-water marks.
"""

import json
import logging
import math
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, NamedTuple

import sqlalchemy as sa

from alembic import op
from lib.config.registry import resolve_builtin_protocol_base_url

logger = logging.getLogger(__name__)

revision: str = "f6a4c2d9e523"
down_revision: str | Sequence[str] | None = "e5f3b9a8c412"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Freeze the application-owned UTC columns at e5f3b9a8c412 so replay is independent of future ORM changes.
_UTC_COLUMNS = {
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
    "worker_lease": ("updated_at",),
}

_DEFAULT_USER_ID = "default"
_VALID_PROTOCOLS = frozenset({"anthropic", "openai_responses", "openai_chat", "gemini"})
_PROTOCOL_DEFAULT_ENGINE = {
    "anthropic": "claude_code",
    "openai_responses": "codex",
    "openai_chat": "pi",
    "gemini": "pi",
}
_PROTOCOL_TO_DISCOVERY_FORMAT = {
    "anthropic": "anthropic",
    "openai_responses": "openai",
    "openai_chat": "openai",
    "gemini": "google",
}
_PROTOCOL_TO_ENDPOINT = {
    "anthropic": "anthropic-messages",
    "openai_responses": "openai-responses",
    "openai_chat": "openai-chat",
    "gemini": "gemini-generate",
}
_PROTOCOL_FALLBACK_BASE_URL = {
    "anthropic": "https://api.anthropic.com",
    "openai_responses": "https://api.openai.com/v1",
    "openai_chat": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com",
}
_BUILTIN_DEFAULT_URLS: dict[str, str] = {
    "anthropic": "https://api.anthropic.com",
    "deepseek": "https://api.deepseek.com/v1",
    "kimi-code": "https://api.kimi.com/coding",
    "xiaomi": "https://api.xiaomimimo.com/v1",
    "xiaomi-token-plan": "https://token-plan-cn.xiaomimimo.com/v1",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
    "zhipu-coding-plan": "https://open.bigmodel.cn/api/coding/paas/v4",
    "minimax": "https://api.minimaxi.com/v1",
    "minimax-coding-plan": "https://api.minimaxi.com/v1",
    "ark-coding-plan": "https://ark.cn-beijing.volces.com/api/coding/v3",
    "ark-agent-plan": "https://ark.cn-beijing.volces.com/api/plan/v3",
}
_LEGACY_ANTHROPIC_SETTINGS = (
    "anthropic_api_key",
    "anthropic_base_url",
    "anthropic_model",
    "anthropic_default_haiku_model",
    "anthropic_default_sonnet_model",
    "anthropic_default_opus_model",
    "claude_code_subagent_model",
)


class _MigratedTarget(NamedTuple):
    provider_id: str
    credential_type: str
    credential_id: int
    wire_protocol: str
    engine_kind: str
    model: str | None


def _norm_url(raw: str | None) -> str:
    url = (raw or "").strip().rstrip("/")
    if url.endswith("/v1/messages"):
        url = url[: -len("/v1/messages")].rstrip("/")
    return url


def _effective_cred_url(provider_id: str, raw: str | None) -> str:
    norm = _norm_url(raw)
    if norm:
        return norm
    return _norm_url(_BUILTIN_DEFAULT_URLS.get(provider_id))


def _parse_model_entry_binding(raw_tier_bindings: Any) -> str | None:
    if isinstance(raw_tier_bindings, str):
        try:
            raw_tier_bindings = json.loads(raw_tier_bindings)
        except json.JSONDecodeError:
            return None
    if isinstance(raw_tier_bindings, dict):
        val = raw_tier_bindings.get("model")
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _match_builtin_target(
    preset_id: str | None,
    wire_protocol: str,
    base_url: str | None,
    billing_mode: str,
) -> tuple[str, str | None, str] | None:
    """Map an old API-key preset row to ``(builtin_provider_id, canonical_base_url, billing_mode)``.

    Returns ``None`` when the row uses a custom URL, ``arcreel``, or unknown preset so it
    materializes cleanly into a ``CustomProvider`` without losing configuration.
    """
    norm = _norm_url(base_url)
    is_sub = billing_mode == "subscription"

    if preset_id == "anthropic-official":
        if wire_protocol == "anthropic" and norm in ("", "https://api.anthropic.com"):
            return ("anthropic", None, billing_mode)
        return None

    if preset_id == "deepseek":
        if norm in (
            "",
            "https://api.deepseek.com/anthropic",
            "https://api.deepseek.com/v1",
            "https://api.deepseek.com",
        ):
            return ("deepseek", None, billing_mode)
        return None

    if preset_id == "kimi":
        if norm in ("", "https://api.kimi.com/coding", "https://api.kimi.com/coding/v1"):
            return ("kimi-code", None, "subscription")
        if norm in ("https://api.kimi.ai/coding", "https://api.kimi.ai/coding/v1"):
            return ("kimi-code", "https://api.kimi.ai/coding", "subscription")
        return None

    if preset_id == "xiaomi-mimo":
        if norm in ("", "https://api.xiaomimimo.com/anthropic", "https://api.xiaomimimo.com/v1"):
            return ("xiaomi", None, billing_mode)
        for region, canonical in (
            ("cn", None),
            ("sgp", "https://token-plan-sgp.xiaomimimo.com/v1"),
            ("ams", "https://token-plan-ams.xiaomimimo.com/v1"),
        ):
            if norm in (
                f"https://token-plan-{region}.xiaomimimo.com/anthropic",
                f"https://token-plan-{region}.xiaomimimo.com/v1",
            ):
                return ("xiaomi-token-plan", canonical, "subscription")
        return None

    if preset_id == "glm-cn":
        if norm in (
            "",
            "https://open.bigmodel.cn/api/anthropic",
            "https://open.bigmodel.cn/api/paas/v4",
            "https://open.bigmodel.cn/api/coding/paas/v4",
        ):
            if is_sub or "/coding/" in norm:
                return ("zhipu-coding-plan", None, "subscription")
            return ("zhipu", None, "metered")
        return None

    if preset_id == "glm-intl":
        if norm in (
            "",
            "https://api.z.ai/api/anthropic",
            "https://api.z.ai/api/paas/v4",
            "https://api.z.ai/api/coding/paas/v4",
        ):
            if is_sub or "/coding/" in norm:
                return ("zhipu-coding-plan", "https://api.z.ai/api/coding/paas/v4", "subscription")
            return ("zhipu", "https://api.z.ai/api/paas/v4", "metered")
        return None

    if preset_id == "minimax-cn":
        if norm in ("", "https://api.minimaxi.com/anthropic", "https://api.minimaxi.com/v1"):
            if is_sub:
                return ("minimax-coding-plan", None, "subscription")
            return ("minimax", None, "metered")
        return None

    if preset_id == "minimax-intl":
        if norm in ("", "https://api.minimax.io/anthropic", "https://api.minimax.io/v1"):
            if is_sub:
                return ("minimax-coding-plan", "https://api.minimax.io/v1", "subscription")
            return ("minimax", "https://api.minimax.io/v1", "metered")
        return None

    if preset_id == "ark-coding-plan":
        if norm in (
            "",
            "https://ark.cn-beijing.volces.com/api/coding",
            "https://ark.cn-beijing.volces.com/api/coding/v3",
        ):
            return ("ark-coding-plan", None, "subscription")
        return None

    if preset_id == "ark-agent-plan":
        if norm in (
            "",
            "https://ark.cn-beijing.volces.com/api/plan",
            "https://ark.cn-beijing.volces.com/api/plan/v3",
        ):
            return ("ark-agent-plan", None, "subscription")
        return None

    return None


def _highest_agent_connection_id(bind: sa.Connection) -> int:
    max_id = bind.scalar(sa.text("SELECT MAX(id) FROM agent_connections")) or 0
    seq = 0
    if bind.dialect.name == "sqlite" and bind.scalar(
        sa.text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'")
    ):
        seq = bind.scalar(sa.text("SELECT seq FROM sqlite_sequence WHERE name = 'agent_connections'")) or 0
    if bind.dialect.name == "postgresql":
        agent_label = "provider ~ '^agent-[0-9]+$'"
    else:
        agent_label = "provider GLOB 'agent-[0-9]*' AND substr(provider, 7) NOT GLOB '*[^0-9]*'"
    api_ref = (
        bind.scalar(sa.text(f"SELECT MAX(CAST(substr(provider, 7) AS BIGINT)) FROM api_calls WHERE {agent_label}")) or 0
    )
    return max(int(max_id), int(seq), int(api_ref))


@contextmanager
def _preserve_sqlite_agent_sequence(bind: sa.Connection, floor: int) -> Iterator[None]:
    high_water = max(floor, _highest_agent_connection_id(bind))
    yield
    _set_sqlite_agent_sequence_floor(bind, high_water)


def _set_sqlite_agent_sequence_floor(bind: sa.Connection, high_water: int) -> None:
    if bind.dialect.name != "sqlite" or high_water <= 0:
        return
    params = {"table": "agent_connections", "hw": high_water}
    updated = bind.execute(
        sa.text("UPDATE sqlite_sequence SET seq = MAX(seq, :hw) WHERE name = :table"),
        params,
    )
    if updated.rowcount == 0:
        bind.execute(
            sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES (:table, :hw)"),
            params,
        )


def _upsert_system_setting(bind: sa.Connection, key: str, value: str, now: datetime) -> None:
    updated = bind.execute(
        sa.text("UPDATE system_setting SET value = :val, updated_at = :now WHERE key = :key"),
        {"key": key, "val": value, "now": now},
    )
    if updated.rowcount == 0:
        bind.execute(
            sa.text("INSERT INTO system_setting (key, value, updated_at) VALUES (:key, :val, :now)"),
            {"key": key, "val": value, "now": now},
        )


def _upsert_provider_multiplier(bind: sa.Connection, provider_id: str, multiplier: float, now: datetime) -> None:
    val = repr(float(multiplier))
    updated = bind.execute(
        sa.text(
            "UPDATE provider_config SET value = :val, updated_at = :now "
            "WHERE provider = :provider AND key = 'price_multiplier'"
        ),
        {"provider": provider_id, "val": val, "now": now},
    )
    if updated.rowcount == 0:
        bind.execute(
            sa.text(
                "INSERT INTO provider_config (provider, key, value, is_secret, updated_at) "
                "VALUES (:provider, 'price_multiplier', :val, :is_secret, :now)"
            ),
            {"provider": provider_id, "val": val, "is_secret": False, "now": now},
        )


def _get_or_create_builtin_credential(
    bind: sa.Connection,
    *,
    provider_id: str,
    name: str,
    api_key: str,
    base_url: str | None,
    billing_mode: str,
    now: datetime,
) -> int | None:
    existing_rows = (
        bind.execute(
            sa.text(
                "SELECT id, api_key, base_url, billing_mode, is_active "
                "FROM provider_credential WHERE provider = :provider ORDER BY is_active DESC, id ASC"
            ),
            {"provider": provider_id},
        )
        .mappings()
        .all()
    )

    target_url = _effective_cred_url(provider_id, base_url)
    has_active = any(row["is_active"] for row in existing_rows)
    for row in existing_rows:
        if (
            (row["api_key"] or "").strip() == api_key
            and _effective_cred_url(provider_id, row["base_url"]) == target_url
            and (row["billing_mode"] or "metered") == billing_mode
        ):
            if not row["is_active"]:
                if has_active:
                    return None
                bind.execute(
                    sa.text("UPDATE provider_credential SET is_active = true, updated_at = :now WHERE id = :id"),
                    {"id": row["id"], "now": now},
                )
            return int(row["id"])
    if has_active:
        return None

    cred_table = sa.table(
        "provider_credential",
        sa.column("id", sa.Integer),
        sa.column("provider", sa.String),
        sa.column("name", sa.String),
        sa.column("api_key", sa.Text),
        sa.column("base_url", sa.Text),
        sa.column("billing_mode", sa.String),
        sa.column("is_active", sa.Boolean),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    stmt = (
        sa.insert(cred_table)
        .values(
            provider=provider_id,
            name=(name or provider_id)[:128],
            api_key=api_key or None,
            base_url=base_url,
            billing_mode=billing_mode,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        .returning(cred_table.c.id)
    )
    return int(bind.execute(stmt).scalar_one())


def _create_custom_provider(
    bind: sa.Connection,
    *,
    display_name: str,
    wire_protocol: str,
    base_url: str,
    api_key: str,
    billing_mode: str,
    models: list[str],
    entry_binding: str | None,
    multiplier: float,
    now: datetime,
) -> int:
    cp_table = sa.table(
        "custom_provider",
        sa.column("id", sa.Integer),
        sa.column("display_name", sa.String),
        sa.column("discovery_format", sa.String),
        sa.column("base_url", sa.Text),
        sa.column("api_key", sa.Text),
        sa.column("billing_mode", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    discovery_format = _PROTOCOL_TO_DISCOVERY_FORMAT.get(wire_protocol, "anthropic")
    effective_base = base_url.strip() or _PROTOCOL_FALLBACK_BASE_URL.get(wire_protocol, "https://api.anthropic.com")
    cp_id = int(
        bind.execute(
            sa.insert(cp_table)
            .values(
                display_name=(display_name or "Custom Provider")[:128],
                discovery_format=discovery_format,
                base_url=effective_base,
                api_key=api_key,
                billing_mode=billing_mode,
                created_at=now,
                updated_at=now,
            )
            .returning(cp_table.c.id)
        ).scalar_one()
    )

    endpoint = _PROTOCOL_TO_ENDPOINT.get(wire_protocol, "anthropic-messages")
    seen_models: set[str] = set()
    ordered_models: list[str] = []
    for raw_m in models:
        m = (raw_m or "").strip()
        if m and m not in seen_models:
            seen_models.add(m)
            ordered_models.append(m)

    cpm_table = sa.table(
        "custom_provider_model",
        sa.column("provider_id", sa.Integer),
        sa.column("model_id", sa.String),
        sa.column("display_name", sa.String),
        sa.column("endpoint", sa.String),
        sa.column("is_default", sa.Boolean),
        sa.column("is_enabled", sa.Boolean),
        sa.column("multiplier", sa.Float),
        sa.column("entry_binding", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    for idx, model_id in enumerate(ordered_models):
        bind.execute(
            sa.insert(cpm_table).values(
                provider_id=cp_id,
                model_id=model_id[:128],
                display_name=model_id[:128],
                endpoint=endpoint,
                is_default=(idx == 0),
                is_enabled=True,
                multiplier=1.0,
                entry_binding=entry_binding if idx == 0 else None,
                created_at=now,
                updated_at=now,
            )
        )

    if abs(multiplier - 1.0) > 1e-9:
        _upsert_provider_multiplier(bind, f"custom-{cp_id}", multiplier, now)

    return cp_id


def _rebuild_agent_connections_sqlite(bind: sa.Connection, pre_delete_hw: int) -> None:
    with (
        _preserve_sqlite_agent_sequence(bind, pre_delete_hw),
        op.batch_alter_table(
            "agent_connections",
            recreate="always",
            table_kwargs={"sqlite_autoincrement": True},
        ) as batch_op,
    ):
        batch_op.drop_column("protocol")
        batch_op.drop_column("engine_override")
        batch_op.drop_column("base_url")
        batch_op.drop_column("api_key")
        batch_op.drop_column("haiku_model")
        batch_op.drop_column("sonnet_model")
        batch_op.drop_column("opus_model")
        batch_op.drop_column("subagent_model")
        batch_op.drop_column("multiplier")
        batch_op.drop_column("tier_bindings")
        batch_op.alter_column(
            "auth_mode",
            existing_type=sa.String(length=32),
            nullable=False,
            server_default="oauth",
        )
        batch_op.alter_column(
            "billing_mode",
            existing_type=sa.String(length=32),
            nullable=False,
            server_default="subscription",
        )
        batch_op.alter_column(
            "preset_id",
            existing_type=sa.String(length=64),
            nullable=True,
            server_default=None,
        )

    existing_indexes = {idx["name"] for idx in sa.inspect(bind).get_indexes("agent_connections")}
    if "ix_agent_connection_user" not in existing_indexes:
        op.create_index("ix_agent_connection_user", "agent_connections", ["user_id"], unique=False)
    if "uq_agent_connection_one_active_per_user" not in existing_indexes:
        op.create_index(
            "uq_agent_connection_one_active_per_user",
            "agent_connections",
            ["user_id"],
            unique=True,
            sqlite_where=sa.text("is_active = 1"),
            postgresql_where=sa.text("is_active"),
        )


def _ensure_sqlite_ddl_transaction(bind: sa.Connection) -> None:
    """Start an explicit SQLite transaction before DDL so failed upgrades roll back columns and data together."""
    if bind.dialect.name != "sqlite":
        return
    raw = getattr(bind.connection, "dbapi_connection", None)
    inner = getattr(raw, "_connection", None)
    if raw is not None and not getattr(raw, "in_transaction", False) and not getattr(inner, "in_transaction", False):
        bind.exec_driver_sql("BEGIN")


def _effective_builtin_multiplier(bind: sa.Connection, provider_id: str) -> float:
    raw = bind.scalar(
        sa.text("SELECT value FROM provider_config WHERE provider = :provider AND key = 'price_multiplier'"),
        {"provider": provider_id},
    )
    if isinstance(raw, str):
        try:
            parsed = float(raw.strip())
        except ValueError:
            return 1.0
        if math.isfinite(parsed) and parsed >= 0:
            return parsed
    return 1.0


def _normalize_postgres_utc_columns(bind: sa.Connection) -> None:
    """Older installations stored UTC wall times in timestamp without time zone columns."""
    drifted = bind.execute(
        sa.text(
            "SELECT table_schema, table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND data_type = 'timestamp without time zone' "
            "ORDER BY table_name, ordinal_position"
        )
    )
    for schema, table, column in drifted:
        if column in _UTC_COLUMNS.get(table, ()):
            quoted_column = bind.dialect.identifier_preparer.quote(column)
            op.alter_column(
                table,
                column,
                schema=schema,
                type_=sa.DateTime(timezone=True),
                postgresql_using=f"{quoted_column} AT TIME ZONE 'UTC'",
            )


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)

    if bind.dialect.name == "postgresql":
        _normalize_postgres_utc_columns(bind)
    _ensure_sqlite_ddl_transaction(bind)

    op.add_column(
        "agent_sessions",
        sa.Column("source_kind", sa.String(length=32), nullable=False, server_default="direct"),
    )
    op.add_column("agent_sessions", sa.Column("provider_id", sa.String(length=128), nullable=True))
    op.add_column("agent_sessions", sa.Column("credential_type", sa.String(length=32), nullable=True))
    op.add_column("agent_sessions", sa.Column("credential_id", sa.Integer(), nullable=True))
    op.add_column("agent_sessions", sa.Column("wire_protocol", sa.String(length=64), nullable=True))
    op.add_column("agent_sessions", sa.Column("state_namespace", sa.String(length=128), nullable=True))

    op.add_column("api_calls", sa.Column("billing_snapshot_json", sa.Text(), nullable=True))
    op.add_column("api_calls", sa.Column("provider_display_name", sa.String(length=128), nullable=True))

    pre_delete_hw = _highest_agent_connection_id(bind)

    default_conn_val = bind.scalar(
        sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_connection_id'")
    )
    default_conn_id: int | None = None
    if isinstance(default_conn_val, str) and default_conn_val.strip().isdigit():
        default_conn_id = int(default_conn_val.strip())

    legacy_model = bind.scalar(sa.text("SELECT value FROM system_setting WHERE key = 'anthropic_model'"))
    saved_default_model_val = bind.scalar(sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_model'"))
    saved_default_model = (
        saved_default_model_val.strip()
        if isinstance(saved_default_model_val, str) and saved_default_model_val.strip()
        else None
    )

    all_conns = (
        bind.execute(
            sa.text(
                "SELECT id, user_id, engine_kind, auth_mode, protocol, billing_mode, preset_id, "
                "display_name, base_url, api_key, model, is_active, multiplier, tier_bindings, cli_path, cli_args "
                "FROM agent_connections ORDER BY CASE WHEN id = :default_id THEN 0 WHEN is_active THEN 1 ELSE 2 END, id"
            ),
            {"default_id": default_conn_id},
        )
        .mappings()
        .all()
    )
    existing_conn_ids = {int(conn["id"]) for conn in all_conns}
    effective_default_conn_id = default_conn_id if default_conn_id in existing_conn_ids else None
    active_conn_id = next((int(conn["id"]) for conn in all_conns if conn["is_active"]), None)
    default_model_owner_id = effective_default_conn_id if effective_default_conn_id is not None else active_conn_id

    for conn in all_conns:
        display_name = (conn["display_name"] or "").strip()
        if display_name:
            bind.execute(
                sa.text(
                    "UPDATE api_calls SET provider_display_name = :name "
                    "WHERE provider = :provider_tag AND provider_display_name IS NULL"
                ),
                {"name": display_name[:128], "provider_tag": f"agent-{conn['id']}"},
            )

    bind.execute(
        sa.text(
            "UPDATE api_calls SET provider = 'legacy-anthropic' "
            "WHERE provider = 'anthropic' AND (purpose = 'assistant_session' OR session_id IS NOT NULL "
            "OR (purpose IS NULL AND task_id IS NULL))"
        )
    )

    migrated: dict[int, _MigratedTarget] = {}
    migrated_active_id: int | None = None

    for conn in all_conns:
        if conn["auth_mode"] != "api_key":
            continue
        conn_id = int(conn["id"])
        user_id = str(conn["user_id"] or _DEFAULT_USER_ID)
        if user_id != _DEFAULT_USER_ID:
            logger.warning(
                "Skipping non-default user api_key connection id=%s without cross-user merge; "
                "the row is removed as agent_connections retires api_key mode",
                conn_id,
            )
            continue

        raw_proto = (conn["protocol"] or "anthropic").strip()
        wire_protocol = raw_proto if raw_proto in _VALID_PROTOCOLS else "anthropic"
        raw_engine = (conn["engine_kind"] or "").strip()
        engine_kind = (
            raw_engine if raw_engine in ("claude_code", "codex", "pi") else _PROTOCOL_DEFAULT_ENGINE[wire_protocol]
        )
        billing_mode = "subscription" if conn["billing_mode"] == "subscription" else "metered"
        preset_id = (conn["preset_id"] or "").strip() or None
        api_key = (conn["api_key"] or "").strip()
        base_url = (conn["base_url"] or "").strip()
        model = (conn["model"] or "").strip() or None
        multiplier = float(conn["multiplier"]) if conn["multiplier"] is not None else 1.0
        entry_binding = _parse_model_entry_binding(conn["tier_bindings"])

        session_models = [
            str(r[0]).strip()
            for r in bind.execute(
                sa.text(
                    "SELECT DISTINCT model FROM agent_sessions "
                    "WHERE connection_id = :cid AND model IS NOT NULL AND model != ''"
                ),
                {"cid": conn_id},
            ).fetchall()
        ]
        if not model and not session_models and wire_protocol == "anthropic" and isinstance(legacy_model, str):
            model = legacy_model.strip() or None
        all_models = ([model] if model else []) + session_models
        if (
            conn_id == default_model_owner_id
            and saved_default_model is not None
            and saved_default_model not in all_models
        ):
            all_models.append(saved_default_model)

        builtin_match = None
        if preset_id != "arcreel" and abs(multiplier - 1.0) <= 1e-9 and entry_binding is None:
            builtin_match = _match_builtin_target(preset_id, wire_protocol, base_url, billing_mode)

        if builtin_match is not None:
            builtin_pid, canonical_base_url, effective_billing = builtin_match
            multiplier_compatible = (
                effective_billing != "metered"
                or abs(_effective_builtin_multiplier(bind, builtin_pid) - multiplier) <= 1e-9
            )
            cred_id = (
                _get_or_create_builtin_credential(
                    bind,
                    provider_id=builtin_pid,
                    name=str(conn["display_name"] or builtin_pid),
                    api_key=api_key,
                    base_url=canonical_base_url,
                    billing_mode=effective_billing,
                    now=now,
                )
                if multiplier_compatible
                else None
            )
            if cred_id is not None:
                migrated[conn_id] = _MigratedTarget(builtin_pid, "builtin", cred_id, wire_protocol, engine_kind, model)
                if conn["is_active"]:
                    migrated_active_id = conn_id
                continue
            billing_mode = effective_billing
            base_url = (
                base_url
                or resolve_builtin_protocol_base_url(builtin_pid, wire_protocol, canonical_base_url)
                or _effective_cred_url(builtin_pid, canonical_base_url)
            )
        cp_id = _create_custom_provider(
            bind,
            display_name=str(conn["display_name"] or ("ArcReel API" if preset_id == "arcreel" else "Custom Provider")),
            wire_protocol=wire_protocol,
            base_url=base_url or ("https://api.arc-reel.com" if preset_id == "arcreel" else ""),
            api_key=api_key,
            billing_mode=billing_mode,
            models=all_models,
            entry_binding=entry_binding,
            multiplier=multiplier,
            now=now,
        )
        target = _MigratedTarget(
            provider_id=f"custom-{cp_id}",
            credential_type="custom",
            credential_id=cp_id,
            wire_protocol=wire_protocol,
            engine_kind=engine_kind,
            model=model or (all_models[0] if all_models else None),
        )

        migrated[conn_id] = target
        if conn["is_active"]:
            migrated_active_id = conn_id

    for old_conn_id, target in migrated.items():
        bind.execute(
            sa.text(
                "UPDATE agent_sessions "
                "SET source_kind = 'provider', "
                "    provider_id = :provider_id, "
                "    credential_type = :credential_type, "
                "    credential_id = :credential_id, "
                "    wire_protocol = :wire_protocol, "
                "    state_namespace = :state_namespace, "
                "    connection_id = NULL, "
                "    model = CASE WHEN model IS NULL OR model = '' THEN :fallback_model ELSE model END "
                "WHERE connection_id = :old_conn_id AND engine_kind != 'legacy_sdk'"
            ),
            {
                "provider_id": target.provider_id,
                "credential_type": target.credential_type,
                "credential_id": target.credential_id,
                "wire_protocol": target.wire_protocol,
                "state_namespace": str(old_conn_id),
                "fallback_model": target.model,
                "old_conn_id": old_conn_id,
            },
        )

    bind.execute(
        sa.text("UPDATE agent_sessions SET archived_readonly = :ro WHERE engine_kind = 'legacy_sdk'"),
        {"ro": True},
    )

    chosen_default_target: _MigratedTarget | None = None
    if effective_default_conn_id is not None and effective_default_conn_id in migrated:
        chosen_default_target = migrated[effective_default_conn_id]
    elif effective_default_conn_id is None and migrated_active_id is not None and migrated_active_id in migrated:
        chosen_default_target = migrated[migrated_active_id]

    if chosen_default_target is not None:
        _upsert_system_setting(bind, "agent_default_source_kind", "provider", now)
        _upsert_system_setting(bind, "agent_default_provider_id", chosen_default_target.provider_id, now)
        _upsert_system_setting(bind, "agent_default_wire_protocol", chosen_default_target.wire_protocol, now)
        _upsert_system_setting(bind, "agent_default_engine_kind", chosen_default_target.engine_kind, now)
        existing_default_model = bind.scalar(
            sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_model'")
        )
        if (
            not (isinstance(existing_default_model, str) and existing_default_model.strip())
            and chosen_default_target.model
        ):
            _upsert_system_setting(bind, "agent_default_model", chosen_default_target.model, now)
        bind.execute(sa.text("DELETE FROM system_setting WHERE key = 'agent_default_connection_id'"))

    for legacy_key in _LEGACY_ANTHROPIC_SETTINGS:
        bind.execute(sa.text("DELETE FROM system_setting WHERE key = :k"), {"k": legacy_key})

    bind.execute(sa.text("DELETE FROM agent_connections WHERE auth_mode = 'api_key'"))

    for conn in all_conns:
        if conn["auth_mode"] == "api_key":
            continue
        conn_id = int(conn["id"])
        engine_kind = str(conn["engine_kind"] or "claude_code")
        preset_id = (conn["preset_id"] or "").strip() or None
        new_auth_mode = "local_acp" if (engine_kind == "acp" and preset_id != "antigravity") else "oauth"
        bind.execute(
            sa.text(
                "UPDATE agent_connections SET auth_mode = :auth_mode, billing_mode = CASE "
                "WHEN billing_mode IN ('metered', 'subscription') THEN billing_mode ELSE 'subscription' END WHERE id = :id"
            ),
            {"auth_mode": new_auth_mode, "id": conn_id},
        )

    if bind.dialect.name == "sqlite":
        _rebuild_agent_connections_sqlite(bind, pre_delete_hw)
    else:
        for col in (
            "protocol",
            "engine_override",
            "base_url",
            "api_key",
            "haiku_model",
            "sonnet_model",
            "opus_model",
            "subagent_model",
            "multiplier",
            "tier_bindings",
        ):
            op.drop_column("agent_connections", col)
        op.alter_column(
            "agent_connections",
            "auth_mode",
            existing_type=sa.String(length=32),
            nullable=False,
            server_default="oauth",
        )
        op.alter_column(
            "agent_connections",
            "billing_mode",
            existing_type=sa.String(length=32),
            nullable=False,
            server_default="subscription",
        )
        op.alter_column(
            "agent_connections",
            "preset_id",
            existing_type=sa.String(length=64),
            nullable=True,
            server_default=None,
        )

    bind.execute(sa.text("UPDATE agent_connections SET preset_id = NULL WHERE preset_id = '__custom__'"))


def _restore_provider_connections(bind: sa.Connection, high_water: int) -> None:
    sessions = sa.Table("agent_sessions", sa.MetaData(), autoload_with=bind)
    columns = [
        sessions.c[name]
        for name in (
            "user_id",
            "credential_type",
            "credential_id",
            "provider_id",
            "wire_protocol",
            "engine_kind",
            "state_namespace",
        )
    ]
    groups = (
        bind.execute(
            sa.select(*columns, sa.func.min(sessions.c.model).label("model"))
            .where(sessions.c.source_kind == "provider")
            .group_by(*columns)
            .order_by(*columns)
        )
        .mappings()
        .all()
    )
    if not groups:
        return
    connections = sa.Table("agent_connections", sa.MetaData(), autoload_with=bind)
    used = set(bind.scalars(sa.select(connections.c.id)))
    defaults = dict(
        bind.execute(sa.text("SELECT key, value FROM system_setting WHERE key LIKE 'agent_default_%'")).all()
    )
    reserved = {
        int(ns)
        for row in groups
        if isinstance(ns := row["state_namespace"], str) and ns.isascii() and ns.isdigit() and 0 < int(ns) <= 2147483647
    }
    next_id = max(used | reserved | {high_water}) + 1
    now = datetime.now(UTC)
    restored_default = False
    for row in groups:
        if row["credential_type"] == "builtin":
            lookup = (
                "SELECT name AS display_name, api_key, base_url, billing_mode, is_active FROM provider_credential "
                "WHERE id = :credential_id AND provider = :provider_id"
            )
        elif row["credential_type"] == "custom":
            lookup = "SELECT display_name, api_key, base_url, billing_mode, true AS is_active FROM custom_provider WHERE id = :credential_id"
        else:
            continue
        credential = bind.execute(sa.text(lookup), dict(row)).mappings().first()
        namespace = row["state_namespace"] or ""
        old_id = int(namespace) if namespace.isascii() and namespace.isdigit() else 0
        if old_id not in reserved or old_id in used:
            old_id = next_id
            next_id += 1
        used.add(old_id)
        if credential is not None:
            base_url = credential["base_url"]
            if row["credential_type"] == "builtin":
                base_url = (
                    resolve_builtin_protocol_base_url(row["provider_id"], row["wire_protocol"], base_url) or base_url
                )
            bind.execute(
                connections.insert().values(
                    display_name=credential["display_name"],
                    api_key=credential["api_key"],
                    base_url=base_url,
                    billing_mode=credential["billing_mode"],
                    id=old_id,
                    user_id=row["user_id"],
                    engine_kind=row["engine_kind"],
                    protocol=row["wire_protocol"],
                    auth_mode="api_key",
                    model=row["model"],
                    is_active=False,
                    created_at=now,
                    updated_at=now,
                )
            )
        bind.execute(
            sessions.update()
            .where(sessions.c.source_kind == "provider", *(col == row[col.name] for col in columns))
            .values(connection_id=old_id)
        )
        if (
            not restored_default
            and credential is not None
            and credential["is_active"]
            and row["user_id"] == _DEFAULT_USER_ID
            and defaults.get("agent_default_source_kind") == "provider"
            and defaults.get("agent_default_provider_id") == row["provider_id"]
            and defaults.get("agent_default_wire_protocol", row["wire_protocol"]) == row["wire_protocol"]
            and defaults.get("agent_default_engine_kind", row["engine_kind"]) == row["engine_kind"]
        ):
            _upsert_system_setting(bind, "agent_default_connection_id", str(old_id), now)
            restored_default = True
    _set_sqlite_agent_sequence_floor(bind, max(used, default=0))
    if bind.dialect.name == "postgresql" and used:
        bind.execute(
            sa.text(
                "SELECT setval(seq, GREATEST(:max_id, pg_sequence_last_value(seq))) "
                "FROM (SELECT pg_get_serial_sequence('agent_connections', 'id')::regclass AS seq) s"
            ),
            {"max_id": max(used)},
        )


def downgrade() -> None:
    bind = op.get_bind()
    pre_hw = _highest_agent_connection_id(bind)
    bind.execute(sa.text("UPDATE agent_connections SET preset_id = '__custom__' WHERE preset_id IS NULL"))

    if bind.dialect.name == "sqlite":
        with (
            _preserve_sqlite_agent_sequence(bind, pre_hw),
            op.batch_alter_table(
                "agent_connections",
                recreate="always",
                table_kwargs={"sqlite_autoincrement": True},
            ) as batch_op,
        ):
            batch_op.add_column(sa.Column("protocol", sa.String(length=64), nullable=True))
            batch_op.add_column(sa.Column("engine_override", sa.Boolean(), nullable=False, server_default=sa.false()))
            batch_op.add_column(sa.Column("base_url", sa.Text(), nullable=True))
            batch_op.add_column(sa.Column("api_key", sa.Text(), nullable=True))
            batch_op.add_column(sa.Column("haiku_model", sa.String(length=128), nullable=True))
            batch_op.add_column(sa.Column("sonnet_model", sa.String(length=128), nullable=True))
            batch_op.add_column(sa.Column("opus_model", sa.String(length=128), nullable=True))
            batch_op.add_column(sa.Column("subagent_model", sa.String(length=128), nullable=True))
            batch_op.add_column(sa.Column("multiplier", sa.Float(), nullable=False, server_default=sa.text("1")))
            batch_op.add_column(sa.Column("tier_bindings", sa.JSON(), nullable=True))
            batch_op.alter_column(
                "auth_mode",
                existing_type=sa.String(length=32),
                nullable=False,
                server_default="api_key",
            )
            batch_op.alter_column(
                "billing_mode",
                existing_type=sa.String(length=32),
                nullable=False,
                server_default="metered",
            )
            batch_op.alter_column(
                "preset_id",
                existing_type=sa.String(length=64),
                nullable=False,
                server_default="__custom__",
            )
    else:
        op.add_column("agent_connections", sa.Column("protocol", sa.String(length=64), nullable=True))
        op.add_column(
            "agent_connections",
            sa.Column("engine_override", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
        op.add_column("agent_connections", sa.Column("base_url", sa.Text(), nullable=True))
        op.add_column("agent_connections", sa.Column("api_key", sa.Text(), nullable=True))
        op.add_column("agent_connections", sa.Column("haiku_model", sa.String(length=128), nullable=True))
        op.add_column("agent_connections", sa.Column("sonnet_model", sa.String(length=128), nullable=True))
        op.add_column("agent_connections", sa.Column("opus_model", sa.String(length=128), nullable=True))
        op.add_column("agent_connections", sa.Column("subagent_model", sa.String(length=128), nullable=True))
        op.add_column(
            "agent_connections",
            sa.Column("multiplier", sa.Float(), nullable=False, server_default=sa.text("1")),
        )
        op.add_column("agent_connections", sa.Column("tier_bindings", sa.JSON(), nullable=True))
        op.execute(sa.text("UPDATE agent_connections SET preset_id = '__custom__' WHERE preset_id IS NULL"))
        op.alter_column(
            "agent_connections",
            "auth_mode",
            existing_type=sa.String(length=32),
            nullable=False,
            server_default="api_key",
        )
        op.alter_column(
            "agent_connections",
            "billing_mode",
            existing_type=sa.String(length=32),
            nullable=False,
            server_default="metered",
        )
        op.alter_column(
            "agent_connections",
            "preset_id",
            existing_type=sa.String(length=64),
            nullable=False,
            server_default="__custom__",
        )

    bind.execute(
        sa.text("UPDATE agent_connections SET auth_mode = 'subscription' WHERE auth_mode IN ('oauth', 'local_acp')")
    )

    _restore_provider_connections(bind, pre_hw)
    op.drop_column("api_calls", "provider_display_name")
    op.drop_column("api_calls", "billing_snapshot_json")

    for col in ("state_namespace", "wire_protocol", "credential_id", "credential_type", "provider_id", "source_kind"):
        op.drop_column("agent_sessions", col)
