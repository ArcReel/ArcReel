from pathlib import Path

import pytest

from lib.infra.json_io import atomic_write_json
from lib.project.project_manager import ProjectManager
from lib.script.blank_script import BlankScriptError, start_blank_script


def _project(
    tmp_path: Path, mode: str, *, generation_mode: str = "storyboard", title: str = "番外"
) -> tuple[ProjectManager, Path]:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    extras = {"generation_mode": generation_mode, "grid_storyboard": False}
    pm.create_project_metadata("demo", "Demo", "", mode, extras=extras)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[
                {"episode": 1, "title": title, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}
            ]
        ),
    )
    return pm, pm.get_project_path("demo")


def _drama_plan() -> dict:
    return {
        "scenes": [
            {
                "scene_id": "E1S01",
                "duration_seconds": 8,
                "characters_in_scene": [],
                "scenes": [],
                "props": [],
                "voiceover": "风吹过旷野。",
                "scene_description": "旷野",
            }
        ]
    }


@pytest.mark.parametrize(
    ("mode", "generation_mode", "items_key"),
    [
        ("narration", "storyboard", "segments"),
        ("drama", "storyboard", "scenes"),
        ("ad", "storyboard", "shots"),
        ("drama", "reference_video", "video_units"),
    ],
)
def test_blank_start_writes_an_empty_formal_script_without_video_configuration(
    tmp_path: Path, mode: str, generation_mode: str, items_key: str
) -> None:
    pm, _project_path = _project(tmp_path, mode, generation_mode=generation_mode)

    start_blank_script(pm, "demo", 1)

    script = pm.load_script("demo", "episode_1.json")
    assert script[items_key] == []
    assert script["episode"] == 1
    assert script["title"] == "番外"


def test_blank_start_keeps_an_empty_episode_title_empty(tmp_path: Path) -> None:
    pm, _project_path = _project(tmp_path, "narration", title="")

    start_blank_script(pm, "demo", 1)

    assert pm.load_script("demo", "episode_1.json")["title"] == ""
    assert pm.load_project("demo")["episodes"][0]["title"] == ""


def test_blank_start_refuses_when_a_formal_script_exists(tmp_path: Path) -> None:
    pm, project_path = _project(tmp_path, "drama")
    pm.save_script("demo", {"episode": 1, "title": "番外", "content_mode": "drama", "scenes": []}, "episode_1.json")
    before = (project_path / "scripts" / "episode_1.json").read_bytes()

    with pytest.raises(BlankScriptError) as excinfo:
        start_blank_script(pm, "demo", 1)

    assert excinfo.value.code == "formal_script_exists"
    assert (project_path / "scripts" / "episode_1.json").read_bytes() == before


def test_blank_start_preserves_an_unregistered_script_file(tmp_path: Path) -> None:
    pm, project_path = _project(tmp_path, "drama")
    stray = {"episode": 1, "title": "番外", "content_mode": "drama", "scenes": [_drama_plan()["scenes"][0]]}
    atomic_write_json(project_path / "scripts" / "episode_1.json", stray)

    with pytest.raises(BlankScriptError):
        start_blank_script(pm, "demo", 1)
    assert pm.load_script("demo", "episode_1.json")["scenes"] == stray["scenes"]


def test_blank_start_refuses_an_unknown_episode(tmp_path: Path) -> None:
    pm, _project_path = _project(tmp_path, "drama")

    with pytest.raises(BlankScriptError) as excinfo:
        start_blank_script(pm, "demo", 9)

    assert excinfo.value.code == "episode_not_found"


@pytest.mark.parametrize("content", [b'{"episode":', b"{}"])
def test_blank_start_preserves_damaged_bound_file(tmp_path: Path, content: bytes) -> None:
    pm, project_path = _project(tmp_path, "drama")
    script = project_path / "scripts" / "episode_1.json"
    script.write_bytes(content)

    with pytest.raises(BlankScriptError) as excinfo:
        start_blank_script(pm, "demo", 1)

    assert excinfo.value.code == "formal_script_exists"
    assert script.read_bytes() == content
