import pytest

from lib.infra.api_errors import UnprocessableError
from server.agent_runtime.driver import SkillReference
from server.agent_runtime.slash_commands import is_non_steerable_command, parse_compact_command, resolve_skills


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


@pytest.mark.parametrize("engine", ["pi", "acp", "claude_code"])
def test_rejects_unsupported_or_ambiguous_skills(engine):
    row = {
        "name": "compact",
        "skill_id": "a",
        "kind": "skill",
        "engine_kind": engine,
        "user_invocable": True,
        "native_name": "skill:compact",
        "trigger": "/skill:compact",
        "path": "",
    }
    ref = SkillReference(skill_id="a", start=0, end=14)
    with pytest.raises(UnprocessableError, match="skill_single_only"):
        resolve_skills(
            "/skill:compact /skill:compact", [ref, ref.model_copy(update={"start": 15, "end": 29})], [row], engine
        )
    if engine != "pi":
        with pytest.raises(
            UnprocessableError,
            match="skill_command_conflict" if engine == "claude_code" else "skill_activation_unavailable",
        ):
            resolve_skills("/skill:compact", [ref], [row], engine)
    with pytest.raises(UnprocessableError, match="skill_reference_invalid"):
        resolve_skills("/skill:compact-more", [ref], [row], engine)
