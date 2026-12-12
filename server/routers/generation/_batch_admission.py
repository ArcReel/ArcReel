"""批量生成入口共用的浏览器载荷：整批准入结论，按请求语言补上说明文字。"""

from typing import Any

from lib.generation.batch_admission import BatchAdmission
from lib.i18n import render_message
from lib.i18n.display_names import DisplayNames
from server.http.i18n import Translator


def localized_admission_payload(admission: BatchAdmission, _t: Translator, names: DisplayNames) -> dict[str, Any]:
    """Localize the shared admission envelope for the browser.

    Only the message strings are added: codes, actions, tiers and costs stay
    exactly as the shared seam produced them, so Web and Agent never disagree
    about what happened — only about what language it is read in.
    """

    payload = admission.to_payload()
    units = payload.get("units")
    if isinstance(units, list):
        for unit in units:
            problems = unit.get("problems") if isinstance(unit, dict) else None
            if not isinstance(problems, list):
                continue
            for problem in problems:
                if isinstance(problem, dict):
                    params = problem.get("params")
                    problem["message"] = render_message(
                        str(problem.get("code")), params if isinstance(params, dict) else {}, _t, names
                    )
    return payload


__all__ = ["localized_admission_payload"]
