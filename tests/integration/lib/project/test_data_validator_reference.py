import json
from pathlib import Path

from lib.project.data_validator import DataValidator
from lib.script.script_models import REFERENCE_UNIT_DURATION_RANGE


def _write(dir: Path, path: str, data: dict) -> Path:
    full = dir / path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return full


def _valid_reference_script(episode: int = 1) -> dict:
    return {
        "episode": episode,
        "title": "E1",
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "summary": "x",
        "novel": {"title": "t", "chapter": "c"},
        "duration_seconds": 8,
        "video_units": [
            {
                "unit_id": f"E{episode}U1",
                "text": "@[张三] 推门\n@[酒馆] 全景",
                "duration_seconds": 8,
                "note": None,
                "generated_assets": {
                    "storyboard_image": None,
                    "storyboard_last_image": None,
                    "grid_id": None,
                    "grid_cell_index": None,
                    "video_clip": None,
                    "video_uri": None,
                    "status": "pending",
                },
            },
        ],
    }


def _reference_project(*, with_assets: bool = True) -> dict:
    project = {
        "title": "T",
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "style": "s",
        "episodes": [{"episode": 1, "title": "E1", "script_file": "scripts/episode_1.json"}],
        "characters": {},
        "scenes": {},
        "props": {},
    }
    if with_assets:
        project["characters"]["张三"] = {"description": "x"}
        project["scenes"]["酒馆"] = {"description": "x"}
    return project


def test_validator_rejects_invalid_unit_duration(tmp_path: Path):
    project = _reference_project()
    script = _valid_reference_script()
    script["video_units"][0]["duration_seconds"] = 9999
    _write(tmp_path, "project.json", project)
    _write(tmp_path, "scripts/episode_1.json", script)

    v = DataValidator()
    result = v.validate_project_tree(tmp_path)
    assert not result.valid
    low, high = REFERENCE_UNIT_DURATION_RANGE
    assert any(f"duration_seconds 必须是 {low}～{high}" in e for e in result.errors)


def test_validator_rejects_duplicate_reference_video_unit_ids(tmp_path: Path):
    project = _reference_project()
    script = _valid_reference_script()
    script["video_units"].append({**script["video_units"][0]})
    _write(tmp_path, "project.json", project)
    _write(tmp_path, "scripts/episode_1.json", script)

    result = DataValidator().validate_project_tree(tmp_path)

    assert not result.valid
    assert any("unit_id 重复 'E1U1'" in error for error in result.errors)


def test_validator_rejects_duplicate_ad_reference_unit_ids(tmp_path: Path):
    project = _reference_project()
    project.update({"content_mode": "ad", "target_duration": 10})
    script = _valid_reference_script()
    script.update({"title": "Ad", "content_mode": "ad"})
    script["video_units"].append({**script["video_units"][0]})
    _write(tmp_path, "project.json", project)
    _write(tmp_path, "scripts/episode_1.json", script)

    result = DataValidator().validate_project_tree(tmp_path)

    assert not result.valid
    assert any("unit_id 重复 'E1U1'" in error for error in result.errors)
