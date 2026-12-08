"""Tests for projects_update_fields."""

import pytest

from tests.integration.server.routers.projects_router_support import (
    _FakePM,
    build_projects_client,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestProjectsRouter:
    @pytest.mark.parametrize("field", ["default_duration", "episode_target_duration", "target_duration"])
    @pytest.mark.parametrize("value", [True, False, 120.0])
    def test_patch_rejects_non_integer_durations(self, tmp_path, monkeypatch, field, value):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            response = client.patch("/api/v1/projects/ready", json={field: value})
            assert response.status_code == 422
            (error,) = response.json()["detail"]
            assert error["loc"] == ["body", field]
            assert "duration must be an integer" in error["msg"]

    def test_patch_rejects_boolean_narration_speed(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            response = client.patch("/api/v1/projects/ready", json={"narration_speed": True})
            assert response.status_code == 422
            (error,) = response.json()["detail"]
            assert error["loc"] == ["body", "narration_speed"]
            assert "must be a number" in error["msg"]

    def test_update_project_with_style_template_id_expands_and_clears_image(self, tmp_path, monkeypatch):
        """PATCH style_template_id：写入 id + 展开 prompt 到 style，并清掉 style_image/description。"""
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"]["style_image"] = "style_reference.png"
        fake_pm.project_data["ready"]["style_description"] = "old desc"

        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch(
                "/api/v1/projects/ready",
                json={"style_template_id": "live_zhang_yimou"},
            )
            assert resp.status_code == 200
            data = fake_pm.project_data["ready"]
            assert data["style_template_id"] == "live_zhang_yimou"
            assert "张艺谋" in data["style"]
            assert "style_image" not in data
            assert "style_description" not in data

    def test_update_project_with_unknown_template_id_returns_400(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, _FakePM(tmp_path))
        with client:
            resp = client.patch(
                "/api/v1/projects/ready",
                json={"style_template_id": "no_such_template"},
            )
            assert resp.status_code == 400

    def test_update_project_clear_style_template(self, tmp_path, monkeypatch):
        """PATCH style_template_id=null：同时清掉 id 与派生的 style 长文本。"""
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"]["style_template_id"] = "live_premium_drama"
        fake_pm.project_data["ready"]["style"] = "画风：真人电视剧风格，精品短剧画风，大师级构图"

        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch(
                "/api/v1/projects/ready",
                json={"style_template_id": None},
            )
            assert resp.status_code == 200
            data = fake_pm.project_data["ready"]
            assert "style_template_id" not in data
            assert data["style"] == ""

    def test_update_project_clear_style_image(self, tmp_path, monkeypatch):
        """PATCH clear_style_image=true：清掉 style_image 与 style_description。"""
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"]["style_image"] = "style_reference.png"
        fake_pm.project_data["ready"]["style_description"] = "some desc"

        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch(
                "/api/v1/projects/ready",
                json={"clear_style_image": True},
            )
            assert resp.status_code == 200
            data = fake_pm.project_data["ready"]
            assert "style_image" not in data
            assert "style_description" not in data

    def test_update_project_switches_to_tts_with_snapshot(self, tmp_path, monkeypatch):
        """PATCH 改为 TTS 配音并写入模型 / 音色 / 语速快照。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch(
                "/api/v1/projects/ready",
                json={
                    "narration_delivery": "use_tts",
                    "audio_backend": "dashscope/qwen3-tts-flash",
                    "narration_voice": "my-cloned-voice",
                    "narration_speed": 1.2,
                },
            )
            assert resp.status_code == 200
            data = fake_pm.project_data["ready"]
            assert data["narration_delivery"] == "use_tts"
            assert data["audio_backend"] == "dashscope/qwen3-tts-flash"
            assert data["narration_voice"] == "my-cloned-voice"
            assert data["narration_speed"] == 1.2

    def test_switching_to_post_production_keeps_tts_snapshot(self, tmp_path, monkeypatch):
        """改为后期配音只改交付方式，快照保留，已有旁白配音的依据照旧可复算。"""
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"].update(
            narration_delivery="use_tts",
            audio_backend="dashscope/qwen3-tts-flash",
            narration_voice="Cherry",
            narration_speed=1.2,
        )
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"narration_delivery": "post_production"})
            assert resp.status_code == 200
            data = fake_pm.project_data["ready"]
            assert data["narration_delivery"] == "post_production"
            assert data["audio_backend"] == "dashscope/qwen3-tts-flash"
            assert data["narration_voice"] == "Cherry"
            assert data["narration_speed"] == 1.2

    @pytest.mark.parametrize(
        ("patch", "status"),
        [
            ({"narration_voice": "Cherry"}, 422),
            ({"narration_delivery": "use_tts", "audio_backend": "dashscope", "narration_voice": "Cherry"}, 400),
            ({"audio_backend": None, "narration_voice": "Cherry"}, 422),
            ({"narration_delivery": None}, 422),
        ],
    )
    def test_update_project_rejects_incomplete_tts_config(self, tmp_path, monkeypatch, patch, status):
        """TTS 配音必须带完整快照，交付方式不可清空；拒绝时整次 PATCH 不写回。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json=patch)
            assert resp.status_code == status
            assert "narration_delivery" not in fake_pm.project_data["ready"]
            assert "audio_backend" not in fake_pm.project_data["ready"]

    def test_tts_project_clears_model_and_voice_together(self, tmp_path, monkeypatch):
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"].update(
            narration_delivery="use_tts",
            audio_backend="dashscope/qwen3-tts-flash",
            narration_voice="Cherry",
        )
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            assert client.patch("/api/v1/projects/ready", json={"narration_voice": "  "}).status_code == 422
            assert fake_pm.project_data["ready"]["audio_backend"] == "dashscope/qwen3-tts-flash"
            assert fake_pm.project_data["ready"]["narration_voice"] == "Cherry"

            assert client.patch("/api/v1/projects/ready", json={"audio_backend": None}).status_code == 200
            assert "narration_voice" not in fake_pm.project_data["ready"]
            assert "audio_backend" not in fake_pm.project_data["ready"]

    def test_update_project_clears_tts_speed(self, tmp_path, monkeypatch):
        """语速 null = 不向供应商传语速，从快照中移除，不回落全局默认。"""
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"].update(
            narration_delivery="use_tts",
            audio_backend="dashscope/qwen3-tts-flash",
            narration_voice="Cherry",
            narration_speed=1.2,
        )
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"narration_speed": None})
            assert resp.status_code == 200
            assert "narration_speed" not in fake_pm.project_data["ready"]

    def test_update_project_persists_character_voice_binding(self, tmp_path, monkeypatch):
        """PATCH 角色声音绑定方式：合法枚举写入，空值回落默认（从 project.json 移除）。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"character_voice_binding": "reference_audio"})
            assert resp.status_code == 200
            assert fake_pm.project_data["ready"]["character_voice_binding"] == "reference_audio"

            resp = client.patch("/api/v1/projects/ready", json={"character_voice_binding": None})
            assert resp.status_code == 200
            assert "character_voice_binding" not in fake_pm.project_data["ready"]

    def test_update_project_rejects_unknown_character_voice_binding(self, tmp_path, monkeypatch):
        """非法枚举 422，且不写回 project.json。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"character_voice_binding": "native"})
            assert resp.status_code == 422
            assert "character_voice_binding" not in fake_pm.project_data["ready"]

    def test_update_project_rejects_non_positive_narration_speed(self, tmp_path, monkeypatch):
        """语速 0/负数应 422，且不写回 project.json。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"narration_speed": 0})
            assert resp.status_code == 422
            assert "narration_speed" not in fake_pm.project_data["ready"]

    def test_update_project_persists_and_clears_speech_rate(self, tmp_path, monkeypatch):
        """PATCH 口播语速估算：区间内写入 project.json，null 清除回落语言默认。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"speech_rate_units_per_second": 6.5})
            assert resp.status_code == 200
            assert fake_pm.project_data["ready"]["speech_rate_units_per_second"] == 6.5

            resp = client.patch("/api/v1/projects/ready", json={"speech_rate_units_per_second": None})
            assert resp.status_code == 200
            assert "speech_rate_units_per_second" not in fake_pm.project_data["ready"]

    @pytest.mark.parametrize("bad", [0, -1, 20.5, 1000])
    def test_update_project_rejects_out_of_range_speech_rate(self, tmp_path, monkeypatch, bad):
        """口播语速估算越界（≤0 或 >20）应 422，且不写回 project.json。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"speech_rate_units_per_second": bad})
            assert resp.status_code == 422
            assert "speech_rate_units_per_second" not in fake_pm.project_data["ready"]

    @pytest.mark.parametrize("value", [True, False])
    def test_update_project_rejects_boolean_speech_rate(self, tmp_path, monkeypatch, value):
        """PATCH 同样拒布尔：否则 true 会作为 1.0 落盘、false 被当成未填静默跳过。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"speech_rate_units_per_second": value})
            assert resp.status_code == 422
            assert "speech_rate_units_per_second" not in fake_pm.project_data["ready"]

    def test_update_project_persists_and_clears_episode_target_duration(self, tmp_path, monkeypatch):
        """PATCH 单集目标时长：区间内写入 project.json，null 清除回落「未设目标」。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"episode_target_duration": 120})
            assert resp.status_code == 200
            assert fake_pm.project_data["ready"]["episode_target_duration"] == 120

            resp = client.patch("/api/v1/projects/ready", json={"episode_target_duration": None})
            assert resp.status_code == 200
            assert "episode_target_duration" not in fake_pm.project_data["ready"]

    @pytest.mark.parametrize("bad", [5, 900, 0, -30])
    def test_update_project_rejects_out_of_range_episode_target_duration(self, tmp_path, monkeypatch, bad):
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"episode_target_duration": bad})
            assert resp.status_code == 422
            assert "episode_target_duration" not in fake_pm.project_data["ready"]

    def test_update_project_rejects_invalid_audio_backend(self, tmp_path, monkeypatch):
        """TTS 模型非法 provider 应 400（复用 backend 格式校验）。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch("/api/v1/projects/ready", json={"audio_backend": "garbage"})
            assert resp.status_code == 400

    def test_update_project_clear_style_combined(self, tmp_path, monkeypatch):
        """一次性清空所有风格：style_template_id=null + clear_style_image=true。"""
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"]["style_template_id"] = "live_premium_drama"
        fake_pm.project_data["ready"]["style"] = "画风：..."
        fake_pm.project_data["ready"]["style_image"] = "style_reference.png"
        fake_pm.project_data["ready"]["style_description"] = "some desc"

        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            resp = client.patch(
                "/api/v1/projects/ready",
                json={"style_template_id": None, "clear_style_image": True},
            )
            assert resp.status_code == 200
            data = fake_pm.project_data["ready"]
            assert "style_template_id" not in data
            assert data["style"] == ""
            assert "style_image" not in data
            assert "style_description" not in data

    def test_patch_image_default_layer_set_and_clear(self, tmp_path, monkeypatch):
        """项目默认图片模型可设置 / 清除；格式非法与非图片模型均 400。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            updated = client.patch(
                "/api/v1/projects/ready",
                json={"default_image_backend": "gemini-aistudio/nano-banana"},
            )
            assert updated.status_code == 200
            assert fake_pm.project_data["ready"]["default_image_backend"] == "gemini-aistudio/nano-banana"

            cleared = client.patch("/api/v1/projects/ready", json={"default_image_backend": ""})
            assert cleared.status_code == 200
            assert "default_image_backend" not in fake_pm.project_data["ready"]

            rejected = client.patch("/api/v1/projects/ready", json={"default_image_backend": "no-slash"})
            assert rejected.status_code == 400
            assert rejected.json()["diagnostic"] == "field: default_image_backend"

            wrong_media = client.patch(
                "/api/v1/projects/ready",
                json={"default_image_backend": "gemini-aistudio/veo-3.1-generate-preview"},
            )
            assert wrong_media.status_code == 400

    def test_patch_text_tier_fields_set_and_clear(self, tmp_path, monkeypatch):
        """项目级档位 / 默认模型三字段可设置；空值 = 清除、继承全局。"""
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            updated = client.patch(
                "/api/v1/projects/ready",
                json={
                    "text_backend_simple": "gemini-aistudio/gemini-3-flash-preview",
                    "text_backend_complex": "gemini-aistudio/gemini-3.1-pro-preview",
                    "default_text_backend": "gemini-aistudio/gemini-3-flash-preview",
                },
            )
            assert updated.status_code == 200
            data = fake_pm.project_data["ready"]
            assert data["text_backend_simple"] == "gemini-aistudio/gemini-3-flash-preview"
            assert data["text_backend_complex"] == "gemini-aistudio/gemini-3.1-pro-preview"
            assert data["default_text_backend"] == "gemini-aistudio/gemini-3-flash-preview"

            cleared = client.patch(
                "/api/v1/projects/ready",
                json={"text_backend_simple": "", "text_backend_complex": "", "default_text_backend": ""},
            )
            assert cleared.status_code == 200
            data = fake_pm.project_data["ready"]
            assert "text_backend_simple" not in data
            assert "text_backend_complex" not in data
            assert "default_text_backend" not in data

            rejected = client.patch(
                "/api/v1/projects/ready",
                json={"text_backend_complex": "no-slash"},
            )
            assert rejected.status_code == 400

    def test_video_bucket_field_rejects_non_video_model(self, tmp_path, monkeypatch):
        fake_pm = _FakePM(tmp_path)
        client = build_projects_client(monkeypatch, fake_pm)

        with client:
            rejected = client.patch(
                "/api/v1/projects/ready",
                json={"video_provider_i2v": "gemini-aistudio/gemini-3.1-flash-image"},
            )
            assert rejected.status_code == 400

    def test_patch_toggles_grid_storyboard_but_not_route(self, tmp_path, monkeypatch):
        fake_pm = _FakePM(tmp_path)
        fake_pm.project_data["ready"]["generation_mode"] = "storyboard"
        client = build_projects_client(monkeypatch, fake_pm)
        with client:
            on = client.patch("/api/v1/projects/ready", json={"grid_storyboard": True})
            assert on.status_code == 200
            assert fake_pm.project_data["ready"]["grid_storyboard"] is True

            off = client.patch("/api/v1/projects/ready", json={"grid_storyboard": False})
            assert off.status_code == 200
            assert fake_pm.project_data["ready"]["grid_storyboard"] is False

            route = client.patch("/api/v1/projects/ready", json={"generation_mode": "reference_video"})
            assert route.status_code == 200
            assert fake_pm.project_data["ready"]["generation_mode"] == "storyboard"
