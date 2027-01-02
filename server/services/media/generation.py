"""按稳定目标预检或提交。只有提交会创建批次，两个入口各自重新读取项目。"""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from lib.artifacts.version_manager import VersionManager
from lib.edit_timeline.errors import EditTimelineError, edit_timeline_message
from lib.edit_timeline.readout import EditTimelineReadout
from lib.edit_timeline.service import EditTimelineService
from lib.edit_timeline.sources import selected_snapshot
from lib.edit_timeline.store import EditTimelineStore
from lib.final_cut.basis import video_resource_type_for
from lib.generation.asset_admission import ASSET_RESOURCE_BUSY_CODE, AssetResourceBusy
from lib.generation.batch_admission import DURATION_CONFIRMATION_CODE
from lib.generation.generation_queue_client import TargetNoLongerMissing
from lib.generation.generation_result import (
    GenerationAction,
    GenerationBatchResult,
    GenerationProblem,
    GenerationProblemCode,
    GenerationResultBuilder,
    GenerationSelectionMode,
    artifact_is_reusable,
)
from lib.generation.spec import ReferenceInput, generation_options, request_settings, resolve_target_settings
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import ProjectManager, find_episode, resolve_episode_script_binding
from lib.script.script_editor import resolve_items
from server.services.admission.asset_sheet_batch import (
    DERIVATIVE_OWNER_SHEET_MISSING,
    AssetBatchEpisodeNotFound,
    AssetSheetBatchPlan,
    AssetSheetScope,
    load_asset_sheet_batch_plan,
)
from server.services.admission.cost_estimation import ImageLane, estimate_image_batch_cost
from server.services.admission.image_references import image_lane_problem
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
    GridChunkAction,
    grid_submission_section,
    plan_grid_submission,
    queue_active_grid_tasks,
)
from server.services.media.asset_views import Slot, generate_asset_views
from server.services.media.batch_submission import GenerationToolValue, estimate_skip, submit_media_generation
from server.services.media.free_generation import FreeRequest
from server.services.media.free_generation import resolve as resolve_free
from server.services.media.free_generation import submit as submit_free
from server.services.media.image_edits import EditableResourceType, EditImagesRequest, ImageEdit, edit_images
from server.services.media.narration_audio import GenerateNarrationAudioRequest, generate_narration_audio
from server.services.media.videos import (
    AllTarget,
    GenerateVideosRequest,
    SelectedTarget,
    preview_video_quote,
    submit_video_generation,
)
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    ScriptFilename,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
)
from server.services.tasks.formal_image_commit import get_aspect_ratio
from server.services.tasks.image_edit_tasks import edit_version_resource_type


class GenerationRequest(BaseModel):
    count: int = Field(default=1, ge=1, le=8, strict=True, description="每个目标生成的候选数量，默认 1。")
    model_config = ConfigDict(extra="forbid", frozen=True)

    target: (
        Literal[
            "asset_sheets",
            "asset_views",
            "storyboards",
            "image_edits",
            "narration_audio",
            "videos",
            "reference_videos",
            "video_upgrades",
            "timeline_missing_videos",
            "free_image",
            "free_video",
        ]
        | None
    ) = Field(
        None,
        description="生成目标。正式镜头传 episode_id，样片转高清传 video_upgrades 与 episode_id，时间线补片传 timeline_id，自由生成传 prompt，局部编辑传 resource_type 和 edits。",
    )
    scope: Literal["single", "batch", "export"] = Field(
        default="batch", description="通常省略。single 限定一个 unit_id，时间线补片由 target 自动选择 export。"
    )
    action: (
        Literal[
            "storyboard",
            "asset",
            "asset_views",
            "video",
            "video_upgrade",
            "image_edits",
            "narration_audio",
            "free_image",
            "free_video",
        ]
        | None
    ) = Field(default=None, description="已提供 target 时省略，由服务端推导生成动作。")
    draft: bool = Field(
        default=False,
        description="是否为支持两阶段生成的视频模型生成低成本样片（Draft）；仅用于 videos / reference_videos。",
    )
    source_versions: dict[str, PositiveInt] | None = Field(
        default=None,
        description="样片转正片时按镜头 ID 指定源样片版本号；省略时使用该镜头当前选中的样片版本。",
    )
    model: str | None = Field(None, pattern=r"^[^/]+/.+$", description="仅本次指定 provider/model，不修改项目设置")
    resolution: str | None = Field(None, min_length=1)
    aspect_ratio: str | None = Field(None, pattern=r"^[1-9]\d*:[1-9]\d*$")
    duration_seconds: PositiveInt | None = None
    generate_audio: bool | None = None
    extra_ref_material_ids: tuple[str, ...] = ()
    reference_inputs: tuple[ReferenceInput, ...] = ()
    client_request_id: str | None = Field(
        None, min_length=1, max_length=256, description="重试同一次提交时复用；新的提交使用新的 ID"
    )
    prompt: str | None = Field(None, min_length=1)
    resource_type: EditableResourceType | None = None
    edits: list[ImageEdit] | None = Field(None, min_length=1)
    script_file: ScriptFilename | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not (target := data.get("target")):
            return data
        if not isinstance(target, str):
            raise ValueError("invalid target")
        action = {
            "asset_sheets": "asset",
            "storyboards": "storyboard",
            "videos": "video",
            "reference_videos": "video",
            "video_upgrades": "video_upgrade",
            "timeline_missing_videos": "video",
        }.get(target, target)
        if data.get("action", action) != action:
            raise ValueError("target 与 action 冲突：传 target 时请省略 action")
        scope = data.get("scope", "export" if target == "timeline_missing_videos" else "batch")
        if (scope == "export") != (target == "timeline_missing_videos"):
            raise ValueError("target/scope mismatch")
        return {**data, "action": action, "scope": scope}

    def submission_arguments(self) -> dict[str, Any]:
        arguments = self.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        if self.target:
            arguments.pop("action", None)
            if self.scope == "export":
                arguments.pop("scope", None)
        return arguments

    @property
    def references(self) -> tuple[ReferenceInput, ...]:
        return self.reference_inputs + tuple(
            ReferenceInput(kind="material", material_id=key) for key in self.extra_ref_material_ids
        )

    episode_id: int | None = Field(default=None, ge=1)
    unit_ids: list[str] | None = Field(
        default=None, min_length=1, description="镜头 ID 或设定图 ID（如 character/小林）"
    )
    timeline_id: str | None = Field(default=None, min_length=1)
    revision: PositiveInt | None = Field(default=None, description="补片所依据的剪辑修订，unit_ids 限定已选镜头")
    force: bool = Field(default=False, description="重做指定目标，默认只补缺失")
    slots: list[Slot] | None = Field(
        default=None,
        min_length=1,
        max_length=3,
        description="asset_views 的角度，省略补齐全部。如只需一张，传单个角度。",
    )
    storyboard_method: Literal["single", "grid"] | None = Field(
        default=None, description="分镜图默认逐张生成。批量可选 grid 生成联合图，审阅后再切分"
    )
    asset_type: AssetType | None = Field(default=None, description="只补这一类设定图；省略则覆盖全部类型")
    confirmed_request_duration_seconds: PositiveInt | None = Field(
        default=None,
        description="参考生视频跨档时适用于所有选中镜头的申请秒数。各镜头档位不同时改用 confirmed_request_durations。",
    )
    confirmed_request_durations: dict[str, PositiveInt] | None = Field(
        default=None, description="按镜头 ID 指定本次采用的跨档申请秒数，取自 estimate_generation 的同名字段。"
    )

    def _checked_unit_ids(self) -> list[str]:
        ids = self.unit_ids or []
        if any(not key.strip() for key in ids):
            raise ValueError("empty unit ID")
        if self.scope == "single" and len(ids) != 1:
            raise ValueError("single requires exactly one unit ID")
        return ids

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if self.action == "asset_views":
            ids = self._checked_unit_ids()
            if not ids or any(
                not key.startswith("character/") or not key.removeprefix("character/").strip() for key in ids
            ):
                raise ValueError("asset_views requires unit_ids from get_asset_sheet_status: character/name[/look]")
            if self.slots and len(set(self.slots)) != len(self.slots):
                raise ValueError("asset_views slots must be distinct")
            if self.scope == "export" or self.model_dump(
                exclude_defaults=True,
                exclude_none=True,
                exclude={"target", "action", "scope", "unit_ids", "slots", "force", "client_request_id"},
            ):
                raise ValueError("asset_views accepts unit_ids, slots, force and client_request_id")
            return self
        if self.slots is not None:
            raise ValueError("slots applies only to asset_views")
        if self.episode_id and self.script_file:
            raise ValueError("choose episode_id or script_file")
        if self.draft and self.action != "video":
            raise ValueError("draft applies only to video generation")
        if self.source_versions is not None and self.action != "video_upgrade":
            raise ValueError("source_versions applies only to video_upgrades")
        if self.action == "video_upgrade":
            if (
                not self.episode_id
                or self.scope == "export"
                or self.timeline_id
                or self.revision is not None
                or self.prompt
                or self.edits
                or self.resource_type
                or self.script_file
                or self.storyboard_method
                or self.asset_type
                or self.references
                or self.aspect_ratio
                or self.duration_seconds
                or self.generate_audio is not None
                or self.model
                or self.confirmed_request_duration_seconds is not None
                or self.confirmed_request_durations is not None
            ):
                raise ValueError(
                    "video_upgrades accepts episode_id, optional unit_ids/source_versions/resolution/force"
                )
            if self.count != 1:
                raise ValueError("video_upgrades supports count=1 only")
            self._checked_unit_ids()
            return self
        if self.action not in ("video", "free_video") and (self.duration_seconds or self.generate_audio is not None):
            raise ValueError("duration and generate_audio require video")
        if self.action == "narration_audio" and (self.references or self.aspect_ratio or self.resolution):
            raise ValueError("unsupported narration options")
        if not self.action:
            raise ValueError("缺少 target（如 asset_sheets/storyboards/videos/free_image）")
        if self.action in ("free_image", "free_video"):
            if (
                not self.prompt
                or not self.prompt.strip()
                or self.resource_type
                or self.revision
                or self.confirmed_request_duration_seconds
                or self.confirmed_request_durations
                or self.episode_id
                or self.unit_ids
                or self.timeline_id
                or self.scope == "export"
                or self.force
                or self.edits
                or self.script_file
                or self.storyboard_method
                or self.asset_type
            ):
                raise ValueError("free generation requires prompt and project scope")
            return self
        if self.prompt:
            raise ValueError("formal targets use project prompts")
        if self.action not in ("image_edits", "narration_audio") and (
            self.script_file or self.edits or self.resource_type
        ):
            raise ValueError("unexpected edit or narration input")
        if self.action == "image_edits":
            if (
                not self.resource_type
                or not self.edits
                or self.unit_ids
                or self.timeline_id
                or self.scope == "export"
                or self.asset_type
                or self.storyboard_method
                or self.revision
                or self.confirmed_request_duration_seconds
                or self.confirmed_request_durations
            ):
                raise ValueError("image_edits requires resource_type and edits")
            if self.resource_type == "storyboard" and not (self.script_file or self.episode_id):
                raise ValueError("select an episode")
            return self
        if self.action == "narration_audio" and (self.edits or self.resource_type):
            raise ValueError("unexpected edits")
        ids = self._checked_unit_ids()
        if self.scope == "export":
            if self.action != "video" or not self.timeline_id or self.force or self.episode_id is not None:
                raise ValueError("export requires a timeline and fills its missing videos")
        elif (
            self.timeline_id
            or self.revision is not None
            or (
                not self.episode_id
                and self.action != "asset"
                and not (self.script_file and self.action == "narration_audio")
            )
        ):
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


def generation_request_for_tool(name: str, arguments: dict[str, object]) -> GenerationRequest | None:
    if name == "submit_generation":
        try:
            return GenerationRequest.model_validate(arguments)
        except ValueError:
            pass
    return None


def _selection(groups: list[list[str]], redo: set[str] | frozenset[str]) -> dict[str, Any]:
    targets = [{"unit_id": key, "kind": "redo" if key in redo else "new"} for group in groups for key in group]
    return {"targets": targets, "calls": [{"unit_ids": group} for group in groups]}


type ImageCall = tuple[str | None, ImageLane, str, int | None, str | None]


async def _image_price(project: dict, calls: list[ImageCall], services: Services) -> dict[str, Any]:
    from collections import Counter

    total: dict[str, float] = {}
    unknown = 0
    for (model, lane, ratio, references, resolution), count in Counter(calls).items():
        lanes: list[ImageLane] = [lane]
        price = await estimate_image_batch_cost(
            resolve_target_settings(project, {"image_model": model, "image_resolution": resolution}),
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
            project=request_settings(loaded.project),
            project_path=loaded.project_path,
            script=loaded.script,
            script_file=loaded.script_file,
            episode=loaded.episode,
            scene_ids=args.unit_ids,
            missing_only=not args.force,
            section=section,
            partial=True,
            capabilities=services.capabilities,
            active_grid_tasks=queue_active_grid_tasks(
                services.queue, project_name=scope.project_name, script_file=loaded.script_file, user_id=caller.user_id
            ),
        )
        if not preview:
            return await submit_grid_plan(plan, scope, caller, services)
        calls: list[ImageCall] = []
        groups = []
        skipped = [estimate_skip(row.unit_id, "reuse") for row in plan.skipped]
        for chunk in plan.chunks:
            if chunk.action is GridChunkAction.GENERATE:
                model = chunk.scenes[0].get("image_model")
                lane: ImageLane = "i2i" if chunk.reference_count or args.references else "t2i"
                calls.append(
                    (
                        model,
                        lane,
                        chunk.layout.grid_aspect_ratio,
                        (chunk.reference_count or 0) + len(args.references),
                        chunk.scenes[0].get("image_resolution"),
                    )
                )
                groups.append(list(chunk.report_ids))
            elif chunk.action in (GridChunkAction.IN_FLIGHT, GridChunkAction.UNSPLIT) and chunk.grid:
                reason = "generating" if chunk.action is GridChunkAction.IN_FLIGHT else "unsplit"
                skipped.extend({"unit_id": key, "reason": reason, "grid_id": chunk.grid.id} for key in chunk.report_ids)
        skipped.extend(estimate_skip(row.scene_id, row.problem) for row in (*plan.blocked, *plan.withheld))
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
    views: dict[str, dict] = {}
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
        # Agent 全部目标都因占用无法入队时，沿用原有的工具错误；混合批次保留逐项回执。
        if (
            not preview
            and caller.source != "webui"
            and not plan.targets
            and plan.preflight.items
            and all(item.problem and item.problem.code == ASSET_RESOURCE_BUSY_CODE for item in plan.preflight.items)
        ):
            raise AssetResourceBusy()
        lanes = {key: "i2i" if plan.units[key].image_to_image else "t2i" for key in plan.target_ids}
        if args.references:
            lanes = dict.fromkeys(plan.target_ids, "i2i")
        dependencies = plan.dependencies
        from lib.generation.spec import asset_settings

        problems = {}
        lane_problems = {}
        asset_limits: dict[tuple[str | None, str | None], tuple[int | None, str]] = {}
        project_path = (
            await asyncio.to_thread(services.projects.get_project_path, scope.project_name) if args.references else None
        )
        for key, lane in lanes.items():
            unit = plan.units[key]
            view = asset_settings(project, unit.task_type, unit.name)
            views[key] = view
            slot = (lane, view.get("image_provider_" + lane), view.get("_target_image_resolution"))
            if slot not in lane_problems:
                lane_problems[slot] = await image_lane_problem(view, lane, services.capabilities)
            issue = lane_problems[slot]
            if issue is None and args.references and project_path is not None:
                from lib.backends.image_errors import ImageCapabilityError
                from server.services.admission.image_references import (
                    check_asset_image_limit,
                    limit_problem,
                    reference_image_limit,
                )

                limit_key = (view.get("image_provider_i2i"), view.get("_target_image_resolution"))
                if limit_key not in asset_limits:
                    asset_limits[limit_key] = await reference_image_limit(scope.project_name, view, project_path)
                limit = asset_limits[limit_key]
                try:
                    base_count = await asyncio.to_thread(
                        check_asset_image_limit,
                        project,
                        project_path,
                        unit.asset_type,
                        unit.name,
                        owner=unit.owner,
                        limit=limit,
                    )
                    maximum, model_name = limit
                    if maximum is not None and base_count + len(args.references) > maximum:
                        raise ImageCapabilityError(
                            "image_reference_images_exceeded",
                            model=model_name,
                            count=base_count + len(args.references),
                            limit=maximum,
                            names=", ".join(r.material_id or r.locator or "" for r in args.references),
                        )
                except ImageCapabilityError as exc:
                    issue = limit_problem(exc)
            problems[key] = issue
        # 估算不会提交正在生成的基础造型，依赖它的造型也不能单独勾选。
        pending = plan.generating if preview else frozenset()
        if any(problems.values()) or (dependencies and pending):
            builder = GenerationResultBuilder.from_preflight(plan.preflight)
            accepted = []
            for target in plan.targets:
                key = target.unit_id
                issue = problems[key]
                owner = dependencies.get(key)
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
    else:
        assert args.episode_id is not None
        loaded = await run_sync_transaction(
            load_episode_storyboard_script, services.projects, scope.project_name, args.episode_id
        )
        plan, _ = await load_storyboard_image_batch_plan(
            services.projects,
            services.queue,
            project_name=scope.project_name,
            loaded=loaded,
            capabilities=services.capabilities,
            user_id=caller.user_id,
            unit_ids=args.unit_ids,
            force=args.force,
        )
        project = loaded.project
        lanes = dict.fromkeys(plan.target_ids, "i2i") if args.references else dict(plan.lanes)
        dependencies = plan.dependencies
        # 估算不会提交正在生成的上游镜头，依赖它的下游镜头也不能单独勾选。
        if preview and dependencies and plan.generating:
            builder = GenerationResultBuilder.from_preflight(plan.preflight)
            accepted = []
            for target in plan.targets:
                key = target.unit_id
                parent = dependencies.get(key)
                if parent and (
                    parent in builder.recorded_ids or (parent in plan.generating and key not in plan.generating)
                ):
                    builder.block(
                        key,
                        problem=GenerationProblem(
                            code=GenerationProblemCode.DEPENDENCY_FAILED,
                            detail=f"引用镜头 {parent} 正在生成，请待完成后再试",
                            action=GenerationAction.GENERATE_DEPENDENCY,
                            params={"dependency": parent},
                        ),
                        artifact_key=target.artifact_key,
                        artifact_path=target.artifact_path,
                        artifact_status=target.status,
                    )
                else:
                    accepted.append(target)
            plan = replace(
                plan,
                targets=tuple(accepted),
                preflight=builder.build(),
                dependencies={t.unit_id: dependencies[t.unit_id] for t in accepted if t.unit_id in dependencies},
                lanes={t.unit_id: plan.lanes[t.unit_id] for t in accepted},
                models={t.unit_id: plan.models.get(t.unit_id) for t in accepted},
                generating=plan.generating.intersection(t.unit_id for t in accepted),
            )
            lanes = dict.fromkeys(plan.target_ids, "i2i") if args.references else dict(plan.lanes)
            dependencies = plan.dependencies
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
    ratio = args.aspect_ratio or get_aspect_ratio(project, "characters" if args.action == "asset" else "storyboards")
    asset_prices = {}
    totals: dict[str, float] = {}
    unknown = 0
    if isinstance(plan, AssetSheetBatchPlan):
        prices = {}
        for key in plan.new_task_ids:
            view = views[key]
            lane = lanes[key]
            asset_ratio = args.aspect_ratio or get_aspect_ratio(view, plan.units[key].resource_type)
            price_key = (lane, view.get("image_provider_" + lane), view.get("_target_image_resolution"), asset_ratio)
            if price_key not in prices:
                prices[price_key] = await estimate_image_batch_cost(
                    view,
                    [lane],
                    asset=True,
                    aspect_ratio=asset_ratio,
                    resolver=services.capabilities,
                    session_factory=services.sessions,
                )
            cost = prices[price_key]
            asset_prices[key] = cost.image_price(lane)
            unknown += cost.unpriced_count
            for currency, amount in cost.total.items():
                totals[currency] = round(totals.get(currency, 0) + amount, 6)

    def row(key: str, reason: GenerationProblem | str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = estimate_skip(key, reason) if reason else {"unit_id": key}
        if isinstance(plan, AssetSheetBatchPlan):
            data.update(shots=plan.shots.get(key, ()), depends_on=plan.dependencies.get(key))
            if not reason and key in asset_prices:
                data.update(asset_prices[key])
        return data

    if isinstance(plan, StoryboardImageBatchPlan):
        states = plan.states
        resolutions = {item[plan.id_field]: item.get("image_resolution") for item in plan.items}
        calls: list[ImageCall] = [
            (plan.models.get(key), lanes[key], ratio, None, resolutions.get(key)) for key in plan.new_task_ids
        ]
        body: dict[str, Any] = {
            **_selection(
                [[key] for key in plan.new_task_ids],
                {key for key, state in states.items() if artifact_is_reusable(state)},
            ),
            **await _image_price(project, calls, services),
        }
    else:
        body = {
            "targets": [row(key) for key in plan.new_task_ids],
            "estimated_cost": totals or None,
            "unpriced_count": unknown,
        }
    return ToolOutcome(
        value={
            **body,
            "skipped": [
                *(row(key, "generating") for key in plan.target_ids if key in plan.generating),
                *(row(item.unit_id, "reuse") for item in plan.preflight.skipped),
                *(row(item.unit_id, item.problem) for item in plan.preflight.items if item.problem),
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


@contextmanager
def _missing_video_guard(
    projects: ProjectManager,
    project_name: str,
    timeline_id: str,
    revision: int,
    script_file: str,
    selected: frozenset[str],
    unit_id: str,
) -> Generator[None]:
    # 此时已持镜头准入锁，数据库写入还未提交。按删除路径的时间线 → 项目顺序只尝试取锁。
    store = EditTimelineStore(projects, project_name)
    root = projects.get_project_path(project_name)
    with (
        store.locked_timeline(timeline_id, blocking=False) as document,
        projects.file_lock(root / projects.PROJECT_FILE, blocking=False),
    ):
        if document.latest.number != revision:
            raise EditTimelineError("revision_conflict", "剪辑已更新", latest_revision=document.latest.number)
        # 同一修订保证已选缺口的片段与入出点不变。脚本归属、镜头和 current 视频仍可独立变化。
        project = projects.load_project(project_name)
        if not resolve_episode_script_binding(project, document.episode, script_file, require_indexed=True):
            raise TargetNoLongerMissing
        items, id_field, kind = resolve_items(projects.load_script_readonly(project_name, script_file))
        if (
            unit_id not in selected
            or not any(isinstance(item, dict) and item.get(id_field) == unit_id for item in items)
            or selected_snapshot(VersionManager(root), video_resource_type_for(kind), unit_id)
        ):
            raise TargetNoLongerMissing
        yield


def _export_preflight(view: EditTimelineReadout, excluded: set[str]) -> GenerationBatchResult:
    """回执已确认、但不属于当前补片目标的镜头。任一片段仍有缺口就不能报已补齐。"""
    builder = GenerationResultBuilder("generate_videos", GenerationSelectionMode.EXPLICIT)
    issues = {clip.unit_id: clip.status for clip in view.clips if clip.unit_id and clip.status != "ready"}
    for unit_id in dict.fromkeys(clip.unit_id for clip in view.clips if clip.unit_id in excluded):
        if status := issues.get(unit_id):
            builder.block(
                unit_id,
                problem=GenerationProblem(
                    code=GenerationProblemCode.UNIT_NOT_FOUND
                    if status == "unit_deleted"
                    else GenerationProblemCode.UNIT_INPUT_UNUSABLE,
                    detail="当前片段无法通过补片修复，请检查镜头、视频和入出点。",
                    action=GenerationAction.FIX_INPUT,
                    params={"clip_status": status},
                ),
            )
        else:
            builder.skip_unit(unit_id, reason="no_longer_missing")
    for unit_id in sorted(excluded - builder.recorded_ids):
        builder.block(
            unit_id,
            problem=GenerationProblem(
                code=GenerationProblemCode.UNIT_NOT_FOUND,
                detail="该镜头不在当前剪法中，请核对镜号和所选剪法。",
                action=GenerationAction.FIX_INPUT,
                params={"clip_status": "outside_timeline"},
            ),
        )
    return builder.build()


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
    gaps: list[dict[str, Any]] = []
    view = None
    preflight = None
    if args.timeline_id:
        view = await EditTimelineService(services.projects).read(scope.project_name, args.timeline_id)
        if args.revision is not None and args.revision != view.revision:
            raise EditTimelineError("revision_conflict", "剪辑已更新", latest_revision=view.revision)
        episode = view.timeline.episode
        gaps = [
            {"clip_id": clip.id, "unit_id": clip.unit_id, "reason": clip.status}
            for clip in view.clips
            if clip.unit_id and clip.status != "ready"
        ]
        # 报价之后素材和模型准入都可能变化。只缩小已确认的范围，空交集不能退化为全选。
        selected = set(ids) if ids else None
        ids = list(
            dict.fromkeys(
                row["unit_id"]
                for row in gaps
                if row["reason"] == "video_missing" and (selected is None or row["unit_id"] in selected)
            )
        )
        if not preview and selected and (excluded := selected.difference(ids)):
            preflight = _export_preflight(view, excluded)
        if not ids:
            if not preview:
                return await _empty_batch(scope, caller, services, preflight)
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
    from lib.project.project_manager import is_reference_video_project

    if args.references and is_reference_video_project(project):
        return ToolOutcome(
            problem=ToolProblem(
                "material_invalid",
                "参考生视频项目不支持额外参考图：参考图由正文的 @[名称] 提及在执行期派生",
            )
        )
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
        commit_guard = None
        if view is not None:
            assert ids
            commit_guard = partial(
                _missing_video_guard,
                services.projects,
                scope.project_name,
                view.timeline.id,
                view.revision,
                request.script,
                frozenset(ids),
            )
        outcome = await submit_video_generation(
            ToolRequest(request), scope, caller, services, commit_guard=commit_guard, preflight=preflight
        )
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
            skipped.append(estimate_skip(unit.unit_id, unit.problems[0] if unit.problems else "reuse"))
    if args.timeline_id:
        durations = {
            u.unit_id: u.request_duration_seconds for u in ready.units if u.outcome == VideoQuoteOutcome.GENERATE
        }
        for gap in gaps:
            if seconds := durations.get(gap["unit_id"]):
                gap["request_duration_seconds"] = seconds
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


async def _special(
    args: GenerationRequest, scope: ProjectScope, caller: CallerContext, services: Services, *, preview: bool
) -> ToolOutcome[GenerationToolValue]:
    script = args.script_file
    if args.episode_id:
        project = await asyncio.to_thread(services.projects.load_project, scope.project_name)
        entry = find_episode(project, args.episode_id)
        if not entry or not entry.get("script_file"):
            raise StoryboardBatchEpisodeNotFound(args.episode_id)
        script = entry["script_file"].removeprefix("scripts/")
    if args.action == "image_edits":
        assert args.resource_type
        assert args.edits
        edits = EditImagesRequest(resource_type=args.resource_type, edits=args.edits, script_file=script)
        result = await edit_images(ToolRequest(edits), scope, caller, services, preview=preview)
        if preview and isinstance(result.value, dict) and (targets := result.value.get("targets")):
            project = await asyncio.to_thread(services.projects.load_project, scope.project_name)
            result.value.update(
                await _image_price(
                    project,
                    [
                        (
                            args.model,
                            "i2i",
                            args.aspect_ratio
                            or get_aspect_ratio(project, edit_version_resource_type(args.resource_type)),
                            None,
                            args.resolution,
                        )
                    ]
                    * len(targets),
                    services,
                )
            )
        return result
    assert script
    narration = GenerateNarrationAudioRequest(script=script, segment_ids=args.unit_ids, force=args.force)
    return await generate_narration_audio(ToolRequest(narration), scope, caller, services, preview=preview)


async def _views(
    args: GenerationRequest, scope: ProjectScope, caller: CallerContext, services: Services, *, preview: bool
) -> ToolOutcome[GenerationToolValue]:
    return await generate_asset_views(
        args.unit_ids or [], args.slots, args.force, scope, caller, services, preview=preview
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
        if args.action in ("free_image", "free_video"):
            body = FreeRequest(
                media_type="image" if args.action == "free_image" else "video",
                prompt=args.prompt or "",
                model=args.model,
                resolution=args.resolution,
                aspect_ratio=args.aspect_ratio or "16:9",
                duration_seconds=args.duration_seconds,
                generate_audio=args.generate_audio,
                count=args.count,
                client_request_id=args.client_request_id,
                reference_inputs=args.references,
            )
            if preview:
                spec, quote = await resolve_free(body, scope.project_name, services)
                cost = quote["estimated_cost"]
                return ToolOutcome(
                    value={
                        **quote,
                        "estimated_cost": {quote["currency"]: cost} if cost is not None and quote["currency"] else None,
                        "unpriced_count": 0 if cost is not None else args.count,
                        "targets": [{"unit_id": args.action}],
                        "skipped": [],
                        "items": [spec.model_dump(mode="json")],
                        "blocked": [],
                    }
                )
            receipt = await submit_free(body, caller.user_id, scope.project_name, services, caller)
            batch = await services.queue.get_generation_batch(
                project_name=scope.project_name, batch_id=receipt["batch_id"], user_id=caller.user_id
            )
            return ToolOutcome(value={"generation_batch": batch, **receipt})
        if args.client_request_id and not preview:
            existing = await services.queue.formal_request_batch(
                scope.project_name, caller.user_id, args.client_request_id
            )
            if existing:
                return ToolOutcome(value=existing)
        from server.services.media.video_upgrades import handle_video_upgrades

        handle = (
            handle_video_upgrades
            if args.action == "video_upgrade"
            else _videos
            if args.action == "video"
            else _grids
            if args.storyboard_method == "grid"
            else _special
            if args.action in ("image_edits", "narration_audio")
            else _views
            if args.action == "asset_views"
            else _images
        )
        options = args.model_dump(
            mode="json",
            include={"model", "resolution", "aspect_ratio", "duration_seconds", "generate_audio", "client_request_id"},
            exclude_none=True,
        )
        if args.draft:
            options["draft"] = True
        if options:
            options["media_type"] = {"video": "video", "narration_audio": "audio"}.get(args.action or "", "image")
        from contextlib import AsyncExitStack

        from lib.db.repositories.task_repo import DuplicateClientRequestBatch
        from lib.generation.generation_admission import admission_file_lock
        from lib.generation.generation_queue import candidate_count

        material_ids = (
            sorted({r.material_id for r in args.references if r.kind == "material" and r.material_id})
            if not preview and args.references
            else []
        )
        async with AsyncExitStack() as material_locks:
            for mid in material_ids:
                await material_locks.enter_async_context(admission_file_lock("material", scope.project_name, mid))
            if args.references:
                from lib.generation.free_generation import reference_path

                root = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
                for ref in args.references:
                    if ref.slot != "reference_image":
                        raise ValueError("formal targets already define frame slots")
                    await reference_path(ref, root)
                options["reference_inputs"] = [r.model_dump(mode="json", exclude_none=True) for r in args.references]

            with candidate_count.set(args.count), generation_options.set(options):
                try:
                    result = await handle(args, scope, caller, services, preview=preview)
                except DuplicateClientRequestBatch as exc:
                    existing = await services.queue.get_generation_batch(
                        project_name=scope.project_name, user_id=caller.user_id, batch_id=exc.batch_id
                    )
                    return ToolOutcome(value=existing)
        if preview and isinstance(result.value, dict):
            data = result.value
            calls = len(data.get("calls", data.get("targets", [])))
            data.update(
                target_count=len(data.get("targets", [])), count_per_target=args.count, total_calls=calls * args.count
            )
            if price := data.get("estimated_cost"):
                data["estimated_cost"] = {c: a * args.count for c, a in price.items()}
            costs = data.get("estimated_cost") or {}
            data["currency"] = next(iter(costs)) if len(costs) == 1 else None
            data["blocked"] = [
                item for item in data.get("skipped", []) if item["reason"] not in ("reuse", "generating")
            ]
            data["items"] = [*data.get("targets", []), *data.get("skipped", [])]
            if "unpriced_count" in data:
                data["unpriced_count"] *= args.count
        return result
    except StoryboardBatchEpisodeNotFound, AssetBatchEpisodeNotFound:
        problem = ToolProblem("episode_not_found", "episode_not_found", params={"episode": args.episode_id})
    except ApiError as exc:
        from lib.script.shot_models import GridImageModelMismatch

        if isinstance(exc, GridImageModelMismatch):
            problem = ToolProblem("grid_target_conflict", exc.key, params={"settings": exc.settings})
        else:
            problem = ToolProblem(exc.key, exc.key, params=dict(exc.params))
    except StoryboardBatchRouteMismatch:
        problem = ToolProblem("video_route_is_reference_video", "video_route_is_reference_video")
    except FileNotFoundError:
        if args.references:
            return ToolOutcome(problem=ToolProblem("material_not_found", "找不到参考素材"))
        problem = ToolProblem("project_not_found", "project_not_found", params={"name": scope.project_name})
    except EditTimelineError as exc:
        key, params = edit_timeline_message(exc.code, exc.params) or ("edit_timeline_invalid", {})
        problem = ToolProblem(key, str(exc), params=params)
    except ValueError:
        if args.action in ("free_image", "free_video") or args.references:
            return ToolOutcome(problem=ToolProblem("material_invalid", "请核对素材引用和生成参数"))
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
    outcome = await _run(request, scope, caller, services, preview=True)
    if isinstance(outcome.value, dict):
        arguments = request.value.submission_arguments()
        if caller.source == "mcp":
            arguments["project"] = scope.project_name
        outcome.value["submit_arguments"] = arguments
    return outcome


async def submit_generation(
    request: ToolRequest[GenerationRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GenerationToolValue]:
    return await _run(request, scope, caller, services, preview=False)
