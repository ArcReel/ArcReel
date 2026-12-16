"""One request owns one disposable PNG sequence. Only a verified MP4 leaves it."""

import asyncio
import io
import threading
from collections.abc import AsyncIterable, Awaitable, Callable
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from lib.infra.api_errors import ApiError, ServiceUnavailableError, UnprocessableError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.ffmpeg import FfmpegUnavailableError, ffmpeg_executable, local_file_input
from lib.infra.media_probe import MediaProbeError, probe_media
from lib.infra.subprocess_deadline import run_with_deadline

FPS = 24
MAX_SECONDS = 30
MAX_FRAMES = MAX_SECONDS * FPS
MAX_EDGE = 1280
MAX_PNG_BYTES = 8 * 1024**2
MAX_SEQUENCE_BYTES = 128 * 1024**2
MAX_MP4_BYTES = 32 * 1024**2
MAX_CONCURRENT = 2
_slots = threading.BoundedSemaphore(MAX_CONCURRENT)
type Disconnected = Callable[[], Awaitable[bool]]


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(ge=1, le=MAX_EDGE)
    height: int = Field(ge=1, le=MAX_EDGE)
    duration_ms: int = Field(ge=1, le=MAX_SECONDS * 1000)

    @property
    def frames(self) -> int:
        return (self.duration_ms * FPS + 999) // 1000


def _too_large(limit: int) -> ApiError:
    return ApiError("upload_too_large", status_code=413, max_mb=limit // 1024**2)


def _write_frame(path: Path, spec: Spec, packet: bytes, available: int) -> int:
    # Do not pass uploaded bytes (including APNG chunks and metadata) to the demuxer.
    try:
        with Image.open(io.BytesIO(packet), formats=["PNG"]) as image:
            if image.size != (spec.width, spec.height) or getattr(image, "n_frames", 1) != 1:
                raise UnprocessableError("request_invalid")
            rgb = image.convert("RGB")
            rgb.info.clear()
            out = io.BytesIO()
            rgb.save(out, format="PNG", compress_level=1)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise UnprocessableError("request_invalid") from exc
    if out.tell() > available:
        raise _too_large(MAX_SEQUENCE_BYTES)
    return path.write_bytes(out.getvalue())


async def _receive(directory: Path, spec: Spec, stream: AsyncIterable[bytes]) -> None:
    # uint32 big-endian length + one PNG, repeated without multipart spooling.
    received = written = count = 0
    pending = bytearray()
    async for chunk in stream:
        received += len(chunk)
        if received > MAX_SEQUENCE_BYTES:
            raise _too_large(MAX_SEQUENCE_BYTES)
        pending.extend(chunk)
        offset = 0
        while len(pending) - offset >= 4:
            size = int.from_bytes(pending[offset : offset + 4], "big")
            if not size or count >= spec.frames or count >= MAX_FRAMES:
                raise UnprocessableError("request_invalid")
            if size > MAX_PNG_BYTES:
                raise _too_large(MAX_PNG_BYTES)
            end = offset + 4 + size
            if end > len(pending):
                break
            written += await run_sync_transaction(
                _write_frame,
                directory / f"{count:04}.png",
                spec,
                bytes(pending[offset + 4 : end]),
                MAX_SEQUENCE_BYTES - written,
            )
            offset = end
            count += 1
        del pending[:offset]
    if pending or count != spec.frames:
        raise UnprocessableError("request_invalid")


async def _transcode(directory: Path, spec: Spec) -> bytes:
    output = directory / "previs.mp4"
    args = [
        await asyncio.to_thread(ffmpeg_executable),
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-threads",
        "1",
        "-f",
        "image2",
        "-framerate",
        str(FPS),
        "-start_number",
        "0",
        *local_file_input(directory / "%04d.png"),
        "-an",
        "-vf",
        "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "veryfast",
        "-frames:v",
        str(spec.frames),
        "-fs",
        str(MAX_MP4_BYTES),
        str(output),
    ]
    result = await run_with_deadline(args, deadline_seconds=90, cleanup_paths=[output])
    if result.returncode:
        raise ServiceUnavailableError("internal_server_error")
    if (await asyncio.to_thread(output.stat)).st_size > MAX_MP4_BYTES:
        raise _too_large(MAX_MP4_BYTES)
    # -fs may finish with exit status zero on a truncated sequence.
    info = await probe_media(output)
    video = info.first_stream("video")
    if (
        not video
        or video.packet_count != spec.frames
        or video.duration_seconds is None
        or abs(video.duration_seconds - spec.duration_ms / 1000) > 1 / FPS
    ):
        raise ServiceUnavailableError("internal_server_error")
    return await run_sync_transaction(output.read_bytes)


async def _watch_encode(directory: Path, spec: Spec, disconnected: Disconnected) -> bytes:
    # Request.is_disconnected consumes ASGI receive messages. Only poll after EOF.
    job = asyncio.create_task(_transcode(directory, spec))
    try:
        while not job.done():
            await asyncio.wait([job], timeout=0.1)
            if await disconnected():
                raise ApiError("request_invalid", status_code=499)
        return job.result()
    finally:
        if not job.done():
            job.cancel()
        await asyncio.gather(job, return_exceptions=True)


async def encode(spec: Spec, stream: AsyncIterable[bytes], disconnected: Disconnected) -> bytes:
    if not _slots.acquire(blocking=False):
        raise ApiError("official_service_error_rate_limited", status_code=429)
    stack = ExitStack()
    try:
        async with asyncio.timeout(180):
            temp = await run_sync_transaction(lambda: stack.enter_context(TemporaryDirectory(prefix="previs-")))
            directory = Path(temp)
            await _receive(directory, spec, stream)
            return await _watch_encode(directory, spec, disconnected)
    except (FfmpegUnavailableError, MediaProbeError, OSError, TimeoutError) as exc:
        raise ServiceUnavailableError("internal_server_error") from exc
    finally:
        try:
            await run_sync_transaction(stack.close)
        finally:
            _slots.release()
