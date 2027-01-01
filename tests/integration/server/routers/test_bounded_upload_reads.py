"""Bounded upload read contract for global asset and project file uploads."""

import dataclasses
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from lib.project.project_manager import ProjectManager
from server.routers.projects import files as files_router
from tests.upload_support import TrackingUploadFile as _TrackingUploadFile
from tests.upload_support import translate_upload as _translator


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
