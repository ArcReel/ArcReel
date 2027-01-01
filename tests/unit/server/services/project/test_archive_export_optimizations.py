"""归档导出优化的回归测试：媒体 ZIP_STORED、单遍哈希、惰性 basename_index 与校验目录提升。"""

import json
import os
import shutil
from pathlib import Path

from lib.infra.content_digest import bind_file_digest_cache
from lib.project.project_manager import ProjectManager
from server.services.project.project_archive import ProjectArchiveService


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
