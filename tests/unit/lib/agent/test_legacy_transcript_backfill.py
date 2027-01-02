import pytest

from lib.agent.legacy_transcript_backfill import build_event_log_entries_from_raw_transcript

_NOTICE = (
    "<task-notification><task-id>t1</task-id><status>completed</status><summary>Done</summary></task-notification>"
)


@pytest.mark.parametrize(
    "content",
    [
        f"Explain {_NOTICE} for the storyboard",
        f"{_NOTICE} keep this instruction {_NOTICE}",
        [{"type": "text", "text": _NOTICE}, {"type": "image", "source": {"data": "image"}}],
        "<task-notification>example without SDK fields</task-notification>",
    ],
)
def test_quoted_task_notification_preserves_user_content(content: str | list[dict]) -> None:
    entries, _ = build_event_log_entries_from_raw_transcript([{"type": "user", "uuid": "u1", "content": content}], {})
    expected = [{"type": "text", "text": content}] if isinstance(content, str) else content
    assert [(entry["type"], entry["uuid"], entry["content"]) for entry in entries] == [("user", "u1", expected)]


def test_whole_batched_task_notifications_keep_identity() -> None:
    text = _NOTICE + "\n" + _NOTICE.replace("t1", "t2")
    entries, _ = build_event_log_entries_from_raw_transcript([{"type": "user", "uuid": "u1", "content": text}], {})
    assert [(e["subtype"], e["task_id"], e["uuid"]) for e in entries] == [
        ("task_notification", "t1", "u1-tn0"),
        ("task_notification", "t2", "u1-tn1"),
    ]


@pytest.mark.parametrize(
    ("content", "subtype"),
    [
        ("[Request interrupted by user]", "interrupt"),
        (r"Base directory for this skill: C:\skills\storyboard\SKILL.md", "skill_invocation"),
        ("<local-command-stdout>a</local-command-stdout> keep <local-command-stdout>b</local-command-stdout>", None),
    ],
)
def test_subagent_user_events_preserve_context(content, subtype):
    row = {"type": "user", "uuid": "u1", "parentToolUseID": "parent", "content": content}
    entries, _ = build_event_log_entries_from_raw_transcript([row], {})
    [entry] = entries
    assert entry["parent_tool_use_id"] == "parent"
    assert entry.get("subtype") == subtype
    if subtype == "skill_invocation":
        assert entry["skill_name"] == "storyboard"
    elif subtype is None:
        assert entry["content"] == [{"type": "text", "text": content}]
