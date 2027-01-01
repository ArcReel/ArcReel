import pytest

from lib.project.project_manager import ProjectManager
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestProjectsRouter:
    def test_create_ad_project(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        client = build_projects_client(monkeypatch, pm)
        with client:
            created = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "name": "ad-default",
                    "title": "Ad",
                    "content_mode": "ad",
                    "aspect_ratio": "9:16",
                },
            )
            assert created.status_code == 200
            project = created.json()["project"]
            assert project["content_mode"] == "ad"
            assert project["target_duration"] == 60
            assert "brief" not in project
            assert project["episodes"] == [
                {"episode": 1, "title": "", "script_file": "scripts/episode_1.json", "source_origin": "none"}
            ]
            assert "default_duration" not in project
            assert pm.load_project("ad-default")["target_duration"] == 60

            custom = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "name": "ad-custom",
                    "content_mode": "ad",
                    "target_duration": 47,
                    "brief": "卖点",
                },
            )
            assert custom.status_code == 200
            stored = pm.load_project("ad-custom")
            assert stored["target_duration"] == 47
            assert "brief" not in stored
            url = "/api/v1/projects/ad-custom/episodes/1/source"
            source = client.get(url).json()
            assert source["text"] == "卖点"
            edit = {"revision": source["revision"], "text": "新卖点"}
            assert client.put(url, json=edit).status_code == 200
            assert client.put(url, json=edit).status_code == 409
            assert client.patch("/api/v1/projects/ad-custom", json={"brief": None}).status_code == 422
            assert client.get(url).json()["text"] == "新卖点"

    @pytest.mark.parametrize(
        ("payload", "expected_status"),
        [
            ({"name": "ad-a", "content_mode": "ad", "default_duration": 8}, 400),
            ({"name": "ad-etd", "content_mode": "ad", "episode_target_duration": 120}, 400),
            ({"name": "ad-c", "content_mode": "ad", "target_duration": 0}, 422),
            ({"name": "ad-bool", "content_mode": "ad", "target_duration": True}, 422),
            ({"name": "n-bool", "content_mode": "narration", "default_duration": True}, 422),
            ({"name": "n-zero", "content_mode": "narration", "default_duration": 0}, 422),
            (
                {
                    "name": "n-speed",
                    "narration_delivery": "use_tts",
                    "audio_backend": "minimax/speech-2.8-hd",
                    "narration_voice": "male-qn-qingse",
                    "narration_speed": True,
                },
                422,
            ),
            ({"name": "n-a", "content_mode": "narration", "target_duration": 60}, 400),
            ({"name": "n-b", "content_mode": "narration", "brief": "x"}, 400),
        ],
    )
    def test_create_project_rejects_incompatible_fields(self, tmp_path, monkeypatch, payload, expected_status):
        pm = ProjectManager(tmp_path)
        client = build_projects_client(monkeypatch, pm)
        with client:
            resp = client.post("/api/v1/projects", json={"generation_mode": "storyboard", **payload})
            assert resp.status_code == expected_status
            assert not pm.project_exists(payload["name"])

    def test_patch_ad_project_fields(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready", content_mode="drama")
        create_real_project(pm, "ad-ready", title="Ad Ready", style="Realistic", content_mode="ad", target_duration=60)
        client = build_projects_client(monkeypatch, pm)
        with client:
            ignored_mode = client.patch("/api/v1/projects/ready", json={"content_mode": "ad"})
            assert ignored_mode.status_code == 200
            assert pm.load_project("ready")["content_mode"] == "drama"

            updated = client.patch("/api/v1/projects/ad-ready", json={"target_duration": 23})
            assert updated.status_code == 200
            assert pm.load_project("ad-ready")["target_duration"] == 23

            ad_before = pm.load_project("ad-ready")
            for bad_patch in (
                {"default_duration": 8},
                {"default_duration": None},
                {"episode_target_duration": 120},
                {"episode_target_duration": None},
                {"target_duration": None},
            ):
                assert client.patch("/api/v1/projects/ad-ready", json=bad_patch).status_code == 400
            assert pm.load_project("ad-ready") == ad_before

            ready_before = pm.load_project("ready")
            assert client.patch("/api/v1/projects/ready", json={"target_duration": 60}).status_code == 400
            assert pm.load_project("ready") == ready_before
