"""Runner: 扫描 projects/ 并按版本顺序跑迁移器。

ArcReel 1.0.0 将项目结构兼容底线定在 ``v0.40.0``（``schema_version == 22``）：
- ``schema_version < 22``（含缺失版本号）在写入任何文件前直接拒绝，提示先在 ``v0.40.0`` 中打开/导入并升级；
- ``schema_version == 22`` 按需通过 :mod:`lib.project.history_activation` 激活逻辑版本历史并补完未完成的迁移报告；
- 后续 ``v22 → v23`` 及更高版本的单跳迁移在此注册进 :data:`MIGRATORS`。
"""

import json
import logging
import shutil
import time
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from lib.episode.episode_ledger import parse_positive_episode_num
from lib.episode.episode_paths import episode_drafts_dir
from lib.infra.data_root_layout import DataRootLayout, list_project_dirs
from lib.infra.path_safety import try_safe_join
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
    ArtifactBackfillOutcome,
    MigrationAdjustment,
    MigrationReport,
    build_migration_report,
    complete_migration_report,
    load_migration_report,
    merge_skipped,
    write_migration_report,
)
from lib.project.project_migrations.backups import (
    ensure_versioned_backup,
    versioned_backup_candidates,
)
from lib.project.project_migrations.staged_swap import cleanup_completed_swap_dirs
from lib.project.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
    SQLITE_HISTORY_SCHEMA_VERSION,
    inspect_project_schema,
    parse_project_schema_version,
    project_schema_uses_sqlite_history,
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
    "script_plan_normalized_script.json",
    "script_plan_normalized_script.invalid.json",
    "script_plan_normalized_script.md",
    "script_plan_segments.json",
    "script_plan_segments.invalid.json",
    "script_plan_segments.md",
    "script_plan_reference_units.json",
    "script_plan_reference_units.invalid.json",
    "script_plan_reference_units.md",
    "prompt_authoring_reference_script.invalid.json",
)

MIGRATORS: dict[int, Callable[[Path], ArtifactBackfillOutcome | None]] = {}
_MIGRATORS_WITH_OWNED_BACKUP: frozenset[int] = frozenset()
_MIGRATOR_PREFLIGHTS: dict[int, Callable[[Path], None]] = {}


def _bound_script_sources(project_dir: Path) -> tuple[Path, ...]:
    """Resolve every script-shaped source whose versioned backups may be reaped."""
    try:
        project = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, ValueError:
        return ()
    episodes = project.get("episodes") if isinstance(project, dict) else None
    if not isinstance(episodes, list):
        return ()
    sources: list[Path] = []
    for episode in episodes:
        if not isinstance(episode, dict):
            continue
        script_file = episode.get("script_file")
        if isinstance(script_file, str) and script_file:
            source = try_safe_join(project_dir, script_file)
            if source is not None:
                sources.append(source)
        episode_num = parse_positive_episode_num(episode.get("episode"))
        if episode_num is not None:
            drafts_dir = episode_drafts_dir(project_dir, episode_num)
            sources.extend(drafts_dir / name for name in _DRAFT_BACKUP_NAMES)
    return tuple(sources)


def _timeline_backup_sources(project_dir: Path) -> Iterator[Path]:
    """剪辑时间线备份对应的源路径：现存的时间线文件，加上源文件已删、只剩备份的时间线。"""
    root = project_dir / "edit_timelines"
    if not root.is_dir() or root.is_symlink():
        return
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.is_symlink():
            continue
        names = {
            path.name for path in directory.glob("*.json") if not path.is_symlink() and not path.name.startswith(".")
        }
        names.update(
            path.name.partition(".bak.v")[0] for path in directory.glob("*.json.bak.v*") if not path.is_symlink()
        )
        yield from (directory / name for name in sorted(names))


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


def _backup_project_json(project_dir: Path, from_version: int) -> None:
    """同一起点版本、内容相同的 ``project.json`` 只留一份备份。"""
    ensure_versioned_backup(project_dir / "project.json", from_version)


def migrate_project_dir(
    project_dir: Path,
    *,
    restoring_snapshot: bool = False,
) -> bool:
    """将单个项目目录升级到 CURRENT_SCHEMA_VERSION，返回是否实际改动磁盘。

    - 非项目目录（缺少 ``project.json``）返回 ``False``；
    - 低于 ``MIN_SUPPORTED_PROJECT_SCHEMA_VERSION``（``v22`` / ``v0.40.0``）、高于当前版本或
      ``schema_version`` 损坏的项目在写入任何文件前直接抛 :class:`UnsupportedProjectSchemaError`；
    - 已是当前版本时，按需将逻辑 ``versions/versions.json`` 激活进 SQLite 历史并收尾未完成的迁移报告。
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
    if version == CURRENT_SCHEMA_VERSION:
        changed = False
        if (
            project_schema_uses_sqlite_history(version)
            and not restoring_snapshot
            and current_history_needs_activation(project_dir)
        ):
            changed = activate_current_history(project_dir)
        _finish_unfinished_report(project_dir)
        return changed

    start_version = version
    outcome: ArtifactBackfillOutcome | None = None
    carried = load_migration_report(project_dir)
    if carried is not None and not carried.complete:
        start_version = min(start_version, carried.from_schema_version)
        adjusted: list[MigrationAdjustment] = list(carried.adjusted)
    else:
        adjusted = []
    try:
        initial_version = version
        while version < CURRENT_SCHEMA_VERSION:
            preflight = _MIGRATOR_PREFLIGHTS.get(version)
            if preflight:
                preflight(project_dir)
            if (
                version == initial_version
                and project_schema_uses_sqlite_history(version)
                and not restoring_snapshot
                and current_history_needs_activation(project_dir)
            ):
                activate_current_history(project_dir, record=adjusted)
            if version not in _MIGRATORS_WITH_OWNED_BACKUP:
                _backup_project_json(project_dir, version)
            migrator = MIGRATORS.get(version)
            if not migrator:
                raise RuntimeError(f"no migrator from v{version}")
            step_outcome = migrator(project_dir)
            if step_outcome is not None:
                if step_outcome.preserve_previous_skips:
                    previous_report = load_migration_report(project_dir) if outcome is None else None
                    previous_skips = (
                        outcome.skipped
                        if outcome is not None
                        else (previous_report.skipped if previous_report is not None else ())
                    )
                    still_skipped = [skip for skip in previous_skips if skip.identity not in step_outcome.resolved]
                    step_outcome = ArtifactBackfillOutcome(
                        registered=step_outcome.registered,
                        skipped=merge_skipped(still_skipped, step_outcome.skipped),
                        resolved=step_outcome.resolved,
                    )
                outcome = step_outcome
            version += 1
        if outcome is not None or adjusted:
            write_migration_report(
                project_dir,
                build_migration_report(
                    outcome,
                    previous=carried,
                    from_schema_version=start_version,
                    to_schema_version=CURRENT_SCHEMA_VERSION,
                    adjusted=adjusted,
                ),
            )
        finish_history_upgrade(project_dir)
    except BaseException:
        finished = outcome if version >= CURRENT_SCHEMA_VERSION else None
        if adjusted or finished is not None:
            _record_unfinished_report(
                project_dir, finished, adjusted, previous=carried, from_version=start_version, to_version=version
            )
        raise
    return True


def _finish_unfinished_report(project_dir: Path) -> None:
    """项目已在当前版本、报告却仍未完成时补写成完成的报告；写不下只记日志，下次启动再补。"""
    try:
        finish_history_upgrade(project_dir)
        complete_migration_report(project_dir, to_schema_version=CURRENT_SCHEMA_VERSION)
    except OSError as exc:
        logger.warning("无法补写未完成的迁移报告：%s（%s）", project_dir, exc)


def _record_unfinished_report(
    project_dir: Path,
    outcome: ArtifactBackfillOutcome | None,
    adjusted: list[MigrationAdjustment],
    *,
    previous: MigrationReport | None,
    from_version: int,
    to_version: int,
) -> None:
    """链失败时留下已落盘的规整记录（链已走完时连同清单结果）；写不下只记日志，不盖过链本身的失败。"""
    try:
        write_migration_report(
            project_dir,
            build_migration_report(
                outcome,
                previous=previous,
                from_schema_version=from_version,
                to_schema_version=to_version,
                adjusted=adjusted,
                complete=False,
            ),
        )
    except OSError as exc:
        logger.warning("无法记下未完成迁移的规整记录：%s（%s）", project_dir, exc)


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
                project_schema_uses_sqlite_history(version) and current_history_needs_activation(child)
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


def cleanup_stale_backups(projects_dir: Path, max_age_days: int = 7) -> None:
    """删除超过 max_age_days、且可归属到迁移输入的版本化备份与目录交换中间目录。"""
    if not projects_dir.exists():
        return
    cutoff = time.time() - max_age_days * 86400
    cleanup_completed_swap_dirs(projects_dir, cutoff, current_version=CURRENT_SCHEMA_VERSION)
    for project_dir in list_project_dirs(projects_dir):
        status = inspect_project_schema(project_dir, current_version=CURRENT_SCHEMA_VERSION)
        if status.state != "supported" or status.version != CURRENT_SCHEMA_VERSION:
            continue
        schema_version = status.version
        project_backup_versions = tuple(
            version for version in range(CURRENT_SCHEMA_VERSION) if version < schema_version
        )
        sources = (
            (project_dir / "project.json", project_backup_versions),
            (
                project_dir / "versions" / "versions.json",
                (*project_backup_versions, SQLITE_HISTORY_SCHEMA_VERSION)
                if schema_version >= SQLITE_HISTORY_SCHEMA_VERSION
                else project_backup_versions,
            ),
            (project_dir / ".arcreel_artifacts.json", project_backup_versions),
            *((source, project_backup_versions) for source in _bound_script_sources(project_dir)),
            *((source, project_backup_versions) for source in _timeline_backup_sources(project_dir)),
            *(
                (source, (20,))
                for folder in ("subtitles", "presentations")
                for source in project_dir.glob(f"{folder}/episode_*/*.use_tts.json")
                if schema_version > 20 and source.resolve() == source.absolute()
            ),
        )
        for source, versions in sources:
            for bak in versioned_backup_candidates(source, versions):
                if bak.is_symlink() or not bak.is_file():
                    continue
                try:
                    if bak.stat().st_mtime < cutoff:
                        bak.unlink()  # hard-delete: infra -- 过期的迁移备份
                except OSError:
                    logger.warning("无法删除备份：%s", bak)
        for bak_dir in versioned_backup_candidates(project_dir / "clues", (0,)):
            if bak_dir.is_symlink() or not bak_dir.is_dir():
                continue
            try:
                if bak_dir.stat().st_mtime < cutoff:
                    shutil.rmtree(bak_dir, ignore_errors=True)  # hard-delete: infra -- 过期的迁移备份目录
            except OSError:
                logger.warning("无法删除 clues 备份：%s", bak_dir)
