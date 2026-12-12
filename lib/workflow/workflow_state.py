"""Authoritative workflow status for ArcReel projects.

状态计算只读，不写盘。
"""

import json
import logging
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.artifact_activation import ArtifactComparer, ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactComparison, ArtifactKey, ArtifactManifestError, ArtifactStatus
from lib.episode.episode_ledger import SourceDoc
from lib.episode.episode_paths import episode_drafts_relpath
from lib.episode.episode_replan import replan_candidate
from lib.episode.episode_sources import (
    episode_source_present,
    legacy_cut_episode_ids,
    source_fingerprints_diverged,
    source_remaining,
    whole_source_present,
)
from lib.infra.content_digest import prefixed_canonical_json_digest
from lib.project.asset_derivatives import derivative_artifact_key, derivative_table, split_derivative_artifact_id
from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key
from lib.project.data_validator import DataValidator
from lib.project.episode_asset_references import episode_referenced_assets
from lib.project.project_facts import (
    INVALID_EDIT_TIMELINES_CODE,
    ProjectFactsReader,
    WorkflowBlocker,
    WorkflowTarget,
    empty_collection,
)
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    MIGRATION_FAILURE_FILENAME,
    MigrationFailureRecord,
    load_migration_failure,
    load_migration_verdict,
)
from lib.project.project_migration_report import MigrationReport, visible_migration_report
from lib.project.project_summary import ArtifactCount, is_episode_complete
from lib.project.source_revision import SourceRevisionResult, SourceScope, compute_source_revision, planning_docs
from lib.references.reference_admission import SHEET_REQUIRED_ASSET_TYPES, admit_references, admit_storyboard_items
from lib.references.reference_catalog import build_reference_catalog
from lib.script import formal_script, script_plan_files
from lib.script.reference_video.text_parser import derive_references_from_text
from lib.script.script_skeleton import SKELETONS
from lib.speech.narration_config import USE_TTS, project_narration_delivery
from lib.workflow.operation_admission import (
    AdmissionReason,
    AdmissionState,
    OperationAdmission,
    ad_inputs_present,
    admit_ad_script,
    admit_author_prompts,
    admit_edit_timeline,
    admit_plan_episodes,
    admit_script_plan,
    pending_authoring_entry_ids,
)
from lib.workflow.workflow_rules import workflow_rule

logger = logging.getLogger(__name__)


EPISODE_NEXT_STEPS_PAGE_SIZE = 32


def _encode_episode_cursor(revision: str, offset: int) -> str:
    return f"{revision}.{offset}"


def _decode_episode_cursor(cursor: str, revision: str, total: int) -> int:
    digest, _, offset = cursor.rpartition(".")
    if digest != revision or not offset.isascii() or not offset.isdecimal() or len(offset) > 10:
        raise WorkflowRequestError("invalid or expired episode cursor")
    start = int(offset)
    if not 0 < start < total or start % EPISODE_NEXT_STEPS_PAGE_SIZE:
        raise WorkflowRequestError("invalid episode cursor offset")
    return start


class WorkflowRequestError(ValueError):
    """调用方给出的查询参数本身不合法。

    与之相对的是持久化数据损坏（剧本骨架、content_mode / generation_mode 组合等）：
    那类问题同样以 ``ValueError`` 家族抛出，但责任在服务端数据而非本次请求，消费方
    据此区分「回 400 / invalid_request」与「按服务端故障上报」，不把排障方向指向调用方。
    """


class WorkflowProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_mode: str
    generation_mode: str
    grid_storyboard: bool


class WorkflowActionType(StrEnum):
    """``WorkflowNextAction.type`` 的闭集。

    三个来源合成同一份取值：本模块给出的建议下一步与分岔、``lib.workflow.workflow_plan`` 投影时
    额外注入的动作，以及整批准入判定被拒时原样交回的 ``lib.generation.generation_result.GenerationAction``。
    消费方（前端联合类型、profile 受控动作表、动作译文）一律从本枚举派生，新增成员即
    自动进入各处覆盖检查，不必再手抄一份清单。
    """

    NONE = "none"
    COLLECT_PROJECT_INPUT = "collect_project_input"
    CREATE_EPISODE = "create_episode"
    DRAFT_SELLING_POINTS = "draft_selling_points"
    PLAN_EPISODES = "plan_episodes"
    RESET_EPISODE_PLANNING = "reset_episode_planning"
    PREPARE_SCRIPT_PLAN = "prepare_script_plan"
    START_BLANK_SCRIPT = "start_blank_script"
    PROVIDE_EPISODE_SOURCE = "provide_episode_source"
    CONFIRM_SCRIPT_PLAN = "confirm_script_plan"
    GENERATE_SCRIPT = "generate_script"
    ADD_SCRIPT_ITEMS = "add_script_items"
    AUTHOR_PROMPTS = "author_prompts"
    GENERATE_ASSET_SHEETS = "generate_asset_sheets"
    GENERATE_STORYBOARDS = "generate_storyboards"
    GENERATE_GRID = "generate_grid"
    REPAIR_VIDEO_UNITS = "repair_video_units"
    GENERATE_VIDEOS = "generate_videos"
    CREATE_EDIT_TIMELINE = "create_edit_timeline"

    RETRY_PROJECT_MIGRATION = "retry_project_migration"

    PATCH_EPISODE_SCRIPT = "patch_episode_script"

    RETRY = "retry"
    FIX_INPUT = "fix_input"
    GENERATE_DEPENDENCY = "generate_dependency"
    WAIT_FOR_TASK = "wait_for_task"
    REPLAN_UNIT = "replan_unit"
    CONFIRM_REQUEST_DURATION = "confirm_request_duration"
    CONFIGURE_PROVIDER = "configure_provider"
    CONFIGURE_DEFAULT_MODEL = "configure_default_model"
    REPAIR_ARTIFACT_STATE = "repair_artifact_state"
    RETRY_ARTIFACT_DOWNLOAD = "retry_artifact_download"


class WorkflowNextAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: WorkflowActionType
    args: dict[str, Any] = Field(default_factory=dict)
    requested_ids: list[str] = Field(default_factory=list)
    requires_confirmation: bool = False
    reason: str


class WorkflowOperation(BaseModel):
    """一个 AI 操作此刻的结构准入：与操作入口调用同一份谓词（见 ``lib.workflow.operation_admission``）。"""

    model_config = ConfigDict(extra="forbid")

    state: AdmissionState
    reason: AdmissionReason | None = None


class WorkflowContent(BaseModel):
    """内容现状：各类内容此刻是什么样，不含「该做哪一步」的判断。

    集级字段只在有目标集时有值。``episode_plan_stale`` 表示该集的集规划状态为 stale、
    脚本规划尚待重建：它只在现状里陈述，不进建议的下一步。

    ``episode_complete`` 是目标集已完成（判定见 ``is_episode_complete``）；完成的集仍可能有集内建议的
    下一步，例如待编写条目或缺资产图。``project_complete`` 只在不指定集的查询里出现：每集都完成、
    没有待重新规划的集，且整本源文没有剩余。
    """

    model_config = ConfigDict(extra="forbid")

    episode_count: int
    whole_source: Literal["present", "absent", "not_applicable"]
    source_remaining: bool
    ad_inputs: Literal["present", "absent", "not_applicable"]
    products_without_selling_points: list[str] = Field(default_factory=list)
    episode_source: Literal["present", "absent", "not_applicable"] | None = None
    episode_plan_stale: bool = False
    expected_stale_script_plan_revision: str | None = None
    formal_script: Literal["present", "absent", "invalid"] | None = None
    script_item_count: int | None = None
    pending_authoring_ids: list[str] = Field(default_factory=list)
    needs_replan_ids: list[str] = Field(default_factory=list)
    referenced_assets_without_sheet: list[str] = Field(default_factory=list)
    unregistered_references: list[str] = Field(default_factory=list)
    referenced_asset_sheets_stale: list[str] = Field(default_factory=list)
    referenced_assets_without_description: list[str] = Field(default_factory=list)
    episode_complete: bool = False
    project_complete: bool = False


class WorkflowStatus(BaseModel):
    """Shared response model serialized unchanged by REST and MCP adapters.

    制作状态陈述三件事：``content`` 与 ``artifacts`` 是内容现状；
    ``operations`` 是每个 AI 操作能否执行及原因；``next_action`` 是建议的下一步，分岔处的并列
    选项在 ``next_alternatives``。``blockers`` 只表示项目整体不可用，内容本身的数据问题进
    ``issues``，只陈述、不阻断其余内容。
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[3] = 3
    project_revision: str
    source_revision: str | None
    project: WorkflowProject
    target: WorkflowTarget | None
    blockers: list[WorkflowBlocker]
    issues: list[WorkflowBlocker] = Field(default_factory=list)
    content: WorkflowContent | None
    operations: dict[str, WorkflowOperation] = Field(default_factory=dict)
    gates: dict[str, dict[str, Any]]
    artifacts: dict[str, dict[str, Any]] = Field(
        description="asset_sheets contains only assets referenced by the target episode."
    )
    next_action: WorkflowNextAction
    next_alternatives: list[WorkflowNextAction] = Field(default_factory=list)
    migration_report: MigrationReport | None = None
    """上一次迁移调整了什么、没能带入什么，用户尚未确认过时才给出；只作说明，不影响状态与阻断。"""


EPISODE_COMPLETE_REASON = "episode has an edit timeline"
ALL_EPISODES_COMPLETE_REASON = "every episode has an edit timeline"


def workflow_finished(status: WorkflowStatus) -> bool:
    """建议的下一步已走到末尾：集查询里是一集完成且集内没有别的建议动作，项目查询里是全部完成。

    这不是「一集完成」的判定：完成的集仍可能有待编写条目等集内建议，那一集的完成看
    ``content.episode_complete``。
    """

    return status.next_action.type is WorkflowActionType.NONE and status.next_action.reason in {
        EPISODE_COMPLETE_REASON,
        ALL_EPISODES_COMPLETE_REASON,
    }


class EpisodeNextStep(BaseModel):
    """逐集清单中的完成事实，以及未完成集的下一步。"""

    model_config = ConfigDict(extra="forbid")

    episode: int
    plan_stale: bool
    episode_complete: bool
    next_action: WorkflowNextAction | None


class EpisodeNextSteps(BaseModel):
    episodes: list[EpisodeNextStep]
    next_cursor: str | None = None


@dataclass(frozen=True)
class _Availability:
    currency: ArtifactCurrencyResolver

    def compare(self, key: ArtifactKey, *, artifact_path: str) -> ArtifactComparison:
        return self.currency.compare_availability(key, artifact_path=artifact_path)


@dataclass
class _EpisodeFacts:
    target: WorkflowTarget | None
    stale: bool
    revision: str | None
    script: dict[str, Any]
    items: list[dict[str, Any]]
    kind: str | None
    videos: dict[str, Any]
    timelines: list[str] | None
    complete: bool
    script_issues: list[WorkflowBlocker] = field(default_factory=list)
    video_issues: list[WorkflowBlocker] = field(default_factory=list)
    timeline_issues: list[WorkflowBlocker] = field(default_factory=list)


@dataclass(frozen=True)
class WorkflowRead[T]:
    """One computation's facts. Consumers treat nested project data and response models as read-only."""

    value: T
    project: dict[str, Any]
    load_error: OSError | ValueError | None = None

    def require_project(self) -> dict[str, Any]:
        if self.load_error is not None:
            raise self.load_error
        return self.project


@dataclass(frozen=True)
class WorkflowStatusRead(WorkflowRead[WorkflowStatus]):
    script: dict[str, Any] | None = None
    currency: ArtifactCurrencyResolver | None = None


@dataclass
class _ActiveScript:
    currency: ArtifactCurrencyResolver | None
    path: str | None = None
    payload: dict[str, Any] | None = None

    def read(self, manager: ProjectManager, project_name: str, path: str) -> dict[str, Any]:
        if path != self.path or self.payload is None:
            snapshot = self.currency.script_snapshot(path).content_bytes if self.currency is not None else None
            self.payload = manager.load_script_readonly(project_name, path, snapshot=snapshot)
            self.path = path
        return self.payload


@dataclass(frozen=True)
class _SharedWorkflowFacts:
    source: SourceRevisionResult | None
    planning_sources: tuple[SourceDoc, ...]
    source_remaining: bool
    episodes: list[tuple[int, dict[str, Any]]]
    currency: ArtifactCurrencyResolver | None
    blockers: tuple[WorkflowBlocker, ...]
    issues: tuple[WorkflowBlocker, ...]
    whole_source: bool
    active_script: _ActiveScript


def _project_revision(project: Mapping[str, Any]) -> str:
    return prefixed_canonical_json_digest(dict(project))


def _action(
    action_type: WorkflowActionType,
    reason: str,
    *,
    args: dict[str, Any] | None = None,
    ids: list[str] | None = None,
    requires_confirmation: bool = False,
) -> WorkflowNextAction:
    return WorkflowNextAction(
        type=action_type,
        args=args or {},
        requested_ids=ids or [],
        requires_confirmation=requires_confirmation,
        reason=reason,
    )


def _not_applicable_collection() -> dict[str, Any]:
    return {"state": "not_applicable", **empty_collection()}


class WorkflowStateService(ProjectFactsReader):
    """Calculate the first unmet workflow condition from durable project facts."""

    @staticmethod
    def _source_revision(
        project_path: Path, project: dict[str, Any], mode: str, issues: list[WorkflowBlocker]
    ) -> SourceRevisionResult | None:
        if mode == "ad":
            return None
        source = compute_source_revision(project_path, project, SourceScope(kind="all"))
        issues.extend(WorkflowBlocker(code=item.code, path=item.path, reason=item.reason) for item in source.blockers)
        return source

    def _load_script_artifacts(
        self,
        project_path: Path,
        project_name: str,
        project: dict[str, Any],
        target: WorkflowTarget,
        issues: list[WorkflowBlocker],
        resolver: ArtifactComparer | None,
        active_script: _ActiveScript,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
        path = target.script
        state = ArtifactStatus.CURRENT.value
        if resolver is not None:
            state = self._artifact_state(resolver, ArtifactKey.episode_script(target.episode), path, issues)
            if state not in {ArtifactStatus.CURRENT.value, ArtifactStatus.STALE.value}:
                return {"state": state, "path": path}, [], None
        try:
            script: Any = active_script.read(self.pm, project_name, path)
        except FileNotFoundError:
            return {"state": "missing", "path": path}, [], None
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            issues.append(WorkflowBlocker(code="invalid_script", path=path, reason=str(exc)))
            return {"state": "blocked", "path": path}, [], None
        valid, raw_items, kind = self._validate_loaded_script(
            project_path, project, target.episode, path, script, issues
        )
        if not valid:
            return {"state": "blocked", "path": path}, [], kind
        return {"state": state, "path": path}, raw_items, kind

    def get_status(self, project_name: str, episode: int | None = None) -> WorkflowStatus:
        return self.read_status(project_name, episode).value

    def read_status(self, project_name: str, episode: int | None = None) -> WorkflowStatusRead:
        project_path = self.pm.get_project_path(project_name)
        try:
            project: Any = self.pm.load_project(project_name)
            if not isinstance(project, dict):
                raise ValueError("project.json must be an object")
        except (OSError, ValueError) as exc:
            failure = load_migration_failure(project_path)
            if failure is not None:
                return WorkflowStatusRead(self._migration_blocked_status({}, failure), {}, load_error=exc)
            status = WorkflowStatus(
                project_revision="",
                source_revision=None,
                project=WorkflowProject(content_mode="unknown", generation_mode="unknown", grid_storyboard=False),
                target=None,
                blockers=[WorkflowBlocker(code="project_data_unavailable", path="project.json", reason=str(exc))],
                content=None,
                gates={},
                artifacts={},
                next_action=_action(WorkflowActionType.NONE, "project data cannot be read"),
            )
            return WorkflowStatusRead(status, {}, load_error=exc)
        failure = load_migration_verdict(project_path, project=project)
        if failure is not None:
            return WorkflowStatusRead(self._migration_blocked_status(project, failure), project)
        shared = self._shared_facts(project_path, project)
        status = self._get_status(project_name, project, project_path, episode, shared)
        status.migration_report = visible_migration_report(project_path)
        active = shared.active_script
        script = active.payload if status.target and status.target.script == active.path else None
        return WorkflowStatusRead(status, project, script=script, currency=shared.currency)

    def get_episode_next_steps(
        self, project_name: str, episodes: list[int] | None = None, cursor: str | None = None
    ) -> EpisodeNextSteps:
        return self.read_episode_next_steps(project_name, episodes, cursor).value

    def read_episode_next_steps(
        self, project_name: str, episodes: list[int] | None = None, cursor: str | None = None
    ) -> WorkflowRead[EpisodeNextSteps]:
        project_path = self.pm.get_project_path(project_name)
        try:
            project: Any = self.pm.load_project(project_name)
        except FileNotFoundError:
            raise
        except OSError, ValueError:
            return WorkflowRead(EpisodeNextSteps(episodes=[]), {})
        if not isinstance(project, dict) or load_migration_verdict(project_path, project=project) is not None:
            return WorkflowRead(EpisodeNextSteps(episodes=[]), {})
        shared = self._shared_facts(project_path, project)
        if shared.blockers:
            return WorkflowRead(EpisodeNextSteps(episodes=[]), {})
        ledger = shared.episodes
        next_cursor = None
        if episodes is not None:
            requested = set(episodes)
            if (
                cursor is not None
                or not 1 <= len(episodes) <= EPISODE_NEXT_STEPS_PAGE_SIZE
                or len(requested) != len(episodes)
                or min(requested) < 1
            ):
                raise WorkflowRequestError(
                    f"request up to {EPISODE_NEXT_STEPS_PAGE_SIZE} distinct positive episode numbers without a cursor"
                )
            window = [pair for pair in ledger if pair[0] in requested]
            if len(window) != len(requested):
                raise WorkflowRequestError("unknown episode number")
        else:
            revision = prefixed_canonical_json_digest(project.get("episodes", []))
            start = _decode_episode_cursor(cursor, revision, len(ledger)) if cursor is not None else 0
            window = ledger[start : start + EPISODE_NEXT_STEPS_PAGE_SIZE]
            if start + EPISODE_NEXT_STEPS_PAGE_SIZE < len(ledger):
                next_cursor = _encode_episode_cursor(revision, start + EPISODE_NEXT_STEPS_PAGE_SIZE)
        steps = []
        for pair in window:
            facts = self._scan_episode(project_name, project, project_path, shared, pair)
            action = None
            if not facts.complete:
                if facts.stale:
                    action = self._stale_action()
                else:
                    action = self._episode_status(project_name, project, project_path, shared, pair).next_action
            steps.append(
                EpisodeNextStep(
                    episode=pair[0], plan_stale=facts.stale, episode_complete=facts.complete, next_action=action
                )
            )
        return WorkflowRead(EpisodeNextSteps(episodes=steps, next_cursor=next_cursor), project)

    def _shared_facts(self, project_path: Path, project: dict[str, Any]) -> _SharedWorkflowFacts:
        """一次查询内各集共用的事实。

        阻断项只收「项目整体不可用」：创作类型或生成模式读不出（无从判定任何内容），或产物清单读不出。
        其余数据问题进 ``issues``，只在现状里陈述，不挡其他内容与操作（见 ADR 0009）。
        """
        mode = project.get("content_mode")
        generation_mode = project.get("generation_mode")
        blockers: list[WorkflowBlocker] = []
        issues: list[WorkflowBlocker] = []
        if not isinstance(mode, str) or mode not in {"narration", "drama", "ad"}:
            blockers.append(
                WorkflowBlocker(code="invalid_content_mode", path="content_mode", reason="unsupported mode")
            )
        if not isinstance(generation_mode, str) or generation_mode not in {"storyboard", "reference_video"}:
            blockers.append(
                WorkflowBlocker(code="invalid_generation_mode", path="generation_mode", reason="unsupported route")
            )
        grid_storyboard = project.get("grid_storyboard")
        if grid_storyboard is not None and not isinstance(grid_storyboard, bool):
            issues.append(
                WorkflowBlocker(
                    code="invalid_grid_storyboard",
                    path="grid_storyboard",
                    reason="grid_storyboard must be a boolean",
                )
            )
        if mode == "ad":
            target_duration = project.get("target_duration")
            if not isinstance(target_duration, int) or isinstance(target_duration, bool) or target_duration <= 0:
                issues.append(
                    WorkflowBlocker(
                        code="invalid_target_duration",
                        path="target_duration",
                        reason="ad target_duration must be a positive integer",
                    )
                )
            if grid_storyboard is True:
                issues.append(
                    WorkflowBlocker(
                        code="invalid_grid_storyboard",
                        path="grid_storyboard",
                        reason="ad workflow does not support grid storyboards",
                    )
                )
        currency: ArtifactCurrencyResolver | None = None
        try:
            currency = ArtifactCurrencyResolver(project_path, project=project)
        except (ArtifactManifestError, OSError, RuntimeError, sqlite3.DatabaseError, TypeError, ValueError) as exc:
            blockers.append(
                WorkflowBlocker(
                    code="artifact_currency_unavailable",
                    path=".arcreel_artifacts.json",
                    reason=str(exc),
                )
            )
        asset_validation = DataValidator(str(self.pm.projects_dir)).validate_asset_definitions(project)
        if not asset_validation.valid:
            issues.append(
                WorkflowBlocker(
                    code="invalid_asset_definitions",
                    path="project.json",
                    reason="; ".join(asset_validation.errors),
                )
            )
        source = self._source_revision(project_path, project, str(mode), issues)
        planning_sources = planning_docs(project, source) if mode != "ad" else ()
        episodes = self._episodes(project, issues)
        return _SharedWorkflowFacts(
            active_script=_ActiveScript(currency),
            source=source,
            planning_sources=planning_sources,
            source_remaining=source_remaining(project, list(planning_sources)),
            episodes=episodes,
            currency=currency,
            blockers=tuple(blockers),
            issues=tuple(issues),
            whole_source=whole_source_present(planning_sources),
        )

    def _get_status(
        self,
        project_name: str,
        project: dict[str, Any],
        project_path: Path,
        episode: int | None,
        shared: _SharedWorkflowFacts,
    ) -> WorkflowStatus:
        mode = project.get("content_mode")
        if episode is not None and (isinstance(episode, bool) or episode < 1):
            raise WorkflowRequestError("episode must be a positive integer")
        if mode == "ad" and episode not in {None, 1}:
            raise WorkflowRequestError("ad workflow only has episode 1")
        if shared.blockers:
            return self._response(
                project,
                shared,
                target=None,
                content=None,
                operations={},
                gates={},
                artifacts=self._base_artifacts(project),
                next_action=_action(WorkflowActionType.NONE, "workflow is blocked"),
            )
        if mode == "ad":
            selected = next((pair for pair in shared.episodes if pair[0] == 1), (1, {}))
            return self._episode_status(project_name, project, project_path, shared, selected)
        if episode is None:
            return self._next_episode_status(project_name, project, project_path, shared)
        selected = next((pair for pair in shared.episodes if pair[0] == episode), None)
        if selected is not None:
            return self._episode_status(project_name, project, project_path, shared, selected)
        status = self._next_episode_status(project_name, project, project_path, shared)
        status.issues.append(
            WorkflowBlocker(
                code="episode_unavailable",
                path=f"episodes.{episode}",
                reason="requested episode is not in the episode ledger",
            )
        )
        return status

    def _next_episode_status(
        self,
        project_name: str,
        project: dict[str, Any],
        project_path: Path,
        shared: _SharedWorkflowFacts,
    ) -> WorkflowStatus:
        """没有指定集时：取账本顺序中第一个未完成、且集规划状态不是 stale 的集。

        其余集都完成时回到项目层：整本源文还有未切分的原文就继续分集规划；有 stale 集时停在
        第一个 stale 集上陈述现状，不给动作；否则全部完成。
        """
        if not shared.episodes:
            return self._project_status(project, shared)
        first_stale = None
        any_complete = False
        assert shared.currency is not None
        for index, pair in enumerate(shared.episodes):
            facts = self._scan_episode(project_name, project, project_path, shared, pair)
            if index == 0 or (facts.stale and first_stale is None and not shared.source_remaining):
                shared.currency.retain_fallback_script(facts.target.script if facts.target else None)
            if facts.stale:
                first_stale = first_stale or pair
            elif not facts.complete:
                shared.currency.retain_fallback_script(None)
                return self._episode_status(project_name, project, project_path, shared, pair)
            else:
                any_complete = True
        selected = first_stale if first_stale and not shared.source_remaining else shared.episodes[0]
        first = self._episode_status(project_name, project, project_path, shared, selected)
        shared.currency.retain_fallback_script(None)
        if shared.source_remaining:
            next_action = self._planning_action(project, shared, "source text remains unplanned")
        elif first_stale is not None:
            reason = "remaining episodes await replanning" if any_complete else "every episode awaits replanning"
            return first.model_copy(
                update={"next_action": _action(WorkflowActionType.NONE, reason), "next_alternatives": []}
            )
        else:
            content = first.content.model_copy(update={"project_complete": True}) if first.content else None
            return first.model_copy(
                update={
                    "content": content,
                    "next_action": _action(WorkflowActionType.NONE, ALL_EPISODES_COMPLETE_REASON),
                    "next_alternatives": [],
                }
            )
        return first.model_copy(update={"next_action": next_action, "next_alternatives": []})

    def _planning_action(
        self, project: dict[str, Any], shared: _SharedWorkflowFacts, reason: str
    ) -> WorkflowNextAction:
        """继续分集规划的动作：规划器会拒绝接续时（切出集缺位置记录、源文已改动）改为从头重置。"""
        if legacy_cut_episode_ids(project):
            return _action(
                WorkflowActionType.RESET_EPISODE_PLANNING,
                "episode ledger lacks source range records",
            )
        if source_fingerprints_diverged(project, list(shared.planning_sources)):
            return _action(
                WorkflowActionType.RESET_EPISODE_PLANNING,
                "source files changed after episode planning",
            )
        return _action(WorkflowActionType.PLAN_EPISODES, reason)

    @staticmethod
    def _project_content(project: Mapping[str, Any], shared: _SharedWorkflowFacts) -> WorkflowContent:
        is_ad = project.get("content_mode") == "ad"
        products = project.get("products")
        return WorkflowContent(
            episode_count=len(shared.episodes),
            whole_source="not_applicable" if is_ad else ("present" if shared.whole_source else "absent"),
            source_remaining=shared.source_remaining,
            ad_inputs=("present" if ad_inputs_present(project) else "absent") if is_ad else "not_applicable",
            products_without_selling_points=(
                [
                    name
                    for name, item in products.items()
                    if isinstance(item, Mapping) and not item.get("selling_points")
                ]
                if is_ad and isinstance(products, Mapping)
                else []
            ),
        )

    @staticmethod
    def _base_artifacts(project: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        is_ad = project.get("content_mode") == "ad"
        return {
            "asset_sheets": {kind: empty_collection() for kind in ASSET_SPECS},
            "script_plan": {"state": "not_applicable" if is_ad else "missing"},
            "script": {"state": "missing"},
            "storyboards": empty_collection(),
            "videos": empty_collection(),
            "audio": empty_collection(),
        }

    def _project_status(self, project: dict[str, Any], shared: _SharedWorkflowFacts) -> WorkflowStatus:
        """没有集的项目：有整本源文则 AI 分集规划，否则上传原文；两者都可以改为新建一集。"""
        if shared.whole_source:
            next_action = self._planning_action(project, shared, "episode ledger has no episodes")
        else:
            next_action = _action(WorkflowActionType.COLLECT_PROJECT_INPUT, "no episodes and no source text yet")
        return self._response(
            project,
            shared,
            target=None,
            content=self._project_content(project, shared),
            operations={
                WorkflowActionType.PLAN_EPISODES: admit_plan_episodes(
                    project.get("content_mode"),
                    whole_source=shared.whole_source,
                    replan_pending=replan_candidate(project) is not None,
                )
            },
            gates={},
            artifacts=self._base_artifacts(project),
            next_action=next_action,
            next_alternatives=[_action(WorkflowActionType.CREATE_EPISODE, "an episode can also be created by hand")],
        )

    def _script_plan_artifact(
        self,
        project_path: Path,
        project: dict[str, Any],
        number: int,
        currency: ArtifactCurrencyResolver | None,
        issues: list[WorkflowBlocker],
    ) -> dict[str, Any]:
        path = script_plan_files.script_plan_path(project_path, project, number)
        revision = formal_script.content_fingerprint(path) if path is not None else None
        state = ArtifactStatus.CURRENT.value if revision is not None else ArtifactStatus.MISSING.value
        if currency is not None and path is not None:
            state = self._artifact_state(
                currency,
                ArtifactKey.episode_script_plan(number),
                path.relative_to(project_path).as_posix(),
                issues,
            )
        return {
            "state": state,
            "path": str(path.relative_to(project_path)) if path is not None else None,
            "revision": formal_script.published_revision(revision),
        }

    @staticmethod
    def _reference_admission(project: dict[str, Any], items: list[dict[str, Any]], kind: str | None) -> Any:
        """本集条目的引用准入，与生成入口同一判定（ADR 0009）：正文单元从正文派生，分镜条目读引用字段。"""
        catalog = build_reference_catalog(project)
        if kind != "video_units":
            return admit_storyboard_items(catalog, items)
        references: list[tuple[str, str]] = []
        unregistered: list[str] = []
        for item in items:
            text = item.get("text")
            if not isinstance(text, str) or not text:
                continue
            resources, missing = derive_references_from_text(text, project)
            references.extend((resource.type, resource.name) for resource in resources)
            unregistered.extend(missing)
        return admit_references(catalog, references=references, unregistered=unregistered)

    def _referenced_sheet_facts(
        self,
        project: dict[str, Any],
        items: list[dict[str, Any]],
        kind: str | None,
        shared: _SharedWorkflowFacts,
        content: WorkflowContent,
        sheets: dict[str, Any],
        issues: list[WorkflowBlocker],
    ) -> list[str]:
        """记录本集引用的资产图现状，返回待生成且可生成的资产。

        待生成与资产图批量的集范围同一判定：缺描述的不算；衍生的本体没有可用资产图、也不在同批时不算。
        """
        missing: list[str] = []
        accepted_sheets: set[tuple[str, str]] = set()
        for asset in sorted(
            episode_referenced_assets(project, ({kind: items} if kind else None), include_derivative_owners=False),
            key=lambda asset: (asset.owner is not None, asset.asset_type, asset.name),
        ):
            spec = ASSET_SPECS[asset.asset_type]
            owner = project[spec.bucket_key][asset.owner or asset.name]
            entry = (
                derivative_table(owner)[split_derivative_artifact_id(asset.name)[1]]
                if asset.owner is not None
                else owner
            )
            path = entry.get(spec.sheet_field)
            if asset.asset_type in SHEET_REQUIRED_ASSET_TYPES and not (isinstance(path, str) and path):
                content.referenced_assets_without_sheet.append(asset.name)
            sheet_state = (
                self._artifact_state(
                    shared.currency,
                    (
                        derivative_artifact_key(
                            *map(asset_name_comparison_key, split_derivative_artifact_id(asset.name))
                        )
                        if asset.owner is not None
                        else ArtifactKey.asset_sheet(asset.asset_type, asset_name_comparison_key(asset.name))
                    ),
                    path,
                    issues,
                )
                if shared.currency is not None and isinstance(path, str) and path
                else ArtifactStatus.MISSING.value
            )
            collection = sheets[asset.asset_type]
            if sheet_state == ArtifactStatus.BLOCKED.value:
                collection["state"] = "blocked"
            else:
                collection[f"{sheet_state}_ids"].append(asset.name)
            description = entry.get("description")
            if not isinstance(description, str) or not description.strip():
                content.referenced_assets_without_description.append(asset.name)
                continue
            if sheet_state == ArtifactStatus.STALE.value:
                content.referenced_asset_sheets_stale.append(asset.name)
            if sheet_state != ArtifactStatus.MISSING.value:
                continue
            if asset.owner is not None and (asset.asset_type, asset.owner) not in accepted_sheets:
                owner_path = owner.get(spec.sheet_field)
                if isinstance(owner_path, str) and owner_path:
                    if shared.currency is None:
                        continue
                    key = ArtifactKey.asset_sheet(asset.asset_type, asset_name_comparison_key(asset.owner))
                    owner_state = self._artifact_state(shared.currency, key, owner_path, issues)
                else:
                    owner_state = ArtifactStatus.MISSING.value
                if owner_state == ArtifactStatus.MISSING.value:
                    owner_description = owner.get("description")
                    if not isinstance(owner_description, str) or not owner_description.strip():
                        continue
                    missing.append(asset.owner)
                    accepted_sheets.add((asset.asset_type, asset.owner))
                elif owner_state not in {ArtifactStatus.CURRENT.value, ArtifactStatus.STALE.value}:
                    continue
            missing.append(asset.name)
            accepted_sheets.add((asset.asset_type, asset.name))
        return missing

    @staticmethod
    def _stale_action() -> WorkflowNextAction:
        return _action(WorkflowActionType.NONE, "the episode plan is stale; its script plan awaits a rebuild")

    def _scan_episode(
        self,
        project_name: str,
        project: dict[str, Any],
        project_path: Path,
        shared: _SharedWorkflowFacts,
        pair: tuple[int, dict[str, Any]],
    ) -> _EpisodeFacts:
        assert shared.currency is not None
        return self._episode_facts(
            project_name, project, project_path, pair, _Availability(shared.currency), shared.active_script
        )

    def _episode_facts(
        self,
        project_name: str,
        project: dict[str, Any],
        project_path: Path,
        selected: tuple[int, dict[str, Any]],
        resolver: ArtifactComparer | None,
        active_script: _ActiveScript,
        *,
        details: bool = False,
    ) -> _EpisodeFacts:
        number, entry = selected
        script_issues: list[WorkflowBlocker] = []
        target = self._episode_target(number, entry, script_issues)
        if target is None:
            return _EpisodeFacts(None, False, None, {}, [], None, empty_collection(), [], False, script_issues)
        stale, revision = (
            (False, None)
            if project.get("content_mode") == "ad"
            else script_plan_files.stale_episode_plan(project_path, project, number, entry)
        )
        script, items, kind = self._load_script_artifacts(
            project_path, project_name, project, target, script_issues, resolver, active_script
        )
        video_issues: list[WorkflowBlocker] = []
        states = self._media_states(items, kind, "video_clip", episode=number, resolver=resolver, issues=video_issues)
        videos = {}
        if details:
            videos = self._collect_media(states)
            counts = ArtifactCount.of(videos, total=len(items))
        else:
            available = sum(state in {"current", "stale"} for _, state in states)
            counts = ArtifactCount(total=len(items), available=available, stale=0)
        present = script["state"] in {"current", "stale"}
        timeline_issues: list[WorkflowBlocker] = []
        timelines = self._edit_timeline_ids(project_name, number, timeline_issues) if present else []
        complete = present and not video_issues and is_episode_complete(counts, has_edit_timeline=bool(timelines))
        return _EpisodeFacts(
            target,
            stale,
            revision,
            script,
            items,
            kind,
            videos,
            timelines,
            complete,
            script_issues,
            video_issues,
            timeline_issues,
        )

    def _episode_status(
        self,
        project_name: str,
        project: dict[str, Any],
        project_path: Path,
        shared: _SharedWorkflowFacts,
        selected: tuple[int, dict[str, Any]],
    ) -> WorkflowStatus:
        """一集的内容现状、各 AI 操作的准入与建议的下一步。"""
        number, entry = selected
        mode = project.get("content_mode")
        is_ad = mode == "ad"
        generation_mode = project.get("generation_mode")
        grid = project.get("grid_storyboard") is True and generation_mode == "storyboard"
        issues = list(shared.issues)
        artifacts = self._base_artifacts(project)
        gates: dict[str, dict[str, Any]] = {
            "script_plan_review": {"state": "not_applicable" if is_ad else "pending", "revision": None}
        }
        content = self._project_content(project, shared)
        operations: dict[str, OperationAdmission] = {
            WorkflowActionType.PLAN_EPISODES: admit_plan_episodes(
                mode, whole_source=shared.whole_source, replan_pending=replan_candidate(project) is not None
            ),
        }

        def respond(
            target: WorkflowTarget | None,
            next_action: WorkflowNextAction,
            alternatives: list[WorkflowNextAction] | None = None,
        ) -> WorkflowStatus:
            return self._response(
                project,
                shared,
                target=target,
                content=content,
                operations=operations,
                gates=gates,
                artifacts=artifacts,
                next_action=next_action,
                next_alternatives=alternatives or [],
                issues=issues,
            )

        facts = self._episode_facts(
            project_name, project, project_path, selected, shared.currency, shared.active_script, details=True
        )
        target = facts.target
        if target is None:
            issues.extend(facts.script_issues)
            return respond(None, _action(WorkflowActionType.NONE, "episode script binding is invalid"))

        episode_source = not is_ad and episode_source_present(project_path, number, entry)
        content.episode_source = "not_applicable" if is_ad else ("present" if episode_source else "absent")
        stale, stale_revision = facts.stale, facts.revision
        content.episode_plan_stale = stale
        content.expected_stale_script_plan_revision = stale_revision

        script_plan_state: str | None = None
        review_pending = False
        if not is_ad:
            artifacts["script_plan"] = self._script_plan_artifact(
                project_path, project, number, shared.currency, issues
            )
            if stale and artifacts["script_plan"]["state"] != ArtifactStatus.BLOCKED.value:
                artifacts["script_plan"]["state"] = "stale"
            script_plan_state = artifacts["script_plan"]["state"]
            from lib.script.script_review import review_status

            review = review_status(project_path, project, number)
            gates["script_plan_review"] = {
                "state": "confirmed" if review == "confirmed" else "pending",
                "revision": artifacts["script_plan"].get("revision"),
            }
            formal_in_use = entry.get("ledger_status") != "stale" and formal_script.prompt_authoring_generated(
                project_path, project, number
            )
            review_pending = (
                script_plan_state in {ArtifactStatus.CURRENT.value, ArtifactStatus.STALE.value}
                and review != "confirmed"
                and not formal_in_use
            )

        script_artifact, items, kind = facts.script, facts.items, facts.kind
        issues.extend(facts.script_issues)
        artifacts["script"] = script_artifact
        formal_present = script_artifact["state"] in {ArtifactStatus.CURRENT.value, ArtifactStatus.STALE.value}
        content.formal_script = (
            "present" if formal_present else "invalid" if script_artifact["state"] == "blocked" else "absent"
        )
        pending_ids: list[str] = []
        replan_ids: list[str] = []
        missing_sheets: list[str] = []
        if formal_present:
            content.script_item_count = len(items)
            pending_ids = pending_authoring_entry_ids(items, kind)
            id_field = SKELETONS[kind].id_field if kind in SKELETONS else None
            replan_ids = [
                str(item.get(id_field))
                for item in items
                if kind == "video_units" and id_field is not None and item.get("needs_replan") is True
            ]
            admission = self._reference_admission(project, items, kind)
            content.unregistered_references = list(admission.unregistered)
            missing_sheets = self._referenced_sheet_facts(
                project, items, kind, shared, content, artifacts["asset_sheets"], issues
            )
            artifacts["storyboards"] = (
                self._media_collection(
                    items,
                    kind,
                    "storyboard_image",
                    episode=number,
                    resolver=shared.currency,
                    issues=issues,
                )
                if generation_mode == "storyboard"
                else _not_applicable_collection()
            )
            issues.extend(facts.video_issues)
            artifacts["videos"] = facts.videos
            artifacts["audio"] = (
                self._media_collection(
                    items,
                    kind,
                    "narration_audio",
                    episode=number,
                    resolver=shared.currency,
                    issues=[],
                )
                if mode == "narration"
                and generation_mode == "storyboard"
                and project_narration_delivery(project) == USE_TTS
                else _not_applicable_collection()
            )
        elif not is_ad:
            artifacts["storyboards"] = (
                empty_collection() if generation_mode == "storyboard" else _not_applicable_collection()
            )
        content.pending_authoring_ids = pending_ids
        content.needs_replan_ids = replan_ids
        issues.extend(facts.timeline_issues)
        timeline_ids = facts.timelines
        if formal_present:
            artifacts["edit_timelines"] = {"timeline_ids": timeline_ids or []}
        videos = artifacts["videos"]
        operations[WorkflowActionType.CREATE_EDIT_TIMELINE] = admit_edit_timeline(
            available_videos=len(videos.get("current_ids", [])) + len(videos.get("stale_ids", []))
        )
        content.episode_complete = facts.complete

        operations[WorkflowActionType.PREPARE_SCRIPT_PLAN] = admit_script_plan(mode, episode_source=episode_source)
        operations[WorkflowActionType.GENERATE_SCRIPT] = admit_ad_script(
            mode,
            formal_script=formal_present,
            ad_inputs=ad_inputs_present(project),
        )
        operations[WorkflowActionType.AUTHOR_PROMPTS] = admit_author_prompts(
            formal_script=formal_present,
            pending_ids=pending_ids,
        )

        episode_args = {"episode_id": number}
        blank = _action(WorkflowActionType.START_BLANK_SCRIPT, "write the formal script by hand", args=episode_args)
        if stale:
            return respond(
                target,
                self._stale_action(),
            )
        if content.formal_script == "invalid":
            return respond(target, _action(WorkflowActionType.NONE, "the formal script is invalid"))
        if not formal_present:
            if is_ad:
                if operations[WorkflowActionType.GENERATE_SCRIPT].admitted:
                    return respond(
                        target,
                        _action(WorkflowActionType.GENERATE_SCRIPT, "the ad has no script yet", args=episode_args),
                        [blank],
                    )
                return respond(
                    target,
                    _action(WorkflowActionType.COLLECT_PROJECT_INPUT, "the ad needs a creative brief or products"),
                    [blank],
                )
            if script_plan_state == ArtifactStatus.MISSING.value:
                if episode_source:
                    rule = workflow_rule(str(mode), str(generation_mode))
                    prepare_args: dict[str, Any] = {**episode_args}
                    if rule.script_plan_kind is not None:
                        prepare_args["script_plan_kind"] = rule.script_plan_kind
                    if rule.script_plan_artifact is not None:
                        prepare_args["required_artifact"] = (
                            f"{episode_drafts_relpath(number)}/{rule.script_plan_artifact}"
                        )
                    return respond(
                        target,
                        _action(
                            WorkflowActionType.PREPARE_SCRIPT_PLAN,
                            "the episode has neither a script plan nor a formal script",
                            args=prepare_args,
                        ),
                        [blank],
                    )
                return respond(
                    target,
                    _action(
                        WorkflowActionType.START_BLANK_SCRIPT,
                        "the episode has no episode source to plan from",
                        args=episode_args,
                    ),
                    [
                        _action(
                            WorkflowActionType.PROVIDE_EPISODE_SOURCE,
                            "episode source enables AI script planning",
                            args=episode_args,
                        )
                    ],
                )
            if script_plan_state == ArtifactStatus.BLOCKED.value:
                return respond(target, _action(WorkflowActionType.NONE, "formal script_plan currency is blocked"))
            return respond(
                target,
                _action(
                    WorkflowActionType.CONFIRM_SCRIPT_PLAN,
                    "formal script_plan awaits content review"
                    if review_pending
                    else "confirming the script_plan materializes the missing final script",
                    args=episode_args,
                    requires_confirmation=True,
                ),
            )
        if review_pending:
            return respond(
                target,
                _action(
                    WorkflowActionType.CONFIRM_SCRIPT_PLAN,
                    "formal script_plan awaits content review",
                    args=episode_args,
                    requires_confirmation=True,
                ),
            )
        if not items:
            return respond(
                target,
                _action(WorkflowActionType.ADD_SCRIPT_ITEMS, "the formal script is empty", args=episode_args),
            )
        if pending_ids:
            return respond(
                target,
                _action(
                    WorkflowActionType.AUTHOR_PROMPTS,
                    "script entries still need prompts",
                    args=episode_args,
                    ids=pending_ids,
                ),
            )
        if replan_ids:
            return respond(
                target,
                _action(
                    WorkflowActionType.REPAIR_VIDEO_UNITS,
                    "video units need replanning before generation",
                    args=episode_args,
                    ids=replan_ids,
                ),
            )
        if missing_sheets:
            return respond(
                target,
                _action(
                    WorkflowActionType.GENERATE_ASSET_SHEETS,
                    "assets referenced by this episode need sheets",
                    args=episode_args,
                    ids=missing_sheets,
                ),
            )
        if artifacts["storyboards"].get("state") == "blocked" or artifacts["videos"].get("state") == "blocked":
            return respond(target, _action(WorkflowActionType.NONE, "media artifact currency is blocked"))
        if generation_mode == "storyboard" and artifacts["storyboards"]["missing_ids"]:
            return respond(
                target,
                _action(
                    WorkflowActionType.GENERATE_GRID if grid else WorkflowActionType.GENERATE_STORYBOARDS,
                    "storyboard images are missing",
                    args=episode_args,
                    ids=artifacts["storyboards"]["missing_ids"],
                ),
            )
        if artifacts["videos"]["missing_ids"]:
            return respond(
                target,
                _action(
                    WorkflowActionType.GENERATE_VIDEOS,
                    "video clips are missing",
                    args=episode_args,
                    ids=artifacts["videos"]["missing_ids"],
                ),
            )
        if timeline_ids is None:
            return respond(target, _action(WorkflowActionType.NONE, "edit timelines cannot be read"))
        if not timeline_ids:
            return respond(
                target,
                _action(WorkflowActionType.CREATE_EDIT_TIMELINE, "episode has no edit timeline", args=episode_args),
            )
        return respond(target, _action(WorkflowActionType.NONE, EPISODE_COMPLETE_REASON))

    @staticmethod
    def _response(
        project: dict[str, Any],
        shared: _SharedWorkflowFacts,
        *,
        target: WorkflowTarget | None,
        content: WorkflowContent | None,
        operations: Mapping[str, OperationAdmission],
        gates: dict[str, dict[str, Any]],
        artifacts: dict[str, dict[str, Any]],
        next_action: WorkflowNextAction,
        next_alternatives: list[WorkflowNextAction] | None = None,
        issues: list[WorkflowBlocker] | None = None,
    ) -> WorkflowStatus:
        source = shared.source
        return WorkflowStatus(
            project_revision=_project_revision(project),
            source_revision=source.revision if source is not None else None,
            project=WorkflowProject(
                content_mode=str(project.get("content_mode")),
                generation_mode=str(project.get("generation_mode")),
                grid_storyboard=project.get("grid_storyboard") is True,
            ),
            target=target,
            blockers=list(shared.blockers),
            issues=list(shared.issues) if issues is None else issues,
            content=content,
            operations={
                str(operation): WorkflowOperation(state=admission.state, reason=admission.reason)
                for operation, admission in operations.items()
            },
            gates=gates,
            artifacts=artifacts,
            next_action=next_action,
            next_alternatives=next_alternatives or [],
        )

    @classmethod
    def _migration_blocked_status(cls, project: Mapping[str, Any], failure: MigrationFailureRecord) -> WorkflowStatus:
        """Report the failure instead of a state derived from unmigrated data.

        Deriving the real state would mean walking the very inputs the migration
        already refused, so a second failure would replace the explanation the
        user needs with a 500. The project stays readable through the project
        and script endpoints; only the production status short-circuits.
        """

        return WorkflowStatus(
            project_revision=_project_revision(project),
            source_revision=None,
            project=WorkflowProject(
                content_mode=str(project.get("content_mode")),
                generation_mode=str(project.get("generation_mode")),
                grid_storyboard=project.get("grid_storyboard") is True,
            ),
            target=None,
            blockers=[migration_blocker(failure)],
            content=None,
            gates={},
            artifacts={
                "asset_sheets": {},
                "script_plan": {"state": "missing"},
                "script": {"state": "missing"},
                "storyboards": empty_collection(),
                "videos": empty_collection(),
                "audio": empty_collection(),
            },
            next_action=migration_next_action(failure),
        )


def migration_blocker(failure: MigrationFailureRecord) -> WorkflowBlocker:
    """The one blocker a project whose migration failed reports everywhere."""

    return WorkflowBlocker(code=MIGRATION_FAILURE_CODE, path=MIGRATION_FAILURE_FILENAME, reason=failure.reason)


def migration_next_action(failure: MigrationFailureRecord) -> WorkflowNextAction:
    """Repair the reported inputs, then rerun the chain — the only way forward."""

    return _action(
        WorkflowActionType.RETRY_PROJECT_MIGRATION,
        failure.reason,
        args={"details": [detail.model_dump(mode="json") for detail in failure.details]},
    )


__all__ = [
    "ALL_EPISODES_COMPLETE_REASON",
    "EPISODE_COMPLETE_REASON",
    "INVALID_EDIT_TIMELINES_CODE",
    "EpisodeNextStep",
    "EpisodeNextSteps",
    "WorkflowActionType",
    "WorkflowBlocker",
    "WorkflowNextAction",
    "WorkflowProject",
    "WorkflowRequestError",
    "WorkflowStateService",
    "WorkflowStatus",
    "WorkflowTarget",
    "migration_blocker",
    "migration_next_action",
    "workflow_finished",
]
