"""视频样片一键转高清正片的独立执行器与归属绑定解析（ADR 0030）。"""

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from arcreel_market_core.video_backend_contract import VideoAudioMode
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.artifacts.video_draft import (
    DraftExpiredError,
    DraftUpgradeBinding,
    ProviderDraftRef,
    evaluate_draft_eligibility,
    invalidate_draft_version,
    parse_video_stage,
)
from lib.config.resolver import ConfigResolver, ProviderModel
from lib.config.service import DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.generation.generation_queue import get_generation_queue
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_noninterruptible_async, run_sync_transaction
from lib.project.project_manager import get_project_manager
from lib.script.reference_video.execution_checkpoint import (
    DraftUpgradeSubmissionCheckpoint,
    draft_upgrade_checkpoint_version_metadata,
)
from lib.video_runtime.resolution import VideoRuntime
from server.services.currency.video_artifact_currency import (
    VideoArtifactCommitter,
    complete_video_artifact_commit,
)
from server.services.tasks.generation_context import (
    VideoLaneRequest,
    draft_binding_from_video_target,
    get_backend_cache,
    rate_limiter,
    resolve_generation_context,
)

logger = logging.getLogger(__name__)


class DraftUpgradeIneligibleError(ApiError):
    """转正片在提交或执行前校验不通过（过期、归属不匹配、凭证变更或不支持）。"""

    def __init__(self, reason: str, *, resource_id: str, source_version: int) -> None:
        super().__init__(
            reason,
            status_code=409,
            resource_id=resource_id,
            source_version=source_version,
            reason=reason,
        )


async def resolve_draft_binding_for_ref(
    ref: ProviderDraftRef,
    *,
    user_id: str = DEFAULT_USER_ID,
) -> DraftUpgradeBinding | None:
    """按样片归属的 ``(provider_id, provider_model_id)`` 解析当前供应商绑定，不跨供应商回退。"""
    resolver = ConfigResolver(async_session_factory)
    generation = get_backend_cache().generation()
    try:
        async with resolver.session(snapshot_settings=False) as session:
            runtime = VideoRuntime(session, capture_generation=lambda: generation, rate_limiter=rate_limiter)
            target = await runtime.materialized(ProviderModel(ref.provider_id, ref.provider_model_id))
            return draft_binding_from_video_target(target, backend_model=target.snapshot.model_id)
    except Exception:
        logger.debug(
            "无法按样片归属解析供应商绑定 provider=%s model=%s",
            ref.provider_id,
            ref.provider_model_id,
            exc_info=True,
        )
        return None


def _parse_inherited_currency(
    record: dict[str, Any],
    *,
    current_version: int | None,
) -> VideoArtifactCurrencyFacts | None:
    raw = record.get("artifact_video_currency")
    if not isinstance(raw, dict):
        return None
    try:
        facts = VideoArtifactCurrencyFacts.from_dict(raw)
    except TypeError, ValueError:
        return None
    if current_version is None or facts.parent_version == current_version:
        return facts
    # 选中保护以提交转正片时刻的 current_version 为 expected_current_version，保留原样片的视觉/台词/时长依据。
    return replace(facts, parent_version=current_version)


async def execute_draft_upgrade_task(
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    resource_type: Literal["videos", "reference_videos"],
    script_file: str | None = None,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
    poll_timeout_seconds: int = DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """执行一次视频样片转高清正片任务，独立于常规文生/图生视频管线。"""
    from server.services.tasks.generation_tasks import ensure_dispatch_provider, finalize_video_task
    from server.services.tasks.reference_video_tasks import finalize_reference_video_unit

    resolved_script = script_file or (
        payload.get("script_file") if isinstance(payload.get("script_file"), str) else None
    )
    if not resolved_script:
        raise ValueError("script_file is required for draft upgrade task")
    source_version = payload.get("source_version")
    if type(source_version) is not int or source_version < 1:
        raise ValueError("source_version must be a positive integer")
    requested_resolution = payload.get("target_resolution")
    if requested_resolution is not None and not isinstance(requested_resolution, str):
        raise ValueError("target_resolution must be a string or null")

    def _load() -> tuple[dict[str, Any], Path, dict[str, Any] | None, int | None]:
        pm = get_project_manager()
        project = pm.load_project(project_name)
        project_path = pm.get_project_path(project_name)
        vm = VersionManager(project_path)
        info = vm.get_versions(resource_type, resource_id)
        current_ver = info.get("current_version") if isinstance(info.get("current_version"), int) else None
        record = next(
            (r for r in info.get("versions", []) if isinstance(r, dict) and r.get("version") == source_version),
            None,
        )
        return project, project_path, record, current_ver

    project, project_path, source_record, submitted_current_version = await run_sync_transaction(_load)
    if source_record is None:
        raise DraftUpgradeIneligibleError("draft_ref_missing", resource_id=resource_id, source_version=source_version)

    stage = parse_video_stage(source_record)
    if stage.role != "draft" or stage.draft_ref is None:
        raise DraftUpgradeIneligibleError("not_draft", resource_id=resource_id, source_version=source_version)
    draft_ref = stage.draft_ref

    bucket_key = "video_provider_r2v" if resource_type == "reference_videos" else "video_provider_i2v"
    pinned_payload = {
        bucket_key: f"{draft_ref.provider_id}/{draft_ref.provider_model_id}",
    }
    ctx = await resolve_generation_context(
        project_name,
        pinned_payload,
        project=project,
        project_path=project_path,
        user_id=user_id,
        video=VideoLaneRequest(),
    )
    ensure_dispatch_provider(claimed_provider_id, ctx.video.provider_model.provider_id)

    eligibility = evaluate_draft_eligibility(
        source_record,
        binding=ctx.video.draft_binding,
        target_resolution=requested_resolution,
    )
    if not eligibility.eligible or eligibility.resolved_target_resolution is None:
        raise DraftUpgradeIneligibleError(
            eligibility.reason or "draft_upgrade_unsupported",
            resource_id=resource_id,
            source_version=source_version,
        )

    target_resolution = eligibility.resolved_target_resolution
    prompt_text = str(source_record.get("prompt") or "")
    source_content_version_id = (
        source_record.get("content_version_id") if isinstance(source_record.get("content_version_id"), str) else None
    )
    inherited_currency = _parse_inherited_currency(source_record, current_version=submitted_current_version)
    service_tier = str(source_record.get("execution_service_tier") or "default")
    generator = ctx.generator
    audio_track: VideoAudioMode | None = None
    if generator._video_snapshot is not None:
        audio_track = VideoAudioMode(generator._video_snapshot.audio_track("i2v"))

    checkpoint: DraftUpgradeSubmissionCheckpoint | None = None
    if task_id is not None:
        checkpoint = DraftUpgradeSubmissionCheckpoint.create(
            task_id=task_id,
            project_name=project_name,
            script_file=resolved_script,
            unit_id=resource_id,
            resource_type=resource_type,
            provider_id=ctx.video.provider_model.provider_id,
            endpoint_key=draft_ref.endpoint_key,
            provider_model_id=ctx.video.provider_model.model_id,
            backend_model_id=ctx.video.backend_model,
            endpoint_guard=ctx.video.endpoint,
            source_version=source_version,
            source_content_version_id=source_content_version_id,
            provider_draft_id=draft_ref.provider_draft_id,
            target_resolution=target_resolution,
            duration_seconds=draft_ref.duration_seconds,
            aspect_ratio=draft_ref.aspect_ratio,
            generate_audio=draft_ref.generate_audio,
            service_tier=service_tier,
            prompt=prompt_text,
            artifact_currency=inherited_currency,
            audio_track=audio_track,
        )

    async def _persist_checkpoint() -> dict[str, object] | None:
        if checkpoint is None:
            return None
        queue = get_generation_queue()
        await run_noninterruptible_async(queue.persist_execution_checkpoint(checkpoint))
        return draft_upgrade_checkpoint_version_metadata(checkpoint)

    artifact_committer = (
        VideoArtifactCommitter(
            project_manager=get_project_manager(),
            project_name=project_name,
            project_path=project_path,
            versions=generator.versions,
            resource_type=resource_type,
            resource_id=resource_id,
            prompt=prompt_text,
        )
        if task_id is not None
        else None
    )
    warnings: list[dict[str, Any]] = []
    extra_meta: dict[str, Any] = {}
    if checkpoint is None:
        from lib.artifacts.video_draft import VIDEO_STAGE_METADATA_KEY, build_upgraded_stage_metadata

        extra_meta = {
            "execution_generate_audio": draft_ref.generate_audio,
            "execution_resolution": target_resolution,
            "execution_duration_seconds": draft_ref.duration_seconds,
            "execution_aspect_ratio": draft_ref.aspect_ratio,
            "execution_provider_id": ctx.video.provider_model.provider_id,
            "execution_provider_model_id": ctx.video.provider_model.model_id,
            "execution_backend_model_id": ctx.video.backend_model,
            VIDEO_STAGE_METADATA_KEY: build_upgraded_stage_metadata(
                source_version=source_version,
                source_content_version_id=source_content_version_id,
                provider_draft_id=draft_ref.provider_draft_id,
                target_resolution=target_resolution,
            ).model_dump(mode="json"),
        }
        if inherited_currency is not None:
            extra_meta["artifact_video_currency"] = inherited_currency.to_dict()

    try:
        try:
            output_path, version, _, video_uri = await generator.upgrade_video_draft_async(
                resource_type=resource_type,
                resource_id=resource_id,
                provider_draft_id=draft_ref.provider_draft_id,
                target_resolution=target_resolution,
                duration_seconds=draft_ref.duration_seconds,
                aspect_ratio=draft_ref.aspect_ratio,
                generate_audio=draft_ref.generate_audio,
                prompt=prompt_text,
                task_id=task_id,
                before_submit=_persist_checkpoint if checkpoint is not None else None,
                formal_output=task_id is not None,
                before_formal_commit=artifact_committer.prepare_selection if artifact_committer is not None else None,
                commit_formal_output=artifact_committer,
                poll_timeout_seconds=poll_timeout_seconds,
                warnings=warnings,
                billed_audio=draft_ref.generate_audio,
                submitted_base_url=draft_ref.submitted_base_url or None,
                execution_endpoint=ctx.video.endpoint,
                source_version=source_version,
                service_tier=service_tier,
                **extra_meta,
            )
        except DraftExpiredError as exc:
            reason_code = exc.code
            await run_sync_transaction(
                lambda: invalidate_draft_version(
                    generator.versions,
                    resource_type,
                    resource_id,
                    source_version,
                    reason=reason_code,
                )
            )
            raise DraftUpgradeIneligibleError(
                "draft_expired",
                resource_id=resource_id,
                source_version=source_version,
            ) from exc

        async def _finalize() -> dict[str, Any]:
            if resource_type == "reference_videos":
                return await finalize_reference_video_unit(
                    project_name=project_name,
                    script_file=resolved_script,
                    project_path=project_path,
                    resource_id=resource_id,
                    output_path=output_path,
                    version=version,
                    video_uri=video_uri,
                    versions=generator.versions,
                    warnings=warnings,
                )
            return await finalize_video_task(
                project_name=project_name,
                script_file=resolved_script,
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
            resource_type=resource_type,
            resource_id=resource_id,
            version=version,
            video_uri=video_uri,
            finalize=_finalize,
            warnings=warnings,
        )
    finally:
        if artifact_committer is not None:
            await artifact_committer.release_admission_guard()
