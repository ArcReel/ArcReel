"""create_openai_client 客户端工厂行为。"""

import httpx2

from lib.backends.openai_shared import create_openai_client
from lib.backends.probe_clients import open_openai_probe_client
from lib.config.url_utils import OFFICIAL_OPENAI_BASE_URL
from tests.http_capture import capture_http, only_request


class TestCreateOpenAIClientBaseURL:
    """base_url 与 api_key 唯一来源为 DB 配置：环境变量不得静默覆盖路由或泄漏凭据。"""

    def test_empty_base_url_ignores_env_var(self, monkeypatch):
        monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.com/v1")
        client = create_openai_client(api_key="x", base_url=None)
        assert str(client.base_url).rstrip("/") == OFFICIAL_OPENAI_BASE_URL.rstrip("/")

    def test_whitespace_base_url_ignores_env_var(self, monkeypatch):
        monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.com/v1")
        client = create_openai_client(api_key="x", base_url="   ")
        assert str(client.base_url).rstrip("/") == OFFICIAL_OPENAI_BASE_URL.rstrip("/")

    def test_explicit_base_url_preserved(self, monkeypatch):
        monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.com/v1")
        client = create_openai_client(api_key="x", base_url="https://vllm.internal:8000/v1")
        assert str(client.base_url).rstrip("/") == "https://vllm.internal:8000/v1"

    async def test_empty_api_key_ignores_env_var_and_omits_authorization_header(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-host-secret-must-not-leak")
        with capture_http() as router:
            route = router.get("https://ollama.internal/v1/models").mock(
                return_value=httpx2.Response(200, json={"object": "list", "data": []})
            )
            client = create_openai_client(api_key="", base_url="https://ollama.internal/v1")
            try:
                await client.models.list()
            finally:
                await client.close()

        req = only_request(route)
        assert "authorization" not in {k.lower() for k in req.headers}

    async def test_empty_api_key_works_without_env_var(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        with capture_http() as router:
            route = router.get("https://ollama.internal/v1/models").mock(
                return_value=httpx2.Response(200, json={"object": "list", "data": []})
            )
            client = create_openai_client(api_key="   ", base_url="https://ollama.internal/v1")
            try:
                await client.models.list()
            finally:
                await client.close()

        req = only_request(route)
        assert "authorization" not in {k.lower() for k in req.headers}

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
