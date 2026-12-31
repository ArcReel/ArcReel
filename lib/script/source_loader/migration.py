"""历史项目源文件编码迁移。

启动时由 server/app.py lifespan 调用：扫描 projects/<name>/source/*.{txt,md}，
非 UTF-8 文件用 SourceLoader 重编码并备份原文件到 source/raw/。
单文件失败被记录，不影响其它文件 / 项目 / server 启动。
"""

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from lib.episode.source_text import SOURCE_TEXT_SUFFIXES
from lib.infra.json_io import atomic_write_bytes

from .errors import SourceDecodeError
from .txt import decode_txt

logger = logging.getLogger(__name__)


@dataclass
class MigrationSummary:
    migrated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def migrate_project_source_encoding(project_dir: Path, *, continue_on_io_error: bool = False) -> MigrationSummary:
    """导入或恢复快照时必须上抛读写错误；启动迁移允许记录失败后继续处理其它文件。"""
    summary = MigrationSummary()
    source_dir = project_dir / "source"
    if not source_dir.exists():
        return summary

    for file_path in sorted(source_dir.iterdir()):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in SOURCE_TEXT_SUFFIXES:
            continue

        try:
            raw_bytes = file_path.read_bytes()
            try:
                raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                text, used_enc = decode_txt(raw_bytes)
            else:
                summary.skipped.append(file_path.name)
                continue

            backup_dir = source_dir / "raw"
            backup_dir.mkdir(exist_ok=True)
            backup_path = backup_dir / file_path.name
            if not backup_path.exists():
                atomic_write_bytes(backup_path, raw_bytes)
            atomic_write_bytes(file_path, text.replace("\n", os.linesep).encode("utf-8"))
        except (SourceDecodeError, OSError) as exc:
            if isinstance(exc, OSError) and not continue_on_io_error:
                raise
            logger.warning("迁移失败：%s（%s）", file_path, exc)
            summary.failed.append(file_path.name)
            continue

        logger.info(
            "迁移成功：%s（%s → utf-8），原文件备份到 %s",
            file_path,
            used_enc,
            backup_path,
        )
        summary.migrated.append(file_path.name)

    return summary


def migrate_project_source_encoding_once(project_dir: Path) -> dict:
    """对一个项目执行一次编码迁移，以 ``.arcreel/source_encoding_migrated`` 标记只做一次。

    启动时逐项目调用，恢复已删除项目时也调用。失败被捕获并写日志与 ``.arcreel/migration_errors.log``，不抛出。
    """
    marker_dir = project_dir / ".arcreel"
    marker = marker_dir / "source_encoding_migrated"
    if marker.exists():
        return {"skipped": True}
    try:
        result = migrate_project_source_encoding(project_dir, continue_on_io_error=True)
        marker_dir.mkdir(exist_ok=True)
        marker.touch()
        if result.failed:
            err_log = marker_dir / "migration_errors.log"
            err_log.write_text(
                "\n".join(f"FAILED: {name}" for name in result.failed) + "\n",
                encoding="utf-8",
            )
        return {
            "migrated": result.migrated,
            "skipped": result.skipped,
            "failed": result.failed,
        }
    except Exception as exc:
        logger.exception("源文件编码迁移失败 project=%s，已跳过", project_dir.name)
        try:
            marker_dir.mkdir(exist_ok=True)
            (marker_dir / "migration_errors.log").write_text(f"FATAL: {exc}\n", encoding="utf-8")
            marker.touch()
        except OSError:
            logger.warning("写入源文件编码迁移错误标记失败 project=%s", project_dir.name, exc_info=True)
        return {"error": str(exc)}
