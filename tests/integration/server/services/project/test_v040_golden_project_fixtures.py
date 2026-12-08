"""验证真实 v0.40.0 (199a2831a, schema v22) 项目黄金样本在启动加载、ZIP 导入与回收站恢复三条入口的契约。"""

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import VersionManager
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from lib.project.project_migrations.runner import migrate_project_dir
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.workflow.workflow_state import WorkflowStateService
from server.services.project.project_archive import ARCHIVE_MANIFEST_NAME, ProjectArchiveService

pytestmark = pytest.mark.released_archive

_V040_DIR = Path(__file__).resolve().parents[4] / "fixtures/released_archives/v0.40.0"
_PROJECT_DIR_SNAPSHOT = _V040_DIR / "project-dir-v22.zip"
_EXPORT_ARCHIVE = _V040_DIR / "export-full-v22.zip"
_TRASH_SNAPSHOT = _V040_DIR / "project-trash-v22.zip"

_EXPECTED_SHA256 = {
    _PROJECT_DIR_SNAPSHOT: "9450b3eb0570fdff6a05b8db5faa292f59c5bf6b9d7e197560851486e5372238",
    _EXPORT_ARCHIVE: "10c5d04eb8d32a60af7ed8f4237c85d089d54637238750c21c3a98feb12bd564",
    _TRASH_SNAPSHOT: "fa28f4bd9f116069fff41c22cdb7fa0cef2b17025bf1436377314d1762e7a161",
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


def _assert_complete_project_state(project_dir: Path, expected_media: dict[str, bytes]) -> None:
    project = _read_json(project_dir / "project.json")
    assert project["schema_version"] == CURRENT_PROJECT_SCHEMA_VERSION
    assert set(project["characters"]) == {"Lin", "Chen"}
    assert set(project["scenes"]) == {"Harbor"}
    assert [ep["episode"] for ep in project["episodes"]] == [1, 2]

    actual_media = {rel: (project_dir / rel).read_bytes() for rel in _EXPECTED_MEDIA_PATHS}
    assert actual_media == expected_media

    versions = VersionManager(project_dir)
    audio_history = versions.get_versions("audio", "E1S1")
    assert audio_history["current_version"] == 2
    assert len(audio_history["versions"]) == 2
    v1, v2 = sorted(audio_history["versions"], key=lambda record: record["version"])
    assert (project_dir / v2["file"]).read_bytes() == expected_media["audio/segment_E1S1.wav"]
    assert (project_dir / v1["file"]).read_bytes() != (project_dir / v2["file"]).read_bytes()

    entries = ProjectArtifactManifestAdapter(project_dir).snapshot_entries()
    resolver = ArtifactCurrencyResolver(project_dir)
    for key in _EXPECTED_MANIFEST_KEYS:
        assert key in entries
        assert resolver.compare(key, artifact_path=entries[key].artifact_path).status is ArtifactStatus.CURRENT

    manager = ProjectManager(project_dir.parent.parent)
    loaded = manager.load_project(project_dir.name)
    assert loaded["title"] == "Golden v0.40.0 Fixture"
    ep1_status = WorkflowStateService(manager).get_status(project_dir.name, 1)
    assert ep1_status.artifacts["storyboards"]["current_ids"] == ["E1S1"]
    assert ep1_status.artifacts["audio"]["current_ids"] == ["E1S1"]
    assert ep1_status.artifacts["videos"]["current_ids"] == ["E1S1"]


def test_v040_project_dir_startup_load_and_idempotent_migration(tmp_path: Path) -> None:
    project_dir = _extract_snapshot(_PROJECT_DIR_SNAPSHOT, tmp_path / "projects" / "golden-v040")
    assert _read_json(project_dir / "project.json")["schema_version"] == 22
    expected_media = _snapshot_media_bytes(_PROJECT_DIR_SNAPSHOT)

    migrate_project_dir(project_dir)
    _assert_complete_project_state(project_dir, expected_media)

    before_jsons = {p.relative_to(project_dir): p.read_bytes() for p in project_dir.rglob("*.json")}
    assert not migrate_project_dir(project_dir)
    assert {p.relative_to(project_dir): p.read_bytes() for p in project_dir.rglob("*.json")} == before_jsons


def test_v040_exported_zip_archive_imports_losslessly(tmp_path: Path) -> None:
    assert hashlib.sha256(_EXPORT_ARCHIVE.read_bytes()).hexdigest() == _EXPECTED_SHA256[_EXPORT_ARCHIVE]
    with zipfile.ZipFile(_EXPORT_ARCHIVE) as zf:
        envelope = json.loads(zf.read(f"golden-v040/{ARCHIVE_MANIFEST_NAME}"))
        assert envelope["format_version"] == 2
        assert envelope["scope"] == "full"
        assert json.loads(zf.read("golden-v040/project.json"))["schema_version"] == 22

    expected_media = _snapshot_media_bytes(_EXPORT_ARCHIVE, strip_prefix="golden-v040/")
    manager = ProjectManager(tmp_path)
    imported = ProjectArchiveService(manager).import_project_archive(_EXPORT_ARCHIVE, confirm_report=True)
    root = manager.get_project_path(imported.project_name)

    _assert_complete_project_state(root, expected_media)
    assert not migrate_project_dir(root)


def test_v040_trash_snapshot_restores_deleted_asset_and_episode(tmp_path: Path) -> None:
    project_dir = _extract_snapshot(_TRASH_SNAPSHOT, tmp_path / "projects" / "golden-v040")
    expected_media = _snapshot_media_bytes(_PROJECT_DIR_SNAPSHOT)

    before_project = _read_json(project_dir / "project.json")
    assert before_project["schema_version"] == 22
    assert "Chen" not in before_project["characters"]
    assert [ep["episode"] for ep in before_project["episodes"]] == [1]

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
    _assert_complete_project_state(project_dir, expected_media)
    assert (project_dir / "source/episode_2.txt").read_text(encoding="utf-8") == (
        "Chen lights the dockside lantern and points toward the departing ferry.\n"
    )
