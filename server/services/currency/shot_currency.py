from contextlib import nullcontext
from dataclasses import asdict
from typing import Any

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver, active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestError, ArtifactStatus
from lib.artifacts.planner_context import selected_media_record
from lib.artifacts.version_manager import KEPT_SHEET_BASIS_DIGEST, VersionManager
from lib.generation.generation_result import observe_artifact_status
from lib.project.project_change_hints import build_change_label, emit_project_change_batch
from lib.project.project_manager import ProjectManager, find_episode
from lib.project.sample import is_sample_metadata
from lib.script.script_models import get_generated_assets
from lib.script.script_skeleton import SKELETON_ENTITY_TYPES, SKELETON_ITEM_LABEL_KEYS, resolve_kind_items
from server.services.currency.asset_sheet_keep import generation_prompt as generation_prompt
from server.services.currency.asset_sheet_keep import keep_selected_image, stale_basis_diff


def _status(resolver: ArtifactCurrencyResolver | None, key: ArtifactKey, path: object) -> ArtifactStatus:
    if resolver is None:
        return ArtifactStatus.BLOCKED
    status, _ = observe_artifact_status(resolver=resolver, key=key, artifact_path=path)
    return status or ArtifactStatus.MISSING


def episode_shot_status(
    projects: ProjectManager,
    project_name: str,
    episode: int,
    *,
    draft_bindings: dict[tuple[str, str], Any] | None = None,
) -> dict[str, Any] | None:
    project = projects.load_project(project_name)
    filename = (find_episode(project, episode) or {}).get("script_file")
    if not filename:
        return None
    script = projects.load_script_readonly(project_name, filename)
    items, field, kind = resolve_kind_items(script)
    shots = {item[field]: item for item in items if isinstance(item, dict) and item.get(field)}
    video = "reference_videos" if kind == "video_units" else "videos"
    directory = projects.get_project_path(project_name)
    try:
        resolver = active_artifact_currency_resolver(directory, project)
    except ArtifactManifestError:
        resolver = None
    histories = VersionManager(directory).resource_records(
        (resource, uid) for uid in shots for resource in ("storyboards", video)
    )
    rows = {}
    with resolver.batch_inspect() if resolver else nullcontext():
        for uid, item in shots.items():
            assets = get_generated_assets(item)
            key = ArtifactKey.episode_storyboard(episode, uid)
            image = histories.get("storyboards", {}).get(uid, {})
            record = selected_media_record(image) or {}
            status = _status(resolver, key, assets.get("storyboard_image"))
            diff = None
            if resolver and status == ArtifactStatus.STALE:
                try:
                    change = stale_basis_diff(resolver, key, "storyboards", uid, record)
                    diff = {**asdict(change), "prompt_changed": "prompt_changed" in change.reasons}
                except ArtifactManifestError, OSError, ValueError:
                    status = ArtifactStatus.BLOCKED
            video_history = histories.get(video, {}).get(uid, {})
            video_record = selected_media_record(video_history)
            video_stage_summary = None
            if video_record is not None:
                from lib.artifacts.video_draft import (
                    DraftUpgradeBinding,
                    parse_video_stage,
                    project_video_stage_summary,
                )

                stage = parse_video_stage(video_record)
                binding: DraftUpgradeBinding | None = None
                if stage.role == "draft" and stage.draft_ref is not None:
                    if draft_bindings is not None:
                        binding = draft_bindings.get((stage.draft_ref.provider_id, stage.draft_ref.provider_model_id))
                    else:
                        binding = DraftUpgradeBinding(
                            provider_id=stage.draft_ref.provider_id,
                            endpoint_key=stage.draft_ref.endpoint_key,
                            provider_model_id=stage.draft_ref.provider_model_id,
                            backend_model_id=stage.draft_ref.backend_model_id,
                            base_url=stage.draft_ref.submitted_base_url,
                            credential_fingerprint=stage.draft_ref.credential_fingerprint,
                            can_upgrade=True,
                            upgrade_resolutions=("1080p",),
                        )
                video_stage_summary = project_video_stage_summary(video_record, binding=binding)
            rows[uid] = {
                "storyboard_status": status,
                "video_status": _status(resolver, ArtifactKey.episode_video(episode, uid), assets.get("video_clip")),
                "storyboard_version_count": len(image.get("versions", [])),
                "video_version_count": len(video_history.get("versions", [])),
                "kept_from_older_prompt": bool(record.get(KEPT_SHEET_BASIS_DIGEST)),
                "storyboard_stale_diff": diff,
                "current_video_role": video_stage_summary["role"] if video_stage_summary else None,
                "current_video_draft_status": video_stage_summary["draft_status"] if video_stage_summary else None,
                "current_video_draft_expires_at": (
                    video_stage_summary["draft_expires_at"] if video_stage_summary else None
                ),
                "current_video_draft_resolution": (
                    video_stage_summary["draft_resolution"] if video_stage_summary else None
                ),
                "current_video_draft_upgrade_resolutions": (
                    video_stage_summary["draft_upgrade_resolutions"] if video_stage_summary else []
                ),
                "current_video_draft_unavailable_reason": (
                    video_stage_summary["draft_unavailable_reason"] if video_stage_summary else None
                ),
                "current_video_upgraded_from_version": (
                    video_stage_summary["upgraded_from_version"] if video_stage_summary else None
                ),
            }
    return {"episode": episode, "shots": rows}


def keep_storyboard_image(
    projects: ProjectManager, project_name: str, *, episode_id: int, unit_id: str, keep_token: str
) -> bool:
    directory = projects.get_project_path(project_name)
    filename = (find_episode(projects.load_project(project_name), episode_id) or {}).get("script_file")
    if not filename:
        return False
    with projects.locked_project_script_snapshot(project_name, filename) as (project, script):
        if (find_episode(project, episode_id) or {}).get("script_file") != filename:
            return False
        items, field, kind = resolve_kind_items(script)
        item = next((row for row in items if isinstance(row, dict) and row.get(field) == unit_id), None)
        if not item or not (path := get_generated_assets(item).get("storyboard_image")):
            return False
        key = ArtifactKey.episode_storyboard(episode_id, unit_id)
        try:
            resolver = active_artifact_currency_resolver(directory, project)
            if not keep_selected_image(
                directory,
                resolver,
                key,
                "storyboards",
                unit_id,
                path,
                source="webui",
                is_sample=is_sample_metadata(project),
                keep_token=keep_token,
            ):
                return False
        except ArtifactManifestError, OSError, ValueError:
            return False
    emit_project_change_batch(
        project_name,
        [
            {
                "entity_type": SKELETON_ENTITY_TYPES[kind],
                "entity_id": unit_id,
                "episode": episode_id,
                "script_file": filename,
                "action": "updated",
                "fields": ["basis_digest"],
                "important": False,
                **build_change_label(SKELETON_ITEM_LABEL_KEYS[kind], id=unit_id),
            }
        ],
    )
    return True
