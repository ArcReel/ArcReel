from collections import deque

import pytest

from lib.generation.usage_events import record_task
from lib.telemetry.client import telemetry


@pytest.fixture
def events(monkeypatch):
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    return telemetry._queue


@pytest.mark.parametrize(
    ("message", "code", "stage"),
    [
        ('[provider_rejected] {"status":987654321,"provider_reason":"private_prompt"}', "provider_rejected", "submit"),
        ("[private_token]", "unknown", "unknown"),
        (None, "unknown", "unknown"),
        ('[video_duration_invalid] {"duration":"private_prompt"}', "video_duration_invalid", "preflight"),
        ("[comfyui_execution_error]", "comfyui_execution_error", "execution"),
        ("[declarative_response_extract_failed]", "declarative_response_extract_failed", "parse"),
    ],
)
def test_terminal_events_without_exception(events, message, code, stage):
    record_task({"status": "failed", "error_message": message})
    record_task({"status": "succeeded", "error_message": message})
    failed, success = (e["properties"] for e in events)
    assert (failed["failure_code"], failed["failure_stage"], failed["http_status"]) == (code, stage, None)
    assert all(success.get(key) is None for key in ("failure_code", "failure_stage", "http_status"))
    assert "private_" not in str(events)


def test_render_without_source_is_unknown(events):
    record_task({"task_type": "render_jianying_draft", "status": "failed"})
    assert events[-1]["properties"]["source"] == "unknown"
