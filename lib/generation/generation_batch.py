"""Durable generation batch request and read-model contracts."""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from lib.final_cut.basis import final_cut_download_url
from lib.generation.generation_result import (
    GenerationAction,
    GenerationBatchResult,
    GenerationItemResult,
    GenerationItemState,
    GenerationProblem,
    GenerationProblemCode,
    GenerationSelectionMode,
    GenerationSkippedItem,
    GenerationTargetState,
    GenerationTaskState,
    dependency_failure_problem,
    enqueue_problem,
    generation_warnings_from_result,
    observe_artifact_status,
    problem_from_task_failure,
    provider_checkpoint_from_task,
)
from lib.generation.task_terminal_events import TERMINAL_TASK_STATUSES
from lib.i18n import _ as translate_default
from lib.project.focus import TimelineTarget

GenerationBatchMemberStatus = Literal["queued", "running", "succeeded", "failed", "cancelled", "blocked"]
GenerationBatchSubmissionState = Literal["submitting", "submitted"]


class GenerationBatchRequestedItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unit_id: str = Field(min_length=1)
    artifact_key: str | None = None
    artifact_path: str | None = None
    artifact_status: ArtifactStatus | None = None
    prior_artifact_key: str | None = None
    prior_artifact_path: str | None = None
    prior_artifact_status: ArtifactStatus | None = None
    admission: dict[str, Any] = Field(default_factory=dict)
    depends_on: str | None = None


class GenerationBatchBlockedItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    item: GenerationItemResult
    admission: dict[str, Any]

    @model_validator(mode="after")
    def _item_is_blocked(self) -> GenerationBatchBlockedItem:
        if self.item.state is not GenerationItemState.BLOCKED:
            raise ValueError("blocked snapshot may only contain blocked items")
        return self


class GenerationBatchRequestSnapshot(BaseModel):
    """Admission-time facts needed to reconstruct the final shared result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    selection: GenerationSelectionMode
    requested: list[GenerationBatchRequestedItem] = Field(default_factory=list)
    skipped: list[GenerationSkippedItem] = Field(default_factory=list)
    enqueue_problems: dict[str, GenerationProblem] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ids_are_unique(self) -> GenerationBatchRequestSnapshot:
        requested = [item.unit_id for item in self.requested]
        skipped = [item.unit_id for item in self.skipped]
        if len(set(requested)) != len(requested):
            raise ValueError("duplicate requested unit ids")
        if len(set(skipped)) != len(skipped):
            raise ValueError("duplicate skipped unit ids")
        if set(requested) & set(skipped):
            raise ValueError("skipped ids must not appear in requested")
        known = set(requested)
        for item in self.requested:
            if item.depends_on is not None and (item.depends_on not in known or item.depends_on == item.unit_id):
                raise ValueError(f"requested unit {item.unit_id} depends on a unit outside this batch")
        return self


class GenerationBatchMember(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unit_id: str
    task_id: str | None = None
    task_type: str | None = None
    status: GenerationBatchMemberStatus
    outcome: Literal["complete", "partial"] | None = Field(default=None, exclude_if=lambda value: value is None)
    written_ids: list[str] | None = Field(default=None, exclude_if=lambda value: value is None)
    failed_units: list[dict[str, str]] | None = Field(default=None, exclude_if=lambda value: value is None)
    receipt: Literal["submitted", "existing", "conflict", "blocked", "failed", "pending"] = "pending"
    task: dict[str, Any] | None = None
    deduped: bool = False
    problem: GenerationProblem | None = None
    admission: dict[str, Any] = Field(default_factory=dict)


class GenerationBatchCounts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    queued: int = 0
    running: int = 0
    succeeded: int = 0
    failed: int = 0
    cancelled: int = 0
    blocked: int = 0
    total: int = 0


class MediaBatchTerminalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["media_generation"] = "media_generation"
    operation: str
    ok: bool
    generation_result: GenerationBatchResult


class ScriptAuthoringTerminalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["script_authoring"] = "script_authoring"
    operation: Literal["generate_episode_script", "generate_script_plan", "write_script", "redo_script"]
    ok: bool
    status: Literal["complete", "partial", "failed", "cancelled"]
    message: str | None = None
    outcome: Literal["complete", "partial"] | None = None
    written_ids: list[str] = Field(default_factory=list)
    failed_units: list[dict[str, str]] = Field(default_factory=list)
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    new_assets: list[dict[str, str]] = Field(default_factory=list)
    blocking_issues: list[dict[str, Any]] = Field(default_factory=list)
    no_pending_authoring: bool = False
    problem: GenerationProblem | None = None


class EpisodePlanningTerminalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["episode_planning"] = "episode_planning"
    operation: Literal["plan_episodes"] = "plan_episodes"
    ok: bool
    message: str | None = None
    episodes: list[dict[str, Any]] = Field(default_factory=list)
    cursor: dict[str, Any] | None = None
    source_exhausted: bool = False
    total_planned: int = 0
    ledger_stats: dict[str, Any] | None = None
    problem: GenerationProblem | None = None


class FinalCutTerminalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["final_cut"] = "final_cut"
    operation: Literal["render_final_cut"] = "render_final_cut"
    ok: bool
    final_cut: dict[str, Any] | None = None
    download_url: str | None = None
    problem: GenerationProblem | None = None


class JianyingDraftTerminalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["jianying_draft"] = "jianying_draft"
    operation: Literal["export_jianying_draft"] = "export_jianying_draft"
    ok: bool
    jianying_draft: dict[str, Any] | None = None
    problem: GenerationProblem | None = None


type GenerationBatchTerminalPayload = Annotated[
    MediaBatchTerminalPayload
    | ScriptAuthoringTerminalPayload
    | EpisodePlanningTerminalPayload
    | FinalCutTerminalPayload
    | JianyingDraftTerminalPayload,
    Field(discriminator="kind"),
]


class GenerationBatchReadModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    batch_id: str
    project: str | None
    scope_kind: Literal["project", "global"] = "project"
    operation: str
    created_at: str
    submission_state: GenerationBatchSubmissionState = "submitted"
    members: list[GenerationBatchMember]
    skipped: list[GenerationSkippedItem] = Field(default_factory=list)
    counts: GenerationBatchCounts
    done: bool
    poll_after_seconds: int | None = None
    generation_result: GenerationBatchResult | None = None
    terminal_payload: GenerationBatchTerminalPayload | None = None


class GenerationBatchCancelResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cancelled: list[str] = Field(default_factory=list)
    skipped_running: list[str] = Field(default_factory=list)
    skipped_terminal: list[str] = Field(default_factory=list)


def validate_blocked_items(
    snapshot: GenerationBatchRequestSnapshot,
    blocked: list[GenerationBatchBlockedItem],
) -> None:
    requested = {item.unit_id for item in snapshot.requested}
    blocked_ids = [entry.item.unit_id for entry in blocked]
    if len(set(blocked_ids)) != len(blocked_ids) or not set(blocked_ids) <= requested:
        raise ValueError("blocked snapshot must uniquely identify requested units")


def build_generation_batch_admission(
    *,
    preflight: GenerationBatchResult,
    pending_ids: Sequence[str],
    states: Mapping[str, GenerationTargetState] | None = None,
    admission: Mapping[str, dict[str, Any]] | None = None,
    dependencies: Mapping[str, str] | None = None,
) -> tuple[GenerationBatchRequestSnapshot, list[GenerationBatchBlockedItem]]:
    """Project a tool's completed selection/preflight into the durable batch snapshot.

    ``dependencies`` maps a pending unit to the pending unit it must wait for in
    this same batch; the queue runs it only after that unit's task succeeded.
    """

    if preflight.succeeded or preflight.failed:
        raise ValueError("generation batch admission cannot contain executed outcomes")
    state_by_id = states or {}
    admission_by_id = admission or {}
    blocked_by_id = {item.unit_id: item for item in preflight.items}
    requested_ids = list(dict.fromkeys([*pending_ids, *preflight.blocked]))
    requested = []
    for unit_id in requested_ids:
        state = state_by_id.get(unit_id)
        item = blocked_by_id.get(unit_id)
        requested.append(
            GenerationBatchRequestedItem(
                unit_id=unit_id,
                artifact_key=(
                    state.artifact_key.encode() if state and state.artifact_key else item.artifact_key if item else None
                ),
                artifact_path=state.artifact_path if state else item.artifact_path if item else None,
                artifact_status=state.status if state else item.artifact_status if item else None,
                prior_artifact_key=(state.prior_artifact_key.encode() if state and state.prior_artifact_key else None),
                prior_artifact_path=state.prior_artifact_path if state else None,
                prior_artifact_status=state.prior_artifact_status if state else None,
                admission=admission_by_id.get(unit_id, {}),
                depends_on=(dependencies or {}).get(unit_id),
            )
        )
    blocked = [
        GenerationBatchBlockedItem(item=blocked_by_id[unit_id], admission=admission_by_id.get(unit_id, {}))
        for unit_id in preflight.blocked
    ]
    return (
        GenerationBatchRequestSnapshot(
            selection=preflight.selection,
            requested=requested,
            skipped=preflight.skipped,
        ),
        blocked,
    )


def _failure_artifact_report(
    requested: GenerationBatchRequestedItem,
    *,
    fallback_path: str | None,
    resolver: ArtifactCurrencyResolver | None,
) -> tuple[str | None, str | None, ArtifactStatus | None]:
    """Report the artifact that survives this failure, if the request recorded one."""

    has_prior_artifact = (
        requested.prior_artifact_key is not None
        or requested.prior_artifact_path is not None
        or requested.prior_artifact_status is not None
    )
    if not has_prior_artifact:
        return requested.artifact_key, fallback_path, requested.artifact_status

    artifact_key = requested.prior_artifact_key
    artifact_path = requested.prior_artifact_path
    artifact_status = requested.prior_artifact_status
    if resolver is not None and artifact_key is not None:
        artifact_status, _blocker = observe_artifact_status(
            resolver=resolver,
            key=ArtifactKey.decode(artifact_key),
            artifact_path=artifact_path,
        )
    return artifact_key, artifact_path, artifact_status


def _not_queued_problem(
    requested: GenerationBatchRequestedItem,
    snapshot: GenerationBatchRequestSnapshot,
    tasks: Mapping[str, dict[str, Any]],
) -> GenerationProblem:
    return snapshot.enqueue_problems.get(requested.unit_id) or dependency_failure_problem(
        enqueue_problem(None),
        requested.depends_on,
        dependency_not_queued=requested.depends_on not in tasks,
    )


def _terminal_result(
    operation: str,
    snapshot: GenerationBatchRequestSnapshot,
    tasks: dict[str, dict[str, Any]],
    blocked: dict[str, GenerationItemResult],
    resolver: ArtifactCurrencyResolver | None,
) -> GenerationBatchResult:
    items: list[GenerationItemResult] = []
    for requested in snapshot.requested:
        unit_id = requested.unit_id
        if unit_id in blocked:
            items.append(blocked[unit_id])
            continue
        task = tasks.get(unit_id)
        if task is None:
            artifact_key, artifact_path, artifact_status = _failure_artifact_report(
                requested,
                fallback_path=requested.artifact_path,
                resolver=resolver,
            )
            items.append(
                GenerationItemResult(
                    unit_id=unit_id,
                    artifact_key=artifact_key,
                    artifact_path=artifact_path,
                    artifact_status=artifact_status,
                    state=GenerationItemState.FAILED,
                    task_state=GenerationTaskState.NOT_QUEUED,
                    problem=_not_queued_problem(requested, snapshot, tasks),
                )
            )
            continue
        status = task["status"]
        task_result = task.get("result") or {}
        unit_result = (task_result.get("unit_results") or {}).get(unit_id) or {}
        if task_result.get("target_deleted"):
            items.append(
                GenerationItemResult(
                    unit_id=unit_id,
                    task_id=task["task_id"],
                    provider_checkpoint=provider_checkpoint_from_task(task),
                    state=GenerationItemState.FAILED,
                    task_state=GenerationTaskState.SUCCEEDED,
                    artifact_status=ArtifactStatus.MISSING,
                    problem=GenerationProblem(
                        code=GenerationProblemCode.TARGET_DELETED,
                        detail=translate_default("generation_target_deleted"),
                        action=GenerationAction.NONE,
                        params={"trash_record_id": task_result.get("trash_record_id")},
                    ),
                    warnings=generation_warnings_from_result(task_result),
                )
            )
            continue
        task_artifact_path = unit_result.get("file_path") or task_result.get("file_path") or requested.artifact_path
        if status == "succeeded" and not unit_result.get("problem"):
            artifact_status = None
            if resolver is not None and requested.artifact_key is not None:
                artifact_status, _blocker = observe_artifact_status(
                    resolver=resolver,
                    key=ArtifactKey.decode(requested.artifact_key),
                    artifact_path=task_artifact_path,
                )
            items.append(
                GenerationItemResult(
                    unit_id=unit_id,
                    artifact_key=requested.artifact_key,
                    artifact_path=task_artifact_path,
                    task_id=task["task_id"],
                    provider_checkpoint=provider_checkpoint_from_task(task),
                    state=GenerationItemState.SUCCEEDED,
                    task_state=GenerationTaskState.SUCCEEDED,
                    artifact_status=artifact_status,
                    warnings=generation_warnings_from_result(task_result),
                )
            )
        else:
            artifact_key, artifact_path, artifact_status = _failure_artifact_report(
                requested,
                fallback_path=task_artifact_path,
                resolver=resolver,
            )
            items.append(
                GenerationItemResult(
                    unit_id=unit_id,
                    artifact_key=artifact_key,
                    artifact_path=artifact_path,
                    task_id=task["task_id"],
                    provider_checkpoint=provider_checkpoint_from_task(task),
                    state=GenerationItemState.FAILED,
                    task_state=(
                        GenerationTaskState.SUCCEEDED
                        if status == "succeeded"
                        else GenerationTaskState.CANCELLED
                        if status == "cancelled"
                        else GenerationTaskState.FAILED
                    ),
                    artifact_status=artifact_status,
                    problem=(
                        GenerationProblem.model_validate(unit_result["problem"])
                        if unit_result.get("problem")
                        else dependency_failure_problem(
                            problem_from_task_failure(task.get("error_message"), cancelled=status == "cancelled"),
                            requested.depends_on,
                        )
                    ),
                    warnings=generation_warnings_from_result(task_result),
                )
            )
    succeeded = [item.unit_id for item in items if item.state is GenerationItemState.SUCCEEDED]
    failed = [item.unit_id for item in items if item.state is GenerationItemState.FAILED]
    blocked_ids = [item.unit_id for item in items if item.state is GenerationItemState.BLOCKED]
    return GenerationBatchResult(
        operation=operation,
        selection=snapshot.selection,
        requested=[item.unit_id for item in items],
        succeeded=succeeded,
        failed=failed,
        blocked=blocked_ids,
        skipped=snapshot.skipped,
        items=items,
    )


def _poll_after_seconds(tasks: list[dict[str, Any]], queue_depth: dict[str, int]) -> int:
    active = [task for task in tasks if task["status"] not in TERMINAL_TASK_STATUSES]
    bases = {"video": 10, "reference_video": 10, "grid": 8, "tts": 4}
    base = max((bases.get(str(task["task_type"]), 3) for task in active), default=3)
    depth = max((queue_depth.get(str(task["task_type"]), 0) for task in active), default=0)
    return min(30, base + depth // 5)


def _primary_task_and_problem(
    snapshot: GenerationBatchRequestSnapshot,
    tasks: Mapping[str, dict[str, Any]],
    terminal: GenerationBatchResult,
) -> tuple[dict[str, Any] | None, GenerationProblem | None]:
    first_unit = snapshot.requested[0].unit_id if snapshot.requested else None
    task = tasks.get(first_unit) if first_unit is not None else None
    first_problem = next((item.problem for item in terminal.items if item.problem is not None), None)
    return task, first_problem


def _build_terminal_payload(
    *,
    project_name: str,
    operation: str,
    snapshot: GenerationBatchRequestSnapshot,
    tasks: Mapping[str, dict[str, Any]],
    terminal: GenerationBatchResult,
) -> GenerationBatchTerminalPayload:
    # generate_* 仅解码升级前留存的批次与回执。
    if operation in ("write_script", "redo_script", "generate_episode_script", "generate_script_plan"):
        task, problem = _primary_task_and_problem(snapshot, tasks, terminal)
        if task is None or task.get("status") != "succeeded":
            status: Literal["complete", "partial", "failed", "cancelled"] = (
                "cancelled" if task is not None and task.get("status") == "cancelled" else "failed"
            )
            return ScriptAuthoringTerminalPayload(
                operation=operation,
                ok=False,
                status=status,
                problem=problem,
            )
        result = task.get("result") or {}
        raw_outcome = result.get("outcome")
        outcome: Literal["complete", "partial"] | None = raw_outcome if raw_outcome in ("complete", "partial") else None
        status = "partial" if outcome == "partial" else "complete"
        return ScriptAuthoringTerminalPayload(
            operation=operation,
            ok=status == "complete",
            status=status,
            message=result.get("message") if isinstance(result.get("message"), str) else None,
            outcome=outcome,
            written_ids=[str(item) for item in (result.get("written_ids") or [])],
            failed_units=[dict(item) for item in (result.get("failed_units") or []) if isinstance(item, Mapping)],
            warnings=[dict(item) for item in (result.get("warnings") or []) if isinstance(item, Mapping)],
            new_assets=[dict(item) for item in (result.get("new_assets") or []) if isinstance(item, Mapping)],
            blocking_issues=[dict(item) for item in (result.get("blocking_issues") or []) if isinstance(item, Mapping)],
            no_pending_authoring=bool(result.get("no_pending_authoring", False)),
            problem=problem,
        )

    if operation == "plan_episodes":
        task, problem = _primary_task_and_problem(snapshot, tasks, terminal)
        if task is None or task.get("status") != "succeeded":
            return EpisodePlanningTerminalPayload(ok=False, problem=problem)
        result = task.get("result") or {}
        total_planned = result.get("total_planned", result.get("total"))
        source_exhausted = result.get("source_exhausted", result.get("complete"))
        return EpisodePlanningTerminalPayload(
            ok=True,
            message=result.get("message") if isinstance(result.get("message"), str) else None,
            episodes=[dict(item) for item in (result.get("episodes") or []) if isinstance(item, Mapping)],
            cursor=dict(result["cursor"]) if isinstance(result.get("cursor"), Mapping) else None,
            source_exhausted=bool(source_exhausted),
            total_planned=int(total_planned or 0),
            ledger_stats=dict(result["ledger_stats"]) if isinstance(result.get("ledger_stats"), Mapping) else None,
        )

    if operation == "render_final_cut":
        task, problem = _primary_task_and_problem(snapshot, tasks, terminal)
        if task is None or task.get("status") != "succeeded":
            return FinalCutTerminalPayload(ok=False, problem=problem)
        result = task.get("result") or {}
        final_cut = dict(result["final_cut"]) if isinstance(result.get("final_cut"), Mapping) else None
        download_url: str | None = None
        if final_cut is not None:
            artifact_path = final_cut.get("artifact_path")
            version = final_cut.get("version")
            if isinstance(artifact_path, str) and artifact_path and type(version) is int and version >= 1:
                download_url = final_cut_download_url(project_name, artifact_path, version)
        return FinalCutTerminalPayload(ok=final_cut is not None, final_cut=final_cut, download_url=download_url)

    if operation == "export_jianying_draft":
        task, problem = _primary_task_and_problem(snapshot, tasks, terminal)
        if task is None or task.get("status") != "succeeded":
            return JianyingDraftTerminalPayload(ok=False, problem=problem)
        result = task.get("result") or {}
        draft = dict(result["jianying_draft"]) if isinstance(result.get("jianying_draft"), Mapping) else None
        return JianyingDraftTerminalPayload(ok=draft is not None, jianying_draft=draft)

    return MediaBatchTerminalPayload(
        operation=operation,
        ok=terminal.ok,
        generation_result=terminal,
    )


def _public_blocked_item(item: GenerationItemResult) -> GenerationItemResult:
    # 文件系统诊断可能含宿主机路径。成员和终态结果共用同一份可公开的问题说明。
    problem = item.problem
    if problem is None or problem.code != GenerationProblemCode.ARTIFACT_STATE_UNAVAILABLE:
        return item
    public_problem = problem.model_copy(update={"detail": translate_default(problem.code)})
    return item.model_copy(update={"problem": public_problem})


def build_generation_batch_read_model(
    batch: dict[str, Any],
    memberships: list[dict[str, Any]],
    queue_depth: dict[str, int],
    resolver: ArtifactCurrencyResolver | None = None,
) -> GenerationBatchReadModel:
    snapshot = GenerationBatchRequestSnapshot.model_validate(batch["requested"])
    blocked_entries = [GenerationBatchBlockedItem.model_validate(item) for item in batch["blocked"]]
    validate_blocked_items(snapshot, blocked_entries)
    blocked_snapshots = {entry.item.unit_id: entry for entry in blocked_entries}
    blocked = {unit_id: _public_blocked_item(entry.item) for unit_id, entry in blocked_snapshots.items()}
    by_unit: dict[str, list[dict[str, Any]]] = {}
    for item in memberships:
        by_unit.setdefault(item["unit_id"], []).append(item)
    for group in by_unit.values():
        group.sort(key=lambda item: item.get("candidate_index") or 0)
    tasks = {key: next((t for t in group if t["status"] == "succeeded"), group[0]) for key, group in by_unit.items()}
    raw_state = batch.get("submission_state", "submitted")
    submission_state: GenerationBatchSubmissionState = "submitting" if raw_state == "submitting" else "submitted"
    is_submitting = submission_state == "submitting"

    members: list[GenerationBatchMember] = []
    for requested, task in ((r, t) for r in snapshot.requested for t in by_unit.get(r.unit_id, [None])):
        unit_id = requested.unit_id
        if entry := blocked_snapshots.get(unit_id):
            members.append(
                GenerationBatchMember(
                    unit_id=unit_id,
                    status="blocked",
                    receipt="blocked",
                    problem=blocked[unit_id].problem,
                    admission=entry.admission,
                )
            )
            continue
        if task is None:
            if is_submitting:
                members.append(
                    GenerationBatchMember(
                        unit_id=unit_id,
                        status="queued",
                        admission=requested.admission,
                    )
                )
            else:
                members.append(
                    GenerationBatchMember(
                        unit_id=unit_id,
                        status="failed",
                        problem=(problem := _not_queued_problem(requested, snapshot, tasks)),
                        receipt="conflict" if problem.code == GenerationProblemCode.ACTIVE_TASK_CONFLICT else "failed",
                        admission=requested.admission,
                    )
                )
            continue
        authoring = (task.get("result") or {}) if task["task_type"] == "text_episode_script" else {}
        # 导出完成后按已登记的时间线定位，不从产物名或当前选中集反推。
        target = None
        if task.get("media_type") == "render" and requested.artifact_key:
            episode, timeline, *_ = ArtifactKey.decode(requested.artifact_key).components
            target = TimelineTarget(
                episode_id=int(episode), timeline_id=str(timeline), version=(task.get("payload") or {}).get("revision")
            )
        members.append(
            GenerationBatchMember(
                unit_id=unit_id,
                task_id=task["task_id"],
                task_type=task["task_type"],
                status=task["status"],
                receipt="existing" if task["deduped"] else "submitted",
                task={
                    key: task[key]
                    for key in (
                        "task_id",
                        "batch_id",
                        "scope_kind",
                        "candidate_index",
                        "candidate_group_id",
                        "project_name",
                        "task_type",
                        "media_type",
                        "resource_id",
                        "resource_type",
                        "script_file",
                        "status",
                        "source",
                        "queued_at",
                        "updated_at",
                        "origin_window_id",
                    )
                    if key in task
                }
                | ({"target": target.model_dump(mode="json")} if target else {}),
                deduped=bool(task["deduped"]),
                outcome=authoring.get("outcome"),
                written_ids=authoring.get("written_ids"),
                failed_units=authoring.get("failed_units"),
                admission=requested.admission,
            )
        )

    counted = Counter(member.status for member in members)
    counts = GenerationBatchCounts(
        **{status: counted[status] for status in GenerationBatchMemberStatus.__args__},
        total=len(members),
    )
    done = (not is_submitting) and all(
        member.status in TERMINAL_TASK_STATUSES or member.status == "blocked" for member in members
    )
    terminal = _terminal_result(batch["operation"], snapshot, tasks, blocked, resolver) if done else None
    terminal_payload = (
        _build_terminal_payload(
            project_name=batch["project_name"],
            operation=batch["operation"],
            snapshot=snapshot,
            tasks=tasks,
            terminal=terminal,
        )
        if terminal is not None
        else None
    )
    return GenerationBatchReadModel(
        batch_id=batch["batch_id"],
        project=batch["project_name"],
        scope_kind="project" if batch["project_name"] else "global",
        operation=batch["operation"],
        created_at=batch["created_at"],
        submission_state=submission_state,
        members=members,
        skipped=snapshot.skipped,
        counts=counts,
        done=done,
        poll_after_seconds=None if done else _poll_after_seconds(memberships, queue_depth),
        generation_result=terminal,
        terminal_payload=terminal_payload,
    )


__all__ = [
    "EpisodePlanningTerminalPayload",
    "FinalCutTerminalPayload",
    "GenerationBatchBlockedItem",
    "GenerationBatchCancelResult",
    "GenerationBatchReadModel",
    "GenerationBatchRequestSnapshot",
    "GenerationBatchRequestedItem",
    "GenerationBatchSubmissionState",
    "GenerationBatchTerminalPayload",
    "JianyingDraftTerminalPayload",
    "MediaBatchTerminalPayload",
    "ScriptAuthoringTerminalPayload",
    "build_generation_batch_admission",
    "build_generation_batch_read_model",
    "validate_blocked_items",
]
