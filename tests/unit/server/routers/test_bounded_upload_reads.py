"""Bounded upload read contract for global asset and project file uploads."""

import dataclasses

import pytest
from fastapi import HTTPException

from server.routers.assets import assets as assets_router
from server.routers.projects import files as files_router
from tests.upload_support import TrackingUploadFile as _TrackingUploadFile
from tests.upload_support import translate_upload as _translator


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
