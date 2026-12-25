"""Project-state adapter for the all-or-nothing batch video admission.

Web and Agent batch entries share this seam. It resolves the current
request-projection, quote and queue state for every target of one request, then
folds the per-unit verdicts with :mod:`lib.generation.batch_admission`. Durable request
facts stay in ``lib.script.reference_video``; this module only adapts server state onto
them and never submits a task.

Both entries evaluate the same request options once — any confirmed request tiers —
so the two cannot reach different conclusions about the same project.
"""

import asyncio
import functools
import json
import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from sqlalchemy.exc import SQLAlchemyError

from lib.artifacts.artifact_activation import (
    ArtifactCurrencyResolver,
    active_artifact_currency_resolver,
    resolve_usable_storyboard_video_inputs,
)
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.config.resolver import ConfigResolver, video_bucket_for_generation_mode
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.generation.batch_admission import (
    BatchAdmission,
    UnitAdmissionTicket,
    refused_ticket,
)
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import TaskSpec, get_active_tasks_for_resources
from lib.generation.generation_result import (
    GenerationAction,
    GenerationCandidate,
    GenerationProblem,
    GenerationProblemCode,
    GenerationSelection,
    GenerationSelectionMode,
    GenerationTargetState,
    artifact_state_problem,
    observe_artifact_status,
    select_observed_targets,
)
from lib.generation.spec import resolve_target_settings
from lib.generation.video_request_facts import (
    VideoRequestCostFacts,
    VideoRequestFacts,
    VideoRequestFactsError,
    VideoRequestFactsFailure,
    storyboard_duration_failure,
)
from lib.prompts.prompt_utils import (
    render_storyboard_video_prompt,
)
from lib.references.reference_admission import admit_storyboard_item
from lib.references.reference_catalog import build_reference_catalog
from lib.script.reference_video.artifact_selection import CurrentReferenceAssets
from lib.script.reference_video.provider_asset_links import configured_asset_link_check
from lib.script.reference_video.request_projection import (
    MemoizedReferenceAssets,
    ProjectionProblem,
    ReferenceExpansionCache,
    ReferenceRequestOptions,
    ReferenceUnitRequestProjection,
    configured_reference_request_facts,
    project_reference_unit_request,
    resolve_reference_assets,
)
from lib.script.script_models import get_generated_assets, is_pending_authoring
from lib.script.storyboard_sequence import StoryboardImageUnavailable
from lib.speech.speech_composition import SpeechAdmission, SpeechAdmissionError, require_script_unit_admitted
from lib.video_runtime.resolution import read_video_facts_pair, read_video_request_facts
from server.services.admission.cost_estimation import (
    VideoPriceSource,
    load_video_price_source,
    quote_video_request,
    quote_video_request_from_price,
)

_DEFAULT_QUOTE_VIDEO_REQUEST = quote_video_request
from server.services.admission.reference_admission import prompt_pending_problem, reference_admission_problems
from server.services.tasks.video_caps import (
    AudioSwitchConflict,
    assert_audio_switch_supported,
    resolve_project_is_silent,
)


def video_target_states(
    units: Sequence[Any],
    id_field: str,
    *,
    episode: int,
    resolver: ArtifactCurrencyResolver,
) -> dict[str, GenerationTargetState]:
    """Observe each unit's video artifact standing once, for the whole request.

    Every video entry reports the artifact axis from this one observation, so a
    task result and the artifact's current/stale standing never come from two
    different reads.
    """

    states: dict[str, GenerationTargetState] = {}
    for unit in units:
        if not isinstance(unit, dict):
            continue
        unit_id = str(storyboard_item_id(unit, id_field) or "")
        if not unit_id or unit_id in states:
            continue
        artifact_path = get_generated_assets(unit).get("video_clip")
        key = ArtifactKey.episode_video(episode, unit_id)
        status, blocker = observe_artifact_status(resolver=resolver, key=key, artifact_path=artifact_path)
        states[unit_id] = GenerationTargetState(
            candidate=GenerationCandidate(
                unit_id=unit_id,
                artifact_key=key,
                artifact_path=artifact_path if isinstance(artifact_path, str) else None,
            ),
            status=status,
            blocker=blocker,
        )
    return states


def artifact_state_tickets(states: Sequence[GenerationTargetState]) -> list[UnitAdmissionTicket]:
    """把产物状态不可读的目标折成准入票，让它们参加同一场全有或全无的判定。

    这一态既不能判为可复用、也不能当作缺失去重生。只记进结果契约而不带进准入的话，
    同批健康的目标仍会入队并计费——那正是这道门要防的部分成批。
    """

    return [UnitAdmissionTicket(unit_id=state.unit_id, problems=(artifact_state_problem(state),)) for state in states]


def storyboard_item_id(item: dict[str, Any], id_field: str) -> object:
    """条目自报的 id，按各入口共用的回退顺序取。

    只在规范字段缺失或写成空串时才退到别名：规范字段写成 ``0`` / ``[]`` 这类非字符串时也退，
    等于让别名替它蒙混过筛查，条目按别名入队计费，而执行期只按规范字段定位，谁也做不出来。
    """

    canonical = item.get(id_field)
    if canonical is None or (isinstance(canonical, str) and not canonical.strip()):
        return item.get("scene_id") or item.get("segment_id")
    return canonical


def diagnostic_unit_id(base: str, taken: Collection[str]) -> str:
    """成不了目标的条目按位置记名，并保证这个名字不与剧本里的合法 id 相同。

    结果契约按 unit_id 记名一次：诊断名与某个真实 id 撞上时，两条不同的条目会被当作
    同一个，写第二遍时 fail loud，用户拿到的是一句通用报错而不是逐目标的结论。
    """

    unit_id = base
    while unit_id in taken:
        unit_id += "*"
    return unit_id


def screen_script_entries(
    entries: object,
    *,
    requested_ids: Collection[str] | None,
) -> tuple[list[dict[str, Any]], list[UnitAdmissionTicket]]:
    """把 video_units 分成「能当目标的」与「成不了目标的」两份，后者按位置记名。

    非对象条目、unit_id 不是字符串、unit_id 为空、以及同一个 unit_id 出现多次，都会让后面
    按 id 索引的每一步失手：条目被静默滤掉时同批健康的 unit 独自入队计费，撞上集合查询时又
    把逐目标的拒绝契约打成一句通用报错。数字、布尔与对象 id 还能一路混过 ``str()`` 进队列，
    执行期按原值比对时找不到 unit 才失败，那时兄弟条目可能已经在跑、已经计费。

    缺失即生成把整个剧本当作目标集合，剧本里任何一处脏条目都参与判定；点名生成的目标集合由
    调用方给定，只有点到的 id 上的脏（同一个 id 的副本）才参与，否则别处的脏数据会否决一次
    精确点名的重做。

    容器本身不是数组时同样在这里记名：遍历它会把请求打成 500，而假值（如 ``false``）会被
    当作空批次报成通过。记名用带方括号的位置写法，与合法 id 不共用命名空间。
    """

    if not isinstance(entries, list):
        return [], [
            refused_ticket(
                "video_units",
                code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                detail=f"video_units 必须是数组，当前为 {type(entries).__name__}",
                action=GenerationAction.FIX_INPUT,
            )
        ]

    clean: list[dict[str, Any]] = []
    tickets: list[UnitAdmissionTicket] = []
    seen: set[str] = set()
    taken = {
        entry["unit_id"].strip()
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("unit_id"), str)
    }
    named = set(requested_ids) if requested_ids is not None else None
    if named is not None:
        taken |= named
    for index, entry in enumerate(entries):
        detail: str | None = None
        unit_id = ""
        if not isinstance(entry, dict):
            detail = f"该条目不是对象，当前为 {type(entry).__name__}"
        else:
            raw_id = entry.get("unit_id")
            if raw_id is not None and not isinstance(raw_id, str):
                detail = f"该 unit 的 ID 不是字符串，当前为 {type(raw_id).__name__}"
            else:
                unit_id = (raw_id or "").strip()
                if not unit_id:
                    detail = "该 unit 没有可用的 unit_id"
        if detail is not None:
            if named is None:
                tickets.append(
                    refused_ticket(
                        diagnostic_unit_id(f"video_units[{index}]", taken),
                        code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                        detail=detail,
                        action=GenerationAction.FIX_INPUT,
                    )
                )
            continue
        entry_dict = cast("dict[str, Any]", entry)
        if named is not None and unit_id not in named:
            clean.append(entry_dict)
            continue
        if unit_id in seen:
            tickets.append(
                refused_ticket(
                    diagnostic_unit_id(f"{unit_id}#{index}", taken),
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail=f"unit {unit_id} 在剧本中重复出现",
                    action=GenerationAction.FIX_INPUT,
                )
            )
            continue
        seen.add(unit_id)
        clean.append(entry_dict)
    return clean, tickets


def storyboard_item_aliases(item: dict[str, Any], id_field: str) -> set[str]:
    """点名时能寻址到这个条目的全部写法。

    各入口既认规范 ``id_field`` 也认 ``scene_id`` 别名，两者在剧本里可以不同；按哪一个
    点名都要指到同一个条目，否则同一个名字在不同入口指向不同条目。
    """

    aliases = (item.get(id_field), item.get("scene_id"))
    return {alias.strip() for alias in aliases if isinstance(alias, str) and alias.strip()}


def screen_storyboard_items(
    items: Sequence[Any],
    id_field: str,
    *,
    requested_ids: Collection[str] | None,
) -> tuple[list[dict[str, Any]], list[UnitAdmissionTicket]]:
    """把剧本条目分成「能当目标的」与「成不了目标的」两份，后者按位置记名。

    非对象条目、id 不是字符串、id 为空、以及同一个 id 出现多次，都会让后面按 id 索引的每一步
    失手：条目被静默滤掉时同批健康的目标独自入队计费，撞上集合查询时又把逐目标的拒绝契约打成
    一句通用报错。数字与布尔 id 混过 ``str()`` 进队列后，执行期按原值比对同样找不到目标。
    各入口在读 id 之前先经这一道筛，这些失手都变成一张记名的准入票。

    缺失即生成把整个剧本当作目标集合，剧本里任何一处脏条目都参与判定；点名生成的目标集合由
    调用方给定，只有点到的 id 上的脏（同一个 id 的副本）才参与，否则别处的脏数据会否决一次
    精确点名的重做。

    记名用带方括号的位置写法，与合法 id 不共用命名空间：同名会让结果契约把两条不同的条目
    当作同一个，写第二遍时 fail loud，用户拿到的又是一句通用报错。
    """

    clean: list[dict[str, Any]] = []
    tickets: list[UnitAdmissionTicket] = []
    seen: set[str] = set()
    addressable: list[tuple[dict[str, Any], str]] = []
    taken = {
        str(storyboard_item_id(item, id_field)).strip()
        for item in items
        if isinstance(item, dict) and isinstance(storyboard_item_id(item, id_field), str)
    }
    named = set(requested_ids) if requested_ids is not None else None
    if named is not None:
        taken |= named
    refused_names: set[str] = set()
    for index, item in enumerate(items):
        detail: str | None = None
        item_id = ""
        if not isinstance(item, dict):
            detail = "该条目不是对象"
        else:
            raw_id = storyboard_item_id(item, id_field)
            if raw_id is not None and not isinstance(raw_id, str):
                detail = "该条目的 ID 不是字符串"
            else:
                item_id = (raw_id or "").strip()
                if not item_id:
                    detail = "该条目没有可用的 ID"
        if detail is not None:
            if named is None:
                tickets.append(
                    refused_ticket(
                        diagnostic_unit_id(f"items[{index}]", taken),
                        code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                        detail=detail,
                        action=GenerationAction.FIX_INPUT,
                    )
                )
            elif isinstance(item, dict):
                for name in sorted(storyboard_item_aliases(item, id_field) & named):
                    if name in refused_names:
                        continue
                    refused_names.add(name)
                    tickets.append(
                        refused_ticket(
                            name,
                            code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                            detail=detail,
                            action=GenerationAction.FIX_INPUT,
                        )
                    )
            continue
        if named is not None:
            addressable.append((item, item_id))
            continue
        if item_id in seen:
            tickets.append(
                refused_ticket(
                    diagnostic_unit_id(f"{item_id}#{index}", taken),
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail=f"ID {item_id} 在剧本中重复出现",
                    action=GenerationAction.FIX_INPUT,
                )
            )
            continue
        seen.add(item_id)
        clean.append(item)
    if named is None:
        return clean, tickets

    by_canonical: dict[str, list[dict[str, Any]]] = {}
    for item, item_id in addressable:
        by_canonical.setdefault(item_id, []).append(item)
    ambiguous: set[int] = set()
    for name in sorted(named - refused_names):
        owners = {id(item) for item, _ in addressable if name in storyboard_item_aliases(item, id_field)}
        targets = {
            id(sibling) for item, item_id in addressable if id(item) in owners for sibling in by_canonical[item_id]
        }
        if len(targets) <= 1:
            continue
        ambiguous |= targets
        tickets.append(
            refused_ticket(
                name,
                code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                detail=f"ID {name} 在剧本中指向多个条目",
                action=GenerationAction.FIX_INPUT,
            )
        )
    clean.extend(item for item, _ in addressable if id(item) not in ambiguous)
    return clean, tickets


def resolve_reference_batch_targets(
    *,
    units: Sequence[Any],
    requested_ids: Sequence[str] | None,
    project: dict[str, Any],
    project_path: Path,
    episode: int,
    resolver: ArtifactCurrencyResolver | None = None,
) -> tuple[list[dict[str, Any]], GenerationSelection, dict[str, GenerationTargetState]]:
    """Resolve one request's stable target set before anything is evaluated.

    ``requested_ids`` of ``None`` means missing-only: a unit whose paid video is
    still usable — current *or* stale — stays out of the request, because a stale
    artifact is the user's to replace by naming it, not the batch's to silently
    re-bill. Named ids are taken as given and always regenerate.
    """

    if resolver is None:
        resolver = active_artifact_currency_resolver(project_path, project)
    states = video_target_states(units, "unit_id", episode=episode, resolver=resolver)
    selection = select_observed_targets(states.values(), requested_ids)
    target_ids = set(selection.target_ids)
    targets = [unit for unit in units if isinstance(unit, dict) and str(unit.get("unit_id") or "") in target_ids]
    return targets, selection, states


class PromptPendingAuthoringError(ValueError):
    """条目仍标记为待编写，不能构造视频生成请求。"""

    def __init__(self, unit_id: str) -> None:
        self.unit_id = unit_id
        super().__init__(f"单元 {unit_id} 的提示词待编写，请先完成提示词编写后再生成")


def prompt_pending_ticket(unit_id: str) -> UnitAdmissionTicket:
    """条目仍处于待编写状态时的准入拒绝票。"""

    return UnitAdmissionTicket(unit_id=unit_id, problems=(prompt_pending_problem(unit_id),))


def reference_unit_task_spec(unit: object, script_file: str) -> TaskSpec:
    """单 unit 的 TaskSpec 构造，供整批准入判定、批量入队与时长预检共用同一份结构校验
    （见 ADR 0015）——``TaskSpec.from_request`` 是「是否可入队」的唯一真相源，几处判断
    不能各自维护一份、由此产生分歧（如预检放行了入队会拒绝的空提示词 unit）。
    """

    if not isinstance(unit, dict):
        raise ValueError("unit 必须是对象")
    unit_id = str(unit.get("unit_id") or "")
    if is_pending_authoring(unit):
        raise PromptPendingAuthoringError(unit_id)
    if unit.get("needs_replan") is True:
        require_script_unit_admitted("video_units", unit)
    text = unit.get("text")
    if not isinstance(text, str):
        raise ValueError(f"text 必须是字符串，当前为 {type(text).__name__}")
    if not text.strip():
        raise ValueError("正文为空")
    spec = TaskSpec.from_request(
        task_type="reference_video",
        media_type="video",
        resource_id=unit_id,
        prompt=text,
        script_file=script_file,
    )
    require_script_unit_admitted("video_units", unit)
    return spec


_SPEECH_ACTIONS: dict[str, GenerationAction] = {
    "replan_unit": GenerationAction.REPLAN_UNIT,
    "assign_speaker": GenerationAction.FIX_INPUT,
    "fix_input": GenerationAction.FIX_INPUT,
}

_PROBLEM_ACTIONS: dict[str, GenerationAction] = {
    "replan_unit": GenerationAction.REPLAN_UNIT,
    "confirm_request_duration": GenerationAction.CONFIRM_REQUEST_DURATION,
    "configure_provider": GenerationAction.CONFIGURE_PROVIDER,
    "fix_input": GenerationAction.FIX_INPUT,
    "assign_speaker": GenerationAction.FIX_INPUT,
    "confirm_duration": GenerationAction.CONFIRM_REQUEST_DURATION,
    "configure_video_model": GenerationAction.CONFIGURE_PROVIDER,
    "enable_model_audio": GenerationAction.CONFIGURE_PROVIDER,
    "repair_reference_assets": GenerationAction.GENERATE_DEPENDENCY,
    "review_reference_selection": GenerationAction.FIX_INPUT,
    "review_request_configuration": GenerationAction.FIX_INPUT,
}


def generation_action_for(raw: object) -> GenerationAction:
    """Map a request-planning action onto the generation-result action set.

    Anything the planning modules add later degrades to ``FIX_INPUT``: telling a
    caller to look at its own request is the only next step that is safe when the
    verdict's meaning is not yet known here.
    """

    return _PROBLEM_ACTIONS.get(str(raw), GenerationAction.FIX_INPUT)


def _facts_failure_problem(failure: VideoRequestFactsFailure, unit_id: str) -> GenerationProblem:
    """视频请求事实失败折成该目标的阻断问题：问题码、参数与修复指引与投影侧同一出口。"""

    return _generation_problem(ProjectionProblem.from_request_facts_failure(failure), unit_id=unit_id)


def _generation_problem(problem: ProjectionProblem, *, unit_id: str) -> GenerationProblem:
    payload = problem.to_payload(unit_id=unit_id)
    params = payload.get("params")
    return GenerationProblem(
        code=problem.code,
        detail=str(payload.get("reason") or problem.code),
        action=generation_action_for(payload.get("action")),
        params=params if isinstance(params, dict) else {},
    )


def speech_admission_problems(admission: SpeechAdmission) -> tuple[GenerationProblem, ...]:
    """Lift every speech blocker into the shared generation problem contract."""

    payload = admission.to_dict()
    return tuple(
        GenerationProblem(
            code=problem.code.value,
            detail=problem.reason.value,
            action=_SPEECH_ACTIONS.get(problem.action.value, GenerationAction.FIX_INPUT),
            params={"unit_id": admission.unit_id, "speech_admission": payload},
        )
        for problem in admission.problems
    )


def _speech_problem(exc: SpeechAdmissionError) -> GenerationProblem:
    return speech_admission_problems(exc.admission)[0]


def active_task_problem(task: Mapping[str, Any]) -> GenerationProblem:
    return GenerationProblem(
        code=GenerationProblemCode.ACTIVE_TASK_CONFLICT,
        detail=f"该 unit 已有在途任务（状态：{task.get('status')}），等待其结束后再提交本次批量请求",
        action=GenerationAction.WAIT_FOR_TASK,
        params={"task_id": str(task.get("id") or task.get("task_id") or ""), "status": str(task.get("status") or "")},
    )


async def _quote_for_display(
    cost: VideoRequestCostFacts | None,
    *,
    price_sources: dict[tuple[str, str], VideoPriceSource | None] | None = None,
) -> dict[str, object] | None:
    if cost is None:
        return None
    if price_sources is None or quote_video_request is not _DEFAULT_QUOTE_VIDEO_REQUEST:
        quote = await quote_video_request(cost, async_session_factory)
        return quote.to_payload() if quote is not None else None
    key = (cost.provider_id, cost.model_id)
    if key not in price_sources:
        try:
            async with async_session_factory() as session:
                price_sources[key] = await load_video_price_source(session, cost.provider_id, cost.model_id)
        except SQLAlchemyError:
            logging.getLogger(__name__).warning(
                "无法为 current video request 读取价格来源 provider=%s model=%s",
                cost.provider_id,
                cost.model_id,
                exc_info=True,
            )
            price_sources[key] = None
    source = price_sources[key]
    if source is None:
        return None
    try:
        quote = quote_video_request_from_price(cost, source)
    except ValueError:
        logging.getLogger(__name__).warning(
            "无法为 current video request 计算精确费用 provider=%s model=%s duration=%s",
            cost.provider_id,
            cost.model_id,
            cost.duration_seconds,
            exc_info=True,
        )
        return None
    return quote.to_payload()


async def _active_conflicts(
    *,
    project_name: str,
    task_type: str,
    script_file: str | None,
    unit_ids: Sequence[str],
    user_id: str = DEFAULT_USER_ID,
    queue: GenerationQueue | None = None,
) -> dict[str, dict[str, Any]]:
    """Map unit id → the active task that already occupies it, if any."""

    if not unit_ids:
        return {}
    active = await get_active_tasks_for_resources(
        project_name=project_name,
        task_type=task_type,
        resource_ids=list(unit_ids),
        script_file=script_file,
        user_id=user_id,
        queue=queue,
    )
    return {str(task["resource_id"]): task for task in active if task.get("resource_id")}


def request_options_for_unit(
    options: ReferenceRequestOptions,
    unit_id: str,
    confirmed: Mapping[str, int] | None,
) -> ReferenceRequestOptions:
    """Apply this request's per-unit tier consent, if the entry collected any.

    Admission and the task spec that follows it must read the same options, so
    both sides call this rather than re-deriving the consent from the request
    body — a second derivation is where the two can silently diverge.
    """

    if not confirmed or unit_id not in confirmed:
        return options
    return replace(options, confirmed_request_duration_seconds=confirmed[unit_id])


async def admit_reference_video_batch(
    *,
    project_name: str,
    project: dict[str, Any],
    project_path: Path,
    script: dict[str, Any],
    script_file: str,
    units: Sequence[dict[str, Any]],
    request_options: ReferenceRequestOptions,
    operation: str,
    selection: GenerationSelectionMode,
    confirmed_request_durations: Mapping[str, int] | None = None,
    spec_check: Callable[[dict[str, Any]], object] | None = None,
    extra_tickets: Sequence[UnitAdmissionTicket] = (),
    user_id: str = DEFAULT_USER_ID,
    queue: GenerationQueue | None = None,
    config_resolver: ConfigResolver | None = None,
    currency_resolver: ArtifactCurrencyResolver | None = None,
    preview: bool = True,
) -> BatchAdmission:
    """Evaluate every reference unit of one request against the current state.

    ``spec_check`` is the caller's own "can this unit be requested at all" guard
    (structural enqueue validation and speech admission). Sharing it keeps the
    admission and the later spec construction on one verdict instead of two.

    ``extra_tickets`` are targets the caller already refused before reaching this
    seam (an unreadable artifact state, an id that is not in the script). They
    belong to the same request, so they take part in the same all-or-nothing fold
    rather than being reported next to a batch that went ahead without them.
    """

    resolver = config_resolver or ConfigResolver(async_session_factory)
    lookups = {}
    asset_links = configured_asset_link_check(project_path=project_path, resolver=resolver)
    unit_ids = [str(unit.get("unit_id") or "") for unit in units if str(unit.get("unit_id") or "")]
    conflicts = (
        await _active_conflicts(
            project_name=project_name,
            task_type="reference_video",
            script_file=script_file,
            unit_ids=unit_ids,
            user_id=user_id,
            queue=queue,
        )
        if preview
        else {}
    )

    tickets: list[UnitAdmissionTicket] = list(extra_tickets)
    seen_ids: set[str] = set()
    expansion = None
    price_sources: dict[tuple[str, str], VideoPriceSource | None] = {}

    @functools.cache
    def shared_assets() -> MemoizedReferenceAssets:
        current = CurrentReferenceAssets(project_path, project, resolver=currency_resolver)
        current.preload([resolve_reference_assets(project, project_path, unit, expansion=expansion) for unit in units])
        return MemoizedReferenceAssets(current)

    for index, unit in enumerate(units):
        unit_id = str(unit.get("unit_id") or "")
        if not unit_id:
            tickets.append(
                refused_ticket(
                    f"video_units[{index}]",
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail="该 unit 没有可用的 unit_id",
                    action=GenerationAction.FIX_INPUT,
                )
            )
            continue
        if unit_id in seen_ids:
            tickets.append(
                refused_ticket(
                    f"{unit_id}#{index}",
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail=f"unit_id {unit_id} 在剧本中重复出现",
                    action=GenerationAction.FIX_INPUT,
                )
            )
            continue
        seen_ids.add(unit_id)
        problems: list[GenerationProblem] = []
        if unit_id in conflicts:
            problems.append(active_task_problem(conflicts[unit_id]))
        if spec_check is not None:
            try:
                spec_check(unit)
            except PromptPendingAuthoringError as exc:
                problems.append(prompt_pending_problem(exc.unit_id or unit_id))
            except SpeechAdmissionError as exc:
                problems.append(_speech_problem(exc))
            except ValueError as exc:
                problems.append(
                    GenerationProblem(
                        code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                        detail=f"入队校验未通过：{exc}",
                        action=GenerationAction.FIX_INPUT,
                    )
                )
        if problems:
            tickets.append(UnitAdmissionTicket(unit_id=unit_id, problems=tuple(problems)))
            continue

        if expansion is None:
            expansion = await asyncio.to_thread(ReferenceExpansionCache, project, project_path)
        unit_options = request_options_for_unit(request_options, unit_id, confirmed_request_durations)
        try:
            model = unit.get("video_model"), unit.get("video_resolution")
            effective = resolve_target_settings(project, unit)
            if model not in lookups:
                lookups[model] = configured_reference_request_facts(effective, resolver)
            projection = await project_reference_unit_request(
                request_facts_lookup=lookups[model],
                project=effective,
                script=script,
                unit=unit,
                project_path=project_path,
                options=unit_options,
                resolver=resolver,
                expansion=expansion,
                shared_assets=shared_assets,
                asset_links=asset_links,
            )
        except VideoRequestFactsError as exc:
            tickets.append(
                UnitAdmissionTicket(unit_id=unit_id, problems=(_facts_failure_problem(exc.failure, unit_id),))
            )
            continue
        except ValueError as exc:
            tickets.append(
                refused_ticket(
                    unit_id,
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail=f"请求投影失败：{exc}",
                    action=GenerationAction.FIX_INPUT,
                )
            )
            continue
        tickets.append(await _reference_ticket(projection, preview=preview, price_sources=price_sources))

    return BatchAdmission(
        operation=operation,
        selection=selection,
        tickets=tuple(tickets),
    )


async def _reference_ticket(
    projection: ReferenceUnitRequestProjection,
    *,
    preview: bool,
    price_sources: dict[tuple[str, str], VideoPriceSource | None] | None = None,
) -> UnitAdmissionTicket:
    unit_id = projection.unit_id
    payload = projection.to_advisory_payload()
    request_duration = projection.request_duration.seconds if projection.request_duration is not None else None
    cost_payload = await _quote_for_display(projection.cost, price_sources=price_sources) if preview else None
    problems = [_generation_problem(problem, unit_id=unit_id) for problem in projection.blocking_problems]
    if cost_payload is not None:
        payload["request_cost"] = cost_payload
    return UnitAdmissionTicket(
        unit_id=unit_id,
        problems=tuple(problems),
        request_duration_seconds=request_duration,
        request_cost=cost_payload,
        projection=payload,
    )


async def _storyboard_external_url_slots(
    project: dict[str, Any], config_resolver: ConfigResolver | None
) -> frozenset[str]:
    """查询分镜图生视频当前模型会在哪些图片槽位使用外部图片 URL；装配不出时返回空集。"""
    from lib.video_runtime.assembly import video_spec_uses_image_url
    from lib.video_runtime.resolution import VideoRuntime

    resolver = config_resolver or ConfigResolver(async_session_factory)
    bucket = video_bucket_for_generation_mode(project.get("generation_mode"))
    try:
        target = await VideoRuntime(resolver).bucket(project, bucket)
    except (ValueError, LookupError, RuntimeError) as exc:
        logging.getLogger(__name__).debug("storyboard external URL slot check skipped for bucket=%s: %s", bucket, exc)
        return frozenset()
    return frozenset(slot for slot in ("start_image", "end_image") if video_spec_uses_image_url(target.spec, slot))


async def _check_external_image_supply_problem(config_resolver: ConfigResolver | None) -> GenerationProblem | None:
    """校验外部图片 URL 供给是否就绪；不可用或收敛阻断时折成阻断问题。"""
    from lib.material.external_image_supply import (
        ExternalImageSupplyUnavailableError,
        ensure_external_image_supply_ready,
    )
    from lib.material.formal_objects import ObjectStorageRelocatingError

    resolver = config_resolver or ConfigResolver(async_session_factory)
    try:
        async with resolver._open_session() as (session, _):
            await ensure_external_image_supply_ready(session)
    except (ExternalImageSupplyUnavailableError, ObjectStorageRelocatingError) as exc:
        return GenerationProblem(
            code=exc.key,
            detail=exc.key,
            action=GenerationAction.CONFIGURE_PROVIDER,
        )
    return None


async def admit_storyboard_video_batch(
    *,
    project_name: str,
    project: dict[str, Any],
    script_file: str,
    items: Sequence[tuple[str, dict[str, Any]]],
    operation: str,
    selection: GenerationSelectionMode,
    extra_tickets: Sequence[UnitAdmissionTicket] = (),
    user_id: str = DEFAULT_USER_ID,
    queue: GenerationQueue | None = None,
    config_resolver: ConfigResolver | None = None,
    video_request_facts: VideoRequestFacts | VideoRequestFactsFailure | None = None,
    end_frame_facts: VideoRequestFacts | VideoRequestFactsFailure | None = None,
    preview: bool = True,
) -> BatchAdmission:
    """Evaluate every storyboard unit of one request against the current state.

    ``items`` are ``(resource_id, script item)`` pairs. This route takes its tier from
    the script alone at execution, so the shared gates here are the active-task
    conflict, reference admission and the route's video request facts; each remaining
    unit is admitted as it would be on its own.
    """

    resource_ids = [resource_id for resource_id, _item in items]
    conflicts = (
        await _active_conflicts(
            project_name=project_name,
            task_type="video",
            script_file=script_file,
            unit_ids=resource_ids,
            user_id=user_id,
            queue=queue,
        )
        if preview
        else {}
    )
    catalog = build_reference_catalog(project)
    has_end_frame = any(item.get("end_frame_image") for _, item in items)
    if items and (video_request_facts is None or (has_end_frame and end_frame_facts is None)):
        video_request_facts, end_frame_facts = await storyboard_video_request_facts(
            project,
            config_resolver,
            has_end_frame=has_end_frame,
            base=video_request_facts,
        )
    tickets: list[UnitAdmissionTicket] = list(extra_tickets)
    external_url_slots = (
        await _storyboard_external_url_slots(project, config_resolver)
        if items and not isinstance(video_request_facts, VideoRequestFactsFailure)
        else frozenset()
    )
    external_url_problem: GenerationProblem | None = None
    if external_url_slots and any(
        "start_image" in external_url_slots or (bool(item.get("end_frame_image")) and "end_image" in external_url_slots)
        for _, item in items
    ):
        external_url_problem = await _check_external_image_supply_problem(config_resolver)

    for resource_id, item in items:
        if resource_id in conflicts:
            tickets.append(
                UnitAdmissionTicket(unit_id=resource_id, problems=(active_task_problem(conflicts[resource_id]),))
            )
            continue
        reference_problems = reference_admission_problems(admit_storyboard_item(catalog, item), unit_id=resource_id)
        if isinstance(video_request_facts, VideoRequestFactsFailure):
            tickets.append(
                UnitAdmissionTicket(
                    unit_id=resource_id,
                    problems=(_facts_failure_problem(video_request_facts, resource_id), *reference_problems),
                )
            )
            continue
        unit_facts = end_frame_facts if item.get("end_frame_image") else video_request_facts
        duration = item.get("duration_seconds")
        if duration is None:
            duration = project.get("default_duration")
        failure = (
            unit_facts
            if isinstance(unit_facts, VideoRequestFactsFailure)
            else (
                storyboard_duration_failure(unit_facts, duration) if isinstance(unit_facts, VideoRequestFacts) else None
            )
        )
        problems = (_facts_failure_problem(failure, resource_id),) if failure is not None else ()
        needs_url = "start_image" in external_url_slots or (
            bool(item.get("end_frame_image")) and "end_image" in external_url_slots
        )
        url_problems = (external_url_problem,) if (external_url_problem is not None and needs_url) else ()
        tickets.append(
            UnitAdmissionTicket(unit_id=resource_id, problems=(*problems, *reference_problems, *url_problems))
        )

    return BatchAdmission(
        operation=operation,
        selection=selection,
        tickets=tuple(tickets),
    )


def speech_admission_ticket(unit_id: str, exc: SpeechAdmissionError) -> UnitAdmissionTicket:
    """Refuse a target on its speech admission, carrying that verdict through.

    The admission's own problem code and action are kept unchanged, so a caller
    never has to read the rendered text to decide what to do next.
    """

    problem = exc.admission.problems[0]
    return refused_ticket(
        unit_id or exc.admission.unit_id,
        code=problem.code.value,
        detail=f"发声准入未通过：{json.dumps(exc.admission.to_dict(), ensure_ascii=False)}",
        action=(GenerationAction.REPLAN_UNIT if problem.action.value == "replan_unit" else GenerationAction.FIX_INPUT),
        params={"speech_admission": exc.admission.to_dict()},
    )


def storyboard_video_prompt(
    item: dict[str, Any], *, content_mode: str, voice_characters: dict[str, Any] | None = None
) -> str:
    prompt = item.get("video_prompt")
    if not prompt:
        item_id = item.get("segment_id") or item.get("scene_id")
        raise ValueError(f"分镜缺少 video_prompt 字段: {item_id}")
    return render_storyboard_video_prompt(prompt, item, content_mode=content_mode, voice_characters=voice_characters)


async def resolve_voice_context(project: dict[str, Any], content_mode: str) -> dict[str, Any] | None:
    """供 Voice_Profiles 注入的角色资产（``None`` 表示不注入）。

    非 drama 不注入；drama 按无声判据排除（C 类模型不产音、或本集关闭了音频，两条路径同口径）。
    台词不受影响、照常下发。
    """
    if content_mode != "drama":
        return None
    if await resolve_project_is_silent(project):
        return None
    return project.get("characters") or {}


async def audio_switch_conflict(
    project: dict[str, Any], *, request_facts: VideoRequestFacts | VideoRequestFactsFailure | None = None
) -> GenerationProblem | None:
    """分镜图生视频的音频闸门（``assert_audio_switch_supported``，与 WebUI 提交入口同一判据）。

    成片恒有声的模型收不到关闭音频的请求，放行只会让无声判据把音色约束整批裁掉。闸门与创作类型
    无关，narration/ad 同样受检。

    调用点固定在「确有目标要请求」之后：整集已完成、或条目全被 :func:`build_storyboard_video_specs`
    过滤时本就不会产生任何请求，此时拒绝等于把一次正常的空转变成报错。
    参考生视频由公共 request projection 给出同一音频能力判定。

    返回冲突问题，参数带冲突的供应商与模型供界面按显示名渲染；无冲突返回 ``None``。调用方
    把它折成逐目标的准入结论，与其它缺口一起在建任务之前一次报全。
    """
    try:
        await assert_audio_switch_supported(
            project,
            video_bucket_for_generation_mode(project.get("generation_mode")),
            request_facts=request_facts,
        )
    except AudioSwitchConflict as exc:
        return GenerationProblem(
            code="video_audio_switch_not_supported",
            detail=str(exc),
            action=GenerationAction.CONFIGURE_PROVIDER,
            params={"provider": exc.provider_id, "model": exc.model_id},
        )
    return None


def build_storyboard_video_specs(
    *,
    items: list[dict[str, Any]],
    id_field: str,
    content_mode: str,
    skeleton_kind: str,
    script_filename: str,
    project_dir: Path,
    skip_ids: list[str] | None,
    project: dict[str, Any] | None = None,
    episode: int = 1,
    resolver: ArtifactCurrencyResolver | None = None,
    voice_characters: dict[str, Any] | None = None,
) -> tuple[list[TaskSpec], list[UnitAdmissionTicket]]:
    """Build the Storyboard-mode specs, refusing each unit that cannot be requested.

    A unit whose speech, inputs or prompt are unusable is refused with its own code
    and next action instead of being dropped into a log line, so one bad unit never
    silently shrinks the batch — and, because the refusal is a ticket rather than a
    recorded block, it can hold the whole batch back before any task exists.

    ``skeleton_kind`` 取生成模式闸门给出的剧本实际骨架种类，而不是按创作类型反推：族内的历史
    形态（narration 数据落 ``scenes`` 键）按反推值去适配，合法的旧剧本会被整批判成解析失败。

    发声准入在这里执行，与参考生视频由 ``reference_unit_task_spec`` 承担的位置对应：
    构造 TaskSpec 的这一步是「这个 unit 能不能被请求」的唯一口径，四个 storyboard 入口
    （整集 / 全部 / 点名 / 单条）都经由它，混合发声与 needs_replan 因此
    在任何入口都会在建任务之前扣住整批，计划预告的准入结论也与真正提交时一致。
    """

    item_type = "分镜"
    skip_set = set(skip_ids or [])

    specs: list[TaskSpec] = []
    refused: list[UnitAdmissionTicket] = []
    project = project or {}
    if resolver is None:
        resolver = active_artifact_currency_resolver(project_dir, project)
    for item in items:
        item_id = str(storyboard_item_id(item, id_field))
        if item_id in skip_set:
            continue

        if is_pending_authoring(item):
            refused.append(prompt_pending_ticket(item_id))
            continue

        try:
            require_script_unit_admitted(skeleton_kind, item)
        except SpeechAdmissionError as exc:
            refused.append(speech_admission_ticket(str(item_id), exc))
            continue

        try:
            resolve_usable_storyboard_video_inputs(
                project_path=project_dir,
                project=project,
                episode=episode,
                resource_id=str(item_id),
                item=item,
                resolver=resolver,
            )
        except (OSError, ValueError) as exc:
            advice = "，请先调用 submit_generation 生成分镜图" if isinstance(exc, StoryboardImageUnavailable) else ""
            refused.append(
                refused_ticket(
                    str(item_id),
                    code=GenerationProblemCode.UNIT_INPUT_UNUSABLE,
                    detail=f"{item_type} {item_id} 的视频输入不可用: {exc}{advice}",
                    action=GenerationAction.GENERATE_DEPENDENCY,
                )
            )
            continue

        try:
            prompt = storyboard_video_prompt(item, content_mode=content_mode, voice_characters=voice_characters)
        except Exception as exc:
            refused.append(
                refused_ticket(
                    str(item_id),
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail=f"{item_type} {item_id} 的 video_prompt 无效: {exc}",
                    action=GenerationAction.FIX_INPUT,
                )
            )
            continue

        extra_payload: dict[str, Any] = {}
        duration = item.get("duration_seconds")
        if duration is not None:
            extra_payload["duration_seconds"] = duration

        try:
            spec = TaskSpec.from_request(
                task_type="video",
                media_type="video",
                resource_id=item_id,
                prompt=prompt,
                script_file=script_filename,
                extra_payload=extra_payload or None,
            )
        except ValueError as exc:
            refused.append(
                refused_ticket(
                    str(item_id),
                    code=GenerationProblemCode.UNIT_REQUEST_INVALID,
                    detail=f"{item_type} {item_id} 无法构造入队请求: {exc}",
                    action=GenerationAction.FIX_INPUT,
                )
            )
            continue
        specs.append(spec)
    return specs, refused


async def storyboard_video_request_facts(
    project: dict[str, Any],
    config_resolver: ConfigResolver | None,
    *,
    has_end_frame: bool,
    base: VideoRequestFacts | VideoRequestFactsFailure | None = None,
) -> tuple[VideoRequestFacts | VideoRequestFactsFailure, VideoRequestFacts | VideoRequestFactsFailure | None]:
    resolver = config_resolver or ConfigResolver(async_session_factory)
    bucket = video_bucket_for_generation_mode(project.get("generation_mode"))
    if base is None:
        return await read_video_facts_pair(
            project, route="storyboard", generation_type=bucket, resolver=resolver, include_end_frame=has_end_frame
        )
    if isinstance(base, VideoRequestFactsFailure):
        return base, base if has_end_frame else None
    end = (
        await read_video_request_facts(
            project, route="storyboard", generation_type=bucket, resolver=resolver, uses_end_frame=True
        )
        if has_end_frame
        else None
    )
    return base, end


async def admit_storyboard_video_request(
    *,
    project_name: str,
    project: dict[str, Any],
    script_file: str,
    items: Sequence[dict[str, Any]],
    id_field: str,
    specs: Sequence[TaskSpec],
    operation: str,
    selection: GenerationSelectionMode,
    extra_tickets: Sequence[UnitAdmissionTicket],
    user_id: str = DEFAULT_USER_ID,
    queue: GenerationQueue | None = None,
    config_resolver: ConfigResolver | None = None,
    video_request_facts: VideoRequestFacts | VideoRequestFactsFailure | None = None,
    end_frame_facts: VideoRequestFacts | VideoRequestFactsFailure | None = None,
    preview: bool = True,
) -> BatchAdmission:
    """Admit one Storyboard-mode request from the specs it would actually enqueue.

    目标集取自即将入队的 spec，被拒的单元不在其中。``video_request_facts`` 由已求值过的调用方
    传入（批量预览还要用同一份事实报价），缺省时在此求值。

    音频开关冲突属于请求自身已知的配置缺口，在这里与其余缺口折进同一批逐目标结论：
    短路返回只会报出这一条，用户改完配置重试才撞见下一个已知缺口。
    """

    items_by_id = {str(storyboard_item_id(item, id_field) or ""): item for item in items}
    targets: list[tuple[str, dict[str, Any]]] = []
    for spec in specs:
        item = items_by_id.get(spec.resource_id)
        if item is None:
            raise ValueError(f"找不到待生成条目: {spec.resource_id}")
        targets.append((spec.resource_id, item))
    request_facts = video_request_facts
    if specs and request_facts is None:
        request_facts, end_frame_facts = await storyboard_video_request_facts(
            project, config_resolver, has_end_frame=any(item.get("end_frame_image") for _, item in targets)
        )
    conflict = await audio_switch_conflict(project, request_facts=request_facts) if specs else None
    admission = await admit_storyboard_video_batch(
        preview=preview,
        project_name=project_name,
        project=project,
        script_file=script_file,
        items=targets,
        operation=operation,
        selection=selection,
        extra_tickets=extra_tickets,
        user_id=user_id,
        queue=queue,
        config_resolver=config_resolver,
        video_request_facts=request_facts,
        end_frame_facts=end_frame_facts,
    )
    if conflict is None:
        return admission
    target_ids = {spec.resource_id for spec in specs}
    return replace(
        admission,
        tickets=tuple(
            replace(ticket, problems=(*ticket.problems, conflict)) if ticket.unit_id in target_ids else ticket
            for ticket in admission.tickets
        ),
    )


__all__ = [
    "PromptPendingAuthoringError",
    "active_task_problem",
    "admit_reference_video_batch",
    "admit_storyboard_video_batch",
    "admit_storyboard_video_request",
    "artifact_state_tickets",
    "audio_switch_conflict",
    "build_storyboard_video_specs",
    "is_pending_authoring",
    "prompt_pending_problem",
    "prompt_pending_ticket",
    "reference_unit_task_spec",
    "request_options_for_unit",
    "resolve_reference_batch_targets",
    "resolve_voice_context",
    "screen_storyboard_items",
    "speech_admission_problems",
    "speech_admission_ticket",
    "storyboard_item_aliases",
    "storyboard_video_prompt",
    "storyboard_video_request_facts",
    "video_target_states",
]
