"""Unit tests for message serialization pure functions."""

from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from server.agent_runtime.message_serialization import (
    build_runtime_status_message,
    infer_message_type,
    message_to_dict,
    serialize_value,
)


class TextBlock(BaseModel):
    type: str = "text"
    text: str


class ContentMessage(BaseModel):
    type: str = "assistant"
    content: list[TextBlock]


@dataclass
class DataclassBlock:
    kind: str
    value: str


class _SlotsObj:
    __slots__ = ()

    def __str__(self):
        return "custom-string"


class _Event(BaseModel):
    ts: datetime


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        (True, True),
        (42, 42),
        (3.14, 3.14),
        ("hello", "hello"),
        ({"key": "value", "nested": {"a": 1}}, {"key": "value", "nested": {"a": 1}}),
        ([1, "two", {"three": 3}], [1, "two", {"three": 3}]),
        (TextBlock(text="Hello world"), {"type": "text", "text": "Hello world"}),
        (
            ContentMessage(content=[TextBlock(text="First"), TextBlock(text="Second")]),
            {"type": "assistant", "content": [{"type": "text", "text": "First"}, {"type": "text", "text": "Second"}]},
        ),
        (DataclassBlock(kind="text", value="content"), {"kind": "text", "value": "content"}),
        (_Event(ts=datetime(2026, 4, 19, 12, 0, 0, tzinfo=UTC)), {"ts": "2026-04-19T12:00:00Z"}),
        (_SlotsObj(), "custom-string"),
    ],
)
def test_serialize_value(raw, expected):
    assert serialize_value(raw) == expected


class UserMessage:
    def __init__(self, content):
        self.content = content


class TaskStartedMessage:
    def __init__(self, info):
        self.info = info


class TaskProgressMessage:
    def __init__(self, info):
        self.info = info


class TaskNotificationMessage:
    def __init__(self, info):
        self.info = info


def test_infer_and_convert_message_to_dict():
    assert infer_message_type(object()) is None
    assert message_to_dict(UserMessage("hi")) == {"content": "hi", "type": "user"}
    assert message_to_dict({"type": "custom", "value": 1}) == {"type": "custom", "value": 1}

    for cls, subtype in [
        (TaskStartedMessage, "task_started"),
        (TaskProgressMessage, "task_progress"),
        (TaskNotificationMessage, "task_notification"),
    ]:
        result = message_to_dict(cls("x"))
        assert result["type"] == "system"
        assert result["subtype"] == subtype


@pytest.mark.parametrize(("status", "is_error"), [("error", True), ("idle", False)])
def test_build_runtime_status_message(status: str, is_error: bool):
    msg = build_runtime_status_message(status, "s1")
    assert msg["type"] == "runtime_status"
    assert msg["is_error"] is is_error
    assert msg["status"] == status
    assert msg["subtype"] == status
    assert msg["session_id"] == "s1"
    assert msg["uuid"].startswith("runtime-status-")
