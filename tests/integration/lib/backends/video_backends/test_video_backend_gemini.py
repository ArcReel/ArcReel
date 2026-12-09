"""GeminiVideoBackend 与随包 ffmpeg：自管落盘的成片经真实重封装变成 faststart。"""

from pathlib import Path

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.gemini_shared import GEMINI_DEFAULT_VIDEO_MODEL
from lib.backends.video_backends.gemini import GeminiVideoBackend
from lib.infra.mp4_faststart import Mp4Layout, read_mp4_layout
from tests.factories import make_test_video_with_audio_tail
from tests.http_capture import PathPrefixRewrite, capture_http

_RELAY = "https://relay.example.com"
_SUBMIT_URL = f"{_RELAY}/v1beta/models/{GEMINI_DEFAULT_VIDEO_MODEL}:predictLongRunning"
_DOWNLOAD_URI = f"{_RELAY}/v1beta/files/vid1:download?alt=media"


async def test_generated_video_lands_as_faststart(tmp_path: Path):
    """Gemini 不经 download_video，成片改名到位后自己补 faststart：落盘的 mp4 moov 在前。"""
    source = tmp_path / "provider.mp4"
    make_test_video_with_audio_tail(source)
    assert read_mp4_layout(source) == Mp4Layout(major_brand=b"isom", moov_first=False)
    payload = source.read_bytes()

    backend = GeminiVideoBackend(
        backend_type="aistudio",
        api_key="test-key",
        base_url=_RELAY,
        transport_layer=PathPrefixRewrite("/", "/"),
    )
    output = tmp_path / "out.mp4"
    with capture_http() as router:
        router.post(_SUBMIT_URL).respond(
            200,
            json={
                "name": f"models/{GEMINI_DEFAULT_VIDEO_MODEL}/operations/op-1",
                "done": True,
                "response": {"generateVideoResponse": {"generatedSamples": [{"video": {"uri": _DOWNLOAD_URI}}]}},
            },
        )
        router.get(_DOWNLOAD_URI).respond(200, content=payload)
        await backend.generate(VideoGenerationRequest(prompt="a cat", output_path=output, duration_seconds=8))

    assert read_mp4_layout(output) == Mp4Layout(major_brand=b"isom", moov_first=True)
