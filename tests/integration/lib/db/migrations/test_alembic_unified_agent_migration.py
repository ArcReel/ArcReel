"""High-value Seam 3: Dual-startpoint lossless Alembic upgrade (v0.40.0 f9c4e2a1b803 & recent 1.0 main e5f3b9a8c412)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command

_TS = "2026-12-01 00:00:00"


def _seed_v040_fixture(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO provider_credential (id, provider, name, api_key, base_url, is_active, created_at, updated_at) "
                "VALUES (10, 'deepseek', 'Existing DS', 'sk-ds-dup', NULL, 1, :ts, :ts)"
            ),
            {"ts": _TS},
        )
        conn.execute(
            sa.text(
                "INSERT INTO agent_anthropic_credentials "
                "(id, user_id, preset_id, display_name, base_url, api_key, model, is_active, multiplier, created_at, updated_at) VALUES "
                "(1, 'default', 'arcreel', 'ArcReel API', 'https://api.arc-reel.com', 'sk-arcreel', 'claude-sonnet-4-6', 1, 0.5, :ts, :ts), "
                "(2, 'default', 'deepseek', 'DeepSeek Agent', 'https://api.deepseek.com/anthropic', 'sk-ds-dup', 'deepseek-v4-pro', 0, 1.0, :ts, :ts), "
                "(3, 'default', 'anthropic-official', 'Anthropic Official', 'https://api.anthropic.com', 'sk-ant-1', 'claude-opus-4-7', 0, 1.0, :ts, :ts), "
                "(4, 'default', 'ark-agent-plan', 'Ark Agent Plan', 'https://ark.cn-beijing.volces.com/api/plan', 'sk-ark-plan', 'doubao-seed-evolving', 0, 1.0, :ts, :ts), "
                "(5, 'other-user', 'deepseek', 'Other User DS', 'https://api.deepseek.com/anthropic', 'sk-other-secret', 'deepseek-v4-pro', 0, 1.0, :ts, :ts)"
            ),
            {"ts": _TS},
        )
        conn.execute(
            sa.text(
                "INSERT INTO agent_sessions (id, user_id, sdk_session_id, project_name, title, status, credential_id, model, created_at, updated_at) "
                "VALUES ('legacy-s1', 'default', 'sdk-legacy-1', 'demo', 'Legacy', 'idle', 1, 'claude-sonnet-4-6', :ts, :ts)"
            ),
            {"ts": _TS},
        )
        conn.execute(
            sa.text(
                "INSERT INTO api_calls (user_id, project_name, call_type, model, status, started_at, provider, purpose, session_id, created_at, updated_at) VALUES "
                "('default', 'demo', 'text', 'claude-sonnet-4-6', 'success', :ts, 'agent-1', 'assistant_session', 'legacy-s1', :ts, :ts), "
                "('default', 'demo', 'text', 'claude-sonnet-4-6', 'success', :ts, 'anthropic', 'assistant_session', 'legacy-s1', :ts, :ts)"
            ),
            {"ts": _TS},
        )
        conn.execute(
            sa.text(
                "INSERT INTO system_setting (key, value, updated_at) VALUES "
                "('agent_default_credential_id', '1', :ts), "
                "('anthropic_api_key', 'sk-old-legacy', :ts)"
            ),
            {"ts": _TS},
        )


def test_upgrade_from_v040_f9c4e2a1b803_to_head(
    alembic_at: Callable[[str], tuple[Config, Path]], caplog: pytest.LogCaptureFixture
) -> None:
    cfg, db_path = alembic_at("f9c4e2a1b803")
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        _seed_v040_fixture(engine)
        with caplog.at_level(logging.WARNING):
            command.upgrade(cfg, "head")

        assert any("other-user" in rec.getMessage() for rec in caplog.records)

        with engine.begin() as conn:
            all_keys = {r[0] for r in conn.execute(sa.text("SELECT api_key FROM provider_credential")).fetchall()} | {
                r[0] for r in conn.execute(sa.text("SELECT api_key FROM custom_provider")).fetchall()
            }
            assert "sk-other-secret" not in all_keys

            arcreel_cp = (
                conn.execute(
                    sa.text(
                        "SELECT id, display_name, base_url, api_key FROM custom_provider WHERE display_name = 'ArcReel API'"
                    )
                )
                .mappings()
                .one()
            )
            assert arcreel_cp["api_key"] == "sk-arcreel"
            cp_models = (
                conn.execute(
                    sa.text("SELECT model_id, endpoint FROM custom_provider_model WHERE provider_id = :pid"),
                    {"pid": arcreel_cp["id"]},
                )
                .mappings()
                .all()
            )
            assert [(m["model_id"], m["endpoint"]) for m in cp_models] == [("claude-sonnet-4-6", "anthropic-messages")]
            mult = conn.execute(
                sa.text("SELECT value FROM provider_config WHERE provider = :p AND key = 'price_multiplier'"),
                {"p": f"custom-{arcreel_cp['id']}"},
            ).scalar_one()
            assert float(mult) == pytest.approx(0.5)

            ds_rows = conn.execute(
                sa.text("SELECT id, is_active FROM provider_credential WHERE provider = 'deepseek'")
            ).fetchall()
            assert ds_rows == [(10, 1)]
            ant_cred = (
                conn.execute(
                    sa.text("SELECT api_key, billing_mode FROM provider_credential WHERE provider = 'anthropic'")
                )
                .mappings()
                .one()
            )
            assert ant_cred["api_key"] == "sk-ant-1"
            ark_cred = (
                conn.execute(
                    sa.text("SELECT api_key, billing_mode FROM provider_credential WHERE provider = 'ark-agent-plan'")
                )
                .mappings()
                .one()
            )
            assert ark_cred["api_key"] == "sk-ark-plan"
            assert ark_cred["billing_mode"] == "subscription"

            legacy_sess = (
                conn.execute(
                    sa.text("SELECT engine_kind, archived_readonly FROM agent_sessions WHERE id = 'legacy-s1'")
                )
                .mappings()
                .one()
            )
            assert legacy_sess["engine_kind"] == "legacy_sdk"
            assert bool(legacy_sess["archived_readonly"]) is True

            calls = (
                conn.execute(sa.text("SELECT provider, provider_display_name FROM api_calls ORDER BY id ASC"))
                .mappings()
                .all()
            )
            assert calls[0]["provider"] == "agent-1"
            assert calls[0]["provider_display_name"] == "ArcReel API"
            assert calls[1]["provider"] == "legacy-anthropic"

            settings = {
                str(row[0]): str(row[1])
                for row in conn.execute(sa.text("SELECT key, value FROM system_setting")).fetchall()
            }
            assert "anthropic_api_key" not in settings
            assert "agent_default_connection_id" not in settings
            assert settings["agent_default_source_kind"] == "provider"
            assert settings["agent_default_provider_id"] == f"custom-{arcreel_cp['id']}"

            new_id = conn.execute(
                sa.text(
                    "INSERT INTO agent_connections (user_id, engine_kind, auth_mode, billing_mode, display_name, is_active, created_at, updated_at) "
                    "VALUES ('default', 'claude_code', 'oauth', 'subscription', 'New OAuth', 1, :ts, :ts) RETURNING id"
                ),
                {"ts": _TS},
            ).scalar_one()
            assert int(new_id) > 5
    finally:
        engine.dispose()


def test_upgrade_from_recent_1_0_e5f3b9a8c412_to_head(
    alembic_at: Callable[[str], tuple[Config, Path]], caplog: pytest.LogCaptureFixture
) -> None:
    cfg, db_path = alembic_at("e5f3b9a8c412")
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO agent_connections "
                    "(id, user_id, engine_kind, auth_mode, protocol, billing_mode, engine_override, preset_id, "
                    " display_name, base_url, api_key, model, is_active, multiplier, tier_bindings, cli_path, cli_args, created_at, updated_at) VALUES "
                    "(11, 'default', 'claude_code', 'api_key', 'anthropic', 'metered', 0, 'arcreel', 'ArcReel API', 'https://api.arc-reel.com', 'sk-arc', 'claude-sonnet-4-6', 1, 1.0, NULL, NULL, NULL, :ts, :ts), "
                    "(12, 'default', 'codex', 'api_key', 'openai_responses', 'metered', 0, '__custom__', 'Custom Resp', 'https://resp.example/v1', 'sk-resp', 'gpt-5.4', 0, 1.5, '{\"model\": \"openai/gpt-5.4\"}', NULL, NULL, :ts, :ts), "
                    "(13, 'default', 'claude_code', 'subscription', NULL, 'subscription', 0, '__custom__', 'Claude OAuth', NULL, NULL, NULL, 0, 1.0, NULL, NULL, NULL, :ts, :ts), "
                    "(14, 'default', 'acp', 'subscription', NULL, 'subscription', 0, 'antigravity', 'Antigravity', NULL, NULL, NULL, 0, 1.0, NULL, NULL, NULL, :ts, :ts), "
                    "(15, 'default', 'acp', 'subscription', NULL, 'subscription', 0, 'acp-custom', 'My Local ACP', NULL, NULL, NULL, 0, 1.0, NULL, '/usr/local/bin/my-acp', '[\"--stdio\"]', :ts, :ts), "
                    "(16, 'team-b', 'claude_code', 'api_key', 'anthropic', 'metered', 0, 'anthropic-official', 'Team B Ant', 'https://api.anthropic.com', 'sk-team-b', 'claude-sonnet-4-6', 0, 1.0, NULL, NULL, NULL, :ts, :ts)"
                ),
                {"ts": _TS},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions "
                    "(id, user_id, sdk_session_id, project_name, title, status, engine_kind, connection_id, model, archived_readonly, created_at, updated_at) VALUES "
                    "('native-claude', 'default', 'sdk-c1', 'demo', 'Native Claude', 'idle', 'claude_code', 11, 'claude-sonnet-4-6', 0, :ts, :ts), "
                    "('native-codex', 'default', 'sdk-x1', 'demo', 'Native Codex', 'idle', 'codex', 12, 'gpt-5.4', 0, :ts, :ts), "
                    "('legacy-ro', 'default', 'sdk-l1', 'demo', 'Legacy RO', 'idle', 'legacy_sdk', 11, 'claude-sonnet-4-6', 1, :ts, :ts)"
                ),
                {"ts": _TS},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO api_calls (user_id, project_name, call_type, model, status, started_at, provider, purpose, session_id, created_at, updated_at) VALUES "
                    "('default', 'demo', 'text', 'gpt-5.4', 'success', :ts, 'agent-12', 'assistant_session', 'native-codex', :ts, :ts), "
                    "('default', 'demo', 'text', 'claude-sonnet-4-6', 'success', :ts, 'anthropic', 'assistant_session', 'legacy-ro', :ts, :ts)"
                ),
                {"ts": _TS},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO system_setting (key, value, updated_at) VALUES ('agent_default_connection_id', '12', :ts)"
                ),
                {"ts": _TS},
            )

        with caplog.at_level(logging.WARNING):
            command.upgrade(cfg, "head")

        assert any("team-b" in rec.getMessage() for rec in caplog.records)

        with engine.begin() as conn:
            remaining = (
                conn.execute(
                    sa.text("SELECT id, auth_mode, engine_kind, preset_id FROM agent_connections ORDER BY id ASC")
                )
                .mappings()
                .all()
            )
            assert [(r["id"], r["auth_mode"], r["engine_kind"]) for r in remaining] == [
                (13, "oauth", "claude_code"),
                (14, "oauth", "acp"),
                (15, "local_acp", "acp"),
            ]

            cols = {row[1] for row in conn.execute(sa.text("PRAGMA table_info(agent_connections)")).fetchall()}
            assert not ({"protocol", "api_key", "base_url", "tier_bindings", "haiku_model", "multiplier"} & cols)

            s_claude = (
                conn.execute(
                    sa.text(
                        "SELECT source_kind, provider_id, credential_type, wire_protocol, state_namespace, connection_id FROM agent_sessions WHERE id = 'native-claude'"
                    )
                )
                .mappings()
                .one()
            )
            assert s_claude["source_kind"] == "provider"
            assert s_claude["credential_type"] == "custom"
            assert s_claude["wire_protocol"] == "anthropic"
            assert s_claude["state_namespace"] == "11"
            assert s_claude["connection_id"] is None

            s_codex = (
                conn.execute(
                    sa.text(
                        "SELECT source_kind, provider_id, credential_type, wire_protocol, state_namespace, connection_id FROM agent_sessions WHERE id = 'native-codex'"
                    )
                )
                .mappings()
                .one()
            )
            assert s_codex["source_kind"] == "provider"
            assert s_codex["wire_protocol"] == "openai_responses"
            assert s_codex["state_namespace"] == "12"
            assert s_codex["connection_id"] is None

            s_legacy = (
                conn.execute(
                    sa.text("SELECT engine_kind, archived_readonly FROM agent_sessions WHERE id = 'legacy-ro'")
                )
                .mappings()
                .one()
            )
            assert s_legacy["engine_kind"] == "legacy_sdk"
            assert bool(s_legacy["archived_readonly"]) is True

            calls = (
                conn.execute(sa.text("SELECT provider, provider_display_name FROM api_calls ORDER BY id ASC"))
                .mappings()
                .all()
            )
            assert calls[0]["provider"] == "agent-12"
            assert calls[0]["provider_display_name"] == "Custom Resp"
            assert calls[1]["provider"] == "legacy-anthropic"

            new_id = conn.execute(
                sa.text(
                    "INSERT INTO agent_connections (user_id, engine_kind, auth_mode, billing_mode, display_name, is_active, created_at, updated_at) "
                    "VALUES ('default', 'codex', 'oauth', 'subscription', 'After Upgrade', 1, :ts, :ts) RETURNING id"
                ),
                {"ts": _TS},
            ).scalar_one()
            assert int(new_id) > 16
    finally:
        engine.dispose()
