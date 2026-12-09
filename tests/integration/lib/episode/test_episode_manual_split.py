"""手工切分的服务命令：在真实的临时项目目录上只经公开命令验证账本、集文件与确认出口。"""

import json
from pathlib import Path

import pytest

from lib.episode.episode_ledger import discover_episode_files
from lib.episode.episode_manual_split import (
    ManualSplitConfirmationRequired,
    ManualSplitError,
    ManualSplitImpact,
    ManualSplitResult,
    cut_unsplit_source,
    merge_with_next_episode,
    move_episode_boundary,
    split_episode,
)
from lib.episode.episode_reset import reset_episode_planning

A = "第一章。少年下山。遇见老人。第二章。城里起火。人群四散。第三章。夜雨。"
B = "第四章。重逢。第五章。离别。"
CH2 = A.index("第二章")
CH3 = A.index("第三章")
CH5 = B.index("第五章")


def _cut(episode: int, source_file: str, start: int, end: int, **fields) -> dict:
    return {
        "episode": episode,
        "title": f"集{episode}",
        "script_file": f"scripts/episode_{episode}.json",
        "source_origin": "whole_source",
        "source_range": {"source_file": f"source/{source_file}", "start": start, "end": end},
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


def _project_dir(tmp_path: Path, episodes: list[dict], **fields) -> Path:
    project_dir = tmp_path / "projects" / "demo"
    (project_dir / "source").mkdir(parents=True)
    (project_dir / "source" / "a.txt").write_text(A, encoding="utf-8")
    (project_dir / "source" / "b.txt").write_text(B, encoding="utf-8")
    project = {
        "schema_version": 22,
        "title": "测试项目",
        "content_mode": "narration",
        "generation_mode": "storyboard",
        "style": "国漫",
        "characters": {},
        "scenes": {},
        "props": {},
        "whole_source_files": [{"source_file": "source/a.txt"}, {"source_file": "source/b.txt"}],
        "episodes": episodes,
        "episode_id_high_water": max([e["episode"] for e in episodes], default=0),
        **fields,
    }
    (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    texts = {"a.txt": A, "b.txt": B}
    for entry in episodes:
        source_range = entry.get("source_range")
        if source_range:
            name = source_range["source_file"].removeprefix("source/")
            text = texts[name][source_range["start"] : source_range["end"]]
            (project_dir / "source" / f"episode_{entry['episode']}.txt").write_text(text, encoding="utf-8")
    return project_dir


def _load(project_dir: Path) -> dict:
    return json.loads((project_dir / "project.json").read_text(encoding="utf-8"))


def _order(project_dir: Path) -> list[int]:
    return [entry["episode"] for entry in _load(project_dir)["episodes"]]


def _entry(project_dir: Path, episode: int) -> dict:
    return next(entry for entry in _load(project_dir)["episodes"] if entry["episode"] == episode)


def _range(project_dir: Path, episode: int) -> tuple[str, int, int]:
    source_range = _entry(project_dir, episode)["source_range"]
    return source_range["source_file"], source_range["start"], source_range["end"]


def _episode_text(project_dir: Path, episode: int) -> str:
    return (project_dir / "source" / f"episode_{episode}.txt").read_text(encoding="utf-8")


def _give_products(project_dir: Path, *episodes: int) -> None:
    (project_dir / "scripts").mkdir(exist_ok=True)
    for episode in episodes:
        (project_dir / "scripts" / f"episode_{episode}.json").write_text("{}", encoding="utf-8")


class TestCut:
    def test_cut_in_a_later_file_continues_from_the_previous_cut_across_files(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, "a.txt", 0, CH2)])

        cut_unsplit_source(project_dir, source_file="source/b.txt", end=CH5)

        assert _order(project_dir) == [1, 2]
        assert _entry(project_dir, 2)["source_range"] == {
            "source_file": "source/a.txt",
            "start": CH2,
            "end_file": "source/b.txt",
            "end": CH5,
        }
        assert _episode_text(project_dir, 2) == A[CH2:] + B[:CH5]
        snapshots = project_dir / "source" / "snapshots"
        assert sorted(path.name for path in snapshots.iterdir()) == ["a.txt", "b.txt"]

    def test_cut_does_not_cross_a_source_kind_switch(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, "a.txt", 0, CH2)], content_mode="drama")
        project = _load(project_dir)
        project["whole_source_files"][1]["source_kind"] = "screenplay"
        (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

        cut_unsplit_source(project_dir, source_file="source/b.txt", end=CH5)

        assert _range(project_dir, 2) == ("source/b.txt", 0, CH5)

    def test_cut_ids_are_never_reused(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, "a.txt", 0, CH2)], episode_id_high_water=7)

        result = cut_unsplit_source(project_dir, source_file="source/a.txt", end=CH3)

        assert isinstance(result, ManualSplitResult)
        assert result.episode == 8


class TestMoveBoundary:
    def test_both_episodes_keep_their_ids_and_only_those_with_products_become_stale(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, "a.txt", 0, CH2), _own(2), _cut(3, "a.txt", CH2, CH3)])
        _give_products(project_dir, 3)
        at = A.index("城里")

        pending = move_episode_boundary(project_dir, 1, at=at)
        assert isinstance(pending, ManualSplitConfirmationRequired)
        assert pending.impact.restaled == [3]

        result = move_episode_boundary(project_dir, 1, at=at, confirm_episodes=[3])

        assert isinstance(result, ManualSplitResult)
        assert _order(project_dir) == [1, 2, 3]
        assert _range(project_dir, 1) == ("source/a.txt", 0, at)
        assert _range(project_dir, 3) == ("source/a.txt", at, CH3)
        assert _episode_text(project_dir, 3) == A[at:CH3]
        assert _entry(project_dir, 1)["ledger_status"] == "planned"
        assert _entry(project_dir, 3)["ledger_status"] == "stale"


class TestMerge:
    def test_next_episode_with_products_retires_to_the_end_and_episodes_between_stay(self, tmp_path: Path):
        project_dir = _project_dir(
            tmp_path,
            [_cut(1, "a.txt", 0, CH2), _own(2), _cut(3, "a.txt", CH2, CH3), _own(4)],
        )
        _give_products(project_dir, 3)

        pending = merge_with_next_episode(project_dir, 1)
        assert isinstance(pending, ManualSplitConfirmationRequired)
        assert pending.impact == ManualSplitImpact(retired=[3])

        result = merge_with_next_episode(project_dir, 1, confirm_episodes=[3])

        assert isinstance(result, ManualSplitResult)
        assert _order(project_dir) == [1, 2, 4, 3]
        assert _range(project_dir, 1) == ("source/a.txt", 0, CH3)
        assert _episode_text(project_dir, 1) == A[:CH3]
        retired = _entry(project_dir, 3)
        assert (retired["source_origin"], retired["ledger_status"]) == ("none", "stale")
        assert "source_range" not in retired
        assert not (project_dir / "source" / "episode_3.txt").exists()
        assert (project_dir / "scripts" / "episode_3.json").is_file()

    def test_next_episode_without_products_is_removed_and_its_id_is_not_reused(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, "a.txt", 0, CH2), _cut(2, "a.txt", CH2, CH3)])

        result = merge_with_next_episode(project_dir, 1)

        assert isinstance(result, ManualSplitResult)
        assert result.impact == ManualSplitImpact(removed=[2])
        assert _order(project_dir) == [1]
        assert not (project_dir / "source" / "episode_2.txt").exists()
        cut = cut_unsplit_source(project_dir, source_file="source/a.txt", end=len(A))
        assert isinstance(cut, ManualSplitResult)
        assert cut.episode == 3

    def test_next_episode_with_a_zero_padded_script_counts_as_having_products(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, "a.txt", 0, CH2), _cut(2, "a.txt", CH2, CH3)])
        (project_dir / "scripts").mkdir()
        (project_dir / "scripts" / "episode_02.json").write_text("{}", encoding="utf-8")

        pending = merge_with_next_episode(project_dir, 1)

        assert pending == ManualSplitConfirmationRequired(impact=ManualSplitImpact(retired=[2]))
        assert _order(project_dir) == [1, 2]

    def test_next_episode_of_another_source_kind_cannot_be_merged(self, tmp_path: Path):
        project_dir = _project_dir(
            tmp_path, [_cut(1, "a.txt", CH3, len(A)), _cut(2, "b.txt", 0, CH5)], content_mode="drama"
        )
        project = _load(project_dir)
        project["whole_source_files"][1]["source_kind"] = "screenplay"
        (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

        with pytest.raises(ManualSplitError) as excinfo:
            merge_with_next_episode(project_dir, 1)

        assert excinfo.value.code == "merge_across_kinds"


class TestAcrossFiles:
    def test_split_a_crossing_episode_in_its_later_file(self, tmp_path: Path):
        crossing = _cut(1, "a.txt", CH3, CH5)
        crossing["source_range"]["end_file"] = "source/b.txt"
        project_dir = _project_dir(tmp_path, [crossing])
        (project_dir / "source" / "episode_1.txt").write_text(A[CH3:] + B[:CH5], encoding="utf-8")

        result = split_episode(project_dir, 1, at=3, source_file="source/b.txt")

        assert isinstance(result, ManualSplitResult)
        assert _entry(project_dir, 1)["source_range"] == {
            "source_file": "source/a.txt",
            "start": CH3,
            "end_file": "source/b.txt",
            "end": 3,
        }
        assert _range(project_dir, 2) == ("source/b.txt", 3, CH5)
        assert _episode_text(project_dir, 1) == A[CH3:] + B[:3]

    def test_move_a_boundary_back_into_the_previous_file(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, "a.txt", 0, len(A)), _cut(2, "b.txt", 0, CH5)])

        move_episode_boundary(project_dir, 1, at=CH3, source_file="source/a.txt")

        assert _range(project_dir, 1) == ("source/a.txt", 0, CH3)
        assert _entry(project_dir, 2)["source_range"] == {
            "source_file": "source/a.txt",
            "start": CH3,
            "end_file": "source/b.txt",
            "end": CH5,
        }


class TestSourceChangedOutside:
    def test_cutting_another_file_keeps_the_snapshot_of_the_changed_file(self, tmp_path: Path):
        project_dir = _project_dir(tmp_path, [_cut(1, "a.txt", 0, CH2), _cut(2, "b.txt", 0, CH5)])
        (project_dir / "source" / "snapshots").mkdir()
        (project_dir / "source" / "snapshots" / "a.txt").write_text(A, encoding="utf-8")
        (project_dir / "source" / "snapshots" / "b.txt").write_text(B, encoding="utf-8")
        (project_dir / "source" / "a.txt").write_text("序章。" + A, encoding="utf-8")

        result = cut_unsplit_source(project_dir, source_file="source/b.txt", end=len(B), title="离别")

        assert isinstance(result, ManualSplitResult)
        assert (project_dir / "source" / "snapshots" / "a.txt").read_text(encoding="utf-8") == A


def test_cut_then_reset_preserves_unregistered_canonical_file(tmp_path: Path):
    project_dir = _project_dir(tmp_path, [])
    source = project_dir / "source"
    (source / "episode_1.txt").write_bytes(b"legacy")

    cut_unsplit_source(project_dir, source_file="source/a.txt", end=CH2)

    assert discover_episode_files(project_dir) == {1: source / "episode_1.txt"}
    assert _episode_text(project_dir, 1) == A[:CH2]
    reset_episode_planning(project_dir)
    assert not (source / "episode_1.txt").exists()
    assert (source / "_episode_1.txt.bak").read_bytes() == b"legacy"
