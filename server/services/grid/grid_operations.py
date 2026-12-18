"""Host-neutral tools for grid storyboards: submit composites, then split them on consent.

``generate_grid`` only produces grid composites. Results are addressed by **scene**
ID even though several scenes share one grid: the caller requests scenes, and one
grid's enqueue, task or reuse outcome is projected onto every scene it reports.
A succeeded scene points at its grid composite, not at a storyboard image — the
storyboards are written by ``split_grids``, which the agent calls only after the
user reviewed the composite and agreed to split it.
"""

import asyncio
import copy
import functools
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    active_artifact_currency_resolver,
    resolve_artifact_episode,
)
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from lib.config.resolver import ConfigResolver
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import BatchTaskResult, TaskSpec
from lib.generation.generation_result import (
    GenerationAction,
    GenerationCandidate,
    GenerationProblem,
    GenerationProblemCode,
    GenerationResultBuilder,
    GenerationSelectionMode,
    GenerationTargetState,
    GenerationTaskState,
    GenerationWarning,
    ProviderCheckpoint,
    enqueue_problem,
    generation_warnings_from_result,
    normalize_requested_ids,
    observe_artifact_status,
    problem_from_task_failure,
    provider_checkpoint_from_task,
)
from lib.i18n import DEFAULT_LOCALE
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_noninterruptible_async, run_sync_transaction
from lib.project.project_change_hints import project_change_source
from lib.script.grid.grid_access import ensure_grid_writable
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.grid_resolution import resolve_image_resolution
from lib.script.grid.layout import GridLayout, large_grid_allowed
from lib.script.grid.models import GridGeneration
from server.services.grid.grid_error import present_grid_for_agent, sanitize_grid_error_message
from server.services.grid.grid_split import GridImageNotReadyError, apply_grid_split
from server.services.grid.grid_submission import (
    GRID_IN_FLIGHT_STATUSES,
    GridChunkAction,
    GridChunkPlan,
    GridSubmissionPlan,
    commit_grid_submission,
    ensure_grid_submittable,
    grid_artifact_key,
    grid_artifact_path,
    grid_is_in_flight,
    grid_submission_section,
    plan_grid_submission,
    queue_active_grid_tasks,
)
from server.services.media.batch_submission import (
    GenerationToolValue,
    generation_batch_submission_outcome,
    generation_is_error,
    generation_result_outcome,
    generation_structured,
    generation_summary,
    submit_media_generation,
)
from server.services.runtime import (
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    RequestedIds,
    ScriptFilename,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_error,
    tool_problem,
)

logger = logging.getLogger(__name__)

_OPERATION = "generate_grid"
_SPLIT_OPERATION = "split_grids"

_SPLIT_CONSENT_HINT = "请用户在宫格面板审阅联合图；用户明确同意切分后，再以这些 grid_id 调用 split_grids 切分落格"


def _gate_problem(exc: ApiError) -> ToolOutcome[Any]:
    """宫格闸门的领域异常按默认语言转述给 Agent，问题码沿用异常的 i18n key。"""
    return tool_problem(translate(exc.key, DEFAULT_LOCALE, **exc.params), code=exc.key)


def _scene_artifact_key(episode: int, scene_id: str) -> ArtifactKey:
    return ArtifactKey.episode_storyboard(episode, scene_id)


def _fail_scenes(
    builder: GenerationResultBuilder,
    scene_ids: Iterable[str],
    *,
    problem: GenerationProblem,
    episode: int,
    resolver: ArtifactCurrencyResolver,
    task_id: str | None = None,
    task_state: GenerationTaskState = GenerationTaskState.FAILED,
    provider_checkpoint: ProviderCheckpoint | None = None,
    artifact_paths: Mapping[str, str] | None = None,
    warnings: Sequence[GenerationWarning] = (),
) -> None:
    """一张宫格的失败落到它报告的每个分镜：调用方点的是分镜，不是宫格。

    ``artifact_paths`` 是剧本里已登记的旧分镜图路径。失败不动旧产物，但报告要带上它的
    路径与状态，否则下游分不清「替换失败、旧图还在」和「原本就没有可复用产物」。
    """

    for scene_id in scene_ids:
        artifact_path = (artifact_paths or {}).get(scene_id)
        artifact_key = _scene_artifact_key(episode, scene_id)
        artifact_status, _blocker = observe_artifact_status(
            resolver=resolver, key=artifact_key, artifact_path=artifact_path
        )
        builder.fail(
            scene_id,
            problem=problem,
            artifact_key=artifact_key,
            artifact_path=artifact_path,
            artifact_status=artifact_status,
            task_id=task_id,
            task_state=task_state,
            provider_checkpoint=provider_checkpoint,
            warnings=warnings,
        )


def _describe_layouts(layouts: Sequence[GridLayout]) -> str:
    """把一组的宫格规划渲染为预览文案；单张沿用原格式，多张标注张数。"""
    parts = [f"{layout.grid_size} ({layout.rows}×{layout.cols})" for layout in layouts]
    if len(parts) == 1:
        return parts[0]
    return f"{len(parts)} 张宫格: " + " + ".join(parts)


def _record_label(grid: GridGeneration) -> str:
    if grid.status in GRID_IN_FLIGHT_STATUSES:
        return f"{grid.id} 生成中"
    if grid.status == "failed":
        return f"{grid.id} 生成失败"
    return f"{grid.id} {'已切分' if grid.split_at else '联合图已就绪、未切分'}"


_ACTION_LABELS = {
    GridChunkAction.GENERATE: "本次将生成",
    GridChunkAction.IN_FLIGHT: "正在生成，本次沿用、不重复提交",
    GridChunkAction.UNSPLIT: "等待切分落格，本次不重生成",
    GridChunkAction.SKIPPED: "本次无需生成",
    GridChunkAction.BLOCKED: "受阻",
}


def _chunk_line(chunk: GridChunkPlan) -> str:
    record = f"；记录 {_record_label(chunk.grid)}" if chunk.grid is not None else ""
    if chunk.reference_count is not None:
        record += f"；参考图 {chunk.reference_count} 张"
        if chunk.max_reference_images is not None:
            record += f"（上限 {chunk.max_reference_images}）"
    ids = chunk.scene_ids
    return f"    · {chunk.layout.grid_size} {ids[0]}..{ids[-1]}：{_ACTION_LABELS[chunk.action]}{record}"


def _render_plan(plan: GridSubmissionPlan) -> str:
    """``list_only`` 预览：渲染的就是提交会执行的那份规划。"""
    by_group: dict[int, list[GridChunkPlan]] = {}
    for chunk in plan.chunks:
        by_group.setdefault(chunk.group_index, []).append(chunk)
    lines = [f"共 {len(by_group)} 个分组："]
    for position, chunks in enumerate(by_group.values(), start=1):
        ids = [scene_id for chunk in chunks for scene_id in chunk.scene_ids]
        layouts = [chunk.layout for chunk in chunks]
        lines.append(f"  组 {position}: {ids[0]}..{ids[-1]} ({len(ids)} 分镜) → {_describe_layouts(layouts)}")
        lines.extend(_chunk_line(chunk) for chunk in chunks)
    if plan.refused:
        lines.append("按当前状态提交会整批受阻、不建任何任务：")
    if plan.blocked:
        lines.extend(f"  - {b.scene_id}：{b.problem.code} {b.problem.detail}" for b in plan.blocked)
    if plan.unsplit:
        lines.append(_SPLIT_CONSENT_HINT + "：" + "、".join(c.grid.id for c in plan.unsplit if c.grid is not None))
    return "\n".join(lines)


class GenerateGridRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    script: ScriptFilename = Field(description="剧本纯文件名（不含目录），如 episode_1.json")
    scene_ids: RequestedIds | SkipJsonSchema[None] = Field(
        default=None,
        description="只为选中的镜头生成联合图；省略则只为仍缺分镜图的分组出图",
    )
    list_only: bool = Field(
        default=False,
        description=(
            "true 时只预览规划（各张宫格的档位、现有记录 grid_id 与状态、本次动作），不入队、不产生费用；"
            "预览立即返回，没有批次可轮询"
        ),
    )


@dataclass(frozen=True, slots=True)
class GridPlanPreview:
    """``list_only`` 的规划预览：与提交会执行的规划同源，但不是生成结果。"""

    plan: str


type GridToolValue = GenerationToolValue | GridPlanPreview


def grid_structured(value: GridToolValue) -> dict[str, Any]:
    """预览放在工具名下；其余与生成类工具同形。"""
    if isinstance(value, GridPlanPreview):
        return {_OPERATION: value.plan}
    return generation_structured(value)


def grid_summary(value: GridToolValue) -> str | None:
    return None if isinstance(value, GridPlanPreview) else generation_summary(value)


def grid_is_error(value: GridToolValue) -> bool:
    return False if isinstance(value, GridPlanPreview) else generation_is_error(value)


async def _large_grid_allowed(capabilities: ConfigResolver, project: dict[str, Any]) -> bool:
    """宫格档位门控：按会话能力解析器取项目 T2I 槽的图像分辨率档，与路由、费用估算同一份解析。"""
    return large_grid_allowed(await resolve_image_resolution(capabilities, project))


async def generate_grid(
    request: ToolRequest[GenerateGridRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GridToolValue]:
    try:
        script_filename = request.value.script
        scene_ids = normalize_requested_ids(request.value.scene_ids, field="scene_ids")
        project_name = scope.project_name

        def load_inputs() -> tuple[dict[str, Any], dict[str, Any]]:
            return (
                services.projects.load_project(project_name),
                services.projects.load_script(project_name, script_filename),
            )

        project, script = await run_sync_transaction(load_inputs)
        try:
            ensure_grid_submittable(project, script)
        except ApiError as exc:
            return _gate_problem(exc)
        episode = resolve_artifact_episode(
            project=project,
            script=script,
            script_filename=script_filename,
        )
        async with grid_submission_section(project_name) as section:
            plan = await plan_grid_submission(
                project=project,
                project_path=await asyncio.to_thread(services.projects.get_project_path, project_name),
                script=script,
                script_file=script_filename,
                episode=episode,
                scene_ids=scene_ids,
                section=section,
                active_grid_tasks=queue_active_grid_tasks(
                    services.queue,
                    project_name=project_name,
                    script_file=script_filename,
                    user_id=caller.user_id,
                ),
                large_grid_gate=functools.partial(_large_grid_allowed, services.capabilities),
            )
            if request.value.list_only:
                return ToolOutcome(value=GridPlanPreview(_render_plan(plan)))
            return await submit_grid_plan(plan, scope, caller, services)
    except Exception as exc:
        return tool_error(_OPERATION, exc)


@dataclass(slots=True)
class _CommittedSubmission:
    """宫格记录已落地、待入队的一批提交。"""

    project_path: Path
    builder: GenerationResultBuilder
    log: list[str]
    unsplit_ids: list[str]
    specs: list[TaskSpec]
    states: dict[str, GenerationTargetState]
    report_ids_by_grid: dict[str, tuple[str, ...]]
    grid_id_by_result: dict[str, str]
    reused_grid_ids: set[str]


def _commit_submission(
    plan: GridSubmissionPlan, project_name: str, services: Services, caller_source: str
) -> _CommittedSubmission | ToolOutcome[GenerationToolValue]:
    """同步部分：观测产物时效、整批受阻时直接给结论，否则落地宫格记录并备好入队任务。

    读项目目录、哈希、写宫格记录都是同步文件读写，整体在工作线程里跑。
    """

    episode = plan.episode
    project_path = services.projects.get_project_path(project_name)
    resolver = active_artifact_currency_resolver(project_path, plan.project)
    builder = GenerationResultBuilder(_OPERATION, plan.selection)
    log: list[str] = []
    for state in plan.skipped:
        builder.skip(state)
    unsplit_ids: list[str] = []
    for chunk in plan.unsplit:
        grid = chunk.grid
        if grid is None:
            continue
        unsplit_ids.append(grid.id)
        key = grid_artifact_key(episode, grid.id)
        path = grid_artifact_path(grid.id)
        status, _blocker = observe_artifact_status(resolver=resolver, key=key, artifact_path=path)
        for scene_id in chunk.report_ids:
            builder.skip_unit(scene_id, artifact_key=key, artifact_path=path, artifact_status=status)
        log.append(f"宫格 {grid.id}（{'、'.join(chunk.report_ids)}）联合图已就绪、未切分，本次不重生成")

    for blocked in (*plan.blocked, *plan.withheld):
        builder.block(
            blocked.scene_id,
            problem=blocked.problem,
            artifact_key=blocked.artifact_key,
            artifact_path=blocked.artifact_path,
            artifact_status=blocked.artifact_status,
        )
    if plan.refused:
        for chunk in plan.chunks:
            if chunk.action is not GridChunkAction.IN_FLIGHT or chunk.grid is None:
                continue
            _report_in_flight_in_refused_batch(builder, chunk.grid, chunk.report_ids, episode, resolver)
            log.append(f"宫格 {chunk.grid.id}（{'、'.join(chunk.report_ids)}）已在生成中，不受本次受阻影响")
        log.append("本次请求整批受阻，未创建任何宫格任务；修复全部缺口后重试即可一次性提交。")
        if unsplit_ids:
            log.append(_SPLIT_CONSENT_HINT + "：" + "、".join(unsplit_ids))
        return generation_result_outcome(builder.build(), log, grid_ids_awaiting_split=unsplit_ids)

    submissions = commit_grid_submission(plan, project_path)
    specs: list[TaskSpec] = []
    states: dict[str, GenerationTargetState] = {}
    report_ids_by_grid: dict[str, tuple[str, ...]] = {}
    grid_id_by_result: dict[str, str] = {}
    reused_grid_ids = {submission.grid.id for submission in submissions if submission.reused}
    for submission in submissions:
        grid_id = submission.grid.id
        report_ids = submission.report_ids
        for scene_id in report_ids:
            prior_artifact_key = _scene_artifact_key(episode, scene_id)
            prior_artifact_path = plan.storyboard_paths.get(scene_id)
            prior_artifact_status, _blocker = observe_artifact_status(
                resolver=resolver,
                key=prior_artifact_key,
                artifact_path=prior_artifact_path,
            )
            states[scene_id] = GenerationTargetState(
                candidate=GenerationCandidate(
                    unit_id=scene_id,
                    artifact_key=grid_artifact_key(episode, grid_id),
                    artifact_path=grid_artifact_path(grid_id),
                ),
                prior_artifact_key=prior_artifact_key,
                prior_artifact_path=prior_artifact_path,
                prior_artifact_status=prior_artifact_status,
            )
        report_ids_by_grid[grid_id] = report_ids
        grid_id_by_result[grid_id] = grid_id
        grid_id_by_result[report_ids[0]] = grid_id
        specs.append(
            TaskSpec(
                task_type="grid",
                media_type="image",
                resource_id=grid_id,
                payload=submission.payload,
                script_file=plan.script_file,
                source=caller_source,
                unit_id=report_ids[0],
                batch_unit_ids=report_ids,
            )
        )

    return _CommittedSubmission(
        project_path=project_path,
        builder=builder,
        log=log,
        unsplit_ids=unsplit_ids,
        specs=specs,
        states=states,
        report_ids_by_grid=report_ids_by_grid,
        grid_id_by_result=grid_id_by_result,
        reused_grid_ids=reused_grid_ids,
    )


def _collect_results(
    plan: GridSubmissionPlan,
    committed: _CommittedSubmission,
    successes: Sequence[BatchTaskResult],
    failures: Sequence[BatchTaskResult],
    batch_id: str,
) -> ToolOutcome[GenerationToolValue]:
    """同步部分：按出图后的宫格记录重新判定产物时效，汇总逐分镜结果。"""

    episode = plan.episode
    builder = committed.builder
    log = committed.log
    unsplit_ids = committed.unsplit_ids
    report_ids_by_grid = committed.report_ids_by_grid
    grid_id_by_result = committed.grid_id_by_result
    reused_grid_ids = committed.reused_grid_ids
    resolver = active_artifact_currency_resolver(committed.project_path, plan.project)
    ready: list[str] = []
    for result in [*successes, *failures]:
        grid_id = grid_id_by_result[result.resource_id]
        report_ids = report_ids_by_grid[grid_id]
        grid_warnings = generation_warnings_from_result(result.result)
        if result.status != "succeeded":
            _fail_scenes(
                builder,
                report_ids,
                problem=result.enqueue_problem
                or problem_from_task_failure(
                    sanitize_grid_error_message(result.error),
                    cancelled=result.status == "cancelled",
                    interrupted=result.status == "interrupted",
                ),
                episode=episode,
                resolver=resolver,
                task_id=result.task_id or None,
                task_state=(
                    GenerationTaskState.INTERRUPTED
                    if result.status == "interrupted"
                    else GenerationTaskState.CANCELLED
                    if result.status == "cancelled"
                    else GenerationTaskState.FAILED
                ),
                artifact_paths=plan.storyboard_paths,
                warnings=grid_warnings,
            )
            continue
        key = grid_artifact_key(episode, grid_id)
        path = grid_artifact_path(grid_id)
        status, _blocker = observe_artifact_status(resolver=resolver, key=key, artifact_path=path)
        for scene_id in report_ids:
            builder.succeed(
                scene_id,
                artifact_key=key,
                artifact_path=path,
                task_id=result.task_id,
                artifact_status=status,
                provider_checkpoint=provider_checkpoint_from_task(result.task or {}),
                warnings=grid_warnings,
            )
        ready.append(grid_id)
        reused_note = "沿用已在生成中的任务（未重复提交），" if grid_id in reused_grid_ids else ""
        log.append(f"宫格 {grid_id}（{'、'.join(report_ids)}）{reused_note}联合图已就绪、未切分")
    awaiting_split = [*ready, *unsplit_ids]
    if awaiting_split:
        log.append(_SPLIT_CONSENT_HINT + "：" + "、".join(awaiting_split))
    return generation_result_outcome(
        builder.build(),
        log,
        batch_id=batch_id,
        grid_ids_awaiting_split=awaiting_split,
    )


async def submit_grid_plan(
    plan: GridSubmissionPlan,
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GenerationToolValue]:
    committed = await run_sync_transaction(_commit_submission, plan, scope.project_name, services, caller.source)
    if isinstance(committed, ToolOutcome):
        return committed

    submitted = await submit_media_generation(
        scope=scope,
        caller=caller.waiting_with(on_enqueued=plan.section.end),
        services=services,
        operation=_OPERATION,
        preflight=committed.builder.build(),
        pending_ids=[scene_id for ids in committed.report_ids_by_grid.values() for scene_id in ids],
        specs=committed.specs,
        states=committed.states,
    )
    if submitted.successes is None or submitted.failures is None:
        return generation_batch_submission_outcome(submitted.batch)
    return await asyncio.to_thread(
        _collect_results, plan, committed, submitted.successes, submitted.failures, submitted.batch.batch_id
    )


def _report_in_flight_in_refused_batch(
    builder: GenerationResultBuilder,
    grid: GridGeneration,
    report_ids: Sequence[str],
    episode: int,
    resolver: ArtifactCurrencyResolver,
) -> None:
    """整批受阻时，已在生成中的宫格照常跑完：逐分镜给「等在途任务」的结论，不让它们从结果里消失。"""

    key = grid_artifact_key(episode, grid.id)
    path = grid_artifact_path(grid.id)
    status, _blocker = observe_artifact_status(resolver=resolver, key=key, artifact_path=path)
    problem = GenerationProblem(
        code=GenerationProblemCode.ACTIVE_TASK_CONFLICT,
        detail=f"宫格 {grid.id} 已在生成中，本次整批受阻未提交它，它照常跑完；完成后请用户审阅联合图",
        action=GenerationAction.WAIT_FOR_TASK,
        params={"grid_ids": [grid.id]},
    )
    for scene_id in report_ids:
        builder.block(scene_id, problem=problem, artifact_key=key, artifact_path=path, artifact_status=status)


class SplitGridsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grid_ids: RequestedIds = Field(description="要切分落格的宫格 ID（如 grid_a1b2c3d4e5f6）")


async def split_grids(
    request: ToolRequest[SplitGridsRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    try:
        grid_ids = normalize_requested_ids(request.value.grid_ids, field="grid_ids") or []
        project = await asyncio.to_thread(services.projects.load_project, scope.project_name)
        try:
            ensure_grid_writable(project)
        except ApiError as exc:
            return _gate_problem(exc)

        def open_grids() -> GridManager:
            return GridManager(services.projects.get_project_path(scope.project_name))

        gm = await asyncio.to_thread(open_grids)
        results = [
            await _split_one(
                scope.project_name,
                gm,
                grid_id,
                queue=services.queue,
                user_id=_caller.user_id,
            )
            for grid_id in grid_ids
        ]
        lines = [
            f"- {r['grid_id']}：已切分落格 {len(r['updated_scene_ids'])} 格"
            + (f"，剧本中已不存在而跳过 {'、'.join(r['missing_scene_ids'])}" if r["missing_scene_ids"] else "")
            if r["status"] == "split"
            else f"- {r['grid_id']}：未切分（{r['detail']}）"
            for r in results
        ]
        if all(r["status"] != "split" for r in results):
            return tool_problem("\n".join(["没有宫格被切分落格：", *lines]), params={"results": results})
        return ToolOutcome(value={"results": results, "summary": "\n".join(lines)})
    except Exception as exc:
        return tool_error(_SPLIT_OPERATION, exc)


async def _split_one(
    project_name: str,
    gm: GridManager,
    grid_id: str,
    *,
    queue: GenerationQueue,
    user_id: str,
) -> dict[str, Any]:
    async with grid_submission_section(project_name):
        try:
            grid = await asyncio.to_thread(gm.get, grid_id)
        except Exception as exc:
            if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
                grid = None
            else:
                logger.exception("宫格记录读取失败: grid_id=%s", grid_id)
                return {"grid_id": grid_id, "status": "failed", "detail": "宫格记录无法读取，分镜图未改动"}
        if grid is None:
            return {"grid_id": grid_id, "status": "not_found", "detail": "宫格不存在"}
        if await grid_is_in_flight(grid, queue=queue, project_name=project_name, user_id=user_id):
            return {
                "grid_id": grid_id,
                "status": "in_progress",
                "detail": "联合图仍在生成，等它完成并经用户审阅后再切分",
            }
        try:
            with project_change_source("worker"):
                split = await apply_grid_split(project_name, grid)
        except GridImageNotReadyError:
            return {"grid_id": grid_id, "status": "not_ready", "detail": "尚无可用的联合图，先生成或在面板上传"}
        except Exception:
            logger.exception("宫格切分落格失败: grid_id=%s", grid_id)
            return {
                "grid_id": grid_id,
                "status": "failed",
                "detail": "切分落格失败，分镜图未改动；可在宫格面板重试切分",
            }
    return {
        "grid_id": grid_id,
        "status": "split",
        "updated_scene_ids": split.updated_scene_ids,
        "missing_scene_ids": split.missing_scene_ids,
    }


class ListGridsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description="可选：只返回指定集 ID 的宫格记录",
    )
    script: ScriptFilename | SkipJsonSchema[None] = Field(
        default=None,
        description="可选：只返回指定剧本文件名（如 episode_1.json）的宫格记录",
    )
    grid_id: str | SkipJsonSchema[None] = Field(
        default=None,
        min_length=1,
        description="可选：按单个宫格 ID 查询明细；不存在时返回 grid_not_found",
    )


class ListGridsResult(BaseModel):
    grids: list[dict[str, Any]]
    total: int


async def list_grids(
    request: ToolRequest[ListGridsRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ListGridsResult]:
    """列出项目下宫格联合图明细（支持按 episode / script / grid_id 筛选）。"""
    value = request.value
    try:
        project_path = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
        if value.grid_id is not None:

            def _get_one() -> GridGeneration | None:
                try:
                    return GridManager(project_path).get(value.grid_id or "")
                except ValueError:
                    return None

            grid = await asyncio.to_thread(_get_one)
            if grid is None:
                return tool_problem(
                    translate("grid_not_found", DEFAULT_LOCALE, grid_id=value.grid_id),
                    code="grid_not_found",
                    params={"grid_id": value.grid_id},
                )
            records = [grid]
        else:
            records = await asyncio.to_thread(lambda: GridManager(project_path).list_all())

        target_script = value.script.removeprefix("scripts/") if value.script is not None else None
        grids: list[dict[str, Any]] = []
        for rec in records:
            if value.episode is not None and rec.episode != value.episode:
                continue
            if target_script is not None and rec.script_file.removeprefix("scripts/") != target_script:
                continue
            grids.append(present_grid_for_agent(rec))
        return ToolOutcome(value=ListGridsResult(grids=grids, total=len(grids)))
    except FileNotFoundError as exc:
        return tool_problem(f"项目未找到: {exc}", code="project_not_found")
    except Exception as exc:
        return tool_error("list_grids", exc)


def list_grids_summary(result: ListGridsResult) -> str:
    if not result.grids:
        return "当前筛选范围内没有宫格联合图记录。"
    return f"共 {result.total} 条宫格联合图记录。"


class RegenerateGridRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grid_id: str = Field(min_length=1, description="要重绘的宫格联合图 ID（取自 list_grids 或 generate_grid）")


_REGENERATE_OPERATION = "regenerate_grid"


def _observe_grid_artifact_status(
    project_path: Path,
    project: dict[str, Any],
    key: ArtifactKey,
    path: str,
) -> ArtifactStatus | None:
    resolver = active_artifact_currency_resolver(project_path, project)
    status, _ = observe_artifact_status(resolver=resolver, key=key, artifact_path=path)
    return status


def _collect_regenerate_result(
    *,
    project_path: Path,
    project: dict[str, Any],
    grid: GridGeneration,
    key: ArtifactKey,
    path: str,
    successes: Sequence[BatchTaskResult],
    failures: Sequence[BatchTaskResult],
    batch_id: str,
) -> ToolOutcome[GenerationToolValue]:
    builder = GenerationResultBuilder(
        operation=_REGENERATE_OPERATION,
        selection=GenerationSelectionMode.EXPLICIT,
    )
    resolver = active_artifact_currency_resolver(project_path, project)
    log: list[str] = []
    awaiting_split: list[str] = []
    if failures:
        failure = failures[0]
        status, _ = observe_artifact_status(resolver=resolver, key=key, artifact_path=path)
        if not failure.task_id:
            task_state = GenerationTaskState.NOT_QUEUED
            problem = failure.enqueue_problem or enqueue_problem(failure.error, interrupted=failure.enqueue_interrupted)
        else:
            if failure.status == "interrupted":
                task_state = GenerationTaskState.INTERRUPTED
            elif failure.status == "cancelled":
                task_state = GenerationTaskState.CANCELLED
            else:
                task_state = GenerationTaskState.FAILED
            problem = problem_from_task_failure(
                sanitize_grid_error_message(failure.error),
                cancelled=failure.status == "cancelled",
                interrupted=failure.status == "interrupted",
            )
        checkpoint = provider_checkpoint_from_task(failure.task or {})
        for scene_id in grid.scene_ids:
            builder.fail(
                scene_id,
                problem=problem,
                task_id=failure.task_id or None,
                task_state=task_state,
                artifact_key=key,
                artifact_path=path,
                artifact_status=status,
                provider_checkpoint=checkpoint,
            )
        log.append(f"宫格 {grid.id}（{'、'.join(grid.scene_ids)}）重绘失败：{problem.detail}")
    elif successes:
        success = successes[0]
        status, _ = observe_artifact_status(resolver=resolver, key=key, artifact_path=path)
        grid_warnings = generation_warnings_from_result(success.result)
        for scene_id in grid.scene_ids:
            builder.succeed(
                scene_id,
                task_id=success.task_id,
                artifact_key=key,
                artifact_path=path,
                artifact_status=status,
                provider_checkpoint=provider_checkpoint_from_task(success.task or {}),
                warnings=grid_warnings,
            )
        awaiting_split.append(grid.id)
        log.append(f"宫格 {grid.id}（{'、'.join(grid.scene_ids)}）重绘联合图已就绪、未切分")
        log.append(_SPLIT_CONSENT_HINT + "：" + grid.id)
    return generation_result_outcome(
        builder.build(),
        log,
        batch_id=batch_id,
        grid_ids_awaiting_split=awaiting_split,
    )


async def regenerate_grid(
    request: ToolRequest[RegenerateGridRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GenerationToolValue]:
    """重绘单张已存在的宫格联合图（付费；不自动切分落格，完成后经用户审阅再调 split_grids）。"""
    from lib.backends.image_errors import ImageCapabilityError
    from lib.script.grid.layout import grid_aspect_ratio_for, video_aspect_ratio_of
    from lib.script.grid.models import build_grid_task_payload
    from lib.script.grid.prompt_builder import pending_grid_prompt_ids
    from lib.script.shot_models import resolve_grid_spec
    from lib.script.storyboard_sequence import get_storyboard_items
    from server.services.admission.image_references import (
        check_grid_image_limit,
        reference_image_limit,
        require_i2i_external_image_supply_if_needed,
    )
    from server.services.admission.reference_admission import require_admitted_storyboard_references

    grid_id = request.value.grid_id.strip()
    try:
        project = await asyncio.to_thread(services.projects.load_project, scope.project_name)
        project_path = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
        try:
            ensure_grid_writable(project)
        except ApiError as exc:
            return _gate_problem(exc)

        async with grid_submission_section(scope.project_name) as section:

            def _load_grid_and_script() -> tuple[GridGeneration, dict[str, Any]]:
                try:
                    grid = GridManager(project_path).get(grid_id)
                except ValueError:
                    grid = None
                if grid is None:
                    raise ApiError("grid_not_found", status_code=404, grid_id=grid_id)
                script = services.projects.load_script(scope.project_name, grid.script_file)
                script_episode = resolve_artifact_episode(
                    project=project,
                    script=script,
                    script_filename=grid.script_file,
                )
                if script_episode != grid.episode:
                    raise ApiError("invalid_script_file", status_code=400, name=grid.script_file)
                return grid, script

            try:
                grid, script = await run_sync_transaction(_load_grid_and_script)
            except ApiError as exc:
                return _gate_problem(exc)
            except FileNotFoundError as exc:
                return tool_problem(f"剧本未找到: {exc}", code="script_not_found")

            if await grid_is_in_flight(
                grid,
                queue=services.queue,
                project_name=scope.project_name,
                user_id=caller.user_id,
            ):
                return tool_problem(
                    translate("grid_generation_in_progress", DEFAULT_LOCALE, grid_id=grid.id),
                    code="grid_generation_in_progress",
                    action="wait_for_task",
                    params={"grid_id": grid.id},
                )

            try:
                ensure_grid_submittable(project, script)
                items, id_field, _, _, _ = get_storyboard_items(script)
                scene_ids = set(grid.scene_ids)
                members = [item for item in items if str(item.get(id_field, "")) in scene_ids]
                missing = scene_ids.difference(str(item[id_field]) for item in members)
                if missing:
                    raise ApiError("script_item_not_found", status_code=400, id=", ".join(sorted(missing)))
                require_admitted_storyboard_references(project, members)
                pending_ids = pending_grid_prompt_ids(members, id_field)
                if pending_ids:
                    raise ApiError("script_prompt_pending", status_code=409, segment_id=", ".join(pending_ids))
                project = resolve_grid_spec(project, script, grid.scene_ids)
                image_limit = await reference_image_limit(scope.project_name, project, project_path)
                try:
                    ref_count = await asyncio.to_thread(
                        check_grid_image_limit, project, script, project_path, grid.scene_ids, image_limit
                    )
                except ImageCapabilityError as exc:
                    raise ApiError(exc.code, status_code=400, **exc.params) from exc
                await require_i2i_external_image_supply_if_needed(project, has_references=ref_count > 0)
            except ApiError as exc:
                return _gate_problem(exc)

            aspect_ratio = grid.video_aspect_ratio or video_aspect_ratio_of(project)
            grid_aspect_ratio = grid_aspect_ratio_for(grid.rows, grid.cols, aspect_ratio)
            payload = build_grid_task_payload(
                prompt=grid.prompt,
                script_file=grid.script_file,
                scene_ids=grid.scene_ids,
                grid_size=grid.grid_size,
                rows=grid.rows,
                cols=grid.cols,
                grid_aspect_ratio=grid_aspect_ratio,
                video_aspect_ratio=aspect_ratio,
            )
            spec = TaskSpec(
                task_type="grid",
                media_type="image",
                resource_id=grid.id,
                payload=payload,
                script_file=grid.script_file,
                source=caller.source,
                unit_id=grid.scene_ids[0],
                batch_unit_ids=tuple(grid.scene_ids),
            )
            preflight = GenerationResultBuilder(
                operation=_REGENERATE_OPERATION,
                selection=GenerationSelectionMode.EXPLICIT,
            ).build()
            key = grid_artifact_key(grid.episode, grid.id)
            path = grid_artifact_path(grid.id)
            prior_status = await asyncio.to_thread(_observe_grid_artifact_status, project_path, project, key, path)
            states = {
                scene_id: GenerationTargetState(
                    candidate=GenerationCandidate(
                        unit_id=scene_id,
                        artifact_key=key,
                        artifact_path=path,
                    ),
                    prior_artifact_key=key,
                    prior_artifact_path=path,
                    prior_artifact_status=prior_status,
                )
                for scene_id in grid.scene_ids
            }

            prior_grid = copy.deepcopy(grid)
            grid.status = "pending"
            grid.error_message = None
            grid.provider = ""
            grid.model = ""
            grid.video_aspect_ratio = aspect_ratio

            async def rollback_if_unclaimed() -> None:
                async with nullcontext() if section.held else grid_submission_section(scope.project_name):
                    if await grid_is_in_flight(
                        grid, queue=services.queue, project_name=scope.project_name, user_id=caller.user_id
                    ):
                        return
                    await run_sync_transaction(
                        lambda: GridManager(project_path).restore_if_unchanged(expected=grid, prior=prior_grid)
                    )

            try:
                await run_sync_transaction(lambda: GridManager(project_path).save(grid))
                submitted = await submit_media_generation(
                    scope=scope,
                    caller=caller.waiting_with(on_enqueued=section.end),
                    services=services,
                    operation=_REGENERATE_OPERATION,
                    preflight=preflight,
                    pending_ids=grid.scene_ids,
                    specs=[spec],
                    states=states,
                )
            except BaseException:
                await run_noninterruptible_async(rollback_if_unclaimed())
                raise

            if not any(member.task_id for member in submitted.batch.members):
                await run_noninterruptible_async(rollback_if_unclaimed())

        if submitted.successes is None or submitted.failures is None:
            return generation_batch_submission_outcome(submitted.batch)

        return await asyncio.to_thread(
            _collect_regenerate_result,
            project_path=project_path,
            project=project,
            grid=grid,
            key=key,
            path=path,
            successes=submitted.successes,
            failures=submitted.failures,
            batch_id=submitted.batch.batch_id,
        )
    except Exception as exc:
        return tool_error(_REGENERATE_OPERATION, exc)


__all__ = [
    "GenerateGridRequest",
    "GridPlanPreview",
    "GridToolValue",
    "ListGridsRequest",
    "ListGridsResult",
    "RegenerateGridRequest",
    "SplitGridsRequest",
    "generate_grid",
    "grid_is_error",
    "grid_structured",
    "grid_summary",
    "list_grids",
    "list_grids_summary",
    "regenerate_grid",
    "split_grids",
]
