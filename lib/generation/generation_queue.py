"""
Async generation task queue shared by WebUI and skills.

Wraps TaskRepository with a module-level singleton pattern.
"""

import asyncio
import json
import logging
import threading
import uuid
from collections.abc import AsyncGenerator, Callable, Collection, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

import portalocker

from lib.backends.backend_runtime import install_provider_job_id_store
from lib.catalog.errors import ModelNotInCatalogError
from lib.db import safe_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.db.repositories.task_repo import TaskCommitGuard, TaskRepository
from lib.generation.asset_admission import asset_admission_locks, asset_task_target, require_asset_idle
from lib.generation.generation_admission import admission_file_locks, generation_admission_lock
from lib.generation.generation_batch import (
    GenerationBatchBlockedItem,
    GenerationBatchCancelResult,
    GenerationBatchReadModel,
    GenerationBatchRequestSnapshot,
    build_generation_batch_read_model,
    validate_blocked_items,
)
from lib.generation.render_lane import RENDER_MEDIA_TYPE, RENDER_PROVIDER_ID, is_render_task_type
from lib.generation.request_identity import BatchRequestInputCache, request_input
from lib.generation.spec import GenerationSpec, generation_options, request_settings, resolve_target_settings
from lib.generation.task_terminal_events import emit_task_terminal_events
from lib.generation.usage_events import record_batch, record_task
from lib.infra.async_thread import run_noninterruptible_async, run_sync_transaction
from lib.project.asset_derivatives import DERIVATIVE_TASK_TYPE
from lib.project.focus import WindowSource
from lib.project.project_change_hints import current_origin
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_guard import assert_project_migration_ok
from lib.script.shot_models import resolve_grid_spec
from lib.telemetry.client import telemetry

if TYPE_CHECKING:
    from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
    from lib.config.resolver import ConfigResolver, ProviderModel, VideoGenerationType
    from lib.script.reference_video.execution_checkpoint import VideoSubmissionCheckpoint
    from lib.script.reference_video.request_projection import ReferenceUnitRequestProjection

logger = logging.getLogger(__name__)


def _normalized_script_file(script_file: str | None) -> str | None:
    """入队与在途探测共用的剧本定位：`scripts/episode_N.json` 与 `episode_N.json` 是同一剧本的别名。

    去重键含剧本文件名，Web 传账本原值、Agent 传纯文件名，不归一就会把同一单元排成两个任务。
    """
    return ProjectManager.normalize_script_filename(script_file) if script_file is not None else None


_VIDEO_EXECUTION_IDENTITY_KEYS = frozenset({"video_provider_i2v", "video_provider_r2v"})
_REFERENCE_VIDEO_ENQUEUE_PAYLOAD_KEYS = frozenset(
    {"script_file", "reference_request_options", "count", "generation_options"}
)


def _render_request_facts(payload: dict[str, Any] | None) -> dict[str, Any]:
    """渲染任务的整个载荷就是请求（剪辑时间线、修订与版本）；同一产物身份不同请求不去重。"""
    return dict(payload or {})


def _media_request_facts(payload: dict[str, Any] | None) -> dict[str, Any]:
    # 剧本别名由队列键归一。未指定的可选参数与显式 null 等价。
    return {
        k: v
        for k, v in (payload or {}).items()
        if k not in {"script_file", "_origin_window_id"} and v is not None and v != {}
    }


class TaskType(StrEnum):
    """生成任务队列的全部合法任务类型。"""

    FREE_IMAGE = "free_image"
    FREE_VIDEO = "free_video"
    STORYBOARD = "storyboard"
    GRID = "grid"
    TTS = "tts"
    VIDEO = "video"
    REFERENCE_VIDEO = "reference_video"
    CHARACTER = "character"
    SCENE = "scene"
    PROP = "prop"
    PRODUCT = "product"
    CHARACTER_DERIVATIVE = "character_derivative"
    IMAGE_EDIT = "image_edit"
    VOICE_SAMPLE = "voice_sample"
    RENDER_STORYBOARD_EXPORT = "render_storyboard_export"
    RENDER_FINAL_CUT = "render_final_cut"
    RENDER_JIANYING_DRAFT = "render_jianying_draft"


type DedupeFactExtractor = Callable[[dict[str, Any] | None], dict[str, Any]]

DEDUPE_FACT_EXTRACTORS: Mapping[TaskType, DedupeFactExtractor] = {
    TaskType.FREE_IMAGE: _media_request_facts,
    TaskType.FREE_VIDEO: _media_request_facts,
    TaskType.STORYBOARD: _media_request_facts,
    TaskType.GRID: _media_request_facts,
    TaskType.TTS: _media_request_facts,
    TaskType.VIDEO: _media_request_facts,
    TaskType.REFERENCE_VIDEO: _media_request_facts,
    TaskType.CHARACTER: _media_request_facts,
    TaskType.SCENE: _media_request_facts,
    TaskType.PROP: _media_request_facts,
    TaskType.PRODUCT: _media_request_facts,
    TaskType.CHARACTER_DERIVATIVE: _media_request_facts,
    TaskType.IMAGE_EDIT: _media_request_facts,
    TaskType.VOICE_SAMPLE: _media_request_facts,
    TaskType.RENDER_STORYBOARD_EXPORT: _render_request_facts,
    TaskType.RENDER_FINAL_CUT: _render_request_facts,
    TaskType.RENDER_JIANYING_DRAFT: _render_request_facts,
}

if _missing_dedupe_task_types := set(TaskType) - set(DEDUPE_FACT_EXTRACTORS):
    raise RuntimeError(
        f"TaskType members missing from DEDUPE_FACT_EXTRACTORS: {sorted(m.value for m in _missing_dedupe_task_types)}"
    )


def resolve_dedupe_fact_extractor(task_type: str) -> DedupeFactExtractor:
    try:
        resolved = TaskType(task_type)
    except ValueError as exc:
        raise ValueError(f"Unregistered generation task_type for dedupe facts: {task_type!r}") from exc
    return DEDUPE_FACT_EXTRACTORS[resolved]


class ActiveTaskRequestConflict(RuntimeError):
    """An active task owns the resource with different request facts."""

    def __init__(self, *, resource_id: str, existing_task_id: str) -> None:
        self.resource_id = resource_id
        self.existing_task_id = existing_task_id
        super().__init__(
            f"resource '{resource_id}' already has active task '{existing_task_id}' with different request options"
        )


class GenerationBatchNotFound(ValueError):
    pass


async def cleanup_fresh_generation_batch(
    queue: GenerationQueue,
    *,
    project_name: str,
    batch_id: str,
    user_id: str,
    failure: BaseException,
) -> None:
    """Settle best-effort cleanup without replacing the submission failure.

    A batch with no members is deleted. Once any member has been enqueued the batch cannot be
    deleted, and submission has ended, so it settles to ``submitted`` to let its enqueued members
    reach a terminal state instead of staying ``submitting`` forever. A batch row that was never
    persisted has nothing to settle.
    """

    try:
        deleted = await run_noninterruptible_async(
            queue.delete_fresh_generation_batch(
                project_name=project_name,
                batch_id=batch_id,
                user_id=user_id,
            )
        )
        if not deleted:
            with suppress(GenerationBatchNotFound):
                await run_noninterruptible_async(
                    queue.mark_generation_batch_submitted(
                        project_name=project_name,
                        batch_id=batch_id,
                        user_id=user_id,
                    )
                )
    except BaseException as cleanup_failure:
        failure.add_note(f"fresh batch cleanup also failed: {cleanup_failure}")


class DispatchProviderChanged(RuntimeError):
    """执行投影与 worker 已占用的 provider 槽不一致，需要回队重认领。"""

    def __init__(self, *, claimed_provider_id: str, actual_provider_id: str) -> None:
        self.claimed_provider_id = claimed_provider_id
        self.actual_provider_id = actual_provider_id
        super().__init__(f"dispatch provider changed: {claimed_provider_id} -> {actual_provider_id}")


def ensure_dispatch_provider(claimed_provider_id: str | None, actual_provider_id: str) -> None:
    """执行入口核对：按项目现状解析出的 provider 与认领时占用的槽不一致时抛 :class:`DispatchProviderChanged`。

    调用方必须在任何供应商调用之前核对。``claimed_provider_id`` 为 None 表示调用方不经 worker
    认领（直接调用），不核对。
    """
    if claimed_provider_id is not None and actual_provider_id != claimed_provider_id:
        raise DispatchProviderChanged(claimed_provider_id=claimed_provider_id, actual_provider_id=actual_provider_id)


def reference_video_enqueue_payload(
    payload: dict[str, Any] | None,
    *,
    script_file: str | None,
) -> dict[str, Any]:
    """把新入队的参考生视频载荷收窄为定位与请求选项。

    prompt、references、style、duration 等可变请求事实不是任务快照；worker 开始时
    从当前 project/script/unit 重新投影。提交后的执行身份保存在专用 checkpoint，
    不经过该入队边界。
    """

    normalized = {key: value for key, value in (payload or {}).items() if key in _REFERENCE_VIDEO_ENQUEUE_PAYLOAD_KEYS}
    if "reference_request_options" in normalized:
        from lib.script.reference_video.request_projection import ReferenceRequestOptions

        normalized["reference_request_options"] = ReferenceRequestOptions.from_payload(
            {"reference_request_options": normalized["reference_request_options"]}
        ).to_payload()
    if script_file is not None:
        normalized["script_file"] = script_file
    return normalized


def without_video_execution_identity(payload: dict[str, Any] | None) -> dict[str, Any]:
    """移除 payload 中的 enqueue-time 视频身份，使未提交任务按当前配置投影。"""

    return {key: value for key, value in (payload or {}).items() if key not in _VIDEO_EXECUTION_IDENTITY_KEYS}


without_reference_video_execution_identity = without_video_execution_identity


async def video_bucket_for_queued_task(
    *,
    project: dict | None,
    project_name: str | None,
    task_type: str,
    payload: dict[str, Any] | None,
    resource_id: str | None,
) -> VideoGenerationType | None:
    """视频任务的定桶口径，入队派生与 worker 限流投影共用、与执行侧同步（ADR 0015）。

    图生视频 / 宫格 → i2v；参考生视频调公共 request projection 按当前实际可用资产分流——
    无参考图的视频单元 → i2v，其余 → r2v。剧本 / unit / 能力读不到时回退代表桶 r2v；
    回退只影响 claim 池过滤与限流槽路由的精度，执行层仍在处理开始时重新投影。
    表外任务类型返回 None（不定桶）。
    """
    from lib.config.resolver import VIDEO_BUCKET_BY_TASK_TYPE

    if task_type != "reference_video":
        return VIDEO_BUCKET_BY_TASK_TYPE.get(task_type)
    fallback = VIDEO_BUCKET_BY_TASK_TYPE["reference_video"]
    projection = await reference_projection_for_queued_task(
        project=project,
        project_name=project_name,
        payload=payload,
        resource_id=resource_id,
    )
    return projection.hydrated_generation_type if projection is not None else fallback


def _stable_cache_key(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


@dataclass(slots=True)
class BatchEnqueueItem:
    """One item to enqueue through :meth:`GenerationQueue.enqueue_batch_tasks`."""

    task_type: str
    media_type: str
    resource_id: str
    payload: dict[str, Any] | None = None
    script_file: str | None = None
    resource_type: str | None = None
    source: str = "webui"
    dependency_task_id: str | None = None
    dependency_group: str | None = None
    dependency_index: int | None = None
    provider_id: str | None = None
    batch_unit_id: str | None = None
    batch_unit_ids: tuple[str, ...] = ()
    count: int | None = None
    commit_guard: TaskCommitGuard | None = None


class BatchEnqueueContext:
    """Batch-scoped cache shared across all items in one :func:`submit_generation_batch`."""

    def __init__(
        self,
        *,
        project_name: str,
        project_manager: ProjectManager | None,
        session_factory: Any,
        batch_id: str | None = None,
        batch_unit_bounds: tuple[frozenset[str], frozenset[str]] | None = None,
    ) -> None:
        from lib.config.resolver import ConfigResolver

        self.project_name = project_name
        self.batch_id = batch_id
        self._batch_unit_bounds = batch_unit_bounds
        self.input_cache = BatchRequestInputCache(project_manager, project_name)
        self.resolver = ConfigResolver(session_factory)
        self.image_identity_cache: dict[tuple[Any, ...], Any] = {}
        self.video_identity_cache: dict[tuple[Any, ...], Any] = {}
        self.audio_identity_cache: dict[tuple[Any, ...], Any] = {}
        self.ref_facts_lookups: dict[tuple[Any, ...], Any] = {}
        self._ref_expansion: Any = None
        self._ref_shared_assets: Any = None

    def require_batch_units(self, unit_ids: tuple[str, ...]) -> None:
        if self.batch_id is None:
            return
        if self._batch_unit_bounds is None:
            unit_id = unit_ids[0] if unit_ids else ""
            raise ValueError(f"batch '{self.batch_id}' does not own unit '{unit_id}' in project '{self.project_name}'")
        requested_ids, blocked_ids = self._batch_unit_bounds
        invalid = next(
            (unit_id for unit_id in unit_ids if unit_id not in requested_ids or unit_id in blocked_ids),
            None,
        )
        if invalid is not None:
            raise ValueError(f"batch '{self.batch_id}' does not own unit '{invalid}' in project '{self.project_name}'")

    def get_ref_facts_lookup(self, project: dict[str, Any]) -> Any:
        from lib.script.reference_video.request_projection import configured_reference_request_facts

        key = (
            project.get("video_provider_r2v"),
            project.get("video_provider_i2v"),
            project.get("video_backend"),
            project.get("video_resolution"),
            project.get("video_generate_audio"),
            project.get("generation_mode"),
            project.get("content_mode"),
            _stable_cache_key(project.get("video_model_settings")),
        )
        lookup = self.ref_facts_lookups.get(key)
        if lookup is None:
            lookup = configured_reference_request_facts(project, self.resolver)
            self.ref_facts_lookups[key] = lookup
        return lookup

    def get_ref_expansion_sync(self, project: dict[str, Any]) -> Any:
        if self._ref_expansion is None:
            from lib.script.reference_video.request_projection import ReferenceExpansionCache

            self._ref_expansion = ReferenceExpansionCache(project, self.input_cache.project_path)
        return self._ref_expansion

    def get_ref_shared_assets_sync(self, project: dict[str, Any]) -> Any:
        if self._ref_shared_assets is None:
            from lib.script.reference_video.artifact_selection import CurrentReferenceAssets
            from lib.script.reference_video.request_projection import MemoizedReferenceAssets

            self._ref_shared_assets = MemoizedReferenceAssets(
                CurrentReferenceAssets(self.input_cache.project_path, project)
            )
        return self._ref_shared_assets


async def reference_projection_for_queued_task(
    *,
    project: dict | None,
    project_name: str | None,
    payload: dict[str, Any] | None,
    resource_id: str | None,
    batch_ctx: BatchEnqueueContext | None = None,
    prehydrated: Any = None,
) -> ReferenceUnitRequestProjection | None:
    """按任务定位信息读取当前 unit，并生成 claim/限流共用的 current-state 投影。"""

    from lib.project.project_manager import get_project_manager
    from lib.script.reference_video.request_projection import (
        ReferenceRequestOptions,
        ReferenceUnitRequestProjector,
        project_reference_unit_request,
    )
    from lib.script.reference_video.units import find_reference_unit

    script_file = (payload or {}).get("script_file")
    if project is None or not project_name or not script_file or not resource_id:
        return None
    try:
        if batch_ctx is not None:
            if not batch_ctx.input_cache.has_cached_script(str(script_file)):
                script, by_id = await asyncio.to_thread(
                    lambda: (
                        batch_ctx.input_cache.load_script(str(script_file)),
                        batch_ctx.input_cache.script_items_index(str(script_file))[0],
                    )
                )
            else:
                script = batch_ctx.input_cache.load_script(str(script_file))
                by_id, _ = batch_ctx.input_cache.script_items_index(str(script_file))
            found = by_id.get(str(resource_id))
            unit = found[0] if found is not None else find_reference_unit(script, str(resource_id))
            if unit is None:
                return None
            lookup = batch_ctx.get_ref_facts_lookup(project)
            if prehydrated is not None:
                availability, hydration = prehydrated
                projector = ReferenceUnitRequestProjector(lookup, availability, None)
                return await projector.project_hydrated(
                    project=project,
                    unit=unit,
                    hydration=hydration,
                    options=ReferenceRequestOptions(),
                )
            expansion = await asyncio.to_thread(batch_ctx.get_ref_expansion_sync, project)
            availability = await asyncio.to_thread(batch_ctx.get_ref_shared_assets_sync, project)
            return await project_reference_unit_request(
                project=project,
                script=script,
                unit=unit,
                project_path=batch_ctx.input_cache.project_path,
                options=ReferenceRequestOptions(),
                resolver=batch_ctx.resolver,
                request_facts_lookup=lookup,
                expansion=expansion,
                shared_assets=lambda: availability,
                check_asset_links=False,
            )
        pm = await asyncio.to_thread(get_project_manager)
        script = await run_sync_transaction(pm.load_script, project_name, str(script_file))
        project_path = await asyncio.to_thread(pm.get_project_path, project_name)
        unit = find_reference_unit(script, str(resource_id))
        if unit is None:
            return None
        return await project_reference_unit_request(
            project=project,
            script=script,
            unit=unit,
            project_path=project_path,
            options=ReferenceRequestOptions(),
            check_asset_links=False,
        )
    except Exception:
        logger.debug("reference_video 当前请求投影失败，限流路由回退代表桶", exc_info=True)
        return None


async def resolve_video_execution_for_queued_task(
    *,
    resolver: ConfigResolver,
    project: dict | None,
    project_name: str | None,
    task_type: str,
    payload: dict[str, Any] | None,
    resource_id: str | None,
    batch_ctx: BatchEnqueueContext | None = None,
    prehydrated: Any = None,
) -> tuple[ProviderModel, VideoGenerationType | None]:
    """解析队列视频任务的当前身份与任务类型桶，供入队 advisory 和 worker 限流共用。"""

    projection = (
        await reference_projection_for_queued_task(
            project=project,
            project_name=project_name,
            payload=payload,
            resource_id=resource_id,
            batch_ctx=batch_ctx,
            prehydrated=prehydrated,
        )
        if task_type == "reference_video"
        else None
    )
    if projection is not None and projection.request_facts is not None:
        from lib.config.resolver import ProviderModel

        return ProviderModel(
            projection.provider_id or "", projection.model_id or ""
        ), projection.hydrated_generation_type

    if task_type == "reference_video":
        from lib.config.resolver import VIDEO_BUCKET_BY_TASK_TYPE

        generation_type: VideoGenerationType | None = (
            projection.hydrated_generation_type
            if projection is not None
            else VIDEO_BUCKET_BY_TASK_TYPE["reference_video"]
        )
    else:
        generation_type = await video_bucket_for_queued_task(
            project=project,
            project_name=project_name,
            task_type=task_type,
            payload=payload,
            resource_id=resource_id,
        )
    execution_payload = (
        without_video_execution_identity(payload) if task_type in ("video", "reference_video") else payload
    )
    from lib.config.resolver import ProviderModel, VideoBucketCapabilityError
    from lib.video_runtime.resolution import VideoRuntime

    cache_key: tuple[Any, ...] | None = None
    if batch_ctx is not None:
        proj = project or {}
        ep = execution_payload or {}
        cache_key = (
            generation_type,
            proj.get("video_provider_i2v"),
            proj.get("video_provider_r2v"),
            proj.get("video_backend"),
            proj.get("video_resolution"),
            proj.get("video_generate_audio"),
            proj.get("generation_mode"),
            proj.get("content_mode"),
            _stable_cache_key(proj.get("video_model_settings")),
            ep.get("video_provider_i2v"),
            ep.get("video_provider_r2v"),
            _stable_cache_key(ep.get("generation_options")),
        )
        if cache_key in batch_ctx.video_identity_cache:
            cached = batch_ctx.video_identity_cache[cache_key]
            if isinstance(cached, BaseException):
                raise cached
            return cached

    try:
        read = await VideoRuntime(resolver).read_bucket(project, generation_type, payload=execution_payload or {})
    except VideoBucketCapabilityError as exc:
        result = (ProviderModel(exc.provider_id, exc.model_id), generation_type)
        if batch_ctx is not None and cache_key is not None:
            batch_ctx.video_identity_cache[cache_key] = result
        return result
    except Exception as exc:
        if batch_ctx is not None and cache_key is not None:
            batch_ctx.video_identity_cache[cache_key] = exc
        raise
    resolved = ProviderModel(read.snapshot.provider_id, read.snapshot.model_id)
    result = (resolved, generation_type)
    if batch_ctx is not None and cache_key is not None:
        batch_ctx.video_identity_cache[cache_key] = result
    return result


def _request_model_settings(project: dict, resolved: ProviderModel, media_type: str) -> list[str | None]:
    from lib.config.resolver import project_image_quality, project_resolution

    return [
        project_resolution(project, resolved.provider_id, resolved.model_id, media_type),
        project_image_quality(project, resolved.provider_id, resolved.model_id) if media_type == "image" else None,
    ]


# 仅执行器派发期间绑定。预检、估算和取回已提交的结果都不持有认领身份。
candidate_count: ContextVar[int] = ContextVar("candidate_count", default=1)
claimed_media_task: ContextVar[dict[str, Any] | None] = ContextVar("claimed_media_task", default=None)


def _updated_request_payload(
    task_id: str, project: dict, model: ProviderModel, basis: str | None
) -> dict[str, Any] | None:
    """只按本次认领实际冻结的输入和模型更新，直接执行与结果取回不改队列。"""
    task = claimed_media_task.get()
    if not task or task.get("task_id") != task_id or "_request_identity" not in task:
        return None
    settings = _request_model_settings(project, model, task["media_type"])
    identity = [model.provider_id, model.model_id, settings, basis]
    if identity == task["_request_identity"]:
        return None
    payload = {**task["payload"], "_request_identity": identity}
    if "_origin_window_id" in task:
        payload["_origin_window_id"] = task["_origin_window_id"]
    return payload


def load_queued_task_project(
    projects: ProjectManager | None,
    project_name: str,
    *,
    task_type: str,
    script_file: str | None,
    resource_id: str | None,
    payload: dict[str, Any] | None,
    batch_cache: BatchRequestInputCache | None = None,
) -> dict:
    """入队和补算限流槽位共用镜头设置。旧任务缺少镜头定位时沿用项目设置。"""
    from lib.project.project_manager import get_project_manager
    from lib.script.script_editor import resolve_items

    options = (payload or {}).get("generation_options", {})
    if batch_cache is not None:
        project = batch_cache.load_project()
        if resource_id and task_type in ("character", "scene", "product", "prop", "character_derivative"):
            from lib.generation.spec import asset_settings

            return request_settings(asset_settings(project, task_type, resource_id), options)
        if not script_file or not resource_id or task_type not in ("storyboard", "grid", "video", "reference_video"):
            return request_settings(project, options)
        if task_type == "grid":
            ids = (payload or {}).get("scene_ids")
            return request_settings(
                resolve_grid_spec(project, batch_cache.load_script(script_file), ids) if ids else project, options
            )
        by_id, _ = batch_cache.script_items_index(script_file)
        found = by_id.get(resource_id)
        item = found[0] if found is not None else None
        return request_settings(resolve_target_settings(project, item) if item is not None else project, options)

    pm = projects or get_project_manager()
    project = pm.load_project(project_name)
    if resource_id and task_type in ("character", "scene", "product", "prop", "character_derivative"):
        from lib.generation.spec import asset_settings

        return request_settings(asset_settings(project, task_type, resource_id), options)
    if not script_file or not resource_id or task_type not in ("storyboard", "grid", "video", "reference_video"):
        return request_settings(project, options)
    if task_type == "grid":
        ids = (payload or {}).get("scene_ids")
        return request_settings(
            resolve_grid_spec(project, pm.load_script(project_name, script_file), ids) if ids else project, options
        )
    items, key, _ = resolve_items(pm.load_script(project_name, script_file))
    item = next((entry for entry in items if entry.get(key) == resource_id), None)
    return request_settings(resolve_target_settings(project, item) if item is not None else project, options)


async def _derive_execution_model_for_enqueue(
    *,
    project_name: str | None,
    projects: ProjectManager | None,
    has_references: bool,
    script_file: str | None,
    session_factory: Any,
    payload: dict[str, Any] | None,
    task_type: str,
    media_type: str,
    resource_id: str | None,
    batch_ctx: BatchEnqueueContext | None = None,
    preloaded_project: dict | None = None,
    prehydrated: Any = None,
) -> tuple[ProviderModel, list[str | None] | None] | None:
    """入队时按 project + payload 派生任务的 advisory provider 与视频桶。

    ``provider_id`` 落 task 行，worker 认领时按它做池满过滤与槽位归属；两种视频生成模式都只保存
    advisory provider，执行入口按项目现状核对，不一致时改写记录并回队。与 worker ``_extract_provider``
    同套解析逻辑；模型目录错误保留异常里的供应商，其余失败返回 ``None``（不强行回 DEFAULT_PROVIDER）——让任务走 ``provider_id IS NULL``
    兜底分支，由 worker claim 后推算，比硬塞一个可能错误的 provider 安全。
    """
    if media_type == RENDER_MEDIA_TYPE:
        from lib.config.resolver import ProviderModel

        return ProviderModel(RENDER_PROVIDER_ID, ""), None
    is_video = media_type == "video" or task_type in ("video", "reference_video")
    is_audio = media_type == "audio" or task_type == "tts"
    try:
        from lib.config.resolver import ConfigResolver, ProviderModel
        from lib.video_runtime.audio import AudioRuntime
        from lib.video_runtime.image_resolution import ImageRuntime

        project: dict | None = preloaded_project
        if project is None and project_name:
            if batch_ctx is not None and batch_ctx.input_cache.has_cached_script(script_file):
                project = load_queued_task_project(
                    projects,
                    project_name,
                    task_type=task_type,
                    script_file=script_file,
                    resource_id=resource_id,
                    payload=payload,
                    batch_cache=batch_ctx.input_cache,
                )
            else:
                project = await asyncio.to_thread(
                    load_queued_task_project,
                    projects,
                    project_name,
                    task_type=task_type,
                    script_file=script_file,
                    resource_id=resource_id,
                    payload=payload,
                    batch_cache=batch_ctx.input_cache if batch_ctx is not None else None,
                )

        resolver = batch_ctx.resolver if batch_ctx is not None else ConfigResolver(session_factory)
        if is_video:
            resolved, _ = await resolve_video_execution_for_queued_task(
                resolver=resolver,
                project=project,
                project_name=project_name,
                task_type=task_type,
                payload=payload,
                resource_id=resource_id,
                batch_ctx=batch_ctx,
                prehydrated=prehydrated,
            )
        elif is_audio:
            p = payload or {}
            proj = project or {}
            audio_key = (
                proj.get("audio_backend"),
                p.get("audio_provider"),
                p.get("audio_model"),
                p.get("provider"),
                p.get("model"),
                _stable_cache_key(p.get("generation_options")),
            )
            if batch_ctx is not None and audio_key in batch_ctx.audio_identity_cache:
                cached = batch_ctx.audio_identity_cache[audio_key]
                if isinstance(cached, BaseException):
                    raise cached
                resolved = cached
            else:
                try:
                    resolved = await AudioRuntime(resolver).read_identity(project, p)
                except Exception as exc:
                    if batch_ctx is not None:
                        batch_ctx.audio_identity_cache[audio_key] = exc
                    raise
                if batch_ctx is not None:
                    batch_ctx.audio_identity_cache[audio_key] = resolved
        else:
            p = payload or {}
            proj = project or {}
            generation_type: Literal["i2i", "t2i"] = (
                "i2i"
                if has_references
                or p.get("generation_options", {}).get("reference_inputs")
                or task_type in I2I_ONLY_TASK_TYPES
                else "t2i"
            )
            image_key = (
                generation_type,
                proj.get(f"image_provider_{generation_type}"),
                proj.get("default_image_backend"),
                proj.get("image_resolution"),
                proj.get("image_quality"),
                _stable_cache_key(proj.get("image_model_settings")),
                p.get("image_provider"),
                p.get("image_model"),
                p.get("provider"),
                p.get("model"),
                _stable_cache_key(p.get("generation_options")),
            )
            if batch_ctx is not None and image_key in batch_ctx.image_identity_cache:
                cached = batch_ctx.image_identity_cache[image_key]
                if isinstance(cached, BaseException):
                    raise cached
                resolved = cached
            else:
                try:
                    resolved, _ = await ImageRuntime(resolver).read_identity(project, generation_type, payload=p)
                except Exception as exc:
                    if batch_ctx is not None:
                        batch_ctx.image_identity_cache[image_key] = exc
                    raise
                if batch_ctx is not None:
                    batch_ctx.image_identity_cache[image_key] = resolved
        settings = _request_model_settings(project or {}, resolved, media_type)
    except ModelNotInCatalogError as exc:
        from lib.config.resolver import ProviderModel

        return ProviderModel(exc.provider_id, exc.model_id), None
    except Exception:
        logger.debug("入队时派生执行身份失败，留 NULL 由 worker 兜底", exc_info=True)
        return None
    if not resolved.provider_id:
        return None
    return resolved, settings


I2I_ONLY_TASK_TYPES: frozenset[str] = frozenset({"image_edit", DERIVATIVE_TASK_TYPE})

ACTIVE_TASK_STATUSES = ("queued", "running")
TASK_WORKER_LEASE_TTL_SEC = 10.0
TASK_WORKER_HEARTBEAT_SEC = 3.0
TASK_POLL_INTERVAL_SEC = 1.0

_QUEUE_LOCK = threading.Lock()
_QUEUE_INSTANCE: GenerationQueue | None = None


@dataclass(frozen=True, slots=True)
class BatchLifecycleEvent:
    """Post-commit notification that one or more batches may have reached terminal state."""

    kind: Literal["batch_submitted", "tasks_terminal"]
    project_name: str | None = None
    batch_id: str | None = None
    user_id: str | None = None
    task_ids: tuple[str, ...] = ()


type BatchLifecycleListener = Callable[[BatchLifecycleEvent], None]

_GLOBAL_BATCH_LISTENERS: list[BatchLifecycleListener] = []
_GLOBAL_BATCH_LISTENERS_LOCK = threading.Lock()


def add_batch_lifecycle_listener(listener: BatchLifecycleListener) -> Callable[[], None]:
    """Register a process-wide post-commit batch lifecycle listener; returns an unsubscribe callable."""
    with _GLOBAL_BATCH_LISTENERS_LOCK:
        _GLOBAL_BATCH_LISTENERS.append(listener)

    def _remove() -> None:
        with _GLOBAL_BATCH_LISTENERS_LOCK:
            if listener in _GLOBAL_BATCH_LISTENERS:
                _GLOBAL_BATCH_LISTENERS.remove(listener)

    return _remove


def _notify_batch_listeners(
    instance_listeners: Collection[BatchLifecycleListener],
    event: BatchLifecycleEvent,
) -> None:
    with _GLOBAL_BATCH_LISTENERS_LOCK:
        listeners = [*instance_listeners, *_GLOBAL_BATCH_LISTENERS]
    for listener in listeners:
        try:
            listener(event)
        except Exception:
            logger.exception("批次生命周期监听器处理失败 kind=%s batch_id=%s", event.kind, event.batch_id)


class GenerationQueue:
    """Async queue manager wrapping TaskRepository."""

    def __init__(
        self,
        *,
        session_factory=None,
        project_manager: ProjectManager | None = None,
    ):
        self._session_factory = session_factory or safe_session_factory
        self._project_manager = project_manager
        self._batch_listeners: list[BatchLifecycleListener] = []
        self._enqueue_listeners: list[Callable[[], None]] = []
        self._active_submitting_batches: set[str] = set()

    def is_batch_submitting_locally(self, batch_id: str) -> bool:
        """Return True if this process currently has an in-flight batch submission for ``batch_id``."""
        return batch_id in self._active_submitting_batches

    def add_batch_listener(self, listener: BatchLifecycleListener) -> Callable[[], None]:
        """Register a queue-scoped post-commit batch lifecycle listener; returns an unsubscribe callable."""
        self._batch_listeners.append(listener)

        def _remove() -> None:
            if listener in self._batch_listeners:
                self._batch_listeners.remove(listener)

        return _remove

    def add_enqueue_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Register a post-commit listener invoked when new runnable work enters the queue."""
        self._enqueue_listeners.append(listener)

        def _remove() -> None:
            if listener in self._enqueue_listeners:
                self._enqueue_listeners.remove(listener)

        return _remove

    def _notify_enqueued(self) -> None:
        for listener in tuple(self._enqueue_listeners):
            try:
                listener()
            except Exception:
                logger.debug("入队唤醒监听器执行失败", exc_info=True)

    async def candidate_failures(self, project: str, groups: set[str]) -> dict[str, int]:
        async with self._session_factory() as session:
            return await TaskRepository(session).candidate_failures(project, groups)

    @property
    def session_factory(self):
        """本队列落库用的 session factory；与队列协作的记账写入沿用同一处接线。"""
        return self._session_factory

    async def assert_project_migration_ok(self, project_name: str) -> None:
        await asyncio.to_thread(assert_project_migration_ok, project_name, self._project_manager)

    async def render_enqueue_absent(self, task_id: str) -> bool:
        """取得原事务的锁后重新查询，不能沿用先前的空结果。"""
        async with self._task_repo() as repo:
            return await repo.try_lock_render_enqueue(task_id, after_flush=False) and await repo.get(task_id) is None

    def _render_reference(
        self, project_name: str, payload: dict[str, Any], task_id: str, *, action: Literal["pin", "release"]
    ) -> None:
        from lib.edit_timeline.store import EditTimelineStore
        from lib.project.project_manager import get_project_manager

        timeline_id, revision = payload.get("timeline_id"), payload.get("revision")
        if not isinstance(timeline_id, str) or not isinstance(revision, int):
            return
        projects = self._project_manager or get_project_manager()
        store = EditTimelineStore(projects, project_name)
        with store.locked_timeline(timeline_id) as document:
            history = store.revisions(document)
            if action == "release":
                history.release(revision, task_id)
            else:
                store.read_revision(document, revision)
                history.pin(revision, task_id, guarded_enqueue=True)

    @asynccontextmanager
    async def _task_repo(self) -> AsyncGenerator[TaskRepository]:
        """打开一条 TaskRepository 会话，退出时把落地的任务终态发上项目事件总线。

        发布放在会话退出之后而非 repo 内部：repo 内直接发会让前端读到尚未提交的状态。
        body 抛异常时会话不提交、发布也不发生——没有终态落库就没有终态可通告。

        本类所有方法一律经此入口拿 repo，终态事件的发布因而是结构保证而非每处记得挂钩：
        新增写终态的方法自动获得发布，不会漏。
        """
        async with self._session_factory() as session:
            repo = TaskRepository(session)
            yield repo
            if telemetry.enabled and repo.submitted_batch_id:
                await record_batch(session, repo.submitted_batch_id)
        if telemetry.enabled:
            for task in repo.terminal_tasks:
                record_task(task)
        # 所有终态（含取消、级联失败、重启中断）在任务事务提交后才释放引用。
        for project, task_id, payload in repo.finished_renders:
            try:
                await run_noninterruptible_async(
                    asyncio.to_thread(self._render_reference, project, payload, task_id, action="release")
                )
            except Exception:
                logger.exception("无法释放渲染任务引用 task_id=%s", task_id)
        emit_task_terminal_events(repo.terminal_events)
        if repo.terminal_events:
            task_ids = tuple(
                str(ev["task_id"])
                for ev in repo.terminal_events
                if isinstance(ev.get("task_id"), str) and ev["task_id"]
            )
            if task_ids:
                _notify_batch_listeners(
                    self._batch_listeners,
                    BatchLifecycleEvent(kind="tasks_terminal", task_ids=task_ids),
                )

    async def free_receipt(
        self, *, project_name: str | None, user_id: str, client_request_id: str
    ) -> dict[str, Any] | None:
        async with self._task_repo() as repo:
            return await repo.free_receipt(project_name, user_id, client_request_id)

    async def submit_free(
        self,
        spec: GenerationSpec,
        user_id: str,
        client_request_id: str | None = None,
        *,
        source: str = "webui",
        origin_session_id: str | None = None,
        origin_tool_call_id: str | None = None,
        origin_input_command: str | None = None,
    ) -> dict[str, Any]:
        from lib.generation.user_events import emit_user_event

        if spec.project_name:
            await self.assert_project_migration_ok(spec.project_name)
        async with self._task_repo() as repo:
            receipt = await repo.submit_free(
                spec,
                user_id,
                client_request_id,
                source=source,
                origin_session_id=origin_session_id,
                origin_tool_call_id=origin_tool_call_id,
                origin_input_command=origin_input_command,
            )
        if not receipt["deduped"]:
            self._notify_enqueued()
        if spec.scope_kind == "global" and not receipt["deduped"]:
            for task in receipt["tasks"]:
                emit_user_event(user_id, {"entity_type": "task", "action": "task_queued", "entity_id": task["task_id"]})
        return receipt

    async def create_batch_enqueue_context(
        self,
        *,
        project_name: str,
        batch_id: str | None = None,
        user_id: str = DEFAULT_USER_ID,
    ) -> BatchEnqueueContext:
        """Build a batch-scoped cache once per :func:`submit_generation_batch` call."""
        await self.assert_project_migration_ok(project_name)
        bounds: tuple[frozenset[str], frozenset[str]] | None = None
        if batch_id is not None:
            async with self._task_repo() as repo:
                bounds = await repo.get_batch_unit_bounds(
                    project_name=project_name,
                    batch_id=batch_id,
                    user_id=user_id,
                )
        return BatchEnqueueContext(
            project_name=project_name,
            project_manager=self._project_manager,
            session_factory=self.session_factory,
            batch_id=batch_id,
            batch_unit_bounds=bounds,
        )

    async def enqueue_task(
        self,
        *,
        project_name: str,
        task_type: str,
        media_type: str,
        resource_id: str,
        payload: dict[str, Any] | None = None,
        script_file: str | None = None,
        resource_type: str | None = None,
        source: str = "webui",
        dependency_task_id: str | None = None,
        dependency_group: str | None = None,
        dependency_index: int | None = None,
        user_id: str = DEFAULT_USER_ID,
        provider_id: str | None = None,
        batch_id: str | None = None,
        batch_unit_id: str | None = None,
        batch_unit_ids: tuple[str, ...] = (),
        count: int | None = None,
        commit_guard: TaskCommitGuard | None = None,
        _batch_ctx: BatchEnqueueContext | None = None,
        _notify_worker: bool = True,
    ) -> dict[str, Any]:
        if task_type in ("free_image", "free_video"):
            raise ValueError("submit free generation through submit_free")
        if _batch_ctx is None:
            await self.assert_project_migration_ok(project_name)

        if options := generation_options.get():
            payload = {**(payload or {}), "generation_options": options}
        count = (payload or {}).get("count", candidate_count.get()) if count is None else count
        if type(count) is not int or not 1 <= count <= 8:
            raise ValueError("invalid candidate count")
        if count > 1:
            payload = {**(payload or {}), "count": count}
        script_file = _normalized_script_file(script_file)

        if task_type == "reference_video":
            payload = reference_video_enqueue_payload(payload, script_file=script_file)

        skip_batch_validation = False
        if _batch_ctx is not None and batch_id is not None and batch_id == _batch_ctx.batch_id:
            unit_ids = tuple(dict.fromkeys((*(batch_unit_ids or ()), *((batch_unit_id,) if batch_unit_id else ()))))
            if not unit_ids:
                raise ValueError("batch_id and at least one batch unit id must be provided together")
            _batch_ctx.require_batch_units(unit_ids)
            skip_batch_validation = True

        dedupe_extractor = resolve_dedupe_fact_extractor(task_type)
        basis = None
        has_references = False
        settings = None
        if dedupe_extractor is _media_request_facts:
            try:
                basis, has_references = await asyncio.to_thread(
                    request_input,
                    self._project_manager,
                    project_name,
                    task_type,
                    resource_id,
                    script_file,
                    payload or {},
                    batch_cache=_batch_ctx.input_cache if _batch_ctx is not None else None,
                )
            except KeyError, ValueError, FileNotFoundError:
                # 缺少前序产物时仍能排队；执行前按实际输入重新准入。
                basis = None
        # 准入时的供应商只提示调度。入队能解析时，去重用同一次解析的供应商和模型。
        advisory_provider_id = provider_id
        model = None
        if provider_id is None or dedupe_extractor is _media_request_facts:
            derived = await _derive_execution_model_for_enqueue(
                project_name=project_name,
                projects=self._project_manager,
                has_references=has_references,
                script_file=script_file,
                session_factory=self.session_factory,
                payload=payload,
                task_type=task_type,
                media_type=media_type,
                resource_id=resource_id,
                batch_ctx=_batch_ctx,
            )
            if derived is not None:
                execution_model, settings = derived
                provider_id = execution_model.provider_id
                model = execution_model.model_id

        if dedupe_extractor is _media_request_facts:
            identity = [provider_id, model, settings, basis]
            if provider_id and model and settings and media_type in ("image", "video"):
                spec = GenerationSpec(
                    scope_kind="project",
                    project_name=project_name,
                    task_type=task_type,
                    media_type=media_type,
                    model=f"{provider_id}/{model}",
                    resolution=settings[0],
                    quality=settings[1],
                    prompt=str((payload or {}).get("prompt") or ""),
                    count=count,
                )
                identity = spec.request_identity(basis)
            payload = {**(payload or {}), "_request_identity": identity}

        def _request_facts(data: dict[str, Any] | None) -> dict[str, Any]:
            facts = dedupe_extractor(data)
            # 有剧本依据时，执行器从剧本取正文和时长。保留种子、服务档位等实际请求选项。
            if basis is not None:
                if task_type == "video":
                    facts = without_video_execution_identity(facts)
                    facts.pop("duration_seconds", None)
                if task_type in ("video", "storyboard", "tts"):
                    facts.pop("prompt", None)
            return facts

        # 来源只属于最初入队的任务，其他窗口复用时不参与请求比较，也不能改写它。
        if task_type == "grid" and source == "webui":
            origin = current_origin("webui")
            if isinstance(origin, WindowSource) and origin.window_id:
                payload = {**(payload or {}), "_origin_window_id": origin.window_id}

        requested_facts = _request_facts(payload)

        def _guard_deduped(existing_payload: dict[str, Any], existing_task_id: str) -> None:
            if _request_facts(existing_payload) != requested_facts:
                raise ActiveTaskRequestConflict(resource_id=resource_id, existing_task_id=existing_task_id)

        if task_type == "image_edit" and resource_type is None:
            resource_type = (payload or {}).get("resource_type")
        asset = asset_task_target(task_type, resource_type, resource_id)

        async def _guard_asset(session, new_task_id: str) -> None:
            assert asset is not None
            await require_asset_idle(
                session,
                project_name,
                asset,
                new_task_id=new_task_id,
                batch_id=batch_id,
                parent_task_id=dependency_task_id if task_type == DERIVATIVE_TASK_TYPE else None,
            )

        pinned_task: str | None = None

        async def _pin_render(session, new_task_id: str) -> None:
            nonlocal pinned_task
            if not await TaskRepository(session).try_lock_render_enqueue(new_task_id, after_flush=True):
                raise RuntimeError("render enqueue lock unavailable")
            await run_sync_transaction(self._render_reference, project_name, payload or {}, new_task_id, action="pin")
            pinned_task = new_task_id

        guard = _guard_asset if asset is not None else None
        if is_render_task_type(task_type):
            guard = _pin_render

        async def _enqueue() -> dict[str, Any]:
            async with self._task_repo() as repo:
                return await repo.enqueue(
                    project_name=project_name,
                    task_type=task_type,
                    media_type=media_type,
                    resource_id=resource_id,
                    payload=payload,
                    script_file=script_file,
                    resource_type=resource_type,
                    source=source,
                    dependency_task_id=dependency_task_id,
                    dependency_group=dependency_group,
                    dependency_index=dependency_index,
                    user_id=user_id,
                    provider_id=advisory_provider_id or provider_id,
                    batch_id=batch_id,
                    batch_unit_id=batch_unit_id,
                    batch_unit_ids=batch_unit_ids,
                    commit_guard=commit_guard,
                    new_task_guard=guard,
                    dedupe_guard=_guard_deduped,
                    count=count,
                    skip_batch_validation=skip_batch_validation,
                )

        async def _enqueue_render() -> dict[str, Any]:
            # 新任务通过唯一键后、提交前固定修订。复用已有任务不会重复持有引用。
            try:
                return await _enqueue()
            except BaseException:
                if pinned_task is not None:
                    try:
                        if await self.render_enqueue_absent(pinned_task):
                            await run_sync_transaction(
                                self._render_reference, project_name, payload or {}, pinned_task, action="release"
                            )
                    except Exception:
                        logger.warning("未能核对入队失败的渲染引用 task_id=%s", pinned_task, exc_info=True)
                raise

        if is_render_task_type(task_type):
            result = await run_noninterruptible_async(_enqueue_render())
        elif asset is not None:
            async with asset_admission_locks(project_name, asset):
                await asyncio.to_thread(asset.require_host, project_name, self._project_manager)
                result = await _enqueue()
        elif commit_guard is not None and task_type in {"video", "reference_video"} and script_file:
            while True:
                try:
                    async with generation_admission_lock(project_name=project_name, resource_id=resource_id):
                        result = await _enqueue()
                    break
                except portalocker.AlreadyLocked:
                    # 文件写入方也可能需要业务库或镜头锁。退出会话回滚、释放镜头锁后再重试。
                    await asyncio.sleep(0.05)
        elif task_type in {"tts", "video", "reference_video", "storyboard", "image_edit"} and script_file:
            async with generation_admission_lock(
                project_name=project_name,
                resource_id=resource_id,
            ):
                # 重画与指令编辑写入同一分镜图，但数据库的活动键包含任务类型。
                if task_type == "storyboard" or (task_type == "image_edit" and resource_type == "storyboard"):
                    editing = task_type == "image_edit"
                    other = await self.get_active_tasks_for_resources(
                        project_name=project_name,
                        user_id=user_id,
                        script_file=script_file,
                        resource_ids=[resource_id],
                        task_type="storyboard" if editing else "image_edit",
                        resource_type=None if editing else "storyboard",
                    )
                    if other:
                        raise ActiveTaskRequestConflict(resource_id=resource_id, existing_task_id=other[0]["task_id"])
                result = await _enqueue()
        else:
            result = await _enqueue()
        result.pop("_existing_payload", None)
        if not result.get("deduped"):
            if _notify_worker:
                self._notify_enqueued()
            logger.info("任务入队 task_id=%s type=%s", result["task_id"], task_type)
        else:
            logger.debug("任务去重 task_id=%s", result["task_id"])
        return result

    async def enqueue_batch_tasks(
        self,
        *,
        project_name: str,
        items: Sequence[BatchEnqueueItem],
        batch_id: str | None = None,
        user_id: str = DEFAULT_USER_ID,
        batch_ctx: BatchEnqueueContext | None = None,
        chunk_size: int = 50,
    ) -> list[dict[str, Any]] | None:
        """Bulk-enqueue a homogeneous chunk of fresh single-candidate tasks in one transaction.

        Returns the list of enqueue receipts when the entire chunk succeeds atomically,
        or ``None`` when any item hits an existing active task, conflict, invalid batch unit,
        or concurrent ``IntegrityError`` (so the caller falls back to per-item enqueue while
        reusing ``batch_ctx``).
        """
        if not items:
            return []

        ctx = batch_ctx or await self.create_batch_enqueue_context(
            project_name=project_name,
            batch_id=batch_id,
            user_id=user_id,
        )
        first = items[0]
        task_type = first.task_type
        media_type = first.media_type
        script_file = _normalized_script_file(first.script_file)
        resource_type = first.resource_type
        if task_type == "image_edit" and resource_type is None:
            resource_type = (first.payload or {}).get("resource_type")

        dedupe_extractor = resolve_dedupe_fact_extractor(task_type)
        current_gen_options = generation_options.get()
        grid_window_id: str | None = None
        if task_type == "grid":
            origin = current_origin("webui")
            if isinstance(origin, WindowSource) and origin.window_id:
                grid_window_id = origin.window_id

        normalized_payloads: list[dict[str, Any]] = []
        item_unit_ids: list[tuple[str, ...]] = []
        for item in items:
            payload = dict(item.payload or {})
            if current_gen_options:
                payload["generation_options"] = current_gen_options
            if task_type == "reference_video":
                payload = reference_video_enqueue_payload(payload, script_file=script_file)
            unit_ids = tuple(
                dict.fromkeys((*(item.batch_unit_ids or ()), *((item.batch_unit_id,) if item.batch_unit_id else ())))
            )
            if batch_id is not None:
                if not unit_ids:
                    return None
                try:
                    ctx.require_batch_units(unit_ids)
                except ValueError:
                    return None
            normalized_payloads.append(payload)
            item_unit_ids.append(unit_ids)

        def _prepare_inputs_sync() -> tuple[list[tuple[str | None, bool]], list[dict[str, Any] | None], list[Any]]:
            inputs: list[tuple[str | None, bool]] = []
            projects: list[dict[str, Any] | None] = []
            prehydrated_list: list[Any] = []
            ref_expansion = None
            ref_availability = None
            if task_type == "reference_video" and script_file and ctx.input_cache.has_project_json:
                from lib.script.reference_video.request_projection import (
                    hydrate_unit_references,
                    resolve_reference_assets,
                )

                base_project = ctx.input_cache.load_project()
                ref_expansion = ctx.get_ref_expansion_sync(base_project)
                ref_availability = ctx.get_ref_shared_assets_sync(base_project)
                by_id_map, _ = ctx.input_cache.script_items_index(script_file)
            else:
                hydrate_unit_references = None
                resolve_reference_assets = None
                by_id_map = {}

            for item, payload in zip(items, normalized_payloads, strict=True):
                basis: str | None = None
                has_refs = False
                if dedupe_extractor is _media_request_facts:
                    try:
                        basis, has_refs = request_input(
                            self._project_manager,
                            project_name,
                            task_type,
                            item.resource_id,
                            script_file,
                            payload,
                            batch_cache=ctx.input_cache,
                        )
                    except KeyError, ValueError, FileNotFoundError:
                        basis = None
                inputs.append((basis, has_refs))

                proj_loaded: dict[str, Any] | None = None
                try:
                    proj_loaded = load_queued_task_project(
                        self._project_manager,
                        project_name,
                        task_type=task_type,
                        script_file=script_file,
                        resource_id=item.resource_id,
                        payload=payload,
                        batch_cache=ctx.input_cache,
                    )
                except Exception:
                    proj_loaded = None
                projects.append(proj_loaded)

                prehydrated = None
                if (
                    task_type == "reference_video"
                    and proj_loaded is not None
                    and ref_expansion is not None
                    and ref_availability is not None
                    and hydrate_unit_references is not None
                    and resolve_reference_assets is not None
                ):
                    found = by_id_map.get(item.resource_id)
                    if found is not None:
                        unit = found[0]
                        resolved_assets = resolve_reference_assets(
                            proj_loaded, ctx.input_cache.project_path, unit, expansion=ref_expansion
                        )
                        hydration = hydrate_unit_references(
                            proj_loaded,
                            unit,
                            resolved_assets,
                            ref_availability,
                            catalog=ref_expansion.catalog,
                        )
                        prehydrated = (ref_availability, hydration)
                prehydrated_list.append(prehydrated)
            return inputs, projects, prehydrated_list

        prepared_inputs, prepared_projects, prehydrated_items = await asyncio.to_thread(_prepare_inputs_sync)

        repo_items: list[dict[str, Any]] = []
        for item, payload, unit_ids, (basis, has_refs), preloaded_proj, prehydrated in zip(
            items,
            normalized_payloads,
            item_unit_ids,
            prepared_inputs,
            prepared_projects,
            prehydrated_items,
            strict=True,
        ):
            advisory_provider_id = item.provider_id
            provider_id = item.provider_id
            model: str | None = None
            settings: list[str | None] | None = None
            if provider_id is None or dedupe_extractor is _media_request_facts:
                derived = await _derive_execution_model_for_enqueue(
                    project_name=project_name,
                    projects=self._project_manager,
                    has_references=has_refs,
                    script_file=script_file,
                    session_factory=self.session_factory,
                    payload=payload,
                    task_type=task_type,
                    media_type=media_type,
                    resource_id=item.resource_id,
                    batch_ctx=ctx,
                    preloaded_project=preloaded_proj,
                    prehydrated=prehydrated,
                )
                if derived is not None:
                    execution_model, settings = derived
                    provider_id = execution_model.provider_id
                    model = execution_model.model_id

            if dedupe_extractor is _media_request_facts:
                identity: Any = [provider_id, model, settings, basis]
                if provider_id and model and settings and media_type in ("image", "video"):
                    spec = GenerationSpec(
                        scope_kind="project",
                        project_name=project_name,
                        task_type=task_type,
                        media_type=media_type,
                        model=f"{provider_id}/{model}",
                        resolution=settings[0],
                        quality=settings[1],
                        prompt=str(payload.get("prompt") or ""),
                        count=1,
                    )
                    identity = spec.request_identity(basis)
                payload = {**payload, "_request_identity": identity}

            if task_type == "grid" and item.source == "webui" and grid_window_id:
                payload = {**payload, "_origin_window_id": grid_window_id}

            repo_items.append(
                {
                    "resource_id": item.resource_id,
                    "payload": payload,
                    "source": item.source,
                    "dependency_task_id": item.dependency_task_id,
                    "dependency_group": item.dependency_group,
                    "dependency_index": item.dependency_index,
                    "provider_id": advisory_provider_id or provider_id,
                    "unit_ids": unit_ids,
                }
            )

        needs_admission_lock = (
            task_type in {"tts", "video", "reference_video", "storyboard", "image_edit"} and script_file is not None
        )
        check_cross_storyboard = needs_admission_lock and (
            task_type == "storyboard" or (task_type == "image_edit" and resource_type == "storyboard")
        )

        async def _commit_chunk() -> list[dict[str, Any]] | None:
            async with self._task_repo() as repo:
                return await repo.enqueue_batch_fresh(
                    project_name=project_name,
                    user_id=user_id,
                    task_type=task_type,
                    media_type=media_type,
                    script_file=script_file,
                    resource_type=resource_type,
                    batch_id=batch_id,
                    items=repo_items,
                    check_cross_storyboard_conflict=check_cross_storyboard,
                )

        if needs_admission_lock:
            lock_keys = [(project_name, item.resource_id) for item in items]
            async with admission_file_locks(lock_keys):
                receipts = await _commit_chunk()
        else:
            receipts = await _commit_chunk()

        if receipts is None:
            return None

        self._notify_enqueued()
        logger.info("批量任务入队 count=%d type=%s project=%s", len(receipts), task_type, project_name)
        return receipts

    async def formal_request_batch(
        self, project_name: str, user_id: str, client_request_id: str
    ) -> GenerationBatchReadModel | None:
        async with self._task_repo() as repo:
            key = await repo.formal_request_batch(project_name, user_id, client_request_id)
        if key:
            return await self.get_generation_batch(project_name=project_name, user_id=user_id, batch_id=key)
        return None

    async def create_generation_batch(
        self,
        *,
        project_name: str,
        operation: str,
        requested: GenerationBatchRequestSnapshot,
        blocked: list[GenerationBatchBlockedItem],
        source: str,
        user_id: str = DEFAULT_USER_ID,
        submission_state: str = "submitting",
        origin_session_id: str | None = None,
        origin_tool_call_id: str | None = None,
        origin_input_command: str | None = None,
    ) -> str:
        validate_blocked_items(requested, blocked)
        batch_id = uuid.uuid4().hex
        if submission_state == "submitting":
            self._active_submitting_batches.add(batch_id)
        try:
            async with self._task_repo() as repo:
                await repo.create_batch(
                    client_request_id=generation_options.get().get("client_request_id"),
                    batch_id=batch_id,
                    project_name=project_name,
                    operation=operation,
                    requested=requested.model_dump(mode="json", exclude={"enqueue_problems"}),
                    blocked=[item.model_dump(mode="json") for item in blocked],
                    source=source,
                    user_id=user_id,
                    submission_state=submission_state,
                    origin_session_id=origin_session_id,
                    origin_tool_call_id=origin_tool_call_id,
                    origin_input_command=origin_input_command,
                )
        except BaseException as failure:
            self._active_submitting_batches.discard(batch_id)
            await cleanup_fresh_generation_batch(
                self,
                project_name=project_name,
                batch_id=batch_id,
                user_id=user_id,
                failure=failure,
            )
            raise
        return batch_id

    async def mark_generation_batch_submitted(
        self,
        *,
        project_name: str,
        batch_id: str,
        user_id: str = DEFAULT_USER_ID,
    ) -> None:
        """Flip ``submission_state`` to ``submitted`` with bounded retry on transient DB errors."""
        attempts = 3
        updated = False
        try:
            for attempt in range(attempts):
                try:
                    async with self._task_repo() as repo:
                        updated = await repo.mark_batch_submitted(
                            project_name=project_name,
                            batch_id=batch_id,
                            user_id=user_id,
                        )
                    break
                except Exception:
                    if attempt == attempts - 1:
                        raise
                    await asyncio.sleep(0.05 * (attempt + 1))
        finally:
            self._active_submitting_batches.discard(batch_id)
        if not updated:
            raise GenerationBatchNotFound(f"batch '{batch_id}' does not belong to project '{project_name}'")
        _notify_batch_listeners(
            self._batch_listeners,
            BatchLifecycleEvent(
                kind="batch_submitted",
                project_name=project_name,
                batch_id=batch_id,
                user_id=user_id,
            ),
        )

    async def recover_stranded_submitting_batch(
        self,
        *,
        project_name: str,
        batch_id: str,
        user_id: str = DEFAULT_USER_ID,
    ) -> bool:
        """Promote a stranded ``submitting`` batch that already has enqueued tasks to ``submitted``."""
        if batch_id in self._active_submitting_batches:
            return False
        async with self._task_repo() as repo:
            updated = await repo.mark_batch_submitted(
                project_name=project_name,
                batch_id=batch_id,
                user_id=user_id,
            )
        if updated:
            logger.warning("恢复遗留 submitting 批次为 submitted batch_id=%s project=%s", batch_id, project_name)
        return updated

    async def list_batch_ids_for_tasks(self, task_ids: Collection[str]) -> list[str]:
        async with self._task_repo() as repo:
            return await repo.list_batch_ids_for_tasks(task_ids)

    async def save_generation_batch_snapshot(
        self,
        *,
        project_name: str,
        batch_id: str,
        requested: GenerationBatchRequestSnapshot,
        user_id: str,
    ) -> None:
        async with self._task_repo() as repo:
            saved = await repo.save_batch_snapshot(
                project_name=project_name,
                batch_id=batch_id,
                requested=requested.model_dump(mode="json"),
                user_id=user_id,
            )
        if not saved:
            raise GenerationBatchNotFound(f"batch '{batch_id}' does not belong to project '{project_name}'")

    async def get_generation_batch(
        self,
        *,
        project_name: str | None,
        batch_id: str,
        user_id: str = DEFAULT_USER_ID,
        resolver: ArtifactCurrencyResolver | None = None,
    ) -> GenerationBatchReadModel:
        async with self._task_repo() as repo:
            batch = await repo.get_batch(project_name=project_name, batch_id=batch_id, user_id=user_id)
        if batch is None:
            raise GenerationBatchNotFound(f"batch '{batch_id}' does not belong to project '{project_name}'")
        return await asyncio.to_thread(
            build_generation_batch_read_model, batch, batch["memberships"], batch["queue_depth"], resolver
        )

    async def discard_duplicate_batch(self, *, project_name: str, batch_id: str, user_id: str) -> None:
        async with self._task_repo() as repo:
            await repo.discard_duplicate_batch(project_name=project_name, batch_id=batch_id, user_id=user_id)
        self._active_submitting_batches.discard(batch_id)

    async def delete_fresh_generation_batch(
        self,
        *,
        project_name: str,
        batch_id: str,
        user_id: str = DEFAULT_USER_ID,
    ) -> int:
        self._active_submitting_batches.discard(batch_id)
        async with self._task_repo() as repo:
            return await repo.delete_fresh_batch(project_name=project_name, batch_id=batch_id, user_id=user_id)

    async def attach_task_to_generation_batch(
        self,
        *,
        project_name: str,
        batch_id: str,
        task_id: str,
        unit_id: str,
        deduped: bool,
        user_id: str = DEFAULT_USER_ID,
    ) -> None:
        async with self._task_repo() as repo:
            await repo.attach_batch_task(
                project_name=project_name,
                batch_id=batch_id,
                task_id=task_id,
                unit_id=unit_id,
                deduped=deduped,
                user_id=user_id,
            )

    async def cancel_generation_batch(
        self,
        *,
        project_name: str | None,
        batch_id: str,
        user_id: str = DEFAULT_USER_ID,
    ) -> GenerationBatchCancelResult:
        async with self._task_repo() as repo:
            result = await repo.cancel_batch_tasks(
                project_name=project_name,
                batch_id=batch_id,
                user_id=user_id,
            )
        if result is None:
            raise GenerationBatchNotFound(f"batch '{batch_id}' does not belong to project '{project_name}'")
        if result["cancelled"]:
            logger.info("批次取消 batch_id=%s cancelled=%d", batch_id, len(result["cancelled"]))
        return GenerationBatchCancelResult(
            cancelled=result["cancelled"],
            skipped_running=result["skipped_running"],
            skipped_terminal=result["skipped_terminal"],
        )

    async def get_active_tasks_for_resources(
        self,
        *,
        project_name: str,
        task_type: str,
        resource_ids: list[str],
        script_file: str | None = None,
        resource_type: str | None = None,
        user_id: str = DEFAULT_USER_ID,
    ) -> list[dict[str, Any]]:
        script_file = _normalized_script_file(script_file)
        async with self._task_repo() as repo:
            return await repo.get_active_tasks_for_resources(
                project_name=project_name,
                task_type=task_type,
                resource_ids=resource_ids,
                script_file=script_file,
                resource_type=resource_type,
                user_id=user_id,
            )

    async def claim_next_task(
        self,
        media_type: str,
        *,
        pool_full_providers: frozenset[str] | None = None,
        owned_task_ids: frozenset[str] = frozenset(),
    ) -> dict[str, Any] | None:
        async with self._task_repo() as repo:
            task = await repo.claim_next(
                media_type, pool_full_providers=pool_full_providers, owned_task_ids=owned_task_ids
            )
        if task:
            if task.get("scope_kind") == "global":
                from lib.generation.user_events import emit_user_event

                emit_user_event(
                    task["user_id"], {"entity_type": "task", "action": "task_running", "entity_id": task["task_id"]}
                )
            logger.debug("任务被领取 task_id=%s", task["task_id"])
        return task

    async def requeue_running_tasks(self, *, limit: int = 1000) -> int:
        async with self._task_repo() as repo:
            recovered = await repo.requeue_running(limit=limit)
        if recovered > 0:
            logger.warning("回收 %d 个 running 任务", recovered)
        return recovered

    async def retire_queued_text_tasks(self) -> None:
        async with self._task_repo() as repo:
            await repo.retire_queued_text_tasks()

    async def list_orphan_tasks_on_start(self) -> list[dict[str, Any]]:
        async with self._task_repo() as repo:
            return await repo.list_orphan_tasks_on_start()

    async def persist_provider_job_id(
        self,
        task_id: str,
        job_id: str,
        *,
        endpoint: str | None = None,
        base_url: str | None = None,
    ) -> None:
        async with self._task_repo() as repo:
            await repo.persist_provider_job_id(task_id, job_id, endpoint=endpoint, base_url=base_url)

    async def refresh_running_request(
        self, task_id: str | None, project: dict, model: ProviderModel, basis: str | None
    ) -> None:
        if task_id is not None and (payload := _updated_request_payload(task_id, project, model, basis)):
            async with self._task_repo() as repo:
                await repo.update_running_request_identity(task_id, payload)

    async def persist_execution_checkpoint(
        self, checkpoint: VideoSubmissionCheckpoint, *, project: dict | None = None, request_basis: str | None = None
    ) -> None:
        from lib.config.resolver import ProviderModel

        # 只有赢得提交权的检查点才能同时更新在途请求，取回结果时不再投影项目。
        model = ProviderModel(checkpoint.provider_id, checkpoint.provider_model_id)
        payload = (
            _updated_request_payload(checkpoint.task_id, project, model, request_basis) if project is not None else None
        )
        async with self._task_repo() as repo:
            await repo.persist_execution_checkpoint(
                checkpoint.task_id, checkpoint.to_dict(), checkpoint.provider_id, payload=payload
            )

    async def persist_execution_provider_id(self, task_id: str, provider_id: str) -> None:
        async with self._task_repo() as repo:
            await repo.persist_execution_provider_id(task_id, provider_id)

    async def mark_task_succeeded(
        self, task_id: str, result: dict[str, Any] | None, *, expected_project_name: str | None = None
    ) -> int:
        async with self._task_repo() as repo:
            affected = await repo.mark_succeeded(task_id, result, expected_project_name=expected_project_name)
        if affected > 0:
            logger.info("任务成功 task_id=%s", task_id)
        else:
            logger.info("mark_succeeded 0 rows task_id=%s (任务不再符合写回条件)", task_id)
        return affected

    async def mark_task_failed(self, task_id: str, error_message: str) -> int:
        """Returns rows_affected (0 = 任务已不在 running，该写入不生效)."""
        async with self._task_repo() as repo:
            affected = await repo.mark_failed(task_id, error_message)
        if affected > 0:
            logger.warning("任务失败 task_id=%s", task_id)
        else:
            logger.info("mark_failed 0 rows task_id=%s (任务已不在 running)", task_id)
        return affected

    async def bulk_mark_tasks_failed(self, failures: Sequence[tuple[str, str]]) -> int:
        """Bulk-fail running tasks in one transaction with a single cascade pass and event batch."""
        if not failures:
            return 0
        async with self._task_repo() as repo:
            affected = await repo.bulk_mark_failed(failures)
        if affected > 0:
            logger.warning("批量标记任务失败 count=%d", affected)
        return affected

    async def mark_task_interrupted(self, task_id: str) -> int:
        """进程级打断的兜底：把被打断的任务落 cancelled 并级联排队中的下游，返回受影响行数。"""
        async with self._task_repo() as repo:
            return await repo.finalize_interrupted(task_id)

    async def cancel_task(self, task_id: str) -> dict[str, Any]:
        """取消排队中的任务及其排队中下游；执行中的任务抛 ``TaskNotCancellableError``。"""
        async with self._task_repo() as repo:
            result = await repo.cancel_task(task_id)
        if result["cancelled"]:
            logger.info("任务取消 task_id=%s cancelled=%d", task_id, len(result["cancelled"]))
        return result

    async def get_cancel_preview(self, task_id: str) -> dict[str, Any]:
        async with self._task_repo() as repo:
            return await repo.get_cancel_preview(task_id)

    async def cancel_all_queued(self, project_name: str) -> dict[str, Any]:
        """取消项目里排队中的生成任务。本地渲染任务不在用量面板列出，也不随批量取消。"""
        async with self._task_repo() as repo:
            result = await repo.cancel_all_queued(project_name, exclude_media_types=(RENDER_MEDIA_TYPE,))
        if result["cancelled_count"] > 0:
            logger.info("批量取消 project=%s 共取消 %d 个", project_name, result["cancelled_count"])
        return result

    async def get_cancel_all_preview(self, project_name: str) -> int:
        async with self._task_repo() as repo:
            return await repo.get_cancel_all_preview(project_name, exclude_media_types=(RENDER_MEDIA_TYPE,))

    async def get_task(self, task_id: str) -> dict[str, Any] | None:

        async with self._task_repo() as repo:
            return await repo.get(task_id)

    async def retry_artifact_download(self, task_id: str) -> dict[str, Any]:
        async with self._task_repo() as repo:
            task = await repo.retry_artifact_download(task_id)
        self._notify_enqueued()
        return task

    async def get_active_snapshot(
        self, *, project_name: str | None = None, user_id: str | None = None
    ) -> tuple[list[dict[str, Any]], bool]:
        async with self._task_repo() as repo:
            return await repo.get_active_snapshot(project_name=project_name, user_id=user_id)

    async def get_tasks_by_id(
        self, task_ids: list[str], *, project_name: str | None = None
    ) -> dict[str, dict[str, Any]]:
        async with self._task_repo() as repo:
            return await repo.get_many(task_ids, project_name=project_name)

    async def list_tasks(
        self,
        *,
        project_name: str | None = None,
        scope_kind: str | None = None,
        user_id: str | None = None,
        status: str | None = None,
        task_type: str | None = None,
        resource_id: str | None = None,
        source: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:

        async with self._task_repo() as repo:
            return await repo.list_tasks(
                project_name=project_name,
                scope_kind=scope_kind,
                user_id=user_id,
                status=status,
                task_type=task_type,
                resource_id=resource_id,
                source=source,
                page=page,
                page_size=page_size,
            )

    async def get_task_stats(
        self, project_name: str | None = None, *, user_id: str | None = None, scope_kind: str | None = None
    ) -> dict[str, int]:

        async with self._task_repo() as repo:
            return await repo.get_stats(project_name=project_name, user_id=user_id, scope_kind=scope_kind)

    async def acquire_or_renew_worker_lease(
        self,
        *,
        name: str,
        owner_id: str,
        ttl_seconds: float,
    ) -> bool:

        async with self._task_repo() as repo:
            return await repo.acquire_or_renew_lease(
                name=name,
                owner_id=owner_id,
                ttl=ttl_seconds,
            )

    async def release_worker_lease(self, *, name: str, owner_id: str) -> None:

        async with self._task_repo() as repo:
            await repo.release_lease(name=name, owner_id=owner_id)

    async def is_worker_online(self, *, name: str = "default") -> bool:

        async with self._task_repo() as repo:
            return await repo.is_worker_online(name=name)


def get_generation_queue() -> GenerationQueue:
    global _QUEUE_INSTANCE
    if _QUEUE_INSTANCE is not None:
        return _QUEUE_INSTANCE

    with _QUEUE_LOCK:
        if _QUEUE_INSTANCE is None:
            _QUEUE_INSTANCE = GenerationQueue()
        return _QUEUE_INSTANCE


def read_queue_poll_interval() -> float:
    return max(0.1, float(TASK_POLL_INTERVAL_SEC))


install_provider_job_id_store(lambda: get_generation_queue())
