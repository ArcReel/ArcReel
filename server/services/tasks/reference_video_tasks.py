"""参考生视频 executor。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from arcreel_market_core.video_backend_contract import VideoAudioFacts, VideoCapabilityError
from lib.artifacts.artifact_activation import (
    assert_current_artifact_input_claims_usable,
    resolve_usable_episode_script_input,
)
from lib.artifacts.artifact_manifest import ArtifactInputClaim, compose_video_artifact_basis
from lib.artifacts.generation_input import PROMPT_PENDING_CODE
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.artifacts.video_visual_provenance import build_reference_video_visual_basis, resolve_video_aspect_ratio
from lib.artifacts.visual_artifact_provenance import (
    build_reference_video_artifact_visual_basis,
    project_basis_style_description,
)
from lib.asset_library.generation_inputs import ReferenceAssetChoice, ReferenceImageSource, reference_image_sources
from lib.backends.backend_runtime import read_video_image_slots
from lib.backends.provider_assets import ProviderInputImageRejectedError
from lib.config.resolver import VideoGenerationType
from lib.config.service import DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS
from lib.db.base import DEFAULT_USER_ID
from lib.generation.generation_queue import (
    ensure_dispatch_provider,
    get_generation_queue,
    without_reference_video_execution_identity,
)
from lib.generation.request_identity import video_request_components
from lib.generation.video_request_facts import (
    DEFAULT_PLANNED_DURATION_SECONDS,
    VideoRequestFacts,
    VideoRequestFactsFailure,
)
from lib.generation.video_result import build_video_task_result
from lib.infra.api_errors import ConflictError
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.path_safety import safe_join
from lib.infra.thumbnail import extract_video_thumbnail
from lib.material.frozen_images import freeze_direct_images_sync, freeze_protection_scope
from lib.project.project_manager import get_project_manager
from lib.script.reference_video.artifact_selection import CurrentReferenceAssets
from lib.script.reference_video.execution_checkpoint import (
    ProviderAssetReference,
    ProviderMediaInput,
    ReferenceSubmissionCheckpoint,
    StagedProviderMedia,
    checkpoint_version_metadata,
    cleanup_staged_provider_media_async,
    stage_provider_media,
    stage_provider_media_for_task,
    staged_frozen_images,
    staged_media_path,
    staged_source_paths,
)
from lib.script.reference_video.prompt_render import (
    RenderedUnitPrompt,
    render_video_unit_prompt,
    resolve_reference_audio_paths,
)
from lib.script.reference_video.provider_asset_links import lane_asset_link_check
from lib.script.reference_video.request_projection import (
    ReferenceProjectionBlockedError,
    ReferenceRequestOptions,
    ReferenceUnitRequestProjector,
    ResolvedReferenceAsset,
    VideoRequestFactsResult,
    hydrate_reference_assets,
    resolve_reference_assets,
    unit_reference_declarations,
)
from lib.script.reference_video.units import reference_video_bucket
from lib.script.reference_video.voice_settings import VoiceRenderSettings
from lib.script.script_editor import ScriptEditError
from lib.script.script_models import ReferenceResource, is_pending_authoring
from lib.speech.character_voice import character_voice_binding
from lib.speech.speech_artifact_provenance import build_video_duration_basis
from lib.speech.speech_composition import admit_script_unit, video_unit_replan_problems
from server.services.currency.video_artifact_currency import (
    VideoArtifactCommitter,
    complete_video_artifact_commit,
    freeze_video_speech_facts,
)
from server.services.tasks.generation_context import VideoLaneRequest, resolve_generation_context

logger = logging.getLogger(__name__)


ResolvedReferenceImage = ResolvedReferenceAsset


async def _stage_provider_media_for_task(
    project_path: Path,
    task_id: str,
    inputs: tuple[ProviderMediaInput, ...],
) -> tuple[StagedProviderMedia, ...]:
    """Bind the shared cancellation-safe staging operation to this module's patchable sync seam."""

    return await stage_provider_media_for_task(project_path, task_id, inputs, stage=stage_provider_media)


def _render_unit_prompt(
    unit: dict,
    project: dict,
    settings: VoiceRenderSettings,
    *,
    request_references: list[ReferenceResource] | None = None,
) -> RenderedUnitPrompt:
    """把 unit 的书写文稿渲染成三段论 backend prompt（见 ``lib.script.reference_video.prompt_render``）。

    负向约束由 ``reference_video/unit`` 模版第三段的 ``Avoid`` 行承担，本路径不追加反向尾词；
    ``storyboard/video`` 模版的 ``Avoid`` 行只服务图生视频路径。

    空提示词的*结构校验*已上移到入队守卫点（``TaskSpec.from_request``），两条入队路径
    （WebUI / SDK）在入队时即拒绝空提示词。此处保留一道防御性空检查，因为参考生视频的
    提示词源是*可变*的 script 文件且执行期从新读取（队列 dedup 不看 payload，无法靠入队
    快照兜底）：若提示词在入队后被改空、或在途遗留任务漏过守卫，这道检查避免空提示词被
    机器生成的第一/三段撑成非空文本绕过 backend 的空值保护、白白消耗付费配额。检查落在
    *引用语法文本*而非渲染结果上——三段论渲染恒产出非空第三段，渲染后已无从判别。

    """
    return render_video_unit_prompt(
        unit,
        project,
        settings,
        request_references=request_references,
    )


def default_unit_duration(request_facts: VideoRequestFactsResult, project: dict) -> int:
    """新建 unit 的默认时长（秒）：项目偏好 > 收窄后的最短档位 > 兜底。

    档位取视频请求事实收窄后的 ``allowed_durations``，使新建单元拿到的秒数落在它真正被生成时
    能申请到的档位内。项目偏好不是当前档位成员时（换模型后配置漂移）不采信，退到最短档；事实
    解析不出或时长由端点固定（没有档位可取）时退到共享规划基准，与执行层读不到
    unit 时长时的兜底值同源。
    """
    if isinstance(request_facts, VideoRequestFactsFailure) or not request_facts.allowed_durations:
        return DEFAULT_PLANNED_DURATION_SECONDS
    durations = request_facts.allowed_durations
    preferred = project.get("default_duration")
    if isinstance(preferred, int) and not isinstance(preferred, bool) and preferred in durations:
        return preferred
    return min(durations)


def _build_reference_audio_wiring(
    rendered: RenderedUnitPrompt,
    audio_paths: dict[str, Path],
    *,
    reference_audio_per_image: bool,
) -> tuple[list[Path], list[int] | None]:
    """把渲染产物的 ``audio_speakers``（+ 图号对齐下标）组装成请求字段，narration/drama 与 ad
    共用同一份组装口径。

    ``reference_audio_per_image`` 为 True 时（backend 要求音频逐段挂在具体参考素材项上），
    渲染层已按 ``VoiceRenderSettings.requires_reference_image`` 门控排除无参考图的 speaker，
    ``audio_speaker_reference_index`` 此时不应再有 None——仍按下标同时过滤两个列表而非直接
    zip 全量，是为了在渲染层与本处口径将来漂移时，两个列表始终等长同序，不会因为其中一个
    多出未过滤的 None 项而导致音频与参考图下标错位、静默绑错角色。
    """
    if reference_audio_per_image:
        paired = [
            (audio_paths[name], idx)
            for name, idx in zip(rendered.audio_speakers, rendered.audio_speaker_reference_index, strict=True)
            if idx is not None
        ]
        return [path for path, _ in paired], [idx for _, idx in paired]
    return [audio_paths[name] for name in rendered.audio_speakers], None


def reference_video_visual_basis_digest(
    *,
    project: dict[str, Any],
    project_path: Path,
    unit: dict[str, Any],
    request_assets: Sequence[ResolvedReferenceAsset],
    request_facts: VideoRequestFacts,
) -> str:
    """Hash the exact projected reference request and every prompt-affecting input."""

    audio_paths = resolve_reference_audio_paths(project, project_path)
    rendered = render_video_unit_prompt(
        unit,
        project,
        VoiceRenderSettings.from_request_facts(request_facts, audio_ready=audio_paths),
        request_references=[asset.reference for asset in request_assets],
    )
    if request_facts.reference_audio_per_image:
        audio_wiring = [
            (speaker, target)
            for speaker, target in zip(
                rendered.audio_speakers,
                rendered.audio_speaker_reference_index,
                strict=True,
            )
            if target is not None
        ]
        audio_speakers = [speaker for speaker, _target in audio_wiring]
        audio_targets: list[int] | None = [target for _speaker, target in audio_wiring]
    else:
        audio_speakers = list(rendered.audio_speakers)
        audio_targets = None
    return materialized_reference_video_visual_basis_digest(
        rendered_prompt=rendered.prompt,
        aspect_ratio=resolve_video_aspect_ratio(project),
        reference_images=[asset.path for asset in request_assets],
        request_assets=request_assets,
        reference_audio_files=[audio_paths[speaker] for speaker in audio_speakers],
        reference_audio_speakers=audio_speakers,
        reference_audio_targets=audio_targets,
        request_facts=request_facts,
    )


def materialized_reference_video_visual_basis_digest(
    *,
    rendered_prompt: object,
    aspect_ratio: object,
    reference_images: Sequence[Path],
    reference_image_digests: Sequence[str | None] | None = None,
    request_assets: Sequence[ResolvedReferenceAsset],
    reference_audio_files: Sequence[Path],
    reference_audio_speakers: Sequence[str],
    reference_audio_targets: Sequence[int] | None,
    request_facts: VideoRequestFacts,
) -> str:
    """Hash a fully rendered request against the exact media bytes that will be submitted."""

    return build_reference_video_visual_basis(
        rendered_prompt=rendered_prompt,
        aspect_ratio=aspect_ratio,
        reference_images=reference_images,
        reference_image_digests=reference_image_digests,
        reference_descriptors=[
            {
                "type": asset.reference.type,
                "name": asset.reference.name,
                "kind": asset.kind,
            }
            for asset in request_assets
        ],
        reference_audio_files=reference_audio_files,
        reference_audio_speakers=reference_audio_speakers,
        reference_audio_targets=reference_audio_targets,
        request_context={
            "capability": request_facts.generation_type,
            "provider_id": request_facts.provider_id,
            "model_id": request_facts.model_id,
            "resolution": request_facts.resolution,
            "max_reference_images": request_facts.max_reference_images,
            "generate_audio": request_facts.generate_audio,
            "requested_generate_audio": request_facts.requested_generate_audio,
            "has_audio_track": request_facts.has_audio_track,
            "audio_switch_controllable": request_facts.audio_switch_controllable,
            "voice_consistency": request_facts.voice_consistency,
            "max_reference_audio_count": request_facts.max_reference_audio_count,
            "reference_audio_per_image": request_facts.reference_audio_per_image,
        },
    ).digest


def _asset_uris(choices: Sequence[ReferenceAssetChoice | None]) -> list[str | None] | None:
    """与实发参考图同序的素材引用；没有一张以素材引用发出时为 None，请求与未接入素材库时完全一致。"""
    if all(choice is None for choice in choices):
        return None
    return [choice.asset_uri if choice is not None else None for choice in choices]


async def _named_rejection[T](entries: Sequence[ResolvedReferenceAsset], call: Awaitable[T]) -> T:
    """供应商拒绝输入图片且能确定是哪一张时，按提示词里的图片编号点名那张资产图或衍生图。"""
    try:
        return await call
    except ProviderInputImageRejectedError as exc:
        index = exc.reference_index
        if index is None or not 0 <= index < len(entries):
            raise
        raise exc.name_reference(index=index + 1, name=str(entries[index].reference.name)) from exc


async def execute_reference_video_task(
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    script_file: str | None = None,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
    poll_timeout_seconds: int = DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS,
    stage_media_for_task: Callable[
        [Path, str, tuple[ProviderMediaInput, ...]], Awaitable[tuple[StagedProviderMedia, ...]]
    ]
    | None = None,
) -> dict[str, Any]:
    """处理一个 reference_video unit 的生成。

    resource_id 即 unit_id（E{集}U{序号}）；所有创作类型都从自包含 ``video_units`` 读取。
    """
    payload_script_file = payload.get("script_file")
    if script_file is None and isinstance(payload_script_file, str):
        script_file = payload_script_file
    if not isinstance(script_file, str) or not script_file:
        raise ValueError("script_file is required for reference_video task")

    def _load():
        pm = get_project_manager()
        project = pm.load_project(project_name)
        project_path = pm.get_project_path(project_name)
        script = pm.load_script(project_name, script_file)
        script_input = resolve_usable_episode_script_input(
            project_path=project_path,
            project=project,
            script=script,
            script_filename=script_file,
        )
        units = script.get("video_units") or []
        unit = next((u for u in units if isinstance(u, dict) and u.get("unit_id") == resource_id), None)
        if unit is None:
            raise ValueError(f"unit not found: {resource_id}")
        if is_pending_authoring(unit):
            raise ConflictError(PROMPT_PENDING_CODE, segment_id=resource_id)
        if video_unit_replan_problems(unit):
            raise ValueError(f"unit needs replanning: {resource_id}")
        declared_references = unit_reference_declarations(project, unit)
        resolved_assets = resolve_reference_assets(project, project_path, unit)
        asset_availability = CurrentReferenceAssets(project_path, project)
        hydration = hydrate_reference_assets(declared_references, resolved_assets, asset_availability)
        request_components = (
            video_request_components(project_path, project, unit, "video_units", resource_id)
            if task_id is not None
            else None
        )
        return (
            project,
            project_path,
            script,
            unit,
            script_input,
            resolved_assets,
            asset_availability,
            hydration,
            request_components,
        )

    (
        project,
        project_path,
        script,
        unit,
        script_input,
        resolved_assets,
        asset_availability,
        hydration,
        request_components,
    ) = await run_sync_transaction(_load)

    execution_generation_type = reference_video_bucket(
        with_references=bool(hydration.available or hydration.unreadable_files)
    )
    execution_payload = without_reference_video_execution_identity(payload)
    request_options = ReferenceRequestOptions.from_payload(payload, legacy_duration_confirmed=True)
    ctx = await resolve_generation_context(
        project_name,
        execution_payload,
        project=project,
        user_id=user_id,
        video=VideoLaneRequest(generation_type=execution_generation_type, route="reference_video"),
    )
    generator = ctx.generator
    video = ctx.video
    actual_provider_id = video.provider_model.provider_id
    ensure_dispatch_provider(claimed_provider_id, actual_provider_id)
    model_name = video.backend_model

    lane_request_facts = video.request_facts
    if lane_request_facts is None:
        raise RuntimeError("reference video lane is missing its request facts")

    async def _lane_request_facts(generation_type: VideoGenerationType) -> VideoRequestFactsResult:
        if generation_type != execution_generation_type:
            return VideoRequestFactsFailure("reference_capability_unavailable", (("capability", generation_type),))
        return lane_request_facts

    asset_links = lane_asset_link_check(choose=generator.choose_reference_image_assets, project_path=project_path)
    projection = await ReferenceUnitRequestProjector(
        _lane_request_facts, asset_availability, asset_links
    ).project_current(
        project=project,
        script=script,
        unit=unit,
        resolved_assets=resolved_assets,
        options=request_options,
    )
    if projection.blocking_problems:
        raise ReferenceProjectionBlockedError(projection.blocking_problems[0])
    if projection.request_duration is None:
        raise ValueError("reference request projection has no duration tier")

    constrained_entries = list(projection.request_assets)
    formal_input_claims = (script_input.claim,)
    if task_id is None:
        formal_input_claims = (
            script_input.claim,
            *await asyncio.to_thread(asset_availability.snapshot_selected_claims, constrained_entries),
        )
    constrained_refs = [entry.path for entry in constrained_entries]
    aspect_ratio = resolve_video_aspect_ratio(project)
    request_facts: VideoRequestFacts | None = projection.request_facts
    if request_facts is None:
        raise RuntimeError("allowed reference request is missing its request facts")
    resolution = request_facts.resolution

    def _current_visual_basis_digest() -> str:
        try:
            return reference_video_visual_basis_digest(
                project=project,
                project_path=project_path,
                unit=unit,
                request_assets=constrained_entries,
                request_facts=request_facts,
            )
        except OSError as exc:
            if not exc.filename or Path(exc.filename) not in constrained_refs:
                raise
            read_video_image_slots(None, None, constrained_refs, model_name)
            raise VideoCapabilityError(
                "video_reference_images_unreadable", model=model_name, names=Path(exc.filename).name
            ) from exc

    visual_basis_digest = await asyncio.to_thread(_current_visual_basis_digest)
    effective_duration = projection.request_duration.seconds
    warnings: list[dict[str, Any]] = []
    duration_warning = projection.request_duration.warning(provider=actual_provider_id, model=model_name)
    if duration_warning is not None:
        warnings.append(duration_warning)

    audio_paths = await asyncio.to_thread(resolve_reference_audio_paths, project, project_path)
    voice_settings = VoiceRenderSettings.from_request_facts(request_facts, audio_ready=audio_paths)
    rendered = _render_unit_prompt(
        unit,
        project,
        voice_settings,
        request_references=[entry.reference for entry in constrained_entries],
    )
    rendered_prompt = rendered.prompt
    reference_audio_files, reference_audio_targets = _build_reference_audio_wiring(
        rendered, audio_paths, reference_audio_per_image=voice_settings.requires_reference_image
    )
    warnings = [*warnings, *rendered.warnings]

    provider_refs = constrained_refs
    provider_audio = reference_audio_files or None
    staged_media: tuple[StagedProviderMedia, ...] = ()
    checkpoint_hook: Callable[[], Awaitable[Mapping[str, object] | None]] | None = None
    asset_choices: tuple[ReferenceAssetChoice | None, ...] = ()
    if task_id is None:
        asset_choices = await generator.choose_reference_image_assets(
            await asyncio.to_thread(
                reference_image_sources,
                project_path,
                [(entry.path, str(entry.reference.name)) for entry in constrained_entries],
            )
        )
    if task_id is not None:
        assert request_components is not None
        artifact_episode = script_input.episode
        artifact_speech_preparation = admit_script_unit("video_units", unit).preparation
        artifact_duration_basis = build_video_duration_basis(effective_duration)
        image_inputs = tuple(
            ProviderMediaInput(
                path=entry.path,
                role="reference_image",
                logical_type=entry.reference.type,
                logical_name=str(entry.reference.name),
                kind=entry.kind,
            )
            for entry in constrained_entries
        )
        if reference_audio_targets is None:
            audio_names = rendered.audio_speakers
            audio_target_values: list[int | None] = [None] * len(reference_audio_files)
        else:
            audio_names = [
                name
                for name, target in zip(
                    rendered.audio_speakers,
                    rendered.audio_speaker_reference_index,
                    strict=True,
                )
                if target is not None
            ]
            audio_target_values = list(reference_audio_targets)
        audio_inputs = tuple(
            ProviderMediaInput(
                path=path,
                role="reference_audio",
                logical_type="speaker",
                logical_name=name,
                kind="voice_reference",
                target_index=target,
            )
            for name, path, target in zip(audio_names, reference_audio_files, audio_target_values, strict=True)
        )
        audio_targets_tuple = tuple(reference_audio_targets) if reference_audio_targets is not None else None
        stage = stage_media_for_task or _stage_provider_media_for_task
        staged_media = await stage(project_path, task_id, image_inputs + audio_inputs)
        try:
            staged_reference_digests = {
                media.source_locator: media.sha256 for media in staged_media if media.role == "reference_image"
            }

            def _bind_staged_media() -> tuple[tuple[ArtifactInputClaim, ...], list[Path], list[Path], list[str]]:
                claims = (
                    script_input.claim,
                    *asset_availability.snapshot_selected_claims(
                        constrained_entries,
                        staged_content_digests=staged_reference_digests,
                    ),
                )
                image_media = [media for media in staged_media if media.role == "reference_image"]
                image_paths = [staged_media_path(project_path, media) for media in image_media]
                image_digests = [media.sha256 for media in image_media]
                audio_paths = [
                    safe_join(project_path, media.staged_locator, require_file=True)
                    for media in staged_media
                    if media.role == "reference_audio" and media.staged_locator is not None
                ]
                return claims, image_paths, audio_paths, image_digests

            formal_input_claims, provider_refs, staged_audio_paths, staged_image_digests = await asyncio.to_thread(
                _bind_staged_media
            )
            asset_choices = await generator.choose_reference_image_assets(
                [
                    ReferenceImageSource(locator=media.source_locator, sha256=media.sha256, name=media.logical_name)
                    for media in staged_media
                    if media.role == "reference_image"
                ]
            )
            provider_asset_references = tuple(
                ProviderAssetReference(
                    media_index=index, content_version_id=choice.content_version_id, asset_uri=choice.asset_uri
                )
                for index, choice in enumerate(asset_choices)
                if choice is not None
            )
            provider_audio = staged_audio_paths or None
            visual_basis_digest = await asyncio.to_thread(
                materialized_reference_video_visual_basis_digest,
                rendered_prompt=rendered_prompt,
                aspect_ratio=aspect_ratio,
                reference_images=provider_refs,
                reference_image_digests=staged_image_digests,
                request_assets=constrained_entries,
                reference_audio_files=staged_audio_paths,
                reference_audio_speakers=audio_names,
                reference_audio_targets=reference_audio_targets,
                request_facts=request_facts,
            )
            staged_request_assets = tuple(
                replace(entry, path=path) for entry, path in zip(constrained_entries, provider_refs, strict=True)
            )
            artifact_visual_basis = await asyncio.to_thread(
                lambda: build_reference_video_artifact_visual_basis(
                    unit=unit,
                    request_assets=staged_request_assets,
                    style=project.get("style"),
                    style_description=project_basis_style_description(project),
                    aspect_ratio=aspect_ratio,
                    reference_digests=staged_image_digests,
                )
            )
            staged_audio = dict(zip(audio_names, staged_audio_paths, strict=True))
            if staged_audio and character_voice_binding(project) == "reference_audio":
                # 原稿保留计划时长和完整引用，实发角色的音频只认暂存字节。
                request_speech = await asyncio.to_thread(
                    freeze_video_speech_facts,
                    artifact_speech_preparation,
                    characters=project.get("characters"),
                    include_voice_styles=False,
                    reference_audio_paths=audio_paths | staged_audio,
                )
                request_components = replace(request_components, speech=request_speech.basis)
            artifact_speech = await asyncio.to_thread(
                freeze_video_speech_facts,
                artifact_speech_preparation,
                characters=project.get("characters"),
                include_voice_styles=not voice_settings.is_silent,
                reference_audio_paths=staged_audio,
            )
            artifact_video_basis = compose_video_artifact_basis(
                visual=artifact_visual_basis,
                speech=artifact_speech.basis,
                duration=artifact_duration_basis,
            )
            artifact_duration_tiers = tuple(sorted({effective_duration, *request_facts.allowed_durations}))

            def _build_checkpoint() -> ReferenceSubmissionCheckpoint:
                artifact_currency = VideoArtifactCurrencyFacts(
                    episode=artifact_episode,
                    request_duration_seconds=effective_duration,
                    visual_basis=artifact_visual_basis,
                    speech_basis=artifact_speech.basis,
                    duration_basis=artifact_duration_basis,
                    video_basis=artifact_video_basis,
                    voice_style_speakers=artifact_speech.voice_style_speakers,
                    duration_tiers=artifact_duration_tiers,
                    reference_image_limit=request_facts.max_reference_images,
                    parent_version=generator.versions.get_current_version("reference_videos", resource_id),
                )
                return ReferenceSubmissionCheckpoint.create(
                    task_id=task_id,
                    project_name=project_name,
                    script_file=script_file,
                    unit_id=resource_id,
                    generation_type=execution_generation_type,
                    provider_id=video.provider_model.provider_id,
                    provider_model_id=video.provider_model.model_id,
                    backend_model_id=video.backend_model,
                    endpoint_guard=video.endpoint,
                    prompt=rendered_prompt,
                    duration_seconds=effective_duration,
                    aspect_ratio=aspect_ratio,
                    resolution=resolution,
                    generate_audio=request_facts.requested_generate_audio,
                    audio_track=VideoAudioFacts(
                        request_facts.has_audio_track, request_facts.audio_switch_controllable
                    ).mode,
                    service_tier="default",
                    seed=None,
                    visual_basis_digest=visual_basis_digest,
                    artifact_currency=artifact_currency,
                    media=staged_media,
                    reference_audio_targets=audio_targets_tuple,
                    provider_asset_references=provider_asset_references,
                )

            async def _checkpoint_before_submit() -> Mapping[str, object]:
                await asyncio.to_thread(
                    assert_current_artifact_input_claims_usable,
                    project_path,
                    formal_input_claims,
                )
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
            resource_type="reference_videos",
            resource_id=resource_id,
            prompt=rendered_prompt,
        )
        if task_id is not None
        else None
    )
    try:
        await asyncio.to_thread(
            assert_current_artifact_input_claims_usable,
            project_path,
            formal_input_claims,
        )
        if task_id is not None:
            output_path, version, _, video_uri = await _named_rejection(
                constrained_entries,
                generator.generate_video_async(
                    prompt=rendered_prompt,
                    resource_type="reference_videos",
                    resource_id=resource_id,
                    reference_images=provider_refs,
                    reference_sources=staged_source_paths(project_path, staged_media),
                    frozen_images=staged_frozen_images(project_path, staged_media),
                    reference_image_asset_uris=_asset_uris(asset_choices),
                    reference_audio_files=provider_audio,
                    reference_audio_targets=reference_audio_targets,
                    aspect_ratio=aspect_ratio,
                    duration_seconds=effective_duration,
                    resolution=resolution,
                    task_id=task_id,
                    before_submit=checkpoint_hook,
                    formal_output=True,
                    before_formal_commit=artifact_committer.prepare_selection
                    if artifact_committer is not None
                    else None,
                    commit_formal_output=artifact_committer,
                    visual_basis_digest=visual_basis_digest,
                    billed_audio=request_facts.generate_audio,
                    generate_audio=request_facts.requested_generate_audio,
                    poll_timeout_seconds=poll_timeout_seconds,
                    warnings=warnings,
                ),
            )
        else:
            async with freeze_protection_scope():
                direct_descriptors = await run_sync_transaction(freeze_direct_images_sync, provider_refs)
                output_path, version, _, video_uri = await _named_rejection(
                    constrained_entries,
                    generator.generate_video_async(
                        prompt=rendered_prompt,
                        resource_type="reference_videos",
                        resource_id=resource_id,
                        reference_images=provider_refs,
                        reference_sources={str(path): path for path in direct_descriptors},
                        frozen_images=direct_descriptors,
                        reference_image_asset_uris=_asset_uris(asset_choices),
                        reference_audio_files=provider_audio,
                        reference_audio_targets=reference_audio_targets,
                        aspect_ratio=aspect_ratio,
                        duration_seconds=effective_duration,
                        resolution=resolution,
                        task_id=None,
                        before_submit=checkpoint_hook,
                        formal_output=False,
                        before_formal_commit=None,
                        commit_formal_output=None,
                        visual_basis_digest=visual_basis_digest,
                        billed_audio=request_facts.generate_audio,
                        generate_audio=request_facts.requested_generate_audio,
                        poll_timeout_seconds=poll_timeout_seconds,
                        warnings=warnings,
                    ),
                )

        async def _finalize() -> dict[str, Any]:
            return await finalize_reference_video_unit(
                project_name=project_name,
                script_file=script_file,
                project_path=project_path,
                resource_id=resource_id,
                output_path=output_path,
                version=version,
                video_uri=video_uri,
                versions=generator.versions,
                warnings=warnings,
            )

        return await complete_video_artifact_commit(
            committer=artifact_committer,
            versions=generator.versions,
            resource_type="reference_videos",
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


def apply_unit_video_assets(
    script: dict,
    resource_id: str,
    *,
    video_uri: str | None,
    thumb_rel: str | None,
    generated_at: str | None = None,
) -> str | None:
    """在剧本 dict 上写回 unit.generated_assets（video_clip / video_uri / video_thumbnail / status）。

    生成 finalize 与版本还原共用，保证两条路径写出的字段口径一致。所有创作类型的 unit
    都位于 ``video_units``。新结果不含 video_uri / 缩略图时清空旧值，避免指向过期 URI /
    已删除文件。写回失败必须让调用方可见、finalize 不能在剧本未更新时静默成功，
    且两种失败要可区分：unit 不存在抛 KeyError（还原侧跨集同步把它当正常跳过），
    unit 列表结构损坏抛 ScriptEditError（还原侧按脏脚本 warning 降级）。

    ``generated_at`` 缺省戳当前时间（生成 finalize）；版本还原传入被还原版本的入库时间，
    使「片段是否早于当前参考音频设置」按还原回来的旧内容成立，而不是被还原动作洗成最新。

    迁移保留下来的旧 ``source_signature`` 是惰性历史数据，本函数不读取、比较或新增它。
    """
    units = script.get("video_units")
    if not isinstance(units, list):
        raise ScriptEditError("video_units 必须是 list", key="script_edit_unit_lists_invalid")
    for u in units:
        if not isinstance(u, dict) or u.get("unit_id") != resource_id:
            continue
        ga = u.setdefault("generated_assets", {})
        if not isinstance(ga, dict):
            raise ScriptEditError("generated_assets 必须是 dict", key="script_edit_generated_assets_invalid")
        ga["video_clip"] = f"reference_videos/{resource_id}.mp4"
        ga["video_generated_at"] = generated_at or datetime.now(UTC).isoformat()
        if video_uri:
            ga["video_uri"] = video_uri
        else:
            ga.pop("video_uri", None)
        if thumb_rel:
            ga["video_thumbnail"] = thumb_rel
        else:
            ga.pop("video_thumbnail", None)
        ga["status"] = "completed"
        return None
    raise KeyError(resource_id)


async def finalize_reference_video_unit(
    *,
    project_name: str,
    script_file: str,
    project_path: Path,
    resource_id: str,
    output_path: Path,
    version: int,
    video_uri: str | None,
    versions: VersionManager,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Normal + resume + 上传共用：抽缩略图、写 unit.generated_assets、返回 result dict。

    迁移保留的旧来源签名不再参与 finalize。
    """
    warnings = warnings if warnings is not None else []

    thumb_dir = project_path / "reference_videos" / "thumbnails"
    await run_noninterruptible_sync(thumb_dir.mkdir, parents=True, exist_ok=True)
    thumb_path = thumb_dir / f"{resource_id}.jpg"
    if await extract_video_thumbnail(output_path, thumb_path):
        thumb_rel: str | None = f"reference_videos/thumbnails/{resource_id}.jpg"
    else:
        # hard-delete: derived -- 抽取失败时清掉视频缩略图，可从视频重新生成
        await run_noninterruptible_sync(thumb_path.unlink, missing_ok=True)
        thumb_rel = None

    def _update_unit_assets() -> str | None:
        pm = get_project_manager()
        with pm.locked_script(project_name, script_file, validate=False) as script:
            return apply_unit_video_assets(script, resource_id, video_uri=video_uri, thumb_rel=thumb_rel)

    await run_noninterruptible_sync(_update_unit_assets)

    def _latest_created_at() -> str | None:
        try:
            history = versions.get_versions("reference_videos", resource_id) or {}
        except Exception:
            logger.warning("读取版本记录取入库时间失败 resource_id=%s", resource_id, exc_info=True)
            return None
        records = history.get("versions") or []
        if not records:
            return None
        return records[-1].get("created_at")

    created_at = await run_noninterruptible_sync(_latest_created_at)

    return build_video_task_result(
        resource_type="reference_videos",
        resource_id=resource_id,
        version=version,
        created_at=created_at,
        video_uri=video_uri,
        warnings=warnings,
    )
