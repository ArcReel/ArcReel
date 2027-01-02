"""Shared per-ID selection and result contract for every generation entry point.

Web and Agent adapters consume this module unchanged; it owns three things that
must not be re-derived per entry point:

* **Selection** — an explicit ID set or missing-only. Missing-only reads the
  Artifact Manifest and selects only ``missing``. ``stale`` stays usable, is
  reused rather than regenerated, and never blocks export; ``blocked`` fails
  loud as its own reported gap instead of triggering paid regeneration.
* **Result identity** — ``requested = succeeded ∪ failed ∪ blocked`` with the
  three sets mutually exclusive. Reused units are reported separately as
  ``skipped`` and are deliberately outside ``requested``.
* **Per-item problems** — a stable code, the artifact/unit ID, an
  agent-readable detail and a closed next action. No consumer parses free text
  to decide whether to retry.

Three status axes are reported separately and never collapsed: the queue task
state, the provider submission checkpoint, and the artifact's current/stale
standing. A succeeded task does not imply the artifact matches the current
basis.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    ArtifactBlocker,
    ArtifactKey,
    ArtifactManifestError,
    ArtifactStatus,
)
from lib.generation.task_failure import (
    CASCADE_FAILURE_CODE,
    PROVIDER_ASSET_FAILURE_CODES,
    encode_failure,
    parse_failure,
)
from lib.i18n import _ as translate_default
from lib.infra.logging_utils import redact_provider_text, sanitize_diagnostic_payload
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    RETRY_MIGRATION_ACTION,
    MigrationFailureRecord,
)

if TYPE_CHECKING:
    from lib.generation.generation_queue_client import BatchTaskResult


class GenerationSelectionMode(StrEnum):
    """How the caller chose the target set for one generation request."""

    EXPLICIT = "explicit"
    MISSING_ONLY = "missing_only"


class GenerationItemState(StrEnum):
    """The exclusive per-ID outcome of one generation request."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"


class GenerationTaskState(StrEnum):
    """Queue-side task state, reported independently of the artifact standing."""

    NOT_QUEUED = "not_queued"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    """Wait was cut short (timeout / worker offline) while the task row was still
    non-terminal on the queue side. Distinct from ``FAILED``: no provider verdict
    landed, so blind retry risks a duplicate paid submission over one that may
    still complete."""


class GenerationProblemCode(StrEnum):
    """Stable problem codes owned by this contract.

    Execution failures carry their own registered code from the persisted task
    failure envelope instead; these cover the gaps this contract itself
    detects.
    """

    PROJECT_MIGRATION_FAILED = MIGRATION_FAILURE_CODE
    """The project's schema migration (artifact backfill included) did not finish.
    Nothing on this project can be generated until it is repaired and retried."""
    UNIT_NOT_FOUND = "generation_unit_not_found"
    UNIT_INPUT_UNUSABLE = "generation_unit_input_unusable"
    UNIT_REQUEST_INVALID = "generation_unit_request_invalid"
    ARTIFACT_STATE_UNAVAILABLE = "generation_artifact_state_unavailable"
    ENQUEUE_FAILED = "generation_enqueue_failed"
    ENQUEUE_INTERRUPTED = "generation_enqueue_interrupted"
    """The sequential enqueue stopped before this target got its own task. The
    tasks already created are complete, admitted, paid-for units and keep
    running; only the targets carrying this code still need queueing, and a
    missing-only sweep picks up exactly those."""
    ACTIVE_TASK_CONFLICT = "generation_active_task_conflict"
    DEPENDENCY_FAILED = "generation_dependency_failed"
    """This unit waited on another member of the same batch whose task did not
    succeed, so it was never submitted to the provider and nothing was billed.
    ``params.dependency`` names that member; generating it first is the next step."""
    BATCH_ADMISSION_WITHHELD = "generation_batch_admission_withheld"
    """This unit itself passed admission, but a sibling in the same batch did
    not. Batch video generation is all-or-nothing before any task is created, so
    the whole target set is reported as blocked rather than half-submitted."""
    TASK_FAILED = "generation_task_failed"
    TASK_CANCELLED = "generation_task_cancelled"
    TASK_INTERRUPTED = "generation_task_interrupted"
    POST_PROCESSING_FAILED = "generation_post_processing_failed"
    TARGET_DELETED = "generation_target_deleted"


class GenerationAction(StrEnum):
    """Closed next actions a consumer can dispatch without reading prose."""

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
    """产物已在供应商侧生成、只是没取回来：接续原任务取件，不重新提交、不再计费。"""
    RETRY_PROJECT_MIGRATION = RETRY_MIGRATION_ACTION
    """Fix the reported inputs, then rerun the project's migration chain."""
    NONE = "none"


_TASK_FAILURE_ACTIONS: dict[str, GenerationAction] = {
    "reasoning_effort_unsupported_with_allowed": GenerationAction.CONFIGURE_DEFAULT_MODEL,
    "reasoning_effort_unsupported_none": GenerationAction.CONFIGURE_DEFAULT_MODEL,
    "text_default_model_not_set": GenerationAction.CONFIGURE_DEFAULT_MODEL,
    "audio_default_model_not_set": GenerationAction.CONFIGURE_DEFAULT_MODEL,
    "image_default_model_not_set": GenerationAction.CONFIGURE_DEFAULT_MODEL,
    "video_default_model_not_set": GenerationAction.CONFIGURE_DEFAULT_MODEL,
    "internal_server_error": GenerationAction.RETRY,
    "needs_replan": GenerationAction.REPLAN_UNIT,
    "reference_duration_confirmation_required": GenerationAction.CONFIRM_REQUEST_DURATION,
    "reference_asset_missing": GenerationAction.GENERATE_DEPENDENCY,
    "shot_reference_missing": GenerationAction.FIX_INPUT,
    "shot_reference_cycle": GenerationAction.FIX_INPUT,
    "shot_reference_changed": GenerationAction.RETRY,
    "shot_reference_image_missing": GenerationAction.GENERATE_DEPENDENCY,
    "reference_asset_unregistered": GenerationAction.GENERATE_DEPENDENCY,
    "asset_original_missing": GenerationAction.FIX_INPUT,
    "script_prompt_pending": GenerationAction.FIX_INPUT,
    "asset_description_required": GenerationAction.FIX_INPUT,
    "derivative_description_required": GenerationAction.FIX_INPUT,
    "derivative_owner_sheet_missing": GenerationAction.GENERATE_DEPENDENCY,
    "reference_capability_unavailable": GenerationAction.CONFIGURE_PROVIDER,
    "reference_capability_changed": GenerationAction.CONFIGURE_PROVIDER,
    "reference_supported_durations_missing": GenerationAction.CONFIGURE_PROVIDER,
    "reference_supported_durations_invalid": GenerationAction.CONFIGURE_PROVIDER,
    "reference_supported_durations_incompatible": GenerationAction.CONFIGURE_PROVIDER,
    "video_audio_switch_not_supported": GenerationAction.CONFIGURE_PROVIDER,
    "video_capability_missing_i2v": GenerationAction.CONFIGURE_PROVIDER,
    "video_capability_missing_r2v": GenerationAction.CONFIGURE_PROVIDER,
    "file_not_found": GenerationAction.CONFIGURE_PROVIDER,
    "vertex_json_invalid": GenerationAction.CONFIGURE_PROVIDER,
    "vertex_json_missing_project_id": GenerationAction.CONFIGURE_PROVIDER,
    "video_capability_missing_t2v": GenerationAction.CONFIGURE_PROVIDER,
    "video_capability_reference_unavailable": GenerationAction.CONFIGURE_PROVIDER,
    "image_capability_missing_i2i": GenerationAction.CONFIGURE_PROVIDER,
    "image_capability_missing_t2i": GenerationAction.CONFIGURE_PROVIDER,
    "image_endpoint_mismatch_no_i2i": GenerationAction.CONFIGURE_PROVIDER,
    "image_endpoint_mismatch_no_t2i": GenerationAction.CONFIGURE_PROVIDER,
    "image_kling_api_key_required": GenerationAction.CONFIGURE_PROVIDER,
    "video_kling_api_key_required": GenerationAction.CONFIGURE_PROVIDER,
    "image_seedream_edits_unavailable": GenerationAction.CONFIGURE_PROVIDER,
    "provider_unsupported_media": GenerationAction.CONFIGURE_PROVIDER,
    "narration_tts_direction_unsupported": GenerationAction.FIX_INPUT,
    "narration_tts_voice_invalid": GenerationAction.FIX_INPUT,
    "narration_tts_voice_required": GenerationAction.FIX_INPUT,
    "narration_tts_speed_invalid": GenerationAction.FIX_INPUT,
    "narration_tts_speed_out_of_range": GenerationAction.FIX_INPUT,
    "ark_agent_plan_tts_access_denied": GenerationAction.CONFIGURE_PROVIDER,
    "ark_agent_plan_tts_failed": GenerationAction.RETRY,
    "ark_agent_plan_tts_incomplete": GenerationAction.RETRY,
    "ark_agent_plan_tts_unreachable": GenerationAction.RETRY,
    "model_not_in_provider_catalog": GenerationAction.CONFIGURE_PROVIDER,
    "model_not_selected": GenerationAction.CONFIGURE_PROVIDER,
    "model_discontinued": GenerationAction.CONFIGURE_PROVIDER,
    "provider_rejected": GenerationAction.FIX_INPUT,
    "image_output_missing": GenerationAction.FIX_INPUT,
    "image_output_format_unsupported": GenerationAction.CONFIGURE_PROVIDER,
    "image_task_expired": GenerationAction.RETRY,
    "declarative_template_render_failed": GenerationAction.CONFIGURE_PROVIDER,
    "declarative_response_extract_failed": GenerationAction.CONFIGURE_PROVIDER,
    "declarative_image_save_failed": GenerationAction.RETRY,
    "comfyui_reference_audio_invalid": GenerationAction.CONFIGURE_PROVIDER,
    "comfyui_aspect_ratio_unmapped": GenerationAction.CONFIGURE_PROVIDER,
    "comfyui_image_drop_unsupported": GenerationAction.CONFIGURE_PROVIDER,
    "comfyui_upload_failed": GenerationAction.RETRY,
    "comfyui_job_lost": GenerationAction.RETRY,
    "comfyui_interrupted": GenerationAction.RETRY,
    "comfyui_node_errors": GenerationAction.CONFIGURE_PROVIDER,
    "comfyui_execution_error": GenerationAction.CONFIGURE_PROVIDER,
    "comfyui_output_missing": GenerationAction.CONFIGURE_PROVIDER,
    "comfyui_output_type_mismatch": GenerationAction.CONFIGURE_PROVIDER,
    "comfyui_output_container_mismatch": GenerationAction.CONFIGURE_PROVIDER,
    "artifact_download_failed": GenerationAction.RETRY_ARTIFACT_DOWNLOAD,
    "execution_identity_unrecoverable": GenerationAction.RETRY,
    "script_edit_error": GenerationAction.FIX_INPUT,
    "script_edit_items_not_list": GenerationAction.FIX_INPUT,
    "script_edit_unit_lists_invalid": GenerationAction.FIX_INPUT,
    "script_edit_generated_assets_invalid": GenerationAction.FIX_INPUT,
    "image_dashscope_4k_t2i_only": GenerationAction.CONFIGURE_PROVIDER,
    "video_draft_unsupported": GenerationAction.FIX_INPUT,
    "video_draft_resolution_unsupported": GenerationAction.FIX_INPUT,
    "video_supported_durations_missing": GenerationAction.CONFIGURE_PROVIDER,
    "video_supported_durations_invalid": GenerationAction.CONFIGURE_PROVIDER,
    "video_supported_durations_incompatible": GenerationAction.CONFIGURE_PROVIDER,
    "video_capability_unavailable": GenerationAction.CONFIGURE_PROVIDER,
    "video_last_frame_requires_pro": GenerationAction.CONFIGURE_PROVIDER,
    "video_first_frame_unsupported": GenerationAction.CONFIGURE_PROVIDER,
    "video_last_frame_unsupported": GenerationAction.CONFIGURE_PROVIDER,
    "video_reference_images_unsupported": GenerationAction.CONFIGURE_PROVIDER,
    "video_reference_images_with_frames_unsupported": GenerationAction.CONFIGURE_PROVIDER,
    "video_reference_audio_unsupported": GenerationAction.CONFIGURE_PROVIDER,
    "video_reference_route_audio_unsupported": GenerationAction.CONFIGURE_PROVIDER,
    "ref_payload_floor_exceeded": GenerationAction.FIX_INPUT,
    "video_duration_invalid": GenerationAction.FIX_INPUT,
    "video_duration_not_supported": GenerationAction.FIX_INPUT,
    "video_duration_end_frame_not_supported": GenerationAction.FIX_INPUT,
    "video_end_frame_durations_incompatible": GenerationAction.FIX_INPUT,
    "video_end_image_requires_start_image": GenerationAction.FIX_INPUT,
    "prompt_text_empty": GenerationAction.FIX_INPUT,
    "video_prompt_too_long": GenerationAction.FIX_INPUT,
    "video_weighted_prompt_too_long": GenerationAction.FIX_INPUT,
    "video_aspect_ratio_not_supported": GenerationAction.FIX_INPUT,
    "image_aspect_ratio_not_supported": GenerationAction.FIX_INPUT,
    "image_prompt_too_long": GenerationAction.FIX_INPUT,
    "image_seed_out_of_range": GenerationAction.FIX_INPUT,
    "image_resolution_not_supported": GenerationAction.FIX_INPUT,
    "video_resolution_not_supported": GenerationAction.FIX_INPUT,
    "video_reference_resolution_unsupported": GenerationAction.FIX_INPUT,
    "image_reference_image_aspect_ratio_out_of_range": GenerationAction.FIX_INPUT,
    "image_reference_image_format_unsupported": GenerationAction.FIX_INPUT,
    "image_reference_images_exceeded": GenerationAction.FIX_INPUT,
    "image_reference_images_insufficient": GenerationAction.FIX_INPUT,
    "image_reference_images_total_size_exceeded": GenerationAction.FIX_INPUT,
    "image_reference_image_size_exceeded": GenerationAction.FIX_INPUT,
    "image_reference_image_too_small": GenerationAction.FIX_INPUT,
    "video_reference_image_dimensions_exceeded": GenerationAction.FIX_INPUT,
    "video_reference_images_exceeded": GenerationAction.FIX_INPUT,
    "video_image_constraints_invalid": GenerationAction.FIX_INPUT,
    "video_start_image_dimensions_exceeded": GenerationAction.FIX_INPUT,
    "video_start_image_format_unsupported": GenerationAction.FIX_INPUT,
    "video_start_image_too_large": GenerationAction.FIX_INPUT,
    "audio_duration_out_of_range": GenerationAction.FIX_INPUT,
    "upload_too_large": GenerationAction.FIX_INPUT,
    "video_reference_audio_duration_exceeded": GenerationAction.FIX_INPUT,
    "video_reference_audio_exceeded": GenerationAction.FIX_INPUT,
    "video_reference_audio_format_unsupported": GenerationAction.FIX_INPUT,
    "video_reference_audio_slots_insufficient": GenerationAction.FIX_INPUT,
    "cascade_blocked_dependency": GenerationAction.GENERATE_DEPENDENCY,
    "image_reference_images_unreadable": GenerationAction.GENERATE_DEPENDENCY,
    "video_start_image_unreadable": GenerationAction.GENERATE_DEPENDENCY,
    "video_end_image_unreadable": GenerationAction.GENERATE_DEPENDENCY,
    "video_reference_images_required": GenerationAction.GENERATE_DEPENDENCY,
    "video_reference_images_unreadable": GenerationAction.GENERATE_DEPENDENCY,
    "video_reference_audio_unreadable": GenerationAction.GENERATE_DEPENDENCY,
    **dict.fromkeys(PROVIDER_ASSET_FAILURE_CODES, GenerationAction.FIX_INPUT),
    "external_image_supply_unavailable": GenerationAction.CONFIGURE_PROVIDER,
    "object_storage_relocating": GenerationAction.CONFIGURE_PROVIDER,
    "project_deleted_during_task": GenerationAction.NONE,
    "dispatch_provider_requeue_failed": GenerationAction.RETRY,
    "restart_lost_image": GenerationAction.RETRY,
    "restart_lost_audio": GenerationAction.RETRY,
    "legacy_text_task_retired": GenerationAction.FIX_INPUT,
    "restart_lost_text": GenerationAction.RETRY,
    "text_wait_timeout": GenerationAction.RETRY,
    "submit_ambiguous": GenerationAction.NONE,
    "submit_gateway_ambiguous": GenerationAction.NONE,
    "restart_lost_render": GenerationAction.RETRY,
    "restart_lost_no_job_id": GenerationAction.RETRY,
    "restart_lost_resume_no_job_id": GenerationAction.RETRY,
    "restart_lost_checkpoint_no_job_id": GenerationAction.RETRY,
    "resume_unsupported_provider": GenerationAction.RETRY,
    "resume_unsupported_capacity_zero": GenerationAction.RETRY,
    "resume_unsupported_detail": GenerationAction.RETRY,
    "resume_expired_detail": GenerationAction.RETRY,
    "resume_endpoint_changed_detail": GenerationAction.RETRY,
}


class GenerationProblem(BaseModel):
    """A machine-readable blocker: stable code, detail, and a closed action."""

    model_config = ConfigDict(extra="forbid")

    code: str
    detail: str
    action: GenerationAction
    params: dict[str, Any] = Field(default_factory=dict)


_PERSISTED_GENERATION_PROBLEM_PREFIX = "generation_problem:"


def encode_generation_problem(problem: GenerationProblem) -> str:
    """Persist a typed generation problem without losing its action or params."""

    safe = problem.model_copy(
        update={
            "detail": redact_provider_text(problem.detail),
            "params": sanitize_diagnostic_payload(problem.params, redact_text=redact_provider_text),
        }
    )
    return _PERSISTED_GENERATION_PROBLEM_PREFIX + safe.model_dump_json()


class QueuedGenerationError(RuntimeError):
    def __init__(self, problem: GenerationProblem):
        super().__init__(encode_generation_problem(problem))
        self.code = problem.code


def decode_generation_problem(error_message: str | None) -> GenerationProblem | None:
    """Read a persisted generation problem; raw or malformed failures return None."""
    if not error_message or not error_message.startswith(_PERSISTED_GENERATION_PROBLEM_PREFIX):
        return None
    try:
        return GenerationProblem.model_validate_json(error_message.removeprefix(_PERSISTED_GENERATION_PROBLEM_PREFIX))
    except ValueError:
        return None


def redact_task_failure_message(message: str) -> str:
    """按任务原有编码清洗历史记录，保留供界面和 Agent 读取的字段。"""
    if problem := decode_generation_problem(message):
        return encode_generation_problem(problem)
    parsed = parse_failure(message)
    if parsed is None:
        return redact_provider_text(message)
    code, params = parsed
    if code == CASCADE_FAILURE_CODE and isinstance(reason := params.get("reason"), str):
        params["reason"] = redact_task_failure_message(reason)
    try:
        return encode_failure(code, **params)
    except RecursionError:
        # 旧任务的参数可能深到能被 JSON 解码，却无法递归清洗。保留翻译占位符所需的键。
        return encode_failure(code, **dict.fromkeys(params, "…"))


def migration_problem(record: MigrationFailureRecord) -> GenerationProblem:
    """The single blocking problem every consumer reports for a broken project.

    ``detail`` is the recorded migration failure message (project-relative paths), so the user
    reads the same sentence in the project banner, in the production plan and in
    any refused generation call. ``params`` carries the structured locations the
    agent needs to navigate straight to the offending episode or file.
    """

    return GenerationProblem(
        code=GenerationProblemCode.PROJECT_MIGRATION_FAILED,
        detail=record.reason,
        action=GenerationAction.RETRY_PROJECT_MIGRATION,
        params={
            "schema_version": record.schema_version,
            "failed_at": record.failed_at,
            "details": [detail.model_dump(mode="json") for detail in record.details],
        },
    )


class ProviderCheckpoint(BaseModel):
    """Provider submission facts, reported apart from task and artifact state."""

    model_config = ConfigDict(extra="forbid")

    submitted: bool
    provider_id: str | None = None
    provider_job_id: str | None = None


_TRANSLATE_RESERVED_PARAMS = frozenset({"key", "locale"})


class GenerationWarning(BaseModel):
    """One non-blocking notice the worker attached to a succeeded task.

    Mirrors the ``{key, params}`` entries of a task row's ``result.warnings`` (the
    same channel the task API renders for the UI), so a consumer reads one shape
    across every entry point. ``key`` is an i18n key; ``params`` fill its text.
    A constructed warning is always renderable: ``params`` never shadows a
    translate argument, so consumers expand it without guarding the call.
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _params_are_expandable(self) -> Self:
        shadowed = sorted(_TRANSLATE_RESERVED_PARAMS & self.params.keys())
        if shadowed:
            raise ValueError(f"warning params must not shadow translate arguments: {shadowed}")
        return self


class GenerationItemResult(BaseModel):
    """One requested ID's outcome across all three status axes."""

    model_config = ConfigDict(extra="forbid")

    unit_id: str
    state: GenerationItemState
    artifact_key: str | None = None
    artifact_path: str | None = None
    task_id: str | None = None
    task_state: GenerationTaskState = GenerationTaskState.NOT_QUEUED
    artifact_status: ArtifactStatus | None = None
    provider_checkpoint: ProviderCheckpoint | None = None
    problem: GenerationProblem | None = None
    warnings: list[GenerationWarning] = Field(default_factory=list)
    """Non-blocking notices recorded by the worker. Orthogonal to ``state``: an item carries whatever the task
    recorded whether it succeeded or failed afterwards, and they never change
    ``state`` themselves."""

    @model_validator(mode="after")
    def _problem_matches_state(self) -> Self:
        if self.state is GenerationItemState.SUCCEEDED:
            if self.problem is not None:
                raise ValueError("a succeeded item must not carry a problem")
        elif self.problem is None:
            raise ValueError(f"a {self.state.value} item must carry a problem")
        return self


class GenerationSkippedItem(BaseModel):
    """A unit left untouched because its artifact is reusable or its gap closed.

    Skipped units are deliberately outside ``requested``: reporting a reused
    ``stale`` artifact here is what keeps missing-only from regenerating it.
    """

    model_config = ConfigDict(extra="forbid")

    unit_id: str
    artifact_key: str | None = None
    artifact_path: str | None = None
    artifact_status: ArtifactStatus | None = None
    reason: Literal["no_longer_missing"] | None = Field(default=None, exclude_if=lambda value: value is None)


class GenerationBatchResult(BaseModel):
    """Shared response model serialized unchanged by REST and MCP adapters."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    operation: str
    selection: GenerationSelectionMode
    requested: list[str]
    succeeded: list[str]
    failed: list[str]
    blocked: list[str]
    skipped: list[GenerationSkippedItem] = Field(default_factory=list)
    items: list[GenerationItemResult] = Field(default_factory=list)

    @model_validator(mode="after")
    def _sets_are_exhaustive_and_exclusive(self) -> Self:
        buckets = {
            GenerationItemState.SUCCEEDED: self.succeeded,
            GenerationItemState.FAILED: self.failed,
            GenerationItemState.BLOCKED: self.blocked,
        }
        for state, ids in buckets.items():
            if len(set(ids)) != len(ids):
                raise ValueError(f"duplicate ids in {state.value}")
        union: list[str] = [*self.succeeded, *self.failed, *self.blocked]
        if len(set(union)) != len(union):
            raise ValueError("succeeded / failed / blocked must be mutually exclusive")
        if sorted(union) != sorted(set(self.requested)) or len(set(self.requested)) != len(self.requested):
            raise ValueError("requested must equal succeeded ∪ failed ∪ blocked without duplicates")
        item_ids = [item.unit_id for item in self.items]
        if sorted(item_ids) != sorted(self.requested):
            raise ValueError("items must cover exactly the requested ids")
        for item in self.items:
            if item.unit_id not in buckets[item.state]:
                raise ValueError(f"item {item.unit_id} state does not match its bucket")
        skipped_ids = [entry.unit_id for entry in self.skipped]
        if len(set(skipped_ids)) != len(skipped_ids):
            raise ValueError("duplicate ids in skipped")
        if set(skipped_ids) & set(self.requested):
            raise ValueError("skipped ids must not appear in requested")
        return self

    @property
    def ok(self) -> bool:
        return not self.failed and not self.blocked


@dataclass(frozen=True, slots=True)
class GenerationCandidate:
    """One addressable generation unit and the formal artifact it would write."""

    unit_id: str
    artifact_key: ArtifactKey | None = None
    artifact_path: str | None = None


@dataclass(frozen=True, slots=True)
class GenerationTargetState:
    """A candidate paired with its observed artifact standing."""

    candidate: GenerationCandidate
    status: ArtifactStatus | None = None
    blocker: ArtifactBlocker | None = None
    prior_artifact_key: ArtifactKey | None = None
    prior_artifact_path: str | None = None
    prior_artifact_status: ArtifactStatus | None = None

    @property
    def unit_id(self) -> str:
        return self.candidate.unit_id

    @property
    def artifact_key(self) -> ArtifactKey | None:
        return self.candidate.artifact_key

    @property
    def artifact_path(self) -> str | None:
        return self.candidate.artifact_path


@dataclass(frozen=True, slots=True)
class GenerationSelection:
    """The resolved target set for one request."""

    mode: GenerationSelectionMode
    targets: tuple[GenerationTargetState, ...] = ()
    skipped: tuple[GenerationTargetState, ...] = ()
    unavailable: tuple[GenerationTargetState, ...] = ()
    unmatched_ids: tuple[str, ...] = ()

    @property
    def target_ids(self) -> tuple[str, ...]:
        return tuple(target.unit_id for target in self.targets)


def observe_artifact_status(
    *,
    resolver: ArtifactCurrencyResolver,
    key: ArtifactKey | None,
    artifact_path: object,
) -> tuple[ArtifactStatus | None, ArtifactBlocker | None]:
    """Report one artifact's standing without ever regenerating it.

    ``None`` means this artifact axis is not observable for the unit at hand —
    it is not a synonym for ``missing``.
    """

    if not isinstance(artifact_path, str) or not artifact_path:
        return ArtifactStatus.MISSING, None
    if key is None:
        return None, None
    try:
        comparison = resolver.compare(key, artifact_path=artifact_path)
    except (ArtifactManifestError, OSError, RuntimeError, TypeError, ValueError) as exc:
        return ArtifactStatus.BLOCKED, ArtifactBlocker(
            code="artifact_currency_unavailable",
            path=artifact_path,
            detail=str(exc),
        )
    return comparison.status, comparison.blocker


def artifact_is_reusable(state: GenerationTargetState) -> bool:
    """Decide whether missing-only leaves this unit alone.

    The Manifest comparison already rejects an artifact whose file is gone, so
    registration is the whole verdict — nothing re-derives it from the recorded
    path. ``stale`` counts as reusable: it stays viewable, exportable and
    explicitly selectable, and must never be silently re-paid for.
    """

    return state.status in {ArtifactStatus.CURRENT, ArtifactStatus.STALE}


def normalize_requested_ids(raw: object, *, field: str) -> list[str] | None:
    """Turn one entry point's raw ID argument into a selection intent.

    ``None`` (the argument was omitted) means missing-only. A non-empty
    sequence is an explicit selection, order-preserving and deduplicated. An
    explicitly empty collection is invalid — it is never read as "everything",
    because silently widening it to a full sweep is what buys media nobody
    asked for.
    """

    if raw is None:
        return None
    if not isinstance(raw, list | tuple):
        raise ValueError(f"{field} 必须是 ID 数组，收到: {raw!r}")
    ids = list(dict.fromkeys(str(value) for value in raw))
    if not ids:
        raise ValueError(f"{field} 不能为空数组：省略该参数表示只补缺失项")
    return ids


def select_generation_targets(
    *,
    candidates: Sequence[GenerationCandidate],
    requested_ids: Sequence[str] | None,
    resolver: ArtifactCurrencyResolver,
) -> GenerationSelection:
    """Resolve one request's targets from an explicit ID set or from ``missing``.

    ``requested_ids is None`` means missing-only; anything else is an explicit
    selection and must be non-empty — see :func:`normalize_requested_ids`, the
    single gate every entry point feeds this through.
    """

    states = (
        GenerationTargetState(candidate=candidate, status=status, blocker=blocker)
        for candidate in candidates
        for status, blocker in [
            observe_artifact_status(
                resolver=resolver,
                key=candidate.artifact_key,
                artifact_path=candidate.artifact_path,
            )
        ]
    )
    return select_observed_targets(states, requested_ids)


def select_observed_targets(
    states: Iterable[GenerationTargetState], requested_ids: Sequence[str] | None
) -> GenerationSelection:
    """Select targets without observing the same batch a second time."""
    if requested_ids is not None and not requested_ids:
        raise ValueError("显式 ID 集合不能为空：省略该参数表示只补缺失项")
    if requested_ids is not None:
        wanted = list(dict.fromkeys(str(value) for value in requested_ids))
        by_id = {state.unit_id: state for state in states if state.unit_id}
        return GenerationSelection(
            mode=GenerationSelectionMode.EXPLICIT,
            targets=tuple(by_id[unit_id] for unit_id in wanted if unit_id in by_id),
            unmatched_ids=tuple(unit_id for unit_id in wanted if unit_id not in by_id),
        )

    targets: list[GenerationTargetState] = []
    skipped: list[GenerationTargetState] = []
    unavailable: list[GenerationTargetState] = []
    for state in states:
        if not state.unit_id:
            continue
        if state.status is ArtifactStatus.BLOCKED:
            unavailable.append(state)
            continue
        if artifact_is_reusable(state):
            skipped.append(state)
            continue
        targets.append(state)
    return GenerationSelection(
        mode=GenerationSelectionMode.MISSING_ONLY,
        targets=tuple(targets),
        skipped=tuple(skipped),
        unavailable=tuple(unavailable),
    )


def problem_from_task_failure(
    error_message: str | None, *, cancelled: bool = False, interrupted: bool = False
) -> GenerationProblem:
    """Lift a persisted task failure into the contract's problem shape.

    A registered structured reason keeps its own stable code and parameters;
    anything else (raw provider text, legacy rows) falls back to the contract's
    own code with the redacted text as detail.
    """

    if error_message:
        error_message = redact_task_failure_message(error_message)
    if cancelled:
        return GenerationProblem(
            code=GenerationProblemCode.TASK_CANCELLED,
            detail=error_message or "task cancelled",
            action=GenerationAction.RETRY,
        )
    if interrupted:
        return GenerationProblem(
            code=GenerationProblemCode.TASK_INTERRUPTED,
            detail=error_message or "wait for task was interrupted before it reached a terminal state",
            action=GenerationAction.WAIT_FOR_TASK,
        )
    if persisted := decode_generation_problem(error_message):
        return persisted
    parsed = parse_failure(error_message)
    if parsed is None:
        return GenerationProblem(
            code=GenerationProblemCode.TASK_FAILED,
            detail=error_message or "task failed",
            action=GenerationAction.RETRY,
        )
    code, params = parsed
    action = _TASK_FAILURE_ACTIONS.get(code, GenerationAction.RETRY)
    if code == "provider_rejected" and type(params.get("status")) is int and params["status"] in (401, 403):
        action = GenerationAction.CONFIGURE_PROVIDER
    return GenerationProblem(
        code=code,
        detail=error_message or code,
        action=action,
        params=params,
    )


def dependency_failure_problem(
    problem: GenerationProblem, dependency: str | None, *, dependency_not_queued: bool = False
) -> GenerationProblem:
    """A failed unit's problem; one held back by a failed in-batch dependency says so.

    The queue marks such a unit failed without ever running it, so nothing was
    submitted to the provider and nothing was billed. Naming the dependency
    instead of the generic cascade keeps the next step pointed at the unit that
    actually failed.
    """

    if dependency is None or (problem.code != CASCADE_FAILURE_CODE and not dependency_not_queued):
        return problem
    return GenerationProblem(
        code=GenerationProblemCode.DEPENDENCY_FAILED,
        detail=f"batch dependency {dependency} did not succeed; this unit was not submitted",
        action=GenerationAction.GENERATE_DEPENDENCY,
        params={"dependency": dependency},
    )


def enqueue_problem(detail: str | None, *, interrupted: bool = False) -> GenerationProblem:
    """Report a target that never reached the queue, for Web and Agent alike.

    Nothing was created and nothing was billed, which is what separates this
    from an executed task the provider failed: the follow-up is to queue the
    target again, not to inspect a provider verdict. ``interrupted`` marks the
    targets left behind when the sequential enqueue stopped mid-batch — the
    tasks it already created keep running.
    """

    if interrupted:
        return GenerationProblem(
            code=GenerationProblemCode.ENQUEUE_INTERRUPTED,
            detail=detail or "batch enqueue was interrupted before this target was queued",
            action=GenerationAction.RETRY,
        )
    return GenerationProblem(
        code=GenerationProblemCode.ENQUEUE_FAILED,
        detail=detail or "enqueue failed",
        action=GenerationAction.RETRY,
    )


def artifact_state_problem(state: GenerationTargetState) -> GenerationProblem:
    """Report an unreadable artifact claim as its own gap.

    A damaged sidecar must never be silently treated as ``missing``: that would
    turn corruption into a paid regeneration.
    """

    blocker = state.blocker
    return GenerationProblem(
        code=GenerationProblemCode.ARTIFACT_STATE_UNAVAILABLE,
        detail=blocker.detail if blocker is not None else "artifact state is unavailable",
        action=GenerationAction.REPAIR_ARTIFACT_STATE,
        params={"blocker_code": blocker.code} if blocker is not None else {},
    )


def provider_checkpoint_from_task(task: Mapping[str, Any] | None) -> ProviderCheckpoint | None:
    """Report whether a provider submission exists for this task, if known."""

    if task is None:
        return None
    provider_job_id = task.get("provider_job_id")
    provider_id = task.get("provider_id")
    submitted = bool(provider_job_id)
    raw_checkpoint = task.get("execution_checkpoint_json")
    has_checkpoint = raw_checkpoint not in (None, "")
    if not submitted and provider_id is None and not has_checkpoint:
        return None
    return ProviderCheckpoint(
        submitted=submitted,
        provider_id=provider_id if isinstance(provider_id, str) else None,
        provider_job_id=provider_job_id if isinstance(provider_job_id, str) else None,
    )


class GenerationResultBuilder:
    """Accumulate per-ID outcomes and emit the validated batch contract."""

    def __init__(self, operation: str, selection: GenerationSelectionMode) -> None:
        self._operation = operation
        self._selection = selection
        self._items: list[GenerationItemResult] = []
        self._skipped: list[GenerationSkippedItem] = []
        self._seen: set[str] = set()

    @classmethod
    def from_selection(cls, operation: str, selection: GenerationSelection) -> Self:
        """Seed a builder with a selection's skipped, unmatched and blocked units."""

        builder = cls(operation, selection.mode)
        builder.absorb(selection)
        return builder

    @classmethod
    def from_preflight(cls, preflight: GenerationBatchResult) -> Self:
        """Seed a builder with a preflight's blocked and skipped units, to fold the
        executed outcomes of its targets in afterwards."""

        if preflight.succeeded or preflight.failed:
            raise ValueError("a preflight cannot contain executed outcomes")
        builder = cls(preflight.operation, preflight.selection)
        for skipped in preflight.skipped:
            builder._seen.add(skipped.unit_id)
            builder._skipped.append(skipped)
        for item in preflight.items:
            builder._record(item)
        return builder

    def absorb(self, selection: GenerationSelection) -> None:
        """Fold one selection's non-target units in, so a tool that resolves
        several selections (one per asset type) reports them in one contract."""

        for state in selection.skipped:
            self.skip(state)
        for state in selection.unavailable:
            self.block(
                state.unit_id,
                problem=artifact_state_problem(state),
                artifact_key=state.artifact_key,
                artifact_path=state.artifact_path,
                artifact_status=state.status,
            )
        for unit_id in selection.unmatched_ids:
            self.block(
                unit_id,
                problem=GenerationProblem(
                    code=GenerationProblemCode.UNIT_NOT_FOUND,
                    detail=f"unit {unit_id} does not exist in the current project",
                    action=GenerationAction.FIX_INPUT,
                ),
            )

    @property
    def recorded_ids(self) -> frozenset[str]:
        return frozenset(self._seen)

    def skip(self, state: GenerationTargetState) -> None:
        self.skip_unit(
            state.unit_id,
            artifact_key=state.artifact_key,
            artifact_path=state.artifact_path,
            artifact_status=state.status,
        )

    def skip_unit(
        self,
        unit_id: str,
        *,
        reason: Literal["no_longer_missing"] | None = None,
        artifact_key: ArtifactKey | None = None,
        artifact_path: str | None = None,
        artifact_status: ArtifactStatus | None = None,
    ) -> None:
        """Record a reusable artifact or a gap that closed before enqueue."""

        if unit_id in self._seen:
            raise ValueError(f"unit {unit_id} already recorded")
        self._seen.add(unit_id)
        self._skipped.append(
            GenerationSkippedItem(
                unit_id=unit_id,
                reason=reason,
                artifact_key=_encode_key(artifact_key),
                artifact_path=artifact_path,
                artifact_status=artifact_status,
            )
        )

    def succeed(
        self,
        unit_id: str,
        *,
        artifact_key: ArtifactKey | None = None,
        artifact_path: str | None = None,
        task_id: str | None = None,
        artifact_status: ArtifactStatus | None = None,
        provider_checkpoint: ProviderCheckpoint | None = None,
        warnings: Sequence[GenerationWarning] = (),
    ) -> None:
        self._record(
            GenerationItemResult(
                unit_id=unit_id,
                state=GenerationItemState.SUCCEEDED,
                artifact_key=_encode_key(artifact_key),
                artifact_path=artifact_path,
                task_id=task_id,
                task_state=GenerationTaskState.SUCCEEDED if task_id else GenerationTaskState.NOT_QUEUED,
                artifact_status=artifact_status,
                provider_checkpoint=provider_checkpoint,
                warnings=list(warnings),
            )
        )

    def fail(
        self,
        unit_id: str,
        *,
        problem: GenerationProblem,
        artifact_key: ArtifactKey | None = None,
        artifact_path: str | None = None,
        task_id: str | None = None,
        task_state: GenerationTaskState = GenerationTaskState.FAILED,
        artifact_status: ArtifactStatus | None = None,
        provider_checkpoint: ProviderCheckpoint | None = None,
        warnings: Sequence[GenerationWarning] = (),
    ) -> None:
        self._record(
            GenerationItemResult(
                unit_id=unit_id,
                state=GenerationItemState.FAILED,
                artifact_key=_encode_key(artifact_key),
                artifact_path=artifact_path,
                task_id=task_id,
                task_state=task_state,
                artifact_status=artifact_status,
                provider_checkpoint=provider_checkpoint,
                problem=problem,
                warnings=list(warnings),
            )
        )

    def block(
        self,
        unit_id: str,
        *,
        problem: GenerationProblem,
        artifact_key: ArtifactKey | None = None,
        artifact_path: str | None = None,
        artifact_status: ArtifactStatus | None = None,
    ) -> None:
        self._record(
            GenerationItemResult(
                unit_id=unit_id,
                state=GenerationItemState.BLOCKED,
                artifact_key=_encode_key(artifact_key),
                artifact_path=artifact_path,
                task_state=GenerationTaskState.NOT_QUEUED,
                artifact_status=artifact_status,
                problem=problem,
            )
        )

    def _record(self, item: GenerationItemResult) -> None:
        if item.unit_id in self._seen:
            raise ValueError(f"unit {item.unit_id} already recorded")
        self._seen.add(item.unit_id)
        self._items.append(item)

    def build(self) -> GenerationBatchResult:
        by_state: dict[GenerationItemState, list[str]] = {state: [] for state in GenerationItemState}
        for item in self._items:
            by_state[item.state].append(item.unit_id)
        return GenerationBatchResult(
            operation=self._operation,
            selection=self._selection,
            requested=[item.unit_id for item in self._items],
            succeeded=by_state[GenerationItemState.SUCCEEDED],
            failed=by_state[GenerationItemState.FAILED],
            blocked=by_state[GenerationItemState.BLOCKED],
            skipped=list(self._skipped),
            items=list(self._items),
        )


def generation_warnings_from_result(result: Mapping[str, Any] | None) -> list[GenerationWarning]:
    """Read the ``{key, params}`` warnings a worker stored in a task result.

    Warnings are advisory: entries of the wrong shape, and entries whose params
    cannot be expanded into a translate call, are skipped rather than failing the
    whole batch report, mirroring how the task API renders them.
    """
    raw = (result or {}).get("warnings")
    if not isinstance(raw, list):
        return []
    warnings: list[GenerationWarning] = []
    for entry in cast(list[Any], raw):
        if not isinstance(entry, Mapping):
            continue
        entry_map = cast(Mapping[str, Any], entry)
        key = entry_map.get("key")
        if not isinstance(key, str) or not key:
            continue
        params = entry_map.get("params")
        try:
            warnings.append(
                GenerationWarning(
                    key=key, params=dict(cast(Mapping[str, Any], params)) if isinstance(params, Mapping) else {}
                )
            )
        except ValidationError:
            continue
    return warnings


def record_batch_outcomes(
    builder: GenerationResultBuilder,
    *,
    successes: Iterable[BatchTaskResult],
    failures: Iterable[BatchTaskResult],
    states: Mapping[str, GenerationTargetState] | None = None,
    resolver: ArtifactCurrencyResolver | None = None,
    unit_id_of: Callable[[str], str] | None = None,
    fallback_path: Callable[[str], str] | None = None,
    dependencies: Mapping[str, str] | None = None,
) -> None:
    """Fold one queue batch into the per-ID contract, for every entry point.

    A succeeded task is re-observed against the Manifest: the artifact may
    already be stale if its unit was edited while the request was in flight,
    and that is reported on its own axis rather than downgrading the task
    result. ``unit_id_of`` maps a queue ``resource_id`` to this contract's unit
    ID where the two differ; ``fallback_path`` supplies the conventional
    relative path when the worker returned none. ``dependencies`` maps a unit
    to the in-batch unit it waited on, as recorded in the batch snapshot.
    """

    def _state(unit_id: str) -> GenerationTargetState:
        found = (states or {}).get(unit_id)
        return found or GenerationTargetState(candidate=GenerationCandidate(unit_id=unit_id))

    for br in successes:
        unit_id = unit_id_of(br.resource_id) if unit_id_of else br.resource_id
        state = _state(unit_id)
        rel = (br.result or {}).get("file_path") or (fallback_path(br.resource_id) if fallback_path else None)
        status, _blocker = (
            observe_artifact_status(resolver=resolver, key=state.artifact_key, artifact_path=rel)
            if resolver is not None
            else (None, None)
        )
        builder.succeed(
            unit_id,
            artifact_key=state.artifact_key,
            artifact_path=rel,
            task_id=br.task_id,
            artifact_status=status,
            provider_checkpoint=provider_checkpoint_from_task(br.task),
            warnings=generation_warnings_from_result(br.result),
        )
    failures = tuple(failures)
    not_queued_ids = {unit_id_of(br.resource_id) if unit_id_of else br.resource_id for br in failures if not br.task_id}
    for br in failures:
        unit_id = unit_id_of(br.resource_id) if unit_id_of else br.resource_id
        if br.status == "skipped":
            builder.skip_unit(unit_id, reason="no_longer_missing")
            continue
        state = _state(unit_id)
        if not br.task_id:
            task_state = GenerationTaskState.NOT_QUEUED
            dependency = (dependencies or {}).get(unit_id)
            problem = dependency_failure_problem(
                br.enqueue_problem or enqueue_problem(br.error, interrupted=br.enqueue_interrupted),
                dependency,
                dependency_not_queued=dependency in not_queued_ids,
            )
        else:
            if br.status == "cancelled":
                task_state = GenerationTaskState.CANCELLED
            elif br.status == "interrupted":
                task_state = GenerationTaskState.INTERRUPTED
            else:
                task_state = GenerationTaskState.FAILED
            problem = dependency_failure_problem(
                problem_from_task_failure(
                    br.error, cancelled=br.status == "cancelled", interrupted=br.status == "interrupted"
                ),
                (dependencies or {}).get(unit_id),
            )
        builder.fail(
            unit_id,
            problem=problem,
            artifact_key=state.artifact_key,
            artifact_path=state.artifact_path,
            task_id=br.task_id or None,
            task_state=task_state,
            artifact_status=state.status,
            provider_checkpoint=provider_checkpoint_from_task(br.task),
            warnings=generation_warnings_from_result(br.result),
        )


def _encode_key(key: ArtifactKey | None) -> str | None:
    return None if key is None else key.encode()


_STATE_MARKS: dict[GenerationItemState, str] = {
    GenerationItemState.SUCCEEDED: "✓",
    GenerationItemState.FAILED: "✗",
    GenerationItemState.BLOCKED: "⛔",
}

_ACTION_LABELS: dict[GenerationAction, str] = {
    GenerationAction.RETRY: "可重试",
    GenerationAction.FIX_INPUT: "需修正输入",
    GenerationAction.GENERATE_DEPENDENCY: "需先生成依赖",
    GenerationAction.WAIT_FOR_TASK: "等待进行中任务完成",
    GenerationAction.REPLAN_UNIT: "需重新规划内容",
    GenerationAction.CONFIRM_REQUEST_DURATION: "需确认时长档位",
    GenerationAction.CONFIGURE_PROVIDER: "需配置供应商",
    GenerationAction.CONFIGURE_DEFAULT_MODEL: "需设置默认模型",
    GenerationAction.REPAIR_ARTIFACT_STATE: "需修复产物状态",
    GenerationAction.RETRY_ARTIFACT_DOWNLOAD: "需重试下载，不必重新生成",
    GenerationAction.RETRY_PROJECT_MIGRATION: "需重试项目迁移",
    GenerationAction.NONE: "",
}

_ARTIFACT_STATUS_LABELS: dict[ArtifactStatus, str] = {
    ArtifactStatus.CURRENT: "与当前内容一致",
    ArtifactStatus.STALE: "比当前内容旧",
    ArtifactStatus.MISSING: "缺失",
    ArtifactStatus.BLOCKED: "不可用",
}

_OPERATION_LABELS: dict[str, str] = {
    "generate_assets": "资产图生成",
    "generate_storyboards": "分镜图生成",
    "generate_grid": "多宫格分镜生成",
    "generate_narration_audio": "旁白配音生成",
    "edit_images": "图片编辑",
    "generate_videos": "视频生成",
    "render_final_cut": "成片渲染",
    "export_jianying_draft": "剪映草稿导出",
}
_FALLBACK_OPERATION_LABEL = "生成"


def render_generation_result(
    result: GenerationBatchResult,
    *,
    log: Iterable[str] = (),
    translate: Callable[..., str] = translate_default,
) -> str:
    """Render the agent-facing text summary (product language).

    The text is a human-readable projection of the structured payload — it
    carries *no* raw enum values, Python class names, or tool names. Machine
    identifiers (``operation``, problem codes, actions, artifact statuses)
    live exclusively in the structured ``generation_result`` sibling field.
    Item warnings are rendered through ``translate`` (default locale) as their
    own indented lines under the item, whatever the item's state — a notice about
    the request still explains a task that failed in
    post-processing.
    """

    operation_label = _OPERATION_LABELS.get(result.operation, _FALLBACK_OPERATION_LABEL)
    header = (
        f"{operation_label}：成功 {len(result.succeeded)} 件、"
        f"失败 {len(result.failed)} 件、受阻 {len(result.blocked)} 件"
    )
    resolved = sum(entry.reason == "no_longer_missing" for entry in result.skipped)
    if reused := len(result.skipped) - resolved:
        header += f"、复用 {reused} 件"
    if resolved:
        header += f"、跳过 {resolved} 件"
    lines = [header, *log]
    for item in result.items:
        mark = _STATE_MARKS[item.state]
        line = f"  {mark} {item.unit_id}"
        if item.state is GenerationItemState.SUCCEEDED:
            if item.artifact_path:
                line += f" → {item.artifact_path}"
            if item.artifact_status is ArtifactStatus.STALE:
                line += "（任务成功，但产物已不匹配当前依据）"
        else:
            problem = item.problem
            assert problem is not None
            action_label = _ACTION_LABELS.get(problem.action, "")
            line += f": {problem.detail}"
            if action_label:
                line += f" → {action_label}"
            if item.provider_checkpoint is not None and item.provider_checkpoint.submitted:
                line += "（供应商已提交）"
        for warning in item.warnings:
            line += f"\n    ⚠️ {translate(warning.key, **warning.params)}"
        lines.append(line)
    for entry in result.skipped:
        if entry.reason == "no_longer_missing":
            lines.append(f"  ↺ {entry.unit_id}: 已跳过，镜头已有视频或已移除。请核对片段。")
            continue
        label = _ARTIFACT_STATUS_LABELS.get(entry.artifact_status, "") if entry.artifact_status is not None else ""
        suffix = f"（{label}）" if label else ""
        lines.append(f"  ↺ {entry.unit_id}: 复用现有产物{suffix}")
    return "\n".join(lines)


__all__ = [
    "GenerationAction",
    "GenerationBatchResult",
    "GenerationCandidate",
    "GenerationItemResult",
    "GenerationItemState",
    "GenerationProblem",
    "GenerationProblemCode",
    "GenerationResultBuilder",
    "GenerationSelection",
    "GenerationSelectionMode",
    "GenerationSkippedItem",
    "GenerationTargetState",
    "GenerationTaskState",
    "GenerationWarning",
    "ProviderCheckpoint",
    "QueuedGenerationError",
    "artifact_is_reusable",
    "artifact_state_problem",
    "decode_generation_problem",
    "encode_generation_problem",
    "enqueue_problem",
    "generation_warnings_from_result",
    "migration_problem",
    "normalize_requested_ids",
    "observe_artifact_status",
    "problem_from_task_failure",
    "provider_checkpoint_from_task",
    "record_batch_outcomes",
    "redact_task_failure_message",
    "render_generation_result",
    "select_generation_targets",
    "select_observed_targets",
]
