"""Tests for projects_script_edit_endpoints."""

import json
import unicodedata
from copy import deepcopy
from types import SimpleNamespace

import pytest

from lib.backends.text_generator import TextGenerator
from lib.config.resolver import NoAvailableProviderError
from lib.i18n.zh import errors as zh_errors
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import record_migration_failure
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

_VISUAL = {
    "image_prompt": {
        "scene": "荒野",
        "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
    },
    "video_prompt": {"action": "转身", "camera_motion": "Static", "ambiance_audio": "风声"},
}

_ITEM_SHAPES = {
    "narration": ("segments", "segment_id", {"novel_text": "风吹过旷野。", "characters_in_segment": []}),
    "drama": (
        "scenes",
        "scene_id",
        {"characters_in_scene": [], "utterances": [{"kind": "voiceover", "speaker": None, "text": "风吹过旷野。"}]},
    ),
    "ad": ("shots", "shot_id", {"section": "hook", "voiceover_text": "轻装出发。"}),
}


def _patch_text_generator(monkeypatch, *, create_error: Exception | None = None, text: str | None = None):
    class _StubGenerator:
        async def generate(self, _req, **_kw):
            return SimpleNamespace(text=text or "{}")

    async def _create(*_a, **_kw):
        if create_error is not None:
            raise create_error
        return _StubGenerator()

    monkeypatch.setattr(TextGenerator, "create", staticmethod(_create))


def _drama_script(scenes: list[dict]) -> dict:
    normalized = [{**_VISUAL, "characters_in_scene": [], **scene} for scene in scenes]
    return {"episode": 1, "title": "第一集", "content_mode": "drama", "scenes": normalized}


def _narration_script(segments: list[dict], *, episode: int = 1) -> dict:
    normalized = [{**_VISUAL, "novel_text": "风吹过旷野。", "characters_in_segment": [], **seg} for seg in segments]
    return {"episode": episode, "title": "第一集", "content_mode": "narration", "segments": normalized}


def _ad_script(shot_ids: list[str]) -> dict:
    return {
        "episode": 1,
        "title": "广告",
        "content_mode": "ad",
        "shots": [
            {
                "shot_id": sid,
                "section": "hook",
                "duration_seconds": 4,
                "voiceover_text": f"口播 {sid}",
                **_VISUAL,
                "products_in_shot": [],
            }
            for sid in shot_ids
        ],
    }


def _write_raw_script(pm: ProjectManager, project_name: str, filename: str, payload: dict) -> None:
    path = pm.get_project_path(project_name) / "scripts" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class TestProjectsRouter:
    def test_scene_segment_and_overview_endpoints(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        ready_dir = create_real_project(
            pm,
            "ready",
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
            scripts={
                "episode_1.json": _drama_script([{"scene_id": "E1S01", "duration_seconds": 8}]),
                "episode_2.json": _narration_script([{"segment_id": "E2S01", "duration_seconds": 4}], episode=2),
            },
        )
        (ready_dir / "source" / "novel.txt").write_text("一段小说原文。", encoding="utf-8")
        _patch_text_generator(
            monkeypatch,
            text=json.dumps(
                {
                    "synopsis": "generated",
                    "genre": "悬疑",
                    "theme": "真相",
                    "world_setting": "古代",
                    "language": "zh",
                },
                ensure_ascii=False,
            ),
        )

        with build_projects_client(monkeypatch, pm) as client:
            patch_scene = client.patch(
                "/api/v1/projects/ready/script-scenes/E1S01",
                json={"script_file": "episode_1.json", "updates": {"duration_seconds": 6, "segment_break": True}},
            )
            assert patch_scene.status_code == 200
            assert patch_scene.json()["scene"]["duration_seconds"] == 6
            assert pm.load_script("ready", "episode_1.json")["scenes"][0]["duration_seconds"] == 6

            before_drama = pm.load_script("ready", "episode_1.json")
            assert (
                client.patch(
                    "/api/v1/projects/ready/script-scenes/E1S99",
                    json={"script_file": "episode_1.json", "updates": {}},
                ).status_code
                == 404
            )
            assert pm.load_script("ready", "episode_1.json") == before_drama

            patch_segment = client.patch(
                "/api/v1/projects/ready/segments/E2S01",
                json={"script_file": "episode_2.json", "duration_seconds": 8, "segment_break": True},
            )
            assert patch_segment.status_code == 200
            assert pm.load_script("ready", "episode_2.json")["segments"][0]["duration_seconds"] == 8

            before_nar = pm.load_script("ready", "episode_2.json")
            assert (
                client.patch(
                    "/api/v1/projects/ready/segments/E1S01",
                    json={"script_file": "episode_1.json", "duration_seconds": 8},
                ).status_code
                == 400
            )
            assert (
                client.patch(
                    "/api/v1/projects/ready/segments/E9S99",
                    json={"script_file": "episode_2.json", "duration_seconds": 8},
                ).status_code
                == 404
            )
            assert pm.load_script("ready", "episode_2.json") == before_nar

            gen_overview_ok = client.post("/api/v1/projects/ready/generate-overview")
            assert gen_overview_ok.status_code == 200
            assert gen_overview_ok.json()["overview"]["synopsis"] == "generated"
            assert pm.load_project("ready")["overview"]["synopsis"] == "generated"

    def test_update_segment_fields_refs_and_ignored_transition(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            content_mode="narration",
            characters={"Alice": {"description": "a"}, "Bob": {"description": "b"}, "Café": {"description": "c"}},
            scripts={
                "episode_1.json": _narration_script(
                    [
                        {
                            "segment_id": "E1S01",
                            "duration_seconds": 4,
                            "novel_text": "风吹过旷野。",
                            "characters_in_segment": ["Alice"],
                            "scenes": ["Forest"],
                            "props": ["Sword"],
                            "video_prompt": None,
                        }
                    ]
                )
            },
        )
        pm.update_project(
            "ready",
            lambda p: p.update(
                scenes={"Forest": {"description": "f"}, "Castle": {"description": "c"}},
                props={"Sword": {"description": "s"}},
            ),
        )
        nfd_cafe = unicodedata.normalize("NFD", "Café")

        with build_projects_client(monkeypatch, pm) as client:
            patched = client.patch(
                "/api/v1/projects/ready/segments/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "novel_text": "风停了。",
                    "characters_in_segment": [" Bob ", f" {nfd_cafe} "],
                    "scenes": [" Castle "],
                    "props": [],
                    "transition_to_next": "fade",
                    "note": "备注",
                },
            )
            assert patched.status_code == 200
            seg = pm.load_script("ready", "episode_1.json")["segments"][0]
            assert seg["novel_text"] == "风停了。"
            assert seg["characters_in_segment"] == ["Bob", "Café"]
            assert seg["scenes"] == ["Castle"]
            assert seg["props"] == []
            assert seg["note"] == "备注"
            assert "transition_to_next" not in seg

            untouched = client.patch(
                "/api/v1/projects/ready/segments/E1S01",
                json={"script_file": "episode_1.json", "duration_seconds": 7},
            )
            assert untouched.status_code == 200
            seg2 = pm.load_script("ready", "episode_1.json")["segments"][0]
            assert seg2["duration_seconds"] == 7
            assert seg2["characters_in_segment"] == ["Bob", "Café"]
            assert seg2["scenes"] == ["Castle"]
            assert seg2["props"] == []

    def test_update_scene_refs_ignores_source_text_and_overview_routes(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        ready_dir = create_real_project(
            pm,
            "ready",
            characters={"Alice": {"description": "a"}, "Café": {"description": "c"}},
            scripts={
                "episode_1.json": _drama_script(
                    [
                        {
                            "scene_id": "E1S01",
                            "duration_seconds": 8,
                            "source_text": "原文。",
                            "characters_in_scene": ["Alice"],
                            "scenes": [],
                            "props": [],
                        }
                    ]
                )
            },
        )
        pm.update_project(
            "ready",
            lambda p: p.update(scenes={"Castle": {"description": "c"}}, props={"Map": {"description": "m"}}),
        )
        (ready_dir / "source" / "novel.txt").write_text("一段正文。", encoding="utf-8")
        create_real_project(pm, "empty-source")
        nfd_cafe = unicodedata.normalize("NFD", "Café")

        with build_projects_client(monkeypatch, pm) as client:
            patched = client.patch(
                "/api/v1/projects/ready/script-scenes/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "updates": {
                        "source_text": "改写的原文",
                        "note": "备注",
                        "characters_in_scene": [f" {nfd_cafe} "],
                        "scenes": [" Castle "],
                        "props": [" Map "],
                    },
                },
            )
            assert patched.status_code == 200
            scene = pm.load_script("ready", "episode_1.json")["scenes"][0]
            assert (scene["source_text"], scene["note"]) == ("原文。", "备注")
            assert scene["characters_in_scene"] == ["Café"]
            assert scene["scenes"] == ["Castle"]
            assert scene["props"] == ["Map"]

            gen_empty = client.post("/api/v1/projects/empty-source/generate-overview")
            assert gen_empty.status_code == 400
            assert "源目录为空" in gen_empty.json()["detail"]

            _patch_text_generator(monkeypatch, create_error=ValueError("未找到可用的 text 供应商"))
            gen_no_provider = client.post("/api/v1/projects/ready/generate-overview")
            assert gen_no_provider.status_code == 400
            assert "配置文本供应商" in gen_no_provider.json()["detail"]

            _patch_text_generator(
                monkeypatch,
                create_error=NoAvailableProviderError("没有设置 text 默认模型", media_type="text"),
            )
            gen_no_default = client.post("/api/v1/projects/ready/generate-overview")
            assert gen_no_default.status_code == 400
            assert gen_no_default.json()["detail"] == zh_errors.MESSAGES["text_default_model_not_set"]

            update_overview = client.patch(
                "/api/v1/projects/ready/overview",
                json={"synopsis": "new synopsis", "genre": "悬疑", "theme": "真相", "world_setting": "古代"},
            )
            assert update_overview.status_code == 200
            assert pm.load_project("ready")["overview"]["synopsis"] == "new synopsis"

    def test_update_segment_allows_unchanged_and_visual_edits_on_legacy_mixed_speech(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        prompt = {
            **_VISUAL["video_prompt"],
            "dialogue": [{"speaker": "Alice", "line": "快走。"}],
        }
        create_real_project(pm, "ready", content_mode="narration")
        _write_raw_script(
            pm,
            "ready",
            "episode_1.json",
            _narration_script(
                [
                    {
                        "segment_id": "E1S01",
                        "duration_seconds": 4,
                        "novel_text": "风吹过旷野。",
                        "video_prompt": prompt,
                        "needs_replan": True,
                    }
                ]
            ),
        )
        with build_projects_client(monkeypatch, pm) as client:
            r1 = client.patch(
                "/api/v1/projects/ready/segments/E1S01",
                json={"script_file": "episode_1.json", "video_prompt": prompt, "note": "保留历史媒体"},
            )
            assert r1.status_code == 200
            assert r1.json()["segment"]["note"] == "保留历史媒体"
            assert r1.json()["segment"]["needs_replan"] is True

            r2 = client.patch(
                "/api/v1/projects/ready/segments/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "video_prompt": {
                        **_VISUAL["video_prompt"],
                        "action": "慢慢转身",
                        "dialogue": [{"speaker": "Alice", "line": "快走。"}],
                    },
                },
            )
            assert r2.status_code == 200
            saved = pm.load_script("ready", "episode_1.json")["segments"][0]
            assert saved["video_prompt"]["action"] == "慢慢转身"
            assert saved["needs_replan"] is True

    def test_update_segment_rejects_drama_script_and_mismatched_episode_422(self, tmp_path, monkeypatch):
        """旁白路由拒绝 drama 剧本（400）及脚本结构校验失败（422），且均不修改磁盘剧本。"""
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready", content_mode="narration")
        drama_raw = {
            "episode": 1,
            "content_mode": "drama",
            "segments": [{"segment_id": "E1S01", "duration_seconds": 4}],
            "scenes": [{"scene_id": "E1S01"}],
        }
        mismatched_raw = _narration_script([{"segment_id": "E1S01", "duration_seconds": 4}], episode=1)
        _write_raw_script(pm, "ready", "drama.json", drama_raw)
        _write_raw_script(pm, "ready", "episode_10.json", mismatched_raw)
        drama_path = pm.get_project_path("ready") / "scripts" / "drama.json"
        ep10_path = pm.get_project_path("ready") / "scripts" / "episode_10.json"
        drama_before = drama_path.read_text(encoding="utf-8")
        ep10_before = ep10_path.read_text(encoding="utf-8")

        with build_projects_client(monkeypatch, pm) as client:
            resp_drama = client.patch(
                "/api/v1/projects/ready/segments/E1S01",
                json={"script_file": "drama.json", "duration_seconds": 7},
            )
            assert resp_drama.status_code == 400
            assert drama_path.read_text(encoding="utf-8") == drama_before

            resp_422 = client.patch(
                "/api/v1/projects/ready/segments/E1S01",
                json={"script_file": "episode_10.json", "duration_seconds": 7},
            )
            assert resp_422.status_code == 422
            assert resp_422.json()["detail"]["success"] is False
            assert ep10_path.read_text(encoding="utf-8") == ep10_before

    def test_update_scene_legacy_mixed_utterances_and_prompt_rejection(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        mixed_utterances = [
            {"kind": "dialogue", "speaker": "Alice", "text": "你来了。"},
            {"kind": "voiceover", "speaker": None, "text": "命运就此转向。"},
        ]
        original_prompt = deepcopy(_VISUAL["video_prompt"])
        create_real_project(pm, "ready", characters={"Alice": {"description": "a"}})
        _write_raw_script(
            pm,
            "ready",
            "episode_1.json",
            _drama_script(
                [
                    {"scene_id": "E1S01", "duration_seconds": 8, "utterances": mixed_utterances},
                    {
                        "scene_id": "E1S02",
                        "duration_seconds": 8,
                        "video_prompt": original_prompt,
                        "voiceover": ["命运就此转向。"],
                    },
                ]
            ),
        )
        with build_projects_client(monkeypatch, pm) as client:
            ok = client.patch(
                "/api/v1/projects/ready/script-scenes/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "updates": {"utterances": mixed_utterances, "note": "保留历史媒体"},
                },
            )
            assert ok.status_code == 200
            assert pm.load_script("ready", "episode_1.json")["scenes"][0]["note"] == "保留历史媒体"

            rejected = client.patch(
                "/api/v1/projects/ready/script-scenes/E1S02",
                json={
                    "script_file": "episode_1.json",
                    "updates": {
                        "video_prompt": {
                            **original_prompt,
                            "dialogue": [{"speaker": "Alice", "line": "跟紧我。"}],
                        }
                    },
                },
            )
            assert rejected.status_code == 409
            detail = rejected.json()["detail"]
            assert detail["problems"][0]["code"] == "mixed_speech"
            assert detail["problems"][0]["locations"] == [
                {"path": ["video_prompt", "dialogue", 0, "line"], "line": None},
                {"path": ["voiceover", 0], "line": None},
            ]
            assert pm.load_script("ready", "episode_1.json")["scenes"][1]["video_prompt"] == original_prompt

    def test_update_shot_whitelist_legacy_speech_and_rejections(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            scripts={"episode_1.json": _drama_script([{"scene_id": "001", "duration_seconds": 8}])},
        )
        ad_script = _ad_script(["E1S01", "E1S02"])
        ad_script["shots"][1]["video_prompt"] = {
            **_VISUAL["video_prompt"],
            "dialogue": [{"speaker": "Alice", "line": "快走。"}],
        }
        ad_script["shots"][1]["needs_replan"] = True
        create_real_project(pm, "ad-ready", content_mode="ad", target_duration=60)
        pm.update_project("ad-ready", lambda p: p.update(products={"速干杯": {"description": "杯子"}}))
        _write_raw_script(pm, "ad-ready", "episode_1.json", ad_script)

        with build_projects_client(monkeypatch, pm) as client:
            patched = client.patch(
                "/api/v1/projects/ad-ready/script-shots/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "updates": {
                        "voiceover_text": "新口播",
                        "section": "demo",
                        "duration_seconds": 6,
                        "products_in_shot": ["速干杯"],
                        "shot_id": "E1S99",
                        "generated_assets": {"status": "completed"},
                        "note": "备注",
                    },
                },
            )
            assert patched.status_code == 200
            saved0 = pm.load_script("ad-ready", "episode_1.json")["shots"][0]
            assert saved0["shot_id"] == "E1S01"
            assert "generated_assets" not in saved0
            assert saved0["voiceover_text"] == "新口播"
            assert saved0["section"] == "demo"
            assert saved0["duration_seconds"] == 6
            assert saved0["products_in_shot"] == ["速干杯"]
            assert saved0["note"] == "备注"

            legacy_ok = client.patch(
                "/api/v1/projects/ad-ready/script-shots/E1S02",
                json={
                    "script_file": "episode_1.json",
                    "updates": {
                        "voiceover_text": "口播 E1S02",
                        "note": "保留历史媒体",
                        "video_prompt": {
                            **_VISUAL["video_prompt"],
                            "action": "慢慢转身",
                            "dialogue": [{"speaker": "Alice", "line": "快走。"}],
                        },
                    },
                },
            )
            assert legacy_ok.status_code == 200
            saved1 = pm.load_script("ad-ready", "episode_1.json")["shots"][1]
            assert saved1["note"] == "保留历史媒体"
            assert saved1["video_prompt"]["action"] == "慢慢转身"
            assert saved1["needs_replan"] is True

            before_drama = pm.load_script("ready", "episode_1.json")
            before_ad = pm.load_script("ad-ready", "episode_1.json")
            assert (
                client.patch(
                    "/api/v1/projects/ready/script-shots/001",
                    json={"script_file": "episode_1.json", "updates": {"voiceover_text": "x"}},
                ).status_code
                == 400
            )
            assert (
                client.patch(
                    "/api/v1/projects/ad-ready/script-shots/E1S99",
                    json={"script_file": "episode_1.json", "updates": {"voiceover_text": "x"}},
                ).status_code
                == 404
            )
            assert pm.load_script("ready", "episode_1.json") == before_drama
            assert pm.load_script("ad-ready", "episode_1.json") == before_ad

    @pytest.mark.parametrize(
        ("corrupted", "target_id"),
        [
            ({"content_mode": "ad", "shots": "oops"}, "E1S01"),
            ({"content_mode": "ad", "shots": [{"shot_id": "a"}, 42]}, "a"),
            ({"content_mode": "ad", "shots": [{"shot_id": 7}]}, "E1S01"),
            ({"content_mode": "ad", "shots": [{"shot_id": "a"}, {"shot_id": "a"}]}, "a"),
        ],
    )
    def test_corrupted_shots_shape_fails_loud_not_silently_wiped(
        self, tmp_path, monkeypatch, corrupted: dict, target_id: str
    ):
        """shots 非列表 / 含非对象元素 / 身份键缺失或重复时 PATCH 返回 422 且磁盘剧本不变。"""
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ad-ready", content_mode="ad", target_duration=60)
        _write_raw_script(pm, "ad-ready", "episode_1.json", corrupted)
        script_path = pm.get_project_path("ad-ready") / "scripts" / "episode_1.json"
        before_text = script_path.read_text(encoding="utf-8")

        with build_projects_client(monkeypatch, pm) as client:
            resp = client.patch(
                f"/api/v1/projects/ad-ready/script-shots/{target_id}",
                json={"script_file": "episode_1.json", "updates": {"voiceover_text": "x"}},
            )
            assert resp.status_code == 422
        assert script_path.read_text(encoding="utf-8") == before_text

    @pytest.mark.parametrize(
        ("method", "project_name", "endpoint", "body"),
        [
            (
                "patch",
                "ready",
                "/api/v1/projects/ready/script-scenes/001",
                {"script_file": "episode_1.json", "updates": {}},
            ),
            (
                "patch",
                "ad-ready",
                "/api/v1/projects/ad-ready/script-shots/E1S01",
                {"script_file": "episode_1.json", "updates": {}},
            ),
            (
                "post",
                "ad-ready",
                "/api/v1/projects/ad-ready/script-items/E1S01/move",
                {"script_file": "episode_1.json", "after_id": None},
            ),
            (
                "patch",
                "ready",
                "/api/v1/projects/ready/segments/E1S01",
                {"script_file": "episode_2.json"},
            ),
            (
                "patch",
                "ready",
                "/api/v1/projects/ready/episodes/1",
                {"title": "新集名"},
            ),
            (
                "post",
                "ad-ready",
                "/api/v1/projects/ad-ready/script-items",
                {"script_file": "episode_1.json", "after_id": "E1S01"},
            ),
            (
                "delete",
                "ad-ready",
                "/api/v1/projects/ad-ready/script-items/E1S01?script_file=episode_1.json",
                None,
            ),
        ],
    )
    def test_script_edit_routes_refuse_on_a_migration_blocked_project(
        self, tmp_path, monkeypatch, method: str, project_name: str, endpoint: str, body: dict | None
    ):
        pm = ProjectManager(tmp_path)
        ready_dir = create_real_project(
            pm,
            "ready",
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
            scripts={
                "episode_1.json": _drama_script([{"scene_id": "001", "duration_seconds": 8}]),
                "episode_2.json": _narration_script([{"segment_id": "E1S01", "duration_seconds": 4}], episode=2),
            },
        )
        ad_dir = create_real_project(
            pm,
            "ad-ready",
            content_mode="ad",
            target_duration=60,
            scripts={"episode_1.json": _ad_script(["E1S01"])},
        )
        target_dir = ready_dir if project_name == "ready" else ad_dir
        before_project = (target_dir / "project.json").read_text(encoding="utf-8")
        before_scripts = {p.name: p.read_text(encoding="utf-8") for p in (target_dir / "scripts").glob("*.json")}
        record_migration_failure(target_dir, ValueError("坏数据"), schema_version=7)

        with build_projects_client(monkeypatch, pm) as client:
            response = client.request(method.upper(), endpoint, json=body)

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert project_name in detail
        assert "坏数据" in detail
        assert (target_dir / "project.json").read_text(encoding="utf-8") == before_project
        assert {
            p.name: p.read_text(encoding="utf-8") for p in (target_dir / "scripts").glob("*.json")
        } == before_scripts

    @pytest.mark.parametrize(
        ("project_name", "content_mode", "script_file", "endpoint", "script", "request_body"),
        [
            (
                "ready",
                "narration",
                "episode_1.json",
                "/api/v1/projects/ready/segments/E1S01",
                _narration_script([{"segment_id": "E1S01", "duration_seconds": 4, "novel_text": "风吹过旷野。"}]),
                {"video_prompt": {**_VISUAL["video_prompt"], "dialogue": [{"speaker": "Alice", "line": "快走。"}]}},
            ),
            (
                "ready",
                "drama",
                "episode_1.json",
                "/api/v1/projects/ready/script-scenes/E1S01",
                _drama_script([{"scene_id": "E1S01", "duration_seconds": 4, "utterances": []}]),
                {
                    "updates": {
                        "utterances": [
                            {"kind": "dialogue", "speaker": "Alice", "text": "快走。"},
                            {"kind": "voiceover", "speaker": None, "text": "风吹过旷野。"},
                        ]
                    }
                },
            ),
            (
                "ad-ready",
                "ad",
                "episode_1.json",
                "/api/v1/projects/ad-ready/script-shots/E1S01",
                _ad_script(["E1S01"]),
                {
                    "updates": {
                        "video_prompt": {
                            **_VISUAL["video_prompt"],
                            "dialogue": [{"speaker": "Alice", "line": "快走。"}],
                        }
                    }
                },
            ),
        ],
    )
    def test_three_storyboard_web_manual_edits_atomically_reject_mixed_speech_on_save(
        self,
        tmp_path,
        monkeypatch,
        project_name: str,
        content_mode: str,
        script_file: str,
        endpoint: str,
        script: dict,
        request_body: dict,
    ):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, project_name, content_mode=content_mode, scripts={script_file: script})
        before = pm.load_script(project_name, script_file)

        with build_projects_client(monkeypatch, pm) as client:
            response = client.patch(endpoint, json={"script_file": script_file, **request_body})

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["success"] is False
        problem = detail["problems"][0]
        assert problem["code"] == "mixed_speech"
        assert problem["operation_index"] == 0
        assert problem["reason"] == "character_and_narrator_mixed"
        assert problem["next_action"] == "replan_unit"
        assert pm.load_script(project_name, script_file) == before


class TestScriptItemInsertAndRemove:
    """时间线手动新增 / 移除 / 移动分镜：专用路由按当前 revision 走真实批量编辑。"""

    @staticmethod
    def _client(tmp_path, monkeypatch, content_mode: str):
        pm = ProjectManager(str(tmp_path))
        items_key, id_field, content = _ITEM_SHAPES[content_mode]
        create_real_project(
            pm,
            "demo",
            title="Demo",
            content_mode=content_mode,
            scripts={
                "episode_1.json": {
                    "episode": 1,
                    "title": "第一集",
                    "content_mode": content_mode,
                    items_key: [
                        {id_field: item_id, "duration_seconds": 6, **content, **_VISUAL, "generated_assets": {}}
                        for item_id in ("E1S01", "E1S02")
                    ],
                }
            },
        )
        return pm, build_projects_client(monkeypatch, pm)

    @pytest.mark.parametrize("content_mode", ["narration", "drama", "ad"])
    def test_insert_after_adds_a_pending_blank_item_right_after_the_anchor(
        self, tmp_path, monkeypatch, content_mode: str
    ):
        pm, client = self._client(tmp_path, monkeypatch, content_mode)
        items_key, id_field, _content = _ITEM_SHAPES[content_mode]
        body = {"script_file": "episode_1.json", "after_id": "E1S01"}
        if content_mode == "narration":
            body["novel_text"] = "风停了。"

        with client:
            response = client.post("/api/v1/projects/demo/script-items", json=body)

        assert response.status_code == 200, response.json()
        inserted = response.json()["item"]
        assert inserted[id_field] == "E1S03"
        assert inserted["pending_authoring"] is True
        saved = pm.load_script("demo", "episode_1.json")[items_key]
        assert [entry[id_field] for entry in saved] == ["E1S01", "E1S03", "E1S02"]
        assert saved[1]["image_prompt"] is None
        assert saved[1]["video_prompt"] is None
        if content_mode == "narration":
            assert saved[1]["novel_text"] == "风停了。"

    @pytest.mark.parametrize("novel_text", [None, "   "])
    def test_narration_insert_requires_narration_text(self, tmp_path, monkeypatch, novel_text):
        pm, client = self._client(tmp_path, monkeypatch, "narration")
        before = pm.load_script("demo", "episode_1.json")

        with client:
            response = client.post(
                "/api/v1/projects/demo/script-items",
                json={"script_file": "episode_1.json", "after_id": "E1S01", "novel_text": novel_text},
            )

        assert response.status_code == 422
        assert pm.load_script("demo", "episode_1.json") == before

    @pytest.mark.parametrize("content_mode", ["narration", "drama", "ad"])
    def test_remove_drops_the_item_from_the_formal_script(self, tmp_path, monkeypatch, content_mode: str):
        pm, client = self._client(tmp_path, monkeypatch, content_mode)
        items_key, id_field, _content = _ITEM_SHAPES[content_mode]

        with client:
            response = client.delete("/api/v1/projects/demo/script-items/E1S01?script_file=episode_1.json")
            missing = client.delete("/api/v1/projects/demo/script-items/E1S09?script_file=episode_1.json")

        assert response.status_code == 200, response.json()
        assert response.json()["edit_result"]["affected_ids"] == ["E1S01"]
        assert [entry[id_field] for entry in pm.load_script("demo", "episode_1.json")[items_key]] == ["E1S02"]
        assert missing.status_code == 404

    @pytest.mark.parametrize(
        ("content_mode", "item_id", "after_id"),
        [("narration", "E1S02", None), ("drama", "E1S01", "E1S02"), ("ad", "E1S02", None)],
    )
    def test_move_reorders_the_formal_script(
        self, tmp_path, monkeypatch, content_mode: str, item_id: str, after_id: str | None
    ):
        pm, client = self._client(tmp_path, monkeypatch, content_mode)
        items_key, id_field, _content = _ITEM_SHAPES[content_mode]

        with client:
            response = client.post(
                f"/api/v1/projects/demo/script-items/{item_id}/move",
                json={"script_file": "episode_1.json", "after_id": after_id},
            )

        assert response.status_code == 200, response.json()
        assert [entry[id_field] for entry in pm.load_script("demo", "episode_1.json")[items_key]] == [
            "E1S02",
            "E1S01",
        ]

    @pytest.mark.parametrize(
        ("item_id", "after_id", "status"), [("E1S09", None, 404), ("E1S01", "E1S09", 404), ("E1S01", "E1S01", 422)]
    )
    def test_move_with_an_unknown_or_self_anchor_writes_nothing(
        self, tmp_path, monkeypatch, item_id: str, after_id: str, status: int
    ):
        pm, client = self._client(tmp_path, monkeypatch, "drama")
        before = pm.load_script("demo", "episode_1.json")

        with client:
            response = client.post(
                f"/api/v1/projects/demo/script-items/{item_id}/move",
                json={"script_file": "episode_1.json", "after_id": after_id},
            )

        assert response.status_code == status
        assert pm.load_script("demo", "episode_1.json") == before

    @pytest.mark.parametrize("content_mode", ["narration", "drama", "ad"])
    def test_removing_the_only_item_leaves_a_legal_empty_script(self, tmp_path, monkeypatch, content_mode: str):
        pm, client = self._client(tmp_path, monkeypatch, content_mode)
        items_key, _id_field, _content = _ITEM_SHAPES[content_mode]
        with pm.locked_script("demo", "episode_1.json") as script:
            del script[items_key][1]

        with client:
            response = client.delete(
                "/api/v1/projects/demo/script-items/E1S01?script_file=episode_1.json",
                headers={"Accept-Language": "zh"},
            )

        assert response.status_code == 200, response.json()
        assert response.json()["edit_result"]["affected_ids"] == ["E1S01"]
        assert pm.load_script("demo", "episode_1.json")[items_key] == []

    @pytest.mark.parametrize(
        ("method", "endpoint", "body"),
        [
            ("post", "/api/v1/projects/demo/script-items", {"script_file": "episode_1.json", "after_id": "E1S01"}),
            ("delete", "/api/v1/projects/demo/script-items/E1S01?script_file=episode_1.json", None),
        ],
    )
    def test_concurrent_write_returns_revision_conflict_instead_of_overwriting(
        self, tmp_path, monkeypatch, method: str, endpoint: str, body
    ):
        """路由读到剧本之后、编辑提交之前，另一个写入方插入了同 id 分镜并改了相邻分镜。"""
        pm, client = self._client(tmp_path, monkeypatch, "ad")
        script_path = pm.get_project_path("demo") / "scripts" / "episode_1.json"
        real_json_load = json.load

        writes: list[str] = []

        def load_then_concurrent_write(fp, *args, **kwargs):
            data = real_json_load(fp, *args, **kwargs)
            if str(getattr(fp, "name", "")) == str(script_path) and not writes:
                writes.append(script_path.name)
                with pm.locked_script("demo", "episode_1.json") as locked:
                    locked["shots"][1]["voiceover_text"] = "并发写入。"
                    locked["shots"].append({**deepcopy(locked["shots"][1]), "shot_id": "E1S03"})
            return data

        monkeypatch.setattr("lib.project.script_store.json.load", load_then_concurrent_write)

        with client:
            response = client.request(method.upper(), endpoint, json=body)

        assert response.status_code == 409
        assert response.json()["detail"]["problems"][0]["code"] == "revision_conflict"
        shots = pm.load_script("demo", "episode_1.json")["shots"]
        assert [shot["shot_id"] for shot in shots] == ["E1S01", "E1S02", "E1S03"]
        assert shots[1]["voiceover_text"] == "并发写入。"

    def test_reference_video_units_are_not_handled_by_storyboard_item_routes(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        script = {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "video_units": [{"unit_id": "E1U1", "text": "风吹过旷野。"}],
        }
        create_real_project(pm, "ready", content_mode="narration", generation_mode="reference_video")
        _write_raw_script(pm, "ready", "episode_1.json", script)
        script_path = pm.get_project_path("ready") / "scripts" / "episode_1.json"
        before_text = script_path.read_text(encoding="utf-8")

        with build_projects_client(monkeypatch, pm) as client:
            inserted = client.post(
                "/api/v1/projects/ready/script-items", json={"script_file": "episode_1.json", "after_id": "E1U1"}
            )
            removed = client.delete("/api/v1/projects/ready/script-items/E1U1?script_file=episode_1.json")

        assert inserted.status_code == 400
        assert removed.status_code == 400
        assert script_path.read_text(encoding="utf-8") == before_text
