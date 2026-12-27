"""剪辑时间线命令的领域错误：问题码稳定，HTTP 与 Agent 工具各自映射。"""

from collections.abc import Mapping
from typing import Any, Literal

type EditTimelineErrorCode = Literal[
    "project_not_found",
    "episode_not_found",
    "script_invalid",
    "duration_missing",
    "timeline_not_found",
    "revision_not_found",
    "timeline_name_invalid",
    "timeline_name_conflict",
    "timeline_invalid",
    "operation_invalid",
    "revision_conflict",
    "video_version_conflict",
    "recommendation_conflict",
    "revision_summary_invalid",
    "revision_unchanged",
    "edit_timeline_render_in_progress",
]


class EditTimelineError(Exception):
    """剪辑时间线命令无法完成；``code`` 供适配器映射，``params`` 携带定位信息。"""

    def __init__(self, code: EditTimelineErrorCode, message: str, **params: Any) -> None:
        super().__init__(message)
        self.code: EditTimelineErrorCode = code
        self.params = params


_MESSAGE_KEYS: dict[str, str] = {
    "project_not_found": "project_not_found",
    "episode_not_found": "episode_not_found",
    "timeline_not_found": "edit_timeline_not_found",
    "revision_not_found": "edit_timeline_revision_not_found",
    "video_version_conflict": "video_version_conflict",
    "recommendation_conflict": "recommendation_conflict",
    "revision_conflict": "edit_timeline_revision_conflict",
    "operation_invalid": "edit_timeline_operation_invalid",
    "revision_summary_invalid": "edit_timeline_summary_invalid",
    "edit_timeline_render_in_progress": "edit_timeline_render_in_progress",
    "revision_unchanged": "edit_timeline_revision_unchanged",
    "timeline_name_conflict": "edit_timeline_name_conflict",
    "timeline_name_invalid": "edit_timeline_name_invalid",
    "duration_missing": "edit_timeline_duration_missing",
    "script_invalid": "edit_timeline_script_invalid",
    "timeline_invalid": "edit_timeline_invalid",
}


def edit_timeline_message(code: str, params: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """错误码对应的译文 key 与插值参数；不是面向创作者的剪辑时间线错误码时返回 None。"""
    key = _MESSAGE_KEYS.get(code)
    if key is None:
        return None
    values = dict(params)
    if "project" in values:
        values["name"] = values.pop("project")
    return key, values


__all__ = ["EditTimelineError", "EditTimelineErrorCode", "edit_timeline_message"]
