from copy import deepcopy

import pytest

from server.agent_runtime.slash_commands import is_non_steerable_command, parse_compact_command, translate_skill_command


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (" \n/COMPACT\t", (True, None)),
        ("/compact\n Keep Case  ", (True, "Keep Case")),
        ([{"type": "text", "text": "/compact"}, {"type": "text", "text": "notes"}], (True, "notes")),
        ([{"type": "text", "text": "/compact"}, {"type": "image"}], (False, None)),
        ("please /compact", (False, None)),
        ("/compact-foo", (False, None)),
        ([], (False, None)),
    ],
)
def test_compact_command(content, expected):
    assert parse_compact_command(content) == expected
    assert is_non_steerable_command(content) is expected[0]
    assert parse_compact_command(content, allow_instructions=False) == (expected[0] and expected[1] is None, None)


def test_codex_compact_only_accepts_bare_command():
    assert is_non_steerable_command(" /COMPACT ", engine_kind="codex")
    assert not is_non_steerable_command("/compact 保留分镜表", engine_kind="codex")
    assert parse_compact_command("/compact notes", engine_kind="codex", allow_instructions=True) == (True, "notes")


@pytest.mark.parametrize("engine", ["claude_code", "acp"])
def test_skill_without_arguments(engine):
    assert translate_skill_command("/skill:compact", engine_kind=engine) == (
        '[The user invoked the "compact" skill. Invoke the Skill tool for "compact" and follow its instructions.]'
    )


@pytest.mark.parametrize("content", ["notes /skill:compact", "/skill:", "/skill:nested/name", [{"type": "image"}]])
def test_only_leading_skill_triggers_are_translated(content):
    assert translate_skill_command(deepcopy(content), engine_kind="codex") == content


def test_skill_wire_preserves_images_later_blocks_and_original_input():
    image = {"type": "image", "source": {"data": "AA=="}}
    later = {"type": "text", "text": "/skill:another"}
    prompt = [image, {"type": "text", "text": "/skill:demo-v1.2_A notes", "id": "1"}, later]
    original = deepcopy(prompt)
    assert translate_skill_command(prompt, engine_kind="codex") == [
        original[0],
        {"type": "text", "text": "$demo-v1.2_A notes", "id": "1"},
        original[2],
    ]
    assert prompt == original
    assert translate_skill_command(prompt, engine_kind="pi") == original
    assert prompt == original
    plain = [{"type": "text", "text": "notes"}, later]
    assert translate_skill_command(deepcopy(plain), engine_kind="codex") == plain
