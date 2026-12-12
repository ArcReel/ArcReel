"""内容摘要缓存对产物时效结论的影响：摘要仍是内容哈希，缓存只省重复的读。

断言的是外部结论（依赖资产设计图的产物判 stale / current）；只有「stat 不变时同一文件只哈希一次」
这条性能约定例外：在文件系统边界上按 inode 记录产物内容被整读的次数。
"""

import os
import shutil
import time
from pathlib import Path
from typing import IO, Any

import pytest

from lib.infra.content_digest import FileDigestCache, bind_file_digest_cache, set_file_digest_cache
from lib.infra.json_io import atomic_write_json
from lib.project.project_manager import ProjectManager
from lib.project.project_summary import ArtifactCount, ProjectSummaryService
from tests.integration.lib.content_read_support import observe_builtin_open, observe_os_fds
from tests.integration.lib.episode_media_support import make_project as _make_project
from tests.integration.lib.episode_media_support import register_produced_artifacts as _register_produced_artifacts
from tests.integration.lib.episode_media_support import valid_ad_shot as _valid_ad_shot
from tests.integration.lib.episode_media_support import write_artifact as _write_artifact

SHEET = "characters/Alice.png"
STORYBOARD = "storyboards/scene_E1S01.png"


@pytest.fixture(autouse=True)
def fresh_digest_cache():
    with bind_file_digest_cache():
        yield


def _age(path: Path, *, seconds: int = 3600) -> None:
    """把 mtime 拨到足够久以前：刚写的文件不入摘要缓存，要观察缓存行为得先让它「老」。"""

    aged = time.time_ns() - seconds * 1_000_000_000
    os.utime(path, ns=(aged, aged))


def _storyboard_project(tmp_path: Path) -> tuple[ProjectManager, Path]:
    """一张角色设计图 + 一张引用它的分镜图，已补录进产物清单，两张图的 mtime 都已「老」。"""

    pm, project_path = _make_project(tmp_path, "ad")
    _write_artifact(project_path, SHEET)
    _write_artifact(project_path, STORYBOARD)
    pm.update_project(
        "demo",
        lambda project: project.update(characters={"Alice": {"description": "red coat", "character_sheet": SHEET}}),
    )
    atomic_write_json(
        project_path / "scripts" / "episode_1.json",
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "shots": [_valid_ad_shot(characters_in_shot=["Alice"], generated_assets={"storyboard_image": STORYBOARD})],
        },
    )
    _register_produced_artifacts(project_path)
    _age(project_path / SHEET)
    _age(project_path / STORYBOARD)
    set_file_digest_cache(FileDigestCache())
    return pm, project_path


def _storyboard_state(pm: ProjectManager) -> ArtifactCount:
    return ProjectSummaryService(pm).get_project_summary("demo").episodes[0].storyboards


def _count_content_reads(monkeypatch: pytest.MonkeyPatch, *targets: Path) -> dict[str, int]:
    """在文件系统边界上数 ``targets`` 的内容合计被整读几次：按路径打开（流式哈希）一次算一次，
    按描述符读的则只算读到超过 1 字节的描述符（在场探针只读 1 字节，不是哈希）。"""

    identities = {(target.stat().st_dev, target.stat().st_ino) for target in targets}
    counts = {"content_reads": 0}
    fd_reads: dict[int, int] = {}
    original_path_open = Path.open
    original_os_read = os.read

    def _is_target(path: Path) -> bool:
        try:
            info = path.stat()
        except OSError:
            return False
        return (info.st_dev, info.st_ino) in identities

    def _counted_open(_file: Any, stream: IO[Any]) -> None:
        info = os.fstat(stream.fileno())
        if (info.st_dev, info.st_ino) in identities:
            counts["content_reads"] += 1

    def _counted_path_open(self: Path, *args: Any, **kwargs: Any) -> IO[Any]:
        if _is_target(self):
            counts["content_reads"] += 1
        return original_path_open(self, *args, **kwargs)

    def _on_os_open(fd: int) -> None:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) in identities:
            fd_reads[fd] = 0

    def _counted_os_read(fd: int, length: int, /) -> bytes:
        data = original_os_read(fd, length)
        if fd in fd_reads:
            previous = fd_reads[fd]
            fd_reads[fd] = previous + len(data)
            if previous <= 1 < fd_reads[fd]:
                counts["content_reads"] += 1
        return data

    observe_builtin_open(monkeypatch, _counted_open)
    monkeypatch.setattr(Path, "open", _counted_path_open)
    observe_os_fds(monkeypatch, on_open=_on_os_open, on_close=lambda fd: fd_reads.pop(fd, None))
    monkeypatch.setattr(os, "read", _counted_os_read)
    return counts


@pytest.mark.parametrize("replacement", [b"ARTIFACT", b"a redrawn design sheet"], ids=["same-size", "different-size"])
def test_replaced_design_sheet_stales_the_storyboard_that_uses_it(tmp_path: Path, replacement: bytes) -> None:
    """先让摘要缓存装进旧图，再替换图内容：不论大小是否碰巧相同，下游都判 stale。"""

    pm, project_path = _storyboard_project(tmp_path)
    assert _storyboard_state(pm) == ArtifactCount(total=1, available=1, stale=0)
    sheet = project_path / SHEET
    assert (len(replacement) == len(sheet.read_bytes())) is (replacement == b"ARTIFACT")

    sheet.write_bytes(replacement)

    state = _storyboard_state(pm)
    assert state == ArtifactCount(total=1, available=1, stale=1)


def test_a_copy_that_changes_the_mtime_keeps_the_storyboard_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """复制、导入、恢复会改 mtime（有时连 inode 一起换）：重新哈希，内容没变就仍是 current。"""

    pm, project_path = _storyboard_project(tmp_path)
    sheet = project_path / SHEET
    assert _storyboard_state(pm) == ArtifactCount(total=1, available=1, stale=0)

    _age(sheet, seconds=1800)
    assert _storyboard_state(pm) == ArtifactCount(total=1, available=1, stale=0)

    duplicate = sheet.with_name("Alice.copy.png")
    shutil.copyfile(sheet, duplicate)
    _age(duplicate, seconds=900)
    duplicate.replace(sheet)
    state = _storyboard_state(pm)
    assert state == ArtifactCount(total=1, available=1, stale=0)


def test_unchanged_stat_hashes_the_design_sheet_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """性能约定：stat 不变时，反复读产物状态也只整读一次设计图；stat 变了才再读。"""

    pm, project_path = _storyboard_project(tmp_path)
    sheet = project_path / SHEET
    counts = _count_content_reads(monkeypatch, sheet)

    for _ in range(3):
        assert _storyboard_state(pm) == ArtifactCount(total=1, available=1, stale=0)
    assert counts["content_reads"] == 1

    _age(sheet, seconds=1800)
    assert _storyboard_state(pm) == ArtifactCount(total=1, available=1, stale=0)
    assert counts["content_reads"] == 2
