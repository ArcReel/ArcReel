"""引用准入结论与生成输入拒绝 → 服务端契约：路由的领域异常与整批的逐目标生成问题。

入口准入的判定在 :mod:`lib.references.reference_admission`，执行期的生成输入拒绝来自
:mod:`lib.artifacts.generation_input`；本模块只把结论翻成回执形状，让单条提交、整批准入与
执行期拒绝不会因为回执形状不同而各自实现一遍判定。
"""

from collections.abc import Iterable

from lib.artifacts.generation_input import (
    ASSET_DESCRIPTION_REQUIRED_CODE,
    DERIVATIVE_DESCRIPTION_REQUIRED_CODE,
    DERIVATIVE_OWNER_SHEET_MISSING_CODE,
    PROMPT_PENDING_CODE,
    InputGap,
    InputRefused,
)
from lib.generation.generation_result import GenerationAction, GenerationProblem
from lib.infra.api_errors import BadRequestError
from lib.references.reference_admission import (
    SHEET_MISSING_CODE,
    UNREGISTERED_REFERENCE_CODE,
    ReferenceAdmission,
    admit_storyboard_items,
)
from lib.references.reference_catalog import build_reference_catalog

_SUBJECT_PARAMS: dict[str, str] = {
    PROMPT_PENDING_CODE: "segment_id",
    ASSET_DESCRIPTION_REQUIRED_CODE: "name",
    DERIVATIVE_DESCRIPTION_REQUIRED_CODE: "name",
    DERIVATIVE_OWNER_SHEET_MISSING_CODE: "name",
}


def _gap_text(gap: InputGap) -> str:
    if gap.code == UNREGISTERED_REFERENCE_CODE or gap.asset_type is None:
        return gap.name or ""
    return f"{gap.asset_type}: {gap.name}"


def input_refusal_error(refused: InputRefused) -> BadRequestError:
    """生成输入拒绝的唯一翻译：第一个缺口码作错误码，全部缺口放进错误详情。

    ``missing_text`` 按装配序列出全部引用缺口，用户一次就能补齐；``gaps`` 是同一份缺口的
    机器形态（码、资产类型、名字），随任务失败原因落库，供 Agent 逐项处理。
    """

    first = refused.reasons[0]
    params: dict[str, object] = {
        "missing_text": ", ".join(_gap_text(gap) for gap in refused.reasons if gap.code not in _SUBJECT_PARAMS),
        "gaps": [{"code": gap.code, "asset_type": gap.asset_type, "name": gap.name} for gap in refused.reasons],
    }
    if (subject := _SUBJECT_PARAMS.get(first.code)) is not None:
        params[subject] = first.name or ""
    return BadRequestError(first.code, **params)


def require_admitted_storyboard_references(project: dict, items: Iterable[object]) -> None:
    """分镜路线生成入口预检：引用未登记、或角色 / 场景 / 道具没有资产图即拒绝。

    分镜图、宫格图与图生视频的单条提交共用本函数，参考生视频的同一判定在
    :class:`lib.script.reference_video.request_projection.ReferenceUnitRequestProjector` 里。
    此前这些引用被静默丢弃：用户付费拿到一张少了角色的分镜图，或一段参考不上人的视频，
    看不出是哪个名字出的问题。

    两条轴分别报出：未登记要去登记资产或改名字，无资产图要去把资产图生成出来，动作不同，
    合成一句提示指不出该做哪件事。传入多条时一次报全缺口，用户不必逐次提交才看全。
    """

    admission = admit_storyboard_items(build_reference_catalog(project), items)
    if admission.unregistered:
        raise BadRequestError(UNREGISTERED_REFERENCE_CODE, missing_text=admission.unregistered_text())
    if admission.without_sheet:
        raise BadRequestError(SHEET_MISSING_CODE, missing_text=admission.without_sheet_text())


def prompt_pending_problem(unit_id: str) -> GenerationProblem:
    """条目仍处于待编写状态时的统一阻断问题。"""

    return GenerationProblem(
        code=PROMPT_PENDING_CODE,
        detail=f"单元 {unit_id} 的提示词待编写，请先完成提示词编写后再生成",
        action=GenerationAction.FIX_INPUT,
        params={"segment_id": unit_id},
    )


def reference_admission_problems(admission: ReferenceAdmission, *, unit_id: str) -> tuple[GenerationProblem, ...]:
    """把引用准入的缺口抬进逐目标的生成问题契约。

    与单条提交的 ``require_admitted_storyboard_references`` 判定同源，只是整批不能短路：
    逐目标记名后用户一次就能看全该改哪几条，而不是修一条、提交一次、再撞下一条。
    """

    problems: list[GenerationProblem] = []
    if admission.unregistered:
        problems.append(
            GenerationProblem(
                code=UNREGISTERED_REFERENCE_CODE,
                detail=f"引用了未登记的资产名: {admission.unregistered_text()}",
                action=GenerationAction.GENERATE_DEPENDENCY,
                params={"unit_id": unit_id, "missing_text": admission.unregistered_text()},
            )
        )
    if admission.without_sheet:
        problems.append(
            GenerationProblem(
                code=SHEET_MISSING_CODE,
                detail=f"引用的资产没有资产图: {admission.without_sheet_text()}",
                action=GenerationAction.GENERATE_DEPENDENCY,
                params={"unit_id": unit_id, "missing_text": admission.without_sheet_text()},
            )
        )
    return tuple(problems)
