"""普通文本模型使用侧推理强度解析、保存校验与文本试跑高价值集成测试（Issue #4248）。"""

import json
from collections.abc import AsyncIterator

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import event

from lib.backends.text_backends.base import TextGenerationRequest, TextTaskType
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.backends.text_generator import TextGenerator
from lib.config.resolver import ConfigResolver, ProviderModel
from lib.config.service import ConfigService
from lib.custom_provider import make_provider_id
from lib.db import get_async_session
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.project.project_manager import ProjectManager
from lib.video_runtime.text import TextRuntime, inspect_text_model_capabilities, run_text_model_test
from server.http.error_handlers import register_error_handlers
from server.routers.projects import projects as projects_router
from server.routers.system import system_config as system_config_router
from tests.fakes import bind_session_factory, use_project_manager
from tests.http_capture import capture_http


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


async def _seed_custom_text_provider(
    db_factory, *, models: list[dict], base_url: str = "https://relay-4248.test/v1"
) -> str:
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
async def api_client(db_factory, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx2.AsyncClient]:
    bind_session_factory(monkeypatch, db_factory)
    test_app = FastAPI()
    register_error_handlers(test_app)
    test_app.include_router(system_config_router.router, prefix="/api/v1")
    test_app.include_router(projects_router.router, prefix="/api/v1")

    async def _override_session():
        async with db_factory() as session:
            yield session

    from server.http.auth import CurrentUserInfo, get_current_user

    test_app.dependency_overrides[get_async_session] = _override_session
    test_app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="creator", role="admin")
    transport = httpx2.ASGITransport(app=test_app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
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
        with capture_http() as router:

            def _handle(request: httpx2.Request) -> httpx2.Response:
                captured_bodies.append(json.loads(request.content.decode()))
                return httpx2.Response(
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

    async def test_for_task_reads_one_settings_snapshot(self, db_factory, db_engine):
        pid = await _seed_custom_text_provider(
            db_factory, models=[{"model_id": "relay", "display_name": "Relay", "endpoint": "openai-chat"}]
        )
        async with db_factory.begin() as session:
            svc = ConfigService(session)
            await svc.set_setting("default_text_backend", f"{pid}/ relay")
            await svc.set_setting("text_reasoning_effort_simple", "low")

        reads = []

        def record_read(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT") and "FROM system_setting" in statement:
                reads.append(statement)

        event.listen(db_engine.sync_engine, "before_cursor_execute", record_read)
        try:
            target = await TextRuntime(ConfigResolver(db_factory)).for_task(TextTaskType.OVERVIEW)
        finally:
            event.remove(db_engine.sync_engine, "before_cursor_execute", record_read)
        assert (target.snapshot.model_id, target.reasoning_effort) == ("relay", "low")
        assert len(reads) == 1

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
        with capture_http() as router:
            route = router.post("https://relay-4248.test/v1/chat/completions").mock(
                return_value=httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=_openai_sse())
            )
            with pytest.raises(UnsupportedReasoningEffortError):
                await runtime.for_task(TextTaskType.SCRIPT)
            assert route.call_count == 0


class TestTextModelConfigAndTestApi:
    async def test_capabilities_save_validation_and_connection_test_never_mutates_saved_config(
        self, db_factory, api_client: httpx2.AsyncClient, caplog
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

        caps_unknown = await api_client.get(
            "/api/v1/system/text-model-capabilities", params={"backend": unknown_gemini_id}
        )
        assert caps_unknown.status_code == 200, caps_unknown.text
        body_u = caps_unknown.json()
        assert body_u["endpoint"] == "gemini-generate"
        assert body_u["reasoning_efforts_known"] is False
        assert body_u["expressible_efforts"] == ["off", "low", "medium", "high"]
        assert body_u["allowed_reasoning_efforts"] == ["off", "low", "medium", "high"]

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
            headers={"Accept-Language": "en"},
        )
        assert saved_bad.status_code == 422
        assert "Choose an available level: low, medium" in saved_bad.json()["detail"]

        spaced = await api_client.patch(
            "/api/v1/system/config",
            json={"default_text_backend": f"{pid}/ relay-limited", "text_reasoning_effort_complex": "max"},
            headers={"Accept-Language": "en"},
        )
        assert spaced.status_code == 422, spaced.text
        assert "Choose an available level: low, medium" in spaced.json()["detail"]

        sent_payloads: list[dict] = []
        with capture_http() as router:
            router.route(host="testserver").pass_through()

            def _ok(request: httpx2.Request) -> httpx2.Response:
                sent_payloads.append(json.loads(request.content.decode()))
                return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=_openai_sse("OK"))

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

        with capture_http() as router:
            router.route(host="testserver").pass_through()
            route = router.post("https://relay-4248.test/v1/chat/completions").mock(
                return_value=httpx2.Response(
                    400,
                    json={
                        "error": {
                            "message": "Unknown reasoning_effort api_key=sk-upstream-secret-123 https://signed.example/a?X-Amz-Signature=hidden-signature",
                            "param": "reasoning_effort",
                        }
                    },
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
        assert "reasoning_effort" not in test_fail.json()["message"]
        assert "Unknown reasoning_effort" in test_fail.json()["error_detail"]
        assert "Unknown reasoning_effort" in caplog.text
        for secret in ("sk-upstream-secret-123", "hidden-signature"):
            assert secret not in test_fail.text
            assert secret not in caplog.text


@pytest.mark.parametrize("model", ["disabled", "missing", "image-only"])
async def test_explicit_custom_model_never_substitutes_default(db_factory, model):
    pid = await _seed_custom_text_provider(
        db_factory,
        models=[
            {"model_id": "default", "display_name": "Default", "endpoint": "openai-chat", "is_default": True},
            {"model_id": "disabled", "display_name": "Disabled", "endpoint": "openai-chat", "is_enabled": False},
            {"model_id": "image-only", "display_name": "Image", "endpoint": "openai-image"},
        ],
    )
    resolver = ConfigResolver(db_factory)
    selected = ProviderModel(pid, model)
    with capture_http(assert_all_called=True) as router:
        for operation in (inspect_text_model_capabilities, run_text_model_test):
            with pytest.raises(ValueError, match="custom text model not found or disabled"):
                await operation(resolver, selected)
        assert not router.calls


@pytest.mark.parametrize("model", ["disabled", "missing"])
async def test_save_validates_custom_fallback_but_explicit_lookups_stay_strict(db_factory, api_client, model):
    pid = await _seed_custom_text_provider(
        db_factory,
        models=[
            {
                "model_id": "default",
                "display_name": "Default",
                "endpoint": "openai-chat",
                "is_default": True,
                "capability_overrides": {"reasoning_efforts": []},
            },
            {"model_id": "disabled", "display_name": "Disabled", "endpoint": "openai-chat", "is_enabled": False},
        ],
    )
    backend = f"{pid}/{model}"
    saved = await api_client.patch(
        "/api/v1/system/config",
        json={"default_text_backend": backend, "text_reasoning_effort_simple": "high"},
        headers={"Accept-Language": "en"},
    )
    assert saved.status_code == 422
    assert f"{pid}/default (openai-chat) does not support explicit reasoning effort high" in saved.json()["detail"]

    caps = await api_client.get("/api/v1/system/text-model-capabilities", params={"backend": backend})
    assert caps.status_code == 422
    assert backend in caps.json()["detail"]
    probe = await api_client.post("/api/v1/system/text-model-test", json={"backend": backend})
    assert probe.status_code == 200
    assert probe.json()["success"] is False
    assert f"custom text model not found or disabled: {backend}" in probe.json()["error_detail"]


async def test_auto_selected_model_validates_global_and_project_save(db_factory, api_client, tmp_path, monkeypatch):
    pm = ProjectManager(tmp_path)
    use_project_manager(monkeypatch, pm)
    with pm.creating_project("auto", content_mode="narration", publish=False):
        pm.create_project_metadata("auto", "Auto", "", "narration")
    await _seed_custom_text_provider(
        db_factory,
        models=[
            {
                "model_id": "auto-text",
                "display_name": "Auto",
                "endpoint": "openai-chat",
                "is_enabled": True,
                "is_default": True,
                "capability_overrides": {"reasoning_efforts": []},
            },
        ],
    )
    for path in ("/api/v1/system/config", "/api/v1/projects/auto"):
        response = await api_client.patch(
            path, json={"text_reasoning_effort_complex": "high"}, headers={"Accept-Language": "en"}
        )
        assert response.status_code == 422, response.text
        assert "does not support explicit reasoning effort high" in response.json()["detail"]


async def test_missing_catalog_model_returns_guidance_on_test_and_save(api_client):
    backend = "gemini-aistudio/missing-catalog-text-model"
    headers = {"Accept-Language": "en"}
    test = await api_client.post("/api/v1/system/text-model-test", json={"backend": backend}, headers=headers)
    saved = await api_client.patch(
        "/api/v1/system/config",
        json={"default_text_backend": backend, "text_reasoning_effort_simple": "low"},
        headers=headers,
    )
    assert test.status_code == saved.status_code == 400
    assert test.json()["detail"] == saved.json()["detail"]
    assert "missing-catalog-text-model" in test.json()["detail"]
