"""读取正式脚本并按生成目标规划分镜图，预检与提交共用。"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    active_artifact_currency_resolver,
    resolve_artifact_episode,
)
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.generation_input import project_input_observation
from lib.backends.image_errors import ImageCapabilityError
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
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import ProjectManager, find_episode, is_reference_video_project
from lib.prompts.prompt_builders import render_storyboard_image_prompt
from lib.references.reference_admission import admit_storyboard_item
from lib.references.reference_catalog import build_reference_catalog
from lib.script.script_models import get_generated_assets, resolve_content_mode
from lib.script.script_skeleton import ensure_route_skeleton
from lib.script.shot_models import shot_project
from lib.script.storyboard_sequence import (
    build_storyboard_dependency_plan,
    get_storyboard_items,
)
from server.services.admission.cost_estimation import (
    ImageLane,
)
from server.services.admission.image_references import (
    active_storyboard_ids,
    check_storyboard_image_limit,
    limit_problem,
    reference_image_limit,
)
from server.services.admission.reference_admission import reference_admission_problems

STORYBOARD_BATCH_OPERATION = "generate_storyboards"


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
    episode = resolve_artifact_episode(project=project, script=script, script_filename=script_file) or episode_id
    return EpisodeStoryboardScript(
        project=project,
        project_path=projects.get_project_path(project_name),
        script=script,
        script_file=script_file,
        episode=episode,
    )


def storyboard_image_prompt(segment: dict[str, Any], style: str, style_description: str, id_field: str) -> str:
    """一张分镜图实发的提示词；提示词缺失时抛 ``ValueError``。"""

    image_prompt = segment.get("image_prompt", "")
    if not image_prompt:
        raise ValueError(f"分镜 {segment[id_field]} 缺少 image_prompt 字段")
    return render_storyboard_image_prompt(image_prompt, style=style, style_description=style_description)


@dataclass(frozen=True, slots=True)
class StoryboardImageBatchPlan:
    """一次分镜图批量生成的规划：要提交的目标、逐项拒绝与复用、批内参考链。"""

    script_file: str
    items: Sequence[dict[str, Any]]
    id_field: str
    targets: tuple[GenerationTargetState, ...]
    preflight: GenerationBatchResult
    lanes: Mapping[str, ImageLane]
    models: Mapping[str, str | None]
    generating: frozenset[str] = frozenset()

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
                resource_id=plan.resource_id,
                prompt=items_by_id[plan.resource_id].get("image_prompt"),
                script_file=self.script_file,
                dependency_resource_id=plan.dependency_resource_id,
                dependency_group=plan.dependency_group,
                dependency_index=plan.dependency_index,
                unit_id=plan.resource_id,
                source=source,
            )
            for plan in build_storyboard_dependency_plan(self.items, self.id_field, self.target_ids, self.script_file)
        ]


def plan_storyboard_image_batch(
    *,
    project: Mapping[str, Any],
    script: dict[str, Any],
    script_file: str,
    episode: int,
    resolver: ArtifactCurrencyResolver,
    project_path: Path,
    image_limit: tuple[int | None, str],
    model_limits: Mapping[str, tuple[int | None, str]] | None = None,
    requested_ids: Sequence[str] | None = None,
    active_ids: frozenset[str] = frozenset(),
    missing_only: bool = False,
) -> StoryboardImageBatchPlan:
    """选出这一批的分镜图目标并逐项判准入；``requested_ids`` 为 ``None`` 时只选缺分镜图的分镜。"""

    items, id_field, *_ = get_storyboard_items(script)
    items_by_id = {str(item[id_field]): item for item in items if item.get(id_field)}
    selection = select_generation_targets(
        candidates=[
            GenerationCandidate(
                unit_id=unit_id,
                artifact_key=ArtifactKey.episode_storyboard(episode, unit_id),
                artifact_path=get_generated_assets(item).get("storyboard_image"),
            )
            for unit_id, item in items_by_id.items()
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
    targets: list[GenerationTargetState] = []
    observation = project_input_observation(project_path)
    planned_ids = set(active_ids)
    for state in sorted(selection.targets, key=lambda state: index_by_id[state.unit_id]):
        if missing_only and artifact_is_reusable(state):
            builder.skip(state)
            continue
        item = items_by_id[state.unit_id]
        reference_problem = next(
            iter(reference_admission_problems(admit_storyboard_item(catalog, item), unit_id=state.unit_id)),
            None,
        )
        problem = reference_problem
        if problem is None:
            try:
                storyboard_image_prompt(item, style, style_description, id_field)
            except (KeyError, TypeError, ValueError) as exc:
                problem = GenerationProblem(
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail=str(exc),
                    action=GenerationAction.FIX_INPUT,
                )
        if problem is None:
            try:
                count = check_storyboard_image_limit(
                    project,
                    script,
                    project_path,
                    episode=episode,
                    resource_id=state.unit_id,
                    limit=(model_limits or {}).get(item.get("image_model"), image_limit),
                    planned_ids=planned_ids,
                    observation=observation,
                )
                lanes[state.unit_id] = "i2i" if count else "t2i"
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
        targets.append(state)
        planned_ids.add(state.unit_id)

    return StoryboardImageBatchPlan(
        script_file=script_file,
        items=items,
        id_field=id_field,
        targets=tuple(targets),
        preflight=builder.build(),
        lanes=lanes,
        models={key: item.get("image_model") for key, item in items_by_id.items()},
        generating=active_ids.intersection(state.unit_id for state in targets),
    )


async def shot_image_limits(project_name: str, project: dict, path: Path, script: dict, ids: Sequence[str] | None):
    items, key, *_ = get_storyboard_items(script)
    selected = set(ids) if ids is not None else None
    limits = {}
    for item in items:
        model = item.get("image_model")
        if model and model not in limits and (selected is None or item[key] in selected):
            limits[model] = await reference_image_limit(project_name, shot_project(project, item), path)
    return limits


async def load_storyboard_image_batch_plan(
    projects: ProjectManager,
    queue: GenerationQueue,
    *,
    project_name: str,
    episode_id: int,
    user_id: str,
    unit_ids: list[str] | None = None,
    force: bool = False,
) -> tuple[EpisodeStoryboardScript, StoryboardImageBatchPlan]:
    """读取这一集的现状并规划一批分镜图，标出其中已在生成中的目标。"""

    loaded = await run_sync_transaction(load_episode_storyboard_script, projects, project_name, episode_id)
    image_limit = await reference_image_limit(project_name, loaded.project, loaded.project_path)
    model_limits = await shot_image_limits(project_name, loaded.project, loaded.project_path, loaded.script, unit_ids)
    items, id_field, *_ = get_storyboard_items(loaded.script)
    resource_ids = [str(item[id_field]) for item in items if item.get(id_field)]
    active_ids = await active_storyboard_ids(
        queue,
        project_name=project_name,
        script_file=loaded.script_file,
        resource_ids=resource_ids,
        user_id=user_id,
    )

    def _plan():
        current = (
            replace(loaded, script=projects.load_script(project_name, loaded.script_file)) if resource_ids else loaded
        )
        resolver = active_artifact_currency_resolver(loaded.project_path, loaded.project)
        plan = plan_storyboard_image_batch(
            project=current.project,
            script=current.script,
            script_file=current.script_file,
            episode=current.episode,
            resolver=resolver,
            project_path=loaded.project_path,
            image_limit=image_limit,
            model_limits=model_limits,
            active_ids=active_ids,
            requested_ids=unit_ids,
            missing_only=not force,
        )
        return current, plan

    return await run_sync_transaction(_plan)
