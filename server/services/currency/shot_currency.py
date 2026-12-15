"""Read shot currency and acknowledge prompt-only changes against the selected image."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver, active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey, ArtifactManifestError, ArtifactStatus
from lib.artifacts.artifact_version_provenance import parse_image_version_basis
from lib.artifacts.manifest_storage import ProjectArtifactManifestAdapter
from lib.artifacts.planner_context import selected_media_record
from lib.artifacts.version_manager import KEPT_SHEET_BASIS_DIGEST, VersionManager
from lib.generation.generation_result import observe_artifact_status
from lib.project.project_change_hints import build_change_label, emit_project_change_batch
from lib.project.project_manager import ProjectManager, find_episode
from lib.script.script_models import get_generated_assets
from lib.script.script_skeleton import SKELETON_ENTITY_TYPES, SKELETON_ITEM_LABEL_KEYS, resolve_kind_items


def _inputs(basis: ArtifactBasis | None) -> dict[str, Any]:
    if basis is None:
        return {}
    inputs = basis.to_evidence_dict()["inputs"]
    assert isinstance(inputs, dict)
    return inputs


def _cell(inputs: dict[str, Any]) -> dict[str, Any]:
    cell = inputs.get("cell")
    return cell if isinstance(cell, dict) else inputs


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _frozen(unit_id: str, record: Mapping[str, Any]) -> ArtifactBasis | None:
    try:
        return parse_image_version_basis("storyboards", unit_id, record)
    except ValueError:
        return None


def generation_prompt(unit_id: str, record: Mapping[str, Any]) -> str | None:
    return _text(_cell(_inputs(_frozen(unit_id, record))).get("image_prompt", record.get("prompt")))


def _diff(
    resolver: ArtifactCurrencyResolver, key: ArtifactKey, unit_id: str, item: dict, record: Mapping[str, Any]
) -> dict[str, Any]:
    frozen = _frozen(unit_id, record)
    current = resolver.resolve_basis(key)
    old, new = _inputs(frozen), _inputs(current)
    generated = _text(_cell(old).get("image_prompt", record.get("prompt")))
    prompt = _text(_cell(new).get("image_prompt", item.get("image_prompt")))
    changed = generated != prompt
    reasons = ["prompt_changed"] if changed else []
    snapshot = _text(record.get("file"))
    token = None
    entry = resolver.manifest_snapshot.entries.get(key)
    if frozen and current:
        # Work on evidence copies. Keep the original generation facts intact for restore.
        if "image_prompt" in _cell(old):
            _cell(old)["image_prompt"] = prompt
        adjusted = ArtifactBasis(frozen.kind, kind_version=frozen.kind_version, inputs=old)
        if (
            changed
            and prompt
            and snapshot
            and entry
            and adjusted.digest == current.digest
            and entry.basis_digest == record.get(KEPT_SHEET_BASIS_DIGEST, frozen.digest)
            and entry.basis_digest != adjusted.digest
            and entry.artifact_path == get_generated_assets(item).get("storyboard_image")
        ):
            evidence = [
                key.encode(),
                entry.artifact_path,
                entry.basis_digest,
                adjusted.digest,
                record["version"],
                snapshot,
                resolver.artifact_content_digest(entry.artifact_path),
            ]
            token = hashlib.sha256(json.dumps(evidence).encode()).hexdigest()
        for reason, fields in (
            ("reference_changed", ("references",)),
            ("style_changed", ("style", "style_description")),
        ):
            if any(old.get(field) != new.get(field) for field in fields):
                reasons.append(reason)
            for field in fields:
                old.pop(field, None)
                new.pop(field, None)
        if old != new or frozen.kind != current.kind:
            reasons.append("other")
    return {
        "generated_prompt": generated,
        "current_prompt": prompt,
        "prompt_changed": changed,
        "reasons": reasons or ["other"],
        "keep_token": token,
        "snapshot": snapshot,
    }


def _status(resolver: ArtifactCurrencyResolver | None, key: ArtifactKey, path: object) -> ArtifactStatus:
    if resolver is None:
        return ArtifactStatus.BLOCKED
    status, _ = observe_artifact_status(resolver=resolver, key=key, artifact_path=path)
    return status or ArtifactStatus.MISSING


def episode_shot_status(projects: ProjectManager, project_name: str, episode: int) -> dict[str, Any] | None:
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
    for uid, item in shots.items():
        assets = get_generated_assets(item)
        key = ArtifactKey.episode_storyboard(episode, uid)
        image = histories.get("storyboards", {}).get(uid, {})
        record = selected_media_record(image) or {}
        status = _status(resolver, key, assets.get("storyboard_image"))
        diff = None
        if resolver and status == ArtifactStatus.STALE:
            try:
                diff = _diff(resolver, key, uid, item, record)
            except ArtifactManifestError, OSError, ValueError:
                status = ArtifactStatus.BLOCKED
        rows[uid] = {
            "storyboard_status": status,
            "video_status": _status(resolver, ArtifactKey.episode_video(episode, uid), assets.get("video_clip")),
            "storyboard_version_count": len(image.get("versions", [])),
            "video_version_count": len(histories.get(video, {}).get(uid, {}).get("versions", [])),
            "kept_from_older_prompt": bool(record.get(KEPT_SHEET_BASIS_DIGEST)),
            "storyboard_stale_diff": diff,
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
        versions = VersionManager(directory)
        try:
            resolver = active_artifact_currency_resolver(directory, project)
            if _status(resolver, key, path) != ArtifactStatus.STALE:
                return False
            entry = resolver.resolve_usable_entry(key, artifact_path=path)
            record = versions.get_current_record("storyboards", unit_id)
            if not entry or not record:
                return False
            change = _diff(resolver, key, unit_id, item, record)
            if change["keep_token"] != keep_token:
                return False
            basis = resolver.resolve_basis(key)
            assert basis is not None
        except ArtifactManifestError, OSError, ValueError:
            return False
        if not versions.commit_sheet_keep(
            "storyboards",
            unit_id,
            snapshot=change["snapshot"],
            basis_digest=basis.digest,
            on_commit=lambda: ProjectArtifactManifestAdapter(directory).replace_entries_if_matches_atomically(
                expected={key: entry}, replacements={key: replace(entry, basis_digest=basis.digest)}
            ),
        ):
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
