"""Resume executor：`VideoResumeRunner.run` 直接调用的入口。

不走 `execute_video_task` / `execute_reference_video_task` 流水线——provider 端
job 已经在跑，本地分镜图 / 参考图是否存在不该影响接续轮询。仅复用 service
层的 finalize helpers 写回 scene/unit 资产。
"""

import asyncio
import logging
from pathlib import Path
from typing import Any

from arcreel_market_core.video_backend_contract import ResumeEndpointChangedError, VideoDraftUpgradeRequest
from lib.backends.resume_guard import resume_guard_accepts
from lib.config.resolver import ProviderModel
from lib.config.service import DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS
from lib.generation.deleted_target import GenerationTargetDeletedError
from lib.project.project_change_hints import project_change_source
from lib.script.reference_video.execution_checkpoint import (
    DraftUpgradeSubmissionCheckpoint,
    FormalVideoSubmissionCheckpoint,
    ReferenceExecutionIdentityError,
    checkpoint_version_metadata,
    cleanup_staged_provider_media_async,
    draft_upgrade_checkpoint_version_metadata,
    load_task_video_checkpoint,
)
from server.services.currency.video_artifact_currency import (
    VideoArtifactCommitter,
    complete_video_artifact_commit,
)
from server.services.tasks.generation_context import SubmittedVideoLaneRequest, resolve_generation_context
from server.services.tasks.generation_tasks import (
    DEFAULT_USER_ID,
    emit_generation_success_batch,
    finalize_video_task,
    get_project_manager,
)
from server.services.tasks.reference_video_tasks import finalize_reference_video_unit

logger = logging.getLogger(__name__)


def _ensure_checkpoint_endpoint_unchanged(
    checkpoint: FormalVideoSubmissionCheckpoint | DraftUpgradeSubmissionCheckpoint,
    current_endpoint: str | None,
    *,
    job_id: str,
) -> None:
    """提交时冻结的协议守卫与当下的比对：同一端点或退役端点的协议等价后继才放行（见 lib.backends.resume_guard）。

    内置与自定义之间的切换、换了端点或路径覆盖都拒绝续跑。
    """

    if resume_guard_accepts(checkpoint.endpoint_guard, current_endpoint):
        return
    raise ResumeEndpointChangedError(
        job_id=job_id,
        provider=checkpoint.provider_id,
        submitted_endpoint=checkpoint.endpoint_guard or "<builtin>",
        current_endpoint=current_endpoint or "<builtin>",
    )


def _validate_resolved_checkpoint_identity(
    checkpoint: FormalVideoSubmissionCheckpoint | DraftUpgradeSubmissionCheckpoint, video: Any
) -> None:
    actual = (
        video.provider_model.provider_id,
        video.provider_model.model_id,
        video.backend_model,
    )
    frozen = (
        checkpoint.provider_id,
        checkpoint.provider_model_id,
        checkpoint.backend_model_id,
    )
    if actual != frozen:
        raise ReferenceExecutionIdentityError(
            "resolved provider/model/backend identity does not match the submitted video checkpoint"
        )


def _submitted_base_url(task: dict[str, Any]) -> str | None:
    """提交本供应商任务时的请求域名，供 backend 回放轮询；未记录时 None。

    域名不分供应商类型，一律落 ``submitted_base_url``（``provider_endpoint`` 只承载协议标识）。
    调用点在 ``_ensure_checkpoint_endpoint_unchanged`` 之后：协议标识与内置/自定义的归属已经与
    提交时逐字相等，落库的域名必定属于当下这套凭据，可直接回放。列为空（未落此值的存量任务、
    提交域名不随配置变化的供应商）时回退 None，backend 按当下配置的域名轮询。

    http(s) 形态判别是对落库值的兜底断言：写入侧只往该列放请求域名，读到别的形态说明这行来路
    不明（人工改库、迁移前两列都有值的畸形行），宁可回退到当下配置的域名，也不拿它拼轮询 URL。
    """
    submitted = task.get("submitted_base_url")
    if isinstance(submitted, str) and submitted.lower().startswith(("http://", "https://")):
        return submitted
    return None


async def execute_resume_video_task(
    task: dict[str, Any],
    *,
    job_id: str,
) -> dict[str, Any]:
    """重启自愈入口：`VideoResumeRunner.run` 直接调。

    1. 按检查点的供应商、模型与协议守卫构造 MediaGenerator
    2. 调 `generator.resume_video_async(job_id=..., ...)`——内部走 backend.resume_video
    3. finalize：写 scene asset / unit assets、抽缩略图、返回 result dict

    不读 storyboard / reference 本地图片，不调 assert_duration_supported——这些前置
    校验若失败会让本地资产缺失"卡死"已经提交给 provider 的 job（变幽灵任务）。
    """
    task_type = task["task_type"]
    project_name = task["project_name"]
    resource_id = str(task["resource_id"])
    task_id = task["task_id"]
    poll_timeout_seconds = int(task.get("video_poll_timeout_seconds", DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS))
    user_id = task.get("user_id", DEFAULT_USER_ID)

    if task_type == "free_video":
        from lib.generation.free_generation import execute_free

        return await execute_free(task, job_id=job_id)
    if task_type not in ("video", "reference_video"):
        raise NotImplementedError(f"resume not supported for task_type={task_type}")

    checkpoint = load_task_video_checkpoint(task)
    assert isinstance(checkpoint, FormalVideoSubmissionCheckpoint | DraftUpgradeSubmissionCheckpoint)
    video_request = SubmittedVideoLaneRequest(
        ProviderModel(checkpoint.provider_id, checkpoint.provider_model_id), checkpoint.endpoint_guard, job_id
    )
    project_path = await asyncio.to_thread(get_project_manager().get_project_path, project_name)

    artifact_committer: VideoArtifactCommitter | None = None
    try:
        ctx = await resolve_generation_context(
            project_name,
            None,
            project={},
            project_path=project_path,
            user_id=user_id,
            video=video_request,
        )
        generator = ctx.generator

        _validate_resolved_checkpoint_identity(checkpoint, ctx.video)
        _ensure_checkpoint_endpoint_unchanged(checkpoint, ctx.video.endpoint, job_id=job_id)
        aspect_ratio = checkpoint.aspect_ratio
        duration_seconds = checkpoint.duration_seconds
        service_tier = checkpoint.service_tier
        prompt_text = checkpoint.prompt
        resource_type = "reference_videos" if task_type == "reference_video" else "videos"
        script_file = checkpoint.script_file
        event_payload: dict[str, Any] = {"script_file": checkpoint.script_file}
        draft_upgrade_request: VideoDraftUpgradeRequest | None = None
        if isinstance(checkpoint, DraftUpgradeSubmissionCheckpoint):
            seed = None
            resolution = checkpoint.target_resolution
            draft_upgrade_request = VideoDraftUpgradeRequest(
                provider_draft_id=checkpoint.provider_draft_id,
                output_path=Path("resume.mp4"),
                target_resolution=checkpoint.target_resolution,
                duration_seconds=checkpoint.duration_seconds,
                aspect_ratio=checkpoint.aspect_ratio,
                generate_audio=checkpoint.generate_audio,
                project_name=project_name,
                task_id=task_id,
                execution_endpoint=checkpoint.endpoint_guard,
                submitted_base_url=_submitted_base_url(task),
                service_tier=checkpoint.service_tier,
                billed_audio=checkpoint.generate_audio,
            )
            optional_kwargs: dict[str, Any] = {
                "generate_audio": checkpoint.generate_audio,
                "audio_track": checkpoint.audio_track,
                "reference_images": None,
                "formal_output": True,
                "draft_upgrade_request": draft_upgrade_request,
                **draft_upgrade_checkpoint_version_metadata(checkpoint),
            }
        else:
            seed = checkpoint.seed
            resolution = checkpoint.resolution
            raw_payload = task.get("payload")
            task_payload = raw_payload if isinstance(raw_payload, dict) else {}
            raw_gen_opts = task_payload.get("generation_options")
            gen_opts = raw_gen_opts if isinstance(raw_gen_opts, dict) else {}
            draft_requested = bool(task_payload.get("draft") or gen_opts.get("draft"))
            reference_images = [
                Path(item.source_locator) for item in checkpoint.media if item.role == "reference_image"
            ]
            optional_kwargs = {
                "generate_audio": checkpoint.generate_audio,
                "audio_track": checkpoint.audio_track,
                "reference_images": reference_images or None,
                "formal_output": True,
                "visual_basis_digest": checkpoint.visual_basis_digest,
                "draft": draft_requested,
                "draft_binding": ctx.video.draft_binding,
                **checkpoint_version_metadata(checkpoint),
            }
        artifact_committer = VideoArtifactCommitter(
            project_manager=get_project_manager(),
            project_name=project_name,
            project_path=project_path,
            versions=generator.versions,
            resource_type=resource_type,
            resource_id=resource_id,
            prompt=prompt_text,
        )

        warnings: list[dict[str, Any]] = []
        with project_change_source("worker"):
            try:
                resumed = await generator.resume_video_async(
                    job_id=job_id,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    prompt=prompt_text,
                    aspect_ratio=aspect_ratio,
                    duration_seconds=duration_seconds,
                    resolution=resolution,
                    task_id=task_id,
                    submitted_base_url=_submitted_base_url(task),
                    seed=seed,
                    service_tier=service_tier,
                    poll_timeout_seconds=poll_timeout_seconds,
                    before_formal_commit=artifact_committer.prepare_selection,
                    commit_formal_output=artifact_committer,
                    warnings=warnings,
                    **optional_kwargs,
                )
            except GenerationTargetDeletedError as deleted:
                return deleted.result
            output_path, version, _, video_uri = resumed

            def _emit_success() -> None:
                emit_generation_success_batch(
                    task_type=task_type,
                    project_name=project_name,
                    resource_id=resource_id,
                    payload=event_payload,
                )

            async def _finalize() -> dict[str, Any]:
                if task_type == "reference_video":
                    selected_result = await finalize_reference_video_unit(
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
                else:
                    selected_result = await finalize_video_task(
                        project_name=project_name,
                        script_file=script_file,
                        project_path=project_path,
                        resource_id=resource_id,
                        version=version,
                        video_uri=video_uri,
                        generator=generator,
                        warnings=warnings,
                    )
                return selected_result

            return await complete_video_artifact_commit(
                committer=artifact_committer,
                versions=generator.versions,
                resource_type=resource_type,
                resource_id=resource_id,
                version=version,
                video_uri=video_uri,
                finalize=_finalize,
                warnings=warnings,
                on_completed=_emit_success,
            )
    finally:
        try:
            if artifact_committer is not None:
                await artifact_committer.release_admission_guard()
        finally:
            await cleanup_staged_provider_media_async(
                project_path,
                checkpoint.task_id,
                release_remote=any(item.storage is not None for item in checkpoint.media),
            )
