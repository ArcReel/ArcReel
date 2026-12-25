"""ReferenceIndex._canonical：大小写别名、符号链接、缺失路径与 O(1) 缓存与 inode 索引。"""

import os
from pathlib import Path

import pytest

from lib.project.reference_index import FileRole, ReferenceIndex


def _is_case_insensitive_dir(directory: Path) -> bool:
    probe = directory / "_CaseProbe.txt"
    probe.write_text("x", encoding="utf-8")
    try:
        return (directory / "_caseprobe.txt").exists()
    finally:
        probe.unlink(missing_ok=True)


def test_canonical_handles_exact_symlinks_missing_and_non_dir_paths(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    (project_dir / "storyboards").mkdir(parents=True)
    (project_dir / "project.json").write_text("{}", encoding="utf-8")
    real_file = project_dir / "storyboards" / "Shot_01.png"
    real_file.write_bytes(b"png")
    valid_link = project_dir / "storyboards" / "link.png"
    valid_link.symlink_to(real_file)
    dangling_link = project_dir / "storyboards" / "dangling.png"
    dangling_link.symlink_to(project_dir / "storyboards" / "nowhere.png")

    index = ReferenceIndex.build(project_dir)

    assert index._canonical("storyboards/Shot_01.png") == "storyboards/Shot_01.png"
    assert index._canonical("./storyboards/Shot_01.png") == "storyboards/Shot_01.png"
    assert index._canonical("storyboards/link.png") == "storyboards/link.png"
    assert index._canonical("storyboards/dangling.png") == "storyboards/dangling.png"
    assert index._canonical("storyboards/missing.png") == "storyboards/missing.png"
    assert index._canonical("missing_dir/file.png") == "missing_dir/file.png"
    assert index._canonical("project.json/nested.png") == "project.json/nested.png"
    assert index._canonical("../escape.png") == "../escape.png"
    assert index._canonical("storyboards/" + "a" * 4096) == "storyboards/" + "a" * 4096
    # Missing paths must not trigger building the inode fallback index.
    assert project_dir / "storyboards" not in index._directory_inodes


def test_canonical_resolves_case_variants_in_o1_without_restatting_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _is_case_insensitive_dir(tmp_path):
        pytest.skip("Case-insensitive filesystem required for case-variant alias test")

    project_dir = tmp_path / "proj"
    shot_dir = project_dir / "storyboards"
    shot_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text("{}", encoding="utf-8")
    for i in range(50):
        (shot_dir / f"Shot_{i:03d}.png").write_bytes(b"x")
    (shot_dir / "Link_00.png").symlink_to(shot_dir / "Shot_000.png")

    index = ReferenceIndex.build(project_dir)

    inode_builds = 0
    original_build = index._get_directory_inodes

    def _spy_inodes(directory: Path) -> dict[tuple[int, int], str]:
        nonlocal inode_builds
        if directory not in index._directory_inodes:
            inode_builds += 1
        return original_build(directory)

    monkeypatch.setattr(index, "_get_directory_inodes", _spy_inodes)

    # Case-variant symlink still returns raw rel (never follows symlink).
    assert index._canonical("storyboards/link_00.PNG") == "storyboards/link_00.PNG"
    assert inode_builds == 0

    for i in range(50):
        assert index._canonical(f"storyboards/shot_{i:03d}.PNG") == f"storyboards/Shot_{i:03d}.png"
    # Inode index built exactly ONCE for storyboards/, not 50x!
    assert inode_builds == 1

    # Repeated calls hit _canonical_cache with zero os.lstat calls.
    lstat_calls = 0
    original_lstat = os.lstat

    def _spy_lstat(*args, **kwargs):
        nonlocal lstat_calls
        lstat_calls += 1
        return original_lstat(*args, **kwargs)

    monkeypatch.setattr(os, "lstat", _spy_lstat)
    for i in range(50):
        assert index._canonical(f"storyboards/shot_{i:03d}.PNG") == f"storyboards/Shot_{i:03d}.png"
    assert lstat_calls == 0


def test_zero_directory_entry_ids_preserve_case_variant_reference(tmp_path: Path, monkeypatch) -> None:
    asset = tmp_path / "Hero.png"
    asset.write_bytes(b"png")
    (tmp_path / "project.json").write_text('{"style_image":"hero.PNG"}')
    lstat = os.lstat
    with monkeypatch.context() as patch:
        patch.setattr(os.DirEntry, "stat", lambda *args, **kwargs: os.stat_result((0,) * 10))
        patch.setattr(os, "lstat", lambda path, **kw: lstat(asset if path == tmp_path / "hero.PNG" else path, **kw))
        index = ReferenceIndex.build(tmp_path)

    assert index.role_of(asset.name) == FileRole.REFERENCED
