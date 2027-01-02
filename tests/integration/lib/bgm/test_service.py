"""BGM 登记：在真实临时项目上用随包 ffmpeg 实测响度，按字节登记为项目级产物。"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactStatus
from lib.bgm.library import TARGET_LOUDNESS_LUFS, bgm_key
from lib.bgm.loudness import measure_integrated_loudness
from lib.bgm.service import BgmError, BgmLibraryService
from lib.project.project_manager import ProjectManager
from tests.factories import wav_bytes


@pytest.fixture
def blank_pm(tmp_path: Path) -> ProjectManager:
    manager = ProjectManager(str(tmp_path / "projects"))
    manager.create_project("demo")
    manager.create_project_metadata("demo", "Demo", "Anime", "narration")
    return manager


def _leftovers(blank_pm: ProjectManager) -> list[str]:
    bgm_dir = blank_pm.get_project_path("demo") / "bgm"
    return sorted(path.name for path in bgm_dir.iterdir()) if bgm_dir.exists() else []


async def test_upload_measures_loudness_once_and_registers_the_bytes(blank_pm: ProjectManager) -> None:
    service = BgmLibraryService(blank_pm)

    with patch("lib.bgm.service.measure_integrated_loudness", wraps=measure_integrated_loudness) as measure:
        track = await service.upload("demo", filename="雨夜钢琴.wav", content=wav_bytes(1.5, tone_hz=330))
        assert await service.list("demo") == (track,)
        measure.assert_awaited_once()

    project_dir = blank_pm.get_project_path("demo")
    assert track.name == "雨夜钢琴"
    assert track.file == f"bgm/{track.id}.wav"
    assert (project_dir / track.file).read_bytes() == wav_bytes(1.5, tone_hz=330)
    assert track.duration == pytest.approx(1.5, abs=0.01)
    assert -30 < track.integrated_lufs < -5
    assert track.gain_db == pytest.approx(TARGET_LOUDNESS_LUFS - track.integrated_lufs, abs=0.01)
    stored = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))["bgm"]
    assert stored == {track.id: track.model_dump(mode="json", exclude={"id"})}
    assert _leftovers(blank_pm) == [f"{track.id}.wav"]
    status = ArtifactCurrencyResolver(project_dir).compare(bgm_key(track.id), artifact_path=track.file).status
    assert status is ArtifactStatus.CURRENT


async def test_replaced_bytes_make_the_registered_bgm_stale(blank_pm: ProjectManager) -> None:
    track = await BgmLibraryService(blank_pm).upload("demo", filename="a.wav", content=wav_bytes(1.0, tone_hz=330))
    project_dir = blank_pm.get_project_path("demo")
    (project_dir / track.file).write_bytes(wav_bytes(1.0, tone_hz=550))

    status = ArtifactCurrencyResolver(project_dir).compare(bgm_key(track.id), artifact_path=track.file).status

    assert status is ArtifactStatus.STALE


async def test_uploads_list_in_upload_order(blank_pm: ProjectManager) -> None:
    service = BgmLibraryService(blank_pm)
    first = await service.upload("demo", filename="一.wav", content=wav_bytes(1.0, tone_hz=330))
    second = await service.upload("demo", filename="二.wav", content=wav_bytes(1.0, tone_hz=440))

    assert [track.id for track in await service.list("demo")] == [first.id, second.id]


@pytest.mark.parametrize(
    ("filename", "content", "code"),
    [
        ("silence.wav", wav_bytes(1.0), "bgm_silent"),
        ("broken.mp3", b"not audio at all", "bgm_invalid_audio"),
        ("cover.png", wav_bytes(1.0, tone_hz=330), "bgm_unsupported_type"),
    ],
)
async def test_unusable_uploads_are_refused_without_leaving_files(
    blank_pm: ProjectManager, filename: str, content: bytes, code: str
) -> None:
    service = BgmLibraryService(blank_pm)

    with pytest.raises(BgmError) as refused:
        await service.upload("demo", filename=filename, content=content)

    assert refused.value.code == code
    assert _leftovers(blank_pm) == []
    assert await service.list("demo") == ()


async def test_unknown_project_is_reported(blank_pm: ProjectManager) -> None:
    with pytest.raises(BgmError) as refused:
        await BgmLibraryService(blank_pm).list("absent")

    assert refused.value.code == "project_not_found"


async def test_v22_bgm_keeps_playback_path_and_material_identity_on_repeated_load(blank_pm):
    from lib.material.materials import read_index
    from lib.project.project_migrations.runner import migrate_project_dir

    service = BgmLibraryService(blank_pm)
    track = await service.upload("demo", filename="music.wav", content=wav_bytes(1, tone_hz=440))
    root = blank_pm.get_project_path("demo")
    (root / "materials/index.json").unlink()
    project = blank_pm.load_project("demo")
    project["schema_version"] = 22
    (root / "project.json").write_text(json.dumps(project))
    assert migrate_project_dir(root)
    (item,) = read_index(root)
    assert item.relative_path == track.file
    assert item.content_digest == track.content_digest
    assert await service.list("demo") == (track,)
    assert not migrate_project_dir(root)
    assert read_index(root) == [item]


def test_restore_bgm_after_failed_consumption_preserves_track_and_reassigns_taken_key(tmp_path, monkeypatch):
    import shutil

    from lib.material.materials import prepare_legacy_bgm, read_index
    from lib.project import project_trash

    key = "bgm-12345678"
    rel = f"bgm/{key}.wav"
    track = {
        "name": "Rain",
        "file": rel,
        "duration_us": 1000000,
        "integrated_lufs": -16,
        "gain_db": 0,
        "content_digest": "a" * 64,
        "uploaded_at": "2026-01-01T00:00:00Z",
    }
    (tmp_path / "bgm").mkdir()
    (tmp_path / rel).write_bytes(b"audio")
    items = prepare_legacy_bgm(tmp_path, {"bgm": {key: track}})
    assert items
    obj = {"kind": "project_material", "material": items[0].model_dump(mode="json"), "bgm": track}
    project = tmp_path / "project.json"
    project.write_text("{}")
    record = project_trash.record_deletion(tmp_path, obj, [rel])
    record_dir = project_trash.trash_dir(tmp_path) / record.id
    remove = shutil.rmtree

    def fail_consume(directory, *, ignore_errors=False, onexc=None, dir_fd=None):
        if Path(directory) == record_dir:
            archived = record_dir / project_trash.FILES_DIRNAME / rel
            assert archived.read_bytes() == b"audio"
            archived.unlink()
            raise OSError("consume failed")
        return remove(directory, ignore_errors=ignore_errors, onexc=onexc, dir_fd=dir_fd)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", fail_consume)
        with pytest.raises(OSError, match="consume failed"):
            project_trash.restore(tmp_path, record.id)
    assert (record_dir / project_trash.FILES_DIRNAME / rel).read_bytes() == b"audio"
    assert not (tmp_path / rel).exists()
    assert project.read_text() == "{}"
    assert read_index(tmp_path) == []
    occupied = {**track, "file": f"bgm/{key}.mp3"}
    project.write_text(json.dumps({"bgm": {key: occupied}}))
    project_trash.restore(tmp_path, record.id)
    [item] = read_index(tmp_path)
    tracks = json.loads(project.read_text())["bgm"]
    assert tracks[key] == occupied
    assert item.relative_path != rel
    assert tracks[item.source_detail["bgm_id"]]["file"] == item.relative_path
    assert (tmp_path / item.relative_path).read_bytes() == b"audio"
    assert not record_dir.exists()
