"""引用索引：按项目数据的引用关系给项目内任意路径定角色（文件视图、未引用校验、Agent 删除共用）。

角色只由引用关系判定，不由路径推断。数据源：

- 产物清单（current 正式文件）、版本历史（历史版本）；
- ``project.json``（资产图、参考图、参考音频、风格参考图、BGM、分集账本、整本源文清单）；
- 剧本（分镜条目与视频单元的媒体、尾帧）和宫格记录。

例外是目录本身就是存储的内容：剪辑时间线按 ``edit_timelines/episode_N/<id>.json`` 存放，项目记忆在
``.arcreel/memory/``；Agent 配置是 profile 物化的落点 ``CLAUDE.md`` 与 ``.claude/``，项目独有、未登记进
物化清单的 skill 同样算 Agent 配置，所以不必读物化清单。
点前缀路径、迁移备份这类基础设施文件归 :attr:`FileRole.INFRASTRUCTURE`，文件视图不返回。

索引是构建那一刻的只读快照，不取锁；要据此删除的调用方在项目锁内重建一次再判定。
"""

import errno
import json
import os
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from lib.agent.agent_memory_paths import ARCREEL_DIRNAME, MEMORY_DIRNAME
from lib.artifacts.artifact_manifest import ArtifactKind, ProjectArtifactManifestAdapter
from lib.artifacts.manifest_types import TIMELINE_ARTIFACT_KINDS
from lib.bgm.library import PROJECT_BGM_FIELD
from lib.episode.episode_ids import item_id_episode
from lib.episode.episode_paths import (
    episode_source_relpath,
)
from lib.episode.episode_sources import (
    SourceOrigin,
    episode_source_origin,
    is_whole_source_file_path,
    whole_source_files,
)
from lib.project.asset_derivatives import (
    DERIVATIVE_RESOURCE_TYPES,
    derivative_asset_type_for_resource,
    derivative_resource_type,
)
from lib.project.asset_rename import named_file_fields
from lib.project.asset_types import ASSET_SPECS, DERIVATIVES_FIELD, normalize_asset_name
from lib.project.asset_views import VIEW_RESOURCE_TYPES, VIEWS_FIELD, AssetViewTarget
from lib.project.project_migrations.backups import is_versioned_backup_name
from lib.project.resource_paths import END_FRAME_RESOURCE_TYPE
from lib.script.script_models import get_generated_assets

__all__ = [
    "FileOwner",
    "FileReference",
    "FileRole",
    "ReferenceIndex",
    "find_active_tasks_referencing_material",
    "inspect_material_impact",
    "is_infrastructure_path",
    "scan_material_references",
]


class FileRole(StrEnum):
    """文件在项目中的角色。"""

    STRUCTURE = "structure"
    REFERENCED = "referenced"
    HISTORY = "history"
    UNREFERENCED = "unreferenced"
    DERIVED = "derived"
    AGENT_CONFIG = "agent_config"
    MEMORY = "memory"
    INFRASTRUCTURE = "infrastructure"


_ROLE_PRIORITY = {
    FileRole.STRUCTURE: 4,
    FileRole.REFERENCED: 3,
    FileRole.DERIVED: 2,
    FileRole.HISTORY: 1,
}


@dataclass(frozen=True, slots=True)
class FileOwner:
    """文件所属的界面对象，供「跳到所属界面」使用。

    ``kind``：``asset``（``asset_type`` + ``id`` 为资产名）、``segment`` / ``reference_unit``
    （``episode`` + ``id`` 为条目 ID）、``grid``、``episode``、``timeline``（``id`` 为时间线 ID）、
    ``source``（分集视图处理）、``memory``（``id`` 为记忆文件名）、``project``（项目设置）。
    """

    kind: str
    id: str | None = None
    episode: int | None = None
    asset_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in (
                ("kind", self.kind),
                ("id", self.id),
                ("episode", self.episode),
                ("asset_type", self.asset_type),
            )
            if value is not None
        }


@dataclass(frozen=True, slots=True)
class FileReference:
    role: FileRole
    owner: FileOwner | None = None
    current: bool = False


_PROJECT = FileOwner("project")
_SOURCE = FileOwner("source")
_UNREFERENCED = FileReference(FileRole.UNREFERENCED)
_INFRASTRUCTURE = FileReference(FileRole.INFRASTRUCTURE)
_AGENT_CONFIG = FileReference(FileRole.AGENT_CONFIG)

_TIMELINE_PATH_RE = re.compile(r"^edit_timelines/episode_[1-9]\d*/(tl-[0-9a-f]{8})\.json$")
_RENDER_RECORD_SUFFIX = ".render.json"
_ITEM_ARRAYS = (("segments", "segment_id"), ("scenes", "scene_id"), ("shots", "shot_id"), ("video_units", "unit_id"))
_ASSET_TYPE_BY_BUCKET = {spec.bucket_key: asset_type for asset_type, spec in ASSET_SPECS.items()}
_SEGMENT_RESOURCE_TYPES = frozenset({"storyboards", "videos", "audio", END_FRAME_RESOURCE_TYPE})
_ASSET_RESOURCE_TYPES = frozenset({*_ASSET_TYPE_BY_BUCKET, *DERIVATIVE_RESOURCE_TYPES})
_STORAGE_PREFIXES = tuple(
    (prefix, PurePosixPath(prefix).parts)
    for prefix in (
        "source/raw",
        "source",
        ".agents",
        ".claude",
        f"{ARCREEL_DIRNAME}/{MEMORY_DIRNAME}",
        f"{ARCREEL_DIRNAME}/skills",
    )
)


def is_infrastructure_path(rel: str) -> bool:
    """锁、迁移备份、清单与内部元数据：文件视图隐藏它们。

    ``CLAUDE.md`` / ``.claude/`` 是 Agent 配置，``.arcreel/memory/`` 是项目记忆，其余点前缀路径一律算基础设施。
    """
    parts = PurePosixPath(rel).parts
    if not parts:
        return False
    from lib.infra.project_write_journal import is_history_database_name

    if parts[0].lower() == "revisions":
        return True
    if len(parts) == 2 and parts[0] == "versions" and is_history_database_name(parts[1]):
        return True
    if parts[0] in {".agents", ".claude"}:
        return False
    if parts[:2] in {(ARCREEL_DIRNAME, MEMORY_DIRNAME), (ARCREEL_DIRNAME, "skills")} or parts == (ARCREEL_DIRNAME,):
        return any(part.startswith(".") for part in parts[2:])
    return any(part.startswith(".") or part == "__MACOSX" or is_versioned_backup_name(part) for part in parts)


def _normalize(value: object) -> str | None:
    """项目数据里记下的相对路径；外部 URL、绝对路径、点段与脏数据一律丢弃。"""
    if not isinstance(value, str) or not value or "\\" in value or "://" in value:
        return None
    path = PurePosixPath(value.removeprefix("./"))
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        return None
    return path.as_posix()


def _read_json(path: Path) -> Any:
    if not path.is_file() or path.is_symlink():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


class ReferenceIndex:
    """一个项目的引用快照：:meth:`role_of` 对任意项目内相对路径给出角色，:meth:`contains_resource` 判资源是否仍在。"""

    def __init__(self, project_dir: Path) -> None:
        self._project_dir = project_dir
        self._directory_entries: dict[Path, dict[str, bool]] = {}
        self._directory_inodes: dict[Path, dict[tuple[int, int], str]] = {}
        self._canonical_cache: dict[str, str] = {}
        self._refs: dict[str, FileReference] = {}
        self._resources: set[tuple[str, str]] = set()
        self._item_episodes: dict[str, int] = {}
        self._source_stems: dict[str, FileReference] = {}

    @classmethod
    def build(cls, project_dir: Path) -> ReferenceIndex:
        """读取项目数据构建索引。项目数据损坏时照常抛出：宁可拒绝，不把在用文件误判为未引用。"""
        index = cls(project_dir)
        project = _read_json(project_dir / "project.json") or {}
        index._mark("project.json", FileRole.STRUCTURE, _PROJECT)
        from lib.material.materials import INDEX, read_index

        index._mark(INDEX, FileRole.STRUCTURE, _PROJECT)
        for item in read_index(project_dir):
            index._mark(item.relative_path, FileRole.REFERENCED, FileOwner("material", item.id), current=True)
            index._resources.add(("materials", item.id))
        index._index_assets(project)
        index._index_project_files(project)
        index._index_scripts(project_dir, project)
        index._index_sources(project)
        index._index_manifest(project_dir)
        index._index_versions(project_dir)
        index._index_grid_records(project_dir)
        return index

    def reference_of(self, rel: str) -> FileReference:
        """项目内相对 POSIX 路径（文件）的角色与所属对象。"""
        rel = self._canonical(rel)
        if is_infrastructure_path(rel):
            return _INFRASTRUCTURE
        if rel in self._refs:
            return self._refs[rel]
        rel = self._storage_path(rel)
        parts = PurePosixPath(rel).parts
        if (
            parts[:2] == (ARCREEL_DIRNAME, "skills")
            or rel in {self._canonical("AGENTS.md"), self._canonical("CLAUDE.md"), self._canonical("skills-lock.json")}
            or parts[:1]
            in {
                (".agents",),
                (".claude",),
            }
        ):
            return _AGENT_CONFIG
        if parts[:2] == (ARCREEL_DIRNAME, MEMORY_DIRNAME) and len(parts) == 3:
            return FileReference(FileRole.MEMORY, FileOwner("memory", id=parts[2]))
        timeline = rel.lower()
        if _TIMELINE_PATH_RE.match(timeline) and self._canonical(timeline) == rel:
            episode = int(PurePosixPath(timeline).parts[1].removeprefix("episode_"))
            return FileReference(
                FileRole.STRUCTURE, FileOwner("timeline", id=PurePosixPath(timeline).stem, episode=episode)
            )
        if parts[:2] == ("source", "raw") and len(parts) == 3:
            return self._source_stems.get(PurePosixPath(rel).stem, FileReference(FileRole.UNREFERENCED, _SOURCE))
        if is_whole_source_file_path(rel):
            return FileReference(FileRole.UNREFERENCED, _SOURCE)
        return _UNREFERENCED

    def _storage_path(self, rel: str) -> str:
        """存储目录用标准拼写识别；只接受文件系统确认属于同一目录的别名。"""
        parts = PurePosixPath(rel).parts
        for prefix, expected in _STORAGE_PREFIXES:
            if self._canonical(prefix) == "/".join(parts[: len(expected)]):
                return "/".join((*expected, *parts[len(expected) :]))
        return rel

    def role_of(self, rel: str) -> FileRole:
        return self.reference_of(rel).role

    def contains_resource(self, resource_type: str, resource_id: str) -> bool:
        """资源（``lib/project/resource_paths`` 的资源类型 + 资源 ID）是否仍在项目数据中；资产名按 NFC 比对。"""
        # Slots belong to an existing look even before the first image is written.
        if resource_type in VIEW_RESOURCE_TYPES:
            try:
                resource_type, resource_id = AssetViewTarget.from_resource(resource_type, resource_id).primary_resource
            except ValueError:
                return False
        if resource_type in _ASSET_RESOURCE_TYPES:
            resource_id = normalize_asset_name(resource_id)
        return (resource_type, resource_id) in self._resources

    def _get_directory_entries(self, directory: Path) -> dict[str, bool]:
        entries = self._directory_entries.get(directory)
        if entries is None:
            with os.scandir(directory) as it:
                entries = {dirent.name: dirent.is_symlink() for dirent in it}
            self._directory_entries[directory] = entries
        return entries

    def _get_directory_inodes(self, directory: Path) -> dict[tuple[int, int], str]:
        inodes = self._directory_inodes.get(directory)
        if inodes is None:
            inodes = {}
            with os.scandir(directory) as it:
                for dirent in it:
                    try:
                        entry_stat = dirent.stat(follow_symlinks=False)
                        if not entry_stat.st_ino or not entry_stat.st_dev:
                            # Windows directory enumeration can omit file identity.
                            entry_stat = os.stat(dirent.path, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    inodes.setdefault((entry_stat.st_dev, entry_stat.st_ino), dirent.name)
            self._directory_inodes[directory] = inodes
        return inodes

    def _canonical(self, rel: str) -> str:
        """采用磁盘上的实际名称，统一大小写及 Unicode 别名，不合并独立存在的文件。"""
        cached = self._canonical_cache.get(rel)
        if cached is not None:
            return cached
        normalized = _normalize(rel)
        if normalized is None:
            self._canonical_cache[rel] = rel
            return rel
        directory = self._project_dir
        parts: list[str] = []
        try:
            for part in PurePosixPath(normalized).parts:
                entries = self._get_directory_entries(directory)
                is_symlink = entries.get(part)
                if is_symlink is not None:
                    if is_symlink:
                        self._canonical_cache[rel] = rel
                        return rel
                    actual_name = part
                else:
                    candidate = directory / part
                    candidate_stat = os.lstat(candidate)
                    if stat.S_ISLNK(candidate_stat.st_mode):
                        self._canonical_cache[rel] = rel
                        return rel
                    actual_name = self._get_directory_inodes(directory).get(
                        (candidate_stat.st_dev, candidate_stat.st_ino)
                    )
                    if actual_name is None:
                        self._canonical_cache[rel] = rel
                        return rel
                parts.append(actual_name)
                directory = directory / actual_name
        except FileNotFoundError, NotADirectoryError:
            self._canonical_cache[rel] = rel
            return rel
        except OSError as exc:
            if exc.errno != errno.ENAMETOOLONG:
                raise
            self._canonical_cache[rel] = rel
            return rel
        result = "/".join(parts)
        self._canonical_cache[rel] = result
        return result

    def _mark(self, rel: object, role: FileRole, owner: FileOwner | None = None, *, current: bool = False) -> None:
        path = _normalize(rel)
        if path is None:
            return
        path = self._canonical(path)
        existing = self._refs.get(path)
        if existing is None or _ROLE_PRIORITY[role] > _ROLE_PRIORITY[existing.role]:
            self._refs[path] = FileReference(role, owner, current)

    def _index_assets(self, project: Mapping[str, Any]) -> None:
        for asset_type, spec in ASSET_SPECS.items():
            bucket = project.get(spec.bucket_key)
            if not isinstance(bucket, Mapping):
                continue
            file_fields = named_file_fields(spec)
            for name, asset in bucket.items():
                if not isinstance(asset, Mapping):
                    continue
                owner = FileOwner("asset", id=str(name), asset_type=asset_type)
                self._resources.add((spec.bucket_key, normalize_asset_name(str(name))))
                for field in file_fields:
                    for value in _as_list(asset.get(field)):
                        self._mark(value, FileRole.REFERENCED, owner)
                self._index_views(asset, owner)
                derivatives = asset.get(DERIVATIVES_FIELD) if spec.supports_derivatives else None
                for derivative_name, derivative in (
                    (derivatives or {}).items() if isinstance(derivatives, Mapping) else ()
                ):
                    self._resources.add(
                        (derivative_resource_type(spec.asset_type), normalize_asset_name(f"{name}/{derivative_name}"))
                    )
                    if isinstance(derivative, Mapping):
                        self._mark(derivative.get(spec.sheet_field), FileRole.REFERENCED, owner)
                        self._index_views(derivative, owner)

    def _index_views(self, row: Mapping[str, Any], owner: FileOwner) -> None:
        views = row.get(VIEWS_FIELD)
        if isinstance(views, Mapping):
            for path in views.values():
                self._mark(path, FileRole.REFERENCED, owner)

    def _index_project_files(self, project: Mapping[str, Any]) -> None:
        self._mark(project.get("style_image"), FileRole.REFERENCED, _PROJECT)
        bgm = project.get(PROJECT_BGM_FIELD)
        for track in bgm.values() if isinstance(bgm, Mapping) else ():
            if isinstance(track, Mapping):
                self._mark(track.get("file"), FileRole.REFERENCED, _PROJECT)

    def _index_scripts(self, project_dir: Path, project: Mapping[str, Any]) -> None:
        from lib.project.project_store import ProjectStore

        for entry in _ledger(project):
            episode = entry["episode"]
            owner = FileOwner("episode", episode=episode)
            script_file = _normalize(entry.get("script_file"))
            if script_file is None:
                continue
            script_file = "scripts/" + ProjectStore.normalize_script_filename(script_file)
            self._mark(script_file, FileRole.STRUCTURE, owner)
            script = _read_json(project_dir / script_file)
            if isinstance(script, Mapping):
                self._index_script_items(script, episode)

    def _index_script_items(self, script: Mapping[str, Any], episode: int) -> None:
        for array_key, id_field in _ITEM_ARRAYS:
            items = script.get(array_key)
            for item in items if isinstance(items, list) else ():
                if not isinstance(item, dict) or not isinstance(item.get(id_field), str):
                    continue
                item_id = item[id_field]
                self._item_episodes[item_id] = episode
                if array_key == "video_units":
                    owner = FileOwner("reference_unit", id=item_id, episode=episode)
                    self._resources.update({("reference_videos", item_id), ("audio", item_id)})
                else:
                    owner = FileOwner("segment", id=item_id, episode=episode)
                    self._resources.update((resource_type, item_id) for resource_type in _SEGMENT_RESOURCE_TYPES)
                assets = get_generated_assets(item)
                for field in ("storyboard_image", "storyboard_last_image", "video_clip", "narration_audio"):
                    self._mark(assets.get(field), FileRole.REFERENCED, owner)
                self._mark(item.get("end_frame_image"), FileRole.REFERENCED, owner)
                self._mark(assets.get("video_thumbnail"), FileRole.DERIVED, owner)

    def _index_grid(self, grid_id: str, episode: int | None) -> None:
        owner = FileOwner("grid", id=grid_id, episode=episode)
        self._resources.add(("grids", grid_id))
        self._mark(f"grids/{grid_id}.json", FileRole.STRUCTURE, owner)
        self._mark(f"grids/{grid_id}.png", FileRole.REFERENCED, owner)

    def _index_grid_records(self, project_dir: Path) -> None:
        for record in sorted((project_dir / "grids").glob("grid_*.json")):
            try:
                data = _read_json(record)
            except OSError, ValueError:
                data = None
            episode = data.get("episode") if isinstance(data, Mapping) else None
            self._index_grid(record.stem, episode if type(episode) is int else None)

    def _index_sources(self, project: Mapping[str, Any]) -> None:
        for rel in whole_source_files(project):
            rel = self._canonical(rel)
            self._mark(rel, FileRole.STRUCTURE, _SOURCE)
            self._source_stems[PurePosixPath(rel).stem] = FileReference(FileRole.STRUCTURE, _SOURCE)
        for entry in _ledger(project):
            origin = episode_source_origin(entry)
            if origin is SourceOrigin.NONE:
                continue
            owner = FileOwner("episode", episode=entry["episode"])
            role = FileRole.STRUCTURE
            self._mark(episode_source_relpath(entry["episode"]), role, owner)

    def _index_manifest(self, project_dir: Path) -> None:
        for key, entry in ProjectArtifactManifestAdapter(project_dir).snapshot_entries().items():
            owner, role = _manifest_owner(key.kind, key.components)
            self._mark(entry.artifact_path, role, owner)
            if key.kind in TIMELINE_ARTIFACT_KINDS:
                path = PurePosixPath(entry.artifact_path)
                self._mark(path.with_name(path.stem + _RENDER_RECORD_SUFFIX).as_posix(), FileRole.DERIVED, owner)
            if key.kind is ArtifactKind.EPISODE_GRID:
                self._index_grid(str(key.components[1]), int(key.components[0]))

    def _index_versions(self, project_dir: Path) -> None:
        from lib.artifacts.sqlite_history import SQLiteHistory
        from lib.infra.project_write_journal import HISTORY_DB_RELATIVE_PATH

        store = SQLiteHistory(project_dir)
        if store.is_enabled():
            self._mark(HISTORY_DB_RELATIVE_PATH, FileRole.STRUCTURE)
            for kind, name, current, record in store.rows():
                self._mark(
                    record.get("file"),
                    FileRole.HISTORY,
                    self._version_owner(kind, name),
                    current=current is not None and current == record.get("version"),
                )
            return
        versions_file = project_dir / "versions" / "versions.json"
        data = _read_json(versions_file)
        if data is None:
            return
        self._mark("versions/versions.json", FileRole.STRUCTURE)
        for resource_type, resources in data.items() if isinstance(data, Mapping) else ():
            for resource_id, record in resources.items() if isinstance(resources, Mapping) else ():
                owner = self._version_owner(resource_type, str(resource_id))
                if not isinstance(record, Mapping):
                    continue
                versions = record.get("versions")
                for version in versions if isinstance(versions, list) else ():
                    if isinstance(version, Mapping):
                        number = version.get("version")
                        current = number is not None and number == record.get("current_version")
                        self._mark(version.get("file"), FileRole.HISTORY, owner, current=current)

    def _version_owner(self, resource_type: str, resource_id: str) -> FileOwner | None:
        if resource_type in _ASSET_TYPE_BY_BUCKET:
            return FileOwner("asset", id=resource_id, asset_type=_ASSET_TYPE_BY_BUCKET[resource_type])
        if asset_type := VIEW_RESOURCE_TYPES.get(resource_type) or derivative_asset_type_for_resource(resource_type):
            return FileOwner("asset", id=resource_id.partition("/")[0], asset_type=asset_type)
        episode = self._item_episodes.get(resource_id, item_id_episode(resource_id))
        if resource_type in _SEGMENT_RESOURCE_TYPES:
            return FileOwner("segment", id=resource_id, episode=episode)
        if resource_type == "reference_videos":
            return FileOwner("reference_unit", id=resource_id, episode=episode)
        if resource_type == "grids":
            return FileOwner("grid", id=resource_id)
        return None


def _as_list(value: object) -> Iterable[object]:
    return value if isinstance(value, list) else (value,)


def _ledger(project: Mapping[str, Any]) -> list[dict[str, Any]]:
    episodes = project.get("episodes")
    return [
        entry
        for entry in (episodes if isinstance(episodes, list) else ())
        if isinstance(entry, dict) and type(entry.get("episode")) is int and entry["episode"] > 0
    ]


def _manifest_owner(kind: ArtifactKind, components: tuple[str | int, ...]) -> tuple[FileOwner | None, FileRole]:
    if kind is ArtifactKind.ASSET_VIEW:
        return FileOwner(
            "asset", id=str(components[1]).partition("/")[0], asset_type=str(components[0])
        ), FileRole.REFERENCED
    if kind is ArtifactKind.ASSET_SHEET:
        return FileOwner("asset", id=str(components[1]), asset_type=str(components[0])), FileRole.REFERENCED
    if kind is ArtifactKind.PROJECT_BGM:
        return _PROJECT, FileRole.REFERENCED
    episode = int(components[0])
    if kind in {ArtifactKind.EPISODE_SCRIPT, ArtifactKind.EPISODE_SCRIPT_PLAN}:
        return FileOwner("episode", episode=episode), FileRole.STRUCTURE
    if kind in {ArtifactKind.EPISODE_STORYBOARD, ArtifactKind.EPISODE_VIDEO, ArtifactKind.EPISODE_AUDIO}:
        return FileOwner("segment", id=str(components[1]), episode=episode), FileRole.REFERENCED
    if kind is ArtifactKind.EPISODE_GRID:
        return FileOwner("grid", id=str(components[1]), episode=episode), FileRole.REFERENCED
    if kind in TIMELINE_ARTIFACT_KINDS:
        return FileOwner("timeline", id=str(components[1]), episode=episode), FileRole.REFERENCED
    return FileOwner("episode", episode=episode), FileRole.REFERENCED


def _material_identities(item: Any) -> set[str]:
    identities = {item.id, item.relative_path}
    if item.source_kind == "legacy_bgm":
        identities.add((item.source_detail or {})["bgm_id"])
    return identities


def _material_uses(identities: set[str], value: Any, path: str = "") -> list[str]:
    if isinstance(value, str):
        return [path] if value in identities else []
    if isinstance(value, dict):
        return [
            hit
            for key, child in value.items()
            if key not in ("source_detail", "generation_params")
            for hit in _material_uses(identities, child, f"{path}/{key}")
        ]
    if isinstance(value, list):
        return [hit for i, child in enumerate(value) for hit in _material_uses(identities, child, f"{path}/{i}")]
    return []


def scan_material_references(project_dir: Path, item: Any) -> dict[str, Any]:
    """Scan active project metadata, scripts, and timelines for references to one material."""
    identities = _material_identities(item)

    def timeline_uses(content: Any, prefix: str = "") -> list[str]:
        # Ignore matching names, summaries, subtitle text and reasons. V2 stored BGM IDs directly.
        if not isinstance(content, dict):
            return []
        hits = []
        for field in ("clips", "audio_clips", "bgm"):
            for index, clip in enumerate(content.get(field) or []):
                if not isinstance(clip, dict):
                    continue
                source = clip.get("source", clip)
                if not isinstance(source, dict):
                    continue
                path = f"{prefix}/{field}/{index}" + ("/source" if "source" in clip else "")
                hits.extend(
                    f"{path}/{key}"
                    for key in ("material_id", "bgm_id", "legacy_bgm_id")
                    if isinstance(source.get(key), str) and source[key] in identities
                )
        return hits

    active = []
    timelines = []
    history = []
    for file in [project_dir / "project.json", *sorted((project_dir / "scripts").glob("*.json"))]:
        payload = _read_json(file)
        if file.name == "project.json" and payload:
            payload.pop("bgm", None)
        active.extend(
            {"file": file.relative_to(project_dir).as_posix(), "path": p} for p in _material_uses(identities, payload)
        )
    for file in sorted((project_dir / "edit_timelines").glob("episode_*/*.json")):
        doc = _read_json(file)
        if not doc or doc.get("id") != file.stem:
            continue
        summary = {"timeline_id": file.stem, "name": doc.get("name"), "episode": doc.get("episode")}
        latest = doc.get("latest", {})
        if hits := timeline_uses(latest.get("content"), "/content"):
            timelines.append({**summary, "revision": latest.get("number"), "paths": hits})
        history.extend(
            {**summary, "revision": int(revision.stem), "paths": hits}
            for revision in sorted((project_dir / "revisions" / "timeline" / file.stem).glob("*.json"))
            if revision.stem.isdigit()
            and int(revision.stem) != latest.get("number")
            and (hits := timeline_uses(_read_json(revision)))
        )
    return {
        "material_id": item.id,
        "active_usages": active,
        "current_timelines": timelines,
        "historical_revisions": history,
    }


async def find_active_tasks_referencing_material(
    project_name: str, item: Any, *, session_factory: Any = None
) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from lib.db import async_session_factory
    from lib.db.models.task import Task

    identities = _material_identities(item)

    factory = session_factory or async_session_factory
    async with factory() as session:
        rows = await session.execute(
            select(
                Task.task_id, Task.status, Task.payload_json, Task.execution_checkpoint_json, Task.resource_id
            ).where(Task.project_name == project_name, Task.status.in_(("queued", "running")))
        )
        return [
            {"task_id": key, "status": status}
            for key, status, payload, checkpoint, resource_id in rows
            if _material_uses(identities, [payload, checkpoint, resource_id])
        ]


async def inspect_material_impact(project_dir: Path, material_id: str) -> dict[str, Any]:
    """Report references without treating a saved copy's provenance as a live use."""
    import asyncio

    from lib.material.materials import get_project_material

    item = await asyncio.to_thread(get_project_material, project_dir, material_id)
    result = await asyncio.to_thread(scan_material_references, project_dir, item)
    result["active_tasks"] = await find_active_tasks_referencing_material(project_dir.name, item)
    return result
