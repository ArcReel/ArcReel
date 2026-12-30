import json

import pytest

from server.agent_runtime.failure_observation import (
    build_startup_failure_observation,
    build_turn_failure_observation,
)


def test_startup_observation_uses_standard_exception_chain_without_serializing_attributes() -> None:
    root = LookupError("credential lookup failed")
    try:
        raise RuntimeError("provider failed") from root
    except RuntimeError as exc:
        exc.response = {"future_payload": object()}
        observation = build_startup_failure_observation(exc, project_name="demo", session_id=None, sdk_stderr="")

    raw_exception = observation["raw"]["exception"]
    assert raw_exception["type"] == "RuntimeError"
    assert "LookupError: credential lookup failed" in raw_exception["traceback"]
    assert "RuntimeError: provider failed" in raw_exception["traceback"]
    assert "response" not in raw_exception
    json.dumps(observation, allow_nan=False)


def test_turn_observation_preserves_unknown_fields_and_redacts_secrets() -> None:
    observation = build_turn_failure_observation(
        assistant_message=None,
        result_message={
            "type": "result",
            "subtype": "error_during_execution",
            "is_error": True,
            "token": "ghp_structured-secret",
            "token_count": 42,
            "secret_reason": "credential rejected by upstream",
            "cookie_policy": "same-site",
            "authorization_status": "denied",
            "stderr": "Authorization: Bearer embedded-secret",
        },
        project_name="demo",
        session_id="session-1",
    )

    result = observation["raw"]["result_message"]
    assert result["token"] == "••••"
    assert result["token_count"] == 42
    assert result["secret_reason"] == "credential rejected by upstream"
    assert result["cookie_policy"] == "same-site"
    assert result["authorization_status"] == "denied"
    assert result["stderr"] == "Authorization: ••••"


def test_startup_observation_redacts_text_credentials_without_truncation() -> None:
    secrets = ["openai-secret", "custom-secret", "correct horse battery staple"]
    long_detail = "observed-upstream-detail-" * 200
    observation = build_startup_failure_observation(
        RuntimeError("provider failed"),
        project_name="demo",
        session_id=None,
        sdk_stderr=(
            f'OPENAI_API_KEY={secrets[0]}\nMY_AUTH_TOKEN={secrets[1]}\n{{"PASSWORD":"{secrets[2]}"}}\n{long_detail}'
        ),
    )

    rendered = json.dumps(observation, ensure_ascii=False)
    assert all(secret not in rendered for secret in secrets)
    assert long_detail in observation["raw"]["sdk_stderr"]


@pytest.mark.parametrize(
    ("error", "result", "expected"),
    [
        ("401 Incorrect API key", {}, "authentication_failed"),
        ("api_error", {"result": "429 Too Many Requests"}, "rate_limit"),
        ("Connection timed out", {}, "timeout"),
        ("TypeError: fetch failed", {}, "network_error"),
        ("400 context_length_exceeded", {}, "context_length"),
        ("HTTP 422 Unprocessable Entity", {}, "invalid_request"),
        ("503 Service Unavailable", {}, "server_error"),
        ("timeout", {"api_error_status": 402}, "billing_error"),
        ("unknown", {"subtype": "error_max_turns", "result": "429"}, "error_max_turns"),
        ("unknown", {}, "turn_failed"),
    ],
)
async def test_pi_turn_telemetry_buckets_error_only(monkeypatch, error, result, expected):
    from collections import deque

    from lib.telemetry.client import telemetry
    from server.agent_runtime.session_event_loop import _record_turn
    from server.agent_runtime.session_models import ManagedSession

    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    managed = ManagedSession(session_id="s1", engine_kind="pi", handle=None)
    managed.turn_assistant_error = f"{error} private_prompt sk-private_key"
    await _record_turn(managed, "error", {"subtype": "error", "is_error": True, **result})
    await _record_turn(managed, "completed", {"result": "private_prompt"})
    failure, success = telemetry._queue
    assert failure["properties"]["failure_key"] == expected
    assert success["properties"]["failure_key"] is None
    assert "private_" not in str(telemetry._queue)


def test_turn_exception_classification_uses_transport_cause_only():
    from server.agent_runtime.failure_observation import telemetry_turn_failure_key

    exc = RuntimeError("private_prompt")
    exc.__cause__ = ConnectionError("private_key")
    assert telemetry_turn_failure_key(None, {}, exc) == "network_error"
    assert telemetry_turn_failure_key(None, {"result": "429 private_prompt"}, None) == "turn_failed"
