"""集管理的服务命令：新建、调序与删除，在真实的临时项目目录上只经公开命令验证账本与盘上文件。"""

import json
from pathlib import Path

import pytest

from lib.episode.episode_deletion import (
    EpisodeDeletionConfirmationRequired,
    EpisodeDeletionResult,
    delete_episode,
)
from lib.episode.episode_layout import build_episode_layout
from lib.episode.episode_management import (
    EpisodeManagementError,
    create_episode,
    move_episode,
)
from lib.episode.episode_sources import discover_sources, planning_start
from lib.project.project_manager import ProjectManager

A = "第一章。少年下山。遇见老人。第二章。城里起火。人群四散。第三章。夜雨。"
CH2 = A.index("第二章")
CH3 = A.index("第三章")


def _cut(episode: int, start: int, end: int, **fields) -> dict:
    return {
        "episode": episode,
        "title": f"集{episode}",
        "script_file": f"scripts/episode_{episode}.json",
        "source_origin": "whole_source",
        "source_range": {"source_file": "source/a.txt", "start": start, "end": end},
        "ledger_status": "planned",
        **fields,
    }


def _own(episode: int) -> dict:
    return {
        "episode": episode,
        "title": f"番外{episode}",
        "script_file": f"scripts/episode_{episode}.json",
        "source_origin": "own",
    }


def _none(episode: int) -> dict:
    return {"episode": episode, "title": "", "script_file": f"scripts/episode_{episode}.json", "source_origin": "none"}


def _project_dir(tmp_path: Path, episodes: list[dict], *, high_water: int | None = None) -> Path:
    project_dir = tmp_path / "projects" / "demo"
    (project_dir / "source").mkdir(parents=True)
    (project_dir / "source" / "a.txt").write_text(A, encoding="utf-8")
    project = {
        "schema_version": 22,
        "title": "测试项目",
        "content_mode": "narration",
        "generation_mode": "storyboard",
        "style": "国漫",
        "characters": {},
        "scenes": {},
        "props": {},
        "whole_source_files": [{"source_file": "source/a.txt"}],
        "episodes": episodes,
        "episode_id_high_water": high_water
        if high_water is not None
        else max([e["episode"] for e in episodes], default=0),
    }
    (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    for entry in episodes:
        source_range = entry.get("source_range")
        if source_range:
            text = A[source_range["start"] : source_range["end"]]
            (project_dir / "source" / f"episode_{entry['episode']}.txt").write_text(text, encoding="utf-8")
        elif entry.get("source_origin") == "own":
            (project_dir / "source" / f"episode_{entry['episode']}.txt").write_text("番外原文。", encoding="utf-8")
    return project_dir


def _pm(project_dir: Path) -> ProjectManager:
    return ProjectManager.for_project_dir(project_dir)


def _load(project_dir: Path) -> dict:
    return json.loads((project_dir / "project.json").read_text(encoding="utf-8"))


def _order(project_dir: Path) -> list[int]:
    return [entry["episode"] for entry in _load(project_dir)["episodes"]]


def _entry(project_dir: Path, episode: int) -> dict:
    return next(entry for entry in _load(project_dir)["episodes"] if entry["episode"] == episode)


class TestCreate:
    def test_new_episode_goes_to_the_end_by_default_with_a_fresh_id(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, 0, CH2), _own(2)], high_water=7)

        episode = create_episode(_pm(project_dir), "demo")

        assert episode == 8
        assert _order(project_dir) == [1, 2, 8]
        entry = _entry(project_dir, 8)
        assert entry["source_origin"] == "none"
        assert entry["title"] == ""
        assert not (project_dir / "source" / "episode_8.txt").exists()

    def test_unknown_anchor_is_rejected_without_writing(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_own(1)])
        before = _load(project_dir)

        with pytest.raises(EpisodeManagementError) as exc:
            create_episode(_pm(project_dir), "demo", after=9)

        assert exc.value.code == "episode_not_found"
        assert _load(project_dir) == before

    def test_ad_project_keeps_its_single_episode(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_none(1)])
        project = _load(project_dir)
        project["content_mode"] = "ad"
        (project_dir / "project.json").write_text(json.dumps(project), encoding="utf-8")
        before = _load(project_dir)

        with pytest.raises(EpisodeManagementError) as exc:
            create_episode(_pm(project_dir), "demo")

        assert exc.value.code == "ad_episode_locked"
        assert _load(project_dir) == before


class TestMove:
    def test_cut_episodes_cannot_break_source_order(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, 0, CH2), _cut(2, CH2, CH3), _own(3)])
        before = _load(project_dir)

        with pytest.raises(EpisodeManagementError) as exc:
            move_episode(_pm(project_dir), "demo", 1, after=2)

        assert exc.value.code == "cut_order_locked"
        assert _load(project_dir) == before


def _give_script(project_dir: Path, episode: int, *, storyboards: int = 0) -> None:
    (project_dir / "scripts").mkdir(exist_ok=True)
    (project_dir / "storyboards").mkdir(exist_ok=True)
    segments = []
    for index in range(1, storyboards + 1):
        segment_id = f"E{episode}S{index:02d}"
        image = f"storyboards/scene_{segment_id}.png"
        (project_dir / image).write_bytes(b"png")
        segments.append({"segment_id": segment_id, "generated_assets": {"storyboard_image": image}})
    script = {"episode": episode, "content_mode": "narration", "segments": segments}
    (project_dir / "scripts" / f"episode_{episode}.json").write_text(json.dumps(script), encoding="utf-8")


def _confirm_delete(project_dir: Path, episode: int):
    preview = delete_episode(_pm(project_dir), "demo", episode)
    assert isinstance(preview, EpisodeDeletionConfirmationRequired)
    return preview.impact, delete_episode(_pm(project_dir), "demo", episode, revision=preview.impact.revision)


class TestDelete:
    def test_deleting_the_last_cut_episode_moves_the_planning_start_back(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, 0, CH2), _cut(2, CH2, CH3)])

        impact, result = _confirm_delete(project_dir, 2)

        assert impact.recoverable is True
        assert isinstance(result, EpisodeDeletionResult)
        assert _order(project_dir) == [1]
        assert not (project_dir / "source" / "episode_2.txt").exists()
        project = _load(project_dir)
        assert project["episode_id_high_water"] == 2
        assert planning_start(project, discover_sources(project_dir, project)) == ("source/a.txt", CH2)

    def test_deleting_a_middle_cut_episode_leaves_a_gap(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, 0, CH2), _cut(2, CH2, CH3), _cut(3, CH3, len(A))])

        _confirm_delete(project_dir, 2)

        project = _load(project_dir)
        assert planning_start(project, discover_sources(project_dir, project)) == ("source/a.txt", len(A))
        gaps = [
            (segment.start, segment.end)
            for file in build_episode_layout(project_dir, project).files
            for segment in file.segments
            if segment.kind == "unsplit" and segment.gap
        ]
        assert gaps == [(CH2, CH3)]

    def test_a_stale_confirmation_writes_nothing(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_own(1), _own(2)])
        preview = delete_episode(_pm(project_dir), "demo", 2)
        assert isinstance(preview, EpisodeDeletionConfirmationRequired)
        _give_script(project_dir, 2, storyboards=1)
        before = _load(project_dir)

        again = delete_episode(_pm(project_dir), "demo", 2, revision=preview.impact.revision)

        assert isinstance(again, EpisodeDeletionConfirmationRequired)
        assert again.impact.storyboard_count == 1
        assert _load(project_dir) == before
        assert (project_dir / "scripts" / "episode_2.json").exists()

    def test_the_only_episode_of_an_ad_project_cannot_be_deleted(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_none(1)])
        project = _load(project_dir)
        project["content_mode"] = "ad"
        (project_dir / "project.json").write_text(json.dumps(project), encoding="utf-8")

        with pytest.raises(EpisodeManagementError) as exc:
            delete_episode(_pm(project_dir), "demo", 1)

        assert exc.value.code == "ad_episode_locked"
