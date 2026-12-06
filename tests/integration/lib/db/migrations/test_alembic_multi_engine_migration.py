"""Alembic 1.0.0-rc migration: legacy transcript backfill + agent_anthropic_credentials -> agent_connections."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command
from lib.agent.legacy_transcript_backfill import MIGRATION_STATUS_FAILED, MIGRATION_STATUS_OK

_GLOB = "*_multi_engine_agent_connections_and_safe_migration.py"


def test_upgrade_migrates_credentials_and_backfills_wiped_db_and_local_sessions(
    alembic_at: Callable[[str], tuple[Config, Path]],
    migration_revisions: Callable[[str], tuple[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision, parent = migration_revisions(_GLOB)
    cfg, db_path = alembic_at(parent)

    data_root = tmp_path / "data_root"
    project_dir = data_root / "projects" / "demo_proj"
    project_dir.mkdir(parents=True)
    claude_cfg = tmp_path / "claude_cfg"
    local_proj_dir = claude_cfg / "projects" / "legacy-local-key"
    local_proj_dir.mkdir(parents=True)

    local_sid = "sess-local-only"
    local_main_jsonl = [
        {
            "type": "user",
            "uuid": "u-local-1",
            "timestamp": "2026-10-01T10:00:00Z",
            "message": {"role": "user", "content": "Inspect the opening shot"},
        },
        {
            "type": "assistant",
            "uuid": "a-local-1",
            "parentUuid": "u-local-1",
            "timestamp": "2026-10-01T10:00:02Z",
            "message": {
                "id": "msg-local-1",
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "tu-sub-1", "name": "Agent", "input": {"description": "Review shot"}},
                ],
            },
        },
        {
            "type": "user",
            "uuid": "u-local-2",
            "parentUuid": "a-local-1",
            "timestamp": "2026-10-01T10:00:05Z",
            "toolUseResult": {"agentId": "sub1"},
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "tu-sub-1", "content": "Looks sharp"}],
            },
        },
    ]
    (local_proj_dir / f"{local_sid}.jsonl").write_text(
        "\n".join(json.dumps(item) for item in local_main_jsonl) + "\n",
        encoding="utf-8",
    )
    sub_dir = local_proj_dir / local_sid / "subagents"
    sub_dir.mkdir(parents=True)
    (sub_dir / "agent-sub1.jsonl").write_text(
        json.dumps(
            {
                "type": "assistant",
                "uuid": "sub-a-1",
                "timestamp": "2026-10-01T10:00:03Z",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "Shot lighting is clean."}]},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_cfg))

    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO agent_anthropic_credentials "
                    "(id, user_id, preset_id, display_name, base_url, api_key, model, haiku_model, "
                    "sonnet_model, opus_model, subagent_model, is_active, multiplier, tier_bindings, "
                    "created_at, updated_at) VALUES "
                    "(7, 'default', 'deepseek', 'DeepSeek Primary', 'https://api.deepseek.com/anthropic', "
                    "'sk-live-7', 'deepseek-v4-pro', 'deepseek-v4-flash', 'deepseek-v4-pro', "
                    "'deepseek-v4-pro', 'deepseek-v4-flash', 1, 0.85, "
                    """'{"model": "deepseek/deepseek-v4-pro"}', """
                    "'2026-10-15 00:00:00', '2026-10-15 00:00:00')"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO system_setting (key, value, updated_at) "
                    "VALUES ('agent_default_credential_id', '7', '2026-10-15 00:00:00')"
                )
            )

            db_sid = "sess-db-wiped"
            conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions "
                    "(id, sdk_session_id, project_name, title, status, superseded_by, "
                    "fork_parent_session_id, fork_anchor_uuid, credential_id, model, reasoning_effort, "
                    "user_id, created_at, updated_at) VALUES "
                    "('row-db-1', :sid, 'demo_proj', '', 'completed', NULL, 'parent-0', 'anchor-0', "
                    "7, 'deepseek-v4-pro', 'high', 'default', '2026-10-15 00:00:00', '2026-10-15 00:00:00')"
                ),
                {"sid": db_sid},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions "
                    "(id, sdk_session_id, project_name, title, status, credential_id, user_id, created_at, updated_at) "
                    "VALUES ('row-local-1', :sid, 'demo_proj', '', 'idle', 999, 'default', "
                    "'2026-10-15 00:00:00', '2026-10-15 00:00:00')"
                ),
                {"sid": local_sid},
            )

            db_entries = [
                (
                    "",
                    0,
                    "u-1",
                    "user",
                    {
                        "type": "user",
                        "uuid": "u-1",
                        "timestamp": "2026-10-15T12:00:00Z",
                        "message": {"role": "user", "content": "Draft episode 1 script"},
                    },
                ),
                (
                    "",
                    1,
                    "a-1",
                    "assistant",
                    {
                        "type": "assistant",
                        "uuid": "a-1",
                        "parentUuid": "u-1",
                        "timestamp": "2026-10-15T12:00:02Z",
                        "message": {
                            "id": "m-1",
                            "role": "assistant",
                            "content": [
                                {"type": "text", "text": "Delegating research."},
                                {
                                    "type": "tool_use",
                                    "id": "tu-db-sub",
                                    "name": "Agent",
                                    "input": {"description": "Check lore"},
                                },
                            ],
                        },
                    },
                ),
                (
                    "",
                    2,
                    "u-2",
                    "user",
                    {
                        "type": "user",
                        "uuid": "u-2",
                        "parentUuid": "a-1",
                        "timestamp": "2026-10-15T12:00:05Z",
                        "toolUseResult": {"agentId": "dbsub1"},
                        "message": {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": "tu-db-sub", "content": "Lore verified"}
                            ],
                        },
                    },
                ),
                (
                    "subagents/agent-dbsub1",
                    0,
                    "sub-u-1",
                    "user",
                    {
                        "type": "user",
                        "uuid": "sub-u-1",
                        "timestamp": "2026-10-15T12:00:03Z",
                        "message": {"role": "user", "content": "Check lore"},
                    },
                ),
                (
                    "subagents/agent-dbsub1",
                    1,
                    "sub-a-1",
                    "assistant",
                    {
                        "type": "assistant",
                        "uuid": "sub-a-1",
                        "parentUuid": "sub-u-1",
                        "timestamp": "2026-10-15T12:00:04Z",
                        "message": {"role": "assistant", "content": [{"type": "text", "text": "Lore consistent"}]},
                    },
                ),
            ]
            for subpath, seq, entry_uuid, entry_type, payload in db_entries:
                conn.execute(
                    sa.text(
                        "INSERT INTO agent_session_entries "
                        "(project_key, session_id, subpath, seq, uuid, entry_type, payload, mtime_ms, "
                        "user_id, created_at, updated_at) VALUES "
                        "('pk-demo', :sid, :subpath, :seq, :uuid, :etype, :payload, 1000, "
                        "'default', '2026-10-15 00:00:00', '2026-10-15 00:00:00')"
                    ),
                    {
                        "sid": db_sid,
                        "subpath": subpath,
                        "seq": seq,
                        "uuid": entry_uuid,
                        "etype": entry_type,
                        "payload": json.dumps(payload),
                    },
                )
            conn.execute(
                sa.text(
                    "INSERT INTO agent_session_summaries "
                    "(project_key, session_id, mtime_ms, data, user_id, created_at, updated_at) VALUES "
                    "('pk-demo', :sid, 1000, :data, 'default', '2026-10-15 00:00:00', '2026-10-15 00:00:00')"
                ),
                {"sid": db_sid, "data": json.dumps({"summary": "Episode 1 Script Drafting"})},
            )

            conn.execute(
                sa.text(
                    "INSERT INTO api_calls "
                    "(project_name, call_type, model, status, started_at, cost_amount, currency, provider, "
                    "session_id, user_id, created_at, updated_at) VALUES "
                    "('demo_proj', 'text', 'deepseek-v4-pro', 'success', '2026-10-15 12:00:00', 0.12, 'USD', "
                    "'agent-7', :sid, 'default', '2026-10-15 12:00:00', '2026-10-15 12:00:00')"
                ),
                {"sid": db_sid},
            )

        command.upgrade(cfg, revision)

        with engine.begin() as conn:
            tables = set(sa.inspect(conn).get_table_names())
            assert "agent_connections" in tables
            assert "agent_anthropic_credentials" not in tables
            assert "agent_session_entries" not in tables
            assert "agent_session_summaries" not in tables

            conn_row = conn.execute(
                sa.text(
                    "SELECT id, engine_kind, auth_mode, protocol, billing_mode, display_name, "
                    "base_url, api_key, model, haiku_model, subagent_model, is_active, multiplier, tier_bindings "
                    "FROM agent_connections WHERE id = 7"
                )
            ).one()
            assert conn_row.id == 7
            assert conn_row.engine_kind == "claude_code"
            assert conn_row.auth_mode == "api_key"
            assert conn_row.protocol == "anthropic"
            assert conn_row.billing_mode == "metered"
            assert conn_row.display_name == "DeepSeek Primary"
            assert conn_row.api_key == "sk-live-7"
            assert conn_row.haiku_model == "deepseek-v4-flash"
            assert conn_row.subagent_model == "deepseek-v4-flash"
            assert bool(conn_row.is_active) is True
            assert conn_row.multiplier == pytest.approx(0.85)
            assert json.loads(conn_row.tier_bindings) == {"model": "deepseek/deepseek-v4-pro"}

            default_conn = conn.execute(
                sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_connection_id'")
            ).scalar_one()
            assert default_conn == "7"
            old_default_count = conn.execute(
                sa.text("SELECT COUNT(*) FROM system_setting WHERE key = 'agent_default_credential_id'")
            ).scalar_one()
            assert old_default_count == 0

            db_meta = conn.execute(
                sa.text(
                    "SELECT title, engine_kind, connection_id, archived_readonly, migration_status, "
                    "fork_parent_session_id, fork_anchor_uuid FROM agent_sessions WHERE sdk_session_id = :sid"
                ),
                {"sid": db_sid},
            ).one()
            assert db_meta.title == "Episode 1 Script Drafting"
            assert db_meta.engine_kind == "legacy_sdk"
            assert db_meta.connection_id == 7
            assert bool(db_meta.archived_readonly) is True
            assert db_meta.migration_status == MIGRATION_STATUS_OK
            assert db_meta.fork_parent_session_id == "parent-0"
            assert db_meta.fork_anchor_uuid == "anchor-0"

            db_logs = [
                json.loads(r[0])
                for r in conn.execute(
                    sa.text("SELECT payload FROM agent_session_event_log WHERE session_id = :sid ORDER BY seq"),
                    {"sid": db_sid},
                ).fetchall()
            ]
            assert len(db_logs) == 5
            assert any(e.get("parent_tool_use_id") == "tu-db-sub" for e in db_logs)

            local_meta = conn.execute(
                sa.text(
                    "SELECT title, connection_id, archived_readonly, migration_status "
                    "FROM agent_sessions WHERE sdk_session_id = :sid"
                ),
                {"sid": local_sid},
            ).one()
            assert local_meta.title == "Inspect the opening shot"
            assert local_meta.connection_id == 999
            assert bool(local_meta.archived_readonly) is True
            assert local_meta.migration_status == MIGRATION_STATUS_OK

            local_logs = [
                json.loads(r[0])
                for r in conn.execute(
                    sa.text("SELECT payload FROM agent_session_event_log WHERE session_id = :sid ORDER BY seq"),
                    {"sid": local_sid},
                ).fetchall()
            ]
            assert len(local_logs) == 4
            assert any(e.get("parent_tool_use_id") == "tu-sub-1" for e in local_logs)

            call_row = conn.execute(
                sa.text("SELECT provider, billing_mode, api_equivalent_cost FROM api_calls WHERE session_id = :sid"),
                {"sid": db_sid},
            ).one()
            assert call_row.provider == "agent-7"
            assert call_row.billing_mode == "metered"
            assert call_row.api_equivalent_cost is None
    finally:
        engine.dispose()


def test_upgrade_retains_source_records_when_any_session_backfill_fails(
    alembic_at: Callable[[str], tuple[Config, Path]],
    migration_revisions: Callable[[str], tuple[str, str]],
) -> None:
    revision, parent = migration_revisions(_GLOB)
    cfg, db_path = alembic_at(parent)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions "
                    "(id, sdk_session_id, project_name, title, status, user_id, created_at, updated_at) "
                    "VALUES ('row-bad', 'sess-corrupt', 'demo_proj', '', 'idle', 'default', "
                    "'2026-10-15 00:00:00', '2026-10-15 00:00:00')"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO agent_session_entries "
                    "(project_key, session_id, subpath, seq, uuid, entry_type, payload, mtime_ms, "
                    "user_id, created_at, updated_at) VALUES "
                    "('pk-demo', 'sess-corrupt', '', 0, 'u-bad', 'user', '{not-valid-json', 1000, "
                    "'default', '2026-10-15 00:00:00', '2026-10-15 00:00:00')"
                )
            )

        command.upgrade(cfg, revision)

        with engine.begin() as conn:
            tables = set(sa.inspect(conn).get_table_names())
            assert "agent_session_entries" in tables
            retained = conn.execute(
                sa.text("SELECT COUNT(*) FROM agent_session_entries WHERE session_id = 'sess-corrupt'")
            ).scalar_one()
            assert retained == 1
            status = conn.execute(
                sa.text("SELECT migration_status FROM agent_sessions WHERE sdk_session_id = 'sess-corrupt'")
            ).scalar_one()
            assert status == MIGRATION_STATUS_FAILED
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("keep_credential", "session_credential_id", "provider", "default_value", "expected_next"),
    [
        (True, 4, "agent-5", "2", 6),
        (True, 2, "agent-98x", "99x", 4),
        (True, 8, "other-10", "", 9),
        (False, None, "agent-5", "12", 13),
    ],
    ids=["billing", "deleted-credential", "session", "default-without-live-credentials"],
)
def test_upgrade_reserves_historical_connection_ids(
    alembic_at: Callable[[str], tuple[Config, Path]],
    migration_revisions: Callable[[str], tuple[str, str]],
    keep_credential: bool,
    session_credential_id: int | None,
    provider: str,
    default_value: str,
    expected_next: int,
) -> None:
    revision, parent = migration_revisions(_GLOB)
    cfg, db_path = alembic_at(parent)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO agent_anthropic_credentials "
                    "(id, user_id, preset_id, display_name, base_url, api_key, is_active, created_at, updated_at) "
                    "VALUES (:id, 'default', 'custom', 'old', '', '', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                [{"id": 1}, {"id": 3}],
            )
            conn.execute(sa.text("DELETE FROM agent_anthropic_credentials WHERE id = 3"))
            if not keep_credential:
                conn.execute(sa.text("DELETE FROM agent_anthropic_credentials"))
            conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions "
                    "(id, sdk_session_id, project_name, title, status, credential_id, user_id, created_at, updated_at) "
                    "VALUES ('row', 'sdk-test', 'demo', '', 'idle', :ref, 'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"ref": session_credential_id},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO api_calls "
                    "(project_name, call_type, model, status, started_at, provider, user_id, created_at, updated_at) "
                    "VALUES ('demo', 'text', 'model', 'success', CURRENT_TIMESTAMP, :provider, "
                    "'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"provider": provider},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO system_setting (key, value, updated_at) "
                    "VALUES ('agent_default_credential_id', :value, CURRENT_TIMESTAMP)"
                ),
                {"value": default_value},
            )

        command.upgrade(cfg, revision)

        with engine.begin() as conn:
            new_id = conn.execute(
                sa.text(
                    "INSERT INTO agent_connections (display_name, created_at, updated_at) "
                    "VALUES ('new', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id"
                )
            ).scalar_one()
            assert new_id == expected_next
    finally:
        engine.dispose()


def test_downgrade_restores_api_key_credentials_and_default(
    alembic_at: Callable[[str], tuple[Config, Path]],
    migration_revisions: Callable[[str], tuple[str, str]],
) -> None:
    revision, parent = migration_revisions(_GLOB)
    cfg, db_path = alembic_at(parent)
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO agent_anthropic_credentials "
                    "(id, user_id, preset_id, display_name, base_url, api_key, model, haiku_model, sonnet_model, "
                    "opus_model, subagent_model, is_active, multiplier, tier_bindings, created_at, updated_at) "
                    "VALUES (7, 'default', 'custom', 'primary', 'https://example.test', 'test-key', 'primary-model', "
                    "'fast', 'standard', 'large', 'sub', 1, 0.85, :tiers, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"tiers": json.dumps({"model": "catalog/model"})},
            )
            original = conn.execute(sa.text("SELECT * FROM agent_anthropic_credentials")).mappings().one()
            conn.execute(
                sa.text(
                    "INSERT INTO system_setting (key, value, updated_at) "
                    "VALUES ('agent_default_credential_id', '7', CURRENT_TIMESTAMP)"
                )
            )
        command.upgrade(cfg, revision)
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO agent_connections (id, display_name, auth_mode, protocol, created_at, updated_at) "
                    "VALUES (:id, 'extra', :auth, :protocol, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                [
                    {"id": 8, "auth": "api_key", "protocol": None},
                    {"id": 9, "auth": "api_key", "protocol": "openai"},
                    {"id": 10, "auth": "subscription", "protocol": None},
                    {"id": 11, "auth": "subscription", "protocol": None},
                ],
            )
            conn.execute(sa.text("DELETE FROM agent_connections WHERE id = 11"))

        command.downgrade(cfg, parent)

        with engine.begin() as conn:
            restored = conn.execute(sa.text("SELECT * FROM agent_anthropic_credentials ORDER BY id")).mappings().all()
            assert [row["id"] for row in restored] == [7, 8]
            assert restored[0] == original
            assert (restored[1]["base_url"], restored[1]["api_key"]) == ("", "")
            settings = conn.execute(
                sa.text(
                    "SELECT key, value FROM system_setting "
                    "WHERE key IN ('agent_default_connection_id', 'agent_default_credential_id')"
                )
            ).all()
            assert settings == [("agent_default_credential_id", "7")]
            next_id = conn.execute(
                sa.text(
                    "INSERT INTO agent_anthropic_credentials "
                    "(user_id, preset_id, display_name, base_url, api_key, is_active, created_at, updated_at) "
                    "VALUES ('default', 'custom', 'next', '', '', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id"
                )
            ).scalar_one()
            assert next_id == 12
    finally:
        engine.dispose()
