"""分镜和参考生视频的冻结图片、提交前检查点及暂存回收。"""

import asyncio
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_activation import ArtifactInputClaim, assert_current_artifact_input_claims_usable
from lib.artifacts.media_artifact_currency import VideoBasisComponents
from lib.generation.generation_queue import get_generation_queue
from lib.infra.async_thread import run_sync_transaction
from lib.material.frozen_images import FrozenImageDescriptor, freeze_direct_images_sync, freeze_protection_scope
from lib.script.reference_video.execution_checkpoint import (
    FormalVideoSubmissionCheckpoint,
    StagedProviderMedia,
    checkpoint_version_metadata,
    cleanup_staged_provider_media_async,
    staged_frozen_images,
    staged_source_paths,
)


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
