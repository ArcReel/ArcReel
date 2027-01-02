"""衍生资产图随改名一起搬迁：图、版本历史与产物清单键（见 ADR 0006）。

衍生资产图的落盘坐标完全由两段名字决定（``{资产目录}/derivatives/{本体}/{衍生}.png``、
版本资源 id ``本体/衍生``、清单键 ``asset_sheet(asset_type, "本体/衍生")``）。任一段名字
一改，这三样都得跟着走，否则改名后那张图既不在新坐标下，也不再被任何登记引用。

本体改名与衍生改名只差在改的是哪一段，落盘动作同形，因此共用同一份规划：调用方给出
（旧本体名 → 新本体名）与一组（旧衍生名 → 新衍生名），本模块把全部动作算齐再交还，
让「零写入的预检」与「按序落盘」落在调用方的同一把锁与同一次正式事务里。

与 :mod:`lib.project.asset_trash` 是一对：那边是登记消失时三样一起进项目回收站，这边是登记
改名时三样一起搬。
"""

import contextlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from lib.artifacts.artifact_manifest import ArtifactEntryRekeyPlan, ArtifactManifest, ArtifactManifestAdapter
from lib.artifacts.version_manager import VersionManager
from lib.infra.project_write_journal import track_write
from lib.project.asset_derivatives import (
    derivative_artifact_id,
    derivative_artifact_key,
    derivative_resource_type,
    derivative_sheet_dir,
    derivative_sheet_relative_path,
    derivative_table,
    derivative_version_dir,
)
from lib.project.asset_rename import AssetRenameFileCollisionError
from lib.project.asset_types import ASSET_SPECS, DERIVATIVES_FIELD, normalize_asset_name
from lib.project.asset_views import VIEWS_FIELD, AssetViewTarget, view_targets


@dataclass(frozen=True, slots=True)
class DerivativeSheetRelocation:
    """一次改名要对衍生资产图做的全部落盘动作，规划期算齐、落盘期照做。

    ``relocate`` 搬图与版本历史，``commit_manifest`` 在调用方的正式事务里重键清单。
    两步都幂等：源已不在就跳过，中途失败重跑同一次改名即可收敛。
    """

    asset_type: str
    moves: tuple[tuple[Path, Path], ...]
    version_renames: tuple[tuple[str, str, str], ...]
    manifest_plans: tuple[ArtifactEntryRekeyPlan, ...]
    retired_dirs: tuple[Path, ...]
    files: int
    _version_manager: VersionManager

    def relocate(self) -> None:
        """搬图与版本快照，最后收掉空掉的旧目录。"""
        for source, destination in self.moves:
            if source.exists():
                destination.parent.mkdir(parents=True, exist_ok=True)
                track_write(source, destination)
                os.replace(source, destination)
        for resource_type, old_id, new_id in self.version_renames:
            self._version_manager.rename_resource(resource_type, old_id, new_id)
        for directory in self.retired_dirs:
            with contextlib.suppress(OSError):
                directory.rmdir()

    def commit_manifest(self) -> None:
        """把每个衍生的清单条目重键到新 id。各计划的键互不相交，逐个 CAS 提交安全。"""
        for plan in self.manifest_plans:
            plan.commit()


def plan_derivative_sheet_relocation(
    project_dir: Path,
    *,
    manifest_adapter: ArtifactManifestAdapter | None,
    asset_type: str,
    old_owner: str,
    new_owner: str,
    renames: Sequence[tuple[str, str]],
    carry_unlisted: bool = True,
) -> DerivativeSheetRelocation:
    """规划一组衍生资产图的搬迁；只读，不写任何字节。

    ``renames`` 是（旧衍生名 → 新衍生名）：本体改名时每对两段同名，衍生改名时只有一对。
    本体改名时额外把旧本体目录下**全部**文件一并搬走并收掉旧目录——与
    :func:`lib.project.asset_rename.plan_asset_file_renames` 同理，字段未写全的生成中间产物
    不该顶着旧名残留；本体没换名时只动被改名的那一个衍生，同本体的兄弟图不受牵连。
    ``carry_unlisted=False`` 时只搬 ``renames`` 列出的衍生、不收旧目录：资产合并只迁走一部分衍生，
    其余的由调用方另行清理。

    Raises:
        AssetRenameFileCollisionError: 某个迁移目标路径已被他人占用。
        AssetRenameHistoryCollisionError: 新 id 下已有属于别的衍生的版本历史。
    """
    if not ASSET_SPECS[asset_type].supports_derivatives:
        return DerivativeSheetRelocation(asset_type, (), (), (), (), 0, VersionManager(project_dir))
    owner_moved = normalize_asset_name(old_owner) != normalize_asset_name(new_owner)
    stem_map = {normalize_asset_name(old): new for old, new in renames}

    moves: list[tuple[Path, Path]] = []
    planned: set[Path] = set()
    source_dir = project_dir / derivative_sheet_dir(asset_type, old_owner)
    destination_dir = project_dir / derivative_sheet_dir(asset_type, new_owner)
    if source_dir.is_dir():
        for file in sorted(source_dir.iterdir()):
            if not file.is_file():
                continue
            new_stem = stem_map.get(normalize_asset_name(file.stem)) or (
                file.stem if owner_moved and carry_unlisted else None
            )
            if new_stem is None:
                continue
            destination = destination_dir / (new_stem + file.suffix)
            if destination == file:
                continue
            if destination in planned or (destination.exists() and not destination.samefile(file)):
                raise AssetRenameFileCollisionError(destination)
            planned.add(destination)
            moves.append((file, destination))

    version_manager = VersionManager(project_dir)
    manifest = ArtifactManifest(manifest_adapter) if manifest_adapter is not None else None
    version_renames: list[tuple[str, str, str]] = []
    manifest_plans: list[ArtifactEntryRekeyPlan] = []
    snapshots = 0
    for old_name, new_name in renames:
        old_id = derivative_artifact_id(old_owner, old_name)
        new_id = derivative_artifact_id(new_owner, new_name)
        if old_id == new_id:
            continue
        snapshots += version_manager.rename_resource(derivative_resource_type(asset_type), old_id, new_id, dry_run=True)
        version_renames.append((derivative_resource_type(asset_type), old_id, new_id))
        if manifest is not None:
            manifest_plans.append(
                manifest.plan_entry_rekey(
                    derivative_artifact_key(asset_type, old_owner, old_name),
                    derivative_artifact_key(asset_type, new_owner, new_name),
                    artifact_path_rewrites={
                        derivative_sheet_relative_path(asset_type, old_owner, old_name): derivative_sheet_relative_path(
                            asset_type, new_owner, new_name
                        )
                    },
                )
            )

    looks: list[tuple[str | None, str | None]] = list(renames)
    if owner_moved and carry_unlisted:
        looks.append((None, None))
    for old_look, new_look in looks:
        for old in view_targets(asset_type, old_owner, old_look):
            new = AssetViewTarget(asset_type, new_owner, new_look, old.view_slot)
            if old == new:
                continue
            src, dst = project_dir / old.path, project_dir / new.path
            if src.is_file():
                if dst.exists() and not dst.samefile(src):
                    raise AssetRenameFileCollisionError(dst)
                moves.append((src, dst))
            pair = old.resource_type, old.resource_id, new.resource_id
            snapshots += version_manager.rename_resource(*pair, dry_run=True)
            version_renames.append(pair)
            if manifest is not None:
                manifest_plans.append(
                    manifest.plan_entry_rekey(
                        old.artifact_key, new.artifact_key, artifact_path_rewrites={old.path: new.path}
                    )
                )

    return DerivativeSheetRelocation(
        asset_type=asset_type,
        moves=tuple(moves),
        version_renames=tuple(version_renames),
        manifest_plans=tuple(manifest_plans),
        retired_dirs=(
            (source_dir, project_dir / derivative_version_dir(asset_type, old_owner))
            if owner_moved and carry_unlisted
            else ()
        ),
        files=len(moves) + snapshots,
        _version_manager=version_manager,
    )


def rewrite_derivative_sheet_paths(
    entry: Mapping[str, Any],
    *,
    asset_type: str,
    old_owner: str,
    new_owner: str,
    renames: Sequence[tuple[str, str]],
) -> int:
    """就地把衍生条目里的资产图路径改到新坐标，返回改写数。

    只动值恰好等于旧坐标规范路径的字段——与 :func:`lib.project.asset_rename.rewrite_entry_paths`
    同一条判断：指到别处的路径不在搬迁范围内，改了字段反而把一条有效引用指空。
    """

    def rewrite_views(row: Mapping[str, Any], old: str | None, new: str | None) -> int:
        views = row.get(VIEWS_FIELD)
        changed = 0
        if isinstance(views, dict):
            for target in view_targets(asset_type, old_owner, old):
                if views.get(target.view_slot) == target.path:
                    views[target.view_slot] = AssetViewTarget(asset_type, new_owner, new, target.view_slot).path
                    changed += 1
        return changed

    count = rewrite_views(entry, None, None) if old_owner != new_owner else 0
    sheet_field = ASSET_SPECS[asset_type].sheet_field
    table = entry.get(DERIVATIVES_FIELD)
    if not isinstance(table, dict):
        return count
    for old_name, new_name in renames:
        derivative = table.get(new_name) if new_name in table else table.get(old_name)
        if not isinstance(derivative, dict):
            continue
        count += rewrite_views(derivative, old_name, new_name)
        value = derivative.get(sheet_field)
        renamed = derivative_sheet_relative_path(asset_type, new_owner, new_name)
        if not isinstance(value, str) or not value or value == renamed:
            continue
        current = PurePosixPath(value.replace("\\", "/")).as_posix()
        if normalize_asset_name(current) != normalize_asset_name(
            derivative_sheet_relative_path(asset_type, old_owner, old_name)
        ):
            continue
        derivative[sheet_field] = renamed
        count += 1
    return count


def owner_derivative_renames(entry: Mapping[str, Any] | None) -> tuple[tuple[str, str], ...]:
    """本体改名时的改名对：每个衍生自身不改名，只随本体换目录。"""
    return tuple((name, name) for name in derivative_table(entry))


__all__ = [
    "DerivativeSheetRelocation",
    "owner_derivative_renames",
    "plan_derivative_sheet_relocation",
    "rewrite_derivative_sheet_paths",
]
