"""分集规划全量重置的行为测试（真实文件系统，不触 LLM）。

只断言对外行为：账本状态、文件去向、二段确认出口与错误路径。
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactKey,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
)
from lib.episode.episode_ledger import (
    SOURCE_FINGERPRINTS_KEY,
    discover_episode_files,
)
from lib.episode.episode_reset import (
    EpisodeResetConflictError,
    EpisodeResetError,
    EpisodeResetResult,
    ResetConfirmationRequired,
    reset_episode_planning,
)
from lib.episode.episode_sources import discover_sources, planning_start

SOURCE = "第一章 山村少年。李恒在山村长大。第二章 下山。李恒辞别师父。第三章 风波。少女身份成谜。"


def _write_project(
    tmp_path: Path,
    *,
    episodes: list | None = None,
    extra: dict | None = None,
    source_text: str = SOURCE,
) -> Path:
    project_dir = tmp_path / "projects" / "demo-proj"
    (project_dir / "source").mkdir(parents=True)
    project = {
        "schema_version": 22,
        "title": "测试项目",
        "content_mode": "narration",
        "generation_mode": "storyboard",
        "style": "国漫",
        "characters": {},
        "scenes": {},
        "props": {},
        "episodes": episodes or [],
        "whole_source_files": [{"source_file": "source/novel.txt"}],
    }
    if extra:
        project.update(extra)
    (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    (project_dir / "source" / "novel.txt").write_text(source_text, encoding="utf-8")
    return project_dir


def _load_project(project_dir: Path) -> dict:
    return json.loads((project_dir / "project.json").read_text(encoding="utf-8"))


def _planning_start(project_dir: Path) -> tuple[str, int] | None:
    """由账本推导的接续规划起点。"""
    project = _load_project(project_dir)
    return planning_start(project, discover_sources(project_dir, project))


def _entry(num: int, *, source_range: dict | None, status: str = "planned") -> dict:
    return {
        "episode": num,
        "title": f"第 {num} 集",
        "script_file": f"scripts/episode_{num}.json",
        "source_range": source_range,
        "ledger_status": status,
        "source_origin": "whole_source",
    }


def _write_script(project_dir: Path, num: int) -> Path:
    scripts = project_dir / "scripts"
    scripts.mkdir(exist_ok=True)
    path = scripts / f"episode_{num}.json"
    path.write_text("{}", encoding="utf-8")
    return path


def _write_claimed_artifact(
    project_dir: Path,
    adapter: ProjectArtifactManifestAdapter,
    key: ArtifactKey,
    relative_path: str,
    *,
    digest_byte: str,
) -> None:
    path = project_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(relative_path.encode("utf-8"))
    adapter.put_entry(
        key,
        ArtifactManifestEntry(
            artifact_path=relative_path,
            basis_digest=f"sha256-v1:{digest_byte * 64}",
        ),
    )


def test_reset_on_corrupted_ledger_clears_everything(tmp_path: Path) -> None:
    """cursor 越界 + 条目坐标越界 + 账本与磁盘不一致：全量重置仍成功，随后可从头规划。"""
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 99999}),
            _entry(2, source_range={"source_file": "source/gone.txt", "start": 500, "end": 900}),
        ],
    )
    (project_dir / "source" / "episode_1.txt").write_text("旧内容", encoding="utf-8")

    result = reset_episode_planning(project_dir)

    assert isinstance(result, EpisodeResetResult)
    assert result.removed_episodes == [1, 2]
    project = _load_project(project_dir)
    assert project["episodes"] == []
    assert _planning_start(project_dir) == ("source/novel.txt", 0)


def test_full_reset_succeeds_with_an_unreadable_artifact_manifest_and_leaves_it_alone(tmp_path: Path) -> None:
    project_dir = _write_project(
        tmp_path,
        episodes=[_entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10})],
        extra={"schema_version": 22},
    )
    derived = project_dir / "source" / "episode_1.txt"
    derived.write_text(SOURCE[:10], encoding="utf-8")
    manifest = project_dir / MANIFEST_FILENAME
    manifest.write_bytes(b"{not-json")

    result = reset_episode_planning(project_dir)

    assert isinstance(result, EpisodeResetResult)
    assert _load_project(project_dir)["episodes"] == []
    assert not derived.exists()
    assert manifest.read_bytes() == b"{not-json"


def test_derived_files_deleted_and_legacy_files_archived(tmp_path: Path) -> None:
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10}),
            _entry(2, source_range=None),
        ],
    )
    derived = project_dir / "source" / "episode_1.txt"
    derived.write_text(SOURCE[:10], encoding="utf-8")
    legacy = project_dir / "source" / "episode_2.txt"
    legacy.write_text("老项目手工内容", encoding="utf-8")

    result = reset_episode_planning(project_dir)

    assert isinstance(result, EpisodeResetResult)
    assert not derived.exists()
    assert result.deleted_files == ["source/episode_1.txt"]
    assert not legacy.exists()
    archived = project_dir / "source" / "_episode_2.txt.bak"
    assert archived.read_text(encoding="utf-8") == "老项目手工内容"
    assert result.archived_files == [("source/episode_2.txt", "source/_episode_2.txt.bak")]


def test_archive_does_not_overwrite_existing_backup(tmp_path: Path) -> None:
    """重复重置不覆盖上一次的留底：同名时追加序号。"""
    project_dir = _write_project(
        tmp_path,
        episodes=[_entry(2, source_range=None)],
    )
    (project_dir / "source" / "_episode_2.txt.bak").write_text("上一次的留底", encoding="utf-8")
    (project_dir / "source" / "episode_2.txt").write_text("这一次的内容", encoding="utf-8")

    reset_episode_planning(project_dir)

    assert (project_dir / "source" / "_episode_2.txt.bak").read_text(encoding="utf-8") == "上一次的留底"
    assert (project_dir / "source" / "_episode_2.txt.1.bak").read_text(encoding="utf-8") == "这一次的内容"


def test_file_failure_aborts_and_leaves_ledger_intact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """文件处置失败硬失败：账本写回随之回滚，避免留下「账本已空但残留文件会被重新认领」的中间态。"""
    project_dir = _write_project(
        tmp_path,
        episodes=[_entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10})],
    )
    (project_dir / "source" / "episode_1.txt").write_text(SOURCE[:10], encoding="utf-8")
    before = _load_project(project_dir)

    def _boom(self: Path, missing_ok: bool = False) -> None:
        raise OSError("device busy")

    monkeypatch.setattr(Path, "unlink", _boom)

    with pytest.raises(EpisodeResetError, match="派生集文件删除失败"):
        reset_episode_planning(project_dir)

    assert _load_project(project_dir) == before


def test_conflict_when_new_consumed_episode_appears_during_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锁内复扫发现确认清单之外的新消费集时拒绝提交、账本不被改动：这是防止「确认时看到的
    清单」与「实际提交时的账本状态」不一致的关键安全网，在锁内重读 project.json 时并发写入
    scripts/episode_1.json 模拟该竞态窗口。"""
    import builtins

    project_dir = _write_project(
        tmp_path,
        episodes=[
            {
                "episode": 1,
                "title": "第 1 集",
                "script_file": "scripts/episode_1.json",
                "source_origin": "whole_source",
                "source_range": {"source_file": "source/novel.txt", "start": 0, "end": 10},
                "ledger_status": "planned",
            }
        ],
    )
    project_file = project_dir / "project.json"
    before = _load_project(project_dir)
    real_open = builtins.open
    project_reads = 0

    def _open_with_concurrent_script(file: Any, mode: str = "r", *args: Any, **kwargs: Any):
        nonlocal project_reads
        if Path(str(file)) == project_file and "r" in mode:
            project_reads += 1
            if project_reads == 2:
                script_file = project_dir / "scripts" / "episode_1.json"
                script_file.parent.mkdir(parents=True, exist_ok=True)
                script_file.write_text("{}", encoding="utf-8")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _open_with_concurrent_script)

    with pytest.raises(EpisodeResetConflictError):
        reset_episode_planning(project_dir)

    assert project_reads >= 2
    assert _load_project(project_dir) == before


def test_consumed_requires_confirmation_and_writes_nothing(tmp_path: Path) -> None:
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10}, status="consumed"),
            _entry(2, source_range={"source_file": "source/novel.txt", "start": 10, "end": 20}),
        ],
    )
    derived = project_dir / "source" / "episode_1.txt"
    derived.write_text("已消费集", encoding="utf-8")
    before = _load_project(project_dir)

    result = reset_episode_planning(project_dir)

    assert isinstance(result, ResetConfirmationRequired)
    assert result.consumed_episodes == [1]
    assert _load_project(project_dir) == before
    assert derived.exists()


def test_confirmed_reset_keeps_downstream_products(tmp_path: Path) -> None:
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10}, status="consumed"),
        ],
    )
    script = _write_script(project_dir, 1)
    drafts = project_dir / "drafts" / "episode_1"
    drafts.mkdir(parents=True)
    script_plan = drafts / "script_plan_segments.json"
    script_plan.write_text("{}", encoding="utf-8")

    result = reset_episode_planning(project_dir, confirm_consumed=True)

    assert isinstance(result, EpisodeResetResult)
    assert result.consumed_episodes == [1]
    assert result.retired_episodes == [1]
    assert result.removed_episodes == []
    assert script.is_file()
    assert script_plan.is_file()
    [entry] = _load_project(project_dir)["episodes"]
    assert (entry["episode"], entry["source_origin"], entry["ledger_status"]) == (1, "none", "stale")
    assert "source_range" not in entry
    assert _planning_start(project_dir) == ("source/novel.txt", 0)


def test_reset_rejects_symlinked_source_dir(tmp_path: Path) -> None:
    """source/ 是指向项目外目录的符号链接时拒绝处置，避免删除/改名外部目录中的文件。"""
    project_dir = _write_project(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "episode_1.txt").write_text("外部文件", encoding="utf-8")
    source_dir = project_dir / "source"
    shutil.rmtree(source_dir)
    source_dir.symlink_to(outside, target_is_directory=True)
    before = _load_project(project_dir)

    with pytest.raises(EpisodeResetError, match="符号链接"):
        reset_episode_planning(project_dir)

    assert (outside / "episode_1.txt").exists()
    assert _load_project(project_dir) == before


def test_reset_only_processes_canonical_episode_files_and_preserves_unproven_bytes(tmp_path: Path) -> None:
    """重置只按规范路径 source/episode_N.txt 逐文件核验：字节匹配切片的删除，不匹配的留底（ADR 0125、0138）。"""
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10}),
            _entry(2, source_range={"source_file": "source/novel.txt", "start": 10, "end": 20}),
        ],
    )
    ep1 = project_dir / "source" / "episode_1.txt"
    ep1.write_text(SOURCE[:10], encoding="utf-8")
    ep2 = project_dir / "source" / "episode_2.txt"
    ep2.write_bytes(b"edited-by-user")

    result = reset_episode_planning(project_dir)

    assert isinstance(result, EpisodeResetResult)
    assert not ep1.exists()
    assert not ep2.exists()
    assert result.deleted_files == ["source/episode_1.txt"]
    assert result.archived_files == [("source/episode_2.txt", "source/_episode_2.txt.bak")]
    assert (project_dir / result.archived_files[0][1]).read_bytes() == b"edited-by-user"
    assert discover_episode_files(project_dir) == {}


def test_partial_reset_boundary_follows_ledger_order_not_episode_ids(tmp_path: Path) -> None:
    """账本顺序即播出顺序：集 ID 不连续、不升序时，保留段是账本里目标集之前的条目。"""
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(7, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10}),
            _entry(2, source_range={"source_file": "source/novel.txt", "start": 10, "end": 20}),
            _entry(5, source_range={"source_file": "source/novel.txt", "start": 20, "end": 30}),
        ],
    )

    result = reset_episode_planning(project_dir, episode_id=2)

    assert isinstance(result, EpisodeResetResult)
    assert sorted(result.removed_episodes) == [2, 5]
    project = _load_project(project_dir)
    assert [e["episode"] for e in project["episodes"]] == [7]
    assert _planning_start(project_dir) == ("source/novel.txt", 10)


@pytest.mark.parametrize(
    "bad_range",
    [None, {"source_file": "source/novel.txt", "start": "0", "end": 10}],
    ids=["missing", "structurally_incomplete"],
)
def test_partial_reset_rejects_untrusted_retain_boundary_source_range(tmp_path: Path, bad_range: dict | None) -> None:
    """保留段缺乏可信位置记录（None 或字段非法）时无法确定重置后的规划起点，拒绝且不改动账本。"""
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range=bad_range),
            _entry(2, source_range={"source_file": "source/novel.txt", "start": 10, "end": 20}),
        ],
    )
    before = _load_project(project_dir)

    with pytest.raises(EpisodeResetError, match="没有带可信原文范围记录"):
        reset_episode_planning(project_dir, episode_id=2)

    assert _load_project(project_dir) == before


def test_partial_reset_rejects_on_fingerprint_mismatch(tmp_path: Path) -> None:
    """已记录的源文指纹与当前源文不一致时拒绝，账本与文件均不被改动。"""
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10}),
            _entry(2, source_range={"source_file": "source/novel.txt", "start": 10, "end": 20}),
        ],
        extra={SOURCE_FINGERPRINTS_KEY: {"source/novel.txt": "0" * 64}},
    )
    before = _load_project(project_dir)

    with pytest.raises(EpisodeResetError, match="已被修改或移除"):
        reset_episode_planning(project_dir, episode_id=2)

    assert _load_project(project_dir) == before


def test_partial_reset_rejects_overlapping_retained_ranges(tmp_path: Path) -> None:
    """保留段按播出顺序相邻的两个切出集原文范围重叠或倒退时拒绝：账本已损坏，退回后的
    游标与真实已消费范围脱节。"""
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 20}),
            _entry(2, source_range={"source_file": "source/novel.txt", "start": 10, "end": 30}),
            _entry(3, source_range={"source_file": "source/novel.txt", "start": 30, "end": 40}),
        ],
    )
    before = _load_project(project_dir)

    with pytest.raises(EpisodeResetError, match="重叠或倒退"):
        reset_episode_planning(project_dir, episode_id=3)

    assert _load_project(project_dir) == before


def test_partial_reset_keeps_every_artifact_claim(tmp_path: Path) -> None:
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10}),
            _entry(
                2,
                source_range={"source_file": "source/novel.txt", "start": 10, "end": 20},
                status="consumed",
            ),
        ],
        extra={"schema_version": 22},
    )
    (project_dir / "source" / "episode_1.txt").write_text(SOURCE[:10], encoding="utf-8")
    (project_dir / "source" / "episode_2.txt").write_text(SOURCE[10:20], encoding="utf-8")
    _write_script(project_dir, 1)
    _write_script(project_dir, 2)
    adapter = ProjectArtifactManifestAdapter(project_dir)
    retained_key = ArtifactKey.episode_script_plan(1)
    _write_claimed_artifact(
        project_dir,
        adapter,
        retained_key,
        "drafts/episode_1/script_plan_segments.json",
        digest_byte="1",
    )
    removed: dict[ArtifactKey, str] = {
        ArtifactKey.episode_script_plan(2): "drafts/episode_2/script_plan_segments.json",
        ArtifactKey.episode_script(2): "scripts/episode_2.json",
        ArtifactKey.episode_grid(2, "grid_000000000002"): "grids/grid_000000000002.png",
        ArtifactKey.episode_script_plan(3): "drafts/episode_3/script_plan_segments.json",
    }
    for index, key in enumerate(ArtifactKey.episode_resource_artifacts(2, "E2S01"), start=3):
        removed[key] = f"retained-media/episode-2-{index}.bin"
    for index, (key, relative_path) in enumerate(removed.items(), start=2):
        if not (project_dir / relative_path).exists():
            _write_claimed_artifact(
                project_dir,
                adapter,
                key,
                relative_path,
                digest_byte=hex(index)[-1],
            )
        else:
            adapter.put_entry(
                key,
                ArtifactManifestEntry(
                    artifact_path=relative_path,
                    basis_digest=f"sha256-v1:{hex(index)[-1] * 64}",
                ),
            )

    before = adapter.snapshot_entries()

    result = reset_episode_planning(project_dir, episode_id=2, confirm_consumed=True)

    assert isinstance(result, EpisodeResetResult)
    assert adapter.snapshot_entries() == before
    assert retained_key in before
    assert set(removed) <= set(before)
    assert all((project_dir / relative_path).is_file() for relative_path in removed.values())


def test_a_failed_file_step_restores_reset_project_and_claims_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(
                1,
                source_range={"source_file": "source/novel.txt", "start": 0, "end": 10},
                status="consumed",
            )
        ],
        extra={"schema_version": 22},
    )
    derived = project_dir / "source" / "episode_1.txt"
    derived.write_text(SOURCE[:10], encoding="utf-8")
    remaining = project_dir / "source" / "_remaining.txt"
    remaining.write_text("未规划余文", encoding="utf-8")
    _write_script(project_dir, 1)
    adapter = ProjectArtifactManifestAdapter(project_dir)
    _write_claimed_artifact(
        project_dir,
        adapter,
        ArtifactKey.episode_script_plan(1),
        "drafts/episode_1/script_plan_segments.json",
        digest_byte="a",
    )
    project_before = (project_dir / "project.json").read_bytes()
    manifest_before = (project_dir / MANIFEST_FILENAME).read_bytes()
    derived_before = derived.read_bytes()
    remaining_before = remaining.read_bytes()

    def _fail_snapshots(*_args, **_kwargs):
        raise RuntimeError("snapshot unavailable")

    monkeypatch.setattr("lib.episode.episode_reset.sync_source_snapshots", _fail_snapshots)

    with pytest.raises(RuntimeError, match="snapshot unavailable"):
        reset_episode_planning(project_dir, confirm_consumed=True)

    assert (project_dir / "project.json").read_bytes() == project_before
    assert (project_dir / MANIFEST_FILENAME).read_bytes() == manifest_before
    assert derived.read_bytes() == derived_before
    assert remaining.read_bytes() == remaining_before


def test_a_failed_file_step_restores_symlinked_episode_entry_without_touching_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(
                1,
                source_range={"source_file": "source/novel.txt", "start": 0, "end": 10},
                status="consumed",
            )
        ],
        extra={"schema_version": 22},
    )
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"outside")
    derived = project_dir / "source" / "episode_1.txt"
    derived.symlink_to(outside)
    _write_script(project_dir, 1)
    adapter = ProjectArtifactManifestAdapter(project_dir)
    _write_claimed_artifact(
        project_dir,
        adapter,
        ArtifactKey.episode_script_plan(1),
        "drafts/episode_1/script_plan_segments.json",
        digest_byte="b",
    )

    def _fail_snapshots(*_args, **_kwargs):
        raise RuntimeError("snapshot unavailable")

    monkeypatch.setattr("lib.episode.episode_reset.sync_source_snapshots", _fail_snapshots)

    with pytest.raises(RuntimeError, match="snapshot unavailable"):
        reset_episode_planning(project_dir, confirm_consumed=True)

    assert derived.is_symlink()
    assert derived.readlink() == outside
    assert outside.read_bytes() == b"outside"


def test_partial_reset_keeps_the_snapshot_of_a_file_changed_outside(tmp_path: Path) -> None:
    project_dir = _write_project(
        tmp_path,
        episodes=[
            _entry(1, source_range={"source_file": "source/novel.txt", "start": 0, "end": 10}),
            _entry(2, source_range={"source_file": "source/novel.txt", "start": 10, "end": 20}),
        ],
    )
    snapshot = project_dir / "source" / "snapshots" / "novel.txt"
    snapshot.parent.mkdir()
    snapshot.write_text(SOURCE, encoding="utf-8")
    (project_dir / "source" / "novel.txt").write_text(SOURCE + "外部追加的一段。", encoding="utf-8")

    result = reset_episode_planning(project_dir, episode_id=2)

    assert isinstance(result, EpisodeResetResult)
    assert snapshot.read_text(encoding="utf-8") == SOURCE
