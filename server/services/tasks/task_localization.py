"""任务列表与响应边界的失败文案、警告与内部检查点本地化投影。"""

from collections.abc import Callable
from typing import Any, cast

from lib.edit_timeline.errors import edit_timeline_message
from lib.generation.generation_result import decode_generation_problem, redact_task_failure_message
from lib.generation.task_failure import parse_failure, render_failure
from lib.i18n import render_message
from lib.i18n.display_names import DisplayNames


def _render_warnings(warnings: Any, translate: Callable[..., str], names: DisplayNames) -> list[str]:
    """把 ``result.warnings`` 的 ``{key, params}`` 条目渲染成当前语言文本。"""
    if not isinstance(warnings, list):
        return []
    texts: list[str] = []
    for warning in cast(list[Any], warnings):
        if not isinstance(warning, dict):
            continue
        entry = cast(dict[str, Any], warning)
        key = entry.get("key")
        if not isinstance(key, str):
            continue
        params = entry.get("params")
        try:
            text = (
                render_message(key, cast(dict[str, Any], params), translate, names)
                if isinstance(params, dict)
                else translate(key)
            )
        except TypeError:
            continue
        texts.append(text)
    return texts


def localize_task(task: dict[str, Any], translate: Callable[..., str], names: DisplayNames) -> dict[str, Any]:
    """Return ``task`` with its stored failure reason and warnings rendered for the request locale."""
    localized = (
        {key: value for key, value in task.items() if key != "execution_checkpoint_json"}
        if "execution_checkpoint_json" in task
        else task
    )
    message = localized.get("error_message")
    if message:
        message = redact_task_failure_message(message)
        failure = parse_failure(message)
        problem = decode_generation_problem(message)
        if problem is not None:
            params = dict(problem.params)
            issues = params.get("issues")
            if isinstance(issues, list):
                params["units"] = "、".join(
                    dict.fromkeys(
                        str(issue["unit_id"]) for issue in issues if isinstance(issue, dict) and issue.get("unit_id")
                    )
                )
            key = problem.code
            mapped = edit_timeline_message(problem.code, params)
            if mapped is not None:
                key, params = mapped
            translated = render_message(key, params, translate, names)
            localized = {**localized, "error_code": problem.code, "error_params": problem.params}
            if translated != key:
                localized = {**localized, "error_message": translated, "error_detail": problem.detail}
            else:
                localized = {**localized, "error_message": problem.detail}
        elif failure is None:
            localized = {**localized, "error_message": render_failure(message, translate, names)}
        else:
            code, params = failure
            localized = {
                **localized,
                "error_code": code,
                "error_params": params,
                "error_message": render_failure(message, translate, names),
                "error_detail": message,
            }
    result = localized.get("result")
    if isinstance(result, dict):
        result_dict = cast(dict[str, Any], result)
        if result_dict.get("warnings"):
            rendered = _render_warnings(result_dict["warnings"], translate, names)
            localized = {**localized, "result": {**result_dict, "warnings": rendered}}
    return localized


__all__ = ["localize_task"]
