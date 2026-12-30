"""单镜与整集批量「样片转高清正片」预检、估价与提交服务（ADR 0010 / 0016 / 0030）。"""

import asyncio
from pathlib import Path
from typing import Any

from arcreel_market_core.video_backend_contract import VideoDraftUpgradeRequest
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_draft import (
    VIDEO_OPERATION_DRAFT_UPGRADE,
    DraftUpgradeBinding,
    evaluate_draft_eligibility,
    find_existing_upgrade_version,
    parse_video_stage,
)
from lib.generation.generation_queue_client import TaskSpec
from lib.generation.generation_result import (
    GenerationAction,
    GenerationCandidate,
    GenerationProblem,
    GenerationResultBuilder,
    GenerationSelectionMode,
    GenerationTargetState,
    record_batch_outcomes,
)
from lib.project.project_manager import find_episode
from lib.script.script_skeleton import resolve_kind_items
from server.services.admission.cost_estimation import VideoPriceSource, quote_video_upgrade
from server.services.admission.storyboard_batch import StoryboardBatchEpisodeNotFound
from server.services.media.batch_submission import (
    GenerationToolValue,
    estimate_skip,
    generation_batch_submission_outcome,
    generation_result_outcome,
    submit_media_generation,
)
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome
from server.services.tasks.draft_upgrade_tasks import resolve_draft_binding_for_ref

_OPERATION = "upgrade_video_drafts"


def _problem_action(reason: str) -> GenerationAction:
    if reason in (
        "draft_expired",
        "draft_invalidated",
        "draft_provider_mismatch",
        "draft_endpoint_mismatch",
        "draft_model_mismatch",
        "draft_base_url_mismatch",
        "draft_credential_mismatch",
    ):
        return GenerationAction.RETRY
    return GenerationAction.FIX_INPUT


async def handle_video_upgrades(
    args: Any,
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    *,
    preview: bool,
) -> ToolOutcome[GenerationToolValue]:
    """统一服务入口：执行单镜或整集批量样片转正片的预估或提交。"""
    assert args.episode_id is not None

    def _load() -> tuple[dict[str, Any], str, str, list[str], dict[str, dict[str, Any]]]:
        project = services.projects.load_project(scope.project_name)
        entry = find_episode(project, args.episode_id)
        if not entry or not entry.get("script_file"):
            raise StoryboardBatchEpisodeNotFound(args.episode_id)
        script_file = str(entry["script_file"])
        script = services.projects.load_script_readonly(scope.project_name, script_file)
        items, id_field, kind = resolve_kind_items(script)
        all_ids = [str(item[id_field]) for item in items if isinstance(item, dict) and item.get(id_field)]
        video_resource = "reference_videos" if kind == "video_units" else "videos"
        project_path = services.projects.get_project_path(scope.project_name)
        vm = VersionManager(project_path)
        histories = vm.resource_records((video_resource, uid) for uid in all_ids).get(video_resource, {})
        return project, script_file, video_resource, all_ids, histories

    _project, script_file, video_resource, all_ids, histories = await asyncio.to_thread(_load)
    task_type = "reference_video" if video_resource == "reference_videos" else "video"
    known_ids = set(all_ids)
    requested_ids: list[str] = list(dict.fromkeys(args.unit_ids)) if args.unit_ids else list(all_ids)
    explicit_versions: dict[str, int] = dict(args.source_versions or {})

    binding_cache: dict[tuple[str, str], DraftUpgradeBinding | None] = {}
    price_cache: dict[tuple[str, str], VideoPriceSource] = {}

    targets: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    specs: list[TaskSpec] = []
    pending_ids: list[str] = []
    states: dict[str, GenerationTargetState] = {}
    estimated_total: dict[str, float] = {}
    unpriced_count = 0

    selection_mode = GenerationSelectionMode.EXPLICIT if args.unit_ids else GenerationSelectionMode.MISSING_ONLY
    builder = GenerationResultBuilder(_OPERATION, selection_mode)

    for uid in requested_ids:
        states[uid] = GenerationTargetState(candidate=GenerationCandidate(unit_id=uid))
        if uid not in known_ids:
            problem = GenerationProblem(
                code="unit_not_found", detail=f"镜头 {uid} 不存在", action=GenerationAction.FIX_INPUT
            )
            skipped.append(estimate_skip(uid, problem))
            builder.block(uid, problem=problem)
            continue

        history = histories.get(uid) or {}
        records: list[dict[str, Any]] = [r for r in history.get("versions", []) if isinstance(r, dict)]
        if not records:
            if not args.unit_ids:
                skipped.append(estimate_skip(uid, "no_video"))
                builder.skip_unit(uid)
            else:
                problem = GenerationProblem(
                    code="no_video", detail="该镜头尚无视频版本", action=GenerationAction.FIX_INPUT
                )
                skipped.append(estimate_skip(uid, problem))
                builder.block(uid, problem=problem)
            continue

        chosen_version = explicit_versions.get(uid)
        if chosen_version is None:
            current_ver = history.get("current_version")
            chosen_version = current_ver if isinstance(current_ver, int) else records[0].get("version")
        source_record = next((r for r in records if r.get("version") == chosen_version), None)
        if source_record is None or not isinstance(chosen_version, int):
            problem = GenerationProblem(
                code="draft_ref_missing",
                detail=f"找不到版本 v{chosen_version}",
                action=GenerationAction.FIX_INPUT,
            )
            skipped.append(estimate_skip(uid, problem))
            builder.block(uid, problem=problem)
            continue

        stage = parse_video_stage(source_record)
        if stage.role != "draft" or stage.draft_ref is None:
            reason = "not_draft" if uid in explicit_versions else "already_final"
            if not args.unit_ids and reason == "already_final":
                skipped.append(estimate_skip(uid, "already_final"))
                builder.skip_unit(uid)
            else:
                problem = GenerationProblem(
                    code=reason,
                    detail="该视频版本已是高清正片" if reason == "already_final" else "指定版本不是样片",
                    action=GenerationAction.FIX_INPUT,
                )
                skipped.append(estimate_skip(uid, problem))
                builder.block(uid, problem=problem)
            continue

        draft_ref = stage.draft_ref
        binding_key = (draft_ref.provider_id, draft_ref.provider_model_id)
        if binding_key not in binding_cache:
            binding_cache[binding_key] = await resolve_draft_binding_for_ref(draft_ref, user_id=caller.user_id)
        binding = binding_cache[binding_key]

        eligibility = evaluate_draft_eligibility(
            source_record,
            binding=binding,
            target_resolution=args.resolution,
        )
        if not eligibility.eligible or eligibility.resolved_target_resolution is None:
            reason = eligibility.reason or "draft_upgrade_unsupported"
            problem = GenerationProblem(
                code=reason,
                detail=reason,
                action=_problem_action(reason),
                params={"source_version": chosen_version},
            )
            skipped.append(estimate_skip(uid, problem))
            builder.block(uid, problem=problem)
            continue

        target_res = eligibility.resolved_target_resolution
        source_cv_id = (
            source_record.get("content_version_id")
            if isinstance(source_record.get("content_version_id"), str)
            else None
        )
        existing_hd = find_existing_upgrade_version(
            records,
            source_version=chosen_version,
            source_content_version_id=source_cv_id,
            target_resolution=target_res,
        )
        if existing_hd is not None and not args.force:
            skipped.append(estimate_skip(uid, "already_upgraded"))
            builder.skip_unit(uid)
            continue

        quote_req = VideoDraftUpgradeRequest(
            provider_draft_id=draft_ref.provider_draft_id,
            output_path=Path("estimate.mp4"),
            target_resolution=target_res,
            duration_seconds=draft_ref.duration_seconds,
            aspect_ratio=draft_ref.aspect_ratio,
            generate_audio=draft_ref.generate_audio,
            billed_audio=draft_ref.generate_audio,
        )
        quote = await quote_video_upgrade(
            draft_ref.provider_id,
            draft_ref.provider_model_id,
            quote_req,
            services.sessions,
            price_cache=price_cache,
        )
        if quote is not None and quote.amount is not None and quote.currency is not None:
            estimated_total[quote.currency] = round(estimated_total.get(quote.currency, 0.0) + quote.amount, 6)
        elif quote is None or quote.billing_mode != "subscription":
            unpriced_count += 1

        kind_label = "redo" if existing_hd is not None else "new"
        targets.append(
            {
                "unit_id": uid,
                "kind": kind_label,
                "source_version": chosen_version,
                "target_resolution": target_res,
            }
        )
        pending_ids.append(uid)
        specs.append(
            TaskSpec(
                task_type=task_type,
                media_type="video",
                resource_id=uid,
                script_file=script_file,
                unit_id=uid,
                payload={
                    "script_file": script_file,
                    "video_operation": VIDEO_OPERATION_DRAFT_UPGRADE,
                    "source_version": chosen_version,
                    "source_content_version_id": source_cv_id,
                    "target_resolution": target_res,
                    "video_provider": draft_ref.provider_id,
                    "video_model": draft_ref.provider_model_id,
                },
                advisory_provider_id=draft_ref.provider_id,
            )
        )

    if preview:
        return ToolOutcome(
            value={
                "targets": targets,
                "calls": [{"unit_ids": [t["unit_id"]]} for t in targets],
                "skipped": skipped,
                "estimated_cost": estimated_total or None,
                "unpriced_count": unpriced_count,
            }
        )

    preflight = builder.build()
    submission = await submit_media_generation(
        scope=scope,
        caller=caller,
        services=services,
        operation=_OPERATION,
        preflight=preflight,
        pending_ids=pending_ids,
        specs=specs,
        states=states,
    )
    if not caller.blocks_for_completion:
        return generation_batch_submission_outcome(submission.batch)

    final_builder = GenerationResultBuilder.from_preflight(preflight)
    record_batch_outcomes(final_builder, successes=submission.successes or [], failures=submission.failures or [])
    return generation_result_outcome(final_builder.build(), generation_batch=submission.batch)
