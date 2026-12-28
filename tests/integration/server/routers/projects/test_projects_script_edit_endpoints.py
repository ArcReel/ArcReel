"""Tests for projects_script_edit_endpoints."""

import json
import unicodedata
from copy import deepcopy

import pytest

from lib.i18n.zh import errors as zh_errors
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import record_migration_failure
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

_VISUAL = {
    "image_prompt": "荒野",
    "video_prompt": "转身",
}

_ITEM_SHAPES = {
    "narration": ("segments", "segment_id", {"novel_text": "风吹过旷野。", "characters_in_segment": []}),
    "drama": (
        "scenes",
        "scene_id",
        {"characters_in_scene": [], "voiceover": "风吹过旷野。"},
    ),
    "ad": ("shots", "shot_id", {"section": "hook", "voiceover_text": "轻装出发。"}),
}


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
                    "base_revision": 1,
                    "script_file": "episode_1.json",
                    "novel_text": "风停了。",
                    "characters_in_segment": [" Bob ", f" {nfd_cafe} "],
                    "scenes": [" Castle "],
                    "props": [],
                    "transition_to_next": "fade",
                    "note": "备注",
                    "image_model": "custom-1/art",
                    "image_resolution": "2K",
                    "video_resolution": "1080p",
                    "video_model": "custom-2/movie",
                },
            )
            assert patched.status_code == 200
            seg = pm.load_script("ready", "episode_1.json")["segments"][0]
            assert seg["novel_text"] == "风停了。"
            assert seg["characters_in_segment"] == ["Bob", "Café"]
            assert seg["scenes"] == ["Castle"]
            assert seg["props"] == []
            assert seg["note"] == "备注"
            assert seg["image_model"] == "custom-1/art"
            assert seg["image_resolution"] == "2K"
            assert seg["video_resolution"] == "1080p"
            assert "transition_to_next" not in seg

            untouched = client.patch(
                "/api/v1/projects/ready/segments/E1S01",
                json={
                    "base_revision": 2,
                    "script_file": "episode_1.json",
                    "duration_seconds": 7,
                    "image_model": None,
                    "image_resolution": None,
                },
            )
            assert untouched.status_code == 200
            seg2 = pm.load_script("ready", "episode_1.json")["segments"][0]
            assert seg2["duration_seconds"] == 7
            assert seg2.get("image_model") is None
            assert seg2.get("image_resolution") is None
            assert seg2["video_model"] == "custom-2/movie"
            assert seg2["characters_in_segment"] == ["Bob", "Café"]
            assert seg2["scenes"] == ["Castle"]
            assert seg2["props"] == []

    def test_update_scene_refs_saves_source_text_and_story_setting(self, tmp_path, monkeypatch):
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
        pm.update_project("ready", lambda p: p.update(whole_source_files=[{"source_file": "source/novel.txt"}]))
        (ready_dir / "source" / "novel.txt").write_text("一段正文。", encoding="utf-8")
        nfd_cafe = unicodedata.normalize("NFD", "Café")

        with build_projects_client(monkeypatch, pm) as client:
            patched = client.patch(
                "/api/v1/projects/ready/script-scenes/E1S01",
                json={
                    "base_revision": 1,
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
            assert (scene["source_text"], scene["note"]) == ("改写的原文", "备注")
            assert scene["characters_in_scene"] == ["Café"]
            assert "Map" not in pm.load_project("ready")["characters"]
            assert scene["scenes"] == ["Castle"]
            assert scene["props"] == ["Map"]

            overview_url = "/api/v1/projects/ready/overview"
            saved = client.patch(
                overview_url, json={"synopsis": "new synopsis", "genre": "悬疑", "base": {"synopsis": "", "genre": ""}}
            )
            assert saved.status_code == 200
            assert saved.json()["updated_at"] == pm.load_project("ready")["metadata"]["updated_at"]
            # 另一窗口按旧原值改同一字段：整体拒绝，已保存的值与未提交的字段都不变。
            stale = client.patch(
                overview_url,
                json={"synopsis": "stale", "world_setting": "古代", "base": {"synopsis": "", "world_setting": ""}},
            )
            assert stale.status_code == 409
            assert stale.json()["detail"] == zh_errors.MESSAGES["overview_changed_elsewhere"]
            assert pm.load_project("ready")["overview"] == {"synopsis": "new synopsis", "genre": "悬疑"}
            assert client.patch(overview_url, json={"theme": "真相"}).status_code == 422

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
                json={"base_revision": 1, "script_file": "drama.json", "duration_seconds": 7},
            )
            assert resp_drama.status_code == 400
            assert drama_path.read_text(encoding="utf-8") == drama_before

            resp_422 = client.patch(
                "/api/v1/projects/ready/segments/E1S01",
                json={"base_revision": 1, "script_file": "episode_10.json", "duration_seconds": 7},
            )
            assert resp_422.status_code == 422
            assert resp_422.json()["detail"]["success"] is False
            assert ep10_path.read_text(encoding="utf-8") == ep10_before

    def test_update_scene_preserves_legacy_mixed_speech_on_non_speech_edit_and_rejects_object_prompt(
        self, tmp_path, monkeypatch
    ):
        pm = ProjectManager(tmp_path)
        original_prompt = deepcopy(_VISUAL["video_prompt"])
        create_real_project(pm, "ready", characters={"Alice": {"description": "a"}})
        _write_raw_script(
            pm,
            "ready",
            "episode_1.json",
            _drama_script(
                [
                    {
                        "scene_id": "E1S01",
                        "duration_seconds": 8,
                        "video_prompt": '转身 <say who="Alice">你来了。</say>',
                        "voiceover": "命运就此转向。",
                        "needs_replan": True,
                    },
                    {
                        "scene_id": "E1S02",
                        "duration_seconds": 8,
                        "video_prompt": original_prompt,
                        "voiceover": "",
                    },
                ]
            ),
        )
        with build_projects_client(monkeypatch, pm) as client:
            ok = client.patch(
                "/api/v1/projects/ready/script-scenes/E1S01",
                json={
                    "base_revision": 1,
                    "script_file": "episode_1.json",
                    "updates": {
                        "utterances": [{"kind": "dialogue", "speaker": "Alice", "text": "忽略旧字段"}],
                        "note": "保留历史媒体",
                    },
                },
            )
            assert ok.status_code == 200
            assert "mixed_speech" in {w["code"] for w in ok.json()["edit_result"]["warnings"]}
            saved_scene = pm.load_script("ready", "episode_1.json")["scenes"][0]
            assert saved_scene["note"] == "保留历史媒体"
            assert saved_scene["needs_replan"] is True
            assert "utterances" not in saved_scene

            rejected = client.patch(
                "/api/v1/projects/ready/script-scenes/E1S02",
                json={
                    "base_revision": 2,
                    "script_file": "episode_1.json",
                    "updates": {
                        "video_prompt": {
                            "action": "转身",
                            "dialogue": [{"speaker": "Alice", "line": "跟紧我。"}],
                        }
                    },
                },
            )
            assert rejected.status_code == 422
            assert pm.load_script("ready", "episode_1.json")["scenes"][1]["video_prompt"] == original_prompt

    def test_update_shot_whitelist_legacy_speech_and_rejections(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            scripts={"episode_1.json": _drama_script([{"scene_id": "001", "duration_seconds": 8}])},
        )
        ad_script = _ad_script(["E1S01", "E1S02"])
        ad_script["shots"][1]["video_prompt"] = '转身 <say who="Alice">快走。</say>'
        ad_script["shots"][1]["needs_replan"] = True
        create_real_project(pm, "ad-ready", content_mode="ad", target_duration=60)
        pm.update_project("ad-ready", lambda p: p.update(products={"速干杯": {"description": "杯子"}}))
        pm.add_character("ad-ready", "Alice", "主角")
        _write_raw_script(pm, "ad-ready", "episode_1.json", ad_script)

        with build_projects_client(monkeypatch, pm) as client:
            patched = client.patch(
                "/api/v1/projects/ad-ready/script-shots/E1S01",
                json={
                    "base_revision": 1,
                    "script_file": "episode_1.json",
                    "updates": {
                        "voiceover_text": "新口播",
                        "section": "demo",
                        "duration_seconds": 6,
                        "products_in_shot": ["速干杯"],
                        "shot_id": "E1S99",
                        "generated_assets": {"status": "completed"},
                        "utterances": [{"kind": "dialogue", "speaker": "Alice", "text": "忽略旧字段"}],
                        "note": "备注",
                    },
                },
            )
            assert patched.status_code == 200
            saved0 = pm.load_script("ad-ready", "episode_1.json")["shots"][0]
            assert saved0["shot_id"] == "E1S01"
            assert "generated_assets" not in saved0
            assert "utterances" not in saved0
            assert saved0["voiceover_text"] == "新口播"
            assert saved0["section"] == "demo"
            assert saved0["duration_seconds"] == 6
            assert saved0["products_in_shot"] == ["速干杯"]
            assert saved0["note"] == "备注"

            legacy_ok = client.patch(
                "/api/v1/projects/ad-ready/script-shots/E1S02",
                json={
                    "base_revision": 2,
                    "script_file": "episode_1.json",
                    "updates": {
                        "utterances": [{"kind": "dialogue", "speaker": "Alice", "text": "忽略旧字段"}],
                        "note": "保留历史媒体",
                        "duration_seconds": 5,
                    },
                },
            )
            assert legacy_ok.status_code == 200
            assert "mixed_speech" in {w["code"] for w in legacy_ok.json()["edit_result"]["warnings"]}
            saved1 = pm.load_script("ad-ready", "episode_1.json")["shots"][1]
            assert saved1["note"] == "保留历史媒体"
            assert saved1["duration_seconds"] == 5
            assert saved1["video_prompt"] == '转身 <say who="Alice">快走。</say>'
            assert saved1["needs_replan"] is True
            assert "utterances" not in saved1

            before_drama = pm.load_script("ready", "episode_1.json")
            before_ad = pm.load_script("ad-ready", "episode_1.json")
            assert (
                client.patch(
                    "/api/v1/projects/ready/script-shots/001",
                    json={"base_revision": 1, "script_file": "episode_1.json", "updates": {"voiceover_text": "x"}},
                ).status_code
                == 400
            )
            assert (
                client.patch(
                    "/api/v1/projects/ad-ready/script-shots/E1S99",
                    json={"base_revision": 3, "script_file": "episode_1.json", "updates": {"voiceover_text": "x"}},
                ).status_code
                == 404
            )
            assert pm.load_script("ready", "episode_1.json") == before_drama
            assert pm.load_script("ad-ready", "episode_1.json") == before_ad

    @pytest.mark.parametrize(
        ("method", "project_name", "endpoint", "body"),
        [
            (
                "patch",
                "ready",
                "/api/v1/projects/ready/script-scenes/001",
                {"base_revision": 1, "script_file": "episode_1.json", "updates": {}},
            ),
            (
                "patch",
                "ad-ready",
                "/api/v1/projects/ad-ready/script-shots/E1S01",
                {"base_revision": 1, "script_file": "episode_1.json", "updates": {}},
            ),
            (
                "post",
                "ad-ready",
                "/api/v1/projects/ad-ready/script-items/E1S01/move",
                {"base_revision": 1, "script_file": "episode_1.json", "after_id": None},
            ),
            (
                "patch",
                "ready",
                "/api/v1/projects/ready/segments/E1S01",
                {"base_revision": 1, "script_file": "episode_2.json"},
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
                {"base_revision": 1, "script_file": "episode_1.json", "after_id": "E1S01"},
            ),
            (
                "delete",
                "ad-ready",
                "/api/v1/projects/ad-ready/script-items/E1S01?script_file=episode_1.json&base_revision=1",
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
        ("project_name", "content_mode", "script_file", "endpoint", "script", "character_body", "mixed_body"),
        [
            (
                "ready",
                "narration",
                "episode_1.json",
                "/api/v1/projects/ready/segments/E1S01",
                _narration_script([{"segment_id": "E1S01", "duration_seconds": 4, "novel_text": "风吹过旷野。"}]),
                None,
                {"novel_text": "风吹过旷野。", "video_prompt": '转身 <say who="Alice">快走。</say>'},
            ),
            (
                "ready",
                "drama",
                "episode_1.json",
                "/api/v1/projects/ready/script-scenes/E1S01",
                _drama_script([{"scene_id": "E1S01", "duration_seconds": 4, "voiceover": ""}]),
                {"updates": {"voiceover": "", "video_prompt": '转身 <say who="Alice">快走。</say>'}},
                {"updates": {"voiceover": "风吹过旷野。", "video_prompt": '转身 <say who="Alice">快走。</say>'}},
            ),
            (
                "ad-ready",
                "ad",
                "episode_1.json",
                "/api/v1/projects/ad-ready/script-shots/E1S01",
                _ad_script(["E1S01"]),
                {"updates": {"voiceover_text": "", "video_prompt": '转身 <say who="Alice">快走。</say>'}},
                {"updates": {"voiceover_text": "口播 E1S01", "video_prompt": '转身 <say who="Alice">快走。</say>'}},
            ),
        ],
    )
    def test_web_edits_require_registered_speaker_and_reject_authored_mixed_speech(
        self,
        tmp_path,
        monkeypatch,
        project_name: str,
        content_mode: str,
        script_file: str,
        endpoint: str,
        script: dict,
        character_body: dict | None,
        mixed_body: dict,
    ):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, project_name, content_mode=content_mode, scripts={script_file: script})
        with build_projects_client(monkeypatch, pm) as client:
            first_payload = character_body if character_body is not None else mixed_body
            rejected = client.patch(endpoint, json={"base_revision": 1, "script_file": script_file, **first_payload})
            assert rejected.status_code == 400
            assert "Alice" in rejected.text
            assert "Alice" not in pm.load_project(project_name).get("characters", {})
            pm.add_character(project_name, "Alice", "主角")
            next_revision = 1
            if character_body is not None:
                accepted = client.patch(
                    endpoint,
                    json={"base_revision": next_revision, "script_file": script_file, **character_body},
                )
                assert accepted.status_code == 200
                next_revision = 2
            mixed_rejected = client.patch(
                endpoint,
                json={"base_revision": next_revision, "script_file": script_file, **mixed_body},
            )
        assert mixed_rejected.status_code == 422
        assert mixed_rejected.json()["detail"]["problems"][0]["code"] == "mixed_speech"
        assert "Alice" in pm.load_project(project_name)["characters"]


class TestScriptItemInsertAndRemove:
    """时间线手动新增 / 移除 / 移动分镜：专用路由按当前 revision 走真实批量编辑。"""

    def test_first_shot_in_blank_episode_is_readable_at_the_committed_revision(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "demo", episodes=[{"episode": 1, "title": "第一集"}])
        base = "/api/v1/projects/demo"
        with build_projects_client(monkeypatch, pm) as client:
            blank = client.post(f"{base}/episodes/1/blank-script")
            assert blank.status_code == 200, blank.text
            filename = blank.json()["script_file"]
            inserted = client.post(f"{base}/script-items", json={"base_revision": 1, "script_file": filename})
            assert inserted.status_code == 200, inserted.text
            assert client.post(f"{base}/episodes/1/blank-script").status_code == 409
            saved = client.get(f"{base}/scripts/{filename}").json()
            assert saved["revision"] == inserted.json()["edit_result"]["revision"]
            assert [shot["scene_id"] for shot in saved["script"]["scenes"]] == ["E1S01"]
            [episode] = client.get(f"{base}/workspace", params={"episodes": 1}).json()["summary"]["episodes"]
            assert (episode["episode"], episode["item_count"]) == (1, 1)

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
        body = {"base_revision": 1, "script_file": "episode_1.json", "after_id": "E1S01"}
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
                json={"base_revision": 1, "script_file": "episode_1.json", "after_id": after_id},
            )

        assert response.status_code == status
        assert pm.load_script("demo", "episode_1.json") == before

    @pytest.mark.parametrize(
        ("method", "endpoint", "body"),
        [
            (
                "post",
                "/api/v1/projects/demo/script-items",
                {"base_revision": 1, "script_file": "episode_1.json", "after_id": "E1S01"},
            ),
            ("delete", "/api/v1/projects/demo/script-items/E1S01?script_file=episode_1.json&base_revision=1", None),
        ],
    )
    def test_concurrent_write_returns_revision_conflict_instead_of_overwriting(
        self, tmp_path, monkeypatch, method: str, endpoint: str, body
    ):
        _, client = self._client(tmp_path, monkeypatch, "ad")
        with client:
            changed = client.patch(
                "/api/v1/projects/demo/script-shots/E1S01",
                json={"base_revision": 1, "script_file": "episode_1.json", "updates": {"voiceover_text": "并发写入。"}},
            )
            assert changed.status_code == 200
            response = client.request(method.upper(), endpoint, json=body)
            assert response.status_code == 409
            assert response.json()["detail"]["problems"][0]["code"] == "revision_conflict"
            current = client.get("/api/v1/projects/demo/scripts/episode_1.json").json()
            assert current["revision"] == 2
            assert current["script"]["shots"][0]["voiceover_text"] == "并发写入。"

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
                "/api/v1/projects/ready/script-items",
                json={"base_revision": 1, "script_file": "episode_1.json", "after_id": "E1U1"},
            )
            removed = client.delete(
                "/api/v1/projects/ready/script-items/E1U1?script_file=episode_1.json&base_revision=1"
            )

        assert inserted.status_code == 400
        assert removed.status_code == 400
        assert script_path.read_text(encoding="utf-8") == before_text


def test_whole_source_remains_readable_but_cannot_be_cut_twice(tmp_path, monkeypatch):
    pm = ProjectManager(tmp_path)
    root = create_real_project(pm)
    client = build_projects_client(monkeypatch, pm)
    url = "/api/v1/projects/ready/whole-source"
    assert client.get(url).json() is None
    files = []
    for name, text in (("one", "第一章"), ("two", "第二章")):
        source = f"source/{name}.txt"
        (root / source).write_text(text, encoding="utf-8")
        files.append({"source_file": source, "source_kind": "novel"})
    pm.update_project("ready", lambda project: project.update(whole_source_files=files))
    for text in ("第一章", "第二章"):
        book = client.get(url).json()
        assert book["exhausted"] is False
        assert book["text"] == text
        cut = {"revision": book["revision"], "end": 3}
        assert client.post(f"{url}/cut", json=cut).status_code == 200
    assert client.get(url).json() == {"exhausted": True, "text": "第一章\n\n第二章"}
    assert client.post(f"{url}/cut", json=cut).status_code == 409
