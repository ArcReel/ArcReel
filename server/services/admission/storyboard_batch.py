"""读取正式脚本并按生成目标规划分镜图，预检与提交共用。"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    active_artifact_currency_resolver,
    resolve_artifact_episode,
)
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.generation_input import append_reference_slots, project_input_observation
from lib.backends.image_errors import ImageCapabilityError
from lib.config.resolver import ConfigResolver
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import (
    TaskSpec,
)
from lib.generation.generation_result import (
    GenerationAction,
    GenerationBatchResult,
    GenerationCandidate,
    GenerationProblem,
    GenerationProblemCode,
    GenerationResultBuilder,
    GenerationTargetState,
    artifact_is_reusable,
    select_generation_targets,
)
from lib.generation.spec import ReferenceInput, generation_options, resolve_target_settings
from lib.infra.api_errors import BadRequestError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.validation_messages import default_translate
from lib.project.project_manager import ProjectManager, find_episode, is_reference_video_project
from lib.prompts.prompt_builders import render_storyboard_image_prompt
from lib.prompts.reference_image_numbering import ReferenceImageSlot, require_reference_image_limit
from lib.references.reference_admission import admit_storyboard_item
from lib.references.reference_catalog import build_reference_catalog
from lib.script.script_models import get_generated_assets, resolve_content_mode
from lib.script.script_skeleton import ensure_route_skeleton
from lib.script.storyboard_sequence import get_storyboard_items
from server.services.admission.cost_estimation import (
    ImageLane,
)
from server.services.admission.image_references import (
    active_storyboard_ids,
    image_lane_problem,
    limit_problem,
    reference_image_limit,
    storyboard_reference_images,
)
from server.services.admission.reference_admission import prompt_pending_problem, reference_admission_problems

STORYBOARD_BATCH_OPERATION = "generate_storyboards"


@dataclass(frozen=True, slots=True)
class _ExtraReference:
    logical_id: str | None
    logical_type: str = "material"


class StoryboardBatchEpisodeNotFound(LookupError):
    """集范围指向的集不在分集账本里，或这一集还没有正式脚本。"""

    def __init__(self, episode_id: int) -> None:
        self.episode_id = episode_id
        super().__init__(f"episode {episode_id} has no formal script in this project")


class StoryboardBatchRouteMismatch(ValueError):
    """参考生视频项目没有分镜图这一步，分镜批量不适用。"""


@dataclass(frozen=True, slots=True)
class EpisodeStoryboardScript:
    """集范围批量读取的项目现状：项目、这一集的正式脚本及其产物集号。"""

    project: dict[str, Any]
    project_path: Path
    script: dict[str, Any]
    script_file: str
    episode: int


def load_episode_storyboard_script(
    projects: ProjectManager, project_name: str, episode_id: int
) -> EpisodeStoryboardScript:
    """读取集范围批量的项目与正式脚本，并把守生成模式与剧本骨架。

    Raises:
        StoryboardBatchEpisodeNotFound: 集不存在，或还没有正式脚本。
        StoryboardBatchRouteMismatch: 项目走参考生视频。
        SkeletonRouteMismatchError: 剧本骨架与项目生成模式失配。
    """

    project = projects.load_project(project_name)
    if is_reference_video_project(project):
        raise StoryboardBatchRouteMismatch("参考生视频项目没有分镜图步骤")
    entry = find_episode(project, episode_id)
    recorded = entry.get("script_file") if entry is not None else None
    if not isinstance(recorded, str) or not recorded:
        raise StoryboardBatchEpisodeNotFound(episode_id)
    script_file = recorded.removeprefix("scripts/")
    try:
        script = projects.load_script(project_name, script_file)
    except FileNotFoundError as exc:
        raise StoryboardBatchEpisodeNotFound(episode_id) from exc
    ensure_route_skeleton(script, resolve_content_mode(script, project), project.get("generation_mode"))
    episode = resolve_artifact_episode(project=project, script=script, script_filename=script_file)
    return EpisodeStoryboardScript(
        project=project,
        project_path=projects.get_project_path(project_name),
        script=script,
        script_file=script_file,
        episode=episode,
    )


@dataclass(frozen=True, slots=True)
class StoryboardImageBatchPlan:
    """一次分镜图批量生成的规划：要提交的目标、逐项拒绝与复用。"""

    script_file: str
    items: Sequence[dict[str, Any]]
    id_field: str
    targets: tuple[GenerationTargetState, ...]
    preflight: GenerationBatchResult
    lanes: Mapping[str, ImageLane]
    models: Mapping[str, str | None]
    generating: frozenset[str] = frozenset()
    dependencies: Mapping[str, str] = field(default_factory=dict)

    @property
    def target_ids(self) -> list[str]:
        return [state.unit_id for state in self.targets]

    @property
    def states(self) -> dict[str, GenerationTargetState]:
        return {state.unit_id: state for state in self.targets}

    @property
    def new_task_ids(self) -> list[str]:
        """会新建付费任务的目标：扣掉已在生成中的。"""

        return [unit_id for unit_id in self.target_ids if unit_id not in self.generating]

    def task_specs(self, *, source: str) -> list[TaskSpec]:
        items_by_id = {str(item[self.id_field]): item for item in self.items if item.get(self.id_field)}
        return [
            TaskSpec.from_request(
                task_type="storyboard",
                media_type="image",
                resource_id=unit_id,
                prompt=items_by_id[unit_id].get("image_prompt"),
                script_file=self.script_file,
                unit_id=unit_id,
                dependency_resource_id=self.dependencies.get(unit_id),
                extra_payload={"shot_reference": items_by_id[unit_id].get("shot_reference")},
                source=source,
            )
            for unit_id in self.target_ids
        ]


async def plan_storyboard_image_batch(
    *,
    project_name: str,
    project: dict[str, Any],
    script: dict[str, Any],
    script_file: str,
    episode: int,
    resolver: ArtifactCurrencyResolver,
    project_path: Path,
    capabilities: ConfigResolver,
    requested_ids: Sequence[str] | None = None,
    active_ids: frozenset[str] = frozenset(),
    missing_only: bool = False,
) -> StoryboardImageBatchPlan:
    """选出这一批的分镜图目标并逐项判准入；``requested_ids`` 为 ``None`` 时只选缺分镜图的分镜。"""

    items, id_field, *_ = get_storyboard_items(script)
    items_by_id = {str(item[id_field]): item for item in items if item.get(id_field)}
    selected = set(requested_ids) if requested_ids is not None else None
    selection = await asyncio.to_thread(
        select_generation_targets,
        candidates=[
            GenerationCandidate(
                unit_id=unit_id,
                artifact_key=ArtifactKey.episode_storyboard(episode, unit_id),
                artifact_path=get_generated_assets(item).get("storyboard_image"),
            )
            for unit_id, item in items_by_id.items()
            if selected is None or unit_id in selected
        ],
        requested_ids=requested_ids,
        resolver=resolver,
    )
    builder = GenerationResultBuilder.from_selection(STORYBOARD_BATCH_OPERATION, selection)

    style = project.get("style", "")
    style_description = project.get("style_description", "")
    catalog = build_reference_catalog(project)
    index_by_id = {str(item.get(id_field)): index for index, item in enumerate(items)}
    lanes: dict[str, ImageLane] = {}
    admitted: dict[str, GenerationTargetState] = {}
    pending = {state.unit_id for state in selection.targets if not missing_only or not artifact_is_reusable(state)}
    dependencies: dict[str, str] = {}
    from lib.generation.free_generation import storyboard_extra_slots

    observation = await asyncio.to_thread(project_input_observation, project_path)
    extra = await storyboard_extra_slots(
        project_path,
        [ReferenceInput.model_validate(ref) for ref in generation_options.get().get("reference_inputs", ())],
    )
    limits: dict[str | None, tuple[int | None, str]] = {}
    problems: dict[tuple[str | None, ImageLane], GenerationProblem | None] = {}
    for state in sorted(selection.targets, key=lambda state: index_by_id[state.unit_id]):
        if state.unit_id not in pending:
            builder.skip(state)
            continue
        item = items_by_id[state.unit_id]
        problem = next(
            iter(reference_admission_problems(admit_storyboard_item(catalog, item), unit_id=state.unit_id)),
            None,
        )
        prompt = item.get("image_prompt")
        if problem is None and (prompt is None or (isinstance(prompt, str) and not prompt.strip())):
            problem = prompt_pending_problem(state.unit_id)
        if problem is None:
            try:
                render_storyboard_image_prompt(prompt, style=style, style_description=style_description)
            except (KeyError, TypeError, ValueError) as exc:
                problem = GenerationProblem(
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail=str(exc),
                    action=GenerationAction.FIX_INPUT,
                )
        same_episode_parent: str | None = None
        if problem is None:
            ref = item.get("shot_reference")
            same_episode_parent = (
                ref["shot_id"]
                if isinstance(ref, dict) and ref.get("episode") == episode and isinstance(ref.get("shot_id"), str)
                else None
            )
            if same_episode_parent and same_episode_parent not in pending and same_episode_parent in active_ids:
                problem = GenerationProblem(
                    code=GenerationProblemCode.DEPENDENCY_FAILED,
                    detail=f"引用镜头 {same_episode_parent} 正在生成，请待完成后再试",
                    action=GenerationAction.GENERATE_DEPENDENCY,
                    params={"dependency": same_episode_parent},
                )
        if problem is None:
            try:
                dependency = same_episode_parent if same_episode_parent in pending else None
                visuals = await asyncio.to_thread(
                    storyboard_reference_images,
                    project,
                    script,
                    project_path,
                    resource_id=state.unit_id,
                    observation=observation,
                    pending_shot=dependency,
                )
                slots: list[ReferenceImageSlot] = list(append_reference_slots(visuals, extra))
                if dependency:
                    dependencies[state.unit_id] = dependency
                    if not any(slot.logical_type == "storyboard" for slot in slots):
                        slots.insert(len(visuals), _ExtraReference(dependency, "storyboard"))
                model = generation_options.get().get("model") or item.get("image_model")
                lane: ImageLane = "i2i" if slots else "t2i"
                if slots:
                    if model not in limits:
                        limits[model] = await reference_image_limit(
                            project_name, resolve_target_settings(project, item), project_path
                        )
                    maximum, name = limits[model]
                    require_reference_image_limit(slots, maximum, model=name)
                if (model, lane) not in problems:
                    problems[model, lane] = await image_lane_problem(
                        resolve_target_settings(project, item), lane, capabilities
                    )
                problem = problems[model, lane]
                if problem is None:
                    lanes[state.unit_id] = lane
            except BadRequestError as exc:
                problem = GenerationProblem(
                    code=exc.key,
                    detail=default_translate(exc.key, **exc.params),
                    params=exc.params,
                    action=GenerationAction.GENERATE_DEPENDENCY
                    if exc.key == "shot_reference_image_missing"
                    else GenerationAction.FIX_INPUT,
                )
            except ImageCapabilityError as exc:
                problem = limit_problem(exc)
        if problem is not None:
            builder.block(
                state.unit_id,
                problem=problem,
                artifact_key=state.artifact_key,
                artifact_path=state.artifact_path,
                artifact_status=state.status,
            )
            continue
        admitted[state.unit_id] = state

    # 引用装配已拒绝环。按依赖顺序传播准入失败，避免下游误用上游的旧图。
    graph = TopologicalSorter({key: [dependencies[key]] if key in dependencies else [] for key in admitted})
    targets: list[GenerationTargetState] = []
    for key in graph.static_order():
        if key not in admitted:
            continue
        parent = dependencies.get(key)
        if parent and parent in builder.recorded_ids:
            state = admitted[key]
            builder.block(
                key,
                problem=GenerationProblem(
                    code=GenerationProblemCode.DEPENDENCY_FAILED,
                    detail=f"引用镜头 {parent} 无法生成，已跳过",
                    action=GenerationAction.GENERATE_DEPENDENCY,
                    params={"dependency": parent},
                ),
                artifact_key=state.artifact_key,
                artifact_path=state.artifact_path,
                artifact_status=state.status,
            )
            continue
        targets.append(admitted[key])

    return StoryboardImageBatchPlan(
        dependencies={s.unit_id: dependencies[s.unit_id] for s in targets if s.unit_id in dependencies},
        script_file=script_file,
        items=items,
        id_field=id_field,
        targets=tuple(targets),
        preflight=builder.build(),
        lanes={s.unit_id: lanes[s.unit_id] for s in targets},
        models={s.unit_id: items_by_id[s.unit_id].get("image_model") for s in targets},
        generating=active_ids.intersection(state.unit_id for state in targets),
    )


async def load_storyboard_image_batch_plan(
    projects: ProjectManager,
    queue: GenerationQueue,
    *,
    project_name: str,
    capabilities: ConfigResolver,
    loaded: EpisodeStoryboardScript,
    user_id: str,
    unit_ids: list[str] | None = None,
    force: bool = False,
) -> tuple[StoryboardImageBatchPlan, ArtifactCurrencyResolver]:
    """检查本批的在途任务，重读脚本后再按当前镜头模型规划。"""

    items, id_field, *_ = get_storyboard_items(loaded.script)
    if unit_ids is None:
        resource_ids = [str(item[id_field]) for item in items if item.get(id_field)]
    else:
        resource_ids = list(unit_ids)
        selected = set(resource_ids)
        for item in items:
            sid = item.get(id_field)
            ref = item.get("shot_reference")
            if (
                sid in selected
                and isinstance(ref, dict)
                and ref.get("episode") == loaded.episode
                and isinstance(ref.get("shot_id"), str)
                and ref["shot_id"] not in selected
            ):
                resource_ids.append(ref["shot_id"])
                selected.add(ref["shot_id"])
    active_ids = await active_storyboard_ids(
        queue,
        project_name=project_name,
        script_file=loaded.script_file,
        resource_ids=resource_ids,
        user_id=user_id,
    )

    script = (
        await run_sync_transaction(projects.load_script, project_name, loaded.script_file)
        if resource_ids
        else loaded.script
    )
    resolver = await asyncio.to_thread(active_artifact_currency_resolver, loaded.project_path, loaded.project)
    plan = await plan_storyboard_image_batch(
        project_name=project_name,
        project=loaded.project,
        script=script,
        script_file=loaded.script_file,
        episode=loaded.episode,
        resolver=resolver,
        project_path=loaded.project_path,
        capabilities=capabilities,
        active_ids=active_ids,
        requested_ids=unit_ids,
        missing_only=not force,
    )
    return plan, resolver
