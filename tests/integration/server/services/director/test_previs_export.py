"""预演使用随包 FFmpeg，逐包核对时间轴，不依赖系统 ffprobe。"""

import asyncio
import io
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from lib.infra.api_errors import ApiError
from lib.infra.media_probe import probe_media, probe_video_frame_times
from server.services.director import previs_export as previs


def packet() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 90), "grey").save(buf, "PNG")
    return buf.tell().to_bytes(4, "big") + buf.getvalue()


async def chunks(count: int) -> AsyncIterator[bytes]:
    data = packet() * count
    for offset in range(0, len(data), 101):
        yield data[offset : offset + 101]


async def connected() -> bool:
    return False


async def assert_empty(directory: Path) -> None:
    assert not await asyncio.to_thread(lambda: list(directory.iterdir()))


@pytest.fixture(autouse=True)
def isolated_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))


async def test_exactly_120_frames(tmp_path: Path) -> None:
    result = await previs.encode(previs.Spec(width=160, height=90, duration_ms=5000), chunks(120), connected)
    await assert_empty(tmp_path)
    path = tmp_path / "preview.mp4"
    await asyncio.to_thread(path.write_bytes, result)
    info = await probe_media(path)
    assert "mp4" in info.container_formats
    assert len(info.streams) == 1
    assert info.streams[0].codec == "h264"
    assert info.duration_seconds == pytest.approx(5, abs=1 / 24)
    assert await probe_video_frame_times(path) == pytest.approx([i / 24 for i in range(120)])


@pytest.mark.parametrize("count", [0, 1, 3])
async def test_incomplete_or_extra_frames_never_succeed(count: int, tmp_path: Path) -> None:
    with pytest.raises(ApiError):
        await previs.encode(previs.Spec(width=160, height=90, duration_ms=80), chunks(count), connected)
    await assert_empty(tmp_path)


@pytest.mark.parametrize("data", [b"\xff" * 4, b"\x00\x00\x00\x03bad", packet()[:-1], packet() + b"\x01"])
async def test_invalid_packet(data: bytes, tmp_path: Path) -> None:
    async def stream():
        yield data

    with pytest.raises(ApiError):
        await previs.encode(previs.Spec(width=160, height=90, duration_ms=40), stream(), connected)
    await assert_empty(tmp_path)


async def test_reject_size_mismatch_and_disk_quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ApiError):
        await previs.encode(previs.Spec(width=320, height=180, duration_ms=40), chunks(1), connected)
    monkeypatch.setattr(previs, "MAX_SEQUENCE_BYTES", len(packet()) + 1)
    with pytest.raises(ApiError) as exc:
        await previs.encode(previs.Spec(width=160, height=90, duration_ms=80), chunks(2), connected)
    assert exc.value.status_code == 413
    await assert_empty(tmp_path)


@pytest.mark.parametrize("cancel", [True, False])
async def test_disconnect_or_cancel_during_encoding(
    cancel: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def stalled(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    async def disconnected() -> bool:
        return entered.is_set() and not cancel

    monkeypatch.setattr(previs, "run_with_deadline", stalled)
    spec = previs.Spec(width=160, height=90, duration_ms=40)
    task = asyncio.create_task(previs.encode(spec, chunks(1), disconnected))
    await asyncio.wait_for(entered.wait(), 5)
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else ApiError):
        await asyncio.wait_for(task, 5)
    assert stopped.is_set()
    await assert_empty(tmp_path)


async def test_cancel_partial_upload_releases_quota(tmp_path: Path) -> None:
    ready = asyncio.Event()

    async def stalled():
        yield packet()
        ready.set()
        await asyncio.Future()

    spec = previs.Spec(width=160, height=90, duration_ms=80)
    tasks = [asyncio.create_task(previs.encode(spec, stalled(), connected)) for _ in range(previs.MAX_CONCURRENT)]
    try:
        await asyncio.wait_for(ready.wait(), 5)
        with pytest.raises(ApiError) as exc:
            await previs.encode(spec, chunks(2), connected)
        assert exc.value.status_code == 429
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    await assert_empty(tmp_path)
    assert await previs.encode(spec, chunks(2), connected)


@pytest.mark.parametrize(
    ("width", "height", "duration"), [(1281, 720, 5000), (160, 0, 5000), (160, 90, 0), (160, 90, 30001)]
)
def test_spec_limits(width: int, height: int, duration: int) -> None:
    with pytest.raises(ValidationError):
        previs.Spec(width=width, height=height, duration_ms=duration)
