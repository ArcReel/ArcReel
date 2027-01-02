"""Generate one or several independently versioned views from the same primary sheet."""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from PIL import Image

from lib.artifacts.artifact_activation import (
    active_artifact_currency_resolver,
    assert_current_artifact_input_claims_usable,
)
from lib.artifacts.artifact_manifest import MANIFEST_FILENAME, ArtifactBasis
from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.artifacts.generation_input import FrozenGenerationInput, asset_view_input, project_input_observation
from lib.db.base import DEFAULT_USER_ID
from lib.generation.generation_queue import ensure_dispatch_provider
from lib.generation.spec import resolve_target_settings
from lib.infra.path_safety import safe_join
from lib.project.asset_types import ASSET_SPECS
from lib.project.asset_views import VIEWS_FIELD, AssetViewTarget, build_asset_view_basis
from lib.project.project_manager import ProjectManager, get_project_manager
from lib.prompts.prompt_builders import build_character_view_pack_prompt
from lib.script.grid.splitter import split_grid_image
from server.services.admission.reference_admission import input_refusal_error
from server.services.tasks.formal_image_commit import (
    FormalImageCommitOutcome,
    FormalImagePlan,
    StagedImageCommit,
    freeze_claimed_image,
    frozen_generation_input,
    run_formal_image_task,
    staged_formal_image_callback,
)
from server.services.tasks.generation_context import ImageLaneRequest, resolve_generation_context


def view_commit_callback(
    *,
    target: AssetViewTarget,
    project_name: str,
    project_manager: ProjectManager,
    prompt: str,
    versions: Any,
    task_id: str | None,
    basis: ArtifactBasis | None,
    outcome_box: list[FormalImageCommitOutcome],
    request_basis: str | None = None,
) -> StagedImageCommit:
    def commit(activate: Callable[[], None]) -> None:
        project_manager.update_project(project_name, target.select, on_commit=lambda _: activate())

    return staged_formal_image_callback(
        versions=versions,
        project_path=project_manager.get_project_path(project_name),
        resource_type=target.resource_type,
        resource_id=target.resource_id,
        script_file=None,
        artifact_path=target.path,
        prompt=prompt,
        task_id=task_id,
        basis=basis,
        outcome_box=outcome_box,
        commit_metadata=commit,
        request_basis=request_basis,
    )


def view_calls(
    targets: Sequence[AssetViewTarget], *, pack: bool, resolutions: Sequence[str]
) -> list[tuple[AssetViewTarget, ...]]:
    if pack and len(targets) > 1 and "4K" in resolutions:
        return [tuple(targets)]
    return [(target,) for target in targets]


def requested_views(
    project: dict, anchor: AssetViewTarget, slots: Sequence[str], overwrite: bool, root: Path
) -> list[AssetViewTarget]:
    views = anchor.entry(project).get(VIEWS_FIELD, {})
    targets = []
    for slot in dict.fromkeys(slots):
        target = replace(anchor, view_slot=slot)
        if overwrite or not views.get(slot) or not safe_join(root, target.path).is_file():
            targets.append(target)
    return targets


def _split_commit(
    root: Path,
    commits: dict[AssetViewTarget, StagedImageCommit],
    committed: list[dict[str, Any]],
) -> StagedImageCommit:
    def commit(staged: Path, current: Path, metadata: Mapping[str, Any]) -> int:
        with Image.open(staged) as image:
            panels = split_grid_image(image, rows=2, cols=2, video_aspect_ratio="3:4")
        slots = ASSET_SPECS["character"].view_slots
        versions: list[int] = []
        batch_committed: list[dict[str, Any]] = []
        tracked_paths = (
            root / "project.json",
            root / MANIFEST_FILENAME,
            root / "versions" / "versions.json",
            *(safe_join(root, target.path) for target in commits),
        )
        with (
            TemporaryDirectory(dir=current.parent) as tmp,
            project_metadata_lock(root),
            formal_write_transaction(*tracked_paths),
        ):
            for target, activate in commits.items():
                path = Path(tmp) / f"{target.view_slot}.png"
                panels[slots.index(target.view_slot) + 1].save(path)
                version = activate(path, safe_join(root, target.path), metadata)
                versions.append(version)
                batch_committed.append(
                    {
                        "slot": target.view_slot,
                        "resource_type": target.resource_type,
                        "resource_id": target.resource_id,
                        "version": version,
                    }
                )
        committed.extend(batch_committed)
        return versions[0]

    return commit


def _record_single_commit(
    target: AssetViewTarget, activate: StagedImageCommit, committed: list[dict[str, Any]]
) -> StagedImageCommit:
    def commit(staged: Path, current: Path, metadata: Mapping[str, Any]) -> int:
        version = activate(staged, current, metadata)
        committed.append(
            {
                "slot": target.view_slot,
                "resource_type": target.resource_type,
                "resource_id": target.resource_id,
                "version": version,
            }
        )
        return version

    return commit


async def execute_view_task(
    pack: bool,
    project_name: str,
    resource_id: str,
    payload: dict[str, Any],
    *,
    user_id: str = DEFAULT_USER_ID,
    task_id: str | None = None,
    claimed_provider_id: str | None = None,
) -> dict[str, Any]:
    pm = get_project_manager()
    anchor = AssetViewTarget.from_resource("character_views", resource_id)

    def load():
        project = pm.load_project(project_name)
        root = pm.get_project_path(project_name)
        targets = requested_views(
            project, anchor, payload.get("slots", [anchor.view_slot]), payload.get("overwrite_existing", True), root
        )
        observation = project_input_observation(root)
        inputs = {v: asset_view_input(project, target=v, observation=observation) for v in targets}
        for assembled in inputs.values():
            if assembled.refusal:
                raise input_refusal_error(assembled.refusal)
        return (
            resolve_target_settings(project, anchor.entry(project)),
            root,
            inputs,
            active_artifact_currency_resolver(root, project),
        )

    project, root, inputs, resolver = await asyncio.to_thread(load)
    if not inputs:
        return {"views": {}}
    context = await resolve_generation_context(
        project_name,
        payload,
        project=project,
        project_path=root,
        user_id=user_id,
        image=ImageLaneRequest(generation_type="i2i", asset=True),
    )
    lane = context.image
    ensure_dispatch_provider(claimed_provider_id, lane.provider_model.provider_id)
    composite = pack and len(inputs) > 1 and "4K" in lane.resolutions
    if composite:
        context = replace(context, image_lane=replace(lane, resolution="4K"))

    results: dict[str, Any] = {}
    committed_views: list[dict[str, Any]] = []

    async def generate(group: tuple[AssetViewTarget, ...]) -> dict[str, Any]:
        first = group[0]
        assembled = inputs[first]

        def freeze() -> FrozenGenerationInput:
            return freeze_claimed_image(assembled, resolver, lane)

        async with frozen_generation_input(freeze, task_id=task_id) as frozen:
            description = assembled.semantics.description
            prompt = build_character_view_pack_prompt(first.subject_id, description) if composite else frozen.prompt

            async def check() -> None:
                await asyncio.to_thread(assert_current_artifact_input_claims_usable, root, frozen.claims)

            def build(generator: Any, outcomes: list[FormalImageCommitOutcome]) -> StagedImageCommit:
                source = frozen.references.visual_references[0]
                commits = {
                    target: view_commit_callback(
                        target=target,
                        project_name=project_name,
                        project_manager=pm,
                        prompt=prompt,
                        versions=generator.versions,
                        task_id=task_id,
                        basis=build_asset_view_basis(target, description, source),
                        outcome_box=outcomes,
                    )
                    for target in group
                }
                if composite:
                    return _split_commit(root, commits, committed_views)
                return _record_single_commit(first, commits[first], committed_views)

            await check()
            return await run_formal_image_task(
                project_name=project_name,
                payload=payload,
                project=project,
                user_id=user_id,
                task_id=task_id,
                frozen_references=frozen.references,
                context=context,
                plan=FormalImagePlan(
                    resource_type=first.resource_type,
                    resource_id=first.resource_id,
                    artifact_path=first.path,
                    prompt=prompt,
                    aspect_ratio=assembled.canvas_ratio,
                    request_basis=frozen.basis.digest,
                    build_commit_callback=build,
                    before_submit=check,
                ),
            )

    for group in view_calls(list(inputs), pack=pack, resolutions=lane.resolutions):
        call_result = await generate(group)
        if not results:
            results = call_result
    return {**results, "views": {v.view_slot: v.path for v in inputs}, "committed_views": committed_views}
