"""图片编辑 HTTP 入口预检的集成回归测试（真实 ConfigResolver + ProjectManager + GenerationQueue）。"""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from PIL import Image

from lib.artifacts.artifact_activation import activate_artifact_target_state
from lib.catalog import query as catalog_query
from lib.custom_provider import make_provider_id
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.generation.generation_queue import GenerationQueue
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.catalog_support import install_catalog, with_entry_facts
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager


def _seed_project(tmp_path: Path, name: str = "demo", **project_overrides: Any) -> ProjectManager:
    pm = ProjectManager(tmp_path)
    pm.create_project(name, content_mode="narration")
    pm.create_project_metadata(
        name,
        title="Demo",
        style="anime",
        content_mode="narration",
        aspect_ratio="9:16",
        extras={"generation_mode": "storyboard", "style_description": "anime style", **project_overrides},
    )
    project_path = pm.get_project_path(name)
    for subdir in ("characters", "scripts", "source", "drafts/episode_1"):
        (project_path / subdir).mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (4, 4)).save(project_path / "characters" / "Alice.png")
    pm.update_project(
        name,
        lambda p: p.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
            characters={"Alice": {"description": "少女", "character_sheet": "characters/Alice.png"}},
        ),
    )
    (project_path / "scripts" / "episode_1.json").write_text(
        json.dumps({"episode": 1, "content_mode": "narration", "segments": []}),
        encoding="utf-8",
    )
    (project_path / "source" / "episode_1.txt").write_text("原文", encoding="utf-8")
    (project_path / "drafts" / "episode_1" / "script_plan_segments.json").write_text(
        json.dumps({"episode": 1, "segments": []}),
        encoding="utf-8",
    )
    activate_artifact_target_state(project_path, bump_schema=False)
    return pm


def _build_app(
    monkeypatch: pytest.MonkeyPatch,
    session_factory,
    set_error_handler_sessions,
    pm: ProjectManager,
) -> tuple[FastAPI, GenerationQueue]:
    queue = GenerationQueue(session_factory=session_factory, project_manager=pm)
    bind_session_factory(monkeypatch, session_factory)
    set_error_handler_sessions(session_factory)
    use_project_manager(monkeypatch, pm)
    use_generation_queue(monkeypatch, queue)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(generate.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app, queue


class TestEditImagePreflightIntegration:
    @pytest.mark.asyncio
    async def test_builtin_model_removed_from_catalog_returns_400_reselect(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        concurrent_session_factory,
        set_error_handler_sessions,
    ) -> None:
        pm = _seed_project(tmp_path, default_image_backend="ark/retired-image-model")
        app, queue = _build_app(monkeypatch, concurrent_session_factory, set_error_handler_sessions, pm)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
                headers={"Accept-Language": "en"},
            )

        assert resp.status_code == 400, resp.text
        assert "re-select a model" in resp.json()["detail"]
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    @pytest.mark.asyncio
    async def test_builtin_model_lacking_i2i_returns_400_missing_i2i(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        concurrent_session_factory,
        set_error_handler_sessions,
    ) -> None:
        install_catalog(
            monkeypatch,
            with_entry_facts(
                catalog_query.factory_snapshot(),
                "ark",
                "doubao-seedream-4-5-251128",
                image_to_image=False,
            ),
        )
        pm = _seed_project(tmp_path, default_image_backend="ark/doubao-seedream-4-5-251128")
        app, queue = _build_app(monkeypatch, concurrent_session_factory, set_error_handler_sessions, pm)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
                headers={"Accept-Language": "en"},
            )

        assert resp.status_code == 400, resp.text
        assert "does not support image-to-image" in resp.json()["detail"]
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    @pytest.mark.asyncio
    async def test_builtin_i2i_model_without_credentials_enqueues(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        concurrent_session_factory,
        set_error_handler_sessions,
    ) -> None:
        pm = _seed_project(tmp_path, default_image_backend="ark/doubao-seedream-4-5-251128")
        app, queue = _build_app(monkeypatch, concurrent_session_factory, set_error_handler_sessions, pm)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
            )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["deduped"] is False
        stored = await queue.get_task(body["task_id"])
        assert stored is not None
        assert stored["provider_id"] == "ark"
        assert (await queue.list_tasks(project_name="demo"))["total"] == 1

    @pytest.mark.asyncio
    async def test_custom_provider_i2i_allowed_and_t2i_only_rejected(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        concurrent_session_factory,
        set_error_handler_sessions,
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

        ok_pm = _seed_project(tmp_path / "ok", name="demo-ok", image_provider_i2i=f"{provider_id}/custom-edit-model")
        ok_app, queue = _build_app(monkeypatch, concurrent_session_factory, set_error_handler_sessions, ok_pm)
        async with AsyncClient(transport=ASGITransport(app=ok_app), base_url="http://test") as ok_client:
            ok_resp = await ok_client.post(
                "/api/v1/projects/demo-ok/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
            )
        assert ok_resp.status_code == 200, ok_resp.text
        assert ok_resp.json()["deduped"] is False
        stored = await queue.get_task(ok_resp.json()["task_id"])
        assert stored is not None
        assert stored["provider_id"] == provider_id

        bad_pm = _seed_project(tmp_path / "bad", name="demo-bad", image_provider_i2i=f"{provider_id}/custom-t2i-only")
        bad_app, bad_queue = _build_app(monkeypatch, concurrent_session_factory, set_error_handler_sessions, bad_pm)
        async with AsyncClient(transport=ASGITransport(app=bad_app), base_url="http://test") as bad_client:
            bad_resp = await bad_client.post(
                "/api/v1/projects/demo-bad/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
                headers={"Accept-Language": "en"},
            )
        assert bad_resp.status_code == 400, bad_resp.text
        assert "does not support image-to-image" in bad_resp.json()["detail"]
        assert (await bad_queue.list_tasks(project_name="demo-bad"))["items"] == []
