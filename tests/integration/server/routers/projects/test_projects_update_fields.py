"""Tests for projects_update_fields."""

import pytest

from lib.project.project_manager import ProjectManager
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestProjectsRouter:
    @pytest.mark.parametrize("field", ["default_duration", "episode_target_duration", "target_duration"])
    @pytest.mark.parametrize("value", [True, False, 120.0])
    def test_patch_rejects_non_integer_durations(self, tmp_path, monkeypatch, field, value):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        before = pm.load_project("ready")
        with build_projects_client(monkeypatch, pm) as client:
            response = client.patch("/api/v1/projects/ready", json={field: value})
            assert response.status_code == 422
            (error,) = response.json()["detail"]
            assert error["loc"] == ["body", field]
            assert "duration must be an integer" in error["msg"]
        assert pm.load_project("ready") == before

    @pytest.mark.parametrize(
        ("patch", "expected_status"),
        [
            ({"narration_speed": True}, 422),
            ({"narration_speed": 0}, 422),
            ({"narration_delivery": None}, 422),
            ({"narration_delivery": "use_tts", "audio_backend": "dashscope", "narration_voice": "Cherry"}, 400),
            ({"audio_backend": "garbage"}, 400),
            ({"style_template_id": "no_such_template"}, 400),
            ({"character_voice_binding": "native"}, 422),
            ({"speech_rate_units_per_second": 0}, 422),
            ({"speech_rate_units_per_second": -1}, 422),
            ({"speech_rate_units_per_second": 20.5}, 422),
            ({"speech_rate_units_per_second": True}, 422),
            ({"speech_rate_units_per_second": False}, 422),
            ({"episode_target_duration": 5}, 422),
            ({"episode_target_duration": 900}, 422),
            ({"episode_target_duration": 0}, 422),
            ({"video_provider_i2v": "gemini-aistudio/gemini-3.1-flash-image"}, 400),
            ({"text_backend_complex": "no-slash"}, 400),
            ({"default_image_backend": "gemini-aistudio/veo-3.1-generate-preview"}, 400),
        ],
    )
    def test_patch_rejects_invalid_fields_without_modifying_project(
        self, tmp_path, monkeypatch, patch, expected_status
    ):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        before = pm.load_project("ready")
        with build_projects_client(monkeypatch, pm) as client:
            resp = client.patch("/api/v1/projects/ready", json=patch)
            assert resp.status_code == expected_status
        assert pm.load_project("ready") == before

    def test_patch_style_template_and_style_image_transitions(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            extras={"style_image": "style_reference.png", "style_description": "old desc"},
        )
        with build_projects_client(monkeypatch, pm) as client:
            applied = client.patch("/api/v1/projects/ready", json={"style_template_id": "live_zhang_yimou"})
            assert applied.status_code == 200
            data = pm.load_project("ready")
            assert data["style_template_id"] == "live_zhang_yimou"
            assert "张艺谋" in data["style"]
            assert "style_image" not in data
            assert "style_description" not in data

            cleared = client.patch("/api/v1/projects/ready", json={"style_template_id": None})
            assert cleared.status_code == 200
            data = pm.load_project("ready")
            assert "style_template_id" not in data
            assert data["style"] == ""

            pm.update_project(
                "ready",
                lambda p: p.update(
                    style_template_id="live_premium_drama",
                    style="画风：...",
                    style_image="style_reference.png",
                    style_description="some desc",
                ),
            )
            cleared_all = client.patch(
                "/api/v1/projects/ready",
                json={"style_template_id": None, "clear_style_image": True},
            )
            assert cleared_all.status_code == 200
            data = pm.load_project("ready")
            assert "style_template_id" not in data
            assert data["style"] == ""
            assert "style_image" not in data
            assert "style_description" not in data

    def test_patch_narration_tts_and_blank_voice_rejection(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        with build_projects_client(monkeypatch, pm) as client:
            switched = client.patch(
                "/api/v1/projects/ready",
                json={
                    "narration_delivery": "use_tts",
                    "audio_backend": "dashscope/qwen3-tts-flash",
                    "narration_voice": "my-cloned-voice",
                    "narration_speed": 1.2,
                },
            )
            assert switched.status_code == 200
            data = pm.load_project("ready")
            assert data["narration_delivery"] == "use_tts"
            assert data["audio_backend"] == "dashscope/qwen3-tts-flash"
            assert data["narration_voice"] == "my-cloned-voice"
            assert data["narration_speed"] == 1.2

            before = pm.load_project("ready")
            blank_voice = client.patch("/api/v1/projects/ready", json={"narration_voice": "  "})
            assert blank_voice.status_code == 422
            assert pm.load_project("ready") == before

    def test_patch_character_voice_binding_speech_rate_duration_and_model_settings(self, tmp_path, monkeypatch):
        """校验 character_voice_binding（含 reference_audio 落盘重载）、语速估算、集目标时长与 model_settings。"""
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        with build_projects_client(monkeypatch, pm) as client:
            resp = client.patch(
                "/api/v1/projects/ready",
                json={
                    "character_voice_binding": "reference_audio",
                    "speech_rate_units_per_second": 6.5,
                    "episode_target_duration": 120,
                    "model_settings": {"gemini-aistudio/veo-3.1": {"resolution": "1080p"}},
                },
            )
            assert resp.status_code == 200
            assert resp.json()["project"]["model_settings"] == {"gemini-aistudio/veo-3.1": {"resolution": "1080p"}}
            stored = pm.load_project("ready")
            assert stored["character_voice_binding"] == "reference_audio"
            assert stored["speech_rate_units_per_second"] == 6.5
            assert stored["episode_target_duration"] == 120
            assert stored["model_settings"]["gemini-aistudio/veo-3.1"]["resolution"] == "1080p"

            cleared = client.patch(
                "/api/v1/projects/ready",
                json={
                    "character_voice_binding": None,
                    "speech_rate_units_per_second": None,
                    "episode_target_duration": None,
                },
            )
            assert cleared.status_code == 200
            stored = pm.load_project("ready")
            assert "character_voice_binding" not in stored
            assert "speech_rate_units_per_second" not in stored
            assert "episode_target_duration" not in stored

    def test_patch_image_default_text_tiers_and_grid_storyboard_toggle(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready", generation_mode="storyboard")
        with build_projects_client(monkeypatch, pm) as client:
            updated = client.patch(
                "/api/v1/projects/ready",
                json={
                    "default_image_backend": "gemini-aistudio/nano-banana",
                    "text_backend_simple": "gemini-aistudio/gemini-3-flash-preview",
                    "text_backend_complex": "gemini-aistudio/gemini-3.1-pro-preview",
                    "default_text_backend": "gemini-aistudio/gemini-3-flash-preview",
                    "grid_storyboard": True,
                },
            )
            assert updated.status_code == 200
            data = pm.load_project("ready")
            assert data["default_image_backend"] == "gemini-aistudio/nano-banana"
            assert data["text_backend_simple"] == "gemini-aistudio/gemini-3-flash-preview"
            assert data["text_backend_complex"] == "gemini-aistudio/gemini-3.1-pro-preview"
            assert data["default_text_backend"] == "gemini-aistudio/gemini-3-flash-preview"
            assert data["grid_storyboard"] is True

            cleared = client.patch(
                "/api/v1/projects/ready",
                json={
                    "default_image_backend": "",
                    "text_backend_simple": "",
                    "text_backend_complex": "",
                    "default_text_backend": "",
                    "grid_storyboard": False,
                    "generation_mode": "reference_video",
                },
            )
            assert cleared.status_code == 200
            data = pm.load_project("ready")
            assert "default_image_backend" not in data
            assert "text_backend_simple" not in data
            assert "text_backend_complex" not in data
            assert "default_text_backend" not in data
            assert data["grid_storyboard"] is False
            assert data["generation_mode"] == "storyboard"

            rejected = client.patch("/api/v1/projects/ready", json={"default_image_backend": "no-slash"})
            assert rejected.status_code == 400
            assert rejected.json()["diagnostic"] == "field: default_image_backend"
