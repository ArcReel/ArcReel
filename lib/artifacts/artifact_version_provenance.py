"""Verified provenance carried by selected formal media versions.

This module is deliberately configuration-free.  Migration and version restore
both consume the immutable facts recorded when paid media was produced; neither
may reconstruct those facts from the provider configuration that happens to be
current later.
"""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactBasisDescriptor, compose_video_artifact_basis
from lib.artifacts.version_manager import KEPT_SHEET_BASIS_DIGEST, MANUAL_UPLOAD_VERSION_SOURCE
from lib.artifacts.video_artifact_facts import VIDEO_ARTIFACT_RESTORE_BLOCKER_FIELD, VideoArtifactCurrencyFacts
from lib.artifacts.visual_artifact_provenance import build_uploaded_video_basis
from lib.project.asset_derivatives import DERIVATIVE_ASSET_TYPES, derivative_resource_type
from lib.project.asset_types import ASSET_SPECS, normalize_asset_name
from lib.script.reference_video.execution_checkpoint import CURRENCY_CHECKPOINT_SCHEMA_VERSIONS
from lib.speech.narration_config import parse_tts_speed
from lib.speech.narration_delivery import TtsSynthesisSettings, build_narration_audio_basis_from_canonical_text
from lib.speech.speech_artifact_provenance import build_video_duration_basis


@dataclass(frozen=True, slots=True)
class TypedMediaVersionTarget:
    """Complete logical identity and frozen basis of one formal media version."""

    episode: int
    script_file: str
    basis: ArtifactBasisDescriptor
    created_at: str | None


@dataclass(frozen=True, slots=True)
class AudioVersionTarget(TypedMediaVersionTarget):
    settings: TtsSynthesisSettings


def uploaded_video_version_basis(record: Mapping[str, Any], *, snapshot_digest: str) -> ArtifactBasis:
    """Check an upload's optional recorded SHA-256 against its observed snapshot."""
    if record.get("content_digest", snapshot_digest) != snapshot_digest:
        raise ValueError("upload record digest differs from snapshot")
    return build_uploaded_video_basis(content_digest=snapshot_digest)


_VIDEO_VISUAL_KINDS = {
    "videos": "artifact-visual/video-storyboard",
    "reference_videos": "artifact-visual/video-reference",
}

IMAGE_ARTIFACT_BASIS_FIELD = "artifact_image_basis"
VIDEO_CURRENCY_DURATION_FIELD = "artifact_video_currency_duration_seconds"
_IMAGE_ASSET_TYPES = {
    **{spec.bucket_key: asset_type for asset_type, spec in ASSET_SPECS.items()},
    **{derivative_resource_type(t): t for t in DERIVATIVE_ASSET_TYPES},
}
_IMAGE_VISUAL_KINDS: dict[str, frozenset[str]] = {
    **{resource_type: frozenset({"artifact-visual/asset-sheet"}) for resource_type in _IMAGE_ASSET_TYPES},
    "character_views": frozenset({"artifact-visual/asset-view"}),
    "storyboards": frozenset(
        {
            "artifact-visual/storyboard-image",
            "artifact-visual/grid-member",
            "artifact-visual/stale-grid-member",
        }
    ),
    "grids": frozenset({"artifact-visual/grid-composite"}),
}


def is_uploaded_video_version(resource_type: str, record: Mapping[str, Any]) -> bool:
    """Whether a version record represents a manually uploaded video artifact."""
    return resource_type in _VIDEO_VISUAL_KINDS and record.get("source") == MANUAL_UPLOAD_VERSION_SOURCE


def is_typed_media_resource(resource_type: str) -> bool:
    return resource_type == "audio" or resource_type in _VIDEO_VISUAL_KINDS


def read_audio_target(record: Mapping[str, Any]) -> AudioVersionTarget:
    return validate_audio_target(record, lambda text, _: build_narration_audio_basis_from_canonical_text(text))


def validate_audio_target(
    record: Mapping[str, Any], basis_for: Callable[[str, TtsSynthesisSettings], ArtifactBasis]
) -> AudioVersionTarget:
    script_file = record.get("execution_script_file")
    if not isinstance(script_file, str) or not script_file.strip():
        raise ValueError("version does not contain complete typed artifact metadata")
    episode = record.get("artifact_episode")
    if type(episode) is not int or episode < 1:
        raise ValueError("version does not contain complete typed artifact metadata")
    settings = _audio_settings(record)
    basis = _validated_audio_basis(record, settings, basis_for)

    created_at = record.get("created_at")
    return AudioVersionTarget(
        settings=settings,
        episode=episode,
        script_file=script_file,
        basis=basis,
        created_at=created_at if isinstance(created_at, str) else None,
    )


def parse_typed_media_version_target(
    resource_type: str,
    record: Mapping[str, Any],
) -> TypedMediaVersionTarget:
    """Validate a version record without consulting mutable runtime config."""

    if resource_type == "audio":
        return read_audio_target(record)
    if not is_typed_media_resource(resource_type):
        raise ValueError(f"resource type does not carry typed artifact metadata: {resource_type}")
    script_file = record.get("execution_script_file")
    if not isinstance(script_file, str) or not script_file.strip():
        raise ValueError("version does not contain complete typed artifact metadata")

    facts = _validated_video_facts(record, visual_kind=_VIDEO_VISUAL_KINDS[resource_type])
    episode = facts.episode
    basis = facts.video_descriptor
    if VIDEO_CURRENCY_DURATION_FIELD in record:
        duration = record[VIDEO_CURRENCY_DURATION_FIELD]
        if (
            type(duration) is not int
            or duration not in facts.duration_tiers
            or duration > facts.request_duration_seconds
        ):
            raise ValueError("video currency duration must be an execution-frozen tier no higher than the paid tier")
        basis = ArtifactBasisDescriptor.from_basis(
            compose_video_artifact_basis(
                visual=facts.visual_basis,
                speech=facts.speech_basis,
                duration=build_video_duration_basis(duration),
            )
        )

    created_at = record.get("created_at")
    return TypedMediaVersionTarget(
        episode=episode,
        script_file=script_file,
        basis=basis,
        created_at=created_at if isinstance(created_at, str) else None,
    )


def parse_image_version_basis(
    resource_type: str,
    resource_id: str,
    record: Mapping[str, Any],
) -> ArtifactBasis:
    """Validate complete generation-frozen evidence carried by an image version."""

    allowed_kinds = _IMAGE_VISUAL_KINDS.get(resource_type)
    if allowed_kinds is None:
        raise ValueError(f"resource type does not carry image artifact metadata: {resource_type}")
    raw = record.get(IMAGE_ARTIFACT_BASIS_FIELD)
    try:
        basis = ArtifactBasis.from_evidence_dict(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("version does not contain complete image artifact metadata") from exc
    versions = (1, 2) if basis.kind in {"artifact-visual/grid-composite", "artifact-visual/grid-member"} else (1,)
    if basis.kind not in allowed_kinds or basis.kind_version not in versions or not isinstance(raw, Mapping):
        raise ValueError("version does not contain complete image artifact metadata")
    inputs = raw.get("inputs")
    if not isinstance(inputs, Mapping) or not _image_basis_matches_resource(
        resource_type,
        resource_id,
        basis_kind=basis.kind,
        inputs=inputs,
    ):
        raise ValueError("image artifact metadata does not match the selected resource")
    return basis


def matching_grid_basis(
    target: ArtifactBasis, resource_type: str, resource_id: str, record: Mapping[str, Any]
) -> ArtifactBasis:
    """Match v1 generation or kept-prompt evidence without comparing retired transitions."""
    try:
        saved = parse_image_version_basis(resource_type, resource_id, record)
    except ValueError:
        return target
    if saved.kind_version != 1 or saved.kind != target.kind:
        return target
    inputs = saved.to_evidence_dict()["inputs"]
    assert isinstance(inputs, dict)
    cells = inputs.get("cells") if resource_type == "grids" else [inputs.get("cell")]
    if not isinstance(cells, list):
        return target
    for cell in cells:
        if not isinstance(cell, dict):
            return target
        cell.pop("transition", None)
    if ArtifactBasis.build(saved.kind, kind_version=2, inputs=inputs) == target:
        return saved

    kept_digest = record.get(KEPT_SHEET_BASIS_DIGEST)
    if saved.kind != "artifact-visual/grid-member" or not isinstance(kept_digest, str) or not kept_digest:
        return target
    target_inputs = target.to_evidence_dict()["inputs"]
    assert isinstance(target_inputs, dict)
    prompt = target_inputs["cell"]["image_prompt"]
    inputs["cell"]["image_prompt"] = prompt
    if ArtifactBasis.build(saved.kind, kind_version=2, inputs=inputs) != target:
        return target

    # The kept digest includes the transition frozen at generation time.
    original = saved.to_evidence_dict()["inputs"]
    assert isinstance(original, dict)
    original["cell"]["image_prompt"] = prompt
    kept = ArtifactBasis.build(saved.kind, kind_version=1, inputs=original)
    return kept if kept.digest == kept_digest else target


@dataclass(frozen=True, slots=True)
class GridCellMembership:
    grid_id: str
    cell_index: int


def parse_storyboard_grid_membership(resource_id: str, record: Mapping[str, Any]) -> GridCellMembership | None:
    try:
        basis = parse_image_version_basis("storyboards", resource_id, record)
    except TypeError, ValueError:
        return None

    inputs = record[IMAGE_ARTIFACT_BASIS_FIELD]["inputs"]
    if basis.kind == "artifact-visual/grid-member":
        index = inputs["cell"].get("cell_index")
    elif basis.kind == "artifact-visual/stale-grid-member":
        index = inputs.get("cell_index")
    else:
        return None
    grid_id = inputs.get("group_id")
    if isinstance(grid_id, str) and grid_id and type(index) is int and index >= 0:
        return GridCellMembership(grid_id=grid_id, cell_index=index)
    return None


def _image_basis_matches_resource(
    resource_type: str,
    resource_id: str,
    *,
    basis_kind: str,
    inputs: Mapping[str, object],
) -> bool:
    if resource_type == "character_views":
        return inputs.get("slot") == resource_id.rpartition("/")[2] and inputs.get("type") == "character"
    asset_type = _IMAGE_ASSET_TYPES.get(resource_type)
    if asset_type is not None:
        asset = inputs.get("asset")
        if not isinstance(asset, Mapping) or asset.get("type") != asset_type:
            return False
        asset_id = asset.get("id")
        return isinstance(asset_id, str) and normalize_asset_name(asset_id) == normalize_asset_name(resource_id)
    if resource_type == "grids":
        return inputs.get("group_id") == resource_id
    if basis_kind in {"artifact-visual/storyboard-image", "artifact-visual/stale-grid-member"}:
        return inputs.get("resource_id") == resource_id
    cell = inputs.get("cell")
    return isinstance(cell, Mapping) and cell.get("resource_id") == resource_id


def _validated_audio_basis(
    record: Mapping[str, Any],
    settings: TtsSynthesisSettings,
    basis_for: Callable[[str, TtsSynthesisSettings], ArtifactBasis],
) -> ArtifactBasisDescriptor:
    try:
        basis = ArtifactBasisDescriptor.from_dict(record.get("artifact_audio_basis"))
    except (TypeError, ValueError) as exc:
        raise ValueError("version does not contain complete typed artifact metadata") from exc
    if basis.kind != "narration-delivery/tts-audio":
        raise ValueError("version does not contain complete typed artifact metadata")

    text = record.get("prompt")
    duration = record.get("tts_actual_duration_seconds")
    if (
        not isinstance(text, str)
        or not text
        or isinstance(duration, bool)
        or not isinstance(duration, (int, float))
        or not math.isfinite(duration)
        or duration <= 0
    ):
        raise ValueError("version does not contain complete typed artifact metadata")
    expected = ArtifactBasisDescriptor.from_basis(basis_for(text, settings))
    if basis != expected or record.get("tts_basis_digest") != expected.digest:
        raise ValueError("version does not contain complete typed artifact metadata")
    return basis


def _audio_settings(record: Mapping[str, Any]) -> TtsSynthesisSettings:
    provider_id = record.get("tts_provider_id")
    model_id = record.get("tts_model_id")
    voice = record.get("tts_voice")
    speed = record.get("tts_speed")
    direction = record.get("tts_direction")
    if (
        "tts_speed" not in record
        or not isinstance(provider_id, str)
        or not provider_id.strip()
        or not isinstance(model_id, str)
        or not model_id.strip()
        or "tts_voice" not in record
        or (voice is not None and (not isinstance(voice, str) or not voice.strip()))
        or (direction is not None and not isinstance(direction, str))
        or (
            speed is not None
            and (isinstance(speed, bool) or not isinstance(speed, (int, float)) or parse_tts_speed(speed) is None)
        )
    ):
        raise ValueError("version does not contain complete typed artifact metadata")
    return TtsSynthesisSettings(
        provider_id=provider_id,
        model_id=model_id,
        voice=voice,
        speed=speed,
        direction=direction,
    )


def _validated_video_facts(
    record: Mapping[str, Any],
    *,
    visual_kind: str,
) -> VideoArtifactCurrencyFacts:
    if record.get(VIDEO_ARTIFACT_RESTORE_BLOCKER_FIELD) is not None:
        raise ValueError("version failed paid video output validation")
    schema_version = record.get("execution_checkpoint_schema_version")
    duration_seconds = record.get("execution_duration_seconds")
    request_digest = record.get("execution_request_digest")
    if (
        type(schema_version) is not int
        or schema_version not in CURRENCY_CHECKPOINT_SCHEMA_VERSIONS
        or type(duration_seconds) is not int
        or not isinstance(request_digest, str)
        or len(request_digest) != 64
    ):
        raise ValueError("version does not contain complete typed artifact metadata")
    try:
        facts = VideoArtifactCurrencyFacts.from_dict(record.get("artifact_video_currency"))
    except (TypeError, ValueError) as exc:
        raise ValueError("version does not contain complete typed artifact metadata") from exc
    if facts.visual_basis.kind != visual_kind or facts.request_duration_seconds != duration_seconds:
        raise ValueError("version does not contain complete typed artifact metadata")
    return facts


__all__ = [
    "IMAGE_ARTIFACT_BASIS_FIELD",
    "VIDEO_CURRENCY_DURATION_FIELD",
    "AudioVersionTarget",
    "GridCellMembership",
    "TypedMediaVersionTarget",
    "is_typed_media_resource",
    "is_uploaded_video_version",
    "parse_image_version_basis",
    "parse_storyboard_grid_membership",
    "parse_typed_media_version_target",
    "read_audio_target",
    "uploaded_video_version_basis",
]
