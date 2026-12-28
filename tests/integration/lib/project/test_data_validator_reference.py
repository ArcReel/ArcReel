import json
from pathlib import Path

from lib.project.data_validator import DataValidator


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


def _reference_project() -> dict:
    return {
        "title": "T",
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "style": "s",
        "episodes": [{"episode": 1, "title": "E1", "script_file": "scripts/episode_1.json"}],
        "characters": {"张三": {"description": "x"}},
        "scenes": {"酒馆": {"description": "x"}},
        "props": {},
    }


def test_validator_rejects_invalid_unit_duration(tmp_path: Path):
    project = _reference_project()
    script = _valid_reference_script()
    script["video_units"][0]["duration_seconds"] = -1
    _write(tmp_path, "project.json", project)
    _write(tmp_path, "scripts/episode_1.json", script)

    v = DataValidator()
    result = v.validate_project_tree(tmp_path)
    assert not result.valid
    assert any("duration_seconds" in e for e in result.errors)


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


def test_reference_speech_warns_only_when_spoken_lines_exceed_duration(tmp_path: Path):
    project = _reference_project()
    project.update(source_language="zh", speech_rate_units_per_second=4)
    script = _valid_reference_script()
    script["video_units"] = [
        {"unit_id": "E1U1", "text": '<say who="张三">快开门啊天亮了啊</say>', "duration_seconds": 1},
        {"unit_id": "E1U2", "text": "推门，长时间凝望远方。" * 20, "duration_seconds": 1},
        {"unit_id": "E1U3", "text": "空镜", "voiceover": "好", "duration_seconds": 8},
    ]
    result = DataValidator().validate_episode_payload(tmp_path, project, script)
    assert result.valid
    [warning] = result.warning_messages
    assert warning.key == "val_unit_speech_overflow"
    assert warning.params["prefix"] == "video_units[0]"
    assert warning.params["duration"] == 1
    assert warning.params["spoken"] == 2
    project["speech_rate_units_per_second"] = 8
    assert not DataValidator().validate_episode_payload(tmp_path, project, script).warning_messages


def test_drama_validator_reports_unhashable_utterance_kind_without_crashing(tmp_path: Path):
    project = {
        "title": "Demo",
        "content_mode": "drama",
        "generation_mode": "storyboard",
        "characters": {"张三": {"description": "主角"}},
        "scenes": {"酒馆": {"description": "老酒馆"}},
        "props": {},
        "episodes": [{"episode": 1, "title": "Ep1", "script_file": "scripts/episode_1.json"}],
    }
    script = {
        "episode": 1,
        "title": "Ep1",
        "content_mode": "drama",
        "scenes": [
            {
                "scene_id": "E1S01",
                "duration_seconds": 5,
                "characters_in_scene": ["张三"],
                "scenes": ["酒馆"],
                "props": [],
                "image_prompt": "木桌特写",
                "video_prompt": "镜头推进",
                "utterances": [{"kind": [], "text": "你好"}],
            }
        ],
    }
    result = DataValidator().validate_episode_payload(tmp_path, project, script)
    assert not result.valid
    assert any(
        msg.key == "val_field_invalid" and "utterances" in str(msg.params.get("field", ""))
        for msg in result.error_messages
    )
