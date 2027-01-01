"""DashScopeSpeechSynthesizerBackend：百炼 SpeechSynthesizer 同步语音合成（capture_http() 在 transport 层替身）。

响应 fixture 取官方非流式示例的最小形态，出处 https://help.aliyun.com/zh/model-studio/qwen-audio-tts-http-api ；
3.1 系的 token 用量字段名见同页 ``usage`` 字段说明。
"""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

import httpx2
import pytest

from lib.backends.audio_backends import AudioCapability, AudioSynthesisRequest
from lib.backends.audio_backends.dashscope_speech_synthesizer import (
    DashScopeSpeechSynthesizerBackend,
    voices_for_model,
)
from lib.backends.endpoint_prefill import infer_endpoint, infer_media_type
from lib.backends.voice_sources import PresetVoice
from tests.http_capture import HttpMockRoute, capture_http, only_request, request_json

_HOST = "https://dashscope.aliyuncs.com"
_SYNTH_URL = f"{_HOST}/api/v1/services/audio/tts/SpeechSynthesizer"
_AUDIO_URL = "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/out.wav?Expires=1&Signature=s"


def _official_response(usage: dict) -> dict:
    """官方非流式响应形态：音频是 output.audio.url 指向的文件，output.audio.data 为空串。"""
    return {
        "request_id": "ee88b03d-0457-9286-8c67-000000000000",
        "output": {
            "finish_reason": "stop",
            "audio": {
                "data": "",
                "url": _AUDIO_URL,
                "id": "audio_ee88b03d-0457-9286-8c67-000000000000",
                "expires_at": 1772697707,
            },
        },
        "usage": usage,
    }


class _Routes(NamedTuple):
    synthesize: HttpMockRoute
    download: HttpMockRoute


@contextmanager
def _routes(
    *, synth: httpx2.Response | None = None, synth_url: str = _SYNTH_URL, download: bytes = b"audio-bytes"
) -> Generator[_Routes]:
    with capture_http() as router:
        synth_route = router.post(synth_url)
        synth_route.mock(return_value=synth or httpx2.Response(200, json=_official_response({"characters": 15})))
        download_route = router.get(_AUDIO_URL)
        download_route.mock(return_value=httpx2.Response(200, content=download))
        yield _Routes(synthesize=synth_route, download=download_route)


def _request(tmp_path: Path, *, name: str = "o.wav", speed: float | None = None) -> AudioSynthesisRequest:
    return AudioSynthesisRequest(
        text="我家的后面有一个很大的花园。",
        output_path=tmp_path / name,
        voice_source=PresetVoice("longanhuan_v3.1"),
        speed=speed,
    )


class TestRequest:
    async def test_posts_speech_synthesizer_body_and_downloads_audio_url(self, tmp_path: Path):
        with _routes(download=b"audio-bytes") as routes:
            backend = DashScopeSpeechSynthesizerBackend(api_key="sk", model="qwen-audio-3.0-tts-flash", base_url=_HOST)
            result = await backend.synthesize(_request(tmp_path))

        submitted = only_request(routes.synthesize)
        assert submitted.url.path == "/api/v1/services/audio/tts/SpeechSynthesizer"
        assert submitted.headers["Authorization"] == "Bearer sk"
        assert "X-DashScope-Async" not in submitted.headers
        assert "X-DashScope-SSE" not in submitted.headers
        assert request_json(submitted) == {
            "model": "qwen-audio-3.0-tts-flash",
            "input": {
                "text": "我家的后面有一个很大的花园。",
                "voice": "longanhuan_v3.1",
                "format": "wav",
                "sample_rate": 24000,
            },
        }
        assert str(only_request(routes.download).url) == _AUDIO_URL
        assert (tmp_path / "o.wav").read_bytes() == b"audio-bytes"
        assert result.text == "我家的后面有一个很大的花园。"
        assert result.billed_characters == 15
        assert result.input_tokens is None
        assert result.audio_output_tokens is None

    async def test_workspace_host_keeps_the_same_path(self, tmp_path: Path):
        host = "https://ws-123.cn-beijing.maas.aliyuncs.com"
        with _routes(synth_url=f"{host}/api/v1/services/audio/tts/SpeechSynthesizer") as routes:
            backend = DashScopeSpeechSynthesizerBackend(api_key="sk", base_url=f"{host}/api/v1")
            await backend.synthesize(_request(tmp_path))
        assert routes.synthesize.call_count == 1

    @pytest.mark.parametrize(("name", "expected"), [("o.mp3", "mp3"), ("o.opus", "opus"), ("o.flac", "wav")])
    async def test_format_follows_output_extension(self, tmp_path: Path, name: str, expected: str):
        with _routes() as routes:
            await DashScopeSpeechSynthesizerBackend(api_key="sk").synthesize(_request(tmp_path, name=name))
        assert request_json(only_request(routes.synthesize))["input"]["format"] == expected

    @pytest.mark.parametrize(("speed", "rate"), [(1.2, 1.2), (0.5, 0.5), (2.0, 2.0)])
    async def test_speed_is_sent_as_rate_within_range(self, tmp_path: Path, speed: float, rate: float):
        with _routes() as routes:
            await DashScopeSpeechSynthesizerBackend(api_key="sk").synthesize(_request(tmp_path, speed=speed))
        body = request_json(only_request(routes.synthesize))["input"]
        assert body["rate"] == rate
        assert "speed" not in body

    @pytest.mark.parametrize("speed", [0.3, 3.0])
    async def test_speed_outside_range_is_rejected(self, tmp_path: Path, speed: float):
        from lib.infra.api_errors import UnprocessableError

        with _routes() as routes, pytest.raises(UnprocessableError, match="narration_tts_speed_out_of_range"):
            await DashScopeSpeechSynthesizerBackend(api_key="sk").synthesize(_request(tmp_path, speed=speed))
        assert routes.synthesize.call_count == 0

    async def test_reports_characters_alongside_token_usage_of_31_models(self, tmp_path: Path):
        usage = {"characters": 15, "input_tokens": 12, "output_tokens": 340, "total_tokens": 352}
        with _routes(synth=httpx2.Response(200, json=_official_response(usage))):
            result = await DashScopeSpeechSynthesizerBackend(api_key="sk").synthesize(_request(tmp_path))
        assert result.billed_characters == 15
        assert result.input_tokens == 12
        assert result.audio_output_tokens == 340

    @pytest.mark.parametrize("bad", [None, "12", True, -1, 1.5])
    async def test_malformed_token_fields_are_treated_as_unreported(self, tmp_path: Path, bad: object):
        usage = {"characters": 0, "input_tokens": bad, "output_tokens": bad}
        with _routes(synth=httpx2.Response(200, json=_official_response(usage))):
            result = await DashScopeSpeechSynthesizerBackend(api_key="sk").synthesize(_request(tmp_path))
        assert result.billed_characters == 0
        assert result.input_tokens is None
        assert result.audio_output_tokens is None

    @pytest.mark.parametrize("bad", [None, "12", True, -1, 1.5])
    async def test_invalid_characters_leave_text_fallback_available(self, tmp_path: Path, bad: object):
        usage = {"characters": bad, "input_tokens": 12}
        with _routes(synth=httpx2.Response(200, json=_official_response(usage))):
            result = await DashScopeSpeechSynthesizerBackend(api_key="sk").synthesize(_request(tmp_path))
        assert result.billed_characters is None
        assert result.input_tokens == 12

    async def test_missing_audio_url_fails_without_download(self, tmp_path: Path):
        error = {"code": "InvalidParameter", "message": "[cosyvoice:]Engine error [411]", "request_id": "r"}
        with (
            _routes(synth=httpx2.Response(200, json=error)) as routes,
            pytest.raises(RuntimeError, match="InvalidParameter"),
        ):
            await DashScopeSpeechSynthesizerBackend(api_key="sk").synthesize(_request(tmp_path))
        assert routes.download.call_count == 0

    async def test_client_error_is_not_retried(self, tmp_path: Path):
        with (
            _routes(synth=httpx2.Response(400, json={"code": "InvalidParameter"})) as routes,
            pytest.raises(httpx2.HTTPStatusError),
        ):
            await DashScopeSpeechSynthesizerBackend(api_key="sk").synthesize(_request(tmp_path))
        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == 0


class TestCustomProviderEndpoint:
    """自定义供应商挂 ``dashscope-speech-synthesizer``：构造本后端，路径覆盖作用在 SpeechSynthesizer 请求上。"""

    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            ("qwen-audio-3.1-tts-next", None),
            ("relay/QWEN-AUDIO-3.2-TTS-NEXT-preview", None),
            ("qwen-audio-3.1-tts-flash", "dashscope-speech-synthesizer"),
            ("qwen-audio-3.0-tts-plus", "dashscope-speech-synthesizer"),
            ("qwen3-tts-flash", "dashscope-tts"),
        ],
    )
    def test_audio_endpoint_prefill(self, model: str, expected: str | None):
        assert infer_endpoint(model, "audio") == expected
        assert infer_endpoint(model, "openai", "audio") == expected
        assert infer_media_type(model, "openai") == "audio"

    def _build(self, overrides: dict[str, str] | None = None):
        from types import SimpleNamespace
        from typing import Any, cast

        from lib.custom_provider.endpoints import ENDPOINT_REGISTRY

        provider = SimpleNamespace(provider_id="cp", base_url="https://relay.test", api_key="k")
        spec = ENDPOINT_REGISTRY["dashscope-speech-synthesizer"]
        assert spec.media_type == "audio"
        assert [r.name for r in spec.requests] == ["generate"]
        return spec.build_backend(cast("Any", provider), "qwen-audio-3.1-tts-plus", overrides or {})

    async def test_wraps_this_backend_with_model_voices(self):
        backend = self._build()
        assert backend.capabilities == {AudioCapability.TEXT_TO_SPEECH, AudioCapability.SPEECH_SPEED}
        assert [v.id for v in await backend.list_voices()] == [
            v.id for v in voices_for_model("qwen-audio-3.1-tts-plus")
        ]

    async def test_path_override_applies_to_speech_synthesizer_request(self, tmp_path: Path):
        backend = self._build({"generate": "/proxy/tts"})
        with capture_http() as router:
            synth = router.post("https://relay.test/proxy/tts").mock(
                return_value=httpx2.Response(200, json=_official_response({"characters": 15}))
            )
            router.get(_AUDIO_URL).mock(return_value=httpx2.Response(200, content=b"ok"))
            await backend.synthesize(_request(tmp_path))
        assert synth.call_count == 1
