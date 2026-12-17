from pathlib import Path

import pytest

from lib.episode.episode_source_commands import SourceEdit, read_episode_source, set_episode_source_text
from lib.project.project_manager import ProjectManager


@pytest.mark.parametrize("damaged", ["{", "[]", '{"video_units":null}', '{"video_units":[1]}'])
def test_damaged_script_does_not_block_source_save(tmp_path: Path, damaged: str, caplog: pytest.LogCaptureFixture):
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    project = pm.load_project("demo")
    project["episodes"] = [{"episode": 1, "title": "E1", "script_file": "scripts/episode_1.json"}]
    pm.save_project("demo", project)
    path = pm.get_project_path("demo") / "scripts/episode_1.json"
    path.write_text(damaged, encoding="utf-8")
    source = read_episode_source(pm, "demo", 1)

    set_episode_source_text(pm, "demo", 1, SourceEdit(revision=source.revision, text="新原文"))

    assert read_episode_source(pm, "demo", 1).text == "新原文"
    assert path.read_text(encoding="utf-8") == damaged
    assert "跳过原文坐标更新" in caplog.text
