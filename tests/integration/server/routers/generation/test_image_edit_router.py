"""图片指令式编辑端点（POST /projects/{name}/edit/image）的请求校验与真实入队契约。"""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from PIL import Image

from lib.artifacts.artifact_activation import forget_current_resource_artifact
from lib.backends.image_capabilities import builtin_image_snapshot
from lib.catalog import query as catalog_query
from lib.custom_provider import make_provider_id
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.generation.generation_queue import GenerationQueue
from lib.i18n import _ as i18n_message
from lib.project.project_manager import ProjectManager
from tests.catalog_support import install_catalog, with_entry_facts
from tests.factories import activate_project_manifest
from tests.fakes import use_image_read_bucket
from tests.integration.server.routers.generation.app_support import build_generation_app


def _script_dict() -> dict:
    def _segment(resource_id: str, storyboard_image: str | None) -> dict:
        return {
            "segment_id": resource_id,
            "episode": 1,
            "duration_seconds": 4,
            "novel_text": "风吹过旷野。",
            "image_prompt": f"scene {resource_id}",
            "characters_in_segment": [],
            "scenes": [],
            "props": [],
            "generated_assets": {"storyboard_image": storyboard_image} if storyboard_image else {},
        }

    return {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            _segment("E1S01", "storyboards/scene_E1S01.png"),
            _segment("E1S02", "storyboards/scene_E1S02_first.png"),
            _segment("E1S03", None),
        ],
    }


def _prepare_project(tmp_path: Path) -> tuple[ProjectManager, Path]:
    """按生产形态搭一个真实项目：schema 当前、剧本已绑定、已落盘的图都登记进产物清单。"""
    pm = ProjectManager(tmp_path)
    pm.create_project("demo", content_mode="narration")
    pm.create_project_metadata(
        "demo",
        title="Demo",
        style="anime",
        content_mode="narration",
        aspect_ratio="9:16",
        extras={"generation_mode": "storyboard", "style_description": "anime style"},
    )
    project_path = pm.get_project_path("demo")
    for subdir in ("storyboards", "characters", "scenes", "props", "products", "scripts", "source", "drafts/episode_1"):
        (project_path / subdir).mkdir(parents=True, exist_ok=True)
    for relative in (
        "storyboards/scene_E1S01.png",
        "storyboards/scene_E1S02_first.png",
        "characters/Alice.png",
        "scenes/祠堂.png",
        "props/玉佩.png",
        "products/保温杯.png",
    ):
        Image.new("RGB", (4, 4)).save(project_path / relative)
    pm.update_project(
        "demo",
        lambda p: p.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
            characters={"Alice": {"description": "少女", "character_sheet": "characters/Alice.png"}},
            scenes={"祠堂": {"description": "祠堂", "scene_sheet": "scenes/祠堂.png"}},
            props={"玉佩": {"description": "玉佩", "prop_sheet": "props/玉佩.png"}},
            products={"保温杯": {"description": "保温杯", "product_sheet": "products/保温杯.png"}},
        ),
    )
    (project_path / "scripts" / "episode_1.json").write_text(json.dumps(_script_dict()), encoding="utf-8")
    (project_path / "source" / "episode_1.txt").write_text("原文", encoding="utf-8")
    (project_path / "drafts" / "episode_1" / "script_plan_segments.json").write_text(
        json.dumps({"episode": 1, "segments": []}), encoding="utf-8"
    )
    activate_project_manifest(project_path)
    return pm, project_path


def _build_app(
    monkeypatch,
    pm: ProjectManager,
    db_factory,
    *,
    i2i_ready: bool = True,
) -> tuple[FastAPI, GenerationQueue]:
    async def _resolve(self, project, bucket, *, payload=None):
        assert bucket == "i2i"
        if not i2i_ready:
            raise ValueError("未找到可用的 image 供应商")
        return builtin_image_snapshot("gemini-aistudio", "gemini-3-pro-image")

    use_image_read_bucket(monkeypatch, _resolve)

    return build_generation_app(monkeypatch, pm, db_factory)


class TestEditImageEnqueue:
    async def test_asset_types_and_storyboards_enqueue_real_sqlite_tasks(self, tmp_path, monkeypatch, db_factory):
        pm, _project_path = _prepare_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        asset_cases = [("character", "Alice"), ("scene", "祠堂"), ("prop", "玉佩"), ("product", "保温杯")]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for resource_type, resource_id in asset_cases:
                resp = await client.post(
                    "/api/v1/projects/demo/edit/image",
                    json={"resource_type": resource_type, "resource_id": resource_id, "instruction": "把头发改成红色"},
                )
                assert resp.status_code == 200, f"{resource_type}: {resp.text}"
                body = resp.json()
                assert body["success"] is True
                assert body["deduped"] is False
                stored = await queue.get_task(body["task_id"])
                assert stored is not None
                assert stored["task_type"] == "image_edit"
                assert stored["media_type"] == "image"
                assert stored["resource_id"] == resource_id
                assert stored["source"] == "webui"
                assert stored["provider_id"] == "gemini-aistudio"
                assert stored["payload"]["resource_type"] == resource_type
                assert stored["payload"]["prompt"] == "把头发改成红色"

            for resource_id, instruction in (("E1S01", "去掉背景里的路人"), ("E1S02", "调亮光线")):
                resp = await client.post(
                    "/api/v1/projects/demo/edit/image",
                    json={
                        "resource_type": "storyboard",
                        "resource_id": resource_id,
                        "instruction": instruction,
                        "script_file": "episode_1.json",
                    },
                )
                assert resp.status_code == 200, resp.text
                body = resp.json()
                assert body["deduped"] is False
                stored = await queue.get_task(body["task_id"])
                assert stored is not None
                assert stored["task_type"] == "image_edit"
                assert stored["script_file"] == "episode_1.json"
                assert stored["payload"]["script_file"] == "episode_1.json"
                assert stored["payload"]["resource_type"] == "storyboard"

        assert (await queue.list_tasks(project_name="demo"))["total"] == 6


class TestEditImageValidation:
    async def test_active_asset_without_a_manifest_claim_is_not_enqueued(self, tmp_path, monkeypatch, db_factory):
        pm, project_path = _prepare_project(tmp_path)
        forget_current_resource_artifact(project_path, resource_type="characters", resource_id="Alice")
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
            )

        assert response.status_code == 400, response.text
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_active_storyboard_rejects_an_unbound_script_before_enqueue(self, tmp_path, monkeypatch, db_factory):
        pm, _project_path = _prepare_project(tmp_path)
        pm.update_project("demo", lambda p: p.update(episodes=[]))
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={
                    "resource_type": "storyboard",
                    "resource_id": "E1S01",
                    "instruction": "去掉背景里的路人",
                    "script_file": "episode_1.json",
                },
            )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == i18n_message("invalid_script_file", name="「未命名集」的剧本")
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    @pytest.mark.parametrize(
        ("body", "expected_status"),
        [
            ({"resource_type": "grid", "resource_id": "g1", "instruction": "x"}, 400),
            ({"resource_type": "character", "resource_id": "Alice", "instruction": "   "}, 400),
            ({"resource_type": "storyboard", "resource_id": "E1S01", "instruction": "x"}, 400),
            ({"resource_type": "storyboard", "resource_id": "E1S01", "instruction": "x", "script_file": "   "}, 400),
            (
                {
                    "resource_type": "storyboard",
                    "resource_id": "E1S03",
                    "instruction": "x",
                    "script_file": "episode_1.json",
                },
                400,
            ),
            ({"resource_type": "character", "resource_id": "不存在", "instruction": "x"}, 404),
            (
                {
                    "resource_type": "storyboard",
                    "resource_id": "E9S99",
                    "instruction": "x",
                    "script_file": "episode_1.json",
                },
                404,
            ),
        ],
    )
    async def test_invalid_or_missing_targets_reject_with_zero_tasks(
        self, tmp_path, monkeypatch, db_factory, body, expected_status
    ):
        pm, _project_path = _prepare_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/v1/projects/demo/edit/image", json=body)

        assert resp.status_code == expected_status, resp.text
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_missing_sheet_pointer_or_disk_file_rejects_with_zero_tasks(self, tmp_path, monkeypatch, db_factory):
        pm, project_path = _prepare_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            (project_path / "characters" / "Alice.png").unlink()
            missing_file = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "x"},
            )
            assert missing_file.status_code == 400

            pm.update_project("demo", lambda p: p["characters"]["Alice"].update(character_sheet=""))
            empty_pointer = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "x"},
            )
            assert empty_pointer.status_code == 400

        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_unavailable_i2i_provider_rejects_before_enqueue(self, tmp_path, monkeypatch, db_factory):
        pm, _ = _prepare_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory, i2i_ready=False)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "x"},
            )
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == i18n_message("image_edit_i2i_unavailable")
        assert (await queue.list_tasks(project_name="demo"))["items"] == []


class TestEditImageProviderPreflight:
    @pytest.mark.parametrize(
        ("model", "detail"),
        [
            ("retired-image-model", "re-select a model"),
            ("doubao-seedream-4-5-251128", "does not support image-to-image"),
        ],
    )
    async def test_builtin_models_rejected_before_enqueue(
        self, tmp_path, monkeypatch, concurrent_session_factory, model, detail
    ):
        if model == "doubao-seedream-4-5-251128":
            install_catalog(
                monkeypatch,
                with_entry_facts(catalog_query.factory_snapshot(), "ark", model, image_to_image=False),
            )
        pm, _ = _prepare_project(tmp_path)
        pm.update_project("demo", lambda p: p.update(default_image_backend=f"ark/{model}"))
        app, queue = build_generation_app(monkeypatch, pm, concurrent_session_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
                headers={"Accept-Language": "en"},
            )

        assert response.status_code == 400, response.text
        assert detail in response.json()["detail"]
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_custom_provider_i2i_allowed_and_t2i_only_rejected(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        concurrent_session_factory,
    ) -> None:
        async with concurrent_session_factory() as session:
            provider = CustomProvider(
                display_name="Relay",
                discovery_format="openai",
                base_url="https://relay.example.com",
                api_key="",
            )
            session.add(provider)
            await session.flush()
            session.add_all(
                [
                    CustomProviderModel(
                        provider_id=provider.id,
                        model_id="custom-edit-model",
                        display_name="Custom Edit",
                        endpoint="openai-images-edits",
                        is_default=True,
                        is_enabled=True,
                    ),
                    CustomProviderModel(
                        provider_id=provider.id,
                        model_id="custom-t2i-only",
                        display_name="Custom T2I Only",
                        endpoint="openai-images-generations",
                        is_default=False,
                        is_enabled=True,
                    ),
                ]
            )
            await session.commit()
            provider_id = make_provider_id(provider.id)

        pm, _ = _prepare_project(tmp_path)
        pm.update_project("demo", lambda p: p.update(image_provider_i2i=f"{provider_id}/custom-t2i-only"))
        app, queue = build_generation_app(monkeypatch, pm, concurrent_session_factory)
        request = {"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"}

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            rejected = await client.post(
                "/api/v1/projects/demo/edit/image", json=request, headers={"Accept-Language": "en"}
            )
            assert rejected.status_code == 400, rejected.text
            assert "does not support image-to-image" in rejected.json()["detail"]
            assert (await queue.list_tasks(project_name="demo"))["items"] == []

            pm.update_project("demo", lambda p: p.update(image_provider_i2i=f"{provider_id}/custom-edit-model"))
            accepted = await client.post("/api/v1/projects/demo/edit/image", json=request)

        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["deduped"] is False
        stored = await queue.get_task(accepted.json()["task_id"])
        assert stored is not None
        assert stored["provider_id"] == provider_id
