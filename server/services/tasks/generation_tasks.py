"""
Task execution service for queued generation jobs.
"""

import asyncio
import copy
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

from arcreel_market_core.video_backend_contract import VideoAudioFacts
from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    ArtifactInputClaim,
    active_artifact_currency_resolver,
    assert_current_artifact_input_claims_usable,
    bind_artifact_input_claims_to_content_digests,
    bind_artifact_input_claims_to_frozen_visuals,
    resolve_usable_episode_script_input,
    resolve_usable_storyboard_video_inputs,
)
from lib.artifacts.artifact_manifest import (
    ArtifactBasisDescriptor,
    ArtifactKey,
    compose_video_artifact_basis,
)
from lib.artifacts.generation_input import (
    PROMPT_PENDING_CODE,
    AssetSheetInput,
    FrozenGenerationInput,
    StoryboardImageInput,
    asset_sheet_input,
    grid_references,
    project_input_observation,
    storyboard_image_input,
)
from lib.artifacts.image_reference_snapshot import FrozenImageReferences, freeze_image_references
from lib.artifacts.version_manager import PaidVersionCommit
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.artifacts.video_visual_provenance import build_storyboard_video_visual_basis
from lib.artifacts.visual_artifact_provenance import (
    GridStoryboardVisual,
    build_grid_composite_visual_basis,
    build_storyboard_video_artifact_visual_basis,
    project_basis_records_asset_names,
    project_basis_style_description,
)
from lib.backends.voice_sources import PresetVoice, ReferenceVoice
from lib.config.resolver import video_bucket_for_generation_mode
from lib.config.service import DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS
from lib.db.base import DEFAULT_USER_ID
from lib.generation.deleted_target import GenerationTargetDeletedError
from lib.generation.generation_queue import (
    DispatchProviderChanged,
    claimed_media_task,
    ensure_dispatch_provider,
    get_generation_queue,
    without_video_execution_identity,
)
from lib.generation.generation_result import GenerationAction, GenerationProblem, QueuedGenerationError
from lib.generation.render_lane import is_render_task_type
from lib.generation.request_identity import video_request_components
from lib.generation.spec import generation_options, resolve_target_settings
from lib.generation.video_request_facts import (
    DEFAULT_PLANNED_DURATION_SECONDS,
    VideoRequestFactsError,
    audio_switch_conflict,
    require_video_request_facts,
    storyboard_duration_failure,
)
from lib.generation.video_result import build_video_task_result
from lib.i18n import _ as translate
from lib.infra.api_errors import ConflictError
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.path_safety import PathTraversalError, try_safe_join
from lib.infra.thumbnail import extract_video_thumbnail
from lib.material.formal_objects import formal_commit
from lib.material.frozen_images import freeze_direct_images_sync, freeze_protection_scope
from lib.project.asset_derivatives import (
    DERIVATIVE_ASSET_TYPES,
    derivative_asset_type_for_task,
    derivative_resource_type,
    derivative_task_type,
)
from lib.project.asset_types import (
    ASSET_SPECS,
    resolve_asset_key,
    validate_asset_name,
)
from lib.project.project_change_hints import build_change_label, emit_project_change_batch, project_change_source
from lib.project.project_manager import (
    EpisodeScriptReboundError,
    ProjectManager,
    get_project_manager,
    is_reference_video_project,
    resolve_episode_script_binding,
)
from lib.project.resource_paths import resource_relative_path
from lib.project.task_project_claim import ProjectDeletedDuringTaskError
from lib.prompts.prompt_style import normalize_style_value
from lib.prompts.prompt_utils import render_storyboard_video_prompt
from lib.prompts.reference_image_numbering import require_reference_image_limit
from lib.script.reference_video.execution_checkpoint import (
    ProviderMediaInput,
    StagedProviderMedia,
    StoryboardSubmissionCheckpoint,
    checkpoint_version_metadata,
    cleanup_staged_provider_media_async,
    speaker_audio_inputs,
    stage_provider_media_for_task,
    staged_frozen_images,
    staged_media_path,
    staged_source_paths,
)
from lib.script.reference_video.prompt_render import resolve_reference_audio_paths
from lib.script.reference_video.script_preview import derive_utterances, derive_voice_bindings
from lib.script.reference_video.voice_settings import VoiceRenderSettings
from lib.script.script_editor import ScriptEditError, resolve_items
from lib.script.script_models import is_pending_authoring, resolve_content_mode
from lib.script.script_skeleton import SKELETON_ENTITY_TYPES, SKELETON_ITEM_LABEL_KEYS, resolve_script_kind
from lib.script.shot_models import GridImageModelMismatch, resolve_grid_spec
from lib.script.storyboard_sequence import (
    find_storyboard_item,
    get_storyboard_items,
)
from lib.speech.audio_utils import (
    AUDIO_REFERENCE_MAX_BYTES,
    AUDIO_REFERENCE_MAX_SECONDS,
    AUDIO_REFERENCE_MIN_SECONDS,
    probe_audio_duration_seconds,
    probe_existing_media_duration_seconds,
)
from lib.speech.narration_config import (
    USE_TTS,
    NarrationConfigError,
    project_narration_delivery,
    require_project_tts_generation,
    tts_group_fields,
)
from lib.speech.narration_delivery import (
    build_narration_audio_basis,
    canonical_narration_text,
    register_narration_audio_transactionally,
)
from lib.speech.speech_artifact_provenance import build_video_duration_basis, with_staged_reference_audio
from lib.speech.speech_composition import SpeechAdmissionError, admit_script_unit
from server.services.admission.reference_admission import input_refusal_error
from server.services.assets.voice_samples import sample_source
from server.services.currency.video_artifact_currency import (
    VideoArtifactCommitter,
    complete_video_artifact_commit,
    freeze_video_speech_facts,
)
from server.services.grid.grid_error import encode_grid_task_failure
from server.services.tasks.derivative_sheet_tasks import execute_derivative_sheet_task
from server.services.tasks.formal_image_commit import (
    FormalImageCommitOutcome,
    FormalImagePlan,
    StagedImageCommit,
    frozen_generation_input,
    get_aspect_ratio,
    grid_formal_image_callback,
    run_asset_sheet_image_task,
    run_formal_image_task,
    storyboard_formal_image_callback,
)
from server.services.tasks.generation_context import (
    AudioLaneRequest,
    ImageLaneRequest,
    VideoLaneRequest,
    resolve_generation_context,
)
from server.services.tasks.image_edit_tasks import execute_image_edit_task
from server.services.tasks.reference_video_tasks import execute_reference_video_task
from server.services.tasks.render_tasks import execute_render_task

logger = logging.getLogger(__name__)


def _episode_from_script(script: dict[str, Any] | None) -> int | None:
    if not isinstance(script, dict):
        return None
    episode = script.get("episode")
    if isinstance(episode, int):
        return episode
    return None


def compute_affected_fingerprints(project_name: str, task_type: str, resource_id: str) -> dict[str, int]:
    """计算受影响文件的 mtime 指纹"""
    try:
        project_path = get_project_manager().get_project_path(project_name)
    except (ValueError, OSError, PathTraversalError, ProjectDeletedDuringTaskError) as exc:
        logger.debug("fingerprint lookup skipped for project=%s: %s", project_name, exc)
        return {}

    paths: list[tuple[str, Path]] = []

    if task_type == "storyboard":
        paths.append(
            (
                f"storyboards/scene_{resource_id}.png",
                project_path / "storyboards" / f"scene_{resource_id}.png",
            )
        )
    elif task_type == "video":
        paths.append(
            (
                f"videos/scene_{resource_id}.mp4",
                project_path / "videos" / f"scene_{resource_id}.mp4",
            )
        )
        paths.append(
            (
                f"thumbnails/scene_{resource_id}.jpg",
                project_path / "thumbnails" / f"scene_{resource_id}.jpg",
            )
        )
    elif task_type in ASSET_SPECS:
        sheet_rel = resource_relative_path(ASSET_SPECS[task_type].bucket_key, resource_id)
        paths.append((sheet_rel, project_path / sheet_rel))
    elif task_type in ("grid", "grid_split"):
        paths.append(
            (
                f"grids/{resource_id}.png",
                project_path / "grids" / f"{resource_id}.png",
            )
        )
        try:
            from lib.script.grid.grid_manager import GridManager

            grid = GridManager(project_path).get(resource_id)
        except (OSError, ValueError, KeyError) as exc:
            logger.debug("grid lookup skipped for fingerprint resource=%s: %s", resource_id, exc)
            grid = None
        if grid is not None:
            project_root = project_path.resolve()
            for frame in grid.frame_chain:
                if not frame.image_path:
                    continue
                candidate = try_safe_join(project_root, frame.image_path)
                if candidate is None:
                    logger.warning("跳过越出项目目录的宫格 cell 路径: %s", frame.image_path)
                    continue
                rel = candidate.relative_to(project_root).as_posix()
                paths.append((rel, candidate))
    elif task_type == "reference_video":
        paths.append(
            (
                f"reference_videos/{resource_id}.mp4",
                project_path / "reference_videos" / f"{resource_id}.mp4",
            )
        )
        paths.append(
            (
                f"reference_videos/thumbnails/{resource_id}.jpg",
                project_path / "reference_videos" / "thumbnails" / f"{resource_id}.jpg",
            )
        )
    elif task_type == "tts":
        audio_rel = resource_relative_path("audio", resource_id)
        paths.append((audio_rel, project_path / audio_rel))
    elif asset_type := derivative_asset_type_for_task(task_type):
        sheet_rel = resource_relative_path(derivative_resource_type(asset_type), resource_id)
        paths.append((sheet_rel, project_path / sheet_rel))

    result: dict[str, int] = {}
    for rel, abs_path in paths:
        if abs_path.exists():
            result[rel] = abs_path.stat().st_mtime_ns

    return result


_TASK_CHANGE_SPECS: dict[str, tuple] = {
    "grid": ("grid", "grid_ready", "grid", True),
    "grid_split": ("grid", "grid_split_done", "grid_split", True),
    "voice_sample": ("character", "voice_sample_ready", "voice_sample", False),
    **{atype: (atype, "updated", f"asset_image_{atype}", False) for atype in ASSET_SPECS},
    **{derivative_task_type(t): (t, "updated", f"asset_image_{t}_derivative", False) for t in DERIVATIVE_ASSET_TYPES},
}

_SKELETON_DRIVEN_TASK_ACTIONS: dict[str, str] = {
    "storyboard": "storyboard_ready",
    "video": "video_ready",
    "reference_video": "reference_video_ready",
    "tts": "tts_ready",
}

_SKELETON_TASK_LABEL_KEYS: dict[str, str] = {
    "reference_video": "skeleton_video_units",
    "tts": "narration_audio",
}


def _load_event_script(project_name: str, script_file: str | None) -> dict[str, Any] | None:
    """加载完成事件所属剧本一次，供骨架种类与 episode 共用；缺失/损坏时返回 None。

    调用方对 None 各自兜底（骨架种类回退 ``"segments"``、episode 回退 ``None``），
    不让剧本加载失败导致通知发送中断。
    """
    if not script_file:
        return None
    try:
        return get_project_manager().load_script(project_name, script_file)
    except (OSError, ValueError, KeyError, ScriptEditError, ProjectDeletedDuringTaskError) as exc:
        logger.debug("event script load skipped project=%s script=%s: %s", project_name, script_file, exc)
        return None


def emit_generation_success_batch(
    *,
    task_type: str,
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
) -> dict[str, int]:
    """发送生成/上传完成的项目变更事件，返回受影响文件的指纹（调用方可直接复用，免二次计算）。

    事件 source 由 project_change_source contextvar 决定（worker / webui 调用方各自包裹）。
    """
    if task_type == "image_edit":
        task_type = str(payload.get("resource_type") or "")

    script_file = str(payload.get("script_file") or "") or None
    script = _load_event_script(project_name, script_file)

    action = _SKELETON_DRIVEN_TASK_ACTIONS.get(task_type)
    if action is not None:
        reference_route_task = task_type == "reference_video"
        if task_type == "tts":
            try:
                reference_route_task = is_reference_video_project(get_project_manager().load_project(project_name))
            except (OSError, ValueError, KeyError, ProjectDeletedDuringTaskError) as exc:
                logger.debug("tts project mode lookup skipped project=%s: %s", project_name, exc)
                reference_route_task = False
        if reference_route_task:
            kind = "video_units"
        else:
            kind = resolve_script_kind(script) if isinstance(script, dict) else "segments"
        entity_type = SKELETON_ENTITY_TYPES.get(kind, "segment")
        label_key = _SKELETON_TASK_LABEL_KEYS.get(task_type) or SKELETON_ITEM_LABEL_KEYS.get(kind, "skeleton_segments")
        include_script_episode = True
    else:
        spec = _TASK_CHANGE_SPECS.get(task_type)
        if spec is None:
            return {}
        entity_type, action, label_key, include_script_episode = spec

    asset_fingerprints = compute_affected_fingerprints(project_name, task_type, resource_id)

    change: dict[str, Any] = {
        "entity_type": entity_type,
        "action": action,
        "entity_id": resource_id,
        **build_change_label(label_key, id=resource_id),
        "important": True,
        "asset_fingerprints": asset_fingerprints,
    }
    if include_script_episode:
        change["script_file"] = script_file
        change["episode"] = _episode_from_script(script)

    try:
        emit_project_change_batch(project_name, [change])
    except Exception:
        logger.exception(
            "发送生成完成项目事件失败 project=%s task_type=%s resource_id=%s",
            project_name,
            task_type,
            resource_id,
        )
    return asset_fingerprints


@dataclass(frozen=True, slots=True)
class _StoryboardImageInputs:
    """分镜图任务在解析 image lane 之前就能备齐的输入：项目快照、剧本 claim 与成立的生成输入。"""

    project: dict[str, Any]
    project_path: Path
    currency_resolver: ArtifactCurrencyResolver
    script_claim: ArtifactInputClaim
    generation_input: StoryboardImageInput


async def execute_storyboard_task(
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
) -> dict[str, Any]:
    script_file = payload.get("script_file")
    if not script_file:
        raise ValueError("script_file is required for storyboard task")

    if payload.get("prompt") is None:
        raise ValueError("prompt is required for storyboard task")

    def _load() -> _StoryboardImageInputs:
        _project = get_project_manager().load_project(project_name)
        _project_path = get_project_manager().get_project_path(project_name)
        _script = get_project_manager().load_script(project_name, script_file)
        _script_input = resolve_usable_episode_script_input(
            project_path=_project_path,
            project=_project,
            script=_script,
            script_filename=str(script_file),
        )
        _currency_resolver = active_artifact_currency_resolver(_project_path, _project)
        _generation_input = storyboard_image_input(
            _project,
            _script,
            resource_id=resource_id,
            observation=project_input_observation(_project_path),
        )
        if (_refusal := _generation_input.refusal) is not None:
            raise input_refusal_error(_refusal)
        return _StoryboardImageInputs(
            project=resolve_grid_spec(_project, _script, [resource_id]),
            project_path=_project_path,
            currency_resolver=_currency_resolver,
            script_claim=_script_input.claim,
            generation_input=_generation_input,
        )

    inputs = await run_sync_transaction(_load)
    project, project_path = inputs.project, inputs.project_path
    context = await resolve_generation_context(
        project_name,
        payload,
        project=project,
        project_path=project_path,
        user_id=user_id,
        image=ImageLaneRequest(
            generation_type="i2i" if inputs.generation_input.references else "t2i",
            references=tuple(ref.visual for ref in inputs.generation_input.references),
        ),
    )
    ensure_dispatch_provider(claimed_provider_id, context.image.provider_model.provider_id)

    def _bind_claims(
        claims: Sequence[ArtifactInputClaim], content_digests: Mapping[str, str]
    ) -> tuple[ArtifactInputClaim, ...]:
        return bind_artifact_input_claims_to_content_digests(
            resolver=inputs.currency_resolver,
            claims=claims,
            content_digests=content_digests,
        )

    def _freeze() -> FrozenGenerationInput:
        return inputs.generation_input.freeze(
            max_reference_images=context.image.max_reference_images,
            model=context.image.backend_model,
            bind_claims=_bind_claims,
        )

    artifact_path = f"storyboards/scene_{resource_id}.png"
    async with frozen_generation_input(_freeze, task_id=task_id) as frozen:
        formal_claims = (inputs.script_claim, *frozen.claims)

        async def _assert_claims_usable() -> None:
            await asyncio.to_thread(assert_current_artifact_input_claims_usable, project_path, formal_claims)

        async def _pre_submit(_generator: Any) -> None:
            await _assert_claims_usable()

        def _build_commit(generator: Any, outcome_box: list[FormalImageCommitOutcome]) -> StagedImageCommit:
            return storyboard_formal_image_callback(
                project_name=project_name,
                script_file=str(script_file),
                resource_id=resource_id,
                artifact_path=artifact_path,
                prompt=frozen.prompt,
                versions=generator.versions,
                task_id=task_id,
                basis=frozen.basis,
                outcome_box=outcome_box,
                project_manager=get_project_manager(),
            )

        return await run_formal_image_task(
            project_name=project_name,
            payload=payload,
            project=project,
            user_id=user_id,
            task_id=task_id,
            frozen_references=frozen.references,
            context=context,
            plan=FormalImagePlan(
                resource_type="storyboards",
                resource_id=resource_id,
                artifact_path=artifact_path,
                prompt=frozen.prompt,
                aspect_ratio=generation_options.get().get("aspect_ratio") or inputs.generation_input.canvas_ratio,
                request_basis=frozen.basis.digest,
                build_commit_callback=_build_commit,
                pre_submit=_pre_submit,
                before_submit=_assert_claims_usable,
                warnings=frozen.warnings,
            ),
        )


def _resolve_tts_task_items(
    script: dict[str, Any],
    *,
    reference_video_route: bool,
) -> tuple[list[Any], str, str]:
    """Resolve TTS units from the generation route fixed at task start."""

    if not reference_video_route:
        return resolve_items(script)
    return resolve_items(script, kind="video_units")


async def execute_tts_task(
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
) -> dict[str, Any]:
    """为一个 narrator-owned script unit 合成独立旁白配音。"""
    script_file = payload.get("script_file")

    def _prepare() -> tuple[dict, Path, str, Any | None, int | None, bool, tuple[ArtifactInputClaim, ...]]:
        pm = get_project_manager()
        current_project = pm.load_project(project_name)
        reference_video_route = is_reference_video_project(current_project)
        project_path = pm.get_project_path(project_name)
        if script_file:
            script = pm.load_script(project_name, script_file)
            script_input = resolve_usable_episode_script_input(
                project_path=project_path,
                project=current_project,
                script=script,
                script_filename=str(script_file),
            )
            episode = script_input.episode
            items, id_field, kind = _resolve_tts_task_items(
                script,
                reference_video_route=reference_video_route,
            )
            item = next(
                (
                    candidate
                    for candidate in items
                    if isinstance(candidate, dict) and str(candidate.get(id_field)) == str(resource_id)
                ),
                None,
            )
            if item is None:
                raise ValueError(f"segment not found: {resource_id}")
            admission = admit_script_unit(kind, item)
            text = canonical_narration_text(admission.preparation)
            if not admission.allowed:
                if not text:
                    raise ValueError(f"segment {resource_id} 无可合成的旁白文本")
                raise SpeechAdmissionError(admission)
            if not text:
                raise ValueError(f"segment {resource_id} 无可合成的旁白文本")
            return (
                current_project,
                project_path,
                text,
                admission.preparation,
                episode,
                reference_video_route,
                (script_input.claim,),
            )

        legacy_text = payload.get("text") or payload.get("prompt")
        if not isinstance(legacy_text, str) or not legacy_text.strip():
            raise ValueError("tts task 需要 payload.text 或 payload.script_file 之一")
        return current_project, project_path, legacy_text.strip(), None, None, reference_video_route, ()

    (
        project,
        project_path,
        text,
        preparation,
        episode,
        reference_video_route,
        formal_input_claims,
    ) = await run_sync_transaction(_prepare)

    from lib.config.resolver import ConfigResolver
    from lib.db import async_session_factory

    frozen = payload.get("tts_settings")
    settings = (
        require_project_tts_generation({**frozen, "narration_delivery": project_narration_delivery(project)})
        if isinstance(frozen, dict)
        else await ConfigResolver(async_session_factory).resolve_tts_synthesis_settings(project, validate_profile=False)
    )
    ctx = await resolve_generation_context(
        project_name,
        None,
        project={**project, **tts_group_fields(settings)},
        user_id=user_id,
        audio=AudioLaneRequest(),
    )
    ensure_dispatch_provider(claimed_provider_id, ctx.audio.provider_model.provider_id)
    if (ctx.audio.provider_model.provider_id, ctx.audio.backend_model) != (settings.provider_id, settings.model_id):
        raise NarrationConfigError("narration_tts_model_invalid")
    generator = ctx.generator
    parent_version = await asyncio.to_thread(generator.versions.get_current_version, "audio", resource_id)
    basis = build_narration_audio_basis(preparation) if preparation is not None else None
    await get_generation_queue().refresh_running_request(
        task_id, project, ctx.audio.provider_model, basis.digest if basis else None
    )

    audio_rel = resource_relative_path("audio", resource_id)
    duration_seconds: float | None = None
    tts_selection_errors: list[BaseException] = []
    selected_current = True

    async def _measure_staged(staged_path: Path) -> None:
        nonlocal duration_seconds
        try:
            measured_duration = await probe_existing_media_duration_seconds(staged_path)
        except (Exception, asyncio.CancelledError) as exc:
            tts_selection_errors.append(exc)
            return
        if measured_duration is None or not math.isfinite(measured_duration) or measured_duration <= 0:
            tts_selection_errors.append(RuntimeError("generated narration audio duration is unavailable"))
            return
        duration_seconds = float(measured_duration)

    def _commit_staged(staged_path: Path, output_path: Path) -> int | PaidVersionCommit:
        nonlocal selected_current
        if script_file is None or preparation is None or episode is None or basis is None:
            selected_current = False
            return generator.versions.commit_staged_paid_version(
                resource_type="audio",
                resource_id=resource_id,
                prompt=text,
                staged_file=staged_path,
                current_file=output_path,
                select_current=False,
                tts_provider_id=settings.provider_id,
                tts_model_id=settings.model_id,
                tts_voice=settings.voice,
                tts_direction=settings.direction,
                tts_speed=settings.speed,
                tts_basis_digest=None,
                tts_actual_duration_seconds=duration_seconds,
                measured_audio=duration_seconds,
            )

        committed_preparation = preparation
        committed_episode = episode
        committed_basis = basis
        pm = get_project_manager()
        committed_outcome: list[PaidVersionCommit] = []
        should_select = False
        guarded_project: list[dict[str, Any]] = []

        version_metadata = {
            "tts_provider_id": settings.provider_id,
            "tts_model_id": settings.model_id,
            "tts_voice": settings.voice,
            "tts_direction": settings.direction,
            "tts_speed": settings.speed,
            "tts_basis_digest": committed_basis.digest,
            "artifact_episode": committed_episode,
            "artifact_audio_basis": ArtifactBasisDescriptor.from_basis(committed_basis).to_dict(),
            "tts_actual_duration_seconds": duration_seconds,
            "execution_script_file": str(script_file),
        }

        def _archive_paid_history() -> PaidVersionCommit:
            return generator.versions.commit_staged_paid_version(
                resource_type="audio",
                resource_id=resource_id,
                prompt=text,
                staged_file=staged_path,
                current_file=output_path,
                select_current=False,
                measured_audio=duration_seconds,
                **version_metadata,
            )

        if tts_selection_errors:
            committed_outcome.append(_archive_paid_history())
            selected_current = False
            return committed_outcome[-1]

        def _register_basis() -> None:
            register_narration_audio_transactionally(
                project_path=project_path,
                episode=committed_episode,
                preparation=committed_preparation,
            )

        def _activate(_script_path: Path) -> None:
            committed_outcome.append(
                generator.versions.commit_staged_paid_version(
                    resource_type="audio",
                    resource_id=resource_id,
                    prompt=text,
                    staged_file=staged_path,
                    current_file=output_path,
                    select_current=lambda: should_select,
                    expected_current_version=parent_version,
                    on_select=_register_basis,
                    measured_audio=duration_seconds,
                    **version_metadata,
                )
            )

        def _same_script(_project: dict) -> str:
            guarded_project.append(_project)
            current_binding = resolve_episode_script_binding(_project, committed_episode, str(script_file))
            if current_binding is None:
                raise EpisodeScriptReboundError(f"episode {committed_episode} script binding changed before TTS commit")
            return current_binding

        try:
            with pm.locked_episode_script(
                project_name,
                _same_script,
                validate=False,
                on_commit=_activate,
            ) as current_script:
                if not guarded_project:
                    raise RuntimeError("TTS commit guard did not expose the current project")
                items, id_field, current_kind = _resolve_tts_task_items(
                    current_script,
                    reference_video_route=reference_video_route,
                )
                item = next(
                    (
                        candidate
                        for candidate in items
                        if isinstance(candidate, dict) and str(candidate.get(id_field)) == str(resource_id)
                    ),
                    None,
                )
                current_basis = None
                if project_narration_delivery(guarded_project[-1]) == USE_TTS and item is not None:
                    current_admission = admit_script_unit(current_kind, item)
                    try:
                        current_basis = build_narration_audio_basis(current_admission.preparation)
                    except ValueError:
                        current_basis = None
                should_select = (
                    current_basis is not None
                    and current_basis.digest == committed_basis.digest
                    and generator.versions.get_current_version("audio", resource_id) == parent_version
                )
                if should_select:
                    assert item is not None
                    assets = item.get("generated_assets")
                    if not isinstance(assets, dict):
                        assets = ProjectManager.create_generated_assets(
                            str(current_script.get("content_mode") or "narration")
                        )
                        item["generated_assets"] = assets
                    assets["narration_audio"] = audio_rel
                    pm.update_scene_status(item)
        except EpisodeScriptReboundError:
            committed_outcome.append(_archive_paid_history())
        except BaseException as failure:
            if staged_path.is_file():
                try:
                    _archive_paid_history()
                except BaseException as archive_failure:
                    failure.add_note(f"paid TTS history archival also failed: {archive_failure}")
            raise

        if not committed_outcome:
            raise RuntimeError("paid TTS commit produced no version record")
        selected_current = committed_outcome[-1].selected
        return committed_outcome[-1]

    async def _before_submit() -> None:
        await asyncio.to_thread(
            assert_current_artifact_input_claims_usable,
            project_path,
            formal_input_claims,
        )

    _output_path, version = await generator.generate_audio_async(
        text=text,
        resource_id=resource_id,
        voice_source=settings.voice_source,
        speed=settings.speed,
        direction=settings.direction,
        task_id=task_id,
        before_submit=_before_submit,
        before_commit=_measure_staged,
        commit_staged=_commit_staged,
        tts_provider_id=settings.provider_id,
        tts_model_id=settings.model_id,
        tts_voice=settings.voice,
        tts_direction=settings.direction,
        tts_speed=settings.speed,
        tts_basis_digest=basis.digest if basis is not None else None,
    )

    if tts_selection_errors:
        raise tts_selection_errors[-1]

    version_record: dict[str, Any] | None = None
    try:
        records = (await run_noninterruptible_sync(generator.versions.get_versions, "audio", resource_id))["versions"]
        version_record = next(
            (record for record in reversed(records) if record.get("version") == version),
            None,
        )
        created_at = next(
            (record.get("created_at") for record in reversed(records) if record.get("version") == version),
            records[-1].get("created_at") if records else None,
        )
    except Exception:
        logger.warning("读取 TTS 版本入库时间失败 resource_id=%s", resource_id, exc_info=True)
        created_at = None

    return {
        "version": version,
        "file_path": (
            audio_rel if selected_current else version_record.get("file") if isinstance(version_record, dict) else None
        ),
        "created_at": created_at,
        "resource_type": "audio",
        "resource_id": resource_id,
        "duration_seconds": duration_seconds,
        "tts_basis_digest": basis.digest if basis is not None else None,
        "selected_current": selected_current,
    }


_SAMPLE_ID_NAME_MAX_BYTES = 80


def _truncate_name_bytes(name: str, max_bytes: int) -> str:
    """按 UTF-8 字节数裁剪，裁剪点落在多字节字符中间时丢弃残缺字符而非产生非法编码。"""
    encoded = name.encode("utf-8")
    if len(encoded) <= max_bytes:
        return name
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def voice_sample_resource_id(character_name: str, task_id: str) -> str:
    """角色 TTS 试听样本在 ``audio/`` 下的资源 id（区别于旁白 segment id 命名空间）。

    生成产物只是待确认的预览件，落盘位置与旁白共用 ``audio/`` 目录但用固定前缀隔离，
    不会与旁白/解说的 segment id 冲突；只有 confirm 步骤才把音频提升为角色 reference_audio。

    带 ``task_id`` 而非只用角色名：同一角色前一次成功样本尚未确认时发起重新生成会产生
    新任务，若资源 id 只按角色名固定，新任务落盘会原地覆盖前一个已成功任务引用的文件——
    旧任务的 ``result.file_path`` 字段不变，但物理内容已变成新任务的（甚至是校验失败前
    写入的）字节；若前一个任务的 task_id 仍被别处持有（如另一浏览器标签页）并调用 confirm，
    会把错误内容误落为角色参考音频。每次生成用任务专属文件名，杜绝跨任务覆盖。
    """
    safe_name = _truncate_name_bytes(character_name, _SAMPLE_ID_NAME_MAX_BYTES)
    return f"voice_sample__{safe_name}__{task_id}"


async def execute_character_voice_sample_task(
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
) -> dict[str, Any]:
    """为角色参考音频候选生成一段 TTS 试听样本（预览用，不写入角色资产）。

    ``resource_id`` 是角色名；预设、设计或克隆参数来自入队快照，不回落全局旁白配置。生成产物须满足与
    参考音频上传同口径的校验（格式经落盘扩展名固定为 wav、时长 2-10 秒、≤15MB）；
    校验失败直接抛错让任务落 failed，不静默放行不合规样本。
    """
    character_name = validate_asset_name(resource_id)
    text = payload.get("prompt")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("voice sample 任务需要非空 payload.prompt（待合成文本）")
    if not task_id:
        raise ValueError("voice sample 任务需要 task_id")

    project = await asyncio.to_thread(get_project_manager().load_project, project_name)
    if resolve_asset_key(project.get("characters"), character_name) is None:
        raise ValueError(f"character not found: {character_name}")
    ctx = await resolve_generation_context(
        project_name,
        payload,
        project=project,
        user_id=user_id,
        audio=AudioLaneRequest(),
    )
    ensure_dispatch_provider(claimed_provider_id, ctx.audio.provider_model.provider_id)
    generator = ctx.generator

    await get_generation_queue().refresh_running_request(task_id, project, ctx.audio.provider_model, None)
    sample_id = voice_sample_resource_id(character_name, task_id)
    project_dir = await asyncio.to_thread(get_project_manager().get_project_path, project_name)
    source = await asyncio.to_thread(sample_source, project_dir, payload)
    _, version = await generator.generate_audio_async(
        text="" if isinstance(source, ReferenceVoice) else text.strip(),
        resource_id=sample_id,
        voice_source=source,
        direction=payload.get("direction"),
        speed=None,
        task_id=task_id,
        target_resource=("characters", character_name),
    )

    audio_rel = resource_relative_path("audio", sample_id)

    def _read_bytes() -> bytes:
        return (get_project_manager().get_project_path(project_name) / audio_rel).read_bytes()

    content = await asyncio.to_thread(_read_bytes)
    if len(content) > AUDIO_REFERENCE_MAX_BYTES:
        raise ValueError(f"生成的语音样本超过 {AUDIO_REFERENCE_MAX_BYTES // (1024 * 1024)}MB 限制")

    duration = await probe_audio_duration_seconds(content, Path(audio_rel).suffix)
    if duration is not None and not (AUDIO_REFERENCE_MIN_SECONDS <= duration <= AUDIO_REFERENCE_MAX_SECONDS):
        raise ValueError(
            f"生成的语音样本时长 {duration:.1f}s 超出 "
            f"{AUDIO_REFERENCE_MIN_SECONDS:.0f}-{AUDIO_REFERENCE_MAX_SECONDS:.0f} 秒范围"
        )

    return {
        "version": version,
        "file_path": audio_rel,
        "resource_type": "audio",
        "resource_id": sample_id,
        "character_name": character_name,
        "voice": source.voice_id if isinstance(source, PresetVoice) else None,
        "voice_source_kind": source.kind,
        "duration_seconds": duration,
    }


async def execute_video_task(
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    script_file: str | None = None,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
    poll_timeout_seconds: int = DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    from lib.artifacts.video_draft import VIDEO_OPERATION_DRAFT_UPGRADE

    if payload.get("video_operation") == VIDEO_OPERATION_DRAFT_UPGRADE:
        from server.services.tasks.draft_upgrade_tasks import execute_draft_upgrade_task

        return await execute_draft_upgrade_task(
            project_name,
            resource_id,
            payload,
            resource_type="videos",
            script_file=script_file,
            user_id=user_id,
            task_id=task_id,
            claimed_provider_id=claimed_provider_id,
            poll_timeout_seconds=poll_timeout_seconds,
        )

    payload_script_file = payload.get("script_file")
    if script_file is None and isinstance(payload_script_file, str):
        script_file = payload_script_file
    if not isinstance(script_file, str) or not script_file:
        raise ValueError("script_file is required for video task")

    def _load():
        _pm = get_project_manager()
        _project = _pm.load_project(project_name)
        _project_path = _pm.get_project_path(project_name)
        _script = _pm.load_script(project_name, script_file)
        _script_input = resolve_usable_episode_script_input(
            project_path=_project_path,
            project=_project,
            script=_script,
            script_filename=script_file,
        )
        _items, _id_field, _, _, _ = get_storyboard_items(_script)
        _resolved = find_storyboard_item(_items, _id_field, resource_id)
        _item = _resolved[0] if _resolved else {}
        _kind = resolve_script_kind(_script)
        return (
            _project,
            _project_path,
            _item,
            resolve_content_mode(_script, _project),
            _kind,
            _script_input,
            video_request_components(_project_path, _project, _item, _kind, resource_id)
            if task_id is not None
            else None,
        )

    (
        project,
        project_path,
        item,
        content_mode,
        script_kind,
        script_input,
        request_components,
    ) = await run_sync_transaction(_load)
    project = resolve_target_settings(project, item)
    if is_pending_authoring(item):
        raise ConflictError(PROMPT_PENDING_CODE, segment_id=resource_id)
    current_prompt = item.get("video_prompt") if isinstance(item, dict) else None
    prompt = current_prompt if task_id is not None else payload.get("prompt", current_prompt)
    if prompt is None:
        raise ValueError("current script unit is missing video_prompt")
    requested_visual_prompt = copy.deepcopy(prompt)
    execution_payload = without_video_execution_identity(payload) if task_id is not None else payload
    service_tier = payload.get("video_provider_settings", {}).get("service_tier", "default")
    draft_requested = bool(payload.get("draft") or generation_options.get().get("draft"))
    ctx = await resolve_generation_context(
        project_name,
        execution_payload,
        project=project,
        user_id=user_id,
        video=VideoLaneRequest(
            generation_type=video_bucket_for_generation_mode(project.get("generation_mode")),
            route="storyboard",
            uses_end_frame=bool(item.get("end_frame_image")),
            service_tier=service_tier,
            draft=draft_requested,
        ),
    )
    generator = ctx.generator
    registry_provider_id = ctx.video.provider_model.provider_id
    ensure_dispatch_provider(claimed_provider_id, registry_provider_id)
    if ctx.video.request_facts is None:
        raise RuntimeError("storyboard video lane is missing its request facts")
    request_facts = require_video_request_facts(ctx.video.request_facts)
    if (conflict := audio_switch_conflict(request_facts)) is not None:
        raise VideoRequestFactsError(conflict)
    requested_generate_audio = request_facts.requested_generate_audio
    model_name = ctx.video.backend_model
    resolution = request_facts.resolution

    artifact_episode = script_input.episode
    formal_input_claims: list[ArtifactInputClaim] = [script_input.claim]

    def _resolve_usable_inputs() -> tuple[ArtifactCurrencyResolver, Path, Path | None]:
        resolver = active_artifact_currency_resolver(project_path, project)
        start, end = resolve_usable_storyboard_video_inputs(
            project_path=project_path,
            project=project,
            episode=artifact_episode,
            resource_id=resource_id,
            item=item,
            resolver=resolver,
            claims=formal_input_claims,
        )
        return resolver, start, end

    currency_resolver, storyboard_file, end_image = await asyncio.to_thread(_resolve_usable_inputs)
    aspect_ratio = get_aspect_ratio(project, "videos")
    seed = payload.get("seed")

    warnings: list[dict[str, Any]] = []
    voice_characters = (
        project.get("characters") if content_mode in ("drama", "ad") and not ctx.video.is_silent else None
    )
    audio_inputs: tuple[ProviderMediaInput, ...] = ()
    if voice_characters and request_facts.voice_consistency == "native" and isinstance(prompt, str):
        audio_paths = await asyncio.to_thread(resolve_reference_audio_paths, project, project_path)
        utterances, _ = derive_utterances(prompt)
        bindings = derive_voice_bindings(
            utterances, voice_characters, VoiceRenderSettings.from_request_facts(request_facts, audio_ready=audio_paths)
        )
        warnings.extend(bindings.warnings)
        audio_inputs = speaker_audio_inputs(bindings.audio_speakers, audio_paths)
    provider_audio = {entry.logical_name: entry.path for entry in audio_inputs}

    def _visual_basis_digest_for(
        storyboard_image: Path,
        end_frame_image: Path | None,
        *,
        storyboard_image_digest: str | None = None,
        end_frame_image_digest: str | None = None,
    ) -> str:
        return build_storyboard_video_visual_basis(
            prompt=requested_visual_prompt,
            storyboard_image=storyboard_image,
            end_frame_image=end_frame_image,
            storyboard_image_digest=storyboard_image_digest,
            end_frame_image_digest=end_frame_image_digest,
            aspect_ratio=aspect_ratio,
            provider_id=registry_provider_id,
            model_id=model_name,
            resolution=resolution,
            seed=seed,
            requested_generate_audio=requested_generate_audio,
            content_mode=content_mode,
            voice_characters=voice_characters,
            reference_audio=provider_audio,
        ).digest

    def _current_visual_basis_digest() -> str:
        return _visual_basis_digest_for(storyboard_file, end_image)

    visual_basis_digest = await asyncio.to_thread(_current_visual_basis_digest)

    prompt_text = render_storyboard_video_prompt(
        prompt,
        content_mode=content_mode,
        voice_characters=voice_characters,
        audio_speakers=tuple(provider_audio),
    )

    duration_seconds = (
        item.get("duration_seconds")
        if task_id is not None and isinstance(item, dict)
        else payload.get("duration_seconds")
    )
    duration_seconds = generation_options.get().get("duration_seconds", duration_seconds)
    if duration_seconds is None:
        duration_seconds = project.get("default_duration")
    if not duration_seconds:
        if request_facts.allowed_durations:
            duration_seconds = request_facts.allowed_durations[0]
        else:
            duration_seconds = DEFAULT_PLANNED_DURATION_SECONDS

    if not isinstance(duration_seconds, (int, str)) or isinstance(duration_seconds, bool):
        raise ValueError("video request duration must be an integer or integer string")
    if (failure := storyboard_duration_failure(request_facts, duration_seconds)) is not None:
        raise VideoRequestFactsError(failure)
    duration_seconds = int(float(duration_seconds))

    provider_start_image = storyboard_file
    provider_end_image = end_image

    async def _admit_before_submit() -> Mapping[str, object] | None:
        await asyncio.to_thread(assert_current_artifact_input_claims_usable, project_path, formal_input_claims)
        return None

    checkpoint_hook: Callable[[], Awaitable[Mapping[str, object] | None]] | None = _admit_before_submit
    staged_media: tuple[StagedProviderMedia, ...] = ()
    if task_id is not None:
        assert request_components is not None
        artifact_speech_preparation = admit_script_unit(script_kind, item).preparation
        artifact_duration_basis = build_video_duration_basis(duration_seconds)
        artifact_duration_tiers = tuple(
            sorted(
                {
                    duration_seconds,
                    *request_facts.allowed_durations,
                }
            )
        )
        media_inputs = [
            ProviderMediaInput(
                path=storyboard_file,
                role="start_image",
                logical_type="storyboard",
                logical_name=resource_id,
                kind="first_frame",
            )
        ]
        if end_image is not None:
            media_inputs.append(
                ProviderMediaInput(
                    path=end_image,
                    role="end_image",
                    logical_type="storyboard",
                    logical_name=resource_id,
                    kind="last_frame",
                )
            )
        staged_media = await stage_provider_media_for_task(project_path, task_id, (*media_inputs, *audio_inputs))
        try:

            def _bind_staged_media() -> tuple[list[ArtifactInputClaim], Path, Path | None, str, str | None]:
                claims = list(
                    bind_artifact_input_claims_to_content_digests(
                        resolver=currency_resolver,
                        claims=formal_input_claims,
                        content_digests={media.source_locator: media.sha256 for media in staged_media},
                    )
                )
                staged_start = next(media for media in staged_media if media.role == "start_image")
                start = staged_media_path(project_path, staged_start)
                staged_end = next((media for media in staged_media if media.role == "end_image"), None)
                end = staged_media_path(project_path, staged_end) if staged_end is not None else None
                return claims, start, end, staged_start.sha256, (staged_end.sha256 if staged_end is not None else None)

            (
                formal_input_claims,
                provider_start_image,
                provider_end_image,
                staged_start_digest,
                staged_end_digest,
            ) = await asyncio.to_thread(_bind_staged_media)
            if audio_inputs:
                provider_audio = await asyncio.to_thread(
                    lambda: {
                        media.logical_name: staged_media_path(project_path, media)
                        for media in staged_media
                        if media.role == "reference_audio"
                    }
                )
            artifact_speech = await asyncio.to_thread(
                freeze_video_speech_facts,
                artifact_speech_preparation,
                characters=project.get("characters"),
                include_voice_styles=not ctx.video.is_silent,
                reference_audio_paths=provider_audio,
            )
            if provider_audio:
                request_components = replace(
                    request_components,
                    speech=with_staged_reference_audio(request_components.speech, artifact_speech.basis),
                )
            visual_basis_digest = await asyncio.to_thread(
                lambda: _visual_basis_digest_for(
                    provider_start_image,
                    provider_end_image,
                    storyboard_image_digest=staged_start_digest,
                    end_frame_image_digest=staged_end_digest,
                )
            )
            artifact_visual_basis = await asyncio.to_thread(
                lambda: build_storyboard_video_artifact_visual_basis(
                    resource_id=resource_id,
                    visual_prompt=requested_visual_prompt,
                    storyboard_image=provider_start_image,
                    end_frame_image=provider_end_image,
                    storyboard_image_digest=staged_start_digest,
                    end_frame_image_digest=staged_end_digest,
                    aspect_ratio=aspect_ratio,
                )
            )
            artifact_video_basis = compose_video_artifact_basis(
                visual=artifact_visual_basis,
                speech=artifact_speech.basis,
                duration=artifact_duration_basis,
            )

            def _build_checkpoint() -> StoryboardSubmissionCheckpoint:
                artifact_currency = VideoArtifactCurrencyFacts(
                    episode=artifact_episode,
                    request_duration_seconds=duration_seconds,
                    visual_basis=artifact_visual_basis,
                    speech_basis=artifact_speech.basis,
                    duration_basis=artifact_duration_basis,
                    video_basis=artifact_video_basis,
                    voice_style_speakers=artifact_speech.voice_style_speakers,
                    duration_tiers=artifact_duration_tiers,
                    reference_image_limit=None,
                    parent_version=generator.versions.get_current_version("videos", resource_id),
                )
                return StoryboardSubmissionCheckpoint.create(
                    task_id=task_id,
                    project_name=project_name,
                    script_file=script_file,
                    unit_id=resource_id,
                    generation_type="i2v",
                    provider_id=ctx.video.provider_model.provider_id,
                    provider_model_id=ctx.video.provider_model.model_id,
                    backend_model_id=ctx.video.backend_model,
                    endpoint_guard=ctx.video.endpoint,
                    prompt=prompt_text,
                    duration_seconds=duration_seconds,
                    aspect_ratio=aspect_ratio,
                    resolution=resolution,
                    generate_audio=requested_generate_audio,
                    audio_track=VideoAudioFacts(
                        request_facts.has_audio_track, request_facts.audio_switch_controllable
                    ).mode,
                    service_tier=service_tier,
                    seed=seed,
                    visual_basis_digest=visual_basis_digest,
                    artifact_currency=artifact_currency,
                    media=staged_media,
                    # 分镜首帧不占角色参考图下标，音频按提示词中的编号绑定。
                    reference_audio_targets=None,
                )

            async def _checkpoint_before_submit() -> Mapping[str, object]:
                await asyncio.to_thread(assert_current_artifact_input_claims_usable, project_path, formal_input_claims)
                checkpoint = await asyncio.to_thread(_build_checkpoint)
                await get_generation_queue().persist_execution_checkpoint(
                    checkpoint, project=project, request_basis=request_components.compose().digest
                )
                return checkpoint_version_metadata(checkpoint)

            checkpoint_hook = _checkpoint_before_submit
        except BaseException:
            await cleanup_staged_provider_media_async(
                project_path,
                task_id,
                release_remote=any(media.storage is not None for media in staged_media),
            )
            raise

    artifact_committer = (
        VideoArtifactCommitter(
            project_manager=get_project_manager(),
            project_name=project_name,
            project_path=project_path,
            versions=generator.versions,
            resource_type="videos",
            resource_id=resource_id,
            prompt=prompt_text,
        )
        if task_id is not None
        else None
    )
    try:
        await asyncio.to_thread(assert_current_artifact_input_claims_usable, project_path, formal_input_claims)
        if task_id is not None:
            _output_path, version, _, video_uri = await generator.generate_video_async(
                prompt=prompt_text,
                resource_type="videos",
                resource_id=resource_id,
                reference_sources=staged_source_paths(project_path, staged_media),
                frozen_images=staged_frozen_images(project_path, staged_media),
                start_image=provider_start_image,
                reference_audio_files=list(provider_audio.values()) or None,
                end_image=provider_end_image,
                aspect_ratio=aspect_ratio,
                duration_seconds=duration_seconds,
                resolution=resolution,
                task_id=task_id,
                before_submit=checkpoint_hook,
                formal_output=True,
                before_formal_commit=artifact_committer.prepare_selection if artifact_committer is not None else None,
                commit_formal_output=artifact_committer,
                seed=seed,
                service_tier=service_tier,
                visual_basis_digest=visual_basis_digest,
                billed_audio=request_facts.generate_audio,
                generate_audio=requested_generate_audio,
                draft=draft_requested,
                draft_binding=ctx.video.draft_binding,
                poll_timeout_seconds=poll_timeout_seconds,
                warnings=warnings,
            )
        else:
            async with freeze_protection_scope():
                direct_paths = [provider_start_image]
                if provider_end_image is not None:
                    direct_paths.append(provider_end_image)
                direct_descriptors = await run_sync_transaction(freeze_direct_images_sync, direct_paths)
                _output_path, version, _, video_uri = await generator.generate_video_async(
                    prompt=prompt_text,
                    resource_type="videos",
                    resource_id=resource_id,
                    reference_sources={str(path): path for path in direct_descriptors},
                    frozen_images=direct_descriptors,
                    start_image=provider_start_image,
                    reference_audio_files=list(provider_audio.values()) or None,
                    end_image=provider_end_image,
                    aspect_ratio=aspect_ratio,
                    duration_seconds=duration_seconds,
                    resolution=resolution,
                    task_id=None,
                    before_submit=checkpoint_hook,
                    formal_output=False,
                    before_formal_commit=None,
                    commit_formal_output=None,
                    seed=seed,
                    service_tier=service_tier,
                    visual_basis_digest=visual_basis_digest,
                    billed_audio=request_facts.generate_audio,
                    generate_audio=requested_generate_audio,
                    draft=draft_requested,
                    draft_binding=ctx.video.draft_binding,
                    poll_timeout_seconds=poll_timeout_seconds,
                    warnings=warnings,
                )

        async def _finalize() -> dict[str, Any]:
            return await finalize_video_task(
                project_name=project_name,
                script_file=script_file,
                project_path=project_path,
                resource_id=resource_id,
                version=version,
                video_uri=video_uri,
                generator=generator,
                warnings=warnings,
            )

        return await complete_video_artifact_commit(
            committer=artifact_committer,
            versions=generator.versions,
            resource_type="videos",
            resource_id=resource_id,
            version=version,
            video_uri=video_uri,
            finalize=_finalize,
            warnings=warnings,
        )
    finally:
        if artifact_committer is not None:
            await artifact_committer.release_admission_guard()
        if task_id is not None:
            await cleanup_staged_provider_media_async(
                project_path,
                task_id,
                release_remote=any(media.storage is not None for media in staged_media),
            )


async def finalize_video_task(
    *,
    project_name: str,
    script_file: str,
    project_path: Path,
    resource_id: str,
    version: int,
    video_uri: str | None,
    generator: Any,
    warnings: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Normal + resume 共用的 finalize 逻辑：写 scene asset + 抽缩略图 + 返回 result dict。

    ``warnings`` 为空时结果不带该键：读侧按「有没有这个键」判断这一版带不带提示，恒写一个空
    列表会让每一版都多出一个永远为空的形状。
    """

    def _update_video_metadata():
        get_project_manager().update_scene_asset(
            project_name=project_name,
            script_filename=script_file,
            scene_id=resource_id,
            asset_type="video_clip",
            asset_path=f"videos/scene_{resource_id}.mp4",
        )
        if video_uri:
            get_project_manager().update_scene_asset(
                project_name=project_name,
                script_filename=script_file,
                scene_id=resource_id,
                asset_type="video_uri",
                asset_path=video_uri,
            )

    await run_noninterruptible_sync(_update_video_metadata)

    video_file = project_path / f"videos/scene_{resource_id}.mp4"
    thumbnail_file = project_path / f"thumbnails/scene_{resource_id}.jpg"
    if await extract_video_thumbnail(video_file, thumbnail_file):
        await run_noninterruptible_sync(
            get_project_manager().update_scene_asset,
            project_name=project_name,
            script_filename=script_file,
            scene_id=resource_id,
            asset_type="video_thumbnail",
            asset_path=f"thumbnails/scene_{resource_id}.jpg",
        )
    else:
        await run_noninterruptible_sync(thumbnail_file.unlink, missing_ok=True)

    created_at = await run_noninterruptible_sync(
        lambda: generator.versions.get_versions("videos", resource_id)["versions"][-1]["created_at"]
    )

    return build_video_task_result(
        resource_type="videos",
        resource_id=resource_id,
        version=version,
        created_at=created_at,
        video_uri=video_uri,
        warnings=warnings,
    )


async def execute_asset_sheet_task(
    kind: str,
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
) -> dict[str, Any]:
    """资产图（角色、场景、道具、商品）：描述取自存储的条目，参考图与依据取自生成输入。"""

    def _load() -> tuple[dict[str, Any], Path, AssetSheetInput]:
        _project = get_project_manager().load_project(project_name)
        _project_path = get_project_manager().get_project_path(project_name)
        _generation_input = asset_sheet_input(
            _project,
            asset_type=kind,
            name=resource_id,
            observation=project_input_observation(_project_path),
        )
        if (_refusal := _generation_input.refusal) is not None:
            raise input_refusal_error(_refusal)
        from lib.generation.spec import asset_settings

        return asset_settings(_project, kind, resource_id), _project_path, _generation_input

    project, project_path, generation_input = await asyncio.to_thread(_load)
    context = await resolve_generation_context(
        project_name,
        payload,
        project=project,
        project_path=project_path,
        user_id=user_id,
        image=ImageLaneRequest(
            generation_type="i2i" if generation_input.references else "t2i",
            references=tuple(ref.visual for ref in generation_input.references),
        ),
    )
    ensure_dispatch_provider(claimed_provider_id, context.image.provider_model.provider_id)

    def _freeze() -> FrozenGenerationInput:
        return generation_input.freeze(
            max_reference_images=context.image.max_reference_images,
            model=context.image.backend_model,
            bind_claims=_originals_have_no_claims,
        )

    async with frozen_generation_input(_freeze, task_id=task_id) as frozen:
        return await run_asset_sheet_image_task(
            asset_type=kind,
            project_name=project_name,
            resource_id=resource_id,
            payload=payload,
            user_id=user_id,
            task_id=task_id,
            project=project,
            frozen=frozen,
            context=context,
            project_manager=get_project_manager(),
        )


def _originals_have_no_claims(
    claims: Sequence[ArtifactInputClaim], _content_digests: Mapping[str, str]
) -> tuple[ArtifactInputClaim, ...]:
    """资产图的参考图只有作者上传的原图，原图不是登记产物，没有 claim 要复核。"""

    if claims:
        raise ValueError("asset sheet references carry no artifact input claims")
    return ()


async def execute_grid_task(
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
) -> dict[str, Any]:
    """Execute a grid joint-image generation task.

    resource_id is the grid_id. Steps:
    1. Load GridGeneration (an already completed record ends the task without generating),
       set status to generating
    2. Generate the joint image via MediaGenerator (versioned as resource_type "grids")
    3. Mark completed; splitting into storyboard cells is a separate, explicit step
    """
    from lib.script.grid.grid_manager import GridManager
    from lib.script.grid.grid_resolution import grid_image_size
    from lib.script.grid.layout import grid_aspect_ratio_for
    from lib.script.grid.models import GridGeneration
    from lib.script.grid.prompt_builder import build_grid_prompt

    project_path = await asyncio.to_thread(get_project_manager().get_project_path, project_name)

    def _load_grid() -> tuple[GridManager, GridGeneration | None]:
        manager = GridManager(project_path)
        return manager, manager.get(resource_id)

    grid_manager, grid = await asyncio.to_thread(_load_grid)
    if grid is None:
        raise ValueError(f"grid not found: {resource_id}")
    project = await asyncio.to_thread(get_project_manager().load_project, project_name)
    from lib.artifacts.version_manager import VersionManager
    from lib.generation.result_sink import CandidateSelection

    candidate = CandidateSelection.current()
    if grid.status == "completed":
        matched_version: dict[str, Any] | None = None
        if candidate is not None and task_id is not None:
            versions_data = await asyncio.to_thread(VersionManager(project_path).get_versions, "grids", resource_id)
            matched_version = next((v for v in versions_data["versions"] if v.get("task_id") == task_id), None)
        if candidate is None or matched_version is not None:
            grid_path = f"grids/{resource_id}.png"
            resolver = await asyncio.to_thread(active_artifact_currency_resolver, project_path, project)
            comparison = await asyncio.to_thread(
                resolver.compare, ArtifactKey.episode_grid(grid.episode, resource_id), artifact_path=grid_path
            )
            if not comparison.usable:
                raise ValueError(f"grid {resource_id} is completed but its composite is not usable")
            logger.info("宫格已完成，跳过重复入队的生成任务: grid_id=%s task_id=%s", resource_id, task_id)
            if matched_version is not None:
                return {
                    "version": matched_version.get("version"),
                    "file_path": matched_version.get("file") or grid_path,
                    "created_at": matched_version.get("created_at"),
                    "resource_type": "grids",
                    "resource_id": resource_id,
                }
            return {"file_path": grid_path, "resource_type": "grids", "resource_id": resource_id}
    script = await run_sync_transaction(get_project_manager().load_script, project_name, grid.script_file)
    script_input = await asyncio.to_thread(
        resolve_usable_episode_script_input,
        project_path=project_path,
        project=project,
        script=script,
        script_filename=grid.script_file,
    )
    artifact_episode = script_input.episode
    if artifact_episode != grid.episode:
        raise ValueError(f"grid episode {grid.episode} does not match bound script episode {artifact_episode}")

    frozen_references: FrozenImageReferences | None = None
    status_before_claim, error_before_claim = grid.status, grid.error_message
    try:

        def _mark_generating() -> None:
            def _mutate(current: Any) -> None:
                if current.status != "completed":
                    current.status = "generating"
                    current.error_message = None

            grid_manager.update(resource_id, _mutate)

        await run_sync_transaction(_mark_generating)

        items, id_field, _char_field, _scene_field, _prop_field = get_storyboard_items(script)
        item_by_id = {str(item.get(id_field)): item for item in items if isinstance(item, dict)}
        if len(set(grid.scene_ids)) != len(grid.scene_ids):
            raise ValueError("grid scene identities must be unique")
        missing_members = [scene_id for scene_id in grid.scene_ids if scene_id not in item_by_id]
        if missing_members:
            raise ValueError(f"grid scenes are no longer present in the bound script: {missing_members}")

        try:
            project = resolve_grid_spec(project, script, grid.scene_ids)
        except GridImageModelMismatch as exc:
            raise QueuedGenerationError(
                GenerationProblem(code=exc.key, detail=translate(exc.key), action=GenerationAction.FIX_INPUT)
            ) from exc
        from lib.script.grid.models import ReferenceImage

        grid_input = await asyncio.to_thread(
            lambda: grid_references(
                project,
                script,
                member_ids=grid.scene_ids,
                observation=project_input_observation(project_path),
            )
        )
        if (grid_refusal := grid_input.refusal) is not None:
            raise input_refusal_error(grid_refusal)
        assembled = grid_input.references
        visual_references = [reference.visual for reference in assembled]
        currency_resolver = await asyncio.to_thread(active_artifact_currency_resolver, project_path, project)
        ctx = await resolve_generation_context(
            project_name,
            payload,
            project=project,
            project_path=project_path,
            user_id=user_id,
            image=ImageLaneRequest(
                generation_type="i2i" if assembled else "t2i", references=tuple(ref.visual for ref in assembled)
            ),
        )
        ensure_dispatch_provider(claimed_provider_id, ctx.image.provider_model.provider_id)

        require_reference_image_limit(visual_references, ctx.image.max_reference_images, model=ctx.image.backend_model)

        def _freeze_references() -> FrozenImageReferences:
            nonlocal frozen_references
            frozen_references = freeze_image_references(
                [reference.visual.path for reference in assembled] or None,
                visual_references,
                model=ctx.image.backend_model,
            )
            return frozen_references

        async with freeze_protection_scope(holder_id=task_id):
            frozen_references = await run_sync_transaction(_freeze_references)
            formal_claims = list(
                await asyncio.to_thread(
                    bind_artifact_input_claims_to_frozen_visuals,
                    project_path=project_path,
                    resolver=currency_resolver,
                    claims=[
                        script_input.claim,
                        *(reference.claim for reference in assembled if reference.claim is not None),
                    ],
                    source_references=visual_references,
                    frozen_references=frozen_references.visual_references,
                )
            )
            reference_images = frozen_references.reference_images
            grid_refs: list[ReferenceImage] = []
            for reference in assembled:
                visual = reference.visual
                if visual.logical_type is None or visual.logical_id is None:
                    raise ValueError(f"grid reference has no asset identity: {reference.artifact_path}")
                grid_refs.append(
                    ReferenceImage(path=reference.artifact_path, name=visual.logical_id, ref_type=visual.logical_type)
                )

            def _save_refs() -> None:
                def _mutate(current: Any) -> None:
                    if current.status != "completed":
                        current.reference_images = list(grid_refs)

                grid_manager.update(resource_id, _mutate)

            await run_sync_transaction(_save_refs)

            members = tuple(
                GridStoryboardVisual(
                    resource_id=scene_id,
                    image_prompt=item_by_id[scene_id].get("image_prompt"),
                    video_prompt=item_by_id[scene_id].get("video_prompt"),
                )
                for scene_id in grid.scene_ids
            )
            member_aspect_ratio = grid.video_aspect_ratio or get_aspect_ratio(project, "storyboards")
            grid_aspect_ratio = grid_aspect_ratio_for(grid.rows, grid.cols, member_aspect_ratio)
            prompt_text = build_grid_prompt(
                scenes=[item_by_id[scene_id] for scene_id in grid.scene_ids],
                id_field=id_field,
                rows=grid.rows,
                cols=grid.cols,
                style=normalize_style_value(project.get("style")),
                style_description=normalize_style_value(project.get("style_description")),
                aspect_ratio=member_aspect_ratio,
                grid_aspect_ratio=grid_aspect_ratio,
                references=frozen_references.visual_references,
            )
            grid_basis = build_grid_composite_visual_basis(
                group_id=grid.id,
                members=members,
                rows=grid.rows,
                columns=grid.cols,
                style=str(project.get("style") or ""),
                style_description=project_basis_style_description(project),
                grid_aspect_ratio=grid_aspect_ratio,
                references=frozen_references.visual_references,
                asset_names=project_basis_records_asset_names(project),
            )
            generator = ctx.generator
            aspect_ratio = grid_aspect_ratio

            def _save_execution_meta() -> None:
                def _mutate(current: Any) -> None:
                    if current.status != "completed":
                        current.provider = ctx.image.provider_model.provider_id
                        current.model = ctx.image.backend_model
                        current.prompt = prompt_text

                grid_manager.update(resource_id, _mutate)

            await run_sync_transaction(_save_execution_meta)
            image_size = grid_image_size(
                ctx.image.resolution, ctx.image.provider_model.provider_id, ctx.image.backend_model
            )
            formal_outcomes: list[FormalImageCommitOutcome] = []

            await asyncio.to_thread(assert_current_artifact_input_claims_usable, project_path, formal_claims)

            async def _before_submit() -> None:
                await asyncio.to_thread(assert_current_artifact_input_claims_usable, project_path, formal_claims)

            await get_generation_queue().refresh_running_request(
                task_id, project, ctx.image.provider_model, grid_basis.digest
            )
            async with formal_commit(project_name):
                await generator.generate_image_async(
                    prompt=prompt_text,
                    resource_type="grids",
                    resource_id=resource_id,
                    reference_images=reference_images,
                    reference_sources=frozen_references.source_paths,
                    frozen_images=frozen_references.descriptors,
                    aspect_ratio=aspect_ratio,
                    image_size=image_size,
                    quality=ctx.image.quality,
                    before_submit=_before_submit,
                    formal_output=True,
                    task_id=task_id,
                    commit_formal_output=grid_formal_image_callback(
                        project_path=project_path,
                        grid_manager=grid_manager,
                        grid=grid,
                        resource_id=resource_id,
                        prompt=str(prompt_text),
                        versions=generator.versions,
                        task_id=task_id,
                        basis=grid_basis,
                        outcome_box=formal_outcomes,
                    ),
                )

            outcome = formal_outcomes[0]

    except DispatchProviderChanged:

        def _restore_status_before_claim() -> None:
            def _mutate(restored: Any) -> None:
                if restored.status != "completed":
                    restored.status = status_before_claim
                    restored.error_message = error_before_claim

            grid_manager.update(resource_id, _mutate)

        await run_sync_transaction(_restore_status_before_claim)
        raise
    except GenerationTargetDeletedError:
        raise
    except Exception as exc:
        failure_text = encode_grid_task_failure(exc)

        def _record_failure() -> None:
            def _mutate(failed: Any) -> None:
                if failed.status != "completed":
                    failed.status = "failed"
                    failed.error_message = failure_text

            grid_manager.update(resource_id, _mutate)

        await run_sync_transaction(_record_failure)
        raise
    finally:
        if frozen_references is not None:
            await frozen_references.acleanup()

    grid_result: dict[str, Any] = {
        "version": outcome.version,
        "file_path": outcome.historical_path or f"grids/{resource_id}.png",
        "created_at": outcome.created_at,
        "resource_type": "grids",
        "resource_id": resource_id,
    }
    return grid_result


_TASK_EXECUTORS = {
    "storyboard": execute_storyboard_task,
    "video": execute_video_task,
    "tts": execute_tts_task,
    "voice_sample": execute_character_voice_sample_task,
    **{t: partial(execute_asset_sheet_task, t) for t in ASSET_SPECS},
    "grid": execute_grid_task,
    "reference_video": execute_reference_video_task,
    "image_edit": execute_image_edit_task,
    **{derivative_task_type(t): partial(execute_derivative_sheet_task, t) for t in DERIVATIVE_ASSET_TYPES},
}


async def execute_generation_task(task: dict[str, Any], *, claimed_provider_id: str | None = None) -> dict[str, Any]:
    task_type = task.get("task_type")
    project_name = task.get("project_name")
    resource_id = str(task.get("resource_id"))
    payload = task.get("payload") or {}
    user_id = task.get("user_id", DEFAULT_USER_ID)
    queue_task_id = task.get("task_id")
    video_poll_timeout_seconds = int(task.get("video_poll_timeout_seconds", DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS))

    if task_type in ("free_image", "free_video"):
        from lib.generation.free_generation import execute_free

        return await execute_free(task)
    if not project_name:
        raise ValueError("task.project_name is required")
    if not task_type:
        raise ValueError("task.task_type is required")

    executor = _TASK_EXECUTORS.get(task_type)
    if is_render_task_type(task_type):
        return await execute_render_task(task)
    if executor is None:
        raise ValueError(f"unsupported task_type: {task_type}")

    from lib.generation.free_generation import stage_formal_references

    with (
        project_change_source("worker"),
        claimed_media_task.set(task),
        generation_options.set(payload.get("generation_options", {})),
    ):
        try:
            async with stage_formal_references(project_name):
                if task_type in ("video", "reference_video"):
                    result = await executor(
                        project_name,
                        resource_id,
                        payload,
                        script_file=task.get("script_file"),
                        user_id=user_id,
                        task_id=queue_task_id,
                        claimed_provider_id=claimed_provider_id,
                        poll_timeout_seconds=video_poll_timeout_seconds,
                    )
                else:
                    result = await executor(
                        project_name,
                        resource_id,
                        payload,
                        user_id=user_id,
                        task_id=queue_task_id,
                        claimed_provider_id=claimed_provider_id,
                    )
        except GenerationTargetDeletedError as deleted:
            return deleted.result
        await run_noninterruptible_sync(
            emit_generation_success_batch,
            task_type=task_type,
            project_name=project_name,
            resource_id=resource_id,
            payload=payload,
        )
        return result
