"""Runner: 扫描 projects/ 并按版本顺序跑迁移器。

ArcReel 1.0.0 将项目结构兼容底线定在 ``v0.40.0``（``schema_version == 22``）：
- ``schema_version < 22``（含缺失版本号）在写入任何文件前直接拒绝，提示先在 ``v0.40.0`` 中打开/导入并升级；
- ``schema_version == 22`` 按需通过 :mod:`lib.project.history_activation` 激活逻辑版本历史并补完未完成的迁移报告；
- ``v22 → v23`` 一次提交全部领域的转换、报告和版本标记。
"""

import json
import logging
import os
import shutil
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from lib.artifacts.formal_write import project_metadata_lock
from lib.episode.episode_paths import episode_drafts_dir
from lib.episode.source_text import parse_positive_episode_num
from lib.infra.data_root_layout import DataRootLayout, list_project_dirs
from lib.infra.json_io import atomic_write_json, load_json
from lib.infra.path_safety import try_safe_join
from lib.infra.project_write_journal import history_recovery_required
from lib.project.history_activation import (
    activate_current_history,
    current_history_needs_activation,
    finish_history_upgrade,
)
from lib.project.project_migration_failure import (
    MigrationFailureRecord,
    ProjectMigrationError,
    UnsupportedProjectSchemaError,
    clear_migration_failure,
    incompatible_schema_record,
    record_migration_failure,
)
from lib.project.project_migration_report import (
    build_migration_report,
    complete_migration_report,
    load_migration_report,
    merge_skipped,
    write_migration_report,
)
from lib.project.project_migrations import v22_to_v23
from lib.project.project_migrations.backups import (
    ensure_versioned_backup,
    parse_versioned_backup_name,
    scan_versioned_backup_entries,
)
from lib.project.project_migrations.staged_swap import cleanup_completed_swap_dirs
from lib.project.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
    SQLITE_HISTORY_SCHEMA_VERSION,
    STORYBOARD_BASIS_VERSION,
    inspect_project_schema,
    needs_storyboard_upgrade,
    parse_project_schema_version,
)

logger = logging.getLogger(__name__)

CURRENT_SCHEMA_VERSION = CURRENT_PROJECT_SCHEMA_VERSION

_DRAFT_BACKUP_NAMES: tuple[str, ...] = (
    "step1_normalized_script.json",
    "step1_normalized_script.invalid.json",
    "step1_normalized_script.md",
    "step1_segments.json",
    "step1_segments.invalid.json",
    "step1_segments.md",
    "step1_reference_units.json",
    "step1_reference_units.invalid.json",
    "step1_reference_units.md",
    "step2_reference_script.invalid.json",
    *v22_to_v23.PLAN_FILES,
    "prompt_authoring_reference_script.invalid.json",
)

MIGRATORS: dict[int, Callable[[Path], v22_to_v23.Upgrade]] = {22: v22_to_v23.migrate}


@dataclass
class MigrationSummary:
    migrated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def _load_schema_version(project_dir: Path) -> int:
    pj = project_dir / "project.json"
    if not pj.exists():
        return -1
    try:
        data = json.loads(pj.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("project.json 必须包含对象")
        return parse_project_schema_version(data)
    except Exception as exc:
        logger.warning("project.json 损坏或 schema_version 不可解析，跳过：%s（%s）", project_dir, exc)
        return -1


def migrate_project_dir(
    project_dir: Path,
    *,
    restoring_snapshot: bool = False,
) -> bool:
    """将单个项目目录升级到 CURRENT_SCHEMA_VERSION，返回是否实际改动磁盘。

    - 非项目目录（缺少 ``project.json``）返回 ``False``；
    - 低于 ``MIN_SUPPORTED_PROJECT_SCHEMA_VERSION``（``v22`` / ``v0.40.0``）、高于当前版本或
      ``schema_version`` 损坏的项目在写入任何文件前直接抛 :class:`UnsupportedProjectSchemaError`；
    - 已是当前版本时，按需平移早期 v23 的分镜图登记，将逻辑 ``versions/versions.json`` 激活进 SQLite 历史并收尾未完成的迁移报告。
    """
    status = inspect_project_schema(project_dir, current_version=CURRENT_SCHEMA_VERSION)
    if status.state == "missing":
        return False
    if status.state in {"too_old", "too_new", "invalid"}:
        raise UnsupportedProjectSchemaError(
            status.version if status.version is not None else -1,
            reason=status.reason,
            project_name=project_dir.name,
        )
    assert status.version is not None
    version = status.version
    if version == CURRENT_SCHEMA_VERSION and not history_recovery_required(project_dir):
        changed = False
        if not restoring_snapshot and current_history_needs_activation(project_dir):
            changed = activate_current_history(project_dir)
        if status.legacy_storyboards:
            with project_metadata_lock(project_dir):
                changed |= _upgrade_development_storyboards(project_dir)
        _finish_unfinished_report(project_dir)
        return changed

    # 激活历史库后才有项目写入日志。回收站的结构快照只改一次性暂存树，不激活历史库。
    with project_metadata_lock(project_dir, journal=False):
        if not restoring_snapshot and current_history_needs_activation(project_dir):
            activate_current_history(project_dir)
        finish_history_upgrade(project_dir)
        with project_metadata_lock(project_dir):
            # 日志可能刚把已经写下的版本号回滚到了 v22，必须在恢复之后重读。
            version = _load_schema_version(project_dir)
            if version == CURRENT_SCHEMA_VERSION:
                _finish_unfinished_report(project_dir)
                return _upgrade_development_storyboards(project_dir)
            migrator = MIGRATORS.get(version)
            if migrator is None:
                raise RuntimeError(f"no migrator from v{version}")
            project_file = project_dir / "project.json"
            ensure_versioned_backup(project_file, version)
            upgrade = migrator(project_dir)
            previous = load_migration_report(project_dir)
            report = build_migration_report(
                None,
                previous=previous if previous and not previous.acknowledged_at else None,
                from_schema_version=version,
                to_schema_version=CURRENT_SCHEMA_VERSION,
                adjusted=upgrade.adjusted,
                complete=False,
            )
            report.skipped = list(merge_skipped(report.skipped, upgrade.skipped))
            write_migration_report(project_dir, report)
            upgrade.project["schema_version"] = CURRENT_SCHEMA_VERSION
            atomic_write_json(project_file, upgrade.project)
            report.complete = True
            write_migration_report(project_dir, report)
    return True


def _upgrade_development_storyboards(root: Path) -> bool:
    """只检查一次，避免后续编辑使过期登记碰巧匹配旧口径。"""
    path = root / "project.json"
    project = load_json(path)
    if not needs_storyboard_upgrade(project):
        return False
    apply = v22_to_v23.prepare_formal_scripts(v22_to_v23.Upgrade(root, project, dict(project)))
    ensure_versioned_backup(path, 23)
    if apply is not None:
        apply()
    project["storyboard_basis_version"] = STORYBOARD_BASIS_VERSION
    atomic_write_json(path, project)
    return True


def _finish_unfinished_report(project_dir: Path) -> None:
    """项目已在当前版本、报告却仍未完成时补写成完成的报告；写不下只记日志，下次启动再补。"""
    try:
        finish_history_upgrade(project_dir)
        complete_migration_report(project_dir, to_schema_version=CURRENT_SCHEMA_VERSION)
    except OSError as exc:
        logger.warning("无法补写未完成的迁移报告：%s（%s）", project_dir, exc)


def _append_error_log(project_dir: Path, tb: str) -> None:
    """Keep the full traceback out of the user-facing verdict but on disk for support."""
    error_log = DataRootLayout.for_project_dir(project_dir).project_migration_error_log_path
    try:
        error_log.parent.mkdir(parents=True, exist_ok=True)
        with error_log.open("a", encoding="utf-8") as handle:
            handle.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {project_dir.name}\n{tb}\n")
    except OSError as exc:
        logger.warning("无法写入迁移错误日志：%s（%s）", error_log, exc)


def migrate_project_with_verdict(project_dir: Path) -> MigrationFailureRecord | None:
    """Run the chain for one project and persist the verdict beside its data.

    Returns ``None`` once the project sits at the current schema — the previous
    verdict, if any, is cleared — or the recorded failure. Projects older than
    ``MIN_SUPPORTED_PROJECT_SCHEMA_VERSION`` (v22 / v0.40.0) are refused before
    writing any file inside ``project_dir`` and return an actionable verdict
    derived directly from ``project.json``.
    """
    try:
        migrate_project_dir(project_dir)
    except UnsupportedProjectSchemaError as exc:
        logger.error(
            "项目 %s 的结构版本不兼容（schema_version=%d），已拒绝自动迁移且未修改任何文件：%s",
            project_dir.name,
            exc.schema_version,
            exc.violation,
        )
        return incompatible_schema_record(exc.schema_version, exc.violation)
    except Exception as exc:
        logger.error("迁移失败 %s: %s", project_dir.name, exc)
        _append_error_log(project_dir, traceback.format_exc())
        return record_migration_failure(project_dir, exc, schema_version=_load_schema_version(project_dir))
    version = _load_schema_version(project_dir)
    if version != CURRENT_SCHEMA_VERSION:
        return record_migration_failure(
            project_dir,
            ProjectMigrationError(
                f"schema version {version} did not reach v{CURRENT_SCHEMA_VERSION}",
                file="project.json",
            ),
            schema_version=version,
        )
    clear_migration_failure(project_dir)
    return None


def run_project_migrations(projects_dir: Path) -> MigrationSummary:
    """扫项目目录下每个项目，升级到 CURRENT_SCHEMA_VERSION。"""
    summary = MigrationSummary()
    if not projects_dir.exists():
        return summary

    for child in list_project_dirs(projects_dir):
        status = inspect_project_schema(child, current_version=CURRENT_SCHEMA_VERSION)
        if status.state == "missing":
            continue
        try:
            if status.state in {"too_old", "too_new", "invalid"}:
                migrate_project_with_verdict(child)
                summary.failed.append(child.name)
                continue
            assert status.version is not None
            version = status.version
            if version == CURRENT_SCHEMA_VERSION and not (
                history_recovery_required(child) or current_history_needs_activation(child) or status.legacy_storyboards
            ):
                clear_migration_failure(child)
                _finish_unfinished_report(child)
                summary.skipped.append(child.name)
                continue

            if migrate_project_with_verdict(child) is None:
                summary.migrated.append(child.name)
            else:
                summary.failed.append(child.name)
        except OSError as exc:
            logger.error("迁移裁决无法落盘 %s：%s", child.name, exc)
            summary.failed.append(child.name)

    return summary


def _unlink_expired_backup_entry(entry: os.DirEntry[str], cutoff: float) -> None:
    if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
        return
    try:
        if entry.stat(follow_symlinks=False).st_mtime < cutoff:
            os.unlink(entry.path)
    except OSError:
        logger.warning("无法删除备份：%s", entry.path)


def _cleanup_timeline_backups(
    project_dir: Path,
    allowed_versions: frozenset[str],
    cutoff: float,
) -> None:
    """Single-pass ``os.scandir`` cleanup for ``edit_timelines/<episode>/*.json.bak.v*``."""
    root = project_dir / "edit_timelines"
    try:
        if root.is_symlink() or not root.is_dir():
            return
        with os.scandir(root) as root_it:
            subdirs = [
                entry.path for entry in root_it if not entry.is_symlink() and entry.is_dir(follow_symlinks=False)
            ]
    except OSError:
        return
    for subdir in subdirs:
        try:
            with os.scandir(subdir) as it:
                entries = list(it)
        except OSError:
            continue
        bak_entries = [entry for entry in entries if ".bak.v" in entry.name and not entry.is_symlink()]
        if not bak_entries:
            continue
        eligible_bases: set[str] = set()
        for entry in entries:
            if entry.is_symlink():
                continue
            name = entry.name
            if name.endswith(".json") and not name.startswith("."):
                eligible_bases.add(name)
            elif ".json.bak.v" in name:
                eligible_bases.add(name.partition(".bak.v")[0])
        for entry in bak_entries:
            parsed = parse_versioned_backup_name(entry.name)
            if parsed is None:
                continue
            base, ver_str = parsed
            if base in eligible_bases and ver_str in allowed_versions:
                _unlink_expired_backup_entry(entry, cutoff)


def _cleanup_snapshot_backups(project_dir: Path, cutoff: float) -> None:
    """Single-pass ``os.scandir`` cleanup for ``source/snapshots/*.bak.v22-*``."""
    snapshots_dir = project_dir / "source" / "snapshots"
    try:
        with os.scandir(snapshots_dir) as it:
            candidates = [entry for entry in it if ".bak.v22-" in entry.name]
    except OSError:
        return
    for entry in candidates:
        parsed = parse_versioned_backup_name(entry.name)
        if parsed is None or parsed[1] != "22":
            continue
        path = Path(entry.path)
        if path.resolve() != path.absolute():
            continue
        _unlink_expired_backup_entry(entry, cutoff)


def _cleanup_use_tts_backups(project_dir: Path, cutoff: float) -> None:
    """Single-pass ``os.scandir`` cleanup for ``(subtitles|presentations)/episode_*/*.use_tts.json`` v20 backups."""
    for folder in ("subtitles", "presentations"):
        folder_dir = project_dir / folder
        try:
            with os.scandir(folder_dir) as folder_it:
                ep_dirs = [
                    entry.path
                    for entry in folder_it
                    if entry.name.startswith("episode_") and entry.is_dir(follow_symlinks=False)
                ]
        except OSError:
            continue
        for ep_dir in ep_dirs:
            try:
                with os.scandir(ep_dir) as it:
                    entries = list(it)
            except OSError:
                continue
            bak_entries = [entry for entry in entries if ".use_tts.json.bak.v20-" in entry.name]
            if not bak_entries:
                continue
            valid_sources: set[str] = set()
            for entry in entries:
                if entry.name.endswith(".use_tts.json"):
                    src_path = Path(entry.path)
                    if src_path.resolve() == src_path.absolute():
                        valid_sources.add(entry.name)
            if not valid_sources:
                continue
            for entry in bak_entries:
                parsed = parse_versioned_backup_name(entry.name)
                if parsed is None or parsed[1] != "20":
                    continue
                if parsed[0] in valid_sources:
                    _unlink_expired_backup_entry(entry, cutoff)


def _register_backup_target(
    dir_targets: dict[Path, dict[str, set[str]]],
    parent: Path,
    base_name: str,
    versions: frozenset[str],
) -> None:
    if not versions:
        return
    by_base = dir_targets.setdefault(parent, {})
    existing = by_base.get(base_name)
    if existing is None:
        by_base[base_name] = set(versions)
    else:
        existing.update(versions)


def cleanup_stale_backups(
    projects_dir: Path,
    max_age_days: int = 7,
    *,
    stop_event: threading.Event | None = None,
) -> None:
    """删除超过 max_age_days、且可归属到迁移输入的版本化备份与目录交换中间目录。"""
    if not projects_dir.exists():
        return
    cutoff = time.time() - max_age_days * 86400
    cleanup_completed_swap_dirs(
        projects_dir,
        cutoff,
        current_version=CURRENT_SCHEMA_VERSION,
        stop_event=stop_event,
    )
    for project_dir in list_project_dirs(projects_dir):
        if stop_event is not None and stop_event.is_set():
            return
        project_file = project_dir / "project.json"
        try:
            project_data: object = json.loads(project_file.read_text(encoding="utf-8"))
        except OSError, UnicodeDecodeError, ValueError:
            continue
        status = inspect_project_schema(
            project_dir,
            project=project_data,
            current_version=CURRENT_SCHEMA_VERSION,
        )
        if status.state != "supported" or status.version != CURRENT_SCHEMA_VERSION:
            continue
        schema_version = status.version
        project_backup_versions = frozenset(
            str(version) for version in range(CURRENT_SCHEMA_VERSION) if version < schema_version
        )
        storyboard_versions = (
            project_backup_versions if status.legacy_storyboards else (project_backup_versions | {"23"})
        )
        versions_json_versions = (
            (project_backup_versions | {str(SQLITE_HISTORY_SCHEMA_VERSION)})
            if schema_version >= SQLITE_HISTORY_SCHEMA_VERSION
            else project_backup_versions
        )

        # Group expected (directory -> {base_name -> allowed_version_strs}) so every candidate
        # directory is scanned at most once via os.scandir instead of O(files * versions) globs.
        dir_targets: dict[Path, dict[str, set[str]]] = {}

        _register_backup_target(dir_targets, project_dir, "project.json", storyboard_versions)
        _register_backup_target(dir_targets, project_dir, ".arcreel_artifacts.json", storyboard_versions)
        _register_backup_target(dir_targets, project_dir, "clues", frozenset({"0"}))
        _register_backup_target(dir_targets, project_dir / "versions", "versions.json", versions_json_versions)

        episodes = project_data.get("episodes") if isinstance(project_data, Mapping) else None
        if isinstance(episodes, list):
            existing_draft_dirs: set[str] = set()
            drafts_root = project_dir / "drafts"
            try:
                with os.scandir(drafts_root) as drafts_it:
                    existing_draft_dirs = {entry.name for entry in drafts_it if entry.is_dir(follow_symlinks=True)}
            except OSError:
                pass
            draft_targets: dict[str, set[str]] | None = None
            for episode in episodes:
                if not isinstance(episode, dict):
                    continue
                script_file = episode.get("script_file")
                if isinstance(script_file, str) and script_file:
                    source = try_safe_join(project_dir, script_file)
                    if source is not None:
                        _register_backup_target(dir_targets, source.parent, source.name, storyboard_versions)
                episode_num = parse_positive_episode_num(episode.get("episode"))
                if episode_num is not None:
                    drafts_dir = episode_drafts_dir(project_dir, episode_num)
                    if drafts_dir.parent == drafts_root and drafts_dir.name not in existing_draft_dirs:
                        continue
                    existing_map = dir_targets.get(drafts_dir)
                    if existing_map is None:
                        if draft_targets is None:
                            draft_targets = {name: set(storyboard_versions) for name in _DRAFT_BACKUP_NAMES}
                        dir_targets[drafts_dir] = {k: set(v) for k, v in draft_targets.items()}
                    else:
                        for name in _DRAFT_BACKUP_NAMES:
                            _register_backup_target(dir_targets, drafts_dir, name, storyboard_versions)

        for directory, allowed_by_base in dir_targets.items():
            for entry, base_name, ver_str in scan_versioned_backup_entries(directory, allowed_by_base):
                if directory == project_dir and base_name == "clues" and ver_str == "0":
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                    try:
                        if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                            shutil.rmtree(entry.path, ignore_errors=True)
                    except OSError:
                        logger.warning("无法删除 clues 备份：%s", entry.path)
                    continue
                _unlink_expired_backup_entry(entry, cutoff)

        _cleanup_timeline_backups(project_dir, project_backup_versions, cutoff)
        if schema_version > 22:
            _cleanup_snapshot_backups(project_dir, cutoff)
        if schema_version > 20:
            _cleanup_use_tts_backups(project_dir, cutoff)
