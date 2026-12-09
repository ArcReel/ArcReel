"""Unit tests for turn_schema shared normalization."""

import pytest

from server.agent_runtime.turn_schema import (
    infer_block_type,
    normalize_block,
    normalize_content,
    stringify_content,
)


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ({"type": "text", "text": "hi"}, "text"),
        ({"type": "tool_use", "id": "t1", "name": "Read"}, "tool_use"),
        ({"tool_use_id": "t1", "content": "ok"}, "tool_result"),
        ({"tool_use_id": "t1", "is_error": False}, "tool_result"),
        ({"id": "t1", "name": "Read", "input": {}}, "tool_use"),
        ({"thinking": "hmm"}, "thinking"),
        ({"text": "hello"}, "text"),
        ({}, ""),
        ({"type": "text", "tool_use_id": "t1", "content": "x"}, "text"),
    ],
)
def test_infer_block_type(block, expected):
    assert infer_block_type(block) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("hello", {"type": "text", "text": "hello"}),
        (42, {"type": "text", "text": "42"}),
        ({}, {"type": "text", "text": ""}),
        ({"text": "hi"}, {"type": "text", "text": "hi"}),
        ({"type": "text"}, {"type": "text", "text": ""}),
        ({"type": "thinking"}, {"type": "thinking", "thinking": ""}),
        (
            {"type": "tool_use", "id": "t1", "name": "Read", "input": "bad"},
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {}},
        ),
        (
            {"type": "tool_use", "id": "t1", "name": "Read", "input": None},
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {}},
        ),
        (
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"a": 1}},
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"a": 1}},
        ),
        (
            {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "result here"}]},
            {"type": "tool_result", "tool_use_id": "t1", "content": "result here"},
        ),
        (
            {"type": "tool_result", "tool_use_id": "t1", "content": "already string"},
            {"type": "tool_result", "tool_use_id": "t1", "content": "already string"},
        ),
    ],
)
def test_normalize_block(raw, expected):
    assert normalize_block(raw) == expected


def test_normalize_block_deep_copy_isolation():
    original = {"type": "text", "text": "hi"}
    result = normalize_block(original)
    result["text"] = "changed"
    assert original["text"] == "hi"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("hello", [{"type": "text", "text": "hello"}]),
        ("", []),
        ("   ", []),
        (None, []),
        (42, []),
        (
            [{"text": "hi"}, {"id": "t1", "name": "Read", "input": {}}],
            [{"type": "text", "text": "hi"}, {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}],
        ),
        (
            [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "ok"}]}],
            [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}],
        ),
    ],
)
def test_normalize_content(raw, expected):
    assert normalize_content(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("hello", "hello"),
        ([{"type": "text", "text": "line1"}, {"type": "text", "text": "line2"}], "line1\nline2"),
        (["a", "b"], "a\nb"),
        ([], ""),
        (None, ""),
        (42, "42"),
        ([{"type": "text", "text": "dict"}, "plain", 99], "dict\nplain\n99"),
        ([{"type": "text", "text": None}], ""),
    ],
)
def test_stringify_content(raw, expected):
    assert stringify_content(raw) == expected
