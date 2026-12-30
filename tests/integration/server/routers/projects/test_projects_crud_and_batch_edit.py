"""Tests for projects_crud_and_batch_edit."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from lib.i18n.zh import errors as zh_errors
from lib.project.project_change_hints import get_project_change_source
from lib.project.project_manager import ProjectManager
from lib.script.script_batch_edit import ScriptBatchEditResult
from server.routers.projects import projects
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
    override,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _narration_script_payload(note: str | None = None) -> dict:
    seg: dict = {
        "segment_id": "E1S01",
        "duration_seconds": 4,
        "novel_text": "风吹过旷野。",
        "characters_in_segment": [],
        "scenes": [],
        "props": [],
        "image_prompt": "荒野",
        "video_prompt": "转身",
        "generated_assets": {},
    }
    if note is not None:
        seg["note"] = note
    return {
        "episode": 1,
        "title": "第一集",
        "content_mode": "narration",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "segments": [seg],
    }


class TestProjectsRouter:
    def test_text_only_style_round_trip(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm)
        pm.update_project("ready", lambda project: project.update(style_template_id="live_premium_drama"))
        url = "/api/v1/projects/ready"
        with build_projects_client(monkeypatch, pm) as client:
            patch = {"style_template_id": None, "style_description": "暖色逆光"}
            saved = client.patch(url, json=patch).json()["project"]
            assert not saved.get("style_template_id")
            assert not saved["style"]
            assert saved["style_description"] == "暖色逆光"
            assert client.get(url).json()["project"]["style_description"] == "暖色逆光"
            assert not client.patch(url, json={"style_description": ""}).json()["project"].get("style_description")

    def test_script_version_matches_bytes_replaced_during_read(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        project_dir = create_real_project(pm, "ready")
        path = project_dir / "scripts" / "episode_1.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text('{"title":"old"}', encoding="utf-8")

        real_json_load = json.load

        def read_json(fp, *args, **kwargs):
            value = real_json_load(fp, *args, **kwargs)
            if Path(getattr(fp, "name", "")) == path and value.get("title") == "old":
                replacement = path.with_suffix(".tmp")
                replacement.write_text('{"title":"new"}', encoding="utf-8")
                replacement.replace(path)
            return value

        monkeypatch.setattr("lib.project.script_store.json.load", read_json)
        endpoint = "/api/v1/projects/ready/scripts/episode_1.json"
        probe = {"X-ArcReel-Optional-Read": "1", "X-ArcReel-Script-Version": "include"}
        with build_projects_client(monkeypatch, pm) as client:
            result = client.get(endpoint, headers=probe)
            assert result.json() == {"script": {"title": "new"}, "revision": 1}
            stamp = client.get(endpoint, headers={"X-ArcReel-Script-Version": "only"})
            assert stamp.json()["file_version"] == result.headers["X-ArcReel-Script-Version"]
            assert client.get(endpoint).json() == result.json()
            path.unlink()
            missing = client.get(endpoint, headers=probe)
            assert missing.json() is None
            assert missing.headers["X-ArcReel-Script-Version"] == "missing"
            assert client.get(endpoint, headers={"X-ArcReel-Script-Version": "only"}).json() == {"file_version": None}

    def test_list_and_create_and_delete(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        broken_dir = create_real_project(pm, "broken")
        (broken_dir / "project.json").write_text("{corrupt", encoding="utf-8")
        (pm.projects_dir / "empty").mkdir(parents=True, exist_ok=True)
        create_real_project(pm, "remove-me")
        create_real_project(pm, "exists")

        with build_projects_client(monkeypatch, pm) as client:
            listed = client.get("/api/v1/projects")
            assert listed.status_code == 200
            names = {p["name"] for p in listed.json()["projects"]}
            assert names == {"ready", "broken", "remove-me", "exists"}
            assert "empty" not in names
            broken = next(p for p in listed.json()["projects"] if p["name"] == "broken")
            assert broken["status"] == {}
            assert "error" not in broken

            model_settings = {"gemini-aistudio/veo-3.1-lite-generate-preview": {"resolution": "720p"}}
            create_ok = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "title": "New",
                    "style": "Real",
                    "content_mode": "narration",
                    "model_settings": model_settings,
                },
            )
            assert create_ok.status_code == 200
            generated_name = create_ok.json()["name"]
            assert generated_name.startswith("new-")
            assert create_ok.json()["project"]["title"] == "New"
            assert pm.load_project(generated_name)["title"] == "New"
            assert create_ok.json()["project"]["model_settings"] == model_settings
            assert pm.load_project(generated_name)["model_settings"] == model_settings

            invalid_template = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "name": "invalid-template",
                    "style_template_id": "no_such_template",
                },
            )
            assert invalid_template.status_code == 400
            assert not (pm.projects_dir / "invalid-template").exists()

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

            existing_before = pm.load_project("exists")
            assert (
                client.post(
                    "/api/v1/projects",
                    json={
                        "generation_mode": "storyboard",
                        "name": "exists",
                        "title": "Dup",
                        "style": "",
                        "content_mode": "narration",
                    },
                ).status_code
                == 400
            )
            assert pm.load_project("exists") == existing_before

            assert (
                client.post(
                    "/api/v1/projects",
                    json={
                        "generation_mode": "storyboard",
                        "name": "bad_name",
                        "title": "Bad",
                        "style": "",
                        "content_mode": "narration",
                    },
                ).status_code
                == 400
            )
            assert not (pm.projects_dir / "bad_name").exists()

            before_projects = set(pm.list_projects())
            assert (
                client.post(
                    "/api/v1/projects",
                    json={"generation_mode": "storyboard", "style": "", "content_mode": "narration"},
                ).status_code
                == 400
            )
            assert set(pm.list_projects()) == before_projects

            delete_ok = client.delete("/api/v1/projects/remove-me")
            assert delete_ok.status_code == 200
            assert not pm.project_exists("remove-me")

    def test_list_puts_most_recently_active_projects_first(self, tmp_path, monkeypatch):
        old, mid, new = (datetime(2026, month, 1, tzinfo=UTC) for month in (3, 6, 9))
        pm = ProjectManager(tmp_path)
        broken_dir = create_real_project(pm, "broken")
        (broken_dir / "project.json").write_text("{corrupt", encoding="utf-8")

        ready_dir = create_real_project(
            pm,
            "ready",
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
            scripts={
                "episode_1.json": {
                    "episode": 1,
                    "title": "第一集",
                    "content_mode": "drama",
                    "scenes": [{"scene_id": "001", "duration_seconds": 8, "characters_in_scene": []}],
                }
            },
        )
        ad_dir = create_real_project(pm, "ad-ready", content_mode="ad", target_duration=60)

        ready_pj = json.loads((ready_dir / "project.json").read_text(encoding="utf-8"))
        ready_pj["metadata"] = {"updated_at": old.isoformat()}
        (ready_dir / "project.json").write_text(json.dumps(ready_pj), encoding="utf-8")

        ep1_path = ready_dir / "scripts" / "episode_1.json"
        ep1 = json.loads(ep1_path.read_text(encoding="utf-8"))
        ep1["metadata"] = {"updated_at": mid.isoformat()}
        ep1_path.write_text(json.dumps(ep1), encoding="utf-8")

        storyboard = ready_dir / "storyboards" / "scene_E1S01.png"
        storyboard.parent.mkdir(parents=True, exist_ok=True)
        storyboard.write_bytes(b"png")

        ad_pj = json.loads((ad_dir / "project.json").read_text(encoding="utf-8"))
        ad_pj["metadata"] = {"updated_at": new.isoformat()}
        (ad_dir / "project.json").write_text(json.dumps(ad_pj), encoding="utf-8")

        for target, ts in (
            (ready_dir / "project.json", old),
            (storyboard, old),
            (ep1_path, mid),
            (ad_dir / "project.json", new),
        ):
            os.utime(target, (ts.timestamp(), ts.timestamp()))

        with build_projects_client(monkeypatch, pm) as client:
            listed = client.get("/api/v1/projects").json()["projects"]

        assert [(p["name"], p["last_activity_at"]) for p in listed] == [
            ("ad-ready", new.isoformat()),
            ("ready", mid.isoformat()),
            ("broken", None),
        ]

    @pytest.mark.parametrize(
        ("patch", "expected_status"),
        [
            ({"style_template_id": "no_such_template"}, 400),
            ({"image_provider_i2i": "no-slash"}, 400),
            ({"episode_target_duration": 5}, 422),
        ],
    )
    def test_invalid_patch_preserves_the_project(self, tmp_path, monkeypatch, patch, expected_status):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        before = pm.load_project("ready")

        with build_projects_client(monkeypatch, pm) as client:
            response = client.patch("/api/v1/projects/ready", json={"title": "Rejected title", **patch})

        assert response.status_code == expected_status
        assert pm.load_project("ready") == before

    def test_legacy_text_settings_do_not_block_project_read_or_update(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        legacy = {"default_text_backend": "retired", "text_backend_simple": "old", "text_backend_complex": "unknown"}
        pm.update_project("ready", lambda project: project.update(legacy))
        with build_projects_client(monkeypatch, pm) as client:
            assert client.get("/api/v1/projects/ready").status_code == 200
            assert client.patch("/api/v1/projects/ready", json={"title": "Updated"}).status_code == 200
        saved = pm.load_project("ready")
        assert saved["title"] == "Updated"
        assert legacy.items() <= saved.items()

    def test_project_details_report_whether_each_derivative_is_referenced(self, tmp_path, monkeypatch):
        """读取项目时衍生附 ``referenced``：读时计算、不落盘（ADR 0006）。"""
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
            characters={
                "阿岚": {"description": "少女", "derivatives": {"战斗装": {"description": "重甲"}, "便装": {}}}
            },
            scripts={
                "episode_1.json": {
                    "episode": 1,
                    "title": "第一集",
                    "content_mode": "drama",
                    "scenes": [{"scene_id": "001", "duration_seconds": 8, "characters_in_scene": ["阿岚/战斗装"]}],
                }
            },
        )
        with build_projects_client(monkeypatch, pm) as client:
            derivatives = client.get("/api/v1/projects/ready").json()["project"]["characters"]["阿岚"]["derivatives"]

        assert derivatives["战斗装"]["referenced"] is True
        assert derivatives["便装"]["referenced"] is False
        assert "referenced" not in pm.load_project("ready")["characters"]["阿岚"]["derivatives"]["战斗装"]

    def test_project_details_updates_and_script_reads(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            content_mode="narration",
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
            scripts={"episode_1.json": _narration_script_payload()},
        )

        with build_projects_client(monkeypatch, pm) as client:
            detail = client.get("/api/v1/projects/ready")
            assert detail.status_code == 200
            assert "status" in detail.json()["project"]
            assert "episode_1.json" in detail.json()["scripts"]
            assert client.get("/api/v1/projects/missing").status_code == 404

            update = client.patch("/api/v1/projects/ready", json={"title": "Updated", "style": "Noir"})
            assert update.status_code == 200
            assert pm.load_project("ready")["title"] == "Updated"

            ignored_mode = client.patch("/api/v1/projects/ready", json={"content_mode": "drama"})
            assert ignored_mode.status_code == 200
            assert pm.load_project("ready")["content_mode"] == "narration"

            before = pm.load_project("ready")
            assert client.patch("/api/v1/projects/ready", json={"aspect_ratio": {"videos": "16:9"}}).status_code == 422
            assert pm.load_project("ready") == before

            updated_ratio = client.patch("/api/v1/projects/ready", json={"aspect_ratio": "16:9"})
            assert updated_ratio.status_code == 200
            assert pm.load_project("ready")["aspect_ratio"] == "16:9"

            ignored_legacy = client.patch(
                "/api/v1/projects/ready",
                json={"image_backend": "gemini-aistudio/nano-banana"},
            )
            assert ignored_legacy.status_code == 200
            assert "image_backend" not in pm.load_project("ready")

            get_script = client.get("/api/v1/projects/ready/scripts/episode_1.json")
            assert get_script.status_code == 200
            assert get_script.json()["revision"] == 1
            assert client.get("/api/v1/projects/ready/scripts/missing.json").status_code == 404

    def test_revisioned_batch_endpoint_returns_shared_result_and_rejects_stale_write(self, tmp_path, monkeypatch):
        pm = ProjectManager(str(tmp_path))
        create_real_project(
            pm,
            "demo",
            title="Demo",
            content_mode="narration",
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
            scripts={"episode_1.json": _narration_script_payload()},
        )
        with build_projects_client(monkeypatch, pm) as client:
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
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        observed_sources: list[str] = []
        revision = 1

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

        client = build_projects_client(monkeypatch, pm)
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
        with build_projects_client(monkeypatch, ProjectManager(tmp_path)) as client:
            response = client.post(
                "/api/v1/projects/bad_name/script-edits",
                json={
                    "script": "episode_1.json",
                    "expected_revision": 1,
                    "operations": [{"op": "update", "id": "E1S01", "fields": {"note": "first"}}],
                },
            )

        assert response.status_code == 400
        assert response.json()["detail"] == zh_errors.MESSAGES["invalid_project_name"].format(name="bad_name")


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"source_type": "novel"}, "novel"),
        ({"source_type": "screenplay"}, "screenplay"),
        ({"source_type": "blank"}, "blank"),
        ({"source_type": "brief", "brief": "卖一杯咖啡", "content_mode": "ad"}, "brief"),
        ({"from_idea": True}, "idea"),
        ({}, "manual"),
    ],
)
def test_create_project_reports_source_type(tmp_path, monkeypatch, extra, expected):
    from lib.telemetry.client import telemetry

    telemetry._enabled = True
    telemetry._queue.clear()
    try:
        with build_projects_client(monkeypatch, ProjectManager(tmp_path)) as client:
            body = {"title": "起点", "content_mode": "drama", "generation_mode": "storyboard", **extra}
            assert client.post("/api/v1/projects", json=body).status_code == 200
        created = [e["properties"] for e in telemetry._queue if e["event"] == "project_created"]
        assert [p["source_type"] for p in created] == [expected]
        assert created[0]["is_sample"] is False
    finally:
        telemetry._queue.clear()
        telemetry._enabled = False
