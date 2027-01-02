"""宫格提交：一次「生成多宫格分镜」请求的规划与落地，Web 路由与 Agent 工具共用。

一次请求分两步：

- :func:`plan_grid_submission` 过闸门、选目标、按分段分组切块，并逐张宫格给出动作——新生成、
  沿用在途记录、联合图未切分而跳过、无需生成、受阻。规划不写宫格记录、不入队，``list_only``
  预览渲染的就是这份规划，预告与实际提交因此同源。
- :func:`commit_grid_submission` 只接受未受阻的规划：清理被取代的旧记录、建记录，产出每张宫格
  的任务 payload。入队与等待、以及把结论投影成 HTTP 响应或工具结果，留给各入口。

提交只产出联合图；切分落格是用户审阅联合图后另行确认的动作（见 :mod:`server.services.grid.grid_split`）。

准入是整批的：任一分镜受阻（点名不存在、产物状态不可读、与在途宫格部分重叠、引用缺口、提示词待生成），
整个请求不建任何任务，本身健康的分镜带 ``generation_batch_admission_withheld``。

同一项目的宫格提交从规划到入队在 :func:`grid_submission_section` 里串行执行，规划看到的
宫格记录与队列任务因此总是一致的：不会有另一请求写了记录、还没入队。
"""

import asyncio
import weakref
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from lib.artifacts.generation_input import PROMPT_PENDING_CODE
from lib.backends.image_errors import ImageCapabilityError
from lib.config.resolver import ConfigResolver
from lib.generation.batch_admission import batch_admission_withheld_problem
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import TaskSpec
from lib.generation.generation_result import (
    GenerationAction,
    GenerationCandidate,
    GenerationProblem,
    GenerationProblemCode,
    GenerationSelectionMode,
    GenerationTargetState,
    artifact_is_reusable,
    artifact_state_problem,
    select_generation_targets,
)
from lib.generation.spec import resolve_target_settings
from lib.infra.api_errors import BadRequestError, ConflictError
from lib.infra.async_thread import settle_transaction
from lib.prompts.prompt_style import normalize_style_value
from lib.references.reference_admission import admit_storyboard_items
from lib.references.reference_catalog import build_reference_catalog
from lib.script.grid.grid_access import ensure_grid_writable
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.grid_resolution import resolve_large_grid_allowed
from lib.script.grid.layout import GridLayout, grid_aspect_ratio_for, plan_grid_chunks, video_aspect_ratio_of
from lib.script.grid.models import GridGeneration, build_grid_task_payload
from lib.script.grid.prompt_builder import build_grid_prompt, pending_grid_prompt_ids
from lib.script.script_models import get_generated_assets, resolve_content_mode
from lib.script.script_skeleton import SkeletonRouteMismatchError, ensure_route_skeleton
from lib.script.storyboard_sequence import get_storyboard_items, group_shots_by_scene
from server.services.admission.image_references import (
    check_grid_image_limit,
    i2i_external_image_supply_problem,
    image_lane_problem,
    limit_problem,
    plan_auto_grid_chunks,
    reference_image_limit,
)
from server.services.admission.reference_admission import reference_admission_problems
from server.services.media.batch_submission import submit_web_task

GRID_IN_FLIGHT_STATUSES = ("pending", "generating")

ActiveGridTaskProbe = Callable[[list[str]], Awaitable[Collection[str]]]
"""给定宫格 ID，返回队列里仍有活动任务（queued / running）的那些。"""


def queue_active_grid_tasks(
    queue: GenerationQueue, *, project_name: str, script_file: str, user_id: str
) -> ActiveGridTaskProbe:
    """按入队去重键在 ``queue`` 里探测宫格任务；与宫格入队用同一组 project / script_file / user。"""

    async def probe(grid_ids: list[str]) -> list[str]:
        tasks = await queue.get_active_tasks_for_resources(
            project_name=project_name,
            task_type="grid",
            resource_ids=grid_ids,
            script_file=script_file,
            user_id=user_id,
        )
        return [str(task["resource_id"]) for task in tasks]

    return probe


async def grid_is_in_flight(
    grid: GridGeneration,
    *,
    queue: GenerationQueue,
    project_name: str,
    user_id: str,
) -> bool:
    """Whether ``grid`` is still represented by an active queue task.

    The record status alone is not enough: a cancelled/restarted task can leave the
    record at ``pending`` or ``generating`` after the queue row is already terminal.
    """

    if grid.status not in GRID_IN_FLIGHT_STATUSES:
        return False
    active_ids = await queue_active_grid_tasks(
        queue,
        project_name=project_name,
        script_file=grid.script_file,
        user_id=user_id,
    )([grid.id])
    return grid.id in active_ids


class GridSubmissionSection:
    """同一项目宫格提交的临界区：从读记录规划，到写记录、入队，同一时刻只有一个请求在里面。

    宫格记录写在项目目录、任务写在队列，两者无法原子地一起落地；把写记录与入队都关进临界区，
    区内规划就能把「停在 pending / generating 却没有活动任务」的记录确认为已无人处理。
    入队完成即可 :meth:`end`，等待任务跑完不占着临界区。服务端单进程运行，进程内的锁即可串行化。
    """

    def __init__(self, lock: asyncio.Lock) -> None:
        self._lock = lock
        self._held = False

    @property
    def held(self) -> bool:
        return self._held

    async def __aenter__(self) -> GridSubmissionSection:
        await self._lock.acquire()
        self._held = True
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.end()

    def end(self) -> None:
        """提前离开临界区；重复调用无副作用。"""

        if self._held:
            self._held = False
            self._lock.release()


# asyncio.Lock 只能在一个事件循环里争用，锁表按事件循环分开
_SECTION_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def grid_submission_section(project_name: str) -> GridSubmissionSection:
    """同一项目的宫格提交共用一个临界区；须在事件循环内调用。"""

    locks = _SECTION_LOCKS.setdefault(asyncio.get_running_loop(), {})
    return GridSubmissionSection(locks.setdefault(project_name, asyncio.Lock()))


async def ensure_grid_idle(grid: GridGeneration, *, queue: GenerationQueue, project_name: str, user_id: str) -> None:
    if await grid_is_in_flight(grid, queue=queue, project_name=project_name, user_id=user_id):
        raise ConflictError("grid_generation_in_progress", grid_id=grid.id)


async def submit_grid_regeneration(
    grid: GridGeneration,
    *,
    project_path: Path,
    project_name: str,
    user_id: str,
    queue: GenerationQueue,
    aspect_ratio: str,
    count: int,
    section: GridSubmissionSection,
) -> dict[str, Any]:
    """Publish pending before the worker can start and restore the snapshot on refusal."""
    if not section.held:
        raise RuntimeError("grid submission section is not held")
    pending = replace(
        grid, status="pending", error_message=None, provider="", model="", video_aspect_ratio=aspect_ratio
    )
    spec = TaskSpec(
        task_type="grid",
        media_type="image",
        resource_id=grid.id,
        script_file=grid.script_file,
        payload=build_grid_task_payload(
            prompt=grid.prompt,
            script_file=grid.script_file,
            scene_ids=grid.scene_ids,
            grid_size=grid.grid_size,
            rows=grid.rows,
            cols=grid.cols,
            grid_aspect_ratio=grid_aspect_ratio_for(grid.rows, grid.cols, aspect_ratio),
            video_aspect_ratio=aspect_ratio,
        ),
    )

    async def submit() -> dict[str, Any]:
        manager = await asyncio.to_thread(GridManager, project_path)
        await asyncio.to_thread(manager.save, pending)
        result = None
        try:
            result = await submit_web_task(queue, project_name, user_id, spec, count=count)
            return result
        finally:
            if not result or not result.get("task_id"):
                try:
                    active = await queue_active_grid_tasks(
                        queue,
                        project_name=project_name,
                        script_file=grid.script_file,
                        user_id=user_id,
                    )([grid.id])
                except Exception:
                    active = [grid.id]
                if grid.id not in active:
                    await asyncio.to_thread(manager.save, grid)

    return await settle_transaction(submit())


def ensure_grid_submittable(project: dict[str, Any], script: dict[str, Any]) -> None:
    """宫格出图入口的闸门：项目允许改写宫格，且剧本骨架属于项目生成模式。

    Raises:
        BadRequestError: 广告项目或参考生视频（见 :func:`ensure_grid_writable`）；剧本骨架与生成模式
            失配（``grid_script_route_mismatch``：按生成模式要读的数组不在剧本里，出不了任何宫格）。
    """

    ensure_grid_writable(project)
    try:
        ensure_route_skeleton(script, resolve_content_mode(script, project), project.get("generation_mode"))
    except SkeletonRouteMismatchError as exc:
        raise BadRequestError("grid_script_route_mismatch") from exc


class GridChunkAction(StrEnum):
    """规划给一张宫格的动作。"""

    GENERATE = "generate"
    """新建记录并入队。"""
    IN_FLIGHT = "in_flight"
    """同一组分镜的宫格正在生成：沿用该记录，入队按资源去重落到在途任务上，不重复计费。"""
    UNSPLIT = "unsplit"
    """缺失即生成时，同一组分镜的联合图已就绪而未切分：等用户审阅后切分落格，不重生成。"""
    SKIPPED = "skipped"
    """本次无需生成：点名未覆盖这张宫格，或它的分镜图都还可用。"""
    BLOCKED = "blocked"
    """这张宫格有自己的受阻分镜。"""


@dataclass(frozen=True, slots=True)
class GridChunkPlan:
    """一张宫格：它覆盖的全部分镜，以及本次请求要为之报告结果的分镜（``report_ids``）。"""

    group_index: int
    scenes: tuple[dict[str, Any], ...]
    scene_ids: tuple[str, ...]
    report_ids: tuple[str, ...]
    layout: GridLayout
    action: GridChunkAction
    grid: GridGeneration | None
    """同一组分镜的最新宫格记录；``IN_FLIGHT`` / ``UNSPLIT`` 时即被沿用或等待切分的那条。"""

    reference_count: int | None = None
    max_reference_images: int | None = None

    @property
    def submits(self) -> bool:
        return self.action in (GridChunkAction.GENERATE, GridChunkAction.IN_FLIGHT)


@dataclass(frozen=True, slots=True)
class BlockedScene:
    """一个未创建任务的分镜及其机器可读结论。"""

    scene_id: str
    problem: GenerationProblem
    artifact_key: ArtifactKey | None = None
    artifact_path: str | None = None
    artifact_status: ArtifactStatus | None = None

    @classmethod
    def from_state(cls, state: GenerationTargetState, problem: GenerationProblem) -> BlockedScene:
        return cls(state.unit_id, problem, state.artifact_key, state.artifact_path, state.status)


@dataclass(frozen=True, slots=True)
class GridSubmissionPlan:
    project: Mapping[str, Any]
    script_file: str
    episode: int
    id_field: str
    selection: GenerationSelectionMode
    partial: bool
    targets: Mapping[str, GenerationTargetState]
    chunks: tuple[GridChunkPlan, ...]
    skipped: tuple[GenerationTargetState, ...]
    """缺失即生成下，所在分组要重画、但自身分镜图仍可用而不在本次目标里的分镜。"""
    blocked: tuple[BlockedScene, ...]
    """带自身原因受阻的分镜；非空即整批不建任务。"""
    withheld: tuple[BlockedScene, ...]
    """本身健康、因同批受阻而未创建任务的分镜。"""
    admission_items: tuple[dict[str, Any], ...]
    """经过引用与提示词准入判定的全部分镜（待新生成的各张宫格覆盖的分镜）。"""
    storyboard_paths: Mapping[str, str]
    """剧本里各分镜已登记的分镜图路径；报告失败时据此带上旧图。"""
    abandoned_grid_ids: frozenset[str]
    """停在 pending / generating 却已没有活动任务的宫格记录；提交时按已结束的记录清理。"""
    section: GridSubmissionSection
    """规划所在的临界区；落地时它必须仍未结束，否则 ``abandoned_grid_ids`` 已不可信。"""

    @property
    def redo_ids(self) -> frozenset[str]:
        return frozenset(state.unit_id for state in self.targets.values() if artifact_is_reusable(state))

    @property
    def refused(self) -> bool:
        return not self.partial and any(item.problem.code != "image_reference_images_exceeded" for item in self.blocked)

    @property
    def submitting(self) -> tuple[GridChunkPlan, ...]:
        return tuple(chunk for chunk in self.chunks if chunk.submits)

    @property
    def unsplit(self) -> tuple[GridChunkPlan, ...]:
        return tuple(chunk for chunk in self.chunks if chunk.action is GridChunkAction.UNSPLIT)

    @property
    def unsplit_grid_ids(self) -> list[str]:
        return list(dict.fromkeys(chunk.grid.id for chunk in self.unsplit if chunk.grid is not None))


@dataclass(frozen=True, slots=True)
class GridSubmissionTask:
    """一张待入队的宫格；``reused`` 为 True 时记录已在途，入队会去重到既有任务。"""

    grid: GridGeneration
    report_ids: tuple[str, ...]
    payload: dict[str, Any]
    reused: bool


async def plan_grid_submission(
    *,
    project: dict[str, Any],
    project_path: Path,
    script: dict[str, Any],
    script_file: str,
    episode: int,
    scene_ids: Sequence[str] | None,
    section: GridSubmissionSection,
    missing_only: bool = False,
    partial: bool = False,
    capabilities: ConfigResolver | None = None,
    active_grid_tasks: ActiveGridTaskProbe,
    large_grid_gate: Callable[[dict[str, Any]], Awaitable[bool]] = resolve_large_grid_allowed,
) -> GridSubmissionPlan:
    """规划一次宫格提交；``scene_ids`` 为 ``None`` 表示缺失即生成。

    - 点名：只将选中镜头排入宫格；不在剧本里的 ID 受阻。
    - 缺失即生成：只为仍缺分镜图的分组出图，组内已可用的分镜记为跳过；联合图已就绪而未切分的
      宫格跳过、等待切分落格；已失效但可用的旧分镜图照常复用。
    - 与在途宫格覆盖同一组分镜时沿用在途记录；只部分重叠时受阻，两张宫格日后会争抢同一批格子。
      在途指记录停在 pending / generating，且 ``active_grid_tasks`` 报告它仍有活动任务。任务被取消、
      重启丢失或入队失败时执行器没有运行，记录停在原状态；这样的记录不算在途，提交时按已结束的记录清理。

    须在 ``section`` 内调用，并在同一临界区内落地与入队。

    Raises:
        BadRequestError: 见 :func:`ensure_grid_submittable`。
        ValueError: ``section`` 未持有。
    """

    if not section.held:
        raise ValueError("grid submission must be planned inside its submission section")
    ensure_grid_submittable(project, script)
    items, field, *_ = get_storyboard_items(script)
    wanted = set(scene_ids) if scene_ids is not None else None
    settings: dict[tuple[str | None, str | None], _ImageSettings] = {}
    for item in items:
        if wanted is not None and item.get(field) not in wanted:
            continue
        key = _grid_settings_key(item)
        if key not in settings:
            effective = resolve_target_settings(project, item)
            settings[key] = _ImageSettings(
                limit=await reference_image_limit(project_path.name, effective, project_path),
                large_t2i=await large_grid_gate(effective),
                large_i2i=await resolve_large_grid_allowed(effective, bucket="i2i"),
                t2i_problem=await image_lane_problem(effective, "t2i", capabilities) if capabilities else None,
                i2i_problem=await image_lane_problem(effective, "i2i", capabilities)
                if capabilities
                else await i2i_external_image_supply_problem(effective),
            )

    def episode_records() -> list[GridGeneration]:
        if not (project_path / "grids").is_dir():
            return []
        return [
            g for g in GridManager(project_path).list_all() if g.script_file == script_file and g.episode == episode
        ]

    records = await asyncio.to_thread(episode_records)
    marked_ids = [g.id for g in records if g.status in GRID_IN_FLIGHT_STATUSES]
    active: set[str] = set()
    if marked_ids:
        active = set(await active_grid_tasks(marked_ids))
        records = await asyncio.to_thread(episode_records)
    marked = [g for g in records if g.status in GRID_IN_FLIGHT_STATUSES]
    in_flight = [g for g in marked if g.id in active]
    abandoned = frozenset(g.id for g in marked) - {g.id for g in in_flight}

    def _plan() -> GridSubmissionPlan:
        return _Planner(
            project=project,
            project_path=project_path,
            script=script,
            script_file=script_file,
            episode=episode,
            settings=settings,
            records=records,
            in_flight=in_flight,
            abandoned=abandoned,
            section=section,
        ).plan(scene_ids, missing_only=missing_only or scene_ids is None, partial=partial)

    return await asyncio.to_thread(_plan)


def commit_grid_submission(plan: GridSubmissionPlan, project_path: Path) -> tuple[GridSubmissionTask, ...]:
    """落地一份未受阻的规划：逐张宫格清理被取代的旧记录、建记录，返回待入队的任务。

    清理限定在本组内、只删与本次重画那张有交集的旧记录：超上限分组里整张都无需重画的那张，
    旧记录必须留下；横跨重画那张与其余分块的旧记录（如 4K 档关闭后改切小宫格）已不合当前分块，一并删除。
    返回的任务须在规划所在的临界区结束前入队。

    Raises:
        ValueError: 规划整批受阻，或规划所在的临界区已结束。
    """

    if plan.refused:
        raise ValueError("a refused grid submission plan cannot be committed")
    if not plan.section.held:
        raise ValueError("a grid submission plan must be committed inside the section it was planned in")
    project = plan.project
    aspect_ratio = video_aspect_ratio_of(dict(project))
    style = normalize_style_value(project.get("style"))
    style_description = normalize_style_value(project.get("style_description"))
    group_scene_ids: dict[int, set[str]] = {}
    for planned in plan.chunks:
        group_scene_ids.setdefault(planned.group_index, set()).update(planned.scene_ids)
    gm = GridManager(project_path)
    tasks: list[GridSubmissionTask] = []
    for chunk in plan.submitting:
        layout = chunk.layout
        prompt = build_grid_prompt(
            scenes=list(chunk.scenes),
            id_field=plan.id_field,
            rows=layout.rows,
            cols=layout.cols,
            style=style,
            style_description=style_description,
            aspect_ratio=aspect_ratio,
            grid_aspect_ratio=layout.grid_aspect_ratio,
        )
        if chunk.action is GridChunkAction.IN_FLIGHT and chunk.grid is not None:
            grid = chunk.grid
            reused = True
        else:
            gm.cleanup_superseded(
                plan.script_file,
                plan.episode,
                group_scene_ids[chunk.group_index],
                regenerated=set(chunk.scene_ids),
                abandoned=plan.abandoned_grid_ids,
            )
            grid = GridGeneration.create(
                episode=plan.episode,
                script_file=plan.script_file,
                scene_ids=list(chunk.scene_ids),
                rows=layout.rows,
                cols=layout.cols,
                grid_size=layout.grid_size,
                provider="",
                model="",
                video_aspect_ratio=aspect_ratio,
                prompt=prompt,
            )
            gm.save(grid)
            reused = False
        tasks.append(
            GridSubmissionTask(
                grid=grid,
                report_ids=chunk.report_ids,
                payload=build_grid_task_payload(
                    prompt=prompt,
                    script_file=plan.script_file,
                    scene_ids=list(chunk.scene_ids),
                    grid_size=layout.grid_size,
                    rows=layout.rows,
                    cols=layout.cols,
                    grid_aspect_ratio=layout.grid_aspect_ratio,
                    video_aspect_ratio=aspect_ratio,
                ),
                reused=reused,
            )
        )
    return tuple(tasks)


def grid_artifact_path(grid_id: str) -> str:
    return f"grids/{grid_id}.png"


def _grid_settings_key(item: Mapping[str, Any]) -> tuple[str | None, str | None]:
    model = item.get("image_model")
    resolution = item.get("image_resolution")
    return (
        model.strip() if isinstance(model, str) and model.strip() else None,
        resolution.strip() if isinstance(resolution, str) and resolution.strip() else None,
    )


@dataclass(frozen=True, slots=True)
class _ImageSettings:
    limit: tuple[int | None, str]
    large_t2i: bool
    large_i2i: bool
    t2i_problem: GenerationProblem | None
    i2i_problem: GenerationProblem | None


def grid_ready_for_review(grid: GridGeneration, resolver: ArtifactCurrencyResolver) -> bool:
    """正式删镜会撤销相关联合图的清单登记，不能只根据图片和完成状态判断。"""
    if grid.status != "completed" or grid.split_at is not None or not grid.grid_image_path:
        return False
    key = ArtifactKey.episode_grid(grid.episode, grid.id)
    return resolver.compare(key, artifact_path=grid.grid_image_path).usable


class _Planner:
    def __init__(
        self,
        *,
        project: dict[str, Any],
        project_path: Path,
        script: dict[str, Any],
        script_file: str,
        episode: int,
        settings: dict[tuple[str | None, str | None], _ImageSettings],
        records: list[GridGeneration],
        in_flight: list[GridGeneration],
        abandoned: frozenset[str],
        section: GridSubmissionSection,
    ) -> None:
        self._project_path = project_path
        self._script = script
        self._settings = settings
        self._project = project
        self._script_file = script_file
        self._episode = episode
        items, id_field, _, _, _ = get_storyboard_items(script)
        self._items: list[dict[str, Any]] = items
        self._id_field: str = id_field
        self._aspect_ratio = video_aspect_ratio_of(project)
        self._storyboard_paths: dict[str, str] = {
            str(item.get(id_field)): path
            for item in items
            if item.get(id_field) and (path := get_generated_assets(item).get("storyboard_image"))
        }
        self._resolver: ArtifactCurrencyResolver = active_artifact_currency_resolver(project_path, project)
        self._catalog = build_reference_catalog(project)
        self._in_flight = in_flight
        self._abandoned = abandoned
        self._section = section
        self._latest = {tuple(g.scene_ids): g for g in records}
        self._targets: dict[str, GenerationTargetState] = {}
        self._chunks: list[GridChunkPlan] = []
        self._skipped: list[GenerationTargetState] = []
        self._blocked: list[BlockedScene] = []
        self._admission_items: dict[str, dict[str, Any]] = {}

    def _id(self, item: Mapping[str, Any]) -> str:
        return str(item.get(self._id_field))

    def plan(self, scene_ids: Sequence[str] | None, *, missing_only: bool, partial: bool) -> GridSubmissionPlan:
        selection = select_generation_targets(
            candidates=[
                GenerationCandidate(
                    unit_id=self._id(item),
                    artifact_key=ArtifactKey.episode_storyboard(self._episode, self._id(item)),
                    artifact_path=self._storyboard_paths.get(self._id(item)),
                )
                for item in self._items
                if item.get(self._id_field)
            ],
            requested_ids=scene_ids,
            resolver=self._resolver,
        )
        self._skipped.extend(selection.skipped)
        for key in selection.unmatched_ids:
            self._blocked.append(
                BlockedScene(
                    key,
                    GenerationProblem(
                        code=GenerationProblemCode.UNIT_NOT_FOUND,
                        detail=f"找不到镜头 {key}",
                        action=GenerationAction.FIX_INPUT,
                    ),
                )
            )
        for state in (*selection.unavailable, *selection.targets):
            if state.status is ArtifactStatus.BLOCKED:
                self._blocked.append(BlockedScene.from_state(state, artifact_state_problem(state)))
                continue
            if missing_only and artifact_is_reusable(state):
                self._skipped.append(state)
                continue
            self._targets[state.unit_id] = state

        in_flight_scenes = {sid for record in self._in_flight for sid in record.scene_ids}
        unsplit_by_scene: dict[str, GridGeneration] = {}
        if missing_only:
            for record in self._latest.values():
                if grid_ready_for_review(record, self._resolver):
                    for sid in record.scene_ids:
                        if sid not in in_flight_scenes:
                            unsplit_by_scene[sid] = record

        groups = group_shots_by_scene(self._items) if scene_ids is None else [self._items]
        for index, group in enumerate(groups):
            by_model: dict[str | None, list[dict[str, Any]]] = {}
            unsplit_groups: dict[str, tuple[GridGeneration, list[dict[str, Any]]]] = {}
            for item in group:
                sid = self._id(item)
                if sid not in self._targets:
                    continue
                if item.get("shot_reference"):
                    self._blocked.append(
                        BlockedScene.from_state(
                            self._targets[sid],
                            GenerationProblem(
                                code="shot_reference_grid",
                                detail="引用其他镜头时请改用逐张生成",
                                action=GenerationAction.FIX_INPUT,
                            ),
                        )
                    )
                    continue
                if grid := unsplit_by_scene.get(sid):
                    unsplit_groups.setdefault(grid.id, (grid, []))[1].append(item)
                    continue
                by_model.setdefault(_grid_settings_key(item)[0], []).append(item)
            for grid, unsplit_items in unsplit_groups.values():
                for chunk, layout in plan_grid_chunks(unsplit_items, self._aspect_ratio):
                    ids = tuple(self._id(item) for item in chunk)
                    self._append(index, chunk, layout, ids, GridChunkAction.UNSPLIT, grid)
            for members in by_model.values():
                self._plan_members(index, members, missing_only=missing_only, automatic=scene_ids is None)
        withheld: list[BlockedScene] = []
        holding = [b.scene_id for b in self._blocked if b.problem.code != "image_reference_images_exceeded"]
        if holding and not partial:
            problem = batch_admission_withheld_problem(list(dict.fromkeys(holding)))
            withheld = [
                BlockedScene.from_state(self._targets[scene_id], problem)
                for chunk in self._chunks
                if chunk.action is GridChunkAction.GENERATE
                for scene_id in chunk.report_ids
            ]
        return GridSubmissionPlan(
            project=self._project,
            script_file=self._script_file,
            episode=self._episode,
            id_field=self._id_field,
            selection=selection.mode,
            partial=partial,
            targets=self._targets,
            chunks=tuple(self._chunks),
            skipped=tuple(self._skipped),
            blocked=tuple(self._blocked),
            withheld=tuple(withheld),
            admission_items=tuple(self._admission_items.values()),
            storyboard_paths=self._storyboard_paths,
            abandoned_grid_ids=self._abandoned,
            section=self._section,
        )

    def _plan_members(self, index: int, members: list[dict[str, Any]], *, missing_only: bool, automatic: bool) -> None:
        from lib.script.shot_models import resolve_grid_spec

        resolve_grid_spec(self._project, self._script, tuple(self._id(item) for item in members))
        # 客户端只提交估算放行的镜头。去掉整块也会移动后续 25 镜的边界，改变通道和参考图上限。
        # 保留跳过和受阻的结论，只重排仍需生成的镜头。每轮要么结束，要么严格缩小选区。
        while members:
            start = len(self._chunks)
            for chunk, layout in self._chunks_of(members, automatic=automatic):
                ids = tuple(self._id(item) for item in chunk)
                resolve_grid_spec(self._project, self._script, ids)
                self._add_chunk(index, chunk, layout, ids, missing_only=missing_only)
            planned = self._chunks[start:]
            # 初排的大块可能覆盖上次拆出的多个在途任务。此时先剔除输入受阻的块，再用新边界判断
            # 是否同组；没有部分重叠时直接保留已匹配的在途任务，避免把它们也重新拆散。
            overlap = {
                c.scene_ids: active
                for c in planned
                if c.action is GridChunkAction.GENERATE and (active := self._overlapping_grids(c))
            }
            settled = [c for c in planned if not c.submits]
            # 自动分组保留连续镜头的边界，不能在剔除超限单镜后再把它两侧的镜头拼起来。
            if automatic or not (overlap and settled):
                for i, current in enumerate(planned):
                    if grid_ids := overlap.get(current.scene_ids):
                        planned[i] = self._conflict(current, grid_ids)
                self._chunks[start:] = planned
                settled = [c for c in planned if c.action is not GridChunkAction.GENERATE]
            if automatic or not settled or len(settled) == len(planned):
                break
            self._chunks[start:] = settled
            excluded = {key for c in settled for key in c.scene_ids}
            members = [item for item in members if self._id(item) not in excluded]

    def _overlapping_grids(self, chunk: GridChunkPlan) -> list[str]:
        members = set(chunk.scene_ids)
        return [record.id for record in self._in_flight if not members.isdisjoint(record.scene_ids)]

    def _conflict(self, chunk: GridChunkPlan, grid_ids: list[str]) -> GridChunkPlan:
        problem = GenerationProblem(
            code=GenerationProblemCode.ACTIVE_TASK_CONFLICT,
            detail=f"宫格 {grid_ids} 正在生成，与本张宫格覆盖的分镜部分重叠；等它完成后再提交",
            action=GenerationAction.WAIT_FOR_TASK,
            params={"grid_ids": grid_ids},
        )
        self._blocked.extend(BlockedScene.from_state(self._targets[key], problem) for key in chunk.report_ids)
        return replace(chunk, action=GridChunkAction.BLOCKED)

    def _chunks_of(self, members: list[dict[str, Any]], *, automatic: bool):
        # 先试排大图。只有实际携带参考图的联合图才使用图生图分辨率。
        from lib.generation.spec import generation_options

        extra_refs = generation_options.get().get("reference_inputs") or ()
        if automatic:
            settings = self._settings[_grid_settings_key(members[0])]
            yield from plan_auto_grid_chunks(
                self._project,
                self._script,
                self._project_path,
                members,
                maximum=settings.limit[0],
                large_t2i=settings.large_t2i,
                large_i2i=settings.large_i2i,
                extra_count=len(extra_refs),
            )
            return
        for chunk, layout in plan_grid_chunks(members, self._aspect_ratio, allow_large_grid=True):
            if len(chunk) > 9:
                references = check_grid_image_limit(
                    self._project,
                    self._script,
                    self._project_path,
                    [self._id(item) for item in chunk],
                    (None, ""),
                )
                settings = self._settings[_grid_settings_key(chunk[0])]
                if not (settings.large_i2i if (references or extra_refs) else settings.large_t2i):
                    yield from plan_grid_chunks(chunk, self._aspect_ratio)
                    continue
            yield chunk, layout

    def _append(
        self,
        index: int,
        chunk: list[dict[str, Any]],
        layout: GridLayout,
        report_ids: tuple[str, ...],
        action: GridChunkAction,
        grid: GridGeneration | None = None,
        *,
        reference_count: int | None = None,
    ) -> None:
        scene_ids = tuple(self._id(item) for item in chunk)
        self._chunks.append(
            GridChunkPlan(
                group_index=index,
                scenes=tuple(chunk),
                scene_ids=scene_ids,
                report_ids=report_ids,
                layout=layout,
                action=action,
                reference_count=reference_count,
                max_reference_images=self._settings[_grid_settings_key(chunk[0])].limit[0],
                grid=grid if grid is not None else self._latest.get(scene_ids),
            )
        )

    def _add_chunk(
        self,
        index: int,
        chunk: list[dict[str, Any]],
        layout: GridLayout,
        report_ids: tuple[str, ...],
        *,
        missing_only: bool,
    ) -> None:
        scene_ids = report_ids
        for record in self._in_flight:
            if tuple(record.scene_ids) == scene_ids:
                self._append(index, chunk, layout, report_ids, GridChunkAction.IN_FLIGHT, record)
                return
        latest = self._latest.get(scene_ids)
        if missing_only and latest is not None and grid_ready_for_review(latest, self._resolver):
            self._append(index, chunk, layout, report_ids, GridChunkAction.UNSPLIT, latest)
            return
        self._admission_items.update(zip(report_ids, chunk, strict=True))
        admission = admit_storyboard_items(self._catalog, chunk)
        if not admission.admitted:
            for scene_id in report_ids:
                problems = reference_admission_problems(admission, unit_id=scene_id)
                self._blocked.append(BlockedScene.from_state(self._targets[scene_id], problems[0]))
            self._append(index, chunk, layout, report_ids, GridChunkAction.BLOCKED)
            return
        pending_ids = pending_grid_prompt_ids(chunk, self._id_field)
        if pending_ids:
            problem = GenerationProblem(
                code=PROMPT_PENDING_CODE,
                detail=f"同组分镜 {pending_ids} 的 image_prompt 尚未填写，整张宫格无法生成",
                action=GenerationAction.FIX_INPUT,
                params={"pending_ids": pending_ids, "segment_id": ", ".join(pending_ids)},
            )
            self._block_chunk(index, chunk, layout, report_ids, problem)
            return
        from lib.generation.spec import generation_options

        settings = self._settings[_grid_settings_key(chunk[0])]
        extra_refs = generation_options.get().get("reference_inputs") or ()
        try:
            count = check_grid_image_limit(
                self._project,
                self._script,
                self._project_path,
                [str(item[self._id_field]) for item in chunk],
                settings.limit,
            )
            maximum, model_name = settings.limit
            if maximum is not None and count + len(extra_refs) > maximum:
                raise ImageCapabilityError(
                    "image_reference_images_exceeded",
                    model=model_name,
                    count=count + len(extra_refs),
                    limit=maximum,
                    names=", ".join(ref.get("material_id") or ref.get("locator", "") for ref in extra_refs),
                )
        except ImageCapabilityError as exc:
            self._block_chunk(index, chunk, layout, report_ids, limit_problem(exc))
            return
        problem = settings.i2i_problem if (count or extra_refs) else settings.t2i_problem
        if problem is not None:
            self._block_chunk(index, chunk, layout, report_ids, problem)
            return
        self._append(index, chunk, layout, report_ids, GridChunkAction.GENERATE, reference_count=count)

    def _block_chunk(
        self,
        index: int,
        chunk: list[dict[str, Any]],
        layout: GridLayout,
        report_ids: tuple[str, ...],
        problem: GenerationProblem,
    ) -> None:
        for scene_id in report_ids:
            self._blocked.append(BlockedScene.from_state(self._targets[scene_id], problem))
        self._append(index, chunk, layout, report_ids, GridChunkAction.BLOCKED)


__all__ = [
    "GRID_IN_FLIGHT_STATUSES",
    "ActiveGridTaskProbe",
    "BlockedScene",
    "GridChunkAction",
    "GridChunkPlan",
    "GridSubmissionPlan",
    "GridSubmissionSection",
    "GridSubmissionTask",
    "commit_grid_submission",
    "ensure_grid_submittable",
    "grid_artifact_path",
    "grid_is_in_flight",
    "grid_ready_for_review",
    "grid_submission_section",
    "plan_grid_submission",
    "queue_active_grid_tasks",
]
