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
