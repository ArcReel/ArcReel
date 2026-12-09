"""Tests for projects_crud_and_batch_edit."""

import asyncio
import json
import os
import threading
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.i18n.zh import errors as zh_errors
from lib.project.project_change_hints import get_project_change_source
from lib.project.project_manager import ProjectManager
from lib.script.script_batch_edit import (
    ScriptBatchEditResult,
)
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.projects import projects
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import use_project_manager
from tests.integration.server.routers.projects_router_support import (
    _FakePM,
    build_projects_client,
    override,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestProjectsRouter:
    def test_script_version_matches_bytes_replaced_during_read(self, tmp_path, monkeypatch):
        pm = _FakePM(tmp_path)
        path = tmp_path / "ready/scripts/episode_1.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text('{"title":"old"}')
        threads = []
        revision = projects.script_revision

        def read(_name, _filename):
            threads.append(threading.get_ident())
            value = json.loads(path.read_text())
            if value["title"] == "old":
                replacement = path.with_suffix(".tmp")
                replacement.write_text('{"title":"new"}')
                replacement.replace(path)
            return value

        def hash_script(script):
            assert threading.get_ident() == threads[-1]
            assert not _on_event_loop()
            return revision(script)

        def _on_event_loop():
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return False
            return True

        monkeypatch.setattr(pm, "load_script", read)
        monkeypatch.setattr("server.routers.projects.script_routes.script_revision", hash_script)
        endpoint = "/api/v1/projects/ready/scripts/episode_1.json"
        probe = {"X-ArcReel-Optional-Read": "1", "X-ArcReel-Script-Version": "include"}
        with build_projects_client(monkeypatch, pm) as client:
            result = client.get(endpoint, headers=probe)
            assert result.json() == {"script": {"title": "new"}, "revision": revision({"title": "new"})}
            assert len(threads) == 2
            stamp = client.get(endpoint, headers={"X-ArcReel-Script-Version": "only"})
            assert stamp.json()["file_version"] == result.headers["X-ArcReel-Script-Version"]
            assert len(threads) == 2
            assert client.get(endpoint).json() == result.json()
            path.unlink()
            missing = client.get(endpoint, headers=probe)
            assert missing.json() is None
            assert missing.headers["X-ArcReel-Script-Version"] == "missing"
            assert client.get(endpoint, headers={"X-ArcReel-Script-Version": "only"}).json() == {"file_version": None}

    def test_list_and_create_and_delete(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            listed = client.get("/api/v1/projects")
            assert listed.status_code == 200
            names = [p["name"] for p in listed.json()["projects"]]
            assert names == ["ready", "broken"]
            broken = next(p for p in listed.json()["projects"] if p["name"] == "broken")
            assert broken["status"] == {}
            assert "error" not in broken

            create_ok = client.post(
                "/api/v1/projects",
                json={"generation_mode": "storyboard", "title": "New", "style": "Real", "content_mode": "narration"},
            )
            assert create_ok.status_code == 200
            assert create_ok.json()["name"] == "project-aa11bb22"
            assert create_ok.json()["project"]["title"] == "New"

            create_manual_name = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "name": "manual-project",
                    "style": "Anime",
                    "content_mode": "narration",
                },
            )
            assert create_manual_name.status_code == 200
            assert create_manual_name.json()["name"] == "manual-project"
            assert create_manual_name.json()["project"]["title"] == "manual-project"

            create_exists = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "name": "exists",
                    "title": "Dup",
                    "style": "",
                    "content_mode": "narration",
                },
            )
            assert create_exists.status_code == 400

            create_invalid = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "name": "bad_name",
                    "title": "Bad",
                    "style": "",
                    "content_mode": "narration",
                },
            )
            assert create_invalid.status_code == 400

            create_missing_title = client.post(
                "/api/v1/projects",
                json={"generation_mode": "storyboard", "style": "", "content_mode": "narration"},
            )
            assert create_missing_title.status_code == 400

            delete_ok = client.delete("/api/v1/projects/remove-me")
            assert delete_ok.status_code == 200

    def test_list_puts_most_recently_active_projects_first(self, tmp_path, monkeypatch):
        old, mid, new = (datetime(2026, month, 1, tzinfo=UTC) for month in (3, 6, 9))

        class _ActivityPM(_FakePM):
            def list_projects(self):
                return ["broken", "ready", "ad-ready"]

            def project_exists(self, name):
                return name in {"broken", "ready", "ad-ready"}

        pm = _ActivityPM(tmp_path)
        pm.project_data["ready"]["metadata"] = {"updated_at": old.isoformat()}
        pm.scripts[("ready", "episode_1.json")]["metadata"] = {"updated_at": mid.isoformat()}
        storyboard = tmp_path / "ready" / "storyboards" / "scene_E1S01.png"
        os.utime(storyboard, (old.timestamp(), old.timestamp()))
        pm.project_data["ad-ready"]["metadata"] = {"updated_at": new.isoformat()}

        with build_projects_client(monkeypatch, pm) as client:
            listed = client.get("/api/v1/projects").json()["projects"]

        assert [(p["name"], p["last_activity_at"]) for p in listed] == [
            ("ad-ready", new.isoformat()),
            ("ready", mid.isoformat()),
            ("broken", None),
        ]

    def test_create_does_not_record_a_project_level_source_kind(self, tmp_path, monkeypatch):
        """源文件类型随源文件记录：创建项目不接受、也不写入项目级类型。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            created = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "name": "scr",
                    "title": "剧本项目",
                    "content_mode": "drama",
                    "source_kind": "screenplay",
                },
            )
            assert created.status_code == 200
            assert "source_kind" not in created.json()["project"]

    def test_source_kind_silently_ignored_on_patch(self, tmp_path, monkeypatch):
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"source_kind": "screenplay"})
            assert resp.status_code == 200
            assert "source_kind" not in fake_pm.project_data["ready"]

    def test_project_details_report_whether_each_derivative_is_referenced(self, tmp_path, monkeypatch):
        """读取项目时衍生附 ``referenced``：读时计算、不落盘（docs/adr/0072）。"""
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"]["characters"] = {
            "阿岚": {"description": "少女", "derivatives": {"战斗装": {"description": "重甲"}, "便装": {}}}
        }
        fake_pm.scripts[("ready", "episode_1.json")] = {
            "content_mode": "drama",
            "scenes": [{"scene_id": "001", "duration_seconds": 8, "characters_in_scene": ["阿岚/战斗装"]}],
        }
        client = build_projects_client(monkeypatch, fake_pm)

        with client:
            derivatives = client.get("/api/v1/projects/ready").json()["project"]["characters"]["阿岚"]["derivatives"]

        assert derivatives["战斗装"]["referenced"] is True
        assert derivatives["便装"]["referenced"] is False
        assert "referenced" not in fake_pm.project_data["ready"]["characters"]["阿岚"]["derivatives"]["战斗装"]

    def test_project_details_and_updates(self, tmp_path, monkeypatch):
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)

        with client:
            detail = client.get("/api/v1/projects/ready")
            assert detail.status_code == 200
            assert "status" in detail.json()["project"]
            assert "episode_1.json" in detail.json()["scripts"]

            missing = client.get("/api/v1/projects/missing")
            assert missing.status_code == 404

            update = client.patch(
                "/api/v1/projects/ready",
                json={"title": "Updated", "style": "Noir"},
            )
            assert update.status_code == 200
            assert update.json()["project"]["title"] == "Updated"

            ignored_mode = client.patch(
                "/api/v1/projects/ready",
                json={"content_mode": "drama"},
            )
            assert ignored_mode.status_code == 200
            assert "content_mode" not in fake_pm.project_data["ready"]

            rejected_ratio_dict = client.patch(
                "/api/v1/projects/ready",
                json={"aspect_ratio": {"videos": "16:9"}},
            )
            assert rejected_ratio_dict.status_code == 422

            updated_ratio = client.patch(
                "/api/v1/projects/ready",
                json={"aspect_ratio": "16:9"},
            )
            assert updated_ratio.status_code == 200
            assert updated_ratio.json()["project"]["aspect_ratio"] == "16:9"

            ignored_legacy = client.patch(
                "/api/v1/projects/ready",
                json={"image_backend": "gemini-aistudio/nano-banana"},
            )
            assert ignored_legacy.status_code == 200
            assert "image_backend" not in fake_pm.project_data["ready"]

            get_script = client.get("/api/v1/projects/ready/scripts/episode_1.json")
            assert get_script.status_code == 200
            assert get_script.json()["revision"].startswith("sha256-v1:")

            get_script_missing = client.get("/api/v1/projects/ready/scripts/missing.json")
            assert get_script_missing.status_code == 404

    def test_revisioned_batch_endpoint_returns_shared_result_and_rejects_stale_write(self, tmp_path, monkeypatch):
        pm = ProjectManager(str(tmp_path))
        pm.create_project("demo", content_mode="narration")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        pm.save_script(
            "demo",
            {
                "episode": 1,
                "title": "第一集",
                "content_mode": "narration",
                "summary": "摘要",
                "novel": {"title": "小说", "chapter": "第一章"},
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "duration_seconds": 4,
                        "novel_text": "风吹过旷野。",
                        "characters_in_segment": [],
                        "scenes": [],
                        "props": [],
                        "image_prompt": {
                            "scene": "荒野",
                            "composition": {
                                "shot_type": "Medium Shot",
                                "lighting": "暖光",
                                "ambiance": "薄雾",
                            },
                        },
                        "video_prompt": {
                            "action": "转身",
                            "camera_motion": "Static",
                            "ambiance_audio": "风声",
                        },
                        "generated_assets": {},
                    }
                ],
            },
            "episode_1.json",
        )
        use_project_manager(monkeypatch, pm)
        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(
            id="default",
            sub="testuser",
            role="admin",
        )
        app.include_router(projects.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        register_error_handlers(app)
        client = TestClient(app)
        with client:
            snapshot = client.get("/api/v1/projects/demo/scripts/episode_1.json").json()
            command = {
                "script": "episode_1.json",
                "expected_revision": snapshot["revision"],
                "operations": [{"op": "update", "id": "E1S01", "fields": {"note": "first"}}],
            }

            edited = client.post("/api/v1/projects/demo/script-edits", json=command)

            assert edited.status_code == 200, edited.text
            result = edited.json()
            assert result["success"] is True
            assert result["before_revision"] == snapshot["revision"]
            assert result["revision"] != snapshot["revision"]
            assert result["affected_ids"] == ["E1S01"]

            command["operations"] = [{"op": "update", "id": "E1S01", "fields": {"note": "stale"}}]
            stale = client.post("/api/v1/projects/demo/script-edits", json=command)

            assert stale.status_code == 409
            assert stale.json()["problems"][0]["code"] == "revision_conflict"
            assert pm.load_script("demo", "episode_1.json")["segments"][0]["note"] == "first"

    def test_revisioned_batch_endpoint_tags_webui_source_across_worker_thread(self, tmp_path, monkeypatch):
        fake_pm = _FakePM(tmp_path)
        observed_sources: list[str] = []
        revision = f"sha256-v1:{'0' * 64}"

        class CapturingEditor:
            def execute(self, _project_name, _command):
                observed_sources.append(get_project_change_source())
                return ScriptBatchEditResult(
                    success=True,
                    script="episode_1.json",
                    episode=1,
                    before_revision=revision,
                    revision=revision,
                )

        client = build_projects_client(monkeypatch, fake_pm)
        override(client, projects.get_script_batch_editor_factory, lambda: lambda _manager=None: CapturingEditor())

        with client:
            response = client.post(
                "/api/v1/projects/ready/script-edits",
                json={
                    "script": "episode_1.json",
                    "expected_revision": revision,
                    "operations": [{"op": "update", "id": "E1S01", "fields": {"note": "first"}}],
                },
            )

        assert response.status_code == 200
        assert observed_sources == ["webui"]

    def test_revisioned_batch_endpoint_rejects_invalid_project_name(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))

        with client:
            response = client.post(
                "/api/v1/projects/illegal-name/script-edits",
                json={
                    "script": "episode_1.json",
                    "expected_revision": f"sha256-v1:{'0' * 64}",
                    "operations": [{"op": "update", "id": "E1S01", "fields": {"note": "first"}}],
                },
            )

        assert response.status_code == 400
        assert response.json()["detail"] == zh_errors.MESSAGES["invalid_project_name"].format(name="illegal-name")
