"""图片指令式编辑端点（POST /projects/{name}/edit/image）的请求校验与入队行为。"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from lib.backends.image_capabilities import builtin_image_snapshot
from lib.catalog.errors import ModelNotInCatalogError
from lib.generation.generation_queue import GenerationQueue
from lib.i18n import _ as i18n_message
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import activate_project_manifest
from tests.fakes import use_generation_queue, use_image_read_bucket, use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _project_dict() -> dict[str, Any]:
    return {
        "name": "demo",
        "title": "Demo",
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "content_mode": "narration",
        "generation_mode": "storyboard",
        "style": "anime",
        "style_description": "anime style",
        "aspect_ratio": "9:16",
        "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        "characters": {"Alice": {"description": "少女", "character_sheet": "characters/Alice.png"}},
        "scenes": {"祠堂": {"description": "祠堂", "scene_sheet": "scenes/祠堂.png"}},
        "props": {"玉佩": {"description": "玉佩", "prop_sheet": "props/玉佩.png"}},
        "products": {"保温杯": {"description": "保温杯", "product_sheet": "products/保温杯.png"}},
    }


def _script_dict() -> dict[str, Any]:
    def _segment(resource_id: str, storyboard_image: str | None) -> dict[str, Any]:
        return {
            "segment_id": resource_id,
            "episode": 1,
            "image_prompt": {
                "scene": f"scene {resource_id}",
                "composition": {"shot_type": "medium", "lighting": "natural", "ambiance": "calm"},
            },
            "characters_in_segment": [],
            "scenes": [],
            "props": [],
            "segment_break": True,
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


def _prepare_files(tmp_path: Path, *, project_overrides: dict[str, Any] | None = None) -> Path:
    """按生产形态搭一个项目：schema 当前、剧本已绑定、已落盘的图都登记进产物清单。"""
    project_path = tmp_path / "projects" / "demo"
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
    project = _project_dict()
    if project_overrides:
        project.update(project_overrides)
    (project_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    (project_path / "scripts" / "episode_1.json").write_text(
        json.dumps(_script_dict(), ensure_ascii=False), encoding="utf-8"
    )
    (project_path / "source" / "episode_1.txt").write_text("原文", encoding="utf-8")
    (project_path / "drafts" / "episode_1" / "script_plan_segments.json").write_text(
        json.dumps({"episode": 1, "segments": []}), encoding="utf-8"
    )
    activate_project_manifest(project_path)
    return project_path


def _queued(queue: GenerationQueue) -> list[dict[str, Any]]:
    return asyncio.run(queue.list_tasks(project_name="demo"))["items"]


def _setup_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_factory,
    *,
    i2i_ready: bool = True,
    resolve_error: Exception | None = None,
    project_overrides: dict[str, Any] | None = None,
) -> tuple[TestClient, GenerationQueue, ProjectManager, Path]:
    project_path = _prepare_files(tmp_path, project_overrides=project_overrides)
    pm = ProjectManager(tmp_path)
    queue = GenerationQueue(session_factory=db_factory)
    use_project_manager(monkeypatch, pm)
    use_generation_queue(monkeypatch, queue)

    async def _resolve(self, project, bucket, *, payload=None):
        assert bucket == "i2i"
        if resolve_error is not None:
            raise resolve_error
        if not i2i_ready:
            raise ValueError("未找到可用的 image 供应商")
        return builtin_image_snapshot("gemini-aistudio", "gemini-3-pro-image")

    use_image_read_bucket(monkeypatch, _resolve)

    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(generate.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app, raise_server_exceptions=False), queue, pm, project_path


class TestEditImageEnqueue:
    def test_asset_types_enqueue_success(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        cases = [("character", "Alice"), ("scene", "祠堂"), ("prop", "玉佩"), ("product", "保温杯")]
        with client:
            for resource_type, resource_id in cases:
                resp = client.post(
                    "/api/v1/projects/demo/edit/image",
                    json={"resource_type": resource_type, "resource_id": resource_id, "instruction": "把头发改成红色"},
                )
                assert resp.status_code == 200, f"{resource_type}: {resp.text}"
                body = resp.json()
                assert body["success"] is True
                task = asyncio.run(queue.get_task(body["task_id"]))
                assert task is not None
                assert task["task_type"] == "image_edit"
                assert task["media_type"] == "image"
                assert task["resource_id"] == resource_id
                assert task["source"] == "webui"
                assert task["payload"]["resource_type"] == resource_type
                assert task["payload"]["prompt"] == "把头发改成红色"
                assert task["provider_id"] == "gemini-aistudio"
        assert len(_queued(queue)) == len(cases)

    def test_storyboard_enqueue_success_carries_script_file(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={
                    "resource_type": "storyboard",
                    "resource_id": "E1S01",
                    "instruction": "去掉背景里的路人",
                    "script_file": "episode_1.json",
                },
            )
            assert resp.status_code == 200, resp.text
            task = asyncio.run(queue.get_task(resp.json()["task_id"]))
            assert task is not None
            assert task["task_type"] == "image_edit"
            assert task["script_file"] == "episode_1.json"
            assert task["payload"]["script_file"] == "episode_1.json"
            assert task["payload"]["resource_type"] == "storyboard"

    def test_storyboard_pointer_path_accepted(self, tmp_path, monkeypatch, db_factory):
        """generated_assets.storyboard_image 指向非 canonical 路径（旧宫格项目）也可编辑。"""
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={
                    "resource_type": "storyboard",
                    "resource_id": "E1S02",
                    "instruction": "调亮光线",
                    "script_file": "episode_1.json",
                },
            )
            assert resp.status_code == 200, resp.text
            assert len(_queued(queue)) == 1


class TestEditImageValidation:
    def test_active_asset_without_a_manifest_claim_is_not_enqueued(self, tmp_path, monkeypatch, db_factory):
        from lib.artifacts.artifact_manifest import ArtifactComparison, ArtifactKey, ArtifactStatus

        comparisons = []

        class _Currency:
            def compare(self, key, *, artifact_path):
                comparisons.append((key, artifact_path))
                return ArtifactComparison(status=ArtifactStatus.MISSING, artifact_path=artifact_path)

            def resolve_usable_entry(self, key, *, artifact_path):
                self.compare(key, artifact_path=artifact_path)
                return

        monkeypatch.setattr(generate, "active_artifact_currency_resolver", lambda *_args: _Currency())
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            response = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "换发色"},
            )

        assert response.status_code == 400, response.text
        assert comparisons == [(ArtifactKey.asset_sheet("character", "Alice"), "characters/Alice.png")]
        assert _queued(queue) == []

    def test_active_storyboard_rejects_an_unbound_script_before_enqueue(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(
            tmp_path, monkeypatch, db_factory, project_overrides={"episodes": []}
        )

        with client:
            response = client.post(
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
        assert _queued(queue) == []

    def test_resource_type_whitelist_400(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "grid", "resource_id": "g1", "instruction": "x"},
            )
            assert resp.status_code == 400
            assert _queued(queue) == []

    def test_blank_instruction_400(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "   "},
            )
            assert resp.status_code == 400
            assert _queued(queue) == []

    def test_storyboard_requires_script_file_400(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "storyboard", "resource_id": "E1S01", "instruction": "x"},
            )
            assert resp.status_code == 400
            assert _queued(queue) == []

    def test_storyboard_blank_script_file_400(self, tmp_path, monkeypatch, db_factory):
        """script_file 为纯空白字符串时应等同未提供，不能绕过必填校验。"""
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "storyboard", "resource_id": "E1S01", "instruction": "x", "script_file": "   "},
            )
            assert resp.status_code == 400
            assert _queued(queue) == []

    def test_i2i_unavailable_400_no_task(self, tmp_path, monkeypatch, db_factory):
        """i2i 槽解析不出供应商：入队前 fail-fast，不创建任务。"""
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory, i2i_ready=False)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "x"},
            )
            assert resp.status_code == 400, resp.text
            assert _queued(queue) == []

    def test_model_not_in_catalog_asks_to_reselect(self, tmp_path, monkeypatch, db_factory):
        """项目引用的图片模型已不在供应商清单中：要求重新选择模型，不说成「i2i 不可用」，不创建任务。"""
        error = ModelNotInCatalogError(provider_id="openai", model_id="gpt-image-retired", media_type="image")
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory, resolve_error=error)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "x"},
                headers={"Accept-Language": "en"},
            )
            assert resp.status_code == 400, resp.text
            assert "re-select a model" in resp.json()["detail"]
            assert _queued(queue) == []

    def test_no_current_image_400(self, tmp_path, monkeypatch, db_factory):
        """目标资源无 current 图（sheet 未设置 / 分镜图文件不存在）时拒绝入队。"""
        client, queue, pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        pm.update_project("demo", lambda project: project["characters"]["Alice"].__setitem__("character_sheet", ""))

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "x"},
            )
            assert resp.status_code == 400
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={
                    "resource_type": "storyboard",
                    "resource_id": "E1S03",
                    "instruction": "x",
                    "script_file": "episode_1.json",
                },
            )
            assert resp.status_code == 400
            assert _queued(queue) == []

    def test_sheet_file_missing_on_disk_400(self, tmp_path, monkeypatch, db_factory):
        """sheet 字段有值但文件不在磁盘上：同样按无 current 图拒绝。"""
        client, queue, _pm, project_path = _setup_client(tmp_path, monkeypatch, db_factory)
        (project_path / "characters" / "Alice.png").unlink()

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "Alice", "instruction": "x"},
            )
            assert resp.status_code == 400
            assert _queued(queue) == []

    def test_asset_not_found_404(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={"resource_type": "character", "resource_id": "不存在", "instruction": "x"},
            )
            assert resp.status_code == 404
            assert _queued(queue) == []

    def test_segment_not_found_404(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _project_path = _setup_client(tmp_path, monkeypatch, db_factory)

        with client:
            resp = client.post(
                "/api/v1/projects/demo/edit/image",
                json={
                    "resource_type": "storyboard",
                    "resource_id": "E9S99",
                    "instruction": "x",
                    "script_file": "episode_1.json",
                },
            )
            assert resp.status_code == 404
            assert _queued(queue) == []
