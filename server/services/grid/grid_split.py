"""宫格切分服务：把宫格当前联合图切割落格到各分镜。

切分是覆写分镜格的唯一步骤，与联合图的产生（生成任务 / 手动上传 / 版本还原）解耦：
联合图内容变更只刷新联合图自身，落格必须经本服务显式执行。HTTP 路由与 Agent 工具共用。
"""

import asyncio
import logging
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, register_artifact_entries_atomically
from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.artifact_version_provenance import IMAGE_ARTIFACT_BASIS_FIELD
from lib.artifacts.version_manager import StagedVersionCommit, VersionManager
from lib.artifacts.visual_artifact_provenance import (
    GridStoryboardVisual,
    VisualReference,
    build_grid_member_storyboard_visual_basis,
    build_stale_grid_member_storyboard_visual_basis,
    project_basis_records_asset_names,
    project_basis_style_description,
    snapshot_visual_references,
    visual_file_digest,
    visual_references_match_snapshot,
)
from lib.infra.async_thread import run_noninterruptible_sync
from lib.infra.content_digest import digest_stream
from lib.infra.path_safety import safe_join
from lib.material.formal_objects import formal_commit
from lib.material.work_files import local_work_files
from lib.project.project_manager import get_project_manager
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration

logger = logging.getLogger(__name__)


def _register_split_entries_atomically(
    project_path: Path,
    *,
    entries: Mapping[ArtifactKey, ArtifactManifestEntry | None],
    expected_entries: Mapping[ArtifactKey, ArtifactManifestEntry | None],
) -> None:
    """Registration boundary for all cells selected by one split."""

    register_artifact_entries_atomically(project_path, entries, expected_entries=expected_entries)


class GridImageNotReadyError(Exception):
    """宫格尚无联合图（未生成完成且未上传），无法切分。"""


class GridImageChangedError(Exception):
    """调用方确认的联合图内容与切分时冻结的快照不一致（审阅后被上传、还原或重新生成替换）。"""


class GridReviewConflictError(Exception):
    """审阅的联合图已切分，或已没有可写入的镜头。"""


def read_grid_composite(path: Path) -> tuple[bytes, str]:
    """预览与切分都从同一份字节获取图片和摘要，避免两次打开文件之间被换图。"""
    with path.open("rb") as handle:
        digest, _, content = digest_stream(handle.read, collect_content=True)
    assert content is not None
    return content, digest


@dataclass
class GridSplitResult:
    updated_scene_ids: list[str]
    missing_scene_ids: list[str]
    asset_fingerprints: dict[str, int]


async def apply_grid_split(
    project_name: str,
    grid: GridGeneration,
    *,
    register_entries: Callable[..., None] | None = None,
    expected_sha256: str | None = None,
) -> GridSplitResult:
    """按 ``grid`` 当前联合图切割并覆写各分镜格。

    - 传 ``expected_sha256`` 时只切调用方确认过的那份字节。已切分或全部成员已删除时拒绝写入；

    - 每格覆写前旧文件先补登版本、覆写后登记新版本（source="grid_split"）；
    - frame_chain 中已不在剧本内的 scene id 跳过并告警；
    - 完成后写 ``grid.split_at`` 并广播项目变更事件（含逐格指纹供前端 cache-bust）。
    - 联合图与生成时的参考资产图是缓存已清理的远端内容版本时先取回，参考依据照常记进切出的分镜图；
      切出的分镜图按新内容版本的全局保存位置写入。
    """
    # 同号重新生成、上传或还原都会重置 split_at，即使新旧图片的字节完全相同。
    if expected_sha256 is not None and grid.split_at is not None:
        raise GridReviewConflictError
    grid_image_path = grid.grid_image_path
    if not grid_image_path:
        raise GridImageNotReadyError(f"grid {grid.id} has no grid image to split")
    project_path = await asyncio.to_thread(get_project_manager().get_project_path, project_name)
    reads = [grid_image_path, *(ref.path for ref in grid.reference_images or [])]
    async with local_work_files(project_path, reads), formal_commit(project_name):
        return await _apply_grid_split(
            project_name, grid, grid_image_path, register_entries=register_entries, expected_sha256=expected_sha256
        )


async def _apply_grid_split(
    project_name: str,
    grid: GridGeneration,
    grid_image_path: str,
    *,
    register_entries: Callable[..., None] | None,
    expected_sha256: str | None = None,
) -> GridSplitResult:
    from PIL import Image

    from lib.script.grid.splitter import split_grid_image
    from server.services.tasks.formal_image_commit import get_aspect_ratio
    from server.services.tasks.generation_tasks import emit_generation_success_batch

    pm = get_project_manager()

    def _prepare() -> tuple[Path, GridManager, Path, VersionManager]:
        project_path = pm.get_project_path(project_name)
        grid_manager = GridManager(project_path)
        grid_image_file = grid_manager.image_path(grid.id)
        if not grid_image_file.exists():
            raise GridImageNotReadyError(f"grid {grid.id} has no grid image to split")
        return project_path, grid_manager, grid_image_file, VersionManager(project_path)

    project_path, grid_manager, grid_image_file, versions = await asyncio.to_thread(_prepare)
    script_file = grid.script_file

    def _registered_grid_source() -> tuple[ArtifactKey, ArtifactManifestEntry, ArtifactStatus]:
        """联合图的登记条目与时效；准入口径是产物清单登记，盘上有图不算。

        预检与最终事务内各取一次：两次都要拿到同一条稳定的条目，才能据它派生落格产物的
        basis。取完复读一次 entry 是为了排掉取值与比对之间被改写的条目。
        """

        key = ArtifactKey.episode_grid(grid.episode, grid.id)
        adapter = ProjectArtifactManifestAdapter(project_path)
        entry = adapter.get_entry(key)
        comparison = ArtifactCurrencyResolver(project_path).compare(key, artifact_path=grid_image_path)
        if entry is None or not comparison.usable or adapter.get_entry(key) != entry:
            raise GridImageNotReadyError(f"grid {grid.id} has no registered grid image to split")
        return key, entry, comparison.status

    def _split_and_assign() -> tuple[list[str], list[str]]:
        from lib.script.script_editor import resolve_items

        source_status: ArtifactStatus | None = None
        source_key: ArtifactKey | None = None
        source_entry: ArtifactManifestEntry | None = None
        with pm.locked_project_script_snapshot(project_name, script_file) as (frozen_project, script):
            source_key, source_entry, source_status = _registered_grid_source()
            project_snapshot = frozen_project

        video_aspect_ratio = grid.video_aspect_ratio or get_aspect_ratio(project_snapshot, "videos")

        def _snapshot_and_split() -> tuple[Path, str, list[Any]]:
            frozen_bytes, digest = read_grid_composite(grid_image_file)
            if expected_sha256 is not None and digest != expected_sha256:
                raise GridImageChangedError(f"grid {grid.id} changed after review")

            fd, snapshot_name = tempfile.mkstemp(
                prefix=f".{grid.id}.",
                suffix=".split-source.png",
                dir=grid_image_file.parent,
            )
            snapshot = Path(snapshot_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(frozen_bytes)
                # Image.open 惰性读取并持有文件句柄。先复制联合图的完整字节，再从同一快照
                # 切格与建 basis；上传/还原可在随后替换 canonical PNG，不会混入半新半旧证据。
                with Image.open(snapshot) as src:
                    src.load()
                    return snapshot, digest, split_grid_image(src, grid.rows, grid.cols, video_aspect_ratio)
            except BaseException:
                snapshot.unlink(missing_ok=True)  # hard-delete: temp -- 切分用的合成图快照
                raise

        composite_snapshot, composite_digest, cells = _snapshot_and_split()
        staged_commits: list[StagedVersionCommit] = []
        staged_paths: list[Path] = []
        version_metadata_by_resource: dict[str, dict[str, Any]] = {}
        try:
            storyboards_dir = project_path / "storyboards"
            storyboards_dir.mkdir(parents=True, exist_ok=True)

            items, id_field, _kind = resolve_items(script)
            valid_ids = {str(item.get(id_field)) for item in items if isinstance(item, dict)}

            asset_updates: list[tuple[str, str, Any]] = []
            updated_ids: list[str] = []
            missing_ids: list[str] = []
            cell_assignments: list[tuple[int, str, str]] = []

            for cell, frame in zip(cells, grid.frame_chain, strict=True):
                if frame.frame_type == "placeholder":
                    continue
                if frame.frame_type not in ("first", "transition"):
                    continue
                if not frame.next_scene_id:
                    continue

                resource_id = str(frame.next_scene_id)
                if resource_id not in valid_ids:
                    missing_ids.append(resource_id)
                    continue

                cell_rel = f"storyboards/scene_{resource_id}.png"
                cell_path = storyboards_dir / f"scene_{resource_id}.png"
                fd, staged_name = tempfile.mkstemp(
                    prefix=f".{cell_path.stem}.",
                    suffix=f".grid-split{cell_path.suffix}",
                    dir=storyboards_dir,
                )
                staged_path = Path(staged_name)
                staged_paths.append(staged_path)
                os.close(fd)
                staged_path.unlink()  # hard-delete: temp -- mkstemp 占位文件
                cell.save(staged_path, format="PNG")
                version_metadata = {"source": "grid_split", "grid_id": grid.id}
                version_metadata_by_resource[resource_id] = version_metadata
                staged_commits.append(
                    StagedVersionCommit(
                        resource_type="storyboards",
                        resource_id=resource_id,
                        prompt="",
                        staged_file=staged_path,
                        current_file=cell_path,
                        metadata=version_metadata,
                    )
                )
                cell_assignments.append((frame.index, resource_id, cell_rel))
                updated_ids.append(resource_id)
                asset_updates.append((resource_id, "storyboard_image", cell_rel))
                asset_updates.append((resource_id, "grid_id", grid.id))
                asset_updates.append((resource_id, "grid_cell_index", frame.index))

            if missing_ids:
                logger.warning(
                    "grid %s: frame_chain 中以下分镜在剧本 %s 已不存在,跳过 cell 保存: %s",
                    grid.id,
                    script_file,
                    sorted(set(missing_ids)),
                )
            if expected_sha256 is not None and not updated_ids:
                raise GridReviewConflictError

            manifest_entries: dict[ArtifactKey, ArtifactManifestEntry | None] = {}
            references: tuple[VisualReference, ...] | None = ()
            reference_list: list[VisualReference] = []
            for reference in grid.reference_images or []:
                try:
                    reference_path = safe_join(project_path, reference.path)
                    if not reference_path.is_file():
                        references = None
                        break
                    reference_list.append(
                        VisualReference(
                            path=reference_path,
                            role="asset_sheet",
                            logical_type=reference.ref_type,
                            logical_id=reference.name,
                            kind="sheet",
                        )
                    )
                except OSError, TypeError, ValueError:
                    references = None
                    break
            if references is not None:
                try:
                    references = snapshot_visual_references(reference_list)
                except OSError:
                    references = None
            member_ratio = video_aspect_ratio

            def _prepare_manifest_state(current_project: dict[str, Any], current_script: dict[str, Any]) -> None:
                """Refresh the registered grid source and derived bases inside the final transaction."""

                nonlocal source_entry, source_key, source_status
                source_key, source_entry, source_status = _registered_grid_source()

                current_items, current_id_field, _kind = resolve_items(current_script)
                item_by_id = {
                    str(item.get(current_id_field)): item for item in current_items if isinstance(item, Mapping)
                }
                members: tuple[GridStoryboardVisual, ...] | None = None
                if len(set(grid.scene_ids)) == len(grid.scene_ids) and all(
                    resource_id in item_by_id for resource_id in grid.scene_ids
                ):
                    members = tuple(
                        GridStoryboardVisual(
                            resource_id=resource_id,
                            image_prompt=item_by_id[resource_id].get("image_prompt"),
                            video_prompt=item_by_id[resource_id].get("video_prompt"),
                        )
                        for resource_id in grid.scene_ids
                    )

                manifest_entries.clear()
                manifest_entries.update(
                    {ArtifactKey.episode_storyboard(grid.episode, resource_id): None for resource_id in updated_ids}
                )
                for metadata in version_metadata_by_resource.values():
                    metadata.pop(IMAGE_ARTIFACT_BASIS_FIELD, None)

                if source_status is ArtifactStatus.STALE:
                    for cell_index, resource_id, cell_rel in cell_assignments:
                        try:
                            basis = build_stale_grid_member_storyboard_visual_basis(
                                group_id=grid.id,
                                resource_id=resource_id,
                                cell_index=cell_index,
                                composite_image=composite_snapshot,
                                rows=grid.rows,
                                columns=grid.cols,
                                member_aspect_ratio=member_ratio,
                                source_grid_basis_digest=source_entry.basis_digest,
                                source_composite_digest=composite_digest,
                            )
                        except OSError, TypeError, ValueError:
                            continue
                        manifest_entries[ArtifactKey.episode_storyboard(grid.episode, resource_id)] = (
                            ArtifactManifestEntry(
                                artifact_path=cell_rel,
                                basis_digest=basis.digest,
                            )
                        )
                        version_metadata_by_resource[resource_id][IMAGE_ARTIFACT_BASIS_FIELD] = basis.to_evidence_dict()
                elif members is not None and references is not None:
                    for cell_index, resource_id, cell_rel in cell_assignments:
                        try:
                            basis = build_grid_member_storyboard_visual_basis(
                                group_id=grid.id,
                                members=members,
                                cell_index=cell_index,
                                composite_image=composite_snapshot,
                                rows=grid.rows,
                                columns=grid.cols,
                                style=str(current_project.get("style") or ""),
                                style_description=project_basis_style_description(current_project),
                                member_aspect_ratio=member_ratio,
                                references=references,
                                source_composite_digest=composite_digest,
                                asset_names=project_basis_records_asset_names(current_project),
                            )
                        except OSError, TypeError, ValueError:
                            continue
                        manifest_entries[ArtifactKey.episode_storyboard(grid.episode, resource_id)] = (
                            ArtifactManifestEntry(
                                artifact_path=cell_rel,
                                basis_digest=basis.digest,
                            )
                        )
                        version_metadata_by_resource[resource_id][IMAGE_ARTIFACT_BASIS_FIELD] = basis.to_evidence_dict()

            split_at = datetime.now(UTC).isoformat()
            initial_grid = grid.to_dict()
            committed_grid_box: list[GridGeneration] = []

            def _register() -> None:
                if source_key is not None and source_status is not None:
                    try:
                        source_unchanged = visual_file_digest(grid_image_file) == composite_digest
                    except OSError:
                        source_unchanged = False
                    if expected_sha256 is not None and not source_unchanged:
                        raise GridImageChangedError(f"grid {grid.id} changed while being split")
                    references_unchanged = (
                        source_status is not ArtifactStatus.CURRENT
                        or references is None
                        or visual_references_match_snapshot(references)
                    )
                    latest = ArtifactCurrencyResolver(project_path).compare(
                        source_key,
                        artifact_path=grid_image_path,
                    )
                    if (
                        not source_unchanged
                        or not references_unchanged
                        or not latest.usable
                        or latest.status is not source_status
                    ):
                        raise GridImageNotReadyError(f"grid {grid.id} changed while being split")
                expected_entries = (
                    {source_key: source_entry} if source_key is not None and source_entry is not None else {}
                )
                register = register_entries or _register_split_entries_atomically
                register(
                    project_path,
                    entries=manifest_entries,
                    expected_entries=expected_entries,
                )

            def _commit_grid() -> None:
                assignment_by_index = {index: path for index, _resource_id, path in cell_assignments}

                def _mutate(current: GridGeneration) -> None:
                    if current.to_dict() != initial_grid:
                        raise RuntimeError("grid changed while its composite was being split")
                    for frame in current.frame_chain:
                        if frame.index in assignment_by_index:
                            frame.image_path = assignment_by_index[frame.index]
                    current.split_at = split_at

                committed = grid_manager.update(grid.id, _mutate, on_commit=_register)
                if committed is None:
                    raise RuntimeError(f"grid disappeared while being split: {grid.id}")
                committed_grid_box.append(committed)

            if staged_commits:

                def _activate_versions(_script_path: Path) -> None:
                    versions.commit_staged_versions(staged_commits, on_commit=_commit_grid)

                def _prepare_versions(current_script: dict[str, Any]) -> Callable[[Path], None]:
                    _prepare_manifest_state(
                        pm.load_project(project_name),
                        current_script,
                    )
                    return _activate_versions

                pm.batch_update_scene_assets(
                    project_name=project_name,
                    script_filename=script_file,
                    updates=asset_updates,
                    prepare_on_commit=_prepare_versions,
                )
            else:
                _commit_grid()

            if len(committed_grid_box) != 1:
                raise RuntimeError("grid split transaction skipped its grid record commit")
            committed_grid = committed_grid_box[0]
            grid.frame_chain = committed_grid.frame_chain
            grid.split_at = committed_grid.split_at
            return updated_ids, missing_ids
        finally:
            for staged_path in staged_paths:
                staged_path.unlink(missing_ok=True)  # hard-delete: temp -- 切分的暂存格
            composite_snapshot.unlink(missing_ok=True)  # hard-delete: temp -- 切分用的合成图快照

    updated_ids, missing_ids = await run_noninterruptible_sync(_split_and_assign)

    fingerprints = await run_noninterruptible_sync(
        emit_generation_success_batch,
        task_type="grid_split",
        project_name=project_name,
        resource_id=grid.id,
        payload={"script_file": script_file},
    )

    return GridSplitResult(
        updated_scene_ids=updated_ids,
        missing_scene_ids=sorted(set(missing_ids)),
        asset_fingerprints=fingerprints,
    )
