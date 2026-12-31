"""归档导出优化的回归测试：媒体 ZIP_STORED、单遍哈希、惰性 basename_index 与校验目录提升。"""

import json
import os
import shutil
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

import lib.project.data_validator as data_validator_mod
from lib.artifacts.version_manager import VersionManager
from lib.infra.content_digest import bind_file_digest_cache
from lib.project.data_validator import DataValidator
from lib.project.project_manager import ProjectManager
from server.services.project.archive import export_pipeline
from server.services.project.project_archive import ProjectArchiveService


def _create_media_project(pm: ProjectManager, name: str = "demo") -> Path:
    pm.create_project(name)
    pm.create_project_metadata(name, "Demo", "Anime", "narration")
    project = pm.load_project(name)
    project["characters"] = {"Hero": {"description": "Lead", "character_sheet": "characters/Hero.png"}}
    project["episodes"] = [
        {"episode": ep, "title": f"Ep {ep}", "script_file": f"scripts/episode_{ep}.json"} for ep in (1, 2, 3)
    ]
    pm.save_project(name, project)

    root = pm.get_project_path(name)
    (root / "characters" / "Hero.png").write_bytes(os.urandom(4096))
    (root / "source" / "story.txt").write_text("hello story " * 200, encoding="utf-8")

    for ep in (1, 2, 3):
        seg_id = f"E{ep}S01"
        (root / "storyboards" / f"scene_{seg_id}.png").write_bytes(os.urandom(4096))
        (root / "videos" / f"scene_{seg_id}.mp4").write_bytes(os.urandom(8192))
        (root / "audio" / f"narration_{seg_id}.wav").write_bytes(b"\x00" * 4096)
        (root / "scripts" / f"episode_{ep}.json").write_text(
            json.dumps(
                {
                    "episode": ep,
                    "title": f"Ep {ep}",
                    "content_mode": "narration",
                    "segments": [
                        {
                            "segment_id": seg_id,
                            "duration_seconds": 4,
                            "novel_text": "line",
                            "characters_in_segment": ["Hero"],
                            "scenes": [],
                            "props": [],
                            "image_prompt": "img",
                            "video_prompt": "vid",
                            "generated_assets": {
                                "storyboard_image": f"storyboards/scene_{seg_id}.png",
                                "video_clip": f"videos/scene_{seg_id}.mp4",
                                "narration_audio": f"audio/narration_{seg_id}.wav",
                                "video_uri": None,
                                "status": "completed",
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    return root


def test_export_stores_compressed_media_deflates_text_and_round_trips(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path / "projects")
    root = _create_media_project(pm)
    original_video = (root / "videos" / "scene_E1S01.mp4").read_bytes()
    original_sheet = (root / "characters" / "Hero.png").read_bytes()
    original_story = (root / "source" / "story.txt").read_bytes()

    service = ProjectArchiveService(pm)
    archive_path, _ = service.export_project("demo", scope="full")
    try:
        with zipfile.ZipFile(archive_path) as zf:
            assert zf.getinfo("demo/videos/scene_E1S01.mp4").compress_type == zipfile.ZIP_STORED
            assert zf.getinfo("demo/characters/Hero.png").compress_type == zipfile.ZIP_STORED
            assert zf.getinfo("demo/storyboards/scene_E1S01.png").compress_type == zipfile.ZIP_STORED
            assert zf.getinfo("demo/project.json").compress_type == zipfile.ZIP_DEFLATED
            assert zf.getinfo("demo/arcreel-export.json").compress_type == zipfile.ZIP_DEFLATED
            assert zf.getinfo("demo/source/story.txt").compress_type == zipfile.ZIP_DEFLATED
            assert zf.getinfo("demo/audio/narration_E1S01.wav").compress_type == zipfile.ZIP_DEFLATED

        shutil.rmtree(root)
        result = service.import_project_archive(archive_path, uploaded_filename="demo.zip")
        assert result.project_name == "demo"
        imported = pm.get_project_path("demo")
        assert (imported / "videos" / "scene_E1S01.mp4").read_bytes() == original_video
        assert (imported / "characters" / "Hero.png").read_bytes() == original_sheet
        assert (imported / "source" / "story.txt").read_bytes() == original_story
    finally:
        archive_path.unlink(missing_ok=True)


@pytest.fixture
def binary_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    reads: list[Path] = []
    original_open = Path.open

    def track_open(path, mode="r", *args, **kwargs):
        if mode == "rb":
            reads.append(path)
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track_open)
    return reads


@pytest.mark.parametrize("windows_fstat", [False, True], ids=["native", "windows-whole-seconds"])
def test_capture_stable_visible_tree_avoids_redundant_second_hash_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows_fstat: bool, binary_reads: list[Path]
) -> None:
    pm = ProjectManager(tmp_path / "projects")
    root = _create_media_project(pm)
    past = 1_600_000_000.25
    for path in root.rglob("*"):
        if path.is_file():
            os.utime(path, (past, past))

    service = ProjectArchiveService(pm)
    story = root / "source/story.txt"
    binary_reads.clear()
    if windows_fstat:

        def whole_second_fstat(fd: int) -> os.stat_result:
            st = os.fstat(fd)
            return os.stat_result(
                st,
                {
                    "st_mtime_ns": int(st.st_mtime) * 1_000_000_000,
                    "st_ctime_ns": int(st.st_ctime) * 1_000_000_000,
                },
            )

        windows_os = Mock(wraps=os)
        windows_os.name = "nt"
        windows_os.fstat = whole_second_fstat
        monkeypatch.setattr(export_pipeline, "os", windows_os)

    with bind_file_digest_cache():
        snapshot_dir = tmp_path / "snap"
        service._capture_stable_visible_tree(root, snapshot_dir, scope="full")
    assert binary_reads.count(story) == 1


def test_snapshot_retries_same_size_rewrite_with_restored_mtime(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "proj"
    (root / "source").mkdir(parents=True)
    story = root / "source/story.txt"
    story.write_bytes(b"old")
    os.utime(story, (1_600_000_000, 1_600_000_000))
    copystat = shutil.copystat

    def rewrite_after_copy(src, dst, **kwargs):
        copystat(src, dst, **kwargs)
        if src == story and story.read_bytes() == b"old":
            story.write_bytes(b"new")
            copystat(dst, src)

    monkeypatch.setattr(shutil, "copystat", rewrite_after_copy)
    with bind_file_digest_cache():
        ProjectArchiveService(ProjectManager(tmp_path))._capture_stable_visible_tree(root, tmp_path / "snap")
    assert (tmp_path / "snap/source/story.txt").read_bytes() == b"new"


def test_current_scope_keeps_source_named_by_malformed_history(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / "source").mkdir(parents=True)
    (root / "source/story.txt").write_bytes(b"story")
    (root / "versions").mkdir()
    history = {"videos": {"shot": {"versions": [{"version": 1, "file": "source/story.txt"}]}}}
    (root / "versions/versions.json").write_text(json.dumps(history))

    service = ProjectArchiveService(ProjectManager(tmp_path))
    service._capture_stable_visible_tree(root, tmp_path / "snap", scope="current")
    assert (tmp_path / "snap/source/story.txt").read_bytes() == b"story"


def test_current_scope_skips_unneeded_historical_versions_before_copy(tmp_path: Path, binary_reads: list[Path]) -> None:
    pm = ProjectManager(tmp_path / "projects")
    root = _create_media_project(pm)
    vm = VersionManager(root)
    vid = root / "videos" / "scene_E1S01.mp4"
    old_bytes = b"old-historical-video-v1"
    vid.write_bytes(old_bytes)
    vm.add_version("videos", "E1S01", "v1", source_file=vid)
    v1_rel = vm.get_versions("videos", "E1S01")["versions"][0]["file"]

    new_bytes = b"current-video-v2"
    vid.write_bytes(new_bytes)
    vm.add_version("videos", "E1S01", "v2", source_file=vid)
    v2_rel = vm.get_versions("videos", "E1S01")["versions"][1]["file"]

    service = ProjectArchiveService(pm)
    snap_current = tmp_path / "snap_current"
    binary_reads.clear()
    service._capture_stable_visible_tree(root, snap_current, scope="current")
    assert root / v1_rel not in binary_reads
    assert not (snap_current / v1_rel).exists()
    assert (snap_current / v2_rel).is_file()

    snap_full = tmp_path / "snap_full"
    service._capture_stable_visible_tree(root, snap_full, scope="full")
    assert root / v1_rel in binary_reads
    assert (snap_full / v1_rel).is_file()
    assert (snap_full / v2_rel).is_file()


def test_repair_project_tree_builds_basename_index_lazily(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pm = ProjectManager(tmp_path / "projects")
    root = _create_media_project(pm)
    service = ProjectArchiveService(pm)
    calls = 0
    original_build = service._build_basename_index

    def _spy_build(project_dir: Path) -> dict[str, list[str]]:
        nonlocal calls
        calls += 1
        return original_build(project_dir)

    monkeypatch.setattr(service, "_build_basename_index", _spy_build)

    # Healthy project: zero fallback misses -> _build_basename_index never runs.
    service._repair_project_tree(root)
    assert calls == 0

    # Misplaced script path needing basename fallback -> built once and repairs path.
    project = pm.load_project("demo")
    project["episodes"][0]["script_file"] = "episode_1.json"
    nested = root / "nested"
    nested.mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "episode_1.json").rename(nested / "episode_1.json")
    pm.save_project("demo", project)

    diagnostics = service._repair_project_tree(root)
    assert calls == 1
    assert any(item.code == "script_file_repaired" for item in diagnostics.auto_fixed)
    repaired = json.loads((root / "project.json").read_text(encoding="utf-8"))
    assert repaired["episodes"][0]["script_file"] == "nested/episode_1.json"


def test_validate_project_tree_builds_reference_catalog_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pm = ProjectManager(tmp_path / "projects")
    root = _create_media_project(pm)
    calls = 0
    original_build = data_validator_mod.build_reference_catalog

    def _spy_catalog(project: dict) -> object:
        nonlocal calls
        calls += 1
        return original_build(project)

    monkeypatch.setattr(data_validator_mod, "build_reference_catalog", _spy_catalog)

    result = DataValidator(projects_dir=str(pm.projects_dir)).validate_project_tree(root)
    assert result.valid
    assert calls == 1
