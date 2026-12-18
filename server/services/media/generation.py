"""按稳定目标预检或提交。只有提交会创建批次，两个入口各自重新读取项目。"""

import asyncio
import re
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
from lib.generation.spec import resolve_target_settings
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
from server.services.grid.grid_operations import GenerateGridRequest, submit_grid_plan
from server.services.grid.grid_submission import (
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
    count: int = Field(default=1, ge=1, le=8, strict=True)
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: Literal["single", "batch", "export"]
    action: Literal["storyboard", "asset", "video"]
    episode_id: int | None = Field(default=None, ge=1)
    unit_ids: list[str] | None = Field(
        default=None, min_length=1, description="镜头 ID 或设定图 ID（如 character/小林）"
    )
    timeline_id: str | None = Field(default=None, min_length=1)
    revision: PositiveInt | None = Field(default=None, description="补片所依据的剪辑修订，unit_ids 限定已选镜头")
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
            if self.action != "video" or not self.timeline_id or self.force or self.episode_id is not None:
                raise ValueError("export requires a timeline and fills its missing videos")
        elif self.timeline_id or self.revision is not None or (not self.episode_id and self.action != "asset"):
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


class GridApprovalEstimate(GenerationRequest):
    """仅供审批卡估算。generate_grid 点名就重做，省略镜头时只补缺失。"""

    approval_tool: Literal["generate_grid"]

    @model_validator(mode="after")
    def validate_grid_selection(self) -> Self:
        if self.storyboard_method != "grid" or self.force != (self.unit_ids is not None):
            raise ValueError("generate_grid requires a grid batch and redoes exactly the selected shots")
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
        if name == "generate_grid":
            grid = GenerateGridRequest.model_validate(arguments)
            if grid.list_only:
                return None
            return GridApprovalEstimate(
                approval_tool="generate_grid",
                scope="batch",
                action="storyboard",
                episode_id=episode_id,
                storyboard_method="grid",
                unit_ids=grid.scene_ids,
                force=grid.scene_ids is not None,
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
        # 沿用 generate_grid 的整批规划。只有统一提交在规划时逐组校验模型通道。
        whole_batch = preview and isinstance(args, GridApprovalEstimate)
        plan = await plan_grid_submission(
            project=loaded.project,
            project_path=loaded.project_path,
            script=loaded.script,
            script_file=loaded.script_file,
            episode=loaded.episode,
            scene_ids=args.unit_ids,
            missing_only=not args.force,
            section=section,
            partial=not whole_batch,
            capabilities=None if whole_batch else services.capabilities,
            active_grid_tasks=queue_active_grid_tasks(
                services.queue, project_name=scope.project_name, script_file=loaded.script_file, user_id=caller.user_id
            ),
        )
        if not preview:
            return await submit_grid_plan(plan, scope, caller, services)
        calls: list[ImageCall] = []
        groups = []
        skipped = [{"unit_id": row.unit_id, "reason": "reuse"} for row in plan.skipped]
        refused = plan.refused
        for chunk in plan.chunks:
            if chunk.action is GridChunkAction.GENERATE and not refused:
                model = chunk.scenes[0].get("image_model")
                lane: ImageLane = "i2i" if chunk.reference_count else "t2i"
                calls.append(
                    (
                        model,
                        lane,
                        chunk.layout.grid_aspect_ratio,
                        chunk.reference_count,
                        chunk.scenes[0].get("image_resolution"),
                    )
                )
                groups.append(list(chunk.report_ids))
            elif chunk.action in (GridChunkAction.IN_FLIGHT, GridChunkAction.UNSPLIT) and chunk.grid:
                reason = "generating" if chunk.action is GridChunkAction.IN_FLIGHT else "unsplit"
                skipped.extend({"unit_id": key, "reason": reason, "grid_id": chunk.grid.id} for key in chunk.report_ids)
        skipped.extend({"unit_id": row.scene_id, "reason": row.problem.code} for row in (*plan.blocked, *plan.withheld))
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
        lanes = {key: "i2i" if plan.units[key].image_to_image else "t2i" for key in plan.target_ids}
        dependencies = plan.dependencies
        from lib.generation.spec import asset_settings

        views = {}
        problems = {}
        lane_problems = {}
        for key, lane in lanes.items():
            unit = plan.units[key]
            view = asset_settings(project, "character_derivative" if unit.is_derivative else unit.asset_type, unit.name)
            views[key] = view
            slot = (lane, view.get("image_provider_" + lane), view.get("_target_image_resolution"))
            if slot not in lane_problems:
                lane_problems[slot] = await image_lane_problem(view, lane, services.capabilities)
            problems[key] = lane_problems[slot]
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
        lanes = dict(plan.lanes)
        dependencies = None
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
    asset_prices = {}
    totals: dict[str, float] = {}
    unknown = 0
    if isinstance(plan, AssetSheetBatchPlan):
        prices = {}
        for key in plan.new_task_ids:
            view = views[key]
            lane = lanes[key]
            slot = (lane, view.get("image_provider_" + lane), view.get("_target_image_resolution"))
            if slot not in prices:
                prices[slot] = await estimate_image_batch_cost(
                    view, [lane], aspect_ratio=ratio, resolver=services.capabilities, session_factory=services.sessions
                )
            cost = prices[slot]
            asset_prices[key] = cost.image_price(lane)
            unknown += cost.unpriced_count
            for currency, amount in cost.total.items():
                totals[currency] = round(totals.get(currency, 0) + amount, 6)

    def row(key: str, reason: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {"unit_id": key}
        if reason:
            data["reason"] = reason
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
    issues = {clip.unit_id: clip.status for clip in view.clips if clip.status != "ready"}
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
            if clip.status != "ready"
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
            skipped.append({"unit_id": unit.unit_id, "reason": unit.problems[0].code if unit.problems else "reuse"})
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
        from lib.generation.generation_queue import candidate_count

        with candidate_count.set(args.count):
            result = await handle(args, scope, caller, services, preview=preview)
        if preview and isinstance(result.value, dict):
            data = result.value
            calls = len(data.get("calls", data.get("targets", [])))
            data.update(
                target_count=len(data.get("targets", [])), count_per_target=args.count, total_calls=calls * args.count
            )
            if price := data.get("estimated_cost"):
                data["estimated_cost"] = {c: a * args.count for c, a in price.items()}
            if "unpriced_count" in data:
                data["unpriced_count"] *= args.count
        return result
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
