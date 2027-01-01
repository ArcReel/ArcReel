"""在 HTTP 边界核对 BreezeBlue 认证、合成和临时音色协议。"""

import base64

from lib.backends.audio_backends import (
    AudioSynthesisRequest,
    DesignedVoice,
)
from lib.backends.audio_backends.breezeblue import BreezeBlueAudioBackend
from tests.http_capture import capture_http

BASE = "https://api.breeze.blue/v1"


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
