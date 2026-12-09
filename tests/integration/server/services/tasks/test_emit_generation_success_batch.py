"""Tests for emit_generation_success_batch."""

import json

import pytest

from lib.project.asset_derivatives import DERIVATIVE_TASK_TYPE
from server.services.tasks import generation_tasks
from tests.fakes import use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project


class TestGenerationTasks:
    def test_emit_success_batch_includes_fingerprints(self, monkeypatch, tmp_path):
        """生成成功事件应携带 asset_fingerprints"""
        captured = []
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: captured.append(changes),
        )
        pm, _project_path = seed_real_task_project(tmp_path)
        use_project_manager(monkeypatch, pm)

        generation_tasks.emit_generation_success_batch(
            task_type="storyboard",
            project_name="demo",
            resource_id="E1S01",
            payload={"script_file": "episode_1.json"},
        )

        assert len(captured) == 1
        change = captured[0][0]
        assert "asset_fingerprints" in change
        assert "storyboards/scene_E1S01.png" in change["asset_fingerprints"]
        assert isinstance(change["asset_fingerprints"]["storyboards/scene_E1S01.png"], int)

    def test_emit_success_batch_includes_derivative_sheet_fingerprint(self, monkeypatch, tmp_path):
        """衍生资产图的完成事件带上那张图的指纹：前端据此 cache-bust，浮层不停在旧图上。"""
        captured = []
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: captured.append(changes),
        )
        pm, project_path = seed_real_task_project(tmp_path, seed_files=False)
        sheet = project_path / "characters" / "derivatives" / "阿岚" / "战斗装.png"
        sheet.parent.mkdir(parents=True)
        sheet.write_bytes(b"img")
        use_project_manager(monkeypatch, pm)

        generation_tasks.emit_generation_success_batch(
            task_type=DERIVATIVE_TASK_TYPE,
            project_name="demo",
            resource_id="阿岚/战斗装",
            payload={},
        )

        assert len(captured) == 1
        change = captured[0][0]
        assert change["entity_id"] == "阿岚/战斗装"
        fingerprints = change["asset_fingerprints"]
        assert isinstance(fingerprints["characters/derivatives/阿岚/战斗装.png"], int)

    @pytest.mark.parametrize(
        ("task_type", "expected_label_key", "expected_label"),
        [
            pytest.param("grid", "grid", "多宫格分镜「E1G01」", id="grid"),
            pytest.param("grid_split", "grid_split", "多宫格分镜「E1G01」切分", id="grid-split"),
            pytest.param("voice_sample", "voice_sample", "「E1G01」试听样本", id="voice-sample"),
            pytest.param("character", "asset_image_character", "角色「E1G01」资产图", id="character-sheet"),
            pytest.param("prop", "asset_image_prop", "道具「E1G01」资产图", id="prop-sheet"),
            pytest.param(
                DERIVATIVE_TASK_TYPE,
                "asset_image_character_derivative",
                "角色衍生「E1G01」资产图",
                id="character-derivative-sheet",
            ),
        ],
    )
    def test_emit_success_batch_carries_label_key_and_params(
        self, monkeypatch, tmp_path, task_type, expected_label_key, expected_label
    ):
        """完成事件携带稳定 label_key 与参数，界面据此按用户语言成文；label 只是默认语言兜底。"""
        captured = []
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: captured.append(changes),
        )
        pm, _project_path = seed_real_task_project(tmp_path, seed_files=False)
        use_project_manager(monkeypatch, pm)

        generation_tasks.emit_generation_success_batch(
            task_type=task_type,
            project_name="demo",
            resource_id="E1G01",
            payload={},
        )

        assert len(captured) == 1
        change = captured[0][0]
        assert change["label_key"] == expected_label_key
        assert change["label_params"] == {"id": "E1G01"}
        assert change["label"] == expected_label

    @pytest.mark.parametrize(
        ("script", "expected_entity_type", "expected_label"),
        [
            pytest.param(
                {"content_mode": "drama", "scenes": [{"scene_id": "E1S01"}]},
                "drama_scene",
                "分镜「E1S01」",
                id="drama-scenes",
            ),
            pytest.param(
                {"content_mode": "ad", "shots": [{"shot_id": "E1S01"}]},
                "shot",
                "分镜「E1S01」",
                id="ad-shots",
            ),
            pytest.param(
                {"content_mode": "narration", "segments": [{"segment_id": "E1S01"}]},
                "segment",
                "分镜「E1S01」",
                id="narration-segments",
            ),
        ],
    )
    def test_emit_success_batch_storyboard_entity_type_follows_skeleton(
        self, monkeypatch, tmp_path, script, expected_entity_type, expected_label
    ):
        """storyboard/video 任务完成通知与分镜级事件同口径：实体类型按项目剧本骨架解析，
        三种分镜骨架的中文名词统一为「分镜」。"""
        captured = []
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: captured.append(changes),
        )
        pm, _project_path = seed_real_task_project(tmp_path, script=script, script_file="ep01.json", seed_files=False)
        use_project_manager(monkeypatch, pm)

        for task_type, action in (("storyboard", "storyboard_ready"), ("video", "video_ready")):
            captured.clear()
            generation_tasks.emit_generation_success_batch(
                task_type=task_type,
                project_name="demo",
                resource_id="E1S01",
                payload={"script_file": "ep01.json"},
            )
            assert len(captured) == 1
            change = captured[0][0]
            assert change["entity_type"] == expected_entity_type
            assert change["action"] == action
            assert change["label"] == expected_label

    @pytest.mark.parametrize(
        (
            "task_type",
            "project_overrides",
            "script",
            "resource_id",
            "expected_action",
            "expected_label_key",
            "expected_label",
        ),
        [
            pytest.param(
                "reference_video",
                {"generation_mode": "reference_video"},
                {"content_mode": "narration", "video_units": [{"unit_id": "U01"}]},
                "U01",
                "reference_video_ready",
                "skeleton_video_units",
                "视频单元「U01」",
                id="narration-reference-video",
            ),
            pytest.param(
                "reference_video",
                {"content_mode": "ad", "generation_mode": "reference_video"},
                {
                    "content_mode": "ad",
                    "shots": [{"shot_id": "E1S01"}],
                    "video_units": [{"unit_id": "U01", "shot_ids": ["E1S01"]}],
                },
                "U01",
                "reference_video_ready",
                "skeleton_video_units",
                "视频单元「U01」",
                id="ad-hybrid-reference-video",
            ),
            pytest.param(
                "tts",
                {"content_mode": "ad", "generation_mode": "reference_video"},
                {"content_mode": "ad", "shots": [{"shot_id": "E1S01"}], "video_units": [{"unit_id": "E1U01"}]},
                "E1U01",
                "tts_ready",
                "narration_audio",
                "旁白配音「E1U01」",
                id="ad-hybrid-reference-tts",
            ),
        ],
    )
    def test_emit_success_batch_reference_unit_entity_type_aligns_with_frontend(
        self,
        monkeypatch,
        tmp_path,
        task_type,
        project_overrides,
        script,
        resource_id,
        expected_action,
        expected_label_key,
        expected_label,
    ):
        """参考生视频及其混合骨架 TTS 任务完成通知的 entity_type 固定为前端认识的 "reference_unit"。"""
        captured = []
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: captured.append(changes),
        )
        pm, _project_path = seed_real_task_project(
            tmp_path, project_overrides=project_overrides, script=script, seed_files=False
        )
        use_project_manager(monkeypatch, pm)

        generation_tasks.emit_generation_success_batch(
            task_type=task_type,
            project_name="demo",
            resource_id=resource_id,
            payload={"script_file": "episode_1.json"},
        )

        assert len(captured) == 1
        change = captured[0][0]
        assert change["entity_type"] == "reference_unit"
        assert change["action"] == expected_action
        assert change["label_key"] == expected_label_key
        assert change["label"] == expected_label

    @pytest.mark.parametrize(
        ("script_file", "raw_content"),
        [
            pytest.param("missing.json", None, id="missing-script"),
            pytest.param("corrupted.json", json.dumps(["not", "a", "dict"]), id="non-dict-script"),
        ],
    )
    def test_emit_success_batch_falls_back_to_segments_on_unreadable_or_corrupt_script(
        self, monkeypatch, tmp_path, script_file, raw_content
    ):
        """骨架判定拿不到有效 dict 剧本（缺失或损坏成顶层数组）时兜底 segments/「分镜」，不中断通知。"""
        captured = []
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: captured.append(changes),
        )
        pm, project_path = seed_real_task_project(tmp_path, seed_files=False)
        if raw_content is not None:
            (project_path / "scripts" / script_file).write_text(raw_content, encoding="utf-8")
        use_project_manager(monkeypatch, pm)

        generation_tasks.emit_generation_success_batch(
            task_type="storyboard",
            project_name="demo",
            resource_id="E1S01",
            payload={"script_file": script_file},
        )

        assert len(captured) == 1
        change = captured[0][0]
        assert change["entity_type"] == "segment"
        assert change["label"] == "分镜「E1S01」"

    def test_emit_success_batch_attaches_script_file_and_episode(self, monkeypatch, tmp_path):
        """骨架驱动的完成事件须挂 script_file 与 episode（供 episode 作用域消费方使用）。"""
        captured = []
        monkeypatch.setattr(
            generation_tasks,
            "emit_project_change_batch",
            lambda project_name, changes: captured.append(changes),
        )
        pm, _project_path = seed_real_task_project(
            tmp_path,
            script={"content_mode": "narration", "episode": 3, "segments": [{"segment_id": "E3S01"}]},
            script_file="ep03.json",
            seed_files=False,
        )
        use_project_manager(monkeypatch, pm)

        for task_type in ("storyboard", "video", "reference_video"):
            captured.clear()
            generation_tasks.emit_generation_success_batch(
                task_type=task_type,
                project_name="demo",
                resource_id="E3S01",
                payload={"script_file": "ep03.json"},
            )
            assert len(captured) == 1
            change = captured[0][0]
            assert change["script_file"] == "ep03.json"
            assert change["episode"] == 3
