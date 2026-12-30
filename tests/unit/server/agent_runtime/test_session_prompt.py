import json
from pathlib import Path

import pytest

from lib.agent.memory_facts import FactInput, SessionMemory
from lib.db.base import DEFAULT_USER_ID
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime.session_models import build_append_system_prompt


@pytest.mark.parametrize(
    ("content", "generation", "fields"),
    [
        ("drama", "storyboard", ("scenes[]", "scene_id", "<say", "voiceover")),
        ("narration", "storyboard_image_to_video", ("segments[]", "segment_id", "novel_text")),
        ("ad", "storyboard", ("shots[]", "shot_id", "episode 1", "target_duration", "voiceover_text")),
        ("drama", "reference_video", ("video_units[]", "unit_id", "verbatim", "<say", "voiceover")),
        ("narration", "reference_video", ("video_units[]", "unit_id", "narrator", "voiceover")),
        ("ad", "reference_video", ("video_units[]", "unit_id", "episode 1", "target_duration")),
    ],
)
def test_prompt_only_describes_locked_project_mode(tmp_path: Path, content, generation, fields):
    (tmp_path / "project.json").write_text(json.dumps({"content_mode": content, "generation_mode": generation}))
    prompt = build_append_system_prompt(project_name="demo", project_cwd=tmp_path, data_root=tmp_path, locale="en")
    assert all(term in prompt for term in (content, generation, *fields))
    for other in {"scenes[]", "segments[]", "shots[]", "video_units[]"} - {fields[0]}:
        assert other not in prompt
    if generation == "reference_video":
        assert "@[AssetName]" in prompt
        assert '<say who="Character">line</say>' in prompt
        assert "image_prompt" not in prompt
        assert "utterances" not in prompt
    else:
        assert "@[Name] in image_prompt only refers to bound sheets" in prompt
        if content == "narration":
            assert '<say who="Character">line</say>' not in prompt
        else:
            assert '<say who="Character">line</say>' in prompt
        assert "@[AssetName]" not in prompt


def test_prompt_scopes_memory_even_when_project_metadata_is_unreadable(tmp_path: Path):
    project = tmp_path / "demo"
    project.mkdir()
    (project / "project.json").write_text("{")
    layout = DataRootLayout(tmp_path)
    for user, text in [(DEFAULT_USER_ID, "Warm colors"), ("director", "Cool colors")]:
        SessionMemory(layout, user, project).global_store.save(FactInput(text=text, kind="style"), "user")

    def prompt(user_id, can_write_memory=True):
        return build_append_system_prompt(
            project_name="demo",
            project_cwd=project,
            data_root=tmp_path,
            locale="en",
            user_id=user_id,
            can_write_memory=can_write_memory,
        )

    assert "Warm colors" in prompt("")
    main = prompt("director")
    assert "Cool colors" in main
    assert "Warm colors" not in main
    assert "memory_save" in main
    assert "memory_forget" in main
    SessionMemory(layout, "director", project).project_store.save(FactInput(text="x" * 2000, kind="fact"), "user")
    child = prompt("director", can_write_memory=False)
    assert "Additional memories via memory_search" in child
    assert "Consolidate" not in child
    assert "Cool colors" in child
    assert "Warm colors" not in child
    assert "memory_search" in child
    assert "read-only" in child
    assert "memory_save" not in child
    assert "memory_forget" not in child
