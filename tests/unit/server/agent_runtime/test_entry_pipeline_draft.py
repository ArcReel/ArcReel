"""Unit tests for DraftAccumulator chunk buffering and lazy snapshot parsing."""

import json
from typing import Any

import pytest

import server.agent_runtime.entry_pipeline as entry_pipeline
from server.agent_runtime.entry_pipeline import DraftAccumulator


def _msg_start(message_id: str, parent_tool_use_id: str | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"event": {"type": "message_start", "message": {"id": message_id}}}
    if parent_tool_use_id is not None:
        msg["parent_tool_use_id"] = parent_tool_use_id
    return msg


def _block_start(index: int, content_block: dict[str, Any], parent_tool_use_id: str | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"event": {"type": "content_block_start", "index": index, "content_block": content_block}}
    if parent_tool_use_id is not None:
        msg["parent_tool_use_id"] = parent_tool_use_id
    return msg


def _text_delta(index: int, text: str) -> dict[str, Any]:
    return {"event": {"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": text}}}


def _thinking_delta(index: int, thinking: str) -> dict[str, Any]:
    return {
        "event": {
            "type": "content_block_delta",
            "index": index,
            "delta": {"type": "thinking_delta", "thinking": thinking},
        }
    }


def _input_json_delta(index: int, partial_json: str) -> dict[str, Any]:
    return {
        "event": {
            "type": "content_block_delta",
            "index": index,
            "delta": {"type": "input_json_delta", "partial_json": partial_json},
        }
    }


def test_draft_accumulator_never_calls_json_loads_during_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real_loads = json.loads

    def counting_loads(s: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return real_loads(s, *args, **kwargs)

    monkeypatch.setattr(entry_pipeline.json, "loads", counting_loads)

    acc = DraftAccumulator()
    acc.apply_stream_event(_msg_start("msg-1"))
    acc.apply_stream_event(
        _block_start(0, {"type": "tool_use", "id": "tu-1", "name": "patch_episode_script", "input": {}})
    )

    payload = json.dumps({"episode": 1, "shots": [{"id": f"S{i}", "prompt": "雨夜霓虹"} for i in range(50)]})
    for i in range(0, len(payload), 25):
        delta = acc.apply_stream_event(_input_json_delta(0, payload[i : i + 25]))
        assert delta is not None
        assert delta["delta_type"] == "input_json_delta"

    # Zero json.loads during streaming!
    assert calls == 0

    snap1 = acc.snapshot()
    assert calls == 1
    assert snap1 is not None
    assert snap1["content"][0]["input"]["episode"] == 1
    assert len(snap1["content"][0]["input"]["shots"]) == 50
    assert snap1["tool_json"] == {0: payload}

    # Repeated snapshot without new deltas does not re-parse JSON.
    snap2 = acc.snapshot()
    assert calls == 1
    assert snap2 == snap1


@pytest.mark.parametrize("malformed", ["{not-valid-json", '{"n":' + "9" * 5000 + "}"], ids=["syntax", "oversized-int"])
def test_draft_accumulator_snapshot_midstream_complete_malformed_and_reconnect(malformed: str) -> None:
    acc = DraftAccumulator()
    acc.apply_stream_event(_msg_start("msg-2"))
    acc.apply_stream_event(_block_start(0, {"type": "thinking", "thinking": "先"}))
    acc.apply_stream_event(_thinking_delta(0, "分析"))
    acc.apply_stream_event(_thinking_delta(0, "需求"))
    acc.apply_stream_event(_block_start(1, {"type": "text", "text": "开始"}))
    acc.apply_stream_event(_text_delta(1, "写"))
    acc.apply_stream_event(_text_delta(1, "剧本"))
    acc.apply_stream_event(_block_start(2, {"type": "tool_use", "id": "tu-a", "name": "Write", "input": {}}))
    acc.apply_stream_event(_input_json_delta(2, '{"path": "ep1'))

    # Mid-stream reconnect snapshot: incomplete JSON keeps input={} and exposes raw tool_json prefix.
    mid = acc.snapshot()
    assert mid is not None
    assert mid["message_id"] == "msg-2"
    assert mid["content"][0] == {"type": "thinking", "thinking": "先分析需求"}
    assert mid["content"][1] == {"type": "text", "text": "开始写剧本"}
    assert mid["content"][2]["input"] == {}
    assert mid["tool_json"] == {2: '{"path": "ep1'}

    # Continue streaming after reconnect snapshot.
    acc.apply_stream_event(_text_delta(1, "完成"))
    acc.apply_stream_event(_input_json_delta(2, '.json", "ok": true}'))
    acc.apply_stream_event(_block_start(3, {"type": "tool_use", "id": "tu-bad", "name": "Broken", "input": {}}))
    acc.apply_stream_event(_input_json_delta(3, malformed))

    final = acc.snapshot()
    assert final is not None
    assert final["content"][0] == {"type": "thinking", "thinking": "先分析需求"}
    assert final["content"][1] == {"type": "text", "text": "开始写剧本完成"}
    assert final["content"][2]["input"] == {"path": "ep1.json", "ok": True}
    assert final["content"][3]["input"] == {}
    assert final["tool_json"] == {2: '{"path": "ep1.json", "ok": true}', 3: malformed}

    # Snapshot returns deep copy; mutating it must not corrupt accumulator state.
    final["content"][2]["input"]["ok"] = False
    again = acc.snapshot()
    assert again is not None
    assert again["content"][2]["input"]["ok"] is True

    # Clearing resets everything cleanly.
    assert acc.clear_for_message("wrong-id") is False
    assert acc.clear_for_message("msg-2") is True
    assert acc.snapshot() is None


def test_draft_accumulator_block_overwrite_and_large_110kb_tool_payload() -> None:
    acc = DraftAccumulator()
    acc.apply_stream_event(_msg_start("msg-big"))
    acc.apply_stream_event(_block_start(0, {"type": "tool_use", "id": "tu-old", "name": "Old", "input": {}}))
    acc.apply_stream_event(_input_json_delta(0, '{"stale": 1'))

    # Overwriting index 0 with a fresh content_block_start discards stale buffered chunks.
    acc.apply_stream_event(
        _block_start(0, {"type": "tool_use", "id": "tu-new", "name": "patch_episode_script", "input": {}})
    )
    large_obj = {
        "episode": 3,
        "shots": [
            {"id": f"E3S{i:03d}", "prompt": f'Shot {i} with escaped \\"quotes\\" and {{braces}}'} for i in range(1500)
        ],
    }
    raw = json.dumps(large_obj)
    assert len(raw) > 110_000
    for i in range(0, len(raw), 40):
        acc.apply_stream_event(_input_json_delta(0, raw[i : i + 40]))

    snap = acc.snapshot()
    assert snap is not None
    assert snap["content"][0]["id"] == "tu-new"
    assert snap["content"][0]["input"] == large_obj
    assert snap["tool_json"] == {0: raw}
