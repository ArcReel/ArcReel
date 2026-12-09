"""OpenAIVideoBackend 与随包 ffmpeg：自管落盘的成片经真实重封装变成 faststart。"""

from pathlib import Path

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.video_backends.openai import OpenAIVideoBackend
from lib.infra.mp4_faststart import Mp4Layout, read_mp4_layout
from tests.factories import make_test_video_with_audio_tail
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http

_BASE = "https://relay.example.com/v1"


def _video_json(status: str) -> dict:
    return {
        "id": "vid_123",
        "object": "video",
        "model": "sora-2",
        "status": status,
        "progress": 100 if status == "completed" else 0,
        "seconds": "8",
        "size": "720x1280",
        "created_at": 1,
    }


async def test_generated_video_lands_as_faststart(tmp_path: Path):
    """OpenAI 不经 download_video，写完成片后自己补 faststart：落盘的 mp4 moov 在前。"""
    source = tmp_path / "provider.mp4"
    make_test_video_with_audio_tail(source)
    assert read_mp4_layout(source) == Mp4Layout(major_brand=b"isom", moov_first=False)
    payload = source.read_bytes()

    output = tmp_path / "out.mp4"
    with capture_http() as router, bounded_poll_clock():
        router.post(f"{_BASE}/videos").respond(200, json=_video_json("queued"))
        router.get(f"{_BASE}/videos/vid_123").respond(200, json=_video_json("completed"))
        router.get(f"{_BASE}/videos/vid_123/content").respond(200, content=payload)

        await OpenAIVideoBackend(api_key="test-key", model="sora-2", base_url=_BASE).generate(
            VideoGenerationRequest(prompt="A cat", output_path=output, duration_seconds=8)
        )

    assert read_mp4_layout(output) == Mp4Layout(major_brand=b"isom", moov_first=True)
