"""Integration tests for project script-edit endpoints against real ProjectManager & ScriptBatchEditor."""

import json
import unicodedata
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import record_migration_failure
from lib.script.script_batch_edit import ScriptBatchEditor
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.projects import projects
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import use_project_manager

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


def _real_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    content_mode: str = "narration",
    scripts: dict[str, dict[str, Any]] | None = None,
    characters: list[str] = (),
    scenes: list[str] = (),
    props: list[str] = (),
    script_reader=None,
    script_writer=None,
) -> tuple[ProjectManager, TestClient]:
    pm = ProjectManager(str(tmp_path), script_reader=script_reader, script_writer=script_writer)
    pm.create_project("demo", content_mode=content_mode)
    pm.create_project_metadata("demo", "Demo", "Anime", content_mode)
    project_path = pm.get_project_path("demo")
    scripts_dir = project_path / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    if scripts is None:
        items_key, id_field, content = _ITEM_SHAPES[content_mode]
        scripts = {
            "episode_1.json": {
                "episode": 1,
                "title": "第一集",
                "content_mode": content_mode,
                items_key: [
                    {id_field: iid, "duration_seconds": 6, **content, **_VISUAL, "generated_assets": {}}
                    for iid in ("E1S01", "E1S02")
                ],
            }
        }
    episodes = []
    for idx, (filename, data) in enumerate(scripts.items(), start=1):
        (scripts_dir / filename).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        episodes.append({"episode": idx, "script_file": f"scripts/{filename}"})
    pm.update_project("demo", lambda p: p.update(episodes=episodes))
    for name in characters:
        pm.add_character("demo", name, name)
    for name in scenes:
        pm.add_project_scene("demo", name, name)
    for name in props:
        pm.add_prop("demo", name, name)

    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[projects.get_script_batch_editor_factory] = lambda: (
        lambda manager=None: ScriptBatchEditor(manager or pm)
    )
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(projects.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return pm, TestClient(app, raise_server_exceptions=False)


class TestScriptPatchEndpoints:
    def test_narration_segment_patch_refs_nfc_non_whitelisted_and_validation(self, tmp_path, monkeypatch):
        """Narration segment PATCH normalizes NFC refs, updates novel_text, ignores transition, rejects wrong mode & 404."""
        nfd_cafe = unicodedata.normalize("NFD", "Café")
        pm, client = _real_client(
            tmp_path,
            monkeypatch,
            content_mode="narration",
            characters=["Alice", "Bob", "Café"],
            scenes=["Forest", "Castle"],
            props=["Sword"],
            scripts={
                "episode_1.json": {
                    "episode": 1,
                    "title": "第一集",
                    "content_mode": "narration",
                    "segments": [
                        {
                            "segment_id": "E1S01",
                            "duration_seconds": 4,
                            "novel_text": "风吹过旷野。",
                            "characters_in_segment": ["Alice"],
                            "scenes": ["Forest"],
                            "props": ["Sword"],
                            **_VISUAL,
                        }
                    ],
                },
                "drama.json": {
                    "episode": 2,
                    "title": "第二集",
                    "content_mode": "drama",
                    "segments": [{"segment_id": "E1S01", "duration_seconds": 4}],
                    "scenes": [{"scene_id": "E1S01"}],
                },
            },
        )
        with client:
            r = client.patch(
                "/api/v1/projects/demo/segments/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "duration_seconds": 8,
                    "segment_break": True,
                    "novel_text": "风停了。",
                    "characters_in_segment": [" Bob ", f" {nfd_cafe} "],
                    "scenes": [" Castle "],
                    "props": [],
                    "transition_to_next": "fade",
                    "note": "备注",
                },
            )
            assert r.status_code == 200, r.text
            seg = r.json()["segment"]
            assert seg["characters_in_segment"] == ["Bob", "Café"]
            assert seg["scenes"] == ["Castle"]
            assert seg["props"] == []
            assert seg["novel_text"] == "风停了。"
            assert seg["note"] == "备注"
            assert "transition_to_next" not in seg

            # Partial update preserves refs
            r2 = client.patch(
                "/api/v1/projects/demo/segments/E1S01", json={"script_file": "episode_1.json", "duration_seconds": 7}
            )
            assert r2.status_code == 200
            assert r2.json()["segment"]["characters_in_segment"] == ["Bob", "Café"]

            # Drama script (even with residual segments) rejected 400; missing segment 404
            assert (
                client.patch(
                    "/api/v1/projects/demo/segments/E1S01", json={"script_file": "drama.json", "duration_seconds": 7}
                ).status_code
                == 400
            )
            assert (
                client.patch(
                    "/api/v1/projects/demo/segments/E9S99",
                    json={"script_file": "episode_1.json", "duration_seconds": 7},
                ).status_code
                == 404
            )

            # Overview manual PATCH
            ov = client.patch(
                "/api/v1/projects/demo/overview",
                json={"synopsis": "new synopsis", "genre": "悬疑", "theme": "真相", "world_setting": "古代"},
            )
            assert ov.status_code == 200
            assert ov.json()["overview"]["synopsis"] == "new synopsis"

        saved = pm.load_script("demo", "episode_1.json")["segments"][0]
        assert saved["novel_text"] == "风停了。"
        assert "transition_to_next" not in saved

    def test_drama_scene_patch_refs_source_text_and_speech_admission(self, tmp_path, monkeypatch):
        """Drama scene PATCH updates refs with NFC, ignores source_text, rejects mixed utterances & legacy prompt mixing, allows unchanged legacy."""
        nfd_cafe = unicodedata.normalize("NFD", "Café")
        pm, client = _real_client(
            tmp_path,
            monkeypatch,
            content_mode="drama",
            characters=["Alice", "Café"],
            scenes=["Castle"],
            props=["Map"],
            scripts={
                "episode_1.json": {
                    "episode": 1,
                    "title": "第一集",
                    "content_mode": "drama",
                    "scenes": [
                        {
                            "scene_id": "E1S01",
                            "duration_seconds": 8,
                            "source_text": "原文。",
                            "characters_in_scene": ["Alice"],
                            "scenes": [],
                            "props": [],
                            "utterances": [],
                            **_VISUAL,
                        },
                        {
                            "scene_id": "E1S02",
                            "duration_seconds": 8,
                            "characters_in_scene": [],
                            **_VISUAL,
                            "voiceover": ["命运就此转向。"],
                        },
                    ],
                }
            },
        )
        with client:
            ok = client.patch(
                "/api/v1/projects/demo/script-scenes/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "updates": {
                        "duration_seconds": 6,
                        "segment_break": True,
                        "characters_in_scene": [f" {nfd_cafe} "],
                        "scenes": [" Castle "],
                        "props": [" Map "],
                        "source_text": "改写的原文",
                        "note": "备注",
                    },
                },
            )
            assert ok.status_code == 200, ok.text
            sc = ok.json()["scene"]
            assert (sc["duration_seconds"], sc["characters_in_scene"], sc["source_text"], sc["note"]) == (
                6,
                ["Café"],
                "原文。",
                "备注",
            )
            assert (
                client.patch(
                    "/api/v1/projects/demo/script-scenes/E9S99", json={"script_file": "episode_1.json", "updates": {}}
                ).status_code
                == 404
            )

            # Atomic mixed utterances rejection
            mixed = [
                {"kind": "dialogue", "speaker": "Alice", "text": "你来了。"},
                {"kind": "voiceover", "speaker": None, "text": "命运就此转向。"},
            ]
            rej = client.patch(
                "/api/v1/projects/demo/script-scenes/E1S01",
                json={"script_file": "episode_1.json", "updates": {"utterances": mixed}},
            )
            assert rej.status_code == 409
            assert rej.json()["detail"]["problems"][0]["code"] == "mixed_speech"
            assert pm.load_script("demo", "episode_1.json")["scenes"][0]["utterances"] == []

            # Legacy prompt edit introducing mixed speech rejected 409
            rej2 = client.patch(
                "/api/v1/projects/demo/script-scenes/E1S02",
                json={
                    "script_file": "episode_1.json",
                    "updates": {
                        "video_prompt": {
                            **_VISUAL["video_prompt"],
                            "dialogue": [{"speaker": "Alice", "line": "跟紧我。"}],
                        }
                    },
                },
            )
            assert rej2.status_code == 409
            assert rej2.json()["detail"]["problems"][0]["code"] == "mixed_speech"
            assert pm.load_script("demo", "episode_1.json")["scenes"][1]["video_prompt"] == _VISUAL["video_prompt"]

        # Unchanged legacy mixed utterances allowed when editing note
        with pm.locked_script("demo", "episode_1.json", validate=False) as s:
            s["scenes"][0]["utterances"] = mixed
        with client:
            legacy_ok = client.patch(
                "/api/v1/projects/demo/script-scenes/E1S01",
                json={"script_file": "episode_1.json", "updates": {"utterances": mixed, "note": "保留历史媒体"}},
            )
            assert legacy_ok.status_code == 200
            assert legacy_ok.json()["scene"]["note"] == "保留历史媒体"

    def test_ad_shot_patch_whitelist_errors_and_corrupted_shots(self, tmp_path, monkeypatch):
        """Ad shot PATCH updates whitelisted fields, ignores non-whitelisted, rejects non-ad & 404, fails loud on corrupted shots."""
        pm, client = _real_client(
            tmp_path,
            monkeypatch,
            content_mode="ad",
            scripts={
                "episode_1.json": {
                    "episode": 1,
                    "title": "第一集",
                    "content_mode": "ad",
                    "shots": [
                        {
                            "shot_id": "E1S01",
                            "section": "hook",
                            "duration_seconds": 4,
                            "voiceover_text": "口播 1",
                            **_VISUAL,
                            "products_in_shot": [],
                        },
                        {
                            "shot_id": "E1S02",
                            "section": "hook",
                            "duration_seconds": 4,
                            "voiceover_text": "口播 2",
                            **_VISUAL,
                            "products_in_shot": [],
                        },
                    ],
                },
                "narration.json": {
                    "episode": 2,
                    "content_mode": "narration",
                    "segments": [{"segment_id": "E1S01", "duration_seconds": 4}],
                },
            },
        )
        with client:
            r = client.patch(
                "/api/v1/projects/demo/script-shots/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "updates": {
                        "voiceover_text": "新口播",
                        "section": "cta",
                        "duration_seconds": 6,
                        "unknown_field": "x",
                    },
                },
            )
            assert r.status_code == 200, r.text
            shot = r.json()["shot"]
            assert (shot["voiceover_text"], shot["section"], shot["duration_seconds"]) == ("新口播", "cta", 6)
            assert "unknown_field" not in shot
            assert (
                client.patch(
                    "/api/v1/projects/demo/script-shots/E1S01",
                    json={"script_file": "narration.json", "updates": {"duration_seconds": 6}},
                ).status_code
                == 400
            )
            assert (
                client.patch(
                    "/api/v1/projects/demo/script-shots/E9S99",
                    json={"script_file": "episode_1.json", "updates": {"duration_seconds": 6}},
                ).status_code
                == 404
            )

            # Corrupted shots container fails loud with exact 422 without wiping
            bad_path = pm.get_project_path("demo") / "scripts" / "episode_1.json"
            for bad_shots, target_id in (
                ("corrupted", "E1S01"),
                ([{"shot_id": "a"}, 42], "a"),
                ([{"shot_id": 7}], "E1S01"),
                ([{"shot_id": "a"}, {"shot_id": "a"}], "a"),
            ):
                bad_raw = json.dumps({"episode": 1, "content_mode": "ad", "shots": bad_shots}, ensure_ascii=False)
                bad_path.write_text(bad_raw, encoding="utf-8")
                bad = client.patch(
                    f"/api/v1/projects/demo/script-shots/{target_id}",
                    json={"script_file": "episode_1.json", "updates": {"duration_seconds": 6}},
                )
                assert bad.status_code == 422
                assert bad_path.read_text(encoding="utf-8") == bad_raw

    @pytest.mark.parametrize(
        ("content_mode", "endpoint", "script", "request_body"),
        [
            (
                "narration",
                "/api/v1/projects/demo/segments/E1S01",
                {
                    "episode": 1,
                    "content_mode": "narration",
                    "segments": [
                        {"segment_id": "E1S01", "duration_seconds": 4, "novel_text": "风吹过旷野。", "video_prompt": {}}
                    ],
                },
                {"video_prompt": {"dialogue": [{"speaker": "Alice", "line": "快走。"}]}},
            ),
            (
                "drama",
                "/api/v1/projects/demo/script-scenes/E1S01",
                {
                    "episode": 1,
                    "content_mode": "drama",
                    "scenes": [{"scene_id": "E1S01", "duration_seconds": 4, "utterances": []}],
                },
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
                "ad",
                "/api/v1/projects/demo/script-shots/E1S01",
                {
                    "episode": 1,
                    "content_mode": "ad",
                    "shots": [
                        {
                            "shot_id": "E1S01",
                            "duration_seconds": 4,
                            "voiceover_text": "风吹过旷野。",
                            "video_prompt": {},
                        }
                    ],
                },
                {"updates": {"video_prompt": {"dialogue": [{"speaker": "Alice", "line": "快走。"}]}}},
            ),
        ],
    )
    def test_three_storyboard_web_manual_edits_atomically_reject_mixed_speech(
        self, tmp_path, monkeypatch, content_mode, endpoint, script, request_body
    ):
        pm, client = _real_client(tmp_path, monkeypatch, content_mode=content_mode, scripts={"episode_1.json": script})
        before = pm.load_script("demo", "episode_1.json")
        with client:
            response = client.patch(endpoint, json={"script_file": "episode_1.json", **request_body})
        assert response.status_code == 409
        problem = response.json()["detail"]["problems"][0]
        assert problem["code"] == "mixed_speech"
        assert problem["next_action"] == "replan_unit"
        assert pm.load_script("demo", "episode_1.json") == before

    @pytest.mark.parametrize("content_mode", ["narration", "ad"])
    def test_unchanged_and_visual_edit_on_legacy_mixed_speech_allowed(self, tmp_path, monkeypatch, content_mode):
        prompt = {**_VISUAL["video_prompt"], "dialogue": [{"speaker": "Alice", "line": "快走。"}]}
        if content_mode == "narration":
            script = {
                "episode": 1,
                "title": "第一集",
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "duration_seconds": 4,
                        "novel_text": "旁白。",
                        "characters_in_segment": [],
                        **_VISUAL,
                        "video_prompt": prompt,
                        "needs_replan": True,
                    }
                ],
            }
            url = "/api/v1/projects/demo/segments/E1S01"
            body = {"script_file": "episode_1.json", "video_prompt": {**prompt, "action": "慢慢转身"}, "note": "保留"}
            key = "segment"
        else:
            script = {
                "episode": 1,
                "title": "第一集",
                "content_mode": "ad",
                "shots": [
                    {
                        "shot_id": "E1S01",
                        "section": "hook",
                        "duration_seconds": 4,
                        "voiceover_text": "口播。",
                        **_VISUAL,
                        "video_prompt": prompt,
                        "needs_replan": True,
                    }
                ],
            }
            url = "/api/v1/projects/demo/script-shots/E1S01"
            body = {
                "script_file": "episode_1.json",
                "updates": {"video_prompt": {**prompt, "action": "慢慢转身"}, "note": "保留"},
            }
            key = "shot"
        _pm, client = _real_client(tmp_path, monkeypatch, content_mode=content_mode, scripts={"episode_1.json": script})
        with client:
            r = client.patch(url, json=body)
        assert r.status_code == 200, r.text
        assert r.json()[key]["video_prompt"]["action"] == "慢慢转身"
        assert r.json()[key]["needs_replan"] is True

    @pytest.mark.parametrize(
        ("method", "content_mode", "endpoint", "body"),
        [
            ("patch", "drama", "/api/v1/projects/demo/episodes/1", {"title": "新标题"}),
            (
                "patch",
                "drama",
                "/api/v1/projects/demo/script-scenes/E1S01",
                {"script_file": "episode_1.json", "updates": {"duration_seconds": 6}},
            ),
            (
                "patch",
                "narration",
                "/api/v1/projects/demo/segments/E1S01",
                {"script_file": "episode_1.json", "duration_seconds": 6},
            ),
            (
                "patch",
                "ad",
                "/api/v1/projects/demo/script-shots/E1S01",
                {"script_file": "episode_1.json", "updates": {"duration_seconds": 6}},
            ),
            (
                "post",
                "ad",
                "/api/v1/projects/demo/script-items",
                {"script_file": "episode_1.json", "after_id": "E1S01"},
            ),
            (
                "post",
                "ad",
                "/api/v1/projects/demo/script-items/E1S02/move",
                {"script_file": "episode_1.json", "after_id": None},
            ),
            ("delete", "ad", "/api/v1/projects/demo/script-items/E1S01?script_file=episode_1.json", None),
        ],
    )
    def test_script_edit_routes_refuse_on_migration_blocked_project(
        self, tmp_path, monkeypatch, method, content_mode, endpoint, body
    ):
        pm, client = _real_client(tmp_path, monkeypatch, content_mode=content_mode)
        record_migration_failure(pm.get_project_path("demo"), ValueError("坏数据"), schema_version=7)
        before_script = (pm.get_project_path("demo") / "scripts" / "episode_1.json").read_text(encoding="utf-8")
        with client:
            resp = client.request(method.upper(), endpoint, json=body)
        assert resp.status_code == 409
        assert "demo" in resp.json()["detail"]
        assert "坏数据" in resp.json()["detail"]
        assert (pm.get_project_path("demo") / "scripts" / "episode_1.json").read_text(encoding="utf-8") == before_script


class TestScriptItemInsertMoveRemove:
    @pytest.mark.parametrize("content_mode", ["narration", "drama", "ad"])
    def test_insert_move_remove_and_empty_script_lifecycle(self, tmp_path, monkeypatch, content_mode: str):
        pm, client = _real_client(tmp_path, monkeypatch, content_mode=content_mode)
        items_key, id_field, _ = _ITEM_SHAPES[content_mode]
        body: dict[str, Any] = {"script_file": "episode_1.json", "after_id": "E1S01"}
        if content_mode == "narration":
            body["novel_text"] = "风停了。"

        with client:
            if content_mode == "narration":
                for blank in (None, "   "):
                    assert (
                        client.post(
                            "/api/v1/projects/demo/script-items",
                            json={"script_file": "episode_1.json", "after_id": "E1S01", "novel_text": blank},
                        ).status_code
                        == 422
                    )

            ins = client.post("/api/v1/projects/demo/script-items", json=body)
            assert ins.status_code == 200
            assert ins.json()["item"][id_field] == "E1S03"
            assert ins.json()["item"]["pending_authoring"] is True
            assert [e[id_field] for e in pm.load_script("demo", "episode_1.json")[items_key]] == [
                "E1S01",
                "E1S03",
                "E1S02",
            ]

            mv = client.post(
                "/api/v1/projects/demo/script-items/E1S02/move",
                json={"script_file": "episode_1.json", "after_id": None},
            )
            assert mv.status_code == 200
            assert [e[id_field] for e in pm.load_script("demo", "episode_1.json")[items_key]] == [
                "E1S02",
                "E1S01",
                "E1S03",
            ]

            assert (
                client.post(
                    "/api/v1/projects/demo/script-items/E1S09/move",
                    json={"script_file": "episode_1.json", "after_id": None},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/v1/projects/demo/script-items/E1S01/move",
                    json={"script_file": "episode_1.json", "after_id": "E1S01"},
                ).status_code
                == 422
            )

            for item_id in ("E1S02", "E1S01", "E1S03"):
                rm = client.delete(f"/api/v1/projects/demo/script-items/{item_id}?script_file=episode_1.json")
                assert rm.status_code == 200
            assert pm.load_script("demo", "episode_1.json")[items_key] == []
            assert (
                client.delete("/api/v1/projects/demo/script-items/E1S09?script_file=episode_1.json").status_code == 404
            )

    @pytest.mark.parametrize(
        ("method", "endpoint", "body"),
        [
            ("post", "/api/v1/projects/demo/script-items", {"script_file": "episode_1.json", "after_id": "E1S01"}),
            ("delete", "/api/v1/projects/demo/script-items/E1S01?script_file=episode_1.json", None),
        ],
    )
    def test_concurrent_write_returns_revision_conflict(self, tmp_path, monkeypatch, method, endpoint, body):
        """Concurrent modification between initial read and batch commit returns 409 revision_conflict without overwriting."""
        writes: list[Path] = []

        def _racing_reader(path: Path) -> dict[str, Any]:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not writes and path.name == "episode_1.json":
                writes.append(path)
                mutated = deepcopy(data)
                mutated["shots"][1]["voiceover_text"] = "并发写入。"
                mutated["shots"].append({**deepcopy(mutated["shots"][1]), "shot_id": "E1S03"})
                path.write_text(json.dumps(mutated, ensure_ascii=False), encoding="utf-8")
            return data

        pm, client = _real_client(tmp_path, monkeypatch, content_mode="ad", script_reader=_racing_reader)
        with client:
            resp = client.request(method.upper(), endpoint, json=body)
        assert resp.status_code == 409
        assert resp.json()["detail"]["problems"][0]["code"] == "revision_conflict"
        shots = json.loads((pm.get_project_path("demo") / "scripts" / "episode_1.json").read_text(encoding="utf-8"))[
            "shots"
        ]
        assert [s["shot_id"] for s in shots] == ["E1S01", "E1S02", "E1S03"]
        assert shots[1]["voiceover_text"] == "并发写入。"

    def test_reference_video_units_refused_by_storyboard_item_routes(self, tmp_path, monkeypatch):
        script = {
            "episode": 1,
            "content_mode": "narration",
            "video_units": [{"unit_id": "E1U1", "text": "风吹过旷野。"}],
        }
        pm, client = _real_client(tmp_path, monkeypatch, content_mode="narration", scripts={"episode_1.json": script})
        with client:
            assert (
                client.post(
                    "/api/v1/projects/demo/script-items", json={"script_file": "episode_1.json", "after_id": "E1U1"}
                ).status_code
                == 400
            )
            assert (
                client.delete("/api/v1/projects/demo/script-items/E1U1?script_file=episode_1.json").status_code == 400
            )
        assert pm.load_script("demo", "episode_1.json") == script
