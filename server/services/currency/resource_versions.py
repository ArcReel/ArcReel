"""统一多态资源版本查看与恢复工具（覆盖视频与全部 8 类非视频版本化媒体资源）。

支持资源类型：
- ``video``：自动按项目生成模式映射到 ``videos`` / ``reference_videos``；
- ``character`` / ``scene`` / ``prop`` / ``product``：四类项目资产图；
- ``character_derivative``：角色衍生资产图（ID 为 ``角色名/衍生名``）；
- ``storyboard``：分镜图（ID 为分镜 ID，如 ``E1S01``）；
- ``grid``：多宫格联合图（ID 为 ``grid_id``）；
- ``narration_audio``：旁白配音（ID 为分镜/单元 ID，自动走 typed restore 与在途 TTS 冲突检查）。
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from lib.artifacts.version_manager import VersionManager
from lib.generation.asset_admission import AssetResourceBusy
from lib.i18n import DEFAULT_LOCALE
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError, NotFoundError
from lib.project.asset_derivatives import (
    derivative_artifact_id,
    resolve_derivative_target,
    split_derivative_artifact_id,
)
from lib.project.asset_types import ASSET_SPECS, resolve_asset_key
from lib.project.project_manager import ProjectManager, is_reference_video_project
from lib.project.resource_paths import CHARACTER_DERIVATIVE_RESOURCE_TYPE
from lib.script.grid.grid_manager import GridManager
from lib.script.script_editor import ScriptEditError, resolve_items
from server.services.currency.artifact_version_restore import is_typed_media_version_restorable
from server.services.currency.non_typed_media_restore import restore_non_typed_media_resource
from server.services.currency.typed_media_restore import restore_typed_media_resource
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_error,
    tool_problem,
)

logger = logging.getLogger(__name__)

VersionedResourceType = Literal[
    "video",
    "character",
    "scene",
    "prop",
    "product",
    "character_derivative",
    "storyboard",
    "grid",
    "narration_audio",
]
"""统一资源版本管理支持的全部 9 类版本化媒体资源。"""

_ASSET_TYPES = ("character", "scene", "prop", "product")


class ListResourceVersionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_type: VersionedResourceType = Field(
        description=(
            "资源类型：video / character / scene / prop / product / "
            "character_derivative / storyboard / grid / narration_audio"
        )
    )
    resource_id: str = Field(
        min_length=1,
        description=(
            "资源 ID：video/storyboard/narration_audio 为分镜或单元 ID（如 E1S01、E1U1）；"
            "character/scene/prop/product 为资产名；character_derivative 为「角色名/衍生名」；grid 为 grid_id"
        ),
    )


class RestoreResourceVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_type: VersionedResourceType = Field(
        description=(
            "资源类型：video / character / scene / prop / product / "
            "character_derivative / storyboard / grid / narration_audio"
        )
    )
    resource_id: str = Field(
        min_length=1,
        description=(
            "资源 ID：video/storyboard/narration_audio 为分镜或单元 ID（如 E1S01、E1U1）；"
            "character/scene/prop/product 为资产名；character_derivative 为「角色名/衍生名」；grid 为 grid_id"
        ),
    )
    version: StrictInt = Field(
        ge=1, description="要设为 current 的目标版本号（从 1 起，可先由 list_resource_versions 查看）"
    )


class ResourceVersionEntry(BaseModel):
    candidate_group_id: str | None = None
    candidate_index: int | None = None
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
    """单类版本化资源的查看与恢复适配器。"""

    list_versions: Callable[[str, ProjectScope, Services], Awaitable[ToolOutcome[ResourceVersionListResult]]]
    restore_version: Callable[
        [str, int, ProjectScope, Services, str], Awaitable[ToolOutcome[ResourceVersionRestoreResult]]
    ]


def _script_item_ids(projects: ProjectManager, project_name: str, *, kind: str | None = None) -> set[str]:
    found: set[str] = set()
    for script_name in sorted(projects.list_scripts(project_name)):
        try:
            script = projects.load_script_readonly(project_name, script_name)
            items, id_field, _resolved_kind = resolve_items(script, kind=kind)
        except ScriptEditError, ValueError, OSError:
            logger.warning("查找剧本条目时跳过无法读取的剧本: %s", script_name, exc_info=True)
            continue
        found.update(str(item.get(id_field)) for item in items if isinstance(item, dict) and item.get(id_field))
    return found


def project_video_unit_ids(projects: ProjectManager, project_name: str, project: dict[str, Any]) -> set[str]:
    """项目全部剧本里的视频单元 ID：分镜图生视频为分镜 ID，参考生视频为 unit_id。"""
    kind = "video_units" if is_reference_video_project(project) else None
    return _script_item_ids(projects, project_name, kind=kind)


def _read_version_entries(
    vm: VersionManager,
    storage_type: str,
    storage_id: str,
) -> tuple[int | None, list[ResourceVersionEntry]]:
    info = vm.get_versions(storage_type, storage_id)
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
                candidate_group_id=record.get("candidate_group_id"),
                candidate_index=record.get("candidate_index"),
                file=record.get("file") if isinstance(record.get("file"), str) else None,
                prompt=record.get("prompt") if isinstance(record.get("prompt"), str) else None,
                source=record.get("source") if isinstance(record.get("source"), str) else None,
                created_at=record.get("created_at") if isinstance(record.get("created_at"), str) else None,
                restorable=is_typed_media_version_restorable(storage_type, record),
                is_current=(current == ver),
            )
        )
    return current, entries


def _resource_not_found_problem(
    resource_type: str,
    resource_id: str,
    *,
    label: str,
    hint: str,
    action: str,
) -> ToolOutcome[Any]:
    return tool_problem(
        f"{label}「{resource_id}」不存在；{hint}",
        code="resource_not_found",
        action=action,
        params={"resource_type": resource_type, "resource_id": resource_id},
    )


def _api_restore_problem(
    exc: ApiError,
    *,
    resource_type: str,
    resource_id: str,
    versions: VersionManager,
    storage_type: str,
    storage_id: str,
) -> ToolOutcome[Any]:
    detail = translate(exc.key, DEFAULT_LOCALE, **exc.params)
    params: dict[str, Any] = {"resource_type": resource_type, "resource_id": resource_id}
    action: str | None = None
    if exc.key == "version_not_found":
        available = [
            record["version"]
            for record in versions.get_versions(storage_type, storage_id).get("versions", [])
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
        current, entries = _read_version_entries(vm, storage_type, resource_id)
        return True, current, entries

    exists, current_version, entries = await asyncio.to_thread(_load)
    if not exists:
        return _resource_not_found_problem(
            "video",
            resource_id,
            label="视频单元",
            hint="请先调用 get_episode_script 核对本集视频单元 ID",
            action="check_episode_script",
        )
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
    _user_id: str,
) -> ToolOutcome[ResourceVersionRestoreResult]:
    def _locate() -> tuple[bool, str, VersionManager]:
        project = services.projects.load_project(scope.project_name)
        exists = resource_id in project_video_unit_ids(services.projects, scope.project_name, project)
        storage_type = "reference_videos" if is_reference_video_project(project) else "videos"
        return exists, storage_type, VersionManager(services.projects.get_project_path(scope.project_name))

    exists, storage_type, versions = await asyncio.to_thread(_locate)
    if not exists:
        return _resource_not_found_problem(
            "video",
            resource_id,
            label="视频单元",
            hint="请先调用 get_episode_script 核对本集视频单元 ID",
            action="check_episode_script",
        )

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
            storage_id=resource_id,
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


def _make_asset_adapter(asset_type: str) -> ResourceVersionAdapter:
    spec = ASSET_SPECS[asset_type]

    async def _list(
        resource_id: str,
        scope: ProjectScope,
        services: Services,
    ) -> ToolOutcome[ResourceVersionListResult]:
        def _load() -> tuple[str | None, int | None, list[ResourceVersionEntry]]:
            project = services.projects.load_project(scope.project_name)
            asset_key = resolve_asset_key(project.get(spec.bucket_key), resource_id)
            if asset_key is None:
                return None, None, []
            vm = VersionManager(services.projects.get_project_path(scope.project_name))
            current, entries = _read_version_entries(vm, spec.bucket_key, asset_key)
            return asset_key, current, entries

        canonical_id, current_version, entries = await asyncio.to_thread(_load)
        if canonical_id is None:
            return _resource_not_found_problem(
                asset_type,
                resource_id,
                label=spec.label_zh,
                hint="请先调用 get_project_content 核对资产名称",
                action="get_project_content",
            )
        return ToolOutcome(
            value=ResourceVersionListResult(
                resource_type=asset_type,
                resource_id=canonical_id,
                current_version=current_version,
                versions=entries,
            )
        )

    async def _restore(
        resource_id: str,
        version: int,
        scope: ProjectScope,
        services: Services,
        _user_id: str,
    ) -> ToolOutcome[ResourceVersionRestoreResult]:
        def _locate() -> tuple[str | None, VersionManager]:
            project = services.projects.load_project(scope.project_name)
            asset_key = resolve_asset_key(project.get(spec.bucket_key), resource_id)
            return asset_key, VersionManager(services.projects.get_project_path(scope.project_name))

        canonical_id, versions = await asyncio.to_thread(_locate)
        if canonical_id is None:
            return _resource_not_found_problem(
                asset_type,
                resource_id,
                label=spec.label_zh,
                hint="请先调用 get_project_content 核对资产名称",
                action="get_project_content",
            )
        try:
            restored = await restore_non_typed_media_resource(
                project_manager=services.projects,
                project_name=scope.project_name,
                resource_type=spec.bucket_key,
                resource_id=canonical_id,
                version=version,
                change_source="worker",
                session_factory=services.sessions,
            )
        except (ApiError, AssetResourceBusy) as exc:
            return await asyncio.to_thread(
                _api_restore_problem,
                exc,
                resource_type=asset_type,
                resource_id=canonical_id,
                versions=versions,
                storage_type=spec.bucket_key,
                storage_id=canonical_id,
            )
        return ToolOutcome(
            value=ResourceVersionRestoreResult(
                resource_type=asset_type,
                resource_id=canonical_id,
                current_version=int(restored["current_version"]),
                restored_version=version,
                file_path=str(restored["file_path"]),
                prompt=restored.get("prompt") if isinstance(restored.get("prompt"), str) else None,
            )
        )

    return ResourceVersionAdapter(list_versions=_list, restore_version=_restore)


async def _list_character_derivative_versions(
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    try:
        owner_name, derivative_name = split_derivative_artifact_id(resource_id)
    except ValueError as exc:
        return tool_problem(
            f"character_derivative 的 resource_id 须为「角色名/衍生名」: {exc}",
            code="invalid_request",
            params={"resource_type": "character_derivative", "resource_id": resource_id},
        )

    def _load() -> tuple[str | None, int | None, list[ResourceVersionEntry]]:
        project = services.projects.load_project(scope.project_name)
        try:
            target = resolve_derivative_target(project, owner_name, derivative_name)
        except KeyError, NotFoundError:
            return None, None, []
        canonical_id = derivative_artifact_id(target.owner_key, target.derivative_key)
        vm = VersionManager(services.projects.get_project_path(scope.project_name))
        current, entries = _read_version_entries(vm, CHARACTER_DERIVATIVE_RESOURCE_TYPE, canonical_id)
        return canonical_id, current, entries

    canonical_id, current_version, entries = await asyncio.to_thread(_load)
    if canonical_id is None:
        return _resource_not_found_problem(
            "character_derivative",
            resource_id,
            label="角色衍生",
            hint="请先调用 list_character_derivatives 核对角色与衍生名",
            action="list_character_derivatives",
        )
    return ToolOutcome(
        value=ResourceVersionListResult(
            resource_type="character_derivative",
            resource_id=canonical_id,
            current_version=current_version,
            versions=entries,
        )
    )


async def _restore_character_derivative_version(
    resource_id: str,
    version: int,
    scope: ProjectScope,
    services: Services,
    _user_id: str,
) -> ToolOutcome[ResourceVersionRestoreResult]:
    try:
        owner_name, derivative_name = split_derivative_artifact_id(resource_id)
    except ValueError as exc:
        return tool_problem(
            f"character_derivative 的 resource_id 须为「角色名/衍生名」: {exc}",
            code="invalid_request",
            params={"resource_type": "character_derivative", "resource_id": resource_id},
        )

    def _locate() -> tuple[str | None, VersionManager]:
        project = services.projects.load_project(scope.project_name)
        try:
            target = resolve_derivative_target(project, owner_name, derivative_name)
        except KeyError, NotFoundError:
            return None, VersionManager(services.projects.get_project_path(scope.project_name))
        canonical_id = derivative_artifact_id(target.owner_key, target.derivative_key)
        return canonical_id, VersionManager(services.projects.get_project_path(scope.project_name))

    canonical_id, versions = await asyncio.to_thread(_locate)
    if canonical_id is None:
        return _resource_not_found_problem(
            "character_derivative",
            resource_id,
            label="角色衍生",
            hint="请先调用 list_character_derivatives 核对角色与衍生名",
            action="list_character_derivatives",
        )
    try:
        restored = await restore_non_typed_media_resource(
            project_manager=services.projects,
            project_name=scope.project_name,
            resource_type=CHARACTER_DERIVATIVE_RESOURCE_TYPE,
            resource_id=canonical_id,
            version=version,
            change_source="worker",
            session_factory=services.sessions,
        )
    except (ApiError, AssetResourceBusy) as exc:
        return await asyncio.to_thread(
            _api_restore_problem,
            exc,
            resource_type="character_derivative",
            resource_id=canonical_id,
            versions=versions,
            storage_type=CHARACTER_DERIVATIVE_RESOURCE_TYPE,
            storage_id=canonical_id,
        )
    return ToolOutcome(
        value=ResourceVersionRestoreResult(
            resource_type="character_derivative",
            resource_id=canonical_id,
            current_version=int(restored["current_version"]),
            restored_version=version,
            file_path=str(restored["file_path"]),
            prompt=restored.get("prompt") if isinstance(restored.get("prompt"), str) else None,
        )
    )


async def _list_storyboard_versions(
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    def _load() -> tuple[bool, int | None, list[ResourceVersionEntry]]:
        project = services.projects.load_project(scope.project_name)
        if is_reference_video_project(project):
            return False, None, []
        if resource_id not in _script_item_ids(services.projects, scope.project_name):
            return False, None, []
        vm = VersionManager(services.projects.get_project_path(scope.project_name))
        current, entries = _read_version_entries(vm, "storyboards", resource_id)
        return True, current, entries

    exists, current_version, entries = await asyncio.to_thread(_load)
    if not exists:
        return _resource_not_found_problem(
            "storyboard",
            resource_id,
            label="分镜图",
            hint="请先调用 get_episode_script 核对分镜 ID（参考生视频项目无分镜图）",
            action="check_episode_script",
        )
    return ToolOutcome(
        value=ResourceVersionListResult(
            resource_type="storyboard",
            resource_id=resource_id,
            current_version=current_version,
            versions=entries,
        )
    )


async def _restore_storyboard_version(
    resource_id: str,
    version: int,
    scope: ProjectScope,
    services: Services,
    _user_id: str,
) -> ToolOutcome[ResourceVersionRestoreResult]:
    def _locate() -> tuple[bool, VersionManager]:
        project = services.projects.load_project(scope.project_name)
        exists = (not is_reference_video_project(project)) and (
            resource_id in _script_item_ids(services.projects, scope.project_name)
        )
        return exists, VersionManager(services.projects.get_project_path(scope.project_name))

    exists, versions = await asyncio.to_thread(_locate)
    if not exists:
        return _resource_not_found_problem(
            "storyboard",
            resource_id,
            label="分镜图",
            hint="请先调用 get_episode_script 核对分镜 ID（参考生视频项目无分镜图）",
            action="check_episode_script",
        )
    try:
        restored = await restore_non_typed_media_resource(
            project_manager=services.projects,
            project_name=scope.project_name,
            resource_type="storyboards",
            resource_id=resource_id,
            version=version,
            change_source="worker",
            session_factory=services.sessions,
        )
    except (ApiError, AssetResourceBusy) as exc:
        return await asyncio.to_thread(
            _api_restore_problem,
            exc,
            resource_type="storyboard",
            resource_id=resource_id,
            versions=versions,
            storage_type="storyboards",
            storage_id=resource_id,
        )
    return ToolOutcome(
        value=ResourceVersionRestoreResult(
            resource_type="storyboard",
            resource_id=resource_id,
            current_version=int(restored["current_version"]),
            restored_version=version,
            file_path=str(restored["file_path"]),
            prompt=restored.get("prompt") if isinstance(restored.get("prompt"), str) else None,
        )
    )


async def _list_grid_versions(
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    def _load() -> tuple[bool, int | None, list[ResourceVersionEntry]]:
        project_path = services.projects.get_project_path(scope.project_name)
        if GridManager(project_path).get(resource_id) is None:
            return False, None, []
        vm = VersionManager(project_path)
        current, entries = _read_version_entries(vm, "grids", resource_id)
        return True, current, entries

    try:
        exists, current_version, entries = await asyncio.to_thread(_load)
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            raise
        return tool_problem(str(exc), code="invalid_request")
    if not exists:
        return _resource_not_found_problem(
            "grid",
            resource_id,
            label="多宫格联合图",
            hint="请先核对项目的 grid_id",
            action="get_project_content",
        )
    return ToolOutcome(
        value=ResourceVersionListResult(
            resource_type="grid",
            resource_id=resource_id,
            current_version=current_version,
            versions=entries,
        )
    )


async def _restore_grid_version(
    resource_id: str,
    version: int,
    scope: ProjectScope,
    services: Services,
    user_id: str,
) -> ToolOutcome[ResourceVersionRestoreResult]:
    def _locate() -> tuple[bool, VersionManager]:
        project_path = services.projects.get_project_path(scope.project_name)
        exists = GridManager(project_path).get(resource_id) is not None
        return exists, VersionManager(project_path)

    try:
        exists, versions = await asyncio.to_thread(_locate)
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            raise
        return tool_problem(str(exc), code="invalid_request")
    if not exists:
        return _resource_not_found_problem(
            "grid",
            resource_id,
            label="多宫格联合图",
            hint="请先核对项目的 grid_id",
            action="get_project_content",
        )
    try:
        restored = await restore_non_typed_media_resource(
            project_manager=services.projects,
            project_name=scope.project_name,
            resource_type="grids",
            resource_id=resource_id,
            version=version,
            change_source="worker",
            session_factory=services.sessions,
            queue=services.queue,
            user_id=user_id,
        )
    except (ApiError, AssetResourceBusy) as exc:
        return await asyncio.to_thread(
            _api_restore_problem,
            exc,
            resource_type="grid",
            resource_id=resource_id,
            versions=versions,
            storage_type="grids",
            storage_id=resource_id,
        )
    return ToolOutcome(
        value=ResourceVersionRestoreResult(
            resource_type="grid",
            resource_id=resource_id,
            current_version=int(restored["current_version"]),
            restored_version=version,
            file_path=str(restored["file_path"]),
            prompt=restored.get("prompt") if isinstance(restored.get("prompt"), str) else None,
        )
    )


async def _list_narration_audio_versions(
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    def _load() -> tuple[bool, int | None, list[ResourceVersionEntry]]:
        if resource_id not in _script_item_ids(services.projects, scope.project_name):
            return False, None, []
        vm = VersionManager(services.projects.get_project_path(scope.project_name))
        current, entries = _read_version_entries(vm, "audio", resource_id)
        return True, current, entries

    exists, current_version, entries = await asyncio.to_thread(_load)
    if not exists:
        return _resource_not_found_problem(
            "narration_audio",
            resource_id,
            label="旁白配音",
            hint="请先调用 get_episode_script 核对本集分镜/单元 ID",
            action="check_episode_script",
        )
    return ToolOutcome(
        value=ResourceVersionListResult(
            resource_type="narration_audio",
            resource_id=resource_id,
            current_version=current_version,
            versions=entries,
        )
    )


async def _restore_narration_audio_version(
    resource_id: str,
    version: int,
    scope: ProjectScope,
    services: Services,
    _user_id: str,
) -> ToolOutcome[ResourceVersionRestoreResult]:
    def _locate() -> tuple[bool, VersionManager]:
        exists = resource_id in _script_item_ids(services.projects, scope.project_name)
        return exists, VersionManager(services.projects.get_project_path(scope.project_name))

    exists, versions = await asyncio.to_thread(_locate)
    if not exists:
        return _resource_not_found_problem(
            "narration_audio",
            resource_id,
            label="旁白配音",
            hint="请先调用 get_episode_script 核对本集分镜/单元 ID",
            action="check_episode_script",
        )
    try:
        restored = await restore_typed_media_resource(
            project_manager=services.projects,
            versions=versions,
            project_name=scope.project_name,
            resource_type="audio",
            resource_id=resource_id,
            version=version,
        )
    except ApiError as exc:
        return await asyncio.to_thread(
            _api_restore_problem,
            exc,
            resource_type="narration_audio",
            resource_id=resource_id,
            versions=versions,
            storage_type="audio",
            storage_id=resource_id,
        )
    return ToolOutcome(
        value=ResourceVersionRestoreResult(
            resource_type="narration_audio",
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
    **{asset_type: _make_asset_adapter(asset_type) for asset_type in _ASSET_TYPES},
    "character_derivative": ResourceVersionAdapter(
        list_versions=_list_character_derivative_versions,
        restore_version=_restore_character_derivative_version,
    ),
    "storyboard": ResourceVersionAdapter(
        list_versions=_list_storyboard_versions,
        restore_version=_restore_storyboard_version,
    ),
    "grid": ResourceVersionAdapter(
        list_versions=_list_grid_versions,
        restore_version=_restore_grid_version,
    ),
    "narration_audio": ResourceVersionAdapter(
        list_versions=_list_narration_audio_versions,
        restore_version=_restore_narration_audio_version,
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
        return await adapter.restore_version(value.resource_id, value.version, scope, services, _caller.user_id)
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
