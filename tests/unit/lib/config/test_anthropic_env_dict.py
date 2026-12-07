"""build_anthropic_env 行为测试 — 按 API 密钥接入与系统设置回退值生成注入引擎子进程的环境变量，不写 environ。"""

from __future__ import annotations

import os

import pytest

from lib.agent.credential_tiers import build_anthropic_env
from lib.db.models.agent_connection import AgentConnection


def _conn(**overrides: object) -> AgentConnection:
    fields: dict[str, object] = {
        "id": 7,
        "display_name": "Anthropic",
        "auth_mode": "api_key",
        "protocol": "anthropic",
        "preset_id": "__custom__",
        "api_key": "sk-test",
        "base_url": "https://gateway.example.com",
        "model": None,
        "haiku_model": None,
        "sonnet_model": None,
        "opus_model": None,
        "subagent_model": None,
    }
    fields.update(overrides)
    return AgentConnection(**fields)


def test_connection_returns_key_base_url_and_tier_models() -> None:
    env = build_anthropic_env(
        _conn(
            preset_id="anthropic-official",
            base_url="https://api.anthropic.com",
            model="claude-opus-4-7",
            haiku_model="claude-haiku-4-5",
            sonnet_model="claude-sonnet-4-6",
            opus_model="claude-opus-4-7",
            subagent_model="claude-haiku-4-5",
        ),
        {},
    )
    assert env == {
        "ANTHROPIC_API_KEY": "sk-test",
        "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
        "ANTHROPIC_MODEL": "claude-opus-4-7",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "claude-haiku-4-5",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-4-6",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-4-7",
        "CLAUDE_CODE_SUBAGENT_MODEL": "claude-haiku-4-5",
    }


def test_non_official_preset_fills_blank_tiers_with_main_model() -> None:
    env = build_anthropic_env(_conn(model="deepseek-v4", sonnet_model="deepseek-v4-pro"), {})
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "deepseek-v4"
    assert env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "deepseek-v4-pro"
    assert env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == "deepseek-v4"
    assert env["CLAUDE_CODE_SUBAGENT_MODEL"] == "deepseek-v4"


def test_official_preset_leaves_blank_tiers_empty() -> None:
    env = build_anthropic_env(
        _conn(preset_id="anthropic-official", model="claude-opus-4-7", sonnet_model="claude-sonnet-4-6"), {}
    )
    assert "ANTHROPIC_DEFAULT_HAIKU_MODEL" not in env
    assert env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "claude-sonnet-4-6"
    assert "ANTHROPIC_DEFAULT_OPUS_MODEL" not in env
    assert "CLAUDE_CODE_SUBAGENT_MODEL" not in env


def test_function_does_not_touch_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    build_anthropic_env(_conn(model="m"), {})
    assert "ANTHROPIC_API_KEY" not in os.environ
