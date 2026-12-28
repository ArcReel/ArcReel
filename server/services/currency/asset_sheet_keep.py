import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey, ArtifactManifestError
from lib.artifacts.artifact_version_provenance import parse_image_version_basis
from lib.artifacts.manifest_storage import ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.project.project_change_hints import get_project_change_source
from lib.telemetry.client import telemetry

StaleReason = Literal["description_changed", "prompt_changed", "style_changed", "reference_changed", "other"]


@dataclass(frozen=True, slots=True)
class StaleBasisDiff:
    reasons: tuple[StaleReason, ...]
    previous_text: str | None
    current_text: str | None
    snapshot: str | None
    keep_token: str | None


def _inputs(basis: ArtifactBasis | None) -> dict[str, Any]:
    if basis is None:
        return {}
    inputs = basis.to_evidence_dict()["inputs"]
    assert isinstance(inputs, dict)
    return inputs


def _pop_text(inputs: dict[str, Any], storyboard: bool, fallback: object = None) -> str | None:
    if storyboard:
        value = inputs.get("cell", inputs).pop("image_prompt", fallback)
    else:
        value = inputs.get("asset", {}).pop("description", fallback)
    return value if isinstance(value, str) else None


def _generation_inputs(resource_type: str, name: str, record: Mapping[str, Any]) -> ArtifactBasis | None:
    try:
        return parse_image_version_basis(resource_type, name, record)
    except ValueError:
        return None


def generation_prompt(unit_id: str, record: Mapping[str, Any]) -> str | None:
    return _pop_text(_inputs(_generation_inputs("storyboards", unit_id, record)), True, record.get("prompt"))


def stale_basis_diff(
    resolver: ArtifactCurrencyResolver,
    key: ArtifactKey,
    resource_type: str,
    name: str,
    record: Mapping[str, Any],
) -> StaleBasisDiff:
    current = resolver.resolve_basis(key)
    frozen = _generation_inputs(resource_type, name, record)
    old, new = _inputs(frozen), _inputs(current)
    storyboard = resource_type == "storyboards"
    previous_text = _pop_text(old, storyboard, record.get("prompt"))
    current_text = _pop_text(new, storyboard)
    reasons: list[StaleReason] = []
    if previous_text != current_text:
        reasons.append("prompt_changed" if storyboard else "description_changed")
    if frozen and current:
        if old.pop("references", None) != new.pop("references", None):
            reasons.append("reference_changed")
        old_style = old.pop("style", None), old.pop("style_description", None)
        new_style = new.pop("style", None), new.pop("style_description", None)
        if old_style != new_style:
            reasons.append("style_changed")
        if old != new or frozen.kind != current.kind:
            reasons.append("other")

    snapshot = record.get("file")
    token = None
    entry = resolver.manifest_snapshot.entries.get(key)
    restorable = frozen is not None or record.get("source") == MANUAL_UPLOAD_VERSION_SOURCE
    if restorable and current and entry and snapshot and not new.get("absent") and entry.basis_digest != current.digest:
        try:
            digest = resolver.artifact_content_digest(entry.artifact_path)
            if digest == resolver.artifact_content_digest(snapshot):
                evidence = [
                    key.encode(),
                    entry.artifact_path,
                    entry.basis_digest,
                    current.digest,
                    record["version"],
                    snapshot,
                    digest,
                ]
                token = hashlib.sha256(json.dumps(evidence).encode()).hexdigest()
        except ArtifactManifestError, OSError, ValueError:
            snapshot = None
    return StaleBasisDiff(tuple(reasons) or ("other",), previous_text, current_text, snapshot, token)


def keep_selected_image(
    directory: Path,
    resolver: ArtifactCurrencyResolver,
    key: ArtifactKey,
    resource_type: str,
    name: str,
    path: str,
    *,
    keep_token: str | None = None,
) -> bool:
    entry = resolver.resolve_usable_entry(key, artifact_path=path)
    record = resolver.selected_sheet(resource_type, name)
    if not entry or not record:
        return False
    diff = stale_basis_diff(resolver, key, resource_type, name, record)
    if not diff.snapshot or not diff.keep_token or (keep_token is not None and diff.keep_token != keep_token):
        return False
    current = resolver.resolve_basis(key)
    assert current is not None
    committed = VersionManager(directory).commit_sheet_keep(
        resource_type,
        name,
        snapshot=diff.snapshot,
        basis_digest=current.digest,
        on_commit=lambda: ProjectArtifactManifestAdapter(directory).replace_entries_if_matches_atomically(
            expected={key: entry}, replacements={key: replace(entry, basis_digest=current.digest)}
        ),
    )
    if committed:
        source = "webui" if get_project_change_source() == "webui" else "agent"
        telemetry.record(
            "rework_performed",
            {
                "action": "basis_keep",
                "project_hash": telemetry.anon_ref(directory.name),
                "target_hash": telemetry.anon_ref(name),
                "resource_type": resource_type,
                "source": source,
            },
        )
    elif keep_token is None:
        raise ArtifactManifestError(f"Image changed during edit: {key.encode()}")
    return committed
