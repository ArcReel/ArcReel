"""全模态保存态单模型连接测试路由与试跑集成测试（文本、图片、视频、音频与不支持兜底）。"""

import json
from collections.abc import Generator
from dataclasses import replace
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lib.billing.ledger import Ledger
from lib.catalog import query as catalog
from lib.catalog.user_entries import new_entry
from lib.config.resolver import ConfigResolver
from lib.custom_provider import make_provider_id
from lib.custom_provider.endpoint_test import TrialRunManager
from lib.db import get_async_session
from lib.db.models.api_call import ApiCall
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.i18n import _
from server.http.error_handlers import register_error_handlers
from server.routers.providers import custom_endpoints, provider_models
from server.routers.providers.endpoint_tests import get_config_resolver, get_model_test_ledger, get_trial_run_manager
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.fakes import bind_session_factory, bounded_poll_clock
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
) -> Generator[TestClient]:
    bind_session_factory(monkeypatch, model_test_session_factory)
    app = FastAPI()

    async def _override_session():
        async with model_test_session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_async_session] = _override_session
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


@pytest.mark.parametrize(
    ("discontinued", "base_url", "error_code", "message_key"),
    [
        (True, "https://relay.test/v1", "unsupported", "model_test_model_discontinued"),
        (False, "   ", "invalid_config", "endpoint_test_provider_base_url_required"),
    ],
)
async def test_decision_probe_reports_custom_model_unavailability(
    model_test_client: TestClient,
    model_test_session_factory: async_sessionmaker[AsyncSession],
    discontinued: bool,
    base_url: str,
    error_code: str,
    message_key: str,
):
    entry = new_entry(maker="sample", name="inspector", media_type="decision")
    catalog.install_user_entries([replace(entry, discontinued=discontinued)], [entry.key])
    pid = await _seed_custom_provider(
        model_test_session_factory,
        base_url=base_url,
        models=[
            {
                "model_id": "judge",
                "display_name": "Judge",
                "endpoint": "systemone",
                "entry_binding": "sample/inspector",
            }
        ],
    )
    response = model_test_client.post(f"/api/v1/providers/{pid}/models/test", json={"model_id": "judge"})
    assert response.status_code == 200
    result = response.json()
    assert result["success"] is False
    assert result["media_type"] == "decision"
    assert result["latency_ms"] is None
    assert (result["error_code"], result["message"]) == (error_code, _(message_key))
    assert await _list_api_calls(model_test_session_factory) == []


async def test_decision_probe_without_binary_support(
    model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession]
):
    pid = await _seed_custom_provider(
        model_test_session_factory,
        models=[
            {
                "model_id": "judge",
                "display_name": "Judge",
                "endpoint": "systemone",
                "capability_overrides": {"question_kinds": ["score"]},
            }
        ],
    )
    response = model_test_client.post(f"/api/v1/providers/{pid}/models/test", json={"model_id": "judge"})
    assert response.status_code == 200
    assert response.json()["success"] is False
    assert response.json()["error_code"] == "unsupported"
    assert await _list_api_calls(model_test_session_factory) == []


@pytest.mark.parametrize("valid", [True, False])
async def test_decision_endpoint_test_sends_one_question_and_records_trial(
    model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession], valid: bool
):
    pid = await _seed_custom_provider(
        model_test_session_factory,
        models=[
            {
                "model_id": "judge",
                "display_name": "Judge",
                "endpoint": "systemone",
                "path_overrides": {"generate": "/judge"},
            }
        ],
    )
    await _seed_custom_provider(
        model_test_session_factory,
        name="Broken",
        base_url="https://[",
        models=[
            {
                "model_id": "bad",
                "display_name": "Bad",
                "endpoint": "systemone",
                "path_overrides": {"generate": "/judge"},
            }
        ],
    )
    with capture_http() as router:
        route = router.post("https://relay.test/v1/judge").respond(
            json={"answers": {"ok": {"probability": 0.9}} if valid else {}, "usage": {"input_tokens": 4}}
        )
        response = model_test_client.post(f"/api/v1/providers/{pid}/models/test", json={"model_id": "judge"})
    assert response.status_code == 200
    assert response.json()["success"] is valid
    assert response.json()["media_type"] == "decision"
    body = request_json(only_request(route))
    assert list(body["questions"]) == ["ok"]
    assert body["questions"]["ok"]["type"] == "noul"
    assert "assets" not in body
    (call,) = await _list_api_calls(model_test_session_factory)
    assert (call.call_type, call.purpose, call.provider) == ("decision", "endpoint_trial", pid)
    assert call.status == ("success" if valid else "failed")


class TestTextModelConnectionTest:
    async def test_builtin_openai_responses_text_probe_uses_min_budget_and_records_ledger(
        self, model_test_client: TestClient, model_test_session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        await _seed_builtin_credential(model_test_session_factory, "openai", api_key="sk-openai-live-secret")
        with capture_http() as router:
            route = router.post("https://api.openai.com/v1/responses").mock(
                return_value=httpx2.Response(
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
                return_value=httpx2.Response(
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
            (402, "insufficient_balance"),
            (403, "permission_denied"),
            (429, "rate_limited"),
            (404, "invalid_endpoint"),
        ]
        for status_code, expected_code in cases:
            with capture_http() as router, bounded_poll_clock(step=0.01):
                route = router.post("https://relay.test/v1/chat/completions").mock(
                    return_value=httpx2.Response(
                        status_code,
                        json={"error": {"message": "bad key sk-custom-secret-9999"}},
                    )
                )
                resp = model_test_client.post(
                    f"/api/v1/providers/{pid}/models/test",
                    json={"model_id": "gpt-test"},
                    headers={"Accept-Language": "zh-CN"},
                )
            assert route.call_count == (3 if status_code == 429 else 1)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["success"] is False
            assert body["error_code"] == expected_code
            assert "sk-custom-secret-9999" not in resp.text

        with capture_http() as router:
            router.post("https://relay.test/v1/chat/completions").mock(
                side_effect=httpx2.ReadTimeout("timed out with sk-custom-secret-9999")
            )
            resp_timeout = model_test_client.post(
                f"/api/v1/providers/{pid}/models/test",
                json={"model_id": "gpt-test"},
            )
        assert resp_timeout.status_code == 200
        assert resp_timeout.json()["success"] is False
        assert resp_timeout.json()["error_code"] == "timeout"
        assert "sk-custom-secret-9999" not in resp_timeout.text
