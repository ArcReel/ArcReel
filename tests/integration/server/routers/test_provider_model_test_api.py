"""全模态保存态单模型连接测试路由与试跑集成测试（文本、图片、视频、音频与不支持兜底）。"""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from arcreel_catalog_core import DurationConstraints, VideoFacts
from lib.backends.video_capabilities import resolve_video_model
from lib.billing.ledger import Ledger
from lib.catalog import query as catalog
from lib.config.resolver import ConfigResolver
from lib.custom_provider import make_endpoint_key, make_provider_id
from lib.custom_provider.endpoint_test import TrialRunManager, TrialRunTarget
from lib.custom_provider.endpoint_test.inputs import EndpointTestAssets
from lib.custom_provider.endpoints import get_endpoint_spec
from lib.db import get_async_session
from lib.db.models.api_call import ApiCall
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.video_runtime.model_test import build_default_trial_inputs
from server.error_handlers import register_error_handlers
from server.routers import custom_endpoints, provider_models
from server.routers.endpoint_tests import get_config_resolver, get_trial_run_manager
from server.routers.provider_models import get_model_test_config_resolver, get_model_test_ledger
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.catalog_support import install_catalog, with_entry_changes, with_min_app_version
from tests.factories import comfyui_endpoint_definition
from tests.fakes import MP4_BYTES, PNG_BYTES, bind_session_factory, bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json


def _openai_chat_sse(
    content: str = "OK",
    *,
    reasoning_content: str | None = None,
    finish_reason: str = "stop",
    prompt_tokens: int = 8,
    completion_tokens: int = 2,
) -> str:
    delta: dict[str, Any] = {}
    if reasoning_content is not None:
        delta["reasoning_content"] = reasoning_content
    if content:
        delta["content"] = content
    chunks = [
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        },
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
    ]
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


def _openai_responses_sse(
    *,
    text: str = "OK",
    status: str = "completed",
    incomplete_reason: str | None = None,
    input_tokens: int = 9,
    output_tokens: int = 3,
) -> str:
    events: list[tuple[str, dict[str, Any]]] = [
        ("response.created", {"type": "response.created", "response": {"id": "resp-1", "status": "in_progress"}}),
    ]
    if text:
        events.append(("response.output_text.delta", {"type": "response.output_text.delta", "delta": text}))
    final_response: dict[str, Any] = {
        "id": "resp-1",
        "object": "response",
        "created_at": 1700000000,
        "model": "gpt-5.4",
        "status": status,
        "output": (
            [
                {
                    "id": "msg-1",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            ]
            if text
            else []
        ),
        "usage": {
            "input_tokens": input_tokens,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": output_tokens,
            "output_tokens_details": {"reasoning_tokens": output_tokens if not text else 0},
            "total_tokens": input_tokens + output_tokens,
        },
        "parallel_tool_calls": False,
        "tool_choice": "none",
        "tools": [],
    }
    if incomplete_reason is not None:
        final_response["incomplete_details"] = {"reason": incomplete_reason}
    event_name = f"response.{status}"
    events.append((event_name, {"type": event_name, "response": final_response}))
    return "".join(f"event: {name}\ndata: {json.dumps(payload)}\n\n" for name, payload in events)


async def _fixed_timeout() -> int:
    return 60


@pytest.fixture
def file_db_engine(file_db_factory: async_sessionmaker[AsyncSession]) -> AsyncEngine:
    return file_db_factory.kw["bind"]


@pytest.fixture
def model_test_session_factory(file_db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(file_db_engine, expire_on_commit=False)


@pytest.fixture
def model_test_trial_runs(tmp_path, model_test_session_factory: async_sessionmaker[AsyncSession]) -> TrialRunManager:
    return TrialRunManager(
        root=tmp_path / "trial_runs",
        ledger=Ledger(session_factory=model_test_session_factory),
        read_poll_timeout=_fixed_timeout,
    )


@pytest.fixture
def model_test_client(
    model_test_session_factory: async_sessionmaker[AsyncSession],
    model_test_trial_runs: TrialRunManager,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    bind_session_factory(monkeypatch, model_test_session_factory)
    app = FastAPI()

    async def _override_session():
        async with model_test_session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_async_session] = _override_session
    app.dependency_overrides[get_model_test_config_resolver] = lambda: ConfigResolver(model_test_session_factory)
    app.dependency_overrides[get_model_test_ledger] = lambda: Ledger(session_factory=model_test_session_factory)
    app.dependency_overrides[get_trial_run_manager] = lambda: model_test_trial_runs
    app.dependency_overrides[get_config_resolver] = lambda: ConfigResolver(model_test_session_factory)
    override_auth(app)
    app.include_router(provider_models.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(custom_endpoints.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    with TestClient(app) as test_client:
        yield test_client
    catalog.install_user_added_models(())
    catalog.install_user_entries(())


def _drain(test_client: TestClient, manager: TrialRunManager, run_id: str) -> None:
    assert test_client.portal is not None
    test_client.portal.call(manager.wait, run_id)


async def _list_api_calls(factory: async_sessionmaker[AsyncSession]) -> list[ApiCall]:
    async with factory() as session:
        rows = (await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all()
        return list(rows)


async def _seed_custom_provider(
    factory: async_sessionmaker[AsyncSession],
    *,
    name: str = "Relay",
    base_url: str = "https://relay.test/v1",
    api_key: str = "sk-custom-secret-9999",
    models: list[dict[str, Any]],
) -> str:
    async with factory() as session:
        repo = CustomProviderRepository(session)
        provider = await repo.create_provider(
            display_name=name,
            discovery_format="openai",
            base_url=base_url,
            api_key=api_key,
        )
        await repo.replace_models(provider.id, models)
        await session.commit()
        return make_provider_id(provider.id)


async def _seed_builtin_credential(
    factory: async_sessionmaker[AsyncSession],
    provider_id: str,
    *,
    api_key: str | None = None,
    access_key: str | None = None,
    secret_key: str | None = None,
    base_url: str | None = None,
) -> None:
    async with factory() as session:
        await CredentialRepository(session).create(
            provider=provider_id,
            name="primary",
            api_key=api_key,
            access_key=access_key,
            secret_key=secret_key,
            base_url=base_url,
        )
        await session.commit()


class TestTextModelConnectionTest:
    async def test_builtin_openai_responses_text_probe_uses_min_budget_and_records_ledger(
        self, model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        await _seed_builtin_credential(model_test_session_factory, "openai", api_key="sk-openai-live-secret")
        with capture_http() as router:
            route = router.post("https://api.openai.com/v1/responses").mock(
                return_value=httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    text=_openai_responses_sse(text="OK"),
                )
            )
            resp = model_test_client.post(
                "/api/v1/providers/openai/models/test",
                json={"model_id": "gpt-5.4"},
                headers={"Accept-Language": "zh-CN"},
            )

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["success"] is True
        assert data["media_type"] == "text"
        assert data["error_code"] is None
        assert data["truncated"] is False
        assert data["latency_ms"] >= 1
        assert data["response_preview"] == "OK"

        sent = request_json(only_request(route))
        assert sent["model"] == "gpt-5.4"
        assert sent["max_output_tokens"] == 16

        calls = await _list_api_calls(model_test_session_factory)
        assert len(calls) == 1
        assert calls[0].call_type == "text"
        assert calls[0].provider == "openai"
        assert calls[0].model == "gpt-5.4"
        assert calls[0].purpose == "endpoint_trial"
        assert calls[0].status == "success"

    async def test_custom_openai_text_probe_without_api_key_isolates_host_env(
        self,
        model_test_client: TestClient,
        model_test_session_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-host-secret-should-not-leak")
        provider_id = await _seed_custom_provider(
            model_test_session_factory,
            name="Local Ollama",
            base_url="https://local-ollama.test/v1",
            api_key="",
            models=[
                {
                    "model_id": "qwen-local",
                    "display_name": "Qwen Local",
                    "endpoint": "openai-chat",
                    "is_enabled": True,
                }
            ],
        )
        with capture_http() as router:
            route = router.post("https://local-ollama.test/v1/chat/completions").mock(
                return_value=httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    text=_openai_chat_sse("OK"),
                )
            )
            resp = model_test_client.post(
                f"/api/v1/providers/{provider_id}/models/test",
                json={"model_id": "qwen-local"},
                headers={"Accept-Language": "zh-CN"},
            )

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["success"] is True
        assert data["response_preview"] == "OK"
        req = only_request(route)
        assert "authorization" not in {k.lower() for k in req.headers}

    async def test_custom_openai_chat_passes_max_tokens_and_thinking_truncation_is_success(
        self, model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        pid = await _seed_custom_provider(
            model_test_session_factory,
            models=[
                {
                    "model_id": "deepseek-reasoner",
                    "display_name": "Reasoner",
                    "endpoint": "openai-chat",
                    "is_enabled": True,
                },
            ],
        )
        with capture_http() as router:
            route = router.post("https://relay.test/v1/chat/completions").mock(
                return_value=httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    text=_openai_chat_sse(
                        content="", reasoning_content="thinking...", finish_reason="length", completion_tokens=16
                    ),
                )
            )
            resp = model_test_client.post(
                f"/api/v1/providers/{pid}/models/test",
                json={"model_id": "deepseek-reasoner"},
                headers={"Accept-Language": "zh-CN"},
            )

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["success"] is True
        assert data["truncated"] is True
        assert data["response_preview"] is None
        assert "思考模型" in data["message"]

        sent = request_json(only_request(route))
        assert sent["model"] == "deepseek-reasoner"
        assert sent["max_tokens"] == 16

        calls = await _list_api_calls(model_test_session_factory)
        assert len(calls) == 1
        assert calls[0].call_type == "text"
        assert calls[0].provider == pid
        assert calls[0].status == "success"

    async def test_openai_responses_thinking_incomplete_without_visible_text_is_success(
        self, model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        pid = await _seed_custom_provider(
            model_test_session_factory,
            models=[
                {"model_id": "o3-pro", "display_name": "o3-pro", "endpoint": "openai-responses", "is_enabled": True},
            ],
        )
        with capture_http() as router:
            router.post("https://relay.test/v1/responses").mock(
                return_value=httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    text=_openai_responses_sse(
                        text="", status="incomplete", incomplete_reason="max_output_tokens", output_tokens=16
                    ),
                )
            )
            resp = model_test_client.post(
                f"/api/v1/providers/{pid}/models/test",
                json={"model_id": "o3-pro"},
                headers={"Accept-Language": "en"},
            )

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["success"] is True
        assert data["truncated"] is True
        assert data["response_preview"] is None
        assert "reasoning" in data["message"].lower()

    async def test_error_codes_and_redaction_match_connectivity_contract(
        self, model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        pid = await _seed_custom_provider(
            model_test_session_factory,
            models=[
                {"model_id": "gpt-test", "display_name": "GPT Test", "endpoint": "openai-chat", "is_enabled": True},
            ],
        )
        cases = [
            (401, "auth_failed"),
            (403, "permission_denied"),
            (429, "rate_limited"),
            (404, "invalid_endpoint"),
        ]
        for status_code, expected_code in cases:
            with capture_http() as router:
                router.post("https://relay.test/v1/chat/completions").mock(
                    return_value=httpx.Response(
                        status_code,
                        json={"error": {"message": "bad key sk-custom-secret-9999"}},
                    )
                )
                resp = model_test_client.post(
                    f"/api/v1/providers/{pid}/models/test",
                    json={"model_id": "gpt-test"},
                    headers={"Accept-Language": "zh-CN"},
                )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["success"] is False
            assert body["error_code"] == expected_code
            assert "sk-custom-secret-9999" not in resp.text

        with capture_http() as router:
            router.post("https://relay.test/v1/chat/completions").mock(
                side_effect=httpx.ReadTimeout("timed out with sk-custom-secret-9999")
            )
            resp_timeout = model_test_client.post(
                f"/api/v1/providers/{pid}/models/test",
                json={"model_id": "gpt-test"},
            )
        assert resp_timeout.status_code == 200
        assert resp_timeout.json()["success"] is False
        assert resp_timeout.json()["error_code"] == "timeout"
        assert "sk-custom-secret-9999" not in resp_timeout.text


class TestAudioAndUnsupportedModelTests:
    async def test_custom_openai_tts_audio_probe_synthesizes_and_records_usage(
        self, model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        pid = await _seed_custom_provider(
            model_test_session_factory,
            models=[
                {"model_id": "tts-1", "display_name": "TTS 1", "endpoint": "openai-tts", "is_enabled": True},
            ],
        )
        with capture_http() as router:
            route = router.post("https://relay.test/v1/audio/speech").mock(
                return_value=httpx.Response(
                    200, headers={"content-type": "audio/wav"}, content=b"RIFF\x00\x00\x00\x00WAVEfmt "
                )
            )
            resp = model_test_client.post(
                f"/api/v1/providers/{pid}/models/test",
                json={"model_id": "tts-1"},
                headers={"Accept-Language": "zh-CN"},
            )

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["success"] is True
        assert data["media_type"] == "audio"
        assert data["error_code"] is None
        assert data["latency_ms"] >= 1
        assert data["api_call_id"] is not None

        sent = request_json(only_request(route))
        assert sent["model"] == "tts-1"
        assert sent["input"] == "OK"
        assert sent["voice"] == "alloy"

        calls = await _list_api_calls(model_test_session_factory)
        assert len(calls) == 1
        assert calls[0].call_type == "audio"
        assert calls[0].provider == pid
        assert calls[0].model == "tts-1"
        assert calls[0].purpose == "endpoint_trial"
        assert calls[0].status == "success"

    async def test_builtin_minimax_audio_probe_records_usage(
        self, model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        await _seed_builtin_credential(model_test_session_factory, "minimax", api_key="minimax-secret-key")
        with capture_http() as router:
            route = router.post("https://api.minimaxi.com/v1/t2a_v2").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "base_resp": {"status_code": 0, "status_msg": "success"},
                        "data": {"audio": b"RIFF\x00\x00\x00\x00".hex()},
                    },
                )
            )
            resp = model_test_client.post(
                "/api/v1/providers/minimax/models/test",
                json={"model_id": "speech-2.8-hd"},
            )

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["success"] is True
        assert data["media_type"] == "audio"
        sent = request_json(only_request(route))
        assert sent["model"] == "speech-2.8-hd"
        assert sent["text"] == "OK"

        calls = await _list_api_calls(model_test_session_factory)
        assert len(calls) == 1
        assert calls[0].call_type == "audio"
        assert calls[0].provider == "minimax"
        assert calls[0].model == "speech-2.8-hd"

    async def test_unsupported_discontinued_disabled_and_missing_models(
        self,
        model_test_client: TestClient,
        model_test_session_factory: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resp_disc = model_test_client.post(
            "/api/v1/providers/agnes/models/test",
            json={"model_id": "agnes-2.0-flash"},
            headers={"Accept-Language": "zh-CN"},
        )
        assert resp_disc.status_code == 200
        assert resp_disc.json()["success"] is False
        assert resp_disc.json()["error_code"] == "unsupported"
        assert "已下线" in resp_disc.json()["message"]

        pid = await _seed_custom_provider(
            model_test_session_factory,
            models=[
                {"model_id": "broken-ep", "display_name": "Broken", "endpoint": "custom:9999", "is_enabled": True},
                {
                    "model_id": "disabled-chat",
                    "display_name": "Disabled",
                    "endpoint": "openai-chat",
                    "is_enabled": False,
                },
            ],
        )
        resp_ep = model_test_client.post(
            f"/api/v1/providers/{pid}/models/test",
            json={"model_id": "broken-ep"},
        )
        assert resp_ep.status_code == 200
        assert resp_ep.json()["success"] is False
        assert resp_ep.json()["error_code"] == "unsupported"

        resp_dis = model_test_client.post(
            f"/api/v1/providers/{pid}/models/test",
            json={"model_id": "disabled-chat"},
        )
        assert resp_dis.status_code == 200
        assert resp_dis.json()["success"] is False
        assert resp_dis.json()["error_code"] == "invalid_config"

        install_catalog(
            monkeypatch, with_min_app_version(catalog.factory_snapshot(), "agnes", "agnes-3.0-flash", "999.0.0")
        )
        resp_vg = model_test_client.post(
            "/api/v1/providers/agnes/models/test",
            json={"model_id": "agnes-3.0-flash"},
        )
        assert resp_vg.status_code == 200
        assert resp_vg.json()["success"] is False
        assert resp_vg.json()["error_code"] == "unsupported"

        assert (
            model_test_client.post("/api/v1/providers/nonexistent/models/test", json={"model_id": "x"}).status_code
            == 404
        )
        assert (
            model_test_client.post(f"/api/v1/providers/{pid}/models/test", json={"model_id": "no-such"}).status_code
            == 404
        )


class TestBuiltinImageAndDefaultParamTrialRuns:
    @pytest.mark.parametrize(
        ("resolutions", "expected_resolution", "expected_duration"),
        [(("4k", "1080p", "720p"), "720p", 4), (("4k", "1080p"), "1080p", 8)],
    )
    def test_custom_video_trial_uses_smallest_legal_inputs(self, resolutions, expected_resolution, expected_duration):
        snapshot = resolve_video_model(
            get_endpoint_spec("openai-video").video_description("video-x"),
            VideoFacts(
                resolutions=resolutions,
                durations=(4, 6, 8),
                duration_constraints=DurationConstraints(by_resolution={"1080p": (8,)}),
            ),
            provider_id="custom-1",
            model_id="video-x",
            default_resolution="4k",
        )
        target = TrialRunTarget("custom-1", "video-x", AsyncMock(), snapshot=snapshot)
        params, _ = build_default_trial_inputs(target, EndpointTestAssets())
        assert (params.resolution, params.duration_seconds) == (expected_resolution, expected_duration)

    def test_discontinued_builtin_image_reports_unsupported(self, model_test_client, monkeypatch):
        data = with_entry_changes(catalog.factory_snapshot(), "openai", "gpt-image-2", discontinued=True)
        install_catalog(monkeypatch, data)
        response = model_test_client.post(
            "/api/v1/custom-endpoints/trial-runs",
            json={"model_ref": {"provider_id": "openai", "model_id": "gpt-image-2"}},
        )
        assert response.status_code == 400
        assert response.json()["diagnostic"] == {"error_code": "unsupported"}

    async def test_builtin_kling_image_model_ref_preserves_api_model_name_and_uses_defaults(
        self,
        model_test_client: TestClient,
        model_test_trial_runs: TrialRunManager,
        model_test_session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_builtin_credential(
            model_test_session_factory,
            "kling",
            api_key="kling-bearer-secret",
            base_url="https://kling-proxy.test/v1",
        )
        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post("https://kling-proxy.test/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"code": 0, "data": {"task_id": "img-task-1"}})
            )
            router.get("https://kling-proxy.test/v1/images/generations/img-task-1").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "task_status": "succeed",
                            "task_result": {"images": [{"url": "https://kling-proxy.test/out.png"}]},
                        },
                    },
                )
            )
            router.get("https://kling-proxy.test/out.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))

            created = model_test_client.post(
                "/api/v1/custom-endpoints/trial-runs",
                json={"model_ref": {"provider_id": "kling", "model_id": "kling-v3-omni-image"}},
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(model_test_client, model_test_trial_runs, run_id)

        fetched = model_test_client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert fetched["media_type"] == "image"
        assert fetched["has_artifact"] is True

        sent = request_json(only_request(submit_route))
        assert sent["model_name"] == "kling-v3-omni"
        assert sent["prompt"]

        calls = await _list_api_calls(model_test_session_factory)
        assert len(calls) == 1
        assert calls[0].call_type == "image"
        assert calls[0].provider == "kling"
        assert calls[0].model == "kling-v3-omni-image"
        assert calls[0].purpose == "endpoint_trial"
        assert calls[0].status == "success"

    async def test_builtin_image_model_ref_missing_credentials_returns_400(self, model_test_client: TestClient) -> None:
        resp = model_test_client.post(
            "/api/v1/custom-endpoints/trial-runs",
            json={"model_ref": {"provider_id": "minimax", "model_id": "image-01"}},
        )
        assert resp.status_code == 400

    async def test_builtin_video_model_ref_with_omitted_parameters_uses_snapshot_minimums(
        self,
        model_test_client: TestClient,
        model_test_trial_runs: TrialRunManager,
        model_test_session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_builtin_credential(
            model_test_session_factory,
            "minimax",
            api_key="minimax-video-secret",
            base_url="https://minimax.test",
        )
        with capture_http() as router, bounded_poll_clock():
            submit_route = router.post("https://minimax.test/v2/video_generation").mock(
                return_value=httpx.Response(200, json={"task_id": "mm-task-1", "base_resp": {"status_code": 0}})
            )
            router.get("https://minimax.test/v2/query/video_generation/mm-task-1").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "task": {"status": "succeeded", "content": {"url": "https://minimax.test/out.mp4"}},
                        "base_resp": {"status_code": 0},
                    },
                )
            )
            router.get("https://minimax.test/out.mp4").mock(return_value=httpx.Response(200, content=MP4_BYTES))

            created = model_test_client.post(
                "/api/v1/custom-endpoints/trial-runs",
                json={"model_ref": {"provider_id": "minimax", "model_id": "MiniMax-H3"}},
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(model_test_client, model_test_trial_runs, run_id)

        fetched = model_test_client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert fetched["media_type"] == "video"
        sent = request_json(only_request(submit_route))
        assert sent["duration"] == 4

    def test_version_gated_builtin_media_model_returns_unsupported(
        self, model_test_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        install_catalog(
            monkeypatch,
            with_min_app_version(catalog.factory_snapshot(), "openai", "gpt-image-2", "999.0.0"),
        )
        resp = model_test_client.post(
            "/api/v1/custom-endpoints/trial-runs",
            json={"model_ref": {"provider_id": "openai", "model_id": "gpt-image-2"}},
        )
        assert resp.status_code == 400
        body = resp.json()
        assert body["diagnostic"] == {"error_code": "unsupported"}
        assert "999.0.0" in body["detail"]

    def test_build_default_trial_inputs_respects_conflicting_duration_constraints(self) -> None:
        from lib.infra.api_errors import BadRequestError

        snapshot = resolve_video_model(
            get_endpoint_spec("openai-video").video_description("video-x"),
            VideoFacts(
                resolutions=("720p", "1080p"),
                durations=(4, 8),
                text_to_video=False,
                first_frame=False,
                max_reference_images=1,
                duration_constraints=DurationConstraints(
                    with_reference_images=(4,),
                    by_resolution={"720p": (8,), "1080p": (4, 8)},
                ),
            ),
            provider_id="custom-1",
            model_id="video-x",
        )
        target = TrialRunTarget(
            provider="custom-1",
            model="video-x",
            build_backend=AsyncMock(),
            snapshot=snapshot,
        )
        params, assets = build_default_trial_inputs(target, EndpointTestAssets())
        assert params.resolution == "1080p"
        assert params.duration_seconds == 4
        assert assets.items("reference_images")

        impossible_snapshot = resolve_video_model(
            get_endpoint_spec("openai-video").video_description("video-x"),
            VideoFacts(
                resolutions=("720p",),
                durations=(4, 8),
                text_to_video=False,
                first_frame=False,
                max_reference_images=1,
                duration_constraints=DurationConstraints(
                    with_reference_images=(4,),
                    by_resolution={"720p": (8,)},
                ),
            ),
            provider_id="custom-1",
            model_id="video-x",
        )
        impossible_target = TrialRunTarget(
            provider="custom-1",
            model="video-x",
            build_backend=AsyncMock(),
            snapshot=impossible_snapshot,
        )
        with pytest.raises(BadRequestError) as exc_info:
            build_default_trial_inputs(impossible_target, EndpointTestAssets())
        assert exc_info.value.diagnostic == {"error_code": "unsupported"}

    def test_build_default_trial_inputs_picks_comfyui_mapped_aspect_ratio(self) -> None:
        image_def = comfyui_endpoint_definition(media_type="image")
        image_def["bindings"]["aspect_ratio"] = [
            {"node": "1", "input": "ratio", "values": {"16:9": "landscape", "9:16": "portrait"}},
            {"node": "2", "input": "ratio_aux", "values": {"9:16": "v", "4:3": "s"}},
        ]
        image_target = TrialRunTarget(
            provider="custom-1",
            model="comfy-img",
            build_backend=AsyncMock(),
            definition=image_def,
            media_type="image",
        )
        image_params, _ = build_default_trial_inputs(image_target, EndpointTestAssets())
        assert image_params.aspect_ratio == "9:16"

        video_def = comfyui_endpoint_definition(media_type="video")
        video_def["bindings"]["aspect_ratio"] = [
            {"node": "1", "input": "ratio", "values": {"9:16": "vertical", "4:3": "classic"}},
        ]
        video_target = TrialRunTarget(
            provider="custom-1",
            model="comfy-vid",
            build_backend=AsyncMock(),
            definition=video_def,
            media_type="video",
        )
        video_params, _ = build_default_trial_inputs(video_target, EndpointTestAssets())
        assert video_params.aspect_ratio == "9:16"

    @pytest.fixture
    async def comfy_i2i_provider(self, model_test_session_factory):
        defn = comfyui_endpoint_definition(media_type="image")
        defn["bindings"] = {k: v for k, v in defn["bindings"].items() if k not in ("fps", "negative_prompt")}
        defn["workflow"]["20"] = {"class_type": "LoadImage", "inputs": {"image": "draft.png"}}
        defn["bindings"]["reference_images"] = [{"node": "20", "input": "image", "class_type": "LoadImage"}]
        async with model_test_session_factory() as session:
            ep = await CustomEndpointRepository(session).create(
                display_name="Comfy I2I",
                media_type="image",
                definition=defn,
                kind="comfyui",
                schema_version=str(defn["schema_version"]),
            )
            ep_key = make_endpoint_key(ep.id)
            provider = await CustomProviderRepository(session).create_provider(
                display_name="Comfy",
                discovery_format="comfyui",
                base_url="https://comfy.test",
                api_key="",
            )
            await CustomProviderRepository(session).replace_models(
                provider.id,
                [{"model_id": "comfy-i2i", "display_name": "Comfy I2I", "endpoint": ep_key, "is_enabled": True}],
            )
            await session.commit()
            return make_provider_id(provider.id)

    @pytest.mark.parametrize(
        ("upstream", "expected"), [(httpx.Response(401), "auth_failed"), (httpx.ReadTimeout("timeout"), "timeout")]
    )
    def test_comfy_upload_failure_diagnostic(
        self, model_test_client, model_test_trial_runs, comfy_i2i_provider, upstream, expected
    ):
        with capture_http() as router:
            route = router.post("https://comfy.test/upload/image")
            if isinstance(upstream, httpx.Response):
                route.mock(return_value=upstream)
            else:
                route.mock(side_effect=upstream)
            response = model_test_client.post(
                "/api/v1/custom-endpoints/trial-runs",
                json={"model_ref": {"provider_id": comfy_i2i_provider, "model_id": "comfy-i2i"}},
            )
            assert response.status_code == 201
            run_id = response.json()["id"]
            _drain(model_test_client, model_test_trial_runs, run_id)
        result = model_test_client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert result["status"] == "failed"
        assert result["diagnostic_error_code"] == expected

    async def test_custom_i2i_only_model_ref_with_omitted_parameters_supplies_default_probe_image(
        self,
        model_test_client: TestClient,
        model_test_trial_runs: TrialRunManager,
        comfy_i2i_provider: str,
    ) -> None:
        with capture_http() as router, bounded_poll_clock():
            upload_route = router.post("https://comfy.test/upload/image").mock(
                return_value=httpx.Response(200, json={"name": "probe.png", "subfolder": "arcreel"})
            )
            prompt_route = router.post("https://comfy.test/prompt").mock(
                return_value=httpx.Response(200, json={"prompt_id": "p-i2i"})
            )
            router.get("https://comfy.test/queue").mock(
                return_value=httpx.Response(
                    200, json={"queue_running": [[0, "p-i2i", {}, [], {}]], "queue_pending": []}
                )
            )
            router.get("https://comfy.test/history/p-i2i").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "p-i2i": {
                            "status": {"completed": True, "status_str": "success"},
                            "outputs": {"9": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}},
                        }
                    },
                )
            )
            router.get("https://comfy.test/view").mock(return_value=httpx.Response(200, content=PNG_BYTES))

            created = model_test_client.post(
                "/api/v1/custom-endpoints/trial-runs",
                json={"model_ref": {"provider_id": comfy_i2i_provider, "model_id": "comfy-i2i"}},
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(model_test_client, model_test_trial_runs, run_id)

        fetched = model_test_client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert upload_route.call_count == 1
        assert prompt_route.call_count == 1
