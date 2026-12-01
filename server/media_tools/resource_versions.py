"""统一多态资源版本查看与恢复工具（取代仅限视频的 select_video_version）。

契约面向全部版本化媒体资源统一设计：
- 当前（#4252）接入 ``video``（按项目生成模式自动映射到 ``videos`` / ``reference_videos``）；
- 下游 #4254 只需扩展 :data:`VersionedResourceType` 并在 :data:`RESOURCE_VERSION_ADAPTERS`
  中注册非视频资源适配器（``character`` / ``scene`` / ``prop`` / ``product`` /
  ``character_derivative`` / ``storyboard`` / ``grid`` / ``narration_audio``），
  无需改动工具名或返回外框。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from lib.artifacts.version_manager import VersionManager
from lib.i18n import DEFAULT_LOCALE
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError
from lib.project.project_manager import ProjectManager, is_reference_video_project
from lib.script.script_editor import ScriptEditError, resolve_items
from server.media_tools.context import tool_error, tool_problem
from server.services.currency.artifact_version_restore import is_typed_media_version_restorable
from server.services.currency.typed_media_restore import restore_typed_media_resource
from server.tool_runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolRequest

logger = logging.getLogger(__name__)

VersionedResourceType = Literal["video"]
"""统一资源版本管理支持的资源类型。

下游 #4254 扩展为：
``Literal["video", "character", "scene", "prop", "product", "character_derivative", "storyboard", "grid", "narration_audio"]``。
"""


class ListResourceVersionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_type: VersionedResourceType = Field(
        description="资源类型；当前支持 video（分镜视频与参考生视频统一使用 video）"
    )
    resource_id: str = Field(
        min_length=1,
        description="资源 ID：video 为分镜 ID（如 E1S01）或参考视频 unit_id（如 E1U1）",
    )


class RestoreResourceVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_type: VersionedResourceType = Field(
        description="资源类型；当前支持 video（分镜视频与参考生视频统一使用 video）"
    )
    resource_id: str = Field(
        min_length=1,
        description="资源 ID：video 为分镜 ID（如 E1S01）或参考视频 unit_id（如 E1U1）",
    )
    version: StrictInt = Field(
        ge=1, description="要设为 current 的目标版本号（从 1 起，可先由 list_resource_versions 查看）"
    )


class ResourceVersionEntry(BaseModel):
    version: int
    file: str | None = None
    prompt: str | None = None
    source: str | None = None
    created_at: str | None = None
    restorable: bool = True
    is_current: bool = False


class ResourceVersionListResult(BaseModel):
    resource_type: str
    resource_id: str
    current_version: int | None = None
    versions: list[ResourceVersionEntry]


class ResourceVersionRestoreResult(BaseModel):
    resource_type: str
    resource_id: str
    current_version: int
    restored_version: int
    file_path: str
    prompt: str | None = None


@dataclass(frozen=True, slots=True)
class ResourceVersionAdapter:
    """单类版本化资源的查看与恢复适配器（供 #4254 扩展注册）。"""

    list_versions: Callable[[str, ProjectScope, Services], Awaitable[ToolOutcome[ResourceVersionListResult]]]
    restore_version: Callable[[str, int, ProjectScope, Services], Awaitable[ToolOutcome[ResourceVersionRestoreResult]]]


def project_video_unit_ids(projects: ProjectManager, project_name: str, project: dict[str, Any]) -> set[str]:
    """项目全部剧本里的视频单元 ID：分镜图生视频为分镜 ID，参考生视频为 unit_id。"""
    kind = "video_units" if is_reference_video_project(project) else None
    found: set[str] = set()
    for script_name in sorted(projects.list_scripts(project_name)):
        try:
            script = projects.load_script_readonly(project_name, script_name)
            items, id_field, _kind = resolve_items(script, kind=kind)
        except (ScriptEditError, ValueError, OSError):
            logger.warning("查找视频单元时跳过无法读取的剧本: %s", script_name, exc_info=True)
            continue
        found.update(str(item.get(id_field)) for item in items if isinstance(item, dict) and item.get(id_field))
    return found


def _video_not_found_problem(resource_id: str) -> ToolOutcome[Any]:
    return tool_problem(
        f"视频单元「{resource_id}」不存在；请先调用 get_episode_script 核对本集视频单元 ID",
        code="resource_not_found",
        action="check_episode_script",
        params={"resource_type": "video", "resource_id": resource_id},
    )


def _api_restore_problem(
    exc: ApiError,
    *,
    resource_type: str,
    resource_id: str,
    versions: VersionManager,
    storage_type: str,
) -> ToolOutcome[Any]:
    detail = translate(exc.key, DEFAULT_LOCALE, **exc.params)
    params: dict[str, Any] = {"resource_type": resource_type, "resource_id": resource_id}
    action: str | None = None
    if exc.key == "version_not_found":
        available = [
            record["version"]
            for record in versions.get_versions(storage_type, resource_id).get("versions", [])
            if isinstance(record, dict) and isinstance(record.get("version"), int)
        ]
        params["available_versions"] = available
        action = "list_resource_versions"
        detail = f"{detail}；现有版本：{', '.join(map(str, available)) or '无'}（可先调用 list_resource_versions 查看）"
    return tool_problem(detail, code=exc.key, action=action, params=params)


async def _list_video_versions(
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    def _load() -> tuple[bool, int | None, list[ResourceVersionEntry]]:
        project = services.projects.load_project(scope.project_name)
        if resource_id not in project_video_unit_ids(services.projects, scope.project_name, project):
            return False, None, []
        storage_type = "reference_videos" if is_reference_video_project(project) else "videos"
        vm = VersionManager(services.projects.get_project_path(scope.project_name))
        info = vm.get_versions(storage_type, resource_id)
        current_version = info.get("current_version")
        current = current_version if isinstance(current_version, int) else None
        entries: list[ResourceVersionEntry] = []
        for record in info.get("versions", []):
            if not isinstance(record, dict) or not isinstance(record.get("version"), int):
                continue
            ver = record["version"]
            entries.append(
                ResourceVersionEntry(
                    version=ver,
                    file=record.get("file") if isinstance(record.get("file"), str) else None,
                    prompt=record.get("prompt") if isinstance(record.get("prompt"), str) else None,
                    source=record.get("source") if isinstance(record.get("source"), str) else None,
                    created_at=record.get("created_at") if isinstance(record.get("created_at"), str) else None,
                    restorable=is_typed_media_version_restorable(storage_type, record),
                    is_current=(current == ver),
                )
            )
        return True, current, entries

    exists, current_version, entries = await asyncio.to_thread(_load)
    if not exists:
        return _video_not_found_problem(resource_id)
    return ToolOutcome(
        value=ResourceVersionListResult(
            resource_type="video",
            resource_id=resource_id,
            current_version=current_version,
            versions=entries,
        )
    )


async def _restore_video_version(
    resource_id: str,
    version: int,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionRestoreResult]:
    def _locate() -> tuple[bool, str, VersionManager]:
        project = services.projects.load_project(scope.project_name)
        exists = resource_id in project_video_unit_ids(services.projects, scope.project_name, project)
        storage_type = "reference_videos" if is_reference_video_project(project) else "videos"
        return exists, storage_type, VersionManager(services.projects.get_project_path(scope.project_name))

    exists, storage_type, versions = await asyncio.to_thread(_locate)
    if not exists:
        return _video_not_found_problem(resource_id)

    try:
        restored = await restore_typed_media_resource(
            project_manager=services.projects,
            versions=versions,
            project_name=scope.project_name,
            resource_type=storage_type,
            resource_id=resource_id,
            version=version,
        )
    except ApiError as exc:
        return await asyncio.to_thread(
            _api_restore_problem,
            exc,
            resource_type="video",
            resource_id=resource_id,
            versions=versions,
            storage_type=storage_type,
        )
    return ToolOutcome(
        value=ResourceVersionRestoreResult(
            resource_type="video",
            resource_id=resource_id,
            current_version=int(restored["current_version"]),
            restored_version=version,
            file_path=str(restored["file_path"]),
            prompt=restored.get("prompt") if isinstance(restored.get("prompt"), str) else None,
        )
    )


RESOURCE_VERSION_ADAPTERS: dict[str, ResourceVersionAdapter] = {
    "video": ResourceVersionAdapter(
        list_versions=_list_video_versions,
        restore_version=_restore_video_version,
    ),
}


async def list_resource_versions(
    request: ToolRequest[ListResourceVersionsRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    value = request.value
    try:
        adapter = RESOURCE_VERSION_ADAPTERS.get(value.resource_type)
        if adapter is None:
            return tool_problem(
                f"不支持的资源版本类型: {value.resource_type}",
                code="unsupported_resource_type",
                params={"supported_resource_types": sorted(RESOURCE_VERSION_ADAPTERS)},
            )
        return await adapter.list_versions(value.resource_id, scope, services)
    except Exception as exc:
        return tool_error("list_resource_versions", exc)


async def restore_resource_version(
    request: ToolRequest[RestoreResourceVersionRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ResourceVersionRestoreResult]:
    value = request.value
    try:
        adapter = RESOURCE_VERSION_ADAPTERS.get(value.resource_type)
        if adapter is None:
            return tool_problem(
                f"不支持的资源版本类型: {value.resource_type}",
                code="unsupported_resource_type",
                params={"supported_resource_types": sorted(RESOURCE_VERSION_ADAPTERS)},
            )
        return await adapter.restore_version(value.resource_id, value.version, scope, services)
    except Exception as exc:
        return tool_error("restore_resource_version", exc)


def list_resource_versions_summary(value: ResourceVersionListResult) -> str:
    if not value.versions:
        return f"{value.resource_type}/{value.resource_id} 暂无版本历史"
    versions_str = ", ".join(f"v{item.version}{'*' if item.is_current else ''}" for item in value.versions)
    return f"{value.resource_type}/{value.resource_id} 当前 v{value.current_version}，共 {len(value.versions)} 个版本：{versions_str}"


def restore_resource_version_summary(value: ResourceVersionRestoreResult) -> str:
    return (
        f"✅ {value.resource_type}/{value.resource_id} 的 current 版本已切换为 "
        f"v{value.current_version}（{value.file_path}）"
    )


__all__ = [
    "RESOURCE_VERSION_ADAPTERS",
    "ListResourceVersionsRequest",
    "ResourceVersionAdapter",
    "ResourceVersionEntry",
    "ResourceVersionListResult",
    "ResourceVersionRestoreResult",
    "RestoreResourceVersionRequest",
    "VersionedResourceType",
    "list_resource_versions",
    "list_resource_versions_summary",
    "project_video_unit_ids",
    "restore_resource_version",
    "restore_resource_version_summary",
]
