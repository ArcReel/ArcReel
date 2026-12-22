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


def test_codex_compact_only_accepts_bare_command():
    assert is_non_steerable_command(" /COMPACT ", engine_kind="codex")
    assert not is_non_steerable_command("/compact 保留分镜表", engine_kind="codex")
    assert parse_compact_command("/compact notes", engine_kind="codex", allow_instructions=True) == (True, "notes")


def test_skill_lookup_precedence_and_invalid_names(tmp_path, monkeypatch):
    from server.agent_runtime.slash_commands import resolve_skill_markdown_path

    monkeypatch.setenv("HOME", str(tmp_path))
    project = tmp_path / "project"
    roots = [
        *(project / folder / "skills" for folder in (".arcreel", ".agents", ".claude", ".pi")),
        tmp_path / "global_skills",
        tmp_path / "state/skills",
        *(tmp_path / folder / "skills" for folder in (".codex", ".claude", ".gemini/config", ".agents")),
    ]
    for root in reversed(roots):
        path = root / "compact/SKILL.md"
        path.parent.mkdir(parents=True)
        path.touch()
        assert (
            resolve_skill_markdown_path("compact", project_cwd=project, data_root=tmp_path, state_dir="~/state") == path
        )
    for name in ("../compact", "a..b", "nested/name", "nested\\name", "bad name", "."):
        path = roots[0] / name / "SKILL.md"
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
        assert resolve_skill_markdown_path(name, project_cwd=project) is None


async def test_skill_wire_preserves_images_later_blocks_and_original_input(tmp_path):
    from server.agent_runtime.driver import EngineSessionSpec
    from server.agent_runtime.slash_commands import expand_skill_prompt

    spec = EngineSessionSpec("s", "demo", tmp_path, tmp_path, "default")
    image = {"type": "image", "source": {"data": "AA=="}}
    later = {"type": "text", "text": "/skill:another"}
    prompt = [image, {"type": "text", "text": "/skill:remote-test-skill"}, later]
    assert await expand_skill_prompt(prompt, spec) == [
        image,
        {
            "type": "text",
            "text": '[The user invoked skill "remote-test-skill". Use the "remote-test-skill" skill to handle this request.]',
        },
        later,
    ]
    assert prompt[1]["text"] == "/skill:remote-test-skill"
    plain = [{"type": "text", "text": "notes"}, later]
    assert await expand_skill_prompt(plain, spec) == plain
