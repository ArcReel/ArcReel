"""Tests for projects_prompt_preview."""

import pytest

from lib.project.project_manager import ProjectManager
from server.services.admission.prompt_preview import (
    UNAVAILABLE_MISSING,
    ItemPromptPreview,
    RenderedPrompt,
    ScriptItemNotFound,
)
from tests.integration.server.routers.projects_router_support import build_projects_client, create_real_project

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestPromptPreviewEndpoint:
    def _pm(self, tmp_path) -> ProjectManager:
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            content_mode="narration",
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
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
                            "characters_in_segment": [],
                        }
                    ],
                }
            },
        )
        return pm

    def test_returns_both_sides_with_unavailable_reason_rendered(self, tmp_path, monkeypatch):
        """两侧各自作答：可渲染的给文本，不可渲染的给已翻译成品文案，不整体失败。"""

        async def _preview(project_name: str, script_file: str, item_id: str) -> ItemPromptPreview:
            assert (project_name, script_file, item_id) == ("ready", "episode_1.json", "E1S01")
            return ItemPromptPreview(
                item_id=item_id,
                content_mode="narration",
                storyboard_image=RenderedPrompt(
                    text="Style: Anime\n\n最终提示词",
                    is_text_form=True,
                    warnings=(
                        {"key": "ref_too_many_images", "params": {"count": 8, "model": "viduq2", "max_count": 7}},
                    ),
                ),
                video=RenderedPrompt(unavailable=UNAVAILABLE_MISSING),
            )

        monkeypatch.setattr("server.routers.projects.script_routes.preview_item_prompts", _preview)
        with build_projects_client(monkeypatch, self._pm(tmp_path)) as client:
            response = client.get(
                "/api/v1/projects/ready/script-items/E1S01/prompt-preview",
                params={"script_file": "episode_1.json"},
                headers={"Accept-Language": "zh"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["content_mode"] == "narration"
        assert body["storyboard_image"] == {
            "text": "Style: Anime\n\n最终提示词",
            "unavailable": None,
            "is_text_form": True,
            "warnings": ["参考图数量 8 超出 Vidu Q2 Image 上限 7，已取前 7 张"],
        }
        assert body["video"]["text"] is None
        assert body["video"]["warnings"] == []
        assert body["video"]["unavailable"] == "该分镜还没有填写提示词"

    def test_refused_generation_input_renders_single_and_mixed_gaps(self, tmp_path, monkeypatch):
        pm = self._pm(tmp_path)

        async def _single_gap(project_name: str, script_file: str, item_id: str) -> ItemPromptPreview:
            return ItemPromptPreview(
                item_id=item_id,
                content_mode="narration",
                storyboard_image=RenderedPrompt(
                    unavailable="asset_original_missing",
                    unavailable_params={"missing_text": "product: 保温杯", "gaps": []},
                ),
                video=RenderedPrompt(unavailable=UNAVAILABLE_MISSING),
            )

        monkeypatch.setattr("server.routers.projects.script_routes.preview_item_prompts", _single_gap)
        with build_projects_client(monkeypatch, pm) as client:
            single = client.get(
                "/api/v1/projects/ready/script-items/E1S01/prompt-preview",
                params={"script_file": "episode_1.json"},
                headers={"Accept-Language": "zh"},
            )
            assert single.status_code == 200
            assert single.json()["storyboard_image"]["unavailable"] == (
                "声明的原图读不到：product: 保温杯；请重新上传原图，或清除原图字段"
            )

            async def _mixed_gaps(project_name: str, script_file: str, item_id: str) -> ItemPromptPreview:
                return ItemPromptPreview(
                    item_id=item_id,
                    content_mode="narration",
                    storyboard_image=RenderedPrompt(
                        unavailable="asset_original_missing",
                        unavailable_params={
                            "gaps": [
                                {"code": "asset_original_missing", "asset_type": "product", "name": "保温杯"},
                                {"code": "reference_asset_unregistered", "asset_type": "character", "name": "Bob"},
                            ]
                        },
                    ),
                    video=RenderedPrompt(unavailable=UNAVAILABLE_MISSING),
                )

            monkeypatch.setattr("server.routers.projects.script_routes.preview_item_prompts", _mixed_gaps)
            mixed = client.get(
                "/api/v1/projects/ready/script-items/E1S01/prompt-preview",
                params={"script_file": "episode_1.json"},
                headers={"Accept-Language": "zh"},
            )
            payload = mixed.json()["storyboard_image"]
            assert "原图读不到：商品「保温杯」" in payload["unavailable"]
            assert "未登记的资产名：Bob" in payload["unavailable"]
            assert payload["gaps"] == [
                {"code": "asset_original_missing", "asset_type": "product", "name": "保温杯"},
                {"code": "reference_asset_unregistered", "asset_type": "character", "name": "Bob"},
            ]

    def test_unknown_item_is_404_and_missing_script_file_is_422(self, tmp_path, monkeypatch):
        async def _preview(project_name: str, script_file: str, item_id: str) -> ItemPromptPreview:
            raise ScriptItemNotFound(item_id)

        monkeypatch.setattr("server.routers.projects.script_routes.preview_item_prompts", _preview)
        with build_projects_client(monkeypatch, self._pm(tmp_path)) as client:
            assert (
                client.get(
                    "/api/v1/projects/ready/script-items/E9S99/prompt-preview",
                    params={"script_file": "episode_1.json"},
                ).status_code
                == 404
            )
            assert client.get("/api/v1/projects/ready/script-items/E1S01/prompt-preview").status_code == 422
