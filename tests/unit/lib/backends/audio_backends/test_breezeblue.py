"""在 HTTP 边界核对 BreezeBlue 认证、合成和临时音色协议。"""

import base64
from types import SimpleNamespace

from lib.backends.audio_backends import (
    AudioReferenceClip,
    AudioSynthesisRequest,
    DesignedVoice,
    PresetVoice,
    ReferenceVoice,
    create_backend,
)
from lib.backends.audio_backends.breezeblue import BreezeBlueAudioBackend
from lib.backends.connectivity import BUILTIN_CONNECTIVITY_PROBES
from lib.backends.endpoint_prefill import infer_builtin_endpoint, infer_endpoint
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY
from tests.http_capture import capture_http, only_request, request_json

BASE = "https://api.breeze.blue/v1"


def test_endpoint_resolution_and_connection():
    assert infer_endpoint("breeze-tts-2", "audio") == "breezeblue-tts"
    assert infer_builtin_endpoint("breezeblue", "audio", "next") == "breezeblue-tts"
    with capture_http() as http:
        route = http.get("https://proxy.test/v1/models").respond(200, json=[])
        BUILTIN_CONNECTIVITY_PROBES["breezeblue"].probe({"api_key": "test", "base_url": "https://proxy.test/v1"}, 5)
    assert only_request(route).headers["xi-api-key"] == "test"


async def test_list_voices_refreshes_and_exposes_personal_labels():
    backend = create_backend("breezeblue", api_key="key")
    with capture_http() as http:
        route = http.get(f"{BASE}/voices").respond(
            200,
            json={
                "voices": [
                    {"voice_id": "V", "voice_type": "personal", "name": "Ada", "language_code": "en", "tone": ["warm"]}
                ]
            },
        )
        voices = await backend.list_voices()
        sent = only_request(route)
        assert dict(sent.url.params) == {"voice_type": "all", "page": "1", "page_size": "50"}
        assert sent.headers["xi-api-key"] == "key"
        assert "authorization" not in sent.headers
        assert voices[0].id == "V"
        assert voices[0].label == "Ada · personal · en · warm"
        route.respond(200, json={"voices": []})
        assert await backend.list_voices() == []


async def test_preset_preserves_metered_text_and_maps_direction(tmp_path):
    backend = BreezeBlueAudioBackend(api_key="key")
    text = "你好[叹气]世界"
    with capture_http() as http:
        route = http.post(f"{BASE}/text-to-speech/reader").respond(200, content=b"RIFFwave")
        result = await backend.synthesize(
            AudioSynthesisRequest(text, tmp_path / "sample.wav", PresetVoice("reader"), speed=1.25, direction="轻声")
        )
    sent = only_request(route)
    assert sent.headers["xi-api-key"] == "key"
    assert sent.url.params["output_format"] == "wav"
    assert request_json(sent) == {
        "text": text,
        "model_id": "breeze-tts-2",
        "language_code": "zh",
        "instructions": "轻声",
        "voice_settings": {"speed": 1.25},
    }
    assert result.text == text
    assert result.output_path.read_bytes() == b"RIFFwave"


async def test_design_via_custom_provider_and_path_override(tmp_path):
    provider = SimpleNamespace(provider_id="custom-7", api_key="key", base_url="https://relay.example.com/v1")
    backend = ENDPOINT_REGISTRY["breezeblue-tts"].build_backend(provider, "tts-proxy", {"design": "/preview"})
    with capture_http() as http:
        route = http.post("https://relay.example.com/v1/preview").respond(
            200,
            json={
                "previews": [{"audio_base_64": base64.b64encode(b"ID3preview").decode(), "media_type": "audio/mpeg"}]
            },
        )
        result = await backend.synthesize(
            AudioSynthesisRequest("Hello", tmp_path / "out.mp3", DesignedVoice("Warm"), language_type="English")
        )
        assert len(http.calls) == 1
    sent = only_request(route)
    assert sent.url.params["output_format"] == "mp3"
    assert request_json(sent) == {
        "text": "Hello",
        "model_id": "tts-proxy",
        "language_code": "en",
        "voice_description": "Warm",
        "preview_count": 1,
    }
    assert result.output_path.read_bytes() == b"ID3preview"
    assert result.provider == "custom-7"


async def test_clone_uploads_one_file_and_only_streams_the_preview(tmp_path):
    path = tmp_path / "ref.wav"
    path.write_bytes(b"RIFFreference")
    backend = BreezeBlueAudioBackend(api_key="key")
    with capture_http() as http:
        clone = http.post(f"{BASE}/voice-previews/clone").respond(
            200, json={"generated_voice_id": "V", "requires_verification": False}
        )
        stream = http.get(f"{BASE}/voice-previews/V/stream").respond(200, content=b"RIFFclone")
        result = await backend.synthesize(
            AudioSynthesisRequest("", tmp_path / "out.wav", ReferenceVoice((AudioReferenceClip(path),)))
        )
        assert len(http.calls) == 2
    sent = only_request(clone)
    assert b'name="files"; filename="ref.wav"' in sent.content
    assert b"RIFFreference" in sent.content
    assert b"reference_language_code" in sent.content
    assert only_request(stream).headers["xi-api-key"] == sent.headers["xi-api-key"] == "key"
    assert only_request(stream).url.params["output_format"] == "wav"
    assert result.output_path.read_bytes() == b"RIFFclone"


async def test_design_converts_wav_preview_when_mp3_was_requested(tmp_path):
    import io
    import wave

    sample = io.BytesIO()
    with wave.open(sample, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        writer.writeframes(bytes(6400))
    backend = BreezeBlueAudioBackend(api_key="key")
    with capture_http() as http:
        http.post(f"{BASE}/voice-previews/design").respond(
            200,
            json={
                "previews": [{"audio_base_64": base64.b64encode(sample.getvalue()).decode(), "media_type": "audio/wav"}]
            },
        )
        result = await backend.synthesize(
            AudioSynthesisRequest("Hello", tmp_path / "preview.mp3", DesignedVoice("Warm"))
        )
    assert result.output_path.read_bytes().startswith(b"ID3")
