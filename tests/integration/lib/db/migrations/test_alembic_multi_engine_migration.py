"""Alembic 1.0.0-rc migration: legacy transcript backfill + agent_anthropic_credentials -> agent_connections."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command
from lib.agent.legacy_transcript_backfill import MIGRATION_STATUS_FAILED, MIGRATION_STATUS_OK

_GLOB = "*_multi_engine_agent_connections_and_safe_migration.py"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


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
            sub_reply = next(e for e in db_logs if e["uuid"] == "sub-a-1")
            assert sub_reply["parent_tool_use_id"] == "tu-db-sub"
            assert sub_reply["content"] == [{"type": "text", "text": "Lore consistent"}]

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
            sub_reply = next(e for e in local_logs if e["uuid"] == "sub-a-1")
            assert sub_reply["parent_tool_use_id"] == "tu-sub-1"
            assert sub_reply["content"] == [{"type": "text", "text": "Shot lighting is clean."}]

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

            summary = {"summary": "Recover interrupted storyboard review", "firstPrompt": "Compare opening shots"}
            conn.execute(
                sa.text(
                    "INSERT INTO agent_session_summaries "
                    "(project_key, session_id, mtime_ms, data, user_id, created_at, updated_at) "
                    "VALUES ('pk-demo', 'sess-corrupt', 1000, :data, 'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"data": json.dumps(summary)},
            )

        command.upgrade(cfg, revision)

        with engine.begin() as conn:
            tables = set(sa.inspect(conn).get_table_names())
            assert "agent_session_entries" in tables
            retained = conn.execute(
                sa.text("SELECT COUNT(*) FROM agent_session_entries WHERE session_id = 'sess-corrupt'")
            ).scalar_one()
            assert retained == 1
            retained_summary = conn.execute(
                sa.text("SELECT data FROM agent_session_summaries WHERE session_id = 'sess-corrupt'")
            ).scalar_one()
            assert json.loads(retained_summary) == summary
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


@dataclass
class LegacySession:
    db: sqlite3.Connection
    cfg: Config
    revision: str
    projects_dir: Path
    config_dir: Path

    @property
    def project_key(self) -> str:
        return re.sub(r"[^A-Za-z0-9]", "-", str((self.projects_dir / "demo").resolve()))

    def mirror(self, *messages: dict, subpath: str = "", key: str | None = None) -> None:
        for seq, msg in enumerate(messages):
            self.db.execute(
                "INSERT INTO agent_session_entries "
                "(project_key, session_id, subpath, seq, uuid, entry_type, payload, mtime_ms, "
                "user_id, created_at, updated_at) VALUES (?, 'sid', ?, ?, ?, ?, ?, 0, "
                "'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                (key or self.project_key, subpath, seq, msg["uuid"], msg["type"], json.dumps(msg)),
            )

    def local(self, *messages: dict, subagent: str | None = None, key: str | None = None) -> None:
        directory = self.config_dir / "projects" / (key or self.project_key)
        path = directory / "sid" / "subagents" / f"agent-{subagent}.jsonl" if subagent else directory / "sid.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(msg) for msg in messages) + "\n", encoding="utf-8")

    def summary(self, data: dict, key: str | None = None, sid: str = "sid") -> None:
        self.db.execute(
            "INSERT INTO agent_session_summaries (project_key, session_id, mtime_ms, data, user_id, created_at, updated_at) "
            "VALUES (?, ?, 1, ?, 'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (key or self.project_key, sid, json.dumps(data)),
        )

    def log(self, seq: int, event: dict) -> None:
        self.db.execute(
            "INSERT INTO agent_session_event_log (session_id, seq, entry_type, payload, client_key, "
            "user_id, created_at, updated_at) VALUES ('sid', ?, ?, ?, ?, 'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (seq, event["type"], json.dumps(event), f"key-{seq}"),
        )

    def upgrade(self) -> str:
        self.db.commit()
        command.upgrade(self.cfg, self.revision)
        return self.db.execute("SELECT migration_status FROM agent_sessions WHERE sdk_session_id='sid'").fetchone()[0]

    def events(self) -> list[dict]:
        return [
            json.loads(row[0])
            for row in self.db.execute(
                "SELECT payload FROM agent_session_event_log WHERE session_id='sid' ORDER BY seq"
            )
        ]

    def retained(self) -> list[dict]:
        return [
            json.loads(row[0])
            for row in self.db.execute(
                "SELECT payload FROM agent_session_entries WHERE session_id='sid' ORDER BY project_key, subpath, seq"
            )
        ]


@pytest.fixture
def legacy_session(
    alembic_at: Callable[[str], tuple[Config, Path]],
    migration_revisions: Callable[[str], tuple[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[LegacySession]:
    revision, parent = migration_revisions(_GLOB)
    cfg, db_path = alembic_at(parent)
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "agent-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_dir))
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(
            "INSERT INTO agent_sessions (id, sdk_session_id, project_name, title, status, user_id, created_at, updated_at) "
            "VALUES ('row', 'sid', 'demo', '', 'idle', 'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        yield LegacySession(db, cfg, revision, data_dir / "projects", config_dir)


def _message(uuid: str, content: Any, role: str = "user", **extra: Any) -> dict:
    return {"type": role, "uuid": uuid, "message": {"role": role, "content": content}, **extra}


@pytest.mark.parametrize("longer_source", ["local", "db"])
def test_upgrade_uses_complete_transcript(legacy_session: LegacySession, longer_source: str) -> None:
    first = _message("first", "First turn")
    second = _message("second", "Second turn", "assistant", parentUuid="first")
    legacy_session.mirror(*([first, second] if longer_source == "db" else [first]))
    legacy_session.local(*([first, second] if longer_source == "local" else [first]))
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [event["uuid"] for event in legacy_session.events()] == ["first", "second"]


@pytest.mark.parametrize("local_main", [True, False])
def test_upgrade_merges_subagent_sources(legacy_session: LegacySession, local_main: bool) -> None:
    main = _message(
        "result",
        [
            {"type": "tool_result", "tool_use_id": "call", "content": "Done"},
        ],
        toolUseResult={"agentId": "sub"},
    )
    child = _message("child", "Inspect storyboard", "assistant")
    if local_main:
        legacy_session.mirror(child, subpath="subagents/agent-sub")
        legacy_session.local(main)
    else:
        legacy_session.mirror(main)
        legacy_session.local(child, subagent="sub")
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    sub_reply = next(event for event in legacy_session.events() if event["uuid"] == "child")
    assert sub_reply["parent_tool_use_id"] == "call"
    assert sub_reply["content"] == [{"type": "text", "text": "Inspect storyboard"}]


def test_upgrade_retains_conflicting_transcripts(legacy_session: LegacySession) -> None:
    original = _message("same", "DB draft")
    legacy_session.mirror(original)
    legacy_session.local(_message("same", "Local draft"))
    assert legacy_session.upgrade() == MIGRATION_STATUS_FAILED
    assert legacy_session.retained() == [original]
    assert legacy_session.events() == []


@pytest.mark.parametrize("has_main", [True, False])
def test_upgrade_retains_unanchored_subagent(legacy_session: LegacySession, has_main: bool) -> None:
    raw = []
    if has_main:
        main = _message("call", [{"type": "tool_use", "id": "call", "name": "Agent"}], "assistant")
        legacy_session.mirror(main)
        raw.append(main)
    child = _message("child", "Partial findings", "assistant")
    legacy_session.mirror(child, subpath="subagents/agent-interrupted")
    assert legacy_session.upgrade() == MIGRATION_STATUS_FAILED
    assert legacy_session.retained() == [*raw, child]
    assert legacy_session.events() == []


def test_upgrade_inserts_transcript_before_passive_wakeups(legacy_session: LegacySession) -> None:
    legacy_session.mirror(_message("turn", "Opening scene"))
    wakeups = [
        {
            "type": "system",
            "subtype": "wakeup_terminal_result",
            "uuid": f"wake-{i}",
            "terminal_payload": {"summary": f"Task {i} complete"},
        }
        for i in range(2)
    ]
    for seq, wakeup in enumerate(wakeups):
        legacy_session.log(seq, wakeup)
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    turn, *rest = legacy_session.events()
    assert (turn["uuid"], turn["content"]) == ("turn", [{"type": "text", "text": "Opening scene"}])
    assert rest == wakeups
    assert legacy_session.db.execute(
        "SELECT seq, client_key FROM agent_session_event_log WHERE session_id='sid' ORDER BY seq"
    ).fetchall() == [(0, None), (1, "key-0"), (2, "key-1")]


@pytest.mark.parametrize("coverage", ["complete", "partial", "conflicting"])
def test_upgrade_verifies_existing_conversation(legacy_session: LegacySession, coverage: str) -> None:
    raw = [_message("first", "A"), _message("second", "B")]
    legacy_session.mirror(*raw)
    existing = [
        {"type": "user", "uuid": msg["uuid"], "content": [{"type": "text", "text": msg["message"]["content"]}]}
        for msg in raw
    ]
    if coverage == "partial":
        existing.pop()
    if coverage == "conflicting":
        existing[1]["content"] = [{"type": "text", "text": "Other"}]
    for seq, event in enumerate(existing):
        legacy_session.log(seq, event)
    status = legacy_session.upgrade()
    assert legacy_session.events() == existing
    if coverage == "complete":
        assert status == MIGRATION_STATUS_OK
        assert "agent_session_entries" not in {
            r[0] for r in legacy_session.db.execute("SELECT name FROM sqlite_master")
        }
    else:
        assert status == MIGRATION_STATUS_FAILED
        assert legacy_session.retained() == raw


@pytest.mark.parametrize("current_key_known", [True, False])
def test_upgrade_preserves_conflicting_mirror_content_even_when_current_key_is_known(
    legacy_session: LegacySession, current_key_known: bool
) -> None:
    current = legacy_session.project_key if current_key_known else "unknown-a"
    for key, draft, mtime in [(current, "Current", 1000), ("z-old", "Obsolete", 2000)]:
        legacy_session.mirror(_message("turn", draft), key=key)
        legacy_session.db.execute(
            "INSERT INTO agent_session_summaries (project_key, session_id, mtime_ms, data, user_id, created_at, updated_at) "
            "VALUES (?, 'sid', ?, ?, 'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (key, mtime, json.dumps({"summary": draft})),
        )
    assert legacy_session.upgrade() == MIGRATION_STATUS_FAILED
    assert len(legacy_session.retained()) == 2
    assert legacy_session.events() == []


def test_upgrade_reads_home_relative_config(legacy_session: LegacySession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "~/agent-config")
    legacy_session.local(_message("local", "Home draft"))
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [e["uuid"] for e in legacy_session.events()] == ["local"]


@pytest.mark.parametrize("overlap", [True, False])
def test_upgrade_joins_continuation_at_a_shared_message_or_parent(legacy_session: LegacySession, overlap: bool) -> None:
    first = _message("first", "First turn")
    mid = _message("mid", "Review", "assistant", parentUuid="first")
    last = _message("last", "Continue", parentUuid="mid")
    legacy_session.mirror(first, mid)
    legacy_session.local(*([mid, last] if overlap else [last]))
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [e["uuid"] for e in legacy_session.events()] == ["first", "mid", "last"]


def test_upgrade_retains_sources_with_diverging_active_branches(legacy_session: LegacySession) -> None:
    first = _message("first", "First turn")
    previous = _message("previous", "DB branch", "assistant", parentUuid="first")
    alternate = _message("alternate", "File branch", "assistant", parentUuid="first")
    legacy_session.mirror(first, previous)
    legacy_session.local(first, previous, alternate)
    assert legacy_session.upgrade() == MIGRATION_STATUS_FAILED
    assert legacy_session.retained() == [first, previous]


def test_upgrade_resolves_project_key_with_legacy_data_root_alias(
    legacy_session: LegacySession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ARCREEL_DATA_DIR")
    monkeypatch.setenv("AI_ANIME_PROJECTS", str(legacy_session.projects_dir.parent))
    turn = _message("turn", "My prompt")
    legacy_session.mirror(turn, key="old")
    legacy_session.mirror(turn)
    legacy_session.summary({"summary": "Earlier title"}, key="old")
    legacy_session.summary({"summary": "Current title"})
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [e["uuid"] for e in legacy_session.events()] == ["turn"]
    assert legacy_session.db.execute("SELECT title FROM agent_sessions").fetchone() == ("Current title",)


@pytest.mark.parametrize("has_anchor", [False, True])
def test_upgrade_accounts_for_nested_local_subagent(legacy_session: LegacySession, has_anchor: bool) -> None:
    main = _message("turn", "Please review the opening")
    if has_anchor:
        main = _message(
            "result",
            [{"type": "tool_result", "tool_use_id": "call", "content": "Done"}],
            toolUseResult={"agentId": "review"},
        )
    legacy_session.mirror(main)
    subpath = legacy_session.config_dir / "projects" / legacy_session.project_key / "sid/subagents/workflows/run"
    subpath.mkdir(parents=True)
    (subpath / "agent-review.jsonl").write_text(
        json.dumps(_message("child", "Nested reply", "assistant")), encoding="utf-8"
    )
    status = legacy_session.upgrade()
    if has_anchor:
        assert status == MIGRATION_STATUS_OK
        reply = next(event for event in legacy_session.events() if event["uuid"] == "child")
        assert (reply["parent_tool_use_id"], reply["content"]) == ("call", [{"type": "text", "text": "Nested reply"}])
    else:
        assert status == MIGRATION_STATUS_FAILED
        assert legacy_session.retained() == [main]


@pytest.mark.parametrize("db_at_current_path", [True, False])
def test_upgrade_reconciles_single_mirror_and_relocated_jsonl(
    legacy_session: LegacySession, db_at_current_path: bool
) -> None:
    start = _message("start", "Draft")
    continuation = _message("reply", "Complete", "assistant", parentUuid="start")
    legacy_session.mirror(start, key=legacy_session.project_key if db_at_current_path else "former-mirror")
    legacy_session.local(start, continuation, key="former-jsonl")
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [event["uuid"] for event in legacy_session.events()] == ["start", "reply"]


def test_upgrade_retains_transcript_if_current_key_has_only_a_summary(legacy_session: LegacySession) -> None:
    source = _message("turn", "Recover this conversation")
    legacy_session.mirror(source, key="previous")
    legacy_session.db.execute(
        "INSERT INTO agent_session_summaries (project_key, session_id, mtime_ms, data, user_id, created_at, updated_at) "
        "VALUES (?, 'sid', 1, ?, 'default', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
        (legacy_session.project_key, json.dumps({"summary": "Current title"})),
    )
    assert legacy_session.upgrade() == MIGRATION_STATUS_FAILED
    assert legacy_session.retained() == [source]


@pytest.mark.parametrize("source_table", ["agent_session_entries", "agent_session_summaries"])
def test_upgrade_keeps_unchecked_orphan_rows(legacy_session: LegacySession, source_table: str) -> None:
    session = legacy_session
    if source_table == "agent_session_entries":
        session.mirror(_message("orphan-prompt", "Recover this prompt"), key="orphan-project")
        session.db.execute("UPDATE agent_session_entries SET session_id='orphan'")
    else:
        session.summary({"firstPrompt": "Recover this prompt"}, sid="orphan")
    session.mirror(_message("prompt", "Archive this"))
    session.summary({"firstPrompt": "Archive this"})
    assert session.upgrade() == MIGRATION_STATUS_OK
    assert [event["uuid"] for event in session.events()] == ["prompt"]
    assert session.db.execute(f"SELECT session_id FROM {source_table}").fetchall() == [("orphan",)]


def test_upgrade_walks_through_meta_message(legacy_session: LegacySession) -> None:
    legacy_session.mirror(
        _message("prompt", "Draft the opening"),
        _message("meta", "Internal context", parentUuid="prompt", isMeta=True),
        _message("reply", "Opening draft", "assistant", parentUuid="meta"),
    )
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [event["uuid"] for event in legacy_session.events()] == ["prompt", "reply"]


@pytest.mark.parametrize("result_order", [(0, 1), (1, 0)])
def test_upgrade_restores_parallel_tool_turn(legacy_session: LegacySession, result_order: tuple[int, int]) -> None:
    calls = []
    for i in range(2):
        call = _message(
            f"call-{i}",
            [{"type": "tool_use", "id": f"toolu_{i}", "name": "Read", "input": {}}],
            "assistant",
            parentUuid="prompt" if i == 0 else "call-0",
        )
        call["message"]["id"] = "msg_parallel"
        calls.append(call)
    results = [
        _message(
            f"result-{i}",
            [{"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": f"File {i}"}],
            parentUuid=f"call-{i}",
            sourceToolAssistantUUID=f"call-{i}",
        )
        for i in result_order
    ]
    legacy_session.mirror(
        _message("prompt", "Read both files"),
        *calls,
        *results,
        _message("reply", "Read both", "assistant", parentUuid=results[-1]["uuid"]),
    )
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [event["uuid"] for event in legacy_session.events()] == [
        "prompt",
        "call-0",
        "call-1",
        *(f"result-{i}-tr0" for i in result_order),
        "reply",
    ]


@pytest.mark.parametrize("old_local", [True, False], ids=["old-key-jsonl", "current-key-summary"])
def test_upgrade_recovers_old_mirror_continuation(legacy_session: LegacySession, old_local: bool) -> None:
    prompt = _message("prompt", "Draft the opening")
    reply = _message("reply", "Opening draft", "assistant", parentUuid="prompt")
    legacy_session.mirror(prompt, reply, key="previous")
    legacy_session.local(prompt)
    if old_local:
        legacy_session.local(prompt, key="previous")
    else:
        legacy_session.summary({"firstPrompt": "Draft the opening", "summary": "Opening draft"})
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [event["uuid"] for event in legacy_session.events()] == ["prompt", "reply"]


@pytest.mark.parametrize("first_prompt", ["Draft the opening", " "])
def test_upgrade_checks_summary_before_accepting_empty_session(
    legacy_session: LegacySession, first_prompt: str
) -> None:
    summary = {"firstPrompt": first_prompt, "summary": "Opening"}
    legacy_session.summary(summary)
    status = legacy_session.upgrade()
    if first_prompt.strip():
        assert status == MIGRATION_STATUS_FAILED
        assert (
            json.loads(legacy_session.db.execute("SELECT data FROM agent_session_summaries").fetchone()[0]) == summary
        )
    else:
        assert status == MIGRATION_STATUS_OK
    assert legacy_session.events() == []


@pytest.mark.parametrize("complete_first", [True, False])
def test_upgrade_merges_fragments_independently_of_config_order(
    legacy_session: LegacySession, complete_first: bool
) -> None:
    a = _message("a", "Draft")
    b = _message("b", "Drafted", "assistant", parentUuid="a")
    c = _message("c", "Continue", parentUuid="b")
    fragments = [[a, b, c], [a], [c]] if complete_first else [[a], [c], [a, b, c]]
    data = legacy_session.projects_dir.parent
    for root, rows in zip(
        [legacy_session.config_dir, data / "runtime" / "claude-config", data / ".claude-config"],
        fragments,
        strict=True,
    ):
        legacy_session.config_dir = root
        legacy_session.local(*rows)
    assert legacy_session.upgrade() == MIGRATION_STATUS_OK
    assert [event["uuid"] for event in legacy_session.events()] == ["a", "b", "c"]


@pytest.mark.parametrize("additional_source", ["mirror", "local"])
def test_upgrade_retains_all_sources_for_unarchived_visible_branch(
    legacy_session: LegacySession, additional_source: str
) -> None:
    prompt = _message("prompt", "Draft")
    reply = _message("reply", "Active reply", "assistant", parentUuid="prompt")
    other = _message("other", "Alternate reply", "assistant", parentUuid="prompt")
    legacy_session.mirror(prompt, reply)
    legacy_session.local(prompt, reply)
    legacy_session.summary({"firstPrompt": "Draft"})
    if additional_source == "mirror":
        legacy_session.mirror(prompt, other, reply, key="old")
    else:
        legacy_session.local(prompt, other, reply, key="old")
    assert legacy_session.upgrade() == MIGRATION_STATUS_FAILED
    assert len(legacy_session.retained()) == (5 if additional_source == "mirror" else 2)
    assert legacy_session.db.execute("SELECT COUNT(*) FROM agent_session_summaries").fetchone() == (1,)
    assert legacy_session.events() == []
