"""lib.backends.ark_shared 纯函数单元测试（不打真实 HTTP）。"""

from __future__ import annotations

import pytest

from lib.backends.ark_shared import ARK_BASE_URL, ark_base_url, resolve_ark_api_key


class TestBaseUrlNormalization:
    def test_default_base(self):
        assert ark_base_url(None) == ARK_BASE_URL

    def test_trailing_slash_stripped(self):
        assert ark_base_url("https://ark.cn-beijing.volces.com/api/v3/") == ARK_BASE_URL

    def test_multiple_trailing_slashes_stripped(self):
        assert ark_base_url("https://ark.cn-beijing.volces.com/api/v3//") == ARK_BASE_URL

    def test_no_trailing_slash_is_idempotent(self):
        assert ark_base_url(ARK_BASE_URL) == ARK_BASE_URL

    def test_whitespace_falls_back_to_default(self):
        assert ark_base_url("   ") == ARK_BASE_URL

    def test_surrounding_whitespace_stripped(self):
        assert ark_base_url("  https://ark.cn-beijing.volces.com/api/v3/  ") == ARK_BASE_URL

    def test_non_standard_path_preserved(self):
        custom = "https://ark.cn-beijing.volces.com/api/plan/v3"
        assert ark_base_url(custom) == custom
        assert ark_base_url(custom + "/") == custom


class TestApiKeyResolution:
    def test_strips_and_returns(self):
        assert resolve_ark_api_key("  sk-abc  ") == "sk-abc"

    def test_missing_raises(self):
        with pytest.raises(ValueError, match=r"请到系统配置页填写 Ark API Key"):
            resolve_ark_api_key(None)

    def test_blank_raises(self):
        with pytest.raises(ValueError, match=r"请到系统配置页填写 Ark API Key"):
            resolve_ark_api_key("   ")


class TestArkConnectivityProbe:
    @pytest.mark.parametrize(
        "payload",
        [
            {"text": "<html><body>SPA fallback</body></html>"},
            {"json": ["not", "a", "dict"]},
        ],
    )
    async def test_probe_ark_rejects_non_json_or_non_dict_200(self, payload: dict):
        import httpx2

        from lib.backends.connectivity import run_builtin_connectivity_check
        from tests.http_capture import capture_http

        with capture_http() as router:
            route = router.get(f"{ARK_BASE_URL}/contents/generations/tasks", params={"page_size": "1"}).mock(
                return_value=httpx2.Response(200, **payload)
            )
            result = await run_builtin_connectivity_check("ark", {"api_key": "sk-test"}, lambda key, **_kw: key)

        assert route.call_count == 1
        assert result.success is False
        assert result.error_code == "invalid_endpoint"
