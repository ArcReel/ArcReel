"""恢复删除的集（ADR 0024）：沿用原集 ID，一律作为自带原文的集排到播出顺序末尾。

删除与恢复本集不改变整本的切分进度。没有集原文的集仍是无原文的集。
剧本、剪辑时间线与成片、宫格、媒体按原路径加回；版本历史与产物清单的登记取自迁移后的临时项目，
产物照常按产物时效判定，删除之后输入变过的读为过期。

所属集已删除的剪辑时间线、分镜等对象，在集恢复之后才能按原结构恢复（:func:`require_live_episode`）。
"""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_manifest import ArtifactManifestEntry, ProjectArtifactManifestAdapter
from lib.artifacts.artifact_registration import register_artifact_entries_atomically
from lib.artifacts.formal_write import formal_write_transaction
from lib.artifacts.version_manager import VersionManager
from lib.episode.episode_deletion import EPISODE_KIND, episode_content, episode_trash_record
from lib.episode.episode_paths import episode_source_path
from lib.episode.episode_sources import SOURCE_ORIGIN_FIELD, SourceOrigin
from lib.episode.source_kinds import SOURCE_KIND_FIELD, entry_source_kind, record_episode_kind
from lib.infra.api_errors import ConflictError
from lib.infra.path_safety import safe_resolve
from lib.project.project_change_hints import emit_project_change_hint
from lib.project.project_manager import ProjectManager, find_episode
from lib.project.project_migration_report import extend_migration_report, visible_migration_report
from lib.project.project_migrations.backups import is_kept_copy_for
from lib.project.trash_restore import Landing, Restoration, RestoreBlocked

__all__ = ["EPISODE_KIND", "require_live_episode", "take_episode"]


def take_episode(project_dir: Path, staged: Path, obj: Mapping[str, Any]) -> Restoration:
    """按集 ID 从迁移后的临时项目取出账本条目、这一集的文件、版本记录与产物清单登记。"""
    episode = obj.get("id")
    staged_project = json.loads((staged / "project.json").read_text(encoding="utf-8"))
    entry = find_episode(staged_project, episode if isinstance(episode, int) else None)
    if entry is None:
        raise ConflictError("trash_restore_failed", id=str(episode))
    number: int = entry["episode"]
    content = episode_content(staged, staged_project, number)
    report = visible_migration_report(staged)
    claims = {
        key: ArtifactManifestEntry(claim.artifact_path, claim.basis_digest)
        for key, claim in ProjectArtifactManifestAdapter(staged).snapshot_entries().items()
        if key.episode_number == number
    }
    source = episode_source_path(staged, number)
    own = entry.get(SOURCE_ORIGIN_FIELD) == "own" and source.is_file() and not source.is_symlink()
    restored = dict(entry)
    restored[SOURCE_ORIGIN_FIELD] = (SourceOrigin.OWN if own else SourceOrigin.NONE).value
    kind = entry_source_kind(staged_project, entry)
    if not own:
        restored.pop(SOURCE_KIND_FIELD, None)
    projects = ProjectManager.for_project_dir(project_dir)

    def append(project: dict[str, Any]) -> None:
        if find_episode(project, number) is not None:
            raise ConflictError("trash_restore_failed", id=str(number))
        if own:
            record_episode_kind(project, restored, kind)
        project["episodes"] = [*(project.get("episodes") or []), restored]

    def land(landing: Landing) -> Mapping[str, Any]:
        # 快照可能含其他集。报告只能带回本集正式稿或原文旁的 v22 冲突副本，不能指定任意落点。
        adjusted = [item for item in report.adjusted if item.episode == number] if report else []
        originals = []
        for item in adjusted:
            if item.code not in {"prompt_original_preserved", "source_original_preserved"}:
                continue
            if not (
                item.file
                and item.file.startswith("source/" if item.code == "source_original_preserved" else "scripts/")
                and item.file in content.files
                and item.backup
                and is_kept_copy_for(item.backup, item.file, 22)
                and safe_resolve(staged, item.backup) == staged.resolve() / item.backup
            ):
                raise ConflictError("trash_restore_failed", id=str(number))
            originals.append(item.backup)
        locators_by_path = {locator.path: locator for locator in content.media_locators}
        all_paths = list(dict.fromkeys([*content.files, *originals, *locators_by_path]))
        blocked = next((rel for rel in all_paths if not landing.free(rel)), None)
        if blocked is not None:
            raise ConflictError("trash_restore_failed", id=str(number))
        versions = VersionManager(project_dir)
        with formal_write_transaction(project_dir / "project.json", versions.versions_file):
            for rel in all_paths:
                staged_file = staged / rel if (staged / rel).is_file() and not (staged / rel).is_symlink() else None
                locator = locators_by_path.get(rel)
                if locator is not None:
                    landing.place_media(staged_file, rel, original=rel, locator=locator)
                elif staged_file is not None:
                    landing.place(staged_file, rel, original=rel)
            versions.attach_resources(content.versions)
            projects.update_project_locked(project_dir.name, append)
            if claims:
                register_artifact_entries_atomically(project_dir, claims)
            if report is not None:
                extend_migration_report(
                    project_dir,
                    adjusted=adjusted,
                    skipped=[item for item in report.skipped if item.episode == number],
                )
        return obj

    return Restoration(
        land=land,
        after=lambda: emit_project_change_hint(project_dir.name, changed_paths=[ProjectManager.PROJECT_FILE]),
    )


def require_live_episode(project_dir: Path, episode: object, identity: str) -> None:
    """恢复挂在集上的对象前核对所属的集仍在。

    集也在项目回收站里时抛 :class:`RestoreBlocked`：只能随集恢复，先恢复集、再恢复这条记录，记录不降级。
    集已不在、也没有删除记录（已彻底删除）时抛 ``trash_restore_failed``，按取不出对象降级。
    """
    number = episode if isinstance(episode, int) and not isinstance(episode, bool) else None
    project = ProjectManager.for_project_dir(project_dir).load_project(project_dir.name)
    if find_episode(project, number) is not None:
        return
    record = episode_trash_record(project_dir, number) if number is not None else None
    if record is None:
        raise ConflictError("trash_restore_failed", id=identity)
    title = record.object.get("title")
    if isinstance(title, str) and title:
        raise RestoreBlocked("trash_restore_needs_episode", name=title)
    raise RestoreBlocked("trash_restore_needs_episode_untitled", episode=number)
