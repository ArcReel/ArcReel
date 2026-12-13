"""按稳定目标预检或提交。只有提交会创建批次，两个入口各自重新读取项目。"""

import asyncio
import re
from dataclasses import replace
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import ImageBucketCapabilityError
from lib.edit_timeline.errors import EditTimelineError, edit_timeline_message
from lib.edit_timeline.service import EditTimelineService
from lib.generation.batch_admission import DURATION_CONFIRMATION_CODE
from lib.generation.generation_result import (
    GenerationAction,
    GenerationBatchResult,
    GenerationProblem,
    GenerationResultBuilder,
    GenerationSelectionMode,
    artifact_is_reusable,
)
from lib.infra.api_errors import ApiError
from lib.project.project_manager import find_episode
from lib.script.shot_models import shot_project
from lib.video_runtime.image_resolution import ImageRuntime
from server.services.admission.asset_sheet_batch import (
    DERIVATIVE_OWNER_SHEET_MISSING,
    AssetBatchEpisodeNotFound,
    AssetSheetBatchPlan,
    AssetSheetScope,
    load_asset_sheet_batch_plan,
)
from server.services.admission.cost_estimation import ImageLane, estimate_image_batch_cost
from server.services.admission.image_references import i2i_external_image_supply_problem
from server.services.admission.storyboard_batch import (
    StoryboardBatchEpisodeNotFound,
    StoryboardBatchRouteMismatch,
    StoryboardImageBatchPlan,
    load_episode_storyboard_script,
    load_storyboard_image_batch_plan,
)
from server.services.admission.video_quote import VideoQuoteOutcome, VideoQuoteSheet
from server.services.assets.asset_sheets import AssetType
from server.services.grid.grid_operations import submit_grid_plan
from server.services.grid.grid_submission import (
    BlockedScene,
    GridChunkAction,
    grid_submission_section,
    plan_grid_submission,
    queue_active_grid_tasks,
)
from server.services.media.batch_submission import GenerationToolValue, submit_media_generation
from server.services.media.videos import (
    AllTarget,
    GenerateVideosRequest,
    SelectedTarget,
    preview_video_quote,
    submit_video_generation,
)
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolProblem, ToolRequest
from server.services.tasks.formal_image_commit import get_aspect_ratio


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: Literal["single", "batch", "export"]
    action: Literal["storyboard", "asset", "video"]
    episode_id: int | None = Field(default=None, ge=1)
    unit_ids: list[str] | None = Field(
        default=None, min_length=1, description="镜头 ID 或设定图 ID（如 character/小林）"
    )
    timeline_id: str | None = Field(default=None, min_length=1)
    force: bool = Field(default=False, description="重做指定目标，默认只补缺失")
    storyboard_method: Literal["single", "grid"] | None = Field(
        default=None, description="分镜图默认逐张生成。批量可选 grid 生成联合图，审阅后再切分"
    )
    asset_type: AssetType | None = Field(default=None, description="只补这一类设定图；省略则覆盖全部类型")
    confirmed_request_duration_seconds: PositiveInt | None = None
    confirmed_request_durations: dict[str, PositiveInt] | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        ids = self.unit_ids or []
        if any(not key.strip() for key in ids):
            raise ValueError("empty unit ID")
        if self.scope == "single" and len(ids) != 1:
            raise ValueError("single requires exactly one unit ID")
        if self.scope == "export":
            if self.action != "video" or not self.timeline_id or ids or self.force or self.episode_id is not None:
                raise ValueError("export requires a timeline and fills its missing videos")
        elif self.timeline_id or (not self.episode_id and self.action != "asset"):
            raise ValueError("select an episode for storyboard or video generation")
        if self.storyboard_method is not None and (
            self.action != "storyboard" or (self.storyboard_method == "grid" and self.scope != "batch")
        ):
            raise ValueError("grid requires a storyboard batch")
        if self.force and not ids:
            raise ValueError("force requires explicit unit IDs")
        if self.action != "video" and (
            self.confirmed_request_durations is not None or self.confirmed_request_duration_seconds is not None
        ):
            raise ValueError("duration applies only to video")
        if self.asset_type is not None and (self.action != "asset" or self.episode_id is not None or ids):
            raise ValueError("asset_type selects one asset category across the project")
        return self


_SCRIPT_EPISODE = re.compile(r"episode_(\d+)\.json")


def _ids(value: object) -> list[str] | None:
    return [str(item) for item in value] if isinstance(value, list) else None


def _scoped(action: str, ids: list[str] | None, **fields: object) -> dict[str, object]:
    return {"scope": "single" if ids and len(ids) == 1 else "batch", "action": action, "unit_ids": ids, **fields}


def generation_request_for_tool(name: str, arguments: dict[str, object]) -> GenerationRequest | None:
    """把付费生成工具的调用换成同一份估算请求，审批卡据此报价；无法对应时返回 None，价格显示未知。"""
    try:
        if name == "submit_generation":
            return GenerationRequest.model_validate(arguments)
        if name == "generate_assets":
            names, kind = _ids(arguments.get("names")), arguments.get("type")
            if names and isinstance(kind, str):
                return GenerationRequest.model_validate(_scoped("asset", [f"{kind}/{n}" for n in names], force=True))
            if names is None and arguments.get("episode_id") is not None:
                return GenerationRequest.model_validate(_scoped("asset", None, episode_id=arguments["episode_id"]))
            if names is None:
                # 不点名即补缺图（all 只是显式说法）；给了 type 只覆盖这一类，不放宽到全项目。
                return GenerationRequest.model_validate(_scoped("asset", None, asset_type=kind))
            return None
        match = _SCRIPT_EPISODE.fullmatch(str(arguments.get("script") or ""))
        if match is None:
            return None
        episode_id = int(match.group(1))
        if name == "generate_grid" and not arguments.get("list_only"):
            return GenerationRequest(
                scope="batch",
                action="storyboard",
                episode_id=episode_id,
                storyboard_method="grid",
                unit_ids=_ids(arguments.get("scene_ids")),
                force=arguments.get("scene_ids") is not None,
            )
        if name == "generate_storyboards":
            ids = _ids(arguments.get("segment_ids"))
            return GenerationRequest.model_validate(_scoped("storyboard", ids, episode_id=episode_id, force=bool(ids)))
        if name == "submit_video_generation":
            target = arguments.get("target")
            ids = _ids(target.get("ids")) if isinstance(target, dict) else None
            force = bool(arguments.get("force")) and ids is not None
            return GenerationRequest.model_validate(
                _scoped(
                    "video",
                    ids,
                    episode_id=episode_id,
                    force=force,
                    confirmed_request_duration_seconds=arguments.get("confirmed_request_duration_seconds"),
                    confirmed_request_durations=arguments.get("confirmed_request_durations"),
                )
            )
    except ValueError:
        return None
    return None


def _selection(groups: list[list[str]], redo: set[str] | frozenset[str]) -> dict[str, Any]:
    targets = [{"unit_id": key, "kind": "redo" if key in redo else "new"} for group in groups for key in group]
    return {"targets": targets, "calls": [{"unit_ids": group} for group in groups]}


async def _image_problem(
    project: dict, model: str | None, lane: ImageLane, services: Services
) -> GenerationProblem | None:
    effective = shot_project(project, {"image_model": model})
    try:
        await ImageRuntime(services.capabilities).read_bucket(effective, lane)
    except (ImageBucketCapabilityError, ModelNotInCatalogError) as exc:
        return GenerationProblem(
            code=exc.code, detail=str(exc), action=GenerationAction.CONFIGURE_PROVIDER, params=dict(exc.params)
        )
    except ValueError:
        return GenerationProblem(
            code="image_default_model_not_set",
            detail="请选择可用的图片模型",
            action=GenerationAction.CONFIGURE_PROVIDER,
        )
    return await i2i_external_image_supply_problem(effective) if lane == "i2i" else None


type ImageCall = tuple[str | None, ImageLane, str, int | None]


async def _image_price(project: dict, calls: list[ImageCall], services: Services) -> dict[str, Any]:
    from collections import Counter

    total: dict[str, float] = {}
    unknown = 0
    for (model, lane, ratio, references), count in Counter(calls).items():
        lanes: list[ImageLane] = [lane]
        price = await estimate_image_batch_cost(
            shot_project(project, {"image_model": model}),
            lanes * count,
            aspect_ratio=ratio,
            resolver=services.capabilities,
            session_factory=services.sessions,
            grid=references is not None,
            reference_count=references,
        )
        unknown += price.unpriced_count
        for currency, amount in price.total.items():
            total[currency] = round(total.get(currency, 0) + amount, 6)
    return {"estimated_cost": total or None, "unpriced_count": unknown}


async def _grids(
    args: GenerationRequest, scope: ProjectScope, caller: CallerContext, services: Services, *, preview: bool
) -> ToolOutcome[GenerationToolValue]:
    assert args.episode_id is not None
    async with grid_submission_section(scope.project_name) as section:
        loaded = await asyncio.to_thread(
            load_episode_storyboard_script, services.projects, scope.project_name, args.episode_id
        )
        plan = await plan_grid_submission(
            project=loaded.project,
            project_path=loaded.project_path,
            script=loaded.script,
            script_file=loaded.script_file,
            episode=loaded.episode,
            scene_ids=args.unit_ids,
            missing_only=not args.force,
            section=section,
            partial=True,
            active_grid_tasks=queue_active_grid_tasks(
                services.queue, project_name=scope.project_name, script_file=loaded.script_file, user_id=caller.user_id
            ),
        )
        calls: list[ImageCall] = []
        groups = []
        chunks = []
        blocked = list(plan.blocked)
        skipped = [{"unit_id": row.unit_id, "reason": "reuse"} for row in plan.skipped]
        problems = {}
        for chunk in plan.chunks:
            if chunk.action is GridChunkAction.GENERATE:
                model = chunk.scenes[0].get("image_model")
                lane: ImageLane = "i2i" if chunk.reference_count else "t2i"
                if (model, lane) not in problems:
                    problems[model, lane] = await _image_problem(loaded.project, model, lane, services)
                if issue := problems[model, lane]:
                    blocked.extend(BlockedScene(key, issue) for key in chunk.report_ids)
                    continue
                calls.append((model, lane, chunk.layout.grid_aspect_ratio, chunk.reference_count))
                groups.append(list(chunk.report_ids))
            elif chunk.action in (GridChunkAction.IN_FLIGHT, GridChunkAction.UNSPLIT) and chunk.grid:
                reason = "generating" if chunk.action is GridChunkAction.IN_FLIGHT else "unsplit"
                skipped.extend({"unit_id": key, "reason": reason, "grid_id": chunk.grid.id} for key in chunk.report_ids)
            chunks.append(chunk)
        if not preview:
            return await submit_grid_plan(
                replace(plan, chunks=tuple(chunks), blocked=tuple(blocked)), scope, caller, services
            )
        skipped.extend({"unit_id": row.scene_id, "reason": row.problem.code} for row in blocked)
        return ToolOutcome(
            value={
                **_selection(groups, plan.redo_ids),
                "skipped": skipped,
                **await _image_price(loaded.project, calls, services),
            }
        )


async def _images(
    args: GenerationRequest,
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    *,
    preview: bool,
) -> ToolOutcome[GenerationToolValue]:
    plan: StoryboardImageBatchPlan | AssetSheetBatchPlan
    lanes: dict[str, ImageLane]
    if args.action == "asset":
        project, plan = await load_asset_sheet_batch_plan(
            services.projects,
            services.queue,
            project_name=scope.project_name,
            user_id=caller.user_id,
            scope=AssetSheetScope(
                asset_type=args.asset_type,
                episode_id=args.episode_id,
                unit_ids=tuple(args.unit_ids or ()),
                force=args.force,
            ),
        )
        lanes = {key: "i2i" if plan.units[key].image_to_image else "t2i" for key in plan.target_ids}
        dependencies = plan.dependencies
    else:
        assert args.episode_id is not None
        loaded, plan = await load_storyboard_image_batch_plan(
            services.projects,
            services.queue,
            project_name=scope.project_name,
            episode_id=args.episode_id,
            user_id=caller.user_id,
            unit_ids=args.unit_ids,
            force=args.force,
        )
        project = loaded.project
        lanes = dict(plan.lanes)
        dependencies = None
    models = plan.models if isinstance(plan, StoryboardImageBatchPlan) else {}
    problems: dict[tuple[str | None, ImageLane], GenerationProblem | None] = {}
    for key in plan.target_ids:
        group = models.get(key), lanes[key]
        if group not in problems:
            problems[group] = await _image_problem(project, *group, services)
    # 估算不会提交正在生成的基础造型，依赖它的造型也不能单独勾选。
    pending = plan.generating if preview else frozenset()
    if any(problems.values()) or (dependencies and pending):
        builder = GenerationResultBuilder.from_preflight(plan.preflight)
        accepted = []
        for target in plan.targets:
            key = target.unit_id
            issue = problems[models.get(key), lanes[key]]
            owner = dependencies.get(key) if dependencies else None
            if not issue and owner and (owner in builder.recorded_ids or (owner in pending and key not in pending)):
                issue = GenerationProblem(
                    code=DERIVATIVE_OWNER_SHEET_MISSING,
                    params={"name": owner.split("/", 1)[-1]},
                    detail="请先生成基础造型",
                    action=GenerationAction.GENERATE_DEPENDENCY,
                )
            if issue:
                builder.block(key, problem=issue)
            else:
                accepted.append(target)
        plan = replace(plan, targets=tuple(accepted), preflight=builder.build())
    if not preview:
        submitted = await submit_media_generation(
            scope=scope,
            caller=caller,
            services=services,
            operation=plan.preflight.operation,
            preflight=plan.preflight,
            pending_ids=plan.target_ids,
            specs=plan.task_specs(source=caller.source),
            states=dict(plan.states),
            dependencies=dependencies,
        )
        return ToolOutcome(value=submitted.batch)
    ratio = get_aspect_ratio(project, "characters" if args.action == "asset" else "storyboards")
    asset_cost = (
        await estimate_image_batch_cost(
            project,
            [lanes[key] for key in plan.new_task_ids],
            aspect_ratio=ratio,
            resolver=services.capabilities,
            session_factory=services.sessions,
        )
        if isinstance(plan, AssetSheetBatchPlan)
        else None
    )

    def row(key: str, reason: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {"unit_id": key}
        if reason:
            data["reason"] = reason
        if isinstance(plan, AssetSheetBatchPlan):
            data.update(shots=plan.shots.get(key, ()), depends_on=plan.dependencies.get(key))
            if not reason and asset_cost is not None:
                data.update(asset_cost.image_price(lanes[key]))
        return data

    if isinstance(plan, StoryboardImageBatchPlan):
        states = plan.states
        calls: list[ImageCall] = [(models.get(key), lanes[key], ratio, None) for key in plan.new_task_ids]
        body: dict[str, Any] = {
            **_selection(
                [[key] for key in plan.new_task_ids],
                {key for key, state in states.items() if artifact_is_reusable(state)},
            ),
            **await _image_price(project, calls, services),
        }
    else:
        assert asset_cost is not None
        body = {
            "targets": [row(key) for key in plan.new_task_ids],
            "estimated_cost": asset_cost.total or None,
            "unpriced_count": asset_cost.unpriced_count,
        }
    return ToolOutcome(
        value={
            **body,
            "skipped": [
                *(row(key, "generating") for key in plan.target_ids if key in plan.generating),
                *(row(item.unit_id, "reuse") for item in plan.preflight.skipped),
                *(row(item.unit_id, item.problem.code) for item in plan.preflight.items if item.problem),
            ],
        }
    )


async def _empty_batch(
    scope: ProjectScope, caller: CallerContext, services: Services, preflight: GenerationBatchResult | None = None
) -> ToolOutcome[GenerationToolValue]:
    result = preflight or GenerationResultBuilder("generate_videos", GenerationSelectionMode.MISSING_ONLY).build()
    submitted = await submit_media_generation(
        scope=scope,
        caller=caller,
        services=services,
        operation=result.operation,
        preflight=result,
        pending_ids=[],
        specs=[],
    )
    return ToolOutcome(value=submitted.batch)


async def _videos(
    args: GenerationRequest,
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    *,
    preview: bool,
) -> ToolOutcome[GenerationToolValue]:
    episode = args.episode_id
    ids = args.unit_ids
    gaps = []
    if args.timeline_id:
        view = await EditTimelineService(services.projects).read(scope.project_name, args.timeline_id)
        episode = view.timeline.episode
        gaps = [
            {"clip_id": clip.id, "unit_id": clip.unit_id, "reason": clip.status}
            for clip in view.clips
            if clip.status != "ready"
        ]
        ids = list(dict.fromkeys(row["unit_id"] for row in gaps if row["reason"] == "video_missing"))
        if not ids:
            if not preview:
                return await _empty_batch(scope, caller, services)
            return ToolOutcome(
                value={
                    "gaps": gaps,
                    "calls": [],
                    "targets": [],
                    "skipped": [],
                    "estimated_cost": None,
                    "unpriced_count": 0,
                }
            )
    assert episode is not None
    project = await asyncio.to_thread(services.projects.load_project, scope.project_name)
    entry = find_episode(project, episode)
    if not entry or not entry.get("script_file"):
        raise StoryboardBatchEpisodeNotFound(episode)
    request = GenerateVideosRequest(
        script=entry["script_file"].removeprefix("scripts/"),
        target=SelectedTarget(scope="selected", ids=list(dict.fromkeys(ids))) if ids else AllTarget(scope="all"),
        force=args.force,
        confirmed_request_duration_seconds=args.confirmed_request_duration_seconds,
        confirmed_request_durations=args.confirmed_request_durations,
    )
    if not preview:
        outcome = await submit_video_generation(ToolRequest(request), scope, caller, services)
        if isinstance(outcome.value, dict) and "generation_result" in outcome.value:
            # 等待器已提交过这一批，即使整批复用也保留原批次和终态。
            if outcome.value.get("batch_id"):
                return outcome
            batch = await _empty_batch(scope, caller, services, outcome.value["generation_result"])
            if admission := outcome.value.get("batch_admission"):
                # 跨档待确认与拒绝都会产生受阻回执，保留准入结论供宿主区分。
                return ToolOutcome(
                    value={
                        "generation_batch": batch.value,
                        "batch_admission": admission,
                        "summary": outcome.value["summary"],
                    }
                )
            return batch
        return outcome
    result = await preview_video_quote(ToolRequest(request), scope, caller, services)
    if not isinstance(result.value, dict) or "video_quote" not in result.value:
        return result
    sheet: VideoQuoteSheet = result.value["video_quote"]
    # 专用报价单计入确认后的费用，统一估算只合计本次能提交的目标。
    ready = VideoQuoteSheet(tuple(unit for unit in sheet.units if not unit.confirmation_required))
    skipped = []
    for unit in sheet.units:
        if unit.confirmation_required:
            price = unit.priced_cost
            skipped.append(
                {
                    "unit_id": unit.unit_id,
                    "reason": DURATION_CONFIRMATION_CODE,
                    "request_duration_seconds": unit.request_duration_seconds,
                    "estimated_cost": {price[1]: price[0]} if price else None,
                    "billing_mode": unit.cost.get("billing_mode") if unit.cost else None,
                }
            )
        elif unit.outcome != VideoQuoteOutcome.GENERATE:
            skipped.append({"unit_id": unit.unit_id, "reason": unit.problems[0].code if unit.problems else "reuse"})
    return ToolOutcome(
        value={
            **_selection(
                [[u.unit_id] for u in ready.units if u.outcome == VideoQuoteOutcome.GENERATE],
                {u.unit_id for u in ready.units if u.redo},
            ),
            "skipped": skipped,
            "estimated_cost": ready.estimated_total or None,
            "unpriced_count": ready.unpriced_count,
            "confirmed_request_durations": sheet.confirmed_request_durations,
            "gaps": gaps,
        }
    )


async def _run(
    request: ToolRequest[GenerationRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    *,
    preview: bool,
) -> ToolOutcome[GenerationToolValue]:
    args = request.value
    try:
        handle = _videos if args.action == "video" else _grids if args.storyboard_method == "grid" else _images
        return await handle(args, scope, caller, services, preview=preview)
    except StoryboardBatchEpisodeNotFound, AssetBatchEpisodeNotFound:
        problem = ToolProblem("episode_not_found", "episode_not_found", params={"episode": args.episode_id})
    except ApiError as exc:
        problem = ToolProblem(exc.key, exc.key, params=dict(exc.params))
    except StoryboardBatchRouteMismatch:
        problem = ToolProblem("video_route_is_reference_video", "video_route_is_reference_video")
    except FileNotFoundError:
        problem = ToolProblem("project_not_found", "project_not_found", params={"name": scope.project_name})
    except EditTimelineError as exc:
        key, params = edit_timeline_message(exc.code, exc.params) or ("edit_timeline_invalid", {})
        problem = ToolProblem(key, str(exc), params=params)
    except ValueError:
        problem = ToolProblem(
            "storyboard_batch_script_invalid", "storyboard_batch_script_invalid", params={"episode": args.episode_id}
        )
    return ToolOutcome(problem=problem)


async def estimate_generation(
    request: ToolRequest[GenerationRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GenerationToolValue]:
    return await _run(request, scope, caller, services, preview=True)


async def submit_generation(
    request: ToolRequest[GenerationRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GenerationToolValue]:
    return await _run(request, scope, caller, services, preview=False)
