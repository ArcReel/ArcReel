"""方舟 Agent Plan 语音合成的线路协议：后端照常拼出生产地址，经 transport 注入层改投到本机回环替身。

替身在真实 socket 上按 HTTP Chunked 写出 JSON 对象流，分块边界、截断与业务错误都发生在线路上；协议依据
docs/api-docs/endpoints/ark-agent-plan-tts.md 所列官方文档。装配路径见单测 test_ark_agent_plan_audio_backend.py。
"""

import asyncio
import base64
import io
import json
import traceback
import wave
from functools import partial
from pathlib import Path

import httpx2
import pytest

from lib.backends.audio_backends import AudioSynthesisRequest
from lib.backends.audio_backends.ark_agent_plan import ArkAgentPlanAudioBackend
from lib.backends.voice_sources import PresetVoice
from lib.billing.call_failure import classify_call_failure
from lib.generation.task_failure import render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError, UnprocessableError
from lib.infra.retry import DEFAULT_MAX_ATTEMPTS
from tests.factories import make_display_names
from tests.loopback_http import ScriptedReply, loopback_server

pytestmark = pytest.mark.local_port

_PATH = "/api/v3/plan/tts/unidirectional"
_URL = f"https://openspeech.bytedance.com{_PATH}"
_MODEL = "seed-tts-2.0"
_PCM = b"\x01\x00\x02\x00\x03\x00\x04\x00"
_END = {"code": 20000000, "message": "ok", "data": None, "usage": {"text_words": 4}}


def _audio(data: bytes) -> dict:
    return {"code": 0, "message": "", "data": base64.b64encode(data).decode()}


def _sentence() -> dict:
    return {"code": 0, "message": "", "data": None, "sentence": {"text": "你好世界", "words": []}}


def _lines(*items: dict) -> list[bytes]:
    """一个分块一个对象，对象后跟换行。"""
    return [json.dumps(item).encode() + b"\n" for item in items]


def _request(tmp_path: Path, *, name: str = "o.wav", **kwargs) -> AudioSynthesisRequest:
    return AudioSynthesisRequest(
        text="你好世界", output_path=tmp_path / name, voice_source=PresetVoice("zh_female_vv_uranus_bigtts"), **kwargs
    )


def _frames(path: Path) -> tuple[bytes, tuple[int, int, int]]:
    with wave.open(io.BytesIO(path.read_bytes())) as wav:
        return wav.readframes(wav.getnframes()), (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())


async def _synthesize(server_replies: list[ScriptedReply], request: AudioSynthesisRequest):
    async with loopback_server(server_replies) as server:
        layer = server.redirect()
        backend = ArkAgentPlanAudioBackend(api_key="plan-key", model=_MODEL, transport_layer=layer)
        try:
            result = await backend.synthesize(request)
        except Exception as exc:
            return server, None, exc
    assert set(layer.seen) <= {_URL}
    return server, result, None


async def test_sends_the_documented_request_and_saves_wav(tmp_path: Path):
    replies = [ScriptedReply(chunks=_lines(_audio(_PCM[:4]), _sentence(), _audio(_PCM[4:]), _END))]
    server, result, error = await _synthesize(replies, _request(tmp_path, speed=1.2))

    assert error is None
    [received] = server.requests
    assert (received.method, received.path) == ("POST", _PATH)
    assert received.headers["x-api-key"] == "plan-key"
    assert received.headers["x-api-resource-id"] == "seed-tts-2.0"
    assert received.headers["x-control-require-usage-tokens-return"] == "text_words"
    assert received.headers["x-api-request-id"]
    assert json.loads(received.body) == {
        "req_params": {
            "text": "你好世界",
            "speaker": "zh_female_vv_uranus_bigtts",
            "audio_params": {"format": "pcm", "sample_rate": 24000, "speech_rate": 20},
        }
    }
    assert _frames(tmp_path / "o.wav") == (_PCM, (1, 2, 24000))
    assert (result.provider, result.model, result.text) == ("ark-agent-plan", _MODEL, "你好世界")
    assert result.billed_characters == 4


@pytest.mark.parametrize(
    "chunks",
    [
        [json.dumps(_audio(_PCM)).encode() + json.dumps(_END).encode()],
        [(json.dumps(_audio(_PCM)) + "\n\n" + json.dumps(_END) + "\n").encode()],
        [json.dumps(_audio(_PCM)).encode()[:9], json.dumps(_audio(_PCM)).encode()[9:], json.dumps(_END).encode()],
        [
            b"  " + json.dumps(_audio(_PCM)).encode() + b"\r\n" + json.dumps(_END).encode()[:5],
            json.dumps(_END).encode()[5:],
        ],
    ],
    ids=["concatenated", "blank-lines", "object-split-across-chunks", "objects-share-a-chunk"],
)
async def test_stream_framing_does_not_depend_on_chunk_or_line_boundaries(tmp_path: Path, chunks):
    _, result, error = await _synthesize([ScriptedReply(chunks=chunks)], _request(tmp_path))
    assert error is None
    assert _frames(tmp_path / "o.wav")[0] == _PCM
    assert result.billed_characters == 4


async def test_mp3_artifact_requests_mp3_and_keeps_bytes(tmp_path: Path):
    mp3 = b"ID3\x04mp3-frames"
    server, _, error = await _synthesize(
        [ScriptedReply(chunks=_lines(_audio(mp3), _END))], _request(tmp_path, name="o.mp3")
    )
    assert error is None
    assert json.loads(server.requests[0].body)["req_params"]["audio_params"]["format"] == "mp3"
    assert (tmp_path / "o.mp3").read_bytes() == mp3


@pytest.mark.parametrize(("speed", "rate"), [(0.5, -50), (1.0, 0), (2.0, 100), (None, None)])
async def test_speed_maps_to_the_documented_speech_rate(tmp_path: Path, speed, rate):
    server, _, error = await _synthesize(
        [ScriptedReply(chunks=_lines(_audio(_PCM), _END))], _request(tmp_path, speed=speed)
    )
    assert error is None
    audio_params = json.loads(server.requests[0].body)["req_params"]["audio_params"]
    if speed is None:
        assert "speech_rate" not in audio_params
    else:
        assert audio_params["speech_rate"] == rate


@pytest.mark.parametrize("speed", [0.49, 2.01])
async def test_out_of_range_speed_fails_before_any_billed_request(tmp_path: Path, speed):
    server, _, error = await _synthesize([], _request(tmp_path, speed=speed))
    assert isinstance(error, UnprocessableError)
    assert error.key == "narration_tts_speed_out_of_range"
    assert server.requests == []


def _rendered(error: Exception) -> list[str]:
    stored = encode_task_failure_message(error)
    rendered: list[str] = []
    for locale in ("zh", "en"):
        text = render_failure(stored, partial(translate, locale=locale), make_display_names(locale))
        assert text is not None
        assert not text.startswith("[")
        rendered.append(text)
    return rendered


@pytest.mark.parametrize(
    ("reply", "key", "code"),
    [
        (
            ScriptedReply(
                chunks=_lines(_audio(_PCM), {"code": 45000000, "message": "quota exceeded for types: concurrency"})
            ),
            "ark_agent_plan_tts_access_denied",
            45000000,
        ),
        (
            ScriptedReply(chunks=_lines({"code": 55000000, "message": "server error detail"})),
            "ark_agent_plan_tts_failed",
            55000000,
        ),
        (
            ScriptedReply(chunks=_lines({"code": 40402003, "message": "TTSExceededTextLimit:exceed max limit"})),
            "ark_agent_plan_tts_failed",
            40402003,
        ),
        (
            ScriptedReply(status=403, chunks=_lines({"code": 45000000, "message": "access denied"})),
            "ark_agent_plan_tts_access_denied",
            45000000,
        ),
        (
            ScriptedReply(status=401, chunks=[b"unauthorized"], content_type="text/plain"),
            "ark_agent_plan_tts_access_denied",
            401,
        ),
        (
            ScriptedReply(status=400, chunks=_lines({"code": 40402003, "message": "too long"})),
            "ark_agent_plan_tts_failed",
            40402003,
        ),
    ],
    ids=[
        "200-access-denied-after-audio",
        "200-server-error",
        "200-text-too-long",
        "403-business-code",
        "401-no-json",
        "400-business-code",
    ],
)
async def test_upstream_errors_never_become_artifacts_and_are_not_resubmitted(tmp_path: Path, reply, key, code):
    server, _, error = await _synthesize([reply], _request(tmp_path))

    assert isinstance(error, ApiError)
    assert (error.key, error.params) == (key, {"code": code})
    assert [request.path for request in server.requests] == [_PATH]
    assert not (tmp_path / "o.wav").exists()
    for text in _rendered(error):
        assert str(code) in text
        assert "detail" not in text
        assert "exceed max limit" not in text
        assert "quota exceeded" not in text


@pytest.mark.parametrize(
    "chunks",
    [
        _lines(_audio(_PCM)),
        _lines(_audio(_PCM), _sentence()),
        [json.dumps(_audio(_PCM)).encode(), json.dumps(_END).encode()[:-3]],
        _lines({"code": 0, "message": "", "data": "%%not-base64%%"}, _END),
        _lines({"code": 0, "message": "", "data": 12}, _END),
        _lines(_sentence(), _END),
        _lines(_audio(_PCM[:3]), _END),
        _lines(_audio(_PCM), {"message": "no code"}),
        [b"<html>gateway</html>"],
        [],
        _lines(_audio(_PCM), _END, {"code": 45000000, "message": "denied"}),
        [*_lines(_audio(_PCM), _END), b'{"code":'],
        _lines({"code": 10**200, "message": "unbounded code"}),
    ],
    ids=[
        "no-end-object",
        "ends-on-sentence",
        "cut-end-object",
        "invalid-base64",
        "data-not-string",
        "end-without-audio",
        "partial-pcm-frame",
        "object-without-code",
        "not-json",
        "empty-body",
        "error-after-end",
        "partial-object-after-end",
        "unbounded-code",
    ],
)
async def test_incomplete_streams_are_not_recorded_as_success(tmp_path: Path, chunks):
    server, _, error = await _synthesize([ScriptedReply(chunks=chunks)], _request(tmp_path))

    assert isinstance(error, ApiError)
    assert error.key == "ark_agent_plan_tts_incomplete"
    assert len(server.requests) == 1
    assert not (tmp_path / "o.wav").exists()
    _rendered(error)


async def test_connection_cut_mid_stream_retries_up_to_three_attempts(tmp_path: Path, poll_clock):
    replies = [ScriptedReply(chunks=_lines(_audio(_PCM), _audio(_PCM)), truncate=True)] * 3
    server, _, error = await _synthesize(replies, _request(tmp_path))

    assert isinstance(error, ApiError)
    assert error.key == "ark_agent_plan_tts_unreachable"
    assert len(server.requests) == DEFAULT_MAX_ATTEMPTS
    assert not (tmp_path / "o.wav").exists()


async def test_malformed_http_framing_does_not_leak_response_bytes(tmp_path: Path, caplog, poll_clock):
    reply = ScriptedReply(malformed_chunk_header=b"upstream-private-message plan-key")
    server, _, error = await _synthesize([reply] * 3, _request(tmp_path))
    assert isinstance(error, ApiError)
    assert error.key == "ark_agent_plan_tts_unreachable"
    diagnostics = caplog.text + "".join(traceback.format_exception(error)) + encode_task_failure_message(error)
    assert "upstream-private-message" not in diagnostics
    assert "plan-key" not in diagnostics
    assert len(server.requests) == DEFAULT_MAX_ATTEMPTS
    assert not (tmp_path / "o.wav").exists()


class _RaiseOnSend(httpx2.AsyncBaseTransport):
    """每次发送都抛同一个传输异常，并记下尝试次数：模拟请求在建立连接阶段就失败。"""

    def __init__(self, error: httpx2.RequestError) -> None:
        self.error = error
        self.attempts = 0

    def __call__(self, inner: httpx2.AsyncBaseTransport, /) -> httpx2.AsyncBaseTransport:
        return self

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.attempts += 1
        raise self.error


class _KeepHttpsToLoopback(httpx2.AsyncBaseTransport):
    """把请求改投到本机端口但保留 https：对端不说 TLS，握手在线路上失败。"""

    def __init__(self, port: int) -> None:
        self.port = port
        self._inner: httpx2.AsyncBaseTransport | None = None

    def __call__(self, inner: httpx2.AsyncBaseTransport, /) -> httpx2.AsyncBaseTransport:
        self._inner = inner
        return self

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        assert self._inner is not None
        request.url = request.url.copy_with(host="127.0.0.1", port=self.port)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        if self._inner is not None:
            await self._inner.aclose()


_RAW_CONNECT_TEXT = ("Errno", "nodename", "refused", "connection attempts", "SSL", "ssl", "timed out", "Proxy", "pool")


def _assert_unreachable_without_raw_text(error: Exception | None) -> None:
    assert isinstance(error, ApiError)
    assert (error.key, error.params) == ("ark_agent_plan_tts_unreachable", {})
    stored = encode_task_failure_message(error)
    surfaces = [stored, *_rendered(error), classify_call_failure(error).error_message]
    surfaces.append("".join(traceback.format_exception(error)))
    for text in surfaces:
        for raw in _RAW_CONNECT_TEXT:
            assert raw not in text
        assert "plan-key" not in text


@pytest.mark.parametrize(
    ("error", "record_code"),
    [
        (
            httpx2.ConnectError("[Errno 8] nodename nor servname provided, or not known"),
            "ark_agent_plan_tts_unreachable",
        ),
        (
            httpx2.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"),
            "ark_agent_plan_tts_unreachable",
        ),
        (httpx2.ConnectTimeout("timed out"), "timeout"),
        (httpx2.PoolTimeout("pool timed out"), "timeout"),
        (httpx2.ProxyError("407 Proxy Authentication Required"), "ark_agent_plan_tts_unreachable"),
    ],
    ids=["dns", "tls-verify", "connect-timeout", "pool-timeout", "proxy"],
)
async def test_connection_failures_become_a_localized_reason_after_retries(
    tmp_path: Path, caplog, poll_clock, error, record_code
):
    layer = _RaiseOnSend(error)
    backend = ArkAgentPlanAudioBackend(api_key="plan-key", model=_MODEL, transport_layer=layer)
    with pytest.raises(ApiError) as caught:
        await backend.synthesize(_request(tmp_path))

    assert layer.attempts == DEFAULT_MAX_ATTEMPTS
    assert not (tmp_path / "o.wav").exists()
    _assert_unreachable_without_raw_text(caught.value)
    assert classify_call_failure(caught.value).error_code == record_code
    assert type(error).__name__ in caplog.text
    assert "plan-key" not in caplog.text


async def test_local_protocol_error_is_not_retried_and_never_logs_its_text(tmp_path: Path, caplog, poll_clock):
    layer = _RaiseOnSend(httpx2.LocalProtocolError("Illegal header value b'plan-key'"))
    backend = ArkAgentPlanAudioBackend(api_key="plan-key", model=_MODEL, transport_layer=layer)
    with pytest.raises(ApiError) as caught:
        await backend.synthesize(_request(tmp_path))

    assert layer.attempts == 1
    _assert_unreachable_without_raw_text(caught.value)
    assert "LocalProtocolError" in caplog.text
    assert "Illegal header" not in caplog.text
    assert "plan-key" not in caplog.text


async def test_closed_port_on_the_wire_is_localized(tmp_path: Path, caplog, poll_clock):
    async with loopback_server([]) as closed:
        pass
    backend = ArkAgentPlanAudioBackend(api_key="plan-key", model=_MODEL, transport_layer=closed.redirect())
    with pytest.raises(ApiError) as caught:
        await backend.synthesize(_request(tmp_path))

    _assert_unreachable_without_raw_text(caught.value)
    assert not (tmp_path / "o.wav").exists()
    assert "plan-key" not in caplog.text


async def test_tls_handshake_failure_on_the_wire_is_localized(tmp_path: Path, caplog, poll_clock):
    attempts = 0

    async def plaintext(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal attempts
        attempts += 1
        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(plaintext, "127.0.0.1", 0)
    try:
        layer = _KeepHttpsToLoopback(server.sockets[0].getsockname()[1])
        backend = ArkAgentPlanAudioBackend(api_key="plan-key", model=_MODEL, transport_layer=layer)
        with pytest.raises(ApiError) as caught:
            await backend.synthesize(_request(tmp_path))
    finally:
        server.close()
        await server.wait_closed()

    _assert_unreachable_without_raw_text(caught.value)
    assert attempts == DEFAULT_MAX_ATTEMPTS
    assert not (tmp_path / "o.wav").exists()
    assert "plan-key" not in caplog.text


async def test_explicit_server_error_status_is_retried(tmp_path: Path, poll_clock):
    replies = [
        ScriptedReply(status=503, chunks=[b"busy"], content_type="text/plain"),
        ScriptedReply(chunks=_lines(_audio(_PCM), _END)),
    ]
    server, _, error = await _synthesize(replies, _request(tmp_path))

    assert error is None
    assert len(server.requests) == 2
    assert _frames(tmp_path / "o.wav")[0] == _PCM


@pytest.mark.parametrize(
    ("status", "chunks", "expected_code"),
    [
        pytest.param(502, [b"gateway failure"], 502, id="502-plain"),
        pytest.param(504, _lines({"code": 504, "message": "timeout"}), 504, id="504-http-code"),
        pytest.param(
            504,
            _lines({"code": 55000000, "message": "server error detail"}),
            55000000,
            id="504-server-business-code",
        ),
        pytest.param(
            502,
            _lines({"code": 55000000, "message": "server error detail"}),
            55000000,
            id="502-server-business-code",
        ),
    ],
)
async def test_gateway_failure_retries_and_maps_to_localized_error(
    tmp_path: Path, poll_clock, status, chunks, expected_code
):
    server, _, error = await _synthesize([ScriptedReply(status=status, chunks=chunks)] * 3, _request(tmp_path))
    assert isinstance(error, ApiError)
    assert (error.key, error.params) == ("ark_agent_plan_tts_failed", {"code": expected_code})
    assert len(server.requests) == DEFAULT_MAX_ATTEMPTS
    for text in _rendered(error):
        assert str(expected_code) in text
        assert "server error detail" not in text


@pytest.mark.parametrize("status", [429, 502, 504])
async def test_access_denied_code_on_retryable_status_uses_shared_submit_budget(tmp_path: Path, poll_clock, status):
    busy = ScriptedReply(
        status=status, chunks=_lines({"code": 45000000, "message": "quota exceeded for types: concurrency"})
    )
    server, _, error = await _synthesize([busy] * DEFAULT_MAX_ATTEMPTS, _request(tmp_path))

    assert isinstance(error, ApiError)
    assert (error.key, error.params) == ("ark_agent_plan_tts_access_denied", {"code": 45000000})
    assert [request.path for request in server.requests] == [_PATH] * DEFAULT_MAX_ATTEMPTS
    assert not (tmp_path / "o.wav").exists()
    _rendered(error)


@pytest.mark.parametrize(("status", "expected_attempts"), [(200, 1), (403, 1), (429, DEFAULT_MAX_ATTEMPTS)])
async def test_upstream_text_and_credentials_never_enter_diagnostics(
    tmp_path: Path, caplog, status, expected_attempts, poll_clock
):
    raw = "upstream-private-message plan-key"
    reply = ScriptedReply(
        status=status,
        chunks=_lines({"code": 45000000, "message": raw}),
        headers={"X-Tt-Logid": raw},
    )
    server, _, error = await _synthesize([reply] * DEFAULT_MAX_ATTEMPTS, _request(tmp_path))
    assert isinstance(error, ApiError)
    diagnostics = caplog.text + "".join(traceback.format_exception(error)) + encode_task_failure_message(error)
    assert "upstream-private-message" not in diagnostics
    assert "plan-key" not in diagnostics
    assert len(server.requests) == expected_attempts


async def test_write_failure_does_not_synthesize_again(tmp_path: Path):
    request = AudioSynthesisRequest(text="x", output_path=tmp_path / "missing" / "o.wav", voice_source=PresetVoice("v"))
    server, _, error = await _synthesize([ScriptedReply(chunks=_lines(_audio(_PCM), _END))] * 2, request)

    assert isinstance(error, FileNotFoundError)
    assert len(server.requests) == 1


async def test_missing_usage_keeps_the_synthesis_and_reports_no_billed_count(tmp_path: Path):
    end = {"code": 20000000, "message": "ok", "data": None}
    _, result, error = await _synthesize([ScriptedReply(chunks=_lines(_audio(_PCM), end))], _request(tmp_path))
    assert error is None
    assert result.billed_characters is None
    assert _frames(tmp_path / "o.wav")[0] == _PCM
