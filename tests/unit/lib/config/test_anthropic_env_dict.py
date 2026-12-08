"""build_anthropic_env behavior tests for unified upstream API bindings."""

import os

import pytest

from lib.agent.pricing import UpstreamApiBinding, build_anthropic_env


def _binding(**overrides: object) -> UpstreamApiBinding:
    fields: dict[str, object] = {
        "provider_id": "deepseek",
        "credential_type": "builtin",
        "credential_id": 7,
        "wire_protocol": "anthropic",
        "base_url": "https://api.deepseek.com/anthropic",
        "api_key": "sk-test",
        "billing_mode": "metered",
        "state_namespace": "cred-b-7",
    }
    fields.update(overrides)
    return UpstreamApiBinding(**fields)


def test_third_party_route_aligns_sub_slots_to_main_model() -> None:
    env = build_anthropic_env(_binding(), "deepseek-v4-pro")
    assert env == {
        "ANTHROPIC_API_KEY": "sk-test",
        "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
        "ANTHROPIC_MODEL": "deepseek-v4-pro",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-v4-pro",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-v4-pro",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-v4-pro",
        "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-v4-pro",
    }


def test_official_anthropic_leaves_sub_slots_unset() -> None:
    env = build_anthropic_env(
        _binding(
            provider_id="anthropic",
            credential_type="builtin",
            base_url="https://api.anthropic.com",
        ),
        "claude-opus-4-7",
    )
    assert env == {
        "ANTHROPIC_API_KEY": "sk-test",
        "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
        "ANTHROPIC_MODEL": "claude-opus-4-7",
    }


def test_official_anthropic_with_custom_proxy_aligns_sub_slots() -> None:
    env = build_anthropic_env(
        _binding(
            provider_id="anthropic",
            credential_type="builtin",
            base_url="https://proxy.example.com",
        ),
        "claude-sonnet-4-6",
    )
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "claude-sonnet-4-6"
    assert env["CLAUDE_CODE_SUBAGENT_MODEL"] == "claude-sonnet-4-6"


def test_function_does_not_touch_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    build_anthropic_env(_binding(), "m")
    assert "ANTHROPIC_API_KEY" not in os.environ
