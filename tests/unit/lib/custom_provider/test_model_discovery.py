"""模型发现（discover_models / infer_endpoint smoke check）单元测试。"""

import httpx2
import pytest

from lib.backends.artifact_download_guard import ArtifactDestinationRejectedError
from tests.http_capture import capture_http, only_request


def _openai_list(*model_ids: str) -> dict:
    return {"object": "list", "data": [{"id": m, "object": "model", "created": 0, "owned_by": "x"} for m in model_ids]}


def _google_list(*models: dict[str, object] | str) -> dict:
    return {"models": [{"name": m} if isinstance(m, str) else m for m in models]}


class TestInferEndpointSmoke:
    """轻量 smoke check：确认 infer_endpoint 仍可从 endpoints 模块导入并返回合理值。"""

    def test_text_model(self):
        from lib.custom_provider.endpoints import infer_endpoint

        assert infer_endpoint("gpt-4o", "openai") == "openai-chat"

    def test_image_model(self):
        from lib.custom_provider.endpoints import infer_endpoint

        assert infer_endpoint("dall-e-3", "openai") == "openai-images"

    def test_video_model(self):
        from lib.custom_provider.endpoints import infer_endpoint

        assert infer_endpoint("kling-v2", "openai") == "kling-video-silent"
        assert infer_endpoint("sora-2", "openai") == "openai-video"

    def test_google_text(self):
        from lib.custom_provider.endpoints import infer_endpoint

        assert infer_endpoint("gemini-3-flash", "google") == "gemini-generate"


class TestDiscoverModelsOpenAI:
    async def test_basic_discovery(self):
        """基本模型发现流程，返回 endpoint 字段。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            route = http.get("https://api.example.com/v1/models").respond(
                json=_openai_list("gpt-4o", "dall-e-3", "kling-v2")
            )
            result = await discover_models(
                discovery_format="openai",
                base_url="https://api.example.com/v1",
                api_key="sk-test",
            )

        assert only_request(route).headers["authorization"] == "Bearer sk-test"
        assert len(result) == 3
        ids = [m["model_id"] for m in result]
        assert ids == ["dall-e-3", "gpt-4o", "kling-v2"]
        by_id = {m["model_id"]: m for m in result}
        assert by_id["gpt-4o"]["endpoint"] == "openai-chat"
        assert by_id["kling-v2"]["endpoint"] == "kling-video-silent"
        assert by_id["dall-e-3"]["endpoint"] == "openai-images"
        assert {m["endpoint"] for m in result if m["is_default"]} == {
            "openai-chat",
            "kling-video-silent",
            "openai-images",
        }

    async def test_each_model_reports_the_entry_it_maps_to(self):
        """发现结果带出按名字对应到的条目，对应不上时为 None：新建模型时就能看到哪些会记为未定价。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://api.example.com/v1/models").respond(json=_openai_list("openai/GPT-5.4", "my-private-llm"))
            result = await discover_models(
                discovery_format="openai", base_url="https://api.example.com/v1", api_key="k"
            )

        matched = {m["model_id"]: m["matched_entry"] for m in result}
        assert matched["my-private-llm"] is None
        assert (matched["openai/GPT-5.4"]["maker"], matched["openai/GPT-5.4"]["name"]) == ("openai", "gpt-5.4")

    async def test_amphibious_model_maps_by_name_inferred_media_type(self):
        """两栖模型不限媒体类型时对应不上，按名字推断的媒体类型取条目，端点在条目的媒体类型内选。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://api.example.com/v1/models").respond(json=_openai_list("kling-v3-omni"))
            [result] = await discover_models(
                discovery_format="openai", base_url="https://api.example.com/v1", api_key="k"
            )

        assert (result["recognized"], result["media_type"], result["endpoint"]) == (True, "video", "kling-video-audio")
        assert result["matched_entry"]["media_type"] == "video"
        assert result["endpoint_by_media_type"]["image"] == "kling-image"

    async def test_default_marking(self):
        """每种 media_type 的第一个模型（排序后）标为 is_default=True。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://api.example.com/v1/models").respond(
                json=_openai_list("gpt-5.4", "gpt-5.4-mini", "dall-e-4", "gpt-image-1.5")
            )
            result = await discover_models(
                discovery_format="openai",
                base_url="https://api.example.com/v1",
                api_key="sk-test",
            )

        text_models = [m for m in result if m["endpoint"] == "openai-chat"]
        image_models = [m for m in result if m["endpoint"] == "openai-images"]

        assert text_models[0]["is_default"] is True
        assert text_models[1]["is_default"] is False
        assert image_models[0]["is_default"] is True
        assert image_models[1]["is_default"] is False

    async def test_tts_model_derives_audio_media_type(self):
        """TTS 模型推到 openai-tts，audio 自成 media_type 默认组（不与 text 默认互斥）。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://api.example.com/v1/models").respond(json=_openai_list("gpt-4o", "tts-1", "tts-1-hd"))
            result = await discover_models(
                discovery_format="openai",
                base_url="https://api.example.com/v1",
                api_key="sk-test",
            )

        audio_models = [m for m in result if m["endpoint"] == "openai-tts"]
        text_models = [m for m in result if m["endpoint"] == "openai-chat"]
        assert [m["model_id"] for m in audio_models] == ["tts-1", "tts-1-hd"]
        assert audio_models[0]["is_default"] is True
        assert audio_models[1]["is_default"] is False
        assert text_models[0]["is_default"] is True

    async def test_all_enabled(self):
        """所有发现的模型都应标记为 is_enabled=True。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://api.example.com/v1/models").respond(json=_openai_list("gpt-4o"))
            result = await discover_models(
                discovery_format="openai",
                base_url="https://api.example.com/v1",
                api_key="sk-test",
            )

        assert all(m["is_enabled"] is True for m in result)

    async def test_display_name_equals_model_id(self):
        """display_name 应等于 model_id。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://api.example.com/v1/models").respond(json=_openai_list("gpt-4o"))
            result = await discover_models(
                discovery_format="openai",
                base_url="https://api.example.com/v1",
                api_key="sk-test",
            )

        assert result[0]["display_name"] == "gpt-4o"

    async def test_api_unreachable(self):
        """API 不可达时应抛出异常。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://unreachable.example.com/v1/models").mock(
                side_effect=httpx2.ConnectError("Connection refused")
            )
            with pytest.raises(Exception, match="Connection"):
                await discover_models(
                    discovery_format="openai",
                    base_url="https://unreachable.example.com/v1",
                    api_key="sk-test",
                )

    async def test_empty_model_list(self):
        """返回空模型列表时结果为空。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://api.example.com/v1/models").respond(json=_openai_list())
            result = await discover_models(
                discovery_format="openai",
                base_url="https://api.example.com/v1",
                api_key="sk-test",
            )

        assert result == []


class TestDiscoverModelsGoogle:
    async def test_basic_discovery(self):
        """Google 格式基本模型发现。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get(url__startswith="https://generativelanguage.googleapis.com/").respond(
                json=_google_list("models/gemini-3-flash", "models/veo-3")
            )
            result = await discover_models(
                discovery_format="google",
                base_url="https://generativelanguage.googleapis.com/",
                api_key="test-key",
            )

        assert len(result) == 2
        for m in result:
            assert "endpoint" in m

    async def test_infer_from_model_id(self):
        """通过 model_id 关键字推断 endpoint。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get(url__startswith="https://generativelanguage.googleapis.com/").respond(
                json=_google_list(
                    "models/gemini-3-flash",
                    "models/gemini-3-flash-image-preview",
                    "models/veo-3",
                )
            )
            result = await discover_models(
                discovery_format="google",
                base_url=None,
                api_key="test-key",
            )

        by_id = {m["model_id"]: m for m in result}
        assert by_id["gemini-3-flash"]["endpoint"] == "gemini-generate"
        assert by_id["gemini-3-flash-image-preview"]["endpoint"] == "gemini-image"
        assert by_id["veo-3"]["endpoint"] == "gemini-video"

    async def test_default_marking_google(self):
        """Google 格式的 default 标记逻辑。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get(url__startswith="https://generativelanguage.googleapis.com/").respond(
                json=_google_list("models/gemini-3-flash", "models/gemini-3-pro")
            )
            result = await discover_models(
                discovery_format="google",
                base_url=None,
                api_key="test-key",
            )

        text_models = [m for m in result if m["endpoint"] == "gemini-generate"]
        assert text_models[0]["is_default"] is True
        assert text_models[1]["is_default"] is False

    async def test_strips_models_prefix(self):
        """Google API 返回的模型名带 'models/' 前缀，应去除。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get(url__startswith="https://generativelanguage.googleapis.com/").respond(
                json=_google_list("models/gemini-3-flash")
            )
            result = await discover_models(
                discovery_format="google",
                base_url=None,
                api_key="test-key",
            )

        assert result[0]["model_id"] == "gemini-3-flash"
        assert result[0]["display_name"] == "gemini-3-flash"

    async def test_text_models_prefill_output_token_limit(self):
        """文本模型用 outputTokenLimit 预填最大输出长度；其他媒体类型与缺这一项的模型不预填。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get(url__startswith="https://generativelanguage.googleapis.com/").respond(
                json=_google_list(
                    {"name": "models/gemini-3-flash", "outputTokenLimit": 65536},
                    {"name": "models/gemini-3-pro"},
                    {"name": "models/gemini-3-flash-image-preview", "outputTokenLimit": 32768},
                )
            )
            result = await discover_models(discovery_format="google", base_url=None, api_key="test-key")

        assert {m["model_id"]: m["max_output_tokens"] for m in result} == {
            "gemini-3-flash": 65536,
            "gemini-3-pro": None,
            "gemini-3-flash-image-preview": None,
        }

    async def test_no_base_url(self, monkeypatch: pytest.MonkeyPatch):
        """base_url 为 None 时显式请求官方地址，不被 GOOGLE_GEMINI_BASE_URL 劫持。"""
        from lib.custom_provider.discovery import discover_models

        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "https://hijacked-env.example.invalid/")
        with capture_http() as http:
            route = http.get(url__startswith="https://generativelanguage.googleapis.com/").respond(json=_google_list())
            await discover_models(
                discovery_format="google",
                base_url=None,
                api_key="test-key",
            )

        assert only_request(route).headers["x-goog-api-key"] == "test-key"

    async def test_with_base_url(self):
        """base_url 不为空时请求自定义地址。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            route = http.get(url__startswith="https://custom-endpoint.com/").respond(json=_google_list())
            await discover_models(
                discovery_format="google",
                base_url="https://custom-endpoint.com/",
                api_key="test-key",
            )

        assert only_request(route).headers["x-goog-api-key"] == "test-key"


class TestUnknownFormat:
    async def test_unknown_discovery_format(self):
        from lib.custom_provider.discovery import discover_models

        with pytest.raises(ValueError, match=r"discovery_format.*anthropic"):
            await discover_models(
                discovery_format="bogus",
                base_url="https://api.example.com",
                api_key="sk-test",
            )


class TestDiscoverModelsAnthropic:
    async def test_pages_preserve_ids_and_first_display_name(self):
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            route = http.get("https://relay.example.com/v1/models").mock(
                side_effect=[
                    httpx2.Response(
                        200, json={"data": [{"id": "z", "display_name": "First"}], "has_more": True, "last_id": "z"}
                    ),
                    httpx2.Response(
                        200, json={"data": [{"id": "z", "display_name": "Duplicate"}, {"id": "a"}], "has_more": False}
                    ),
                ]
            )
            models = await discover_models(
                discovery_format="anthropic", base_url="https://relay.example.com", api_key="key"
            )

        assert [dict(call.request.url.params) for call in route.calls] == [{}, {"after_id": "z"}]
        assert [model["model_id"] for model in models] == ["a", "z"]
        assert models[1]["display_name"] == "First"

    async def test_exhausted_budget_stops_before_the_next_request(self, monkeypatch):
        import asyncio

        from lib.custom_provider.discovery import discover_models

        loop = asyncio.get_running_loop()
        clock = loop.time
        offset = 0.0
        monkeypatch.setattr(loop, "time", lambda: clock() + offset)

        def page(request):
            nonlocal offset
            offset += 1000.0
            return httpx2.Response(200, json={"data": [{"id": "a"}], "has_more": True, "last_id": "a"})

        with capture_http() as http:
            route = http.get("http://127.0.0.1/v1/models").mock(side_effect=page)
            with pytest.raises(TimeoutError):
                await discover_models(discovery_format="anthropic", base_url="http://127.0.0.1", api_key="test")
        only_request(route)

    async def test_basic_discovery(self):
        """Anthropic 协议返回的模型按 id 排序，附带 anthropic-messages 端点与首条默认标记并保留上游 display_name。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            route = http.get("https://example.com/anthropic/v1/models").respond(
                json={
                    "data": [
                        {"id": "claude-opus-4-7", "display_name": "Opus 4.7"},
                        {"id": "claude-haiku-4-5", "display_name": "Haiku 4.5"},
                    ]
                }
            )
            result = await discover_models(
                discovery_format="anthropic",
                base_url="https://example.com/anthropic/v1/messages",
                api_key="sk-ant-test",
            )

        assert [m["model_id"] for m in result] == ["claude-haiku-4-5", "claude-opus-4-7"]
        assert [m["display_name"] for m in result] == ["Haiku 4.5", "Opus 4.7"]
        assert [m["endpoint"] for m in result] == ["anthropic-messages", "anthropic-messages"]
        assert [m["media_type"] for m in result] == ["text", "text"]
        assert [m["is_default"] for m in result] == [True, False]
        assert all(m["is_enabled"] is True for m in result)
        assert result[0]["endpoint_by_media_type"]["text"] == "anthropic-messages"
        request = only_request(route)
        assert request.headers["x-api-key"] == "sk-ant-test"
        assert request.headers["anthropic-version"] == "2023-06-01"

    async def test_default_base_url_when_none(self):
        """base_url 缺省时使用官方 https://api.anthropic.com。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            route = http.get("https://api.anthropic.com/v1/models").respond(json={"data": []})
            await discover_models(discovery_format="anthropic", base_url=None, api_key="key")

        assert route.call_count == 1

    async def test_skips_entries_without_id(self):
        """data 中 id 缺失的条目被跳过；缺 display_name 的条目以 id 作显示名。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get("https://api.anthropic.com/v1/models").respond(
                json={"data": [{"id": "claude-x"}, {"display_name": "no id"}]}
            )
            result = await discover_models(discovery_format="anthropic", base_url=None, api_key="k")

        assert [m["model_id"] for m in result] == ["claude-x"]
        assert result[0]["display_name"] == "claude-x"

    @pytest.mark.parametrize(
        "base_url",
        [
            "https://ant-user:sk-leaked-userinfo@relay.example.com/anthropic",
            "https://relay.example.com/anthropic?api_key=sk-leaked-query",
            "https://relay.example.com/anthropic#frag",
            "relay.example.com/anthropic",
        ],
    )
    async def test_rejects_unsupported_base_url(self, base_url: str):
        """带 query / fragment / userinfo 或缺 scheme 的地址在发起请求前就被拒，消息不回显输入。"""
        from lib.config.url_utils import InvalidAnthropicBaseUrlError
        from lib.custom_provider.discovery import discover_models

        with pytest.raises(InvalidAnthropicBaseUrlError) as exc_info:
            await discover_models(discovery_format="anthropic", base_url=base_url, api_key="sk-ant")
        assert "sk-leaked" not in str(exc_info.value)

    async def test_status_error_message_drops_request_url(self):
        """4xx 抛的是脱敏后的 HTTPStatusError：消息只留 status 与请求 URL，不带响应体。"""
        base_url = "https://relay.example.com/anthropic"
        from lib.custom_provider.discovery import discover_models

        with capture_http() as http:
            http.get(host="relay.example.com").respond(status_code=401, text="unauthorized sk-body-secret")
            with pytest.raises(httpx2.HTTPStatusError) as exc_info:
                await discover_models(discovery_format="anthropic", base_url=base_url, api_key="sk-ant")

        assert str(exc_info.value) == "401 response for https://relay.example.com/anthropic/v1/models"
        assert "sk-body-secret" not in str(exc_info.value)
        assert exc_info.value.response.status_code == 401

    @pytest.mark.parametrize(
        ("base_url", "expected"),
        [
            ("https://api.minimaxi.com/anthropic", "https://api.minimaxi.com/anthropic/v1/models"),
            ("https://api.deepseek.com/anthropic", "https://api.deepseek.com/anthropic/v1/models"),
            ("https://api.anthropic.com", "https://api.anthropic.com/v1/models"),
            ("https://open.bigmodel.cn/api/anthropic/", "https://open.bigmodel.cn/api/anthropic/v1/models"),
        ],
    )
    async def test_keeps_subpath_when_appending_models_path(self, base_url: str, expected: str):
        from lib.custom_provider.discovery import discover_models

        with capture_http() as router:
            route = router.get(expected).respond(json={"data": [{"id": "claude-x", "display_name": "X"}]})
            models = await discover_models(discovery_format="anthropic", base_url=base_url, api_key="sk")

        assert route.call_count == 1
        assert str(route.calls[0].request.url) == expected
        assert models[0]["model_id"] == "claude-x"

    async def test_retries_with_bearer_after_401(self):
        """只认 Authorization 的网关（火山方舟）：x-api-key 拿 401 后换 Bearer 重试。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as router:
            route = router.get("https://ark.cn-beijing.volces.com/api/plan/v1/models").mock(
                side_effect=[
                    httpx2.Response(401, text="unauthorized"),
                    httpx2.Response(200, json={"data": [{"id": "doubao-seed-evolving"}]}),
                ]
            )
            models = await discover_models(
                discovery_format="anthropic",
                base_url="https://ark.cn-beijing.volces.com/api/plan",
                api_key="sk",
            )

        assert [m["model_id"] for m in models] == ["doubao-seed-evolving"]
        assert route.call_count == 2
        assert route.calls[0].request.headers["x-api-key"] == "sk"
        assert route.calls[1].request.headers["authorization"] == "Bearer sk"
        assert "x-api-key" not in route.calls[1].request.headers

    @pytest.mark.parametrize(
        "base_url",
        [
            "http://169.254.169.254",
            "http://[fd00:ec2::254]",
            "http://100.100.100.200",
            "http://192.0.0.192",
        ],
    )
    async def test_refuses_metadata_destinations(self, base_url: str):
        """模型发现与产物下载共用同一道出站目的地校验。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as router:
            route = router.get(f"{base_url}/v1/models").respond(json={"data": []})
            with pytest.raises(ArtifactDestinationRejectedError, match="disallowed address"):
                await discover_models(discovery_format="anthropic", base_url=base_url, api_key="sk")

        assert route.call_count == 0

    @pytest.mark.parametrize("base_url", ["http://127.0.0.1:11434", "http://192.168.24.7:8000"])
    async def test_keeps_loopback_and_private_destinations(self, base_url: str):
        """自建网关合法地跑在环回与私网上，这道校验不许把它们一并拦掉。"""
        from lib.custom_provider.discovery import discover_models

        with capture_http() as router:
            route = router.get(f"{base_url}/v1/models").respond(json={"data": [{"id": "claude-x"}]})
            models = await discover_models(discovery_format="anthropic", base_url=base_url, api_key="sk")

        assert route.call_count == 1
        assert [m["model_id"] for m in models] == ["claude-x"]
