"""只平移能用旧输入复算的分镜图登记。"""

from dataclasses import replace
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.generation_input import (
    AssembledReference,
    InputObservation,
    StoryboardImageInput,
    project_input_observation,
    storyboard_image_input,
)
from lib.artifacts.visual_artifact_provenance import VisualReference
from lib.project.project_migrations.backups import ensure_versioned_backup
from lib.script.script_models import get_generated_assets
from lib.script.storyboard_sequence import get_storyboard_items


def _legacy_basis(assembled: StoryboardImageInput, previous: AssembledReference | None) -> ArtifactBasis:
    if previous is not None:
        refs = list(assembled.references)
        # 补充素材在旧版前镜之后装配，按路径保留首次出现。
        index = next((i for i, ref in enumerate(refs) if ref.visual.logical_type == "material"), len(refs))
        if all(ref.artifact_path != previous.artifact_path for ref in refs[:index]):
            refs[index:] = [previous, *(ref for ref in refs[index:] if ref.artifact_path != previous.artifact_path)]
            assembled = replace(assembled, references=tuple(refs))

    prompt = assembled.semantics.image_prompt
    if not isinstance(prompt, dict):
        return assembled.expected_basis()

    # v0.40.0 仅替换 scene 里的资产指认，composition 保留结构。
    scene = replace(assembled.semantics, image_prompt=prompt.get("scene"))
    basis = replace(assembled, semantics=scene).expected_basis()
    inputs = basis.to_evidence_dict()["inputs"]
    assert isinstance(inputs, dict)
    composition = prompt.get("composition")
    if not isinstance(composition, dict):
        composition = {}
    inputs["image_prompt"] = {
        "scene": inputs["image_prompt"],
        "composition": {
            "shot_type": str(composition.get("shot_type") or "Medium Shot"),
            "lighting": str(composition.get("lighting") or ""),
            "ambiance": str(composition.get("ambiance") or ""),
        },
    }
    inputs["style"] = scene.style
    return ArtifactBasis(basis.kind, kind_version=basis.kind_version, inputs=inputs)


def _previous_reference(
    observation: InputObservation, episode: int, previous: dict, field: str
) -> AssembledReference | None:
    previous_id = previous.get(field)
    path = get_generated_assets(previous).get("storyboard_image")
    if not isinstance(previous_id, str) or not previous_id or not isinstance(path, str) or not path:
        return None
    entry = observation.registered(ArtifactKey.episode_storyboard(episode, previous_id))
    observed = observation.observe(path)
    if entry is None or observed is None or observed.artifact_path != entry.artifact_path:
        return None
    return AssembledReference(
        VisualReference(observed.path, "previous_storyboard", "storyboard", previous_id), observed.artifact_path
    )


def current_storyboards(
    root: Path, project: dict[str, Any], episode: int, script: dict[str, Any]
) -> dict[ArtifactKey, ArtifactManifestEntry]:
    if project.get("generation_mode") != "storyboard" or not (root / MANIFEST_FILENAME).is_file():
        return {}
    observation = project_input_observation(root)
    items, field, *_ = get_storyboard_items(script)
    current = {}
    for index, item in enumerate(items):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get(field), str)
            or not item[field]
            or item.get("needs_replan")
        ):
            continue
        assets = get_generated_assets(item)
        if (
            not assets.get("storyboard_image")
            or assets.get("grid_id") is not None
            or assets.get("grid_cell_index") is not None
        ):
            continue
        key = ArtifactKey.episode_storyboard(episode, item[field])
        entry = observation.registered(key)
        if entry is None or entry.artifact_path != assets["storyboard_image"]:
            continue
        try:
            previous = None
            if index and not item.get("segment_break") and isinstance(items[index - 1], dict):
                previous = _previous_reference(observation, episode, items[index - 1], field)
            if previous is None and not isinstance(item.get("image_prompt"), dict):
                continue
            assembled = storyboard_image_input(
                project, script, episode=episode, resource_id=item[field], observation=observation, item_index=index
            )
            if _legacy_basis(assembled, previous).digest != entry.basis_digest:
                continue
        except OSError, TypeError, ValueError:
            continue
        current[key] = entry
    return current


def reanchor_storyboards(root: Path, current: dict[ArtifactKey, ArtifactManifestEntry], version: int) -> None:
    from lib.artifacts.artifact_planner import TargetStatePlanner

    if not current:
        return
    after = {}
    for episode in {int(key.components[0]) for key in current}:
        keys = [key for key in current if key.components[0] == episode]
        after.update(TargetStatePlanner(root, episode_scope=episode).project_registered_entries(keys))
    replacements = {
        key: replace(entry, basis_digest=target.basis_digest)
        for key, entry in current.items()
        if (target := after.get(key)) and target.artifact_path == entry.artifact_path and target != entry
    }
    if not replacements:
        return
    ensure_versioned_backup(root / MANIFEST_FILENAME, version)
    if not ProjectArtifactManifestAdapter(root).replace_entries_if_matches_atomically(
        expected=current, replacements=replacements
    ):
        raise ValueError("storyboard claims changed during upgrade")
