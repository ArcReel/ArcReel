"""
版本管理 API 路由

处理版本查询和还原请求。
"""

import asyncio
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from sqlalchemy import literal, select

from lib.db import async_session_factory
from lib.db.models.task import PENDING_EVALUATIONS, Task
from lib.project.asset_derivatives import DERIVATIVE_RESOURCE_TYPES, derivative_asset_type_for_resource
from lib.project.asset_types import DERIVATIVES_FIELD
from lib.project.asset_views import VIEWS_FIELD, AssetViewTarget
from server.services.admission.asset_sheet_batch import project_asset_sheet_units

logger = logging.getLogger(__name__)

from lib.artifacts.artifact_version_provenance import is_typed_media_resource
from lib.artifacts.version_manager import KEPT_SHEET_BASIS_DIGEST, MediaEvaluationRecord, VersionManager
from lib.edit_timeline.sources import load_episode_script_units
from lib.generation.asset_admission import AssetTarget, asset_admission_locks, check_asset_write
from lib.generation.generation_queue import get_generation_queue
from lib.infra.api_errors import BadRequestError
from lib.infra.async_thread import run_sync_transaction
from lib.material.work_files import local_work_files
from lib.project.asset_derivatives import derivative_artifact_id, split_derivative_artifact_id
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from lib.project.resource_paths import CHARACTER_DERIVATIVE_RESOURCE_TYPE, SCENE_DERIVATIVE_RESOURCE_TYPE
from lib.script.grid.grid_access import ensure_grid_writable
from lib.telemetry.client import telemetry
from lib.telemetry.project_events import record_rework
from server.services.currency.artifact_version_restore import (
    is_typed_media_version_restorable,
)
from server.services.currency.non_typed_media_restore import restore_non_typed_version
from server.services.currency.shot_currency import generation_prompt
from server.services.currency.typed_media_restore import resolve_media_file, restore_typed_media_resource
from server.services.presentation.presentation_read_model import is_presentation_version_available

router = APIRouter()

_RESTORABLE_RESOURCE_TYPES = frozenset(
    {
        "storyboards",
        "videos",
        "audio",
        "characters",
        "scenes",
        "props",
        "products",
        "reference_videos",
        "grids",
        *DERIVATIVE_RESOURCE_TYPES,
        "character_views",
    }
)


def get_version_manager(project_name: str) -> VersionManager:
    """获取项目的版本管理器"""
    project_path = get_project_manager().get_project_path(project_name)
    return VersionManager(project_path)


def _resolve_resource_path(
    resource_type: str,
    resource_id: str,
    project_path: Path,
) -> tuple[Path, str]:
    """返回 (current_file_absolute, relative_file_path)；资源类型不可还原或 ID 越界时抛出领域异常。"""
    if resource_type not in _RESTORABLE_RESOURCE_TYPES:
        raise BadRequestError("unsupported_resource_type", resource_type=resource_type)
    return resolve_media_file(resource_type, resource_id, project_path)


_RESOURCE_TO_ASSET_TYPE: dict[str, str] = {
    "characters": "character",
    "scenes": "scene",
    "props": "prop",
    "products": "product",
}


async def _pending(project_name: str) -> set[tuple[str, str, int]]:
    async with async_session_factory() as session:
        pending_evals = [literal(state, literal_execute=True) for state in PENDING_EVALUATIONS]
        results = await session.scalars(
            select(Task.result_json).where(Task.project_name == project_name, Task.eval_state.in_(pending_evals))
        )
        pending: set[tuple[str, str, int]] = set()
        for r in results:
            if not r:
                continue
            if r.get("version") and r.get("resource_id") and r.get("resource_type"):
                pending.add((r["resource_type"], r["resource_id"], r["version"]))
            for entry in r.get("committed_views") or ():
                if (
                    isinstance(entry, dict)
                    and entry.get("version")
                    and entry.get("resource_id")
                    and entry.get("resource_type")
                ):
                    pending.add((entry["resource_type"], entry["resource_id"], entry["version"]))
        return pending


async def _flags(project_name: str, keys: list[tuple[str, str]]) -> dict[str, list[dict[str, Any]]]:
    pending = await _pending(project_name)
    current = await asyncio.to_thread(lambda: get_version_manager(project_name).get_current_records_bulk(keys))
    flags: dict[str, list[dict[str, Any]]] = {}
    for (kind, key), row in current.items():
        version = row["version"]
        entry = {"resource_type": kind, "version": version}
        if raw := row.get("evaluation"):
            evaluation = MediaEvaluationRecord.model_validate(raw)
            flags.setdefault(key, []).append({**entry, **evaluation.model_dump()})
        elif (kind, key, version) in pending:
            flags.setdefault(key, []).append({**entry, "evaluation_state": "pending"})
    return flags


@router.get("/projects/{project_name}/episodes/{episode}/media-evaluations")
async def shot_evaluations(project_name: str, episode: int) -> dict[str, list[dict[str, Any]]]:
    script = await asyncio.to_thread(load_episode_script_units, get_project_manager(), project_name, episode)
    kinds = (script.video_resource_type,) if script.kind == "video_units" else ("videos", "storyboards")
    return await _flags(project_name, [(kind, unit.unit_id) for unit in script.units for kind in kinds])


def _project_character_view_keys(project: dict[str, Any]) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    characters = project.get("characters")
    if not isinstance(characters, dict):
        return keys
    for owner, entry in characters.items():
        if not isinstance(entry, dict):
            continue
        for slot in entry.get(VIEWS_FIELD) or {}:
            try:
                target = AssetViewTarget("character", owner, None, slot)
            except ValueError:
                continue
            keys.append((target.resource_type, target.resource_id))
        derivatives = entry.get(DERIVATIVES_FIELD)
        if not isinstance(derivatives, dict):
            continue
        for derivative, d_entry in derivatives.items():
            if not isinstance(d_entry, dict):
                continue
            for slot in d_entry.get(VIEWS_FIELD) or {}:
                try:
                    target = AssetViewTarget("character", owner, derivative, slot)
                except ValueError:
                    continue
                keys.append((target.resource_type, target.resource_id))
    return keys


@router.get("/projects/{project_name}/asset-evaluations")
async def asset_evaluations(project_name: str) -> dict[str, list[dict[str, Any]]]:
    project = await asyncio.to_thread(get_project_manager().load_project, project_name)
    keys = [(unit.resource_type, unit.name) for unit in project_asset_sheet_units(project)]
    keys.extend(_project_character_view_keys(project))
    return await _flags(project_name, keys)


@router.get("/projects/{project_name}/versions/{resource_type}/{resource_id}")
async def get_versions(
    project_name: str,
    resource_type: str,
    resource_id: str,
):
    """
    获取资源的所有版本列表

    Args:
        project_name: 项目名称
        resource_type: 资源类型 (storyboards, videos, characters, scenes, props)
        resource_id: 资源 ID
    """
    return await read_resource_versions(project_name, resource_type, resource_id)


def _view_id(owner: str, look: str, slot: str) -> str:
    try:
        return AssetViewTarget.from_resource("character_views", f"{owner}/{look}/{slot}").resource_id
    except ValueError as exc:
        raise BadRequestError("request_invalid") from exc


@router.get("/projects/{project_name}/versions/character_views/{owner}/{look}/{slot}")
async def get_view_versions(project_name: str, owner: str, look: str, slot: str):
    return await read_resource_versions(project_name, "character_views", _view_id(owner, look, slot))


@router.post("/projects/{project_name}/versions/character_views/{owner}/{look}/{slot}/restore/{version}")
async def restore_view_version(project_name: str, owner: str, look: str, slot: str, version: int):
    return await restore_resource_version(project_name, "character_views", _view_id(owner, look, slot), version)


@router.get("/projects/{project_name}/versions/character-derivative/{owner_name}/{derivative_name}")
async def get_derivative_versions(
    project_name: str,
    owner_name: str,
    derivative_name: str,
):
    """获取一个角色衍生资产图的版本列表。

    衍生的资源 id 是 ``本体名/衍生名``，塞不进通用版本路由的单段路径参数，故单列两段路径。
    """
    return await read_resource_versions(
        project_name,
        CHARACTER_DERIVATIVE_RESOURCE_TYPE,
        derivative_artifact_id(owner_name, derivative_name),
    )


@router.post("/projects/{project_name}/versions/character-derivative/{owner_name}/{derivative_name}/restore/{version}")
async def restore_derivative_version(
    project_name: str,
    owner_name: str,
    derivative_name: str,
    version: int,
):
    """把一个角色衍生资产图切回指定历史版本。"""
    return await restore_resource_version(
        project_name,
        CHARACTER_DERIVATIVE_RESOURCE_TYPE,
        derivative_artifact_id(owner_name, derivative_name),
        version,
    )


@router.get("/projects/{project_name}/versions/scene-derivative/{owner_name}/{derivative_name}")
async def get_scene_derivative_versions(
    project_name: str,
    owner_name: str,
    derivative_name: str,
):
    """获取一个场景变体资产图的版本列表。"""
    return await read_resource_versions(
        project_name,
        SCENE_DERIVATIVE_RESOURCE_TYPE,
        derivative_artifact_id(owner_name, derivative_name),
    )


@router.post("/projects/{project_name}/versions/scene-derivative/{owner_name}/{derivative_name}/restore/{version}")
async def restore_scene_derivative_version(
    project_name: str,
    owner_name: str,
    derivative_name: str,
    version: int,
):
    """把一个场景变体资产图切回指定历史版本。"""
    return await restore_resource_version(
        project_name,
        SCENE_DERIVATIVE_RESOURCE_TYPE,
        derivative_artifact_id(owner_name, derivative_name),
        version,
    )


async def read_resource_versions(project_name: str, resource_type: str, resource_id: str) -> dict[str, Any]:
    """版本列表的读取实现。资源 id 带层级（衍生）的路由不能走单段路径参数，共用此函数。"""
    try:

        def _sync():
            canonical = get_project_manager().get_project_path(project_name).name
            vm = get_version_manager(canonical)
            versions_info = vm.get_versions(resource_type, resource_id)
            for record in versions_info.get("versions", []):
                if resource_type == "storyboards":
                    record["generation_prompt"] = generation_prompt(resource_id, record)
                    record["kept_from_older_prompt"] = bool(record.get(KEPT_SHEET_BASIS_DIGEST))
                record["restorable"] = is_typed_media_version_restorable(resource_type, record)
                record["presentation_available"] = is_presentation_version_available(resource_type, record)
            return canonical, {"resource_type": resource_type, "resource_id": resource_id, **versions_info}

        canonical_project, result = await asyncio.to_thread(_sync)
        records = result.get("versions", [])
        pending = await _pending(canonical_project)
        for row in records:
            if not row.get("evaluation") and (resource_type, resource_id, row.get("version")) in pending:
                row["evaluation_state"] = "pending"
        groups = {row["candidate_group_id"] for row in records if row.get("candidate_group_id")}
        if groups:
            failures = await get_generation_queue().candidate_failures(canonical_project, groups)
            for row in records:
                if group := row.get("candidate_group_id"):
                    row["candidate_failed_count"] = failures.get(group, 0)
        if resource_type in ("videos", "reference_videos"):
            from lib.artifacts.video_draft import (
                VIDEO_STAGE_METADATA_KEY,
                DraftUpgradeBinding,
                parse_video_stage,
                project_video_stage_summary,
            )
            from server.services.tasks.draft_upgrade_tasks import resolve_draft_binding_for_ref

            bindings: dict[tuple[str, str], DraftUpgradeBinding | None] = {}
            for row in records:
                stage = parse_video_stage(row)
                binding: DraftUpgradeBinding | None = None
                if stage.role == "draft" and stage.draft_ref is not None:
                    key = (stage.draft_ref.provider_id, stage.draft_ref.provider_model_id)
                    if key not in bindings:
                        bindings[key] = await resolve_draft_binding_for_ref(stage.draft_ref)
                    binding = bindings[key]
                row[VIDEO_STAGE_METADATA_KEY] = project_video_stage_summary(row, binding=binding)
        return result

    except ValueError as e:
        logger.warning("版本查询请求非法: %s", e)
        raise BadRequestError("request_invalid") from e


@router.post("/projects/{project_name}/versions/{resource_type}/{resource_id}/restore/{version}")
async def restore_version(
    project_name: str,
    resource_type: str,
    resource_id: str,
    version: int,
):
    """
    切换到指定版本

    会将指定版本复制到当前路径，并把当前版本指针切换到该版本。

    Args:
        project_name: 项目名称
        resource_type: 资源类型
        resource_id: 资源 ID
        version: 要还原的版本号
    """
    return await restore_resource_version(project_name, resource_type, resource_id, version)


async def _locate_version_work_file(
    project_name: str, resource_type: str, resource_id: str, version: int
) -> tuple[Path, str | None, str | None]:
    """定位待还原快照，调用方在取回与整个还原期间登记使用。"""

    def _locate() -> tuple[Path, str | None, str | None]:
        project_path = get_project_manager().get_project_path(project_name)
        records = get_version_manager(project_name).get_versions(resource_type, resource_id)["versions"]
        record = next((item for item in records if item.get("version") == version), None)
        file = record.get("file") if isinstance(record, dict) else None
        group = record.get("candidate_group_id") if isinstance(record, dict) else None
        return project_path, file if isinstance(file, str) else None, group

    return await asyncio.to_thread(_locate)


async def restore_resource_version(
    project_name: str,
    resource_type: str,
    resource_id: str,
    version: int,
) -> dict[str, Any]:
    """版本还原的实现。资源 id 带层级（衍生）的路由不能走单段路径参数，共用此函数。"""

    async def restored(response: dict[str, Any]) -> dict[str, Any]:
        if telemetry.enabled:

            def feedback() -> None:
                history = get_version_manager(project_name).get_versions(resource_type, resource_id)["versions"]
                selected = next((row for row in history if row["version"] == version), None)
                if not selected or not (group := selected.get("candidate_group_id")):
                    return
                auto_row = next(
                    (
                        row
                        for row in history
                        if row.get("candidate_group_id") == group and (row.get("evaluation") or {}).get("auto_selected")
                    ),
                    None,
                )
                if not auto_row:
                    return
                evaluation = selected.get("evaluation") or {}
                picked_score = evaluation.get("score")
                auto_score = auto_row["evaluation"].get("score")
                telemetry.media_evaluation(
                    phase="feedback",
                    feedback_source="version_restore",
                    auto_pick_kept=bool(evaluation.get("auto_selected")),
                    project_hash=telemetry.anon_ref(project_name),
                    target_hash=telemetry.anon_ref(resource_id),
                    candidate_group_hash=telemetry.anon_ref(group),
                    resource_type=resource_type,
                    input_mode=evaluation.get("input_mode"),
                    **telemetry.model_pair_properties(evaluation.get("model")),
                    picked_score=picked_score,
                    auto_picked_score=auto_score,
                    score_delta=picked_score - auto_score
                    if isinstance(picked_score, int) and isinstance(auto_score, int)
                    else None,
                )

            try:
                await asyncio.to_thread(feedback)
            except Exception:
                logger.warning("Evaluation feedback unavailable")

        await record_rework("version_rollback", project_name, resource_id, source="webui", resource_type=resource_type)
        return response

    try:
        if is_typed_media_resource(resource_type):
            vm = await asyncio.to_thread(get_version_manager, project_name)
            with project_change_source("webui"):
                return await restored(
                    await restore_typed_media_resource(
                        project_manager=get_project_manager(),
                        versions=vm,
                        project_name=project_name,
                        resource_type=resource_type,
                        resource_id=resource_id,
                        version=version,
                    )
                )

        def _sync():
            if resource_type == "grids":
                ensure_grid_writable(get_project_manager().load_project(project_name))

            vm = get_version_manager(project_name)
            project_path = get_project_manager().get_project_path(project_name)
            current_file, file_path = _resolve_resource_path(resource_type, resource_id, project_path)

            result = restore_non_typed_version(
                project_manager=get_project_manager(),
                change_source="webui",
                versions=vm,
                resource_type=resource_type,
                project_name=project_name,
                resource_id=resource_id,
                version=version,
                current_file=current_file,
                file_path=file_path,
                project_path=project_path,
            )

            asset_fingerprints: dict[str, int] = {}
            if current_file.exists():
                asset_fingerprints[file_path] = current_file.stat().st_mtime_ns

            return {
                "success": True,
                **result,
                "file_path": file_path,
                "asset_fingerprints": asset_fingerprints,
            }

        targets = []
        if resource_type == "character_views":
            view = AssetViewTarget.from_resource(resource_type, resource_id)
            targets.append(
                AssetTarget(
                    "character",
                    view.owner_key,
                    "derivative_image" if view.derivative_key else "image",
                    view.derivative_key,
                )
            )
        elif derivative_type := derivative_asset_type_for_resource(resource_type):
            owner, derivative = split_derivative_artifact_id(resource_id)
            targets.append(AssetTarget(derivative_type, owner, "derivative_image", derivative))
        elif (asset_type := _RESOURCE_TO_ASSET_TYPE.get(resource_type)) is not None:
            targets.append(AssetTarget(asset_type, resource_id, "image"))
        async with asset_admission_locks(project_name, *targets):
            project_path, file, group = await _locate_version_work_file(
                project_name, resource_type, resource_id, version
            )
            if targets:
                await check_asset_write(project_name, *targets, restoring_group=group)
            async with local_work_files(project_path, [file] if file is not None else []):
                return await restored(await run_sync_transaction(_sync))

    except ValueError as e:
        logger.warning("版本还原请求非法: %s", e)
        raise BadRequestError("request_invalid") from e
