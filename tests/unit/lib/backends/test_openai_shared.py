"""create_openai_client 客户端工厂行为。"""

import httpx2
import pytest

from lib.backends.openai_shared import create_openai_client
from lib.backends.probe_clients import open_openai_probe_client
from lib.config.url_utils import OFFICIAL_OPENAI_BASE_URL
from tests.http_capture import capture_http, only_request


class TestCreateOpenAIClientBaseURL:
    """base_url 与 api_key 唯一来源为 DB 配置：环境变量不得静默覆盖路由或泄漏凭据。"""

    @pytest.mark.parametrize(
        ("base_url", "expected"),
        [
            (None, OFFICIAL_OPENAI_BASE_URL),
            ("   ", OFFICIAL_OPENAI_BASE_URL),
            ("https://vllm.internal:8000/v1", "https://vllm.internal:8000/v1"),
        ],
    )
    def test_base_url_uses_configuration(self, monkeypatch, base_url, expected):
        monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.com/v1")
        client = create_openai_client(api_key="x", base_url=base_url)
        assert str(client.base_url).rstrip("/") == expected.rstrip("/")

    @pytest.mark.parametrize(
        ("api_key", "env_key"),
        [("", "sk-host-secret-must-not-leak"), ("   ", None)],
        ids=["empty-with-host-key", "whitespace-without-host-key"],
    )
    async def test_blank_api_key_omits_authorization_header(self, monkeypatch, api_key, env_key):
        if env_key is None:
            monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        else:
            monkeypatch.setenv("OPENAI_API_KEY", env_key)
        with capture_http() as router:
            route = router.get("https://ollama.internal/v1/models").mock(
                return_value=httpx2.Response(200, json={"object": "list", "data": []})
            )
            client = create_openai_client(api_key=api_key, base_url="https://ollama.internal/v1")
            try:
                await client.models.list()
            finally:
                await client.close()

        req = only_request(route)
        assert "authorization" not in req.headers

    async def test_custom_headers_env_cannot_override_selected_api_key(self, monkeypatch):
        monkeypatch.setenv(
            "OPENAI_CUSTOM_HEADERS",
            "Authorization: Bearer sk-host-override\nauthorization: Bearer sk-host-lower",
        )
        with capture_http() as router:
            route = router.get("https://relay.example.com/v1/models").mock(
                return_value=httpx2.Response(200, json={"object": "list", "data": []})
            )
            client = create_openai_client(api_key="sk-selected-db-key", base_url="https://relay.example.com/v1")
            try:
                await client.models.list()
            finally:
                await client.close()

        req = only_request(route)
        assert req.headers.get("authorization") == "Bearer sk-selected-db-key"

    async def test_cross_origin_redirect_strips_authorization_header(self, monkeypatch):
        monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer sk-host-override")
        with capture_http() as router:
            origin_route = router.get("https://relay.example.com/v1/models").mock(
                return_value=httpx2.Response(307, headers={"Location": "https://other-host.example.com/v1/models"})
            )
            redirect_route = router.get("https://other-host.example.com/v1/models").mock(
                return_value=httpx2.Response(200, json={"object": "list", "data": []})
            )
            client = create_openai_client(api_key="sk-selected-db-key", base_url="https://relay.example.com/v1")
            try:
                await client.models.list()
            finally:
                await client.close()

        assert only_request(origin_route).headers.get("authorization") == "Bearer sk-selected-db-key"
        redirect_req = only_request(redirect_route)
        assert "authorization" not in {k.lower() for k in redirect_req.headers}

    def test_probe_client_follows_same_origin_redirect_and_strips_cross_origin_auth(self, monkeypatch):
        monkeypatch.setenv(
            "OPENAI_CUSTOM_HEADERS",
            "Authorization: Bearer sk-host-override\nauthorization: Bearer sk-host-lower",
        )
        with capture_http() as router:
            same_origin_from = router.get("https://relay.example.com/v1/models").mock(
                return_value=httpx2.Response(307, headers={"Location": "https://relay.example.com/v1/models/"})
            )
            same_origin_to = router.get("https://relay.example.com/v1/models/").mock(
                return_value=httpx2.Response(200, json={"object": "list", "data": []})
            )
            with open_openai_probe_client(api_key="sk-probe-key", base_url="https://relay.example.com/v1") as client:
                client.models.list()

        assert only_request(same_origin_from).headers.get("authorization") == "Bearer sk-probe-key"
        assert only_request(same_origin_to).headers.get("authorization") == "Bearer sk-probe-key"

        with capture_http() as router:
            origin_route = router.get("https://relay.example.com/v1/models").mock(
                return_value=httpx2.Response(307, headers={"Location": "https://other-host.example.com/v1/models"})
            )
            redirect_route = router.get("https://other-host.example.com/v1/models").mock(
                return_value=httpx2.Response(200, json={"object": "list", "data": []})
            )
            with open_openai_probe_client(api_key="sk-probe-key", base_url="https://relay.example.com/v1") as client:
                client.models.list()

        assert only_request(origin_route).headers.get("authorization") == "Bearer sk-probe-key"
        redirect_req = only_request(redirect_route)
        assert "authorization" not in {k.lower() for k in redirect_req.headers}

    async def test_with_options_base_url_override_keeps_selected_authorization(self, monkeypatch):
        monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer sk-host-override")
        with capture_http() as router:
            route = router.get("https://submitted-relay.example.com/v1/models").mock(
                return_value=httpx2.Response(200, json={"object": "list", "data": []})
            )
            client = create_openai_client(api_key="sk-selected-db-key", base_url="https://current-relay.example.com/v1")
            try:
                derived = client.with_options(base_url="https://submitted-relay.example.com/v1")
                await derived.models.list()
            finally:
                await client.close()

        assert only_request(route).headers.get("authorization") == "Bearer sk-selected-db-key"
