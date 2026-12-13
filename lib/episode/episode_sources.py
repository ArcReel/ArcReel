"""整本原文按文件顺序追加。切分进度独立于各集原文与播出顺序。"""

import json
import logging
from collections.abc import Iterable, Mapping
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any, TypeGuard

from lib.episode.source_text import (
    SOURCE_TEXT_SUFFIXES,
    SourceDoc,
    is_episode_filename,
    normalize_source_text,
    parse_positive_episode_num,
)

logger = logging.getLogger(__name__)

SOURCE_ORIGIN_FIELD = "source_origin"

WHOLE_SOURCE_FILES_KEY = "whole_source_files"


SOURCE_REMAINING_KEY = "source_remaining"


class SourceOrigin(StrEnum):
    """一集的集原文来源。"""

    OWN = "own"
    NONE = "none"


SOURCE_ORIGINS: tuple[str, ...] = tuple(origin.value for origin in SourceOrigin)


def episode_source_origin(entry: Mapping[str, Any]) -> SourceOrigin:
    return SourceOrigin.OWN if entry.get(SOURCE_ORIGIN_FIELD) == "own" else SourceOrigin.NONE


def episode_entry(project: Mapping[str, Any], episode_id: int) -> Mapping[str, Any] | None:
    """账本里集 ID 为 ``episode_id`` 的第一个条目。"""
    return next(
        (entry for entry in _entries(project) if parse_positive_episode_num(entry.get("episode")) == episode_id),
        None,
    )


def _entries(project: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    raw = project.get("episodes")
    return [entry for entry in raw if isinstance(entry, Mapping)] if isinstance(raw, list) else []


def is_whole_source_file_path(value: object) -> TypeGuard[str]:
    """直接位于 ``source/`` 下、扩展名合法、非点 / 下划线前缀的项目相对 POSIX 路径。

    ``episode_N.txt`` 留给集文件：切出集的集文件由规划按集 ID 写出，整本源文用这个名字会被覆盖。
    """
    if not isinstance(value, str) or "\\" in value:
        return False
    path = PurePosixPath(value)
    return (
        len(path.parts) == 2
        and path.parts[0] == "source"
        and not path.name.startswith((".", "_"))
        and path.suffix.lower() in SOURCE_TEXT_SUFFIXES
        and not is_episode_filename(path.name)
    )


def whole_source_files(project: Mapping[str, Any]) -> list[str]:
    """整本源文的文件（项目相对路径），按清单顺序；形状非法或重复的元素跳过。"""
    raw = project.get(WHOLE_SOURCE_FILES_KEY)
    files: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        rel = item.get("source_file") if isinstance(item, Mapping) else None
        if is_whole_source_file_path(rel) and rel not in files:
            files.append(rel)
    return files


def _read_text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("源文件读取失败，按缺失处理：%s: %s", path, exc)
        return None


def discover_sources(project_dir: Path, project: Mapping[str, Any]) -> list[SourceDoc]:
    """整本源文的各个文件，按清单顺序给出规范化全文。

    读不到的文件（不存在、符号链接、非 UTF-8）跳过；``source/`` 目录本身是符号链接或目录联接时视为没有源文。
    """
    source_dir = project_dir / "source"
    if source_dir.is_symlink() or source_dir.is_junction() or not source_dir.is_dir():
        return []
    docs: list[SourceDoc] = []
    for rel in whole_source_files(project):
        path = project_dir / rel
        if path.is_symlink() or not path.is_file():
            continue
        text = _read_text_or_none(path)
        if text is not None:
            docs.append(SourceDoc(rel_path=rel, text=normalize_source_text(text)))
    return docs


def remaining_sources(project: Mapping[str, Any], docs: list[SourceDoc]) -> list[SourceDoc | None]:
    """从游标起跳过空白，遇到读不到的文件以 None 标记中断，不能据此认定已切完。"""
    if project.get("content_mode") == "ad":
        return []
    cursor = project.get("split_position")
    texts = {doc.rel_path: doc.text for doc in docs}
    if cursor and cursor["source_file"] not in texts:
        return [None]
    remaining: list[SourceDoc | None] = []
    for rel in whole_source_files(project):
        if cursor and cursor["source_file"] != rel:
            continue
        text = texts.get(rel)
        if text is None:
            remaining.append(None)
            break
        if cursor:
            text = text[cursor["offset"] :]
            cursor = None
        if text.strip():
            remaining.append(SourceDoc(rel, text))
    return remaining


def source_planning_inputs(project: Mapping[str, Any]) -> str:
    return json.dumps([project.get("content_mode"), project.get(WHOLE_SOURCE_FILES_KEY), project.get("split_position")])


def record_source_remaining(project_dir: Path, project: dict[str, Any]) -> None:
    project[SOURCE_REMAINING_KEY] = bool(remaining_sources(project, discover_sources(project_dir, project)))


def stored_source_remaining(project: Mapping[str, Any]) -> bool:
    """``project.json`` 记下的 :data:`SOURCE_REMAINING_KEY`；缺失或不是布尔值时按没有剩余原文。"""
    return project.get(SOURCE_REMAINING_KEY) is True


def archive_episode_file_path(path: Path) -> Path:
    """集文件的留底路径：下划线前缀 + ``.bak`` 尾缀，同名时追加序号。

    下划线前缀与 ``.bak`` 尾缀让留底文件既不是整本源文文件名，也不匹配 ``episode_N.txt``。
    """
    base = f"_{path.name}"
    candidate = path.with_name(f"{base}.bak")
    index = 1
    # exists() 对悬空符号链接返回 False，留底路径本身可能就是悬空链接，须一并视为占用
    while candidate.exists() or candidate.is_symlink():
        candidate = path.with_name(f"{base}.{index}.bak")
        index += 1
    return candidate
