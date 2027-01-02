"""Plan character view requests once for Web, embedded Agent and external MCP."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from lib.artifacts.generation_input import asset_view_input, project_input_observation
from lib.config.resolver import ConfigResolver
from lib.db.engine import AsyncSessionFactory
from lib.generation.generation_queue_client import TaskSpec
from lib.generation.generation_result import (
    GenerationAction,
    GenerationProblem,
    GenerationResultBuilder,
    GenerationSelectionMode,
)
from lib.generation.spec import resolve_target_settings
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError
from lib.project.asset_types import ASSET_SPECS
from lib.project.asset_views import AssetViewTarget
from lib.project.project_manager import ProjectManager
from lib.prompts.prompt_builders import build_asset_view_prompt, build_character_view_pack_prompt
from lib.video_runtime.image_resolution import ImageRuntime, image_output_resolution
from server.services.admission.cost_estimation import BatchCostEstimate, estimate_image_batch_cost
from server.services.media.batch_submission import GenerationToolValue, estimate_skip, submit_media_generation
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome
from server.services.tasks.asset_view_tasks import requested_views, view_calls

Slot = Literal["closeup", "side", "back"]


@dataclass(frozen=True)
class ViewPlan:
    project: dict[str, Any]
    targets: list[AssetViewTarget]
    prompt: str
    pack: bool
    overwrite: bool

    @property
    def slots(self) -> list[str]:
        return [target.view_slot for target in self.targets]

    def task(self, source: str, unit_id: str | None = None) -> TaskSpec:
        return TaskSpec.from_request(
            task_type="character_view_pack" if self.pack else "character_view",
            media_type="image",
            resource_id=self.targets[0].resource_id,
            prompt=self.prompt,
            source=source,
            unit_id=unit_id,
            extra_payload={"slots": self.slots, "overwrite_existing": self.overwrite},
        )

    def prompts(self, composite: bool) -> list[str]:
        if composite:
            return [self.prompt]
        return [
            build_asset_view_prompt(
                v.asset_type, v.view_slot, v.subject_id, str(v.entry(self.project).get("description") or "").strip()
            )
            for v in self.targets
        ]


def plan_views(
    projects: ProjectManager,
    project_name: str,
    subject: str,
    slots: Sequence[str] | None,
    *,
    overwrite: bool,
    pack: bool,
) -> ViewPlan:
    slots = slots or ASSET_SPECS["character"].view_slots
    try:
        anchor = AssetViewTarget.from_subject("character", subject, slots[0])
        project = projects.load_project(project_name)
        root = projects.get_project_path(project_name)
        project = resolve_target_settings(project, anchor.entry(project))
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=project_name) from exc
    except (KeyError, ValueError) as exc:
        raise NotFoundError("asset_not_found", name=subject) from exc
    targets = requested_views(project, anchor, slots, overwrite, root)
    effective_pack = pack and len(targets) > 1
    if not targets:
        return ViewPlan(project, targets, "", effective_pack, overwrite)
    assembled = asset_view_input(project, target=targets[0], observation=project_input_observation(root))
    if assembled.refusal:
        raise BadRequestError("derivative_owner_sheet_missing", name=anchor.subject_id)
    prompt = (
        build_character_view_pack_prompt(anchor.subject_id, assembled.semantics.description)
        if effective_pack
        else assembled.render(max_reference_images=None, model="").prompt
    )
    return ViewPlan(project, targets, prompt, effective_pack, overwrite)


@dataclass(frozen=True)
class ViewQuote:
    price: BatchCostEstimate
    prompts: list[str]
    composite: bool
    resolution: str | None

    @property
    def mode(self) -> Literal["grid_4k", "per_slot"]:
        return "grid_4k" if self.composite else "per_slot"


async def quote_views(plan: ViewPlan, resolver: ConfigResolver, sessions: AsyncSessionFactory) -> ViewQuote:
    try:
        snapshot = await ImageRuntime(resolver).read_bucket(plan.project, "i2i")
    except ValueError as exc:
        raise BadRequestError("image_edit_i2i_unavailable") from exc
    resolutions = snapshot.effective.get("resolutions", ())
    calls = view_calls(plan.targets, pack=plan.pack, resolutions=resolutions)
    composite = plan.pack and len(plan.targets) > 1 and "4K" in resolutions
    project = {**plan.project, "_target_image_resolution": "4K"} if composite else plan.project
    resolution = "4K" if composite else image_output_resolution(plan.project, snapshot, asset=True)
    price = await estimate_image_batch_cost(
        project,
        ["i2i" for _ in calls],
        asset=True,
        reference_count=1,
        aspect_ratio="3:4",
        resolver=resolver,
        session_factory=sessions,
    )
    return ViewQuote(price=price, prompts=plan.prompts(composite), composite=composite, resolution=resolution)


async def generate_asset_views(
    unit_ids: Sequence[str],
    slots: Sequence[str] | None,
    force: bool,
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    *,
    preview: bool,
) -> ToolOutcome[GenerationToolValue]:
    builder = GenerationResultBuilder("generate_asset_views", GenerationSelectionMode.EXPLICIT)
    specs: list[TaskSpec] = []
    pending: list[str] = []
    targets = []
    skipped = []
    calls = []
    totals: dict[str, float] = {}
    unknown = 0
    for unit_id in dict.fromkeys(unit_ids):
        try:
            plan = await asyncio.to_thread(
                plan_views,
                services.projects,
                scope.project_name,
                unit_id.removeprefix("character/"),
                slots,
                overwrite=force,
                pack=not slots or len(slots) > 1,
            )
            if not plan.targets:
                builder.skip_unit(unit_id)
                skipped.append(estimate_skip(unit_id, "reuse"))
                continue
            spec = plan.task(caller.source, unit_id)
            if preview and await services.queue.get_active_tasks_for_resources(
                project_name=scope.project_name,
                task_type=spec.task_type,
                resource_ids=[spec.resource_id],
                user_id=caller.user_id,
            ):
                skipped.append(estimate_skip(unit_id, "generating"))
                continue
            quoted = await quote_views(plan, services.capabilities, services.sessions)
            price, prompts = quoted.price, quoted.prompts
        except ApiError as exc:
            if exc.key == "project_not_found":
                raise
            problem = GenerationProblem(
                code=exc.key,
                detail=str(exc),
                params=dict(exc.params),
                action=GenerationAction.CONFIGURE_PROVIDER
                if exc.key == "image_edit_i2i_unavailable"
                else GenerationAction.FIX_INPUT,
            )
            builder.block(unit_id, problem=problem)
            skipped.append(estimate_skip(unit_id, problem))
            continue
        specs.append(spec)
        pending.append(unit_id)
        targets.append({"unit_id": unit_id, "slots": plan.slots, **price.to_payload()})
        calls.extend({"unit_ids": [unit_id]} for _ in prompts)
        unknown += price.unpriced_count
        for currency, amount in price.total.items():
            totals[currency] = round(totals.get(currency, 0) + amount, 6)
    if preview:
        return ToolOutcome(
            value={
                "targets": targets,
                "calls": calls,
                "skipped": skipped,
                "estimated_cost": totals or None,
                "unpriced_count": unknown,
            }
        )
    preflight = builder.build()
    submitted = await submit_media_generation(
        scope=scope,
        caller=caller,
        services=services,
        operation=preflight.operation,
        preflight=preflight,
        pending_ids=pending,
        specs=specs,
    )
    return ToolOutcome(value=submitted.batch)
