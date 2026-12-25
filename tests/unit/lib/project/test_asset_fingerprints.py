"""Unit tests for os.scandir-based compute_asset_fingerprints."""

import os
from pathlib import Path

from lib.project.asset_fingerprints import compute_asset_fingerprints


def test_compute_asset_fingerprints_scans_nested_and_skips_versions_and_dir_symlinks(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()

    # Root media files + non-media ignored
    (project / "style_reference.png").write_bytes(b"png")
    (project / "notes.txt").write_bytes(b"ignore")
    (project / "project.json").write_text("{}", encoding="utf-8")

    # Nested media including 3-level derivative path
    sb = project / "storyboards" / "E1S01.png"
    sb.parent.mkdir(parents=True)
    sb.write_bytes(b"sb")

    deriv = project / "characters" / "derivatives" / "Hero" / "Armor.png"
    deriv.parent.mkdir(parents=True)
    deriv.write_bytes(b"deriv")

    # versions/ at top level and nested level must be skipped
    top_ver = project / "versions" / "storyboards" / "old.png"
    top_ver.parent.mkdir(parents=True)
    top_ver.write_bytes(b"old")
    nested_ver = project / "storyboards" / "versions" / "old2.png"
    nested_ver.parent.mkdir(parents=True)
    nested_ver.write_bytes(b"old2")

    # Directory symlink must not be descended into
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.png").write_bytes(b"leak")
    os.symlink(outside, project / "storyboards" / "linked_dir")
    os.symlink(outside, project / "videos")

    # Symlink to a regular file inside a media subdir is followed (same as Path.is_file + stat)
    linked_file = project / "characters" / "linked_hero.png"
    os.symlink(outside / "leak.png", linked_file)

    fps = compute_asset_fingerprints(project)

    assert set(fps) == {
        "style_reference.png",
        "storyboards/E1S01.png",
        "characters/derivatives/Hero/Armor.png",
        "characters/linked_hero.png",
    }
    assert fps["storyboards/E1S01.png"] == sb.stat().st_mtime_ns
    assert fps["characters/derivatives/Hero/Armor.png"] == deriv.stat().st_mtime_ns
    assert fps["characters/linked_hero.png"] == (outside / "leak.png").stat().st_mtime_ns

    # Scoped paths filter still rejects versions and traversal
    scoped = compute_asset_fingerprints(
        project,
        paths={
            "storyboards/E1S01.png",
            "storyboards/versions/old2.png",
            "../outside/leak.png",
            "unknown/foo.png",
        },
    )
    assert list(scoped) == ["storyboards/E1S01.png"]
