"""Bounded upload read contract for global asset and project file uploads."""

import dataclasses
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

from lib.project.project_manager import ProjectManager
from server.routers.assets import assets as assets_router
from server.routers.projects import files as files_router


class _TrackingUploadFile(UploadFile):
    def __init__(self, filename: str, payload: bytes) -> None:
        self.bytes_read = 0
        super().__init__(file=BytesIO(payload), filename=filename)

    async def read(self, size: int = -1) -> bytes:
        chunk = await super().read(size)
        self.bytes_read += len(chunk)
        return chunk


def _translator(key: str, **kwargs: object) -> str:
    if kwargs:
        parts = ",".join(f"{k}={v}" for k, v in sorted(kwargs.items()))
        return f"{key}:{parts}"
    return key


@pytest.mark.parametrize("delta", [-1, 0])
@pytest.mark.asyncio
async def test_assets_read_upload_accepts_up_to_limit_intact(monkeypatch: pytest.MonkeyPatch, delta: int) -> None:
    limit = 1024
    monkeypatch.setattr(assets_router, "MAX_UPLOAD_BYTES", limit)
    payload = bytes(i % 251 for i in range(limit + delta))
    upload = _TrackingUploadFile("sheet.png", payload)

    data, ext = await assets_router._read_upload(upload, _translator)

    assert data == payload
    assert ext == ".png"
    assert upload.bytes_read == len(payload)


@pytest.mark.parametrize("size_fn", [lambda lim: lim + 1, lambda lim: lim * 2])
@pytest.mark.asyncio
async def test_assets_read_upload_rejects_oversized_without_buffering_past_limit_plus_one(
    monkeypatch: pytest.MonkeyPatch,
    size_fn,
) -> None:
    limit = 1024
    monkeypatch.setattr(assets_router, "MAX_UPLOAD_BYTES", limit)
    upload = _TrackingUploadFile("oversized.png", b"x" * size_fn(limit))

    with pytest.raises(HTTPException) as exc_info:
        await assets_router._read_upload(upload, _translator)

    assert exc_info.value.status_code == 413
    assert exc_info.value.detail == "asset_upload_too_large"
    assert upload.bytes_read == limit + 1


@pytest.mark.asyncio
async def test_assets_read_upload_rejects_unsupported_ext_before_reading() -> None:
    upload = _TrackingUploadFile("bad.exe", b"x" * 1024)

    with pytest.raises(HTTPException) as exc_info:
        await assets_router._read_upload(upload, _translator)

    assert exc_info.value.status_code == 415
    assert exc_info.value.detail == "asset_unsupported_format"
    assert upload.bytes_read == 0


@pytest.mark.parametrize(
    ("upload_type", "filename"),
    [
        ("bgm", "theme.mp3"),
        ("character_audio_ref", "voice.wav"),
    ],
)
@pytest.mark.parametrize("size_fn", [lambda lim: lim + 1, lambda lim: lim * 2])
@pytest.mark.asyncio
async def test_project_upload_rejects_oversized_without_buffering_past_limit_plus_one(
    monkeypatch: pytest.MonkeyPatch,
    upload_type: str,
    filename: str,
    size_fn,
) -> None:
    limit = 1024 * 1024
    monkeypatch.setitem(
        files_router.UPLOAD_SPECS,
        upload_type,
        dataclasses.replace(files_router.UPLOAD_SPECS[upload_type], max_bytes=limit),
    )
    upload = _TrackingUploadFile(filename, b"\x00" * size_fn(limit))

    with pytest.raises(HTTPException) as exc_info:
        await files_router.upload_file(
            project_name="demo",
            upload_type=upload_type,
            _t=_translator,
            file=upload,
            name="Alice",
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "upload_too_large:max_mb=1"
    assert upload.bytes_read == limit + 1


@pytest.mark.parametrize("delta", [-1, 0])
@pytest.mark.asyncio
async def test_project_bgm_upload_accepts_up_to_limit_intact(monkeypatch: pytest.MonkeyPatch, delta: int) -> None:
    limit = 1024
    monkeypatch.setitem(
        files_router.UPLOAD_SPECS,
        "bgm",
        dataclasses.replace(files_router.UPLOAD_SPECS["bgm"], max_bytes=limit),
    )
    received: list[bytes] = []

    async def _fake_handle_bgm(project_name: str, filename: str, content: bytes, _t) -> dict[str, object]:
        received.append(content)
        return {"success": True, "bgm": {"name": filename}}

    monkeypatch.setattr(files_router, "_handle_bgm_upload", _fake_handle_bgm)

    payload = bytes(i % 251 for i in range(limit + delta))
    upload = _TrackingUploadFile("theme.mp3", payload)

    result = await files_router.upload_file(
        project_name="demo",
        upload_type="bgm",
        _t=_translator,
        file=upload,
    )

    assert result == {"success": True, "bgm": {"name": "theme.mp3"}}
    assert received == [payload]
    assert upload.bytes_read == len(payload)


@pytest.mark.parametrize("delta", [-1, 0])
@pytest.mark.asyncio
async def test_project_audio_ref_upload_accepts_up_to_limit_intact(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    delta: int,
) -> None:
    limit = 1024
    monkeypatch.setitem(
        files_router.UPLOAD_SPECS,
        "character_audio_ref",
        dataclasses.replace(files_router.UPLOAD_SPECS["character_audio_ref"], max_bytes=limit),
    )
    probed: list[bytes] = []

    async def _fake_probe(content: bytes, ext: str) -> float:
        probed.append(content)
        return 5.0

    monkeypatch.setattr(files_router, "probe_audio_duration_seconds", _fake_probe)

    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.add_character("demo", "Alice", "desc")

    @asynccontextmanager
    async def _noop_idle_asset_write(*_args, **_kwargs):
        yield

    monkeypatch.setattr(files_router, "idle_asset_write", _noop_idle_asset_write)
    monkeypatch.setattr(files_router, "get_project_manager", lambda: pm)

    payload = bytes(i % 251 for i in range(limit + delta))
    upload = _TrackingUploadFile("voice.wav", payload)

    result = await files_router.upload_file(
        project_name="demo",
        upload_type="character_audio_ref",
        _t=_translator,
        file=upload,
        name="Alice",
    )

    assert result["success"] is True
    assert probed == [payload]
    assert (pm.get_project_path("demo") / "characters" / "refs_audio" / "Alice.wav").read_bytes() == payload
    assert upload.bytes_read == len(payload)
