"""原文类型独立于创作类型。切分时将来源文件的类型复制到新集。"""

from collections.abc import Iterable, Mapping
from typing import Any, Literal, TypeGuard

from lib.episode.episode_sources import (
    WHOLE_SOURCE_FILES_KEY,
    SourceOrigin,
    episode_entry,
    episode_source_origin,
    whole_source_files,
)

SourceKind = Literal["novel", "screenplay"]

SOURCE_KINDS: tuple[SourceKind, ...] = ("novel", "screenplay")

DEFAULT_SOURCE_KIND: SourceKind = "novel"

SOURCE_KIND_FIELD = "source_kind"


def is_source_kind(value: object) -> TypeGuard[SourceKind]:
    return isinstance(value, str) and value in SOURCE_KINDS


def _recorded(raw: Mapping[str, Any] | None) -> SourceKind:
    value = raw.get(SOURCE_KIND_FIELD) if raw is not None else None
    return value if is_source_kind(value) else DEFAULT_SOURCE_KIND


def _whole_source_item(project: Mapping[str, Any], rel: str) -> Mapping[str, Any] | None:
    raw = project.get(WHOLE_SOURCE_FILES_KEY)
    return next(
        (
            item
            for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, Mapping) and item.get("source_file") == rel
        ),
        None,
    )


def whole_source_file_kind(project: Mapping[str, Any], rel: str) -> SourceKind | None:
    """整本源文文件 ``rel`` 的类型；文件不在清单里时为 None。"""
    if rel not in whole_source_files(project):
        return None
    return _recorded(_whole_source_item(project, rel))


def entry_source_kind(project: Mapping[str, Any], entry: Mapping[str, Any]) -> SourceKind | None:
    return _recorded(entry) if episode_source_origin(entry) is SourceOrigin.OWN else None


def episode_source_kind(project: Mapping[str, Any], episode: int) -> SourceKind | None:
    """集 ID 为 ``episode`` 的集的类型，规则同 :func:`entry_source_kind`；集不在账本里时为 None。"""
    entry = episode_entry(project, episode)
    return None if entry is None else entry_source_kind(project, entry)


def _all_source_kinds(project: Mapping[str, Any]) -> Iterable[SourceKind]:
    own = [entry for entry in project.get("episodes", []) if episode_source_origin(entry) is SourceOrigin.OWN]
    if own:
        yield from map(_recorded, own)
    else:
        for rel in whole_source_files(project):
            yield _recorded(_whole_source_item(project, rel))


def project_overview_source_kind(project: Mapping[str, Any]) -> SourceKind:
    """项目概览按哪种类型生成：本次读取的原文同一类型时取该类型，否则按小说。"""
    kinds = set(_all_source_kinds(project))
    return kinds.pop() if len(kinds) == 1 else DEFAULT_SOURCE_KIND


def record_episode_kind(project: Mapping[str, Any], entry: dict[str, Any], kind: SourceKind | None) -> None:
    entry[SOURCE_KIND_FIELD] = kind or DEFAULT_SOURCE_KIND
