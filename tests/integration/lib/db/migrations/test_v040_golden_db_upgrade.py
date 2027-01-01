"""验证真实 v0.40.0 (199a2831a) SQLite 与 PostgreSQL 黄金快照经 1.0.0 后迁移无损升级。"""

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from lib.billing.usage_summary import aggregate_usage
from lib.db import bind_runtime_database, init_db
from lib.db.repositories.usage_repo import UsageFilters, UsageRepository
from tests.integration.lib.db.migrations.schema_parity import assert_strict_orm_parity
from tests.integration.lib.db.migrations.snapshot_cache import make_alembic_config

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
_V040_DIR = _PROJECT_ROOT / "tests/fixtures/released_archives/v0.40.0"
_V040_DB = _V040_DIR / "arcreel.db"
_V040_DB_SHA256 = "5bc3804d9c16f41b7ba6ba1bc3a276363a156afe63999bc38bc10870cc6c8772"
_V040_PG_SQL = _V040_DIR / "arcreel_postgres.sql"
_V040_PG_SQL_SHA256 = "c714b65281ca7c9f4852f1d9eeb24c3802a94c5d0877963b3ea530a8cade3fcc"
_V040_ALEMBIC_HEAD = "e9a1c3f4d812"

type _Transcript = list[dict[str, Any]]


@dataclass(frozen=True)
class _PreUpgradeBaseline:
    agent_credentials: list[dict[str, Any]]
    api_calls: list[dict[str, Any]]
    logged_events: list[dict[str, Any]]
    batches: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    batch_tasks: list[dict[str, Any]]
    provider_credentials: list[dict[str, Any]]
    custom_providers: list[dict[str, Any]]
    custom_provider_models: list[dict[str, Any]]


def _decode_json(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


def _expected_entry_binding(raw_tier_bindings: Any) -> str | None:
    parsed = _decode_json(raw_tier_bindings)
    if isinstance(parsed, dict):
        val = parsed.get("model")
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _read_sqlite_baseline() -> _PreUpgradeBaseline:
    assert hashlib.sha256(_V040_DB.read_bytes()).hexdigest() == _V040_DB_SHA256
    conn = sqlite3.connect(_V040_DB)
    conn.row_factory = sqlite3.Row
    try:

        def fetch(sql: str, params: tuple[object, ...] = ()) -> list[dict[str, Any]]:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

        return _PreUpgradeBaseline(
            agent_credentials=fetch(
                "SELECT id, user_id, preset_id, display_name, base_url, api_key, model, haiku_model, "
                "sonnet_model, opus_model, subagent_model, is_active, multiplier, tier_bindings "
                "FROM agent_anthropic_credentials ORDER BY id"
            ),
            api_calls=fetch(
                "SELECT id, project_name, call_type, model, prompt, status, output_path, cost_amount, "
                "currency, provider, usage_tokens, user_id, input_tokens, output_tokens, segment_id, "
                "task_id, purpose, session_id "
                "FROM api_calls ORDER BY id"
            ),
            logged_events=fetch(
                "SELECT seq, entry_type, payload, client_key, user_id "
                "FROM agent_session_event_log WHERE session_id = ? ORDER BY seq",
                ("sdk-v040-logged",),
            ),
            batches=fetch(
                "SELECT batch_id, project_name, operation, requested_json, blocked_json, source, user_id "
                "FROM batches ORDER BY batch_id"
            ),
            tasks=fetch(
                "SELECT task_id, project_name, task_type, media_type, resource_id, status, provider_id, "
                "batch_id, result_json FROM tasks ORDER BY task_id"
            ),
            batch_tasks=fetch("SELECT batch_id, task_id, unit_id, deduped FROM batch_tasks ORDER BY batch_id, task_id"),
            provider_credentials=fetch(
                "SELECT id, provider, name, api_key, is_active FROM provider_credential ORDER BY id"
            ),
            custom_providers=fetch(
                "SELECT id, display_name, base_url, api_key, discovery_format, image_max_workers "
                "FROM custom_provider ORDER BY id"
            ),
            custom_provider_models=fetch(
                "SELECT id, provider_id, model_id, display_name, is_default, is_enabled, endpoint, multiplier, "
                "entry_binding FROM custom_provider_model ORDER BY id"
            ),
        )
    finally:
        conn.close()


def _copy_golden_db(target: Path) -> Path:
    assert hashlib.sha256(_V040_DB.read_bytes()).hexdigest() == _V040_DB_SHA256
    shutil.copy2(_V040_DB, target)
    return target


def _run_alembic_cli(database_url: str, *args: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=_PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )


def _postgres_url_from_env() -> str | None:
    for var in ("DATABASE_URL", "TEST_DATABASE_URL"):
        raw = os.environ.get(var, "").strip()
        if raw.startswith("postgresql+asyncpg://"):
            return raw
    return None


async def _assert_pre_upgrade_v040_state(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        versions = [str(r[0]) for r in (await conn.execute(text("SELECT version_num FROM alembic_version"))).all()]
        assert versions == [_V040_ALEMBIC_HEAD]
        tables = set(await conn.run_sync(lambda c: sa_inspect(c).get_table_names()))
        assert {"agent_anthropic_credentials", "agent_session_entries", "agent_session_summaries"} <= tables
        assert {"agent_connections", "agent_wakeup_deliveries", "mcp_servers"}.isdisjoint(tables)


async def _assert_post_upgrade_contracts(
    engine: AsyncEngine,
    baseline: _PreUpgradeBaseline,
    expected_head: str,
) -> _Transcript:
    is_sqlite = engine.dialect.name == "sqlite"
    async with engine.connect() as conn:
        versions = [str(r[0]) for r in (await conn.execute(text("SELECT version_num FROM alembic_version"))).all()]
        assert versions == [expected_head]

        tables = set(await conn.run_sync(lambda c: sa_inspect(c).get_table_names()))
        assert {"agents", "agent_wakeup_deliveries", "mcp_servers"} <= tables
        assert {"agent_anthropic_credentials", "agent_session_entries", "agent_session_summaries"}.isdisjoint(tables)

        def _index_names(sync_conn: Any, table_name: str) -> set[str]:
            return {idx["name"] for idx in sa_inspect(sync_conn).get_indexes(table_name) if idx.get("name")}

        def _column_names(sync_conn: Any, table_name: str) -> set[str]:
            return {col["name"] for col in sa_inspect(sync_conn).get_columns(table_name)}

        batches_indexes = await conn.run_sync(_index_names, "batches")
        assert "ix_batches_origin_session_id" in batches_indexes
        assert "ix_mcp_server_user_scope" in await conn.run_sync(_index_names, "mcp_servers")

        assert {"ix_provider_credential_provider", "uq_provider_credential_one_active"} <= await conn.run_sync(
            _index_names, "provider_credential"
        )
        assert {"ix_agents_user_id", "uq_agents_one_default_per_user"} <= await conn.run_sync(_index_names, "agents")

        from sqlalchemy import select as sa_select

        from lib.db.models.task import GenerationBatch, Task

        batch_rows = (
            await conn.execute(
                sa_select(
                    GenerationBatch.batch_id,
                    GenerationBatch.project_name,
                    GenerationBatch.operation,
                    GenerationBatch.requested_json,
                    GenerationBatch.blocked_json,
                    GenerationBatch.source,
                    GenerationBatch.user_id,
                    GenerationBatch.submission_state,
                    GenerationBatch.origin_session_id,
                    GenerationBatch.origin_tool_call_id,
                ).order_by(GenerationBatch.batch_id)
            )
        ).all()
        assert [
            (
                r.batch_id,
                r.project_name,
                r.operation,
                r.requested_json,
                r.blocked_json,
                r.source,
                r.user_id,
                r.submission_state,
                r.origin_session_id,
                r.origin_tool_call_id,
            )
            for r in batch_rows
        ] == [
            (
                src["batch_id"],
                src["project_name"],
                src["operation"],
                _decode_json(src["requested_json"]),
                _decode_json(src["blocked_json"]),
                src["source"],
                src["user_id"],
                "submitted",
                None,
                None,
            )
            for src in baseline.batches
        ]

        task_rows = (
            (
                await conn.execute(
                    sa_select(
                        Task.task_id,
                        Task.project_name,
                        Task.task_type,
                        Task.media_type,
                        Task.resource_id,
                        Task.status,
                        Task.provider_id,
                        Task.batch_id,
                        Task.result_json,
                    ).order_by(Task.task_id)
                )
            )
            .mappings()
            .all()
        )
        assert [dict(r) for r in task_rows] == [
            {**src, "result_json": _decode_json(src["result_json"])} for src in baseline.tasks
        ]

        batch_task_rows = (
            (
                await conn.execute(
                    text("SELECT batch_id, task_id, unit_id, deduped FROM batch_tasks ORDER BY batch_id, task_id")
                )
            )
            .mappings()
            .all()
        )
        assert [(r["batch_id"], r["task_id"], r["unit_id"], bool(r["deduped"])) for r in batch_task_rows] == [
            (src["batch_id"], src["task_id"], src["unit_id"], bool(src["deduped"])) for src in baseline.batch_tasks
        ]

        conn_columns = await conn.run_sync(_column_names, "agents")
        assert {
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
            "model",
            "reasoning_effort",
        }.isdisjoint(conn_columns)
        assert {
            "id",
            "user_id",
            "engine_kind",
            "source_kind",
            "billing_mode",
            "preset_id",
            "display_name",
            "models",
            "is_default",
            "cli_path",
            "cli_args",
        } <= conn_columns
        assert (
            await conn.execute(text("SELECT id FROM agents WHERE source_kind != 'provider' ORDER BY id"))
        ).all() == []

        custom_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT id, display_name, base_url, api_key, discovery_format, image_max_workers, billing_mode "
                        "FROM custom_provider ORDER BY id"
                    )
                )
            )
            .mappings()
            .all()
        )
        original_cp_ids = {int(src["id"]) for src in baseline.custom_providers}
        original_custom_rows = [r for r in custom_rows if int(r["id"]) in original_cp_ids]
        migrated_custom_rows = [r for r in custom_rows if int(r["id"]) not in original_cp_ids]
        assert [
            (
                r["id"],
                r["display_name"],
                r["base_url"],
                r["api_key"],
                r["discovery_format"],
                r["image_max_workers"],
                r["billing_mode"],
            )
            for r in original_custom_rows
        ] == [
            (
                src["id"],
                src["display_name"],
                src["base_url"],
                src["api_key"],
                src["discovery_format"],
                src["image_max_workers"],
                "metered",
            )
            for src in baseline.custom_providers
        ]
        assert len(migrated_custom_rows) == len(baseline.agent_credentials) == 2
        migrated_cp_id_by_cred_id: dict[int, int] = {}
        for migrated, src in zip(migrated_custom_rows, baseline.agent_credentials, strict=True):
            assert (
                migrated["display_name"],
                migrated["base_url"],
                migrated["api_key"],
                migrated["discovery_format"],
                migrated["image_max_workers"],
                migrated["billing_mode"],
            ) == (
                src["display_name"],
                src["base_url"],
                src["api_key"],
                "anthropic",
                None,
                "metered",
            )
            migrated_cp_id_by_cred_id[int(src["id"])] = int(migrated["id"])

        custom_model_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT id, provider_id, model_id, display_name, is_default, is_enabled, endpoint, "
                        "multiplier, entry_binding FROM custom_provider_model ORDER BY id"
                    )
                )
            )
            .mappings()
            .all()
        )
        original_model_rows = [r for r in custom_model_rows if int(r["provider_id"]) in original_cp_ids]
        migrated_model_rows = [r for r in custom_model_rows if int(r["provider_id"]) not in original_cp_ids]
        assert [
            (
                r["id"],
                r["provider_id"],
                r["model_id"],
                r["display_name"],
                bool(r["is_default"]),
                bool(r["is_enabled"]),
                r["endpoint"],
                r["multiplier"],
                r["entry_binding"],
            )
            for r in original_model_rows
        ] == [
            (
                src["id"],
                src["provider_id"],
                src["model_id"],
                src["display_name"],
                bool(src["is_default"]),
                bool(src["is_enabled"]),
                src["endpoint"],
                src["multiplier"],
                src["entry_binding"],
            )
            for src in baseline.custom_provider_models
        ]
        assert [
            (
                int(r["provider_id"]),
                r["model_id"],
                r["display_name"],
                bool(r["is_default"]),
                bool(r["is_enabled"]),
                r["endpoint"],
                r["multiplier"],
                r["entry_binding"],
            )
            for r in migrated_model_rows
        ] == [
            (
                migrated_cp_id_by_cred_id[int(src["id"])],
                src["model"],
                src["model"],
                True,
                True,
                "anthropic-messages",
                1.0,
                _expected_entry_binding(src["tier_bindings"]),
            )
            for src in baseline.agent_credentials
        ]

        provider_config_rows = (
            (
                await conn.execute(
                    text("SELECT provider, key, value, is_secret FROM provider_config ORDER BY provider, key")
                )
            )
            .mappings()
            .all()
        )
        expected_multiplier_rows = [
            (
                f"custom-{migrated_cp_id_by_cred_id[int(src['id'])]}",
                "price_multiplier",
                float(src["multiplier"]),
                False,
            )
            for src in baseline.agent_credentials
            if abs(float(src["multiplier"]) - 1.0) > 1e-9
        ]
        assert len(expected_multiplier_rows) == 1
        assert [
            (r["provider"], r["key"], float(r["value"]), bool(r["is_secret"])) for r in provider_config_rows
        ] == expected_multiplier_rows

        settings = {
            str(r["key"]): str(r["value"])
            for r in (await conn.execute(text("SELECT key, value FROM system_setting"))).mappings().all()
        }
        primary_cred = baseline.agent_credentials[0]
        assert int(primary_cred["id"]) == 1
        assert "agent_default_provider_id" not in settings
        default = (
            await conn.execute(text("SELECT provider_id,wire_protocol,engine_kind FROM agents WHERE is_default"))
        ).one()
        assert tuple(default) == (
            f"custom-{migrated_cp_id_by_cred_id[1]}",
            "anthropic",
            "claude_code",
        )
        assert settings["agent_default_model"] == primary_cred["model"]
        assert "agent_default_credential_id" not in settings
        assert "agent_default_connection_id" not in settings
        assert {
            "anthropic_api_key",
            "anthropic_base_url",
            "anthropic_model",
            "anthropic_default_haiku_model",
            "anthropic_default_sonnet_model",
            "anthropic_default_opus_model",
            "claude_code_subagent_model",
        }.isdisjoint(settings)

        session_columns = await conn.run_sync(_column_names, "agent_sessions")
        assert {
            "source_kind",
            "provider_id",
            "credential_type",
            "credential_id",
            "wire_protocol",
            "state_namespace",
        } <= session_columns
        session_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT id, sdk_session_id, engine_kind, agent_id, engine_thread_id, title, "
                        "model, archived_readonly, migration_status, source_kind, provider_id, "
                        "credential_type, credential_id, wire_protocol, state_namespace "
                        "FROM agent_sessions ORDER BY id"
                    )
                )
            )
            .mappings()
            .all()
        )
        assert [
            (
                r["id"],
                r["engine_kind"],
                r["agent_id"],
                r["engine_thread_id"],
                r["model"],
                bool(r["archived_readonly"]),
                r["migration_status"],
                r["source_kind"],
                r["provider_id"],
                r["credential_type"],
                r["credential_id"],
                r["wire_protocol"],
                r["state_namespace"],
            )
            for r in session_rows
        ] == [
            (
                "sess-v040-backfill",
                "legacy_sdk",
                1,
                "sdk-v040-backfill",
                "claude-sonnet-4-6",
                True,
                "migrated_readonly",
                "direct",
                None,
                None,
                None,
                None,
                None,
            ),
            (
                "sess-v040-logged",
                "legacy_sdk",
                2,
                "sdk-v040-logged",
                "doubao-seed-code",
                True,
                "migrated_readonly",
                "direct",
                None,
                None,
                None,
                None,
                None,
            ),
        ]
        assert session_rows[0]["title"] == "Plan episode 1 harbor opening scene."
        assert session_rows[1]["title"] == "Existing Logged Session"

        backfilled_events = (
            (
                await conn.execute(
                    text(
                        "SELECT seq, entry_type, payload FROM agent_session_event_log "
                        "WHERE session_id = :sid ORDER BY seq"
                    ),
                    {"sid": "sdk-v040-backfill"},
                )
            )
            .mappings()
            .all()
        )
        assert [int(r["seq"]) for r in backfilled_events] == list(range(len(backfilled_events)))
        parsed_backfilled = [_decode_json(r["payload"]) for r in backfilled_events]
        # 会话回看须保持主消息、子代理和工具结果的原始先后关系。
        assert [(e["type"], e.get("parent_tool_use_id"), e.get("tool_use_id")) for e in parsed_backfilled] == [
            ("user", None, None),
            ("assistant", None, None),
            ("user", "toolu_sub_01", None),
            ("assistant", "toolu_sub_01", None),
            ("tool_result", None, "toolu_sub_01"),
            ("assistant", None, None),
        ]
        subagent_events = [e for e in parsed_backfilled if e.get("parent_tool_use_id") == "toolu_sub_01"]
        assert any(
            e.get("uuid") == "msg-sub-u1"
            and e.get("type") == "user"
            and any("Draft opening harbor shot details." in str(b.get("text", "")) for b in e.get("content", []))
            for e in subagent_events
        )
        assert any(
            e.get("uuid") == "msg-sub-a1"
            and e.get("type") == "assistant"
            and any("Lin stands by the dawn harbor pier." in str(b.get("text", "")) for b in e.get("content", []))
            for e in subagent_events
        )
        assert any(
            event.get("type") == "assistant"
            and any("harbor opening plan is complete" in str(b.get("text", "")) for b in event.get("content", []))
            for event in parsed_backfilled
        )

        logged_events = (
            (
                await conn.execute(
                    text(
                        "SELECT seq, entry_type, payload, client_key, user_id FROM agent_session_event_log "
                        "WHERE session_id = :sid ORDER BY seq"
                    ),
                    {"sid": "sdk-v040-logged"},
                )
            )
            .mappings()
            .all()
        )
        assert [
            (int(r["seq"]), r["entry_type"], _decode_json(r["payload"]), r["client_key"], r["user_id"])
            for r in logged_events
        ] == [
            (int(src["seq"]), src["entry_type"], _decode_json(src["payload"]), src["client_key"], src["user_id"])
            for src in baseline.logged_events
        ]

        cred_display_name_by_provider = {
            f"agent-{int(cred['id'])}": cred["display_name"] for cred in baseline.agent_credentials
        }
        api_call_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT id, project_name, call_type, model, prompt, status, output_path, cost_amount, "
                        "currency, provider, usage_tokens, user_id, input_tokens, output_tokens, segment_id, "
                        "task_id, purpose, session_id, billing_mode, api_equivalent_cost, "
                        "billing_snapshot_json, provider_display_name "
                        "FROM api_calls ORDER BY id"
                    )
                )
            )
            .mappings()
            .all()
        )
        assert len(api_call_rows) == len(baseline.api_calls) == 4
        for migrated, src in zip(api_call_rows, baseline.api_calls, strict=True):
            assert (
                migrated["id"],
                migrated["project_name"],
                migrated["call_type"],
                migrated["model"],
                migrated["prompt"],
                migrated["status"],
                migrated["output_path"],
                migrated["cost_amount"],
                migrated["currency"],
                migrated["provider"],
                migrated["usage_tokens"],
                migrated["user_id"],
                migrated["input_tokens"],
                migrated["output_tokens"],
                migrated["segment_id"],
                migrated["task_id"],
                migrated["purpose"],
                migrated["session_id"],
                migrated["billing_mode"],
                migrated["api_equivalent_cost"],
                migrated["billing_snapshot_json"],
                migrated["provider_display_name"],
            ) == (
                src["id"],
                src["project_name"],
                src["call_type"],
                src["model"],
                src["prompt"],
                src["status"],
                src["output_path"],
                src["cost_amount"],
                src["currency"],
                src["provider"],
                src["usage_tokens"],
                src["user_id"],
                src["input_tokens"],
                src["output_tokens"],
                src["segment_id"],
                src["task_id"],
                src["purpose"],
                src["session_id"],
                "metered",
                None,
                None,
                cred_display_name_by_provider.get(src["provider"]),
            )
        assert [
            (r["provider"], r["provider_display_name"], r["call_type"], r["status"], r["purpose"])
            for r in api_call_rows
        ] == [
            ("agent-1", "Fixture Primary Claude", "text", "success", "assistant_session"),
            ("agent-5", None, "text", "success", "assistant_session"),
            ("ark-agent-plan", None, "image", "success", None),
            ("gemini-aistudio", None, "image", "success", None),
        ]

        provider_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT id, provider, name, api_key, billing_mode, is_active "
                        "FROM provider_credential ORDER BY id"
                    )
                )
            )
            .mappings()
            .all()
        )
        assert [
            (r["id"], r["provider"], r["name"], r["api_key"], r["billing_mode"], bool(r["is_active"]))
            for r in provider_rows
        ] == [
            (
                src["id"],
                src["provider"],
                src["name"],
                src["api_key"],
                "subscription" if src["provider"] == "ark-agent-plan" else "metered",
                bool(src["is_active"]),
            )
            for src in baseline.provider_credentials
        ]

        if is_sqlite:
            seq_map = dict((await conn.execute(text("SELECT name, seq FROM sqlite_sequence"))).all())
            assert seq_map["agents"] >= 5
            assert seq_map["provider_credential"] >= 7
            assert seq_map["custom_provider"] >= 3

    async with engine.connect() as probe_conn:
        try:
            probe_conn_row = (
                (
                    await probe_conn.execute(
                        text(
                            "INSERT INTO agents (user_id, display_name, created_at, updated_at) "
                            "VALUES ('default', 'Post Upgrade Probe', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) "
                            "RETURNING id, source_kind, billing_mode, preset_id"
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert int(probe_conn_row["id"]) >= 6
            assert probe_conn_row["source_kind"] == "oauth"
            assert probe_conn_row["billing_mode"] == "subscription"
            assert probe_conn_row["preset_id"] is None

            inserted_cred_id = (
                await probe_conn.execute(
                    text(
                        "INSERT INTO provider_credential (provider, name, is_active, created_at, updated_at) "
                        "VALUES ('openai', 'Post Upgrade Probe', :active, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) "
                        "RETURNING id"
                    ),
                    {"active": False},
                )
            ).scalar_one()
            assert inserted_cred_id >= 8

            probe_cp_row = (
                (
                    await probe_conn.execute(
                        text(
                            "INSERT INTO custom_provider (display_name, discovery_format, base_url, api_key, "
                            "created_at, updated_at) VALUES ('Post Upgrade Custom Probe', 'anthropic', "
                            "'https://probe.example.invalid', 'probe-key', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) "
                            "RETURNING id, billing_mode"
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert int(probe_cp_row["id"]) >= 4
            assert probe_cp_row["billing_mode"] == "metered"
        finally:
            await probe_conn.rollback()

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        usage_repo = UsageRepository(session)
        rows = await usage_repo.fetch_summary_rows(filters=UsageFilters(project_name="golden-v040"))
        assert aggregate_usage(rows).to_dict()["cost"] == {"USD": 0.0767}
        assert {(r.segment_id, r.media_type, r.currency, r.cost_amount) for r in rows} == {
            (None, "text", "USD", 0.0087),
            (None, "text", "USD", 0.001),
            ("E1S1", "image", "CNY", 0.0),
            ("E2S1", "image", "USD", 0.067),
        }
        listed = await usage_repo.list_records(limit=10)
        assert listed["total"] == 4

    async with engine.connect() as conn:
        await conn.run_sync(assert_strict_orm_parity)

    # 序号在各入口单独检查。比较时保留消息顺序、正文和工具引用，跳过落库时间等元数据。
    return [
        {key: event.get(key) for key in ("type", "uuid", "content", "parent_tool_use_id", "tool_use_id")}
        for event in parsed_backfilled
    ]


async def _upgrade_and_read_transcript(
    engine: AsyncEngine,
    baseline: _PreUpgradeBaseline,
    expected_head: str,
    entry_point: str,
) -> _Transcript:
    await _assert_pre_upgrade_v040_state(engine)
    if entry_point == "alembic_upgrade":
        await engine.dispose()
        url = engine.url.render_as_string(hide_password=False)
        await asyncio.to_thread(_run_alembic_cli, url, "upgrade", "head")
        await asyncio.to_thread(_run_alembic_cli, url, "upgrade", "head")
    else:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        with bind_runtime_database(engine=engine, session_factory=sessions):
            await init_db()
            await init_db()

    return await _assert_post_upgrade_contracts(engine, baseline, expected_head)


@pytest.mark.released_archive
@pytest.mark.uses_db
@pytest.mark.sqlite_only
async def test_v040_golden_db_upgrades_to_current_head(tmp_path: Path) -> None:
    baseline = _read_sqlite_baseline()
    expected_head = ScriptDirectory.from_config(make_alembic_config()).get_current_head()
    assert expected_head is not None

    transcripts = {}
    for entry_point in ("alembic_upgrade", "init_db"):
        db_path = _copy_golden_db(tmp_path / f"{entry_point}.db")
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", poolclass=NullPool)
        try:
            transcripts[entry_point] = await _upgrade_and_read_transcript(engine, baseline, expected_head, entry_point)
        finally:
            await engine.dispose()
    assert transcripts["init_db"] == transcripts["alembic_upgrade"]


@pytest.mark.uses_db
async def test_v040_golden_postgres_baseline_upgrades_to_current_head() -> None:
    pg_url = _postgres_url_from_env()
    if not pg_url:
        pytest.skip("PostgreSQL DATABASE_URL / TEST_DATABASE_URL is not configured")

    sql_bytes = _V040_PG_SQL.read_bytes()
    assert hashlib.sha256(sql_bytes).hexdigest() == _V040_PG_SQL_SHA256
    baseline = _read_sqlite_baseline()
    expected_head = ScriptDirectory.from_config(make_alembic_config()).get_current_head()
    assert expected_head is not None

    admin_engine = create_async_engine(pg_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    transcripts = {}
    try:
        for entry_point in ("alembic_upgrade", "init_db"):
            db_name = f"v040_golden_{uuid.uuid4().hex[:12]}"
            target_url = make_url(pg_url).set(database=db_name)
            target_engine = create_async_engine(target_url, poolclass=NullPool)
            try:
                async with admin_engine.connect() as admin_conn:
                    await admin_conn.execute(text(f'CREATE DATABASE "{db_name}"'))

                async with target_engine.begin() as conn:
                    raw_conn = await conn.get_raw_connection()
                    await raw_conn.driver_connection.execute(sql_bytes.decode("utf-8"))

                transcripts[entry_point] = await _upgrade_and_read_transcript(
                    target_engine, baseline, expected_head, entry_point
                )
            finally:
                await target_engine.dispose()
                async with admin_engine.connect() as admin_conn:
                    await admin_conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
    finally:
        await admin_engine.dispose()
    assert transcripts["init_db"] == transcripts["alembic_upgrade"]
