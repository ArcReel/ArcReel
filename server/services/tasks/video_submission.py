"""分镜和参考生视频的冻结图片、提交前检查点、落盘收尾及暂存回收。"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from arcreel_market_core.video_backend_contract import VideoAudioFacts
from lib.artifacts.artifact_activation import ArtifactInputClaim, assert_current_artifact_input_claims_usable
from lib.artifacts.artifact_manifest import ArtifactBasis
from lib.artifacts.media_artifact_currency import VideoBasisComponents
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.generation.generation_queue import get_generation_queue
from lib.generation.video_request_facts import VideoRequestFacts
from lib.infra.async_thread import run_sync_transaction
from lib.material.frozen_images import FrozenImageDescriptor, freeze_direct_images_sync, freeze_protection_scope
from lib.script.reference_video.execution_checkpoint import (
    FormalVideoSubmissionCheckpoint,
    ProviderAssetReference,
    ReferenceGenerationType,
    ReferenceSubmissionCheckpoint,
    StagedProviderMedia,
    StoryboardSubmissionCheckpoint,
    checkpoint_version_metadata,
    cleanup_staged_provider_media_async,
    staged_frozen_images,
    staged_source_paths,
)
from server.services.currency.video_artifact_currency import (
    FrozenVideoSpeechFacts,
    VideoArtifactCommitter,
    complete_video_artifact_commit,
)

if TYPE_CHECKING:
    from server.services.tasks.generation_context import VideoLaneResult


async def checkpoint_before_submit(
    project_path: Path,
    project: dict[str, Any],
    claims: Sequence[ArtifactInputClaim],
    components: VideoBasisComponents,
    build: Callable[[], FormalVideoSubmissionCheckpoint],
) -> dict[str, object]:
    await asyncio.to_thread(assert_current_artifact_input_claims_usable, project_path, claims)
    checkpoint = await asyncio.to_thread(build)
    await get_generation_queue().persist_execution_checkpoint(
        checkpoint, project=project, request_basis=components.compose().digest
    )
    return checkpoint_version_metadata(checkpoint)


def build_video_checkpoint_hook(
    *,
    checkpoint_cls: type[ReferenceSubmissionCheckpoint] | type[StoryboardSubmissionCheckpoint],
    resource_type: Literal["videos", "reference_videos"],
    versions: VersionManager,
    task_id: str,
    project_name: str,
    project_path: Path,
    project: dict[str, Any],
    script_file: str,
    resource_id: str,
    formal_input_claims: Sequence[ArtifactInputClaim],
    request_components: VideoBasisComponents,
    generation_type: ReferenceGenerationType,
    video: VideoLaneResult,
    prompt: str,
    duration_seconds: int,
    aspect_ratio: str,
    resolution: str | None,
    generate_audio: bool,
    request_facts: VideoRequestFacts,
    visual_basis_digest: str,
    episode: int,
    visual_basis: ArtifactBasis,
    speech: FrozenVideoSpeechFacts,
    duration_basis: ArtifactBasis,
    video_basis: ArtifactBasis,
    duration_tiers: tuple[int, ...],
    media: tuple[StagedProviderMedia, ...],
    service_tier: str = "default",
    seed: int | None = None,
    reference_image_limit: int | None = None,
    reference_audio_targets: tuple[int, ...] | None = None,
    provider_asset_references: tuple[ProviderAssetReference, ...] = (),
) -> Callable[[], Awaitable[dict[str, object]]]:
    def _build_checkpoint() -> FormalVideoSubmissionCheckpoint:
        artifact_currency = VideoArtifactCurrencyFacts(
            episode=episode,
            request_duration_seconds=duration_seconds,
            visual_basis=visual_basis,
            speech_basis=speech.basis,
            duration_basis=duration_basis,
            video_basis=video_basis,
            voice_style_speakers=speech.voice_style_speakers,
            duration_tiers=duration_tiers,
            reference_image_limit=reference_image_limit,
            parent_version=versions.get_current_version(resource_type, resource_id),
        )
        return checkpoint_cls.create(
            task_id=task_id,
            project_name=project_name,
            script_file=script_file,
            unit_id=resource_id,
            generation_type=generation_type,
            provider_id=video.provider_model.provider_id,
            provider_model_id=video.provider_model.model_id,
            backend_model_id=video.backend_model,
            endpoint_guard=video.endpoint,
            prompt=prompt,
            duration_seconds=duration_seconds,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            generate_audio=generate_audio,
            audio_track=VideoAudioFacts(request_facts.has_audio_track, request_facts.audio_switch_controllable).mode,
            service_tier=service_tier,
            seed=seed,
            visual_basis_digest=visual_basis_digest,
            artifact_currency=artifact_currency,
            media=media,
            reference_audio_targets=reference_audio_targets,
            provider_asset_references=provider_asset_references,
        )

    return partial(
        checkpoint_before_submit,
        project_path,
        project,
        formal_input_claims,
        request_components,
        _build_checkpoint,
    )


async def complete_selected_video_commit(
    *,
    committer: VideoArtifactCommitter | None,
    generator: Any,
    resource_type: Literal["videos", "reference_videos"],
    project_name: str,
    script_file: str,
    project_path: Path,
    resource_id: str,
    output_path: Path,
    version: int,
    video_uri: str | None,
    warnings: list[dict[str, Any]],
    on_completed: Callable[[], None] | None = None,
) -> dict[str, Any]:
    from server.services.tasks.generation_tasks import finalize_selected_video

    async def _finalize() -> dict[str, Any]:
        return await finalize_selected_video(
            resource_type=resource_type,
            project_name=project_name,
            script_file=script_file,
            project_path=project_path,
            resource_id=resource_id,
            output_path=output_path,
            version=version,
            video_uri=video_uri,
            generator=generator,
            warnings=warnings,
        )

    return await complete_video_artifact_commit(
        committer=committer,
        versions=generator.versions,
        resource_type=resource_type,
        resource_id=resource_id,
        version=version,
        video_uri=video_uri,
        finalize=_finalize,
        warnings=warnings,
        on_completed=on_completed,
    )


@asynccontextmanager
async def video_image_sources(
    project_path: Path, task_id: str | None, staged_media: Sequence[StagedProviderMedia], direct_paths: Sequence[Path]
) -> AsyncGenerator[tuple[dict[str, Path], dict[Path, FrozenImageDescriptor]]]:
    """正式任务已冻结图片，直调则在供应商调用期间持有临时保护引用。"""
    if task_id is not None:
        yield staged_source_paths(project_path, staged_media), staged_frozen_images(project_path, staged_media)
        return
    async with freeze_protection_scope():
        descriptors = await run_sync_transaction(freeze_direct_images_sync, direct_paths)
        yield {str(path): path for path in descriptors}, descriptors


async def cleanup_video_media(project_path: Path, task_id: str, staged_media: Sequence[StagedProviderMedia]) -> None:
    await cleanup_staged_provider_media_async(
        project_path, task_id, release_remote=any(media.storage is not None for media in staged_media)
    )
