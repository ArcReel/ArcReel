"""资产图批量生成：Web 集层 / 画廊入口与 Agent 的 ``get_asset_sheet_status`` / ``submit_generation`` 共用的服务命令。

一次请求按范围选出目标：

- **类型范围**（画廊各类型页）：该类型 × 全项目；角色与场景含其衍生。
- **集范围**（集层下一步、Agent 的 ``episode_id``）：本集引用的资产与衍生
  （:func:`lib.project.episode_asset_references.episode_asset_shot_ids`，唯一的计算点）。
- **点名**（Agent 的 ``names``）：显式选择，已有资产图的也照常重生。

不点名时只选待生成（产物清单判为 missing）的目标；过期与现行的图不进批量。缺描述的目标
不提交、逐项报告。衍生随本体进同一批：本体资产图可用时衍生直接提交；本体也在这一批里时，
衍生在批内依赖本体，本体任务成功后队列才执行它，本体失败则衍生从未提交给供应商。其余情形
（本体缺描述、不在这一批）衍生报「本体资产图未生成」。

规划只读：选目标、判准入、算预估费用都不建任务；提交由调用方经批次入口完成。
"""

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, TypedDict

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestError, ArtifactStatus
from lib.backends.image_errors import ImageCapabilityError
from lib.generation.asset_admission import ASSET_RESOURCE_BUSY_CODE, active_image_edits, asset_task_target
from lib.generation.generation_batch import GenerationBatchReadModel, build_generation_batch_admission
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import EnqueuedTask, TaskSpec, submit_generation_batch
from lib.generation.generation_result import (
    GenerationAction,
    GenerationBatchResult,
    GenerationCandidate,
    GenerationProblem,
    GenerationResultBuilder,
    GenerationSelectionMode,
    GenerationTargetState,
    artifact_is_reusable,
    observe_artifact_status,
    select_generation_targets,
)
from lib.i18n import _ as translate_default
from lib.project.asset_derivatives import (
    derivative_artifact_id,
    derivative_artifact_key,
    derivative_resource_type,
    derivative_table,
    derivative_task_type,
    split_derivative_artifact_id,
)
from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key, normalize_asset_name
from lib.project.asset_views import VIEWS_FIELD, view_targets
from lib.project.episode_asset_references import (
    EpisodeAssetReferenceIndex,
    build_episode_asset_reference_index,
    episode_asset_shot_ids,
)
from lib.project.project_manager import ProjectManager, find_episode
from lib.prompts.prompt_builders import build_derivative_prompt
from lib.references.reference_catalog import derivative_reference
from lib.script.script_models import get_generated_assets
from lib.script.script_references import payload_reference_names
from lib.script.script_skeleton import resolve_kind_items
from server.services.admission.image_references import check_asset_image_limit, limit_problem, reference_image_limit
from server.services.currency.asset_sheet_keep import stale_basis_diff

logger = logging.getLogger(__name__)

ASSET_BATCH_OPERATION = "generate_assets"

ASSET_DESCRIPTION_REQUIRED = "asset_description_required"
DERIVATIVE_DESCRIPTION_REQUIRED = "derivative_description_required"
DERIVATIVE_OWNER_SHEET_MISSING = "derivative_owner_sheet_missing"
DESCRIPTION_REQUIRED_CODES = frozenset({ASSET_DESCRIPTION_REQUIRED, DERIVATIVE_DESCRIPTION_REQUIRED})


class AssetBatchEpisodeNotFound(LookupError):
    """集范围指向的集不在分集账本里。"""

    def __init__(self, episode_id: int) -> None:
        self.episode_id = episode_id
        super().__init__(f"episode {episode_id} does not exist in this project")


def asset_unit_id(asset_type: str, name: str) -> str:
    """资产图单元 ID：``<类型>/<名字>``；衍生的名字是 ``本体/衍生``。

    一次请求可跨四类资产，而类型之间可能重名，逐 ID 的结果契约要求批内 ID 全局唯一。
    """

    return f"{asset_type}/{name}"


def asset_name_of(unit_id: str) -> str:
    """单元 ID 里的名字（衍生为 ``本体/衍生``）——:func:`asset_unit_id` 的逆。"""

    return unit_id.split("/", 1)[1]


@dataclass(frozen=True, slots=True)
class AssetSheetScope:
    """一次批量生成的范围；三种范围互斥，都不给即全项目。"""

    asset_type: str | None = None
    episode_id: int | None = None
    names: tuple[str, ...] | None = None
    unit_ids: tuple[str, ...] | None = None
    force: bool = False


@dataclass(frozen=True, slots=True)
class AssetSheetUnit:
    """一张可生成的资产图：本体资产图或一套衍生的资产图。"""

    asset_type: str
    name: str
    owner: str | None
    description: str | None
    has_originals: bool
    candidate: GenerationCandidate

    @property
    def unit_id(self) -> str:
        return self.candidate.unit_id

    @property
    def is_derivative(self) -> bool:
        return self.owner is not None

    @property
    def task_type(self) -> str:
        return derivative_task_type(self.asset_type) if self.is_derivative else self.asset_type

    @property
    def resource_type(self) -> str:
        return (
            derivative_resource_type(self.asset_type) if self.is_derivative else ASSET_SPECS[self.asset_type].bucket_key
        )

    @property
    def owner_unit_id(self) -> str | None:
        return asset_unit_id(self.asset_type, self.owner) if self.owner is not None else None

    @property
    def image_to_image(self) -> bool:
        """衍生是对本体资产图的编辑，声明了原图的本体以原图为参考：两者都走图生图。"""

        return self.is_derivative or self.has_originals


def _clean_description(entry: object) -> str | None:
    description = entry.get("description") if isinstance(entry, Mapping) else None
    return description.strip() if isinstance(description, str) and description.strip() else None


def _declares_originals(entry: Mapping[str, Any], asset_type: str) -> bool:
    for field_name in ASSET_SPECS[asset_type].original_image_fields:
        value = entry.get(field_name)
        if (isinstance(value, str) and value) or (isinstance(value, list) and any(value)):
            return True
    return False


def project_asset_sheet_units(project: Mapping[str, Any], asset_type: str | None = None) -> list[AssetSheetUnit]:
    """项目里全部可生成的资产图，按类型顺序排列，每个本体之后紧跟它的衍生。"""

    units: list[AssetSheetUnit] = []
    for spec in ASSET_SPECS.values():
        if asset_type is not None and spec.asset_type != asset_type:
            continue
        bucket = project.get(spec.bucket_key)
        if not isinstance(bucket, Mapping):
            continue
        for name, entry in bucket.items():
            if not isinstance(name, str) or not isinstance(entry, Mapping):
                continue
            sheet = entry.get(spec.sheet_field)
            units.append(
                AssetSheetUnit(
                    asset_type=spec.asset_type,
                    name=name,
                    owner=None,
                    description=_clean_description(entry),
                    has_originals=_declares_originals(entry, spec.asset_type),
                    candidate=GenerationCandidate(
                        unit_id=asset_unit_id(spec.asset_type, name),
                        artifact_key=ArtifactKey.asset_sheet(spec.asset_type, asset_name_comparison_key(name)),
                        artifact_path=sheet if isinstance(sheet, str) and sheet else None,
                    ),
                )
            )
            if not spec.supports_derivatives:
                continue
            for derivative_name, derivative in derivative_table(entry).items():
                if not isinstance(derivative, Mapping):
                    continue
                derivative_sheet = derivative.get(spec.sheet_field)
                units.append(
                    AssetSheetUnit(
                        asset_type=spec.asset_type,
                        name=derivative_artifact_id(name, derivative_name),
                        owner=name,
                        description=_clean_description(derivative),
                        has_originals=False,
                        candidate=GenerationCandidate(
                            unit_id=asset_unit_id(spec.asset_type, derivative_artifact_id(name, derivative_name)),
                            artifact_key=derivative_artifact_key(
                                spec.asset_type,
                                asset_name_comparison_key(name),
                                asset_name_comparison_key(derivative_name),
                            ),
                            artifact_path=(
                                derivative_sheet if isinstance(derivative_sheet, str) and derivative_sheet else None
                            ),
                        ),
                    )
                )
    return units


def episode_unit_shot_ids(
    project: Mapping[str, Any],
    script: Mapping[str, Any] | None,
    *,
    reference_index: EpisodeAssetReferenceIndex | None = None,
    ref_names_out: set[str] | None = None,
) -> dict[str, tuple[str, ...]]:
    """按单元 ID 给出本集引用镜号，见 :func:`episode_asset_shot_ids`。"""

    return {
        asset_unit_id(item.asset_type, item.name): ids
        for item, ids in episode_asset_shot_ids(
            project,
            script,
            reference_index=reference_index,
            ref_names_out=ref_names_out,
        ).items()
    }


@dataclass(frozen=True, slots=True)
class AssetSheetBatchPlan:
    """一次资产图批量生成的规划结果：要提交的目标、逐项拒绝与复用、批内依赖。"""

    selection: GenerationSelectionMode
    targets: tuple[GenerationTargetState, ...]
    units: Mapping[str, AssetSheetUnit]
    dependencies: Mapping[str, str]
    generating: frozenset[str]
    preflight: GenerationBatchResult
    states: Mapping[str, GenerationTargetState] = field(default_factory=dict)
    shots: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """集范围下每个单元在本集出现的镜号（按脚本顺序）；其他范围为空。"""

    @property
    def target_ids(self) -> list[str]:
        return [state.unit_id for state in self.targets]

    @property
    def new_task_ids(self) -> list[str]:
        """会新建付费任务的目标：扣掉已在生成中的。"""

        return [unit_id for unit_id in self.target_ids if unit_id not in self.generating]

    def task_specs(self, *, source: str) -> list[TaskSpec]:
        specs: list[TaskSpec] = []
        for state in self.targets:
            unit = self.units[state.unit_id]
            if unit.is_derivative:
                dependency = self.dependencies.get(unit.unit_id)
                specs.append(
                    TaskSpec.from_request(
                        task_type=unit.task_type,
                        media_type="image",
                        resource_id=unit.name,
                        prompt=build_derivative_prompt(unit.asset_type, unit.description or ""),
                        unit_id=unit.unit_id,
                        source=source,
                        dependency_resource_id=asset_name_of(dependency) if dependency is not None else None,
                    )
                )
                continue
            specs.append(
                TaskSpec.from_request(
                    task_type=unit.asset_type,
                    media_type="image",
                    resource_id=unit.name,
                    unit_id=unit.unit_id,
                    source=source,
                )
            )
        return specs


def _problem(code: str, detail: str, action: GenerationAction, **params: Any) -> GenerationProblem:
    return GenerationProblem(code=code, detail=detail, action=action, params=params)


def plan_asset_sheet_batch(
    project: Mapping[str, Any],
    resolver: ArtifactCurrencyResolver,
    scope: AssetSheetScope,
    *,
    shots: Mapping[str, tuple[str, ...]] | None = None,
    project_path: Path | None = None,
    image_limit: tuple[int | None, str] = (None, ""),
    target_limits: Mapping[str, tuple[int | None, str]] | None = None,
    editing: frozenset[str] = frozenset(),
) -> AssetSheetBatchPlan:
    """按范围选出这一批的目标并逐项判准入；集范围由调用方传入本集引用的资产。"""

    if scope.names is not None and scope.asset_type is None:
        raise ValueError("names 必须配合 type 使用")
    if scope.episode_id is not None and (scope.asset_type is not None or scope.names is not None):
        raise ValueError("episode_id 不能与 type / names 同时使用")

    units = project_asset_sheet_units(project, scope.asset_type)
    if scope.episode_id is not None:
        units = [unit for unit in units if shots and unit.unit_id in shots]
    by_id = {unit.unit_id: unit for unit in units}

    requested_ids = list(scope.unit_ids) if scope.unit_ids else None
    if scope.names is not None:
        assert scope.asset_type is not None
        requested_ids = [asset_unit_id(scope.asset_type, name) for name in scope.names]
    if requested_ids is not None:
        # 点名与审批报价用的 unit_ids 走同一份解析：按 NFC 对到真实落盘的单元（同名多形式后写入的胜出，
        # 与 resolve_asset_key 一致）；类型前缀与本体/衍生仍逐段区分，对不上的保留原拼写报「不存在」。
        canonical = {normalize_asset_name(unit.unit_id): unit.unit_id for unit in units}
        requested_ids = list(dict.fromkeys(canonical.get(normalize_asset_name(uid), uid) for uid in requested_ids))
    selection = select_generation_targets(
        candidates=[unit.candidate for unit in units],
        requested_ids=requested_ids,
        resolver=resolver,
    )
    builder = GenerationResultBuilder.from_selection(ASSET_BATCH_OPERATION, selection)

    accepted: list[GenerationTargetState] = []
    accepted_ids: set[str] = set()
    blocked_owner_ids: set[str] = set()
    dependencies: dict[str, str] = {}
    # 不依赖点名顺序，保证衍生始终能看到同批的本体任务。
    for state in sorted(selection.targets, key=lambda state: by_id[state.unit_id].is_derivative):
        if scope.unit_ids and not scope.force and artifact_is_reusable(state):
            builder.skip(state)
            continue
        unit = by_id[state.unit_id]
        if unit.unit_id in editing or (unit.owner_unit_id is not None and unit.owner_unit_id in blocked_owner_ids):
            if not unit.is_derivative:
                blocked_owner_ids.add(unit.unit_id)
            builder.block(
                unit.unit_id,
                problem=_problem(
                    ASSET_RESOURCE_BUSY_CODE,
                    translate_default(ASSET_RESOURCE_BUSY_CODE),
                    GenerationAction.WAIT_FOR_TASK,
                ),
                artifact_key=state.artifact_key,
                artifact_path=state.artifact_path,
                artifact_status=state.status,
            )
            continue
        label = ASSET_SPECS[unit.asset_type].label_zh
        if unit.description is None:
            builder.block(
                unit.unit_id,
                problem=(
                    _problem(
                        DERIVATIVE_DESCRIPTION_REQUIRED,
                        f"衍生 '{unit.name}' 缺少变化描述，无法生成资产图",
                        GenerationAction.FIX_INPUT,
                        name=unit.name,
                    )
                    if unit.is_derivative
                    else _problem(
                        ASSET_DESCRIPTION_REQUIRED,
                        f"{label} '{unit.name}' 缺少 description，无法生成资产图",
                        GenerationAction.FIX_INPUT,
                        name=unit.name,
                    )
                ),
                artifact_key=state.artifact_key,
                artifact_path=state.artifact_path,
                artifact_status=state.status,
            )
            continue
        if project_path is not None and unit.image_to_image:
            try:
                check_asset_image_limit(
                    project,
                    project_path,
                    unit.asset_type,
                    unit.name,
                    owner=unit.owner,
                    limit=(target_limits or {}).get(unit.unit_id, image_limit),
                )
            except ImageCapabilityError as exc:
                builder.block(
                    unit.unit_id,
                    problem=limit_problem(exc),
                    artifact_key=state.artifact_key,
                    artifact_path=state.artifact_path,
                    artifact_status=state.status,
                )
                continue
        owner_unit_id = unit.owner_unit_id
        if owner_unit_id is not None and owner_unit_id not in accepted_ids:
            owner_status = _owner_status(project, resolver, unit)
            if owner_status not in {ArtifactStatus.CURRENT, ArtifactStatus.STALE}:
                builder.block(
                    unit.unit_id,
                    problem=_problem(
                        DERIVATIVE_OWNER_SHEET_MISSING,
                        f"{label} '{unit.owner}' 还没有可用的资产图，衍生 '{unit.name}' 无从生成",
                        GenerationAction.GENERATE_DEPENDENCY,
                        name=unit.owner,
                    ),
                    artifact_key=state.artifact_key,
                    artifact_path=state.artifact_path,
                    artifact_status=state.status,
                )
                continue
        elif owner_unit_id is not None:
            dependencies[unit.unit_id] = owner_unit_id
        accepted.append(state)
        accepted_ids.add(unit.unit_id)

    return AssetSheetBatchPlan(
        selection=selection.mode,
        shots=shots or {},
        targets=tuple(accepted),
        units=by_id,
        dependencies=dependencies,
        generating=frozenset(),
        preflight=builder.build(),
        states={state.unit_id: state for state in accepted},
    )


def _owner_status(
    project: Mapping[str, Any], resolver: ArtifactCurrencyResolver, unit: AssetSheetUnit
) -> ArtifactStatus | None:
    assert unit.owner is not None
    spec = ASSET_SPECS[unit.asset_type]
    bucket = project.get(spec.bucket_key)
    entry = bucket.get(unit.owner) if isinstance(bucket, Mapping) else None
    sheet = entry.get(spec.sheet_field) if isinstance(entry, Mapping) else None
    status, _blocker = observe_artifact_status(
        resolver=resolver,
        key=ArtifactKey.asset_sheet(unit.asset_type, asset_name_comparison_key(unit.owner)),
        artifact_path=sheet,
    )
    return status


def load_episode_script(projects: ProjectManager, project_name: str, episode_id: int) -> dict[str, Any] | None:
    """集范围要读的正式脚本；集不存在抛 :class:`AssetBatchEpisodeNotFound`，还没有正式脚本返回 ``None``。"""

    project = projects.load_project(project_name)
    entry = find_episode(project, episode_id)
    if entry is None:
        raise AssetBatchEpisodeNotFound(episode_id)
    script_file = entry.get("script_file")
    if not isinstance(script_file, str) or not script_file:
        return None
    try:
        return projects.load_script_readonly(project_name, script_file)
    except FileNotFoundError:
        return None


async def active_asset_unit_ids(
    queue: GenerationQueue,
    *,
    project_name: str,
    units: Sequence[AssetSheetUnit],
    user_id: str,
) -> frozenset[str]:
    """仅查同类生成任务的去重键。互斥的编辑任务在规划时单独阻断。"""

    by_task_type: dict[str, dict[str, str]] = {}
    for unit in units:
        task_type = unit.task_type
        by_task_type.setdefault(task_type, {})[unit.name] = unit.unit_id
    active: set[str] = set()
    for task_type, names in by_task_type.items():
        tasks = await queue.get_active_tasks_for_resources(
            project_name=project_name,
            task_type=task_type,
            resource_ids=list(names),
            user_id=user_id,
        )
        for task in tasks:
            unit_id = names.get(str(task.get("resource_id")))
            if unit_id is not None:
                active.add(unit_id)
    return frozenset(active)


async def load_asset_sheet_batch_plan(
    projects: ProjectManager,
    queue: GenerationQueue,
    *,
    project_name: str,
    scope: AssetSheetScope,
    user_id: str,
) -> tuple[dict[str, Any], AssetSheetBatchPlan]:
    """读取项目现状并规划一批；返回规划所依据的项目载荷与规划结果。"""

    def _read() -> tuple[dict[str, Any], ArtifactCurrencyResolver, dict[str, tuple[str, ...]]]:
        project = projects.load_project(project_name)
        resolver = active_artifact_currency_resolver(projects.get_project_path(project_name), project)
        shots: dict[str, tuple[str, ...]] = {}
        if scope.episode_id is not None:
            script = load_episode_script(projects, project_name, scope.episode_id)
            shots = episode_unit_shot_ids(project, script)
        return project, resolver, shots

    project, resolver, shots = await asyncio.to_thread(_read)
    project_path = await asyncio.to_thread(projects.get_project_path, project_name)
    limit = await reference_image_limit(project_name, project, project_path)
    from lib.generation.spec import asset_settings

    async with queue.session_factory() as session:
        edits = await active_image_edits(session, project_name)
    editing = set()
    target_limits = {}
    for unit in project_asset_sheet_units(project, scope.asset_type):
        target = asset_task_target(unit.task_type, None, unit.name)
        if target and any(target.overlaps(edit) for edit in edits.get(target.owner, ())):
            editing.add(unit.unit_id)
            continue
        if unit.image_to_image:
            effective = asset_settings(project, unit.task_type, unit.name)
            if effective is not project:
                target_limits[unit.unit_id] = await reference_image_limit(project_name, effective, project_path)
    draft = await asyncio.to_thread(
        plan_asset_sheet_batch,
        project,
        resolver,
        scope,
        shots=shots,
        project_path=project_path,
        image_limit=limit,
        target_limits=target_limits,
        editing=frozenset(editing),
    )
    active = await active_asset_unit_ids(
        queue,
        project_name=project_name,
        units=[draft.units[unit_id] for unit_id in draft.target_ids],
        user_id=user_id,
    )
    return project, replace(draft, generating=active)


def asset_sheet_statuses(
    project: Mapping[str, Any],
    resolver: ArtifactCurrencyResolver | None,
    *,
    units: Sequence[AssetSheetUnit] | None = None,
) -> list[dict[str, Any]]:
    """项目里每张资产图（含衍生）的产物清单状态与是否缺描述，供卡片状态与画廊筛选。

    状态只取产物清单的判定：登记了文件却读不到的判 missing（待生成），``blocked`` 是清单本身
    读不出，原样报告。``resolver`` 为 ``None`` 表示整份清单读不出，每张图都报告 ``blocked``。
    """

    rows: list[dict[str, Any]] = []
    if units is None:
        units = project_asset_sheet_units(project)
    if resolver is not None:
        resolver.preload_sheet_history(
            {(unit.resource_type, unit.name) for unit in units if unit.candidate.artifact_path}
        )
    for unit in units:
        status, _blocker = (
            (ArtifactStatus.BLOCKED, None)
            if resolver is None
            else observe_artifact_status(
                resolver=resolver,
                key=unit.candidate.artifact_key,
                artifact_path=unit.candidate.artifact_path,
            )
        )
        owner, derivative = split_derivative_artifact_id(unit.name) if unit.is_derivative else (unit.name, None)
        row: dict[str, Any] = {
            "unit_id": unit.unit_id,
            "asset_type": unit.asset_type,
            "name": owner,
            "derivative": derivative,
            "status": (status or ArtifactStatus.MISSING).value,
            "description_missing": unit.description is None,
            "image_to_image": unit.image_to_image,
        }
        if status is ArtifactStatus.STALE and resolver is not None:
            assert unit.candidate.artifact_key is not None
            record = resolver.selected_sheet(unit.resource_type, unit.name)
            if record:
                diff = stale_basis_diff(resolver, unit.candidate.artifact_key, unit.resource_type, unit.name, record)
                row.update(asdict(diff), description=diff.current_text)
        if ASSET_SPECS[unit.asset_type].view_slots:
            views = {}
            for target in view_targets(unit.asset_type, owner, derivative):
                path = target.entry(project).get(VIEWS_FIELD, {}).get(target.view_slot)
                state = (
                    observe_artifact_status(resolver=resolver, key=target.artifact_key, artifact_path=path)[0]
                    if resolver
                    else ArtifactStatus.BLOCKED
                )
                views[target.view_slot] = {"path": path, "status": (state or ArtifactStatus.MISSING).value}
            row[VIEWS_FIELD] = views
        rows.append(row)
    return rows


class AssetAppearance(TypedDict):
    episode_id: int
    shot_id: str
    storyboard: str | None


def _index_appearances(
    project: Mapping[str, Any],
    script: dict[str, Any],
    episode_id: int,
    index: dict[str, list[AssetAppearance]],
    items: list[Any],
    id_field: str,
    *,
    reference_index: EpisodeAssetReferenceIndex | None = None,
    ref_names_out: set[str] | None = None,
) -> None:
    images = {
        item[id_field]: get_generated_assets(item).get("storyboard_image")
        for item in items
        if isinstance(item, dict) and isinstance(item.get(id_field), str)
    }
    for unit, ids in episode_unit_shot_ids(
        project,
        script,
        reference_index=reference_index,
        ref_names_out=ref_names_out,
    ).items():
        appearances = index.setdefault(unit, [])
        for shot_id in ids:
            image = images.get(shot_id)
            appearances.append(
                {
                    "episode_id": episode_id,
                    "shot_id": shot_id,
                    "storyboard": image if isinstance(image, str) else None,
                }
            )


def collect_asset_sheet_statuses(
    projects: ProjectManager,
    project_name: str,
    *,
    asset_type: str | None = None,
    episode_id: int | None = None,
    include_derivative_references: bool = False,
    include_appearances: bool = False,
) -> tuple[list[AssetSheetUnit], list[dict[str, Any]]]:
    """统一读取项目（或指定集/类型）资产图状态与可选衍生引用标记，供 Web 路由与 Agent 工具共用。

    产物清单不可读时（:class:`ArtifactManifestError`）不抛错，按契约将各资产报告为 ``blocked``；
    ``include_derivative_references=True`` 时保留三态 ``referenced``（已引用 / 确认未引用 / 剧本未读全为 ``None``）。
    指定集时返回该集引用的资产与相应镜号。
    """

    project = projects.load_project(project_name)
    project_dir = projects.get_project_path(project_name)
    units = project_asset_sheet_units(project, asset_type)
    reference_index = (
        build_episode_asset_reference_index(project) if (episode_id is not None or include_appearances) else None
    )
    shots: dict[str, tuple[str, ...]] | None = None
    if episode_id is not None:
        script = load_episode_script(projects, project_name, episode_id)
        shots = episode_unit_shot_ids(project, script, reference_index=reference_index)
        units = [unit for unit in units if unit.unit_id in shots]

    try:
        resolver = active_artifact_currency_resolver(project_dir, project)
    except ArtifactManifestError:
        logger.exception("asset sheet status: artifact manifest unreadable for project %s", project_name)
        resolver = None

    rows = asset_sheet_statuses(project, resolver, units=units)
    if shots is not None:
        for row in rows:
            row["shots"] = list(shots.get(row["unit_id"], ()))
    if include_derivative_references or include_appearances:
        appearances: dict[str, list[AssetAppearance]] = {}
        ref_names: set[str] = set()
        complete = True
        for entry in project.get("episodes", []):
            if filename := entry.get("script_file"):
                try:
                    payload = projects.load_script_readonly(project_name, filename)
                    items, id_field, _ = resolve_kind_items(payload)
                    if not isinstance(items, list):
                        ref_names.update(payload_reference_names(payload))
                        complete = False
                        continue
                    if include_appearances:
                        _index_appearances(
                            project,
                            payload,
                            entry["episode"],
                            appearances,
                            items,
                            id_field,
                            reference_index=reference_index,
                            ref_names_out=ref_names,
                        )
                    else:
                        ref_names.update(payload_reference_names(payload))
                except OSError, ValueError:
                    complete = False
        for row in rows:
            if include_appearances:
                # 脚本未读全时不能把缺失的镜号解释成「本集未出场」。
                row["appearances"] = appearances.get(row["unit_id"], []) if complete else None
            if derivative := row["derivative"]:
                ref = derivative_reference(
                    asset_name_comparison_key(row["name"]), asset_name_comparison_key(derivative)
                )
                row["referenced"] = True if ref in ref_names else False if complete else None
    return units, rows


async def submit_asset_sheet_batch(
    plan: AssetSheetBatchPlan,
    *,
    project_name: str,
    queue: GenerationQueue,
    source: str,
    user_id: str,
) -> tuple[GenerationBatchReadModel, list[EnqueuedTask]]:
    """把一次规划作为一个持久批次提交，不等待结果；Web 入口据返回的成员任务跟踪整批终态。"""

    requested, blocked = build_generation_batch_admission(
        preflight=plan.preflight,
        pending_ids=plan.target_ids,
        states=plan.states,
        dependencies=plan.dependencies,
    )
    batch, enqueued, _failures = await submit_generation_batch(
        project_name=project_name,
        operation=ASSET_BATCH_OPERATION,
        requested=requested,
        blocked=blocked,
        specs=plan.task_specs(source=source),
        source=source,
        user_id=user_id,
        queue=queue,
    )
    return batch, enqueued


__all__ = [
    "ASSET_BATCH_OPERATION",
    "DESCRIPTION_REQUIRED_CODES",
    "AssetBatchEpisodeNotFound",
    "AssetSheetBatchPlan",
    "AssetSheetScope",
    "AssetSheetUnit",
    "active_asset_unit_ids",
    "asset_name_of",
    "asset_sheet_statuses",
    "asset_unit_id",
    "collect_asset_sheet_statuses",
    "episode_unit_shot_ids",
    "load_asset_sheet_batch_plan",
    "load_episode_script",
    "plan_asset_sheet_batch",
    "project_asset_sheet_units",
    "submit_asset_sheet_batch",
]
