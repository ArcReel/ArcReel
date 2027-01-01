"""验证真实 v0.40.0 (199a2831a, schema v22) 项目黄金样本在启动加载、ZIP 导入与回收站恢复三条入口的契约。"""

import hashlib
import json
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
import time_machine

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import VersionManager
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from lib.project.project_migrations.runner import migrate_project_dir, run_project_migrations
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.project_summary import ProjectSummaryService
from server.services.project.project_archive import (
    ARCHIVE_MANIFEST_NAME,
    ProjectArchiveService,
    ProjectArchiveValidationError,
)

pytestmark = pytest.mark.released_archive

_V040_DIR = Path(__file__).resolve().parents[4] / "fixtures/released_archives/v0.40.0"
_PROJECT_DIR_SNAPSHOT = _V040_DIR / "project-dir-v22.zip"
_EXPORT_ARCHIVE = _V040_DIR / "export-full-v22.zip"
_TRASH_SNAPSHOT = _V040_DIR / "project-trash-v22.zip"

_EXPECTED_SHA256 = {
    _PROJECT_DIR_SNAPSHOT: "003ebc8d4da8d919d1cf978a4760d616b9d3d90451401e5b4a3c029af9df6e8d",
    _EXPORT_ARCHIVE: "53d0b61bdeece108b7ef745234f272845a3d2ea5fddb7487b1b54fd410d0b7bf",
    _TRASH_SNAPSHOT: "23d73e24a466ea296a6db2338bc89b64d2f3a670fd09a47093e81d3f307a7ee1",
}

_EXPECTED_MEDIA_PATHS = (
    "style_reference.png",
    "characters/Lin.png",
    "characters/refs/Lin.png",
    "characters/refs_audio/Lin.wav",
    "characters/Chen.png",
    "characters/refs/Chen.png",
    "scenes/Harbor.png",
    "storyboards/scene_E1S1.png",
    "audio/segment_E1S1.wav",
    "videos/scene_E1S1.mp4",
    "storyboards/scene_E2S1.png",
    "audio/segment_E2S1.wav",
)

_EXPECTED_VERSIONED_RESOURCES = (
    ("characters", "Lin", 1),
    ("characters", "Chen", 1),
    ("scenes", "Harbor", 1),
    ("storyboards", "E1S1", 1),
    ("storyboards", "E2S1", 1),
    ("audio", "E1S1", 2),
    ("audio", "E2S1", 1),
    ("videos", "E1S1", 1),
)

_EXPECTED_MANIFEST_KEYS = (
    ArtifactKey.asset_sheet("character", "Lin"),
    ArtifactKey.asset_sheet("character", "Chen"),
    ArtifactKey.asset_sheet("scene", "Harbor"),
    ArtifactKey.episode_storyboard(1, "E1S1"),
    ArtifactKey.episode_audio(1, "E1S1"),
    ArtifactKey.episode_video(1, "E1S1"),
    ArtifactKey.episode_storyboard(2, "E2S1"),
    ArtifactKey.episode_audio(2, "E2S1"),
)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_bytes())


def _extract_snapshot(snapshot: Path, dest: Path) -> Path:
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == _EXPECTED_SHA256[snapshot]
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(snapshot) as zf:
        zf.extractall(dest)
    return dest


def _snapshot_media_bytes(snapshot: Path, *, strip_prefix: str = "") -> dict[str, bytes]:
    with zipfile.ZipFile(snapshot) as zf:
        return {rel: zf.read(f"{strip_prefix}{rel}") for rel in _EXPECTED_MEDIA_PATHS}


def _snapshot_version_bytes(snapshot: Path, *, strip_prefix: str = "") -> dict[str, bytes]:
    version_prefix = f"{strip_prefix}versions/"
    excluded = {f"{version_prefix}history.sqlite3", f"{version_prefix}versions.json"}
    result: dict[str, bytes] = {}
    with zipfile.ZipFile(snapshot) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            if not info.filename.startswith(version_prefix) or info.filename in excluded:
                continue
            rel = info.filename[len(strip_prefix) :]
            result[rel] = zf.read(info.filename)
    assert len(result) == 9
    return result


def _assert_profile_manifest_complete(snapshot: Path) -> None:
    with zipfile.ZipFile(snapshot) as zf:
        manifest = json.loads(zf.read(".arcreel_profile_manifest.json"))
        entries = manifest["entries"]
        assert entries
        names = set(zf.namelist())
        for rel, meta in entries.items():
            assert rel in names, f"{snapshot.name} missing profile entry {rel}"
            blob = zf.read(rel)
            assert len(blob) == meta["size"], f"{rel} size mismatch"
            assert hashlib.sha256(blob).hexdigest() == meta["sha256"], f"{rel} sha256 mismatch"


def _assert_media_decodable(project_dir: Path) -> None:
    mp4_bytes = (project_dir / "videos/scene_E1S1.mp4").read_bytes()
    assert len(mp4_bytes) >= 512
    assert b"ftyp" in mp4_bytes[:32]
    assert b"moov" in mp4_bytes
    assert b"mdat" in mp4_bytes

    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return

    for rel, expected_codec_type, expected_codec in (
        ("videos/scene_E1S1.mp4", "video", "h264"),
        ("audio/segment_E1S1.wav", "audio", "pcm_s16le"),
        ("storyboards/scene_E1S1.png", "video", "png"),
    ):
        output = subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,codec_name",
                "-of",
                "json",
                str(project_dir / rel),
            ],
            text=True,
        )
        streams = json.loads(output).get("streams") or []
        assert any(
            s.get("codec_type") == expected_codec_type and s.get("codec_name") == expected_codec for s in streams
        ), f"Unexpected ffprobe streams for {rel}: {streams}"


def _read_complete_project_state(
    project_dir: Path,
    expected_media: dict[str, bytes],
    expected_versions: dict[str, bytes],
) -> dict[str, Any]:
    project = _read_json(project_dir / "project.json")
    assert project["schema_version"] == CURRENT_PROJECT_SCHEMA_VERSION
    assert set(project["characters"]) == {"Lin", "Chen"}
    assert set(project["scenes"]) == {"Harbor"}
    assert [ep["episode"] for ep in project["episodes"]] == [1, 2]

    actual_media = {rel: (project_dir / rel).read_bytes() for rel in _EXPECTED_MEDIA_PATHS}
    assert actual_media == expected_media

    versions = VersionManager(project_dir)
    seen_version_files: dict[str, bytes] = {}
    for resource_type, resource_id, expected_count in _EXPECTED_VERSIONED_RESOURCES:
        history = versions.get_versions(resource_type, resource_id)
        records = sorted(history["versions"], key=lambda record: record["version"])
        assert len(records) == expected_count
        assert history["current_version"] == expected_count
        for record in records:
            rel_file = str(record["file"])
            assert rel_file in expected_versions, f"Unexpected version path {rel_file}"
            actual_bytes = (project_dir / rel_file).read_bytes()
            assert actual_bytes == expected_versions[rel_file]
            seen_version_files[rel_file] = actual_bytes
        if (resource_type, resource_id) == ("audio", "E1S1"):
            old, current = (seen_version_files[record["file"]] for record in records)
            assert old != current == expected_media["audio/segment_E1S1.wav"]
    assert seen_version_files == expected_versions

    entries = ProjectArtifactManifestAdapter(project_dir).snapshot_entries()
    resolver = ArtifactCurrencyResolver(project_dir)
    for key in _EXPECTED_MANIFEST_KEYS:
        assert key in entries
        assert resolver.compare(key, artifact_path=entries[key].artifact_path).status is ArtifactStatus.CURRENT

    manager = ProjectManager(project_dir.parent.parent)
    loaded = manager.load_project(project_dir.name)
    assert loaded["title"] == "Golden v0.40.0 Fixture"
    episodes = ProjectSummaryService(manager).get_project_summary(project_dir.name).episodes
    assert [episode.script_status for episode in episodes] == ["generated", "generated"]
    assert [episode.storyboards.available for episode in episodes] == [1, 1]
    assert [episode.videos.available for episode in episodes] == [1, 0]
    assert all(episode.storyboards.stale == episode.videos.stale == 0 for episode in episodes)

    scripts = {}
    for episode in loaded["episodes"]:
        script = manager.load_script_readonly(project_dir.name, Path(episode["script_file"]).name)
        scripts[episode["episode"]] = {
            "title": episode["title"],
            "segments": [
                {
                    **{
                        key: segment[key]
                        for key in (
                            "segment_id",
                            "duration_seconds",
                            "novel_text",
                            "characters_in_segment",
                            "scenes",
                            "image_prompt",
                            "video_prompt",
                        )
                    },
                    # ZIP 导入会将可选媒体字段补成 null，三条入口的实际素材引用应一致。
                    "media": {
                        key: segment["generated_assets"].get(key)
                        for key in ("storyboard_image", "narration_audio", "video_clip")
                    },
                }
                for segment in script["segments"]
            ],
        }
    assert scripts[1]["segments"][0]["segment_id"] == "E1S1"
    assert scripts[2]["title"] == "Lantern by the Ferry"
    assert scripts[2]["segments"][0]["novel_text"] == "A warm lantern glows beside the departing ferry."
    assert scripts[2]["segments"][0]["characters_in_segment"] == ["Chen"]
    return {"episodes": episodes, "scripts": scripts}


def _import_v040_archive(tmp_path: Path) -> Path:
    assert hashlib.sha256(_EXPORT_ARCHIVE.read_bytes()).hexdigest() == _EXPECTED_SHA256[_EXPORT_ARCHIVE]
    with zipfile.ZipFile(_EXPORT_ARCHIVE) as zf:
        envelope = json.loads(zf.read(f"golden-v040/{ARCHIVE_MANIFEST_NAME}"))
        assert envelope["format_version"] == 2
        assert envelope["scope"] == "full"
        assert json.loads(zf.read("golden-v040/project.json"))["schema_version"] == 22

    manager = ProjectManager(tmp_path)
    service = ProjectArchiveService(manager)
    with time_machine.travel("2026-12-01T00:00:00Z", tick=False) as clock:
        with pytest.raises(ProjectArchiveValidationError) as preview:
            service.import_project_archive(_EXPORT_ARCHIVE)
        assert preview.value.status_code == 409
        assert manager.list_projects() == []
        copies = {row["file"]: row["backup"] for row in preview.value.extra["migration_report"]["adjusted"]}
        clock.shift(3)
        imported = service.import_project_archive(_EXPORT_ARCHIVE, confirm_report=True)
    root = manager.get_project_path(imported.project_name)

    assert not migrate_project_dir(root)
    with zipfile.ZipFile(_EXPORT_ARCHIVE) as zf:
        for source in ("source/episode_1.txt", "source/episode_2.txt"):
            assert (root / copies[source]).read_bytes() == zf.read(f"golden-v040/{source}")
    return root


def _restore_v040_trash(tmp_path: Path) -> Path:
    _assert_profile_manifest_complete(_TRASH_SNAPSHOT)
    project_dir = _extract_snapshot(_TRASH_SNAPSHOT, tmp_path / "projects" / "golden-v040")

    before_project = _read_json(project_dir / "project.json")
    assert before_project["schema_version"] == 22
    assert "Chen" not in before_project["characters"]
    assert [ep["episode"] for ep in before_project["episodes"]] == [1]

    assert run_project_migrations(project_dir.parent).migrated == ["golden-v040"]
    records = project_trash.list_records(project_dir)
    by_kind = {str(record.object.get("kind")): record for record in records}
    assert set(by_kind) == {"asset", "episode"}
    assert by_kind["asset"].object.get("name") == "Chen"
    assert by_kind["episode"].object.get("id") == 2

    restored_asset = project_trash.restore(project_dir, by_kind["asset"].id)
    assert restored_asset.object.get("name") == "Chen"

    restored_episode = project_trash.restore(project_dir, by_kind["episode"].id)
    assert restored_episode.object.get("id") == 2

    assert project_trash.list_records(project_dir) == []
    assert (project_dir / "source/episode_2.txt").read_text(encoding="utf-8") == (
        "Chen lights the dockside lantern and points toward the departing ferry.\n"
    )
    return project_dir


def test_v040_project_upgrade_entries_preserve_same_content(tmp_path: Path) -> None:
    _assert_profile_manifest_complete(_PROJECT_DIR_SNAPSHOT)
    projects_dir = tmp_path / "startup" / "projects"
    project_dir = _extract_snapshot(_PROJECT_DIR_SNAPSHOT, projects_dir / "golden-v040")
    assert _read_json(project_dir / "project.json")["schema_version"] == 22

    expected_media = _snapshot_media_bytes(_PROJECT_DIR_SNAPSHOT)
    expected_versions = _snapshot_version_bytes(_PROJECT_DIR_SNAPSHOT)
    assert _snapshot_media_bytes(_EXPORT_ARCHIVE, strip_prefix="golden-v040/") == expected_media
    assert _snapshot_version_bytes(_EXPORT_ARCHIVE, strip_prefix="golden-v040/") == expected_versions

    first = run_project_migrations(projects_dir)
    assert first.failed == []
    assert first.migrated == ["golden-v040"]
    startup = _read_complete_project_state(project_dir, expected_media, expected_versions)
    _assert_media_decodable(project_dir)  # 三条入口都逐字节核对同一份媒体。

    before_jsons = {p.relative_to(project_dir): p.read_bytes() for p in project_dir.rglob("*.json")}
    second = run_project_migrations(projects_dir)
    assert second.failed == []
    assert second.migrated == []
    assert second.skipped == ["golden-v040"]
    assert {p.relative_to(project_dir): p.read_bytes() for p in project_dir.rglob("*.json")} == before_jsons

    imported = _import_v040_archive(tmp_path / "import")
    assert _read_complete_project_state(imported, expected_media, expected_versions) == startup, "ZIP 导入"
    restored = _restore_v040_trash(tmp_path / "restore")
    assert _read_complete_project_state(restored, expected_media, expected_versions) == startup, "回收站恢复"


@pytest.mark.parametrize("route", ["startup", "zip", "development-v23", "development-v23-zip"])
def test_upgrade_reanchors_only_current_chained_storyboards(tmp_path: Path, route: str) -> None:
    from lib.artifacts.artifact_manifest import ArtifactManifestEntry

    manager = ProjectManager(tmp_path)
    if route == "zip":
        with zipfile.ZipFile(_EXPORT_ARCHIVE) as archive:
            archive.extractall(tmp_path / "archive")
        root = tmp_path / "archive/golden-v040"
    else:
        root = _extract_snapshot(_PROJECT_DIR_SNAPSHOT, tmp_path / "projects/golden-v040")
        if route.startswith("development-v23"):
            migrate_project_dir(root)
            project = _read_json(root / "project.json")
            project.pop("storyboard_basis_version")
            (root / "project.json").write_text(json.dumps(project))

    # v0.40.0 的 build_storyboard_image_visual_basis，前镜字节均取黄金样本 E1S1。
    structured = route == "startup"
    added = {
        ArtifactKey.episode_storyboard(1, "E1S2"): ArtifactManifestEntry(
            "storyboards/scene_E1S2.png",
            "sha256-v1:6541225db64ea077b461124eb1af1f39c2aa00ad1c0fcb55da4cc1216725e64c"
            if structured
            else "sha256-v1:a642df512f77d291d5ff2b0d9d46e76c9eea72660609862a89b7896721fd3e38",
        ),
        ArtifactKey.episode_storyboard(1, "E1S3"): ArtifactManifestEntry(
            "storyboards/scene_E1S3.png",
            "sha256-v1:94a4966924e68c25eafe07a40d363794e39fc665b97ace2f8d492522cf36b1fa",
        ),
    }
    path = root / "scripts/episode_1.json"
    script = _read_json(path)
    for index in range(2, 5):
        shot_id = f"E1S{index}"
        image = f"storyboards/scene_{shot_id}.png"
        shutil.copyfile(root / "storyboards/scene_E1S1.png", root / image)
        script["segments"].append(
            {
                "segment_id": shot_id,
                "duration_seconds": 4,
                "novel_text": "Dawn.",
                "image_prompt": "Revised" if index == 3 else "Dawn",
                "video_prompt": "Pan",
                "characters_in_segment": [],
                "props": [],
                "scenes": [],
                "segment_break": False,
                "generated_assets": {"storyboard_image": image},
            }
        )
    if structured:
        script["segments"][1]["image_prompt"] = {"scene": "Dawn"}
    path.write_text(json.dumps(script))
    if route == "zip":
        envelope = _read_json(root / ARCHIVE_MANIFEST_NAME)
        claims = envelope["artifact_manifest"]["entries"]
        for key, entry in added.items():
            claims[key.encode()] = {
                "artifact_path": entry.artifact_path,
                "basis_digest": entry.basis_digest,
                "content_digest": hashlib.sha256((root / entry.artifact_path).read_bytes()).hexdigest(),
            }
        claims[ArtifactKey.episode_script(1).encode()]["content_digest"] = hashlib.sha256(path.read_bytes()).hexdigest()
        (root / ARCHIVE_MANIFEST_NAME).write_text(json.dumps(envelope))
        archive_path = shutil.make_archive(str(tmp_path / "storyboards"), "zip", root.parent)
        imported = ProjectArchiveService(manager).import_project_archive(Path(archive_path), confirm_report=True)
        root = manager.get_project_path(imported.project_name)
    else:
        adapter = ProjectArtifactManifestAdapter(root)
        for key, entry in added.items():
            adapter.put_entry(key, entry)
        if route == "development-v23-zip":
            archive, _ = ProjectArchiveService(manager).export_project(root.name)
            destination = ProjectManager(tmp_path / "imported")
            try:
                imported = ProjectArchiveService(destination).import_project_archive(archive, confirm_report=True)
                root = destination.get_project_path(imported.project_name)
            finally:
                archive.unlink()
        else:
            assert run_project_migrations(root.parent).migrated == [root.name]
    assert all("segment_break" not in shot for shot in _read_json(root / "scripts/episode_1.json")["segments"])
    entries = ProjectArtifactManifestAdapter(root).snapshot_entries()
    resolver = ArtifactCurrencyResolver(root)
    for shot_id, expected in (("E1S2", ArtifactStatus.CURRENT), ("E1S3", ArtifactStatus.STALE)):
        key = ArtifactKey.episode_storyboard(1, shot_id)
        assert resolver.compare(key, artifact_path=entries[key].artifact_path).status is expected
    stale = ArtifactKey.episode_storyboard(1, "E1S3")
    assert entries[stale] == added[stale]
    assert ArtifactKey.episode_storyboard(1, "E1S4") not in entries
    assert not migrate_project_dir(root)
    assert ProjectArtifactManifestAdapter(root).snapshot_entries() == entries
