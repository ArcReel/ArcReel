"""自定义调用端点 API：定义 CRUD、被引用拒删、保存前确认。

零封套贯穿全部用例——请求体与 ``definition`` 响应字段都是定义 JSON 原样。
"""

from collections.abc import Generator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from lib.db import get_async_session
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.providers import custom_endpoints, custom_providers
from server.routers.system import system_config
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import comfyui_api_workflow, comfyui_endpoint_definition, custom_endpoint_definition


@pytest.fixture
def endpoints_app(db_engine, set_error_handler_sessions) -> FastAPI:
    """绑定内存数据库的应用，同时挂端点路由与供应商路由（目录用例要读同一个库）。

    错误处理器自开会话加载显示名目录，也指向这个库。
    """
    session_factory = async_sessionmaker(db_engine, expire_on_commit=False)
    set_error_handler_sessions(session_factory)
    app = FastAPI()

    async def _override_session():
        async with session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_async_session] = _override_session
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="test", sub="test", role="admin")
    app.dependency_overrides[system_config.get_app_version_reader] = lambda: lambda: "0.30.0"
    app.include_router(custom_endpoints.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(custom_providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return app


@pytest.fixture
def endpoints_client(endpoints_app: FastAPI) -> Generator[TestClient]:
    with TestClient(endpoints_app) as client:
        yield client


@pytest.fixture
async def attach_model(db_engine):
    """把一个自定义模型行挂到指定 endpoint 键上，制造删除时的引用。

    ``discovery_format`` 决定这条挂接的供应商协议，用于「端点 × 供应商协议」的配对用例。
    """
    session_factory = async_sessionmaker(db_engine, expire_on_commit=False)

    async def _attach(endpoint_key: str, discovery_format: str = "openai") -> int:
        async with session_factory() as session:
            repo = CustomProviderRepository(session)
            provider = await repo.create_provider(
                display_name="中转站",
                discovery_format=discovery_format,
                base_url="https://api.example.com",
                api_key="sk-test",
                models=[
                    {
                        "model_id": "demo-video",
                        "display_name": "演示视频模型",
                        "endpoint": endpoint_key,
                    }
                ],
            )
            await session.commit()
            models = await repo.list_models(provider.id)
            return models[0].id

    return _attach


def _comfyui_image_definition() -> dict:
    """一份产图的 ComfyUI 定义：视频专属的语义键摘干净，否则媒体类型白名单先拦下它。"""
    definition = comfyui_endpoint_definition(media_type="image")
    for key in ("start_image", "end_image", "frames", "fps"):
        definition["bindings"].pop(key, None)
    return definition


def _create(client: TestClient, definition: dict[str, Any]) -> dict[str, Any]:
    resp = client.post("/api/v1/custom-endpoints", json=definition)
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestCreate:
    def test_custom_endpoint_key_can_be_attached_to_provider_model(self, endpoints_client: TestClient):
        definition = custom_endpoint_definition()
        endpoint = _create(endpoints_client, definition)
        assert endpoint["definition"] == definition
        exported = endpoints_client.get(f"/api/v1/custom-endpoints/{endpoint['id']}")
        assert exported.status_code == 200
        assert exported.json()["definition"] == definition

        response = endpoints_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "Relay",
                "discovery_format": "openai",
                "base_url": "https://relay.test",
                "api_key": "secret",
                "models": [
                    {
                        "model_id": "video-x",
                        "display_name": "Video X",
                        "endpoint": endpoint["key"],
                        "is_default": True,
                    }
                ],
            },
        )

        assert response.status_code == 201, response.text
        model = response.json()["models"][0]
        assert model["endpoint"] == endpoint["key"]
        assert model["system_capabilities"]["first_frame"] is True
        assert model["system_capabilities"]["text_to_video"] is True

    def test_invalid_definition_returns_diagnostics(self, endpoints_client: TestClient):
        definition = custom_endpoint_definition()
        definition["auth"] = {"headers": {"Authorization": "Bearer sk-live-1234"}}

        resp = endpoints_client.post("/api/v1/custom-endpoints", json=definition)

        assert resp.status_code == 422
        codes = [error["code"] for error in resp.json()["diagnostic"]["errors"]]
        assert "auth_without_api_key" in codes


class TestUpdate:
    def test_missing_endpoint_returns_404(self, endpoints_client: TestClient):
        resp = endpoints_client.put("/api/v1/custom-endpoints/404", json=custom_endpoint_definition())

        assert resp.status_code == 404


class TestDelete:
    async def test_reference_blocks_delete_until_removed(self, endpoints_client: TestClient, attach_model, db_engine):
        created = _create(endpoints_client, custom_endpoint_definition())
        model_id = await attach_model(created["key"])

        resp = endpoints_client.delete(f"/api/v1/custom-endpoints/{created['id']}")

        assert resp.status_code == 409
        assert resp.json()["diagnostic"]["references"] == [
            {
                "provider_id": 1,
                "provider_display_name": "中转站",
                "model_id": "demo-video",
                "model_display_name": "演示视频模型",
            }
        ]

        session_factory = async_sessionmaker(db_engine, expire_on_commit=False)
        async with session_factory() as session:
            await CustomProviderRepository(session).delete_model(model_id)
            await session.commit()

        resp = endpoints_client.delete(f"/api/v1/custom-endpoints/{created['id']}")

        assert resp.status_code == 204
        assert endpoints_client.get(f"/api/v1/custom-endpoints/{created['id']}").status_code == 404

    def test_missing_endpoint_returns_404(self, endpoints_client: TestClient):
        resp = endpoints_client.delete("/api/v1/custom-endpoints/404")

        assert resp.status_code == 404


class TestComfyuiEndpoint:
    """ComfyUI 定义与声明式定义同走一条 CRUD：镜像列改由定义自己声明媒体类型。"""

    def test_a_bound_definition_is_stored_and_mirrors_its_own_media_type(self, endpoints_client: TestClient):
        definition = comfyui_endpoint_definition(media_type="image")

        body = _create(endpoints_client, definition)

        assert body["kind"] == "comfyui"
        assert body["schema_version"] == "1.0.0"
        assert body["media_type"] == "image"
        assert body["display_name"] == "示例 ComfyUI 端点"

        exported = endpoints_client.get(f"/api/v1/custom-endpoints/{body['id']}")
        assert exported.status_code == 200
        assert exported.json()["definition"] == definition


class TestImportRouting:
    """三种载荷形状各有一种反应：定义照旧、API workflow 自动包装、UI 格式结构化拒绝。"""

    @pytest.mark.parametrize("media_type", ["image", "video"])
    def test_a_raw_api_workflow_comes_back_wrapped(self, endpoints_client: TestClient, media_type: str):
        workflow = comfyui_api_workflow()

        body = endpoints_client.post(f"/api/v1/custom-endpoints/validate?media_type={media_type}", json=workflow).json()

        assert body["import_shape"] == "comfyui_api_workflow"
        assert body["wrapped_definition"]["workflow"] == workflow
        assert body["wrapped_definition"]["media_type"] == media_type
        assert body["wrapped_definition"]["bindings"] == {}

    def test_saving_a_raw_api_workflow_is_wrapped_and_then_refused_for_its_bindings(self, endpoints_client: TestClient):
        """创建入口与 validate 同走一条分流：包装结果的节点绑定为空，保存到此为止。"""
        resp = endpoints_client.post("/api/v1/custom-endpoints", json=comfyui_api_workflow())

        assert resp.status_code == 422
        assert [(e["path"], e["code"]) for e in resp.json()["diagnostic"]["errors"]] == [
            ("bindings.prompt", "comfyui_binding_required"),
            ("bindings.output", "comfyui_binding_required"),
        ]

    def test_replacing_a_definition_never_takes_a_raw_workflow(self, endpoints_client: TestClient):
        """整份替换只认端点定义：用一份原始 workflow 覆盖会把已确认的节点绑定一并抹掉。"""
        created = _create(endpoints_client, comfyui_endpoint_definition())

        resp = endpoints_client.put(f"/api/v1/custom-endpoints/{created['id']}", json=comfyui_api_workflow())

        assert resp.status_code == 422
        assert [e["code"] for e in resp.json()["diagnostic"]["errors"]] == ["missing_field"]

    async def test_replacing_a_declarative_definition_with_comfyui_is_refused_while_attached(
        self, endpoints_client: TestClient, attach_model
    ):
        """整份替换原地改掉 kind、键与引用不变，于是能把挂接弄坏——这条路上同样要拒。"""
        created = _create(endpoints_client, custom_endpoint_definition())
        await attach_model(created["key"])

        resp = endpoints_client.put(f"/api/v1/custom-endpoints/{created['id']}", json=comfyui_endpoint_definition())

        assert resp.status_code == 422
        assert "演示视频模型（供应商 中转站）" in resp.json()["detail"]
        assert "demo-video" not in resp.json()["detail"]
        assert endpoints_client.get(f"/api/v1/custom-endpoints/{created['id']}").json()["kind"] == "declarative"

    async def test_replacing_a_comfyui_definition_with_declarative_is_refused_while_attached(
        self, endpoints_client: TestClient, attach_model
    ):
        created = _create(endpoints_client, comfyui_endpoint_definition())
        await attach_model(created["key"], discovery_format="comfyui")

        resp = endpoints_client.put(f"/api/v1/custom-endpoints/{created['id']}", json=custom_endpoint_definition())

        assert resp.status_code == 422
        assert endpoints_client.get(f"/api/v1/custom-endpoints/{created['id']}").json()["kind"] == "comfyui"

    async def test_replacing_a_definition_with_the_same_kind_stays_allowed_while_attached(
        self, endpoints_client: TestClient, attach_model
    ):
        """配对没被改动就不该多拦一道：改名、改模板都走这条路。"""
        created = _create(endpoints_client, custom_endpoint_definition())
        await attach_model(created["key"])
        renamed = custom_endpoint_definition(meta={"name": "改名后", "author": "ArcReel", "version": "0.2.0"})

        resp = endpoints_client.put(f"/api/v1/custom-endpoints/{created['id']}", json=renamed)

        assert resp.status_code == 200
        assert resp.json()["key"] == created["key"]
        assert resp.json()["display_name"] == "改名后"

    async def test_replacing_an_image_definition_with_a_video_one_is_refused_while_attached(
        self, endpoints_client: TestClient, attach_model
    ):
        """模型行不自带媒体类型，归哪一路由端点决定：原地改判会把它们整批挪到另一路去。"""
        created = _create(endpoints_client, _comfyui_image_definition())
        await attach_model(created["key"], discovery_format="comfyui")

        resp = endpoints_client.put(f"/api/v1/custom-endpoints/{created['id']}", json=comfyui_endpoint_definition())

        assert resp.status_code == 422
        assert "演示视频模型（供应商 中转站）" in resp.json()["detail"]
        assert "demo-video" not in resp.json()["detail"]
        assert endpoints_client.get(f"/api/v1/custom-endpoints/{created['id']}").json()["media_type"] == "image"

    def test_changing_the_media_type_is_allowed_while_nothing_references_it(self, endpoints_client: TestClient):
        created = _create(endpoints_client, _comfyui_image_definition())

        resp = endpoints_client.put(f"/api/v1/custom-endpoints/{created['id']}", json=comfyui_endpoint_definition())

        assert resp.status_code == 200
        assert resp.json()["media_type"] == "video"

    def test_changing_the_kind_is_allowed_while_nothing_references_it(self, endpoints_client: TestClient):
        created = _create(endpoints_client, custom_endpoint_definition())

        resp = endpoints_client.put(f"/api/v1/custom-endpoints/{created['id']}", json=comfyui_endpoint_definition())

        assert resp.status_code == 200
        assert resp.json()["kind"] == "comfyui"
