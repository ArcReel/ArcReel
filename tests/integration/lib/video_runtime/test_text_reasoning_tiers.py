"""普通文本模型使用侧推理强度解析、保存校验与文本试跑高价值集成测试（Issue #4248）。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from fastapi import FastAPI

from lib.backends.text_backends.base import TextGenerationRequest, TextTaskType
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.backends.text_generator import TextGenerator
from lib.config.resolver import ConfigResolver
from lib.config.service import ConfigService
from lib.custom_provider import make_provider_id
from lib.db import get_async_session
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.project.project_manager import ProjectManager
from lib.video_runtime.text import TextRuntime
from server.routers import projects as projects_router
from server.routers import system_config as system_config_router
from tests.fakes import bind_session_factory, use_project_manager


def _openai_sse(text: str = "OK") -> str:
    chunk = json.dumps(
        {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2},
        }
    )
    return f"data: {chunk}\n\ndata: [DONE]\n\n"


async def _seed_custom_text_provider(db_factory, *, models: list[dict], base_url: str = "https://relay-4248.test/v1") -> str:
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Relay 4248",
            discovery_format="openai",
            base_url=base_url,
            api_key="sk-test-4248",
            models=models,
        )
        await session.commit()
        return make_provider_id(provider.id)


@pytest.fixture
async def api_client(db_factory, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    bind_session_factory(monkeypatch, db_factory)
    test_app = FastAPI()
    test_app.include_router(system_config_router.router, prefix="/api/v1")
    test_app.include_router(projects_router.router, prefix="/api/v1")

    async def _override_session():
        async with db_factory() as session:
            yield session

    test_app.dependency_overrides[get_async_session] = _override_session
    transport = httpx.ASGITransport(app=test_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


class TestTextReasoningTierResolution:
    async def test_same_model_per_tier_and_project_inherit_vs_explicit_default(
        self, db_factory, tmp_path, monkeypatch: pytest.MonkeyPatch
    ):
        bind_session_factory(monkeypatch, db_factory)
        pm = ProjectManager(tmp_path)
        use_project_manager(monkeypatch, pm)
        monkeypatch.setattr("lib.video_runtime.text.get_project_manager", lambda: pm)

        pid = await _seed_custom_text_provider(
            db_factory,
            models=[
                {
                    "model_id": "relay-reasoner",
                    "display_name": "Relay Reasoner",
                    "endpoint": "openai-chat",
                    "is_enabled": True,
                }
            ],
        )
        backend_id = f"{pid}/relay-reasoner"
        async with db_factory.begin() as session:
            svc = ConfigService(session)
            await svc.set_setting("default_text_backend", backend_id)
            await svc.set_setting("text_reasoning_effort_simple", "off")
            await svc.set_setting("text_reasoning_effort_complex", "high")

        with pm.creating_project("proj-inherit", content_mode="narration", publish=False):
            pm.create_project_metadata("proj-inherit", "Inherit Project", "", "narration")
        with pm.creating_project("proj-default", content_mode="narration", publish=False):
            pm.create_project_metadata(
                "proj-default",
                "Explicit Default Project",
                "",
                "narration",
                extras={
                    "text_reasoning_effort_simple": "default",
                    "text_reasoning_effort_complex": "low",
                },
            )

        captured_bodies: list[dict] = []
        with respx.mock(assert_all_called=False) as router:
            def _handle(request: httpx.Request) -> httpx.Response:
                captured_bodies.append(json.loads(request.content.decode()))
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    text=_openai_sse("OK"),
                )

            router.post("https://relay-4248.test/v1/chat/completions").mock(side_effect=_handle)

            gen_simple = await TextGenerator.create(TextTaskType.OVERVIEW, "proj-inherit", purpose="overview")
            await gen_simple.generate(TextGenerationRequest(prompt="hi"), project_name="proj-inherit")
            gen_complex = await TextGenerator.create(TextTaskType.SCRIPT, "proj-inherit", purpose="script")
            await gen_complex.generate(TextGenerationRequest(prompt="hi"), project_name="proj-inherit")

            gen_default = await TextGenerator.create(TextTaskType.OVERVIEW, "proj-default", purpose="overview")
            await gen_default.generate(TextGenerationRequest(prompt="hi"), project_name="proj-default")
            gen_override = await TextGenerator.create(TextTaskType.SCRIPT, "proj-default", purpose="script")
            await gen_override.generate(TextGenerationRequest(prompt="hi"), project_name="proj-default")

        assert len(captured_bodies) == 4
        assert captured_bodies[0].get("reasoning_effort") == "none"
        assert captured_bodies[1].get("reasoning_effort") == "high"
        assert "reasoning_effort" not in captured_bodies[2]
        assert captured_bodies[3].get("reasoning_effort") == "low"

    async def test_unsupported_effort_rejected_before_outbound_call(self, db_factory, monkeypatch: pytest.MonkeyPatch):
        bind_session_factory(monkeypatch, db_factory)
        pid = await _seed_custom_text_provider(
            db_factory,
            models=[
                {
                    "model_id": "relay-no-reasoning",
                    "display_name": "No Reasoning",
                    "endpoint": "openai-chat",
                    "is_enabled": True,
                    "capability_overrides": {"reasoning_efforts": []},
                }
            ],
        )
        async with db_factory.begin() as session:
            svc = ConfigService(session)
            await svc.set_setting("default_text_backend", f"{pid}/relay-no-reasoning")
            await svc.set_setting("text_reasoning_effort_complex", "high")

        runtime = TextRuntime(ConfigResolver(db_factory))
        with respx.mock(assert_all_called=False) as router:
            route = router.post("https://relay-4248.test/v1/chat/completions").mock(
                return_value=httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_openai_sse())
            )
            with pytest.raises(UnsupportedReasoningEffortError):
                await runtime.for_task(TextTaskType.SCRIPT)
            assert route.call_count == 0


class TestTextModelConfigAndTestApi:
    async def test_capabilities_save_validation_and_connection_test_never_mutates_saved_config(
        self, db_factory, api_client: httpx.AsyncClient
    ):
        pid = await _seed_custom_text_provider(
            db_factory,
            models=[
                {
                    "model_id": "relay-unknown-dashscope",
                    "display_name": "Unknown DashScope",
                    "endpoint": "dashscope-chat",
                    "is_enabled": True,
                },
                {
                    "model_id": "relay-unknown-gemini",
                    "display_name": "Unknown Gemini",
                    "endpoint": "gemini-generate",
                    "is_enabled": True,
                },
                {
                    "model_id": "relay-limited",
                    "display_name": "Limited Reasoning",
                    "endpoint": "openai-chat",
                    "is_enabled": True,
                    "capability_overrides": {"reasoning_efforts": ["low", "medium"]},
                },
            ],
        )
        unknown_id = f"{pid}/relay-unknown-dashscope"
        unknown_gemini_id = f"{pid}/relay-unknown-gemini"
        limited_id = f"{pid}/relay-limited"

        caps_unknown = await api_client.get("/api/v1/system/text-model-capabilities", params={"backend": unknown_gemini_id})
        assert caps_unknown.status_code == 200, caps_unknown.text
        body_u = caps_unknown.json()
        assert body_u["endpoint"] == "gemini-generate"
        assert body_u["reasoning_efforts_known"] is False
        assert body_u["expressible_efforts"] == ["low", "medium", "high"]
        assert body_u["allowed_reasoning_efforts"] == ["low", "medium", "high"]

        caps_limited = await api_client.get("/api/v1/system/text-model-capabilities", params={"backend": limited_id})
        assert caps_limited.status_code == 200
        body_l = caps_limited.json()
        assert body_l["reasoning_efforts_known"] is True
        assert body_l["allowed_reasoning_efforts"] == ["low", "medium"]

        saved_ok = await api_client.patch(
            "/api/v1/system/config",
            json={
                "default_text_backend": limited_id,
                "text_reasoning_effort_simple": "low",
                "text_reasoning_effort_complex": "medium",
            },
        )
        assert saved_ok.status_code == 200
        assert saved_ok.json()["settings"]["text_reasoning_effort_simple"] == "low"
        assert saved_ok.json()["settings"]["text_reasoning_effort_complex"] == "medium"

        saved_bad = await api_client.patch(
            "/api/v1/system/config",
            json={"text_reasoning_effort_complex": "max"},
        )
        assert saved_bad.status_code == 422

        sent_payloads: list[dict] = []
        with respx.mock(assert_all_called=False) as router:
            router.route(host="testserver").pass_through()

            def _ok(request: httpx.Request) -> httpx.Response:
                sent_payloads.append(json.loads(request.content.decode()))
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_openai_sse("OK"))

            router.post("https://relay-4248.test/v1/chat/completions").mock(side_effect=_ok)
            test_ok = await api_client.post(
                "/api/v1/system/text-model-test",
                json={"backend": unknown_id, "reasoning_effort": "high"},
                headers={"Accept-Language": "zh-CN"},
            )

        assert test_ok.status_code == 200
        res_ok = test_ok.json()
        assert res_ok["success"] is True
        assert res_ok["message"] == "该端点接受了本次请求"
        assert res_ok["endpoint"] == "dashscope-chat"
        assert res_ok["reasoning_effort"] == "high"
        assert len(sent_payloads) == 1
        assert sent_payloads[0]["reasoning_effort"] == "high"
        assert sent_payloads[0]["enable_thinking"] is True

        after = (await api_client.get("/api/v1/system/config")).json()["settings"]
        assert after["default_text_backend"] == limited_id
        assert after["text_reasoning_effort_simple"] == "low"
        assert after["text_reasoning_effort_complex"] == "medium"

        with respx.mock(assert_all_called=False) as router:
            router.route(host="testserver").pass_through()
            route = router.post("https://relay-4248.test/v1/chat/completions").mock(
                return_value=httpx.Response(
                    400,
                    json={"error": {"message": "Unknown parameter: reasoning_effort", "param": "reasoning_effort"}},
                )
            )
            test_fail = await api_client.post(
                "/api/v1/system/text-model-test",
                json={"backend": unknown_id, "reasoning_effort": "low"},
                headers={"Accept-Language": "zh-CN"},
            )
            assert route.call_count == 1

        assert test_fail.status_code == 200
        assert test_fail.json()["success"] is False
        assert "reasoning_effort" in test_fail.json()["message"]
