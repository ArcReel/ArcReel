"""GeminiTextBackend tests."""

import asyncio
import json

import httpx2
import pytest
from google.genai.errors import ClientError, ServerError
from google.oauth2.credentials import Credentials
from pydantic import BaseModel

from lib.backends.text_backends.base import (
    ImageInput,
    RequestTokens,
    TextCapability,
    TextGenerationRequest,
    TextOutputTruncatedError,
)
from lib.backends.text_backends.gemini import GeminiTextBackend
from lib.backends.text_backends.streaming import TextWaitTimeout
from tests.fakes import bounded_poll_clock, captured_vertex_credentials
from tests.http_capture import PathPrefixRewrite, capture_http, request_json
from tests.unit.lib.backends.text_backends.response_schema_support import (
    response_schema_models,
)


def _sse(*frames):
    return httpx2.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content="".join("data: " + json.dumps(frame) + "\n\n" for frame in frames),
    )


def _frame(text, finish=None, *, thinking=False, usage=None):
    candidate = {"content": {"parts": [{"text": text, "thought": thinking}]}}
    if finish:
        candidate["finishReason"] = finish
    frame = {"candidates": [candidate]}
    if usage:
        frame["usageMetadata"] = usage
    return frame


@pytest.fixture
def backend():
    return GeminiTextBackend(api_key="k")


@pytest.fixture(params=["aistudio", "vertex"])
def channel(request, tmp_path):
    layer = PathPrefixRewrite("/", "/")
    if request.param == "aistudio":
        return GeminiTextBackend(api_key="k", transport_layer=layer), layer
    creds = tmp_path / "vertex.json"
    creds.write_text('{"project_id":"vertex-project"}')
    with captured_vertex_credentials() as load:
        load.return_value = Credentials(token="vertex-token")
        return GeminiTextBackend(backend="vertex", credentials_path=str(creds), transport_layer=layer), layer


class Answer(BaseModel):
    answer: int


TOKENS = {"promptTokenCount": 100, "cachedContentTokenCount": 70, "candidatesTokenCount": 5, "thoughtsTokenCount": 3}
BILL = RequestTokens(input_tokens=100, cache_read_tokens=70, output_tokens=8)


@pytest.mark.parametrize(
    ("finish", "usage"),
    [("STOP", TOKENS), ("STOP", None), ("MAX_TOKENS", TOKENS), ("CONTINUATION", TOKENS), (None, TOKENS)],
)
async def test_stream_outcome(channel, finish, usage):
    backend, layer = channel
    bills, progress = [], []
    frames = [_frame("思考", thinking=True) for _ in range(5)]
    frames += [_frame('{"answer":1}', usage=usage), _frame("", finish)]
    request = TextGenerationRequest(
        prompt="question",
        response_schema=Answer,
        on_progress=progress.append,
        on_usage=bills.append,
        system_prompt="system",
    )
    with capture_http() as router, bounded_poll_clock(step=45):
        route = router.post(path__regex=":streamGenerateContent$").mock(return_value=_sse(*frames))
        if finish in {"MAX_TOKENS", "CONTINUATION"}:
            with pytest.raises(TextOutputTruncatedError):
                await backend.generate(request)
        elif finish is None:
            with pytest.raises(RuntimeError, match="terminal"):
                await backend.generate(request)
        else:
            result = await backend.generate(request)
            assert result.text == '{"answer":1}'
            assert result.request_tokens() == ([BILL] if usage else [])
    assert bills == ([BILL] if usage else [])
    assert [(p.characters, p.thinking) for p in progress if p.phase == "receiving"] == [(0, True)] * 5 + [(12, False)]
    assert route.call_count == layer.closed == 1
    wire = route.calls.last.request
    assert wire.url.params["alt"] == "sse"
    assert wire.extensions["timeout"] == {"connect": 15, "read": None, "write": None, "pool": 15}
    body = request_json(wire)
    config = body["generationConfig"]
    assert "responseSchema" in config
    assert "responseJsonSchema" not in config
    assert "maxOutputTokens" not in config
    assert body["systemInstruction"]["parts"][0]["text"] == "system"


async def test_cancel_after_partial_usage(channel):
    backend, layer = channel
    bills = []
    waiting = asyncio.Event()

    class Paused(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield _sse(_frame("partial", usage=TOKENS)).content
            waiting.set()
            await asyncio.Event().wait()

    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(
            return_value=httpx2.Response(200, stream=Paused())
        )
        task = asyncio.create_task(backend.generate(TextGenerationRequest(prompt="hello", on_usage=bills.append)))
        try:
            async with asyncio.timeout(5):
                await waiting.wait()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert bills == [BILL]
    assert route.call_count == layer.closed == 1


async def test_native_and_fallback_are_individually_billed_and_redacted(backend, caplog):
    bills = []
    with capture_http() as router, caplog.at_level("INFO"):
        route = router.post(path__regex=":streamGenerateContent$").mock(
            side_effect=[
                _sse(_frame("private output", "STOP", usage=TOKENS)),
                _sse(_frame('<think>abc</think>\n```json\n{"answer":1}\n```', "STOP", usage=TOKENS)),
            ]
        )
        result = await backend.generate(
            TextGenerationRequest(
                prompt="private prompt", max_output_tokens=123, response_schema=Answer, on_usage=bills.append
            )
        )
    assert result.text == '{"answer":1}'
    assert bills == result.request_tokens() == [BILL, BILL]
    first, second = [request_json(call.request) for call in route.calls]
    assert first["generationConfig"]["maxOutputTokens"] == 123
    assert "responseSchema" not in second["generationConfig"]
    assert "JSON Schema" in second["contents"][0]["parts"][0]["text"]
    assert "private prompt" not in caplog.text
    assert "private output" not in caplog.text


async def test_retry_limit_counts_actual_http_requests(channel):
    backend, layer = channel
    with capture_http() as router, bounded_poll_clock(step=1):
        route = router.post(path__regex=":streamGenerateContent$").respond(503, json={"error": {"code": 503}})
        with pytest.raises(ServerError):
            await backend.generate(TextGenerationRequest(prompt="hello"))
    assert route.call_count == layer.closed == 3


def test_defaults_and_capabilities(backend):
    assert (backend.name, backend.model) == ("gemini", "gemini-3.8-flash")
    assert backend.capabilities == {
        TextCapability.TEXT_GENERATION,
        TextCapability.STRUCTURED_OUTPUT,
        TextCapability.VISION,
    }
    with pytest.raises(ValueError, match="API Key"):
        GeminiTextBackend()


async def _wire_response_schema(backend: GeminiTextBackend, schema: dict | type) -> dict:
    """经公开 backend.generate() 走真实 google-genai SDK 校验与序列化，捕获出站 responseSchema。"""
    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").respond(401, json={"error": {"code": 401}})
        with pytest.raises(ClientError):
            await backend.generate(TextGenerationRequest(prompt="x", response_schema=schema))
    config = request_json(route.calls.last.request)["generationConfig"]
    assert "responseJsonSchema" not in config
    return config["responseSchema"]


class TestResponseSchema:
    async def test_episode_script_integer_enum_stringified_on_wire(self, backend):
        """回归：duration_seconds 整数 enum 在 responseSchema 通道转为字符串枚举并通过真实 SDK 校验。"""
        from lib.script.script_models import build_episode_script_model

        wire = await _wire_response_schema(backend, build_episode_script_model("narration", [4, 6, 8]))
        seg_props = wire["properties"]["segments"]["items"]["properties"]
        assert seg_props["duration_seconds"]["enum"] == ["4", "6", "8"]
        assert seg_props["duration_seconds"]["type"] == "STRING"

    async def test_single_value_duration_const_normalized_to_enum_on_wire(self, backend):
        """单值 supported_durations 渲染为 const，归一为单元素字符串 enum 以保留生成层硬约束。"""
        from lib.script.script_models import build_episode_script_model

        wire = await _wire_response_schema(backend, build_episode_script_model("narration", [8]))
        ds = wire["properties"]["segments"]["items"]["properties"]["duration_seconds"]
        assert "const" not in ds
        assert ds["enum"] == ["8"]
        assert ds["type"] == "STRING"

    async def test_const_to_enum_distinguishes_keyword_field_name_and_data_on_wire(self, backend):
        """区分 const 的三种位置：schema 关键字（归一）、字段名（值仍是子 schema）、实例数据（不动）。"""
        schema = {
            "type": "object",
            "properties": {
                "duration_seconds": {"const": 8, "type": "integer"},
                "const": {"type": "string"},
                "default": {"const": 6, "type": "integer"},
                "with_default": {"type": "object", "default": {"const": 42}},
            },
        }
        props = (await _wire_response_schema(backend, schema))["properties"]
        assert props["duration_seconds"] == {"type": "STRING", "enum": ["8"]}
        assert props["const"] == {"type": "STRING"}
        assert props["default"] == {"type": "STRING", "enum": ["6"]}
        assert props["with_default"]["default"] == {"const": 42}

    async def test_all_script_and_response_schemas_send_normalized_schema_on_the_wire(self, backend):
        """全部结构化输出与剧本模型经真实 SDK 校验并发出：无 additionalProperties、无整数 enum/const 报错。"""
        from lib.script.script_models import build_episode_script_model

        assert any(_keys_anywhere(m.model_json_schema(), {"additionalProperties"}) for m in response_schema_models())
        schemas = response_schema_models() + [
            build_episode_script_model(mode, durations)
            for mode in ("narration", "drama", "ad")
            for durations in ([4, 6, 8], [8])
        ]
        assert schemas
        with capture_http() as router:
            route = router.post(path__regex=":streamGenerateContent$").respond(401, json={"error": {"code": 401}})
            for model in schemas:
                with pytest.raises(ClientError):
                    await backend.generate(TextGenerationRequest(prompt="x", response_schema=model))
                schema = request_json(route.calls.last.request)["generationConfig"]["responseSchema"]
                assert schema["type"] == "OBJECT"
                assert _keys_anywhere(schema, {"additionalProperties", "additional_properties"}) == [], model.__name__


def _keys_anywhere(node: object, names: set[str]) -> list[str]:
    """递归收集 dict 中任何层级出现的指定 key（含属性名位置，用于断言「完全不含」）。"""
    found: list[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k in names:
                found.append(k)
            found.extend(_keys_anywhere(v, names))
    elif isinstance(node, list):
        for item in node:
            found.extend(_keys_anywhere(item, names))
    return found


class TestAdditionalPropertiesStripped:
    """Gemini Developer API 的 responseSchema 不认识 additionalProperties，下发即 400 INVALID_ARGUMENT。"""

    async def test_strips_at_every_nesting_level_including_array_items_and_union_members(self, backend):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "items": {
                    "type": "array",
                    "items": {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "string"}}},
                },
                "either": {"anyOf": [{"type": "object", "additionalProperties": True}, {"type": "string"}]},
            },
        }
        out = await _wire_response_schema(backend, schema)
        assert _keys_anywhere(out, {"additionalProperties", "additional_properties"}) == []
        assert out["properties"]["items"]["items"]["properties"] == {"a": {"type": "STRING"}}
        assert out["properties"]["either"]["any_of"][0] == {"type": "OBJECT"}

    async def test_keeps_property_named_additional_properties_and_instance_data(self, backend):
        """只剥 schema 关键字：同名字段、enum/default 实例数据里的同名内容保持原样。"""
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "additionalProperties": {"type": "string", "description": "字段名恰好叫 additionalProperties"},
                "nested": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"additionalProperties": {"type": "integer"}},
                },
                "with_default": {"type": "object", "default": {"additionalProperties": False}},
                "with_enum": {"type": "string", "enum": ["additionalProperties", "other"]},
            },
            "required": ["additionalProperties"],
        }
        out = await _wire_response_schema(backend, schema)
        props = out["properties"]
        assert "additionalProperties" not in {k for k in out if k != "properties"}
        assert "additional_properties" not in out
        assert props["additionalProperties"] == {"type": "STRING", "description": "字段名恰好叫 additionalProperties"}
        assert props["nested"] == {"type": "OBJECT", "properties": {"additionalProperties": {"type": "INTEGER"}}}
        assert props["with_default"]["default"] == {"additionalProperties": False}
        assert props["with_enum"]["enum"] == ["additionalProperties", "other"]
        assert out["required"] == ["additionalProperties"]


async def test_error_in_accepted_stream_does_not_replay(channel):
    backend, layer = channel
    with capture_http() as router, bounded_poll_clock(step=1):
        route = router.post(path__regex=":streamGenerateContent$").mock(return_value=_sse({"error": {"code": 503}}))
        with pytest.raises(ServerError):
            await backend.generate(TextGenerationRequest(prompt="x"))
    assert route.call_count == layer.closed == 1


async def test_native_rejection_falls_back(channel):
    backend, layer = channel
    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(
            side_effect=[httpx2.Response(400, json={"error": {"code": 400}}), _sse(_frame('{"answer":1}', "STOP"))]
        )
        result = await backend.generate(TextGenerationRequest(prompt="x", response_schema=Answer))
    assert result.text == '{"answer":1}'
    assert route.call_count == layer.closed == 2


async def test_read_timeout_bills_latest_partial_usage(channel):
    backend, layer = channel
    bills = []

    class TimedOut(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield _sse(_frame("partial", usage=TOKENS)).content
            yield _sse({"usageMetadata": {"thoughtsTokenCount": 7}}).content
            raise httpx2.ReadTimeout("stalled")

    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(
            return_value=httpx2.Response(200, stream=TimedOut())
        )
        with pytest.raises(TextWaitTimeout):
            await backend.generate(TextGenerationRequest(prompt="x", on_usage=bills.append))
    assert route.call_count == layer.closed == 1
    assert bills == [RequestTokens(input_tokens=100, cache_read_tokens=70, output_tokens=12)]


async def test_image_and_prompt_are_sent_together(backend, tmp_path):
    from PIL import Image

    path = tmp_path / "reference.png"
    Image.new("RGB", (2, 2)).save(path)
    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(return_value=_sse(_frame("cut", "MAX_TOKENS")))
        result = await backend.generate(TextGenerationRequest(prompt="describe", images=[ImageInput(path=path)]))
    assert result.text == "cut"
    assert result.truncated
    parts = request_json(route.calls.last.request)["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mime_type"] == "image/png"
    assert parts[1] == {"text": "describe"}


@pytest.mark.parametrize(("effort", "wire_level"), [("low", "LOW"), ("medium", "MEDIUM"), ("high", "HIGH")])
async def test_reasoning_effort_encodes_thinking_level(backend, effort, wire_level):
    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(return_value=_sse(_frame("ok", "STOP")))
        result = await backend.generate(TextGenerationRequest(prompt="hi", reasoning_effort=effort))
    assert result.text == "ok"
    body = request_json(route.calls.last.request)
    assert body["generationConfig"]["thinkingConfig"] == {"thinking_level": wire_level}


async def test_off_sends_zero_thinking_budget(backend):
    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(return_value=_sse(_frame("ok", "STOP")))
        await backend.generate(TextGenerationRequest(prompt="hi", reasoning_effort="off"))
    thinking = request_json(route.calls.last.request)["generationConfig"]["thinkingConfig"]
    assert thinking in ({"thinkingBudget": 0}, {"thinking_budget": 0})


async def test_default_reasoning_effort_omits_thinking_config(backend):
    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(return_value=_sse(_frame("ok", "STOP")))
        await backend.generate(TextGenerationRequest(prompt="hi"))
    body = request_json(route.calls.last.request)
    assert "thinkingConfig" not in body.get("generationConfig", {})


@pytest.mark.parametrize("unsupported", ["xhigh", "max"])
async def test_inexpressible_reasoning_effort_rejected_before_http(backend, unsupported):
    from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError

    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(return_value=_sse(_frame("ok", "STOP")))
        with pytest.raises(UnsupportedReasoningEffortError):
            await backend.generate(TextGenerationRequest(prompt="hi", reasoning_effort=unsupported))
    assert route.call_count == 0


async def test_rejected_thinking_config_with_schema_does_not_fall_back(backend):
    with capture_http() as router:
        route = router.post(path__regex=":streamGenerateContent$").mock(
            return_value=httpx2.Response(
                400,
                json={"error": {"code": 400, "message": "Thinking level is not supported for this model"}},
            )
        )
        with pytest.raises(ClientError):
            await backend.generate(TextGenerationRequest(prompt="hi", response_schema=Answer, reasoning_effort="high"))
    assert route.call_count == 1


async def test_production_google_clients_ignore_host_env_hijack(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """宿主机设置 GOOGLE_GENAI_USE_VERTEXAI / GOOGLE_GEMINI_BASE_URL / GOOGLE_VERTEX_BASE_URL 时不被劫持。"""
    from lib.backends.gemini_shared import create_gemini_client

    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "https://hijacked-gemini.example.invalid/")
    monkeypatch.setenv("GOOGLE_VERTEX_BASE_URL", "https://hijacked-vertex.example.invalid/")

    creds_path = tmp_path / "vertex.json"
    creds_path.write_text('{"project_id": "env-test-project"}', encoding="utf-8")

    with capture_http() as router:
        aistudio_route = router.post(
            url__startswith="https://generativelanguage.googleapis.com/",
            path__regex=":streamGenerateContent$",
        ).mock(return_value=_sse(_frame("ok-ai", "STOP")))
        vertex_route = router.post(
            url__startswith="https://aiplatform.googleapis.com/",
            path__regex=":streamGenerateContent$",
        ).mock(return_value=_sse(_frame("ok-vx", "STOP")))
        regional_route = router.get(
            url__startswith="https://us-central1-aiplatform.googleapis.com/",
        ).mock(return_value=httpx2.Response(200, json={"models": []}))

        ai_backend = GeminiTextBackend(api_key="test-key")
        ai_res = await ai_backend.generate(TextGenerationRequest(prompt="hi"))
        assert ai_res.text == "ok-ai"
        assert aistudio_route.call_count == 1

        with captured_vertex_credentials() as load:
            load.return_value = Credentials(token="vertex-token")
            vx_backend = GeminiTextBackend(backend="vertex", credentials_path=str(creds_path))
            vx_res = await vx_backend.generate(TextGenerationRequest(prompt="hi"))
            assert vx_res.text == "ok-vx"
            assert vertex_route.call_count == 1

            with create_gemini_client(
                backend_type="vertex",
                credentials_path=str(creds_path),
                base_url="https://should-be-ignored.example.invalid/",
                location="us-central1",
            ) as regional_client:
                list(regional_client.models.list())
            assert regional_route.call_count == 1


def test_vertex_credentials_error_preserves_i18n_key_in_model_test():
    from lib.backends.gemini_shared import VertexCredentialsError
    from lib.video_runtime.model_test import classify_model_test_exception

    exc = VertexCredentialsError("vertex_json_missing_project_id", "raw chinese fallback")
    code, msg = classify_model_test_exception(exc, media_type="text", _t=lambda key, **_kw: f"t:{key}")
    assert code == "invalid_config"
    assert msg == "t:vertex_json_missing_project_id"
