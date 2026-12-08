"""OpenAI 连通性探针单元测试（经共享连通性服务与 capture_http() 拦截出站 HTTP）。"""

from __future__ import annotations

import httpx2
import pytest

from lib.backends.connectivity import run_builtin_connectivity_check
from tests.factories import make_translator
from tests.http_capture import capture_http, only_request

_t = make_translator()

_DEFAULT_MODELS_URL = "https://api.openai.com/v1/models"


def _models_page(*model_ids: str, has_more: bool = False) -> dict[str, object]:
    payload: dict[str, object] = {
        "object": "list",
        "data": [{"id": model_id, "object": "model"} for model_id in model_ids],
    }
    if has_more:
        payload["has_more"] = True
        payload["last_id"] = model_ids[-1] if model_ids else "cursor-1"
    return payload


class TestOpenAIConnectivityProbe:
    async def test_success_returns_structured_diagnostics_without_model_filtering(self):
        with capture_http(assert_all_called=True) as http:
            route = http.get(_DEFAULT_MODELS_URL).respond(
                json=_models_page("text-embedding-3-large", "whisper-1"),
            )
            result = await run_builtin_connectivity_check("openai", {"api_key": "sk-test"}, _t)

        assert result is not None
        assert result.success is True
        assert result.operation == "list_models"
        assert result.error_code is None
        assert isinstance(result.latency_ms, int)
        assert result.latency_ms >= 0
        assert result.message == "连通正常"
        assert only_request(route).headers["authorization"] == "Bearer sk-test"

    async def test_empty_first_page_succeeds(self):
        with capture_http(assert_all_called=True) as http:
            http.get(_DEFAULT_MODELS_URL).respond(json=_models_page())
            result = await run_builtin_connectivity_check("openai", {"api_key": "sk-test"}, _t)

        assert result is not None
        assert result.success is True
        assert result.operation == "list_models"
        assert result.error_code is None

    async def test_paginated_response_only_fetches_first_page(self):
        with capture_http(assert_all_called=True) as http:
            route = http.get(_DEFAULT_MODELS_URL).respond(json=_models_page("gpt-5.4", has_more=True))
            result = await run_builtin_connectivity_check("openai", {"api_key": "sk-test"}, _t)

        assert result is not None
        assert result.success is True
        assert route.call_count == 1

    async def test_ignores_openai_base_url_env_var_when_credential_uses_default(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENAI_BASE_URL", "https://hijacked-env.example.invalid/v1")
        with capture_http(assert_all_called=True) as http:
            route = http.get(_DEFAULT_MODELS_URL).respond(json=_models_page("gpt-5.4"))
            result = await run_builtin_connectivity_check("openai", {"api_key": "sk-test"}, _t)

        assert result is not None
        assert result.success is True
        assert only_request(route).headers["authorization"] == "Bearer sk-test"

    async def test_custom_base_url_overrides_official_endpoint(self):
        with capture_http(assert_all_called=True) as http:
            route = http.get("https://custom.example.invalid/v1/models").respond(json=_models_page("gpt-5.4"))
            result = await run_builtin_connectivity_check(
                "openai",
                {"api_key": "sk-test", "base_url": "https://custom.example.invalid/v1"},
                _t,
            )

        assert result is not None
        assert result.success is True
        assert only_request(route).headers["authorization"] == "Bearer sk-test"

    @pytest.mark.parametrize(
        ("status_code", "expected_code"),
        [
            (401, "auth_failed"),
            (403, "permission_denied"),
            (429, "rate_limited"),
            (404, "invalid_endpoint"),
        ],
    )
    async def test_http_status_maps_to_structured_error_code(self, status_code: int, expected_code: str):
        with capture_http(assert_all_called=True) as http:
            http.get(_DEFAULT_MODELS_URL).respond(
                status_code=status_code,
                json={"error": {"message": "upstream failure with sk-secret-1234567890"}},
            )
            result = await run_builtin_connectivity_check("openai", {"api_key": "sk-invalid"}, _t)

        assert result is not None
        assert result.success is False
        assert result.operation == "list_models"
        assert result.error_code == expected_code
        assert "sk-secret-1234567890" not in result.message
        if status_code == 403:
            assert "列出模型" in result.message

    async def test_timeout_maps_to_timeout_error_code(self):
        with capture_http(assert_all_called=True) as http:
            http.get(_DEFAULT_MODELS_URL).mock(side_effect=httpx2.ReadTimeout("timed out"))
            result = await run_builtin_connectivity_check("openai", {"api_key": "sk-test"}, _t)

        assert result is not None
        assert result.success is False
        assert result.error_code == "timeout"

    async def test_network_error_maps_to_network_error_code(self):
        with capture_http(assert_all_called=True) as http:
            http.get(_DEFAULT_MODELS_URL).mock(side_effect=httpx2.ConnectError("connection refused"))
            result = await run_builtin_connectivity_check("openai", {"api_key": "sk-test"}, _t)

        assert result is not None
        assert result.success is False
        assert result.error_code == "network_error"

    async def test_unknown_error_strips_traceback_and_redacts_credentials(self):
        from lib.backends.connectivity import BuiltinProbeSpec

        def _boom(_config, _timeout):
            raise RuntimeError(
                "upstream failed with sk-leaked-token-999999\n"
                "Traceback (most recent call last):\n"
                '  File "/Users/alice/secret/app.py", line 42, in run\n'
                "RuntimeError: boom"
            )

        result = await run_builtin_connectivity_check(
            "openai",
            {"api_key": "sk-test"},
            _t,
            probe_spec=BuiltinProbeSpec("list_models", _boom),
        )

        assert result is not None
        assert result.success is False
        assert result.error_code == "unknown"
        assert "sk-leaked-token-999999" not in result.message
        assert "Traceback" not in result.message
        assert "/Users/alice/secret" not in result.message
