"""Unit tests for ObjectStorageClient.stream_object chunking and close guarantees."""

import asyncio
import contextlib
import io
from typing import Any

import pytest

from lib.object_storage.client import ObjectStorageClient, ObjectStorageConfig, ObjectStorageError
from tests.fakes import s3_client_error, use_object_storage_sdk


def _config() -> ObjectStorageConfig:
    return ObjectStorageConfig(
        kind="s3",
        region="us-east-1",
        endpoint="https://s3.example.test",
        bucket="bucket",
        access_key_id="ak",
        secret_access_key="sk",
    )


class _TrackingStreamingBody:
    """Simulates botocore StreamingBody with iter_chunks and fails if read() is called unbounded."""

    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)
        self.closed = False
        self.chunk_sizes_requested: list[int] = []

    def read(self, amt: int | None = None) -> bytes:
        if amt is None:
            raise AssertionError("unbounded body.read() must not be called when streaming")
        return self._buf.read(amt)

    def iter_chunks(self, chunk_size: int = 1024):
        self.chunk_sizes_requested.append(chunk_size)
        while chunk := self._buf.read(chunk_size):
            yield chunk

    def close(self) -> None:
        self.closed = True


async def test_stream_object_yields_fixed_chunks_and_closes_on_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"abcdefghij" * 25  # 250 bytes
    body = _TrackingStreamingBody(payload)

    class _FakeS3:
        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            assert Bucket == "bucket"
            assert Key == "k"
            return {"Body": body, "ContentLength": len(payload), "ETag": '"e1"'}

    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3())
    client = ObjectStorageClient(_config())

    size, stream = await client.stream_object("k", chunk_size=64)
    assert size == len(payload)

    chunks = [chunk async for chunk in stream]
    assert b"".join(chunks) == payload
    assert all(len(c) <= 64 for c in chunks)
    assert len(chunks) == 4
    assert body.chunk_sizes_requested == [64]
    assert body.closed is True


async def test_stream_object_closes_body_on_mid_stream_disconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"x" * 1024
    body = _TrackingStreamingBody(payload)

    class _FakeS3:
        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            return {"Body": body, "ContentLength": len(payload)}

    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3())
    client = ObjectStorageClient(_config())

    # 1) Explicit aclosing (e.g. consumer abort) closes underlying S3 body immediately.
    _size, stream = await client.stream_object("k", chunk_size=64)
    received = 0
    async with contextlib.aclosing(stream):
        async for chunk in stream:
            received += len(chunk)
            break

    assert received == 64
    assert body.closed is True

    # 2) Task cancellation mid-stream via stream_chunks (exact Starlette disconnect path) closes body too.
    from server.routers.projects.file_view import stream_chunks

    body2 = _TrackingStreamingBody(payload)
    use_object_storage_sdk(
        monkeypatch,
        lambda _cfg: type("_S3", (), {"get_object": lambda _s, **_: {"Body": body2, "ContentLength": len(payload)}})(),
    )
    client2 = ObjectStorageClient(_config())
    size2, stream2 = await client2.stream_object("k", chunk_size=64)
    response = stream_chunks(stream2, size2, "clip.mp4", "video/mp4", download=True)
    got_first_body = asyncio.Event()

    async def _send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body":
            got_first_body.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(response.stream_response(_send))
    await got_first_body.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert body2.closed is True


async def test_stream_object_closes_body_when_aclose_called_before_iteration(monkeypatch: pytest.MonkeyPatch) -> None:
    body = _TrackingStreamingBody(b"hello")

    class _FakeS3:
        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            return {"Body": body, "ContentLength": 5}

    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3())
    client = ObjectStorageClient(_config())

    _size, stream = await client.stream_object("k")
    await stream.aclose()
    assert body.closed is True


async def test_stream_object_supports_file_like_body_without_iter_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"0123456789" * 10
    raw_body = io.BytesIO(payload)

    class _FakeS3:
        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            return {"Body": raw_body}

    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3())
    client = ObjectStorageClient(_config())

    size, stream = await client.stream_object("k", chunk_size=32)
    assert size is None
    chunks = [chunk async for chunk in stream]
    assert b"".join(chunks) == payload
    assert raw_body.closed is True


async def test_stream_object_classifies_s3_errors_before_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeS3:
        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            raise s3_client_error(404, "NoSuchKey")

    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3())
    client = ObjectStorageClient(_config())

    with pytest.raises(ObjectStorageError) as exc_info:
        await client.stream_object("missing")
    assert exc_info.value.kind == "not_found"
