"""分集规划、候选重规划、重置与集生命周期管理服务（HTTP 路由与 Agent MCP 共用）。"""

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.backends.http_status_errors import TextWaitTimeout
from lib.backends.text_backends.base import TextOutputTruncatedError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError
from lib.db.base import DEFAULT_USER_ID
from lib.db.repositories.task_repo import TaskNotCancellableError
from lib.episode.episode_deletion import EpisodeDeletionResult, render_episode_deletion_text
from lib.episode.episode_deletion import delete_episode as delete_episode_entry
from lib.episode.episode_ids import describe_episode_for_agent, episode_position
from lib.episode.episode_management import EpisodeManagementError
from lib.episode.episode_management import create_episode as create_episode_entry
from lib.episode.episode_management import move_episode as move_episode_entry
from lib.episode.episode_planner import (
    CandidatePlanResult,
    EpisodePlanner,
    LedgerStats,
    NoCutPointError,
    PlanResult,
)
from lib.episode.episode_replan import (
    ReplanError,
    create_replan_candidate,
    discard_replan_candidate,
    record_replan_interruption,
    replan_candidate,
    replan_scope,
    resume_replan_candidate,
)
from lib.episode.episode_reset import EpisodeResetError, ResetConfirmationRequired
from lib.episode.episode_reset import reset_episode_planning as reset_episode_planning_service
from lib.episode.episode_source_commands import EpisodeSourceError
from lib.episode.episode_sources import first_cut_episode_id
from lib.episode.source_kinds import SourceKind
from lib.generation.generation_result import GenerationAction
from lib.i18n import _ as i18n_message
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import ProjectManager
from lib.project.source_revision import SourceScope, compute_source_revision
from lib.script.blank_script import BlankScriptError, start_blank_script
from lib.workflow.operation_admission import admit_plan_episodes, whole_source_present
from lib.workflow.workflow_plan import (
    EPISODE_PLANNING_NEXT_SLOT,
    EPISODE_PLANNING_SLOT,
    EPISODE_PLANNING_SLOTS,
)
from lib.workflow.workflow_state import planning_docs
from server.services.episodes.text_task_queue import (
    TEXT_EPISODE_PLAN,
    not_admitted_problem,
    submit_text_task,
)
from server.services.project.content_read import file_problem
from server.services.runtime import (
    CallerContext,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolMessage,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_gate,
    model_not_in_catalog_problem,
    no_available_provider_problem,
    truncation_problem,
    unexpected_problem,
    unsupported_reasoning_effort_problem,
)
from server.services.tasks.episode_activity import episode_has_active_tasks
from server.text_generation import MAX_INSTRUCTIONS_LEN, OperationNotAdmittedError, require_admitted

logger = logging.getLogger(__name__)

EPISODE_META_FIELDS = ("title",)
_STOPPED_PLANNING_WINDOWS: set[str] = set()


def _zh(key: str, **kwargs: Any) -> str:
    return i18n_message(key, "zh", **kwargs)


def clear_stopped_planning_window(task_id: str) -> None:
    _STOPPED_PLANNING_WINDOWS.discard(task_id)


class PlanEpisodesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instructions: str | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "用户分集附加指令原文（可选，如「按章节对齐切分」）；原样注入规划 prompt 的「附加指令」分节，"
            f"遵循强度由正文表达，需要强约束时在正文写明。每批调用都要重复带上，缺省 / 空白视同未传，最长 {MAX_INSTRUCTIONS_LEN} 字符"
        ),
    )

    @field_validator("instructions")
    @classmethod
    def _validate_instructions(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value) > MAX_INSTRUCTIONS_LEN:
            raise ValueError(f"instructions 过长（{len(value)} 字符，上限 {MAX_INSTRUCTIONS_LEN}），请精简后重试")
        return value.strip() or None


class PlanEpisodesResult(ToolMessage):
    episodes: list[dict[str, Any]]
    cursor: dict[str, Any] | None
    source_exhausted: bool
    total_planned: int
    ledger_stats: dict[str, Any] | None


class ResetEpisodePlanningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "从哪个切出集起重置（集 ID）；省略或给播出顺序中第一个切出集为全量重置，其他切出集为部分重置（保留播出顺序中它之前的集）"
        ),
    )
    confirm_consumed: bool = Field(
        default=False,
        strict=True,
        description="已向用户说明波及的已消费集并获确认后置 true；首次调用不传，由工具先返回受影响清单",
    )


class ResetEpisodePlanningResult(ToolMessage):
    confirmation_required: bool
    removed_episodes: list[int] = Field(default_factory=list)
    deleted_files: list[str] = Field(default_factory=list)
    archived_files: list[str] | list[tuple[str, str]] = Field(default_factory=list)
    consumed_episodes: list[int] = Field(default_factory=list)
    retired_episodes: list[int] = Field(default_factory=list)


class PatchEpisodeMetaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    script: str = Field(description="剧本纯文件名（不含目录），如 episode_1.json")
    field: Literal["title"] = Field(description=f"要编辑的剧本顶层字段，白名单 {list(EPISODE_META_FIELDS)}")
    value: str = Field(description="新值；title 须为非空字符串，首尾空白会被裁剪")

    @field_validator("script")
    @classmethod
    def _validate_script(cls, value: str) -> str:
        if not value or "/" in value or "\\" in value or value in (".", ".."):
            raise ValueError(f"script 必须是纯文件名，禁止路径分隔符: {value!r}")
        return value

    @field_validator("value")
    @classmethod
    def _validate_value(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title 必须是非空字符串")
        return value.strip()


class PatchEpisodeMetaResult(ToolMessage):
    script: str
    field: str
    value: str


class ReplanWindowResult(ToolMessage):
    planned: int
    total: int
    complete: bool


@dataclass(frozen=True, slots=True)
class StopEpisodePlanningResult:
    cancelled: list[str]
    running: list[str]


def _ledger_stats_payload(stats: LedgerStats | None) -> dict[str, Any] | None:
    if stats is None:
        return None
    volume = stats.target_volume
    return {
        "total_episodes": stats.total_episodes,
        "smallest": stats.smallest,
        "median_units": stats.median_units,
        "target_units": volume.units if volume is not None else None,
        "target_units_source": volume.source if volume is not None else None,
        "target_seconds": volume.seconds if volume is not None else None,
    }


def _render_ledger_stats(stats: LedgerStats, project: Mapping[str, Any]) -> list[str]:
    lines = [f"累计总集数：{stats.total_episodes}"]
    if stats.smallest:
        smallest = "、".join(
            f"{describe_episode_for_agent(project, num)}（约 {units}）" for num, units in stats.smallest
        )
        lines.append(f"体量最小的几集：{smallest}")
    if stats.median_units is not None:
        lines.append(f"全账本体量中位数：约 {stats.median_units}")
    if (volume := stats.target_volume) is not None:
        derived = f"（按单集目标时长 {volume.seconds} 秒折算）" if volume.source == "duration" else ""
        lines.append(f"每集目标体量设置：约 {volume.units}{derived}")
    lines.append("若用户给过总集数、按章节对齐等结构性偏好，请对照以上分布核实，有偏差须向用户明确说明。")
    return lines


def _format_plan(result: PlanResult, project: Mapping[str, Any], *, gap: bool = False) -> str:
    done = "这段未切分的原文已全部规划完毕" if gap else "源文已全部规划完毕"
    if not result.episodes and result.source_exhausted:
        lines = [f"{done}，没有可规划的新内容。"]
        if result.ledger_stats is not None:
            lines += _render_ledger_stats(result.ledger_stats, project)
        return "\n".join(lines)
    lines = [f"✅ 已规划 {len(result.episodes)} 集："]
    for episode in result.episodes:
        status_note = "（stale，需重做下游产物）" if episode.ledger_status == "stale" else ""
        lines.append(
            f"- {describe_episode_for_agent(project, episode.episode)}{status_note}"
            f"｜体量约 {episode.reading_units}｜钩子：{episode.hook}"
        )
        lines.append(f"  首句：{episode.first_sentence}")
        lines.append(f"  尾句：{episode.last_sentence}")
    if result.source_exhausted:
        lines.append(f"{done}。")
    elif result.cursor:
        lines.append(f"下一批规划起点：{result.cursor.get('source_file')} 偏移 {result.cursor.get('offset')}")
    if result.ledger_stats is not None:
        lines += _render_ledger_stats(result.ledger_stats, project)
    else:
        lines.append(f"累计已规划 {result.total_planned} 集。")
    lines.append(
        "请把以上摘要（含每集首句与尾句原文）展示给用户做批级审阅；需要调整时先调用 reset_episode_planning 退回到"
        "最早受影响的集，再带 instructions 重新调用本工具。"
    )
    return "\n".join(lines)


@dataclass(slots=True)
class PlanningChain:
    """Web 逐窗规划时，后续任务占用另一个槽，依赖当前任务成功。"""

    task: Mapping[str, Any]
    services: Services
    _queued_next_task_id: str | None = None

    async def queue_next_window(self) -> None:
        task_id = str(self.task["task_id"])
        if task_id in _STOPPED_PLANNING_WINDOWS:
            return
        slot = (
            EPISODE_PLANNING_NEXT_SLOT
            if self.task.get("resource_id") == EPISODE_PLANNING_SLOT
            else EPISODE_PLANNING_SLOT
        )
        next_window = await self.services.queue.enqueue_task(
            project_name=str(self.task["project_name"]),
            task_type=TEXT_EPISODE_PLAN,
            media_type="text",
            resource_id=slot,
            payload=dict(self.task.get("payload") or {}),
            source=str(self.task.get("source") or "webui"),
            user_id=str(self.task.get("user_id") or DEFAULT_USER_ID),
            dependency_task_id=task_id,
        )
        if not next_window.get("deduped"):
            self._queued_next_task_id = str(next_window["task_id"])
            await self.cancel_if_stopped(suppress_error=True)

    async def cancel_if_stopped(self, *, suppress_error: bool = False) -> None:
        task_id = str(self.task["task_id"])
        next_task_id = self._queued_next_task_id
        if next_task_id is None or task_id not in _STOPPED_PLANNING_WINDOWS:
            return
        try:
            await self.services.queue.cancel_task(next_task_id)
        except Exception:
            if not suppress_error:
                raise
            logger.warning(
                "取消分集规划后续窗口失败: task_id=%s next_task_id=%s",
                task_id,
                next_task_id,
                exc_info=True,
            )
        else:
            self._queued_next_task_id = None

    def clear_stop_mark(self) -> None:
        _STOPPED_PLANNING_WINDOWS.discard(str(self.task["task_id"]))


async def execute_plan_episodes(
    request: ToolRequest[PlanEpisodesRequest],
    scope: ProjectScope,
    services: Services,
    *,
    planner_cls: type[EpisodePlanner] = EpisodePlanner,
    chain: PlanningChain | None = None,
    gap: tuple[str, int] | None = None,
) -> ToolOutcome[Any]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    try:
        try:
            planner = await planner_cls.create(
                await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
            )
            if chain is None:
                result = await planner.plan(instructions=request.value.instructions, gap=gap)
            else:
                result = await planner.plan(
                    instructions=request.value.instructions, on_more_to_plan=chain.queue_next_window, gap=gap
                )
        except TextOutputTruncatedError as exc:
            outcome: ToolOutcome[Any] = ToolOutcome(problem=truncation_problem(exc))
        except TextWaitTimeout as exc:
            outcome = ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
        except NoAvailableProviderError as exc:
            outcome = ToolOutcome(problem=no_available_provider_problem(exc))
        except UnsupportedReasoningEffortError as exc:
            outcome = ToolOutcome(problem=unsupported_reasoning_effort_problem(exc))
        except ModelNotInCatalogError as exc:
            outcome = ToolOutcome(problem=model_not_in_catalog_problem(exc))
        except NoCutPointError as exc:
            outcome = ToolOutcome(
                problem=ToolProblem(
                    "episode_planning_no_cut_point",
                    str(exc),
                    action=GenerationAction.FIX_INPUT,
                    params={"source_file": exc.source_file, "offset": exc.offset},
                )
            )
        except Exception as exc:
            outcome = ToolOutcome(problem=ToolProblem("episode_planning_failed", str(exc) or type(exc).__name__))
        else:
            project = await asyncio.to_thread(services.projects.load_project, scope.project_name)
            value = PlanEpisodesResult(
                message=_format_plan(result, project, gap=gap is not None),
                episodes=[
                    {
                        "episode_id": episode.episode,
                        "position": episode_position(project, episode.episode),
                        "title": episode.title,
                        "hook": episode.hook,
                        "reading_units": episode.reading_units,
                        "ledger_status": episode.ledger_status,
                        "first_sentence": episode.first_sentence,
                        "last_sentence": episode.last_sentence,
                    }
                    for episode in result.episodes
                ],
                cursor=result.cursor,
                source_exhausted=result.source_exhausted,
                total_planned=result.total_planned,
                ledger_stats=_ledger_stats_payload(result.ledger_stats),
            )
            outcome = ToolOutcome(value=value)
        if chain is not None:
            await chain.cancel_if_stopped(suppress_error=outcome.problem is not None)
        return outcome
    finally:
        if chain is not None:
            chain.clear_stop_mark()


def _plan_episodes_preflight(projects: ProjectManager, project_name: str) -> None:
    """AI 分集规划的准入：有整本源文；与制作状态读同一份源文并调用同一谓词。"""
    project = projects.load_project(project_name)
    source = compute_source_revision(projects.get_project_path(project_name), project, SourceScope(kind="all"))
    require_admitted(
        "plan_episodes",
        admit_plan_episodes(
            project.get("content_mode"),
            whole_source=whole_source_present(planning_docs(project, source)),
            replan_pending=replan_candidate(project) is not None,
        ),
    )


async def _plan_episodes_gate(scope: ProjectScope, services: Services) -> ToolProblem | None:
    if problem := await migration_gate(scope, services):
        return problem
    try:
        await asyncio.to_thread(_plan_episodes_preflight, services.projects, scope.project_name)
    except OperationNotAdmittedError as exc:
        return not_admitted_problem(exc)
    return None


async def plan_episodes(
    request: ToolRequest[PlanEpisodesRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    *,
    planner_cls: type[EpisodePlanner] = EpisodePlanner,
) -> ToolOutcome[Any]:
    """规划一批：从规划起点读一个窗口，提交其中剧情弧完整的集。"""
    if problem := await _plan_episodes_gate(scope, services):
        return ToolOutcome(problem=problem)
    if planner_cls is not EpisodePlanner:
        return await execute_plan_episodes(request, scope, services, planner_cls=planner_cls)
    return await submit_text_task(
        task_type=TEXT_EPISODE_PLAN,
        operation="plan_episodes",
        unit_id=EPISODE_PLANNING_SLOT,
        payload=request.value.model_dump(mode="json"),
        scope=scope,
        caller=caller,
        services=services,
        conflict_resource_ids=EPISODE_PLANNING_SLOTS,
        result_adapter=PlanEpisodesResult.model_validate,
    )


async def start_episode_planning(
    request: ToolRequest[PlanEpisodesRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    *,
    gap: tuple[str, int] | None = None,
) -> ToolOutcome[Any]:
    """「AI 规划分集」：从规划起点逐窗规划到整本源文结尾，每一窗是一个排队的文本任务。"""
    if problem := await _plan_episodes_gate(scope, services):
        return ToolOutcome(problem=problem)
    payload: dict[str, Any] = {**request.value.model_dump(mode="json"), "continue_to_end": True}
    if gap is not None:
        payload["gap"] = {"source_file": gap[0], "end": gap[1]}
    return await submit_text_task(
        task_type=TEXT_EPISODE_PLAN,
        operation="plan_episodes",
        unit_id=EPISODE_PLANNING_SLOT,
        payload=payload,
        scope=scope,
        caller=caller,
        services=services,
        conflict_resource_ids=EPISODE_PLANNING_SLOTS,
        result_adapter=PlanEpisodesResult.model_validate,
    )


def _replan_refused(exc: ReplanError) -> ToolProblem:
    return ToolProblem("episode_replan_refused", f"❌ 重新规划未能执行：{exc}", params={"reason": exc.code})


async def _active_planning_windows(
    scope: ProjectScope, caller: CallerContext, services: Services
) -> list[dict[str, Any]]:
    return await services.queue.get_active_tasks_for_resources(
        project_name=scope.project_name,
        task_type=TEXT_EPISODE_PLAN,
        resource_ids=list(EPISODE_PLANNING_SLOTS),
        user_id=caller.user_id,
    )


async def episode_planning_active(scope: ProjectScope, caller: CallerContext, services: Services) -> bool:
    """本项目有分集规划（含重新规划的候选生成）在排队或执行。"""
    return bool(await _active_planning_windows(scope, caller, services))


async def start_episode_replan(
    request: ToolRequest[PlanEpisodesRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    *,
    episode: int,
    dry_run: bool = False,
) -> ToolOutcome[Any]:
    """「从这一集开始重新规划」：登记一份候选，逐窗生成到整本源文结尾，每一窗是一个排队的文本任务。"""
    if problem := await _plan_episodes_gate(scope, services):
        return ToolOutcome(problem=problem)
    project_path = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    try:
        replan = await asyncio.to_thread(
            lambda: replan_scope(project_path, services.projects.load_project(scope.project_name), episode)
        )
    except ReplanError as exc:
        return ToolOutcome(problem=_replan_refused(exc))
    if dry_run:
        return ToolOutcome(value=replan)
    if active := await _active_planning_windows(scope, caller, services):
        return ToolOutcome(
            problem=ToolProblem(
                "generation_active_task_conflict",
                "generation_active_task_conflict",
                action=GenerationAction.WAIT_FOR_TASK,
                params={"task_id": active[0]["task_id"], "status": active[0]["status"]},
            )
        )
    try:
        candidate_id = await run_sync_transaction(
            create_replan_candidate, project_path, episode=episode, instructions=request.value.instructions
        )
    except ReplanError as exc:
        return ToolOutcome(problem=_replan_refused(exc))
    outcome = await _submit_replan_window(candidate_id, request.value.instructions, scope, caller, services)
    if outcome.problem is not None:
        with contextlib.suppress(ReplanError):
            await run_sync_transaction(discard_replan_candidate, project_path, candidate_id)
    return outcome


async def continue_episode_replan(
    candidate_id: str, scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    """接着生成中途停止的候选：从候选的结尾逐窗生成到整本源文结尾，沿用发起时的附加指令。"""
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    if active := await _active_planning_windows(scope, caller, services):
        return ToolOutcome(
            problem=ToolProblem(
                "generation_active_task_conflict",
                "generation_active_task_conflict",
                action=GenerationAction.WAIT_FOR_TASK,
                params={"task_id": active[0]["task_id"], "status": active[0]["status"]},
            )
        )
    project_path = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    try:
        instructions = await run_sync_transaction(resume_replan_candidate, project_path, candidate_id)
    except ReplanError as exc:
        return ToolOutcome(problem=_replan_refused(exc))
    return await _submit_replan_window(candidate_id, instructions, scope, caller, services)


async def _submit_replan_window(
    candidate_id: str, instructions: str | None, scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    payload: dict[str, Any] = {
        **PlanEpisodesRequest(instructions=instructions).model_dump(mode="json"),
        "continue_to_end": True,
        "replan": candidate_id,
    }
    return await submit_text_task(
        task_type=TEXT_EPISODE_PLAN,
        operation="plan_episodes",
        unit_id=EPISODE_PLANNING_SLOT,
        payload=payload,
        scope=scope,
        caller=caller,
        services=services,
        conflict_resource_ids=EPISODE_PLANNING_SLOTS,
        result_adapter=ReplanWindowResult.model_validate,
    )


async def execute_replan_window(
    candidate_id: str,
    instructions: object,
    scope: ProjectScope,
    services: Services,
    *,
    planner_cls: type[EpisodePlanner],
    chain: PlanningChain,
) -> ToolOutcome[Any]:
    """重新规划的一窗：从候选的结尾取窗口，产出的集追加到候选；还有原文待规划时排下一窗。"""
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    outcome = await _draft_replan_window(
        candidate_id, instructions, scope, services, planner_cls=planner_cls, chain=chain
    )
    if outcome.problem is not None:
        reason = "no_cut_point" if outcome.problem.code == "episode_planning_no_cut_point" else "failed"
        await run_sync_transaction(
            lambda: record_replan_interruption(
                services.projects.get_project_path(scope.project_name), candidate_id, reason
            )
        )
    return outcome


async def _draft_replan_window(
    candidate_id: str,
    instructions: object,
    scope: ProjectScope,
    services: Services,
    *,
    planner_cls: type[EpisodePlanner],
    chain: PlanningChain,
) -> ToolOutcome[Any]:
    planning_instructions = instructions if isinstance(instructions, str) else None
    try:
        try:
            planner = await planner_cls.create(
                await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
            )
            result: CandidatePlanResult = await planner.plan_candidate(
                candidate_id, planning_instructions, on_more_to_plan=chain.queue_next_window
            )
        except TextOutputTruncatedError as exc:
            outcome: ToolOutcome[Any] = ToolOutcome(problem=truncation_problem(exc))
        except TextWaitTimeout as exc:
            outcome = ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
        except NoAvailableProviderError as exc:
            outcome = ToolOutcome(problem=no_available_provider_problem(exc))
        except UnsupportedReasoningEffortError as exc:
            outcome = ToolOutcome(problem=unsupported_reasoning_effort_problem(exc))
        except ModelNotInCatalogError as exc:
            outcome = ToolOutcome(problem=model_not_in_catalog_problem(exc))
        except NoCutPointError as exc:
            outcome = ToolOutcome(
                problem=ToolProblem(
                    "episode_planning_no_cut_point",
                    str(exc),
                    action=GenerationAction.FIX_INPUT,
                    params={"source_file": exc.source_file, "offset": exc.offset},
                )
            )
        except Exception as exc:
            outcome = ToolOutcome(problem=ToolProblem("episode_planning_failed", str(exc) or type(exc).__name__))
        else:
            done = "，已覆盖到整本源文结尾" if result.source_exhausted else ""
            outcome = ToolOutcome(
                value=ReplanWindowResult(
                    message=f"新的分集方案追加了 {len(result.episodes)} 集，共 {result.total} 集{done}。",
                    planned=len(result.episodes),
                    total=result.total,
                    complete=result.source_exhausted,
                )
            )
        await chain.cancel_if_stopped(suppress_error=outcome.problem is not None)
        return outcome
    finally:
        chain.clear_stop_mark()


def planning_gap(raw: object) -> tuple[str, int] | None:
    """任务载荷里的空段终点；缺省或形状不对时按整本规划处理。"""
    if not isinstance(raw, Mapping):
        return None
    source_file, end = raw.get("source_file"), raw.get("end")
    if isinstance(source_file, str) and isinstance(end, int) and not isinstance(end, bool):
        return source_file, end
    return None


async def stop_episode_planning(
    scope: ProjectScope, caller: CallerContext, services: Services
) -> StopEpisodePlanningResult:
    """停止分集规划：取消排队中的窗口；执行中的那一窗照常完成，它切出的集保留，但不再排下一窗。"""
    cancelled: list[str] = []
    running: list[str] = []
    seen_running: set[str] = set()
    while True:
        active = await services.queue.get_active_tasks_for_resources(
            project_name=scope.project_name,
            task_type=TEXT_EPISODE_PLAN,
            resource_ids=list(EPISODE_PLANNING_SLOTS),
            user_id=caller.user_id,
        )
        new_running = False
        for task in active:
            task_id = str(task["task_id"])
            if task.get("status") == "queued":
                try:
                    cancel_result = await services.queue.cancel_task(task_id)
                except TaskNotCancellableError:
                    pass
                else:
                    if cancel_result.get("cancelled"):
                        cancelled.append(task_id)
                    continue
            if task_id not in seen_running:
                seen_running.add(task_id)
                running.append(task_id)
                _STOPPED_PLANNING_WINDOWS.add(task_id)
                new_running = True
        if not new_running:
            break
    return StopEpisodePlanningResult(cancelled=cancelled, running=running)


async def reset_episode_planning(
    request: ToolRequest[ResetEpisodePlanningRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ResetEpisodePlanningResult]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    value = request.value
    project_before = await asyncio.to_thread(services.projects.load_project, scope.project_name)
    try:
        result = await run_sync_transaction(
            lambda: reset_episode_planning_service(
                services.projects.get_project_path(scope.project_name),
                episode_id=value.episode_id,
                confirm_consumed=value.confirm_consumed,
            )
        )
    except (EpisodeResetError, FileNotFoundError) as exc:
        return ToolOutcome(problem=ToolProblem("episode_reset_failed", f"❌ 分集规划重置失败：{exc}"))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("reset_episode_planning", exc))

    def _episodes(ids: list[int]) -> str:
        return "、".join(describe_episode_for_agent(project_before, episode_id) for episode_id in ids)

    partial = value.episode_id is not None and value.episode_id != first_cut_episode_id(project_before)
    start = describe_episode_for_agent(project_before, value.episode_id) if value.episode_id is not None else ""
    retired_note = "转为无原文的集并标 stale（原文已重新规划），移到播出顺序末尾，剧本、媒体等产物与产物登记都保留"
    if isinstance(result, ResetConfirmationRequired):
        scope_note = (
            f"从 {start} 起的切出集退回未规划，播出顺序中它之前的集保留不动"
            if partial
            else "全部切出集退回未规划，接续规划从整本源文开头读起"
        )
        lines = [f"⚠️ 本次重置波及已有产物的集，尚未执行任何改动。确认后{scope_note}："]
        if result.retired_episodes:
            lines.append(f"- {_episodes(result.retired_episodes)}：{retired_note}")
        if result.removed_episodes:
            lines.append(f"- {_episodes(result.removed_episodes)}：还没有产物，移出账本")
        if result.deleted_files:
            lines.append(f"- 删除可按原文范围重造的集文件：{'、'.join(result.deleted_files)}")
        if result.archived_files:
            lines.append(f"- 没有原文范围记录的集文件改名留底：{'、'.join(result.archived_files)}")
        lines.append("请把以上清单如实告知用户；用户确认后带 confirm_consumed=true 重新调用。")
        return ToolOutcome(
            value=ResetEpisodePlanningResult(
                message="\n".join(lines),
                confirmation_required=True,
                archived_files=result.archived_files,
                consumed_episodes=result.consumed_episodes,
                removed_episodes=result.removed_episodes,
                deleted_files=result.deleted_files,
                retired_episodes=result.retired_episodes,
            )
        )

    count = len(result.removed_episodes) + len(result.retired_episodes)
    if partial:
        lines = [
            f"✅ 已部分重置分集规划：从 {start} 起的 {count} 个切出集退回未规划，"
            "接续规划从保留段最后一个切出集的结尾读起。"
        ]
    else:
        lines = [f"✅ 已全量重置分集规划：{count} 个切出集退回未规划，下次规划从整本源文开头读起。"]
    if result.retired_episodes:
        lines.append(f"{_episodes(result.retired_episodes)} {retired_note}。")
    if result.removed_episodes:
        lines.append(f"{_episodes(result.removed_episodes)} 还没有产物，已移出账本。")
    if result.deleted_files:
        lines.append(f"已删除可重造的派生集文件 {len(result.deleted_files)} 个。")
    if result.archived_files:
        archived = "、".join(f"{src} → {dst}" for src, dst in result.archived_files)
        lines.append(f"无原文范围记录的集文件已改名留底（内容保留）：{archived}")
    lines.append(
        "请调用 plan_episodes 继续规划；新规划的集分配新的集 ID，不复用被清除的集 ID。"
        if partial
        else "自带原文与无原文的集保留不动，请调用 plan_episodes 从头重新规划；新规划的集分配新的集 ID，不复用被清除的集 ID。"
    )
    return ToolOutcome(
        value=ResetEpisodePlanningResult(
            message="\n".join(lines),
            confirmation_required=False,
            removed_episodes=result.removed_episodes,
            deleted_files=result.deleted_files,
            archived_files=result.archived_files,
            consumed_episodes=result.consumed_episodes,
            retired_episodes=result.retired_episodes,
        )
    )


EpisodeManageAction = Literal["create", "delete", "move", "start_blank_script"]


class ManageEpisodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: EpisodeManageAction = Field(
        description=(
            "操作类型：create 新建集、delete 删除集（两步确认，移入回收站）、"
            "move 调整播出顺序、start_blank_script 为无正式脚本的集建空白正式脚本"
        )
    )
    episode_id: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description="目标集 ID；action=delete / move / start_blank_script 时必填",
    )
    after: PositiveEpisode | SkipJsonSchema[None] = Field(
        default=None,
        description="播出顺序锚点（集 ID）：action=create 省略时追加末尾；action=move 省略或 null 时移到最前",
    )
    title: Annotated[str, Field(max_length=200)] | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=create 可选：集显示标题",
    )
    hook: Annotated[str, Field(max_length=2000)] | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=create 可选：集摘要/看点",
    )
    source_text: str | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=create 可选：自带集原文（留空或省略则为无原文集）",
    )
    source_kind: SourceKind | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=create 且带 source_text 时可选：剧情演绎集原文类型",
    )
    revision: str | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 action=delete 确认删除时必填：上一步返回的 impact.revision",
    )

    @model_validator(mode="after")
    def _validate_action_fields(self) -> Self:
        if self.action == "create":
            if self.episode_id is not None or self.revision is not None:
                raise ValueError("action='create' 不接受 episode_id 或 revision")
        elif self.action == "delete":
            if self.episode_id is None:
                raise ValueError("action='delete' 时必须提供 episode_id")
            if any(
                field is not None for field in (self.after, self.title, self.hook, self.source_text, self.source_kind)
            ):
                raise ValueError("action='delete' 仅接受 episode_id 与可选 revision")
        elif self.action == "move":
            if self.episode_id is None:
                raise ValueError("action='move' 时必须提供 episode_id")
            if any(
                field is not None
                for field in (self.title, self.hook, self.source_text, self.source_kind, self.revision)
            ):
                raise ValueError("action='move' 仅接受 episode_id 与可选 after")
        elif self.action == "start_blank_script":
            if self.episode_id is None:
                raise ValueError("action='start_blank_script' 时必须提供 episode_id")
            if any(
                field is not None
                for field in (self.after, self.title, self.hook, self.source_text, self.source_kind, self.revision)
            ):
                raise ValueError("action='start_blank_script' 仅接受 episode_id")
        return self


class ManageEpisodeResult(ToolMessage):
    action: EpisodeManageAction
    episode_id: int
    status: str
    script_file: str | None = None
    impact: dict[str, Any] | None = None
    order: list[int] | None = None


async def manage_episode(
    request: ToolRequest[ManageEpisodeRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ManageEpisodeResult]:
    """集生命周期操作：新建集、删除集（两步确认移入回收站）、调序与建空白正式脚本。"""
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)

    value = request.value
    try:
        if value.action == "create":
            episode = await run_sync_transaction(
                lambda: create_episode_entry(
                    services.projects,
                    scope.project_name,
                    after=value.after,
                    title=value.title or "",
                    hook=value.hook or "",
                    source_text=value.source_text,
                    source_kind=value.source_kind,
                )
            )
            script_file = f"episode_{episode}.json"
            return ToolOutcome(
                value=ManageEpisodeResult(
                    message=f"✅ 已新建集（id={episode}）",
                    action="create",
                    episode_id=episode,
                    status="created",
                    script_file=script_file,
                )
            )

        if value.action == "move":
            assert value.episode_id is not None
            episode_id = value.episode_id

            def _move() -> list[int]:
                move_episode_entry(services.projects, scope.project_name, episode_id, after=value.after)
                project = services.projects.load_project(scope.project_name)
                return [
                    int(entry["episode"])
                    for entry in project.get("episodes", [])
                    if isinstance(entry, dict) and isinstance(entry.get("episode"), int)
                ]

            order = await run_sync_transaction(_move)
            pos = "最前" if value.after is None else f"集 id={value.after} 之后"
            return ToolOutcome(
                value=ManageEpisodeResult(
                    message=f"✅ 已将集（id={episode_id}）移到{pos}；当前播出顺序：{order}",
                    action="move",
                    episode_id=episode_id,
                    status="moved",
                    order=order,
                )
            )

        if value.action == "start_blank_script":
            assert value.episode_id is not None
            episode_id = value.episode_id
            script_file = await run_sync_transaction(
                lambda: start_blank_script(services.projects, scope.project_name, episode_id)
            )
            return ToolOutcome(
                value=ManageEpisodeResult(
                    message=(
                        f"✅ 已为集（id={episode_id}）创建空白正式脚本 scripts/{script_file}；"
                        "可先调 get_episode_script 获取 base_revision，再用 patch_episode_script 逐条添加内容"
                    ),
                    action="start_blank_script",
                    episode_id=episode_id,
                    status="created_blank_script",
                    script_file=script_file,
                )
            )

        assert value.episode_id is not None
        episode_id = value.episode_id
        if value.revision is not None and await episode_has_active_tasks(
            services.queue, scope.project_name, episode_id
        ):
            return ToolOutcome(
                problem=ToolProblem(
                    "episode_tasks_active",
                    _zh("episode_manage_tasks_active"),
                    action="wait_or_cancel_tasks",
                    params={"episode_id": episode_id},
                )
            )

        def _delete() -> tuple[str, dict[str, Any]]:
            outcome = delete_episode_entry(
                services.projects,
                scope.project_name,
                episode_id,
                revision=value.revision,
            )
            impact = outcome.impact.to_dict()
            if isinstance(outcome, EpisodeDeletionResult):
                return "deleted", impact
            text = render_episode_deletion_text(impact, services.projects.load_project(scope.project_name), _zh)
            return "confirmation_required", {**impact, "text": text}

        status, impact = await run_sync_transaction(_delete)
        if status == "deleted":
            return ToolOutcome(
                value=ManageEpisodeResult(
                    message=f"✅ 已删除集（id={value.episode_id}）并移入项目回收站",
                    action="delete",
                    episode_id=value.episode_id,
                    status="deleted",
                    impact=impact,
                )
            )
        return ToolOutcome(
            value=ManageEpisodeResult(
                message=(
                    f"⚠️ 删除集（id={value.episode_id}）需要确认，尚未执行。\n"
                    f"{impact.get('text', '')}\n"
                    f"请如实告知用户以上影响；用户确认后带 revision={impact.get('revision')} 重新调用。"
                ),
                action="delete",
                episode_id=value.episode_id,
                status="confirmation_required",
                impact=impact,
            )
        )
    except EpisodeManagementError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, _zh(f"episode_manage_{exc.code}")))
    except EpisodeSourceError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except BlankScriptError as exc:
        if exc.code == "formal_script_exists":
            return ToolOutcome(
                problem=ToolProblem(
                    "blank_script_formal_exists",
                    _zh("blank_script_formal_exists"),
                    action="edit_existing_script",
                    params={"episode_id": value.episode_id},
                )
            )
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except FileNotFoundError as exc:
        return ToolOutcome(problem=file_problem("manage_episode", exc))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("manage_episode", exc))


def _patch_episode_meta_sync(
    request: ToolRequest[PatchEpisodeMetaRequest],
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[PatchEpisodeMetaResult]:
    value = request.value
    try:
        with services.projects.locked_script(scope.project_name, value.script) as script:
            script[value.field] = value.value
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("patch_episode_meta", exc))
    return ToolOutcome(
        value=PatchEpisodeMetaResult(
            message=f"✅ 已更新分集{value.field}为「{value.value}」",
            script=value.script,
            field=value.field,
            value=value.value,
        )
    )


async def patch_episode_meta(
    request: ToolRequest[PatchEpisodeMetaRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[PatchEpisodeMetaResult]:
    return await run_sync_transaction(_patch_episode_meta_sync, request, scope, services)


__all__ = [
    "EPISODE_META_FIELDS",
    "EpisodeManageAction",
    "ManageEpisodeRequest",
    "ManageEpisodeResult",
    "PatchEpisodeMetaRequest",
    "PatchEpisodeMetaResult",
    "PlanEpisodesRequest",
    "PlanEpisodesResult",
    "PlanningChain",
    "ReplanWindowResult",
    "ResetEpisodePlanningRequest",
    "ResetEpisodePlanningResult",
    "StopEpisodePlanningResult",
    "clear_stopped_planning_window",
    "continue_episode_replan",
    "episode_planning_active",
    "execute_plan_episodes",
    "execute_replan_window",
    "manage_episode",
    "patch_episode_meta",
    "plan_episodes",
    "planning_gap",
    "reset_episode_planning",
    "start_episode_planning",
    "start_episode_replan",
    "stop_episode_planning",
]
