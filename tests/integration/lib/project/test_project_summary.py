"""项目摘要投影：广度视图（项目列表、卡片、全局头）读到的集进度与产物计数。

断言的是投影的外部输出——各集进度、可用 / stale 计数、分集汇总，以及它与工作台
制作状态同用一份产物清单这件事，不断言内部调用顺序。两种产物口径各有一组：
``verified`` 与工作台逐件同数，``registered`` 只看登记与在场、不读产物内容。
"""

import json
import os
import shutil
from pathlib import Path
from typing import IO, Any

import pytest

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    LOCK_FILENAME,
    MANIFEST_FILENAME,
    ArtifactKey,
    ArtifactStatus,
    get_manifest_read_cache,
)
from lib.artifacts.version_manager import VersionManager
from lib.episode.episode_ledger import SOURCE_FINGERPRINTS_KEY, compute_source_fingerprints
from lib.episode.episode_sources import discover_sources
from lib.infra.content_digest import FileDigestCache, set_file_digest_cache
from lib.infra.json_io import atomic_write_json
from lib.project.project_manager import ProjectManager
from lib.project.project_summary import ProjectSummaryService
from lib.project.resource_paths import resource_relative_path
from lib.workflow.workflow_state import WorkflowStateService
from tests.integration.lib.artifacts.test_content_digest_currency import _age
from tests.integration.lib.content_read_support import observe_builtin_open
from tests.integration.lib.episode_media_support import complete_episode_media as _complete_episode_media
from tests.integration.lib.episode_media_support import create_edit_timeline as _create_edit_timeline
from tests.integration.lib.episode_media_support import make_project as _make_project
from tests.integration.lib.episode_media_support import register_produced_artifacts as _register_produced_artifacts
from tests.integration.lib.episode_media_support import valid_narration_segment as _valid_narration_segment
from tests.integration.lib.episode_media_support import write_artifact as _write_artifact
from tests.integration.lib.episode_media_support import write_episode_source as _write_episode_source
from tests.integration.lib.episode_media_support import write_registered_script as _write_registered_script
from tests.integration.lib.episode_media_support import write_source as _write_source
from tests.integration.lib.manifest_parse_support import count_manifest_parses


def _plan_one_episode(pm: ProjectManager, project_path: Path, source_text: str) -> None:
    def _plan(project: dict) -> None:
        project["episodes"] = [
            {"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"},
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))

    pm.update_project("demo", _plan)


def _write_script_plan(project_path: Path, episode: int = 1) -> None:
    draft_dir = project_path / "drafts" / f"episode_{episode}"
    draft_dir.mkdir(parents=True, exist_ok=True)
    _write_episode_source(project_path, episode)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": episode, "segments": []})


def _add_character_with_sheet(pm: ProjectManager, project_path: Path, name: str = "小明") -> str:
    sheet = f"characters/{name}.png"
    _write_artifact(project_path, sheet)

    def _write(project: dict) -> None:
        project.setdefault("characters", {})[name] = {"description": "主角", "character_sheet": sheet}

    pm.update_project("demo", _write)
    return sheet


def _episode_with_media(
    pm: ProjectManager,
    project_path: Path,
    source_text: str = "完整原文",
    *,
    edit_timeline: bool = True,
    characters: list[str] | None = None,
) -> None:
    """把项目推到「一集脚本已生成、分镜与视频齐备」的状态；``edit_timeline`` 时再按脚本新建一条剪辑时间线。"""

    _plan_one_episode(pm, project_path, source_text)
    _write_script_plan(project_path)
    generated_assets = _complete_episode_media(project_path)
    segment = _valid_narration_segment(generated_assets=generated_assets)
    if characters is not None:
        segment["characters_in_segment"] = characters
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [segment],
        },
    )
    _register_produced_artifacts(project_path)
    if edit_timeline:
        _create_edit_timeline(pm)


def _count_artifact_opens(monkeypatch: pytest.MonkeyPatch, project_path: Path) -> dict[str, int]:
    """在文件系统边界上记录：产物图被按路径打开（哈希）的次数、单个产物描述符上读到的最大字节数、
    产物清单与版本历史被打开的次数。"""

    counts = {"artifact_bytes": 0, "artifact_max_read": 0, "manifest_opens": 0, "versions_opens": 0}
    root = project_path.resolve()
    artifact_dirs = {root / "characters", root / "scenes", root / "props", root / "storyboards", root / "videos"}
    artifact_identities = {
        (stat.st_dev, stat.st_ino)
        for directory in (*artifact_dirs, root / "versions")
        if directory.is_dir()
        for file in directory.rglob("*")
        if file.is_file() and file.suffix != ".json"
        for stat in (file.stat(),)
    }
    artifact_fd_reads: dict[int, int] = {}

    def _under_artifact_dir(path: Path) -> bool:
        try:
            resolved = path.resolve()
        except OSError:
            return False
        return any(parent in artifact_dirs for parent in resolved.parents)

    original_open = Path.open
    original_read_bytes = Path.read_bytes
    original_os_open = os.open
    original_os_read = os.read
    original_os_close = os.close

    def _counted_path_open(self: Path, *args: Any, **kwargs: Any) -> IO[Any]:
        if _under_artifact_dir(self):
            counts["artifact_bytes"] += 1
        return original_open(self, *args, **kwargs)

    def _counted_read_bytes(self: Path) -> bytes:
        if _under_artifact_dir(self):
            counts["artifact_bytes"] += 1
        return original_read_bytes(self)

    def _counted_os_open(path: object, *args: object, **kwargs: object) -> int:
        if isinstance(path, (str, Path)) and Path(path).name == MANIFEST_FILENAME:
            counts["manifest_opens"] += 1
        fd = original_os_open(path, *args, **kwargs)
        stat = os.fstat(fd)
        if (stat.st_dev, stat.st_ino) in artifact_identities:
            artifact_fd_reads[fd] = 0
        return fd

    def _counted_os_read(fd: int, length: int, /) -> bytes:
        data = original_os_read(fd, length)
        if fd in artifact_fd_reads:
            artifact_fd_reads[fd] += len(data)
            counts["artifact_max_read"] = max(counts["artifact_max_read"], artifact_fd_reads[fd])
        return data

    def _counted_os_close(fd: int, /) -> None:
        artifact_fd_reads.pop(fd, None)
        original_os_close(fd)

    def _counted_builtin_open(file: Any, _stream: IO[Any]) -> None:
        if isinstance(file, (str, Path)) and Path(file).name == "versions.json":
            counts["versions_opens"] += 1

    monkeypatch.setattr(Path, "open", _counted_path_open)
    monkeypatch.setattr(Path, "read_bytes", _counted_read_bytes)
    monkeypatch.setattr(os, "open", _counted_os_open)
    monkeypatch.setattr(os, "read", _counted_os_read)
    monkeypatch.setattr(os, "close", _counted_os_close)
    observe_builtin_open(monkeypatch, _counted_builtin_open)
    return counts


def test_episode_counts_match_the_workbench_on_the_same_project(tmp_path: Path) -> None:
    """剧集卡读的每集计数与工作台读的产物清单是同一份数字。

    剧集卡拿 ``get_project_summary``、工作台拿 ``get_status``：同一个项目上两处必须给出
    相同的可用数与 stale 数，否则用户在侧栏与画布之间会看到互相矛盾的进度。
    """

    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)
    _episode_with_media(pm, project_path, source_text)
    service = ProjectSummaryService(pm)

    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["segments"][0]["image_prompt"] = "改过的画面描述"
    atomic_write_json(script_path, script)

    episode = service.get_project_summary("demo").episodes[0]
    status = WorkflowStateService(pm).get_status("demo", episode=1)

    for label, count in (("storyboards", episode.storyboards), ("videos", episode.videos)):
        workbench = status.artifacts[label]
        assert count.stale == len(workbench["stale_ids"]), label
        assert count.available == len(workbench["current_ids"]) + len(workbench["stale_ids"]), label
        assert count.total == (
            len(workbench["current_ids"]) + len(workbench["stale_ids"]) + len(workbench["missing_ids"])
        ), label

    assert episode.storyboards.stale == 1
    assert episode.storyboards.available == 1


def test_registered_currency_still_requires_registration_and_presence(tmp_path: Path) -> None:
    """列表口径仍以清单为准：落盘未登记不算可用，登记后删掉文件也不算。"""

    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)
    _episode_with_media(pm, project_path, source_text)
    service = ProjectSummaryService(pm)
    assert service.get_project_summary("demo", currency="registered").episodes_summary.completed == 1

    _add_character_with_sheet(pm, project_path, name="小红")
    (project_path / resource_relative_path("videos", "E1S01")).unlink()

    summary = service.get_project_summary("demo", currency="registered")

    assert summary.assets["character"].model_dump() == {"total": 1, "available": 0, "stale": 0}
    episode = summary.episodes[0]
    assert (episode.videos.total, episode.videos.available) == (1, 0)
    assert episode.status == "in_production"
    assert summary.episodes_summary.completed == 0


def test_registered_currency_never_reads_artifact_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """列出 N 个项目不该哈希 N 个项目的图：列表口径不按路径打开任何产物、单个产物描述符上
    最多读一个字节（在场探针），清单每项目只读一次。

    ``verified`` 口径在同一夹具上会整读产物内容，用来证明夹具有区分力；它逐件比对时清单
    仍至多整份解析一次。
    """

    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)
    _add_character_with_sheet(pm, project_path)
    _episode_with_media(pm, project_path, source_text)
    service = ProjectSummaryService(pm)

    get_manifest_read_cache().clear()
    verified_counts = _count_artifact_opens(monkeypatch, project_path)
    verified_parses = count_manifest_parses(monkeypatch)
    verified = service.get_project_summary("demo", currency="verified")
    monkeypatch.undo()

    registered_counts = _count_artifact_opens(monkeypatch, project_path)
    registered = service.get_project_summary("demo", currency="registered")

    assert verified.episodes_summary.completed == registered.episodes_summary.completed == 1
    assert verified_counts["artifact_bytes"] > 0
    assert verified_parses["parses"] == 1
    assert registered_counts["artifact_bytes"] == 0
    assert registered_counts["artifact_max_read"] <= 1
    assert registered_counts["manifest_opens"] == 1


def _episode_with_storyboards(pm: ProjectManager, project_path: Path, count: int) -> None:
    """一集 ``count`` 个分镜，分镜图与视频齐备并补录进清单。"""

    source_text = "完整原文"
    _write_source(pm, project_path, source_text)
    _plan_one_episode(pm, project_path, source_text)
    _write_script_plan(project_path)
    segments = [
        _valid_narration_segment(
            segment_id=resource_id, generated_assets=_complete_episode_media(project_path, resource_id)
        )
        for resource_id in (f"E1S{index:02d}" for index in range(1, count + 1))
    ]
    _write_registered_script(
        project_path,
        {"episode": 1, "title": "第一集", "content_mode": "narration", "segments": segments},
    )
    _register_produced_artifacts(project_path)


@pytest.mark.parametrize("lock_file", [True, False], ids=("locked-read", "lockless-read"))
def test_verified_manifest_parses_do_not_grow_with_the_artifact_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock_file: bool
) -> None:
    """完整口径逐件比对产物，但清单整份解析的次数与产物件数无关：分镜数翻倍，解析次数不变。

    读取不拿清单锁；写入方建过锁文件的项目与从未建锁的项目都要成立。
    """

    parses: dict[int, int] = {}
    for count in (4, 8):
        pm, project_path = _make_project(tmp_path / f"storyboards-{count}", "narration")
        _episode_with_storyboards(pm, project_path, count)
        lock_path = project_path / LOCK_FILENAME
        if not lock_file:
            lock_path.unlink()

        get_manifest_read_cache().clear()
        counts = _count_artifact_opens(monkeypatch, project_path)
        manifest_parses = count_manifest_parses(monkeypatch)
        summary = ProjectSummaryService(pm).get_project_summary("demo", currency="verified")
        monkeypatch.undo()

        episode = summary.episodes[0]
        assert (episode.videos.total, episode.videos.available) == (count, count)
        assert counts["artifact_bytes"] > 0
        assert lock_path.exists() is lock_file
        parses[count] = manifest_parses["parses"]

    assert parses[8] == parses[4] == 1


@pytest.mark.parametrize(
    ("swap", "expected"),
    [("removed", ArtifactStatus.MISSING), ("symlinked", ArtifactStatus.BLOCKED)],
)
def test_video_swapped_after_admission_is_judged_by_the_newer_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: str, expected: ArtifactStatus
) -> None:
    """准入看到正式视频之后、完整比对之前，文件被删或换成指向项目外的符号链接：按完整比对读到的
    新观察判 MISSING 或 BLOCKED，不沿用准入时的观察判成 STALE。

    项目外的文件是正式文件的副本：证明若跟随了链接，指纹会对上并判成 CURRENT。
    """

    pm, project_path = _make_project(tmp_path, "narration")
    _episode_with_storyboards(pm, project_path, 1)
    key = ArtifactKey.episode_video(1, "E1S01")
    video_path = resource_relative_path("videos", "E1S01")
    os.utime(project_path / MANIFEST_FILENAME, ns=(0, 0))
    outside = tmp_path / "outside.mp4"
    shutil.copyfile(project_path / video_path, outside)
    formal = project_path / video_path
    original_open = os.open
    original_close = os.close
    first_video_fd: int | None = None
    swapped = False

    def _observe_open(target: Any, *args: Any, **kwargs: Any) -> int:
        nonlocal first_video_fd
        fd = original_open(target, *args, **kwargs)
        if first_video_fd is None and not swapped and Path(os.fsdecode(target)).name == formal.name:
            first_video_fd = fd
        return fd

    def _close_then_swap(fd: int) -> None:
        nonlocal first_video_fd, swapped
        original_close(fd)
        if fd == first_video_fd and not swapped:
            first_video_fd = None
            swapped = True
            formal.unlink()
            if swap == "symlinked":
                formal.symlink_to(outside)

    resolver = ArtifactCurrencyResolver(project_path)
    monkeypatch.setattr(os, "open", _observe_open)
    monkeypatch.setattr(os, "close", _close_then_swap)

    assert resolver.compare(key, artifact_path=video_path).status is expected
    assert swapped


def _registered_video_files(pm: ProjectManager, project_path: Path) -> tuple[Path, Path]:
    """一集一个视频的项目，返回正式视频与它选中版本的快照。

    两者的 mtime 都拨到很久以前再重新登记：登记的内容事实早于清单文件自身的修改时间，不在粗粒度
    时间戳的 racy 窗口里。
    """

    source_text = "完整原文"
    _write_source(pm, project_path, source_text)
    _episode_with_media(pm, project_path, source_text)
    pm.update_project("demo", lambda project: project["episodes"][0].update(title="第一集"))
    video = project_path / resource_relative_path("videos", "E1S01")
    versions = VersionManager(project_path).get_versions("videos", "E1S01")
    record = next(item for item in versions["versions"] if item["version"] == versions["current_version"])
    snapshot = project_path / record["file"]
    _age(video)
    _age(snapshot)
    _register_produced_artifacts(project_path)
    return video, snapshot


def _video_counts(pm: ProjectManager, name: str = "demo") -> dict[str, int]:
    return ProjectSummaryService(pm).get_project_summary(name).episodes[0].videos.model_dump()


def test_a_same_size_rewrite_within_the_manifest_timestamp_is_still_caught(tmp_path: Path) -> None:
    """mtime 不早于清单自身的 mtime 时，同一时间戳下的改写可能 stat 全同：退化为完整比对，照样判 stale。"""

    pm, project_path = _make_project(tmp_path, "narration")
    video, _snapshot = _registered_video_files(pm, project_path)
    recorded = video.stat()
    set_file_digest_cache(FileDigestCache())
    os.utime(project_path / MANIFEST_FILENAME, ns=(recorded.st_atime_ns, recorded.st_mtime_ns))

    video.write_bytes(b"X" * recorded.st_size)
    os.utime(video, ns=(recorded.st_atime_ns, recorded.st_mtime_ns))

    assert _video_counts(pm) == {"total": 1, "available": 1, "stale": 1}
