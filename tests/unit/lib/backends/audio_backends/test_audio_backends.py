"""AudioBackend 家族测试：registry 注册/创建 + DashScopeAudioBackend（mock httpx2，同步端点）
+ OpenAIAudioBackend（mock SDK client，/v1/audio/speech）+ extract_audio_url。"""

from __future__ import annotations

import re
import struct
import wave
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple
from unittest.mock import patch

import httpx2
import pytest

from lib.backends.artifact_download_guard import (
    AUDIO_ARTIFACT_MAX_BYTES,
    ArtifactDestinationRejectedError,
    ArtifactTooLargeError,
)
from lib.backends.audio_backends import (
    AudioCapability,
    AudioSynthesisRequest,
    create_backend,
    get_registered_backends,
    register_backend,
)
from lib.backends.audio_backends.dashscope import DashScopeAudioBackend
from lib.backends.audio_backends.dashscope_speech_synthesizer import (
    SPEECH_SYNTHESIZER_PATH,
    DashScopeSpeechSynthesizerBackend,
)
from lib.backends.dashscope_shared import extract_audio_url
from lib.backends.providers import PROVIDER_DASHSCOPE
from tests.fakes import captured_openai_clients
from tests.http_capture import HttpMockRoute, capture_http, only_request, request_json
from tests.unit.lib.backends.write_cancel_gate import GatedWritePath, WriteGate, cancel_during_write


class TestRegistry:
    def test_dashscope_auto_registered(self):
        assert PROVIDER_DASHSCOPE in get_registered_backends()

    def test_create_dashscope(self):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        backend = create_backend(PROVIDER_DASHSCOPE, api_key="sk")
        assert isinstance(backend, DashScopeAudioBackend)

    def test_unknown_backend_raises(self):
        with pytest.raises(ValueError, match="Unknown audio backend"):
            create_backend("nope")

    def test_register_and_create_custom(self):
        from lib.backends.audio_backends import registry as audio_registry
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        marker = DashScopeAudioBackend(api_key="sk")
        try:
            register_backend("fake-audio-test", lambda **_: marker)
            assert create_backend("fake-audio-test") is marker
        finally:
            audio_registry._BACKEND_FACTORIES.pop("fake-audio-test", None)


class TestExtractAudioUrl:
    def test_valid(self):
        assert extract_audio_url({"output": {"audio": {"url": "https://x/y.wav"}}}) == "https://x/y.wav"

    def test_missing_raises(self):
        with pytest.raises(RuntimeError, match=re.escape("audio.url")):
            extract_audio_url({"output": {}})

    def test_failure_reason_surfaced(self):
        with pytest.raises(RuntimeError, match="InvalidApiKey"):
            extract_audio_url({"code": "InvalidApiKey", "message": "bad key"})


_SYNTH_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
_AUDIO_URL = "https://x/out.wav"


class _DashScopeRoutes(NamedTuple):
    synthesize: HttpMockRoute
    download: HttpMockRoute


@contextmanager
def _dashscope_audio_routes(
    *,
    synth: httpx2.Response | None = None,
    download: httpx2.Response | list[httpx2.Response | Exception] | None = None,
    audio_url: str = _AUDIO_URL,
    synth_url: str = _SYNTH_URL,
) -> Generator[_DashScopeRoutes]:
    """DashScope TTS 的两条出站流：合成 POST 与音频 GET。

    走 capture_http() 在 transport 层拦截，断言对象是真实序列化后的请求（URL 拼接、鉴权头、body 编码
    都在断言范围内），而不是客户端替身记录的调用参数。
    """
    with capture_http() as router:
        synth_route = router.post(synth_url)
        synth_route.mock(return_value=synth or httpx2.Response(200, json={"output": {"audio": {"url": audio_url}}}))
        download_route = router.get(audio_url)
        if isinstance(download, list):
            download_route.mock(side_effect=download)
        else:
            download_route.mock(return_value=download or httpx2.Response(200, content=b"fake-audio"))
        yield _DashScopeRoutes(synthesize=synth_route, download=download_route)


class TestDashScopeAudioBackend:
    def test_metadata(self):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        b = DashScopeAudioBackend(api_key="sk", model="qwen3-tts-flash")
        assert b.name == PROVIDER_DASHSCOPE
        assert b.model == "qwen3-tts-flash"
        assert b.capabilities == {AudioCapability.TEXT_TO_SPEECH}

    def test_default_model(self):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        b = DashScopeAudioBackend(api_key="sk")
        assert b.model == "qwen3-tts-flash"

    def test_list_voices_returns_nonempty_catalog_with_unique_ids(self):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        b = DashScopeAudioBackend(api_key="sk")
        voices = b.list_voices()
        assert voices
        ids = [v.id for v in voices]
        assert len(ids) == len(set(ids))
        assert all(v.label for v in voices)
        assert voices is not b.list_voices()
        assert {"Cherry", "Eldric Sage"} <= set(ids)

    @pytest.mark.parametrize(
        "model",
        ["qwen-tts", "qwen3-tts-instruct-flash", "qwen3-tts-flash-2025-09-18", "relay/qwen3-tts-flash"],
    )
    def test_list_voices_is_empty_for_unconfirmed_model(self, model: str):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        assert DashScopeAudioBackend(api_key="sk", model=model).list_voices() == []

    async def test_synthesize_request_and_download(self, tmp_path: Path):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        with _dashscope_audio_routes(download=httpx2.Response(200, content=b"audio-bytes")) as routes:
            b = DashScopeAudioBackend(api_key="sk", model="qwen3-tts-flash", base_url="https://dashscope.aliyuncs.com")
            out = tmp_path / "o.wav"
            result = await b.synthesize(
                AudioSynthesisRequest(text="你好世界", output_path=out, voice="Cherry", language_type="Chinese")
            )

        submitted = only_request(routes.synthesize)
        body = request_json(submitted)
        assert body["model"] == "qwen3-tts-flash"
        assert body["input"] == {"text": "你好世界", "voice": "Cherry", "language_type": "Chinese"}
        assert submitted.headers["Authorization"] == "Bearer sk"
        assert "X-DashScope-Async" not in submitted.headers
        assert submitted.url.path == "/api/v1/services/aigc/multimodal-generation/generation"
        assert str(only_request(routes.download).url) == _AUDIO_URL
        assert out.read_bytes() == b"audio-bytes"
        assert result.provider == PROVIDER_DASHSCOPE
        assert result.model == "qwen3-tts-flash"
        assert result.text == "你好世界"
        assert result.output_path == out

    @pytest.mark.parametrize(
        ("backend_cls", "synth_url"),
        [
            (DashScopeAudioBackend, _SYNTH_URL),
            (DashScopeSpeechSynthesizerBackend, f"https://dashscope.aliyuncs.com/api/v1{SPEECH_SYNTHESIZER_PATH}"),
        ],
        ids=["dashscope", "speech-synthesizer"],
    )
    async def test_synthesize_persists_wav_with_accurate_frame_count(
        self, tmp_path: Path, backend_cls: type[DashScopeAudioBackend], synth_url: str
    ):
        samples = b"\x01\x02\x03\x04" * 120
        buffer = BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            wav.writeframes(samples)
        streamed = bytearray(buffer.getvalue())
        struct.pack_into("<I", streamed, 4, 0x7FFFFFBF)
        struct.pack_into("<I", streamed, 40, 0x7FFFFF9B)

        out = tmp_path / "speech.wav"
        with _dashscope_audio_routes(
            synth_url=synth_url, download=httpx2.Response(200, content=bytes(streamed))
        ) as routes:
            await backend_cls(api_key="sk").synthesize(
                AudioSynthesisRequest(text="hi", output_path=out, voice="Cherry")
            )

        with wave.open(str(out), "rb") as wav:
            assert wav.getnframes() == 240
            assert wav.getnframes() / wav.getframerate() == 0.01
            assert wav.readframes(240) == samples
        assert out.read_bytes() == buffer.getvalue()
        assert routes.synthesize.call_count == routes.download.call_count == 1

    @pytest.mark.parametrize(
        ("backend_cls", "synth_url"),
        [
            (DashScopeAudioBackend, _SYNTH_URL),
            (DashScopeSpeechSynthesizerBackend, f"https://dashscope.aliyuncs.com/api/v1{SPEECH_SYNTHESIZER_PATH}"),
        ],
        ids=["dashscope", "speech-synthesizer"],
    )
    async def test_corrupt_wav_is_rejected_before_persisting_without_retry(
        self, tmp_path: Path, backend_cls: type[DashScopeAudioBackend], synth_url: str
    ):
        out = tmp_path / "speech.wav"
        invalid_wav = httpx2.Response(200, content=b"RIFF\x04\x00\x00\x00WAVE")
        with (
            _dashscope_audio_routes(synth_url=synth_url, download=invalid_wav) as routes,
            pytest.raises(ValueError, match="Invalid WAV"),
        ):
            await backend_cls(api_key="sk").synthesize(
                AudioSynthesisRequest(text="hi", output_path=out, voice="Cherry")
            )

        assert not out.exists()
        assert routes.synthesize.call_count == routes.download.call_count == 1

    async def test_speed_param_ignored(self, tmp_path: Path):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        with _dashscope_audio_routes() as routes:
            b = DashScopeAudioBackend(api_key="sk")
            await b.synthesize(
                AudioSynthesisRequest(text="hi", output_path=tmp_path / "s.wav", voice="Ethan", speed=1.5)
            )

        body = request_json(only_request(routes.synthesize))
        assert "speed" not in body["input"]
        assert "speech_rate" not in body["input"]

    async def test_http_error_raises(self, tmp_path: Path):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        with _dashscope_audio_routes(synth=httpx2.Response(400, text="bad request")) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                await b.synthesize(AudioSynthesisRequest(text="x", output_path=tmp_path / "e.wav", voice="Cherry"))

        assert type(excinfo.value) is httpx2.HTTPStatusError
        assert "bad request" not in str(excinfo.value)
        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == 0

    async def test_submit_4xx_with_transient_substring_no_retry(self, tmp_path: Path, poll_clock):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        host = "https://dashscope-503.example.com"
        with _dashscope_audio_routes(
            synth=httpx2.Response(400, text="bad request"),
            synth_url=f"{host}/api/v1/services/aigc/multimodal-generation/generation",
        ) as routes:
            b = DashScopeAudioBackend(api_key="sk", base_url=host)
            with pytest.raises(httpx2.HTTPStatusError) as ei:
                await b.synthesize(AudioSynthesisRequest(text="x", output_path=tmp_path / "e.wav", voice="Cherry"))

        assert "503" in str(ei.value)
        assert ei.value.response.status_code == 400
        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == 0

    async def test_download_failure_does_not_rebill_synthesis(self, tmp_path: Path, poll_clock):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        with _dashscope_audio_routes(
            download=[httpx2.ConnectError("transient"), httpx2.Response(200, content=b"ok")]
        ) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "d.wav"
            await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="Cherry"))

        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == 2
        assert out.read_bytes() == b"ok"

    async def test_empty_download_retried_then_rejected_no_file(self, tmp_path: Path, poll_clock):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend
        from lib.backends.backend_runtime import VIDEO_POLL_MAX_CONSECUTIVE_FAILURES

        with _dashscope_audio_routes(download=httpx2.Response(200, content=b"")) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "empty.wav"
            with pytest.raises(RuntimeError, match="空内容"):
                await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="Cherry"))

        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == VIDEO_POLL_MAX_CONSECUTIVE_FAILURES
        assert not out.exists()

    async def test_empty_download_transient_recovers(self, tmp_path: Path, poll_clock):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        with _dashscope_audio_routes(
            download=[httpx2.Response(200, content=b""), httpx2.Response(200, content=b"ok")]
        ) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "recover.wav"
            await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="Cherry"))

        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == 2
        assert out.read_bytes() == b"ok"

    async def test_download_http_error_raises(self, tmp_path: Path, poll_clock):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        signed_url = "https://x/out.wav?Expires=1&Signature=topsecret"
        with _dashscope_audio_routes(audio_url=signed_url, download=httpx2.Response(404)) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "err.wav"
            with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="Cherry"))

        assert "Signature" not in str(excinfo.value)
        assert "https://x/out.wav" in str(excinfo.value)
        assert excinfo.value.response.status_code == 404
        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == 1, "4xx 不可重试，下载 GET 不应被重试"
        assert not out.exists()

    async def test_download_write_settles_through_cancellation(self, tmp_path: Path):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        gate = WriteGate()
        out = GatedWritePath(tmp_path / "gated.wav").attach(gate)
        written = tmp_path / "gated.wav"

        with _dashscope_audio_routes(download=httpx2.Response(200, content=b"audio-bytes")):
            b = DashScopeAudioBackend(api_key="sk")
            steps = await cancel_during_write(
                lambda: b.synthesize(AudioSynthesisRequest(text="你好", output_path=out, voice="Cherry")), gate
            )

        assert steps == ["follow-up"]
        assert written.read_bytes() == b"audio-bytes"

    async def test_download_over_audio_limit_is_rejected_without_retry(self, tmp_path: Path, poll_clock):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        oversized = httpx2.Response(200, headers={"Content-Length": str(AUDIO_ARTIFACT_MAX_BYTES + 1)}, content=b"")
        with _dashscope_audio_routes(download=oversized) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "big.wav"
            with pytest.raises(ArtifactTooLargeError):
                await b.synthesize(AudioSynthesisRequest(text="你好", output_path=out, voice="Cherry"))

        assert routes.download.call_count == 1
        assert not out.exists()

    async def test_download_to_link_local_address_is_rejected(self, tmp_path: Path, poll_clock):
        from lib.backends.audio_backends.dashscope import DashScopeAudioBackend

        with _dashscope_audio_routes(audio_url="http://169.254.169.254/out.wav") as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "o.wav"
            with pytest.raises(ArtifactDestinationRejectedError):
                await b.synthesize(AudioSynthesisRequest(text="你好", output_path=out, voice="Cherry"))

        assert routes.download.call_count == 0
        assert not out.exists()


class _RecordingSpeechClient:
    """OpenAI 兼容 TTS 客户端替身：记录每次流式 speech.create 的请求参数，回固定字节。

    上线参数、落盘格式这些契约都是「发出去的请求长什么样」，断言落在 ``requests`` 里的
    请求内容上，而不是替身的调用对象。
    """

    def __init__(self, content: bytes = b"RIFFwavbytes", headers: dict[str, str] | None = None) -> None:
        self.requests: list[dict[str, Any]] = []
        self._content = content
        self._headers = headers
        streaming = SimpleNamespace(create=self._create)
        self.audio = SimpleNamespace(speech=SimpleNamespace(with_streaming_response=streaming))

    @asynccontextmanager
    async def _create(self, **kwargs: Any) -> AsyncGenerator[SimpleNamespace]:
        self.requests.append(kwargs)
        yield SimpleNamespace(http_response=httpx2.Response(200, headers=self._headers, content=self._content))


def _mock_speech_client(
    content: bytes = b"RIFFwavbytes", headers: dict[str, str] | None = None
) -> _RecordingSpeechClient:
    return _RecordingSpeechClient(content, headers)


class TestOpenAIAudioBackend:
    async def test_synthesize_request_and_bytes(self, tmp_path: Path):
        mock_client = _mock_speech_client()
        with captured_openai_clients(mock_client):
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", base_url="https://relay.example.com/v1", model="tts-1")
            out = tmp_path / "o.wav"
            result = await b.synthesize(AudioSynthesisRequest(text="你好世界", output_path=out, voice="alloy"))

        kwargs = mock_client.requests[-1]
        assert kwargs["model"] == "tts-1"
        assert kwargs["input"] == "你好世界"
        assert kwargs["voice"] == "alloy"
        assert kwargs["response_format"] == "wav"
        assert out.read_bytes() == b"RIFFwavbytes"
        assert result.model == "tts-1"
        assert result.text == "你好世界"
        assert result.output_path == out

    async def test_write_settles_through_cancellation(self, tmp_path: Path):
        gate = WriteGate()
        out = GatedWritePath(tmp_path / "o.wav").attach(gate)
        written = tmp_path / "o.wav"
        with captured_openai_clients(_mock_speech_client()):
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            steps = await cancel_during_write(
                lambda: b.synthesize(AudioSynthesisRequest(text="你好", output_path=out, voice="alloy")), gate
            )

        assert steps == ["follow-up"]
        assert written.read_bytes() == b"RIFFwavbytes"

    def test_metadata(self):
        with captured_openai_clients():
            from lib.backends.audio_backends.openai import OpenAIAudioBackend
            from lib.backends.providers import PROVIDER_OPENAI

            b = OpenAIAudioBackend(api_key="sk", model="gpt-4o-mini-tts")
            assert b.name == PROVIDER_OPENAI
            assert b.model == "gpt-4o-mini-tts"
            assert b.capabilities == {AudioCapability.TEXT_TO_SPEECH, AudioCapability.SPEECH_SPEED}

    def test_provider_name_override(self):
        with captured_openai_clients():
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="tts-1", provider_name="custom-7")
            assert b.name == "custom-7"

    def test_list_voices_returns_official_catalog(self):
        with captured_openai_clients():
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="gpt-4o-mini-tts")
            voices = b.list_voices()
            ids = {v.id for v in voices}
            assert {"alloy", "marin", "cedar"} <= ids
            assert len(ids) == len(voices)

    def test_list_voices_excludes_unsupported_ids_for_legacy_models(self):
        with captured_openai_clients():
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            for legacy_model in ("tts-1", "tts-1-hd"):
                b = OpenAIAudioBackend(api_key="sk", model=legacy_model)
                ids = {v.id for v in b.list_voices()}
                assert ids.isdisjoint({"ballad", "verse", "marin", "cedar"})
                assert "alloy" in ids

    def test_list_voices_for_snapshot_behind_alias_matches_alias(self):
        """官方型号页的别名 gpt-4o-mini-tts 指向这个快照，两者是同一个模型。"""
        with captured_openai_clients():
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            def voices(model: str) -> list[str]:
                b = OpenAIAudioBackend(
                    api_key="sk", base_url="https://api.openai.com/v1", model=model, provider_name="custom-7"
                )
                return [v.id for v in b.list_voices()]

            assert voices("gpt-4o-mini-tts-2025-12-15") == voices("gpt-4o-mini-tts")
            assert "marin" in voices("gpt-4o-mini-tts-2025-12-15")

    @pytest.mark.parametrize("model", ["fish-audio-v1", "gpt-4o-mini-tts-2025-03-20", "kokoro"])
    def test_list_voices_is_empty_for_unknown_model_even_on_official_host(self, model: str):
        with captured_openai_clients():
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(
                api_key="sk", base_url="https://api.openai.com/v1", model=model, provider_name="custom-7"
            )
            assert b.list_voices() == []

    @pytest.mark.parametrize("model", ["gpt-4o-mini-tts", "tts-1", "tts-1-hd"])
    def test_list_voices_is_empty_for_same_named_model_on_third_party_host(self, model: str):
        """兼容 /v1/audio/speech 的第三方服务常沿用 OpenAI 的型号名，音色却是自己的，同名不算确认。"""
        with captured_openai_clients():
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(
                api_key="sk", base_url="https://tts.relay.test/v1", model=model, provider_name="custom-7"
            )
            assert b.list_voices() == []

    def test_custom_provider_on_official_host_gets_the_model_voices(self):
        """自定义供应商直连 api.openai.com 时就是官方模型，按型号给官方音色（legacy 型号同样收窄）。"""
        with captured_openai_clients():
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            def ids(model: str) -> set[str]:
                b = OpenAIAudioBackend(
                    api_key="sk", base_url="https://api.openai.com/v1", model=model, provider_name="custom-7"
                )
                return {v.id for v in b.list_voices()}

            assert {"ballad", "verse", "marin", "cedar"} <= ids("gpt-4o-mini-tts")
            assert ids("tts-1") == {"alloy", "ash", "coral", "echo", "fable", "onyx", "nova", "sage", "shimmer"}

    async def test_speed_passthrough_and_omitted_when_none(self, tmp_path: Path):
        mock_client = _mock_speech_client()
        with captured_openai_clients(mock_client):
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            await b.synthesize(AudioSynthesisRequest(text="hi", output_path=tmp_path / "a.wav", voice="alloy"))
            assert "speed" not in mock_client.requests[-1]

            await b.synthesize(
                AudioSynthesisRequest(text="hi", output_path=tmp_path / "b.wav", voice="alloy", speed=1.5)
            )
            assert mock_client.requests[-1]["speed"] == 1.5

    async def test_language_type_not_sent(self, tmp_path: Path):
        mock_client = _mock_speech_client()
        with captured_openai_clients(mock_client):
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            await b.synthesize(
                AudioSynthesisRequest(text="hi", output_path=tmp_path / "c.wav", voice="alloy", language_type="Chinese")
            )
        kwargs = mock_client.requests[-1]
        assert "language_type" not in kwargs
        assert "language" not in kwargs

    async def test_unknown_suffix_falls_back_to_wav(self, tmp_path: Path):
        mock_client = _mock_speech_client()
        with captured_openai_clients(mock_client):
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            await b.synthesize(AudioSynthesisRequest(text="hi", output_path=tmp_path / "x.bin", voice="alloy"))
        assert mock_client.requests[-1]["response_format"] == "wav"

    async def test_empty_body_rejected_no_file_no_rebill(self, tmp_path: Path):
        mock_client = _mock_speech_client(content=b"")
        with captured_openai_clients(mock_client):
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            out = tmp_path / "empty.wav"
            with pytest.raises(RuntimeError, match="空响应体"):
                await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="alloy"))

        assert len(mock_client.requests) == 1
        assert not out.exists()

    async def test_write_failure_does_not_rebill_synthesis(self, tmp_path: Path, poll_clock):
        mock_client = _mock_speech_client()
        with captured_openai_clients(mock_client):
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            out_dir = tmp_path / "missing-dir"
            req = AudioSynthesisRequest(text="hi", output_path=out_dir / "o.wav", voice="alloy")
            with (
                patch.object(type(req.output_path), "write_bytes", side_effect=OSError("Connection timed out")),
                pytest.raises(OSError, match="Connection timed out"),
            ):
                await b.synthesize(req)

        assert len(mock_client.requests) == 1, "写盘失败不得重跑计费的合成调用"

    async def test_body_over_audio_limit_is_rejected_without_rebill(self, tmp_path: Path):
        mock_client = _mock_speech_client(headers={"Content-Length": str(AUDIO_ARTIFACT_MAX_BYTES + 1)})
        with captured_openai_clients(mock_client):
            from lib.backends.audio_backends.openai import OpenAIAudioBackend

            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            out = tmp_path / "big.wav"
            with pytest.raises(ArtifactTooLargeError):
                await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="alloy"))

        assert len(mock_client.requests) == 1
        assert not out.exists()
