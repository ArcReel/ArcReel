"""lib.backends.vidu_shared 单元测试 — 重点校验凭证解析与连接测试的环境变量回退语义。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

import httpx2
import pytest

from lib.backends import vidu_shared
from tests.http_capture import HttpMockRoute, capture_http, only_request


class TestResolveViduApiKey:
    def test_explicit_key_wins(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("VIDU_API_KEY", "from-env")
        assert vidu_shared.resolve_vidu_api_key("explicit") == "explicit"

    def test_env_no_longer_falls_back(self, monkeypatch: pytest.MonkeyPatch):
        """spec §5.4：删除 env fallback——即使 VIDU_API_KEY 在环境中，缺失参数仍 raise。"""
        monkeypatch.setenv("VIDU_API_KEY", "from-env")
        with pytest.raises(ValueError, match="Vidu API Key"):
            vidu_shared.resolve_vidu_api_key(None)

    def test_missing_key_without_env(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("VIDU_API_KEY", raising=False)
        with pytest.raises(ValueError, match="Vidu API Key"):
            vidu_shared.resolve_vidu_api_key(None)


class TestViduConnectionTestKeyResolution:
    """连接测试 config 缺失 api_key 时必须在 resolve 阶段直接 raise（不应发起 HTTP 请求）。"""

    def test_missing_config_key_raises_before_http(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("VIDU_API_KEY", "from-env")

        with capture_http() as router:
            with pytest.raises(ValueError, match="Vidu API Key"):
                vidu_shared.test_vidu_connection({})

            assert router.calls.call_count == 0


@contextmanager
def _probe_route(*, status_code: int, body: str = "") -> Generator[HttpMockRoute]:
    """连接测试探针的出站流：走 capture_http() 在 transport 层拦截。

    白名单判定的输入是真实响应的状态码，URL 拼接与 Authorization 头都在断言范围内。
    """
    with capture_http() as router:
        yield router.get(url__regex=r".*/tasks/0/creations").mock(return_value=httpx2.Response(status_code, text=body))


class TestViduConnectionTestUrl:
    """验证连接测试用数字 task id（Vidu 服务端把 id 当 int 解析，非数字会 400 CODEC）。"""

    def test_url_uses_numeric_bogus_id(self):
        with _probe_route(status_code=404) as route:
            vidu_shared.test_vidu_connection({"api_key": "vda_test"})

        request = only_request(route)
        assert request.url.path.endswith("/tasks/0/creations")
        assert request.headers["authorization"] == "Token vda_test"

    def test_404_is_success(self):
        """404 = task 不存在但认证通过，白名单放行：不抛错，且探针请求确实发出去了。"""
        with _probe_route(status_code=404) as route:
            assert vidu_shared.test_vidu_connection({"api_key": "vda_test"}) is None

        assert route.call_count == 1

    def test_401_is_invalid_credential(self):
        with _probe_route(status_code=401), pytest.raises(RuntimeError, match="凭证无效"):
            vidu_shared.test_vidu_connection({"api_key": "vda_test"})

    def test_400_is_undecidable(self):
        with _probe_route(status_code=400, body="CODEC parse error"), pytest.raises(RuntimeError, match="无法判定"):
            vidu_shared.test_vidu_connection({"api_key": "vda_test"})


class TestFetchViduTaskErrorRedaction:
    async def test_poll_4xx_message_drops_query_credentials(self):
        with capture_http() as router:
            router.get(url__regex=r"^https://api\.vidu\.cn/ent/v2/tasks/t-1/creations").mock(
                return_value=httpx2.Response(401, json={"detail": "invalid token"})
            )
            async with httpx2.AsyncClient(
                base_url=vidu_shared.VIDU_BASE_URL, params={"api_key": "SECRETKEY"}
            ) as client:
                with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                    await vidu_shared.fetch_vidu_task(client, "t-1")

        assert "SECRETKEY" not in str(excinfo.value)
        assert excinfo.value.response.status_code == 401
