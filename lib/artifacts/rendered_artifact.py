"""本地渲染产物的落盘与登记：依据快照 → 渲染到项目内临时文件 → 验收 → 原子替换正式文件并登记。

成片与剪映草稿这类由本地渲染得到的产物共用这一流程（ADR 0008）：

1. 调用方在任务开始时取好生成依据快照，传入 ``basis``；
2. 渲染写到正式文件同目录下的隐藏临时文件，中间文件放在同样隐藏的工作目录里；
3. 验收回调检查临时文件，未通过时抛异常，正式文件与登记都不动；
4. 验收通过后先撤下旧登记，再原子替换正式文件，先写版本记录，最后按快照依据登记。

替换后登记失败时正式文件已是新内容，但没有登记，读时判为 missing，不会被误判为时新。
每个产物身份只保留最新文件；版本号记在正式文件旁的渲染记录里，每次登记加一。
渲染产物放在项目的 ``renders/`` 下，不进项目归档。
"""

import asyncio
import errno
import json
import os
import re
import shutil
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactKind,
    ArtifactManifest,
    ArtifactManifestEntry,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.formal_write import project_metadata_lock
from lib.infra.async_thread import run_sync_transaction
from lib.infra.json_io import atomic_write_json
from lib.infra.path_safety import safe_join
from lib.project.project_activity import record_project_activity

RENDERS_DIRNAME = "renders"
"""本地渲染产物的项目根目录：可随时重新渲染，项目归档不包含它。"""

_RECORD_SUFFIX = ".render.json"


def timeline_renders_dir(episode: int, timeline_id: str) -> str:
    """一条剪辑时间线全部渲染产物所在的项目内相对目录；时间线 ID 不复用，目录随时间线删除。"""
    return f"{RENDERS_DIRNAME}/episode_{episode}/{timeline_id}"


@dataclass(frozen=True, slots=True)
class RenderRecord:
    """正式文件旁的渲染记录：版本号、登记时间与登记所用依据。"""

    version: int
    rendered_at: str
    basis_digest: str
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class RenderedArtifact[AcceptanceT]:
    key: ArtifactKey
    artifact_path: str
    record: RenderRecord
    acceptance: AcceptanceT


type RenderStep = Callable[[Path, Path], Awaitable[None]]
"""``render(output, workspace)``：把产物写到 ``output``，中间文件只放在 ``workspace`` 里。"""

type AcceptStep[AcceptanceT] = Callable[[Path], Awaitable[AcceptanceT]]
"""``accept(output)``：验收临时文件并返回验收结果，未通过时抛异常。"""


def _record_path(formal: Path) -> Path:
    return formal.with_name(formal.stem + _RECORD_SUFFIX)


def read_render_record(project_dir: Path, artifact_path: str) -> RenderRecord | None:
    """读正式文件旁的渲染记录；没有或无法解析时返回 None。"""
    try:
        payload = json.loads(_record_path(project_dir / artifact_path).read_text(encoding="utf-8"))
        return RenderRecord(
            version=int(payload["version"]),
            rendered_at=str(payload["rendered_at"]),
            basis_digest=str(payload["basis_digest"]),
            revision=payload.get("revision"),
        )
    except OSError, ValueError, KeyError, TypeError:
        return None


def read_render_status(
    project_dir: Path, key: ArtifactKey, artifact_path: str, basis: ArtifactBasis | None
) -> tuple[ArtifactStatus, RenderRecord | None]:
    """在锁外算好依据，锁内从同一次提交读取登记和文件版号。"""
    expected = ArtifactManifestEntry(artifact_path, basis.digest) if basis else None
    with project_metadata_lock(project_dir, journal=False):
        manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project_dir))
        status = manifest.compare_entry(key, artifact_path=artifact_path, expected=expected).status
        record = (
            read_render_record(project_dir, artifact_path)
            if status in (ArtifactStatus.CURRENT, ArtifactStatus.STALE)
            else None
        )
        return status, record


def snapshot_render(
    project_dir: Path,
    key: ArtifactKey,
    artifact_path: str,
    directory: Path,
    *,
    version: int | None,
    revision: int | None = None,
) -> Path | None:
    """按已登记的文件版号取快照。只有分镜另记来源修订，旧剪映链接可省略版号。"""
    with project_metadata_lock(project_dir, journal=False):
        manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project_dir))
        status = manifest.compare_entry(key, artifact_path=artifact_path, expected=None).status
        if status not in (ArtifactStatus.CURRENT, ArtifactStatus.STALE):
            return None
        if version is not None:
            record = read_render_record(project_dir, artifact_path)
            if not record or record.version != version or record.revision != revision:
                return None
        source = safe_join(project_dir, artifact_path, require_file=True)
        target = directory / Path(artifact_path).name
        try:
            # 正式文件只以原子替换发布，硬链接保留本次读到的版本。
            os.link(source, target)
            return target
        except OSError:
            # 跨卷时先固定文件句柄，释放项目锁后再复制大文件。
            pinned = source.open("rb")
    with pinned, target.open("xb") as output:
        shutil.copyfileobj(pinned, output)
    return target


def _replace_and_register(
    project_dir: Path, key: ArtifactKey, artifact_path: str, rendered: Path, basis: ArtifactBasis
) -> RenderRecord:
    revision = None
    if key.kind == ArtifactKind.EPISODE_STORYBOARD_EXPORT:
        # 三种分镜格式共用登记入口（含复用成片管线的预演），修订只取自本次渲染依据。
        inputs = basis.to_evidence_dict()["inputs"]
        if not isinstance(inputs, dict) or type(inputs.get("revision")) is not int:
            raise ValueError("storyboard export requires a timeline revision")
        revision = inputs["revision"]
    formal = project_dir / artifact_path
    with project_metadata_lock(project_dir):
        previous = read_render_record(project_dir, artifact_path)
        adapter = ProjectArtifactManifestAdapter(project_dir)
        claimed = adapter.get_entry(key)
        manifest = ArtifactManifest(adapter)
        manifest.forget_entry_transactionally(key)
        try:
            os.replace(rendered, formal)
        except BaseException:
            if claimed is not None and adapter.get_entry(key) is None:
                adapter.put_entry(key, claimed)
            raise
        record = RenderRecord(
            version=(previous.version if previous is not None else 0) + 1,
            rendered_at=datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
            basis_digest=basis.digest,
            revision=revision,
        )
        atomic_write_json(
            _record_path(formal),
            {
                "version": record.version,
                "rendered_at": record.rendered_at,
                "basis_digest": record.basis_digest,
                **({"revision": revision} if revision is not None else {}),
            },
        )
        manifest.register(key, artifact_path=artifact_path, basis=basis)
        record_project_activity(project_dir)
    return record


def cleanup_interrupted_render_staging(project_dir: Path) -> None:
    """重启后清理渲染临时文件；调用方须确认项目没有本进程仍在执行的渲染。"""
    root = project_dir / RENDERS_DIRNAME
    for path in root.rglob(".*"):
        if re.fullmatch(r"(?:\..+\.[0-9a-f]{32}\.(?:work|partial\.[^.]+)|\.project\.[^.]+\.tmp)", path.name):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)  # hard-delete: temp -- 重启后清理中断渲染留下的 .work 目录
            else:
                path.unlink(missing_ok=True)  # hard-delete: temp -- 重启后清理中断渲染留下的临时文件


def exceeds_legacy_windows_creation_limit(path: Path) -> bool:
    """新建目标报找不到时，确认父目录存在且普通 Win32 路径已用完 MAX_PATH（含结尾 NUL）。"""
    name = str(path.absolute())
    return (
        not name.startswith("\\\\?\\")
        and len(name.encode("utf-16-le", errors="surrogatepass")) // 2 >= 260
        and path.parent.is_dir()
    )


@contextmanager
def creating_render_paths(*destinations: Path) -> Generator[None]:
    """旧式 Win32 路径超限可能报「找不到」。仅对已知父目录下的新建目标消除歧义。"""
    try:
        yield
    except FileNotFoundError as exc:
        if getattr(exc, "winerror", None) in (2, 3) and exc.filename is not None:
            path = Path(exc.filename)
            if path in destinations and exceeds_legacy_windows_creation_limit(path):
                raise OSError(errno.ENAMETOOLONG, os.strerror(errno.ENAMETOOLONG), exc.filename) from exc
        raise


def _create_workspace(workspace: Path) -> None:
    with creating_render_paths(workspace, *workspace.parents):
        workspace.mkdir(parents=True)


def _discard(output: Path, workspace: Path) -> None:
    with suppress(OSError):
        output.unlink(missing_ok=True)  # hard-delete: temp -- 未被采纳的渲染输出
    shutil.rmtree(workspace, ignore_errors=True)  # hard-delete: temp -- 渲染工作目录


async def commit_rendered_artifact[AcceptanceT](
    project_dir: Path,
    *,
    key: ArtifactKey,
    artifact_path: str,
    basis: ArtifactBasis,
    render: RenderStep,
    accept: AcceptStep[AcceptanceT],
) -> RenderedArtifact[AcceptanceT]:
    """按快照依据渲染、验收并登记一件本地渲染产物；任一步失败时临时文件与工作目录都被清理。"""
    formal = project_dir / artifact_path
    staging = f".r.{uuid4().hex}"
    output = formal.with_name(f"{staging}.partial{formal.suffix}")
    workspace = formal.with_name(f"{staging}.work")
    try:
        await run_sync_transaction(_create_workspace, workspace)
        await render(output, workspace)
        acceptance = await accept(output)
        record = await run_sync_transaction(_replace_and_register, project_dir, key, artifact_path, output, basis)
    finally:
        await asyncio.to_thread(_discard, output, workspace)
    return RenderedArtifact(key=key, artifact_path=artifact_path, record=record, acceptance=acceptance)


__all__ = [
    "RENDERS_DIRNAME",
    "AcceptStep",
    "RenderRecord",
    "RenderStep",
    "RenderedArtifact",
    "cleanup_interrupted_render_staging",
    "commit_rendered_artifact",
    "creating_render_paths",
    "exceeds_legacy_windows_creation_limit",
    "read_render_record",
    "read_render_status",
    "snapshot_render",
]
