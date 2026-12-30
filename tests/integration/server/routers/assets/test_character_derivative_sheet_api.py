"""角色衍生资产图的 HTTP 面：生成入队、过期暴露、版本列表与回退、删除级联。

用真 ``ProjectManager`` 与真产物清单：这些端点的判据全都落在盘上的文件、版本快照与清单
条目上，替身替掉任何一层，断言就不再是「这条路真的成立」。
"""

import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.artifacts.artifact_manifest import ProjectArtifactManifestAdapter
from lib.backends.image_capabilities import builtin_image_snapshot
from lib.generation.generation_queue import GenerationQueue
from lib.project.asset_derivatives import (
    derivative_artifact_key,
    derivative_sheet_relative_path,
    derivative_version_dir,
)
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.assets import characters, scenes
from server.routers.generation import generate
from server.routers.projects import versions
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import use_generation_queue, use_image_read_bucket, use_project_manager
from tests.integration.server.derivative_sheet_support import (
    read_project_json,
    run_derivative_generation,
    seed_derivative_project,
    solid_png_bytes,
)

_SHEET_PATH = derivative_sheet_relative_path("character", "阿岚", "战斗装")
_ARTIFACT_KEY = derivative_artifact_key("character", "阿岚", "战斗装")
_VERSION_DIR = derivative_version_dir("character", "阿岚")


def _client(monkeypatch, pm, bound_db_factory) -> tuple[TestClient, GenerationQueue]:
    async def _read_bucket(self, project, bucket, *, payload=None):
        del self, project, bucket, payload
        return builtin_image_snapshot("dashscope", "qwen-image-2.0")

    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    use_project_manager(monkeypatch, pm)
    use_image_read_bucket(monkeypatch, _read_bucket)
    use_generation_queue(monkeypatch, queue)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    for module in (characters, scenes, generate, versions):
        app.include_router(module.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app), queue


class TestDerivativeGenerationEnqueue:
    def test_scene_view_uses_base_scene_with_no_style_or_character_layout(
        self, tmp_path, monkeypatch, bound_db_factory
    ):
        pm, _ = seed_derivative_project(
            tmp_path, asset_type="scene", owner="客厅", derivative="反打", description="从窗边望向门口"
        )
        client, queue = _client(monkeypatch, pm, bound_db_factory)
        with client:
            preview = client.post(
                "/api/v1/projects/demo/scenes/客厅/derivatives/反打/prompt-preview",
                json={"description": "从窗边望向门口"},
            )
            response = client.post("/api/v1/projects/demo/generate/scene/客厅/derivatives/反打")
        assert response.status_code == 200, response.text
        task = asyncio.run(queue.get_task(response.json()["task_id"]))
        assert task
        assert (task["task_type"], task["resource_id"]) == ("scene_derivative", "客厅/反打")
        prompt = task["payload"]["prompt"]
        assert preview.json()["text"] == prompt
        assert "从窗边望向门口" in prompt
        assert "Avoid: 出镜人物、" in prompt
        assert "三视图" not in prompt
        assert "Style:" not in prompt

    def test_enqueues_a_derivative_task_addressed_by_the_compound_id(self, tmp_path, monkeypatch, bound_db_factory):
        pm, _project_path = seed_derivative_project(tmp_path)
        client, queue = _client(monkeypatch, pm, bound_db_factory)
        with client:
            response = client.post("/api/v1/projects/demo/generate/character/阿岚/derivatives/战斗装")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["deduped"] is False
        tasks = asyncio.run(queue.list_tasks(project_name="demo"))["items"]
        assert len(tasks) == 1
        task = asyncio.run(queue.get_task(body["task_id"]))
        assert task is not None
        assert task["task_type"] == "character_derivative"
        assert task["resource_id"] == "阿岚/战斗装"
        assert task["media_type"] == "image"

    @pytest.mark.parametrize(
        ("locale", "fragment"),
        [("zh", "资产图"), ("en", "asset sheet"), ("vi", "hình tài sản")],
    )
    def test_ontology_without_a_sheet_is_refused_in_every_locale(
        self, tmp_path, monkeypatch, bound_db_factory, locale, fragment
    ):
        pm, _project_path = seed_derivative_project(tmp_path, with_owner_sheet=False)
        client, queue = _client(monkeypatch, pm, bound_db_factory)
        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/character/阿岚/derivatives/战斗装",
                headers={"Accept-Language": locale},
            )

        assert response.status_code == 400, response.text
        assert fragment in response.json()["detail"]
        assert asyncio.run(queue.list_tasks(project_name="demo"))["items"] == []


class TestDerivativeDeleteCascade:
    """登记消失后那张图再无入口：图、版本快照与清单条目同一次删除里一起清掉。"""

    def _assert_purged(self, project_path: Path) -> None:
        assert not (project_path / _SHEET_PATH).exists()
        assert not (project_path / _VERSION_DIR).exists()
        assert ProjectArtifactManifestAdapter(project_path).get_entry(_ARTIFACT_KEY) is None

    def test_deleting_the_derivative_purges_its_image_versions_and_claim(self, tmp_path, monkeypatch, bound_db_factory):
        pm, project_path = seed_derivative_project(tmp_path)
        run_derivative_generation(pm, project_path, monkeypatch)
        assert (project_path / _VERSION_DIR).is_dir()

        client, _ = _client(monkeypatch, pm, bound_db_factory)
        with client:
            response = client.delete("/api/v1/projects/demo/characters/阿岚/derivatives/战斗装")

        assert response.status_code == 200, response.text
        self._assert_purged(project_path)
        assert read_project_json(project_path)["characters"]["阿岚"]["derivatives"] == {}


class TestDerivativeRenameCascade:
    """衍生图的三样坐标都含名字：改名后图、版本历史与清单键必须一起落到新坐标。"""

    def test_renaming_onto_an_occupied_image_is_refused_and_changes_nothing(
        self, tmp_path, monkeypatch, bound_db_factory
    ):
        pm, project_path = seed_derivative_project(tmp_path)
        sheet = run_derivative_generation(pm, project_path, monkeypatch)
        orphan = project_path / derivative_sheet_relative_path("character", "阿岚", "夜行装")
        orphan.write_bytes(solid_png_bytes((1, 2, 3)))

        client, _ = _client(monkeypatch, pm, bound_db_factory)
        with client:
            response = client.post(
                "/api/v1/projects/demo/characters/阿岚/derivatives/战斗装/rename",
                json={"new_name": "夜行装"},
            )

        assert response.status_code == 409, response.text
        assert (project_path / _SHEET_PATH).read_bytes() == sheet
        assert orphan.read_bytes() == solid_png_bytes((1, 2, 3))
        assert "战斗装" in read_project_json(project_path)["characters"]["阿岚"]["derivatives"]
        assert ProjectArtifactManifestAdapter(project_path).get_entry(_ARTIFACT_KEY) is not None
