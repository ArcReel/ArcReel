"""图片编辑 HTTP 入口预检的集成回归测试（真实 ConfigResolver + ImageRuntime.read_bucket）。"""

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
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.catalog_support import install_catalog, with_entry_facts
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager


def _seed_project(tmp_path: Path, project_name: str = "demo", **project_overrides: Any) -> Path:
    project_path = tmp_path / "projects" / project_name
    for subdir in ("characters", "scripts", "source", "drafts/episode_1"):
        (project_path / subdir).mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (4, 4)).save(project_path / "characters" / "Alice.png")
    project: dict[str, Any] = {
        "name": project_name,
        "title": "Demo",
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "content_mode": "narration",
        "generation_mode": "storyboard",
        "style": "anime",
        "style_description": "anime style",
        "aspect_ratio": "9:16",
        "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        "characters": {"Alice": {"description": "少女", "character_sheet": "characters/Alice.png"}},
        **project_overrides,
    }
    (project_path / "project.json").write_text(json.dumps(project), encoding="utf-8")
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
    return project_path


def _build_app(
    monkeypatch: pytest.MonkeyPatch,
    session_factory,
    set_error_handler_sessions,
    data_root: Path,
) -> tuple[FastAPI, GenerationQueue]:
    bind_session_factory(monkeypatch, session_factory)
    set_error_handler_sessions(session_factory)
    use_project_manager(monkeypatch, ProjectManager(data_root))
    queue = GenerationQueue(session_factory=session_factory)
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
        _seed_project(tmp_path, default_image_backend="ark/retired-image-model")
        app, queue = _build_app(monkeypatch, concurrent_session_factory, set_error_handler_sessions, tmp_path)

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
        _seed_project(tmp_path, default_image_backend="ark/doubao-seedream-4-5-251128")
        app, queue = _build_app(monkeypatch, concurrent_session_factory, set_error_handler_sessions, tmp_path)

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
        _seed_project(tmp_path, default_image_backend="ark/doubao-seedream-4-5-251128")
        app, queue = _build_app(monkeypatch, concurrent_session_factory, set_error_handler_sessions, tmp_path)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
            )

        assert resp.status_code == 200, resp.text
        tasks = (await queue.list_tasks(project_name="demo"))["items"]
        assert len(tasks) == 1
        assert tasks[0]["provider_id"] == "ark"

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

        _seed_project(tmp_path / "ok", project_name="demo-ok", image_provider_i2i=f"{provider_id}/custom-edit-model")
        ok_app, ok_queue = _build_app(
            monkeypatch, concurrent_session_factory, set_error_handler_sessions, tmp_path / "ok"
        )
        async with AsyncClient(transport=ASGITransport(app=ok_app), base_url="http://test") as ok_client:
            ok_resp = await ok_client.post(
                "/api/v1/projects/demo-ok/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
            )
        assert ok_resp.status_code == 200, ok_resp.text
        ok_tasks = (await ok_queue.list_tasks(project_name="demo-ok"))["items"]
        assert len(ok_tasks) == 1
        assert ok_tasks[0]["provider_id"] == provider_id

        _seed_project(tmp_path / "bad", project_name="demo-bad", image_provider_i2i=f"{provider_id}/custom-t2i-only")
        bad_app, bad_queue = _build_app(
            monkeypatch, concurrent_session_factory, set_error_handler_sessions, tmp_path / "bad"
        )
        async with AsyncClient(transport=ASGITransport(app=bad_app), base_url="http://test") as bad_client:
            bad_resp = await bad_client.post(
                "/api/v1/projects/demo-bad/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
                headers={"Accept-Language": "en"},
            )
        assert bad_resp.status_code == 400, bad_resp.text
        assert "does not support image-to-image" in bad_resp.json()["detail"]
        assert (await bad_queue.list_tasks(project_name="demo-bad"))["items"] == []
