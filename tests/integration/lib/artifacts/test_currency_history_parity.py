"""Compare canonical currency across both on-disk history formats."""

import json
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import (
    activate_artifact_target_state,
    assert_artifact_target_state_plan_unchanged,
)
from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactKind
from lib.artifacts.artifact_planner import TargetStatePlanner
from lib.artifacts.version_manager import VersionManager
from lib.final_cut.service import FinalCutService
from lib.project.asset_derivatives import derivative_artifact_key, derivative_sheet_relative_path
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService
from server.services.presentation.timeline_units import TimelineUnitMaterials
from tests.integration.server.services.presentation.timeline_render_support import edited_timeline, setup_project


def _make_v22_style_project(root: Path) -> Path:
    project_dir = root / "style-demo"
    for subdir in ("characters", "scripts", "source", "drafts/episode_1", "storyboards", "grids/episode_1", "versions"):
        (project_dir / subdir).mkdir(parents=True, exist_ok=True)
    (project_dir / "source/episode_1.txt").write_text("雨夜街角，阿离收伞。", encoding="utf-8")
    (project_dir / "characters/阿离.png").write_bytes(b"ali-sheet")
    (project_dir / "storyboards/scene_E1S01.png").write_bytes(b"e1s01-board")
    grid_id = "grid_123456789abc"
    grid_rel = f"grids/{grid_id}.png"
    (project_dir / grid_rel).write_bytes(b"grid-image")
    (project_dir / f"grids/{grid_id}.json").write_text(
        json.dumps(
            {
                "id": grid_id,
                "episode": 1,
                "script_file": "scripts/episode_1.json",
                "scene_ids": ["E1S01"],
                "grid_image_path": grid_rel,
                "rows": 1,
                "cols": 1,
                "cell_count": 1,
                "frame_chain": [
                    {
                        "index": 0,
                        "row": 0,
                        "col": 0,
                        "frame_type": "first",
                        "next_scene_id": "E1S01",
                        "image_path": "storyboards/scene_E1S01.png",
                    }
                ],
                "status": "completed",
                "prompt": "grid prompt",
                "provider": "ark",
                "model": "seedream",
                "grid_size": "1x1",
                "created_at": "2026-01-01T00:00:00Z",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (project_dir / "drafts/episode_1/script_plan_segments.json").write_text(
        json.dumps(
            {
                "episode": 1,
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "novel_text": "雨夜街角，阿离收伞。",
                        "duration_seconds": 4,
                        "characters_in_segment": ["阿离"],
                        "scenes": [],
                        "props": [],
                    }
                ],
                "new_assets": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (project_dir / "scripts/episode_1.json").write_text(
        json.dumps(
            {
                "episode": 1,
                "title": "第 1 集",
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "novel_text": "雨夜街角，阿离收伞。",
                        "duration_seconds": 4,
                        "characters_in_segment": ["阿离"],
                        "scenes": [],
                        "props": [],
                        "image_prompt": "雨夜街角，阿离收伞",
                        "video_prompt": {"action": "收伞"},
                        "generated_assets": {
                            "storyboard_image": "storyboards/scene_E1S01.png",
                            "status": "completed",
                        },
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (project_dir / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "title": "Style Demo",
                "content_mode": "narration",
                "generation_mode": "storyboard",
                "grid_storyboard": True,
                "style": "cinematic",
                "style_description": "雨夜霓虹",
                "characters": {"阿离": {"description": "少女", "character_sheet": "characters/阿离.png"}},
                "scenes": {},
                "props": {},
                "episodes": [{"episode": 1, "title": "第 1 集", "script_file": "scripts/episode_1.json"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (project_dir / "versions/versions.json").write_text("{}", encoding="utf-8")
    return project_dir


def _comparisons(project: Path):
    resolver = ArtifactCurrencyResolver(project)
    return {
        key: (resolver.compare(key, artifact_path=entry.artifact_path), resolver.resolve_basis(key))
        for key, entry in resolver.manifest_snapshot.entries.items()
    }


def _compare_formats(project: Path) -> set[ArtifactKey]:
    before = _comparisons(project)
    manager = VersionManager(project)
    records = json.loads(manager.versions_file.read_bytes())
    manager.versions_file.rename(manager.versions_file.with_suffix(".original"))
    manager.enable_sqlite_history(records)
    assert _comparisons(project) == before
    return set(before)


def test_visual_and_script_history_formats_agree(tmp_path: Path) -> None:
    project = _make_v22_style_project(tmp_path)
    metadata = project / "project.json"
    data = json.loads(metadata.read_bytes())
    sheet = derivative_sheet_relative_path("阿离", "冬装")
    data["characters"]["阿离"]["derivatives"] = {"冬装": {"description": "围巾", "character_sheet": sheet}}
    metadata.write_text(json.dumps(data), encoding="utf-8")
    (project / sheet).parent.mkdir(parents=True)
    (project / sheet).write_bytes(b"winter")
    activate_artifact_target_state(project, bump_schema=False)

    keys = _compare_formats(project)
    assert derivative_artifact_key("阿离", "冬装") in keys
    assert {key.kind for key in keys} >= {
        ArtifactKind.EPISODE_SCRIPT_PLAN,
        ArtifactKind.EPISODE_SCRIPT,
        ArtifactKind.ASSET_SHEET,
        ArtifactKind.EPISODE_GRID,
        ArtifactKind.EPISODE_STORYBOARD,
    }


async def test_rendered_media_history_formats_agree(tmp_path: Path) -> None:
    manager, project = setup_project(tmp_path)
    timeline = await edited_timeline(manager)
    await TimelineJianyingDraftService(manager).render("demo", timeline, narration="with_narration")
    await FinalCutService(manager, unit_materials=TimelineUnitMaterials(manager)).render(
        "demo", timeline, narration="with_narration", subtitles="no_subtitles"
    )

    keys = _compare_formats(project)
    assert {key.kind for key in keys} >= {
        ArtifactKind.EPISODE_VIDEO,
        ArtifactKind.EPISODE_AUDIO,
        ArtifactKind.EPISODE_PRESENTATION,
        ArtifactKind.EPISODE_SUBTITLE,
        ArtifactKind.EPISODE_FINAL_CUT,
        ArtifactKind.EPISODE_JIANYING_DRAFT,
    }


@pytest.mark.parametrize("use_alias", [False, True])
def test_preflight_detects_history_revision(tmp_path: Path, monkeypatch, use_alias: bool) -> None:
    project = _make_v22_style_project(tmp_path)
    manager = VersionManager(project)
    manager.versions_file.rename(manager.versions_file.with_suffix(".original"))
    manager.enable_sqlite_history()
    sheet = project / "characters" / "阿离.png"
    manager.add_version("characters", "阿离", "", sheet)
    manager.add_version("characters", "阿离", "", sheet)
    alias = tmp_path / "alias"
    if use_alias:
        try:
            alias.symlink_to(project, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            pytest.skip("Creating directory symlinks requires Windows symlink privileges")
    monkeypatch.chdir(tmp_path)
    relative = alias.relative_to(tmp_path) if use_alias else project.relative_to(tmp_path)
    plan = TargetStatePlanner(relative).plan()
    assert_artifact_target_state_plan_unchanged(relative, plan)
    manager.restore_version("characters", "阿离", 1, sheet)
    with pytest.raises(RuntimeError, match="dependency changed"):
        assert_artifact_target_state_plan_unchanged(relative, plan)
