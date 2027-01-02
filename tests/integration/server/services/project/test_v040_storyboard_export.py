"""旧包的正式稿、分镜图版本和剪辑交付必须指向同一镜的同一张图。"""

import asyncio
import shutil
import zipfile
from hashlib import sha256
from pathlib import Path

import pytest

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.manifest_types import StoryboardFormat
from lib.artifacts.version_manager import VersionManager
from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.edit_timeline.sources import selected_snapshot
from lib.infra.ffmpeg import ffmpeg_executable
from lib.infra.json_io import atomic_write_json, load_json
from lib.infra.media_probe import probe_media
from lib.project.project_manager import ProjectManager
from lib.project.project_migrations.runner import migrate_project_dir, run_project_migrations
from server.services.presentation.storyboard_export import prepare_export, render_storyboards
from server.services.project.project_archive import ARCHIVE_MANIFEST_NAME, ProjectArchiveService
from tests.integration.server.derivative_sheet_support import solid_png_bytes

pytestmark = pytest.mark.released_archive

_ARCHIVE = Path(__file__).resolve().parents[4] / "fixtures/released_archives/v0.40.0/prompt-shot-v22.zip"
_LEGACY = "storyboards/E1S01.png"
_FORMAL = "storyboards/scene_E1S01.png"
_KEY = ArtifactKey.episode_storyboard(1, "E1S01")
_IMAGE = solid_png_bytes((21, 86, 147))
# 用 v0.40.0 的 storyboard_image_input 在原包上计算，角色 Lin 缺少设定图。
_BASIS = "sha256-v1:2da7b291894e237491269cb14a22c23e29bafc93bdef7987c55b555d723a4383"


def _shot(root: Path, path: str) -> None:
    file = root / "scripts/episode_1.json"
    script = load_json(file)
    script["shots"][0]["generated_assets"]["storyboard_image"] = path
    atomic_write_json(file, script)
    (root / path).write_bytes(_IMAGE)


def _import(tmp_path: Path, path: str, versioned: bool, registered: bool) -> Path:
    with zipfile.ZipFile(_ARCHIVE) as archive:
        archive.extractall(tmp_path / "archive")
    root = tmp_path / "archive/prompt-shot"
    _shot(root, path)
    if versioned:
        versions = VersionManager(root)
        versions.add_version("storyboards", "E1S01", "original", source_file=root / path)
    envelope = load_json(root / ARCHIVE_MANIFEST_NAME)
    claims = envelope["artifact_manifest"]["entries"]
    claims[ArtifactKey.episode_script(1).encode()]["content_digest"] = sha256(
        (root / "scripts/episode_1.json").read_bytes()
    ).hexdigest()
    if registered:
        claims[_KEY.encode()] = {
            "artifact_path": path,
            "basis_digest": _BASIS,
            "content_digest": sha256(_IMAGE).hexdigest(),
        }
    atomic_write_json(root / ARCHIVE_MANIFEST_NAME, envelope)
    packed = shutil.make_archive(str(tmp_path / "boards"), "zip", root.parent)
    manager = ProjectManager(tmp_path)
    imported = ProjectArchiveService(manager).import_project_archive(Path(packed), confirm_report=True)
    return manager.get_project_path(imported.project_name)


@pytest.mark.parametrize("path", [_LEGACY, _FORMAL])
@pytest.mark.parametrize("versioned", [False, True])
@pytest.mark.parametrize("registered", [False, True])
async def test_storyboard_archive_export(tmp_path: Path, path: str, versioned: bool, registered: bool) -> None:
    root = _import(tmp_path, path, versioned, registered)
    manager = ProjectManager(tmp_path)
    shot = manager.load_script_readonly(root.name, "episode_1.json")["shots"][0]
    assert shot["shot_id"] == "E1S01"
    assert (root / shot["generated_assets"]["storyboard_image"]).read_bytes() == _IMAGE
    timeline = await EditTimelineService(manager).create_from_script(
        root.name, episode=1, name="Harbor", author=RevisionAuthor(kind="arcreel_agent")
    )
    for kind in StoryboardFormat:
        export = await prepare_export(manager, root.name, timeline.timeline.id, 1, kind)
        assert export.media.missing == ()
        export.check()
        assert export.media.schedule.duration_us == 5_000_000
        [clip] = export.files().clips
        assert clip.is_image
        assert clip.unit_id == "E1S01"
        assert await asyncio.to_thread(Path(clip.video_path).read_bytes) == _IMAGE
        if kind == StoryboardFormat.IMAGES or (path == _LEGACY and not versioned and not registered):
            if kind == StoryboardFormat.ANIMATIC:
                # 服务启动时会先完成随包 ffmpeg 的自检。
                await asyncio.to_thread(ffmpeg_executable)
            result = await render_storyboards(
                manager,
                root.name,
                {
                    "format": kind.value,
                    "timeline_id": timeline.timeline.id,
                    "revision": 1,
                    "basis_digest": export.basis.digest,
                },
            )
            file = root / result["file_path"]
            if kind == StoryboardFormat.IMAGES:
                with zipfile.ZipFile(file) as images:
                    [name] = images.namelist()
                    assert images.read(name) == _IMAGE
            elif kind == StoryboardFormat.PDF:
                assert file.read_bytes().startswith(b"%PDF")
            else:
                video = (await probe_media(file)).first_stream("video")
                assert video
                assert video.duration_seconds == pytest.approx(5)
                assert video.packet_count == 150
    assert shot["generated_assets"]["storyboard_image"] == _FORMAL
    assert (root / path).read_bytes() == (root / _FORMAL).read_bytes() == _IMAGE
    versions = VersionManager(root)
    [record] = versions.get_versions("storyboards", "E1S01")["versions"]
    assert record["is_current"]
    if versioned:
        assert record["prompt"] == "original"
    entry = ProjectArtifactManifestAdapter(root).get_entry(_KEY)
    assert entry
    assert entry.artifact_path == _FORMAL
    assert ArtifactCurrencyResolver(root).compare(_KEY, artifact_path=_FORMAL).status is ArtifactStatus.CURRENT
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert not migrate_project_dir(root)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def _already_upgraded(tmp_path: Path) -> Path:
    manager = ProjectManager(tmp_path)
    imported = ProjectArchiveService(manager).import_project_archive(_ARCHIVE, confirm_report=True)
    root = manager.get_project_path(imported.project_name)
    project = load_json(root / "project.json")
    project["storyboard_basis_version"] = 2
    atomic_write_json(root / "project.json", project)
    _shot(root, _LEGACY)
    return root


def test_startup_repairs_already_migrated_project(tmp_path: Path) -> None:
    root = _already_upgraded(tmp_path)
    manifest = ProjectArtifactManifestAdapter(root)
    manifest.put_entry(_KEY, ArtifactManifestEntry(_LEGACY, _BASIS))
    assert run_project_migrations(root.parent).migrated == [root.name]
    # 已按 v2 平移过依据。旧摘要此时是过期登记，只改路径。
    assert manifest.get_entry(_KEY) == ArtifactManifestEntry(_FORMAL, _BASIS)
    assert ArtifactCurrencyResolver(root).compare(_KEY, artifact_path=_FORMAL).status is ArtifactStatus.STALE
    assert load_json(root / "scripts/episode_1.json")["shots"][0]["generated_assets"]["storyboard_image"] == _FORMAL
    selected = selected_snapshot(VersionManager(root), "storyboards", "E1S01")
    assert (root / selected["file"]).read_bytes() == (root / _LEGACY).read_bytes() == _IMAGE
    assert run_project_migrations(root.parent).skipped == [root.name]


@pytest.mark.parametrize("case", ["missing", "corrupt", "other-shot", "other-episode", "symlink", "duplicate"])
async def test_unproven_storyboard_stays_missing(tmp_path: Path, case: str) -> None:
    root = _already_upgraded(tmp_path)
    path = root / _LEGACY
    other = root / "storyboards/E1S02.png"
    other.write_bytes(_IMAGE)
    if case == "missing":
        path.unlink()
    elif case == "corrupt":
        path.write_bytes(_IMAGE[:35])
    elif case == "symlink":
        path.unlink()
        path.symlink_to(other)
    elif case == "other-shot":
        _shot(root, "storyboards/E1S02.png")
    else:
        file = root / "scripts/episode_1.json"
        script = load_json(file)
        if case == "duplicate":
            script["shots"] *= 2
        else:
            script["episode"] = 2
        atomic_write_json(file, script)
    migrate_project_dir(root)
    assert not (root / _FORMAL).exists()
    assert not selected_snapshot(VersionManager(root), "storyboards", "E1S01")
    assert other.read_bytes() == _IMAGE
    if case == "missing":
        manager = ProjectManager(tmp_path)
        timeline = await EditTimelineService(manager).create_from_script(
            root.name, episode=1, name="Harbor", author=RevisionAuthor(kind="arcreel_agent")
        )
        export = await prepare_export(manager, root.name, timeline.timeline.id, 1, StoryboardFormat.IMAGES)
        assert export.media.missing == ("E1S01",)


@pytest.mark.parametrize("case", ["formal", "snapshot", "manifest"])
def test_conflict_never_overwrites_user_files(tmp_path: Path, case: str) -> None:
    root = _already_upgraded(tmp_path)
    other = root / "storyboards/E1S02.png"
    other.write_bytes(solid_png_bytes((201, 41, 22)))
    versions = VersionManager(root)
    if case == "formal":
        shutil.copyfile(other, root / _FORMAL)
    elif case == "snapshot":
        versions.add_version("storyboards", "E1S01", "other", source_file=other)
    else:
        ProjectArtifactManifestAdapter(root).put_entry(
            ArtifactKey.episode_storyboard(1, "E1S02"), ArtifactManifestEntry(_LEGACY, _BASIS)
        )
    before = versions.get_versions("storyboards", "E1S01")
    with pytest.raises(ValueError, match="conflicting storyboard"):
        migrate_project_dir(root)
    assert versions.get_versions("storyboards", "E1S01") == before
    assert (root / _LEGACY).read_bytes() == _IMAGE
    assert load_json(root / "project.json")["storyboard_basis_version"] == 2
    if case == "formal":
        assert (root / _FORMAL).read_bytes() == other.read_bytes()
    else:
        assert not (root / _FORMAL).exists()


def test_missing_selected_snapshot_is_restored_only_from_matching_bytes(tmp_path: Path) -> None:
    root = _already_upgraded(tmp_path)
    _shot(root, _FORMAL)
    versions = VersionManager(root)
    versions.add_version("storyboards", "E1S01", "original", source_file=root / _FORMAL)
    record = versions.get_current_record("storyboards", "E1S01")
    assert record
    snapshot = root / record["file"]
    snapshot.unlink()
    (root / _FORMAL).write_bytes(solid_png_bytes((40, 20, 190)))
    with pytest.raises(ValueError, match="conflicting storyboard snapshot"):
        migrate_project_dir(root)
    assert not snapshot.exists()
    (root / _FORMAL).write_bytes(_IMAGE)
    assert migrate_project_dir(root)
    assert selected_snapshot(versions, "storyboards", "E1S01") == record
    assert snapshot.read_bytes() == _IMAGE


def test_unselected_history_survives_new_selection(tmp_path: Path) -> None:
    root = _already_upgraded(tmp_path)
    versions = VersionManager(root)
    older = tmp_path / "older.png"
    older.write_bytes(solid_png_bytes((90, 12, 45)))
    history_path = versions.add_history_version("storyboards", "E1S01", older, current_file=root / _FORMAL)
    before = versions.get_versions("storyboards", "E1S01")
    assert before["current_version"] == 0
    activity = (root / ".last_activity").read_bytes()
    assert migrate_project_dir(root)
    after = versions.get_versions("storyboards", "E1S01")
    assert after["current_version"] == 2
    assert after["versions"][:1] == before["versions"]
    assert (root / history_path).read_bytes() == older.read_bytes()
    assert (root / after["versions"][1]["file"]).read_bytes() == _IMAGE
    assert (root / ".last_activity").read_bytes() == activity


def test_failed_upgrade_rolls_back_files_selection_and_claim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    root = _already_upgraded(tmp_path)
    manifest = ProjectArtifactManifestAdapter(root)
    original = ArtifactManifestEntry(_LEGACY, _BASIS)
    manifest.put_entry(_KEY, original)
    script = root / "scripts/episode_1.json"
    before = script.read_bytes()
    replace = os.replace

    def interrupt(src, dst, **kwargs):
        if Path(dst) == root / "project.json":
            monkeypatch.setattr(os, "replace", replace)
            raise OSError("disk full")
        return replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(OSError, match="disk full"):
        migrate_project_dir(root)
    assert script.read_bytes() == before
    assert manifest.get_entry(_KEY) == original
    assert (root / _LEGACY).read_bytes() == _IMAGE
    assert not (root / _FORMAL).exists()
    assert not list((root / "versions/storyboards").glob("*.png"))
    assert not VersionManager(root).get_versions("storyboards", "E1S01")["versions"]
    assert migrate_project_dir(root)
    assert not migrate_project_dir(root)
