"""端点测试 API：预览请求、验证响应、测试连接三个端点。

三者共用保存接口那一个校验器，因此错误码集一致——本文件用同一份非法定义打四个入口来锁住这一点。
"""

import asyncio
import base64
import json
from collections.abc import Generator
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from arcreel_catalog_core import parse_catalog
from lib.billing.ledger import Ledger
from lib.config.resolver import ConfigResolver
from lib.custom_provider import make_endpoint_key, make_provider_id
from lib.custom_provider.endpoint_test import TrialRunManager
from lib.db import get_async_session
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.providers import custom_endpoints
from server.routers.providers.endpoint_tests import get_config_resolver, get_trial_run_manager
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.catalog_support import install_catalog
from tests.factories import comfyui_endpoint_definition, custom_endpoint_definition, image_bytes, wav_bytes
from tests.fakes import PNG_BYTES, bind_session_factory, bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json

PARAMETERS = {"model": "video-x", "prompt": "纸船顺流而下", "duration_seconds": 5}
INLINE_CREDENTIALS = {"base_url": "https://relay.test", "api_key": "sk-secret-key-1234"}
COMFYUI_CREDENTIALS = {"base_url": "https://comfy.test", "api_key": ""}


@pytest.fixture
def file_db_engine(file_db_factory: async_sessionmaker[AsyncSession]) -> AsyncEngine:
    """本文件各夹具共用的文件库 engine，每个连接独立。

    ``TestClient`` 在响应体发完即返回，请求依赖的 session 收尾与后台 trial run 的落账并发写库；
    独立连接让两边的事务互不连带。
    """
    return file_db_factory.kw["bind"]


@pytest.fixture
def trial_runs(tmp_path, file_db_engine) -> TrialRunManager:
    """隔离到 tmp_path 与文件库的登记处，经依赖覆盖注入。"""
    return TrialRunManager(
        root=tmp_path / "trial_runs",
        ledger=Ledger(session_factory=async_sessionmaker(file_db_engine, expire_on_commit=False)),
        read_poll_timeout=_fixed_timeout,
    )


@pytest.fixture
def endpoint_tests_app(file_db_engine, trial_runs: TrialRunManager, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    bind_session_factory(monkeypatch, session_factory)
    app = FastAPI()

    async def _override_session():
        async with session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_async_session] = _override_session
    app.dependency_overrides[get_trial_run_manager] = lambda: trial_runs
    app.dependency_overrides[get_config_resolver] = lambda: ConfigResolver(session_factory)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="test", sub="test", role="admin")
    app.include_router(custom_endpoints.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return app


@pytest.fixture
def client(endpoint_tests_app: FastAPI) -> Generator[TestClient]:
    with TestClient(endpoint_tests_app) as test_client:
        yield test_client


async def _fixed_timeout() -> int:
    return 600


def _mock_successful_run(router) -> None:
    router.post("https://relay.test/v1/video/create").mock(
        return_value=httpx2.Response(200, json={"task_id": "job-42"})
    )
    router.get("https://relay.test/v1/video/fetch/job-42").mock(
        return_value=httpx2.Response(
            200, json={"status": "completed", "video_url": "https://relay.test/files/job-42.mp4"}
        )
    )
    router.get("https://relay.test/files/job-42.mp4").mock(return_value=httpx2.Response(200, content=b"video"))


def _comfyui_image_definition() -> dict[str, Any]:
    """一份图像 ComfyUI 端点定义：图像端点没有帧率与负向入口这两个语义键。"""
    definition = comfyui_endpoint_definition(media_type="image")
    definition["bindings"] = {
        key: value for key, value in definition["bindings"].items() if key not in ("fps", "negative_prompt")
    }
    return definition


def _post(client: TestClient, path: str, payload: dict[str, Any]):
    return client.post(f"/api/v1/custom-endpoints/{path}", json=payload)


class TestPreviewRequest:
    def test_returns_the_rendered_submit_and_poll_requests(self, client: TestClient):
        resp = _post(
            client,
            "preview-request",
            {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": INLINE_CREDENTIALS,
            },
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["submit"]["url"] == "https://relay.test/v1/video/create"
        assert body["submit"]["headers"]["Authorization"] == "Bearer ****1234"
        assert body["poll"]["url"].endswith("{{ task_id }}")
        assert body["result"] is None

    def test_an_uploaded_asset_becomes_a_size_summary(self, client: TestClient):
        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": custom_endpoint_definition(),
                        "parameters": PARAMETERS,
                        "credentials": INLINE_CREDENTIALS,
                    }
                )
            },
            files={"start_image": ("frame.png", b"x" * 1024, "image/png")},
        )

        assert resp.status_code == 200, resp.text
        assert resp.json()["submit"]["body"]["image"] == "<data:image/png;base64, 1024 bytes>"


class TestComfyuiPreviewAudio:
    def test_image_workflow_refuses_an_uploaded_reference_without_a_slot(self, client: TestClient):
        response = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": _comfyui_image_definition(),
                        "parameters": PARAMETERS,
                        "credentials": COMFYUI_CREDENTIALS,
                    }
                )
            },
            files={"reference_images": ("ref.png", image_bytes(), "image/png")},
        )
        assert response.status_code == 400, response.text
        assert "最多接受 0 张参考图" in response.text
        assert "#1" in response.text

    def test_audio_the_workflow_cannot_take_is_a_400(self, client: TestClient):
        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": comfyui_endpoint_definition(),
                        "parameters": PARAMETERS,
                        "credentials": COMFYUI_CREDENTIALS,
                    }
                )
            },
            files={"reference_audio_files": ("voice.wav", b"x", "audio/wav")},
        )

        assert resp.status_code == 400, resp.text


class TestAssetLimits:
    def test_more_files_than_the_cap_are_rejected(self, client: TestClient):
        files = [("reference_images", (f"r{i}.png", b"x", "image/png")) for i in range(17)]
        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": custom_endpoint_definition(),
                        "parameters": PARAMETERS,
                        "credentials": INLINE_CREDENTIALS,
                    }
                )
            },
            files=files,
        )

        assert resp.status_code == 400
        assert "16" in resp.json()["detail"]

    def test_files_under_unknown_field_names_still_count(self, client: TestClient):
        """换个字段名的文件同样已被解析缓冲；不数进去，上限就是换个 key 即可绕开的摆设。"""
        files = [(f"junk_{i}", (f"r{i}.png", b"x", "image/png")) for i in range(17)]
        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": custom_endpoint_definition(),
                        "parameters": PARAMETERS,
                        "credentials": INLINE_CREDENTIALS,
                    }
                )
            },
            files=files,
        )

        assert resp.status_code == 400
        assert "16" in resp.json()["detail"]


class TestTrialRuns:
    @pytest.mark.parametrize("mime", ["audio/wav", "audio/wave", "Audio/X-Wav; charset=binary"])
    def test_happywan_submits_uploaded_wav(self, client, trial_runs, happywan_model_ref, mime):
        audio = wav_bytes(2)
        with capture_http() as outbound, bounded_poll_clock():
            submit = outbound.post("https://relay.test/api/v1/services/aigc/video-generation/video-synthesis").respond(
                200, json={"output": {"task_id": "audio-job"}}
            )
            video_url = "https://relay.test/out.mp4"
            outbound.get("https://relay.test/api/v1/tasks/audio-job").respond(
                200, json={"output": {"task_status": "SUCCEEDED", "video_url": video_url}}
            )
            outbound.get(video_url).respond(200, content=b"video")
            run = _trial_with_audio(client, trial_runs, happywan_model_ref, audio, mime)

        assert run["status"] == "succeeded", run["error"]
        assert request_json(only_request(submit))["input"]["media"] == [
            {"type": "reference_audio", "url": "data:audio/wav;base64," + base64.b64encode(audio).decode()}
        ]

    def test_happywan_rejects_unknown_upload_mime_even_with_wav_filename(self, client, trial_runs, happywan_model_ref):
        with capture_http() as outbound:
            run = _trial_with_audio(client, trial_runs, happywan_model_ref, wav_bytes(2), "audio/x-unknown")
        assert run["error_code"] == "video_reference_audio_format_unsupported"
        assert not outbound.calls

    def test_unreadable_start_image_reports_the_uploaded_basename(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        with capture_http() as outbound:
            created = client.post(
                "/api/v1/custom-endpoints/trial-runs",
                data={
                    "payload": json.dumps(
                        {
                            "definition": custom_endpoint_definition(),
                            "parameters": PARAMETERS,
                            "credentials": INLINE_CREDENTIALS,
                        }
                    )
                },
                files={"start_image": ("upload/坏图.png", b"invalid png", "image/png")},
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["error_code"] == "video_start_image_unreadable"
        assert "坏图.png" in fetched["error"]
        assert "upload/" not in fetched["error"]
        assert not outbound.calls

    def test_comfyui_overflow_reports_only_the_excess_upload(self, client: TestClient, trial_runs: TrialRunManager):
        definition = _comfyui_image_definition()
        definition["workflow"]["20"] = {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}}
        definition["bindings"]["reference_images"] = [{"node": "20", "input": "image", "class_type": "LoadImage"}]
        with capture_http() as outbound:
            created = client.post(
                "/api/v1/custom-endpoints/trial-runs",
                data={
                    "payload": json.dumps(
                        {
                            "definition": definition,
                            "parameters": PARAMETERS,
                            "credentials": COMFYUI_CREDENTIALS,
                        }
                    )
                },
                files=[
                    ("reference_images", ("accepted.png", PNG_BYTES, "image/png")),
                    ("reference_images", ("excess.png", PNG_BYTES, "image/png")),
                ],
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["error_code"] == "image_reference_images_exceeded"
        assert "excess.png" in fetched["error"]
        assert "accepted.png" not in fetched["error"]
        assert not outbound.calls

    def test_runs_to_a_terminal_state_and_serves_the_artifact(self, client: TestClient, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": custom_endpoint_definition(),
                    "parameters": PARAMETERS,
                    "credentials": INLINE_CREDENTIALS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}")
        assert fetched.json()["status"] == "succeeded"
        assert fetched.json()["request"]["url"] == "https://relay.test/v1/video/create"
        artifact = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}/artifact")
        assert artifact.status_code == 200
        assert artifact.content == b"video"

    def test_requires_credentials(self, client: TestClient, trial_runs: TrialRunManager):
        resp = _post(client, "trial-runs", {"definition": custom_endpoint_definition(), "parameters": PARAMETERS})

        assert resp.status_code == 400

    def test_requires_a_definition_or_a_model_ref(self, client: TestClient, trial_runs: TrialRunManager):
        resp = _post(client, "trial-runs", {"parameters": PARAMETERS, "credentials": INLINE_CREDENTIALS})

        assert resp.status_code == 400

    def test_mixed_credential_sources_are_rejected(self, client: TestClient, stored_provider):
        """provider_id 与内联字段并存时不静默取库里那份——付费目标必须是调用方明确选的。"""
        resp = _post(
            client,
            "preview-request",
            {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": {"provider_id": stored_provider["provider_id"], "api_key": "sk-inline"},
            },
        )

        assert resp.status_code == 400

    def test_supplying_both_definition_and_model_ref_is_rejected(
        self, client: TestClient, trial_runs: TrialRunManager, stored_model_row: dict[str, Any]
    ):
        """两种目标形态并存时不静默取其一——付费请求不能打到调用方没选中的目标上。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "definition": custom_endpoint_definition(),
                "credentials": INLINE_CREDENTIALS,
                "model_ref": {
                    "provider_id": stored_model_row["provider_id"],
                    "model_id": stored_model_row["model_id"],
                },
                "parameters": PARAMETERS,
            },
        )

        assert resp.status_code == 400

    def test_a_model_ref_to_a_disabled_model_is_rejected(
        self, client: TestClient, trial_runs: TrialRunManager, stored_disabled_model_row: dict[str, Any]
    ):
        """只查存在不够：禁用行会让装配层回退默认模型，付费测试打到并计费给另一个模型。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "model_ref": {
                    "provider_id": stored_disabled_model_row["provider_id"],
                    "model_id": stored_disabled_model_row["model_id"],
                },
                "parameters": PARAMETERS,
            },
        )

        assert resp.status_code == 400

    def test_stored_provider_credentials_missing_the_required_api_key_are_rejected(
        self, client: TestClient, trial_runs: TrialRunManager, stored_provider_without_api_key: dict[str, Any]
    ):
        """provider_id 读出的空 api_key 与内联缺字段同判：请求线程上 400，不进后台任务。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": {"provider_id": stored_provider_without_api_key["provider_id"]},
            },
        )

        assert resp.status_code == 400


@pytest.fixture
async def happywan_model_ref(file_db_factory, pytestconfig: pytest.Config, monkeypatch) -> dict[str, str]:
    catalog = pytestconfig.rootpath / "tests/fixtures/provider_contracts/dashscope-happywan.catalog.json"
    install_catalog(monkeypatch, parse_catalog(json.loads(await asyncio.to_thread(catalog.read_text))))
    async with file_db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="HappyWan",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="test-key",
            models=[
                {
                    "model_id": "happywan",
                    "display_name": "HappyWan",
                    "endpoint": "dashscope-happywan-video",
                    "entry_binding": "alibaba/happywan",
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "happywan"}


def _trial_with_audio(
    client: TestClient, trial_runs: TrialRunManager, model_ref: dict[str, str], audio: bytes, mime: str
) -> dict[str, Any]:
    created = client.post(
        "/api/v1/custom-endpoints/trial-runs",
        data={"payload": json.dumps({"model_ref": model_ref, "parameters": PARAMETERS})},
        files={"reference_audio_files": ("ref.wav", audio, mime)},
    )
    assert created.status_code == 201, created.text
    run_id = created.json()["id"]
    _drain(client, trial_runs, run_id)
    return client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()


@pytest.fixture
async def stored_model_row(file_db_engine) -> dict[str, Any]:
    """一条挂着自定义调用端点的视频模型行，供 ``model_ref`` 用例引用。"""
    return await _store_model_row(file_db_engine)


async def _store_model_row(file_db_engine, *, path_overrides: dict[str, str] | None = None) -> dict[str, Any]:
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        endpoint = await CustomEndpointRepository(session).create(
            definition=custom_endpoint_definition(),
            kind="declarative",
            schema_version="1.0.0",
            media_type="video",
            display_name="示例端点",
        )
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="sk-secret-key-1234",
            models=[
                {
                    "model_id": "video-x",
                    "display_name": "video-x",
                    "endpoint": make_endpoint_key(endpoint.id),
                    "is_enabled": True,
                    "is_default": True,
                    "path_overrides": path_overrides,
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "video-x"}


@pytest.fixture
async def stored_provider_without_api_key(file_db_engine) -> dict[str, Any]:
    """一条没存 api_key 的供应商行，供「凭证读库缺字段」用例引用。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="",
            models=[],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id)}


@pytest.fixture
async def stored_disabled_model_row(file_db_engine) -> dict[str, Any]:
    """一条已禁用的视频模型行，供拒绝用例引用。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        endpoint = await CustomEndpointRepository(session).create(
            definition=custom_endpoint_definition(),
            kind="declarative",
            schema_version="1.0.0",
            media_type="video",
            display_name="示例端点",
        )
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="sk-secret-key-1234",
            models=[
                {
                    "model_id": "video-x",
                    "display_name": "video-x",
                    "endpoint": make_endpoint_key(endpoint.id),
                    "is_enabled": False,
                    "is_default": False,
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "video-x"}


@pytest.fixture
async def stored_provider(file_db_engine) -> dict[str, Any]:
    """一条自定义供应商行，供「凭证读库」用例引用。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://api.example.com",
            api_key="sk-stored-key-9876",
            models=[],
        )
        await session.commit()
        return {"id": provider.id, "provider_id": make_provider_id(provider.id)}


def _drain(client: TestClient, trial_runs: TrialRunManager, run_id: str) -> None:
    """等后台 run 走到终态。

    ``TestClient`` 把应用跑在另一个线程的事件循环上；经它的 portal 在那个循环里
    ``await manager.wait()``，按事件同步而不是按挂钟轮询。
    """
    assert client.portal is not None
    run = client.portal.call(trial_runs.wait, run_id)
    assert run is not None
    assert run.status.value in ("succeeded", "failed")
