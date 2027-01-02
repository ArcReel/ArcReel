"""资源路径解析器 — 「资源类型 → 项目内相对路径」的唯一真相源。

纯函数，不读盘、不持有项目状态。独家拥有各资源类型的子目录、文件名模板、
扩展名，以及 storyboards/end_frames/videos（``scene_``）、audio（``segment_``）的文件名前缀。

写侧（MediaGenerator）、版本回溯（versions 路由）、导入修复（project_archive）、
版本管理（VersionManager）都从这里取形状，避免副本各自漂移。越界校验不在此处，
由调用方拼绝对路径时自行负责。
"""

from collections.abc import Collection
from dataclasses import dataclass


@dataclass(frozen=True)
class ResourcePattern:
    """单一资源类型的路径形状。

    ``id_segments`` 是 resource id 占用的路径段数：默认 1（id 就是文件名主体）；
    衍生资产图为 2（id 写作 ``本体名/衍生名``，本体名是一级目录）。
    """

    subdir: str
    extension: str
    prefix: str = ""
    id_segments: int = 1


END_FRAME_RESOURCE_TYPE = "end_frames"

CHARACTER_DERIVATIVE_RESOURCE_TYPE = "character_derivatives"
SCENE_DERIVATIVE_RESOURCE_TYPE = "scene_derivatives"

_PATTERNS: dict[str, ResourcePattern] = {
    "storyboards": ResourcePattern("storyboards", ".png", prefix="scene_"),
    END_FRAME_RESOURCE_TYPE: ResourcePattern(END_FRAME_RESOURCE_TYPE, ".png", prefix="scene_"),
    "videos": ResourcePattern("videos", ".mp4", prefix="scene_"),
    "character_views": ResourcePattern("characters/views", ".png", id_segments=3),
    "characters": ResourcePattern("characters", ".png"),
    "scenes": ResourcePattern("scenes", ".png"),
    "props": ResourcePattern("props", ".png"),
    "products": ResourcePattern("products", ".png"),
    "grids": ResourcePattern("grids", ".png"),
    "reference_videos": ResourcePattern("reference_videos", ".mp4"),
    "audio": ResourcePattern("audio", ".wav", prefix="segment_"),
    SCENE_DERIVATIVE_RESOURCE_TYPE: ResourcePattern("scenes/derivatives", ".png", id_segments=2),
    CHARACTER_DERIVATIVE_RESOURCE_TYPE: ResourcePattern("characters/derivatives", ".png", id_segments=2),
}

RESOURCE_TYPES: tuple[str, ...] = tuple(_PATTERNS)


def _pattern(resource_type: str) -> ResourcePattern:
    pattern = _PATTERNS.get(resource_type)
    if pattern is None:
        raise ValueError(f"不支持的资源类型: {resource_type}")
    return pattern


def resource_relative_path(resource_type: str, resource_id: str) -> str:
    """返回资源在项目内的相对路径（posix，正斜杠）。

    storyboards/end_frames/videos 形如 ``storyboards/scene_{id}.png``、audio 形如 ``audio/segment_{id}.wav``；
    其余 ``{subdir}/{id}{ext}``。未知类型抛 ``ValueError``。
    """
    pattern = _pattern(resource_type)
    filename = f"{pattern.prefix}{resource_id}"
    return f"{pattern.subdir}/{filename}{pattern.extension}"


def resource_extension(resource_type: str) -> str:
    """返回资源类型的文件扩展名（含点，如 ``.png``）。未知类型抛 ``ValueError``。"""
    return _pattern(resource_type).extension


def resource_id_segments(resource_type: str) -> int:
    """返回该资源类型的 resource id 占用的路径段数。未知类型抛 ``ValueError``。"""
    return _pattern(resource_type).id_segments


def version_snapshot_dir(resource_type: str) -> str:
    """返回该资源类型版本快照桶的项目内相对目录（posix）。未知类型抛 ``ValueError``。"""
    return f"versions/{_pattern(resource_type).subdir}"


def version_snapshot_relative_path(resource_type: str, resource_id: str, *, version: int, timestamp: str) -> str:
    """返回一份版本快照在项目内的相对路径（posix）。

    形如 ``versions/{subdir}/{id 的前置段}/{id 末段}_v{n}_{timestamp}{ext}``：多段 id
    的前置段原样成为目录层级，与当前图 ``{subdir}/{id}{ext}`` 的层级一一对应。
    未知类型抛 ``ValueError``。
    """
    pattern = _pattern(resource_type)
    parent, _, stem = resource_id.rpartition("/")
    parent_prefix = f"{parent}/" if parent else ""
    return f"versions/{pattern.subdir}/{parent_prefix}{stem}_v{version}_{timestamp}{pattern.extension}"


def resource_of_path(rel: str) -> tuple[str, str] | None:
    """:func:`resource_relative_path` 的逆运算：项目内相对路径对应的 ``(资源类型, 资源 ID)``，不是资源当前文件时返回 ``None``。

    子目录更深的类型先匹配：``characters/derivatives/a/b.png`` 是衍生 ``a/b``，不是角色 ``derivatives/a/b``。
    """
    for resource_type, pattern in sorted(_PATTERNS.items(), key=lambda item: -item[1].subdir.count("/")):
        head = f"{pattern.subdir}/{pattern.prefix}"
        if not (rel.startswith(head) and rel.endswith(pattern.extension)):
            continue
        resource_id = rel[len(head) : len(rel) - len(pattern.extension)]
        if resource_id and resource_id.count("/") == pattern.id_segments - 1:
            return resource_type, resource_id
    return None


def formal_resource_keys_for_path(rel: str, *, exclude_types: Collection[str] = ()) -> tuple[tuple[str, str], ...]:
    """反查所有可能由 :func:`resource_relative_path` 产出 ``rel`` 的 ``(资源类型, 资源 ID)``。"""
    matches: list[tuple[str, str]] = []
    for resource_type, pattern in _PATTERNS.items():
        if resource_type in exclude_types:
            continue
        head = f"{pattern.subdir}/{pattern.prefix}"
        tail = pattern.extension
        if rel.startswith(head) and rel.endswith(tail) and len(rel) >= len(head) + len(tail):
            matches.append((resource_type, rel[len(head) : len(rel) - len(tail)]))
    return tuple(matches)
