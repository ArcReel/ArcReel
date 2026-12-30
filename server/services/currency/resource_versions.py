"""统一多态资源版本查看与恢复工具（覆盖视频与全部 9 类非视频版本化媒体资源）。

支持资源类型：
- ``video``：自动按项目生成模式映射到 ``videos`` / ``reference_videos``；
- ``character`` / ``scene`` / ``prop`` / ``product``：四类项目资产图；
- ``character_derivative`` / ``scene_derivative``：衍生资产图（ID 为 ``本体名/衍生名``）；
- ``storyboard``：分镜图（ID 为分镜 ID，如 ``E1S01``）；
- ``grid``：多宫格联合图（ID 为 ``grid_id``）；
- ``narration_audio``：旁白配音（ID 为分镜/单元 ID，自动走 typed restore 与在途 TTS 冲突检查）。
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select
from sqlalchemy.orm import aliased

from lib.artifacts.artifact_version_provenance import is_typed_media_resource
from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import PENDING_EVALUATIONS, Task
from lib.i18n import DEFAULT_LOCALE
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError, NotFoundError
from lib.project.asset_derivatives import (
    DERIVATIVE_ASSET_TYPES,
    derivative_resource_type,
    derivative_task_type,
    resolve_derivative_target,
    split_derivative_artifact_id,
)
from lib.project.asset_types import ASSET_SPECS, resolve_asset_key
from lib.project.project_manager import ProjectManager, is_reference_video_project
from lib.script.grid.grid_manager import GridManager
from lib.script.script_editor import ScriptEditError, resolve_items
from server.services.currency.artifact_version_restore import is_typed_media_version_restorable
from server.services.currency.non_typed_media_restore import restore_non_typed_media_resource
from server.services.currency.typed_media_restore import restore_typed_media_resource
from server.services.media_evaluation.readout import evaluation_fields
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
    "scene_derivative",
    "storyboard",
    "grid",
    "narration_audio",
]
"""统一资源版本管理支持的全部版本化媒体资源。"""

_ASSET_TYPES = ("character", "scene", "prop", "product")


class ListResourceVersionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_type: VersionedResourceType = Field(
        description=(
            "资源类型：video / character / scene / prop / product / "
            "character_derivative / scene_derivative / storyboard / grid / narration_audio"
        )
    )
    resource_id: str = Field(
        min_length=1,
        description=(
            "资源 ID：video/storyboard/narration_audio 为分镜或单元 ID（如 E1S01、E1U1）；"
            "character/scene/prop/product 为资产名；character_derivative / scene_derivative 为「本体名/衍生名」；grid 为 grid_id"
        ),
    )


class RestoreResourceVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resource_type: VersionedResourceType = Field(
        description=(
            "资源类型：video / character / scene / prop / product / "
            "character_derivative / scene_derivative / storyboard / grid / narration_audio"
        )
    )
    resource_id: str = Field(
        min_length=1,
        description=(
            "资源 ID：video/storyboard/narration_audio 为分镜或单元 ID（如 E1S01、E1U1）；"
            "character/scene/prop/product 为资产名；character_derivative / scene_derivative 为「本体名/衍生名」；grid 为 grid_id"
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
    evaluation: dict[str, Any] | None = None
    evaluation_state: str | None = None
    selection_state: str | None = None
    video_stage: dict[str, Any] | None = None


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


async def _version_task_states(
    scope: ProjectScope, services: Services, storage_type: str, storage_id: str
) -> dict[int, tuple[str | None, str | None]]:
    # The task's output identifies the saved version. Its input type can be null,
    # and the first candidate owns the pick even if that candidate failed.
    states: dict[int, tuple[str | None, str | None]] = {}
    representative = aliased(Task)
    async with services.sessions() as db:
        rows = await db.execute(
            select(Task.result_json, Task.eval_state, representative.pick_state)
            .outerjoin(
                representative,
                (representative.project_name == Task.project_name)
                & (representative.candidate_group_id == Task.candidate_group_id)
                & (representative.candidate_index == 0),
            )
            .where(
                Task.project_name == scope.project_name,
                Task.result_json["resource_type"].as_string() == storage_type,
                Task.result_json["resource_id"].as_string() == storage_id,
            )
            .order_by(Task.queued_at, Task.task_id)
        )
        for result, state, pick in rows:
            if not result or not (version := result.get("version")):
                continue
            # Recovered receipts may refer to the same immutable output.
            if version not in states or states[version][0] not in PENDING_EVALUATIONS:
                states[version] = (state, pick)
    return states


async def _list_versions(
    scope: ProjectScope, services: Services, resource_type: str, storage_type: str, storage_id: str
) -> ToolOutcome[ResourceVersionListResult]:
    try:
        states = await _version_task_states(scope, services, storage_type, storage_id)
    except Exception:
        logger.warning("无法查询 %s/%s 的评估和优选状态", storage_type, storage_id, exc_info=True)
        states = None

    def _read():
        vm = VersionManager(services.projects.get_project_path(scope.project_name))
        return vm.get_versions(storage_type, storage_id)

    info = await asyncio.to_thread(_read)
    current_version = info.get("current_version")
    current = current_version if isinstance(current_version, int) else None
    entries: list[ResourceVersionEntry] = []
    draft_bindings: dict[tuple[str, str], Any] = {}
    for record in info.get("versions", []):
        if not isinstance(record, dict) or not isinstance(record.get("version"), int):
            continue
        ver = record["version"]
        fields = {}
        if states is not None:
            try:
                raw = record.get("evaluation")
                evaluation = MediaEvaluationRecord.model_validate(raw) if raw is not None else None
                fields = evaluation_fields(evaluation, *states.get(ver, (None, None)))
            except Exception:
                logger.warning("无法读取 %s/%s v%s 的评估", storage_type, storage_id, ver, exc_info=True)
        video_stage_summary: dict[str, Any] | None = None
        if storage_type in ("videos", "reference_videos"):
            from lib.artifacts.video_draft import parse_video_stage, project_video_stage_summary
            from server.services.tasks.draft_upgrade_tasks import resolve_draft_binding_for_ref

            stage = parse_video_stage(record)
            binding = None
            if stage.role == "draft" and stage.draft_ref is not None:
                key = (stage.draft_ref.provider_id, stage.draft_ref.provider_model_id)
                if key not in draft_bindings:
                    draft_bindings[key] = await resolve_draft_binding_for_ref(stage.draft_ref)
                binding = draft_bindings[key]
            video_stage_summary = project_video_stage_summary(record, binding=binding)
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
                video_stage=video_stage_summary,
                **fields,
            )
        )
    return ToolOutcome(
        value=ResourceVersionListResult(
            resource_type=resource_type, resource_id=storage_id, current_version=current, versions=entries
        )
    )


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
    def _load() -> str | None:
        project = services.projects.load_project(scope.project_name)
        if resource_id not in project_video_unit_ids(services.projects, scope.project_name, project):
            return None
        return "reference_videos" if is_reference_video_project(project) else "videos"

    storage_type = await asyncio.to_thread(_load)
    if storage_type is None:
        return _resource_not_found_problem(
            "video",
            resource_id,
            label="视频单元",
            hint="请先调用 get_episode_script 核对本集视频单元 ID",
            action="check_episode_script",
        )
    return await _list_versions(scope, services, "video", storage_type, resource_id)


async def _restore_version(
    scope: ProjectScope,
    services: Services,
    versions: VersionManager,
    *,
    resource_type: str,
    storage_type: str,
    resource_id: str,
    version: int,
    user_id: str = DEFAULT_USER_ID,
) -> ToolOutcome[ResourceVersionRestoreResult]:
    """资源适配器先定位规范 ID，再按存储类型执行恢复并统一返回版本信息。"""
    try:
        if is_typed_media_resource(storage_type):
            restored = await restore_typed_media_resource(
                project_manager=services.projects,
                versions=versions,
                project_name=scope.project_name,
                resource_type=storage_type,
                resource_id=resource_id,
                version=version,
            )
        else:
            restored = await restore_non_typed_media_resource(
                project_manager=services.projects,
                project_name=scope.project_name,
                resource_type=storage_type,
                resource_id=resource_id,
                version=version,
                change_source="worker",
                session_factory=services.sessions,
                queue=services.queue if storage_type == "grids" else None,
                user_id=user_id,
            )
    except ApiError as exc:
        return await asyncio.to_thread(
            _api_restore_problem,
            exc,
            resource_type=resource_type,
            resource_id=resource_id,
            versions=versions,
            storage_type=storage_type,
            storage_id=resource_id,
        )
    prompt = restored.get("prompt")
    return ToolOutcome(
        value=ResourceVersionRestoreResult(
            resource_type=resource_type,
            resource_id=resource_id,
            current_version=int(restored["current_version"]),
            restored_version=version,
            file_path=str(restored["file_path"]),
            prompt=prompt if isinstance(prompt, str) else None,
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

    return await _restore_version(
        scope,
        services,
        versions,
        resource_type="video",
        storage_type=storage_type,
        resource_id=resource_id,
        version=version,
    )


def _make_asset_adapter(asset_type: str) -> ResourceVersionAdapter:
    spec = ASSET_SPECS[asset_type]

    async def _list(
        resource_id: str,
        scope: ProjectScope,
        services: Services,
    ) -> ToolOutcome[ResourceVersionListResult]:
        def _load() -> str | None:
            project = services.projects.load_project(scope.project_name)
            return resolve_asset_key(project.get(spec.bucket_key), resource_id)

        canonical_id = await asyncio.to_thread(_load)
        if canonical_id is None:
            return _resource_not_found_problem(
                asset_type,
                resource_id,
                label=spec.label_zh,
                hint="请先调用 get_project_context 核对资产名称",
                action="get_project_context",
            )
        return await _list_versions(scope, services, asset_type, spec.bucket_key, canonical_id)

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
                hint="请先调用 get_project_context 核对资产名称",
                action="get_project_context",
            )
        return await _restore_version(
            scope,
            services,
            versions,
            resource_type=asset_type,
            storage_type=spec.bucket_key,
            resource_id=canonical_id,
            version=version,
        )

    return ResourceVersionAdapter(list_versions=_list, restore_version=_restore)


async def _list_derivative_versions(
    asset_type: str,
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    try:
        owner_name, derivative_name = split_derivative_artifact_id(resource_id)
    except ValueError as exc:
        return tool_problem(
            f"{derivative_task_type(asset_type)} 的 resource_id 须为「本体名/衍生名」: {exc}",
            code="invalid_request",
            params={"resource_type": derivative_task_type(asset_type), "resource_id": resource_id},
        )

    def _load() -> str | None:
        project = services.projects.load_project(scope.project_name)
        try:
            target = resolve_derivative_target(project, asset_type, owner_name, derivative_name)
        except KeyError, NotFoundError:
            return None
        return target.artifact_id

    canonical_id = await asyncio.to_thread(_load)
    if canonical_id is None:
        return _resource_not_found_problem(
            derivative_task_type(asset_type),
            resource_id,
            label="资产衍生",
            hint="请先调用 get_asset_sheet_status 核对本体与衍生名",
            action="get_asset_sheet_status",
        )
    return await _list_versions(
        scope, services, derivative_task_type(asset_type), derivative_resource_type(asset_type), canonical_id
    )


async def _restore_derivative_version(
    asset_type: str,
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
            f"{derivative_task_type(asset_type)} 的 resource_id 须为「本体名/衍生名」: {exc}",
            code="invalid_request",
            params={"resource_type": derivative_task_type(asset_type), "resource_id": resource_id},
        )

    def _locate() -> tuple[str | None, VersionManager]:
        project = services.projects.load_project(scope.project_name)
        try:
            target = resolve_derivative_target(project, asset_type, owner_name, derivative_name)
        except KeyError, NotFoundError:
            return None, VersionManager(services.projects.get_project_path(scope.project_name))
        canonical_id = target.artifact_id
        return canonical_id, VersionManager(services.projects.get_project_path(scope.project_name))

    canonical_id, versions = await asyncio.to_thread(_locate)
    if canonical_id is None:
        return _resource_not_found_problem(
            derivative_task_type(asset_type),
            resource_id,
            label="资产衍生",
            hint="请先调用 get_asset_sheet_status 核对本体与衍生名",
            action="get_asset_sheet_status",
        )
    return await _restore_version(
        scope,
        services,
        versions,
        resource_type=derivative_task_type(asset_type),
        storage_type=derivative_resource_type(asset_type),
        resource_id=canonical_id,
        version=version,
    )


async def _list_storyboard_versions(
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    def _load() -> bool:
        project = services.projects.load_project(scope.project_name)
        if is_reference_video_project(project):
            return False
        return resource_id in _script_item_ids(services.projects, scope.project_name)

    exists = await asyncio.to_thread(_load)
    if not exists:
        return _resource_not_found_problem(
            "storyboard",
            resource_id,
            label="分镜图",
            hint="请先调用 get_episode_script 核对分镜 ID（参考生视频项目无分镜图）",
            action="check_episode_script",
        )
    return await _list_versions(scope, services, "storyboard", "storyboards", resource_id)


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
    return await _restore_version(
        scope,
        services,
        versions,
        resource_type="storyboard",
        storage_type="storyboards",
        resource_id=resource_id,
        version=version,
    )


async def _list_grid_versions(
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    def _load() -> bool:
        project_path = services.projects.get_project_path(scope.project_name)
        return GridManager(project_path).get(resource_id) is not None

    try:
        exists = await asyncio.to_thread(_load)
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            raise
        return tool_problem(str(exc), code="invalid_request")
    if not exists:
        return _resource_not_found_problem(
            "grid",
            resource_id,
            label="多宫格联合图",
            hint="请先调用 list_grids 核对项目的 grid_id",
            action="list_grids",
        )
    return await _list_versions(scope, services, "grid", "grids", resource_id)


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
            hint="请先调用 list_grids 核对项目的 grid_id",
            action="list_grids",
        )
    return await _restore_version(
        scope,
        services,
        versions,
        resource_type="grid",
        storage_type="grids",
        resource_id=resource_id,
        version=version,
        user_id=user_id,
    )


async def _list_narration_audio_versions(
    resource_id: str,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[ResourceVersionListResult]:
    def _load() -> bool:
        return resource_id in _script_item_ids(services.projects, scope.project_name)

    exists = await asyncio.to_thread(_load)
    if not exists:
        return _resource_not_found_problem(
            "narration_audio",
            resource_id,
            label="旁白配音",
            hint="请先调用 get_episode_script 核对本集分镜/单元 ID",
            action="check_episode_script",
        )
    return await _list_versions(scope, services, "narration_audio", "audio", resource_id)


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
    return await _restore_version(
        scope,
        services,
        versions,
        resource_type="narration_audio",
        storage_type="audio",
        resource_id=resource_id,
        version=version,
    )


RESOURCE_VERSION_ADAPTERS: dict[str, ResourceVersionAdapter] = {
    "video": ResourceVersionAdapter(
        list_versions=_list_video_versions,
        restore_version=_restore_video_version,
    ),
    **{asset_type: _make_asset_adapter(asset_type) for asset_type in _ASSET_TYPES},
    **{
        derivative_task_type(t): ResourceVersionAdapter(
            list_versions=partial(_list_derivative_versions, t),
            restore_version=partial(_restore_derivative_version, t),
        )
        for t in DERIVATIVE_ASSET_TYPES
    },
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
        adapter = RESOURCE_VERSION_ADAPTERS[value.resource_type]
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
        adapter = RESOURCE_VERSION_ADAPTERS[value.resource_type]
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
