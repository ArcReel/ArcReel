"""批量生成入口共用的浏览器载荷：整批准入结论，按请求语言补上说明文字。"""

from typing import Any, NotRequired, TypedDict, cast

from lib.generation.batch_admission import BatchAdmission
from lib.i18n import render_message
from lib.i18n.display_names import DisplayNames
from server.http.i18n import Translator


class _ProblemPayload(TypedDict):
    code: str
    params: dict[str, Any]
    message: NotRequired[str]


class _UnitPayload(TypedDict):
    problems: list[_ProblemPayload]


def localized_admission_payload(admission: BatchAdmission, _t: Translator, names: DisplayNames) -> dict[str, Any]:
    """Localize the shared admission envelope for the browser.

    Only the message strings are added: codes, actions, tiers and costs stay
    exactly as the shared seam produced them, so Web and Agent never disagree
    about what happened — only about what language it is read in.
    """

    payload = admission.to_payload()
    for unit in cast(list[_UnitPayload], payload["units"]):
        for problem in unit["problems"]:
            problem["message"] = render_message(problem["code"], problem["params"], _t, names)
    return payload


__all__ = ["localized_admission_payload"]
