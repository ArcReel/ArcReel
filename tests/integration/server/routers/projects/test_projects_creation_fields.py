"""Tests for projects_creation_fields."""

import asyncio

import pytest

from lib.config.service import ConfigService
from lib.project.project_manager import ProjectManager
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestProjectsRouter:
    def test_create_project_persists_style_models_durations_and_ignores_legacy_fields(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        client = build_projects_client(monkeypatch, pm)

        with client:
            tpl = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "title": "模版项目",
                    "name": "tpl-1",
                    "style_template_id": "live_premium_drama",
                    "content_mode": "drama",
                    "aspect_ratio": "9:16",
                    "episode_target_duration": 120,
                    "speech_rate_units_per_second": 6.5,
                    "grid_storyboard": True,
                    "model_settings": {"gemini-aistudio/veo-3.1-lite-generate-preview": {"resolution": "720p"}},
                },
            )
            assert tpl.status_code == 200
            assert tpl.json()["project"]["model_settings"] == {
                "gemini-aistudio/veo-3.1-lite-generate-preview": {"resolution": "720p"}
            }
            data = pm.load_project("tpl-1")
            assert data["style_template_id"] == "live_premium_drama"
            assert "真人电视剧" in data["style"] or "精品短剧" in data["style"]
            assert data["episode_target_duration"] == 120
            assert data["speech_rate_units_per_second"] == 6.5
            assert data["grid_storyboard"] is True
            assert data["model_settings"]["gemini-aistudio/veo-3.1-lite-generate-preview"]["resolution"] == "720p"

            models = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "storyboard",
                    "title": "模型项目",
                    "name": "m-1",
                    "video_backend": "gemini-aistudio/veo-3",
                    "image_provider_t2i": "gemini-aistudio/nano-banana",
                    "text_backend_simple": "gemini-aistudio/gemini-2.5",
                    "text_backend_complex": "gemini-aistudio/gemini-2.5-pro",
                    "default_text_backend": "gemini-aistudio/gemini-2.5",
                    "default_duration": 8,
                    "video_provider_i2v": "minimax/MiniMax-Hailuo-2.3",
                    "video_provider_r2v": "minimax/S2V-01",
                },
            )
            assert models.status_code == 200
            m_data = pm.load_project("m-1")
            assert m_data["video_backend"] == "gemini-aistudio/veo-3"
            assert m_data["image_provider_t2i"] == "gemini-aistudio/nano-banana"
            assert m_data["text_backend_simple"] == "gemini-aistudio/gemini-2.5"
            assert m_data["text_backend_complex"] == "gemini-aistudio/gemini-2.5-pro"
            assert m_data["default_text_backend"] == "gemini-aistudio/gemini-2.5"
            assert m_data["default_duration"] == 8
            assert m_data["video_provider_i2v"] == "minimax/MiniMax-Hailuo-2.3"
            assert m_data["video_provider_r2v"] == "minimax/S2V-01"
            assert m_data["grid_storyboard"] is False
            assert "speech_rate_units_per_second" not in m_data

            img_default = client.post(
                "/api/v1/projects",
                json={
                    "generation_mode": "reference_video",
                    "title": "只配默认",
                    "name": "img-default",
                    "default_image_backend": "gemini-aistudio/nano-banana",
                    "video_backend": "",
                    "image_backend": "gemini-aistudio/nano-banana",
                },
            )
            assert img_default.status_code == 200
            img_data = pm.load_project("img-default")
            assert img_data["generation_mode"] == "reference_video"
            assert img_data["default_image_backend"] == "gemini-aistudio/nano-banana"
            assert "image_provider_t2i" not in img_data
            assert "image_provider_i2i" not in img_data
            assert "video_backend" not in img_data
            assert "image_backend" not in img_data

    def test_video_bucket_fields_patch_and_clear(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        client = build_projects_client(monkeypatch, pm)

        with client:
            updated = client.patch("/api/v1/projects/ready", json={"video_provider_r2v": "openai/sora-2"})
            assert updated.status_code == 200
            assert pm.load_project("ready")["video_provider_r2v"] == "openai/sora-2"

            cleared = client.patch("/api/v1/projects/ready", json={"video_provider_r2v": ""})
            assert cleared.status_code == 200
            assert "video_provider_r2v" not in pm.load_project("ready")

    @pytest.mark.parametrize(
        ("payload", "expected_status"),
        [
            ({"generation_mode": "storyboard", "name": "bad-tpl", "style_template_id": "no_such"}, 400),
            ({"generation_mode": "storyboard", "name": "bad-bk", "video_backend": "garbage"}, 400),
            ({"generation_mode": "storyboard", "name": "etd-bad", "episode_target_duration": 5}, 422),
            ({"generation_mode": "storyboard", "name": "sr-zero", "speech_rate_units_per_second": 0}, 422),
            ({"generation_mode": "storyboard", "name": "sr-neg", "speech_rate_units_per_second": -1}, 422),
            ({"generation_mode": "storyboard", "name": "sr-hi", "speech_rate_units_per_second": 20.5}, 422),
            ({"generation_mode": "storyboard", "name": "sr-true", "speech_rate_units_per_second": True}, 422),
            ({"generation_mode": "storyboard", "name": "sr-false", "speech_rate_units_per_second": False}, 422),
            ({"name": "no-mode", "content_mode": "narration"}, 422),
            ({"name": "old-grid", "content_mode": "narration", "generation_mode": "grid"}, 422),
        ],
    )
    def test_create_project_rejects_invalid_fields_without_creating_project(
        self, tmp_path, monkeypatch, payload, expected_status
    ):
        pm = ProjectManager(tmp_path)
        client = build_projects_client(monkeypatch, pm)

        with client:
            resp = client.post("/api/v1/projects", json={"title": "Invalid", **payload})
            assert resp.status_code == expected_status
            assert not pm.project_exists(payload["name"])


class TestProjectCreationNarrationDelivery:
    """旁白交付方式是必填的项目配置：缺省后期配音，TTS 配音继承全局默认或校验必填项。"""

    def _create(self, client, **fields):
        return client.post(
            "/api/v1/projects",
            json={"generation_mode": "storyboard", "title": "旁白", "name": "n-1", **fields},
        )

    def test_defaults_to_post_production(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        with build_projects_client(monkeypatch, pm) as client:
            assert self._create(client).status_code == 200
        data = pm.load_project("n-1")
        assert data["narration_delivery"] == "post_production"
        assert "audio_backend" not in data

    def test_tts_inherits_complete_global_group(self, tmp_path, monkeypatch, db_factory):
        async def _seed():
            async with db_factory() as session:
                svc = ConfigService(session)
                await svc.set_setting("default_audio_backend", "dashscope/qwen3-tts-flash")
                await svc.set_setting("narration_voice", "Ethan")
                await svc.set_setting("narration_speed", "1.1")
                await session.commit()

        asyncio.run(_seed())
        pm = ProjectManager(tmp_path)
        with build_projects_client(monkeypatch, pm, session_factory=db_factory) as client:
            resp = self._create(client, narration_delivery="use_tts")
            assert resp.status_code == 200
        data = pm.load_project("n-1")
        assert data["narration_delivery"] == "use_tts"
        assert {"audio_backend", "narration_voice", "narration_speed"}.isdisjoint(data)

    def test_tts_without_model_is_rejected(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        with build_projects_client(monkeypatch, pm) as client:
            resp = self._create(
                client,
                narration_delivery="use_tts",
                audio_backend=None,
                narration_voice="Cherry",
                narration_speed=None,
            )
            assert resp.status_code == 422
        assert not pm.project_exists("n-1")
