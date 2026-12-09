"""AudioBackend 家族测试：registry 注册/创建 + DashScopeAudioBackend + OpenAIAudioBackend（均走 capture_http()）+ extract_audio_url。"""

import re
import struct
import wave
from collections.abc import Generator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import NamedTuple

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
)
from lib.backends.audio_backends.dashscope import DashScopeAudioBackend
from lib.backends.audio_backends.dashscope_speech_synthesizer import (
    SPEECH_SYNTHESIZER_PATH,
    DashScopeSpeechSynthesizerBackend,
)
from lib.backends.audio_backends.openai import OpenAIAudioBackend
from lib.backends.backend_runtime import VIDEO_POLL_MAX_CONSECUTIVE_FAILURES
from lib.backends.dashscope_shared import extract_audio_url
from lib.backends.providers import PROVIDER_DASHSCOPE, PROVIDER_OPENAI
from tests.http_capture import HttpMockRoute, capture_http, only_request, request_json
from tests.unit.lib.backends.write_cancel_gate import GatedWritePath, WriteGate, cancel_during_write

_OPENAI_SPEECH_URL = "https://api.openai.com/v1/audio/speech"


class TestRegistry:
    def test_dashscope_auto_registered_and_unknown_raises(self):
        assert PROVIDER_DASHSCOPE in get_registered_backends()
        backend = create_backend(PROVIDER_DASHSCOPE, api_key="sk")
        assert isinstance(backend, DashScopeAudioBackend)
        with pytest.raises(ValueError, match="Unknown audio backend"):
            create_backend("nope")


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
    def test_metadata_and_voices(self):
        b = DashScopeAudioBackend(api_key="sk")
        assert b.name == PROVIDER_DASHSCOPE
        assert b.model == "qwen3-tts-flash"
        assert b.capabilities == {AudioCapability.TEXT_TO_SPEECH}
        voices = b.list_voices()
        ids = [v.id for v in voices]
        assert voices
        assert len(ids) == len(set(ids))
        assert all(v.label for v in voices)
        assert voices is not b.list_voices()
        assert {"Cherry", "Eldric Sage"} <= set(ids)

    @pytest.mark.parametrize(
        "model",
        ["qwen-tts", "qwen3-tts-instruct-flash", "qwen3-tts-flash-2025-09-18", "relay/qwen3-tts-flash"],
    )
    def test_list_voices_is_empty_for_unconfirmed_model(self, model: str):
        assert DashScopeAudioBackend(api_key="sk", model=model).list_voices() == []

    async def test_synthesize_request_and_download(self, tmp_path: Path):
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
        download_req = only_request(routes.download)
        assert str(download_req.url) == _AUDIO_URL
        assert "authorization" not in {k.lower() for k in download_req.headers}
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
        with _dashscope_audio_routes() as routes:
            b = DashScopeAudioBackend(api_key="sk")
            await b.synthesize(
                AudioSynthesisRequest(text="hi", output_path=tmp_path / "s.wav", voice="Ethan", speed=1.5)
            )

        body = request_json(only_request(routes.synthesize))
        assert "speed" not in body["input"]
        assert "speech_rate" not in body["input"]

    async def test_http_error_raises(self, tmp_path: Path):
        with _dashscope_audio_routes(synth=httpx2.Response(400, text="bad request")) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                await b.synthesize(AudioSynthesisRequest(text="x", output_path=tmp_path / "e.wav", voice="Cherry"))

        assert type(excinfo.value) is httpx2.HTTPStatusError
        assert "bad request" not in str(excinfo.value)
        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == 0

    async def test_submit_4xx_with_transient_substring_no_retry(self, tmp_path: Path, poll_clock):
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
        with _dashscope_audio_routes(download=httpx2.Response(200, content=b"")) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "empty.wav"
            with pytest.raises(RuntimeError, match="空内容"):
                await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="Cherry"))

        assert routes.synthesize.call_count == 1
        assert routes.download.call_count == VIDEO_POLL_MAX_CONSECUTIVE_FAILURES
        assert not out.exists()

    async def test_empty_download_transient_recovers(self, tmp_path: Path, poll_clock):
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
        assert routes.download.call_count == 1
        assert not out.exists()

    async def test_download_write_settles_through_cancellation(self, tmp_path: Path):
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
        oversized = httpx2.Response(200, headers={"Content-Length": str(AUDIO_ARTIFACT_MAX_BYTES + 1)}, content=b"")
        with _dashscope_audio_routes(download=oversized) as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "big.wav"
            with pytest.raises(ArtifactTooLargeError):
                await b.synthesize(AudioSynthesisRequest(text="你好", output_path=out, voice="Cherry"))

        assert routes.download.call_count == 1
        assert not out.exists()

    async def test_download_to_link_local_address_is_rejected(self, tmp_path: Path, poll_clock):
        with _dashscope_audio_routes(audio_url="http://169.254.169.254/out.wav") as routes:
            b = DashScopeAudioBackend(api_key="sk")
            out = tmp_path / "o.wav"
            with pytest.raises(ArtifactDestinationRejectedError):
                await b.synthesize(AudioSynthesisRequest(text="你好", output_path=out, voice="Cherry"))

        assert routes.download.call_count == 0
        assert not out.exists()


class TestOpenAIAudioBackend:
    async def test_synthesize_request_and_bytes(self, tmp_path: Path):
        relay_url = "https://relay.example.com/v1/audio/speech"
        with capture_http() as router:
            route = router.post(relay_url).mock(return_value=httpx2.Response(200, content=b"RIFFwavbytes"))
            b = OpenAIAudioBackend(api_key="sk", base_url="https://relay.example.com/v1", model="tts-1")
            out = tmp_path / "o.wav"
            result = await b.synthesize(AudioSynthesisRequest(text="你好世界", output_path=out, voice="alloy"))

        submitted = only_request(route)
        assert submitted.headers["Authorization"] == "Bearer sk"
        body = request_json(submitted)
        assert body == {"model": "tts-1", "input": "你好世界", "voice": "alloy", "response_format": "wav"}
        assert out.read_bytes() == b"RIFFwavbytes"
        assert result.model == "tts-1"
        assert result.text == "你好世界"
        assert result.output_path == out

    async def test_write_settles_through_cancellation(self, tmp_path: Path):
        gate = WriteGate()
        out = GatedWritePath(tmp_path / "o.wav").attach(gate)
        written = tmp_path / "o.wav"
        with capture_http() as router:
            router.post(_OPENAI_SPEECH_URL).mock(return_value=httpx2.Response(200, content=b"RIFFwavbytes"))
            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            steps = await cancel_during_write(
                lambda: b.synthesize(AudioSynthesisRequest(text="你好", output_path=out, voice="alloy")), gate
            )

        assert steps == ["follow-up"]
        assert written.read_bytes() == b"RIFFwavbytes"

    def test_metadata_and_official_voice_catalogs(self):
        b = OpenAIAudioBackend(api_key="sk", model="gpt-4o-mini-tts")
        assert b.name == PROVIDER_OPENAI
        assert b.model == "gpt-4o-mini-tts"
        assert b.capabilities == {AudioCapability.TEXT_TO_SPEECH, AudioCapability.SPEECH_SPEED}
        assert OpenAIAudioBackend(api_key="sk", model="tts-1", provider_name="custom-7").name == "custom-7"

        voices = b.list_voices()
        ids = {v.id for v in voices}
        assert {"alloy", "marin", "cedar"} <= ids
        assert len(ids) == len(voices)

        for legacy_model in ("tts-1", "tts-1-hd"):
            legacy_ids = {v.id for v in OpenAIAudioBackend(api_key="sk", model=legacy_model).list_voices()}
            assert legacy_ids.isdisjoint({"ballad", "verse", "marin", "cedar"})
            assert "alloy" in legacy_ids

    def test_custom_provider_on_official_host_gets_official_voices_and_alias_snapshot(self):
        def voice_ids(model: str) -> list[str]:
            b = OpenAIAudioBackend(
                api_key="sk", base_url="https://api.openai.com/v1", model=model, provider_name="custom-7"
            )
            return [v.id for v in b.list_voices()]

        assert voice_ids("gpt-4o-mini-tts-2025-12-15") == voice_ids("gpt-4o-mini-tts")
        assert {"ballad", "verse", "marin", "cedar"} <= set(voice_ids("gpt-4o-mini-tts"))
        assert set(voice_ids("tts-1")) == {
            "alloy",
            "ash",
            "coral",
            "echo",
            "fable",
            "onyx",
            "nova",
            "sage",
            "shimmer",
        }

    @pytest.mark.parametrize(
        ("base_url", "model"),
        [
            ("https://api.openai.com/v1", "fish-audio-v1"),
            ("https://api.openai.com/v1", "gpt-4o-mini-tts-2025-03-20"),
            ("https://api.openai.com/v1", "kokoro"),
            ("https://tts.relay.test/v1", "gpt-4o-mini-tts"),
            ("https://tts.relay.test/v1", "tts-1"),
            ("https://tts.relay.test/v1", "tts-1-hd"),
        ],
    )
    def test_list_voices_is_empty_for_unconfirmed_model_or_third_party_host(self, base_url: str, model: str):
        b = OpenAIAudioBackend(api_key="sk", base_url=base_url, model=model, provider_name="custom-7")
        assert b.list_voices() == []

    async def test_speed_language_and_unknown_suffix_wire_encoding(self, tmp_path: Path):
        with capture_http() as router:
            route = router.post(_OPENAI_SPEECH_URL).mock(return_value=httpx2.Response(200, content=b"RIFFwavbytes"))
            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            await b.synthesize(
                AudioSynthesisRequest(text="hi", output_path=tmp_path / "x.bin", voice="alloy", language_type="Chinese")
            )
            await b.synthesize(
                AudioSynthesisRequest(text="hi", output_path=tmp_path / "b.wav", voice="alloy", speed=1.5)
            )

        first, second = [request_json(c.request) for c in route.calls]
        assert "speed" not in first
        assert "language_type" not in first
        assert "language" not in first
        assert first["response_format"] == "wav"
        assert second["speed"] == 1.5

    async def test_empty_body_rejected_no_file_no_rebill(self, tmp_path: Path):
        with capture_http() as router:
            route = router.post(_OPENAI_SPEECH_URL).mock(return_value=httpx2.Response(200, content=b""))
            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            out = tmp_path / "empty.wav"
            with pytest.raises(RuntimeError, match="空响应体"):
                await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="alloy"))

        assert route.call_count == 1
        assert not out.exists()

    async def test_write_failure_does_not_rebill_synthesis(
        self, tmp_path: Path, poll_clock, monkeypatch: pytest.MonkeyPatch
    ):
        with capture_http() as router:
            route = router.post(_OPENAI_SPEECH_URL).mock(return_value=httpx2.Response(200, content=b"RIFFwavbytes"))
            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            req = AudioSynthesisRequest(text="hi", output_path=tmp_path / "missing-dir" / "o.wav", voice="alloy")

            def _boom(_self, _data):
                raise OSError("Connection timed out")

            monkeypatch.setattr(type(req.output_path), "write_bytes", _boom)
            with pytest.raises(OSError, match="Connection timed out"):
                await b.synthesize(req)

        assert route.call_count == 1

    async def test_body_over_audio_limit_is_rejected_without_rebill(self, tmp_path: Path):
        with capture_http() as router:
            route = router.post(_OPENAI_SPEECH_URL).mock(
                return_value=httpx2.Response(
                    200,
                    headers={"Content-Length": str(AUDIO_ARTIFACT_MAX_BYTES + 1)},
                    content=b"RIFFwavbytes",
                )
            )
            b = OpenAIAudioBackend(api_key="sk", model="tts-1")
            out = tmp_path / "big.wav"
            with pytest.raises(ArtifactTooLargeError):
                await b.synthesize(AudioSynthesisRequest(text="hi", output_path=out, voice="alloy"))

        assert route.call_count == 1
        assert not out.exists()
