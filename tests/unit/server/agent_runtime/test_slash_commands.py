import pytest

from server.agent_runtime.slash_commands import is_non_steerable_command, parse_compact_command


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
